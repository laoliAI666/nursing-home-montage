"""Shared dependency-hashed Python 3.11 virtual environments for frozen engines.

Instead of letting `uv run <frozen-engine>/scripts/montage.py` spawn a fresh ~257 MB
environment for every engine directory path, parse the script's PEP 723 dependency
block, hash the normalized dependency set, and reuse:
    <project>/.montage/workbench/runtime-venv/<deps-hash>/
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any


SCRIPT_META_RE = re.compile(r"^# /// script\s*\n(.*?)^# ///", re.M | re.S)


def parse_script_metadata(entry: Path) -> dict[str, Any]:
    """Parse PEP 723 inline script metadata using stdlib tomllib."""
    try:
        text = Path(entry).read_text(encoding="utf-8")
    except OSError:
        return {}
    match = SCRIPT_META_RE.search(text)
    if not match:
        return {}
    import tomllib

    lines = []
    for raw in match.group(1).splitlines():
        if raw.startswith("# "):
            lines.append(raw[2:])
        elif raw.startswith("#"):
            lines.append(raw[1:])
        else:
            lines.append(raw)
    try:
        data = tomllib.loads("\n".join(lines))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def deps_fingerprint(dependencies: list[str], requires_python: str = ">=3.11,<3.13") -> str:
    payload = {
        "python": "3.11",
        "requires_python": str(requires_python or "").strip(),
        "dependencies": sorted(str(d).strip() for d in dependencies if str(d).strip()),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _venv_python(venv_dir: Path) -> Path:
    if sys.platform == "win32":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


@contextmanager
def _lock_file(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as fh:
        if sys.platform == "win32":
            import msvcrt

            if not path.stat().st_size:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def runtime_venv_root(project_root: Path | None = None) -> Path:
    if project_root is not None:
        base = Path(project_root).resolve()
    elif os.environ.get("MONTAGE_PROJECT_ROOT"):
        base = Path(os.environ["MONTAGE_PROJECT_ROOT"]).resolve()
    else:
        base = Path.cwd().resolve()
    return base / ".montage" / "workbench" / "runtime-venv"


def ensure_shared_venv(
    entry: Path,
    *,
    project_root: Path | None = None,
    uv_cache_dir: Path | None = None,
) -> Path | None:
    """Ensure a shared venv matching `entry`'s PEP 723 dependencies exists and return its python path.

    Returns None when shared venv is disabled, `uv` is unavailable, or creation fails,
    so callers can cleanly fall back to `uv run --python 3.11`.
    """
    if str(os.environ.get("MONTAGE_DISABLE_SHARED_VENV") or "").strip() == "1":
        return None
    uv = shutil.which("uv")
    if not uv:
        return None
    meta = parse_script_metadata(entry)
    deps = [str(d).strip() for d in (meta.get("dependencies") or []) if str(d).strip()]
    if not deps:
        return None
    req_py = str(meta.get("requires-python") or ">=3.11,<3.13")
    ident = deps_fingerprint(deps, req_py)
    root = runtime_venv_root(project_root)
    venv_dir = root / ident
    py_exe = _venv_python(venv_dir)
    ready_file = venv_dir / ".ready.json"

    if py_exe.is_file() and ready_file.is_file():
        try:
            ready = json.loads(ready_file.read_text(encoding="utf-8"))
            if ready.get("depsHash") == ident:
                # Touch mtime so GC knows this venv was recently used
                try:
                    os.utime(ready_file, None)
                    os.utime(venv_dir, None)
                except OSError:
                    pass
                return py_exe
        except (OSError, ValueError):
            pass

    env = dict(os.environ)
    if uv_cache_dir is not None:
        env["UV_CACHE_DIR"] = str(uv_cache_dir)
    elif project_root is not None:
        env.setdefault("UV_CACHE_DIR", str(Path(project_root).resolve() / ".montage/workbench/uv-cache"))

    lock_path = root / f".{ident}.lock"
    try:
        with _lock_file(lock_path):
            if py_exe.is_file() and ready_file.is_file():
                try:
                    if json.loads(ready_file.read_text(encoding="utf-8")).get("depsHash") == ident:
                        return py_exe
                except (OSError, ValueError):
                    pass

            if venv_dir.exists():
                shutil.rmtree(venv_dir, ignore_errors=True)
            venv_dir.parent.mkdir(parents=True, exist_ok=True)

            create = subprocess.run(
                [uv, "venv", "--python", "3.11", "--seed", str(venv_dir)],
                env=env,
                capture_output=True,
                text=True,
                timeout=300,
            )
            if create.returncode != 0 or not py_exe.is_file():
                # Retry without --seed in case seed packages are unavailable offline
                create = subprocess.run(
                    [uv, "venv", "--python", "3.11", str(venv_dir)],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                if create.returncode != 0 or not py_exe.is_file():
                    shutil.rmtree(venv_dir, ignore_errors=True)
                    return None

            install = subprocess.run(
                [uv, "pip", "install", "--python", str(py_exe), *deps],
                env=env,
                capture_output=True,
                text=True,
                timeout=600,
            )
            if install.returncode != 0:
                shutil.rmtree(venv_dir, ignore_errors=True)
                return None

            tmp = ready_file.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "depsHash": ident,
                        "requiresPython": req_py,
                        "dependencies": sorted(deps),
                        "createdAt": time.time(),
                        "python": str(py_exe),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            tmp.replace(ready_file)
            return py_exe
    except (OSError, subprocess.TimeoutExpired):
        return None


def python_command(
    entry: Path | str,
    *args: Any,
    project_root: Path | None = None,
    uv_cache_dir: Path | None = None,
) -> list[str]:
    """Build command to run a PEP 723 script via shared runtime-venv, falling back to `uv run`."""
    entry_path = Path(entry).resolve()
    py_exe = ensure_shared_venv(entry_path, project_root=project_root, uv_cache_dir=uv_cache_dir)
    if py_exe is not None and py_exe.is_file():
        return [str(py_exe), str(entry_path), *map(str, args)]
    return ["uv", "run", "--python", "3.11", str(entry_path), *map(str, args)]
