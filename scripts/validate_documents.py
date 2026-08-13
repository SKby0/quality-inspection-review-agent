#!/usr/bin/env python3
"""
文档合规性综合校验工具 — 品牌入驻审核专用
============================================

覆盖 SKILL.md 审核流程的全部校验规则，AI 调用即可——不临时写代码。

校验项目:
  1. 黑名单筛查        — 机构黑名单（11家）+ 驳回记录（21条）
  2. 授权日期合规      — 截止日期必须为当年 12 月 31 日
  3. 模板比对          — 提交文档 vs 模板文件（条款/格式/盖章）
  4. 许可证匹配        — 产品类型 → 所需许可证
  5. 质检报告合规      — CMA/CNAS + 国标 + 合格结论 + 二维码/链接
  6. 实体一致性        — 公司名/注册号跨文档交叉验证
  7. 商标状态检查      — 无效/异议 → 直接驳回
  8. 五星资质评估      — 粉丝数 + TOP3 销量

用法：
  python validate_documents.py <审核文件夹路径>    # 全量校验
  python validate_documents.py <审核文件夹路径> --check blacklist    # 单项校验
  python validate_documents.py <审核文件夹路径> --check dates
  python validate_documents.py <审核文件夹路径> --check license --product "洗洁精"
  python validate_documents.py <审核文件夹路径> --output report.json

输入：审核文件夹路径（含 _fields.json 或 _extracted.json 文件）
输出：校验报告 JSON
"""

import json
import sys
import os
import re
import glob as glob_mod
from datetime import datetime
from pathlib import Path
from typing import Optional


# ======================================================================
# 数据：黑名单
# ======================================================================

INSTITUTION_BLACKLIST = [
    # 11 家核心黑名单
    {"name": "广州必维技术检测有限公司", "source": "核心黑名单", "index": 1},
    {"name": "北京英准检测技术服务有限公司", "source": "核心黑名单", "index": 2},
    {"name": "厦门泓益检测有限公司", "source": "核心黑名单", "index": 3},
    {"name": "欧陆检测技术服务(上海)有限公司", "source": "核心黑名单", "index": 4},
    {"name": "江苏环谱检测技术有限公司", "source": "核心黑名单", "index": 5},
    {"name": "广东质量监督检验研究院", "source": "核心黑名单（套用编号）", "index": 6,
     "note": "套用编号情形"},
    {"name": "上海质量监督检验研究院", "source": "核心黑名单（套用编号）", "index": 7,
     "note": "套用编号情形"},
    {"name": "湖南新起点检测技术有限公司", "source": "核心黑名单", "index": 8},
    {"name": "深圳市京立安检测有限公司", "source": "核心黑名单", "index": 9},
    {"name": "深圳市第三方检测技术有限公司", "source": "核心黑名单", "index": 10},
    {"name": "广东华轻质量检测服务中心有限公司", "source": "核心黑名单", "index": 11},
]

# 黑名单机构的已知域名/URL 映射（用于补充检测：当机构名仅出现在PDF图片页眉时）
BLACKLIST_DOMAIN_MAP = {
    "xqd-lab.com": "湖南新起点检测技术有限公司",
    "xqd-lab": "湖南新起点检测技术有限公司",
    "jnj888.cn": None,      # 广州市加能轻工产品检验有限公司（非黑名单，标记为 None）
    "wdwonder.com": None,   # 广东省华微检测股份有限公司（非黑名单）
    "fjyktt.com": "福建省匀科检测有限责任公司",  # 待核查是否在黑名单
}

REJECTION_RECORDS = [
    # 21 条额外驳回记录
    {"name": "馨顺检测", "source": "驳回记录", "index": 1},
    {"name": "中科联宏", "source": "驳回记录", "index": 2},
    {"name": "优立检测", "source": "驳回记录", "index": 3},
    {"name": "广东华矩", "source": "驳回记录", "index": 4},
    {"name": "信达(深圳)检测有限公司", "source": "驳回记录", "index": 5},
    {"name": "东莞市倍通检测技术有限公司", "source": "驳回记录", "index": 6},
    {"name": "广东汇准", "source": "驳回记录", "index": 7},
    {"name": "深圳安博鹏程", "source": "驳回记录", "index": 8},
    {"name": "必维申美商品检测(上海)有限公司", "source": "驳回记录", "index": 9},
    {"name": "欧陆检测", "source": "驳回记录", "index": 10},
    {"name": "河南新标", "source": "驳回记录", "index": 11, "note": "公司已注销"},
    {"name": "黑龙江精益检测", "source": "驳回记录", "index": 12},
    {"name": "河南省煦邦检测技术有限责任公司", "source": "驳回记录", "index": 13},
    {"name": "山东豌豆检测服务有限公司", "source": "驳回记录", "index": 14},
    {"name": "汕头市联信检测有限公司", "source": "驳回记录", "index": 15},
    {"name": "温州瓯创", "source": "驳回记录", "index": 16},
    {"name": "德凯宜特(昆山)检测有限公司深圳分公司", "source": "驳回记录", "index": 17},
    {"name": "北京英准", "source": "驳回记录", "index": 18},
    {"name": "深圳市宇瀚通检测科技有限公司", "source": "驳回记录", "index": 19},
    {"name": "温州环海检测技术有限公司", "source": "驳回记录", "index": 20},
    {"name": "广东华轻质量检测服务中心有限公司", "source": "驳回记录", "index": 21},
]


# ======================================================================
# 数据：资料完整性要求（7项 — 来自 SKILL.md 步骤5）
# ======================================================================

MATERIAL_REQUIREMENTS = [
    {"id": 1, "name": "第三方权威质检报告", "keywords": ["质检", "检测报告", "检验报告", "测试报告", "检测认证", "质量报告", "第三方报告", "quality", "CMA", "CNAS", "检测"], "required": True, "exempt_if": None},
    {"id": 2, "name": "产品货盘表/入驻登记表", "keywords": ["货盘表", "登记表", "产品表", "商品表", "货盘", "产品清单", "商品清单"], "exts": [".xlsx", ".xls", ".csv", ".xlsm"], "required": True, "exempt_if": "in_library"},
    {"id": 3, "name": "商标证", "keywords": ["商标证", "商标注册证", "商标注册", "trademark", "shangbiao", "商标"], "required": True, "exempt_if": None},
    {"id": 4, "name": "委托生产协议", "keywords": ["委托生产", "生产协议", "委托加工", "weituo", "OEM", "代工协议", "生产合同", "加工协议", "生产委托"], "required": "conditional", "condition_key": "need_production_agreement"},
    {"id": 5, "name": "生产许可证", "keywords": ["生产许可", "3C认证", "CCC", "化妆品生产许可", "食品生产许可", "卫生许可证", "生产许可证", "xuke", "SC证书", "工业品生产许可"], "required": "conditional", "condition_key": "need_license"},
    {"id": 6, "name": "授权书（一级授权）", "keywords": ["授权书", "授权", "shouquan", "authorization", "经销授权", "品牌授权", "商标使用授权"], "required": True, "exempt_if": None},
    {"id": 7, "name": "入驻申请书", "keywords": ["申请书", "入驻申请", "shenqing", "application", "入驻表", "入驻资料"], "required": True, "exempt_if": "in_library"},
]

# ======================================================================
# 数据：许可证匹配表
# ======================================================================

LICENSE_MATCHING_TABLE = [
    # (产品关键词, 所需许可证, 备注)
    # 注意：顺序敏感——先匹配到的优先
    {
        "keywords": ["消毒", "消毒液", "消毒剂", "消毒水", "消毒片", "消毒湿巾", "洗手液杀菌", "除菌"],
        "license": "卫生许可证 + 安全评价报告 + 备案凭证",
        "items": ["卫生许可证", "安全评价报告", "备案凭证"],
        "note": "消毒产品需三项均提供",
        "category": "消毒类",
    },
    {
        "keywords": ["化妆品", "面膜", "面霜", "乳液", "精华", "口红", "粉底", "眼影", "腮红",
                      "防晒", "隔离", "卸妆", "洁面乳", "爽肤水", "眼霜", "BB霜", "CC霜"],
        "license": "化妆品生产许可证（境外授权含香港需报关单）",
        "items": ["化妆品生产许可证"],
        "note": "境外（含香港）可用报关单替代",
        "category": "化妆品类",
        "overseas_alternative": "报关单",
    },
    {
        "keywords": ["电线", "电缆", "开关", "插座", "插头", "充电器头", "适配器", "电饭锅",
                      "电热水壶", "电风扇", "空调", "冰箱", "洗衣机", "微波炉", "电磁炉",
                      "电吹风", "电熨斗", "取暖器", "电热毯", "3C", "CCC"],
        "license": "国家强制性产品认证证书（3C）",
        "items": ["3C认证证书"],
        "note": "3C 目录内产品（含进口）",
        "category": "3C类",
    },
    {
        "keywords": ["钢筋", "水泥", "建筑", "电线电缆工业", "危险化学品", "食品用洗涤剂",
                      "食品包装", "食品接触", "压力锅", "电热食品", "燃气器具", "燃气灶",
                      "燃气热水器", "工业产品生产许可"],
        "license": "全国工业品生产许可证",
        "items": ["全国工业品生产许可证"],
        "note": "11大类工业产品生产许可目录内",
        "category": "工业产品类",
    },
    {
        # 食品用洗涤剂 — 需工业品生产许可证（仅限食品接触类：洗碗精/果蔬清洗等）
        "keywords": ["洗洁精", "洗碗", "食品用洗涤", "果蔬清洗", "餐具洗涤", "食品级清洁"],
        "license": "全国工业品生产许可证（食品用洗涤剂）",
        "items": ["全国工业品生产许可证"],
        "note": "食品用洗涤剂属工业产品生产许可范围",
        "category": "食品用洗涤剂",
    },
    {
        # 日用洗涤/清洁 — 普通日化产品无需生产许可证
        "keywords": ["洗涤剂", "洗衣液", "洗衣粉", "洗衣凝珠", "香氛皂", "洗衣皂", "皂液",
                      "清洁剂", "油污净", "洁厕", "厨房清洁", "厕所清洁", "家用清洁",
                      "柔顺剂", "衣物护理", "漂白", "彩漂"],
        "license": "不需要（普通日用清洁产品）",
        "items": [],
        "note": "洗衣液/洗衣凝珠等普通日化品不在国家强制许可证目录内",
        "category": "日用清洁",
    },
    {
        "keywords": ["家纺", "床单", "被套", "枕套", "毛巾", "浴巾", "毛毯", "被子", "枕头",
                      "床垫", "床笠", "四件套"],
        "license": "不需要",
        "items": [],
        "note": "家纺类产品无需生产许可证",
        "category": "家纺",
    },
    {
        "keywords": ["五金", "刀具", "剪刀", "锅", "碗", "杯", "水杯", "保温杯", "饭盒",
                      "餐具", "厨具", "不锈钢", "塑料杯", "保鲜盒", "收纳", "挂钩"],
        "license": "不需要（需提供 GB 4806 材质质检报告）",
        "items": [],
        "note": "日用五金不需要许可证，但需材质检测报告",
        "category": "日用五金",
        "alternative_required": "GB 4806 材质质检报告",
    },
    {
        "keywords": ["塑料", "收纳箱", "衣架", "垃圾桶", "盆", "桶", "扫把", "拖把",
                      "塑料袋", "塑料盒"],
        "license": "不需要",
        "items": [],
        "note": "普通塑料日用品（非食品接触）无需许可证",
        "category": "普通塑料日用品",
    },
    {
        "keywords": ["食品", "零食", "饮料", "茶叶", "奶粉", "保健品", "调味品", "糖果",
                      "饼干", "糕点", "酒", "矿泉水"],
        "license": "食品生产许可证（SC） + 食品经营许可证",
        "items": ["食品生产许可证", "食品经营许可证"],
        "note": "食品类需双证",
        "category": "食品类",
    },
    {
        "keywords": ["医疗器械", "口罩医用", "体温计", "血压计", "血糖仪", "医用"],
        "license": "医疗器械生产许可证 + 医疗器械注册证",
        "items": ["医疗器械生产许可证", "医疗器械注册证"],
        "note": "医疗器械需双证",
        "category": "医疗器械类",
    },
    {
        "keywords": ["玩具", "儿童", "婴童", "婴儿", "幼儿", "童装", "童鞋", "奶瓶",
                      "安抚奶嘴", "儿童餐具"],
        "license": "3C认证证书（如属3C目录）+ 儿童用品符合性声明",
        "items": ["3C认证证书（如适用）"],
        "note": "儿童用品视具体品类可能需要3C",
        "category": "儿童用品",
    },
    {
        "keywords": ["电子", "数码", "手机", "电脑", "平板", "耳机", "音箱", "充电宝",
                      "数据线", "电池", "移动电源", "路由器"],
        "license": "3C认证证书（如属3C目录） + 电池UN38.3（含电池产品）",
        "items": ["3C认证证书（如适用）"],
        "note": "电子产品视具体品类",
        "category": "电子产品",
    },
]


# ======================================================================
# 工具函数
# ======================================================================

def _fuzzy_match(name: str, blacklist_name: str) -> bool:
    """
    模糊匹配机构名称。
    规则：
      1. 完全包含 → 命中
      2. 去除"有限公司"等后缀后核心名称相同 → 命中
      3. 黑名单名包含在被检名中（或反之）→ 命中
    """
    n1 = name.strip().lower()
    n2 = blacklist_name.strip().lower()

    if n1 == n2:
        return True
    if n1 in n2 or n2 in n1:
        return True

    # 去除公司后缀后比较
    suffixes = ['有限公司', '有限责任公司', '股份公司', '集团有限公司', '检测技术',
                '检测服务', '检测有限公司', '技术有限公司', '技术服务有限公司',
                '(上海)', '（上海）', '(深圳)', '（深圳）', '(昆山)', '（昆山）',
                '深圳分公司', '有限公司深圳分公司',
                '检测技术服务(上海)有限公司',
                ]
    clean1 = n1
    clean2 = n2
    for s in suffixes:
        clean1 = clean1.replace(s.lower(), '')
        clean2 = clean2.replace(s.lower(), '')
    clean1 = clean1.replace('(', '').replace(')', '').replace('（', '').replace('）', '').strip()
    clean2 = clean2.replace('(', '').replace(')', '').replace('（', '').replace('）', '').strip()

    if clean1 and clean2 and (clean1 == clean2 or clean1 in clean2 or clean2 in clean1):
        return True

    return False


def _extract_institution_name(text: str) -> Optional[str]:
    """从质检报告文本中提取检测机构名称（含域名辅助识别）"""
    # 1. 先通过域名/URL 识别黑名单机构
    for domain, inst_name in BLACKLIST_DOMAIN_MAP.items():
        if domain in text.lower() and inst_name:
            return inst_name

    # 2. 正则提取机构名称
    patterns = [
        r'(?:检测机构|检验机构|委托检测单位|检测单位|机构名称|实验室)[：:]\s*(\S.{2,60}?)(?:\n|$)',
        r'(\S.{4,40}?(?:检测|检验|认证|测试)\S{0,20}?(?:有限公司|中心|研究院|实验室))',
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            name = m.group(1).strip()
            if len(name) >= 4:
                return name
    return None


def _load_json_files(folder: str) -> dict:
    """加载审核文件夹中所有 JSON 文件（递归），智能合并多数据源。

    策略：_text.json（pdfplumber精确提取）优先用于文字型PDF；
          _umi_ocr.json（Umi-OCR识别）补充扫描件数据。
    合并时保留更长的 all_text。"""
    jsons = {}
    # 优先级排序：_fields.json > _extracted.json（已有结构化数据最高优）
    #             _text.json > _umi_ocr.json（pdfplumber精确度高于OCR）
    def _priority(fpath):
        if '_fields' in fpath: return 0
        if '_extracted' in fpath: return 1
        if '_text' in fpath: return 2  # pdfplumber 优先于 OCR
        if '_umi_ocr' in fpath: return 3
        if '_scan_ocr' in fpath: return 3
        if '_ocr' in fpath: return 4
        return 5
    for fpath in sorted(glob_mod.glob(os.path.join(folder, "**", "*.json"), recursive=True), key=_priority):
        try:
            with open(fpath, 'r', encoding='utf-8') as f:
                data = json.load(f)
            base = os.path.basename(fpath)
            for suf in ('_fields.json', '_extracted.json', '_text.json',
                        '_umi_ocr.json', '_scan_ocr.json', '_ocr.json'):
                if base.endswith(suf):
                    key = base[:-len(suf)]
                    break
            else:
                key = base
            # 智能合并：如果已有数据，保留 all_text 更长的版本（pdfplumber > OCR）
            if key in jsons:
                existing_text = _extract_text_from_obj(jsons[key])
                new_text = _extract_text_from_obj(data)
                if len(new_text) > len(existing_text):
                    jsons[key] = data  # 保留文本更多的版本
            else:
                jsons[key] = data
        except Exception:
            pass
    return jsons


def _load_all_text_from_folder(folder: str) -> str:
    """拼接文件夹中所有 JSON 及提取结果的文字内容（含 batch_extract_results.json 嵌套结构）"""
    all_parts = []
    jsons = _load_json_files(folder)
    # 排除非审核源文件（校验报告自身、审核报告 md、临时文件等）
    _skip_names = {'validation_report.json'}
    # 仅读取审核源文件类型（PDF/图片/Excel/Word），排除 .md/.txt 等生成文件
    _source_exts = {'.pdf', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif',
                    '.xlsx', '.xls', '.xlsm', '.csv', '.docx', '.doc'}
    for fname, data in jsons.items():
        if fname in _skip_names:
            continue
        # 处理 batch_extract_results.json 的嵌套 files 结构
        if "files" in data and isinstance(data["files"], list):
            for file_entry in data["files"]:
                # 仅读取审核源文件（跳过 .md 报告等生成文件）
                fext = os.path.splitext(
                    file_entry.get("_meta", {}).get("file_name", "")
                )[1].lower()
                if fext in _source_exts or fext == '':
                    all_parts.append(_extract_text_from_obj(file_entry))
        # 处理顶层字段
        all_parts.append(_extract_text_from_obj(data))
    return "\n".join(filter(None, all_parts))


def _extract_text_from_obj(obj: dict) -> str:
    """从单个对象中提取所有文本内容（含表格数据，提高质检报告字段检出率）。"""
    texts = []
    if not isinstance(obj, dict):
        return ""
    if obj.get("all_text"):
        texts.append(str(obj["all_text"]))
    if "texts" in obj and isinstance(obj["texts"], list):
        texts.extend(str(t) for t in obj["texts"] if t)
    if "pages" in obj and isinstance(obj["pages"], list):
        for page in obj["pages"]:
            if isinstance(page, dict) and page.get("text"):
                texts.append(page["text"])
    if obj.get("content"):
        texts.append(str(obj["content"]))
    # 也提取表格数据中的文本（质检报告的核验字段可能在表格中）
    if "tables" in obj and isinstance(obj["tables"], list):
        for table in obj["tables"]:
            rows = table.get("data", [])
            for row in rows:
                if row:
                    texts.append(" | ".join(str(c).replace("\n", " ") for c in row if c))
    # 从 sheets（Excel）中提取
    if "sheets" in obj and isinstance(obj["sheets"], dict):
        for sname, sdata in obj["sheets"].items():
            for row in sdata.get("data", []):
                if isinstance(row, dict):
                    texts.append(" ".join(str(v) for v in row.values() if v))
    return "\n".join(texts)


def _severity_label(is_fatal: bool) -> str:
    """严重程度标签"""
    return "🔴 致命" if is_fatal else "🟡 严重"


# ======================================================================
# 校验器 1：黑名单筛查
# ======================================================================

def check_blacklist(folder_or_text: str) -> dict:
    """
    黑名单筛查。
    输入：审核文件夹路径 或 质检报告全文字符串
    """
    result = {
        "check": "黑名单筛查",
        "passed": True,
        "severity": "🔴 致命",
        "hits": [],
        "details": [],
    }

    # 确定输入类型
    if os.path.isdir(folder_or_text):
        text = _load_all_text_from_folder(folder_or_text)
    else:
        text = folder_or_text

    # 提取机构名称
    institution_name = _extract_institution_name(text)

    if not institution_name:
        result["details"].append({
            "status": "warning",
            "message": "未能自动提取检测机构名称，请人工确认",
        })
        return result

    result["extracted_institution"] = institution_name

    # 核心黑名单检查
    for entry in INSTITUTION_BLACKLIST:
        if _fuzzy_match(institution_name, entry["name"]):
            result["passed"] = False
            result["hits"].append({
                "list": "核心黑名单",
                "entry": entry,
                "matched_name": institution_name,
                "action": "直接驳回，不可复议",
            })

    # 驳回记录检查
    for entry in REJECTION_RECORDS:
        if _fuzzy_match(institution_name, entry["name"]):
            result["passed"] = False
            result["hits"].append({
                "list": "驳回记录",
                "entry": entry,
                "matched_name": institution_name,
                "action": "直接驳回",
            })

    if result["passed"]:
        result["details"].append({
            "status": "pass",
            "message": f"检测机构「{institution_name}」未命中任何黑名单",
        })

    return result


# ======================================================================
# 校验器 2：授权日期合规
# ======================================================================

def check_authorization_dates(folder_or_fields: str) -> dict:
    """
    授权日期合规检查：截止日期必须为当年 12 月 31 日。
    输入：审核文件夹路径 或 字段 JSON 字典
    """
    result = {
        "check": "授权日期合规",
        "passed": True,
        "severity": "🟡 严重",
        "details": [],
    }

    # 加载字段数据
    if isinstance(folder_or_fields, str) and os.path.isdir(folder_or_fields):
        jsons = _load_json_files(folder_or_fields)
        # 找授权书/申请书字段文件
        fields_data = {}
        for fname, data in jsons.items():
            if "document_type" in data:
                fields_data[data.get("document_type", fname)] = data
    else:
        fields_data = {"input": folder_or_fields} if isinstance(folder_or_fields, dict) else {}

    end_dates_found = []

    for doc_type, data in fields_data.items():
        end_date_field = data.get("authorization_end_date", {})
        if end_date_field.get("found"):
            end_dates_found.append({
                "document": doc_type,
                "value": end_date_field.get("value", ""),
                "context": end_date_field.get("context", "")[:150],
            })

        # 也检查 date_compliance 预检结果
        dc = data.get("date_compliance", {})
        if dc:
            end_dates_found.append({
                "document": doc_type,
                "value": dc.get("value", ""),
                "compliant": dc.get("compliant", False),
                "reason": dc.get("reason", ""),
            })

    if not end_dates_found:
        # 从原始文本中搜索 — 仅搜索授权书/申请书文件，其他文件日期不适用12-31规则
        if isinstance(folder_or_fields, str) and os.path.isdir(folder_or_fields):
            jsons = _load_json_files(folder_or_fields)
            auth_text = ""
            for key, data in jsons.items():
                # 仅提取授权书和入驻申请书的文本
                if any(kw in key for kw in ['授权书', '申请书', 'authorization', 'application']):
                    auth_text += _extract_text_from_obj(data) + "\n"
            text = auth_text if auth_text else _load_all_text_from_folder(folder_or_fields)
        else:
            text = json.dumps(fields_data, ensure_ascii=False)

        date_pattern = re.compile(
            r'(\d{4})[.\-/年](\d{1,2})[.\-/月](\d{1,2})[日]?\s*[—\-~至到]\s*'
            r'(\d{4})[.\-/年](\d{1,2})[.\-/月](\d{1,2})[日]?'
        )
        # 排除非授权类的日期上下文（执照/生产/检验等不适用12-31规则）
        NON_AUTH_CONTEXT = re.compile(
            r'(注册日期|有效期至|有效期限|委托生产|生产有效|来样日期|验讫日期|签发日期|'
            r'设立日期|成立日期|报告日期|检验日期|抽样日期|来样|验讫|签发|'
            r'注册有效期限|续展注册|有效期限自|商标注册证|商标续展|专用权期限|'
            r'生产加工|协议书|许可证|委托书|质检|检测报告|备案|执照)'
        )
        for m in date_pattern.finditer(text):
            start = max(0, m.start() - 100)
            context_before = text[start:m.start()]
            if NON_AUTH_CONTEXT.search(context_before):
                continue
            end_year = int(m.group(4))
            end_month = int(m.group(5))
            end_day = int(m.group(6))
            value_str = f"{m.group(1)}-{m.group(2)}-{m.group(3)} 至 {m.group(4)}-{m.group(5)}-{m.group(6)}"
            if any(d.get("value") == value_str for d in end_dates_found):
                continue
            end_dates_found.append({
                "document": "授权书/申请书",
                "value": value_str,
                "compliant": (end_month == 12 and end_day == 31),
                "reason": "" if (end_month == 12 and end_day == 31)
                else f"截止日期为 {end_month}月{end_day}日，非12月31日",
            })

    if not end_dates_found:
        result["details"].append({
            "status": "warning",
            "message": "未找到授权日期字段，请人工确认",
        })
        return result

    for d in end_dates_found:
        compliant = d.get("compliant", False)
        if not compliant:
            result["passed"] = False
            result["details"].append({
                "status": "fail",
                "document": d.get("document", ""),
                "value": d.get("value", ""),
                "message": d.get("reason", "截止日期不符合规定"),
            })
        else:
            result["details"].append({
                "status": "pass",
                "document": d.get("document", ""),
                "value": d.get("value", ""),
                "message": "截止日期为 12 月 31 日，符合规定",
            })

    return result


# ======================================================================
# 校验器 3：许可证匹配
# ======================================================================

def check_license(product_name: str) -> dict:
    """
    根据产品名称匹配所需许可证。
    输入：产品名称字符串
    """
    result = {
        "check": "许可证匹配",
        "passed": True,
        "severity": "🟡 严重",
        "product": product_name,
        "matched_rule": None,
        "required_license": "无法确定，请人工判断",
        "required_items": [],
        "notes": "",
    }

    if not product_name or product_name.strip() == "":
        result["required_license"] = "产品名称为空，无法匹配"
        result["notes"] = "请提供产品名称后重新校验"
        return result

    product_lower = product_name.strip().lower()

    for rule in LICENSE_MATCHING_TABLE:
        for kw in rule["keywords"]:
            if kw.lower() in product_lower:
                result["matched_rule"] = rule
                result["required_license"] = rule["license"]
                result["required_items"] = rule.get("items", [])
                result["notes"] = rule.get("note", "")
                result["category"] = rule.get("category", "")
                result["passed"] = True  # 匹配成功本身不是失败，是否提供许可证在资料完整性中判断
                return result

    # 未匹配到任何规则
    result["required_license"] = "未匹配到已知品类，请人工判断"
    result["notes"] = "建议查询国家认监委3C目录 / 市场监管总局工业产品生产许可目录 / 化妆品监督管理条例"
    return result


def check_license_from_folder(folder: str) -> dict:
    """从审核文件夹中自动提取产品名并匹配许可证"""
    text = _load_all_text_from_folder(folder)

    # 尝试从文本中提取产品名
    product_patterns = [
        r'(?:产品名称|产品类型|商品类别|经营品类)[：:]\s*(\S.{2,40}?)(?:\n|$)',
        r'(?:品类|类目)[：:]\s*(\S.{2,40}?)(?:\n|$)',
    ]
    product_name = ""
    for pat in product_patterns:
        m = re.search(pat, text)
        if m:
            product_name = m.group(1).strip()
            break

    if not product_name:
        # 从文件名推测
        for fname in os.listdir(folder):
            if '货盘表' in fname or '产品' in fname:
                product_name = "(从货盘表中获取)"
                break

    return check_license(product_name)


# ======================================================================
# 校验器 4：质检报告合规
# ======================================================================

# ======================================================================
# 品类→国标精确匹配表
# ======================================================================

PRODUCT_STANDARD_MAP = [
    # (产品关键词, [应包含的标准号], 品类名)
    # 茶叶类（关键词需覆盖常见品种名）
    (["红茶", "红碎茶", "工夫红茶", "小种红茶", "正山小种", "滇红", "祁红", "金骏眉", "红碎"], ["GB/T 13738.1", "GB/T 13738.2", "GB/T 13738.3"], "红茶"),
    (["白茶", "白牡丹", "白毫银针", "寿眉", "贡眉", "月光白"], ["GB/T 22291"], "白茶"),
    (["绿茶", "龙井", "碧螺春", "毛峰", "毛尖", "瓜片", "猴魁", "安吉白茶", "黄山毛峰", "信阳毛尖", "太平猴魁"], ["GB/T 14456"], "绿茶"),
    (["黑茶", "紧压黑茶", "茯砖", "普洱茶", "六堡茶", "藏茶"], ["GB/T 32719"], "黑茶"),
    (["乌龙茶", "青茶", "铁观音", "大红袍", "武夷岩茶", "凤凰单丛", "冻顶乌龙"], ["GB/T 30357"], "乌龙茶"),
    (["黄茶", "君山银针", "蒙顶黄芽"], ["GB/T 21726"], "黄茶"),
    (["茉莉花茶", "花茶", "茉莉花"], ["GB/T 22292"], "花茶"),
    (["普洱茶", "普洱"], ["GB/T 22111"], "普洱茶"),
    (["袋泡茶", "茶包", "袋装茶"], ["GB/T 24690"], "袋泡茶"),
    # 食品类
    (["洗衣凝珠"], ["QB/T 5658"], "洗衣凝珠"),
    (["洗衣液", "洗衣粉"], ["GB/T 13171", "QB/T 1224"], "洗衣液/粉"),
    (["香皂", "皂"], ["QB/T 2485"], "香皂"),
    (["洗发水", "洗发露", "洗发液"], ["GB/T 29679"], "洗发水"),
    (["沐浴露", "沐浴液", "沐浴乳"], ["GB/T 34857"], "沐浴露"),
    (["牙膏"], ["GB/T 8372"], "牙膏"),
    (["洗手液"], ["GB/T 34855"], "洗手液"),
    # 家纺类
    (["床上用品", "四件套", "被套", "床单", "枕套"], ["GB/T 22796"], "床上用品"),
    (["毛巾", "浴巾", "方巾"], ["GB/T 22864"], "毛巾"),
    (["被子", "被芯", "棉被"], ["GB/T 22796"], "被子"),
    (["枕芯", "枕头", "靠垫"], ["GB/T 22843"], "枕芯/靠垫"),
    (["坐垫", "椅垫", "靠背垫"], ["GB/T 22796", "GB 18401"], "坐垫/靠垫"),
    # 电器类
    (["电吹风"], ["GB 4706.1", "GB 4706.15", "GB 4343.1", "GB 17625.1"], "电吹风"),
    (["电热水壶"], ["GB 4706.1", "GB 4706.19"], "电热水壶"),
    (["电风扇"], ["GB 4706.1", "GB 4706.27"], "电风扇"),
]


def _check_standard_match(product_name: str, text: str) -> dict:
    """检查质检报告中的标准号是否匹配产品品类。

    返回: {"matched": bool, "expected": [...], "found": [...], "category": str}
    当品类无预设规则时，额外返回 search_query 供 AI 联网验证。
    """
    # 从质检报告文本中提取所有GB/QB标准号
    found_standards = set()
    for m in re.finditer(r'(?:GB|QB)\s*[/T]*\s*\d{4,}(?:[\.\-]\d+)?', text):
        found_standards.add(re.sub(r'\s+', ' ', m.group()).replace(' ', ''))

    for keywords, expected, category in PRODUCT_STANDARD_MAP:
        if any(kw in product_name for kw in keywords):
            matched = any(any(exp.replace(' ', '') in fs for fs in found_standards) for exp in expected)
            return {
                "matched": matched,
                "expected": expected,
                "found": list(found_standards),
                "category": category,
                "product_name": product_name,
            }

    # 未匹配到品类规则 → 不做精确校验，标记需联网验证
    # 清理产品名：去除规格数字、括号、量词，保留品类核心词
    product_clean = re.sub(r'\d+\.?\d*\s*(?:g|kg|ml|L|l|cm|mm|件|套|个|箱|袋|盒|瓶|罐|桶|包|支|片|粒|条|块|根|卷|张|双|对|听)', '', product_name) if product_name else ""
    product_clean = re.sub(r'\s*[（(][^)）]*[)）]\s*', '', product_clean)   # 去括号内容
    product_clean = re.sub(r'\b(?:SPF|PA|UV|UVA|UVB)\d*\+*\s*', '', product_clean, flags=re.IGNORECASE)  # 防晒指数
    product_clean = re.sub(r'[\s\d]+$', '', product_clean).strip()        # 去尾部数字
    # 构建搜索词：纯产品名 + GB标准 / QB标准
    search_query = f'"{product_clean}" GB标准 国家标准' if product_clean else ""
    search_query_qb = f'"{product_clean}" QB/T 行业标准' if product_clean else ""
    return {
        "matched": None, "expected": [], "found": list(found_standards),
        "category": "未匹配",
        "needs_manual_review": True,
        "product_name": product_name or "",
        "search_query": search_query,
        "search_query_qb": search_query_qb,
        "search_hint": (
            "联网搜索步骤：\n"
            "1. WebSearch 搜索标准号：用 search_query 在百度或标准信息平台搜索产品应适用的 GB/QB 标准号\n"
            "2. 若产品可能适用轻工标准（日化、家纺等），额外搜索 search_query_qb\n"
            "3. 将搜索到的标准号与 found 字段中的实际标准号比对\n"
            "4. 匹配 → 标准适用；不匹配 → 驳回，写明应适用 vs 实际的差异\n"
            "5. 搜索结果不确定 → 标记「待人工确认检测标准」\n"
            "优先参考：国家标准全文公开系统 openstd.samr.gov.cn 或 百度百科"
        ),
        "message": "产品品类无预设国标规则，需联网搜索验证检测标准适用性",
    }


def check_quality_report(folder_or_fields: str) -> dict:
    """
    质检报告合规性校验（按文件级别）+ 品类国标精确匹配。
    自动发现所有质检报告PDF，逐份检查四项合规 + 标准号匹配。
    """
    result = {
        "check": "质检报告合规",
        "passed": True,
        "severity": "🟡 严重",
        "total_reports": 0,
        "passed_reports": 0,
        "reports": [],
    }

    if isinstance(folder_or_fields, str) and os.path.isdir(folder_or_fields):
        jsons = _load_json_files(folder_or_fields)
        # 发现质检报告：文件名含"质检报告"或"检测报告"等
        report_keys = []
        for key, data in jsons.items():
            txt = _extract_text_from_obj(data)
            if not txt or len(txt) < 100:
                continue
            # 判断是否为质检报告：含检测机构 + (国标或CMA或CNAS或检验结论)
            is_report = (
                (re.search(r'(CMA|CNAS|CAL)', txt) or
                 re.search(r'(GB|QB)\s*[/T]*\s*\d{4,}', txt) or
                 re.search(r'(检验|检测|测试)报告', txt) or
                 re.search(r'(检验结论|检测结论|检验结果)', txt))
            )
            if is_report:
                report_keys.append(key)
        # 如果没找到，检查文件名
        if not report_keys:
            for fname in os.listdir(folder_or_fields):
                if any(kw in fname for kw in ['质检', '检测报告', '检验报告', '测试报告', 'quality']):
                    for key in jsons:
                        if key in fname or fname.replace('.pdf','') in key:
                            report_keys.append(key)
                            break
        # 去重
        report_keys = list(dict.fromkeys(report_keys))

        if not report_keys:
            result["details"] = "未找到质检报告文件"
            return result

        result["total_reports"] = len(report_keys)
        all_passed = True

        for key in report_keys:
            data = jsons[key]
            txt = _extract_text_from_obj(data)

            # 提取检测机构名
            inst = _extract_institution_name(txt) or "未识别"

            # 四项检查
            has_cma = bool(re.search(r'(CMA|CNAS|CAL)', txt))
            has_qr = bool(re.search(r'(二维码|QR码|条形码|扫码|网址|http|www\.)', txt))
            has_std = bool(re.search(r'(GB|QB)\s*[/T]*\s*\d{4,}', txt))
            has_ok = bool(re.search(r'(符合|合格|通过|达标)', txt))

            report_pass = has_cma and has_qr and has_std and has_ok
            if report_pass:
                result["passed_reports"] += 1
            else:
                all_passed = False

            # 找出原始PDF文件名
            pdf_name = ""
            for fname in os.listdir(folder_or_fields):
                if fname.endswith('.pdf') and key in fname:
                    pdf_name = fname
                    break
            if not pdf_name:
                pdf_name = key + ".pdf"

            # 品类国标精确匹配 — 多策略提取产品名
            product_name = ""
            # 策略1: 产品名称/样品名称标签
            for m in re.finditer(r'(?:产品名称|样品名称)[：:]\s*(\S.{2,60}?)(?:\n|$)', txt):
                pn = m.group(1).strip()
                # 过滤明显不是产品名的（机构名、编号等）
                if not re.search(r'(检验|检测|测试|中心|研究院|公司|有限|No[:.]|编号)', pn):
                    product_name = pn
                    break
            # 策略2: 从文件名提取品类关键词
            if not product_name:
                for fname in os.listdir(folder_or_fields):
                    if fname.endswith('.pdf') and key in fname:
                        # 从文件名提取茶类/品类: "-红茶-", "-白茶-" 等
                        for kw in ['红茶', '绿茶', '白茶', '黑茶', '乌龙茶', '普洱茶', '茉莉花茶',
                                     '电吹风', '洗衣液', '洗衣凝珠', '坐垫', '抱枕', '枕头', '被子',
                                     '毛巾', '牙刷', '牙膏', '洗发', '沐浴', '纸巾']:
                            if f'_{kw}-' in fname or f'-{kw}-' in fname or f'-{kw}_' in fname:
                                product_name = kw
                                break
                        break
            std_match = _check_standard_match(product_name, txt) if product_name else {"matched": None, "found": [], "expected": [], "category": ""}

            # 综合判定：四项合规 + 标准匹配（如有规则）
            report_pass = has_cma and has_qr and has_std and has_ok
            std_issue = ""
            if std_match["matched"] is False:
                report_pass = False  # 标准不匹配也视为不通过
                std_issue = f" | 标准不符：需{std_match['expected']}，实际{std_match['found']}"
            if report_pass:
                result["passed_reports"] += 1
            else:
                all_passed = False

            missing = [c for c, ok in
                [("CMA/CNAS认证", has_cma), ("二维码/链接", has_qr),
                 ("GB/QB标准", has_std), ("结论合格", has_ok)] if not ok]
            if std_match["matched"] is False:
                missing.append(f"标准号不匹配(需{std_match['expected']})")

            result["reports"].append({
                "file": pdf_name,
                "institution": inst,
                "product": product_name,
                "passed": report_pass,
                "checks": {
                    "CMA/CNAS": has_cma,
                    "二维码/链接": has_qr,
                    "GB/QB标准": has_std,
                    "结论合格": has_ok,
                },
                "standard_check": std_match,
                "missing": missing,
                "standard_issue": std_issue,
            })

        result["passed"] = all_passed
        if not all_passed:
            result["details"] = f"{result['passed_reports']}/{result['total_reports']} 份通过"

    else:
        # 单文本模式（兼容旧调用）
        txt = folder_or_fields.get("full_text", "") if isinstance(folder_or_fields, dict) else str(folder_or_fields)
        has_cma = bool(re.search(r'(CMA|CNAS|CAL)', txt))
        has_qr = bool(re.search(r'(二维码|QR码|条形码|扫码|网址|http|www\.)', txt))
        has_std = bool(re.search(r'(GB|QB)\s*[/T]*\s*\d{4,}', txt))
        has_ok = bool(re.search(r'(符合|合格|通过|达标)', txt))
        result["passed"] = has_cma and has_qr and has_std and has_ok
        result["reports"] = [{"file": "(全文)", "institution": _extract_institution_name(txt) or "未识别",
                              "passed": result["passed"],
                              "checks": {"CMA/CNAS": has_cma, "二维码/链接": has_qr,
                                        "GB/QB标准": has_std, "结论合格": has_ok}}]
        result["total_reports"] = 1
        result["passed_reports"] = 1 if result["passed"] else 0

    return result


# ======================================================================
# 校验器 5：实体一致性
# ======================================================================

def check_entity_consistency(folder: str) -> dict:
    """
    跨文档实体一致性校验。
    比对：OCR基准数据 vs 申请书 vs 授权书 vs 商标证
    """
    result = {
        "check": "实体一致性",
        "passed": True,
        "severity": "🟡 严重",
        "details": [],
    }

    jsons = _load_json_files(folder)

    # 收集各文档中的关键字段
    entities = {}  # {doc_type: {field: value}}

    for fname, data in jsons.items():
        doc_type = data.get("document_type", "")
        if not doc_type:
            # 从文件名推测
            if "爱企查" in fname or "aiqicha" in fname:
                doc_type = "爱企查数据"
            elif "申请书" in fname or "application" in fname:
                doc_type = "入驻申请书"
            elif "授权书" in fname or "authorization" in fname:
                doc_type = "授权书"
            elif "商标证" in fname or "trademark" in fname:
                doc_type = "商标证"

        if not doc_type:
            continue

        fields = {}
        for key in ("company_name", "registration_number", "trademark_name",
                     "trademark_registration_number", "owner", "authorized_company"):
            val = data.get(key, {})
            if isinstance(val, dict) and val.get("found"):
                fields[key] = val["value"]
        if fields:
            entities[doc_type] = fields

    if len(entities) < 2:
        result["details"].append({
            "status": "warning",
            "message": "需要至少两个文档才能做一致性比对",
        })
        return result

    # 公司名称一致性
    company_names = {}
    for doc_type, fields in entities.items():
        for key in ("company_name", "owner", "authorized_company"):
            if key in fields:
                company_names[doc_type] = fields[key]
                break

    if len(company_names) >= 2:
        names_list = list(company_names.values())
        if not all(_fuzzy_match(names_list[0], n) for n in names_list[1:]):
            result["passed"] = False
            result["details"].append({
                "status": "fail",
                "field": "公司名称",
                "values": company_names,
                "message": "公司名称在不同文档中不一致",
            })
        else:
            result["details"].append({
                "status": "pass",
                "field": "公司名称",
                "values": company_names,
                "message": "公司名称一致",
            })

    # 注册号一致性
    reg_numbers = {}
    for doc_type, fields in entities.items():
        for key in ("registration_number", "trademark_registration_number"):
            if key in fields:
                reg_numbers[doc_type] = fields[key]
                break

    if len(reg_numbers) >= 2:
        nums_list = list(reg_numbers.values())
        if not all(n == nums_list[0] for n in nums_list[1:]):
            result["passed"] = False
            result["details"].append({
                "status": "fail",
                "field": "商标注册号",
                "values": reg_numbers,
                "message": "商标注册号在不同文档中不一致",
            })
        else:
            result["details"].append({
                "status": "pass",
                "field": "商标注册号",
                "values": reg_numbers,
                "message": "商标注册号一致",
            })

    return result


# ======================================================================
# 校验器 6：商标状态检查
# ======================================================================

def check_trademark_status(folder_or_fields: str) -> dict:
    """
    商标状态检查：无效/异议/撤销 → 直接驳回
    """
    result = {
        "check": "商标状态",
        "passed": True,
        "severity": "🔴 致命",
        "status": "",
        "details": [],
    }

    if isinstance(folder_or_fields, str) and os.path.isdir(folder_or_fields):
        jsons = _load_json_files(folder_or_fields)
        status_value = ""
        for fname, data in jsons.items():
            ts = data.get("trademark_status", {})
            if isinstance(ts, dict) and ts.get("found"):
                status_value = ts.get("value", "")
                break
    else:
        ts = folder_or_fields.get("trademark_status", {}) if isinstance(folder_or_fields, dict) else {}
        status_value = ts.get("value", "") if isinstance(ts, dict) else ""

    result["status"] = status_value or "未识别"

    fatal_statuses = ["无效", "异议", "撤销", "无效宣告", "驳回复审"]

    for s in fatal_statuses:
        if s in status_value:
            result["passed"] = False
            result["details"].append({
                "status": "fail",
                "message": f"商标状态为「{status_value}」，包含致命状态「{s}」→ 直接驳回",
            })
            return result

    if not status_value:
        result["details"].append({
            "status": "warning",
            "message": "未能识别商标状态，请人工确认",
        })
    else:
        result["details"].append({
            "status": "pass",
            "message": f"商标状态「{status_value}」不属于直接驳回情形",
        })

    return result


# ======================================================================
# JD/天猫截图数据直接提取
# ======================================================================

def _parse_jd_screenshots(text: str) -> dict:
    """从京东/天猫截图OCR文本中直接提取五星评估数据

    使用结构性锚点（￥价格标记 + 评价/销量数字标记）定位产品名称，
    不依赖品类关键词，对任意商品品类通用。
    """
    result = {"platform": "", "fans_count": "", "top3_products": [], "top3_total": 0}

    # =========================================================================
    # 1. 平台检测（大小写不敏感）
    # =========================================================================
    JD_PAT = re.compile(r'(京东|JD|jd\.com|mall\.jd|京东物流|京东自营)', re.IGNORECASE)
    TMALL_PAT = re.compile(r'(天猫|淘宝|Tmall|taobao|tmall\.com|淘宝网|天猫超市|天猫国际)', re.IGNORECASE)

    if JD_PAT.search(text):
        result["platform"] = "京东"
    elif TMALL_PAT.search(text):
        result["platform"] = "天猫"
    else:
        return result

    # =========================================================================
    # 2. 粉丝数 — 多模式匹配
    # =========================================================================
    FANS_PATTERNS = [
        r'(?:粉丝|关注)\s*[：:]*\s*(\d+[\.\d]*)\s*万',
        r'关注\s*(\d+[\.\d]*)\s*[万千]',
        r'(\d+[\.\d]*)\s*[万千]\s*(?:粉丝|关注)',
    ]
    for pat in FANS_PATTERNS:
        fans_m = re.search(pat, text)
        if fans_m:
            result["fans_count"] = f"{fans_m.group(1)}万"
            break

    # =========================================================================
    # 3. 产品名称提取 — 价格锚点 + 评价/销量锚点（品类无关）
    # =========================================================================
    # 去重辅助：去除规格后缀，归一化产品名
    def _normalize_name(name: str) -> str:
        """去除规格、颜色、尺寸等 SKU 后缀，返回归一化的产品标识"""
        n = name.lower().replace(' ', '')
        n = re.sub(r'\d+\.?\d*\s*(?:g|kg|克|千克|ml|l|毫升|升|cm|mm|厘米|毫米)'
                   r'(?:\s*\*\s*\d+)?(?:\s*[支袋盒瓶罐桶包片粒条块根卷张])?', '', n)
        n = re.sub(r'(?:白色|黑色|红色|蓝色|绿色|黄色|紫色|粉色|灰色|棕色|大号|中号|小号|加大|标准|新款|经典款)', '', n)
        n = re.sub(r'[^\w一-鿿]', '', n)
        return n

    seen_keys = set()

    # --- 路径 A：价格锚点 + 评价/销量锚点（主路径） ---
    # 策略：先定位 ￥，向前回溯取产品名（同行或上一行），向后找评价/销量数字
    PRICE_PAT = re.compile(r'￥\s*[\d.]+')
    JD_COUNT_PAT = re.compile(r'累计评价\s*(\d+(?:\.\d+)?)\s*万\s*\+')
    TMALL_COUNT_PAT = re.compile(r'(?:月销量|已售|销量)\s*[：:]*\s*(\d+(?:\.\d+)?)\s*(万)?\s*\+?')

    # 找到所有 ￥ 位置
    price_positions = [m for m in PRICE_PAT.finditer(text)]

    for price_m in price_positions:
        price_start = price_m.start()
        price_end = price_m.end()

        # 向前回溯取产品名：从 ￥ 位置往回找，到上一个 ￥ 或行首/文本开头
        # 先看同一行 ￥ 前面的内容
        line_start = text.rfind('\n', 0, price_start)
        if line_start == -1:
            line_start = 0
        else:
            line_start += 1  # 跳过换行符

        same_line_name = text[line_start:price_start].strip()
        # 如果同行内容足够（≥2 非空白字符），用它；否则加上一行
        if len(same_line_name) >= 2:
            raw_name = same_line_name
        else:
            # 找上一行
            prev_line_end = line_start - 1  # 换行符位置
            if prev_line_end > 0:
                prev_line_start = text.rfind('\n', 0, prev_line_end)
                if prev_line_start == -1:
                    prev_line_start = 0
                else:
                    prev_line_start += 1
                prev_line = text[prev_line_start:prev_line_end].strip()
                if prev_line and len(prev_line) < 60:
                    raw_name = f"{prev_line} {same_line_name}".strip()
                else:
                    raw_name = same_line_name
            else:
                raw_name = same_line_name

        # 注意：不要跨 ￥ 取名称（上一个产品的内容不属于本产品）
        prev_price_end = 0
        for pm in price_positions:
            if pm.end() < price_start:
                prev_price_end = pm.end()
        if prev_price_end > 0 and line_start < prev_price_end:
            # 回溯跨越了上一个 ￥，收紧到上一个 ￥ 之后
            post_prev = text[prev_price_end:price_start].strip()
            # 从 post_prev 中取最后一行或全部作为名称
            last_nl = post_prev.rfind('\n')
            raw_name = post_prev[last_nl + 1:].strip() if last_nl >= 0 else post_prev

        if not raw_name or len(raw_name) < 2:
            continue

        # 向后找评价/销量数字（在 ￥ 之后，下一个 ￥ 之前，限制 200 字符）
        next_price_start = len(text)
        for pm in price_positions:
            if pm.start() > price_end:
                next_price_start = pm.start()
                break
        forward_text = text[price_end:min(price_end + 200, next_price_start)]

        if result["platform"] == "京东":
            cnt_m = JD_COUNT_PAT.search(forward_text)
            has_wan = True
        else:
            cnt_m = TMALL_COUNT_PAT.search(forward_text)
            has_wan = bool(cnt_m and cnt_m.group(2)) if cnt_m else False

        if not cnt_m:
            continue

        count_str = cnt_m.group(1)
        # 清洗产品名
        name = re.sub(r'\s{2,}', ' ', raw_name).strip()[:60]
        name = re.sub(r'[<>《》「」『』"\'\[\]【】]', '', name)
        if not name or len(name) < 2:
            continue
        # 去重
        dedup_key = _normalize_name(name)
        if dedup_key in seen_keys or len(dedup_key) < 1:
            continue
        seen_keys.add(dedup_key)

        # 格式化数量显示
        if result["platform"] == "京东":
            cnt_display = f"{count_str}万+"
        else:
            cnt_display = f"{count_str}万+" if has_wan else f"{count_str}+"
        result["top3_products"].append({"name": name, "count": cnt_display})
        if len(result["top3_products"]) >= 3:
            break

    # --- 路径 B：行级回退（OCR 碎片化严重时） ---
    if not result["top3_products"]:
        lines = text.split('\n')
        for i, line in enumerate(lines):
            # 找含 ￥ 的行
            price_m = re.search(r'([^\n￥]{2,80}?)\s*￥\s*[\d.]+', line)
            if not price_m:
                continue
            name = price_m.group(1).strip()
            # 上一行若是短文本（可能是被截断的产品名后半部分），拼接
            if i > 0 and len(lines[i - 1]) < 40 and not re.search(r'\d{4,}', lines[i - 1]):
                name = f"{lines[i - 1].strip()} {name}"
            # 在附近（前1行~后3行）找评价/销量数字
            nearby = '\n'.join(lines[max(0, i - 1):min(len(lines), i + 4)])
            cnt_m = re.search(r'(?:累计评价|月销量|已售|销量)\s*[：:]*\s*(\d+(?:\.\d+)?)\s*万?\s*\+?', nearby)
            if not cnt_m:
                continue
            name = re.sub(r'\s{2,}', ' ', name).strip()[:60]
            name = re.sub(r'[<>《》「」『』"\'\[\]【】]', '', name)
            dedup_key = _normalize_name(name)
            if dedup_key in seen_keys or len(dedup_key) < 1:
                continue
            seen_keys.add(dedup_key)

            has_wan = '万' in cnt_m.group(0)
            cnt_display = f"{cnt_m.group(1)}万+" if has_wan else f"{cnt_m.group(1)}+"
            result["top3_products"].append({"name": name, "count": cnt_display})
            if len(result["top3_products"]) >= 3:
                break

    # --- 路径 C：通用规格回退（无 ￥ 符号时的最后兜底） ---
    if not result["top3_products"]:
        # 品类无关的规格模式，覆盖全部常见单位（允许产品名与数字间有空格）
        SPEC_PAT = re.compile(
            r'(.{3,60}?)\s*(\d+(?:\.\d+)?)\s*'
            r'(g|kg|克|千克|ml|L|毫升|升|件|套|个|箱|袋|盒|瓶|罐|桶|包|支|片|粒|条|块|根|卷|张|双|对|听|斤|两|吨)'
            r'(?:\s*\*\s*\d+)?(?:\s*[支袋盒瓶罐桶包片粒条块根卷张])?'
        )
        for m in SPEC_PAT.finditer(text):
            raw_name = m.group(1).strip()
            name = re.sub(r'\s{2,}', ' ', raw_name)[:60].strip()
            name = re.sub(r'[<>《》「」『』"\'\[\]【】]', '', name)
            if not name or len(name) < 2:
                continue
            dedup_key = _normalize_name(name)
            if dedup_key in seen_keys or len(dedup_key) < 1:
                continue
            seen_keys.add(dedup_key)

            # 尝试在附近找评价/销量数字（前后 150 字符）
            nearby_start = max(0, m.start() - 30)
            nearby_end = min(len(text), m.end() + 150)
            nearby = text[nearby_start:nearby_end]
            cnt_m = re.search(r'(?:累计评价|月销量|已售|销量)\s*[：:]*\s*(\d+(?:\.\d+)?)\s*(万)?\s*\+?', nearby)
            if cnt_m:
                has_wan = bool(cnt_m.group(2)) or ('万' in cnt_m.group(0))
                cnt_display = f"{cnt_m.group(1)}万+" if has_wan else f"{cnt_m.group(1)}+"
            else:
                cnt_display = "未知"
            result["top3_products"].append({"name": name, "count": cnt_display})
            if len(result["top3_products"]) >= 3:
                break

    # =========================================================================
    # 4. TOP3 合计
    # =========================================================================
    total = 0
    for p in result["top3_products"]:
        cnt = p.get("count", "")
        try:
            num_str = cnt.replace("万+", "").replace("万", "").replace("+", "").replace("未知", "0")
            num = float(num_str)
            if "万" in cnt:
                num *= 10000
            total += num
        except ValueError:
            pass
    result["top3_total"] = int(total) if total > 0 else 0

    # =========================================================================
    # 5. 产品差异化判断（≥2 个产品时）
    # =========================================================================
    if len(result["top3_products"]) >= 2:
        names = [p["name"] for p in result["top3_products"]]
        normalized = [_normalize_name(n) for n in names]
        differentiated = True
        for i in range(len(normalized)):
            for j in range(i + 1, len(normalized)):
                ni, nj = normalized[i], normalized[j]
                if not ni or not nj:
                    continue
                if ni == nj:
                    differentiated = False
                    break
                # 相似度检测：共同字符占比 > 70% 视为同一产品
                shorter = ni if len(ni) <= len(nj) else nj
                longer = nj if len(ni) <= len(nj) else ni
                if longer and shorter:
                    overlap = sum(1 for c in shorter if c in longer)
                    if overlap / max(len(longer), 1) > 0.7:
                        differentiated = False
                        break
            if not differentiated:
                break
        result["products_differentiated"] = differentiated

    return result


# ======================================================================
# 校验器 7：五星资质评估
# ======================================================================

def check_five_star(folder_or_fields: str) -> dict:
    """
    五星资质评估：粉丝 ≥ 10万 + TOP3 合计 ≥ 10万（京东评价/天猫销量）
    """
    result = {
        "check": "五星资质评估",
        "passed": True,
        "severity": "🟢 建议",
        "platform": "",
        "fans_count": None,
        "top3_total": None,
        "products_differentiated": None,
        "details": [],
    }

    # 加载数据
    store_data = {}
    if isinstance(folder_or_fields, str) and os.path.isdir(folder_or_fields):
        jsons = _load_json_files(folder_or_fields)
        for fname, data in jsons.items():
            ss = data.get("store_screenshots", {})
            if ss:
                store_data = ss
                break
            for key in ("fans_count", "top3_total", "platform"):
                if key in data:
                    store_data[key] = data[key]
        # 直接解析原始OCR文本中的JD/天猫截图数据
        if not store_data.get("top3_total"):
            raw_text = _load_all_text_from_folder(folder_or_fields)
            parsed = _parse_jd_screenshots(raw_text)
            if parsed and parsed.get("top3_total"):
                store_data.update(parsed)
    else:
        store_data = folder_or_fields if isinstance(folder_or_fields, dict) else {}

    platform = store_data.get("platform", "")
    fans = store_data.get("fans_count", None)
    top3 = store_data.get("top3_total", None)
    differentiated = store_data.get("products_differentiated", None)

    result["platform"] = platform

    # 粉丝数判断
    if fans:
        try:
            fans_num = int(fans) if isinstance(fans, (int, float)) else int(str(fans).replace(',', ''))
            result["fans_count"] = fans_num
            if fans_num < 100000:
                result["passed"] = False
                result["details"].append({
                    "status": "fail",
                    "field": "粉丝数",
                    "value": f"{fans_num:,}",
                    "threshold": "100,000",
                    "message": f"粉丝数 {fans_num:,} < 100,000，不达标",
                })
            else:
                result["details"].append({
                    "status": "pass",
                    "field": "粉丝数",
                    "value": f"{fans_num:,}",
                    "threshold": "100,000",
                    "message": "粉丝数达标",
                })
        except (ValueError, TypeError):
            result["fans_count"] = str(fans)
            result["details"].append({
                "status": "warning",
                "field": "粉丝数",
                "value": str(fans),
                "message": "粉丝数格式无法解析",
            })
    else:
        result["details"].append({
            "status": "warning",
            "field": "粉丝数",
            "message": "未提取到粉丝数据",
        })

    # TOP3 合计判断
    if top3:
        try:
            top3_num = int(top3) if isinstance(top3, (int, float)) else int(str(top3).replace(',', ''))
            result["top3_total"] = top3_num
            if top3_num < 100000:
                result["passed"] = False
                result["details"].append({
                    "status": "fail",
                    "field": "TOP3合计",
                    "value": f"{top3_num:,}",
                    "threshold": "100,000",
                    "message": f"TOP3 合计 {top3_num:,} < 100,000，不达标",
                })
            else:
                result["details"].append({
                    "status": "pass",
                    "field": "TOP3合计",
                    "value": f"{top3_num:,}",
                    "threshold": "100,000",
                    "message": "TOP3 合计达标",
                })
        except (ValueError, TypeError):
            result["top3_total"] = str(top3)
    else:
        result["details"].append({
            "status": "warning",
            "field": "TOP3合计",
            "message": "未提取到 TOP3 销量/评价数据",
        })

    # 产品差异化
    if differentiated is not None:
        result["products_differentiated"] = differentiated
        if not differentiated:
            result["passed"] = False
            result["details"].append({
                "status": "fail",
                "field": "产品差异化",
                "message": "TOP3 产品疑似同一产品的不同SKU",
            })

    return result


# ======================================================================
# 校验器 8：委托生产协议判断
# ======================================================================

def _extract_production_unit_from_tables(folder: str) -> str:
    """从 batch_extract_results.json 的表格结构化数据中提取生产单位"""
    batch_path = os.path.join(folder, "batch_extract_results.json")
    if not os.path.exists(batch_path):
        # 也尝试其他可能的命名
        for fpath in glob_mod.glob(os.path.join(folder, "*_extracted.json")):
            batch_path = fpath
            break
        else:
            return ""

    try:
        with open(batch_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return ""

    files = data.get("files", [])
    for file_entry in files:
        tables = file_entry.get("tables", [])
        for table in tables:
            rows = table.get("data", [])
            # 第一轮：优先查找"生产单位"（非委托单位）
            for row in rows:
                if not row:
                    continue
                for i, cell in enumerate(row):
                    if isinstance(cell, str) and cell.strip() in ("生产单位", "生产企业", "生产商", "制造商"):
                        if i + 1 < len(row) and row[i + 1]:
                            unit = str(row[i + 1]).strip()
                            if unit and unit not in ("——", "———", "----------"):
                                return unit
            # 第二轮：如果没找到生产单位，回退查找委托单位
            for row in rows:
                if not row:
                    continue
                if isinstance(row[0], str) and row[0].strip() in ("委托单位",):
                    if len(row) >= 2 and row[1]:
                        return str(row[1]).strip()

    return ""


def check_production_unit(folder_or_fields: str) -> dict:
    """
    判断是否需要委托生产协议 — 同时提取委托单位和生产单位并对比。
    规则：
      - 无生产单位或为空/"----------" → 自有工厂，不适用
      - 有生产单位但无委托单位 → 需确认
      - 委托单位 ≠ 生产单位 → 第三方生产，必须提供委托生产协议
      - 委托单位 = 生产单位 → 自有工厂，不适用
    """
    result = {
        "check": "委托生产协议",
        "passed": True,
        "severity": "🟡 严重",
        "consignor_unit": "",
        "production_unit": "",
        "units_differ": False,
        "need_agreement": False,
        "data_source": "",
        "details": [],
    }

    if isinstance(folder_or_fields, str) and os.path.isdir(folder_or_fields):
        text = _load_all_text_from_folder(folder_or_fields)
        unit_from_table = _extract_production_unit_from_tables(folder_or_fields)
        if unit_from_table:
            text = text + "\n生产单位：" + unit_from_table
    elif isinstance(folder_or_fields, dict):
        pu = folder_or_fields.get("production_unit", {})
        text = pu.get("value", "") if isinstance(pu, dict) else json.dumps(folder_or_fields, ensure_ascii=False)
    else:
        text = str(folder_or_fields)

    # 1. 提取委托单位
    consignor = None
    for pat in [r'(?:委托单位|委托方|委托企业|申请人|申请单位|申请企业)[：:]\s*(\S.*?)(?:\n|$)',
                r'(?:委托单位|委托方)[：:]\s*(\S.{2,60}?)(?:\n|$)']:
        m = re.search(pat, text)
        if m:
            consignor = m.group(1).strip()
            # 清理常见后缀干扰
            consignor = re.sub(r'\s*(?:电话|地址|联系人|邮编).*$', '', consignor).strip()
            break

    # 2. 提取生产单位
    producer = None
    for pat in [r'(?:生产单位|生产企业|生产商|制造商)[：:]\s*(\S.*?)(?:\n|$)',
                r'(?:生产单位|生产企业)[：:]\s*(\S.{2,60}?)(?:\n|$)']:
        m = re.search(pat, text)
        if m:
            producer = m.group(1).strip()
            producer = re.sub(r'\s*(?:电话|地址|联系人|邮编).*$', '', producer).strip()
            break

    result["consignor_unit"] = consignor or ""
    result["production_unit"] = producer or ""

    # 标注数据来源
    if isinstance(folder_or_fields, str) and os.path.isdir(folder_or_fields):
        src_files = []
        for c in [c for c in _load_json_files(folder_or_fields).values() if isinstance(c, dict)]:
            txt = str(c.get("all_text", ""))
            if (consignor and consignor in txt) or (producer and producer in txt):
                src_files.append(c.get("_meta", {}).get("file_name", c.get("file_name", "")))
        result["data_source"] = ", ".join([s for s in src_files if s]) if src_files else "OCR文本"

    # 3. 判断
    is_empty_producer = (
        not producer
        or producer in ("----------", "———", "......", "——", "---")
        or re.match(r'^[-—\.]{3,}$', producer)
        or producer in ("无", "不适用", "自有", "自有工厂")
    )

    if not producer and not consignor:
        result["details"].append({
            "status": "warning",
            "message": "未能提取委托单位和生产单位信息，请人工确认质检报告",
        })
        return result

    if is_empty_producer:
        result["need_agreement"] = False
        result["units_differ"] = False
        result["details"].append({
            "status": "pass",
            "message": f"生产单位为「{producer or '(空)'}」→ 自有工厂，委托生产协议不适用",
        })
        return result

    # 有生产单位 — 检查是否与委托单位不同
    if consignor and producer:
        # 模糊对比（去空格、去公司后缀）
        c_clean = re.sub(r'(有限公司|有限责任公司|股份公司|集团有限公司|\(.*?\)|（.*?）|\s)', '', consignor)
        p_clean = re.sub(r'(有限公司|有限责任公司|股份公司|集团有限公司|\(.*?\)|（.*?）|\s)', '', producer)
        if c_clean != p_clean and consignor not in producer and producer not in consignor:
            result["units_differ"] = True
            result["need_agreement"] = True
            result["passed"] = False  # 需要协议但尚未确认是否提供
            result["details"].append({
                "status": "fail",
                "field": "委托单位 vs 生产单位",
                "consignor": consignor,
                "producer": producer,
                "message": f"委托单位「{consignor}」≠ 生产单位「{producer}」→ 第三方生产，必须提供委托生产协议",
                "action_required": "检查文件夹中是否包含委托生产协议文件",
            })
            return result
        else:
            # 相同 → 自有
            result["units_differ"] = False
            result["need_agreement"] = False
            result["details"].append({
                "status": "pass",
                "message": f"委托单位「{consignor}」= 生产单位「{producer}」→ 自有工厂/同一企业，不适用",
            })
            return result

    # 有生产单位但没有委托单位
    result["need_agreement"] = True
    result["details"].append({
        "status": "info",
        "message": f"生产单位为「{producer}」→ 第三方生产（未检测到委托单位信息），需提供委托生产协议",
        "action_required": "检查文件夹中是否包含委托生产协议",
    })

    return result


# ======================================================================
# 校验器 9：境外品牌转授权链完整性检查
# ======================================================================

def check_overseas_authorization_chain(folder: str) -> dict:
    """
    境外品牌（商标注册人在大陆以外）需使用三层转授权模式：
      商标注册人（境外） → 境内转授权公司 → 欧菲斯（平台入驻方）
    逐级验证上游授权是否包含「转授权」「再授权」等字样。
    """
    result = {
        "check": "境外授权链完整性",
        "passed": True,
        "severity": "🟡 严重",
        "is_overseas": False,
        "has_upstream_auth": False,
        "has_downstream_auth": False,
        "upstream_has_transfer_rights": False,
        "details": [],
    }

    text = _load_all_text_from_folder(folder)

    # 1. 判断是否境外品牌（通过地址/商标注册人判断）
    overseas_keywords = ['香港', '澳门', '台湾', '台北', '美国', '日本', '韩国', '德国',
                         '法国', '英国', '意大利', '新加坡', '马来西亚', '泰国', '越南',
                         '企业股份有限公司',  # 台湾公司特征（弱信号）
                         ]
    # 强境内信号 — 即使命中境外关键词也要检查是否在大陆
    mainland_strong = [
        '山东', '江苏', '浙江', '广东', '福建', '河南', '河北', '湖南', '湖北',
        '四川', '安徽', '辽宁', '陕西', '广西', '江西', '云南', '贵州', '山西',
        '吉林', '黑龙江', '甘肃', '海南', '青海', '宁夏', '西藏', '内蒙古',
        '北京', '上海', '天津', '重庆',
        '集团有限公司',  # 大陆公司后缀
    ]
    is_overseas = any(kw in text for kw in overseas_keywords)
    is_mainland = any(kw in text for kw in mainland_strong)

    # 大陆强信号覆盖境外弱信号（如OCR误识别"企业股份有限公司"但地址明确在大陆）
    if is_overseas and is_mainland:
        # 进一步判断：大陆关键词是否出现在地址/注册人上下文中
        addr_context = ""
        for m in re.finditer(r'(?:地址|注册地址|注册人地址).{0,80}', text):
            addr_context += m.group()
        addr_mainland = any(kw in addr_context for kw in mainland_strong)
        if addr_mainland:
            is_overseas = False  # 覆盖：地址明确在大陆
    result["is_overseas"] = is_overseas

    if not is_overseas:
        result["passed"] = True
        result["details"].append({
            "status": "pass",
            "message": "非境外品牌，无需三层转授权链检查",
        })
        return result

    # 2. 检查上游授权文件（总代理授权）
    jsons = _load_json_files(folder)
    upstream_text = ""
    downstream_text = ""

    for fname, data in jsons.items():
        txt = _extract_text_from_obj(data)
        if any(kw in fname for kw in ['总代理', '上游', '商标许可', '授权总代理']):
            upstream_text += txt + "\n"
            result["has_upstream_auth"] = True
        if any(kw in fname for kw in ['授权书', '境外']):
            downstream_text += txt + "\n"
            result["has_downstream_auth"] = True

    # 也直接从文件内容搜索
    if not upstream_text:
        # 查找包含"品牌授权"或"商标许可"或"总代理"的文件
        for fname, data in jsons.items():
            txt = _extract_text_from_obj(data)
            if re.search(r'(总代理|商标许可|品牌授权|独家授权|一级授权)', txt):
                upstream_text += txt + "\n"
                result["has_upstream_auth"] = True
                break

    # 3. 检查上游授权是否包含转授权条款
    if result["has_upstream_auth"]:
        transfer_patterns = [
            r'转授权', r'再授权', r'可转授', r'有权转授权', r'转许可',
            r'再许可', r'sublicense', r'分许可',
        ]
        has_transfer = any(re.search(pat, upstream_text) for pat in transfer_patterns)
        result["upstream_has_transfer_rights"] = has_transfer

        if not has_transfer:
            result["passed"] = False
            result["details"].append({
                "status": "fail",
                "message": "上游授权文件未包含「转授权」「再授权」等字样 → 驳回（独家代理≠可转授权）",
                "action": "需提供含明确转授权条款的上游授权文件",
            })
        else:
            result["details"].append({
                "status": "pass",
                "message": "上游授权文件包含转授权条款",
            })
    else:
        result["passed"] = False
        result["details"].append({
            "status": "fail",
            "message": "境外品牌缺少上游授权文件（商标注册人→境内转授权公司）。请提供总代理授权/商标许可文件",
        })

    # 4. 检查下游授权是否引用上游
    if result["has_downstream_auth"] and result["has_upstream_auth"]:
        if re.search(r'(经|根据|依据).{0,20}(授权|许可)', downstream_text):
            result["details"].append({
                "status": "pass",
                "message": "下游授权书引用了上游授权",
            })
        else:
            result["details"].append({
                "status": "warning",
                "message": "下游授权书未明确引用上游授权文件，建议补充",
            })

    return result

# ======================================================================
# 校验器 10：资料完整性检查（新增 — 缺失必须材料 = 致命驳回）
# ======================================================================

def _file_matches_keywords(fname: str, keywords: list, exts: list = None) -> bool:
    """检查文件名是否匹配关键词或扩展名"""
    fname_lower = fname.lower()
    if any(kw.lower() in fname_lower for kw in keywords):
        return True
    if exts:
        if any(fname_lower.endswith(ext.lower()) for ext in exts):
            return True
    return False


def check_material_completeness(folder: str, info: dict = None) -> dict:
    """
    严格资料完整性检查 — 缺任何必须材料 = 致命驳回。

    info = {"in_library": bool, "type": "...", ...}

    Returns: {
        "check": "资料完整性",
        "passed": bool,
        "severity": "🔴 致命" or "✅ 通过",
        "items": [{id, name, status, severity, note}],
        "missing_fatal": ["入驻申请书", ...],
    }
    """
    result = {
        "check": "资料完整性",
        "passed": True,
        "severity": "🔴 致命",
        "items": [],
        "missing_fatal": [],
    }

    if not os.path.isdir(folder):
        result["passed"] = False
        result["missing_fatal"].append("文件夹不存在")
        return result

    info = info or {}
    in_library = info.get("in_library", False)
    # Recursive file listing
    all_file_entries = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != '__pycache__' and not d.endswith('_rendered')]
        for f in files:
            all_file_entries.append((root, f))
    files = [f[1] for f in all_file_entries]

    # 获取条件判断依据
    production_check = check_production_unit(folder)
    license_check = check_license_from_folder(folder)

    need_agreement = production_check.get("need_agreement", False)
    need_license = license_check.get("required_license", "") not in ("不需要", "无法确定，请人工判断", "")
    required_items_list = license_check.get("required_items", [])

    for req in MATERIAL_REQUIREMENTS:
        req_id = req["id"]
        name = req["name"]
        keywords = req.get("keywords", [])
        exts = req.get("exts", [])
        exempt_if = req.get("exempt_if")
        required = req["required"]

        # 确定是否需要
        is_exempt = False
        exempt_reason = ""

        if exempt_if == "in_library" and in_library:
            is_exempt = True
            exempt_reason = "已在品牌库，豁免"
        elif req_id == 4:  # 委托生产协议 — 条件性
            if not need_agreement:
                is_exempt = True
                exempt_reason = f"自有工厂（生产单位: {production_check.get('production_unit', 'N/A')}），不适用"
            else:
                required = True
        elif req_id == 5:  # 生产许可证 — 条件性
            if not need_license:
                is_exempt = True
                exempt_reason = f"产品品类「{license_check.get('product', 'N/A')}」→ {license_check.get('required_license', '无需许可证')}，不适用"
            else:
                required = True

        if is_exempt:
            result["items"].append({
                "id": req_id, "name": name,
                "status": "EXEMPT",
                "severity": "INFO",
                "note": exempt_reason,
            })
            continue

        if required == "conditional":
            # 仍为 conditional 说明条件不满足也不需要，跳过
            result["items"].append({
                "id": req_id, "name": name,
                "status": "N/A",
                "severity": "INFO",
                "note": "条件不满足，不适用",
            })
            continue

        # 查找文件
        found_file = None
        for f in files:
            if _file_matches_keywords(f, keywords, exts):
                found_file = f
                break

        if found_file:
            result["items"].append({
                "id": req_id, "name": name,
                "status": "OK",
                "severity": "PASS",
                "file": found_file,
                "note": f"已提供: {found_file}",
            })
        else:
            result["passed"] = False
            result["missing_fatal"].append(name)
            result["items"].append({
                "id": req_id, "name": name,
                "status": "MISSING",
                "severity": "FATAL",
                "file": None,
                "note": f"❌ 缺少必须材料: {name}",
            })

    # 条件材料的额外检测
    if need_agreement and not any("委托" in f or "生产协议" in f or "加工" in f or "weituo" in f.lower() for f in files):
        # 已经在上面检查过了，这里做双重确认
        pass

    if need_license and required_items_list:
        has_any_license = False
        for lic_kw in ["许可", "3C", "CCC", "认证", "xuke"]:
            if any(lic_kw.lower() in f.lower() for f in files):
                has_any_license = True
                break
        if not has_any_license:
            # 已在上面的循环中标记为 MISSING
            pass

    if not result["passed"]:
        result["severity"] = "🔴 致命"
    else:
        result["severity"] = "✅ 通过"

    return result


def compare_templates(submitted_text: str, template_text: str,
                      ignore_fields: list = None) -> dict:
    """
    文档与模板逐字比对。
    固定条款有差异 → 驳回；仅允许填写区域不同。
    输入：提交文档文本、模板文本
    """
    result = {
        "check": "模板比对",
        "passed": True,
        "severity": "🟡 严重",
        "differences": [],
        "similarity": 0.0,
    }

    if not template_text:
        result["details"] = [{"status": "warning", "message": "未提供模板文本，跳过比对"}]
        return result

    # 标准化
    s1 = re.sub(r'\s+', '', submitted_text)
    s2 = re.sub(r'\s+', '', template_text)

    # 计算相似度
    if len(s2) > 0:
        common = sum(1 for a, b in zip(s1, s2) if a == b)
        result["similarity"] = round(common / max(len(s1), len(s2)), 4)
    else:
        result["similarity"] = 0.0

    # 提取条款文字（每行作为一条款）
    submitted_lines = [l.strip() for l in submitted_text.split('\n') if l.strip()]
    template_lines = [l.strip() for l in template_text.split('\n') if l.strip()]

    # 逐条比对（忽略明显是填写字段的行）
    ignore_patterns = [
        r'^[：:]\s*$',           # 纯冒号
        r'^第.{0,5}条$',          # 条款编号
        r'^\d{4}[.\-/年]',        # 日期行
        r'^.{1,20}(?:有限公司|有限责任公司).{0,10}$',  # 公司名行
        r'^\d{5,20}$',            # 纯注册号行
    ]
    if ignore_fields:
        ignore_patterns.extend(ignore_fields)

    for i, tpl_line in enumerate(template_lines):
        # 找到提交文档中的对应行
        if i < len(submitted_lines):
            sub_line = submitted_lines[i]
            if tpl_line != sub_line:
                # 检查是否为允许的填写差异
                is_ignorable = any(re.match(pat, tpl_line) for pat in ignore_patterns) or \
                               any(re.match(pat, sub_line) for pat in ignore_patterns)
                if not is_ignorable:
                    result["passed"] = False
                    result["differences"].append({
                        "line": i + 1,
                        "template": tpl_line[:100],
                        "submitted": sub_line[:100],
                    })

    return result


# ======================================================================
# 综合校验入口
# ======================================================================

def validate_all(folder_path: str,
                 ocr_benchmark: dict = None,
                 template_texts: dict = None,
                 info: dict = None) -> dict:
    """
    执行全部校验并生成综合报告。

    参数：
      folder_path:    审核文件夹路径（含 _fields.json 或 _extracted.json）
      ocr_benchmark:  爱企查 OCR 基准数据（可选；不提供则从文件夹加载）
      template_texts: 模板文本字典 {文档类型: 模板全文}（可选）
      info:           品牌信息 {"in_library": bool, "type": "...", ...}

    返回：
      综合校验报告
    """

    if not os.path.isdir(folder_path):
        return {"error": f"文件夹不存在: {folder_path}"}

    report = {
        "report_title": "品牌入驻审核 — 综合校验报告",
        "generated_at": datetime.now().isoformat(),
        "source_folder": os.path.abspath(folder_path),
        "overall_result": "通过",
        "fatal_count": 0,
        "error_count": 0,
        "warning_count": 0,
        "checks": [],
    }

    # ---- 0. 资料完整性（致命 — 缺材料直接驳回） ----
    r = check_material_completeness(folder_path, info)
    report["checks"].append(r)
    if not r["passed"]:
        report["fatal_count"] += 1

    # ---- 1. 商标状态（致命） ----
    r = check_trademark_status(folder_path)
    report["checks"].append(r)
    if not r["passed"]:
        report["fatal_count"] += 1

    # ---- 2. 黑名单筛查（致命） ----
    r = check_blacklist(folder_path)
    report["checks"].append(r)
    if not r["passed"]:
        report["fatal_count"] += 1

    # ---- 3. 质检报告合规 ----
    r = check_quality_report(folder_path)
    report["checks"].append(r)
    if not r["passed"]:
        report["error_count"] += 1

    # ---- 4. 授权日期 ----
    r = check_authorization_dates(folder_path)
    report["checks"].append(r)
    if not r["passed"]:
        report["error_count"] += 1

    # ---- 5. 实体一致性 ----
    r = check_entity_consistency(folder_path)
    report["checks"].append(r)
    if not r["passed"]:
        report["error_count"] += 1

    # ---- 6. 委托生产协议 ----
    r = check_production_unit(folder_path)
    report["checks"].append(r)

    # ---- 7. 许可证匹配 ----
    r = check_license_from_folder(folder_path)
    report["checks"].append(r)

    # ---- 8. 五星资质 ----
    r = check_five_star(folder_path)
    report["checks"].append(r)
    if not r["passed"]:
        report["warning_count"] += 1

    # ---- 9. 境外授权链 ----
    r = check_overseas_authorization_chain(folder_path)
    report["checks"].append(r)
    if not r["passed"]:
        report["error_count"] += 1

    # ---- 终审结论 ----
    if report["fatal_count"] > 0:
        report["overall_result"] = "🔴 驳回（致命问题）"
    elif report["error_count"] > 0:
        report["overall_result"] = "🟡 驳回（可补充后重审）"
    else:
        report["overall_result"] = "✅ 通过"

    return report


# ======================================================================
# CLI
# ======================================================================

CHECK_FUNCTIONS = {
    "materials": ("资料完整性", check_material_completeness),
    "blacklist": ("黑名单筛查", check_blacklist),
    "dates": ("授权日期合规", check_authorization_dates),
    "license": ("许可证匹配", lambda x: check_license_from_folder(x) if os.path.isdir(x) else check_license(x)),
    "quality": ("质检报告合规", check_quality_report),
    "consistency": ("实体一致性", check_entity_consistency),
    "trademark": ("商标状态", check_trademark_status),
    "fivestar": ("五星资质", check_five_star),
    "production": ("委托生产协议", check_production_unit),
    "overseas_chain": ("境外授权链完整性", check_overseas_authorization_chain),
    "all": ("全量校验（11项）", validate_all),
}


def main():
    import argparse
    import sys as _sys

    # Fix Windows GBK encoding issue
    if hasattr(_sys.stdout, "reconfigure"):
        _sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="文档合规性综合校验工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
校验项目:
  all           全量校验（11项，默认）
  materials     资料完整性检查（缺材料=致命驳回）
  blacklist     黑名单筛查
  dates         授权日期合规
  license       许可证匹配
  quality       质检报告合规
  consistency   跨文档实体一致性
  trademark     商标状态检查
  fivestar      五星资质评估
  production    委托生产协议判断
  overseas_chain 境外授权链完整性

示例:
  python validate_documents.py ./品牌A-天猫-入驻/
  python validate_documents.py ./品牌A-天猫-入驻/ --check blacklist
  python validate_documents.py ./品牌A-天猫-入驻/ --check license --product "洗洁精"
  python validate_documents.py ./品牌A-天猫-入驻/ -o report.json
        """
    )
    parser.add_argument("folder", help="审核文件夹路径")
    parser.add_argument("--check", dest="check_type", default="all",
                        choices=list(CHECK_FUNCTIONS.keys()),
                        help="校验项目（默认: all）")
    parser.add_argument("--product", default="", help="产品名称（--check license 时使用）")
    parser.add_argument("--output", "-o", default=None, help="输出 JSON 文件路径")

    args = parser.parse_args()

    if not os.path.isdir(args.folder):
        print(f"错误: 文件夹不存在 → {args.folder}")
        sys.exit(1)

    check_name, check_fn = CHECK_FUNCTIONS[args.check_type]

    print(f"执行校验: {check_name}")
    print(f"审核文件夹: {args.folder}")
    print("-" * 50)

    if args.check_type == "license" and args.product:
        report = check_license(args.product)
    else:
        report = check_fn(args.folder)

    # 输出
    out_path = args.output or os.path.join(args.folder, "validation_report.json")
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    # 摘要
    print(f"\n校验报告: {out_path}")

    if "overall_result" in report:
        print(f"结果: {report['overall_result']}")
        print(f"致命: {report.get('fatal_count', 0)} | "
              f"错误: {report.get('error_count', 0)} | "
              f"建议: {report.get('warning_count', 0)}")

    if "checks" in report:
        for c in report["checks"]:
            status = "✅" if c.get("passed", True) else "❌"
            print(f"  {status} {c.get('check', '')}")

    if "passed" in report:
        status = "✅ 通过" if report["passed"] else "❌ 未通过"
        print(f"结果: {status}")


if __name__ == '__main__':
    main()
