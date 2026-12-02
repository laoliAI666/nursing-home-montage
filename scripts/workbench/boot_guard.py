#!/usr/bin/env python3
"""Lightweight zero-dependency boot watchdog for server.py (stdlib only).

Used as systemd ExecStart (or local relaunch entrypoint) so a broken online upgrade
can NEVER permanently brick the service via systemd StartLimitBurst:
  1. Checks `.montage/updates/pending_boot.json`.
  2. If the new version failed to write `healthy: true` across 2 consecutive attempts,
     atomically restores the previous backup from `.montage/updates/backups/` and
     removes any newly added files before launching the recovered version.
  3. Forwards SIGTERM/SIGINT cleanly to the child `server.py`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
import uuid


HERE = Path(__file__).resolve().parent
MIN_HEALTHY_UPTIME = 12.0


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _copy_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.rb-{uuid.uuid4().hex[:8]}.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _parse_project(argv: list[str]) -> Path:
    for idx, arg in enumerate(argv):
        if arg == "--project" and idx + 1 < len(argv):
            return Path(argv[idx + 1]).resolve()
        if arg.startswith("--project="):
            return Path(arg.split("=", 1)[1]).resolve()
    env_root = os.environ.get("MONTAGE_PROJECT_ROOT")
    if env_root:
        return Path(env_root).resolve()
    return Path.cwd().resolve()


def _rollback_pending(project: Path, pending: dict) -> bool:
    backup_dir = Path(str(pending.get("backupDir") or ""))
    skill_dir = Path(str(pending.get("skillDir") or HERE.parents[1]))
    backup_files = backup_dir / "files"
    if not backup_files.is_dir() or not skill_dir.is_dir():
        return False
    for rel in pending.get("newlyAdded") or []:
        target = skill_dir / rel
        if target.is_file():
            try:
                target.unlink()
            except OSError:
                pass
    for src in backup_files.rglob("*"):
        if src.is_file():
            rel = src.relative_to(backup_files)
            _copy_atomic(src, skill_dir / rel)
    updates_root = project / ".montage" / "updates"
    _write_json(
        updates_root / "last_rollback.json",
        {
            "rolledBackAt": time.time(),
            "fromVersion": pending.get("toVersion", ""),
            "restoredVersion": pending.get("fromVersion", ""),
            "backupName": pending.get("backupName", ""),
            "attempts": pending.get("attempts", 0),
            "reason": "new_version_failed_health_boot",
        },
    )
    (updates_root / "pending_boot.json").unlink(missing_ok=True)
    return True


def _check_and_maybe_rollback(project: Path) -> bool:
    """Inspect pending_boot.json before launching server.py; return True if rolled back."""
    pending_path = project / ".montage" / "updates" / "pending_boot.json"
    if not pending_path.is_file():
        return False
    pending = _read_json(pending_path)
    if not pending or pending.get("healthy") is True:
        return False
    attempts = int(pending.get("attempts") or 0)
    max_attempts = max(1, int(pending.get("maxAttempts") or 2))
    if attempts >= max_attempts:
        print(
            f"[boot_guard] 升级版本 v{pending.get('toVersion', '?')} 连续 {attempts} 次未能健康启动，正在自动回滚至 v{pending.get('fromVersion', '?')}...",
            file=sys.stderr,
            flush=True,
        )
        ok = _rollback_pending(project, pending)
        print(
            "[boot_guard] 自动回滚完成，准备启动旧版本。" if ok else "[boot_guard] 警告：自动回滚未找到完整备份，请人工介入。",
            file=sys.stderr,
            flush=True,
        )
        return ok
    pending["attempts"] = attempts + 1
    pending["lastAttemptAt"] = time.time()
    _write_json(pending_path, pending)
    return False


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    project = _parse_project(args)
    server_script = str((HERE / "server.py").resolve())
    pending_path = project / ".montage" / "updates" / "pending_boot.json"

    stop_requested = False
    child_holder: list[subprocess.Popen | None] = [None]

    def _forward_signal(signum, _frame):
        nonlocal stop_requested
        stop_requested = True
        proc = child_holder[0]
        if proc is not None and proc.poll() is None:
            try:
                proc.send_signal(signum)
            except OSError:
                pass

    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _forward_signal)
    if hasattr(signal, "SIGINT"):
        signal.signal(signal.SIGINT, _forward_signal)

    # At most 3 iterations within one guard invocation (2 attempts of new version + 1 rolled-back launch)
    for _ in range(3):
        rolled_back = _check_and_maybe_rollback(project)
        started = time.monotonic()
        proc = subprocess.Popen([sys.executable, server_script, *args])
        child_holder[0] = proc
        code = proc.wait()
        child_holder[0] = None
        if stop_requested or code == 0:
            return code
        uptime = time.monotonic() - started
        pending = _read_json(pending_path) if pending_path.is_file() else {}
        if pending and not pending.get("healthy") and uptime < MIN_HEALTHY_UPTIME and not rolled_back:
            time.sleep(0.5)
            continue
        return code
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
