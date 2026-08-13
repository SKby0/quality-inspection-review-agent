#!/usr/bin/env python3
"""Brand Review CLI - One-click audit tool"""
import sys, os, json, re, time, argparse
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try: stream.reconfigure(encoding="utf-8", errors="replace")
            except: pass

def ts(): return datetime.now().strftime("%H:%M:%S")

def log(msg, level="INFO"):
    prefix = {"INFO": "  ", "OK": "  [OK]", "WARN": "  [WARN]", "ERR": "  [ERR]", "PHASE": "\n--"}.get(level, "  ")
    print(f"[{ts()}] {prefix} {msg}")

def list_all_files(folder, exts=None):
    """Recursively list all files in folder, optionally filtered by extensions.
    Returns list of (root_dir, filename) tuples. Skips __pycache__ and hidden dirs."""
    result = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != '__pycache__' and not d.endswith('_rendered')]
        for f in files:
            if exts is None or os.path.splitext(f)[1].lower() in exts:
                result.append((root, f))
    return result

def parse_folder_name(name):
    info = {"brand": name, "platform": "", "type": "ruzhu", "in_library": False, "is_star": False}
    if "yizaipinpaiku" in name.lower().replace("已在品牌库","yizaipinpaiku"):
        info["in_library"] = True; info["type"] = "ruzhu (library)"
    if "shengxing" in name.lower().replace("升星","shengxing"):
        info["is_star"] = True; info["type"] = "shengxing"
    parts = name.split("-")
    if len(parts) >= 2:
        info["brand"] = parts[0]
        info["platform"] = parts[1] if len(parts) > 1 else ""
    return info

def check_missing(folder, info):
    all_files = list_all_files(folder)
    filenames = [f[1] for f in all_files]  # just the basename for matching
    missing = []
    if not info["in_library"]:
        if not any("shenqingshu" in f.lower().replace("申请书","shenqingshu") for f in filenames):
            missing.append("Application Form")
        if not any(kw in f for f in filenames for kw in ["huopanbiao", "dengjibiao", ".xlsx"]):
            missing.append("Product Table")
    if not any("aiqicha" in f.lower().replace("爱企查","aiqicha") for f in filenames):
        missing.append("Aiqicha Data")
    return missing

def check_deps():
    deps = {}
    for mod, name in [("pdfplumber", "pdfplumber"), ("fitz", "PyMuPDF"), ("pandas", "pandas"),
                       ("docx", "python-docx"), ("PIL", "Pillow")]:
        try: __import__(mod); deps[name] = True
        except: deps[name] = False
    try:
        from umi_ocr_client import UmiOCRClient
        c = UmiOCRClient(); deps["Umi-OCR"] = c.is_available(force_check=True)
    except: deps["Umi-OCR"] = False
    try:
        import torch; from paddleocr import PaddleOCR; deps["PaddleOCR"] = True
    except: deps["PaddleOCR"] = False
    deps["any_ocr"] = deps.get("Umi-OCR") or deps.get("PaddleOCR")
    return deps

# Phase 1: Extract
def phase_extract(folder, fast=False, dpi=200, skip_ocr=False, force=False):
    from extract_all import extract as extract_single
    exts = {'.pdf','.png','.jpg','.jpeg','.bmp','.webp','.tiff','.tif','.xlsx','.xls','.xlsm','.csv','.docx','.doc'}
    all_files = list_all_files(folder, exts)
    ok = 0
    for root, fname in sorted(all_files, key=lambda x: x[1]):
        fpath = os.path.join(root, fname)
        # Place _extracted.json next to source file (preserves subdirectory structure)
        out = os.path.join(root, f"{os.path.splitext(fname)[0]}_extracted.json")
        if not force and os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(fpath):
            ok += 1; continue
        rel_path = os.path.relpath(fpath, folder)
        log(f"Extract: {rel_path}")
        try:
            data = extract_single(fpath, use_ocr=not skip_ocr, fast=fast, preprocess_images=not fast, dpi=dpi)
            with open(out, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=2)
            ok += 1
        except Exception as e: log(f"{rel_path}: {e}", "WARN")
    if ok == 0: log("No files extracted! Check folder structure and file types.", "WARN")
    log(f"Extract done: {ok} files", "OK")
    return ok

# Phase 2: Fields
def phase_fields(folder):
    from extract_fields import extract_fields as ef
    ok = 0
    for root, fname in list_all_files(folder):
        if not fname.endswith("_extracted.json"): continue
        jp = os.path.join(root, fname)
        base = fname[:-len("_extracted.json")]
        out = os.path.join(root, f"{base}_fields.json")
        if os.path.exists(out) and os.path.getmtime(out) >= os.path.getmtime(jp):
            ok += 1; continue
        try:
            ef(jp, doc_type="auto", output_dir=root); ok += 1
        except Exception as e: log(f"{fname}: {e}", "WARN")
    log(f"Fields done: {ok} files", "OK")

# Phase 3: Validate
def phase_validate(folder, product_hint=None, info=None):
    from validate_documents import validate_all, check_license
    log("Validate: 11 checks...")
    report = validate_all(folder, info=info)
    if product_hint:
        for i, c in enumerate(report.get("checks", [])):
            if "license" in c.get("check","").lower(): report["checks"][i] = check_license(product_hint); break
    out = os.path.join(folder, "validation_report.json")
    with open(out, "w", encoding="utf-8") as f: json.dump(report, f, ensure_ascii=False, indent=2)
    fatal = report.get("fatal_count", 0); err = report.get("error_count", 0)
    result = report.get("overall_result", "?")
    log(f"Validate: {result} | fatal={fatal} err={err}", "OK" if fatal == 0 and err == 0 else "WARN")
    return report

# Phase 4: Report
def phase_report(folder, validation, info, fast=False, dry_run=False, api_key=None, model="deepseek-chat"):
    brand, platform = info["brand"], info["platform"]
    today = datetime.now().strftime("%Y-%m-%d")
    out = os.path.join(folder, f"{brand}-{platform}-审核报告-{today}.html")
    if os.path.exists(out): log(f"Report exists: {out}", "OK"); return out

    api_key = api_key or os.environ.get("DEEPSEEK_API_KEY")
    from generate_report import (build_structured_context, call_deepseek_structured,
                                  build_local_analysis, render_html_report,
                                  _merge_quality_reports)

    if fast or dry_run:
        analysis = build_local_analysis(folder, validation, info)
        html = render_html_report(analysis, info, today)
        with open(out, "w", encoding="utf-8") as f: f.write(html)
        log(f"Report(local): {out}", "OK"); return out

    # DeepSeek API
    ctx = build_structured_context(folder, validation, info)
    log("DeepSeek API...")
    analysis = call_deepseek_structured(ctx, api_key, model=model)

    if "error" in analysis:
        log(f"API failed, fallback local: {analysis['error'][:80]}", "WARN")
        analysis = build_local_analysis(folder, validation, info)
    else:
        local = build_local_analysis(folder, validation, info)
        merge_keys = [
            "verdict", "material_analysis", "quality_reports", "document_checks",
            "blacklist_check", "license_check", "production_agreement", "five_star",
            "certificate_expiry", "risk_assessment", "next_steps"
        ]
        for key in merge_keys:
            if key not in analysis or not analysis.get(key):
                analysis[key] = local.get(key, {})
            elif key == "quality_reports":
                _merge_quality_reports(analysis.get(key, []), local.get(key, []))
            elif key == "document_checks":
                for sub_key in local.get(key, {}):
                    if sub_key not in analysis[key] or analysis[key].get(sub_key) is None:
                        analysis[key][sub_key] = local[key].get(sub_key)

        # FORCE local EXEMPT/N/A status override
        local_items = {it["id"]: it for it in local.get("material_analysis", {}).get("items", [])}
        exempt_names = {it["name"] for it in local_items.values() if it.get("status") in ("EXEMPT", "N/A")}
        for item in analysis.get("material_analysis", {}).get("items", []):
            local_it = local_items.get(item.get("id"))
            if local_it and local_it.get("status") in ("EXEMPT", "N/A"):
                item["status"] = local_it["status"]
                item["note"] = local_it.get("note", item.get("note", ""))
        # Strip exempt-related reasons from verdict
        if exempt_names:
            reasons = analysis.get("verdict", {}).get("reasons", [])
            analysis["verdict"]["reasons"] = [
                r for r in reasons
                if not any(en in r for en in exempt_names)
            ]

    html = render_html_report(analysis, info, today)
    with open(out, "w", encoding="utf-8") as f: f.write(html)
    log(f"Report: {out}", "OK")
    return out

# OCR benchmark extraction
def _extract_ocr_benchmark(folder):
    import glob as g
    data = {}
    for fp in g.glob(os.path.join(folder, "*_umi_ocr.json")):
        try:
            with open(fp, encoding="utf-8") as f: j = json.load(f)
        except: continue
        txt = j.get("all_text", "")
        fname = os.path.basename(fp)
        # Trademark cert
        if any(kw in fname for kw in ["shangbiao","trademark","商标"]):
            for pat, key in [(r'(\d{5,20})\s*hao', "reg_num"), (r'(\S.{2,40}?(?:youxiangongsi|Co\.|Ltd))', "owner"),
                             (r'(\S.{5,60}?)(?:\n|$)', "address"), (r'(\d{4}.\d{1,2}.\d{1,2})', "valid_to"),
                             (r'(\d+)\s*lei', "category")]:
                m = re.search(pat, txt)
                if m and key not in data: data[key] = m.group(1).strip()
        # Authorization
        if any(kw in fname for kw in ["shouquan","authorization","授权"]):
            m = re.search(r'(\d{4})[年.\-/](\d{1,2})[月.\-/](\d{1,2}).*?(\d{4})[年.\-/](\d{1,2})[月.\-/](\d{1,2})', txt)
            if m: data["auth_start"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"; data["auth_end"] = f"{m.group(4)}-{m.group(5)}-{m.group(6)}"
    return data

# Full local report (15 sections)
def _build_local_report(folder, info, validation, missing, today):
    brand, platform = info["brand"], info["platform"]
    checks = validation.get("checks", [])
    is_fatal = validation.get("fatal_count", 0) > 0
    has_err = validation.get("error_count", 0) > 0
    blocking = [d for d in missing if "Aiqicha" not in d]
    verdict = "FATAL: Reject" if is_fatal else ("REJECT: Resubmit" if (blocking or has_err) else "PASS")
    passed_n = sum(1 for c in checks if c.get("passed", True))
    total_n = len(checks)
    ocr = _extract_ocr_benchmark(folder)

    def ck(name):
        for c in checks:
            if c["check"] == name: return c
        return {}
    def yn(v): return "Y" if v else "N"
    def ynm(v): return "Y" if v is True else ("N" if v is False else "-")

    L = [f"# {brand} - {platform} Review Report", "",
         f"## Verdict: **{verdict}**", f"Type: {info['type']} | Date: {today} | Checks: {passed_n}/{total_n}", ""]
    reasons = [f"[MISS] {d}" for d in blocking]
    for c in checks:
        if not c.get("passed", True):
            if "reports" in c:
                for r in c["reports"]:
                    if not r.get("passed"): reasons.append(f"[FAIL] Quality: {r['file'][:40]} - missing: {', '.join(r.get('missing',[]))}")
            elif "hits" in c and c["hits"]:
                for h in c["hits"]: reasons.append(f"[BLACKLIST] {h.get('matched_name','')}")
            else: reasons.append(f"[FAIL] {c['check']}")
    L.append("Issues: " + ("None" if not reasons else ""))
    for r in reasons: L.append(f"- {r}")
    L.append("")

    L.append("## 1. Brand Library: " + ("IN LIBRARY" if info['in_library'] else "Not in library"))
    L.append("## 2. OCR Data:"); L.append("| Field | Value |"); L.append("|---|---|")
    if ocr:
        for k, label in [("reg_num","Reg#"), ("trademark_name","Brand"), ("category","Class"), ("owner","Owner"), ("address","Address"), ("valid_to","Valid Until"), ("auth_start","Auth Start"), ("auth_end","Auth End")]:
            if ocr.get(k): L.append(f"| {label} | {ocr[k]} |")
    else: L.append("| - | No OCR data |")
    L.append("")

    L.append("## 3. Region: " + ("Overseas" if any(kw in ocr.get("address","") for kw in ['Hong Kong','Macau','Taiwan','Japan','Korea','USA','UK','Germany','France']) else "Domestic"))
    L.append("")

    files = os.listdir(folder)
    has_qj = any("zhijian" in f or "jiance" in f or "baogao" in f for f in files)
    has_hp = any(f.endswith('.xlsx') or f.endswith('.xls') for f in files)
    has_sb = any("shangbiao" in f for f in files)
    has_sq = any("shenqing" in f for f in files)
    prod_check = ck("weituoshengchanxieyi")
    lic_check = ck("xukezhengpipei")
    has_wt = any("weituo" in f or "shengchanxieyi" in f for f in files)
    has_sc = any("xuke" in f or "shengchanxuke" in f for f in files)
    need_wt = prod_check.get("need_agreement", False)
    need_sc = "xukezheng" in lic_check.get("required_license", "")
    L.append("## 4. Documents: | # | Item | Status |"); L.append("|---|---|---|")
    L.append(f"| 1 | Quality Report | {yn(has_qj)} |")
    L.append(f"| 2 | Product Table | {'EXEMPT' if info['in_library'] else yn(has_hp)} |")
    L.append(f"| 3 | Trademark Cert | {yn(has_sb)} |")
    L.append(f"| 4 | Production Agreement | {'N/A' if not need_wt else yn(has_wt)} |")
    L.append(f"| 5 | Production License | {'N/A' if not need_sc else yn(has_sc)} |")
    L.append(f"| 6 | Authorization | {yn(any('shouquan' in f for f in files))} |")
    L.append(f"| 7 | Application | {'EXEMPT' if info['in_library'] else yn(has_sq)} |")
    L.append("")

    L.append("## 5. Cross-check: " + yn(ck("shiti一致性").get("passed",True)))
    L.append("## 6. Auth Date: " + yn(ck("shouquanriqihegui").get("passed",True)))
    L.append("## 7. Overseas Chain: " + ("N/A (domestic)" if not ck("jingwaishouquanlianwanzhengxing").get("is_overseas") else yn(ck("jingwaishouquanlianwanzhengxing").get("passed",True))))
    L.append("## 8. Trademark: status=" + ck("shangbiaozhuangtai").get("status","?") + " reg#=" + ocr.get("reg_num","?"))
    L.append("")

    quality = ck("zhijianbaogaohegui")
    if quality.get("reports"):
        L.append("## 9. Quality Reports: | File | Institution | CMA | QR | GB/QB | OK | Std |"); L.append("|---|---|---|---|---|---|---|---|")
        for r in quality["reports"]:
            chk = r.get("checks", {}); sc = r.get("standard_check", {})
            sm = "OK" if sc.get("matched") else ("FAIL need:"+"/".join(sc.get("expected",[])[:2]) if sc.get("matched") is False else "-")
            L.append(f"| {r['file'][:30]} | {r.get('institution','?')[:15]} | {yn(chk.get('CMA/CNAS'))} | {yn(chk.get('QR/link'))} | {yn(chk.get('GB/QB'))} | {yn(chk.get('conclusion'))} | {sm} |")
    L.append("")

    bl = ck("heimingdanshaicha")
    L.append("## 10. Blacklist: " + yn(bl.get("passed",True)) + " | " + bl.get("extracted_institution","?"))
    lic = ck("xukezhengpipei")
    L.append("## 11. License: " + lic.get("product","?") + " -> " + lic.get("required_license","?"))
    L.append("## 12. Expiry: | Cert | Status | Detail |"); L.append("|---|---|---|")
    L.append(f"| Trademark | {yn(bool(ocr.get('valid_to')))} | {ocr.get('valid_to','?')} |")
    L.append(f"| Auth | {yn(bool(ocr.get('auth_end')))} | {ocr.get('auth_end','?')} |")
    L.append("")

    L.append(f"## 13. Production: unit={prod_check.get('production_unit','?')} need_agreement={need_wt} provided={yn(has_wt)}")
    fivestar = ck("wuxingzizhipinggu")
    if info["is_star"]:
        top3 = fivestar.get("top3_total")
        L.append(f"## 14. Five-Star: platform={fivestar.get('platform','?')} top3={f'{top3:,}' if top3 else '?'} fans={fivestar.get('fans_count','?')} pass={yn(fivestar.get('passed',True))}")
    L.append(f"\n---\n*Generated: {today} | brand-entry-review v5.3*")
    return "\n".join(L)

# Phase 5: Cleanup
def phase_cleanup(folder, keep_temp=False):
    if keep_temp: return
    deleted = 0
    del_suffixes = ('_text.json', '_umi_ocr.json', '_extracted.json', '_fields.json', '_scan_ocr.json', '_ocr.json')
    del_names = ('batch_extract_results.json', 'validation_report.json')
    for root, fname in list_all_files(folder):
        fp = os.path.join(root, fname)
        if any(fname.endswith(s) for s in del_suffixes) or fname in del_names:
            os.remove(fp); deleted += 1
        elif fname.endswith('.png') and ('page_' in fname or '_ocr_' in fname):
            os.remove(fp); deleted += 1
    # Clean up _rendered directories recursively
    for root, dirs, _ in os.walk(folder, topdown=False):
        for d in dirs:
            if d.endswith('_rendered'):
                dp = os.path.join(root, d)
                import shutil; shutil.rmtree(dp, ignore_errors=True); deleted += 1
    log(f"Cleanup: {deleted} files", "OK")

# Single brand audit
def audit_single(folder, fast=False, dpi=200, keep_temp=False, skip_ocr=False,
                 product=None, dry_run=False, api_key=None, model="deepseek-chat"):
    folder = os.path.abspath(folder)
    info = parse_folder_name(os.path.basename(folder))
    t0 = time.time()
    log(f"Brand: {info['brand']} | Platform: {info['platform']} | Type: {info['type']}", "PHASE")
    deps = check_deps()
    ocr_status = f"Umi-OCR: {'OK' if deps.get('Umi-OCR') else 'NO'} | PaddleOCR: {'OK' if deps.get('PaddleOCR') else 'NO'}"
    if not deps.get("any_ocr"):
        log(f"{ocr_status} | WARNING: No OCR engine available! Scanned PDFs/images will fail.", "ERR")
    else:
        log(ocr_status)

    log("Phase 1: Extract", "PHASE"); phase_extract(folder, fast=fast, dpi=dpi, skip_ocr=skip_ocr)
    log("Phase 2: Fields", "PHASE"); phase_fields(folder)
    log("Phase 3: Validate", "PHASE"); validation = phase_validate(folder, product_hint=product, info=info)
    log("Phase 4: Report", "PHASE")
    api_key = api_key or os.environ.get("DEEPSEEK_API_KEY")
    report_path = phase_report(folder, validation, info, fast=fast, dry_run=dry_run, api_key=api_key, model=model)
    log("Phase 5: Cleanup", "PHASE"); phase_cleanup(folder, keep_temp=keep_temp)

    elapsed = time.time() - t0
    result = validation.get("overall_result", "?")
    log(f"Done: {result} | {elapsed:.0f}s", "OK" if "pass" in str(result).lower() else "WARN")
    return {"folder": os.path.basename(folder), "result": result, "elapsed": elapsed, "report": report_path}

# Batch
def discover_folders(parent):
    folders = []
    for e in sorted(os.listdir(parent)):
        full = os.path.join(parent, e)
        if not os.path.isdir(full): continue
        if any(kw in e for kw in ["-ruzhu","-shengxing","-yizaipinpaiku"]): folders.append(full)
        elif os.path.exists(os.path.join(full, "shangbiao.pdf")): folders.append(full)
    return folders

def audit_batch(parent, **kw):
    folders = discover_folders(parent)
    if not folders: log("No brand folders found", "ERR"); return []
    log(f"Batch: {len(folders)} brands", "PHASE")
    output_path = kw.pop("output", None)
    results = []
    for i, f in enumerate(folders, 1):
        log(f"[{i}/{len(folders)}] {os.path.basename(f)}", "PHASE")
        results.append(audit_single(f, **kw))
    ttl = sum(r["elapsed"] for r in results)
    print(f"\n{'='*55}\n  Summary: {len(results)} brands | {ttl:.0f}s\n{'='*55}")
    for r in results:
        icon = "FATAL" if "fatal" in str(r["result"]).lower() else ("FAIL" if "reject" in str(r["result"]).lower() else "PASS")
        print(f"  [{icon}] {r['folder']} | {r['result']} | {r['elapsed']:.0f}s")
    if output_path:
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(f"# Batch Summary\n{datetime.now():%Y-%m-%d %H:%M} | {len(results)} brands\n\n")
            for r in results: f.write(f"- [{icon}] {r['folder']} -> {r['result']} ({r['elapsed']:.0f}s)\n")
    return results

# CLI
def main():
    parser = argparse.ArgumentParser(description="Brand Review CLI v5.3")
    parser.add_argument("folder")
    parser.add_argument("--fast", "-f", action="store_true")
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--keep-temp", "-k", action="store_true")
    parser.add_argument("--batch", "-b", action="store_true")
    parser.add_argument("--product", "-p", default=None)
    parser.add_argument("--skip-ocr", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", "-o", default=None)
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--model", "-m", default="deepseek-chat")
    args = parser.parse_args()
    if not os.path.exists(args.folder): print(f"ERROR: {args.folder} not found"); sys.exit(1)
    dpi = args.dpi if not args.fast else 150
    if args.batch:
        audit_batch(args.folder, fast=args.fast, dpi=dpi, keep_temp=args.keep_temp,
                     skip_ocr=args.skip_ocr, product=args.product, dry_run=args.dry_run,
                     api_key=args.api_key, model=args.model, output=args.output)
    else:
        audit_single(args.folder, fast=args.fast, dpi=dpi, keep_temp=args.keep_temp,
                      skip_ocr=args.skip_ocr, product=args.product, dry_run=args.dry_run,
                      api_key=args.api_key, model=args.model)

__all__ = ['audit_single', 'audit_batch', 'discover_folders', 'parse_folder_name',
           'check_missing', 'phase_extract', 'phase_fields', 'phase_validate',
           'phase_report', 'phase_cleanup', 'check_deps', 'ts', 'log']

if __name__ == "__main__":
    main()
