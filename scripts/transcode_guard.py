"""Global concurrency guard, thread budget, and low-priority helpers for background FFmpeg transcodes."""
from __future__ import annotations

from contextlib import contextmanager
import os
import threading
from typing import Callable, Iterator


_GUARD_LOCK = threading.Lock()
_TRANSCODE_SEM: threading.BoundedSemaphore | None = None
_TRANSCODE_SEM_LIMIT: int | None = None


def _parse_positive_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        val = int(text)
    except ValueError:
        return None
    return val if val > 0 else None


def background_ffmpeg_threads(cpu_count: int | None = None) -> int:
    """Return a conservative FFmpeg -threads budget for background transcodes.

    Defaults to half of available cores (clamped to 1..4) so web requests,
    SQLite, and vision prep always retain CPU headroom.
    """
    cpus = max(1, int(cpu_count if cpu_count is not None else (os.cpu_count() or 2)))
    override = _parse_positive_int(os.environ.get("MONTAGE_BG_FFMPEG_THREADS"))
    if override is not None:
        return max(1, min(cpus, override))
    return max(1, min(4, cpus // 2 or 1))


def background_transcode_concurrency(cpu_count: int | None = None) -> int:
    """Return max concurrent background FFmpeg transcode jobs across the whole process.

    In server mode or on <=4-core hosts, defaults to 1 so normalized-media,
    mezzanine, and preview transcodes never pile up on the same cores.
    """
    cpus = max(1, int(cpu_count if cpu_count is not None else (os.cpu_count() or 2)))
    override = _parse_positive_int(os.environ.get("MONTAGE_BG_TRANSCODE_CONCURRENCY"))
    if override is not None:
        return max(1, min(4, override))
    mode = str(os.environ.get("MONTAGE_WORKBENCH_MODE") or "").strip().lower()
    if mode == "server" or cpus <= 4:
        return 1
    return 2 if cpus >= 8 else 1


def _get_transcode_semaphore() -> threading.BoundedSemaphore:
    global _TRANSCODE_SEM, _TRANSCODE_SEM_LIMIT
    limit = background_transcode_concurrency()
    with _GUARD_LOCK:
        if _TRANSCODE_SEM is None or _TRANSCODE_SEM_LIMIT != limit:
            _TRANSCODE_SEM = threading.BoundedSemaphore(limit)
            _TRANSCODE_SEM_LIMIT = limit
        return _TRANSCODE_SEM


def reset_transcode_guard() -> None:
    """Reset cached semaphore state (intended for unit tests)."""
    global _TRANSCODE_SEM, _TRANSCODE_SEM_LIMIT
    with _GUARD_LOCK:
        _TRANSCODE_SEM = None
        _TRANSCODE_SEM_LIMIT = None


@contextmanager
def background_transcode_slot() -> Iterator[None]:
    """Acquire a global background transcode slot before spawning a heavy FFmpeg process."""
    sem = _get_transcode_semaphore()
    sem.acquire()
    try:
        yield
    finally:
        sem.release()


def low_priority_preexec(nice_level: int = 12) -> Callable[[], None] | None:
    """Return a POSIX preexec_fn that lowers child process priority via os.nice without altering argv[0]."""
    if os.name != "posix" or not hasattr(os, "nice"):
        return None
    if os.environ.get("MONTAGE_DISABLE_TRANSCODE_NICE") == "1":
        return None
    level = max(1, min(19, int(nice_level)))

    def _apply() -> None:
        try:
            os.nice(level)
        except OSError:
            pass

    return _apply
