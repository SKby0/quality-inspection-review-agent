#!/usr/bin/env python3
"""Brand Review Web Platform"""
import sys, os, json, time, shutil, tempfile, uuid, threading, zipfile, socket
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from flask import Flask, request, jsonify, send_file, Response

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024
TEMP_ROOT = r"F:\profile\brand_review_web"
HISTORY_FILE = os.path.join(TEMP_ROOT, "history.json")
os.makedirs(TEMP_ROOT, exist_ok=True)
tasks, lock = {}, threading.Lock()

def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f: return json.load(f)
    return []

def save_history(entries):
    with lock:
        with open(HISTORY_FILE, "w", encoding="utf-8") as f: json.dump(entries, f, ensure_ascii=False, indent=2)

def get_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]; s.close(); return ip
    except: return "127.0.0.1"

def run_audit(task_id, folder, fast=False, product=None):
    from brand_review_cli import (parse_folder_name, phase_extract, phase_fields, phase_validate, phase_report, phase_cleanup)
    tasks[task_id] = {"status": "starting", "progress": 0, "steps": []}
    def log_step(msg, step, prog):
        tasks[task_id]["steps"].append({"time": datetime.now().strftime("%H:%M:%S"), "msg": msg, "step": step})
        tasks[task_id]["progress"] = prog; tasks[task_id]["status"] = step
    try:
        info = parse_folder_name(os.path.basename(folder))
        log_step("Extracting files (recursive OCR)...", "extract", 10)
        phase_extract(folder, fast=fast, skip_ocr=False, force=True)
        log_step("Extracting fields...", "fields", 30)
        phase_fields(folder)
        log_step("Running validation...", "validate", 50)
        validation = phase_validate(folder, product_hint=product)
        log_step("Generating report (DeepSeek AI)...", "report", 80)
        web_report = os.path.join(TEMP_ROOT, f"{task_id}_report.html")
        result_path = phase_report(folder, validation, info, fast=False, dry_run=False, api_key=os.environ.get("DEEPSEEK_API_KEY"))
        if result_path and os.path.exists(result_path):
            shutil.copy(result_path, web_report)
        else:
            # Look for .html first, then .md as fallback
            found = False
            for ext in (".html", ".md"):
                for fn in os.listdir(folder):
                    if fn.endswith(ext):
                        shutil.copy(os.path.join(folder, fn), web_report)
                        found = True; break
                if found: break
        log_step("Cleaning up...", "cleanup", 95)
        phase_cleanup(folder, keep_temp=False)
        tasks[task_id].update({
            "status": "done", "progress": 100, "result": validation.get("overall_result"),
            "brand": info["brand"], "platform": info["platform"],
            "report_path": web_report, "folder_name": os.path.basename(folder),
            "validation": {"fatal": validation.get("fatal_count", 0), "errors": validation.get("error_count", 0),
                "passed": sum(1 for c in validation.get("checks", []) if c.get("passed", True)),
                "total": len(validation.get("checks", []))},
        })
        h = load_history()
        h.insert(0, {"id": task_id, "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "brand": info["brand"], "platform": info["platform"], "result": tasks[task_id]["result"]})
        save_history(h[:50])
    except Exception as e:
        tasks[task_id].update({"status": "error", "error": str(e)})

@app.route("/")
def index():
    html_path = os.path.join(os.path.dirname(__file__), "upload.html")
    if os.path.exists(html_path):
        return open(html_path, encoding="utf-8").read()
    return "<h1>upload.html not found</h1>"

@app.route("/api/upload", methods=["POST"])
def api_upload():
    if "file" not in request.files: return jsonify({"error": "No file selected"}), 400
    file = request.files["file"]
    if not file.filename.endswith(".zip"): return jsonify({"error": "Please upload a .zip file"}), 400
    task_id = uuid.uuid4().hex[:12]
    task_dir = os.path.join(TEMP_ROOT, task_id); os.makedirs(task_dir, exist_ok=True)
    zp = os.path.join(task_dir, "upload.zip"); file.save(zp)
    with zipfile.ZipFile(zp, "r") as zf: zf.extractall(task_dir)
    os.remove(zp)
    brand_folder = task_dir
    for e in os.listdir(task_dir):
        full = os.path.join(task_dir, e)
        if os.path.isdir(full) and any(kw in e for kw in ["-入驻", "-升星", "品牌库"]): brand_folder = full; break
    fast = request.form.get("fast", "0") == "1"
    product = request.form.get("product", "").strip() or None
    threading.Thread(target=run_audit, args=(task_id, brand_folder, fast, product), daemon=True).start()
    return jsonify({"task_id": task_id, "folder": os.path.basename(brand_folder)})

@app.route("/api/status/<task_id>")
def api_status(task_id):
    return jsonify(tasks.get(task_id, {"error": "Not found"}))

@app.route("/api/report/<task_id>")
def api_report(task_id):
    t = tasks.get(task_id)
    if not t or not t.get("report_path") or not os.path.exists(t["report_path"]):
        return "Report not ready or not found", 404
    rp = t["report_path"]
    with open(rp, "r", encoding="utf-8") as f: content = f.read()
    # If already HTML, serve directly; if markdown, convert
    if rp.endswith(".html") or content.strip().startswith("<!DOCTYPE") or content.strip().startswith("<html"):
        return Response(content, mimetype="text/html")
    return Response(md_to_html(content), mimetype="text/html")

@app.route("/api/report-json/<task_id>")
def api_report_json(task_id):
    """Return the raw analysis JSON for debugging"""
    t = tasks.get(task_id)
    if not t: return jsonify({"error": "Not found"}), 404
    # Look for validation_report.json
    task_dir = os.path.join(TEMP_ROOT, task_id)
    for fname in os.listdir(task_dir):
        if fname == "validation_report.json":
            with open(os.path.join(task_dir, fname), "r", encoding="utf-8") as f:
                return jsonify(json.load(f))
    return jsonify({"error": "No analysis JSON found"}), 404

@app.route("/api/download/<task_id>")
def api_download(task_id):
    t = tasks.get(task_id)
    if not t or not t.get("report_path") or not os.path.exists(t["report_path"]):
        return "Not found", 404
    rp = t["report_path"]
    ext = ".html" if rp.endswith(".html") else ".md"
    return send_file(rp, as_attachment=True, download_name=f"{t.get('brand','report')}-审核报告{ext}")

@app.route("/api/history")
def api_history(): return jsonify(load_history()[:20])

def md_to_html(md):
    import re
    # Determine verdict for color coding
    is_pass = bool(re.search(r'(通过|PASS)', md))
    is_fatal = bool(re.search(r'(致命|FATAL|黑名单命中)', md))
    vc = "pass" if is_pass else ("fatal" if is_fatal else "fail")
    vi = "&#10004;" if is_pass else ("&#128308;" if is_fatal else "&#10060;")
    vl = "审核通过" if is_pass else ("致命问题，直接驳回" if is_fatal else "驳回，需补充后重审")

    css = '''*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"Microsoft YaHei","PingFang SC",-apple-system,sans-serif;background:#f5f7fa;color:#2c3e50;line-height:1.8}
.report{max-width:1000px;margin:0 auto;padding:20px}
.topbar{background:linear-gradient(135deg,#1a1a2e,#16213e);color:white;padding:40px 30px;border-radius:16px 16px 0 0;text-align:center}
.topbar h1{font-size:26px;font-weight:700;margin-bottom:6px}
.topbar .meta{opacity:.8;font-size:14px}
.badge{display:inline-block;padding:10px 30px;border-radius:24px;font-weight:700;font-size:20px;margin-top:14px;letter-spacing:1px}
.badge.pass{background:#27ae60;color:white}.badge.fail{background:#e74c3c;color:white}.badge.fatal{background:#c0392b;color:white}
.section{background:white;padding:28px 30px;border-bottom:1px solid #eee}
.section:last-child{border-radius:0 0 16px 16px}
.section h2{font-size:20px;color:#1a1a2e;margin-bottom:16px;padding-bottom:8px;border-bottom:2px solid #eee;display:flex;align-items:center;gap:8px}
table{width:100%;border-collapse:collapse;margin:10px 0;font-size:14px}
th{background:#4a90d9;color:white;padding:10px 14px;text-align:left;font-weight:600}
td{padding:8px 14px;border-bottom:1px solid #eef1f5}tr:nth-child(even) td{background:#fafbfc}
.tag{display:inline-block;padding:3px 12px;border-radius:4px;font-size:12px;font-weight:700}
.tag.ok{background:#e8f5e9;color:#27ae60}.tag.no{background:#fdecea;color:#e74c3c}.tag.wn{background:#fff8e1;color:#f39c12}
.alert{background:#fff3e0;border-left:4px solid #e74c3c;padding:12px 16px;margin:10px 0;border-radius:4px;font-size:14px}
.alert.good{background:#e8f5e9;border-left-color:#27ae60}
.verdict-box{text-align:center;padding:20px;margin:10px 0;border-radius:8px;font-size:16px;font-weight:700}
.verdict-box.pass{background:#e8f5e9;color:#27ae60}.verdict-box.fail{background:#fdecea;color:#e74c3c}.verdict-box.fatal{background:#fff3e0;color:#c0392b}
p{margin:6px 0}li{margin:4px 0 4px 20px}
@media print{body{background:white}.section{box-shadow:none;border:1px solid #ddd}}'''

    html = [f'<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>审核报告</title><style>{css}</style></head><body><div class="report">']

    # Parse title
    title = "审核报告"
    m = re.search(r'#\s*(.+)', md)
    if m: title = m.group(1).strip()
    html.append(f'<div class="topbar"><h1>{title}</h1><div class="badge {vc}">{vi} {vl}</div></div>')

    # Parse sections
    sections = re.split(r'\n(?=## )', md)
    for sec in sections:
        sec = sec.strip()
        if not sec: continue
        # Section title
        sm = re.match(r'##\s*(.+)', sec)
        if sm:
            title = sm.group(1).strip()
            body = sec[sm.end():].strip()
            # Skip if it's the main title (#)
            if title == md.split('\n')[0].replace('# ','').strip(): continue
            html.append(f'<div class="section"><h2>{title}</h2>')
        else:
            body = sec

        # Parse body: tables, lists, paragraphs
        lines = body.split('\n')
        in_table = False
        i = 0
        while i < len(lines):
            ls = lines[i].strip()
            if not ls: i += 1; continue

            # Verdict box
            if ls.startswith('**') and ('通过' in ls or '驳回' in ls or 'PASS' in ls or 'REJECT' in ls or 'FATAL' in ls):
                vtxt = re.sub(r'\*+','',ls)
                vc2 = "pass" if ('通过' in vtxt or 'PASS' in vtxt) else ("fatal" if ('致命' in vtxt or 'FATAL' in vtxt) else "fail")
                html.append(f'<div class="verdict-box {vc2}">{vtxt}</div>')
                i += 1; continue

            # Table
            if ls.startswith('|'):
                cells = [c.strip() for c in ls.split('|')[1:-1]]
                if all(re.match(r'^[-:]+$', c) for c in cells): i += 1; continue
                if not in_table: html.append('<table>'); in_table = True
                tag = 'th' if (i == 0 or (i > 0 and not lines[i-1].strip().startswith('|'))) else 'td'
                row_cells = []
                for c in cells:
                    c = c.replace('✅','<span style="color:#27ae60">✅</span>')
                    c = c.replace('❌','<span style="color:#e74c3c">❌</span>')
                    c = c.replace('⚠️','<span style="color:#f39c12">⚠️</span>')
                    c = c.replace('🔴','<span style="color:#c0392b">🔴</span>')
                    row_cells.append(f'<{tag}>{c}</{tag}>')
                html.append(f'<tr>{"".join(row_cells)}</tr>')
                i += 1; continue
            else:
                if in_table: html.append('</table>'); in_table = False

            # Alert box
            if ls.startswith('🔴') or ls.startswith('❌') or ls.startswith('[BLACKLIST]') or ls.startswith('[FAIL]'):
                html.append(f'<div class="alert">{ls}</div>')
            elif ls.startswith('✅') and ('通过' in ls or 'pass' in ls.lower()):
                html.append(f'<div class="alert good">{ls}</div>')
            elif ls.startswith('- '):
                html.append(f'<li>{ls[2:]}</li>')
            elif ls.startswith('*') and not ls.startswith('**'):
                pass  # skip markdown bold markers
            else:
                # Clean up markdown bold
                txt = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', ls)
                html.append(f'<p>{txt}</p>')
            i += 1
        if in_table: html.append('</table>')
        html.append('</div>')

    html.append('</div></body></html>')
    return '\n'.join(html)

def main():
    import argparse
    p = argparse.ArgumentParser(description="Brand Review Web Platform")
    p.add_argument("--port", type=int, default=8080)
    args = p.parse_args()
    ip = get_ip()
    print("=" * 50)
    print("  Brand Review Web Platform")
    print(f"  http://{ip}:{args.port}")
    print(f"  http://127.0.0.1:{args.port}")
    print("=" * 50)
    now = time.time()
    for d in os.listdir(TEMP_ROOT):
        dp = os.path.join(TEMP_ROOT, d)
        if os.path.isdir(dp) and len(d) == 12 and (now - os.path.getmtime(dp)) > 86400:
            shutil.rmtree(dp, ignore_errors=True)
    app.run(host="0.0.0.0", port=args.port, debug=False, threaded=True)

if __name__ == "__main__":
    main()
