#!/usr/bin/env python3
"""建立品牌入驻审核文件清单；只读原始资料，输出统一 review_manifest.json。"""
import argparse, json, re
from datetime import datetime, timezone
from pathlib import Path

RULES = {
    "quality_report": ["质检", "检测报告", "检验报告", "检测"],
    "trademark": ["商标", "注册证"],
    "authorization": ["授权书", "授权"],
    "application": ["申请书", "入驻申请"],
    "product_list": ["货盘", "产品表", "登记表"],
    "production_agreement": ["委托生产", "生产协议", "加工协议"],
    "license": ["许可证", "3c", "ccc", "认证证书"],
    "aiqicha": ["爱企查", "aiqicha"],
}
SOURCE_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".doc", ".docx", ".xls", ".xlsx"}

def classify(name: str) -> str:
    low = name.lower()
    for kind, words in RULES.items():
        if any(word.lower() in low for word in words): return kind
    return "other"

def main():
    p = argparse.ArgumentParser(description="品牌入驻审核：建立统一文件清单")
    p.add_argument("folder")
    p.add_argument("--out", default=None)
    a = p.parse_args(); root = Path(a.folder)
    if not root.is_dir(): p.error(f"文件夹不存在: {root}")
    files = []
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.name.endswith(("_fields.json", "_umi_ocr.json", "_text.json", "_extracted.json", "validation_report.json")): continue
        if f.suffix.lower() not in SOURCE_EXTS: continue
        files.append({"path": str(f.relative_to(root)), "name": f.name, "type": classify(f.name), "extension": f.suffix.lower(), "size_bytes": f.stat().st_size})
    kinds = {x["type"] for x in files}
    name = root.name
    in_library = "已在品牌库" in name
    required = {"quality_report", "trademark", "authorization"}
    if not in_library: required |= {"application", "product_list"}
    missing = sorted(required - kinds)
    pending = []
    if "aiqicha" not in kinds:
        pending.append({"code":"AIQICHA_MISSING", "status":"PENDING", "message":"未发现爱企查截图：先完成现有文件内审，并通知补充同主体商标查询截图。"})
    if "quality_report" in kinds:
        pending.append({"code":"QUALITY_ONLINE_VERIFY", "status":"REQUIRED", "message":"每份非3C质检报告须完成二维码/网址/检测官网在线核验。"})
    data = {"schema_version":"1.0", "generated_at":datetime.now(timezone.utc).isoformat(), "folder":str(root.resolve()), "review_type":"升星" if "升星" in name else "入驻", "in_brand_library":in_library, "files":files, "summary":{"source_file_count":len(files), "types":{k:sum(x["type"]==k for x in files) for k in sorted(kinds)}, "missing_required":missing, "pending_actions":pending}}
    out = Path(a.out) if a.out else root / "review_manifest.json"
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(out)
if __name__ == "__main__": main()
