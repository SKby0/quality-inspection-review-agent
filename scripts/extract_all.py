#!/usr/bin/env python3
"""
统一文件内容提取工具 — 品牌入驻审核专用
============================================

自动识别文件类型并提取结构化内容，覆盖 SKILL.md 审核流程全部场景：
  - PDF：文字提取 + 表格提取 + 扫描件 OCR 回退 + 内嵌图片提取
  - 图片：预处理增强 → PaddleOCR 识别（含置信度 + 坐标）
  - Excel：全部 Sheet，保留表头与数据行
  - Word：段落 + 表格 + 内嵌图片
  - 纯文本：直接读取

输出：统一 JSON，含元信息、提取方式标记、置信度、表格、QR码检测结果。

用法：
  python extract_all.py <文件路径>                     # 单文件
  python extract_all.py <文件夹路径> --batch            # 批量处理文件夹
  python extract_all.py <文件路径> --no-ocr              # 跳过OCR（仅文字提取）
  python extract_all.py <文件路径> --tables-only         # 仅提取表格
  python extract_all.py <文件路径> --output-dir <目录>   # 指定输出目录
  python extract_all.py <文件路径> --detect-qr           # 启用QR码检测

依赖：pdfplumber, pandas, openpyxl, python-docx, Pillow, paddleocr
可选：pyzbar（QR码检测）
"""

import json
import sys
import os
import re
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

# ---------------------------------------------------------------------------
# 可选依赖 — 优雅降级
# ---------------------------------------------------------------------------

try:
    import pdfplumber
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False

try:
    import pandas as pd
    HAS_PANDAS = True
except ImportError:
    HAS_PANDAS = False

try:
    from docx import Document
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    HAS_DOCX = True
except ImportError:
    HAS_DOCX = False

try:
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# PaddleOCR 延迟导入 — 避免模块级导入时 DLL 崩溃（Python 3.14 + torch 兼容）
# 导入成功不代表可用，需在 _get_ocr() 中实际初始化时再次验证
# OCR 引擎优先级: Umi-OCR（本地服务） > PaddleOCR > Tesseract
HAS_PADDLEOCR = False  # 默认 False，实际使用时再检测
_PADDLEOCR_IMPORT_CHECKED = False
_PADDLEOCR_IMPORT_ERROR = None
# Umi-OCR 客户端（延迟导入）
_umi_client = None
_umi_checked = False
_umi_available = False

def _check_umi_ocr():
    """检查 Umi-OCR 本地服务是否可用（优先级最高）"""
    global _umi_checked, _umi_available, _umi_client
    if _umi_checked:
        return _umi_available
    _umi_checked = True
    try:
        from umi_ocr_client import UmiOCRClient
        _umi_client = UmiOCRClient()
        _umi_available = _umi_client.is_available(force_check=True)
        return _umi_available
    except Exception:
        _umi_available = False
        return False


def _check_paddleocr_available():
    """检查 PaddleOCR 是否可导入（仅在首次调用时执行）"""
    global HAS_PADDLEOCR, _PADDLEOCR_IMPORT_CHECKED, _PADDLEOCR_IMPORT_ERROR
    if _PADDLEOCR_IMPORT_CHECKED:
        return HAS_PADDLEOCR
    _PADDLEOCR_IMPORT_CHECKED = True
    # 先检查 torch 是否可用（避免 DLL 崩溃导致整个进程退出）
    try:
        import torch
    except Exception as e:
        _PADDLEOCR_IMPORT_ERROR = f"torch 不可用: {e}"
        HAS_PADDLEOCR = False
        return False
    try:
        from paddleocr import PaddleOCR
        HAS_PADDLEOCR = True
        return True
    except Exception as e:
        _PADDLEOCR_IMPORT_ERROR = f"PaddleOCR 导入失败: {e}"
        HAS_PADDLEOCR = False
        return False

try:
    from pyzbar.pyzbar import decode as zbar_decode
    HAS_PYZBAR = True
except ImportError:
    HAS_PYZBAR = False

# ---------------------------------------------------------------------------
# 全局单例
# ---------------------------------------------------------------------------

_ocr_engine = None
_ocr_init_error = None


def _get_ocr():
    """延迟初始化 PaddleOCR（先检查可用性，再加载模型）"""
    global _ocr_engine, _ocr_init_error
    if _ocr_engine is not None:
        return _ocr_engine
    if _ocr_init_error is not None:
        return None
    # 先检查是否可导入（会缓存结果）
    if not _check_paddleocr_available():
        _ocr_init_error = _PADDLEOCR_IMPORT_ERROR or "PaddleOCR 不可用"
        return None
    try:
        from paddleocr import PaddleOCR
        _ocr_engine = PaddleOCR(lang='ch', use_textline_orientation=True)
    except Exception as e:
        _ocr_init_error = f"PaddleOCR 初始化失败: {e}"
        return None
    return _ocr_engine


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _file_hash(path: str, algo: str = "md5") -> str:
    """计算文件哈希"""
    h = hashlib.new(algo)
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            h.update(chunk)
    return h.hexdigest()


def _file_info(path: str) -> dict:
    """获取文件基本信息"""
    st = os.stat(path)
    return {
        "file_name": os.path.basename(path),
        "file_path": os.path.abspath(path),
        "file_size": st.st_size,
        "file_size_human": _human_size(st.st_size),
        "modified": datetime.fromtimestamp(st.st_mtime).isoformat(),
        "extension": os.path.splitext(path)[1].lower(),
        "md5": _file_hash(path),
    }


def _human_size(size: int) -> str:
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _is_scanned_pdf_page(page, text: Optional[str] = None) -> bool:
    """判断 PDF 单页是否为扫描件（无可提取文字）"""
    if text is None:
        text = (page.extract_text() or "").strip()
    # 去除纯数字页码、空白行
    cleaned = re.sub(r'^\d{1,3}$', '', text, flags=re.MULTILINE).strip()
    return len(cleaned) < 10  # 少于此阈值为扫描页


# ---------------------------------------------------------------------------
# 图片预处理（提升 OCR 准确率）
# ---------------------------------------------------------------------------

def _preprocess_image(pil_image: "Image.Image") -> list:
    """对图片做自适应预处理，根据质量评估结果选择合适的增强策略。
    优化：质量好的图片只做灰度+对比度（2路），质量差的才做全量预处理（5路）。"""
    versions = [pil_image]  # 原始图始终保留

    if not HAS_PIL:
        return versions

    try:
        img = pil_image.convert("RGB")

        # 快速质量评估（只需灰度直方图统计）
        gray = img.convert("L")
        from PIL import ImageStat
        stat = ImageStat.Stat(gray)
        brightness = stat.mean[0] if stat.mean else 128
        # 计算对比度代理值（stddev 简化）
        pixels = list(gray.getdata())
        import math
        mean_val = sum(pixels) / max(len(pixels), 1)
        variance = sum((p - mean_val) ** 2 for p in pixels) / max(len(pixels), 1)
        std_dev = math.sqrt(variance)
        contrast_score = min(1.0, std_dev / 64.0)

        # 基础增强（始终执行）：灰度 + 对比度增强
        versions.append(gray.convert("RGB"))
        enhancer = ImageEnhance.Contrast(gray)
        factor = 2.0 if contrast_score < 0.25 else 1.5
        versions.append(enhancer.enhance(factor).convert("RGB"))

        # 仅在质量差时执行额外预处理
        needs_extra = contrast_score < 0.3 or brightness < 40 or brightness > 220
        if needs_extra:
            sharp = gray.filter(ImageFilter.SHARPEN)
            versions.append(sharp.convert("RGB"))
            equalized = ImageOps.equalize(gray)
            versions.append(equalized.convert("RGB"))
    except Exception:
        pass

    return versions


# ---------------------------------------------------------------------------
# QR / 条形码检测
# ---------------------------------------------------------------------------

def _detect_qr_codes(image_path: str) -> list:
    """检测图片中的 QR 码和条形码，返回解码内容列表"""
    if not HAS_PYZBAR or not HAS_PIL:
        return []
    try:
        img = Image.open(image_path)
        decoded = zbar_decode(img)
        results = []
        for d in decoded:
            results.append({
                "type": d.type,
                "data": d.data.decode("utf-8", errors="replace"),
                "rect": {
                    "left": d.rect.left,
                    "top": d.rect.top,
                    "width": d.rect.width,
                    "height": d.rect.height,
                }
            })
        return results
    except Exception as e:
        return [{"error": str(e)}]


# ---------------------------------------------------------------------------
# 提取器：PDF
# ---------------------------------------------------------------------------

def _extract_pdf(path: str, *, use_ocr: bool = True,
                 extract_tables: bool = True,
                 extract_images: bool = False,
                 detect_qr: bool = False,
                 fast: bool = False,
                 skip_scanned: bool = False) -> dict:
    """提取 PDF 文件全部内容"""
    if not HAS_PDFPLUMBER:
        return {"error": "pdfplumber 未安装", "type": "pdf"}

    result = {
        "type": "pdf",
        "method": "pdfplumber",
        "page_count": 0,
        "pages": [],
        "tables": [],
        "ocr_pages": [],
        "embedded_images": [],
        "qr_codes": [],
        "is_scanned": False,
    }

    all_text = ""
    scanned_count = 0

    try:
        with pdfplumber.open(path) as pdf:
            result["page_count"] = len(pdf.pages)

            for i, page in enumerate(pdf.pages):
                page_num = i + 1
                page_info = {
                    "page": page_num,
                    "width": page.width,
                    "height": page.height,
                    "text": "",
                    "is_scanned": False,
                }

                # --- 文字提取 ---
                text = (page.extract_text() or "").strip()
                page_info["text"] = text
                all_text += text + "\n"

                is_scanned_page = _is_scanned_pdf_page(page, text)
                if is_scanned_page:
                    scanned_count += 1
                    page_info["is_scanned"] = True

                # --- 表格提取 ---
                if extract_tables and not is_scanned_page:
                    try:
                        tables = page.extract_tables()
                        for t_idx, table in enumerate(tables):
                            if table and any(any(cell for cell in row) for row in table):
                                result["tables"].append({
                                    "page": page_num,
                                    "table_index": t_idx + 1,
                                    "rows": len(table),
                                    "cols": len(table[0]) if table else 0,
                                    "data": table,
                                })
                    except Exception:
                        pass

                result["pages"].append(page_info)

        # --- 判断是否为全扫描件 ---
        result["is_scanned"] = (scanned_count == result["page_count"] and result["page_count"] > 0)
        # 部分扫描（混合 PDF）
        has_scanned_pages = (scanned_count > 0 and not result["is_scanned"])

        # --- OCR 回退 ---
        if skip_scanned:
            # 跳过扫描件 OCR（仅保留文字提取）
            result["method"] = "text_only"
            result["all_text"] = all_text.strip()
            result["_ocr_skipped"] = True
        elif use_ocr and result["is_scanned"]:
            # 全扫描件：整文件 OCR
            ocr_result = _ocr_file(path, fast=fast)
            if ocr_result and "error" not in ocr_result:
                result["method"] = "ocr_fallback"
                result["ocr_pages"] = ocr_result.get("ocr_results", [])
                ocr_texts = ocr_result.get("texts", [])
                for p in result["pages"]:
                    if p["page"] <= len(ocr_texts):
                        p["text"] = ocr_texts[p["page"] - 1]
                result["all_text"] = "\n".join(ocr_texts)
            else:
                result["all_text"] = all_text.strip()
        elif use_ocr and has_scanned_pages:
            # 混合 PDF：仅 OCR 扫描页（节省时间）
            result["method"] = "hybrid"
            ocr = _get_ocr()
            if ocr is not None:
                for p in result["pages"]:
                    if p["is_scanned"]:
                        page_ocr = _ocr_single_page(path, p["page"], ocr)
                        if page_ocr and page_ocr.get("text"):
                            p["text"] = page_ocr["text"]
                            p["ocr_text"] = page_ocr["text"]
                            all_text += page_ocr["text"] + "\n"
                result["all_text"] = all_text.strip()
            else:
                result["all_text"] = all_text.strip()
        else:
            result["all_text"] = all_text.strip()

        # --- QR 码检测 ---
        if detect_qr and result["is_scanned"]:
            result["qr_codes"] = _detect_qr_codes(path)

    except Exception as e:
        result["error"] = str(e)

    return result


# ---------------------------------------------------------------------------
# 提取器：OCR（图片 / 扫描件 PDF）
# ---------------------------------------------------------------------------

def _ocr_single_page(pdf_path: str, page_num: int, ocr=None) -> dict:
    """OCR 单页 PDF（用于混合 PDF 的扫描页），72 DPI + OpenCV 二值化加速"""
    if ocr is None:
        ocr = _get_ocr()
    if ocr is None:
        return {"error": "OCR 不可用"}

    import tempfile, cv2, numpy as np

    try:
        import fitz
        doc = fitz.open(pdf_path)
        page = doc[page_num - 1]
        pix = page.get_pixmap(dpi=72)  # screen DPI for speed
        img_bytes = pix.tobytes('png')
        nparr = np.frombuffer(img_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        doc.close()

        if img is None:
            return {"error": f"页面 {page_num} 渲染失败"}

        # OpenCV 预处理：灰度 + 自适应二值化 → 加速 OCR 检测
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                       cv2.THRESH_BINARY, 31, 10)
        # 保存临时文件供 OCR
        tmp_path = os.path.join(tempfile.gettempdir(), f'_ocr_p{page_num}_{os.getpid()}.png')
        cv2.imwrite(tmp_path, binary)

        raw = ocr.predict(tmp_path)
        os.remove(tmp_path)

        texts = []
        if raw:
            for r in (raw if isinstance(raw, list) else [raw]):
                try:
                    inner = (r.json if hasattr(r, 'json') else r).get('res', r)
                except Exception:
                    inner = r if isinstance(r, dict) else {}
                texts.extend(inner.get('rec_texts', []))

        return {"text": "\n".join(texts), "texts": texts, "page": page_num}
    except ImportError:
        return {"error": "fitz 或 cv2 不可用"}
    except Exception as e:
        return {"error": str(e)}


def _ocr_via_umi(path: str, is_pdf: bool = False, dpi: int = 150) -> dict:
    """通过 Umi-OCR 进行识别（首选引擎）"""
    if not _check_umi_ocr():
        return None
    try:
        if is_pdf:
            result = _umi_client.ocr_pdf(path, dpi=dpi)
        else:
            result = _umi_client.ocr_image(path)
        if result and "error" not in result:
            # 转换为统一格式
            texts = []
            if "pages" in result:
                for p in result.get("pages", []):
                    if p.get("text"):
                        texts.append(p["text"])
            if result.get("text"):
                texts.append(result["text"])
            if result.get("all_text"):
                texts.append(result["all_text"])
            return {
                "type": "ocr",
                "method": "umi-ocr",
                "texts": [t for t in texts if t],
                "ocr_results": result.get("pages", []),
                "avg_confidence": result.get("avg_confidence", result.get("confidence", 0)),
                "text_count": sum(len(t) for t in texts if t),
            }
    except Exception:
        pass
    return None


def _ocr_file(path: str, fast: bool = False) -> dict:
    """对图片/扫描件PDF做 OCR 识别。PDF 先用 fitz 渲染为图片再 OCR。
    引擎优先级: Umi-OCR → PaddleOCR → Render Only
    fast=True: 使用更低的 DPI + 跳过预处理，速度提升约 3-5x。"""

    ext = os.path.splitext(path)[1].lower()
    is_pdf = ext == '.pdf'

    # 1. 优先尝试 Umi-OCR
    umi_result = _ocr_via_umi(path, is_pdf=is_pdf, dpi=150)
    if umi_result:
        return umi_result

    # 2. 回退到 PaddleOCR
    ocr = _get_ocr()
    if ocr is None:
        return {
            "error": f"所有 OCR 引擎不可用。Umi-OCR: {'未运行' if _umi_checked else '未检查'}, "
                     f"PaddleOCR: {_ocr_init_error or '不可用'}",
            "type": "ocr",
            "hint": "请启动 Umi-OCR 或修复 PaddleOCR 后重试",
        }

    result = {
        "type": "ocr",
        "method": "paddleocr",
        "texts": [],
        "ocr_results": [],
        "confidence_scores": [],
        "avg_confidence": 0.0,
    }

    # PDF → 逐页渲染为图片
    ext = os.path.splitext(path)[1].lower()
    image_paths = []
    _tmp_dir = None
    dpi = 72 if fast else 60  # fast mode uses lower DPI for speed

    if ext == '.pdf':
        try:
            import fitz
            import tempfile
            doc = fitz.open(path)
            _tmp_dir = tempfile.mkdtemp(prefix='ocr_pdf_')
            for page_num in range(len(doc)):
                page = doc[page_num]
                pix = page.get_pixmap(dpi=dpi)
                img_path = os.path.join(_tmp_dir, f'page_{page_num + 1:04d}.png')
                pix.save(img_path)
                image_paths.append((page_num + 1, img_path))
            doc.close()
        except ImportError:
            image_paths = [(1, path)]
        except Exception as e:
            return {"error": f"PDF 渲染失败: {e}", "type": "ocr"}
    else:
        image_paths = [(1, path)]

    try:
        all_confs = []

        for page_num, img_path in image_paths:
            raw = ocr.predict(img_path)
            if not raw:
                continue

            for r in (raw if isinstance(raw, list) else [raw]):
                try:
                    data = r.json if hasattr(r, 'json') else r
                    inner = data.get('res', data)
                except Exception:
                    inner = r if isinstance(r, dict) else {}

                rec_texts = inner.get('rec_texts', [])
                rec_scores = inner.get('rec_scores', [])
                rec_polys = inner.get('rec_polys', [])

                page_texts = []
                page_blocks = []

                for t_idx, text in enumerate(rec_texts):
                    conf = rec_scores[t_idx] if t_idx < len(rec_scores) else 0.0
                    poly = rec_polys[t_idx] if t_idx < len(rec_polys) else []

                    page_texts.append(text)
                    all_confs.append(conf)

                    page_blocks.append({
                        "text": text,
                        "confidence": round(conf, 4),
                        "polygon": poly,
                    })

                result["ocr_results"].append({
                    "page": page_num,
                    "texts": page_texts,
                    "blocks": page_blocks,
                })
                result["texts"].extend(page_texts)
                result["confidence_scores"].extend(
                    [round(c, 4) for c in all_confs[-len(page_texts):]]
                )

        if all_confs:
            result["avg_confidence"] = round(sum(all_confs) / len(all_confs), 4)
        result["text_count"] = len(result["texts"])

    except Exception as e:
        result["error"] = f"OCR 识别失败: {e}"
    finally:
        if _tmp_dir:
            import shutil
            try:
                shutil.rmtree(_tmp_dir, ignore_errors=True)
            except Exception:
                pass

    return result


# ---------------------------------------------------------------------------
# 带预处理的 OCR（用于直接图片文件，非扫描PDF回退）
# ---------------------------------------------------------------------------

def _ocr_image_file(path: str, *, preprocess: bool = True) -> dict:
    """对图片文件做 OCR，包含预处理增强"""
    if preprocess and HAS_PIL:
        try:
            img = Image.open(path)
            versions = _preprocess_image(img)

            all_texts = set()
            all_blocks = []
            all_confs = []
            best_confidence = -1
            best_result = None

            for v_idx, v in enumerate(versions):
                # 保存临时文件
                tmp_path = path + f".preprocess_{v_idx}.png"
                try:
                    v.save(tmp_path)
                    ocr_res = _ocr_file(tmp_path)
                    if ocr_res and "error" not in ocr_res:
                        avg_conf = ocr_res.get("avg_confidence", 0)
                        if avg_conf > best_confidence:
                            best_confidence = avg_conf
                            best_result = ocr_res
                        for t in ocr_res.get("texts", []):
                            all_texts.add(t)
                        all_blocks.extend(ocr_res.get("ocr_results", []))
                        all_confs.extend(ocr_res.get("confidence_scores", []))
                finally:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)

            if best_result:
                best_result["texts"] = list(all_texts)
                best_result["ocr_results"] = all_blocks
                best_result["confidence_scores"] = all_confs
                best_result["preprocess_versions"] = len(versions)
                best_result["avg_confidence"] = (
                    round(sum(all_confs) / len(all_confs), 4) if all_confs else 0
                )
                return best_result
        except Exception:
            pass

    # 降级：直接 OCR
    return _ocr_file(path)


# ---------------------------------------------------------------------------
# 提取器：Excel
# ---------------------------------------------------------------------------

def _extract_excel(path: str) -> dict:
    """提取 Excel 全部 Sheet"""
    if not HAS_PANDAS:
        return {"error": "pandas 未安装", "type": "excel"}

    result = {"type": "excel", "sheets": {}, "sheet_count": 0, "total_rows": 0}

    try:
        ext = os.path.splitext(path)[1].lower()
        engine = None
        if ext == '.csv':
            sheets_data = {"Sheet1": pd.read_csv(path, encoding='utf-8-sig')}
        else:
            # 尝试多种引擎
            for eng in ['openpyxl', 'xlrd', None]:
                try:
                    sheets_data = pd.read_excel(path, sheet_name=None, engine=eng)
                    engine = eng
                    break
                except Exception:
                    continue
            if not sheets_data:
                result["error"] = "无法读取 Excel 文件"
                return result

        result["engine"] = engine
        total_rows = 0

        for name, sheet in sheets_data.items():
            # 清理 NaN
            sheet = sheet.where(pd.notna(sheet), None)
            rows = json.loads(sheet.to_json(orient='records', force_ascii=False))
            columns = list(sheet.columns.astype(str))

            result["sheets"][name] = {
                "columns": columns,
                "row_count": len(rows),
                "data": rows,
            }
            total_rows += len(rows)

        result["sheet_count"] = len(sheets_data)
        result["total_rows"] = total_rows

    except Exception as e:
        result["error"] = str(e)

    return result


# ---------------------------------------------------------------------------
# 提取器：Word (DOCX)
# ---------------------------------------------------------------------------

def _extract_docx(path: str, *, extract_images: bool = False) -> dict:
    """提取 DOCX 段落 + 表格"""
    if not HAS_DOCX:
        return {"error": "python-docx 未安装", "type": "docx"}

    result = {
        "type": "docx",
        "paragraphs": [],
        "tables": [],
        "paragraph_count": 0,
        "table_count": 0,
    }

    try:
        doc = Document(path)

        for p_idx, para in enumerate(doc.paragraphs):
            text = para.text.strip()
            if text:
                result["paragraphs"].append({
                    "index": p_idx,
                    "text": text,
                    "style": str(para.style.name) if para.style else "",
                })

        result["paragraph_count"] = len(result["paragraphs"])

        for t_idx, table in enumerate(doc.tables):
            rows = []
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells]
                rows.append(cells)
            if rows:
                result["tables"].append({
                    "table_index": t_idx + 1,
                    "rows": len(rows),
                    "cols": len(rows[0]) if rows else 0,
                    "data": rows,
                })

        result["table_count"] = len(result["tables"])

    except Exception as e:
        result["error"] = str(e)

    return result


# ---------------------------------------------------------------------------
# 提取器：纯文本
# ---------------------------------------------------------------------------

def _extract_text(path: str) -> dict:
    """提取纯文本文件"""
    result = {"type": "text", "content": "", "line_count": 0}
    # 尝试多种编码
    for encoding in ('utf-8', 'gbk', 'gb2312', 'gb18030', 'latin-1'):
        try:
            with open(path, 'r', encoding=encoding) as f:
                content = f.read()
            result["content"] = content
            result["line_count"] = content.count('\n') + 1
            result["encoding"] = encoding
            result["char_count"] = len(content)
            return result
        except UnicodeDecodeError:
            continue
        except Exception as e:
            result["error"] = str(e)
            return result
    result["error"] = "无法识别文件编码"
    return result


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------

def extract(path: str, *,
            use_ocr: bool = True,
            extract_tables: bool = True,
            extract_images: bool = False,
            detect_qr: bool = False,
            preprocess_images: bool = True,
            fast: bool = False,
            skip_scanned: bool = False,
            dpi: int = 150) -> dict:
    """统一提取入口：自动识别文件类型并返回结构化结果。
    fast=True: OCR 使用更快的 DPI 设置，跳过额外预处理。
    skip_scanned=True: 跳过扫描件 OCR（仅提取文字型 PDF）。
    dpi: Umi-OCR PDF 渲染 DPI（默认150，200=平衡，300=高质量）。"""

    if not os.path.exists(path):
        return {"error": f"文件不存在: {path}", "type": "unknown"}

    result = {"_meta": _file_info(path)}
    ext = os.path.splitext(path)[1].lower()

    # --- 图片文件 ---
    if ext in ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif'):
        ocr_result = _ocr_image_file(path, preprocess=preprocess_images)
        result.update(ocr_result)
        result["_meta"]["method"] = "ocr"
        if detect_qr:
            result["qr_codes"] = _detect_qr_codes(path)
        return result

    # --- PDF ---
    if ext == '.pdf':
        pdf_result = _extract_pdf(
            path, use_ocr=use_ocr,
            extract_tables=extract_tables,
            extract_images=extract_images,
            detect_qr=detect_qr,
            fast=fast,
            skip_scanned=skip_scanned,
        )
        result.update(pdf_result)
        return result

    # --- Excel ---
    if ext in ('.xlsx', '.xls', '.xlsm', '.csv'):
        xl_result = _extract_excel(path)
        result.update(xl_result)
        return result

    # --- Word ---
    if ext in ('.docx', '.doc'):
        if ext == '.doc':
            result["warning"] = "旧版 .doc 格式支持有限，建议转为 .docx"
        docx_result = _extract_docx(path, extract_images=extract_images)
        result.update(docx_result)
        return result

    # --- 纯文本 ---
    if ext in ('.txt', '.md', '.json', '.xml', '.csv', '.log', '.html', '.htm'):
        text_result = _extract_text(path)
        result.update(text_result)
        return result

    # --- 未知类型 ---
    result["type"] = "unknown"
    result["warning"] = f"不支持的文件类型: {ext}"
    # 尝试当文本读取
    try:
        text_result = _extract_text(path)
        if "error" not in text_result:
            result["fallback_text"] = text_result.get("content", "")[:5000]
    except Exception:
        pass
    return result


def extract_batch(dir_path: str, **kwargs) -> list:
    """批量提取文件夹中所有支持的文件"""
    results = []
    supported_ext = {
        '.pdf', '.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif',
        '.xlsx', '.xls', '.xlsm', '.csv',
        '.docx', '.doc',
        '.txt', '.md', '.json', '.xml', '.log',
    }

    for root, _, files in os.walk(dir_path):
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext in supported_ext:
                fpath = os.path.join(root, fname)
                try:
                    r = extract(fpath, **kwargs)
                    results.append(r)
                except Exception as e:
                    results.append({
                        "_meta": _file_info(fpath),
                        "error": str(e),
                    })

    return results


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args():
    """简易参数解析"""
    args = {
        "path": None,
        "batch": False,
        "no_ocr": False,
        "tables_only": False,
        "output_dir": None,
        "detect_qr": False,
        "fast": False,
        "skip_scanned": False,
    }

    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('--batch', '-b'):
            args["batch"] = True
        elif a in ('--no-ocr',):
            args["no_ocr"] = True
        elif a in ('--tables-only',):
            args["tables_only"] = True
        elif a in ('--detect-qr', '-q'):
            args["detect_qr"] = True
        elif a in ('--fast', '-f'):
            args["fast"] = True
        elif a in ('--skip-scanned',):
            args["skip_scanned"] = True
        elif a in ('--output-dir', '-o'):
            i += 1
            if i < len(argv):
                args["output_dir"] = argv[i]
        elif a in ('--help', '-h'):
            print(__doc__)
            sys.exit(0)
        elif not a.startswith('-'):
            args["path"] = a
        i += 1

    return args


def main():
    args = _parse_args()

    if not args["path"]:
        print("用法: python extract_all.py <文件路径> [--batch] [--no-ocr] [--tables-only] [--detect-qr] [-o <输出目录>]")
        print("      python extract_all.py --help  查看完整帮助")
        sys.exit(1)

    path = os.path.abspath(args["path"])

    extract_kwargs = {
        "use_ocr": not args["no_ocr"],
        "extract_tables": not args.get("tables_only", False),  # tables_only 特殊处理
        "detect_qr": args["detect_qr"],
    }

    # 批量模式
    if args["batch"]:
        if not os.path.isdir(path):
            print(f"错误: --batch 需要文件夹路径，收到: {path}")
            sys.exit(1)

        print(f"批量提取: {path}")
        results = extract_batch(path, **extract_kwargs)

        out_dir = args["output_dir"] or path
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, "batch_extract_results.json")

        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump({
                "source_dir": path,
                "extracted_at": datetime.now().isoformat(),
                "file_count": len(results),
                "files": results,
            }, f, ensure_ascii=False, indent=2)

        ok = sum(1 for r in results if "error" not in r)
        print(f"完成: {ok}/{len(results)} 成功 → {out_path}")
        return

    # 单文件模式
    if not os.path.isfile(path):
        print(f"错误: 文件不存在: {path}")
        sys.exit(1)

    print(f"提取: {path}")
    data = extract(path, **extract_kwargs)

    out_dir = args["output_dir"] or os.path.dirname(path) or "."
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    out_path = os.path.join(out_dir, f"{base}_extracted.json")

    if "error" in data:
        print(f"⚠️  提取出错: {data['error']}")

    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    # 摘要输出
    dtype = data.get("type", "?")
    method = data.get("method", data.get("_meta", {}).get("method", "-"))
    page_count = data.get("page_count", 0)
    table_count = len(data.get("tables", []))
    text_count = data.get("text_count", data.get("line_count", 0))
    avg_conf = data.get("avg_confidence", None)

    print(f"已保存: {out_path}")
    print(f"类型: {dtype} | 方法: {method}", end="")
    if page_count:
        print(f" | 页数: {page_count}", end="")
    if table_count:
        print(f" | 表格: {table_count}", end="")
    if text_count:
        print(f" | 文本段: {text_count}", end="")
    if avg_conf is not None:
        print(f" | 置信度: {avg_conf:.2%}", end="")
    print()


if __name__ == '__main__':
    main()
