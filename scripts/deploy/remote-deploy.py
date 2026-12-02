#!/usr/bin/env python3
"""Safe zero-dependency remote deployment script for Linux server mode (stdlib only).

Designed to be invoked by GitHub Actions (or manually over SSH) after staging a
pure-runtime zip/tar.gz/directory onto the server:
  1. Validates package structure and runs full py_compile + read-only import smoke check.
  2. Queries loopback `/api/internal/blockers` using `.montage/workbench/server.json`
     so active paid video/TTS/digital-human tasks are NEVER interrupted (unless --force).
  3. Backs up live runtime files to `.montage/updates/backups/` and performs atomic
     file swap with SHA-256 verification (auto-restoring backup on any swap error).
  4. Writes `.montage/updates/pending_boot.json` so `boot_guard.py` automatically
     rolls back if the restarted service fails health boot twice.
  5. Restarts systemd service and verifies `/healthz` + live version + no rollback.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import py_compile
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from typing import Any


REQUIRED_ENTRIES = (
    "SKILL.md",
    "VERSION",
    "release.json",
    "preset.json",
    "scripts",
    "references",
    "modules",
    "assets",
)
FORBIDDEN_TOP_ENTRIES = (".git", ".montage")
MAX_BACKUPS = 5


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(256 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _copy_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.dep-{uuid.uuid4().hex[:8]}.tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _extract_source(source: Path, stage_dir: Path) -> Path:
    if source.is_dir():
        return source.resolve()
    if not source.is_file():
        raise RuntimeError(f"部署源不存在：{source}")

    extract_root = stage_dir / "extracted"
    extract_root.mkdir(parents=True, exist_ok=True)

    lower = source.name.lower()
    if lower.endswith(".zip"):
        with zipfile.ZipFile(source, "r") as zf:
            for member in zf.infolist():
                target = (extract_root / member.filename).resolve()
                if extract_root.resolve() not in target.parents and target != extract_root.resolve():
                    raise RuntimeError(f"检测到非法压缩包路径穿越：{member.filename}")
            zf.extractall(extract_root)
    elif lower.endswith((".tar.gz", ".tgz")):
        with tarfile.open(source, "r:gz") as tf:
            for member in tf.getmembers():
                target = (extract_root / member.name).resolve()
                if extract_root.resolve() not in target.parents and target != extract_root.resolve():
                    raise RuntimeError(f"检测到非法压缩包路径穿越：{member.name}")
            tf.extractall(extract_root)
    else:
        raise RuntimeError(f"不支持的部署包格式（仅支持目录、.zip、.tar.gz）：{source.name}")

    entries = [p for p in extract_root.iterdir() if p.name not in ("__MACOSX", ".DS_Store")]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0].resolve()
    return extract_root.resolve()


def _validate_candidate(candidate: Path) -> tuple[str, dict[str, Path]]:
    for forbidden in FORBIDDEN_TOP_ENTRIES:
        if (candidate / forbidden).exists():
            raise RuntimeError(f"部署包不得包含敏感/开发目录：{forbidden}")
    missing = [name for name in REQUIRED_ENTRIES if not (candidate / name).exists()]
    if missing:
        raise RuntimeError(f"部署包缺少核心运行文件/目录：{', '.join(missing)}")

    version = (candidate / "VERSION").read_text(encoding="utf-8").strip()
    release_meta = _read_json(candidate / "release.json")
    if not version or str(release_meta.get("version") or "").strip() != version:
        raise RuntimeError(f"VERSION({version}) 与 release.json({release_meta.get('version')}) 不一致")

    files: dict[str, Path] = {}
    for p in sorted(candidate.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(candidate)
        if any(part in (".git", "__pycache__", ".DS_Store") for part in rel.parts) or p.suffix == ".pyc":
            continue
        files[rel.as_posix()] = p
    if not files:
        raise RuntimeError("部署包为空")
    return version, files


def _preflight_candidate(candidate: Path) -> None:
    for pyf in sorted(candidate.rglob("*.py")):
        try:
            py_compile.compile(str(pyf), doraise=True)
        except py_compile.PyCompileError as exc:
            rel = pyf.relative_to(candidate).as_posix()
            raise RuntimeError(f"新版本语法预检失败（{rel}）：{exc.msg}") from None

    scripts_dir = candidate / "scripts"
    wb_dir = scripts_dir / "workbench"
    targets = [
        name
        for name, path in (
            ("project_config", scripts_dir / "project_config.py"),
            ("server", wb_dir / "server.py"),
            ("auth", wb_dir / "auth.py"),
            ("updater", wb_dir / "updater.py"),
        )
        if path.is_file()
    ]
    if targets:
        code = (
            "import sys; "
            f"sys.path.insert(0, {str(wb_dir)!r}); "
            f"sys.path.insert(0, {str(scripts_dir)!r}); "
            + "; ".join(f"__import__({m!r})" for m in targets)
        )
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, env=env)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip().splitlines()
            tail = err[-1] if err else f"exit={res.returncode}"
            raise RuntimeError(f"新版本核心模块导入预检失败：{tail}")


def _http_get_json(url: str, headers: dict[str, str] | None = None, timeout: float = 5.0) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        return resp.status, data if isinstance(data, dict) else {}


def _query_internal_blockers(project: Path, port: int) -> tuple[bool, list[dict[str, Any]], str]:
    """Return (service_reachable, blockers, live_version)."""
    server_info = _read_json(project / ".montage" / "workbench" / "server.json")
    token = str(server_info.get("internalToken") or "").strip()
    effective_port = int(server_info.get("port") or port or 8765)
    if not token:
        return False, [], ""
    try:
        code, data = _http_get_json(
            f"http://127.0.0.1:{effective_port}/api/internal/blockers",
            headers={"X-Workbench-Internal-Token": token},
            timeout=5.0,
        )
        if code == 200 and data.get("ok"):
            blockers = data.get("blockers")
            return True, blockers if isinstance(blockers, list) else [], str(data.get("version") or "")
    except (urllib.error.URLError, TimeoutError, OSError):
        return False, [], ""
    return False, [], ""


def _wait_or_reject_blockers(project: Path, port: int, wait_seconds: int, force: bool) -> None:
    if force:
        return
    deadline = time.monotonic() + max(0, wait_seconds)
    while True:
        reachable, blockers, _ = _query_internal_blockers(project, port)
        if not reachable or not blockers:
            return
        remaining = int(deadline - time.monotonic())
        if remaining <= 0:
            lines = ["检测到线上存在活跃任务，已安全中止部署（防止中断付费视频/配音/数字人任务）："]
            for b in blockers:
                kind = b.get("kind") or "活跃任务"
                title = b.get("title") or ""
                detail = b.get("detail") or ""
                lines.append(f"  - [{kind}] {title} {detail}".strip())
            lines.append("请等待任务完成后重试，或传入 --wait-seconds / --force。")
            print("\n".join(lines), file=sys.stderr)
            sys.exit(2)
        print(f"[deploy] 存在 {len(blockers)} 项活跃任务，等待中（剩余 {remaining}s）...", flush=True)
        time.sleep(min(5, remaining))


def _collect_live_files(skill_dir: Path) -> dict[str, Path]:
    result: dict[str, Path] = {}
    if not skill_dir.is_dir():
        return result
    for p in sorted(skill_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(skill_dir)
        if any(part in (".git", "__pycache__", ".DS_Store") for part in rel.parts) or p.suffix == ".pyc":
            continue
        result[rel.as_posix()] = p
    return result


def _restore_from_backup(backup_dir: Path, skill_dir: Path, newly_added: list[str]) -> None:
    backup_files = backup_dir / "files"
    for rel in newly_added:
        target = skill_dir / rel
        if target.is_file():
            try:
                target.unlink()
            except OSError:
                pass
    if backup_files.is_dir():
        for src in backup_files.rglob("*"):
            if src.is_file():
                rel = src.relative_to(backup_files)
                _copy_atomic(src, skill_dir / rel)


def _prune_old_backups(backups_root: Path, keep_name: str) -> None:
    if not backups_root.is_dir():
        return
    dirs = sorted(
        [d for d in backups_root.iterdir() if d.is_dir() and d.name.startswith("deploy-")],
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    for old in dirs[MAX_BACKUPS:]:
        if old.name == keep_name:
            continue
        shutil.rmtree(old, ignore_errors=True)


def _restart_and_verify(project: Path, service: str, port: int, expected_version: str, timeout: int) -> None:
    cmd = ["sudo", "-n", "systemctl", "restart", service] if os.geteuid() != 0 else ["systemctl", "restart", service]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f"重启服务失败（{' '.join(cmd)}）：{(res.stderr or res.stdout).strip()}")

    deadline = time.monotonic() + max(10, timeout)
    updates_root = project / ".montage" / "updates"
    pending_path = updates_root / "pending_boot.json"
    rollback_path = updates_root / "last_rollback.json"
    before_rb_mtime = rollback_path.stat().st_mtime if rollback_path.is_file() else 0.0

    last_err = ""
    while time.monotonic() < deadline:
        if rollback_path.is_file() and rollback_path.stat().st_mtime > before_rb_mtime:
            rb = _read_json(rollback_path)
            raise RuntimeError(f"新版本启动失败，boot_guard 已自动回滚至 v{rb.get('restoredVersion', '?')}")
        try:
            code, data = _http_get_json(f"http://127.0.0.1:{port}/healthz", timeout=3.0)
            if code == 200 and data.get("ok") is True:
                reachable, _, live_ver = _query_internal_blockers(project, port)
                if reachable and live_ver == expected_version and not pending_path.is_file():
                    return
                if not reachable and not pending_path.is_file():
                    # Healthy /healthz and boot watchdog cleared
                    return
                last_err = f"healthz ok, live_ver={live_ver}, pending={pending_path.is_file()}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = str(exc)
        time.sleep(1.0)

    raise RuntimeError(f"重启后 {timeout}s 内健康检查未通过：{last_err}")


def deploy(
    *,
    project: Path,
    source: Path,
    service: str = "montage-workbench",
    port: int = 8765,
    wait_seconds: int = 0,
    force: bool = False,
    no_restart: bool = False,
    health_timeout: int = 45,
) -> dict[str, Any]:
    project = project.resolve()
    skill_dir = project / ".agents" / "skills" / "nursing-home-montage"
    updates_root = project / ".montage" / "updates"
    backups_root = updates_root / "backups"
    pending_path = updates_root / "pending_boot.json"

    with tempfile.TemporaryDirectory(prefix="montage-deploy-") as tmp_str:
        stage_dir = Path(tmp_str)
        candidate = _extract_source(source, stage_dir)
        to_ver, candidate_files = _validate_candidate(candidate)
        _preflight_candidate(candidate)
        _wait_or_reject_blockers(project, port, wait_seconds=wait_seconds, force=force)

        from_ver = ""
        if (skill_dir / "VERSION").is_file():
            from_ver = (skill_dir / "VERSION").read_text(encoding="utf-8").strip()

        live_files = _collect_live_files(skill_dir)
        candidate_set = set(candidate_files.keys())
        live_set = set(live_files.keys())
        newly_added = sorted(candidate_set - live_set)
        obsolete = sorted(live_set - candidate_set)
        candidate_hashes = {rel: _sha256_file(path) for rel, path in candidate_files.items()}

        backup_name = f"deploy-{time.strftime('%Y%m%d-%H%M%S')}-v{from_ver or 'init'}-{uuid.uuid4().hex[:6]}"
        backup_dir = backups_root / backup_name
        backup_files_root = backup_dir / "files"
        backup_files_root.mkdir(parents=True, exist_ok=True)
        for rel, live_path in live_files.items():
            dst = backup_files_root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(live_path, dst)

        skill_dir.mkdir(parents=True, exist_ok=True)
        try:
            for rel, src in candidate_files.items():
                _copy_atomic(src, skill_dir / rel)
            for rel in obsolete:
                target = skill_dir / rel
                if target.is_file():
                    target.unlink()
            installed_ver = (skill_dir / "VERSION").read_text(encoding="utf-8").strip()
            if installed_ver != to_ver:
                raise RuntimeError(f"替换后 VERSION 不一致（期望 {to_ver}，实际 {installed_ver}）")
            for rel, expected_h in candidate_hashes.items():
                installed_path = skill_dir / rel
                if not installed_path.is_file() or _sha256_file(installed_path) != expected_h:
                    raise RuntimeError(f"替换后文件哈希校验失败：{rel}")
        except Exception as exc:
            _restore_from_backup(backup_dir, skill_dir, newly_added)
            raise RuntimeError(f"替换文件失败并已自动回滚：{exc}") from exc

        _write_json(
            pending_path,
            {
                "fromVersion": from_ver,
                "toVersion": to_ver,
                "backupName": backup_name,
                "backupDir": str(backup_dir),
                "skillDir": str(skill_dir),
                "newlyAdded": newly_added,
                "attempts": 0,
                "maxAttempts": 2,
                "healthy": False,
                "createdAt": time.time(),
                "source": "remote-deploy",
            },
        )
        _prune_old_backups(backups_root, keep_name=backup_name)

        if not no_restart:
            _restart_and_verify(project, service=service, port=port, expected_version=to_ver, timeout=health_timeout)

        return {
            "ok": True,
            "fromVersion": from_ver,
            "toVersion": to_ver,
            "fileCount": len(candidate_files),
            "newlyAdded": len(newly_added),
            "removed": len(obsolete),
            "backupName": backup_name,
            "restarted": not no_restart,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe remote deploy for Nursing Home Montage Workbench")
    parser.add_argument("--project", type=Path, default=Path("/srv/montage-project"))
    parser.add_argument("--source", type=Path, required=True, help="Path to staged runtime directory, .zip, or .tar.gz")
    parser.add_argument("--service", default="montage-workbench", help="systemd service name")
    parser.add_argument("--port", type=int, default=8765, help="Local workbench HTTP port")
    parser.add_argument("--wait-seconds", type=int, default=0, help="Wait up to N seconds if active tasks are running")
    parser.add_argument("--force", action="store_true", help="Ignore active task guard (emergency only)")
    parser.add_argument("--no-restart", action="store_true", help="Swap files & write pending_boot without restarting systemd")
    parser.add_argument("--health-timeout", type=int, default=45, help="Seconds to wait for /healthz after restart")
    args = parser.parse_args(argv)

    result = deploy(
        project=args.project,
        source=args.source,
        service=args.service,
        port=args.port,
        wait_seconds=args.wait_seconds,
        force=args.force,
        no_restart=args.no_restart,
        health_timeout=args.health_timeout,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
