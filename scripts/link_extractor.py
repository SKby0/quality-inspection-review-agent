#!/usr/bin/env python3
"""
URL 综合提取器 — 品牌入驻审核专用
====================================

从三个来源聚合、标准化、验证 URL:
  1. QR 码解码结果（来自 qr_scanner.py 的输出 JSON）
  2. OCR/PDF 提取的文本中的印刷 URL
  3. PDF 内部超链接（通过 PyMuPDF 提取）

处理流程:
  - URL 格式标准化（去 OCR 噪点、中文符号转 ASCII、自动补全协议）
  - SSRF 防护（拦截内网/私有 IP）
  - 裸域名过滤（仅有域名无路径 → 跳过，这些是网站引用而非验证链接）
  - 去重（按 normalized_url）
  - 链接分类（QR_CODE / PRINTED_URL / PDF_LINK）

依赖:
  pip install pymupdf    (仅 PDF 超链接提取需要)

用法:
  # 从 qr_scanner.py 的 JSON 输出提取
  python link_extractor.py --qr-json qr_result.json

  # 从 OCR 文本提取
  python link_extractor.py --ocr-text "报告全文..."

  # 从 PDF 提取超链接
  python link_extractor.py --pdf 质检报告.pdf

  # 组合使用
  python link_extractor.py --qr-json qr.json --ocr-text ocr.txt --pdf 报告.pdf

  # 从 stdin 读取 OCR 文本
  type ocr_result.json | python link_extractor.py --ocr-stdin

输出 JSON 格式:
{
  "links": [
    {
      "original_url": "https:/ /example.com/report/123",
      "normalized_url": "https://example.com/report/123",
      "source_type": "QR_CODE",
      "page": 1,
      "valid": true,
      "blocked_reason": null
    }
  ],
  "summary": {
    "total": 5,
    "valid": 4,
    "blocked": 1,
    "by_source": {"QR_CODE": 2, "PRINTED_URL": 3, "PDF_LINK": 0}
  }
}
"""

import json
import ipaddress
import logging
import re
import sys
import os
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("link_extractor")

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

# URL 正则（匹配 https?://... 和 www.... 开头的）
URL_PATTERN = re.compile(
    r"https?://[^\s\n\r一-鿿　-ヿ＀-￯，。；：！？〉】）》\"'<>]+"
    r"|"
    r"(?:www\.)[^\s\n\r一-鿿　-ヿ＀-￯，。；：！？〉】）》\"'<>]+",
    re.IGNORECASE,
)

# SSRF 防护：拦截的内网地址段
BLOCKED_NETWORKS = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("224.0.0.0/4"),   # Multicast
    ipaddress.ip_network("240.0.0.0/4"),   # Reserved
]

BLOCKED_HOSTNAMES = {"localhost", "127.0.0.1", "0.0.0.0", "[::1]"}

# 裸域名 → 自动补协议的 TLD 白名单
KNOWN_TLDS = {".com", ".cn", ".net", ".org", ".gov.cn", ".com.cn", ".net.cn",
              ".org.cn", ".edu.cn", ".cc", ".top", ".xyz", ".info", ".biz",
              ".io", ".co", ".me", ".tv", ".ai"}


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class ExtractedLink:
    """提取并验证后的单条 URL"""
    original_url: str
    normalized_url: str
    source_type: str   # QR_CODE | PRINTED_URL | PDF_LINK
    page: int | None = None
    valid: bool = True
    blocked_reason: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# URL 标准化
# ---------------------------------------------------------------------------

def normalize_url(raw: str) -> str:
    """
    标准化 URL 字符串。

    - 去首尾空白
    - 去除 OCR 产生的尾部噪点标点
    - 中文/Unicode 破折号转 ASCII
    - 去除 OCR 引入的空格（但保留 :// 协议分隔符）
    - 裸域名自动补全 https://
    - IP 地址链接自动补全 http://
    """
    url = raw.strip()

    if not url:
        return ""

    # 去除 OCR 常见的尾部噪点
    url = re.sub(r"[。，,;；、。.!！?？]+$", "", url)
    url = url.rstrip(".)'\"[]")

    # 中文/Unicode 破折号 → ASCII
    url = url.replace("—", "-").replace("–", "-").replace("－", "-")

    # 去除 OCR 引入的多余空格
    if "://" in url:
        prefix, rest = url.split("://", 1)
        rest = re.sub(r"\s+", "", rest)
        url = f"{prefix}://{rest}"
    else:
        url = re.sub(r"\s+", "", url)

    # 自动补全协议
    if not url.startswith(("http://", "https://")):
        if url.startswith("www."):
            url = f"https://{url}"
        elif re.match(r"^[a-zA-Z0-9][-a-zA-Z0-9]+\.[a-zA-Z]{2,}", url):
            # 检查是否匹配已知 TLD
            matched = False
            url_lower = url.lower()
            for tld in sorted(KNOWN_TLDS, key=len, reverse=True):
                domain_part = url_lower.split("/")[0].split(":")[0]
                if domain_part.endswith(tld):
                    matched = True
                    break
            if matched:
                url = f"https://{url}"
        elif re.match(r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}(:\d+)?/", url):
            # IP 地址链接
            url = f"http://{url}"

    return url


# ---------------------------------------------------------------------------
# SSRF 防护
# ---------------------------------------------------------------------------

def is_url_blocked(url: str) -> tuple[bool, str | None]:
    """
    SSRF 防护检查。

    Returns:
        (blocked: bool, reason: str | None)
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return True, "INVALID_URL"

    # 拒绝非 HTTP 协议
    if parsed.scheme not in ("http", "https", ""):
        return True, f"BLOCKED_SCHEME:{parsed.scheme}"

    hostname = parsed.hostname
    if not hostname:
        if parsed.scheme:
            return True, "NO_HOSTNAME"
        # 尝试从 path 提取 hostname
        hostname = parsed.path.split("/")[0] if parsed.path else ""

    if not hostname:
        return True, "NO_HOSTNAME"

    # 检查 hostnames 黑名单
    if hostname.lower() in BLOCKED_HOSTNAMES:
        return True, f"BLOCKED_HOSTNAME:{hostname}"

    # 检查 IP 地址
    try:
        ip_addr = ipaddress.ip_address(hostname)
        for network in BLOCKED_NETWORKS:
            if ip_addr in network:
                return True, f"BLOCKED_IP:{hostname}"
    except ValueError:
        # 不是 IP，进行 DNS 解析检查
        try:
            from socket import getaddrinfo, IPPROTO_TCP
            addrs = getaddrinfo(hostname, None, proto=IPPROTO_TCP)
            for addr_info in addrs:
                addr_str = addr_info[4][0]
                try:
                    ip = ipaddress.ip_address(addr_str)
                    for network in BLOCKED_NETWORKS:
                        if ip in network:
                            return True, f"BLOCKED_RESOLVED_IP:{addr_str}"
                except ValueError:
                    pass
        except Exception:
            # DNS 解析失败不拦截（可能是合法的离线链接）
            pass

    return False, None


# ---------------------------------------------------------------------------
# 文本 URL 提取
# ---------------------------------------------------------------------------

def extract_urls_from_text(text: str) -> list[str]:
    """从纯文本中提取所有 URL"""
    if not text:
        return []
    matches = URL_PATTERN.findall(text)
    urls = []
    for m in matches:
        if isinstance(m, tuple):
            m = m[0] if m[0] else m[1]
        url = m.strip()
        if url:
            urls.append(url)
    return urls


# ---------------------------------------------------------------------------
# PDF 超链接提取
# ---------------------------------------------------------------------------

def extract_pdf_links(pdf_path: Path) -> list[dict]:
    """
    使用 PyMuPDF 提取 PDF 中的可点击超链接。

    Returns:
        [{"url": "...", "page": 1, "rect": [x1,y1,x2,y2]}, ...]
    """
    try:
        import fitz
    except ImportError:
        logger.warning("PyMuPDF 未安装，跳过 PDF 超链接提取")
        return []

    if not pdf_path.exists():
        logger.warning("PDF 文件不存在: %s", pdf_path)
        return []

    links = []
    doc = fitz.open(str(pdf_path))
    try:
        for page_num in range(len(doc)):
            page = doc[page_num]
            for link in page.get_links():
                uri = link.get("uri", "")
                if uri:
                    links.append({
                        "url": uri,
                        "page": page_num + 1,
                        "rect": list(link.get("from", [])),
                    })
    finally:
        doc.close()

    logger.info("从 PDF 提取 %d 个超链接: %s", len(links), pdf_path.name)
    return links


# ---------------------------------------------------------------------------
# 核心处理函数
# ---------------------------------------------------------------------------

def process_all_links(
    qr_json_path: str | None = None,
    qr_codes: list[dict] | None = None,
    ocr_text: str | None = None,
    ocr_text_path: str | None = None,
    pdf_path: str | None = None,
) -> dict:
    """
    从所有来源收集链接，标准化、验证、去重。

    Args:
        qr_json_path: qr_scanner.py 输出的 JSON 文件路径
        qr_codes: QR 码 dict 列表（直接传入，与 qr_json_path 二选一）
        ocr_text: OCR 文本字符串
        ocr_text_path: OCR 文本文件路径（与 ocr_text 二选一）
        pdf_path: PDF 文件路径（用于提取超链接）

    Returns:
        {"links": [...], "summary": {...}}
    """
    raw_links: list[tuple[str, str, int | None]] = []  # (url, source_type, page)

    # Source 1: QR 码
    qr_data = qr_codes or []
    if qr_json_path:
        try:
            with open(qr_json_path, 'r', encoding='utf-8') as f:
                qr_json = json.load(f)
            # 兼容两种格式: 顶层有 qr_codes 数组，或者在 results[].qr_codes 中
            if "qr_codes" in qr_json:
                qr_data = qr_json["qr_codes"]
            elif "results" in qr_json:
                for r in qr_json["results"]:
                    qr_data.extend(r.get("qr_codes", []))
        except Exception as e:
            logger.warning("读取 QR JSON 失败: %s", e)

    for qr in qr_data:
        raw_value = qr.get("raw_value", "") or qr.get("normalized_value", "")
        page = qr.get("page")
        if raw_value:
            raw_links.append((raw_value, "QR_CODE", page))

    # Source 2: OCR 文本中的印刷 URL
    text = ocr_text or ""
    if ocr_text_path:
        try:
            text = Path(ocr_text_path).read_text(encoding='utf-8')
        except Exception as e:
            logger.warning("读取 OCR 文本文件失败: %s", e)

    # 如果传入了 OCR JSON（来自 extract_all.py 的 _extracted.json），提取 all_text
    if not text and ocr_text_path and ocr_text_path.endswith('.json'):
        try:
            data = json.loads(Path(ocr_text_path).read_text(encoding='utf-8'))
            text = data.get("all_text", data.get("text", ""))
            if not text:
                # 尝试从 pages 拼接
                pages = data.get("pages", [])
                text = "\n".join(p.get("text", "") for p in pages)
        except Exception:
            pass

    if text:
        urls = extract_urls_from_text(text)
        for url in urls:
            raw_links.append((url, "PRINTED_URL", None))
        logger.info("从 OCR 文本提取 %d 个 URL", len(urls))

    # Source 3: PDF 超链接
    if pdf_path:
        pdf_file = Path(pdf_path)
        if pdf_file.exists() and pdf_file.suffix.lower() == '.pdf':
            pdf_links = extract_pdf_links(pdf_file)
            for pl in pdf_links:
                raw_links.append((pl["url"], "PDF_LINK", pl.get("page")))

    # --- 标准化、验证、去重 ---
    seen: set[str] = set()
    result_links: list[ExtractedLink] = []

    for raw_url, source_type, page in raw_links:
        normalized = normalize_url(raw_url)

        # 跳过空值
        if not normalized:
            continue

        # 只保留 HTTP(S) 链接
        if not normalized.startswith(("http://", "https://")):
            continue

        # 跳过裸域名（无路径）= 网站引用而非报告验证链接
        parsed = urlparse(normalized)
        path = parsed.path.rstrip("/")
        if not path or path == "":
            logger.debug("跳过裸域名 URL (非验证链接): %s", normalized[:80])
            continue

        # 去重
        dedup_key = normalized.lower().rstrip("/")
        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        # SSRF 验证
        blocked, reason = is_url_blocked(normalized)
        link = ExtractedLink(
            original_url=raw_url,
            normalized_url=normalized,
            source_type=source_type,
            page=page,
            valid=not blocked,
            blocked_reason=reason,
        )
        result_links.append(link)

        if blocked:
            logger.warning("拦截 URL: %s → %s (%s)", raw_url[:80], normalized[:80], reason)
        else:
            logger.info("有效 URL: %s → %s [%s]", raw_url[:60], normalized[:60], source_type)

    # 统计
    by_source = {"QR_CODE": 0, "PRINTED_URL": 0, "PDF_LINK": 0}
    for l in result_links:
        by_source[l.source_type] = by_source.get(l.source_type, 0) + 1

    summary = {
        "total": len(result_links),
        "valid": sum(1 for l in result_links if l.valid),
        "blocked": sum(1 for l in result_links if not l.valid),
        "by_source": by_source,
    }

    logger.info("链接处理完成: %d 条, %d 有效, %d 被拦截", summary["total"], summary["valid"], summary["blocked"])

    return {
        "links": [l.to_dict() for l in result_links],
        "summary": summary,
    }


# ---------------------------------------------------------------------------
# 便捷函数（供其他脚本 import）
# ---------------------------------------------------------------------------

def extract_links(
    qr_json_path: str | None = None,
    ocr_text: str | None = None,
    pdf_path: str | None = None,
) -> dict:
    """便捷函数：从三个来源提取链接。"""
    return process_all_links(
        qr_json_path=qr_json_path,
        ocr_text=ocr_text,
        pdf_path=pdf_path,
    )


def get_valid_urls(result: dict) -> list[str]:
    """从 process_all_links 结果中提取有效 URL 列表。"""
    return [l["normalized_url"] for l in result.get("links", []) if l.get("valid")]


# ============================================================================
# CLI
# ============================================================================

def main():
    import argparse

    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(
        description="URL 综合提取器 — QR码 + OCR文本 + PDF超链接",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  # 从 qr_scanner.py 的 JSON 输出提取 URL
  python link_extractor.py --qr-json qr_result.json

  # 从 OCR 提取的文本中提取 URL
  python link_extractor.py --ocr-text "报告内容 https://example.com/report/123 ..."

  # 从文件读取 OCR 文本
  python link_extractor.py --ocr-file ocr_extracted.json

  # 从 PDF 提取超链接
  python link_extractor.py --pdf 质检报告.pdf

  # 全源提取
  python link_extractor.py --qr-json qr.json --ocr-file ocr.json --pdf 报告.pdf

  # 输出到文件
  python link_extractor.py --qr-json qr.json -o links.json
        """
    )
    parser.add_argument("--qr-json", default=None, help="qr_scanner.py 输出的 JSON 文件")
    parser.add_argument("--ocr-text", default=None, help="OCR/提取的文本字符串")
    parser.add_argument("--ocr-file", default=None, help="OCR/提取的文本文件（txt 或 _extracted.json）")
    parser.add_argument("--ocr-stdin", action="store_true", help="从 stdin 读取 OCR 文本")
    parser.add_argument("--pdf", default=None, help="PDF 文件路径（提取超链接）")
    parser.add_argument("--output", "-o", default=None, help="结果 JSON 输出路径")
    parser.add_argument("--json", "-j", action="store_true", help="仅输出 JSON（抑制日志）")
    parser.add_argument("--urls-only", action="store_true", help="仅输出有效 URL 列表（每行一个）")

    args = parser.parse_args()

    if args.json:
        logger.setLevel(logging.ERROR)

    # 处理 stdin
    ocr_text = args.ocr_text
    ocr_text_path = args.ocr_file
    if args.ocr_stdin:
        try:
            ocr_text = sys.stdin.read()
        except Exception as e:
            logger.error("读取 stdin 失败: %s", e)

    result = process_all_links(
        qr_json_path=args.qr_json,
        ocr_text=ocr_text,
        ocr_text_path=ocr_text_path,
        pdf_path=args.pdf,
    )

    # 输出
    if args.urls_only:
        for link in result["links"]:
            if link["valid"]:
                print(link["normalized_url"])
    else:
        json_output = json.dumps(result, ensure_ascii=False, indent=2)

        if args.output:
            Path(args.output).parent.mkdir(parents=True, exist_ok=True)
            Path(args.output).write_text(json_output, encoding='utf-8')
            print(f"结果已保存: {args.output}", file=sys.stderr)

        print(json_output)

    # 摘要到 stderr
    s = result["summary"]
    print(f"\n共 {s['total']} 个链接: {s['valid']} 有效, {s['blocked']} 被拦截", file=sys.stderr)
    print(f"来源: QR={s['by_source'].get('QR_CODE',0)}, 印刷URL={s['by_source'].get('PRINTED_URL',0)}, PDF链接={s['by_source'].get('PDF_LINK',0)}", file=sys.stderr)


if __name__ == '__main__':
    main()
