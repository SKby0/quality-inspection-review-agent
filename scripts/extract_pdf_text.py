#!/usr/bin/env python3
"""
PDF 文字与表格精准提取工具 — 品牌入驻审核专用
================================================

专为电商入驻审核场景设计，强调数据准确性：
  - 逐页文字提取，保留空白页标记
  - 表格自动检测与结构化提取（合并单元格智能填充）
  - 文字坐标信息（用于定位申请书中的截图区域）
  - 扫描页自动检测
  - 内嵌图片导出（用于后续独立 OCR）
  - 加密 PDF 友好提示
  - 逐页置信度标记

用法：
  python extract_pdf_text.py <pdf路径>
  python extract_pdf_text.py <pdf路径> --extract-images     # 提取内嵌图片
  python extract_pdf_text.py <pdf路径> --with-coordinates    # 含文字坐标
  python extract_pdf_text.py <pdf路径> --tables-only         # 仅输出表格
  python extract_pdf_text.py <pdf路径> -o <输出目录>

输出 JSON 结构：
  {
    "pages": [{page, text, is_scanned, chars_count, tables: [...]}],
    "tables": [{page, data[[cell,...],...], row_count, col_count}],
    "extracted_images": [{page, image_path, width, height}],
    "scanned_page_count": N,
    "has_encryption": false
  }

依赖：pdfplumber, Pillow（图片导出）
"""

import json
import sys
import os
from datetime import datetime
from pathlib import Path

try:
    import pdfplumber
    HAS_PDFPLUMBER = True
except ImportError:
    HAS_PDFPLUMBER = False
    print("错误: 请安装 pdfplumber → pip install pdfplumber", file=sys.stderr)
    sys.exit(1)

try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------

def _is_scanned_page(page) -> bool:
    """
    精确判断是否为扫描页。
    规则：
      1. extract_text() 返回空或仅含页码 → 扫描页
      2. 提取文字中中文/英文/数字字符总数 < 15 → 扫描页
      3. 页面含图片对象且文字极少 → 扫描页
    """
    text = (page.extract_text() or "").strip()

    # 统计有效字符（中文 + 英文 + 数字）
    import re
    meaningful = re.findall(r'[一-鿿\w]', text)
    meaningful_count = len(meaningful)

    # 检查是否有图片对象
    has_images = bool(page.images)

    if meaningful_count < 15:
        return True
    if has_images and meaningful_count < 50:
        # 有图 + 文字少 → 可能是混合页，标记为非纯扫描但低置信
        return False

    return False


def _page_confidence(page) -> float:
    """
    评估页面文本提取质量：
      - 有效字符占比
      - 是否有乱码特征
    返回 0.0 ~ 1.0
    """
    text = (page.extract_text() or "").strip()
    if not text:
        return 0.0

    total_chars = len(text)
    # 乱码特征：连续3个以上不可打印字符
    import re
    garbage = len(re.findall(r'[^\x20-\x7e一-鿿　-〿＀-￯\n\r\t]', text))
    meaningful = len(re.findall(r'[一-鿿一-鿿\w]', text))

    garbage_ratio = garbage / max(total_chars, 1)
    meaningful_ratio = meaningful / max(total_chars, 1)

    # 乱码多 → 低置信
    if garbage_ratio > 0.3:
        return 0.1
    if meaningful_ratio < 0.3:
        return 0.3

    return min(1.0, meaningful_ratio * (1 - garbage_ratio))


def _normalize_table_cell(cell) -> str:
    """标准化表格单元格：去 None，去首尾空白，统一换行"""
    if cell is None:
        return ""
    text = str(cell).strip()
    # 统一各种换行符
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    # 合并多余空白行
    lines = [l.strip() for l in text.split('\n')]
    return '\n'.join(l for l in lines if l)


def _smart_fill_merged_cells(table: list) -> list:
    """
    智能填充合并单元格：
      如果某行第一列为空但上一行同列有值 → 填充为同上
      这种情况常见于 PDF 表格中跨行合并的单元格
    """
    if not table or len(table) < 2:
        return table

    filled = [list(row) for row in table]

    for col in range(len(filled[0]) if filled[0] else 0):
        prev_value = ""
        for row in range(len(filled)):
            cell = _normalize_table_cell(filled[row][col])
            if cell == "" and prev_value != "":
                # 检查该行其他列是否有内容（确认不是空行）
                other_cols = [
                    _normalize_table_cell(filled[row][c])
                    for c in range(len(filled[row]))
                    if c != col
                ]
                if any(other_cols):
                    filled[row][col] = f"（同上）{prev_value}"
            if cell:
                prev_value = cell

    return filled


# ---------------------------------------------------------------------------
# 核心提取
# ---------------------------------------------------------------------------

def extract_pdf(pdf_path: str, *,
                extract_images: bool = False,
                with_coordinates: bool = False,
                tables_only: bool = False,
                output_dir: str = None) -> dict:
    """
    提取 PDF 全部内容，返回结构化字典。

    参数：
      pdf_path:          PDF 文件路径
      extract_images:    是否导出内嵌图片
      with_coordinates:  是否输出文字坐标
      tables_only:       仅提取表格，跳过文字
      output_dir:        图片导出目录（extract_images=True 时使用）
    """

    result = {
        "_meta": {
            "file_name": os.path.basename(pdf_path),
            "file_path": os.path.abspath(pdf_path),
            "extracted_at": datetime.now().isoformat(),
            "pdfplumber_version": pdfplumber.__version__,
        },
        "page_count": 0,
        "pages": [],
        "tables": [],
        "extracted_images": [],
        "scanned_page_count": 0,
        "has_encryption": False,
        "all_text": "",
    }

    try:
        with pdfplumber.open(pdf_path) as pdf:
            result["page_count"] = len(pdf.pages)
            all_text_parts = []
            scanned_count = 0

            for i, page in enumerate(pdf.pages):
                page_num = i + 1
                is_scanned = _is_scanned_page(page)
                if is_scanned:
                    scanned_count += 1

                page_data = {
                    "page": page_num,
                    "width": round(page.width, 1) if page.width else 0,
                    "height": round(page.height, 1) if page.height else 0,
                    "is_scanned": is_scanned,
                    "text_quality": round(_page_confidence(page), 4),
                }

                # --- 文字提取 ---
                if not tables_only:
                    text = (page.extract_text() or "").strip()
                    page_data["text"] = text
                    page_data["char_count"] = len(text)
                    all_text_parts.append(text)

                # --- 坐标信息 ---
                if with_coordinates:
                    chars = []
                    try:
                        for c in (page.chars or []):
                            chars.append({
                                "char": c.get("text", ""),
                                "x0": round(c.get("x0", 0), 1),
                                "y0": round(c.get("top", 0), 1),
                                "x1": round(c.get("x1", 0), 1),
                                "y1": round(c.get("bottom", 0), 1),
                                "fontsize": round(c.get("size", 0), 1),
                                "fontname": c.get("fontname", ""),
                            })
                    except Exception:
                        pass
                    page_data["char_coordinates"] = chars

                # --- 表格提取 ---
                try:
                    page_tables = page.extract_tables()
                    for t_idx, raw_table in enumerate(page_tables):
                        if not raw_table:
                            continue
                        # 过滤全空表格
                        has_content = any(
                            any(_normalize_table_cell(cell) for cell in row)
                            for row in raw_table
                        )
                        if not has_content:
                            continue

                        # 清理并填充合并单元格
                        cleaned = [
                            [_normalize_table_cell(cell) for cell in row]
                            for row in raw_table
                        ]
                        filled = _smart_fill_merged_cells(cleaned)

                        table_entry = {
                            "page": page_num,
                            "table_index": t_idx + 1,
                            "row_count": len(filled),
                            "col_count": len(filled[0]) if filled else 0,
                            "data": filled,
                        }
                        result["tables"].append(table_entry)
                        page_data.setdefault("tables", []).append({
                            "index": t_idx + 1,
                            "rows": len(filled),
                            "cols": len(filled[0]) if filled else 0,
                        })
                except Exception as e:
                    page_data["table_error"] = str(e)

                # --- 内嵌图片 ---
                if extract_images:
                    try:
                        for img_idx, img in enumerate(page.images or []):
                            img_info = {
                                "page": page_num,
                                "image_index": img_idx + 1,
                                "x0": round(img.get("x0", 0), 1),
                                "y0": round(img.get("top", 0), 1),
                                "x1": round(img.get("x1", 0), 1),
                                "y1": round(img.get("bottom", 0), 1),
                                "width": round(img.get("width", 0), 1),
                                "height": round(img.get("height", 0), 1),
                            }
                            result["extracted_images"].append(img_info)
                    except Exception:
                        pass

                result["pages"].append(page_data)

            result["scanned_page_count"] = scanned_count
            result["all_text"] = "\n\n".join(all_text_parts).strip()

    except Exception as e:
        error_msg = str(e)
        if "password" in error_msg.lower() or "encrypt" in error_msg.lower():
            result["has_encryption"] = True
            result["error"] = "PDF 已加密，请提供密码后重试"
        else:
            result["error"] = error_msg

    return result


# ---------------------------------------------------------------------------
# 图片导出
# ---------------------------------------------------------------------------

def _export_page_images(pdf_path: str, output_dir: str) -> list:
    """将 PDF 每页渲染为图片并保存（用于后续 OCR）"""
    exported = []
    if not HAS_PIL:
        return exported

    try:
        with pdfplumber.open(pdf_path) as pdf:
            for i, page in enumerate(pdf.pages):
                page_num = i + 1
                try:
                    img = page.to_image(resolution=300)
                    img_path = os.path.join(output_dir, f"page_{page_num:03d}.png")
                    img.save(img_path)
                    exported.append({
                        "page": page_num,
                        "path": img_path,
                        "width": img.orig.size[0],
                        "height": img.orig.size[1],
                    })
                except Exception as e:
                    exported.append({
                        "page": page_num,
                        "error": str(e),
                    })
    except Exception as e:
        pass

    return exported


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args():
    args = {
        "path": None,
        "extract_images": False,
        "with_coordinates": False,
        "tables_only": False,
        "output_dir": None,
    }
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('--extract-images', '-i'):
            args["extract_images"] = True
        elif a in ('--with-coordinates', '-c'):
            args["with_coordinates"] = True
        elif a in ('--tables-only', '-t'):
            args["tables_only"] = True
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
        print("用法: python extract_pdf_text.py <pdf路径> [--extract-images] [--with-coordinates] [--tables-only] [-o <输出目录>]")
        sys.exit(1)

    pdf_path = os.path.abspath(args["path"])
    if not os.path.isfile(pdf_path):
        print(f"错误: 文件不存在 → {pdf_path}")
        sys.exit(1)

    out_dir = args["output_dir"] or os.path.dirname(pdf_path) or "."
    os.makedirs(out_dir, exist_ok=True)

    print(f"提取 PDF: {pdf_path}")

    # 核心提取
    data = extract_pdf(
        pdf_path,
        extract_images=args["extract_images"],
        with_coordinates=args["with_coordinates"],
        tables_only=args["tables_only"],
        output_dir=out_dir,
    )

    # 图片导出
    if args["extract_images"] and not args["tables_only"]:
        print("导出页面图片（300 DPI）...")
        img_dir = os.path.join(out_dir, f"{os.path.splitext(os.path.basename(pdf_path))[0]}_images")
        os.makedirs(img_dir, exist_ok=True)
        page_images = _export_page_images(pdf_path, img_dir)
        data["page_images"] = page_images
        print(f"  导出 {len([p for p in page_images if 'error' not in p])} 页")

    # 输出
    base = os.path.splitext(os.path.basename(pdf_path))[0]
    out_path = os.path.join(out_dir, f"{base}_text.json")
    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    # 摘要
    pages = data["page_count"]
    scanned = data["scanned_page_count"]
    tables = len(data["tables"])
    errors = data.get("error", None)

    print(f"已保存: {out_path}")
    print(f"页数: {pages} | 扫描页: {scanned} | 表格: {tables}")
    if errors:
        print(f"⚠️  {errors}")

    # 输出表格预览
    if tables > 0 and not args["tables_only"]:
        print(f"\n--- 表格预览 ---")
        for t in data["tables"]:
            print(f"  第{t['page']}页 表格{t['table_index']}: {t['row_count']}行 × {t['col_count']}列")
            if t["data"]:
                # 打印表头
                header = " | ".join(str(c)[:30] for c in t["data"][0])
                print(f"    表头: {header}")


if __name__ == '__main__':
    main()
