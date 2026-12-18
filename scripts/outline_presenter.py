# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["numpy>=1.26,<3", "opencv-python-headless>=4.10,<5", "pillow>=10,<13", "onnxruntime>=1.17,<2"]
# ///
"""Build a temporally stabilized video overlay from the genuine person matte; no facial synthesis."""
from pathlib import Path
import subprocess, json, math, argparse, os, threading
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import cv2
from PIL import Image, ImageDraw

OUT_W, OUT_H, PAD = 320, 440, 10
FG_W, FG_H = OUT_W - 2 * PAD, OUT_H - 2 * PAD
_U2NET_INPUT_SIZE = 320
_U2NET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 3, 1, 1)
_U2NET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 3, 1, 1)
_MODNET_INPUT_SIZE = 512
_RVM_MODEL_FILENAME = 'rvm_mobilenetv3_fp32.onnx'
_RVM_MODEL_SHA256 = '88d4531297118f595bf2fd60f6f566aec2e559393802d1f436c380f0cbbd2828'
_RVM_MODEL_URLS = (
    'https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp32.onnx',
)
_ORT_SESSION_LOCK = threading.Lock()
_ORT_SESSION_POOL = {}


def _project_models_dir():
    proj = os.environ.get('MONTAGE_PROJECT_ROOT', '').strip()
    if proj:
        return Path(proj) / '.montage/models'
    return None


def find_rvm_model(*, auto_download=False):
    """Locate cached RobustVideoMatting MobileNetV3 ONNX model (~14.3MB)."""
    env_path = os.environ.get('MONTAGE_RVM_MODEL', '').strip()
    candidates = []
    if env_path:
        candidates.append(Path(env_path))
    proj_dir = _project_models_dir()
    if proj_dir is not None:
        candidates.append(proj_dir / _RVM_MODEL_FILENAME)
    candidates.append(Path.home() / '.cache/montage/models' / _RVM_MODEL_FILENAME)
    for p in candidates:
        if p.is_file() and p.stat().st_size > 5_000_000:
            return p
    if auto_download and os.environ.get('MONTAGE_MATTE_AUTO_DOWNLOAD', '1').strip() != '0':
        target = Path.home() / '.cache/montage/models' / _RVM_MODEL_FILENAME
        if _download_model_verified(_RVM_MODEL_URLS, target, _RVM_MODEL_SHA256):
            return target
    return None


def find_modnet_model():
    """Locate cached MODNet ONNX model (~25MB)."""
    env_path = os.environ.get('MONTAGE_MODNET_MODEL', '').strip()
    candidates = []
    if env_path:
        candidates.append(Path(env_path))
    proj_dir = _project_models_dir()
    if proj_dir is not None:
        candidates.extend([
            proj_dir / 'modnet_photographic_portrait_matting.onnx',
            proj_dir / 'modnet.onnx',
        ])
    candidates.extend([
        Path.home() / '.cache/montage/models/modnet_photographic_portrait_matting.onnx',
        Path.home() / '.cache/montage/models/modnet.onnx',
    ])
    for p in candidates:
        if p.is_file() and p.stat().st_size > 5_000_000:
            return p
    return None


def _download_model_verified(urls, target: Path, expected_sha256: str) -> bool:
    import hashlib
    import urllib.request
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f'.{target.name}.{os.getpid()}.tmp')
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'nursing-home-montage/1.0'})
            h = hashlib.sha256()
            with urllib.request.urlopen(req, timeout=45) as resp, tmp.open('wb') as out:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    h.update(chunk)
            if expected_sha256 and h.hexdigest().lower() != expected_sha256.lower():
                tmp.unlink(missing_ok=True)
                continue
            tmp.replace(target)
            return True
        except Exception:
            tmp.unlink(missing_ok=True)
    return False


def find_u2net_human_seg_model():
    """Locate cached u2net_human_seg.onnx model (reusing HyperFrames cache when present)."""
    env_path = os.environ.get('MONTAGE_U2NET_MODEL', '').strip()
    candidates = []
    if env_path:
        candidates.append(Path(env_path))
    candidates.extend([
        Path.home() / '.cache/hyperframes/background-removal/models/u2net_human_seg.onnx',
        Path.home() / '.cache/montage/models/u2net_human_seg.onnx',
    ])
    for p in candidates:
        if p.is_file() and p.stat().st_size > 10_000_000:
            return p
    return None


def find_matting_model(backend=None, *, allow_download=False):
    """Resolve active (backend_name, model_path) according to MONTAGE_MATTE_BACKEND.

    Priority in 'auto' mode: RVM MobileNetV3 (14MB, stateful) -> MODNet (batched) -> u2net_human_seg (176MB).
    """
    choice = str(backend or os.environ.get('MONTAGE_MATTE_BACKEND') or 'auto').strip().lower()
    if choice == 'u2net':
        p = find_u2net_human_seg_model()
        return ('u2net', p) if p is not None else (None, None)
    if choice == 'rvm':
        p = find_rvm_model(auto_download=allow_download)
        return ('rvm', p) if p is not None else (None, None)
    if choice == 'modnet':
        p = find_modnet_model()
        return ('modnet', p) if p is not None else (None, None)
    if choice == 'bgdiff':
        # bgdiff needs a neural fallback model in case stability gate fails.
        p = find_rvm_model(auto_download=allow_download) or find_modnet_model() or find_u2net_human_seg_model()
        return ('bgdiff', p)
    # auto
    p = find_rvm_model(auto_download=allow_download)
    if p is not None:
        return ('rvm', p)
    p = find_modnet_model()
    if p is not None:
        return ('modnet', p)
    p = find_u2net_human_seg_model()
    if p is not None:
        return ('u2net', p)
    return (None, None)


def active_matte_tag():
    """Return stable cache identifier for the active matting engine."""
    choice = str(os.environ.get('MONTAGE_MATTE_BACKEND') or 'auto').strip().lower()
    backend, _ = find_matting_model(choice, allow_download=False)
    if choice == 'bgdiff':
        return 'bgdiff-v1'
    if backend == 'rvm':
        return 'rvm_mobilenetv3_v1'
    if backend == 'modnet':
        return 'modnet_v1'
    return 'u2net_human_seg'


def _get_rvm_session(model_path):
    """Return cached single onnxruntime session for RVM MobileNetV3 (~20MB RAM, sequential stateful)."""
    import onnxruntime as ort

    key = 'rvm:' + str(Path(model_path).resolve())
    with _ORT_SESSION_LOCK:
        cached = _ORT_SESSION_POOL.get(key)
        if cached is not None:
            return cached
        avail = set(ort.get_available_providers())
        sess = None
        provider_label = 'CPU'
        if 'CUDAExecutionProvider' in avail:
            try:
                so = ort.SessionOptions()
                so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                sess = ort.InferenceSession(str(Path(model_path).resolve()), sess_options=so, providers=['CUDAExecutionProvider', 'CPUExecutionProvider'])
                provider_label = 'CUDA'
            except Exception:
                sess = None
        if sess is None:
            cpus = max(2, os.cpu_count() or 4)
            so = ort.SessionOptions()
            so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            so.intra_op_num_threads = max(2, min(6, cpus))
            so.inter_op_num_threads = 1
            sess = ort.InferenceSession(str(Path(model_path).resolve()), sess_options=so, providers=['CPUExecutionProvider'])
            provider_label = f'CPU({so.intra_op_num_threads}t)'
        entry = (sess, provider_label)
        _ORT_SESSION_POOL[key] = entry
        return entry


def _infer_rvm_alpha(rgb_frames, model_path, *, stateful=True):
    """Run RobustVideoMatting MobileNetV3 ONNX inference on (H, W, 3) uint8 RGB frames.

    Maintains recurrent hidden states (r1..r4) across contiguous 30fps frames when stateful=True,
    eliminating inter-frame flicker at ~10-20ms/frame on pure CPU with ~20MB RAM footprint.
    """
    sess, provider_label = _get_rvm_session(model_path)
    n_frames = len(rgb_frames)
    if n_frames == 0:
        return np.empty((0, 1, 1), dtype=np.uint8), provider_label
    th, tw = rgb_frames[0].shape[:2]
    max_side = max(th, tw)
    # RVM recommends downsample_ratio so internal feature map is <= 512px.
    ds = np.array([min(1.0, 512.0 / float(max_side)) if max_side > 512 else 1.0], dtype=np.float32)
    zero_state = lambda: [np.zeros([1, 1, 1, 1], dtype=np.float32) for _ in range(4)]
    rec = zero_state()
    out_names = ['pha', 'r1o', 'r2o', 'r3o', 'r4o']
    alphas = np.empty((n_frames, th, tw), dtype=np.uint8)
    for i in range(n_frames):
        if not stateful:
            rec = zero_state()
        rgb = rgb_frames[i]
        # RVM expects float32 NCHW in [0, 1].
        src = np.ascontiguousarray(np.transpose(rgb, (2, 0, 1))[None, ...], dtype=np.float32) * (1.0 / 255.0)
        pha, r1o, r2o, r3o, r4o = sess.run(
            out_names,
            {
                'src': src,
                'r1i': rec[0],
                'r2i': rec[1],
                'r3i': rec[2],
                'r4i': rec[3],
                'downsample_ratio': ds,
            },
        )
        if stateful:
            rec = [r1o, r2o, r3o, r4o]
        matte = np.squeeze(pha)
        alphas[i] = np.clip(np.rint(matte * 255.0), 0, 255).astype(np.uint8)
    return alphas, f'RVM-{provider_label}'


def _get_modnet_session(model_path):
    """Return cached onnxruntime session for MODNet supporting true batched tensor inference."""
    import onnxruntime as ort

    key = 'modnet:' + str(Path(model_path).resolve())
    with _ORT_SESSION_LOCK:
        cached = _ORT_SESSION_POOL.get(key)
        if cached is not None:
            return cached
        avail = set(ort.get_available_providers())
        providers = ['CUDAExecutionProvider', 'CPUExecutionProvider'] if 'CUDAExecutionProvider' in avail else ['CPUExecutionProvider']
        cpus = max(2, os.cpu_count() or 4)
        so = ort.SessionOptions()
        so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        so.intra_op_num_threads = max(2, min(8, cpus))
        so.inter_op_num_threads = 1
        sess = ort.InferenceSession(str(Path(model_path).resolve()), sess_options=so, providers=providers)
        label = 'CUDA' if 'CUDAExecutionProvider' in providers else f'CPU({so.intra_op_num_threads}t)'
        entry = (sess, label)
        _ORT_SESSION_POOL[key] = entry
        return entry


def _infer_modnet_alpha(rgb_frames, model_path, *, batch_size=8):
    """Run batched MODNet ONNX inference on (H, W, 3) uint8 RGB frames."""
    sess, provider_label = _get_modnet_session(model_path)
    n_frames = len(rgb_frames)
    if n_frames == 0:
        return np.empty((0, 1, 1), dtype=np.uint8), provider_label
    th, tw = rgb_frames[0].shape[:2]
    inp_name = sess.get_inputs()[0].name
    out_name = sess.get_outputs()[0].name
    bs = max(1, min(16, int(os.environ.get('MONTAGE_MODNET_BATCH', str(batch_size)) or batch_size)))
    alphas = np.empty((n_frames, th, tw), dtype=np.uint8)
    for start in range(0, n_frames, bs):
        end = min(n_frames, start + bs)
        batch_arr = np.empty((end - start, 3, _MODNET_INPUT_SIZE, _MODNET_INPUT_SIZE), dtype=np.float32)
        for bi, fi in enumerate(range(start, end)):
            resized = cv2.resize(rgb_frames[fi], (_MODNET_INPUT_SIZE, _MODNET_INPUT_SIZE), interpolation=cv2.INTER_LINEAR)
            batch_arr[bi] = (np.transpose(resized, (2, 0, 1)).astype(np.float32) - 127.5) / 127.5
        out = sess.run([out_name], {inp_name: batch_arr})[0]
        for bi, fi in enumerate(range(start, end)):
            matte = np.squeeze(out[bi]).astype(np.float32)
            mask = np.clip(np.rint(matte * 255.0), 0, 255).astype(np.uint8)
            alphas[fi] = cv2.resize(mask, (tw, th), interpolation=cv2.INTER_LINEAR)
    return alphas, f'MODNet-{provider_label}-b{bs}'


def detect_solid_studio_background(rgb_frames):
    """Detect whether presenter frames have a clean uniform solid studio background.

    Returns (is_solid, bg_lab_median) when border strips are highly uniform and distinct from center subject.
    """
    if not rgb_frames:
        return False, None
    step = max(1, len(rgb_frames) // 9)
    samples = rgb_frames[::step][:9]
    border_labs = []
    center_labs = []
    for rgb in samples:
        h, w = rgb.shape[:2]
        lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
        bw = max(6, int(w * 0.06))
        bh = max(6, int(h * 0.06))
        top = lab[:bh, :, :].reshape(-1, 3)
        left = lab[:int(h * 0.65), :bw, :].reshape(-1, 3)
        right = lab[:int(h * 0.65), w - bw:, :].reshape(-1, 3)
        border = np.concatenate([top, left, right], axis=0)
        border_labs.append(border)
        center = lab[int(h * 0.25):int(h * 0.75), int(w * 0.30):int(w * 0.70), :].reshape(-1, 3)
        center_labs.append(center)
    all_border = np.concatenate(border_labs, axis=0)
    per_frame_meds = np.stack([np.median(b, axis=0) for b in border_labs], axis=0)
    bg_med = np.median(all_border, axis=0)
    std_l = float(np.std(all_border[:, 0]))
    std_ab = float(np.maximum(np.std(all_border[:, 1]), np.std(all_border[:, 2])))
    temporal_drift = float(np.max(np.linalg.norm(per_frame_meds - bg_med, axis=1)))
    all_center = np.concatenate(center_labs, axis=0)
    center_dist = float(np.median(np.linalg.norm(all_center - bg_med, axis=1)))
    is_solid = (std_l < 6.0 and std_ab < 5.0 and temporal_drift < 3.5 and center_dist > 16.0)
    return is_solid, bg_med


def _infer_bgdiff_alpha(rgb_frames, bg_lab_med):
    """Ultra-fast (<2s) CIELAB background difference matting for clean solid-color studio backdrops."""
    n_frames = len(rgb_frames)
    if n_frames == 0:
        return np.empty((0, 1, 1), dtype=np.uint8), 'BGDIFF-CPU'
    th, tw = rgb_frames[0].shape[:2]
    alphas = np.empty((n_frames, th, tw), dtype=np.uint8)
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    bg_vec = bg_lab_med.reshape(1, 1, 3).astype(np.float32)
    for i, rgb in enumerate(rgb_frames):
        lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
        diff = lab - bg_vec
        # Slightly emphasize chromatic distance (a,b) while keeping luminance sensitive.
        dist = np.sqrt(0.75 * diff[:, :, 0] ** 2 + 1.35 * (diff[:, :, 1] ** 2 + diff[:, :, 2] ** 2))
        soft = np.clip((dist - 10.5) / 11.5, 0.0, 1.0)
        mask_u8 = np.rint(soft * 255.0).astype(np.uint8)
        bin_m = (mask_u8 > 96).astype(np.uint8) * 255
        bin_m = cv2.morphologyEx(bin_m, cv2.MORPH_OPEN, k_open)
        bin_m = cv2.morphologyEx(bin_m, cv2.MORPH_CLOSE, k_close)
        # Keep only the primary foreground component (center-weighted).
        num, labels, stats, _ = cv2.connectedComponentsWithStats(bin_m, connectivity=8)
        if num > 1:
            best_lbl = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            main_fg = (labels == best_lbl).astype(np.uint8) * 255
            contours, _ = cv2.findContours(main_fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            filled = np.zeros_like(main_fg)
            if contours:
                cv2.drawContours(filled, contours, -1, 255, thickness=cv2.FILLED)
            eroded = cv2.erode(filled, k_open, iterations=1)
            dilated = cv2.dilate(filled, k_open, iterations=2)
            band = (dilated > 0) & (eroded == 0)
            out_a = filled.copy()
            out_a[band] = mask_u8[band]
            out_a = cv2.GaussianBlur(out_a, (3, 3), 0.7)
            alphas[i] = out_a
        else:
            alphas[i] = mask_u8
    return alphas, 'BGDIFF-CPU'


def warmup_matting_backend():
    """Preload the active matting ONNX session into _ORT_SESSION_POOL (for resident worker warmup)."""
    backend, model_path = find_matting_model(allow_download=False)
    if model_path is None:
        return {'warmed': False, 'backend': backend, 'reason': 'model_not_found'}
    if backend == 'rvm':
        _, prov = _get_rvm_session(model_path)
        return {'warmed': True, 'backend': 'rvm', 'provider': prov, 'model': str(model_path)}
    if backend == 'modnet':
        _, prov = _get_modnet_session(model_path)
        return {'warmed': True, 'backend': 'modnet', 'provider': prov, 'model': str(model_path)}
    if backend == 'u2net':
        _, prov = _get_u2net_sessions(model_path)
        return {'warmed': True, 'backend': 'u2net', 'provider': prov, 'model': str(model_path)}
    return {'warmed': False, 'backend': backend}


def _get_u2net_sessions(model_path):
    """Return cached list of onnxruntime InferenceSessions + provider label (warm across videos)."""
    import onnxruntime as ort

    key = str(Path(model_path).resolve())
    with _ORT_SESSION_LOCK:
        cached = _ORT_SESSION_POOL.get(key)
        if cached is not None:
            return cached
        avail = set(ort.get_available_providers())
        sessions = []
        provider_label = 'CPU'
        if 'CUDAExecutionProvider' in avail:
            try:
                so = ort.SessionOptions()
                so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                sessions = [ort.InferenceSession(key, sess_options=so, providers=['CUDAExecutionProvider', 'CPUExecutionProvider'])]
                provider_label = 'CUDA'
            except Exception:
                sessions = []
        if not sessions and 'CoreMLExecutionProvider' in avail and os.environ.get('MONTAGE_DISABLE_COREML_MATTING') != '1':
            try:
                cache_dir = Path.home() / '.cache/montage/coreml-u2net'
                cache_dir.mkdir(parents=True, exist_ok=True)
                prov = [('CoreMLExecutionProvider', {'ModelCacheDirectory': str(cache_dir), 'MLComputeUnits': 'ALL'}), 'CPUExecutionProvider']
                n_sess = 2
                for _ in range(n_sess):
                    so = ort.SessionOptions()
                    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                    sessions.append(ort.InferenceSession(key, sess_options=so, providers=prov))
                provider_label = 'CoreML'
            except Exception:
                sessions = []
        if not sessions:
            cpus = max(2, os.cpu_count() or 4)
            n_sess = 4 if cpus >= 8 else (2 if cpus >= 4 else 1)
            intra = max(1, cpus // n_sess)
            for _ in range(n_sess):
                so = ort.SessionOptions()
                so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                so.intra_op_num_threads = intra
                so.inter_op_num_threads = 1
                sessions.append(ort.InferenceSession(key, sess_options=so, providers=['CPUExecutionProvider']))
            provider_label = f'CPUx{n_sess}'
        entry = (sessions, provider_label)
        _ORT_SESSION_POOL[key] = entry
        return entry


def _infer_u2net_alpha(rgb_frames, model_path):
    """Run u2net_human_seg ONNX inference on a list/array of (H, W, 3) uint8 RGB frames.

    Exact preprocessing/postprocessing parity with HyperFrames' remove-background:
    Lanczos resize -> 320x320, normalize by per-frame max pixel, ImageNet mean/std, min-max alpha resize.
    """
    sessions, provider_label = _get_u2net_sessions(model_path)
    n_frames = len(rgb_frames)
    if n_frames == 0:
        return np.empty((0, 1, 1), dtype=np.uint8), provider_label
    th, tw = rgb_frames[0].shape[:2]
    inp_names = [s.get_inputs()[0].name for s in sessions]
    out_names = [s.get_outputs()[0].name for s in sessions]
    n_sess = len(sessions)

    def _run_one(idx):
        rgb = rgb_frames[idx]
        resized = cv2.resize(rgb, (_U2NET_INPUT_SIZE, _U2NET_INPUT_SIZE), interpolation=cv2.INTER_LANCZOS4)
        max_px = float(resized.max())
        if max_px <= 0.0:
            max_px = 1.0
        arr = resized.astype(np.float32) / max_px
        arr = np.transpose(arr, (2, 0, 1))[None, ...]
        arr = (arr - _U2NET_MEAN) / _U2NET_STD
        slot = idx % n_sess
        out = sessions[slot].run([out_names[slot]], {inp_names[slot]: arr})[0]
        raw = np.squeeze(out).astype(np.float32)
        if raw.ndim == 3:
            raw = raw[0]
        lo = float(raw.min())
        hi = float(raw.max())
        rng = (hi - lo) if (hi - lo) > 1e-8 else 1.0
        mask_320 = np.clip(np.rint(((raw - lo) / rng) * 255.0), 0, 255).astype(np.uint8)
        if th == _U2NET_INPUT_SIZE and tw == _U2NET_INPUT_SIZE:
            return mask_320
        return cv2.resize(mask_320, (tw, th), interpolation=cv2.INTER_LANCZOS4)

    if n_sess > 1 and n_frames > 1:
        with ThreadPoolExecutor(max_workers=n_sess) as pool:
            alphas = list(pool.map(_run_one, range(n_frames)))
    else:
        alphas = [_run_one(i) for i in range(n_frames)]
    return np.stack(alphas, axis=0), provider_label


def _run(args):
    return subprocess.run(list(map(str, args)), check=True, capture_output=True, text=True)


def default_crop_rect(iw, ih, fw=FG_W, fh=FG_H):
    """Original bust-shot crop keeping head and upper torso."""
    cx, cy, cw = round(iw * 0.04), round(ih * 0.02), round(iw * 0.92)
    if round(cw * fh / fw) + cy > ih:
        cw = math.floor((ih - cy) * fw / fh)
        cx = round((iw - cw) / 2)
    ch = round(cw * fh / fw)
    cw = max(1, min(iw, cw))
    ch = max(1, min(ih, ch))
    cx = max(0, min(iw - cw, cx))
    cy = max(0, min(ih - ch, cy))
    return cx, cy, cw, ch


def detect_primary_face(rgb_samples, alpha_samples):
    """Detect the presenter's primary face across sampled frames using OpenCV Haar cascades.

    Returns median (fx, fy, fw, fh) validated against the foreground silhouette, or None.
    """
    if not rgb_samples or not hasattr(cv2, 'CascadeClassifier') or not hasattr(cv2, 'data'):
        return None
    cascades = []
    for name in ('haarcascade_frontalface_default.xml', 'haarcascade_frontalface_alt2.xml'):
        path = str(Path(cv2.data.haarcascades) / name)
        clf = cv2.CascadeClassifier(path)
        if not clf.empty():
            cascades.append(clf)
    if not cascades:
        return None

    hits = []
    for idx, rgb in enumerate(rgb_samples):
        ih, iw = rgb.shape[:2]
        alpha = alpha_samples[idx] if idx < len(alpha_samples) else None
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        min_side = max(24, int(round(min(iw, ih) * 0.08)))
        found = None
        for clf in cascades:
            rects = clf.detectMultiScale(
                gray,
                scaleFactor=1.08,
                minNeighbors=4,
                minSize=(min_side, min_side),
            )
            if len(rects) == 0:
                continue
            valid = []
            for fx, fy, fw_f, fh_f in rects:
                center_y = fy + fh_f * 0.5
                if center_y > ih * 0.65:
                    continue
                if alpha is not None:
                    patch = alpha[max(0, fy):min(ih, fy + fh_f), max(0, fx):min(iw, fx + fw_f)]
                    if patch.size == 0 or float((patch > 80).mean()) < 0.45:
                        continue
                valid.append((int(fx), int(fy), int(fw_f), int(fh_f)))
            if valid:
                found = max(valid, key=lambda r: r[2] * r[3])
                break
        if found is not None:
            hits.append(found)

    if not hits:
        return None
    arr = np.asarray(hits, dtype=np.float64)
    med = np.median(arr, axis=0)
    return tuple(int(round(v)) for v in med)


def compute_smart_crop(iw, ih, rgb_samples, alpha_samples, fw=FG_W, fh=FG_H):
    """Automatically tighten framing on 3/4-body or full-body shots into clean upper-body composition.

    Normal bust/chest-up portraits (face height >= 21.5% of default crop height) keep the exact
    default crop so existing baselines and bust presenters remain unchanged.
    """
    dcx, dcy, dcw, dch = default_crop_rect(iw, ih, fw, fh)
    face = detect_primary_face(rgb_samples, alpha_samples)
    if face is None:
        return dcx, dcy, dcw, dch, 'default', None

    fx, fy, fw_f, fh_f = face
    face_ratio = fh_f / max(1.0, float(dch))
    face_info = {
        'x': fx,
        'y': fy,
        'w': fw_f,
        'h': fh_f,
        'heightRatioInDefaultCrop': round(face_ratio, 4),
    }

    # Bust / chest-up portraits already have ideal framing; preserve exact default crop.
    if face_ratio >= 0.215:
        return dcx, dcy, dcw, dch, 'default', face_info

    # 3/4-body or full-body portrait: frame head, shoulders, and torso down to waist.
    target_ch = int(round(fh_f * 4.5))
    target_ch = max(int(round(dch * 0.52)), min(dch, target_ch))
    target_cy = max(0, int(round(fy - 0.65 * fh_f)))

    alpha_med = None
    if alpha_samples:
        alpha_med = np.median(np.stack(alpha_samples, axis=0), axis=0)
        # Ensure tall hair / crown is never clipped above target_cy.
        hx0 = max(0, fx - fw_f)
        hx1 = min(iw, fx + 2 * fw_f)
        hy1 = min(ih, fy + fh_f // 2)
        if hx1 > hx0 and hy1 > 0:
            head_rows = np.where((alpha_med[:hy1, hx0:hx1] > 100).sum(axis=1) >= max(4, int(fw_f * 0.15)))[0]
            if len(head_rows) > 0:
                head_top_y = int(head_rows[0])
                target_cy = min(target_cy, max(0, head_top_y - int(round(target_ch * 0.04))))

    target_cw = int(round(target_ch * fw / fh))
    center_x = fx + fw_f * 0.5

    # Shoulder/sleeve safety check using median upper-body silhouette so arms/shoulders are never clipped.
    if alpha_med is not None:
        band_y1 = min(ih, target_cy + int(round(target_ch * 0.85)))
        band = alpha_med[target_cy:band_y1, :]
        if band.shape[0] > 0:
            col_counts = (band > 100).sum(axis=0)
            fg_cols = np.where(col_counts >= max(4, int(band.shape[0] * 0.05)))[0]
            if len(fg_cols) > 0:
                fg_x0, fg_x1 = int(fg_cols[0]), int(fg_cols[-1])
                fg_span = fg_x1 - fg_x0 + 1
                min_safe_cw = min(dcw, int(round(fg_span * 1.12)))
                if target_cw < min_safe_cw:
                    target_cw = min_safe_cw
                    target_ch = min(ih, int(round(target_cw * fh / fw)))
                center_x = 0.65 * ((fg_x0 + fg_x1) * 0.5) + 0.35 * (fx + fw_f * 0.5)

    if target_cy + target_ch > ih:
        target_cy = max(0, ih - target_ch)
    if target_ch > ih:
        target_ch = ih
        target_cw = min(iw, int(round(target_ch * fw / fh)))
        target_cy = 0
    target_cw = max(1, min(iw, target_cw))
    target_ch = max(1, min(ih, target_ch))
    target_cx = max(0, min(iw - target_cw, int(round(center_x - target_cw * 0.5))))
    return target_cx, target_cy, target_cw, target_ch, 'smart_upper_body', face_info


def _temporal_median(stack, radius=2):
    """Edge-padded temporal median along axis 0 for a (T, H, W) float32 array."""
    T = stack.shape[0]
    if T < 3 or radius <= 0:
        return stack.copy()
    r = min(radius, T - 1)
    padded = np.pad(stack, ((r, r), (0, 0), (0, 0)), mode='edge')
    win = 2 * r + 1
    out = np.empty_like(stack)
    # Process in vertical strips to keep peak memory tiny while remaining fast in NumPy.
    H = stack.shape[1]
    strip = 84
    for y0 in range(0, H, strip):
        y1 = min(H, y0 + strip)
        slices = np.stack([padded[k:k + T, y0:y1, :] for k in range(win)], axis=0)
        out[:, y0:y1, :] = np.median(slices, axis=0)
    return out


def stabilize_alpha_sequence(raw_alphas, face_in_crop=None):
    """Temporally stabilize presenter alphas and repair low-contrast torso/lower-body dropouts.

    Returns (stabilized_uint8, stats_dict).
    """
    T, fh, fw = raw_alphas.shape
    # Step 1: Gentle fringe suppression identical to original contract.
    suppressed = np.clip((raw_alphas.astype(np.float32) - 14.0) * (255.0 / 241.0), 0.0, 255.0)
    if T == 0:
        return raw_alphas.copy(), {'repairedFrames': 0, 'repairedPixelsTotal': 0}

    # Step 2: 5-frame temporal median kills 1-2 frame matte flicker without blurring lips/head.
    med = _temporal_median(suppressed, radius=2 if T >= 5 else 1)

    # Step 3: Global high-confidence envelope for sustained multi-second dropouts (e.g. white pants on light wall).
    global_p85 = np.percentile(med, 85, axis=0).astype(np.float32) if T >= 3 else med[0].copy()

    if face_in_crop is not None:
        fx, fy, fw_f, fh_f = face_in_crop
        torso_top_y = max(int(fh * 0.25), min(int(fh * 0.55), int(round(fy + fh_f * 1.15))))
    else:
        torso_top_y = int(fh * 0.36)
    spine_y0 = max(torso_top_y, int(fh * 0.45))

    # Estimate horizontal center spine from upper body/head foreground.
    upper_fg = global_p85[:max(torso_top_y, int(fh * 0.50)), :] > 120
    fg_xs = np.where(upper_fg)[1]
    torso_cx = int(round(float(np.median(fg_xs)))) if len(fg_xs) > 0 else (fw // 2)
    max_spine_gap = int(round(fw * 0.72))

    repaired = med.copy()
    repaired_frames = 0
    repaired_pixels_total = 0
    feather_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))

    for t in range(T):
        frame = repaired[t]
        before = frame.copy()
        fill_mask = np.zeros((fh, fw), dtype=np.uint8)

        # 3a. Horizontal-span-bracketed global envelope restore below neck/shoulders.
        if torso_top_y < fh:
            solid = frame[torso_top_y:] > 90
            has_left = np.maximum.accumulate(solid, axis=1)
            has_right = np.maximum.accumulate(solid[:, ::-1], axis=1)[:, ::-1]
            inside_span = has_left & has_right
            env_zone = global_p85[torso_top_y:]
            restore_cond = inside_span & (env_zone >= 155.0) & (frame[torso_top_y:] + 20.0 < env_zone)
            if np.any(restore_cond):
                sub = frame[torso_top_y:]
                sub[restore_cond] = np.maximum(sub[restore_cond], env_zone[restore_cond])
                fill_mask[torso_top_y:][restore_cond] = 255

        # 3b. Center-spine cavity guard: a human torso never has a see-through hole straight across torso_cx
        # bounded on both left and right by solid body/jacket and connected downward from upper chest.
        if spine_y0 < fh:
            spine_col_above = frame[:spine_y0, max(0, torso_cx - 6):min(fw, torso_cx + 7)]
            has_torso_above = spine_col_above.size > 0 and float((spine_col_above > 120).mean()) >= 0.25
            if has_torso_above:
                for y in range(spine_y0, fh):
                    if frame[y, torso_cx] >= 140.0:
                        continue
                    row_solid = frame[y] > 110.0
                    left_idx = np.where(row_solid[:torso_cx])[0]
                    right_idx = np.where(row_solid[torso_cx + 1:])[0]
                    if len(left_idx) == 0 or len(right_idx) == 0:
                        continue
                    inner_l = int(left_idx[-1])
                    inner_r = int(torso_cx + 1 + right_idx[0])
                    if inner_r - inner_l <= max_spine_gap:
                        frame[y, inner_l:inner_r + 1] = 255.0
                        fill_mask[y, inner_l:inner_r + 1] = 255

        filled_px = int((fill_mask > 0).sum())
        if filled_px > 0:
            # Softly feather transitions only along repaired boundary pixels so zero harsh seams appear.
            soft = cv2.GaussianBlur(frame, (5, 5), 0)
            border = cv2.dilate(fill_mask, feather_kernel) > 0
            frame[border] = np.maximum(frame[border], soft[border])
            diff_px = int(((frame - before) > 25.0).sum())
            if diff_px >= 25:
                repaired_frames += 1
                repaired_pixels_total += diff_px

    # Step 4: Gentle 3-frame temporal blend ONLY where adjacent alpha still varies noticeably.
    if T >= 3:
        padded = np.pad(repaired, ((1, 1), (0, 0), (0, 0)), mode='edge')
        blended = 0.2 * padded[:-2] + 0.6 * padded[1:-1] + 0.2 * padded[2:]
        delta = np.maximum(np.abs(padded[1:-1] - padded[:-2]), np.abs(padded[2:] - padded[1:-1]))
        final_f = np.where(delta > 12.0, blended, repaired)
    else:
        final_f = repaired

    final_u8 = np.clip(np.rint(final_f), 0, 255).astype(np.uint8)
    return final_u8, {
        'repairedFrames': repaired_frames,
        'repairedPixelsTotal': repaired_pixels_total,
        'torsoTopY': torso_top_y,
        'torsoCenterX': torso_cx,
    }


def build_stable_outline_masks(stable_alphas):
    """Build temporally smooth, hole-free binary silhouette masks for the offset white dashed outline."""
    T, fh, fw = stable_alphas.shape
    close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    bottom_y0 = int(round(fh * 0.78))
    per_frame = np.zeros((T, fh, fw), dtype=np.float32)

    for t in range(T):
        mask = (stable_alphas[t] > 80).astype(np.uint8) * 255
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        if count > 1:
            biggest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            mask = np.where(labels == biggest, 255, 0).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, close_kernel)

        # Fill interior holes so external outline never dips inside the torso.
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if contours:
            filled = np.zeros_like(mask)
            biggest_c = max(contours, key=cv2.contourArea)
            cv2.drawContours(filled, [biggest_c], -1, 255, cv2.FILLED)
            mask = filled

        # Suppress inverted-U notches in the bottom fade zone so dashes never dive upward.
        if bottom_y0 < fh:
            sub = mask[bottom_y0:] > 0
            hl = np.maximum.accumulate(sub, axis=1)
            hr = np.maximum.accumulate(sub[:, ::-1], axis=1)[:, ::-1]
            mask[bottom_y0:] = np.where(hl & hr, 255, mask[bottom_y0:]).astype(np.uint8)

        per_frame[t] = (mask > 0).astype(np.float32)

    # 9-frame temporal silhouette average eliminates frame-to-frame outline twitching.
    if T >= 5:
        r = min(4, T - 1)
        padded = np.pad(per_frame, ((r, r), (0, 0), (0, 0)), mode='edge')
        win = 2 * r + 1
        csum = np.cumsum(padded, axis=0)
        avg = np.empty_like(per_frame)
        avg[0] = csum[win - 1] / win
        if T > 1:
            avg[1:] = (csum[win:win + T - 1] - csum[:T - 1]) / win
        smooth_bin = (avg >= 0.45).astype(np.uint8) * 255
    else:
        smooth_bin = (per_frame >= 0.5).astype(np.uint8) * 255

    # Keep largest component cleanly after temporal thresholding.
    out_masks = np.empty((T, fh, fw), dtype=np.uint8)
    for t in range(T):
        m = smooth_bin[t]
        count, labels, stats, _ = cv2.connectedComponentsWithStats(m, 8)
        if count > 1:
            biggest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            m = np.where(labels == biggest, 255, 0).astype(np.uint8)
        out_masks[t] = m
    return out_masks


def evaluate_cutout_stability(raw_alphas, final_alphas, repair_stats=None):
    """Measure pre/post stabilization alpha jitter and enforce flicker quality gate."""
    T, fh, _ = final_alphas.shape
    lower_y0 = fh // 2

    def _metrics(seq):
        full_cov = (seq > 128).mean(axis=(1, 2))
        low_cov = (seq[:, lower_y0:, :] > 128).mean(axis=(1, 2))
        max_full_jump = float(np.abs(np.diff(full_cov)).max()) if T >= 2 else 0.0
        max_low_jump = float(np.abs(np.diff(low_cov)).max()) if T >= 2 else 0.0
        return {
            'full_min': float(full_cov.min()),
            'full_max': float(full_cov.max()),
            'full_std': float(full_cov.std()),
            'low_min': float(low_cov.min()),
            'low_max': float(low_cov.max()),
            'low_span': float(low_cov.max() - low_cov.min()),
            'max_full_jump': max_full_jump,
            'max_low_jump': max_low_jump,
        }

    raw_m = _metrics(raw_alphas)
    fin_m = _metrics(final_alphas)
    warnings = []
    failure_reasons = []

    check_active = T >= 15 and fin_m['low_max'] >= 0.05
    if check_active:
        if fin_m['max_low_jump'] > 0.12:
            failure_reasons.append(f"下半身帧间透明度突变过大（{fin_m['max_low_jump']:.3f} > 0.12）")
        elif fin_m['max_low_jump'] > 0.05:
            warnings.append(f"下半身存在轻微帧间透明度波动（{fin_m['max_low_jump']:.3f}）")

        if fin_m['max_full_jump'] > 0.10:
            failure_reasons.append(f"全画幅帧间透明度突变过大（{fin_m['max_full_jump']:.3f} > 0.10）")

        if fin_m['low_span'] > 0.35:
            failure_reasons.append(f"下半身全片覆盖波动范围过大（{fin_m['low_span']:.3f} > 0.35）")
        elif fin_m['low_span'] > 0.18:
            warnings.append(f"下半身覆盖范围波动偏大（{fin_m['low_span']:.3f}）")

    rep = repair_stats or {}
    return {
        'passed': len(failure_reasons) == 0,
        'warnings': warnings,
        'failureReason': '；'.join(failure_reasons) if failure_reasons else None,
        'repairedFrames': int(rep.get('repairedFrames', 0)),
        'repairedPixelsTotal': int(rep.get('repairedPixelsTotal', 0)),
        'rawMaxLowerFrameJump': round(raw_m['max_low_jump'], 4),
        'rawLowerCoverageRange': [round(raw_m['low_min'], 4), round(raw_m['low_max'], 4)],
        'finalMaxLowerFrameJump': round(fin_m['max_low_jump'], 4),
        'finalMaxGlobalFrameJump': round(fin_m['max_full_jump'], 4),
        'finalLowerCoverageRange': [round(fin_m['low_min'], 4), round(fin_m['low_max'], 4)],
        'finalLowerCoverageSpan': round(fin_m['low_span'], 4),
        'finalCoverageStd': round(fin_m['full_std'], 4),
    }


def _sample_frames_for_crop(matte_path, rgb_path, iw, ih, duration):
    """Sample up to 9 evenly-spaced frames from matte + RGB source for smart crop detection."""
    n_target = 9
    fps = max(0.5, min(3.0, n_target / max(1.0, duration)))
    matte_raw = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(matte_path), '-vf', f'fps={fps:.4f}', '-frames:v', str(n_target),
         '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'],
        check=True, capture_output=True,
    ).stdout
    frame_bytes = iw * ih * 4
    n = len(matte_raw) // frame_bytes
    if n == 0:
        return [], []
    matte_arr = np.frombuffer(matte_raw[:n * frame_bytes], np.uint8).reshape(n, ih, iw, 4)
    alpha_samples = [matte_arr[i, :, :, 3].copy() for i in range(n)]

    if rgb_path is not None and Path(rgb_path).is_file():
        rgb_raw = subprocess.run(
            ['ffmpeg', '-v', 'error', '-i', str(rgb_path), '-vf', f'fps={fps:.4f}', '-frames:v', str(n),
             '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
            check=True, capture_output=True,
        ).stdout
        rgb_bytes = iw * ih * 3
        n_rgb = len(rgb_raw) // rgb_bytes
        if n_rgb == n:
            rgb_arr = np.frombuffer(rgb_raw[:n * rgb_bytes], np.uint8).reshape(n, ih, iw, 3)
            return [rgb_arr[i].copy() for i in range(n)], alpha_samples
    return [matte_arr[i, :, :, :3].copy() for i in range(n)], alpha_samples


def process_presenter(project_dir, asset_dir='assets/avatar-opening', min_seconds=6.0, strict_stability=True):
    root = Path(project_dir).resolve()
    out = root / asset_dir
    src = out / 'avatar-matte.mov'
    cfr = out / 'presenter-cfr.mkv'
    rgb_src = cfr if cfr.is_file() else None

    probe_json = json.loads(_run([
        'ffprobe', '-v', 'error',
        '-show_entries', 'stream=width,height,r_frame_rate,duration:format=duration',
        '-of', 'json', src,
    ]).stdout)
    stream = probe_json['streams'][0]
    iw, ih = int(stream['width']), int(stream['height'])
    duration = float(stream.get('duration') or probe_json.get('format', {}).get('duration') or max(min_seconds, 6.0))

    # Pass 0: Sample frames for smart upper-body crop detection.
    rgb_samples, alpha_samples = _sample_frames_for_crop(src, rgb_src, iw, ih, duration)
    cx, cy, cw, ch, crop_mode, detected_face = compute_smart_crop(iw, ih, rgb_samples, alpha_samples, FG_W, FG_H)
    assert cy + ch <= ih and cx + cw <= iw

    face_in_crop = None
    if detected_face is not None:
        sx, sy = FG_W / float(cw), FG_H / float(ch)
        face_in_crop = (
            int(round((detected_face['x'] - cx) * sx)),
            int(round((detected_face['y'] - cy) * sy)),
            max(1, int(round(detected_face['w'] * sx))),
            max(1, int(round(detected_face['h'] * sy))),
        )

    vf = f'fps=30,crop={cw}:{ch}:{cx}:{cy},scale={FG_W}:{FG_H}:flags=lanczos'

    # Pass 1: Collect raw cropped alpha sequence (low RAM: ~126 KB/frame).
    p1 = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(src), '-vf', vf, '-f', 'rawvideo', '-pix_fmt', 'rgba', '-'],
        check=True, capture_output=True,
    )
    frame_bytes = FG_W * FG_H * 4
    n_frames = len(p1.stdout) // frame_bytes
    assert n_frames >= math.floor(min_seconds * 30), n_frames
    matte_stack = np.frombuffer(p1.stdout[:n_frames * frame_bytes], np.uint8).reshape(n_frames, FG_H, FG_W, 4)
    raw_alphas = matte_stack[:, :, :, 3].copy()

    # Stabilize alpha sequence & repair low-contrast torso/lower-body dropouts.
    stable_alphas, repair_stats = stabilize_alpha_sequence(raw_alphas, face_in_crop=face_in_crop)
    outline_masks = build_stable_outline_masks(stable_alphas)
    stability = evaluate_cutout_stability(raw_alphas, stable_alphas, repair_stats=repair_stats)

    # Pass 2: Stream clean RGB (preferring un-premultiplied presenter-cfr.mkv when present) and encode WebM.
    use_cfr_rgb = False
    rgb_decoder = None
    if rgb_src is not None:
        cfr_meta = json.loads(_run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                                    '-show_entries', 'stream=width,height', '-of', 'json', rgb_src]).stdout)['streams'][0]
        if int(cfr_meta['width']) == iw and int(cfr_meta['height']) == ih:
            use_cfr_rgb = True
            rgb_decoder = subprocess.Popen(
                ['ffmpeg', '-v', 'error', '-i', str(rgb_src), '-vf', vf, '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )

    vp9_threads = max(1, min(8, os.cpu_count() or 4))
    encoder = subprocess.Popen(
        ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgba',
         '-s', f'{OUT_W}x{OUT_H}', '-r', '30', '-i', '-', '-an',
         '-c:v', 'libvpx-vp9', '-pix_fmt', 'yuva420p', '-lossless', '1',
         '-deadline', 'realtime', '-cpu-used', '8', '-row-mt', '1', '-threads', str(vp9_threads),
         '-auto-alt-ref', '0', '-metadata:s:v:0', 'alpha_mode=1',
         str(out / 'avatar-outlined.webm')],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    dilate_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
    fade = np.clip((OUT_H - 10 - np.arange(OUT_H)) / 80.0, 0.0, 1.0)
    fade = fade * fade * (3.0 - 2.0 * fade)
    alpha_stats = []
    rgb_bytes = FG_W * FG_H * 3

    try:
        for t in range(n_frames):
            rgba = np.empty((FG_H, FG_W, 4), dtype=np.uint8)
            if use_cfr_rgb and rgb_decoder is not None:
                buf = rgb_decoder.stdout.read(rgb_bytes)
                if len(buf) == rgb_bytes:
                    rgba[:, :, :3] = np.frombuffer(buf, np.uint8).reshape(FG_H, FG_W, 3)
                else:
                    rgba[:, :, :3] = matte_stack[t, :, :, :3]
            else:
                rgba[:, :, :3] = matte_stack[t, :, :, :3]
            alpha = stable_alphas[t].copy()
            rgba[:, :, 3] = alpha

            # Edge-only purple spill suppression.
            edge = alpha < 220
            purple = edge & (rgba[:, :, 2].astype(int) > rgba[:, :, 1].astype(int) + 14) & (
                rgba[:, :, 0].astype(int) > rgba[:, :, 1].astype(int) + 6
            )
            if np.any(purple):
                luminance = (rgba[:, :, :3].astype(float) * [0.2126, 0.7152, 0.0722]).sum(axis=2)
                for channel in range(3):
                    rgba[:, :, channel] = np.where(
                        purple, rgba[:, :, channel] * 0.25 + luminance * 0.75, rgba[:, :, channel]
                    ).astype(np.uint8)

            # Offset bright white dashed outline from temporally stabilized silhouette mask.
            wide = cv2.dilate(np.pad(outline_masks[t], ((PAD, PAD), (PAD, PAD))), dilate_kernel)
            contours, _ = cv2.findContours(wide, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            line = Image.new('RGBA', (OUT_W, OUT_H), (0, 0, 0, 0))
            draw = ImageDraw.Draw(line)
            if contours:
                points = max(contours, key=cv2.contourArea)[:, 0, :].astype(float)
                points = np.concatenate([points, points[:1]], axis=0)
                lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
                dist = np.r_[0, np.cumsum(lengths)]
                for at in np.arange(0, dist[-1], 17):
                    ends = np.arange(at, min(at + 9, dist[-1]) + 0.01, 1.2)
                    xx = np.interp(ends, dist, points[:, 0])
                    yy = np.interp(ends, dist, points[:, 1])
                    xy = [(float(x), float(y)) for x, y in zip(xx, yy) if y < OUT_H - 46]
                    if len(xy) > 1:
                        draw.line(xy, fill=(255, 255, 255, 245), width=2)

            actor = Image.new('RGBA', (OUT_W, OUT_H))
            actor.paste(Image.fromarray(rgba), (PAD, PAD))
            composed = Image.alpha_composite(line, actor)
            arr = np.array(composed)
            arr[:, :, 3] = (arr[:, :, 3] * fade[:, None]).astype(np.uint8)
            encoder.stdin.write(arr.tobytes())
            if t in (0, 45, 90, 150):
                Image.fromarray(arr).save(out / f'outlined-frame-{t:03}.png')
            alpha_stats.append(float((arr[:, :, 3] > 128).mean()))
    finally:
        if rgb_decoder is not None:
            rgb_decoder.stdout.close()
            rgb_decoder.stderr.read()
            rgb_decoder.wait()
        encoder.stdin.close()
        eerr = encoder.stderr.read().decode()
        ec = encoder.wait()
    assert ec == 0, eerr

    report = {
        'source': str(src),
        'rgbSource': str(rgb_src) if use_cfr_rgb else str(src),
        'output': str(out / 'avatar-outlined.webm'),
        'frames': n_frames,
        'fps': 30,
        'size': [OUT_W, OUT_H],
        'cropSource': [cx, cy, cw, ch],
        'cropMode': crop_mode,
        'detectedFace': detected_face,
        'alphaCoverageRange': [min(alpha_stats), max(alpha_stats)],
        'stability': stability,
        'method': (
            'temporally stabilized person matte with global-envelope + center-spine anti-dropout repair, '
            'smart upper-body crop for 3/4-body portraits, edge-only purple spill suppression, '
            'stabilized offset dashed white contour and smooth bottom alpha fade; '
            'opaque face pixels and speech timing unchanged'
        ),
    }
    (out / 'outline-verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if strict_stability and not stability['passed']:
        raise RuntimeError('数字人抠像稳定性质检未通过：' + (stability['failureReason'] or '帧间闪烁异常'))
    return report


def _encode_outlined_webm(out, rgb_frames, stable_alphas, outline_masks):
    """Compose edge-suppressed RGB + offset white dashed contour + bottom fade and encode lossless VP9 WebM."""
    n_frames = len(stable_alphas)
    vp9_threads = max(1, min(8, os.cpu_count() or 4))
    encoder = subprocess.Popen(
        ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgba',
         '-s', f'{OUT_W}x{OUT_H}', '-r', '30', '-i', '-', '-an',
         '-c:v', 'libvpx-vp9', '-pix_fmt', 'yuva420p', '-lossless', '1',
         '-deadline', 'realtime', '-cpu-used', '8', '-row-mt', '1', '-threads', str(vp9_threads),
         '-auto-alt-ref', '0', '-metadata:s:v:0', 'alpha_mode=1',
         str(out / 'avatar-outlined.webm')],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    dilate_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (13, 13))
    fade = np.clip((OUT_H - 10 - np.arange(OUT_H)) / 80.0, 0.0, 1.0)
    fade = fade * fade * (3.0 - 2.0 * fade)
    alpha_stats = []
    try:
        for t in range(n_frames):
            rgba = np.empty((FG_H, FG_W, 4), dtype=np.uint8)
            rgba[:, :, :3] = rgb_frames[t]
            alpha = stable_alphas[t].copy()
            rgba[:, :, 3] = alpha

            edge = alpha < 220
            purple = edge & (rgba[:, :, 2].astype(int) > rgba[:, :, 1].astype(int) + 14) & (
                rgba[:, :, 0].astype(int) > rgba[:, :, 1].astype(int) + 6
            )
            if np.any(purple):
                luminance = (rgba[:, :, :3].astype(float) * [0.2126, 0.7152, 0.0722]).sum(axis=2)
                for channel in range(3):
                    rgba[:, :, channel] = np.where(
                        purple, rgba[:, :, channel] * 0.25 + luminance * 0.75, rgba[:, :, channel]
                    ).astype(np.uint8)

            wide = cv2.dilate(np.pad(outline_masks[t], ((PAD, PAD), (PAD, PAD))), dilate_kernel)
            contours, _ = cv2.findContours(wide, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            line = Image.new('RGBA', (OUT_W, OUT_H), (0, 0, 0, 0))
            draw = ImageDraw.Draw(line)
            if contours:
                points = max(contours, key=cv2.contourArea)[:, 0, :].astype(float)
                points = np.concatenate([points, points[:1]], axis=0)
                lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
                dist = np.r_[0, np.cumsum(lengths)]
                for at in np.arange(0, dist[-1], 17):
                    ends = np.arange(at, min(at + 9, dist[-1]) + 0.01, 1.2)
                    xx = np.interp(ends, dist, points[:, 0])
                    yy = np.interp(ends, dist, points[:, 1])
                    xy = [(float(x), float(y)) for x, y in zip(xx, yy) if y < OUT_H - 46]
                    if len(xy) > 1:
                        draw.line(xy, fill=(255, 255, 255, 245), width=2)

            actor = Image.new('RGBA', (OUT_W, OUT_H))
            actor.paste(Image.fromarray(rgba), (PAD, PAD))
            composed = Image.alpha_composite(line, actor)
            arr = np.array(composed)
            arr[:, :, 3] = (arr[:, :, 3] * fade[:, None]).astype(np.uint8)
            encoder.stdin.write(arr.tobytes())
            if t in (0, 45, 90, 150):
                Image.fromarray(arr).save(out / f'outlined-frame-{t:03}.png')
            alpha_stats.append(float((arr[:, :, 3] > 128).mean()))
    finally:
        encoder.stdin.close()
        eerr = encoder.stderr.read().decode()
        ec = encoder.wait()
    assert ec == 0, eerr
    return alpha_stats


def _infer_matting_alpha(rgb_frames, backend, model_path, *, stateful=True):
    """Dispatch matting inference to RVM / MODNet / bgdiff / u2net_human_seg."""
    if backend == 'bgdiff':
        is_solid, bg_med = detect_solid_studio_background(rgb_frames)
        if is_solid and bg_med is not None:
            return _infer_bgdiff_alpha(rgb_frames, bg_med), 'bgdiff'
        # Fall back to neural model if background is not uniform solid studio.
        fb_backend, fb_path = find_matting_model('auto', allow_download=False)
        if fb_backend and fb_path is not None:
            backend, model_path = fb_backend, fb_path
    if backend == 'rvm' and model_path is not None:
        return _infer_rvm_alpha(rgb_frames, model_path, stateful=stateful), 'rvm'
    if backend == 'modnet' and model_path is not None:
        return _infer_modnet_alpha(rgb_frames, model_path), 'modnet'
    if model_path is not None:
        return _infer_u2net_alpha(rgb_frames, model_path), 'u2net'
    raise FileNotFoundError('No ONNX matting model (RVM / MODNet / u2net_human_seg) found in local cache')


def process_presenter_direct(project_dir, source_video, duration, asset_dir='assets/avatar-opening', min_seconds=6.0, strict_stability=True):
    """Fast direct Python ONNX cutout pipeline:
      1. Sample 9 full-frame RGBs -> infer 9 alphas -> compute_smart_crop safe upper-body box;
      2. Single FFmpeg decode+crop+scale to FG_W x FG_H (300x420) for all frames (skip ffv1 & ProRes);
      3. Lightweight RVM MobileNetV3 / batched MODNet / solid-bgdiff / u2net fallback -> temporal stabilize -> dashed outline -> VP9 WebM.
    """
    requested_backend = str(os.environ.get('MONTAGE_MATTE_BACKEND') or 'auto').strip().lower()
    backend, model_path = find_matting_model(requested_backend, allow_download=True)
    if backend is None or (backend != 'bgdiff' and model_path is None):
        raise FileNotFoundError('No matting model (rvm_mobilenetv3 / modnet / u2net_human_seg) found in local cache')
    root = Path(project_dir).resolve()
    out = root / asset_dir
    out.mkdir(parents=True, exist_ok=True)
    src = Path(source_video).resolve()

    probe_json = json.loads(_run([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=width,height,duration:format=duration',
        '-of', 'json', src,
    ]).stdout)
    stream = probe_json['streams'][0]
    iw, ih = int(stream['width']), int(stream['height'])
    dur = float(duration or stream.get('duration') or probe_json.get('format', {}).get('duration') or max(min_seconds, 6.0))

    # Step 1: Sample 9 evenly spaced frames from source video to compute smart head/shoulder crop safely.
    n_target = 9
    sample_fps = max(0.5, min(3.0, n_target / max(1.0, dur)))
    sample_raw = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(src), '-t', f'{dur:.6f}',
         '-vf', f'fps={sample_fps:.4f}', '-frames:v', str(n_target),
         '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
        check=True, capture_output=True,
    ).stdout
    s_bytes = iw * ih * 3
    n_s = len(sample_raw) // s_bytes
    rgb_samples = [
        np.frombuffer(sample_raw[i * s_bytes:(i + 1) * s_bytes], np.uint8).reshape(ih, iw, 3).copy()
        for i in range(n_s)
    ]
    if rgb_samples:
        (alpha_sample_stack, _), _ = _infer_matting_alpha(rgb_samples, backend, model_path, stateful=False)
    else:
        alpha_sample_stack = np.empty((0, ih, iw), dtype=np.uint8)
    alpha_samples = [alpha_sample_stack[i] for i in range(len(alpha_sample_stack))]

    cx, cy, cw, ch, crop_mode, detected_face = compute_smart_crop(iw, ih, rgb_samples, alpha_samples, FG_W, FG_H)
    assert cy + ch <= ih and cx + cw <= iw

    face_in_crop = None
    if detected_face is not None:
        sx, sy = FG_W / float(cw), FG_H / float(ch)
        face_in_crop = (
            int(round((detected_face['x'] - cx) * sx)),
            int(round((detected_face['y'] - cy) * sy)),
            max(1, int(round(detected_face['w'] * sx))),
            max(1, int(round(detected_face['h'] * sy))),
        )

    # Step 2: Single-pass FFmpeg decode + crop + scale to FG_W x FG_H RGB (zero ffv1 / ProRes intermediates).
    vf = f'fps=30,crop={cw}:{ch}:{cx}:{cy},scale={FG_W}:{FG_H}:flags=lanczos'
    p1 = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', str(src), '-t', f'{dur:.6f}',
         '-vf', vf, '-an', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'],
        check=True, capture_output=True,
    )
    frame_bytes = FG_W * FG_H * 3
    n_frames = len(p1.stdout) // frame_bytes
    assert n_frames >= math.floor(min_seconds * 30), n_frames
    rgb_stack = np.frombuffer(p1.stdout[:n_frames * frame_bytes], np.uint8).reshape(n_frames, FG_H, FG_W, 3)
    rgb_frames = [rgb_stack[i] for i in range(n_frames)]

    # Step 3: Optional studio solid-background fast path when enabled, else lightweight neural matting.
    eff_backend = backend
    if requested_backend == 'auto' and os.environ.get('MONTAGE_ENABLE_BGDIFF_AUTO') == '1':
        is_solid, _ = detect_solid_studio_background(rgb_frames)
        if is_solid:
            eff_backend = 'bgdiff'

    (raw_alphas, provider_label), used_backend = _infer_matting_alpha(rgb_frames, eff_backend, model_path, stateful=True)
    stable_alphas, repair_stats = stabilize_alpha_sequence(raw_alphas, face_in_crop=face_in_crop)
    outline_masks = build_stable_outline_masks(stable_alphas)
    stability = evaluate_cutout_stability(raw_alphas, stable_alphas, repair_stats=repair_stats)
    # If fast bgdiff mode ever misses stability gate, seamlessly fall back to neural model.
    if used_backend == 'bgdiff' and not stability['passed'] and model_path is not None:
        fb_backend, fb_path = find_matting_model('auto', allow_download=False)
        if fb_backend and fb_path is not None:
            (raw_alphas, provider_label), used_backend = _infer_matting_alpha(rgb_frames, fb_backend, fb_path, stateful=True)
            stable_alphas, repair_stats = stabilize_alpha_sequence(raw_alphas, face_in_crop=face_in_crop)
            outline_masks = build_stable_outline_masks(stable_alphas)
            stability = evaluate_cutout_stability(raw_alphas, stable_alphas, repair_stats=repair_stats)
    alpha_stats = _encode_outlined_webm(out, rgb_frames, stable_alphas, outline_masks)

    report = {
        'source': str(src),
        'rgbSource': str(src),
        'output': str(out / 'avatar-outlined.webm'),
        'frames': n_frames,
        'fps': 30,
        'size': [OUT_W, OUT_H],
        'cropSource': [cx, cy, cw, ch],
        'cropMode': crop_mode,
        'detectedFace': detected_face,
        'alphaCoverageRange': [min(alpha_stats), max(alpha_stats)],
        'stability': stability,
        'matteBackend': used_backend,
        'matteModel': str(model_path) if model_path is not None else '',
        'onnxProvider': provider_label,
        'pipeline': f'direct-python-{used_backend}',
        'method': (
            f'direct Python {used_backend} matting ({provider_label}) -> '
            'temporally stabilized alpha with global-envelope + center-spine anti-dropout repair, '
            'edge-only purple spill suppression, stabilized offset dashed white contour and smooth bottom fade'
        ),
    }
    (out / 'outline-verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if strict_stability and not stability['passed']:
        raise RuntimeError('数字人抠像稳定性质检未通过：' + (stability['failureReason'] or '帧间闪烁异常'))
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', type=Path, default=Path.cwd())
    parser.add_argument('--asset-dir', default='assets/avatar-opening')
    parser.add_argument('--min-seconds', type=float, default=6)
    parser.add_argument('--source-video', type=Path, default=None)
    parser.add_argument('--duration', type=float, default=None)
    opts = parser.parse_args()
    if opts.source_video is not None:
        report = process_presenter_direct(opts.project, opts.source_video, opts.duration or opts.min_seconds, opts.asset_dir, opts.min_seconds)
    else:
        report = process_presenter(opts.project, opts.asset_dir, opts.min_seconds)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
