"""Delivery cover JPEG optimization, cover thumbnails, and 540p web preview proxies."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
import json
import os
import shutil
import subprocess
import threading
import uuid

COVER_FILENAMES = ("cover.jpg", "cover.png")
COVER_3X4_FILENAME = "cover-3x4.jpg"
COVER_THUMB_FILENAME = "cover-thumb.jpg"
VIDEO_PREVIEW_FILENAME = "preview.mp4"

COVER_SAFE_3X4_TOP = 240
COVER_SAFE_3X4_WIDTH = 1080
COVER_SAFE_3X4_HEIGHT = 1440

DEFAULT_COVER_JPG_QUALITY = 3          # ffmpeg mjpeg q:v 3 (~88 quality, 1080x1920 ~350-440 KB)
DEFAULT_COVER_THUMB_MAX_WIDTH = 480    # 480x854 thumbnail
DEFAULT_COVER_THUMB_QUALITY = 6        # ffmpeg mjpeg q:v 6 (~70-100 KB)
DEFAULT_VIDEO_PREVIEW_MAX_WIDTH = 540  # 540x960 preview
DEFAULT_VIDEO_PREVIEW_CRF = 26
DEFAULT_VIDEO_PREVIEW_MAXRATE = "1200k"
DEFAULT_VIDEO_PREVIEW_BUFSIZE = "2400k"

_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}
_PENDING_PREVIEWS: set[str] = set()
_PREVIEW_EXECUTOR: ThreadPoolExecutor | None = None


def _path_lock(target: Path) -> threading.Lock:
    key = str(target.resolve() if target.parent.exists() else target)
    with _LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


def _preview_executor() -> ThreadPoolExecutor:
    global _PREVIEW_EXECUTOR
    with _LOCKS_GUARD:
        if _PREVIEW_EXECUTOR is None:
            from transcode_guard import background_transcode_concurrency
            _PREVIEW_EXECUTOR = ThreadPoolExecutor(
                max_workers=background_transcode_concurrency(),
                thread_name_prefix="media-preview",
            )
        return _PREVIEW_EXECUTOR


def _is_fresh(target: Path, source: Path) -> bool:
    try:
        if not target.is_file() or target.is_symlink():
            return False
        t_st = target.stat()
        s_st = source.stat()
        return t_st.st_size > 0 and t_st.st_mtime_ns >= s_st.st_mtime_ns
    except OSError:
        return False


def find_cover_file(folder: Path) -> Path | None:
    """Return the canonical cover file in a delivery/archive folder (prefer cover.jpg, fallback cover.png)."""
    folder = Path(folder)
    for name in COVER_FILENAMES:
        candidate = folder / name
        if candidate.is_file() and not candidate.is_symlink():
            return candidate
    return None


def cover_arcname(safe_title: str, cover_path: Path | str | None) -> str:
    """Build the archive filename for a cover inside a publish ZIP, preserving actual image extension."""
    ext = Path(cover_path).suffix.lower() if cover_path else ".jpg"
    if ext in (".jpg", ".jpeg"):
        ext = ".jpg"
    elif ext != ".png":
        ext = ".png"
    return f"{safe_title}_封面{ext}"


def export_delivery_cover_jpg(
    src: Path,
    dst: Path,
    *,
    quality: int = DEFAULT_COVER_JPG_QUALITY,
    timeout: int = 30,
) -> bool:
    """Convert a cover image to a high-quality 1080x1920 JPEG (~350-440 KB). Returns True on success."""
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.tmp.jpg")
    try:
        cmd = [
            "ffmpeg", "-v", "error", "-y",
            "-i", str(src),
            "-frames:v", "1",
            "-q:v", str(int(quality)),
            "-pix_fmt", "yuvj420p",
            str(tmp),
        ]
        res = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if res.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            return False
        tmp.replace(dst)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        tmp.unlink(missing_ok=True)


def export_delivery_cover_3x4_jpg(
    src: Path,
    dst: Path,
    *,
    quality: int = DEFAULT_COVER_JPG_QUALITY,
    timeout: int = 30,
) -> bool:
    """Crop the centered 3:4 publish safe zone (1080x1440, y=240..1680) into a high-quality JPEG."""
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.tmp.jpg")
    try:
        # Works identically for native 1080x1920 (exact crop=1080:1440:0:240) and arbitrary resolutions.
        vf = (
            f"crop='min(iw,ih*3/4)':'min(ih,iw*4/3)':"
            f"'(iw-min(iw,ih*3/4))/2':'(ih-min(ih,iw*4/3))/2',"
            f"scale={COVER_SAFE_3X4_WIDTH}:{COVER_SAFE_3X4_HEIGHT}:flags=lanczos"
        )
        cmd = [
            "ffmpeg", "-v", "error", "-y",
            "-i", str(src),
            "-frames:v", "1",
            "-vf", vf,
            "-q:v", str(int(quality)),
            "-pix_fmt", "yuvj420p",
            str(tmp),
        ]
        res = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if res.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            return False
        tmp.replace(dst)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
    finally:
        tmp.unlink(missing_ok=True)


def ensure_cover_3x4(
    cover_path: Path,
    target_path: Path | None = None,
    *,
    quality: int = DEFAULT_COVER_JPG_QUALITY,
    timeout: int = 30,
) -> Path:
    """Ensure a centered 3:4 (1080x1440) publish cover exists alongside cover_path; fall back to cover_path on failure."""
    cover_path = Path(cover_path)
    if not cover_path.is_file():
        return cover_path
    dst = Path(target_path) if target_path is not None else (cover_path.parent / COVER_3X4_FILENAME)
    if _is_fresh(dst, cover_path):
        return dst
    lock = _path_lock(dst)
    with lock:
        if _is_fresh(dst, cover_path):
            return dst
        if export_delivery_cover_3x4_jpg(cover_path, dst, quality=quality, timeout=timeout):
            return dst
    return cover_path


def save_delivery_cover(src: Path, folder: Path, *, quality: int = DEFAULT_COVER_JPG_QUALITY) -> Path:
    """Persist a delivery cover as high-quality cover.jpg (9:16) and companion cover-3x4.jpg (3:4 publish cover)."""
    src, folder = Path(src), Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    jpg_dst = folder / "cover.jpg"
    png_dst = folder / "cover.png"

    if src.suffix.lower() in (".jpg", ".jpeg"):
        if src.resolve() != jpg_dst.resolve():
            tmp = folder / f".cover.{uuid.uuid4().hex[:8]}.tmp.jpg"
            try:
                shutil.copyfile(src, tmp)
                tmp.replace(jpg_dst)
            finally:
                tmp.unlink(missing_ok=True)
        if png_dst.is_file() and png_dst.resolve() != src.resolve():
            png_dst.unlink(missing_ok=True)
        export_delivery_cover_3x4_jpg(jpg_dst, folder / COVER_3X4_FILENAME, quality=quality)
        return jpg_dst

    if export_delivery_cover_jpg(src, jpg_dst, quality=quality):
        if png_dst.is_file() and png_dst.resolve() != src.resolve():
            png_dst.unlink(missing_ok=True)
        export_delivery_cover_3x4_jpg(jpg_dst, folder / COVER_3X4_FILENAME, quality=quality)
        return jpg_dst

    # Graceful fallback for synthetic test payloads (non-decodable dummy PNG bytes)
    if src.resolve() != png_dst.resolve():
        tmp = folder / f".cover.{uuid.uuid4().hex[:8]}.tmp.png"
        try:
            shutil.copyfile(src, tmp)
            tmp.replace(png_dst)
        finally:
            tmp.unlink(missing_ok=True)
    return png_dst


def ensure_cover_thumb(
    cover_path: Path,
    thumb_path: Path | None = None,
    *,
    max_width: int = DEFAULT_COVER_THUMB_MAX_WIDTH,
    quality: int = DEFAULT_COVER_THUMB_QUALITY,
    timeout: int = 20,
) -> Path:
    """Ensure a lightweight 480px JPEG thumbnail exists alongside the cover; fall back to cover_path on failure."""
    cover_path = Path(cover_path)
    if not cover_path.is_file():
        return cover_path
    dst = Path(thumb_path) if thumb_path is not None else (cover_path.parent / COVER_THUMB_FILENAME)
    if _is_fresh(dst, cover_path):
        return dst
    lock = _path_lock(dst)
    with lock:
        if _is_fresh(dst, cover_path):
            return dst
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.tmp.jpg")
        try:
            vf = f"scale='min({int(max_width)},iw)':-2"
            cmd = [
                "ffmpeg", "-v", "error", "-y",
                "-i", str(cover_path),
                "-frames:v", "1",
                "-vf", vf,
                "-q:v", str(int(quality)),
                "-pix_fmt", "yuvj420p",
                str(tmp),
            ]
            res = subprocess.run(cmd, capture_output=True, timeout=timeout)
            if res.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                # Only keep thumbnail if it actually saves bytes (avoid inflating tiny test images)
                if tmp.stat().st_size < cover_path.stat().st_size or cover_path.suffix.lower() == ".png":
                    tmp.replace(dst)
                    return dst
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            tmp.unlink(missing_ok=True)
    return cover_path


def preview_skip_marker_path(preview_path: Path) -> Path:
    """Return the hidden sidecar marker recording that transcoding did not reduce size."""
    p = Path(preview_path)
    return p.with_name(f".{p.name}.skip.json")


def clear_video_preview_skip_marker(preview_path: Path) -> None:
    try:
        preview_skip_marker_path(preview_path).unlink(missing_ok=True)
    except OSError:
        pass


def _video_preview_signature(
    video_path: Path,
    *,
    max_width: int,
    crf: int,
    maxrate: str,
    bufsize: str,
) -> dict | None:
    try:
        st = Path(video_path).stat()
    except OSError:
        return None
    return {
        "srcSize": int(st.st_size),
        "srcMtimeNs": int(st.st_mtime_ns),
        "maxWidth": int(max_width),
        "crf": int(crf),
        "maxrate": str(maxrate),
        "bufsize": str(bufsize),
    }


def _write_video_preview_skip_marker(preview_path: Path, signature: dict, *, candidate_size: int) -> None:
    marker = preview_skip_marker_path(preview_path)
    marker.parent.mkdir(parents=True, exist_ok=True)
    tmp = marker.with_name(f"{marker.name}.{uuid.uuid4().hex[:8]}.tmp")
    payload = {
        "reason": "not_smaller",
        "signature": signature,
        "candidateSize": int(candidate_size),
    }
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(marker)
    except OSError:
        pass
    finally:
        tmp.unlink(missing_ok=True)


def is_video_preview_skipped(
    video_path: Path,
    preview_path: Path | None = None,
    *,
    max_width: int = DEFAULT_VIDEO_PREVIEW_MAX_WIDTH,
    crf: int = DEFAULT_VIDEO_PREVIEW_CRF,
    maxrate: str = DEFAULT_VIDEO_PREVIEW_MAXRATE,
    bufsize: str = DEFAULT_VIDEO_PREVIEW_BUFSIZE,
) -> bool:
    """Return True if a previous successful transcode for this exact source & params did not save >=10% size."""
    video_path = Path(video_path)
    dst = Path(preview_path) if preview_path is not None else (video_path.parent / VIDEO_PREVIEW_FILENAME)
    marker = preview_skip_marker_path(dst)
    try:
        if not marker.is_file() or marker.is_symlink():
            return False
        data = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("reason") != "not_smaller":
            return False
        sig = _video_preview_signature(
            video_path,
            max_width=max_width,
            crf=crf,
            maxrate=maxrate,
            bufsize=bufsize,
        )
        return sig is not None and data.get("signature") == sig
    except (OSError, ValueError, TypeError):
        return False


def ensure_video_preview(
    video_path: Path,
    preview_path: Path | None = None,
    *,
    max_width: int = DEFAULT_VIDEO_PREVIEW_MAX_WIDTH,
    crf: int = DEFAULT_VIDEO_PREVIEW_CRF,
    maxrate: str = DEFAULT_VIDEO_PREVIEW_MAXRATE,
    bufsize: str = DEFAULT_VIDEO_PREVIEW_BUFSIZE,
    timeout: int = 180,
) -> Path | None:
    """Generate a lightweight 540p web preview MP4 (~6-8 MB/min). Returns preview_path if ready, else None."""
    video_path = Path(video_path)
    if not video_path.is_file():
        return None
    dst = Path(preview_path) if preview_path is not None else (video_path.parent / VIDEO_PREVIEW_FILENAME)
    if _is_fresh(dst, video_path):
        return dst
    lock = _path_lock(dst)
    with lock:
        if _is_fresh(dst, video_path):
            return dst
        sig = _video_preview_signature(
            video_path,
            max_width=max_width,
            crf=crf,
            maxrate=maxrate,
            bufsize=bufsize,
        )
        if sig is not None and is_video_preview_skipped(
            video_path,
            dst,
            max_width=max_width,
            crf=crf,
            maxrate=maxrate,
            bufsize=bufsize,
        ):
            return None
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.tmp.mp4")
        try:
            from transcode_guard import (
                background_ffmpeg_threads,
                background_transcode_slot,
                low_priority_preexec,
            )
            threads = str(background_ffmpeg_threads())
            vf = f"scale='min({int(max_width)},iw)':-2:flags=fast_bilinear"
            cmd = [
                "ffmpeg", "-v", "error", "-y",
                "-i", str(video_path),
                "-map", "0:v:0",
                "-map", "0:a:0?",
                "-vf", vf,
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-crf", str(int(crf)),
                "-maxrate", str(maxrate),
                "-bufsize", str(bufsize),
                "-profile:v", "main",
                "-pix_fmt", "yuv420p",
                "-threads", threads,
                "-c:a", "aac",
                "-b:a", "64k",
                "-ac", "2",
                "-movflags", "+faststart",
                str(tmp),
            ]
            run_kwargs: dict = {"capture_output": True, "timeout": timeout}
            preexec = low_priority_preexec()
            if preexec is not None:
                run_kwargs["preexec_fn"] = preexec
            with background_transcode_slot():
                res = subprocess.run(cmd, **run_kwargs)
            if res.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
                return None
            # Only adopt preview when it genuinely saves traffic (at least 10% smaller than source)
            src_size = video_path.stat().st_size
            dst_size = tmp.stat().st_size
            if src_size > 0 and dst_size >= src_size * 0.9:
                if sig is not None:
                    _write_video_preview_skip_marker(dst, sig, candidate_size=dst_size)
                return None
            tmp.replace(dst)
            clear_video_preview_skip_marker(dst)
            return dst
        except (OSError, subprocess.SubprocessError):
            return None
        finally:
            tmp.unlink(missing_ok=True)


def get_ready_video_preview(video_path: Path, preview_path: Path | None = None) -> Path | None:
    """Return preview_path if it already exists and is up to date relative to video_path."""
    video_path = Path(video_path)
    dst = Path(preview_path) if preview_path is not None else (video_path.parent / VIDEO_PREVIEW_FILENAME)
    return dst if _is_fresh(dst, video_path) else None


def schedule_video_preview(
    video_path: Path,
    preview_path: Path | None = None,
    *,
    max_width: int = DEFAULT_VIDEO_PREVIEW_MAX_WIDTH,
    crf: int = DEFAULT_VIDEO_PREVIEW_CRF,
    maxrate: str = DEFAULT_VIDEO_PREVIEW_MAXRATE,
    bufsize: str = DEFAULT_VIDEO_PREVIEW_BUFSIZE,
) -> bool:
    """Queue asynchronous background generation of a 540p web preview MP4 (deduplicated per target path)."""
    if os.environ.get("MONTAGE_DISABLE_ASYNC_PREVIEW") == "1":
        return False
    video_path = Path(video_path)
    if not video_path.is_file():
        return False
    dst = Path(preview_path) if preview_path is not None else (video_path.parent / VIDEO_PREVIEW_FILENAME)
    if _is_fresh(dst, video_path):
        return False
    if is_video_preview_skipped(
        video_path,
        dst,
        max_width=max_width,
        crf=crf,
        maxrate=maxrate,
        bufsize=bufsize,
    ):
        return False
    key = str(dst.resolve() if dst.parent.exists() else dst)
    with _LOCKS_GUARD:
        if key in _PENDING_PREVIEWS:
            return False
        _PENDING_PREVIEWS.add(key)

    def _run():
        try:
            ensure_video_preview(
                video_path,
                dst,
                max_width=max_width,
                crf=crf,
                maxrate=maxrate,
                bufsize=bufsize,
            )
        finally:
            with _LOCKS_GUARD:
                _PENDING_PREVIEWS.discard(key)

    try:
        _preview_executor().submit(_run)
        return True
    except RuntimeError:
        with _LOCKS_GUARD:
            _PENDING_PREVIEWS.discard(key)
        return False


def derive_cover_thumb_url(cover_url: str) -> str:
    """Map a full cover media URL to its lightweight thumbnail variant URL."""
    url = str(cover_url or "").strip()
    if not url:
        return ""
    parsed = urlsplit(url)
    path = parsed.path
    if path.startswith(("/media/archive/", "/media/video/", "/media/task/")) and path.endswith("/cover"):
        new_path = path[:-6] + "/cover-thumb"
        return urlunsplit((parsed.scheme, parsed.netloc, new_path, parsed.query, parsed.fragment))
    return url


def derive_video_preview_url(video_url: str) -> str:
    """Map a full video media URL to its lightweight 540p preview proxy URL."""
    url = str(video_url or "").strip()
    if not url:
        return ""
    parsed = urlsplit(url)
    path = parsed.path
    if path.startswith(("/media/archive/", "/media/video/", "/media/task/")) and path.endswith("/video"):
        new_path = path[:-6] + "/preview"
        return urlunsplit((parsed.scheme, parsed.netloc, new_path, parsed.query, parsed.fragment))
    if path == "/media/reference/video":
        return urlunsplit((parsed.scheme, parsed.netloc, "/media/reference/preview", parsed.query, parsed.fragment))
    return url
