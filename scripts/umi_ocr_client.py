#!/usr/bin/env python3
"""
Umi-OCR 本地服务客户端 — 品牌入驻审核专用
============================================

职责分离：Umi-OCR 作为独立后台进程运行，本脚本仅做 HTTP 调用 + 结果处理。
不依赖 torch / PaddleOCR / Tesseract，彻底解决 DLL 兼容问题。

Umi-OCR 下载（如未安装）: https://github.com/hiroi-sora/Umi-OCR

API 端点（默认）:
  - OCR 图片: POST http://127.0.0.1:1224/api/ocr
  - 健康检查: GET  http://127.0.0.1:1224/

用法：
  python umi_ocr_client.py <图片路径>                    # OCR 单张图片
  python umi_ocr_client.py <扫描件PDF> --dpi 200          # PDF 先渲染再OCR
  python umi_ocr_client.py <文件夹> --batch               # 批量处理
  python umi_ocr_client.py --health                        # 检查 Umi-OCR 是否运行

集成到 extract_all.py / scan_ocr.py:
  from umi_ocr_client import UmiOCRClient
  client = UmiOCRClient()
  result = client.ocr_file("商标证.pdf")

输出：{文件名}_umi_ocr.json
"""

import json
import sys
import os
import re
import time
import base64
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional, Union
from io import BytesIO

# ---------------------------------------------------------------------------
# HTTP 客户端（无第三方依赖，仅用标准库 urllib）
# ---------------------------------------------------------------------------

try:
    from urllib.request import Request, urlopen
    from urllib.error import URLError, HTTPError
except ImportError:
    from urllib2 import Request, urlopen, URLError, HTTPError


class UmiOCRClient:
    """Umi-OCR 本地 HTTP API 客户端"""

    def __init__(self, base_url: str = "http://127.0.0.1:1224", timeout: int = 60):
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self._available = None  # 缓存可用性检测结果

    # ---- 健康检查 ----

    def is_available(self, force_check: bool = False) -> bool:
        """检查 Umi-OCR 服务是否在运行"""
        if self._available is not None and not force_check:
            return self._available
        try:
            req = Request(f"{self.base_url}/", method='GET')
            req.add_header('User-Agent', 'BrandEntryReview/1.0')
            resp = urlopen(req, timeout=5)
            self._available = resp.status == 200
            return self._available
        except Exception:
            self._available = False
            return False

    # ---- 核心 OCR ----

    def ocr_image(self, image_path: str, *, options: dict = None) -> dict:
        """
        对单张图片执行 OCR。

        参数:
          image_path: 图片文件路径（支持 PNG/JPG/BMP/WEBP）
          options:    传递给 Umi-OCR 的额外参数（如 {"language": "zh-Hans"}）

        返回: {"text": "...", "confidence": 0.95, "blocks": [...], "method": "umi-ocr"}
        """
        if not os.path.isfile(image_path):
            return {"error": f"文件不存在: {image_path}"}

        if not self.is_available():
            return {"error": "Umi-OCR 服务不可用，请确认 Umi-OCR 已启动"}

        # 读取图片并转为 base64
        try:
            with open(image_path, 'rb') as f:
                img_data = f.read()
            img_b64 = base64.b64encode(img_data).decode('ascii')
        except Exception as e:
            return {"error": f"读取图片失败: {e}"}

        # 构造请求（Umi-OCR v2.x 使用 "base64" 字段名）
        payload = {
            "base64": img_b64,
        }
        if options:
            payload.update(options)

        try:
            req = Request(
                f"{self.base_url}/api/ocr",
                data=json.dumps(payload).encode('utf-8'),
                method='POST',
            )
            req.add_header('Content-Type', 'application/json')
            req.add_header('User-Agent', 'BrandEntryReview/1.0')

            resp = urlopen(req, timeout=self.timeout)
            raw = json.loads(resp.read().decode('utf-8'))

            # 解析 Umi-OCR 返回格式
            # 常见格式: {"code": 200, "data": [{"text": "...", "score": 0.95, "box": [...]}, ...]}
            return self._parse_response(raw)

        except HTTPError as e:
            return {"error": f"Umi-OCR HTTP {e.code}: {e.reason}"}
        except URLError as e:
            self._available = False
            return {"error": f"Umi-OCR 连接失败: {e.reason}"}
        except json.JSONDecodeError as e:
            return {"error": f"Umi-OCR 返回格式异常: {e}"}
        except Exception as e:
            return {"error": f"OCR 请求异常: {e}"}

    def _parse_response(self, raw: dict) -> dict:
        """解析 Umi-OCR 的返回数据（兼容 v2.x 格式）

        Umi-OCR v2.x 返回格式:
          {"code": 100, "data": [{"text": "...", "score": 0.95, "box": [[x1,y1],...], "end": ""}]}

        也兼容旧版格式:
          {"code": 200, "data": [{"text": "...", "confidence": 0.95}]}
        """
        result = {
            "text": "",
            "blocks": [],
            "confidence": 0.0,
            "method": "umi-ocr",
        }

        if isinstance(raw, str):
            result["text"] = raw.strip()
            return result

        # 检查响应码（100=成功, 200=成功, 802=缺少字段）
        code = raw.get("code", 200)
        if code not in (100, 200):
            result["error"] = raw.get("data", f"Umi-OCR 返回错误码 {code}")
            return result

        data = raw.get("data", raw)

        if isinstance(data, list):
            texts = []
            scores = []
            for item in data:
                if isinstance(item, dict):
                    t = item.get("text", "").strip()
                    # Umi-OCR v2.x 使用 "score" 字段，兼容 "confidence"
                    s = item.get("score", item.get("confidence", 0))
                    box = item.get("box", [])
                    end_marker = item.get("end", "")
                    if t:
                        texts.append(t)
                        try:
                            s = float(s)
                        except (TypeError, ValueError):
                            s = 0.0
                        scores.append(s)
                        result["blocks"].append({
                            "text": t,
                            "confidence": round(float(s), 4) if s else 0,
                            "box": box,
                            "end": end_marker,
                        })
                elif isinstance(item, str):
                    texts.append(item.strip())
                    result["blocks"].append({"text": item.strip(), "confidence": 0})
            result["text"] = "\n".join(texts)
            if scores:
                result["confidence"] = round(sum(scores) / len(scores), 4)

        elif isinstance(data, str):
            result["text"] = data.strip()

        elif isinstance(data, dict):
            result["text"] = data.get("text", "").strip()
            result["confidence"] = data.get("score", data.get("confidence", 0))

        return result

    # ---- PDF 支持（渲染 + OCR） ----

    def ocr_pdf(self, pdf_path: str, *, dpi: int = 200, page_range: tuple = None) -> dict:
        """
        对 PDF 文件逐页渲染为图片后 OCR。

        参数:
          pdf_path:   PDF 文件路径
          dpi:        渲染 DPI（150=快, 200=平衡, 300=高质量）
          page_range: (start, end) 页码范围（1-indexed），None=全部

        返回: {"pages": [...], "all_text": "...", "confidence": 0.95}
        """
        if not os.path.isfile(pdf_path):
            return {"error": f"文件不存在: {pdf_path}"}

        # 渲染 PDF 为图片
        try:
            import fitz
        except ImportError:
            return {"error": "fitz (PyMuPDF) 未安装，无法渲染PDF。请运行: pip install pymupdf"}

        result = {
            "_meta": {
                "file_name": os.path.basename(pdf_path),
                "dpi": dpi,
                "method": "umi-ocr",
                "extracted_at": datetime.now().isoformat(),
            },
            "pages": [],
            "all_text": "",
        }

        doc = None
        tmp_dir = tempfile.mkdtemp(prefix='umi_ocr_pdf_')
        all_texts = []
        all_scores = []

        try:
            doc = fitz.open(pdf_path)
            total_pages = len(doc)

            if page_range:
                start, end = page_range
                pages_to_process = range(max(0, start - 1), min(total_pages, end))
            else:
                pages_to_process = range(total_pages)

            for i in pages_to_process:
                page_num = i + 1
                page = doc[i]

                # 渲染
                zoom = dpi / 72.0
                mat = fitz.Matrix(zoom, zoom)
                pix = page.get_pixmap(matrix=mat)
                img_path = os.path.join(tmp_dir, f'page_{page_num:03d}.png')
                pix.save(img_path)

                # OCR
                ocr_result = self.ocr_image(img_path)
                page_data = {
                    "page": page_num,
                    "image_path": img_path,
                    "text": "",
                    "confidence": 0,
                    "blocks": [],
                }

                if "error" not in ocr_result:
                    page_data["text"] = ocr_result.get("text", "")
                    page_data["confidence"] = ocr_result.get("confidence", 0)
                    page_data["blocks"] = ocr_result.get("blocks", [])
                    if page_data["text"]:
                        all_texts.append(page_data["text"])
                    if page_data["confidence"]:
                        all_scores.append(page_data["confidence"])
                else:
                    page_data["error"] = ocr_result["error"]

                result["pages"].append(page_data)

            result["all_text"] = "\n\n".join(all_texts)
            result["page_count"] = total_pages
            result["text_pages"] = len([p for p in result["pages"] if p.get("text")])
            if all_scores:
                result["avg_confidence"] = round(sum(all_scores) / len(all_scores), 4)
            result["tmp_rendered_dir"] = tmp_dir  # 保留渲染图片供复用

        except Exception as e:
            result["error"] = f"PDF 处理失败: {e}"
        finally:
            if doc:
                doc.close()

        return result

    # ---- 统一入口 ----

    def ocr_file(self, file_path: str, *, dpi: int = 200, options: dict = None) -> dict:
        """
        自动判断文件类型并 OCR。
        支持: PNG, JPG, BMP, WEBP, PDF
        """
        ext = os.path.splitext(file_path)[1].lower()

        if ext == '.pdf':
            return self.ocr_pdf(file_path, dpi=dpi)
        elif ext in ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif'):
            return self.ocr_image(file_path, options=options)
        else:
            return {"error": f"不支持的文件类型: {ext}"}


# ============================================================================
# 便捷函数（可直接 import 使用）
# ============================================================================

# 全局单例
_default_client = None

def get_client(base_url: str = None) -> UmiOCRClient:
    """获取默认 UmiOCRClient 单例"""
    global _default_client
    if _default_client is None:
        kwargs = {}
        if base_url:
            kwargs['base_url'] = base_url
        _default_client = UmiOCRClient(**kwargs)
    return _default_client


def ocr_file(file_path: str, **kwargs) -> dict:
    """便捷函数：OCR 任意文件"""
    return get_client().ocr_file(file_path, **kwargs)


def ocr_and_save(file_path: str, output_dir: str = None, **kwargs) -> dict:
    """OCR 并保存结果到 JSON"""
    client = get_client()
    result = client.ocr_file(file_path, **kwargs)

    out_dir = output_dir or os.path.dirname(file_path) or "."
    base = os.path.splitext(os.path.basename(file_path))[0]
    out_path = os.path.join(out_dir, f"{base}_umi_ocr.json")

    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    return result


def ocr_batch(dir_path: str, **kwargs) -> list:
    """批量 OCR 文件夹中所有文件"""
    results = []
    exts = {'.pdf', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif'}
    for root, _, files in os.walk(dir_path):
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext in exts:
                fpath = os.path.join(root, fname)
                try:
                    r = ocr_and_save(fpath, **kwargs)
                    results.append(r)
                except Exception as e:
                    results.append({"file": fname, "error": str(e)})
    return results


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
        description="Umi-OCR 本地服务客户端 — 职责分离，零依赖 OCR",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
前提: 确保 Umi-OCR 已启动（默认端口 1224）

示例:
  python umi_ocr_client.py 商标证.png
  python umi_ocr_client.py 扫描件.pdf --dpi 200
  python umi_ocr_client.py 审核文件夹/ --batch
  python umi_ocr_client.py --health
  python umi_ocr_client.py 图片.png --url http://127.0.0.1:1224
        """
    )
    parser.add_argument("path", nargs="?", help="图片/PDF 路径（或 --batch 时为文件夹）")
    parser.add_argument("--batch", "-b", action="store_true", help="批量处理文件夹")
    parser.add_argument("--dpi", type=int, default=200, help="PDF 渲染 DPI (默认: 200)")
    parser.add_argument("--url", default="http://127.0.0.1:1224", help="Umi-OCR 服务地址")
    parser.add_argument("--output-dir", "-o", default=None, help="输出目录")
    parser.add_argument("--health", action="store_true", help="健康检查")

    args = parser.parse_args()

    # 健康检查
    if args.health:
        client = UmiOCRClient(base_url=args.url)
        if client.is_available(force_check=True):
            print(f"[OK] Umi-OCR 服务运行正常: {args.url}")
        else:
            print(f"[ERROR] Umi-OCR 服务不可用: {args.url}")
            print("请确认:")
            print("  1. Umi-OCR 已启动")
            print(f"  2. 端口正确（当前: {args.url}）")
            print("  3. 防火墙未拦截本地回环")
        return

    if not args.path:
        parser.print_help()
        sys.exit(1)

    if not os.path.exists(args.path):
        print(f"错误: 路径不存在 -> {args.path}")
        sys.exit(1)

    client = UmiOCRClient(base_url=args.url)

    # 先检查服务可用性
    if not client.is_available(force_check=True):
        print(f"[ERROR] Umi-OCR 服务不可用: {args.url}")
        print("请启动 Umi-OCR 后重试")
        sys.exit(1)

    print(f"Umi-OCR 服务: {args.url} [OK]")
    print(f"DPI: {args.dpi}")
    print()

    if args.batch:
        if not os.path.isdir(args.path):
            print(f"错误: --batch 需要文件夹路径")
            sys.exit(1)
        print(f"批量 OCR: {args.path}")
        results = ocr_batch(args.path, dpi=args.dpi, output_dir=args.output_dir)
        ok = sum(1 for r in results if r.get("all_text") or r.get("text"))
        print(f"\n完成: {ok}/{len(results)} 个文件成功提取文字")
    else:
        print(f"OCR: {args.path}")
        start = time.time()
        result = ocr_and_save(args.path, dpi=args.dpi, output_dir=args.output_dir)

        if result.get("error"):
            print(f"错误: {result['error']}")
            sys.exit(1)

        elapsed = time.time() - start
        pages = result.get("page_count", 1)
        text_len = len(result.get("all_text", result.get("text", "")))
        conf = result.get("avg_confidence", result.get("confidence", 0))

        print(f"耗时: {elapsed:.1f}s | 页数: {pages} | 字符数: {text_len}")
        if conf:
            print(f"置信度: {conf:.2%}")

        all_text = result.get("all_text", result.get("text", ""))
        if all_text:
            print(f"\n--- OCR 结果预览 ---")
            print(all_text[:800])


if __name__ == '__main__':
    main()
