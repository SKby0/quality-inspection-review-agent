#!/usr/bin/env python3
"""
文档结构化字段提取工具 — 品牌入驻审核专用
============================================

从 OCR / PDF 提取结果中抽取出审核所需的结构化字段，覆盖全部 5 类文档：
  - 爱企查截图（OCR） → 公司名称、注册号、商标名、类别、状态、地址、信用代码
  - 入驻申请书（PDF）   → 公司名、注册号、授权产品、授权日期、升星截图数据
  - 授权书（PDF）       → 商标编号、被授权公司、授权日期
  - 商标证（PDF）       → 注册号、商标名、类别、权利人
  - 质检报告（PDF）     → 检测机构、CMA/CNAS、产品名、标准、结论、生产单位、日期、二维码

设计原则：
  1. 所有规则写死在脚本中，AI 调用即可——不临时写 regex
  2. 每个提取字段附带来源定位（在原文中的位置）
  3. 提取失败时给出明确的"未识别"标记，不会静默丢失数据

用法：
  python extract_fields.py <extracted.json> --type aiqicha     # 爱企查
  python extract_fields.py <extracted.json> --type application  # 入驻申请书
  python extract_fields.py <extracted.json> --type authorization # 授权书
  python extract_fields.py <extracted.json> --type trademark    # 商标证
  python extract_fields.py <extracted.json> --type quality_report # 质检报告
  python extract_fields.py <extracted.json> --type auto         # 自动检测文档类型

输入：extract_all.py 或 ocr_image.py 输出的 JSON 文件
输出：{原文件名}_fields.json
"""

import json
import sys
import os
import re
from datetime import datetime
from pathlib import Path


# ======================================================================
# 字段提取器基类
# ======================================================================

class FieldExtractor:
    """从文档全文中提取结构化字段"""

    def __init__(self, data: dict, source_path: str = ""):
        self.data = data
        self.source_path = source_path
        # 构建全文用于搜索
        self.full_text = self._build_full_text()

    def _build_full_text(self) -> str:
        """从不同结构的 JSON 中提取全部文本"""
        texts = []

        # OCR 格式：texts 数组
        if "texts" in self.data:
            texts.extend(self.data["texts"])

        # PDF 格式：pages[].text
        if "pages" in self.data:
            for page in self.data["pages"]:
                t = page.get("text", "")
                if t:
                    texts.append(t)

        # 纯文本格式
        if "content" in self.data:
            texts.append(self.data["content"])

        # Excel 格式：sheets
        if "sheets" in self.data:
            for sname, sdata in self.data["sheets"].items():
                for row in sdata.get("data", []):
                    texts.append(" ".join(str(v) for v in row.values() if v))

        # all_text 字段
        if "all_text" in self.data:
            texts.append(self.data["all_text"])

        return "\n".join(texts)

    def _find_field(self, patterns: list, context_after: int = 200) -> dict:
        """
        用多个正则模式依次尝试匹配，返回首次命中。
        每个 pattern 为 (字段名, regex, 值分组名/索引)
        """
        for regex, field_name, group in patterns:
            match = re.search(regex, self.full_text, re.MULTILINE | re.DOTALL)
            if match:
                try:
                    value = match.group(group) if isinstance(group, str) else match.group(group)
                    value = self._clean(value)
                    return {
                        "field": field_name,
                        "value": value,
                        "found": True,
                        "pattern": regex[:80],
                        "position": match.start(),
                        "context": self._get_context(match.start(), context_after),
                    }
                except (IndexError, KeyError):
                    continue

        return {"field": patterns[0][1] if patterns else "unknown", "value": "", "found": False}

    def _find_all(self, patterns: list, context_after: int = 100) -> list:
        """返回所有匹配"""
        results = []
        seen = set()
        for regex, field_name, group in patterns:
            for match in re.finditer(regex, self.full_text, re.MULTILINE | re.DOTALL):
                try:
                    value = match.group(group) if isinstance(group, str) else match.group(group)
                    value = self._clean(value)
                    if value and value not in seen:
                        seen.add(value)
                        results.append({
                            "field": field_name,
                            "value": value,
                            "found": True,
                            "position": match.start(),
                            "context": self._get_context(match.start(), context_after),
                        })
                except (IndexError, KeyError):
                    continue
        return results

    def _clean(self, text: str) -> str:
        """清理提取出的文字"""
        if not text:
            return ""
        text = text.strip()
        # 去掉常见 OCR 噪声
        text = re.sub(r'\s+', ' ', text)
        text = text.replace('：', ':').replace('∶', ':')
        return text

    def _get_context(self, pos: int, length: int = 200) -> str:
        """获取匹配位置周围的上下文"""
        start = max(0, pos - 30)
        end = min(len(self.full_text), pos + length)
        ctx = self.full_text[start:end]
        return ctx[:300]

    def extract(self) -> dict:
        """子类实现具体提取逻辑"""
        raise NotImplementedError


# ======================================================================
# 爱企查数据提取
# ======================================================================

AIQICHA_FIELDS = [
    # --- 公司名称 / 申请人 ---
    ("company_name", [
        (r'申请人\s*[：:]\s*(\S.{1,60}?)(?:\n|$)', "申请人", 1),
        (r'公司名称\s*[：:]\s*(\S.{1,60}?)(?:\n|$)', "公司名称", 1),
        (r'企业名称\s*[：:]\s*(\S.{1,60}?)(?:\n|$)', "企业名称", 1),
        (r'名称\s*[：:]\s*(\S.{2,60}?有限公司)', "名称", 1),
        (r'(\S.{2,40}?(?:有限公司|有限责任公司|股份公司|集团有限公司))', "公司名", 1),
    ]),
    # --- 商标注册号 ---
    ("registration_number", [
        (r'注册号\s*[：:]\s*(\d{5,20})', "注册号", 1),
        (r'商标注册号\s*[：:]\s*(\d{5,20})', "商标注册号", 1),
        (r'注册编号\s*[：:]\s*(\d{5,20})', "注册编号", 1),
        (r'第\s*(\d{5,20})\s*号', "第X号", 1),
        (r'申请号\s*[：:]\s*(\d{5,20})', "申请号", 1),
    ]),
    # --- 商标名称 ---
    ("trademark_name", [
        (r'商标名称\s*[：:]\s*(\S.{1,40}?)(?:\n|$)', "商标名称", 1),
        (r'商标\s*[：:]\s*(\S.{1,40}?)(?:\n|$)', "商标", 1),
        (r'品牌\s*[：:]\s*(\S.{1,40}?)(?:\n|$)', "品牌", 1),
    ]),
    # --- 商品/服务类别 ---
    ("category", [
        (r'(?:商品|服务|国际)?类别\s*[：:]\s*(\d{1,2}(?:[、，,]\s*\d{1,2})*)', "类别", 1),
        (r'第\s*(\d{1,2})\s*类', "第X类", 1),
        (r'(?:核定使用|核定商品).{0,10}第\s*(\d{1,2})\s*类', "核定第X类", 1),
    ]),
    # --- 商标状态 ---
    ("trademark_status", [
        (r'商标状态\s*[：:]\s*(\S.{1,20}?)(?:\n|$)', "商标状态", 1),
        (r'状态\s*[：:]\s*(\S.{1,20}?)(?:\n|$)', "状态", 1),
        (r'(注册|无效|异议|驳回复审|撤销|无效宣告|等待实质审查)', "状态简写", 1),
    ]),
    # --- 申请人地址 ---
    ("address", [
        (r'申请人地址\s*[：:]\s*(\S.{5,120}?)(?:\n\s*\n|\n\S{0,3}$)', "申请人地址", 1),
        (r'地址\s*[：:]\s*(\S.{5,120}?)(?:\n\s*\n|\n\S{0,3}$)', "地址", 1),
        (r'(?:省|市|区|县|镇|乡|村|路|街|号|栋|楼|层|室).{5,80}?(?:省|市|区|县)', "地址特征", 0),
    ]),
    # --- 统一社会信用代码 ---
    ("credit_code", [
        (r'统一社会信用代码\s*[：:]\s*([A-Za-z0-9]{18})', "信用代码", 1),
        (r'信用代码\s*[：:]\s*([A-Za-z0-9]{18})', "信用代码简写", 1),
        (r'社会信用代码\s*[：:]\s*([A-Za-z0-9]{18})', "社会信用代码", 1),
        (r'([A-Z0-9]{18})', "18位码", 1),
    ]),
    # --- 企业成立日期 ---
    ("establishment_date", [
        (r'成立日期\s*[：:]\s*(\d{4}[-年]\d{1,2}[-月]\d{1,2}[日]?)', "成立日期", 1),
        (r'成立\s*[：:]\s*(\d{4}[-年]\d{1,2}[-月]\d{1,2}[日]?)', "成立", 1),
        (r'注册日期\s*[：:]\s*(\d{4}[-年]\d{1,2}[-月]\d{1,2}[日]?)', "注册日期", 1),
    ]),
]


class AiqichaExtractor(FieldExtractor):
    """爱企查截图字段提取"""

    def extract(self) -> dict:
        result = {
            "document_type": "爱企查数据",
            "extracted_at": datetime.now().isoformat(),
            "source": self.source_path,
        }

        for field_name, patterns in AIQICHA_FIELDS:
            r = self._find_field(patterns)
            result[field_name] = r
            if not r["found"]:
                # 尝试宽松匹配
                r2 = self._find_field([(p[0], p[1].replace(r'\n\s*\n|\n\S{0,3}$', r'\s*\n'), p[2])
                                       for p in patterns[:1]])
                if r2["found"]:
                    result[field_name] = r2

        # --- 境内/境外判断 ---
        addr = result.get("address", {}).get("value", "")
        domestic_keywords = [
            '北京', '天津', '上海', '重庆', '河北', '山西', '辽宁', '吉林', '黑龙江',
            '江苏', '浙江', '安徽', '福建', '江西', '山东', '河南', '湖北', '湖南',
            '广东', '海南', '四川', '贵州', '云南', '陕西', '甘肃', '青海', '台湾',
            '内蒙古', '广西', '西藏', '宁夏', '新疆',
            '石家庄', '太原', '沈阳', '长春', '哈尔滨', '南京', '杭州', '合肥',
            '福州', '南昌', '济南', '郑州', '武汉', '长沙', '广州', '南宁',
            '成都', '贵阳', '昆明', '拉萨', '西安', '兰州', '西宁', '银川',
        ]
        overseas_keywords = ['香港', '澳门', '台湾', '美国', '日本', '韩国', '德国', '法国',
                             '英国', '意大利', '新加坡', '马来西亚', '泰国', '越南']

        is_domestic = any(kw in addr for kw in domestic_keywords)
        is_overseas = any(kw in addr for kw in overseas_keywords)

        result["region"] = {
            "value": "境内" if is_domestic else ("境外" if is_overseas else "无法判断"),
            "domestic": is_domestic,
            "overseas": is_overseas,
            "uncertain": not is_domestic and not is_overseas,
            "based_on_address": addr[:80],
        }

        return result


# ======================================================================
# 入驻申请书字段提取
# ======================================================================

APPLICATION_FIELDS = [
    ("company_name", [
        (r'(?:公司名称|企业名称|申请单位|申请人)\s*[：:]\s*(\S.{2,60}?)(?:\n|$)', "公司名称", 1),
    ]),
    ("trademark_registration_number", [
        (r'(?:商标注册号|注册号|商标编号)\s*[：:]\s*(\d{5,20})', "注册号", 1),
    ]),
    ("product_category", [
        (r'(?:商品类别|产品类别|经营类别|商品/服务类别)\s*[：:]\s*(\S.{1,40}?)(?:\n|$)', "类别", 1),
    ]),
    ("authorized_products", [
        (r'(?:授权产品|产品名称|品牌产品|经营产品)\s*[：:]\s*(\S.{1,200}?)(?:\n\s*\n|\n[A-Z一-鿿]{1,3}[：:])', "产品", 1),
    ]),
    ("authorization_start_date", [
        (r'(?:授权期限|授权日期|有效期|授权开始).{0,10}?(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "开始日期", 1),
        (r'(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)\s*[—\-~至到]\s*', "日期段开始", 1),
    ]),
    ("authorization_end_date", [
        (r'[—\-~至到]\s*(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "日期段结束", 1),
        (r'(?:授权截止|截止日期)\s*[：:]\s*(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "截止日期", 1),
    ]),
    ("store_platform", [
        (r'(?:平台|店铺平台|销售平台)\s*[：:]\s*(\S.{1,20}?)(?:\n|$)', "平台", 1),
        (r'(京东|天猫|淘宝|拼多多|抖音|快手|唯品会|苏宁)', "平台名", 1),
    ]),
    ("store_name", [
        (r'(?:店铺名称|店铺名|网店名称)\s*[：:]\s*(\S.{1,40}?)(?:\n|$)', "店铺名", 1),
    ]),
    ("store_fans_count", [
        (r'(?:粉丝|关注)[：:数量]*\s*(\d+[\.\d]*[万千百]?)', "粉丝数", 1),
    ]),
]


class ApplicationExtractor(FieldExtractor):
    """入驻申请书字段提取"""

    def extract(self) -> dict:
        result = {
            "document_type": "入驻申请书",
            "extracted_at": datetime.now().isoformat(),
            "source": self.source_path,
        }

        for field_name, patterns in APPLICATION_FIELDS:
            result[field_name] = self._find_field(patterns)

        # --- 升星截图数据提取（仅当文中有京东/天猫截图时） ---
        result["store_screenshots"] = self._extract_store_data()

        return result

    def _extract_store_data(self) -> dict:
        """从申请书中提取店铺截图数据（支持JD/天猫截图格式）"""
        text = self.full_text
        data = {
            "has_screenshots": False,
            "platform": "",
            "fans_count": "",
            "top3_products": [],
            "top3_total": 0,
            "products_differentiated": None,
        }

        # 检测京东/天猫特征
        is_jd = bool(re.search(r'(京东|JD|jd\.com|mall\.jd)', text))
        is_tmall = bool(re.search(r'(天猫|淘宝|Tmall|taobao|tmall\.com)', text))

        if not is_jd and not is_tmall:
            return data

        data["has_screenshots"] = True
        data["platform"] = "京东" if is_jd else ("天猫" if is_tmall else "")

        # 粉丝数 — 多模式匹配
        fans_patterns = [
            r'(?:粉丝|关注)\s*[：:]*\s*(\d+[\.\d]*)\s*[万千]',
            r'关注\s*(\d+[\.\d]*)\s*[万千]',
            r'(\d+[\.\d]*)\s*[万千]\s*(?:粉丝|关注)',
        ]
        for pat in fans_patterns:
            m = re.search(pat, text)
            if m:
                try:
                    fans_num = float(m.group(1).replace(',', ''))
                    ctx = text[m.start():m.end()]
                    if '万' in ctx:
                        fans_num *= 10000
                    data["fans_count"] = int(fans_num)
                    break
                except ValueError:
                    data["fans_count"] = m.group(1)

        # TOP3 产品提取 — JD截图格式：
        # "累计评价XX万+" 前80字符内通常有产品名（含￥价格和规格如40g*8支）
        review_blocks = re.findall(
            r'(?:累计评价|评价)\s*(\d+[\.\d]*)\s*[万千]?\s*\+?\s*[^\n]{0,30}',
            text
        )
        # 方法: 找每个"累计评价XX万+"，向前取80字符提取产品名
        jd_review_pattern = re.compile(
            r'(.{0,80})累计评价\s*(\d+(?:[\.]\d+)?)\s*万\s*\+'
        )
        jd_product_matches = jd_review_pattern.findall(text)

        for context, count in jd_product_matches:
            # 从上下文中提取产品名：找含￥的行 或 含规格(g/支/袋)的名称
            ctx = context.replace('\n', ' ')
            # 提取产品名: ￥价格前的文字 或 规格模式
            name = ""
            # 优先找含￥的行中的产品名
            price_match = re.search(r'([^\s]{2,40}?(?:香肠|火腿|肠|猪蹄|卤|午餐肉|培根|蛋|奶|油|米|面|粉|调料|零食|饼干|饮料|茶|罐头|方便食品)[^\s]{0,20}?)\s*￥', ctx)
            if price_match:
                name = price_match.group(1).strip()
            else:
                # 备选: 找 "XXg*XX支" 或 "XXg" 规格模式
                spec_match = re.search(r'([^\s]{2,40}?\d{2,4}g[^\s]{0,15})', ctx)
                if spec_match:
                    name = spec_match.group(1).strip()
            if name:
                name_clean = re.sub(r'[\n\r]', ' ', name).strip()
                name_clean = re.sub(r'\s{2,}', ' ', name_clean)[:60]
                data["top3_products"].append({
                    "rank": len(data["top3_products"]) + 1,
                    "product_name": name_clean,
                    "review_or_sales_count": f"{count}万+",
                })

        # 如果JD格式没找到，尝试天猫格式
        if not data["top3_products"]:
            # 天猫格式: "月销量XX万+" 或 "已售XX"
            tmall_matches = re.findall(
                r'(.{0,50}?)\s*(?:月销量|已售|销量)\s*[：:]*\s*(\d+[\.\d]*)\s*[万千]?\s*\+?',
                text
            )
            for name, count in tmall_matches[:3]:
                name_clean = re.sub(r'[\n\r]', ' ', name).strip()[:60]
                data["top3_products"].append({
                    "rank": len(data["top3_products"]) + 1,
                    "product_name": name_clean,
                    "review_or_sales_count": f"{count}{'万+' if '万' not in count else ''}",
                })

        # 去重（按产品名相似度）
        seen_names = set()
        unique_products = []
        for p in data["top3_products"]:
            key = re.sub(r'\d+g|\d+支|\d+袋|规格|颜色|尺寸', '', p["product_name"])
            if key not in seen_names:
                seen_names.add(key)
                unique_products.append(p)
        data["top3_products"] = unique_products[:3]

        # 产品差异化判断
        if len(data["top3_products"]) >= 2:
            names = [p["product_name"] for p in data["top3_products"]]
            data["products_differentiated"] = _are_products_differentiated(names)

        # 合计评价数
        total = 0
        for p in data["top3_products"]:
            cnt = str(p.get("review_or_sales_count", ""))
            try:
                num_str = cnt.replace(',', '').replace('万+', '').replace('万', '').replace('+', '')
                num = float(num_str)
                if '万' in cnt:
                    num *= 10000
                total += num
            except (ValueError, AttributeError):
                pass
        data["top3_total"] = int(total) if total > 0 else ""

        return data


def _are_products_differentiated(names: list) -> bool:
    """判断产品名是否确实不同（非同一产品的不同SKU）"""
    if len(names) < 2:
        return True

    for i in range(len(names)):
        for j in range(i + 1, len(names)):
            n1 = names[i].lower().replace(' ', '')
            n2 = names[j].lower().replace(' ', '')
            # 去除常见 SKU 后缀（规格/颜色/尺寸）
            for suffix in [r'[\d]+ml', r'[\d]+g', r'[\d]+kg', r'[\d]+cm',
                           r'[\d]+mm', r'[\d]+片', r'[\d]+粒', r'[\d]+包',
                           r'白色', r'黑色', r'红色', r'蓝色', r'绿色',
                           r'大号', r'中号', r'小号', r'加大', r'标准']:
                n1 = re.sub(suffix, '', n1)
                n2 = re.sub(suffix, '', n2)

            if n1 == n2:
                return False
            # 字符串相似度
            if _similarity(n1, n2) > 0.7:
                return False
    return True


def _similarity(a: str, b: str) -> float:
    """简单字符串相似度（公共子序列比例）"""
    if not a or not b:
        return 0.0
    shorter = min(a, b, key=len)
    longer = max(a, b, key=len)
    if len(longer) == 0:
        return 1.0
    # 公共字符数
    common = sum(1 for c in shorter if c in longer)
    return common / len(longer)


# ======================================================================
# 授权书字段提取
# ======================================================================

AUTHORIZATION_FIELDS = [
    ("trademark_registration_number", [
        (r'(?:商标注册号|注册号|商标编号|商标号)\s*[：:]\s*(\d{5,20})', "注册号", 1),
        (r'第\s*(\d{5,20})\s*号', "第X号", 1),
    ]),
    ("authorized_company", [
        (r'(?:被授权方|被授权公司|被许可方|授权对象)\s*[：:]\s*(\S.{2,60}?)(?:\n|$)', "被授权方", 1),
        (r'授权\s*(\S.{2,40}?(?:有限公司|有限责任公司))', "授权X公司", 1),
    ]),
    ("authorization_start_date", [
        (r'(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)\s*[—\-~至到]', "段开始", 1),
        (r'(?:授权开始|开始日期|起始日期)\s*[：:]\s*(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "开始", 1),
    ]),
    ("authorization_end_date", [
        (r'[—\-~至到]\s*(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "段结束", 1),
        (r'(?:授权截止|截止日期|终止日期|结束日期)\s*[：:]\s*(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "截止", 1),
    ]),
    ("authorization_scope", [
        (r'(?:授权范围|授权内容|授权产品|授权品类)\s*[：:]\s*(\S.{1,200}?)(?:\n\s*\n|\n\S{1,3}[：:])', "范围", 1),
    ]),
]


class AuthorizationExtractor(FieldExtractor):
    """授权书字段提取"""

    def extract(self) -> dict:
        result = {
            "document_type": "授权书",
            "extracted_at": datetime.now().isoformat(),
            "source": self.source_path,
        }

        for field_name, patterns in AUTHORIZATION_FIELDS:
            result[field_name] = self._find_field(patterns)

        # 日期合规性预检
        end_date = result.get("authorization_end_date", {}).get("value", "")
        result["date_compliance"] = _check_dec31_compliance(end_date)

        return result


# ======================================================================
# 商标证字段提取
# ======================================================================

TRADEMARK_FIELDS = [
    ("registration_number", [
        (r'(?:注册号|商标注册号|证书号)\s*[：:]\s*(\d{5,20})', "注册号", 1),
        (r'第\s*(\d{5,20})\s*号', "第X号", 1),
    ]),
    ("trademark_name", [
        (r'(?:商标名称|商标|商标图样)\s*[：:]\s*(\S.{1,40}?)(?:\n|$)', "商标名", 1),
    ]),
    ("category", [
        (r'(?:核定使用商品|核定使用类别|商品/服务类别).{0,10}?第\s*(\d{1,2})\s*类', "类别", 1),
        (r'核定使用商品.*?第\s*(\d{1,2})\s*类', "核定类别", 1),
    ]),
    ("owner", [
        (r'(?:注册人|权利人|商标权人|申请人)\s*[：:]\s*(\S.{2,60}?)(?:\n|$)', "权利人", 1),
        (r'(?:注册人|权利人)[：:\s]*(\S.{2,40}?(?:有限公司|有限责任公司|股份公司))', "权利人X公司", 1),
    ]),
    ("validity_period", [
        (r'(?:有效期|专用权期限|注册有效期)\s*[：:]\s*(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?\s*[—\-~至到]\s*\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "有效期", 1),
    ]),
    ("registration_date", [
        (r'(?:注册日期|发证日期|公告日期)\s*[：:]\s*(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "注册日期", 1),
    ]),
]


class TrademarkExtractor(FieldExtractor):
    """商标证字段提取"""

    def extract(self) -> dict:
        result = {
            "document_type": "商标证",
            "extracted_at": datetime.now().isoformat(),
            "source": self.source_path,
        }

        for field_name, patterns in TRADEMARK_FIELDS:
            result[field_name] = self._find_field(patterns)

        return result


# ======================================================================
# 质检报告字段提取
# ======================================================================

QUALITY_REPORT_FIELDS = [
    ("testing_institution", [
        (r'(?:检测机构|检验机构|委托检测单位|检测单位)\s*[：:]\s*(\S.{2,60}?)(?:\n|$)', "检测机构", 1),
        (r'(?:机构名称|实验室名称)\s*[：:]\s*(\S.{2,60}?)(?:\n|$)', "机构名", 1),
    ]),
    ("report_number", [
        (r'(?:报告编号|报告号|检测报告编号)\s*[：:]\s*(\S.{5,30}?)(?:\n|$)', "报告号", 1),
    ]),
    ("product_name", [
        (r'(?:产品名称|样品名称|委托产品|检测产品)\s*[：:]\s*(\S.{2,80}?)(?:\n|$)', "产品名", 1),
    ]),
    ("production_unit", [
        (r'(?:生产单位|生产企业|生产商|制造商|委托单位)\s*[：:]\s*(\S.{2,60}?)(?:\n|$)', "生产单位", 1),
        (r'(?:生产单位|委托单位)[：:]*\s*(----------|—{2,}|\.{3,})', "空白生产单位", 1),
    ]),
    ("testing_standard", [
        (r'(?:检验依据|检测依据|检测标准|检验标准)\s*[：:]\s*(\S.{3,100}?)(?:\n|$)', "检测标准", 1),
        (r'(GB\s*[/T]*\s*\d{4,}[.\-]\d{4})', "国标号", 1),
        (r'(QB\s*[/T]*\s*\d{4,}[.\-]\d{4})', "轻工标准号", 1),
    ]),
    ("test_result", [
        (r'(?:检验结论|检测结论|检验结果|检测结果)\s*[：:]\s*(\S.{1,100}?)(?:\n|$)', "结论", 1),
        (r'(符合|合格|通过|达标|不符合|不合格|不通过)', "结论简写", 1),
    ]),
    ("report_date", [
        (r'(?:报告日期|检测日期|签发日期|检验日期)\s*[：:]\s*(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "报告日期", 1),
    ]),
    ("certification", [
        (r'(CMA|CNAS|CAL)', "认证标志", 1),
        (r'(?:资质认定|认证).{0,5}(CMA|CNAS)', "认证", 1),
    ]),
    ("has_qr_code", [
        (r'(?:二维码|QR码|条形码|扫码)', "二维码", 0),
    ]),
    ("has_url", [
        (r'(?:网址|网站|链接|http)[：:]*\s*(https?://\S+)', "URL", 1),
        (r'((?:www\.|http)\S{5,60}?(?:\.com|\.cn|\.org|\.net)\S*)', "URL模糊", 1),
    ]),
]


class QualityReportExtractor(FieldExtractor):
    """质检报告字段提取"""

    def extract(self) -> dict:
        result = {
            "document_type": "质检报告",
            "extracted_at": datetime.now().isoformat(),
            "source": self.source_path,
        }

        for field_name, patterns in QUALITY_REPORT_FIELDS:
            result[field_name] = self._find_field(patterns)

        # 真实报告常把检测机构、报告日期或最终结论放在非标准位置；补充保守回退。
        if not result["testing_institution"].get("found"):
            result["testing_institution"] = self._find_field([
                (r'([\u4e00-\u9fff]{2,}(?:检测|检验)[\u4e00-\u9fff]*(?:有限责任公司|有限公司|股份有限公司))', "检测机构名称", 1),
            ])
        if not result["report_date"].get("found"):
            result["report_date"] = self._find_field([
                (r'(?:报告签发时间|报告日期|签发日期|检测完成日期)\s*[：:]?\s*\D{0,8}(\d{4}[.\-/年]\d{1,2}[.\-/月]\d{1,2}[日]?)', "报告日期", 1),
            ])
        if not result["testing_standard"].get("found"):
            result["testing_standard"] = self._find_field([
                (r'((?:GB|QB)\s*[/T]*\s*\d{4,}[.\-]\d{4})', "国标号", 1),
            ])
        if (not result["test_result"].get("found") or
                "请参见" in result["test_result"].get("value", "")):
            result["test_result"] = self._find_field([
                (r'(符合|合格|通过|达标|不符合|不合格|不通过)', "结论简写", 1),
            ])
        number = result["report_number"].get("value", "")
        if number:
            result["report_number"]["value"] = re.sub(r'\s*第\s*\d+\s*页.*$', '', number).strip()

        # 合规预检
        result["compliance_check"] = self._compliance_check(result)

        return result

    def _compliance_check(self, fields: dict) -> dict:
        """质检报告合规性预检"""
        check = {"all_passed": True, "checks": []}

        # 1. CMA/CNAS 认证
        cert = fields.get("certification", {}).get("value", "")
        # CMA/CNAS 常是图形、艺术字或免责声明文字；OCR 命中不是认证结论。
        negative_hint = bool(re.search(r'(无|未获|不具备)\s*(?:CMA|CNAS)', self.full_text, re.I))
        check["checks"].append({
            "check": "CMA/CNAS认证",
            "passed": False,
            "detail": "OCR提示无CMA/CNAS或免责声明，必须人工目检原件" if negative_hint else ("OCR识别到%s，必须人工目检原件确认" % cert if cert else "OCR未识别到标识，必须人工目检原件"),
            "manual_review_required": True,
        })

        # 2. 检验依据为国标/行标
        standard = fields.get("testing_standard", {}).get("value", "")
        has_standard = bool(re.search(r'(GB|QB)', standard))
        check["checks"].append({
            "check": "检验依据为国标/行标",
            "passed": has_standard,
            "detail": standard[:100] if has_standard else "未检测到GB/QB标准",
        })

        # 3. 结论为合格
        result_text = fields.get("test_result", {}).get("value", "")
        is_pass = bool(re.search(r'(符合|合格|通过|达标)', result_text))
        check["checks"].append({
            "check": "结论合格",
            "passed": is_pass,
            "detail": result_text[:80] if is_pass else "结论不明确或不合格",
        })

        # 4. 有二维码或链接
        has_qr = fields.get("has_qr_code", {}).get("found", False)
        has_url = fields.get("has_url", {}).get("found", False)
        has_verification = has_qr or has_url
        check["checks"].append({
            "check": "有二维码或查询链接",
            "passed": has_verification,
            "detail": "二维码" if has_qr else ("链接" if has_url else "未检测到"),
        })

        check["all_passed"] = all(c["passed"] for c in check["checks"])
        return check


# ======================================================================
# 日期合规检查
# ======================================================================

def _check_dec31_compliance(end_date_str: str) -> dict:
    """检查授权截止日期是否为当年12月31日"""
    if not end_date_str:
        return {"compliant": False, "reason": "未提取到截止日期", "value": ""}

    # 标准化日期
    date_str = end_date_str.replace('年', '-').replace('月', '-').replace('日', '')
    date_str = date_str.replace('.', '-').replace('/', '-')

    # 尝试多种日期格式
    patterns = [
        r'(\d{4})-(\d{1,2})-(\d{1,2})',
        r'(\d{4})\.(\d{1,2})\.(\d{1,2})',
        r'(\d{4})/(\d{1,2})/(\d{1,2})',
    ]

    for pat in patterns:
        m = re.search(pat, date_str)
        if m:
            month = int(m.group(2))
            day = int(m.group(3))
            is_dec31 = (month == 12 and day == 31)
            return {
                "compliant": is_dec31,
                "value": f"{m.group(1)}-{m.group(2)}-{m.group(3)}",
                "month": month,
                "day": day,
                "reason": "" if is_dec31 else f"截止日期为 {month}月{day}日，非12月31日",
            }

    return {"compliant": False, "reason": f"无法解析日期格式: {end_date_str}", "value": end_date_str}


# ======================================================================
# 文档类型自动检测
# ======================================================================

def auto_detect_type(data: dict, path: str = "") -> str:
    """基于文件名和内容自动判断文档类型"""
    fname = os.path.basename(path).lower() if path else ""
    full_text = ""

    if "all_text" in data:
        full_text = data["all_text"]
    elif "texts" in data:
        full_text = "\n".join(data["texts"])
    elif "pages" in data:
        full_text = "\n".join(p.get("text", "") for p in data["pages"])
    elif "content" in data:
        full_text = data["content"]

    # 文件名优先级最高
    if any(kw in fname for kw in ['爱企查', 'aiqicha', '企查查', '商标查询', '企业信用']):
        return "aiqicha"
    if any(kw in fname for kw in ['申请书', '入驻', '申请表']):
        return "application"
    if any(kw in fname for kw in ['授权书', '授权']):
        return "authorization"
    if any(kw in fname for kw in ['商标证', '商标注册证', '商标证书', 'trademark']):
        return "trademark"
    if any(kw in fname for kw in ['质检', '检测报告', '检验报告', '测试报告', 'quality']):
        return "quality_report"

    # 内容特征判断
    if '统一社会信用代码' in full_text or '商标状态' in full_text:
        return "aiqicha"
    if '入驻申请书' in full_text or '入驻申请' in full_text:
        return "application"
    if '授权书' in full_text and ('被授权' in full_text or '授权方' in full_text):
        return "authorization"
    if '商标注册证' in full_text or '核定使用商品' in full_text:
        return "trademark"
    if '检测报告' in full_text or '检验报告' in full_text or 'CMA' in full_text:
        return "quality_report"

    return "unknown"


# ======================================================================
# 统一入口
# ======================================================================

EXTRACTORS = {
    "aiqicha": AiqichaExtractor,
    "application": ApplicationExtractor,
    "authorization": AuthorizationExtractor,
    "trademark": TrademarkExtractor,
    "quality_report": QualityReportExtractor,
}


def extract_fields(json_path: str, doc_type: str = "auto",
                   output_dir: str = None) -> dict:
    """
    从提取结果 JSON 中抽取结构化字段。

    参数：
      json_path:  extract_all.py 或 ocr_image.py 输出的 JSON 文件路径
      doc_type:   文档类型（aiqicha/application/authorization/trademark/quality_report/auto）
      output_dir: 输出目录（默认与输入同目录）

    返回：
      结构化字段字典
    """

    # 读取输入
    with open(json_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    # 自动检测类型
    if doc_type == "auto":
        doc_type = auto_detect_type(data, json_path)

    # 选择提取器
    extractor_cls = EXTRACTORS.get(doc_type)
    if not extractor_cls:
        return {
            "error": f"不支持的文档类型: {doc_type}",
            "supported_types": list(EXTRACTORS.keys()) + ["auto"],
            "detected_type": doc_type,
        }

    extractor = extractor_cls(data, json_path)
    result = extractor.extract()
    result["detected_type"] = doc_type

    # 输出
    out_dir = output_dir or os.path.dirname(json_path) or "."
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(json_path))[0]
    # 避免双重后缀 (_extracted_fields)
    base = re.sub(r'_extracted$', '', base)
    base = re.sub(r'_ocr$', '', base)
    base = re.sub(r'_text$', '', base)
    out_path = os.path.join(out_dir, f"{base}_fields.json")

    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print(f"字段提取完成 → {out_path}")
    print(f"文档类型: {doc_type}")

    # 摘要：列出所有提取到的字段
    for key, val in result.items():
        if key.startswith("_") or key in ("detected_type", "document_type", "extracted_at", "source"):
            continue
        if isinstance(val, dict) and "value" in val:
            status = "[OK]" if val.get("found") else "[MISS]"
            v = val.get("value", "")[:80]
            print(f"  {status} {key}: {v}")
        elif isinstance(val, list):
            print(f"  📋 {key}: {len(val)} 项")
        elif isinstance(val, dict):
            print(f"  📋 {key}: {json.dumps(val, ensure_ascii=False)[:100]}")

    return result


# ======================================================================
# CLI
# ======================================================================

def main():
    import argparse
    import sys as _sys

    # Fix Windows GBK encoding issue — emoji characters like ❌/✅ break GBK
    if hasattr(_sys.stdout, "reconfigure"):
        try:
            _sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(
        description="文档结构化字段提取工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
文档类型:
  aiqicha          爱企查截图（OCR结果）
  application      入驻申请书（PDF提取结果）
  authorization    授权书（PDF提取结果）
  trademark        商标证（PDF提取结果）
  quality_report   质检报告（PDF提取结果）
  auto             自动检测（默认）

示例:
  python extract_fields.py 爱企查数据_ocr.json --type aiqicha
  python extract_fields.py 申请书_extracted.json --type application
  python extract_fields.py 质检报告_extracted.json --type auto
        """
    )
    parser.add_argument("json_path", help="extract_all.py 或 ocr_image.py 输出的 JSON 文件")
    parser.add_argument("--type", dest="doc_type", default="auto",
                        choices=list(EXTRACTORS.keys()) + ["auto"],
                        help="文档类型（默认: auto 自动检测）")
    parser.add_argument("--output-dir", "-o", default=None, help="输出目录")

    args = parser.parse_args()

    if not os.path.isfile(args.json_path):
        print(f"错误: 文件不存在 → {args.json_path}")
        sys.exit(1)

    extract_fields(args.json_path, doc_type=args.doc_type, output_dir=args.output_dir)


if __name__ == '__main__':
    main()




