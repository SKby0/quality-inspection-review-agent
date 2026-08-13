#!/usr/bin/env python3
"""
扫描件OCR精准提取工具 — 品牌入驻审核专用
==========================================

专门解决扫描件PDF/图片的OCR识别问题。
当 PaddleOCR/torch 不可用时，自动回退到 Tesseract OCR。

OCR 引擎优先级（自动检测可用性）:
  1. PaddleOCR（首选，中文识别最准，但 torch 可能不兼容）
  2. Tesseract OCR（回退，需安装 Tesseract-OCR + 中文语言包）
  3. fitz 渲染保存（最后手段，保存为图片供人工查看）

用法：
  python scan_ocr.py <扫描件PDF/图片路径>
  python scan_ocr.py <扫描件PDF> --dpi 300            # 高DPI渲染（更清晰但文件大）
  python scan_ocr.py <扫描件PDF> --render-only        # 仅渲染保存图片，不OCR
  python scan_ocr.py <文件夹> --batch                 # 批量处理文件夹中的扫描件

输出：{文件名}_scan_ocr.json（含文字 + OCR引擎信息 + 渲染图片路径）

依赖：
  pip install pymupdf pytesseract
  Tesseract OCR: https://github.com/UB-Mannheim/tesseract/wiki
"""

import json
import sys
import os
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# 依赖检查（延迟导入，不阻断启动）
# ---------------------------------------------------------------------------

_fitz_available = False
_tesseract_available = False
_paddleocr_available = False
_tesseract_cmd = None

def _check_fitz():
    global _fitz_available
    if _fitz_available:
        return True
    try:
        import fitz
        _fitz_available = True
        return True
    except ImportError:
        return False

def _check_tesseract():
    """检查 Tesseract OCR 是否可用（含中文语言包）"""
    global _tesseract_available, _tesseract_cmd
    if _tesseract_available:
        return True
    try:
        import pytesseract
        # 尝试查找 tesseract 可执行文件
        tesseract_path = shutil.which('tesseract')
        if not tesseract_path:
            # 尝试常见安装路径
            for p in [
                r'C:\Program Files\Tesseract-OCR\tesseract.exe',
                r'C:\Program Files (x86)\Tesseract-OCR\tesseract.exe',
                os.path.expandvars(r'%LOCALAPPDATA%\Tesseract-OCR\tesseract.exe'),
            ]:
                if os.path.exists(p):
                    tesseract_path = p
                    pytesseract.pytesseract.tesseract_cmd = p
                    break
        if tesseract_path:
            _tesseract_cmd = tesseract_path
            # 检查是否有中文语言包
            try:
                langs = pytesseract.get_languages()
                if 'chi_sim' in langs or 'chi_tra' in langs:
                    _tesseract_available = True
                    return True
                else:
                    # 无中文包，但英文可用
                    _tesseract_available = True
                    return True
            except Exception:
                _tesseract_available = True  # 假设可用
                return True
        return False
    except ImportError:
        return False

def _check_paddleocr():
    global _paddleocr_available
    if _paddleocr_available:
        return True
    try:
        import torch
    except Exception:
        return False
    try:
        from paddleocr import PaddleOCR
        _paddleocr_available = True
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _clean_text(text: str) -> str:
    """清理OCR结果中的噪声"""
    if not text:
        return ""
    text = text.strip()
    # 去除纯符号/数字行
    text = re.sub(r'[|]{3,}', '', text)
    # 合并多余空格
    text = re.sub(r'\s{3,}', '  ', text)
    return text


def _render_pdf_to_images(pdf_path: str, dpi: int = 200, output_dir: str = None) -> list:
    """使用 fitz 将PDF每页渲染为PNG图片。返回 [(page_num, image_path), ...]"""
    if not _check_fitz():
        return []
    import fitz

    images = []
    doc = None
    try:
        doc = fitz.open(pdf_path)
        for page_num in range(len(doc)):
            page = doc[page_num]
            # 使用 matrix 缩放实现 DPI 控制
            zoom = dpi / 72.0
            mat = fitz.Matrix(zoom, zoom)
            pix = page.get_pixmap(matrix=mat)
            img_path = os.path.join(output_dir, f'page_{page_num + 1:03d}.png')
            pix.save(img_path)
            images.append((page_num + 1, img_path))
    except Exception as e:
        return [{"error": str(e)}]
    finally:
        if doc:
            doc.close()
    return images


def _ocr_with_tesseract(image_path: str, lang: str = 'chi_sim+eng') -> dict:
    """使用 Tesseract OCR 识别单张图片"""
    if not _check_tesseract():
        return {"error": "Tesseract OCR 不可用"}
    import pytesseract
    from PIL import Image

    try:
        img = Image.open(image_path)
        # 预处理：转灰度 + 自适应阈值提升准确率
        gray = img.convert('L')
        from PIL import ImageFilter
        sharp = gray.filter(ImageFilter.SHARPEN)

        # 尝试中文+英文
        try:
            text = pytesseract.image_to_string(sharp, lang=lang)
        except Exception:
            text = pytesseract.image_to_string(sharp, lang='eng')

        # 获取置信度数据
        try:
            data = pytesseract.image_to_data(sharp, lang=lang, output_type=pytesseract.Output.DICT)
            confidences = [int(c) for c in data['conf'] if c != '-1']
            avg_conf = sum(confidences) / len(confidences) if confidences else 0
        except Exception:
            avg_conf = 0

        return {
            "text": text.strip(),
            "avg_confidence": round(avg_conf, 1),
            "method": "tesseract",
            "language": lang,
        }
    except Exception as e:
        return {"error": f"Tesseract OCR 失败: {e}"}


def _ocr_with_paddleocr(image_path: str) -> dict:
    """使用 PaddleOCR 识别单张图片"""
    if not _check_paddleocr():
        return {"error": "PaddleOCR 不可用"}
    from paddleocr import PaddleOCR

    try:
        ocr = PaddleOCR(lang='ch', use_textline_orientation=True)
        raw = ocr.predict(image_path)
        texts = []
        for r in (raw if isinstance(raw, list) else [raw]):
            data = r.json if hasattr(r, 'json') else r
            inner = data.get('res', data)
            rec_texts = inner.get('rec_texts', [])
            rec_scores = inner.get('rec_scores', [])
            for t, s in zip(rec_texts, rec_scores):
                texts.append({"text": t, "confidence": round(s, 4) if s else 0})
        return {
            "text": "\n".join(t["text"] for t in texts),
            "avg_confidence": round(sum(t["confidence"] for t in texts) / max(len(texts), 1), 4),
            "method": "paddleocr",
            "blocks": texts,
        }
    except Exception as e:
        return {"error": f"PaddleOCR 失败: {e}"}


# ---------------------------------------------------------------------------
# 核心扫描件OCR函数
# ---------------------------------------------------------------------------

def ocr_scanned_file(file_path: str, *,
                     dpi: int = 200,
                     render_only: bool = False,
                     output_dir: str = None,
                     lang: str = 'chi_sim+eng') -> dict:
    """
    对扫描件 PDF 或图片进行 OCR 识别。

    自动选择最佳OCR引擎：PaddleOCR > Tesseract > 仅渲染保存

    参数：
      file_path:   扫描件 PDF 或图片路径
      dpi:         渲染DPI（150=快但模糊, 200=平衡, 300=清晰但慢）
      render_only: 仅渲染保存PNG，不做OCR
      output_dir:  输出目录（默认与文件同目录）
      lang:        Tesseract 语言（默认 chi_sim+eng）

    返回：
      结构化 OCR 结果字典
    """

    if not os.path.isfile(file_path):
        return {"error": f"文件不存在: {file_path}"}

    ext = os.path.splitext(file_path)[1].lower()
    base_name = os.path.splitext(os.path.basename(file_path))[0]
    out_dir = output_dir or os.path.dirname(file_path) or "."

    result = {
        "_meta": {
            "file_name": os.path.basename(file_path),
            "file_path": os.path.abspath(file_path),
            "extracted_at": datetime.now().isoformat(),
            "dpi": dpi,
            "ocr_engine": None,
            "ocr_engines_available": {
                "paddleocr": _check_paddleocr(),
                "tesseract": _check_tesseract(),
                "fitz": _check_fitz(),
            },
        },
        "pages": [],
        "all_text": "",
        "error": None,
    }

    # 步骤1: 渲染PDF为图片（如为图片则直接使用）
    image_dir = os.path.join(out_dir, f"{base_name}_rendered")
    os.makedirs(image_dir, exist_ok=True)

    if ext == '.pdf':
        if not _check_fitz():
            result["error"] = "fitz (PyMuPDF) 未安装，无法渲染PDF"
            return result
        images = _render_pdf_to_images(file_path, dpi=dpi, output_dir=image_dir)
    elif ext in ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif'):
        images = [(1, file_path)]
    else:
        result["error"] = f"不支持的文件类型: {ext}"
        return result

    if not images:
        result["error"] = "无法渲染页面"
        return result

    if isinstance(images[0], dict) and "error" in images[0]:
        result["error"] = images[0]["error"]
        return result

    # 步骤2: OCR 每页
    all_texts = []
    total_conf = 0
    conf_count = 0

    for page_num, img_path in images:
        page_result = {
            "page": page_num,
            "image_path": img_path,
            "text": "",
            "method": None,
            "confidence": 0,
        }

        if render_only:
            page_result["method"] = "render_only"
            result["pages"].append(page_result)
            continue

        # 引擎选择：PaddleOCR > Tesseract > 放弃
        ocr_result = None
        if _check_paddleocr():
            ocr_result = _ocr_with_paddleocr(img_path)
            if ocr_result and "error" not in ocr_result:
                result["_meta"]["ocr_engine"] = "paddleocr"

        if (not ocr_result or "error" in ocr_result) and _check_tesseract():
            ocr_result = _ocr_with_tesseract(img_path, lang=lang)
            if ocr_result and "error" not in ocr_result:
                result["_meta"]["ocr_engine"] = result["_meta"]["ocr_engine"] or "tesseract"

        if ocr_result and "error" not in ocr_result:
            page_result["text"] = _clean_text(ocr_result.get("text", ""))
            page_result["method"] = ocr_result.get("method", "unknown")
            page_result["confidence"] = ocr_result.get("avg_confidence", 0)
            if page_result["confidence"]:
                total_conf += page_result["confidence"]
                conf_count += 1
            all_texts.append(page_result["text"])
        else:
            page_result["method"] = "failed"
            page_result["error"] = ocr_result.get("error", "所有OCR引擎均不可用") if ocr_result else "所有OCR引擎均不可用"

        result["pages"].append(page_result)

    result["all_text"] = "\n\n".join(all_texts)
    result["page_count"] = len(images)
    result["text_pages"] = len([p for p in result["pages"] if p.get("text")])
    result["ocr_engine"] = result["_meta"]["ocr_engine"] or "none"
    result["rendered_images_dir"] = image_dir
    if conf_count > 0:
        result["avg_confidence"] = round(total_conf / conf_count, 1)

    # 步骤3: 保存结果
    out_path = os.path.join(out_dir, f"{base_name}_scan_ocr.json")
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    return result


def ocr_scanned_batch(dir_path: str, **kwargs) -> list:
    """批量处理文件夹中所有扫描件PDF"""
    results = []
    for root, _, files in os.walk(dir_path):
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext in ('.pdf', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif'):
                fpath = os.path.join(root, fname)
                try:
                    r = ocr_scanned_file(fpath, **kwargs)
                    results.append(r)
                except Exception as e:
                    results.append({
                        "_meta": {"file_name": fname, "file_path": fpath},
                        "error": str(e),
                    })
    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    import argparse

    # Fix Windows GBK encoding
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(
        description="扫描件 OCR 精准提取工具（PaddleOCR → Tesseract 自动回退）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
OCR 引擎优先级: PaddleOCR > Tesseract-OCR > 仅渲染保存

示例:
  python scan_ocr.py 商标证.pdf
  python scan_ocr.py 商标证.pdf --dpi 300
  python scan_ocr.py 商标证.pdf --render-only    # 仅渲染保存图片
  python scan_ocr.py ./审核文件夹 --batch
        """
    )
    parser.add_argument("path", help="扫描件PDF/图片路径（或 --batch 时为文件夹）")
    parser.add_argument("--batch", "-b", action="store_true", help="批量处理文件夹")
    parser.add_argument("--dpi", type=int, default=200, help="渲染DPI (默认: 200, 范围: 100-400)")
    parser.add_argument("--render-only", action="store_true", help="仅渲染保存图片，不做OCR")
    parser.add_argument("--output-dir", "-o", default=None, help="输出目录")
    parser.add_argument("--lang", default="chi_sim+eng", help="Tesseract 语言 (默认: chi_sim+eng)")

    args = parser.parse_args()

    if not os.path.exists(args.path):
        print(f"错误: 路径不存在 -> {args.path}")
        sys.exit(1)

    # 引擎可用性报告
    print("OCR 引擎可用性:")
    print(f"  PaddleOCR:    {'AVAILABLE' if _check_paddleocr() else 'NOT AVAILABLE (torch DLL 不兼容 Python 3.14)'}")
    print(f"  Tesseract:    {'AVAILABLE' if _check_tesseract() else 'NOT AVAILABLE (未安装或路径未配置)'}")
    print(f"  fitz (PyMuPDF): {'AVAILABLE' if _check_fitz() else 'NOT AVAILABLE'}")
    print()

    if args.batch:
        if not os.path.isdir(args.path):
            print(f"错误: --batch 需要文件夹路径")
            sys.exit(1)
        print(f"批量 OCR: {args.path}")
        results = ocr_scanned_batch(args.path, dpi=args.dpi,
                                    render_only=args.render_only,
                                    output_dir=args.output_dir,
                                    lang=args.lang)
        ok = sum(1 for r in results if r.get("all_text"))
        print(f"\n完成: {ok}/{len(results)} 个文件有文字输出")
    else:
        print(f"OCR: {args.path}")
        result = ocr_scanned_file(args.path, dpi=args.dpi,
                                  render_only=args.render_only,
                                  output_dir=args.output_dir,
                                  lang=args.lang)

        if result.get("error"):
            print(f"错误: {result['error']}")
            sys.exit(1)

        print(f"\n引擎: {result.get('ocr_engine', 'unknown')}")
        print(f"页数: {result.get('page_count', 0)}")
        print(f"有文字页: {result.get('text_pages', 0)}")
        print(f"置信度: {result.get('avg_confidence', 'N/A')}")

        if result.get("all_text"):
            print(f"\n--- OCR 结果预览 (前500字) ---")
            print(result["all_text"][:500])
        else:
            print("\n[!] 所有OCR引擎均失败，请检查:")
            print("  1. Tesseract-OCR 是否安装: https://github.com/UB-Mannheim/tesseract/wiki")
            print("  2. 中文语言包 (chi_sim) 是否安装")
            print(f"  3. 渲染图片已保存至: {result.get('rendered_images_dir', 'unknown')}")


if __name__ == '__main__':
    main()
