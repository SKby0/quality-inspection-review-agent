#!/usr/bin/env python3
"""
OCR 图片精准识别工具 — 品牌入驻审核专用
==========================================

专为电商入驻审核场景设计，强调识别准确率与结果可审计：
  - 多路图片预处理增强（灰度、对比度、锐化、直方图均衡、自适应阈值、去噪）
  - PaddleOCR 中文识别 + 角度校正
  - 每段文字的置信度（用于标记不确定结果）
  - 文字坐标（bounding box / polygon）
  - 阅读顺序排序（从上到下、从左到右）
  - 批量处理模式
  - 低置信度文字自动标记

用法：
  python ocr_image.py <图片路径>                          # 单文件
  python ocr_image.py <图片路径> --no-preprocess           # 跳过预处理
  python ocr_image.py <图片路径> --high-quality            # 高质量模式（更慢但更准）
  python ocr_image.py <文件夹路径> --batch                 # 批量处理
  python ocr_image.py <图片路径> --sort-by-position        # 按位置排序输出
  python ocr_image.py <图片路径> -o <输出目录>

输出 JSON 结构：
  {
    "texts": ["识别的文字行1", ...],                          // 全部文字（按阅读顺序）
    "blocks": [{text, confidence, polygon, position}],        // 每个文字块
    "avg_confidence": 0.95,                                   // 平均置信度
    "low_confidence_texts": ["低置信度文字..."],              // 置信度 < 0.8 的文字
    "preprocess_applied": ["grayscale", "contrast", ...],     // 使用的预处理方法
  }

依赖：paddleocr, Pillow, numpy
"""

import json
import sys
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

# ---------------------------------------------------------------------------
# 依赖检查
# ---------------------------------------------------------------------------

try:
    from paddleocr import PaddleOCR
    HAS_PADDLEOCR = True
except ImportError:
    HAS_PADDLEOCR = False
    print("错误: 请安装 PaddleOCR → pip install paddleocr", file=sys.stderr)
    sys.exit(1)

try:
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps, ImageStat
    HAS_PIL = True
except ImportError:
    HAS_PIL = False
    print("警告: Pillow 未安装，预处理功能不可用 → pip install Pillow", file=sys.stderr)

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False


# ---------------------------------------------------------------------------
# 全局引擎（延迟初始化）
# ---------------------------------------------------------------------------

_ocr_engine: Optional[PaddleOCR] = None


def _get_ocr(high_quality: bool = False):
    """获取 OCR 引擎实例"""
    global _ocr_engine
    if _ocr_engine is not None:
        return _ocr_engine
    kwargs = {
        'lang': 'ch',
        'use_textline_orientation': True,   # 文字方向分类器（矫正旋转文字）
    }
    if high_quality:
        # 高质量模式：使用更精确但更慢的模型
        kwargs['text_det_thresh'] = 0.2       # 降低检测阈值（更多文字区域）
        kwargs['text_det_box_thresh'] = 0.4   # 降低框阈值
        kwargs['text_recognition_batch_size'] = 1  # 逐张识别（最高精度）
    _ocr_engine = PaddleOCR(**kwargs)
    return _ocr_engine


# ---------------------------------------------------------------------------
# 图片预处理 —— 多路增强策略
# ---------------------------------------------------------------------------

def _assess_image_quality(img: Image.Image) -> dict:
    """评估图片质量，返回各项指标"""
    if not HAS_PIL:
        return {"needs_preprocess": True}

    try:
        gray = img.convert("L")
        stat = ImageStat.Stat(gray)

        # 对比度：标准差
        pixels = list(gray.getdata())
        if HAS_NUMPY:
            arr = np.array(pixels)
            std_dev = float(arr.std())
            contrast_score = min(1.0, std_dev / 64.0)  # 归一化
        else:
            contrast_score = 0.5

        # 亮度
        brightness = stat.mean[0] if stat.mean else 128

        # 文字密度（像素值 < 128 的比例作为文字密度代理）
        dark_ratio = sum(1 for p in pixels if p < 128) / max(len(pixels), 1)

        return {
            "brightness": round(brightness, 1),
            "contrast_score": round(contrast_score, 3),
            "dark_pixel_ratio": round(dark_ratio, 3),
            "needs_preprocess": contrast_score < 0.3 or brightness < 40 or brightness > 220,
            "is_low_contrast": contrast_score < 0.25,
            "is_too_dark": brightness < 40,
            "is_too_bright": brightness > 220,
        }
    except Exception:
        return {"needs_preprocess": True}


def _generate_preprocess_variants(img: Image.Image) -> list:
    """
    生成多个预处理版本，OCR 后合并去重取最优。
    返回 [(variant_name, Image), ...]
    """
    variants = [("原始", img)]

    if not HAS_PIL:
        return variants

    try:
        # 确保 RGB
        if img.mode not in ('RGB', 'L'):
            img = img.convert('RGB')

        # 转为灰度作为后续操作基础
        gray = img.convert('L')

        quality = _assess_image_quality(img)

        # 1. 灰度图（始终加）
        variants.append(("灰度", gray.convert('RGB')))

        # 2. 对比度增强 1.5x（低对比度时做 2.0x）
        factor = 2.0 if quality.get("is_low_contrast") else 1.5
        enhancer = ImageEnhance.Contrast(gray)
        contrast_img = enhancer.enhance(factor)
        variants.append((f"对比度x{factor}", contrast_img.convert('RGB')))

        # 3. 锐化
        sharp_img = gray.filter(ImageFilter.SHARPEN)
        variants.append(("锐化", sharp_img.convert('RGB')))

        # 4. 直方图均衡化
        equalized = ImageOps.equalize(gray)
        variants.append(("直方图均衡", equalized.convert('RGB')))

        # 5. 自适应阈值二值化（使用 PIL 模拟 — 大块阈值）
        if quality.get("is_low_contrast") or quality.get("is_too_bright"):
            # 二值化：阈值取平均亮度
            stat = ImageStat.Stat(gray)
            threshold = (stat.mean[0] or 128) * 0.85
            binary = gray.point(lambda p: 0 if p < threshold else 255)
            variants.append(("二值化", binary.convert('RGB')))

        # 6. 去噪（中值滤波）
        denoised = gray.filter(ImageFilter.MedianFilter(size=3))
        variants.append(("去噪", denoised.convert('RGB')))

    except Exception:
        pass

    return variants


# ---------------------------------------------------------------------------
# 文字排序
# ---------------------------------------------------------------------------

def _sort_blocks_reading_order(blocks: list) -> list:
    """
    按阅读顺序排序文字块：从上到下、从左到右。
    使用 Y 坐标为主要排序键，同一行（Y 坐标接近）按 X 排序。
    """
    if not blocks:
        return blocks

    # 计算每行的 Y 中心
    for b in blocks:
        poly = b.get("polygon", [])
        if poly and len(poly) >= 4:
            ys = [poly[i][1] for i in range(len(poly)) if i % 2 == 0]
            xs = [poly[i][0] for i in range(len(poly)) if i % 2 == 0]
            b["_y_center"] = sum(ys) / len(ys) if ys else 0
            b["_x_center"] = sum(xs) / len(xs) if xs else 0
        else:
            b["_y_center"] = b.get("position", {}).get("y", 0)
            b["_x_center"] = b.get("position", {}).get("x", 0)

    # 同一行的阈值（文字高度的 50%）
    block_heights = []
    for b in blocks:
        poly = b.get("polygon", [])
        if poly and len(poly) >= 4:
            ys = [poly[i][1] for i in range(len(poly)) if i % 2 == 0]
            block_heights.append(max(ys) - min(ys) if ys else 10)
    avg_height = sum(block_heights) / len(block_heights) if block_heights else 10
    row_threshold = avg_height * 0.6

    # 按 Y 排序，同 Y 行内按 X 排序
    sorted_blocks = sorted(blocks, key=lambda b: (
        round(b.get("_y_center", 0) / row_threshold) * row_threshold,
        b.get("_x_center", 0),
    ))

    # 清理临时字段
    for b in sorted_blocks:
        b.pop("_y_center", None)
        b.pop("_x_center", None)

    return sorted_blocks


# ---------------------------------------------------------------------------
# 核心 OCR
# ---------------------------------------------------------------------------

def ocr_image(image_path: str, *,
              preprocess: bool = True,
              high_quality: bool = False,
              sort_by_position: bool = True,
              low_conf_threshold: float = 0.80) -> dict:
    """
    对图片执行 OCR 识别。

    参数：
      image_path:          图片文件路径
      preprocess:          是否启用多路预处理增强
      high_quality:        高质量模式（降低检测阈值，更慢但更准）
      sort_by_position:    按阅读顺序排序输出
      low_conf_threshold:  低置信度阈值（低于此值的文字单独标记）

    返回：
      结构化 OCR 结果字典
    """

    result = {
        "_meta": {
            "file_name": os.path.basename(image_path),
            "file_path": os.path.abspath(image_path),
            "extracted_at": datetime.now().isoformat(),
            "ocr_engine": "PaddleOCR",
            "language": "ch",
            "high_quality_mode": high_quality,
        },
        "texts": [],
        "blocks": [],
        "confidence_scores": [],
        "avg_confidence": 0.0,
        "low_confidence_texts": [],
        "preprocess_applied": [],
        "quality_assessment": {},
        "error": None,
    }

    # 文件存在检查
    if not os.path.isfile(image_path):
        result["error"] = f"文件不存在: {image_path}"
        return result

    # 图片质量评估
    if HAS_PIL:
        try:
            result["quality_assessment"] = _assess_image_quality(Image.open(image_path))
        except Exception:
            pass

    ocr = _get_ocr(high_quality=high_quality)

    # ---- 多路预处理识别 ----
    if preprocess and HAS_PIL:
        try:
            img = Image.open(image_path)
            variants = _generate_preprocess_variants(img)
            result["preprocess_applied"] = [v[0] for v in variants]

            all_blocks_by_text = {}  # {text: best_block}  去重合并
            all_confidences = []

            for v_name, v_img in variants:
                # 保存临时文件
                tmp_ext = os.path.splitext(image_path)[1] or ".png"
                tmp_path = image_path + f"._ocr_tmp_{hash(v_name) % 10000}{tmp_ext}"
                try:
                    if v_img.mode == 'RGB':
                        v_img.save(tmp_path)
                    else:
                        v_img.convert('RGB').save(tmp_path)

                    raw_results = ocr.predict(tmp_path)
                    if not raw_results:
                        continue

                    for r in raw_results:
                        try:
                            data = r.json if hasattr(r, 'json') else r
                            inner = data.get('res', data)
                        except Exception:
                            continue

                        rec_texts = inner.get('rec_texts', [])
                        rec_scores = inner.get('rec_scores', [])
                        rec_polys = inner.get('rec_polys', [])

                        for t_idx, text in enumerate(rec_texts):
                            if not text or not text.strip():
                                continue
                            conf = rec_scores[t_idx] if t_idx < len(rec_scores) else 0.0
                            poly = rec_polys[t_idx] if t_idx < len(rec_polys) else []
                            all_confidences.append(conf)

                            # 去重：保留置信度最高的版本
                            key = text.strip()
                            block = {
                                "text": key,
                                "confidence": round(conf, 4),
                                "polygon": poly,
                                "preprocess_variant": v_name,
                            }
                            if key not in all_blocks_by_text or conf > all_blocks_by_text[key]["confidence"]:
                                all_blocks_by_text[key] = block
                finally:
                    if os.path.exists(tmp_path):
                        try:
                            os.remove(tmp_path)
                        except Exception:
                            pass

            # 组装结果
            blocks = list(all_blocks_by_text.values())
            if sort_by_position:
                blocks = _sort_blocks_reading_order(blocks)

            result["blocks"] = blocks
            result["confidence_scores"] = [b["confidence"] for b in blocks]
            result["texts"] = [b["text"] for b in blocks]

            if all_confidences:
                result["avg_confidence"] = round(sum(all_confidences) / len(all_confidences), 4)

            # 标记低置信度文字
            result["low_confidence_texts"] = [
                b for b in blocks if b["confidence"] < low_conf_threshold
            ]
            result["low_confidence_count"] = len(result["low_confidence_texts"])

            return result

        except Exception as e:
            # 预处理失败，回退到直接 OCR
            result["preprocess_error"] = str(e)
            result["preprocess_applied"] = ["none (fallback)"]

    # ---- 直接 OCR（无预处理或预处理失败） ----
    try:
        raw_results = ocr.predict(image_path)
        if not raw_results:
            result["error"] = "OCR 返回空结果"
            return result

        all_blocks = []
        all_confs = []

        for r_idx, r in enumerate(raw_results):
            try:
                data = r.json if hasattr(r, 'json') else r
                inner = data.get('res', data)
            except Exception:
                continue

            rec_texts = inner.get('rec_texts', [])
            rec_scores = inner.get('rec_scores', [])
            rec_polys = inner.get('rec_polys', [])

            for t_idx, text in enumerate(rec_texts):
                if not text or not text.strip():
                    continue
                conf = rec_scores[t_idx] if t_idx < len(rec_scores) else 0.0
                poly = rec_polys[t_idx] if t_idx < len(rec_polys) else []

                all_confs.append(conf)
                all_blocks.append({
                    "text": text.strip(),
                    "confidence": round(conf, 4),
                    "polygon": poly,
                    "preprocess_variant": "none",
                })

        if sort_by_position:
            all_blocks = _sort_blocks_reading_order(all_blocks)

        result["blocks"] = all_blocks
        result["confidence_scores"] = [b["confidence"] for b in all_blocks]
        result["texts"] = [b["text"] for b in all_blocks]
        result["avg_confidence"] = round(sum(all_confs) / len(all_confs), 4) if all_confs else 0

        result["low_confidence_texts"] = [
            b for b in all_blocks if b["confidence"] < low_conf_threshold
        ]
        result["low_confidence_count"] = len(result["low_confidence_texts"])

    except Exception as e:
        result["error"] = f"OCR 识别异常: {e}"

    return result


def ocr_batch(dir_path: str, **kwargs) -> list:
    """批量 OCR 文件夹中所有图片"""
    img_exts = {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tiff', '.tif'}
    results = []

    for root, _, files in os.walk(dir_path):
        for fname in sorted(files):
            ext = os.path.splitext(fname)[1].lower()
            if ext in img_exts:
                fpath = os.path.join(root, fname)
                try:
                    r = ocr_image(fpath, **kwargs)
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

def _parse_args():
    args = {
        "path": None,
        "batch": False,
        "no_preprocess": False,
        "high_quality": False,
        "sort_by_position": True,
        "output_dir": None,
    }
    argv = sys.argv[1:]
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ('--batch', '-b'):
            args["batch"] = True
        elif a in ('--no-preprocess',):
            args["no_preprocess"] = True
        elif a in ('--high-quality', '-q'):
            args["high_quality"] = True
        elif a in ('--sort-by-position',):
            args["sort_by_position"] = True
        elif a in ('--no-sort',):
            args["sort_by_position"] = False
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
        print("用法: python ocr_image.py <图片路径> [选项]")
        print("      python ocr_image.py --help  查看完整帮助")
        sys.exit(1)

    path = os.path.abspath(args["path"])

    ocr_kwargs = {
        "preprocess": not args["no_preprocess"],
        "high_quality": args["high_quality"],
        "sort_by_position": args["sort_by_position"],
    }

    # 批量模式
    if args["batch"]:
        if not os.path.isdir(path):
            print(f"错误: --batch 需要文件夹路径")
            sys.exit(1)
        print(f"批量 OCR: {path}")
        results = ocr_batch(path, **ocr_kwargs)

        out_dir = args["output_dir"] or path
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, "batch_ocr_results.json")
        with open(out_path, 'w', encoding='utf-8') as f:
            json.dump({
                "source_dir": path,
                "extracted_at": datetime.now().isoformat(),
                "file_count": len(results),
                "files": results,
            }, f, ensure_ascii=False, indent=2)

        ok = sum(1 for r in results if not r.get("error"))
        print(f"完成: {ok}/{len(results)} 成功 → {out_path}")
        return

    # 单文件模式
    if not os.path.isfile(path):
        print(f"错误: 文件不存在: {path}")
        sys.exit(1)

    print(f"OCR 识别: {path}")
    if args["high_quality"]:
        print("  模式: 高质量（检测阈值降低）")
    if args["no_preprocess"]:
        print("  预处理: 跳过")
    else:
        print("  预处理: 多路增强")

    data = ocr_image(path, **ocr_kwargs)

    out_dir = args["output_dir"] or os.path.dirname(path) or "."
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    out_path = os.path.join(out_dir, f"{base}_ocr.json")

    with open(out_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

    # 摘要
    text_count = len(data["texts"])
    avg_conf = data.get("avg_confidence", 0)
    low_count = data.get("low_confidence_count", 0)
    preprocess = ", ".join(data.get("preprocess_applied", []))

    print(f"已保存: {out_path}")
    print(f"识别文字: {text_count} 段 | 平均置信度: {avg_conf:.2%} | 低置信度: {low_count}")
    if preprocess:
        print(f"预处理方法: {preprocess}")

    # 低置信度警告
    if low_count > 0:
        print(f"\n[!] LOW CONFIDENCE (< 80%), please manually verify:")
        for b in data["low_confidence_texts"]:
            print(f"  [{b['confidence']:.2%}] {b['text'][:80]}")

    # output text preview
    if text_count > 0:
        print(f"\n--- OCR Text ({text_count} segments) ---")
        for i, t in enumerate(data["texts"][:30]):
            conf = data["blocks"][i]["confidence"] if i < len(data["blocks"]) else 0
            flag = " [!]" if conf < 0.8 else ""
            print(f"  [{conf:.2%}{flag}] {t[:100]}")


if __name__ == '__main__':
    main()
