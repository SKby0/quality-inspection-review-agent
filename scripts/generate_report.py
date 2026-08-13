#!/usr/bin/env python3
"""DeepSeek 智能审核报告生成器 v5.4 — JSON分析 + 专业HTML报告"""
import json, sys, os, re, argparse
from datetime import datetime
from urllib.request import Request, urlopen
from urllib.error import URLError, HTTPError

DEFAULT_MODEL = "deepseek-chat"
DEFAULT_BASE = "https://api.deepseek.com"
DEFAULT_KEY = ""  # 从环境变量 DEEPSEEK_API_KEY 或 --api-key 读取，勿硬编码密钥

# ======================================================================
# SKILL_RULES
# ======================================================================
SKILL_RULES = {
    "material_requirements": [
        {"id": 1, "name": "第三方权威质检报告", "required": True, "exempt_if": None,
         "keywords": ["质检", "检测报告", "检验报告", "测试报告", "quality"]},
        {"id": 2, "name": "产品货盘表/入驻登记表", "required": True, "exempt_if": "in_brand_library",
         "keywords": ["货盘表", "登记表"], "exts": [".xlsx", ".xls"]},
        {"id": 3, "name": "商标证", "required": True, "exempt_if": None,
         "keywords": ["商标证", "商标注册证", "trademark", "shangbiao"]},
        {"id": 4, "name": "委托生产协议", "required": "conditional", "exempt_if": None,
         "condition": "质检报告生产单位为空白/自有工厂则不需要",
         "keywords": ["委托生产", "生产协议", "委托加工", "weituo"]},
        {"id": 5, "name": "生产许可证", "required": "conditional", "exempt_if": None,
         "condition": "产品品类在法定许可证目录内才需要",
         "keywords": ["生产许可", "3C认证", "CCC", "化妆品生产许可", "食品生产许可", "卫生许可证", "xuke"]},
        {"id": 6, "name": "授权书（一级授权）", "required": True, "exempt_if": None,
         "keywords": ["授权书", "授权", "shouquan", "authorization"]},
        {"id": 7, "name": "入驻申请书", "required": True, "exempt_if": "in_brand_library",
         "keywords": ["申请书", "入驻申请", "shenqing", "application"]},
    ],
    "authorization_rules": {
        "end_date_must_be_dec_31": True,
        "overseas_transfer_keywords": ["转授权", "再授权", "可转授", "有权转授权"],
    },
    "quality_report_rules": {
        "must_have_cma_or_cnas": True,
        "must_have_qr_or_link": True,
        "must_have_gb_or_qb_standard": True,
        "must_have_pass_conclusion": True,
    },
    "five_star_threshold": {"fans": 100000, "top3_total": 100000},
}

SYSTEM_PROMPT_V1 = "你是电商平台品牌入驻资料审核专家。根据提供的完整JSON数据生成审核报告。"

SYSTEM_PROMPT_V2 = """你是电商平台品牌入驻合规分析专家。严格依据「平台审核规则」和「已有材料清单」分析，输出结构化JSON。

## 输出JSON Schema（只输出JSON，不要markdown代码块）：
{
  "verdict": {"status": "PASS|REJECT|FATAL", "summary": "结论", "reasons": ["驳回原因"]},
  "material_analysis": {
    "items": [{"id": 1, "name": "材料名", "status": "OK|MISSING|EXEMPT|N/A", "file_found": null, "note": ""}],
    "has_fatal_missing": false,
    "gap_analysis": "详细分析：品牌方需要哪些材料，已提供哪些，缺哪些。注意授权书、授权链、许可证完整性。至少100字。"
  },
  "document_checks": {
    "authorization_date": {"compliant": true, "end_date": null, "issue": ""},
    "overseas_chain": {"applicable": false, "complete": true, "has_transfer_rights": null, "issues": []},
    "trademark_consistency": {"consistent": true, "issues": []},
    "entity_consistency": {"consistent": true, "issues": []}
  },
  "quality_reports": [],
  "blacklist_check": {"hit": false, "matched_institution": null},
  "license_check": {"product": "", "category": "", "required": "", "provided": true},
  "production_agreement": {"needed": false, "provided": true, "production_unit": ""},
  "five_star": {"applicable": false, "compliant": true},
  "certificate_expiry": [],
  "risk_assessment": {"level": "LOW", "summary": ""},
  "next_steps": []
}

## 铁律：
1. 绝不编造数据 — 所有值必须来自上下文
2. 缺任何必须材料 → verdict.status = "FATAL"
3. 黑名单命中 → verdict.status = "FATAL"
4. 商标无效 → verdict.status = "FATAL"
5. 品牌名、平台名从 folder_name 提取
6. 已在品牌库(in_brand_library=true) → 货盘表和入驻申请书必须为EXEMPT，绝不标记为MISSING
"""


# ======================================================================
# 数据加载
# ======================================================================

def load_validation(folder, json_path=None):
    """加载 validation_report.json"""
    path = json_path or os.path.join(folder, "validation_report.json")
    if not os.path.exists(path):
        for f in os.listdir(folder):
            if f.startswith("validation") and f.endswith(".json"):
                path = os.path.join(folder, f); break
    if not os.path.exists(path):
        return {"error": "validation_report.json not found"}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def load_fields_from_folder(folder):
    """读取文件夹中所有 JSON 提取结果（递归），提取关键元数据"""
    fields_data = {}
    for root, dirs, file_list in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != '__pycache__' and not d.endswith('_rendered')]
        for fname in sorted(file_list):
            if not fname.endswith('.json') or fname == 'validation_report.json':
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except Exception:
                continue
            base = fname
            for suf in ('_fields.json', '_extracted.json', '_umi_ocr.json', '_text.json', '_scan_ocr.json', '_ocr.json'):
                if base.endswith(suf):
                    base = base[:-len(suf)]
                    break
            if base in fields_data:
                existing = fields_data[base].get('all_text', '') if isinstance(fields_data[base], dict) else ''
                new = data.get('all_text', '') if isinstance(data, dict) else ''
                if len(new) > len(existing):
                    fields_data[base] = data
            else:
                fields_data[base] = data
    return fields_data


# ======================================================================
# 旧版 context builder（保留向后兼容）
# ======================================================================

def _get_all_files_recursive(folder):
    """递归获取文件夹中所有文件的basename列表"""
    result = []
    for root, dirs, file_list in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != '__pycache__' and not d.endswith('_rendered')]
        result.extend(file_list)
    return result


def build_context_v1(folder, validation):
    """旧版：将 validation JSON + 文件列表传给 DeepSeek"""
    name = os.path.basename(folder)
    files = _get_all_files_recursive(folder)
    pdfs = [f for f in files if f.endswith('.pdf')]
    xlsxs = [f for f in files if f.endswith(('.xlsx', '.xls'))]
    missing = []
    if "已在品牌库" not in name:
        if not any("申请书" in f for f in files): missing.append("入驻申请书")
        if not any(kw in f for f in files for kw in ["货盘表", "登记表", ".xlsx"]): missing.append("货盘表/登记表")
    if not any("爱企查" in f for f in files): missing.append("爱企查数据")

    ctx = {
        "folder_name": name,
        "files": {"pdfs": pdfs, "xlsxs": xlsxs},
        "missing_documents": missing,
        "in_brand_library": "已在品牌库" in name,
        "validation_report": validation
    }
    return json.dumps(ctx, ensure_ascii=False, indent=2)


# ======================================================================
# 新版结构化上下文构建
# ======================================================================

def build_structured_context(folder, validation, info=None):
    """构建传给 DeepSeek 的三部分结构化上下文：规则 + 材料 + 校验结果"""
    name = os.path.basename(folder)
    info = info or {}
    files = _get_all_files_recursive(folder)

    # 文件分类
    file_categories = {
        "质检报告": [], "商标证": [], "授权书": [], "入驻申请书": [],
        "货盘表": [], "生产许可证": [], "委托生产协议": [], "爱企查数据": [], "其他": [],
    }
    for f in files:
        fl = f.lower()
        if any(kw in fl for kw in ["质检", "检测报告", "检验报告", "测试报告", "quality"]):
            file_categories["质检报告"].append(f)
        elif any(kw in fl for kw in ["商标证", "商标注册证", "trademark", "shangbiao"]):
            file_categories["商标证"].append(f)
        elif any(kw in fl for kw in ["授权书", "授权", "shouquan", "authorization"]):
            file_categories["授权书"].append(f)
        elif any(kw in fl for kw in ["申请书", "入驻申请", "shenqing", "application"]):
            file_categories["入驻申请书"].append(f)
        elif f.endswith((".xlsx", ".xls")) or any(kw in fl for kw in ["货盘表", "登记表"]):
            file_categories["货盘表"].append(f)
        elif any(kw in fl for kw in ["许可", "3C", "CCC", "生产许可", "xuke", "认证"]):
            file_categories["生产许可证"].append(f)
        elif any(kw in fl for kw in ["委托", "生产协议", "加工", "weituo"]):
            file_categories["委托生产协议"].append(f)
        elif "爱企查" in f or "aiqicha" in fl:
            file_categories["爱企查数据"].append(f)
        elif f.endswith((".pdf", ".png", ".jpg", ".jpeg", ".xlsx", ".xls", ".docx", ".doc")):
            file_categories["其他"].append(f)

    # 字段摘要
    fields_data = load_fields_from_folder(folder)
    fields_summary = {}
    for key, data in fields_data.items():
        if not isinstance(data, dict):
            continue
        summary = {}
        doc_type = data.get("document_type", "")
        if doc_type:
            summary["document_type"] = doc_type
        for field in ["company_name", "registration_number", "trademark_registration_number",
                      "trademark_name", "trademark_status", "category", "address",
                      "authorization_start_date", "authorization_end_date",
                      "institution", "production_unit", "report_number", "test_standard",
                      "test_conclusion", "store_platform", "fans_count", "top3_total"]:
            val = data.get(field, {})
            if isinstance(val, dict) and val.get("found"):
                summary[field] = val.get("value", "")
            elif isinstance(val, (str, int, float)):
                summary[field] = str(val)
        if data.get("all_text"):
            summary["ocr_full_text"] = str(data["all_text"])
            summary["ocr_text_length"] = len(str(data["all_text"]))
        if summary:
            fields_summary[key] = summary

    materials = {
        "folder_name": name,
        "in_brand_library": info.get("in_library", "已在品牌库" in name),
        "review_type": info.get("type", "标准入驻"),
        "is_star_upgrade": info.get("is_star", False),
        "file_categories": file_categories,
        "total_files": len(files),
        "extracted_fields_summary": fields_summary,
    }

    # 校验结果摘要
    validation_summary = {
        "overall_result": validation.get("overall_result", ""),
        "fatal_count": validation.get("fatal_count", 0),
        "error_count": validation.get("error_count", 0),
        "warning_count": validation.get("warning_count", 0),
        "checks": [],
    }
    for c in validation.get("checks", []):
        cs = {"check": c.get("check", ""), "passed": c.get("passed", True), "severity": c.get("severity", "")}
        if c.get("hits"):
            cs["hits"] = [{"matched_name": h.get("matched_name", ""), "list": h.get("list", "")} for h in c["hits"]]
        if c.get("reports"):
            cs["reports"] = [{"file": r.get("file", ""), "institution": r.get("institution", ""),
                              "passed": r.get("passed", True), "missing": r.get("missing", [])} for r in c["reports"]]
        if c.get("missing_fatal"):
            cs["missing_fatal"] = c["missing_fatal"]
        if c.get("items"):
            cs["items"] = [{"name": it.get("name", ""), "status": it.get("status", ""), "severity": it.get("severity", "")} for it in c["items"]]
        for k in ("status", "required_license", "is_overseas"):
            if c.get(k) is not None:
                cs[k] = c[k]
        if c.get("need_agreement") is not None:
            cs["need_agreement"] = c["need_agreement"]
        validation_summary["checks"].append(cs)

    # Mark exemptions explicitly in rules for DeepSeek
    rules_with_exemptions = dict(SKILL_RULES)
    if info.get("in_library"):
        for req in rules_with_exemptions.get("material_requirements", []):
            if req.get("exempt_if") == "in_brand_library":
                req["_exempted"] = True
                req["_exempt_reason"] = "品牌已在品牌库，之前已提供，本次豁免审核 — 不需检查此材料"

    context = {
        "platform_rules": rules_with_exemptions,
        "available_materials": materials,
        "validation_results": validation_summary,
    }
    return json.dumps(context, ensure_ascii=False, indent=2)


# ======================================================================
# DeepSeek API
# ======================================================================

def call_deepseek(prompt, api_key, model=DEFAULT_MODEL, base_url=DEFAULT_BASE):
    data = json.dumps({"model": model, "messages": [
        {"role": "system", "content": SYSTEM_PROMPT_V1},
        {"role": "user", "content": prompt}
    ], "temperature": 0, "max_tokens": 4096}).encode("utf-8")
    req = Request(f"{base_url}/v1/chat/completions", data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {api_key}")
    try:
        resp = urlopen(req, timeout=180)
        return json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]
    except HTTPError as e:
        return f"[API ERROR {e.code}] {e.read().decode('utf-8', errors='replace')[:500]}"
    except URLError as e:
        return f"[NETWORK ERROR] {e.reason}"
    except Exception as e:
        return f"[ERROR] {e}"


def call_deepseek_structured(context, api_key, model=DEFAULT_MODEL, base_url=DEFAULT_BASE):
    data = json.dumps({
        "model": model, "messages": [
            {"role": "system", "content": SYSTEM_PROMPT_V2},
            {"role": "user", "content": context}
        ], "temperature": 0.1, "max_tokens": 16384,
    }).encode("utf-8")
    req = Request(f"{base_url}/v1/chat/completions", data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {api_key}")
    try:
        resp = urlopen(req, timeout=180)
        raw = json.loads(resp.read().decode("utf-8"))["choices"][0]["message"]["content"]
    except HTTPError as e:
        return {"error": f"API HTTP {e.code}"}
    except URLError as e:
        return {"error": f"Network error: {e.reason}"}
    except Exception as e:
        return {"error": str(e)}
    return _parse_json_response(raw)


def _parse_json_response(raw):
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r'^```(?:json)?\s*\n?', '', cleaned)
        cleaned = re.sub(r'\n?```\s*$', '', cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    try:
        return json.loads(re.sub(r',\s*([}\]])', r'\1', cleaned))
    except json.JSONDecodeError:
        pass
    try:
        i = cleaned.find('{')
        if i >= 0:
            d = 0
            for j in range(i, len(cleaned)):
                if cleaned[j] == '{': d += 1
                elif cleaned[j] == '}':
                    d -= 1
                    if d == 0: return json.loads(cleaned[i:j+1])
    except:
        pass
    return {"error": "JSON parse failed", "raw": raw[:1000]}


# ======================================================================
# Build local analysis from validation JSON (fallback)
# ======================================================================

def build_local_analysis(folder, validation, info):
    """Build analysis dict from validation_report.json without DeepSeek"""
    name = os.path.basename(folder)
    info = info or {}
    in_library = info.get("in_library", "已在品牌库" in name)
    is_star = info.get("is_star", False)
    files = _get_all_files_recursive(folder)

    def find_check(kw):
        for c in validation.get("checks", []):
            if kw in c.get("check", ""): return c
        return {}

    material_check = find_check("资料完整性")
    trademark_check = find_check("商标状态")
    blacklist_check = find_check("黑名单筛查")
    quality_check = find_check("质检报告合规")
    date_check = find_check("授权日期合规")
    entity_check = find_check("实体一致性")
    production_check = find_check("委托生产协议")
    license_check = find_check("许可证匹配")
    fivestar_check = find_check("五星资质")
    overseas_check = find_check("境外授权链")

    fatal_count = validation.get("fatal_count", 0)
    error_count = validation.get("error_count", 0)

    if fatal_count > 0: vs = "FATAL"
    elif error_count > 0: vs = "REJECT"
    else: vs = "PASS"

    # Compute exempt names early for filtering
    _exempt_from_check = {it["name"] for it in material_check.get("items", []) if it.get("status") in ("EXEMPT", "N/A")}
    reasons = []
    if material_check.get("missing_fatal"):
        for m in material_check["missing_fatal"]:
            if m not in _exempt_from_check:
                reasons.append(f"缺少必须材料: {m}")
    for c in validation.get("checks", []):
        if not c.get("passed", True):
            if c.get("hits"):
                for h in c["hits"]: reasons.append(f"黑名单命中: {h.get('matched_name','')}")
            elif c.get("reports"):
                for r in c["reports"]:
                    if not r.get("passed"): reasons.append(f"质检不合规: {r.get('file','')}")
            else:
                detail = str(c.get("details", ""))[:120]
                if detail and "pass" not in detail.lower(): reasons.append(f"{c.get('check','')}: {detail}")

    material_items = []
    for item in material_check.get("items", []):
        material_items.append({
            "id": item.get("id", 0), "name": item.get("name", ""),
            "status": item.get("status", "?"), "file_found": item.get("file"),
            "note": item.get("note", ""),
        })

    missing_names = [it["name"] for it in material_items if it["status"] == "MISSING"]
    ok_names = [it["name"] for it in material_items if it["status"] == "OK"]
    exempt_names = [it["name"] for it in material_items if it["status"] in ("EXEMPT", "N/A")]

    gap_parts = []
    if in_library:
        gap_parts.append("该品牌已在品牌库，以下材料豁免审核（之前已提供过）:")
        for it in material_items:
            if it["status"] == "EXEMPT":
                gap_parts.append(f"  - {it['name']}（{it.get('note','已在品牌库豁免')}）")
    if missing_names:
        real_missing = [n for n in missing_names if n not in exempt_names]
        if real_missing:
            gap_parts.append(f"缺少必须材料: {'、'.join(real_missing)}。")
    if ok_names: gap_parts.append(f"已提供: {'、'.join(ok_names)}。")
    if exempt_names and not in_library: gap_parts.append(f"豁免/不适用: {'、'.join(exempt_names)}。")
    auth_files = [f for f in files if any(kw in f.lower() for kw in ["授权书", "authorization"])]
    if not auth_files and "授权书（一级授权）" not in exempt_names and not in_library:
        gap_parts.append("未找到授权书，这是必须材料!")
    gap_analysis = "\n".join(gap_parts) if gap_parts else "资料基本齐全。"

    quality_reports = []
    for r in quality_check.get("reports", []):
        chk = r.get("checks", {})
        sc = r.get("standard_check", {})
        quality_reports.append({
            "file": r.get("file", ""), "institution": r.get("institution", ""),
            "product": r.get("product", ""),
            "test_standard": ", ".join(sc.get("found", [])) if sc.get("found") else "",
            "cma_cnas": chk.get("CMA/CNAS", False), "qr_link": chk.get("二维码/链接", False),
            "gb_qb": chk.get("GB/QB标准", False), "conclusion_ok": chk.get("结论合格", False),
            "standard_match": sc.get("matched", None), "issues": r.get("missing", []),
        })

    return {
        "verdict": {"status": vs, "summary": "通过" if vs == "PASS" else ("致命驳回" if vs == "FATAL" else "需补充"),
                     "reasons": reasons if reasons else ["无"]},
        "material_analysis": {"items": material_items, "has_fatal_missing": len(missing_names) > 0, "gap_analysis": gap_analysis},
        "document_checks": {
            "authorization_date": {"compliant": date_check.get("passed", True), "end_date": "", "issue": ""},
            "overseas_chain": {"applicable": overseas_check.get("is_overseas", False), "complete": overseas_check.get("passed", True),
                               "has_transfer_rights": None, "issues": []},
            "trademark_consistency": {"consistent": trademark_check.get("passed", True), "issues": []},
            "entity_consistency": {"consistent": entity_check.get("passed", True), "issues": []},
        },
        "quality_reports": quality_reports,
        "blacklist_check": {"hit": not blacklist_check.get("passed", True),
                            "matched_institution": blacklist_check.get("extracted_institution")},
        "license_check": {"product": license_check.get("product", ""), "category": license_check.get("category", ""),
                          "required": license_check.get("required_license", ""),
                          "provided": license_check.get("required_license", "") in ("不需要",)},
        "production_agreement": {
            "needed": production_check.get("need_agreement", False),
            "provided": any("委托" in f or "生产协议" in f or "weituo" in f.lower() for f in files),
            "production_unit": production_check.get("production_unit", ""),
            "consignor_unit": production_check.get("consignor_unit", ""),
            "units_differ": production_check.get("units_differ", False),
            "data_source": production_check.get("data_source", ""),
        },
        "five_star": {"applicable": is_star, "platform": fivestar_check.get("platform", ""),
                      "fans": fivestar_check.get("fans_count") or 0,
                      "top3_total": fivestar_check.get("top3_total") or 0, "compliant": fivestar_check.get("passed", True)},
        "certificate_expiry": [],
        "risk_assessment": {"level": "CRITICAL" if fatal_count > 0 else ("HIGH" if error_count > 0 else "LOW"),
                            "summary": f"fatal={fatal_count} error={error_count}"},
        "next_steps": (["补充缺失材料"] if missing_names else ["提交经理复审"] if vs == "PASS" else ["联系品牌方"]),
    }


# ======================================================================
# Merge helpers
# ======================================================================

def _merge_quality_reports(ds_reports, local_reports):
    """用本地boolean检测值补充DeepSeek报告中null的字段"""
    local_by_file = {}
    for r in local_reports:
        fn = r.get("file", "")
        local_by_file[fn] = r
    for r in ds_reports:
        fn = r.get("file", "")
        local_r = local_by_file.get(fn, {})
        bool_fields = ["cma_cnas", "qr_link", "gb_qb", "conclusion_ok", "standard_match"]
        for field in bool_fields:
            if r.get(field) is None and local_r.get(field) is not None:
                r[field] = local_r[field]
        # Also merge institution if missing
        if not r.get("institution") and local_r.get("institution"):
            r["institution"] = local_r["institution"]


# ======================================================================
# HTML Report Renderer
# ======================================================================

def render_html_report(analysis, info, today=None):
    """Render analysis JSON into professional HTML report"""
    if today is None:
        today = datetime.now().strftime("%Y-%m-%d")

    brand = info.get("brand", "Unknown")
    platform = info.get("platform", "")
    review_type = info.get("type", "标准入驻")
    in_library = info.get("in_library", False)

    verdict = analysis.get("verdict", {})
    vs = verdict.get("status", "UNKNOWN")

    if vs == "PASS": vc, vi, vl = "pass", "&#10004;", "审核通过"
    elif vs == "FATAL": vc, vi, vl = "fatal", "&#128308;", "致命问题 · 直接驳回"
    else: vc, vi, vl = "reject", "&#10060;", "驳回 · 需补充后重审"

    reasons = verdict.get("reasons", [])
    summary = verdict.get("summary", "")

    material = analysis.get("material_analysis", {})
    gap_analysis = material.get("gap_analysis", "")
    material_items = material.get("items", [])

    doc_checks = analysis.get("document_checks", {})
    quality_reports = analysis.get("quality_reports", [])
    blacklist = analysis.get("blacklist_check", {})
    license_check = analysis.get("license_check", {})
    prod_agreement = analysis.get("production_agreement", {})
    five_star = analysis.get("five_star", {})
    expiry_list = analysis.get("certificate_expiry", [])
    risk = analysis.get("risk_assessment", {})
    next_steps = analysis.get("next_steps", [])

    auth_date = doc_checks.get("authorization_date", {})
    overseas = doc_checks.get("overseas_chain", {})
    trademark_c = doc_checks.get("trademark_consistency", {})
    entity_c = doc_checks.get("entity_consistency", {})

    total_items = len(material_items)
    ok_count = sum(1 for it in material_items if it.get("status") == "OK")
    missing_count = sum(1 for it in material_items if it.get("status") == "MISSING")
    q_total = len(quality_reports)
    q_passed = sum(1 for r in quality_reports if r.get("cma_cnas") and r.get("qr_link") and r.get("gb_qb") and r.get("conclusion_ok"))

    def _yn(v):
        if v is True: return '<span class="tag-ok">&#10004; 是</span>'
        if v is False: return '<span class="tag-no">&#10060; 否</span>'
        if v is None: return '<span class="tag-wn">未检测</span>'
        return str(v)

    def _sb(s):
        m = {"OK": '<span class="tag-ok">&#10004; 已提供</span>',
             "MISSING": '<span class="tag-no">&#10060; 缺失</span>',
             "EXEMPT": '<span class="tag-wn">&#9889; 豁免</span>',
             "N/A": '<span class="tag-wn">&mdash; 不适用</span>'}
        return m.get(s, s)

    def _rb(level):
        m = {"LOW": '<span class="risk-low">&#128994; 低风险</span>',
             "MEDIUM": '<span class="risk-med">&#128993; 中风险</span>',
             "HIGH": '<span class="risk-high">&#128992; 高风险</span>',
             "CRITICAL": '<span class="risk-critical">&#128308; 严重风险</span>'}
        return m.get(level, level)

    H = []
    H.append(f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{brand} - {platform} 审核报告</title>
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:"PingFang SC","Microsoft YaHei","Helvetica Neue",sans-serif;background:#f0f2f5;color:#1e293b;line-height:1.7}}
.report{{max-width:1100px;margin:0 auto;padding:24px}}
.header{{background:linear-gradient(135deg,#0f172a 0%,#1e3a5f 50%,#1a56db 100%);color:#fff;padding:40px 36px 32px;border-radius:16px 16px 0 0;text-align:center}}
.header h1{{font-size:28px;font-weight:700;margin-bottom:6px}}
.header .subtitle{{opacity:.85;font-size:15px;margin-bottom:16px}}
.header .meta-row{{display:flex;justify-content:center;gap:24px;font-size:13px;opacity:.7;flex-wrap:wrap}}
.verdict-badge{{display:inline-block;padding:12px 36px;border-radius:30px;font-weight:700;font-size:22px;letter-spacing:1px;margin-top:8px}}
.verdict-badge.pass{{background:linear-gradient(135deg,#059669,#10b981);color:#fff;box-shadow:0 4px 20px rgba(5,150,105,.4)}}
.verdict-badge.reject{{background:linear-gradient(135deg,#d97706,#f59e0b);color:#fff;box-shadow:0 4px 20px rgba(217,119,6,.4)}}
.verdict-badge.fatal{{background:linear-gradient(135deg,#b91c1c,#dc2626);color:#fff;box-shadow:0 4px 20px rgba(185,28,28,.4)}}
.stats-row{{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;padding:24px 36px;background:#fff;border-bottom:1px solid #e2e8f0}}
.stat-card{{text-align:center;padding:16px 12px;border-radius:12px;background:#f8fafc}}
.stat-card .num{{font-size:32px;font-weight:800;line-height:1.2}}
.stat-card .label{{font-size:12px;color:#64748b;margin-top:4px;text-transform:uppercase;letter-spacing:.5px}}
.stat-card.total .num{{color:#1a56db}}
.stat-card.pass .num{{color:#059669}}
.stat-card.fatal .num{{color:#dc2626}}
.stat-card.warn .num{{color:#d97706}}
.section{{background:#fff;padding:28px 36px;border-bottom:1px solid #e2e8f0}}
.section:last-of-type{{border-radius:0 0 16px 16px;border-bottom:none}}
.section h2{{font-size:18px;color:#0f172a;margin-bottom:18px;padding-bottom:10px;border-bottom:2px solid #e2e8f0;display:flex;align-items:center;gap:10px}}
.section h3{{font-size:15px;color:#334155;margin:16px 0 10px}}
table{{width:100%;border-collapse:collapse;margin:10px 0;font-size:14px}}
th{{background:#f1f5f9;color:#334155;padding:10px 14px;text-align:left;font-weight:600;font-size:13px;border-bottom:2px solid #e2e8f0}}
td{{padding:10px 14px;border-bottom:1px solid #f1f5f9}}
tr:hover td{{background:#f8fafc}}
.tag-ok{{display:inline-block;padding:3px 12px;border-radius:4px;font-size:12px;font-weight:600;background:#d1fae5;color:#065f46}}
.tag-no{{display:inline-block;padding:3px 12px;border-radius:4px;font-size:12px;font-weight:600;background:#fee2e2;color:#991b1b}}
.tag-wn{{display:inline-block;padding:3px 12px;border-radius:4px;font-size:12px;font-weight:600;background:#fef3c7;color:#92400e}}
.info-card{{background:#f8fafc;border-left:4px solid #1a56db;padding:14px 18px;margin:12px 0;border-radius:4px;font-size:14px}}
.info-card.warn{{border-left-color:#d97706;background:#fffbeb}}
.info-card.danger{{border-left-color:#dc2626;background:#fef2f2}}
.info-card.success{{border-left-color:#059669;background:#ecfdf5}}
.gap-analysis{{background:linear-gradient(135deg,#eff6ff,#dbeafe);border:1px solid #93c5fd;border-radius:12px;padding:20px 24px;margin:16px 0;font-size:15px;line-height:1.8}}
.gap-analysis .ga-title{{font-weight:700;color:#1e40af;font-size:16px;margin-bottom:8px}}
.risk-low{{color:#059669;font-weight:700}}.risk-med{{color:#d97706;font-weight:700}}
.risk-high{{color:#ea580c;font-weight:700}}.risk-critical{{color:#dc2626;font-weight:700}}
.reason-list{{list-style:none;padding:0}}
.reason-list li{{padding:8px 14px;margin:6px 0;background:#fef2f2;border-left:3px solid #dc2626;border-radius:4px;font-size:14px}}
.steps-list{{list-style:none;padding:0}}
.steps-list li{{padding:10px 16px;margin:6px 0;background:#f0f9ff;border-left:3px solid #1a56db;border-radius:4px;font-size:14px;display:flex;align-items:center;gap:8px}}
.steps-list li::before{{content:'\\2192';color:#1a56db;font-weight:700}}
.footer{{text-align:center;padding:20px;color:#94a3b8;font-size:12px}}
@media print{{body{{background:#fff;font-size:12px}}.report{{max-width:100%;padding:0}}.header{{padding:20px;border-radius:0}}.section{{padding:14px 20px;break-inside:avoid}}}}
@media(max-width:768px){{.stats-row{{grid-template-columns:repeat(2,1fr)}}.header h1{{font-size:22px}}.section{{padding:18px 16px}}}}
</style></head><body><div class="report">
<div class="header">
  <h1>{brand} &mdash; {platform} 审核报告</h1>
  <div class="subtitle">{summary}</div>
  <div class="verdict-badge {vc}">{vi} {vl}</div>
  <div class="meta-row">
    <span>&#128203; {review_type}</span>
    <span>{'&#127991; 品牌库' if in_library else '&#127381; 新入驻'}</span>
    <span>&#128197; {today}</span>
  </div>
</div>
<div class="stats-row">
  <div class="stat-card total"><div class="num">{total_items}</div><div class="label">资料检查项</div></div>
  <div class="stat-card pass"><div class="num">{ok_count}</div><div class="label">已提供</div></div>
  <div class="stat-card fatal"><div class="num">{missing_count}</div><div class="label">缺失</div></div>
  <div class="stat-card warn"><div class="num">{q_passed}/{q_total}</div><div class="label">质检通过</div></div>
</div>
''')

    # Reasons
    if reasons and reasons != ["无"]:
        H.append('<div class="section"><h2>&#128683; 驳回原因</h2><ul class="reason-list">')
        for r in reasons: H.append(f'<li>{r}</li>')
        H.append('</ul></div>')

    # Material completeness
    H.append('<div class="section"><h2>&#128203; 资料完整性检查</h2>')
    if material_items:
        H.append('<table><tr><th>#</th><th>材料名称</th><th>状态</th><th>文件名</th><th>备注</th></tr>')
        for it in material_items:
            fn = it.get("file_found","") or "&mdash;"
            H.append(f'<tr><td>{it.get("id","")}</td><td><b>{it.get("name","")}</b></td><td>{_sb(it.get("status",""))}</td><td>{fn}</td><td>{it.get("note","")}</td></tr>')
        H.append('</table>')
    H.append('</div>')

    # Gap analysis
    if gap_analysis:
        H.append(f'<div class="section"><h2>&#128269; AI 智能缺口分析</h2><div class="gap-analysis"><div class="ga-title">&#128221; 分析结果</div>{gap_analysis}</div></div>')

    # Quality reports
    if quality_reports:
        H.append('<div class="section"><h2>&#128300; 质检报告核验</h2>')
        for r in quality_reports:
            issues = r.get("issues", [])
            cc = "success" if r.get("cma_cnas") and r.get("qr_link") and r.get("gb_qb") and r.get("conclusion_ok") else "danger"
            H.append(f'<div class="info-card {cc}"><b>&#128196; {r.get("file","")}</b>')
            inst = r.get("institution","")
            if inst and inst != "未识别":
                H.append(f' &mdash; 检测机构: {inst}')
            H.append('<br>')
            H.append(f'CMA/CNAS: {_yn(r.get("cma_cnas"))} | 二维码/链接: {_yn(r.get("qr_link"))} | 国标: {_yn(r.get("gb_qb"))} | 结论: {_yn(r.get("conclusion_ok"))}')
            if r.get("standard_match") is not None:
                H.append(f' | 标准匹配: {_yn(r.get("standard_match"))}')
            # Show OCR extracted fields with data sources
            ocr_fields = []
            if r.get("product"): ocr_fields.append(f'产品名称: {r["product"]}')
            if r.get("test_standard"): ocr_fields.append(f'检测标准: {r["test_standard"]}')
            if ocr_fields:
                H.append(f'<br><small style="color:#64748b">&#128269; OCR: {", ".join(ocr_fields)}（来源: {r.get("file","")}）</small>')
            if issues:
                H.append(f'<br><b style="color:#dc2626">&#9888; 问题: {", ".join(issues)}</b>')
            H.append('</div>')
        H.append('</div>')

    # Blacklist
    bl_hit = blacklist.get("hit", False)
    H.append(f'<div class="section"><h2>&#128680; 黑名单筛查</h2><div class="info-card {"danger" if bl_hit else "success"}"><b>{"&#10060; 命中!" if bl_hit else "&#10004; 通过"}</b>')
    if bl_hit: H.append(f'<br>{blacklist.get("matched_institution","")}')
    H.append('</div></div>')

    # License
    H.append('<div class="section"><h2>&#128220; 许可证匹配</h2><table><tr><th>产品</th><th>品类</th><th>所需许可证</th><th>已提供</th></tr>')
    H.append(f'<tr><td>{license_check.get("product","?")}</td><td>{license_check.get("category","&mdash;")}</td><td>{license_check.get("required","&mdash;")}</td><td>{_yn(license_check.get("provided"))}</td></tr></table></div>')

    # Auth date + overseas
    H.append('<div class="section"><h2>&#128197; 授权日期 &amp; 授权链</h2>')
    ad_ok = auth_date.get("compliant")
    H.append(f'<div class="info-card {"success" if ad_ok else "danger"}"><b>授权日期合规:</b> {_yn(ad_ok)}')
    if auth_date.get("issue"): H.append(f'<br>{auth_date.get("issue")}')
    H.append('</div>')
    if overseas.get("applicable"):
        H.append(f'<div class="info-card {"success" if overseas.get("complete") else "danger"}"><b>境外授权链:</b> 完整: {_yn(overseas.get("complete"))} | 转授权: {_yn(overseas.get("has_transfer_rights"))}</div>')
    H.append('</div>')

    # Content verification
    H.append('<div class="section"><h2>&#10004; 内容核验</h2><table><tr><th>核验项</th><th>结果</th></tr>')
    H.append(f'<tr><td>商标一致性</td><td>{_yn(trademark_c.get("consistent"))}</td></tr>')
    H.append(f'<tr><td>公司名/注册号一致性</td><td>{_yn(entity_c.get("consistent"))}</td></tr></table></div>')

    # Production agreement
    H.append('<div class="section"><h2>&#127981; 委托生产协议</h2>')
    consignor = prod_agreement.get("consignor_unit", "")
    producer = prod_agreement.get("production_unit", "")
    units_differ = prod_agreement.get("units_differ", False)
    data_src = prod_agreement.get("data_source", "")

    H.append('<table><tr><th>项目</th><th>值</th><th>数据来源</th></tr>')
    if consignor:
        H.append(f'<tr><td>委托单位</td><td><b>{consignor}</b></td><td>{data_src or "OCR提取"}</td></tr>')
    if producer:
        H.append(f'<tr><td>生产单位</td><td><b>{producer}</b></td><td>{data_src or "OCR提取"}</td></tr>')
    H.append(f'<tr><td>委托 vs 生产 对比</td><td>{"&#10060; 不一致" if units_differ else ("&#10004; 一致/自有" if consignor else "生产单位: " + producer)}</td><td>OCR提取</td></tr>')
    H.append(f'<tr><td>是否需要协议</td><td>{_yn(prod_agreement.get("needed"))}</td><td>平台规则</td></tr>')
    H.append(f'<tr><td>协议文件是否已提供</td><td>{_yn(prod_agreement.get("provided"))}</td><td>文件夹扫描</td></tr>')
    H.append('</table>')

    if units_differ and not prod_agreement.get("provided"):
        H.append(f'<div class="info-card danger"><b>&#9888; 致命问题:</b> 委托单位与生产单位不一致（第三方生产），但未提供委托生产协议。<br>委托单位: {consignor} | 生产单位: {producer}</div>')
    elif units_differ and prod_agreement.get("provided"):
        H.append('<div class="info-card success">委托单位与生产单位不一致，但已提供委托生产协议。</div>')
    H.append('</div>')

    # Five star
    if five_star.get("applicable"):
        fs = five_star
        H.append('<div class="section"><h2>&#11088; 五星资质评估</h2><table><tr><th>平台</th><th>粉丝数</th><th>TOP3合计</th><th>达标</th></tr>')
        H.append(f'<tr><td>{fs.get("platform","&mdash;")}</td><td>{fs.get("fans",0):,}</td><td>{fs.get("top3_total",0):,}</td><td>{_yn(fs.get("compliant"))}</td></tr></table></div>')

    # Risk + next steps
    H.append(f'<div class="section"><h2>&#128202; 综合风险评估</h2><div class="info-card"><b>风险等级:</b> {_rb(risk.get("level","LOW"))}<br>{risk.get("summary","")}</div>')
    if next_steps:
        H.append('<h3>&#128204; 下一步</h3><ul class="steps-list">')
        for s in next_steps: H.append(f'<li>{s}</li>')
        H.append('</ul>')
    H.append('</div>')

    H.append(f'<div class="footer">brand-entry-review v5.4 | DeepSeek AI | {today}<br>本报告由AI自动生成，仅供内部审核参考</div>')
    H.append('</div></body></html>')
    return '\n'.join(H)


def main():
    parser = argparse.ArgumentParser(description="DeepSeek v5.4")
    parser.add_argument("folder"); parser.add_argument("--json", "-j", default=None)
    parser.add_argument("--model", "-m", default=DEFAULT_MODEL)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--output", "-o", default=None)
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--format", default="html", choices=["html", "markdown"])
    parser.add_argument("--brand", default=None); parser.add_argument("--platform", default=None)
    args = parser.parse_args()
    api_key = args.api_key or os.environ.get("DEEPSEEK_API_KEY") or DEFAULT_KEY
    folder = os.path.abspath(args.folder)
    validation = load_validation(folder, args.json)
    if "error" in validation: print(f"Error: {validation['error']}"); sys.exit(1)
    name = os.path.basename(folder); parts = name.split("-")
    brand = args.brand or (parts[0] if len(parts) > 0 else name)
    platform = args.platform or (parts[1] if len(parts) > 1 else "")
    in_library = "已在品牌库" in name; is_star = "升星" in name or "shengxing" in name.lower()
    review_type = "升星" if is_star else ("入驻（品牌库）" if in_library else "标准入驻")
    info = {"brand": brand, "platform": platform, "in_library": in_library, "is_star": is_star, "type": review_type}
    today = datetime.now().strftime("%Y-%m-%d")
    if args.format == "markdown":
        ctx = build_context_v1(folder, validation)
        if args.dry_run:
            try: print(ctx)
            except: print(ctx.encode('ascii', errors='replace').decode('ascii'))
            return
        report = call_deepseek(ctx, api_key, args.model)
        out = args.output or os.path.join(folder, f"{brand}-{platform}-审核报告-{today}.md")
        with open(out, "w", encoding="utf-8") as f: f.write(report)
        print(f"Report: {out}"); return
    ctx = build_structured_context(folder, validation, info)
    if args.dry_run:
        try: print(ctx)
        except: print(ctx.encode('ascii', errors='replace').decode('ascii'))
        return
    print("Calling DeepSeek...")
    analysis = call_deepseek_structured(ctx, api_key, args.model)
    if "error" in analysis:
        print(f"Fallback to local: {analysis['error'][:100]}")
        analysis = build_local_analysis(folder, validation, info)
    else:
        local = build_local_analysis(folder, validation, info)
        # Merge ALL critical fields from local (local boolean checks are more reliable than DeepSeek)
        merge_keys = [
            "verdict", "material_analysis",
            "quality_reports", "document_checks",
            "blacklist_check", "license_check",
            "production_agreement", "five_star",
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

        # FORCE local EXEMPT/N/A status — these are deterministic, DeepSeek cannot override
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
    out = args.output or os.path.join(folder, f"{brand}-{platform}-审核报告-{today}.html")
    with open(out, "w", encoding="utf-8") as f: f.write(html)
    print(f"Report ({analysis.get('verdict',{}).get('status','?')}): {out}")

if __name__ == "__main__": main()
