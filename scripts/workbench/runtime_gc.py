"""Built-in runtime garbage collector & low-disk safety guard (bundled in releases).

Protects production servers from unbounded disk growth across:
  - .montage/workbench/uploads/ (orphaned uploads older than 24h)
  - .montage/engines/ (zero-reference historical frozen engines)
  - .montage/workbench/runtime-venv/ (stale dependency virtualenvs)
  - .montage/workbench/uv-cache/environments-v2/ (legacy per-path uv environments)
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import time
from typing import Any


DEFAULT_MIN_FREE_GB = 10.0
DEFAULT_MAX_UPLOAD_AGE_HOURS = 24.0
DEFAULT_GC_INTERVAL_SECONDS = 1800.0  # 30 minutes
MAX_SCAN_TEXT_BYTES = 5 * 1024 * 1024


def min_free_gb() -> float:
    raw = str(os.environ.get("MONTAGE_DISK_MIN_FREE_GB") or "").strip()
    if raw:
        try:
            val = float(raw)
            if val >= 0:
                return val
        except ValueError:
            pass
    return DEFAULT_MIN_FREE_GB


def disk_status(project: Path) -> dict[str, Any]:
    target = Path(project).resolve()
    if not target.exists():
        target = target.parent
    usage = shutil.disk_usage(target)
    threshold_gb = min_free_gb()
    free_gb = round(usage.free / (1024 ** 3), 2)
    total_gb = round(usage.total / (1024 ** 3), 2)
    used_pct = round(((usage.total - usage.free) / usage.total) * 100.0, 1) if usage.total else 0.0
    low = free_gb < threshold_gb
    return {
        "path": str(target),
        "freeBytes": usage.free,
        "totalBytes": usage.total,
        "freeGb": free_gb,
        "totalGb": total_gb,
        "usedPercent": used_pct,
        "minFreeGb": threshold_gb,
        "lowDisk": low,
        "warning": (
            f"服务器可用磁盘空间仅剩 {free_gb:.1f} GB（低于安全阈值 {threshold_gb:.1f} GB），"
            "已暂停接新单与大文件上传；请先验收或清理历史成品释放空间。"
            if low
            else ""
        ),
    }


def _path_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_symlink() or path.is_file():
        try:
            return path.lstat().st_size
        except OSError:
            return 0
    total = 0
    for dirpath, _, filenames in os.walk(path):
        for fn in filenames:
            try:
                total += (Path(dirpath) / fn).lstat().st_size
            except OSError:
                pass
    return total


def _is_workbench_idle(app) -> bool:
    try:
        queue_data = app.queue.data()
        for row in queue_data.get("items", []):
            status = str(row.get("status", "")).lower()
            if status in ("running", "assigned", "stopping") or not row.get("settled", True):
                return False
    except Exception:
        return False
    try:
        if getattr(app, "updater", None) and app.updater.is_upgrading():
            return False
    except Exception:
        return False
    try:
        mp = getattr(app, "material_prep", None)
        if mp and any(j.get("status") in ("running", "queued") for j in (mp.all_jobs() or [])):
            return False
    except Exception:
        pass
    try:
        vt = getattr(app, "voice_training", None)
        if vt and any(vt.active(pid) for pid in (app.pc.load().get("people") or {})):
            return False
    except Exception:
        pass
    return True


def _collect_referenced_engines(project: Path) -> set[str]:
    engines_dir = project / ".montage" / "engines"
    if not engines_dir.is_dir():
        return set()
    all_engines = {p.name for p in engines_dir.iterdir() if p.is_dir()}
    if not all_engines:
        return set()

    referenced: set[str] = set()
    scan_roots = [
        project / "项目状态.json",
        project / ".montage" / "project.json",
        project / ".montage" / "workbench" / "tasks",
        project / ".montage" / "workbench" / "submissions",
        project / ".montage" / "workbench" / "products",
    ]
    scan_roots.extend(sorted(project.glob("批次_*")))
    works_dir = project / "作品"
    if works_dir.is_dir():
        scan_roots.append(works_dir)

    def scan_file(fp: Path) -> None:
        try:
            if fp.stat().st_size > MAX_SCAN_TEXT_BYTES:
                return
            text = fp.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return
        for eng in all_engines:
            if eng not in referenced and eng in text:
                referenced.add(eng)

    for target in scan_roots:
        if target.is_file():
            scan_file(target)
        elif target.is_dir():
            for dirpath, dirnames, filenames in os.walk(target):
                dirnames[:] = [d for d in dirnames if d not in {"node_modules", ".git", ".transcode-cache"}]
                for fn in filenames:
                    if fn.endswith((".json", ".txt")):
                        scan_file(Path(dirpath) / fn)

    # Always keep the newest engine as safety net
    newest = max((engines_dir / e for e in all_engines), key=lambda p: p.stat().st_mtime)
    referenced.add(newest.name)
    return referenced


def cleanup_orphan_uploads(uploads_root: Path, *, max_age_hours: float = DEFAULT_MAX_UPLOAD_AGE_HOURS, now: float | None = None) -> tuple[int, int]:
    """Delete orphaned staged upload group directories older than `max_age_hours`."""
    if not uploads_root.is_dir():
        return 0, 0
    cutoff = (now if now is not None else time.time()) - max(0.0, float(max_age_hours)) * 3600.0
    removed = 0
    freed = 0
    for owner_dir in list(uploads_root.iterdir()):
        if not owner_dir.is_dir():
            continue
        # Support both uploads/<uid>/<group> and legacy uploads/<group>
        children = list(owner_dir.iterdir())
        if not children:
            try:
                if owner_dir.stat().st_mtime <= cutoff:
                    owner_dir.rmdir()
            except OSError:
                pass
            continue
        has_subdirs = any(c.is_dir() for c in children)
        targets = [c for c in children if c.is_dir()] if has_subdirs else [owner_dir]
        for target in targets:
            try:
                latest_mtime = target.stat().st_mtime
                for dirpath, _, filenames in os.walk(target):
                    for fn in filenames:
                        try:
                            mt = (Path(dirpath) / fn).stat().st_mtime
                            if mt > latest_mtime:
                                latest_mtime = mt
                        except OSError:
                            pass
                if latest_mtime <= cutoff:
                    sz = _path_size_bytes(target)
                    shutil.rmtree(target, ignore_errors=True)
                    removed += 1
                    freed += sz
            except OSError:
                pass
        # Clean empty owner dir
        try:
            if owner_dir.is_dir() and not any(owner_dir.iterdir()):
                owner_dir.rmdir()
        except OSError:
            pass
    return removed, freed


def run_idle_gc(
    app,
    *,
    max_upload_age_hours: float = DEFAULT_MAX_UPLOAD_AGE_HOURS,
    keep_uv_envs: int = 2,
    keep_runtime_venvs: int = 3,
    force_when_idle: bool = False,
) -> dict[str, Any]:
    """Run safe garbage collection when workbench has no active tasks."""
    now = time.time()
    project = Path(app.project).resolve()
    data = Path(app.data).resolve()
    summary: dict[str, Any] = {
        "ran": False,
        "at": now,
        "removed": {"uploads": 0, "engines": 0, "runtimeVenvs": 0, "uvEnvs": 0, "mezzanine": 0},
        "freedBytes": 0,
        "disk": disk_status(project),
    }

    # Always safe to remove truly expired (>24h) staged upload directories
    up_removed, up_freed = cleanup_orphan_uploads(data / "uploads", max_age_hours=max_upload_age_hours, now=now)
    summary["removed"]["uploads"] = up_removed
    summary["freedBytes"] += up_freed

    if not _is_workbench_idle(app):
        summary["skipped"] = "active_tasks"
        summary["disk"] = disk_status(project)
        return summary

    summary["ran"] = True

    # 1. Prune 0-reference frozen engines
    engines_dir = project / ".montage" / "engines"
    if engines_dir.is_dir():
        keep_engines = _collect_referenced_engines(project)
        for child in sorted(engines_dir.iterdir()):
            if not child.is_dir() or child.name in keep_engines:
                continue
            sz = _path_size_bytes(child)
            shutil.rmtree(child, ignore_errors=True)
            summary["removed"]["engines"] += 1
            summary["freedBytes"] += sz

    # 2. Prune stale shared runtime-venv entries (keep most recently used)
    rvenv_dir = data / "runtime-venv"
    if rvenv_dir.is_dir():
        venvs = sorted(
            (p for p in rvenv_dir.iterdir() if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in venvs[max(1, keep_runtime_venvs):]:
            sz = _path_size_bytes(stale)
            shutil.rmtree(stale, ignore_errors=True)
            summary["removed"]["runtimeVenvs"] += 1
            summary["freedBytes"] += sz

    # 3. Prune excess uv-cache/environments-v2 directories
    uv_envs_dir = data / "uv-cache" / "environments-v2"
    if uv_envs_dir.is_dir():
        envs = sorted(
            (p for p in uv_envs_dir.iterdir() if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in envs[max(1, keep_uv_envs):]:
            sz = _path_size_bytes(stale)
            shutil.rmtree(stale, ignore_errors=True)
            summary["removed"]["uvEnvs"] += 1
            summary["freedBytes"] += sz

    # 4. Enforce LRU size cap on pre-transcoded Mezzanine masters (default 8 GB).
    mezz_dir = data / "mezzanine"
    if mezz_dir.is_dir():
        try:
            max_mezz_gb = float(os.environ.get("MONTAGE_MEZZANINE_MAX_GB") or "8.0")
        except ValueError:
            max_mezz_gb = 8.0
        max_mezz_bytes = max(512 * 1024 * 1024, int(max_mezz_gb * (1024 ** 3)))
        mezz_files = []
        total_mezz = 0
        for p in mezz_dir.iterdir():
            if p.is_file() and p.suffix.lower() == ".mp4" and not p.name.startswith("."):
                try:
                    st = p.stat()
                    mezz_files.append((st.st_mtime, st.st_size, p))
                    total_mezz += st.st_size
                except OSError:
                    pass
        if total_mezz > max_mezz_bytes:
            mezz_files.sort(key=lambda item: item[0])  # oldest first
            for _, sz, stale in mezz_files:
                if total_mezz <= max_mezz_bytes:
                    break
                try:
                    stale.unlink(missing_ok=True)
                    total_mezz -= sz
                    summary["removed"]["mezzanine"] += 1
                    summary["freedBytes"] += sz
                except OSError:
                    pass

    summary["disk"] = disk_status(project)
    return summary


class RuntimeGC:
    """Periodic idle garbage collector & disk guard attached to App."""

    def __init__(self, app, read_fn, write_fn, *, interval_seconds: float = DEFAULT_GC_INTERVAL_SECONDS):
        self.app = app
        self.read = read_fn
        self.write = write_fn
        self.interval_seconds = interval_seconds
        self._last_run = 0.0
        self.status_path = app.data / "gc-status.json"

    def disk(self) -> dict[str, Any]:
        return disk_status(self.app.project)

    def ensure_disk_capacity(self, action: str = "接新制作单") -> dict[str, Any]:
        info = self.disk()
        if info["lowDisk"]:
            # Try an immediate idle GC once before rejecting
            if time.time() - self._last_run > 60:
                self.run_now()
                info = self.disk()
            if info["lowDisk"]:
                raise ValueError(
                    f"无法{action}：{info['warning']}"
                )
        return info

    def run_now(self) -> dict[str, Any]:
        self._last_run = time.time()
        res = run_idle_gc(self.app)
        try:
            self.write(self.status_path, res)
        except OSError:
            pass
        return res

    def tick(self) -> None:
        now = time.time()
        if now - self._last_run < self.interval_seconds:
            return
        self.run_now()
