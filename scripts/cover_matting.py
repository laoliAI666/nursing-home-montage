# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["numpy>=1.26,<3", "opencv-python-headless>=4.10,<5", "pillow>=10,<13", "onnxruntime>=1.17,<2"]
# ///
"""Offline local ONNX portrait background removal for video covers.

Kept as a separate module from `outline_presenter.py` so existing prebaked opening
avatar cache fingerprints (which hash `outline_presenter.py`) stay 100% intact while
reusing its cached onnxruntime session pool (RVM / MODNet / U2Net).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)


def remove_portrait_background(src_path, dst_path, *, backend=None, allow_download=True):
    """Remove background from a static presenter portrait using local ONNX matting."""
    import cv2
    import numpy as np
    from PIL import Image, ImageOps
    import outline_presenter as op

    src = Path(src_path).resolve()
    dst = Path(dst_path)
    if not src.is_file():
        raise FileNotFoundError(f'Missing source portrait: {src}')
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name != 'nt':
        try:
            dst.parent.parent.chmod(0o755)
            dst.parent.chmod(0o755)
        except OSError:
            pass

    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        has_alpha_mode = im.mode in ('RGBA', 'LA', 'PA') or ('transparency' in im.info)
        if has_alpha_mode:
            rgba = im.convert('RGBA')
            rgba_arr = np.asarray(rgba, dtype=np.uint8)
            alpha_ch = rgba_arr[:, :, 3]
            transparent_ratio = float(np.mean(alpha_ch < 16))
            opaque_ratio = float(np.mean(alpha_ch > 240))
            if transparent_ratio >= 0.05 and opaque_ratio >= 0.03:
                tmp = dst.with_name(f'.{dst.name}.{os.getpid()}.tmp.png')
                rgba.save(tmp, format='PNG')
                tmp.replace(dst)
                if os.name != 'nt':
                    try:
                        dst.chmod(0o644)
                    except OSError:
                        pass
                return {
                    'source': str(src),
                    'output': str(dst),
                    'size': [int(rgba.width), int(rgba.height)],
                    'backend': 'passthrough-rgba',
                    'provider': 'PIL',
                    'fgRatio': round(float(np.mean(alpha_ch >= 128)), 4),
                }
        rgb_img = im.convert('RGB')
        rgb = np.asarray(rgb_img, dtype=np.uint8)

    requested = str(backend or os.environ.get('MONTAGE_MATTE_BACKEND') or 'auto').strip().lower()
    # Cover portraits may have natural indoor scenes; always prefer neural matting over studio bgdiff.
    if requested == 'bgdiff':
        requested = 'auto'
    eff_backend, model_path = op.find_matting_model(requested, allow_download=allow_download)
    if eff_backend is None or model_path is None:
        raise FileNotFoundError('No local ONNX portrait matting model available')

    if eff_backend == 'rvm':
        # Feed 3 identical frames with stateful=True so RVM recurrent states (r1..r4) converge cleanly.
        alphas, provider_label = op._infer_rvm_alpha([rgb, rgb, rgb], model_path, stateful=True)
        alpha = alphas[-1].copy()
    elif eff_backend == 'modnet':
        alphas, provider_label = op._infer_modnet_alpha([rgb], model_path, batch_size=1)
        alpha = alphas[0].copy()
    elif eff_backend == 'u2net':
        alphas, provider_label = op._infer_u2net_alpha([rgb], model_path)
        alpha = alphas[0].copy()
    else:
        raise FileNotFoundError(f'Unsupported portrait matting backend: {eff_backend}')

    # Light background noise cleanup while keeping soft hair/shoulder antialiasing intact.
    alpha[alpha < 8] = 0
    alpha[alpha > 248] = 255
    bin_mask = (alpha >= 32).astype(np.uint8)
    num, labels, stats, _ = cv2.connectedComponentsWithStats(bin_mask, connectivity=8)
    if num > 2:
        areas = stats[1:, cv2.CC_STAT_AREA]
        max_area = int(areas.max())
        min_keep = max(64, int(max_area * 0.02))
        keep = np.zeros_like(bin_mask, dtype=np.uint8)
        for lbl_idx in range(1, num):
            if int(stats[lbl_idx, cv2.CC_STAT_AREA]) >= min_keep:
                keep[labels == lbl_idx] = 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
        keep = cv2.dilate(keep, kernel, iterations=1)
        alpha = np.where(keep > 0, alpha, 0).astype(np.uint8)

    fg_ratio = float(np.mean(alpha >= 128))
    if fg_ratio < 0.02 or fg_ratio > 0.99:
        raise RuntimeError(f'Portrait matting produced abnormal foreground coverage ({fg_ratio:.4f})')

    out_rgb = rgb.copy()
    out_rgb[alpha == 0] = 0
    rgba_out = np.dstack([out_rgb, alpha])
    tmp = dst.with_name(f'.{dst.name}.{os.getpid()}.tmp.png')
    Image.fromarray(rgba_out, mode='RGBA').save(tmp, format='PNG')
    tmp.replace(dst)
    if os.name != 'nt':
        try:
            dst.chmod(0o644)
        except OSError:
            pass
    return {
        'source': str(src),
        'output': str(dst),
        'size': [int(rgb.shape[1]), int(rgb.shape[0])],
        'backend': eff_backend,
        'model': str(model_path),
        'provider': provider_label,
        'fgRatio': round(fg_ratio, 4),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--portrait-cutout', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend', default=None)
    opts = parser.parse_args()
    report = remove_portrait_background(opts.portrait_cutout, opts.output, backend=opts.backend)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
