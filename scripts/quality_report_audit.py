#!/usr/bin/env python3
"""质检报告字段和在线验证记录比对。输入 extract_fields 的 _fields.json；不访问网络。"""
import argparse, json, re
from datetime import datetime, timezone
from pathlib import Path
FIELD_MAP = {"report_number":"report_number","institution":"testing_institution","product":"product_name","standard":"testing_standard","conclusion":"test_result","test_date":"report_date","consignor":"production_unit","producer":"production_unit"}
URL_RE = re.compile(r"(?:https?://)?(?:www\.)?[a-z0-9][a-z0-9.-]+\.(?:com|cn|org|net)(?:/[^\s<>\]）)}\"']*)?", re.I)
STD_RE = re.compile(r"(?:GB|QB)(?:/T)?\s*\d{4,}(?:\.\d+)?(?:[-—]\d{4})?", re.I)
def value_of(raw,key):
    item=raw.get(key,{}) if isinstance(raw,dict) else {}; return str(item.get("value","") if isinstance(item,dict) else item or "").strip()
def clean_url(v):
    m=URL_RE.search(v or "");
    if not m:return ""
    x=m.group(0).rstrip('.,;，。'); return x if x.startswith(("http://","https://")) else "https://"+x
def norm(v):return re.sub(r"[\s\-—_:：,.，。()（）]","",str(v or "")).lower()
def main():
    p=argparse.ArgumentParser();p.add_argument("fields_json");p.add_argument("--online");p.add_argument("--out");a=p.parse_args()
    src=Path(a.fields_json);raw=json.loads(src.read_text(encoding="utf-8")); fields={k:value_of(raw,v) for k,v in FIELD_MAP.items()};url=clean_url(value_of(raw,"has_url"))
    result={"schema_version":"1.1","generated_at":datetime.now(timezone.utc).isoformat(),"source":str(src),"pdf_fields":fields,"urls":[url] if url else [],"standards":sorted(set(STD_RE.findall("\n".join(fields.values())))),"manual_checks":["人工目检 CMA/CNAS 图形或印章；OCR 漏识别不作为缺失结论。","确认二维码所在页、二维码实际跳转和PDF内明文网址。"],"status":"PENDING_ONLINE_VERIFY","comparison":[]}
    if a.online:
        online=json.loads(Path(a.online).read_text(encoding="utf-8"));text=online.get("text","");result["online_evidence"]={k:online.get(k) for k in ("url","final_url","accessed_at","status","error","screenshot")}
        if online.get("status")!="OK":result["status"]="PENDING_BRAND_RESPONSE"
        else:
            bad=[]
            for k,v in fields.items():
                if not v:continue
                ok=norm(v) in norm(text);result["comparison"].append({"field":k,"pdf":v,"online_match":ok})
                if not ok and k in {"report_number","institution","product","standard","conclusion","test_date"}:bad.append(k)
            result["status"]="SUSPECTED_TAMPERING" if bad else "ONLINE_FIELDS_MATCHED";result["mismatch_fields"]=bad
    out=Path(a.out) if a.out else src.with_name(src.stem+"_quality_audit.json");out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8");print(out)
if __name__=="__main__":main()
