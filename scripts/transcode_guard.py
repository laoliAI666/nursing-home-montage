"""Global concurrency guard, thread budget, and low-priority helpers for background FFmpeg transcodes."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import threading
from typing import Callable, Iterator

try:
    import fcntl  # type: ignore
except ImportError:
    fcntl = None  # type: ignore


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


def background_compute_threads(cpu_count: int | None = None) -> int:
    """Return a conservative CPU thread budget for background ML/audio/video workers.

    Honors MONTAGE_BG_COMPUTE_THREADS when set, otherwise reuses background_ffmpeg_threads
    (half of available cores, clamped to 1..4) so web UI and API stay responsive.
    """
    cpus = max(1, int(cpu_count if cpu_count is not None else (os.cpu_count() or 2)))
    override = _parse_positive_int(os.environ.get("MONTAGE_BG_COMPUTE_THREADS"))
    if override is not None:
        return max(1, min(cpus, override))
    return background_ffmpeg_threads(cpus)


def background_env_overrides(threads: int | None = None) -> dict[str, str]:
    """Return child-process env vars capping BLAS/OpenMP/OpenCV/FFmpeg thread pools."""
    budget = max(1, int(threads if threads is not None else background_compute_threads()))
    t_str = str(budget)
    return {
        "MONTAGE_BACKGROUND_JOB": "1",
        "MONTAGE_BG_COMPUTE_THREADS": t_str,
        "MONTAGE_BG_FFMPEG_THREADS": t_str,
        "OMP_NUM_THREADS": t_str,
        "OPENBLAS_NUM_THREADS": t_str,
        "MKL_NUM_THREADS": t_str,
        "VECLIB_MAXIMUM_THREADS": t_str,
        "NUMEXPR_NUM_THREADS": t_str,
        "OPENCV_NUM_THREADS": t_str,
    }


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


def _resolve_cross_process_lock_path(project_dir: Path | None = None) -> Path | None:
    if fcntl is None or os.name != "posix":
        return None
    if os.environ.get("MONTAGE_DISABLE_CROSS_PROCESS_TRANSCODE_LOCK") == "1":
        return None
    if background_transcode_concurrency() > 1:
        return None
    root: Path | None = None
    if project_dir is not None:
        root = Path(project_dir).resolve()
    else:
        env_root = str(os.environ.get("MONTAGE_PROJECT_ROOT") or "").strip()
        if env_root:
            root = Path(env_root).resolve()
        else:
            try:
                import project_config as pc
                root = pc.project_root().resolve()
            except Exception:
                return None
    if root is None:
        return None
    lock_dir = root / ".montage" / "cache"
    try:
        lock_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    return lock_dir / ".background-transcode.lock"


@contextmanager
def background_transcode_slot(project_dir: Path | None = None) -> Iterator[None]:
    """Acquire a global (and on <=4-core/server POSIX hosts, cross-process) background transcode slot."""
    sem = _get_transcode_semaphore()
    sem.acquire()
    lock_fd: int | None = None
    try:
        lock_path = _resolve_cross_process_lock_path(project_dir)
        if lock_path is not None and fcntl is not None:
            try:
                lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            except OSError:
                if lock_fd is not None:
                    try:
                        os.close(lock_fd)
                    except OSError:
                        pass
                    lock_fd = None
        yield
    finally:
        if lock_fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(lock_fd)
            except OSError:
                pass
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


def background_worker_preexec(
    nice_level: int = 12,
    cpu_limit: int | None = None,
) -> Callable[[], None] | None:
    """Return a POSIX preexec_fn that lowers child priority and (on Linux) caps CPU core affinity.

    On Linux, sched_setaffinity is inherited by all descendant threads and subprocesses
    (ONNX Runtime, OpenCV, FFmpeg, Whisper), guaranteeing the host retains free cores
    for Nginx / Workbench API / SQLite.
    """
    if os.name != "posix":
        return None
    apply_nice = hasattr(os, "nice") and os.environ.get("MONTAGE_DISABLE_TRANSCODE_NICE") != "1"
    apply_affinity = (
        cpu_limit is not None
        and int(cpu_limit) > 0
        and hasattr(os, "sched_getaffinity")
        and hasattr(os, "sched_setaffinity")
        and os.environ.get("MONTAGE_DISABLE_CPU_AFFINITY") != "1"
    )
    if not apply_nice and not apply_affinity:
        return None
    level = max(1, min(19, int(nice_level)))
    limit = max(1, int(cpu_limit)) if cpu_limit is not None else None

    def _apply() -> None:
        if apply_nice:
            try:
                os.nice(level)
            except OSError:
                pass
        if apply_affinity and limit is not None:
            try:
                avail = sorted(os.sched_getaffinity(0))
                if len(avail) > limit:
                    os.sched_setaffinity(0, set(avail[:limit]))
            except OSError:
                pass

    return _apply
