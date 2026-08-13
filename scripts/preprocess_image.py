#!/usr/bin/env python3
"""OpenCV image preprocessing for better OCR results.

Applies enhancement pipeline to images before OCR:
  - Grayscale conversion
  - Denoising (Non-local Means)
  - Deskew (rotation correction)
  - Contrast enhancement (CLAHE)
  - Adaptive thresholding / sharpening

Usage:
  python preprocess_image.py <input_image> [output_image]
  python preprocess_image.py <input_dir> --batch [--output-dir <dir>]

Requires: opencv-python (pip install opencv-python)
          numpy (pip install numpy)
"""

import argparse
import os
import sys

try:
    import cv2
    import numpy as np
except ImportError:
    print("ERROR: opencv-python and numpy required.", file=sys.stderr)
    print("Install: pip install opencv-python numpy", file=sys.stderr)
    sys.exit(1)

IMG_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.bmp', '.gif', '.tiff', '.tif', '.webp'}


def get_skew_angle(image):
    """Detect skew angle using Hough Line Transform."""
    gray = image if len(image.shape) == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    # Binary threshold
    _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # Find all lines
    lines = cv2.HoughLinesP(binary, 1, np.pi / 180, 100,
                            minLineLength=100, maxLineGap=10)
    if lines is None:
        return 0.0
    angles = []
    for line in lines:
        x1, y1, x2, y2 = line[0]
        if x2 - x1 == 0:
            continue
        angle = np.arctan2(y2 - y1, x2 - x1) * 180.0 / np.pi
        if -45 < angle < 45:
            angles.append(angle)
    if not angles:
        return 0.0
    return np.median(angles)


def deskew(image):
    """Correct image skew by detected angle."""
    angle = get_skew_angle(image)
    if abs(angle) < 0.3:
        return image
    h, w = image.shape[:2]
    center = (w // 2, h // 2)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    rotated = cv2.warpAffine(image, matrix, (w, h),
                             flags=cv2.INTER_CUBIC,
                             borderMode=cv2.BORDER_REPLICATE)
    return rotated


def preprocess(image_path, output_path=None, *,
               deskew_enabled=True,
               denoise_enabled=True,
               clahe_enabled=True,
               sharpen_enabled=True,
               adaptive_threshold=False):
    """Full preprocessing pipeline.

    Returns enhanced image as numpy array, and saves to output_path if given.
    """
    img = cv2.imread(image_path)
    if img is None:
        raise ValueError(f"Cannot read image: {image_path}")

    # Step 1: Grayscale
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    # Step 2: Deskew
    if deskew_enabled:
        gray = deskew(gray)

    # Step 3: Denoise (Non-local Means — preserves edges)
    if denoise_enabled:
        # Estimate noise level
        h = 10  # filter strength; higher = more smoothing
        gray = cv2.fastNlMeansDenoising(gray, None, h, 7, 21)

    # Step 4: CLAHE contrast enhancement
    if clahe_enabled:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        gray = clahe.apply(gray)

    # Step 5: Sharpening
    if sharpen_enabled:
        kernel = np.array([[-1, -1, -1],
                           [-1,  9, -1],
                           [-1, -1, -1]])
        gray = cv2.filter2D(gray, -1, kernel)

    # Step 6: Adaptive threshold (optional — binarizes output; good for text-dominant docs)
    if adaptive_threshold:
        gray = cv2.adaptiveThreshold(gray, 255,
                                     cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                     cv2.THRESH_BINARY, 11, 2)

    if output_path:
        cv2.imwrite(output_path, gray)
        print(f"Saved: {output_path}", file=sys.stderr)

    return gray


def batch_preprocess(input_dir, output_dir, **kwargs):
    """Process all images in a directory."""
    os.makedirs(output_dir, exist_ok=True)
    files = sorted(f for f in os.listdir(input_dir)
                   if os.path.splitext(f)[1].lower() in IMG_EXTENSIONS)
    if not files:
        print(f"No image files found in {input_dir}", file=sys.stderr)
        return

    print(f"Processing {len(files)} images...", file=sys.stderr)
    for i, f in enumerate(files, 1):
        in_path = os.path.join(input_dir, f)
        name, ext = os.path.splitext(f)
        out_path = os.path.join(output_dir, f"{name}_enhanced{ext}")
        try:
            preprocess(in_path, out_path, **kwargs)
            print(f"  [{i}/{len(files)}] {f} → OK", file=sys.stderr)
        except Exception as e:
            print(f"  [{i}/{len(files)}] {f} → ERROR: {e}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(
        description='OpenCV image preprocessing for OCR enhancement')
    parser.add_argument('input', help='Input image file or directory')
    parser.add_argument('output', nargs='?', help='Output image file (single file mode)')
    parser.add_argument('--batch', action='store_true',
                        help='Process all images in input directory')
    parser.add_argument('--output-dir', default=None,
                        help='Output directory (batch mode, default: input_dir/_enhanced)')
    parser.add_argument('--no-deskew', action='store_true',
                        help='Skip deskew correction')
    parser.add_argument('--no-denoise', action='store_true',
                        help='Skip denoising')
    parser.add_argument('--no-clahe', action='store_true',
                        help='Skip CLAHE contrast enhancement')
    parser.add_argument('--no-sharpen', action='store_true',
                        help='Skip sharpening')
    parser.add_argument('--adaptive-threshold', action='store_true',
                        help='Apply adaptive threshold (binarize output)')

    args = parser.parse_args()

    kwargs = {
        'deskew_enabled': not args.no_deskew,
        'denoise_enabled': not args.no_denoise,
        'clahe_enabled': not args.no_clahe,
        'sharpen_enabled': not args.no_sharpen,
        'adaptive_threshold': args.adaptive_threshold,
    }

    if args.batch or os.path.isdir(args.input):
        input_dir = args.input
        output_dir = args.output_dir or os.path.join(input_dir, '_enhanced')
        batch_preprocess(input_dir, output_dir, **kwargs)
    else:
        output_path = args.output or None
        preprocess(args.input, output_path, **kwargs)
        if not output_path:
            print("Preprocessing complete (no output path, image not saved).",
                  file=sys.stderr)


if __name__ == '__main__':
    main()
