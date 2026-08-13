#!/usr/bin/env python3
"""
QR/条形码 多策略扫描器 — 品牌入驻审核专用
============================================

基于 zxing-cpp + OpenCV 实现，从 quality-report-review 项目移植。
针对质检报告、商标证、授权书等文档中常见的问题 QR 码（模糊、低对比度、
旋转、小尺寸）进行多策略解码。

策略（按顺序执行）:
  1. 原始彩色图 → zxing 解码
  2. 灰度图 → zxing 解码
  3. CLAHE 对比度增强 → zxing 解码
  4. Otsu 二值化 + 自适应阈值 → zxing 解码
  5. 90°/180°/270° 旋转（仅当前面策略均无结果时触发）

去重：按 raw_value 去重，保留首次出现的解码结果。
证据：每个解码成功的 QR 码裁剪保存为独立图片。

依赖:
  pip install opencv-python zxing-cpp numpy

用法:
  python qr_scanner.py <图片路径>                        # 扫描单张图片
  python qr_scanner.py <图片> <图片2> ...                 # 扫描多张图片
  python qr_scanner.py <文件夹> --batch                   # 批量扫描文件夹
  python qr_scanner.py <PDF文件> --pdf --dpi 200          # PDF渲染后扫描（需要pymupdf）
  python qr_scanner.py <图片> --evidence evidence/        # 裁剪QR到指定目录
  python qr_scanner.py <图片> --json                      # 仅输出JSON不输出日志

输出 JSON 格式:
{
  "file": "原文件路径",
  "results": [
    {
      "page": 页码(从1开始),
      "image_path": "页面图片路径",
      "qr_codes": [
        {
          "raw_value": "https://example.com/report/123",
          "normalized_value": "https://example.com/report/123",
          "page": 1,
          "bbox": [x1, y1, x2, y2],
          "decode_method": "zxing_clahe",
          "image_path": "evidence/qr_p1_0_xxx.png",
          "status": "DECODED"
        }
      ],
      "duration_ms": 1234.5
    }
  ],
  "total_qr_count": 3,
  "scan_time_ms": 3456.7
}
"""

import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# 依赖检查
# ---------------------------------------------------------------------------

try:
    import cv2
    import numpy as np
except ImportError:
    print("错误: 需要安装 opencv-python 和 numpy", file=sys.stderr)
    print("  pip install opencv-python numpy", file=sys.stderr)
    sys.exit(1)

try:
    import zxingcpp
except ImportError:
    print("错误: 需要安装 zxing-cpp", file=sys.stderr)
    print("  pip install zxing-cpp", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class QRResult:
    """单条 QR 码解码结果"""
    raw_value: str
    normalized_value: str = ""
    page: int | None = None
    bbox: list[int] = field(default_factory=list)  # [x1, y1, x2, y2]
    decode_method: str = ""
    image_path: str = ""
    status: str = "DECODED"  # DECODED | QR_DETECTED_BUT_UNREADABLE


@dataclass
class QRScanResult:
    """单页扫描结果"""
    page_num: int
    image_path: str
    qr_codes: list[QRResult] = field(default_factory=list)
    duration_ms: float = 0.0


# ---------------------------------------------------------------------------
# 图片读取（支持 Windows Unicode 路径）
# ---------------------------------------------------------------------------

def _read_image(image_path: Path) -> np.ndarray | None:
    """
    使用 np.fromfile + cv2.imdecode 读取图片。
    避免 cv2.imread() 在 Windows 上不支持非 ASCII 路径的问题。
    """
    try:
        data = np.fromfile(str(image_path), dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is None:
            print(f"[WARN] 无法解码图片: {image_path}", file=sys.stderr)
        return img
    except Exception as e:
        print(f"[WARN] 读取图片失败 {image_path}: {e}", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# zxing 解码
# ---------------------------------------------------------------------------

def _decode_with_zxing(img: np.ndarray) -> list[QRResult]:
    """使用 zxing-cpp 解码图片中的条码/QR码"""
    results = []
    try:
        barcodes = zxingcpp.read_barcodes(img)
        for bc in barcodes:
            pos = bc.position
            bbox = []
            if pos:
                bbox = [
                    int(pos.top_left.x), int(pos.top_left.y),
                    int(pos.bottom_right.x), int(pos.bottom_right.y),
                ]
            results.append(QRResult(
                raw_value=bc.text,
                normalized_value=bc.text,
                bbox=bbox,
                decode_method="zxing_original",
            ))
    except Exception as e:
        # zxing 解码失败时静默处理，很多图片确实没有 QR 码
        pass
    return results


def _deduplicate(qr_list: list[QRResult]) -> list[QRResult]:
    """按 raw_value 去重"""
    seen = set()
    unique = []
    for qr in qr_list:
        if qr.raw_value not in seen:
            seen.add(qr.raw_value)
            unique.append(qr)
    return unique


# ---------------------------------------------------------------------------
# 核心扫描函数
# ---------------------------------------------------------------------------

def scan_page(
    image_path: Path,
    page_num: int = 0,
    evidence_dir: Path | None = None,
    verbose: bool = True,
) -> QRScanResult:
    """
    对单页图片执行多策略 QR 码扫描。

    策略（管道模式，前面的结果不阻止后面的尝试）:
    1. 原始彩色图
    2. 灰度图
    3. CLAHE 对比度增强
    4. Otsu 二值化 + 自适应高斯阈值
    5. 90°/180°/270° 旋转（仅当去重后 0 结果时触发）

    Args:
        image_path: 页面图片路径
        page_num: 页码（从1开始）
        evidence_dir: 裁剪 QR 码的输出目录
        verbose: 是否输出 debug 日志

    Returns:
        QRScanResult 包含该页所有解码的 QR 码
    """
    start = time.monotonic()
    img = _read_image(image_path)
    if img is None:
        return QRScanResult(page_num=page_num, image_path=str(image_path))

    all_qr: list[QRResult] = []
    height, width = img.shape[:2]

    # --- 策略 1: 原始图 ---
    qrs = _decode_with_zxing(img)
    for q in qrs:
        q.decode_method = "zxing_original"
        q.page = page_num
    all_qr.extend(qrs)
    if verbose:
        print(f"  页 {page_num}, 原始图: {len(qrs)} 个 QR", file=sys.stderr)

    # --- 策略 2: 灰度图 ---
    if len(img.shape) == 3:
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    else:
        gray = img
    qrs = _decode_with_zxing(gray)
    for q in qrs:
        q.decode_method = "zxing_grayscale"
        q.page = page_num
    all_qr.extend(qrs)
    if verbose:
        print(f"  页 {page_num}, 灰度图: {len(qrs)} 个 QR", file=sys.stderr)

    # --- 策略 3: CLAHE 对比度增强 ---
    if len(gray.shape) == 2:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        enhanced = clahe.apply(gray)
        qrs = _decode_with_zxing(enhanced)
        for q in qrs:
            q.decode_method = "zxing_clahe"
            q.page = page_num
        all_qr.extend(qrs)
        if verbose:
            print(f"  页 {page_num}, CLAHE: {len(qrs)} 个 QR", file=sys.stderr)

    # --- 策略 4: 二值化 ---
    if len(gray.shape) == 2:
        # Otsu
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        qrs = _decode_with_zxing(binary)
        for q in qrs:
            q.decode_method = "zxing_binary"
            q.page = page_num
        all_qr.extend(qrs)
        if verbose:
            print(f"  页 {page_num}, 二值化(Otsu): {len(qrs)} 个 QR", file=sys.stderr)

        # 自适应高斯阈值
        adaptive = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY, 15, 2,
        )
        qrs = _decode_with_zxing(adaptive)
        for q in qrs:
            q.decode_method = "zxing_binary_adaptive"
            q.page = page_num
        all_qr.extend(qrs)
        if verbose:
            print(f"  页 {page_num}, 自适应二值化: {len(qrs)} 个 QR", file=sys.stderr)

    # --- 策略 5: 旋转（仅当前面无结果时触发） ---
    if len(_deduplicate(all_qr)) == 0:
        for angle, label in [(90, "rot90"), (180, "rot180"), (270, "rot270")]:
            if angle == 180:
                rotated = cv2.rotate(img, cv2.ROTATE_180)
            elif angle == 90:
                rotated = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
            else:
                rotated = cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE)

            qrs = _decode_with_zxing(rotated)
            for q in qrs:
                q.decode_method = f"zxing_{label}"
                q.page = page_num
            all_qr.extend(qrs)
            if verbose:
                print(f"  页 {page_num}, {label}: {len(qrs)} 个 QR", file=sys.stderr)

    # --- 去重 ---
    unique_qrs = _deduplicate(all_qr)

    # --- 标准化值 ---
    for qr in unique_qrs:
        qr.normalized_value = qr.raw_value.strip()

    # --- 保存裁剪证据 ---
    if evidence_dir:
        evidence_dir.mkdir(parents=True, exist_ok=True)
        for i, qr in enumerate(unique_qrs):
            if qr.bbox:
                x1, y1, x2, y2 = qr.bbox
                # 加 10px padding，限制在图片边界内
                x1, y1 = max(0, x1 - 10), max(0, y1 - 10)
                x2, y2 = min(width, x2 + 10), min(height, y2 + 10)
                if x2 > x1 and y2 > y1:
                    crop = img[y1:y2, x1:x2]
                    crop_name = f"qr_p{page_num}_{i}_{Path(image_path).stem}.png"
                    crop_path = evidence_dir / crop_name
                    # 使用 imencode 支持 Unicode 路径
                    success, encoded = cv2.imencode(".png", crop)
                    if success:
                        with open(str(crop_path), "wb") as f:
                            f.write(encoded.tobytes())
                        qr.image_path = str(crop_path)

    elapsed = (time.monotonic() - start) * 1000
    if verbose:
        print(
            f"  页 {page_num} QR 扫描完成: {len(unique_qrs)} 唯一码 / {len(all_qr)} 原始候选, {elapsed:.0f}ms",
            file=sys.stderr,
        )

    return QRScanResult(
        page_num=page_num,
        image_path=str(image_path),
        qr_codes=unique_qrs,
        duration_ms=elapsed,
    )


def scan_pages(
    image_paths: list[Path],
    evidence_dir: Path | None = None,
    verbose: bool = True,
) -> list[QRScanResult]:
    """扫描多个页面图片，返回合并结果"""
    all_results = []
    for i, img_path in enumerate(image_paths):
        result = scan_page(
            img_path,
            page_num=i + 1,
            evidence_dir=evidence_dir,
            verbose=verbose,
        )
        all_results.append(result)
    return all_results


def collect_all_qr_codes(scan_results: list[QRScanResult]) -> list[QRResult]:
    """收集所有页面结果中的唯一 QR 码"""
    all_qr = []
    for sr in scan_results:
        all_qr.extend(sr.qr_codes)
    return _deduplicate(all_qr)


# ---------------------------------------------------------------------------
# PDF 支持
# ---------------------------------------------------------------------------

def scan_pdf(
    pdf_path: Path,
    dpi: int = 200,
    evidence_dir: Path | None = None,
    max_pages: int = 10,
    verbose: bool = True,
) -> list[QRScanResult]:
    """
    将 PDF 逐页渲染为图片后扫描 QR 码。

    Args:
        pdf_path: PDF 文件路径
        dpi: 渲染 DPI（150=快, 200=平衡, 300=高质量）
        evidence_dir: 裁剪 QR 码的输出目录
        max_pages: 最多扫描页数（QR 码通常在前几页）
        verbose: 是否输出日志

    Returns:
        QRScanResult 列表
    """
    try:
        import fitz  # PyMuPDF
    except ImportError:
        print("错误: PDF 渲染需要 PyMuPDF", file=sys.stderr)
        print("  pip install pymupdf", file=sys.stderr)
        return []

    import tempfile
    import shutil

    doc = fitz.open(str(pdf_path))
    total_pages = min(len(doc), max_pages)
    tmp_dir = tempfile.mkdtemp(prefix='qr_scan_pdf_')

    try:
        if verbose:
            print(f"PDF: {pdf_path.name}, {total_pages}/{len(doc)} 页, DPI={dpi}", file=sys.stderr)

        image_paths = []
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)

        for i in range(total_pages):
            page = doc[i]
            pix = page.get_pixmap(matrix=mat)
            img_path = Path(tmp_dir) / f"page_{i + 1:03d}.png"
            pix.save(str(img_path))
            image_paths.append(img_path)

        results = scan_pages(image_paths, evidence_dir=evidence_dir, verbose=verbose)

        # 更新页面引用到源 PDF
        for r in results:
            r.image_path = f"{pdf_path}#page={r.page_num}"

        return results

    finally:
        doc.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 输出序列化
# ---------------------------------------------------------------------------

def _qr_to_dict(qr: QRResult) -> dict:
    return {
        "raw_value": qr.raw_value,
        "normalized_value": qr.normalized_value,
        "page": qr.page,
        "bbox": qr.bbox,
        "decode_method": qr.decode_method,
        "image_path": qr.image_path,
        "status": qr.status,
    }


def _result_to_dict(r: QRScanResult) -> dict:
    return {
        "page": r.page_num,
        "image_path": r.image_path,
        "qr_codes": [_qr_to_dict(q) for q in r.qr_codes],
        "duration_ms": round(r.duration_ms, 1),
    }


def results_to_json(
    results: list[QRScanResult],
    source_file: str,
    total_ms: float,
) -> str:
    """将扫描结果序列化为 JSON 字符串"""
    all_unique = collect_all_qr_codes(results)
    output = {
        "file": source_file,
        "results": [_result_to_dict(r) for r in results],
        "total_qr_count": len(all_unique),
        "scan_time_ms": round(total_ms, 1),
    }
    return json.dumps(output, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# 便捷函数（可供其他脚本 import 使用）
# ---------------------------------------------------------------------------

def scan_file(
    file_path: str,
    evidence_dir: str | None = None,
    dpi: int = 200,
    verbose: bool = True,
) -> dict:
    """
    扫描任意文件（图片或 PDF），返回 dict 结果。

    用法:
      from qr_scanner import scan_file
      result = scan_file("质量报告.pdf", evidence_dir="evidence/")
      for qr in result["qr_codes"]:
          print(qr["raw_value"])
    """
    path = Path(file_path)
    ev_dir = Path(evidence_dir) if evidence_dir else None

    start = time.monotonic()

    if path.suffix.lower() == '.pdf':
        results = scan_pdf(path, dpi=dpi, evidence_dir=ev_dir, verbose=verbose)
    else:
        results = scan_pages([path], evidence_dir=ev_dir, verbose=verbose)

    elapsed = (time.monotonic() - start) * 1000
    all_qr = collect_all_qr_codes(results)

    return {
        "file": str(path),
        "results": [_result_to_dict(r) for r in results],
        "qr_codes": [_qr_to_dict(q) for q in all_qr],
        "total_qr_count": len(all_qr),
        "scan_time_ms": round(elapsed, 1),
    }


# ============================================================================
# CLI
# ============================================================================

def main():
    import argparse

    # 处理 stdout 编码
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(
        description="QR/条形码 多策略扫描器 — zxing-cpp + OpenCV",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例:
  python qr_scanner.py 报告第1页.png
  python qr_scanner.py 第1页.png 第2页.png 第3页.png --evidence evidence/
  python qr_scanner.py 质检报告.pdf --pdf --dpi 250
  python qr_scanner.py 审核文件夹/ --batch
  python qr_scanner.py 报告.pdf --pdf --json  2>nul     (Windows: 仅输出JSON)
        """
    )
    parser.add_argument("paths", nargs="+", help="图片/PDF 路径（或多个）")
    parser.add_argument("--pdf", "-p", action="store_true", help="作为 PDF 处理（渲染后扫描）")
    parser.add_argument("--batch", "-b", action="store_true", help="批量扫描文件夹")
    parser.add_argument("--dpi", type=int, default=200, help="PDF 渲染 DPI (默认: 200)")
    parser.add_argument("--evidence", "-e", default=None, help="QR 码裁剪输出目录")
    parser.add_argument("--output", "-o", default=None, help="结果 JSON 输出路径")
    parser.add_argument("--json", "-j", action="store_true", help="仅输出 JSON（抑制 stderr 日志）")
    parser.add_argument("--max-pages", type=int, default=10, help="PDF 最多扫描页数 (默认: 10)")

    args = parser.parse_args()
    verbose = not args.json

    start = time.monotonic()
    all_results = []

    # 判断文件类型
    img_exts = {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif', '.gif'}

    if args.batch:
        # 批量扫描文件夹
        folder = Path(args.paths[0])
        if not folder.is_dir():
            print(f"错误: --batch 需要文件夹路径，收到: {folder}", file=sys.stderr)
            sys.exit(1)

        files = []
        for ext in img_exts:
            files.extend(folder.glob(f"*{ext}"))
            files.extend(folder.glob(f"*{ext.upper()}"))
        files.extend(folder.glob("*.pdf"))
        files.extend(folder.glob("*.PDF"))
        files = sorted(set(files))

        if verbose:
            print(f"批量扫描 {len(files)} 个文件: {folder}", file=sys.stderr)

        for f in files:
            if f.suffix.lower() == '.pdf':
                results = scan_pdf(
                    f, dpi=args.dpi,
                    evidence_dir=Path(args.evidence) if args.evidence else None,
                    max_pages=args.max_pages, verbose=verbose,
                )
            else:
                results = scan_pages(
                    [f],
                    evidence_dir=Path(args.evidence) if args.evidence else None,
                    verbose=verbose,
                )
            all_results.extend(results)
    elif args.pdf:
        # PDF 模式
        for p in args.paths:
            path = Path(p)
            if not path.exists():
                print(f"[SKIP] 文件不存在: {p}", file=sys.stderr)
                continue
            results = scan_pdf(
                path, dpi=args.dpi,
                evidence_dir=Path(args.evidence) if args.evidence else None,
                max_pages=args.max_pages, verbose=verbose,
            )
            all_results.extend(results)
    else:
        # 图片模式
        paths = [Path(p) for p in args.paths if Path(p).exists()]
        if not paths:
            print("错误: 未找到有效文件", file=sys.stderr)
            sys.exit(1)
        evidence = Path(args.evidence) if args.evidence else None
        for i, p in enumerate(paths):
            result = scan_page(p, page_num=i + 1, evidence_dir=evidence, verbose=verbose)
            all_results.append(result)

    total_ms = (time.monotonic() - start) * 1000

    # 输出
    source = args.paths[0]
    json_output = results_to_json(all_results, source, total_ms)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json_output, encoding='utf-8')
        if verbose:
            print(f"结果已保存: {args.output}", file=sys.stderr)

    # 始终输出 JSON 到 stdout
    print(json_output)

    # 摘要到 stderr
    if verbose:
        all_qr = collect_all_qr_codes(all_results)
        print(f"\n总计: {len(all_qr)} 个唯一 QR 码, {total_ms:.0f}ms", file=sys.stderr)
        for qr in all_qr:
            print(f"  [{qr.decode_method}] {qr.raw_value[:100]}", file=sys.stderr)


if __name__ == '__main__':
    main()
