#!/usr/bin/env python3
"""汇总审核证据：将文件清单、质检字段审计和网页验证记录合并为 evidence_index.json。"""
import argparse, json, subprocess, sys
from datetime import datetime, timezone
from pathlib import Path

def load(path):
    try: return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc: return {"error":str(exc), "path":str(path)}
def main():
    p=argparse.ArgumentParser(description="汇总品牌审核证据索引")
    p.add_argument("folder"); p.add_argument("--out", default=None); a=p.parse_args(); root=Path(a.folder)
    if not root.is_dir(): p.error(f"文件夹不存在: {root}")
    manifest=root/"review_manifest.json"
    if not manifest.exists():
        subprocess.run([sys.executable, str(Path(__file__).with_name("review_manifest.py")), str(root)], check=True)
    audits=[]
    for fields in root.rglob("*_fields.json"):
        name=fields.name.lower()
        if not any(k in name for k in ("质检", "检测", "quality", "report")): continue
        out=fields.with_name(fields.stem+"_quality_audit.json")
        if not out.exists(): subprocess.run([sys.executable, str(Path(__file__).with_name("quality_report_audit.py")), str(fields)], check=True)
        audits.append(load(out))
    online=[load(f) for f in root.rglob("online-report.json")]
    evidence={"schema_version":"1.0", "generated_at":datetime.now(timezone.utc).isoformat(), "manifest":load(manifest), "quality_report_audits":audits, "online_evidence":online, "next_actions":[]}
    if not audits: evidence["next_actions"].append("未发现可识别的质检报告字段文件：完成 Umi-OCR 和 extract_fields 后重试。")
    for audit in audits:
        if audit.get("status") in {"PENDING_ONLINE_VERIFY", "PENDING_BRAND_RESPONSE"}: evidence["next_actions"].append(f"质检报告待在线核验：{audit.get('source')}")
    out=Path(a.out) if a.out else root/"evidence_index.json"; out.write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8"); print(out)
if __name__=="__main__": main()
