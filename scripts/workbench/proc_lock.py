"""Advisory file-lock based liveness tracking (immune to PID reuse and PermissionError)."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import sys


@contextmanager
def hold_lock(path: Path, *, nonblocking: bool = True):
    """Hold an exclusive OS advisory lock for the lifetime of the context.

    Yields True if acquired, False if already held (when nonblocking=True).
    Kernel automatically releases the lock if the holder process crashes or is SIGKILLed.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if sys.platform == "win32":
            import msvcrt

            if not path.stat().st_size:
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
            mode = msvcrt.LK_NBLCK if nonblocking else msvcrt.LK_LOCK
            try:
                msvcrt.locking(handle.fileno(), mode, 1)
            except OSError as exc:
                if nonblocking and exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    yield False
                    return
                raise
            try:
                yield True
            finally:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
            try:
                fcntl.flock(handle.fileno(), flags)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass


def is_locked(path: Path) -> bool:
    """Return True if another process/handle currently holds the advisory lock on `path`."""
    path = Path(path)
    if not path.exists():
        return False
    try:
        with hold_lock(path, nonblocking=True) as acquired:
            return not acquired
    except OSError:
        return False


def pid_alive_safe(pid: int) -> bool:
    """Fallback PID probe that never raises PermissionError on cross-user PID reuse."""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists under another user (likely PID reuse on Linux); treat conservatively as not our dead child.
        return False
    except OSError:
        return False
    return True
