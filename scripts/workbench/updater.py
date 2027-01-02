"""Workbench self-update engine: GitHub official Release check, active-task guard,
scheduled idle upgrade, atomic verified swap with rollback, and systemd/local restart.

Zero third-party dependencies (Python stdlib only).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import py_compile
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from typing import Any


DEFAULT_REPO = "laoliAI666/nursing-home-montage"
DEFAULT_API_BASE = "https://api.github.com"
SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
SUPPORTED_INTERVALS = (30, 60, 360, 1440)
SUPPORTED_ACCELERATION_MODES = ("auto", "mirror", "direct")
DEFAULT_MIN_SPEED_BPS = 50 * 1024
DEFAULT_SLOW_GRACE_SECONDS = 5.0
SUPPORTED_CONFIG_SCHEMA = 1
MAX_BACKUPS = 3
MAX_HISTORY = 15
REQUIRED_RELEASE_ENTRIES = (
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
DEFAULT_SETTINGS = {
    "autoCheck": True,
    "checkIntervalMinutes": 60,
    "ignoredVersion": "",
    "downloadAcceleration": "auto",
    "downloadMirrors": "",
}


def parse_semver(raw: Any) -> tuple[int, int, int] | None:
    if not raw:
        return None
    m = SEMVER_RE.fullmatch(str(raw).strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def is_newer_version(remote: str, local: str) -> bool:
    rv, lv = parse_semver(remote), parse_semver(local)
    if rv is None or lv is None:
        return False
    return rv > lv


def _parse_min_python(raw: Any) -> tuple[int, int] | None:
    if not raw:
        return None
    m = re.fullmatch(r"(\d+)\.(\d+)(?:\.\d+)?", str(raw).strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(256 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_sha256sums(text: str, filename: str) -> str | None:
    matches: list[str] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?(.+)", line)
        if not m:
            continue
        digest, name = m.group(1).lower(), m.group(2).strip()
        if name == filename or Path(name).name == filename:
            matches.append(digest)
    if len(matches) != 1:
        return None
    return matches[0]


def _format_size(num_bytes: int | None) -> str:
    if not num_bytes or num_bytes <= 0:
        return ""
    mb = num_bytes / (1024 * 1024)
    if mb >= 1:
        return f"{mb:.1f} MB"
    kb = num_bytes / 1024
    return f"{kb:.0f} KB"


def _format_speed(speed_bps: float | None) -> str:
    if not speed_bps or speed_bps <= 0:
        return ""
    mb = speed_bps / (1024 * 1024)
    if mb >= 1:
        return f"{mb:.1f} MB/s"
    kb = speed_bps / 1024
    return f"{max(1.0, kb):.0f} KB/s"


def _detect_restart_mode(deploy_mode: str) -> str:
    forced = str(os.environ.get("MONTAGE_UPDATE_RESTART_MODE") or "").strip().lower()
    if forced in ("systemd", "relaunch"):
        return forced
    if os.environ.get("INVOCATION_ID") or os.environ.get("NOTIFY_SOCKET"):
        return "systemd"
    return "systemd" if deploy_mode == "server" and sys.platform.startswith("linux") and os.getppid() == 1 else "relaunch"


_GITHUB_ASSET_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})


_DEFAULT_FALLBACK_MIRRORS = (
    "https://gh-proxy.com",
    "https://edgeone.gh-proxy.com",
    "https://gh-proxy.org",
)


class _SlowDownloadError(IOError):
    """Raised when an active download source stays below min_speed_bps and another source is available."""


def _normalize_mirror_list(raw: Any, *, strict: bool = True) -> list[str]:
    """Parse comma/newline-separated mirror URL prefixes and validate http(s) scheme + hostname."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = [str(x or "").strip() for x in raw]
    else:
        items = [part.strip() for part in re.split(r"[\s,]+", str(raw or "").strip()) if part.strip()]
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not item:
            continue
        cleaned = item.rstrip("/")
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            if strict:
                raise ValueError(f"无效的加速镜像地址「{item}」：必须以 https:// 或 http:// 开头并包含有效域名。")
            continue
        if cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
        if len(out) >= 5:
            break
    return out


def _env_mirror_list() -> list[str]:
    raw_mirrors = str(os.environ.get("MONTAGE_GITHUB_MIRROR") or "").strip()
    if not raw_mirrors:
        return []
    return _normalize_mirror_list(raw_mirrors, strict=False)


def _download_source_label(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").strip().lower()
    if not host:
        return "GitHub"
    if host in _GITHUB_ASSET_HOSTS:
        return "github.com"
    return host


def _resolve_min_speed_bps(override: int | None = None) -> int:
    if override is not None:
        return max(0, int(override))
    raw = str(os.environ.get("MONTAGE_UPDATE_MIN_SPEED_BPS") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return DEFAULT_MIN_SPEED_BPS


def _resolve_slow_grace_seconds(override: float | None = None) -> float:
    if override is not None:
        return max(0.5, float(override))
    raw = str(os.environ.get("MONTAGE_UPDATE_SLOW_GRACE_SEC") or "").strip()
    if raw:
        try:
            return max(0.5, float(raw))
        except ValueError:
            pass
    return DEFAULT_SLOW_GRACE_SECONDS


def _candidate_download_urls(
    url: str,
    *,
    custom_mirrors: list[str] | tuple[str, ...] | None = None,
    mirror_mode: str = "auto",
    include_default_fallbacks: bool = False,
) -> list[str]:
    """Return ordered download URLs for a GitHub release asset.

    Modes:
    - direct: official URL only.
    - mirror: custom mirrors -> MONTAGE_GITHUB_MIRROR -> built-in mirrors -> official URL.
    - auto (default):
      * If custom mirrors or MONTAGE_GITHUB_MIRROR are configured: configured mirrors first
        (plus built-in fallbacks when include_default_fallbacks=True), then official URL.
      * Otherwise: official URL first (with automatic slow-speed failover), then built-in mirrors.
    """
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname not in _GITHUB_ASSET_HOSTS:
        return [url]
    mode = str(mirror_mode or "auto").strip().lower()
    if mode not in SUPPORTED_ACCELERATION_MODES:
        mode = "auto"
    if mode == "direct":
        return [url]

    disable_defaults = str(os.environ.get("MONTAGE_DISABLE_DEFAULT_MIRRORS") or "").strip() == "1"
    custom_list = _normalize_mirror_list(custom_mirrors, strict=False) if custom_mirrors else []
    env_list = _env_mirror_list()

    def _dedup_prefixes(groups: list[list[str] | tuple[str, ...]]) -> list[str]:
        merged: list[str] = []
        seen_p: set[str] = set()
        for grp in groups:
            for p in grp:
                p_clean = str(p or "").strip().rstrip("/")
                if p_clean and p_clean not in seen_p:
                    seen_p.add(p_clean)
                    merged.append(p_clean)
        return merged

    if mode == "mirror":
        prefixes = _dedup_prefixes([custom_list, env_list, () if disable_defaults else _DEFAULT_FALLBACK_MIRRORS])
        return [*(f"{p}/{url}" for p in prefixes), url]

    if custom_list or env_list:
        groups: list[list[str] | tuple[str, ...]] = [custom_list, env_list]
        if include_default_fallbacks and not disable_defaults:
            groups.append(_DEFAULT_FALLBACK_MIRRORS)
        prefixes = _dedup_prefixes(groups)
        return [*(f"{p}/{url}" for p in prefixes), url]

    if disable_defaults:
        return [url]
    return [url, *(f"{prefix}/{url}" for prefix in _DEFAULT_FALLBACK_MIRRORS)]


def _apply_mirror(url: str) -> str:
    return _candidate_download_urls(url)[0]


def _verify_ed25519_signature(data_path: Path, sig_bytes: bytes, pubkey_pem: str) -> tuple[bool, str]:
    """Verify detached Ed25519 signature (raw 64-byte or base64) using OpenSSL or cryptography."""
    raw_sig = sig_bytes.strip()
    if len(raw_sig) != 64:
        try:
            decoded = base64.b64decode(raw_sig, validate=True)
            if len(decoded) == 64:
                raw_sig = decoded
        except Exception:
            pass
    if len(raw_sig) != 64:
        return False, "签名文件不是有效的 64 字节 Ed25519 签名。"

    # 1. Try cryptography if installed in current Python
    try:
        from cryptography.hazmat.primitives.serialization import load_pem_public_key
        pub = load_pem_public_key(pubkey_pem.encode("utf-8"))
        pub.verify(raw_sig, data_path.read_bytes())
        return True, "cryptography"
    except ImportError:
        pass
    except Exception as exc:
        return False, f"Ed25519 验签失败（{exc}）。"

    # 2. Fall back to system `openssl pkeyutl -verify -rawin`
    openssl = shutil.which("openssl")
    if not openssl:
        return False, "系统缺少 openssl 或 cryptography，无法执行 Ed25519 公钥验签。"
    with tempfile.TemporaryDirectory(prefix="montage-sig-") as td:
        pub_path = Path(td) / "pub.pem"
        sig_path = Path(td) / "data.sig"
        pub_path.write_text(pubkey_pem, encoding="utf-8")
        sig_path.write_bytes(raw_sig)
        r = subprocess.run(
            [openssl, "pkeyutl", "-verify", "-pubin", "-inkey", str(pub_path),
             "-rawin", "-in", str(data_path), "-sigfile", str(sig_path)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if r.returncode == 0:
            return True, "openssl"
        return False, f"Ed25519 验签失败（{(r.stderr or r.stdout).strip()[:200]}）。"


def _load_release_public_key(skill_dir: Path) -> str:
    env_val = str(os.environ.get("MONTAGE_RELEASE_PUBLIC_KEY") or "").strip()
    if env_val:
        if "BEGIN PUBLIC KEY" in env_val:
            return env_val
        p = Path(env_val).expanduser()
        if p.is_file():
            return p.read_text(encoding="utf-8")
    bundled = skill_dir / "RELEASE_PUBLIC_KEY.pem"
    if bundled.is_file():
        return bundled.read_text(encoding="utf-8")
    return ""


def _build_opener() -> urllib.request.OpenerDirector:
    proxy = str(os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or "").strip()
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()


class WorkbenchUpdater:
    """Manages release discovery, blocker checks, scheduled idle upgrades and atomic swaps."""

    def __init__(self, app, read_fn, write_fn):
        self.app = app
        self.read = read_fn
        self.write = write_fn
        self.lock = threading.RLock()
        self.settings_path = app.data / "update_settings.json"
        self.state_path = app.data / "update_state.json"
        self.updates_root = app.project / ".montage" / "updates"
        self.staging_root = self.updates_root / "staging"
        self.backups_root = self.updates_root / "backups"
        self.manifest_path = self.updates_root / "installed-manifest.json"
        self.pending_boot_path = self.updates_root / "pending_boot.json"
        self.smoke_failure_path = self.updates_root / "last-smoke-failure.json"
        self.server_ref = None  # attached by serve()

        # In-memory transient runtime state
        self._checking = False
        self._upgrading = False
        self._maintenance_lock = False
        self._phase = "idle"  # idle | downloading | backing_up | replacing | restarting | failed
        self._step = 0        # 0..4
        self._progress = 0    # 0..100
        self._message = ""
        self._error = ""
        self._error_code = ""
        self._smoke_diagnostic = ""
        self._last_smoke: dict[str, Any] | None = None
        self._dirty_files: list[str] = []
        self._target_version = ""
        self._download_info: dict[str, Any] | None = None
        self._active_download_source = ""
        self._scheduled = False
        self._scheduled_version = ""
        self._scheduled_by = ""
        self._scheduled_by_id = ""
        self._scheduled_at: float | None = None
        self._last_auto_tick_check = 0.0
        self._boot_time = time.time()

    def attach_server(self, http_server):
        self.server_ref = http_server

    # ---- Config & metadata helpers ----
    def repo_slug(self) -> str:
        return str(os.environ.get("MONTAGE_UPDATE_REPO") or DEFAULT_REPO).strip() or DEFAULT_REPO

    def api_base(self) -> str:
        return str(os.environ.get("MONTAGE_GITHUB_API_BASE") or DEFAULT_API_BASE).strip().rstrip("/") or DEFAULT_API_BASE

    def current_version(self) -> str:
        try:
            ver = (self.app.skill / "VERSION").read_text(encoding="utf-8").strip()
            if ver:
                return ver
        except OSError:
            pass
        try:
            rel = json.loads((self.app.skill / "release.json").read_text(encoding="utf-8"))
            return str(rel.get("version") or "0.0.0").strip()
        except Exception:
            return "0.0.0"

    def restart_mode(self) -> str:
        return _detect_restart_mode(getattr(self.app, "deploy_mode", "local"))

    def is_maintenance_locked(self) -> bool:
        with self.lock:
            return bool(self._maintenance_lock)

    def is_draining(self) -> bool:
        """True when upgrade is in progress or scheduled-on-idle (pause dispatching new queued jobs)."""
        with self.lock:
            return bool(self._upgrading or self._maintenance_lock or self._scheduled)

    def is_upgrading(self) -> bool:
        with self.lock:
            return bool(self._upgrading or self._maintenance_lock)

    # ---- Persisted Settings & State ----
    def load_settings(self) -> dict[str, Any]:
        raw = self.read(self.settings_path, {}) or {}
        if not isinstance(raw, dict):
            raw = {}
        interval = raw.get("checkIntervalMinutes", DEFAULT_SETTINGS["checkIntervalMinutes"])
        try:
            interval = int(interval)
        except (TypeError, ValueError):
            interval = 60
        if interval not in SUPPORTED_INTERVALS:
            interval = 60
        accel = str(raw.get("downloadAcceleration") or DEFAULT_SETTINGS["downloadAcceleration"]).strip().lower()
        if accel not in SUPPORTED_ACCELERATION_MODES:
            accel = "auto"
        mirrors_list = _normalize_mirror_list(raw.get("downloadMirrors") or "", strict=False)
        return {
            "autoCheck": bool(raw.get("autoCheck", True)),
            "checkIntervalMinutes": interval,
            "ignoredVersion": str(raw.get("ignoredVersion") or "").strip(),
            "downloadAcceleration": accel,
            "downloadMirrors": ",".join(mirrors_list),
        }

    def acceleration_info(self, settings: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = settings if isinstance(settings, dict) else self.load_settings()
        mode = str(cfg.get("downloadAcceleration") or "auto")
        custom = _normalize_mirror_list(cfg.get("downloadMirrors") or "", strict=False)
        env_mirrors = _env_mirror_list()
        sample_url = f"https://github.com/{self.repo_slug()}/releases/download/v0.0.0/SHA256SUMS"
        cands = _candidate_download_urls(
            sample_url,
            custom_mirrors=custom,
            mirror_mode=mode,
            include_default_fallbacks=True,
        )
        effective_sources: list[str] = []
        for c in cands:
            lbl = _download_source_label(c)
            if lbl not in effective_sources:
                effective_sources.append(lbl)
        return {
            "mode": mode,
            "customMirrors": custom,
            "envMirrors": env_mirrors,
            "defaultMirrors": list(_DEFAULT_FALLBACK_MIRRORS),
            "effectiveSources": effective_sources,
            "slowFailoverThresholdKbps": int(_resolve_min_speed_bps() // 1024),
        }

    def save_settings(self, patch: dict[str, Any], *, actor=None, ip: str = "") -> dict[str, Any]:
        if not isinstance(patch, dict):
            raise ValueError("更新配置格式不正确。")
        with self.lock:
            cur = self.load_settings()
            if "autoCheck" in patch:
                cur["autoCheck"] = bool(patch["autoCheck"])
            if "checkIntervalMinutes" in patch:
                try:
                    val = int(patch["checkIntervalMinutes"])
                except (TypeError, ValueError):
                    raise ValueError("自动检查频率无效。")
                if val not in SUPPORTED_INTERVALS:
                    raise ValueError("自动检查频率仅支持 30 分钟、1 小时、6 小时或每天一次。")
                cur["checkIntervalMinutes"] = val
            if "ignoredVersion" in patch:
                ign = str(patch.get("ignoredVersion") or "").strip().lstrip("v")
                if ign and parse_semver(ign) is None:
                    raise ValueError("忽略版本号格式不正确。")
                cur["ignoredVersion"] = ign
            if "downloadAcceleration" in patch:
                mode = str(patch.get("downloadAcceleration") or "").strip().lower()
                if mode not in SUPPORTED_ACCELERATION_MODES:
                    raise ValueError("下载加速模式仅支持智能加速（auto）、优先国内镜像（mirror）或仅直连（direct）。")
                cur["downloadAcceleration"] = mode
            if "downloadMirrors" in patch:
                raw_m = patch.get("downloadMirrors")
                mirrors = _normalize_mirror_list(raw_m, strict=True) if str(raw_m or "").strip() else []
                cur["downloadMirrors"] = ",".join(mirrors)
            self.write(self.settings_path, cur)
            if actor is not None and hasattr(self.app, "auth"):
                mode_cn = {"auto": "智能加速", "mirror": "优先国内镜像", "direct": "仅直连 GitHub"}.get(cur["downloadAcceleration"], cur["downloadAcceleration"])
                self.app.auth.log_audit(
                    actor,
                    action="system.update_settings",
                    resource_type="system",
                    summary=f"调整版本更新配置（自动检查：{'开启' if cur['autoCheck'] else '关闭'}，周期 {cur['checkIntervalMinutes']} 分钟，下载：{mode_cn}）",
                    detail=cur,
                    ip=ip,
                )
            return cur

    def load_state(self) -> dict[str, Any]:
        raw = self.read(self.state_path, {}) or {}
        if not isinstance(raw, dict):
            raw = {}
        return {
            "lastCheckedAt": raw.get("lastCheckedAt"),
            "etag": str(raw.get("etag") or ""),
            "latest": raw.get("latest") if isinstance(raw.get("latest"), dict) else None,
            "lastError": str(raw.get("lastError") or ""),
            "lastErrorCode": str(raw.get("lastErrorCode") or ""),
            "history": raw.get("history") if isinstance(raw.get("history"), list) else [],
        }

    def _save_state(self, data: dict[str, Any]):
        self.write(self.state_path, data)

    def _record_history(self, *, from_ver: str, to_ver: str, status: str, actor_name: str, backup_name: str = "", error: str = ""):
        st = self.load_state()
        hist = list(st.get("history") or [])
        hist.insert(0, {
            "id": uuid.uuid4().hex[:10],
            "fromVersion": from_ver,
            "toVersion": to_ver,
            "status": status,  # success | failed | rolled_back
            "at": time.time(),
            "actorName": actor_name or "系统自动",
            "backupName": backup_name,
            "error": error[:300] if error else "",
        })
        st["history"] = hist[:MAX_HISTORY]
        self._save_state(st)

    # ---- Active Task Blocker Detection ----
    def list_active_blockers(self, *, exclude_current_request: bool = False) -> list[dict[str, str]]:
        blockers: list[dict[str, str]] = []
        app = self.app
        with app.transaction():
            # 1. Video production queue & CLI tasks
            queue_items = (app.queue.data() or {}).get("items") or []
            tasks_list = app.tasks()
            tasks_by_id = {t.get("id"): t for t in tasks_list if isinstance(t, dict)}
            active_queue_by_task: dict[str, list[dict[str, Any]]] = {}
            for row in queue_items:
                if not row.get("settled") or row.get("status") in ("queued", "assigned", "running", "stopping"):
                    tid = str(row.get("taskId") or row.get("id") or "")
                    active_queue_by_task.setdefault(tid, []).append(row)

            seen_task_ids: set[str] = set()
            status_cn = {
                "queued": "排队等待中",
                "assigned": "已分配执行",
                "running": "视频制作中",
                "stopping": "正在停止",
                "completed": "等待结束确认",
            }
            for tid, rows in active_queue_by_task.items():
                seen_task_ids.add(tid)
                t = tasks_by_id.get(tid) or {}
                title = str(t.get("title") or f"制作任务 {tid[:8]}")
                first_status = str(rows[0].get("status") or "running")
                total_cnt = int(t.get("count") or len(rows))
                detail = f"{len(rows)}/{total_cnt} 条 · {status_cn.get(first_status, '运行中')}"
                blockers.append({
                    "kind": "制作任务",
                    "title": title,
                    "detail": detail,
                    "route": f"#task/{tid}" if tid in tasks_by_id else "#tasks",
                })

            for t in tasks_list:
                tid = str(t.get("id") or "")
                if tid in seen_task_ids:
                    continue
                if t.get("executor") == "cli" and t.get("status") in ("queued", "running", "stopping"):
                    blockers.append({
                        "kind": "制作任务",
                        "title": str(t.get("title") or f"制作任务 {tid[:8]}"),
                        "detail": "正在执行视频生成流程",
                        "route": f"#task/{tid}",
                    })
                    seen_task_ids.add(tid)

            if any(p.poll() is None for p in getattr(app, "processes", {}).values()) and not seen_task_ids:
                blockers.append({
                    "kind": "制作任务",
                    "title": "后台渲染子进程",
                    "detail": "仍有制作进程正在运行",
                    "route": "#tasks",
                })

            # 2. Institution AI material preparation
            if app.material_prep.active_any():
                inst_map = {}
                try:
                    inst_map = {x["id"]: x.get("name") or x["id"] for x in app.library.records()}
                except Exception:
                    pass
                raw_prep_jobs = app.material_prep.all_jobs() or []
                if isinstance(raw_prep_jobs, dict):
                    prep_entries = [(str(k), v) for k, v in raw_prep_jobs.items() if isinstance(v, dict)]
                elif isinstance(raw_prep_jobs, list):
                    prep_entries = [
                        (str(item.get("institutionId") or ""), item)
                        for item in raw_prep_jobs
                        if isinstance(item, dict) and item.get("institutionId")
                    ]
                else:
                    prep_entries = []
                added_prep = False
                for ident, info in prep_entries:
                    if app.material_prep.is_running(ident) or info.get("status") == "running":
                        total = int(info.get("total") or 0)
                        done = int(info.get("processed") or 0)
                        pct = f"（{int(done * 100 / total)}%）" if total > 0 else ""
                        inst_name = info.get("institutionName") or inst_map.get(ident, ident)
                        blockers.append({
                            "kind": "素材整理",
                            "title": f"{inst_name} · AI 素材识别",
                            "detail": f"已整理 {done}/{total} 条实拍素材{pct}" if total > 0 else "正在后台识别镜头内容",
                            "route": f"#institution/{ident}",
                        })
                        added_prep = True
                if not added_prep:
                    blockers.append({
                        "kind": "素材整理",
                        "title": "机构素材 AI 异步整理",
                        "detail": "正在分析视频画面与文字材料",
                        "route": "#library",
                    })

            # 2.5 Baidu Netdisk background imports
            if hasattr(app, "baidu_pan") and app.baidu_pan.active_any():
                added_bp = False
                for job in app.baidu_pan.all_jobs():
                    if job.get("status") in ("queued", "scanning", "downloading", "importing"):
                        inst_id = job.get("institutionId") or ""
                        inst_name = job.get("institutionName") or inst_id or "机构"
                        blockers.append({
                            "kind": "网盘导入",
                            "title": f"{inst_name} · 百度网盘拉取",
                            "detail": job.get("phaseText") or "正在从百度网盘拉取机构素材",
                            "route": f"#institution/{inst_id}" if inst_id else "#library",
                        })
                        added_bp = True
                if not added_bp:
                    blockers.append({
                        "kind": "网盘导入",
                        "title": "百度网盘素材拉取",
                        "detail": "正在后台从百度网盘下载机构素材",
                        "route": "#library",
                    })

            # 3. Multi-platform publishing (uploading / submitting)
            if app.publish.has_blocking_active():
                pub_added = False
                try:
                    for batch in app.publish.batches():
                        active_items = [
                            i for i in (batch.get("items") or [])
                            if i.get("status") in ("queued", "checking", "uploading", "validating", "submitting")
                        ]
                        if active_items:
                            plats = sorted({str(i.get("platformLabel") or i.get("platform") or "") for i in active_items if i.get("platformLabel") or i.get("platform")})
                            blockers.append({
                                "kind": "多平台发布",
                                "title": f"发布批次（{' / '.join(plats) if plats else '社媒分发'}）",
                                "detail": f"{len(active_items)} 条成品正在上传或提交发布",
                                "route": "#publish",
                            })
                            pub_added = True
                except Exception:
                    pass
                if not pub_added:
                    blockers.append({
                        "kind": "多平台发布",
                        "title": "多平台发布队列",
                        "detail": "正在上传视频或提交平台分发",
                        "route": "#publish",
                    })

            # 4. Voice cloning / training
            try:
                cfg = app.pc.load()
                people_cfg = cfg.get("people") or {}
                for ident in app.voice_training.training_ids(cfg):
                    if app.voice_training.active(ident):
                        name = people_cfg.get(ident, {}).get('name')
                        blockers.append({
                            "kind": "音色复刻",
                            "title": f"数字人「{name}」音色复刻" if name else "正在复刻数字人音色",
                            "detail": "正在上传录音样本并训练专属音色",
                            "route": "#people",
                        })
            except Exception:
                pass

            # 5. Task acceptance cleanup & product archive
            cleanup_tasks = [t for t in tasks_list if t.get("cleanupStatus") in ("queued", "running")]
            for t in cleanup_tasks:
                blockers.append({
                    "kind": "验收清理",
                    "title": str(t.get("title") or "任务中间文件清理"),
                    "detail": "正在归档成品并清理临时工程文件",
                    "route": f"#task/{t.get('id', '')}",
                })
            pending_archives = [j for j in (app.archive.pending() or []) if j.get("status") in ("queued", "running")]
            if pending_archives and not cleanup_tasks:
                blockers.append({
                    "kind": "成品归档",
                    "title": f"{len(pending_archives)} 项成品归档清理",
                    "detail": "正在打包并落盘最终成品文件",
                    "route": "#works",
                })

            # 6. Cover / video edit re-renders
            try:
                edits_root = app.edits.root
                if edits_root.is_dir():
                    for op_path in edits_root.glob("*/*/operation.json"):
                        op = self.read(op_path, {}) or {}
                        if op.get("status") == "running":
                            blockers.append({
                                "kind": "封面渲染",
                                "title": "成品封面首帧重新合成",
                                "detail": str(op.get("message") or "正在生成新版封面并更新视频首帧"),
                                "route": "#works",
                            })
            except Exception:
                pass

            # 7. Active HTTP write/upload requests (e.g. large material uploads)
            threshold = 1 if exclude_current_request else 0
            if getattr(app, "active_requests", 0) > threshold:
                blockers.append({
                    "kind": "文件上传",
                    "title": "正在上传素材或写入配置",
                    "detail": "当前有网页上传或保存请求正在执行，请等待片刻",
                    "route": "#library",
                })

        return blockers

    # ---- Git Dirty Tree Protection ----
    def check_git_dirty(self) -> list[str]:
        if str(os.environ.get("MONTAGE_UPDATE_SKIP_GIT_CHECK") or "").strip() == "1":
            return []
        skill_dir = self.app.skill
        if not (skill_dir / ".git").exists():
            return []
        try:
            proc = subprocess.run(
                ["git", "-C", str(skill_dir), "status", "--porcelain"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=8,
            )
            if proc.returncode != 0:
                return []
            lines = [ln.rstrip() for ln in proc.stdout.splitlines() if ln.strip()]
            return lines[:20]
        except Exception:
            return []

    # ---- GitHub Official Release Check ----
    def check_now(self, *, force: bool = False) -> dict[str, Any]:
        with self.lock:
            if self._checking:
                return self.full_status(include_blockers=False)
            self._checking = True

        try:
            st = self.load_state()
            repo = self.repo_slug()
            url = f"{self.api_base()}/repos/{repo}/releases/latest"
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": f"nursing-home-montage-workbench/{self.current_version()}",
            }
            token = str(os.environ.get("MONTAGE_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
            if not force and st.get("etag") and st.get("latest"):
                headers["If-None-Match"] = st["etag"]

            req = urllib.request.Request(url, headers=headers, method="GET")
            opener = _build_opener()
            now = time.time()

            try:
                with opener.open(req, timeout=12) as resp:
                    body_bytes = resp.read()
                    new_etag = resp.headers.get("ETag") or ""
                    payload = json.loads(body_bytes.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 304 and st.get("latest"):
                    st["lastCheckedAt"] = now
                    st["lastError"] = ""
                    st["lastErrorCode"] = ""
                    self._save_state(st)
                    return self.full_status(include_blockers=False)
                st["lastCheckedAt"] = now
                if exc.code == 404:
                    st["lastError"] = "仓库尚未发布正式版本 Release。"
                    st["lastErrorCode"] = "no_release"
                elif exc.code in (403, 429):
                    st["lastError"] = "GitHub 接口请求频率受限，请稍后再试。"
                    st["lastErrorCode"] = "rate_limit"
                else:
                    st["lastError"] = f"查询 GitHub 正式版本失败（HTTP {exc.code}）。"
                    st["lastErrorCode"] = f"http_{exc.code}"
                self._save_state(st)
                return self.full_status(include_blockers=False)
            except (TimeoutError, OSError, urllib.error.URLError) as exc:
                st["lastCheckedAt"] = now
                msg = str(getattr(exc, "reason", exc) or exc)
                if "timed out" in msg.lower():
                    st["lastError"] = "连接 GitHub 发布服务超时，请稍后重试。"
                    st["lastErrorCode"] = "timeout"
                else:
                    st["lastError"] = "暂时无法连接 GitHub 发布服务，请检查服务器网络。"
                    st["lastErrorCode"] = "network"
                self._save_state(st)
                return self.full_status(include_blockers=False)
            except (ValueError, json.JSONDecodeError):
                st["lastCheckedAt"] = now
                st["lastError"] = "GitHub 返回的版本信息格式异常。"
                st["lastErrorCode"] = "invalid_release"
                self._save_state(st)
                return self.full_status(include_blockers=False)

            # Validate official Release strictly per update.md
            if not isinstance(payload, dict) or payload.get("draft") is True or payload.get("prerelease") is True:
                st["lastCheckedAt"] = now
                st["lastError"] = "远程最新版本为草稿或预发布版，已忽略。"
                st["lastErrorCode"] = "invalid_release"
                self._save_state(st)
                return self.full_status(include_blockers=False)

            tag_name = str(payload.get("tag_name") or "").strip()
            if not TAG_RE.fullmatch(tag_name):
                st["lastCheckedAt"] = now
                st["lastError"] = f"远程版本号「{tag_name or '未知'}」不符合 vX.Y.Z 正式版规范。"
                st["lastErrorCode"] = "invalid_release"
                self._save_state(st)
                return self.full_status(include_blockers=False)

            remote_ver = tag_name[1:]
            expected_zip = f"nursing-home-montage-{tag_name}.zip"
            expected_code_zip = f"nursing-home-montage-{tag_name}-code.zip"
            assets = payload.get("assets") if isinstance(payload.get("assets"), list) else []
            zip_asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == expected_zip), None)
            code_zip_asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == expected_code_zip), None)
            sums_asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == "SHA256SUMS"), None)
            sig_asset = next((a for a in assets if isinstance(a, dict) and a.get("name") == "SHA256SUMS.sig"), None)

            if not zip_asset or not sums_asset or not zip_asset.get("browser_download_url") or not sums_asset.get("browser_download_url"):
                st["lastCheckedAt"] = now
                st["lastError"] = f"正式版 {tag_name} 缺少完整的发行包或 SHA256SUMS 校验文件。"
                st["lastErrorCode"] = "incomplete_release"
                self._save_state(st)
                return self.full_status(include_blockers=False)

            code_zip_url = str(code_zip_asset.get("browser_download_url") or "").strip() if isinstance(code_zip_asset, dict) else ""
            code_zip_size = int(code_zip_asset.get("size") or 0) if isinstance(code_zip_asset, dict) else 0

            st["lastCheckedAt"] = now
            st["etag"] = new_etag
            st["lastError"] = ""
            st["lastErrorCode"] = ""
            st["latest"] = {
                "version": remote_ver,
                "tag": tag_name,
                "name": str(payload.get("name") or tag_name).strip(),
                "body": str(payload.get("body") or "").strip()[:12000],
                "publishedAt": str(payload.get("published_at") or "").strip(),
                "htmlUrl": str(payload.get("html_url") or f"https://github.com/{repo}/releases/tag/{tag_name}").strip(),
                "zipName": expected_zip,
                "zipUrl": str(zip_asset.get("browser_download_url")).strip(),
                "zipSize": int(zip_asset.get("size") or 0),
                "zipSizeLabel": _format_size(int(zip_asset.get("size") or 0)),
                "codeZipName": expected_code_zip if code_zip_url else "",
                "codeZipUrl": code_zip_url,
                "codeZipSize": code_zip_size if code_zip_url else 0,
                "codeZipSizeLabel": _format_size(code_zip_size) if code_zip_url else "",
                "sumsUrl": str(sums_asset.get("browser_download_url")).strip(),
                "sigUrl": str(sig_asset.get("browser_download_url")).strip() if (sig_asset and sig_asset.get("browser_download_url")) else "",
            }
            self._save_state(st)
            return self.full_status(include_blockers=False)
        finally:
            with self.lock:
                self._checking = False

    def check_async(self, *, force: bool = False):
        with self.lock:
            if self._checking or self._upgrading:
                return
        threading.Thread(target=self.check_now, kwargs={"force": force}, daemon=True, name="workbench-update-check").start()

    # ---- Schedule & Cancel Idle Upgrade ----
    def schedule_upgrade(self, actor, *, ip: str = "") -> dict[str, Any]:
        with self.lock:
            if self._upgrading:
                raise ValueError("工作台已经在升级中。")
            st = self.load_state()
            latest = st.get("latest")
            cur_ver = self.current_version()
            if not latest or not is_newer_version(latest.get("version", ""), cur_ver):
                raise ValueError("当前没有可升级的新正式版本。")
            dirty = self.check_git_dirty()
            if dirty:
                self._dirty_files = dirty
                raise ValueError(f"检测到本地源码目录有 {len(dirty)} 处未提交的代码改动，为防止覆盖已阻止预约升级。")
            self._scheduled = True
            self._scheduled_version = str(latest["version"])
            self._scheduled_by = actor.display_name or actor.username
            self._scheduled_by_id = actor.user_id
            self._scheduled_at = time.time()
            self._error = ""
            self._error_code = ""
            self._dirty_files = []
            self._download_info = None
            if hasattr(self.app, "auth"):
                self.app.auth.log_audit(
                    actor,
                    action="system.upgrade_schedule",
                    resource_type="system",
                    summary=f"预约空闲后自动升级至 v{self._scheduled_version}",
                    ip=ip,
                )
        # If already idle right now, immediately kick off
        if not self.list_active_blockers(exclude_current_request=True):
            return self.start_upgrade(actor, ip=ip, from_schedule=True)
        return self.full_status(include_blockers=True, exclude_current_request=True)

    def cancel_schedule(self, actor, *, ip: str = "") -> dict[str, Any]:
        with self.lock:
            if self._maintenance_lock or self._upgrading:
                raise ValueError("升级已经开始执行，无法取消。")
            was = self._scheduled
            ver = self._scheduled_version
            self._scheduled = False
            self._scheduled_version = ""
            self._scheduled_by = ""
            self._scheduled_by_id = ""
            self._scheduled_at = None
            if was and actor is not None and hasattr(self.app, "auth"):
                self.app.auth.log_audit(
                    actor,
                    action="system.upgrade_cancel_schedule",
                    resource_type="system",
                    summary=f"取消预约自动升级（v{ver}）",
                    ip=ip,
                )
        return self.full_status(include_blockers=True, exclude_current_request=True)

    # ---- Trigger Immediate Upgrade ----
    def start_upgrade(self, actor, *, ip: str = "", from_schedule: bool = False, skip_smoke: bool = False) -> dict[str, Any]:
        with self.lock:
            if self._upgrading:
                return self.full_status(include_blockers=False)
            st = self.load_state()
            latest = st.get("latest")
            cur_ver = self.current_version()
            if not latest or not is_newer_version(latest.get("version", ""), cur_ver):
                raise ValueError("当前已是最新正式版，无需升级。")
            dirty = self.check_git_dirty()
            if dirty:
                self._dirty_files = dirty
                self._phase = "failed"
                self._error_code = "dirty_git"
                self._error = f"检测到安装目录存在 {len(dirty)} 个未提交的本地代码改动，为防止覆盖已阻止升级。"
                err = ValueError(self._error)
                err.code = "dirty_git"  # type: ignore[attr-defined]
                err.dirty_files = dirty  # type: ignore[attr-defined]
                raise err

            blockers = self.list_active_blockers(exclude_current_request=not from_schedule)
            if blockers:
                err = ValueError(f"当前有 {len(blockers)} 项任务正在运行，暂不允许立即升级。")
                err.code = "tasks_running"  # type: ignore[attr-defined]
                err.blockers = blockers  # type: ignore[attr-defined]
                raise err

            self._upgrading = True
            self._scheduled = False
            self._target_version = str(latest["version"])
            self._phase = "downloading"
            self._step = 1
            self._progress = 15
            self._message = f"正在下载正式发行包 v{self._target_version}…"
            self._error = ""
            self._error_code = ""
            self._smoke_diagnostic = ""
            self._dirty_files = []
            self._download_info = None

        actor_name = (getattr(actor, "display_name", "") or getattr(actor, "username", "") or self._scheduled_by or "系统")
        if actor is not None and hasattr(self.app, "auth"):
            self.app.auth.log_audit(
                actor,
                action="system.upgrade_start",
                resource_type="system",
                summary=f"{'预约触发' if from_schedule else '手动发起'}工作台升级：v{cur_ver} → v{self._target_version}",
                ip=ip,
            )

        threading.Thread(
            target=self._run_upgrade_worker,
            args=(cur_ver, dict(latest), actor_name),
            kwargs={"skip_smoke": bool(skip_smoke)},
            daemon=True,
            name="workbench-upgrade-worker",
        ).start()
        return self.full_status(include_blockers=False)

    # ---- Periodic Tick called from server.py pump() ----
    def tick(self):
        now = time.time()
        # 1. Auto-trigger scheduled upgrade once idle
        trigger_actor = None
        with self.lock:
            should_try_schedule = self._scheduled and not self._upgrading and not self._maintenance_lock
            sched_name = self._scheduled_by
            sched_uid = self._scheduled_by_id
        if should_try_schedule:
            blockers = self.list_active_blockers(exclude_current_request=False)
            if not blockers:
                class _ScheduledActor:
                    display_name = sched_name or "超级管理员"
                    username = sched_name or "super_admin"
                    user_id = sched_uid or ""
                    role_code = "super_admin"
                    is_super_admin = True
                try:
                    self.start_upgrade(_ScheduledActor(), from_schedule=True)
                except Exception as exc:
                    with self.lock:
                        self._scheduled = False
                        self._phase = "failed"
                        self._error = str(exc)
                        self._error_code = getattr(exc, "code", "schedule_failed")
                return

        # 2. Periodic background release check (wait 15s after boot so startup stays snappy)
        if now - self._boot_time < 15:
            return
        if now - self._last_auto_tick_check < 30:
            return
        self._last_auto_tick_check = now

        settings = self.load_settings()
        if not settings.get("autoCheck", True):
            return
        st = self.load_state()
        last_checked = st.get("lastCheckedAt")
        interval_sec = int(settings.get("checkIntervalMinutes", 60)) * 60
        if last_checked is None or (now - float(last_checked)) >= interval_sec:
            self.check_async(force=False)

    # ---- Upgrade Execution Worker (Phase 1 Download -> Phase 2 Lock & Backup -> Phase 3 Atomic Swap -> Phase 4 Restart) ----
    def _download_file(
        self,
        url: str,
        dest: Path,
        *,
        max_bytes: int = 300 * 1024 * 1024,
        expected_size: int = 0,
        progress_cb=None,
        max_retries: int = 2,
        chunk_timeout: int = 15,
        custom_mirrors: list[str] | tuple[str, ...] | None = None,
        mirror_mode: str | None = None,
        min_speed_bps: int | None = None,
        slow_grace_seconds: float | None = None,
        candidates_override: list[str] | None = None,
    ):
        if candidates_override is not None:
            candidates = list(candidates_override)
        else:
            settings = self.load_settings()
            eff_mode = mirror_mode if mirror_mode is not None else settings.get("downloadAcceleration", "auto")
            eff_custom = custom_mirrors if custom_mirrors is not None else _normalize_mirror_list(settings.get("downloadMirrors") or "", strict=False)
            candidates = _candidate_download_urls(
                url,
                custom_mirrors=eff_custom,
                mirror_mode=eff_mode,
                include_default_fallbacks=True,
            )

        min_speed = _resolve_min_speed_bps(min_speed_bps)
        grace_sec = _resolve_slow_grace_seconds(slow_grace_seconds)
        token = str(os.environ.get("MONTAGE_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
        opener = _build_opener()
        last_exc: Exception | None = None

        for idx, target_url in enumerate(candidates):
            has_fallback = idx < len(candidates) - 1
            host = urllib.parse.urlsplit(target_url).hostname or ""
            source_label = _download_source_label(target_url)
            with self.lock:
                self._active_download_source = source_label
            # When another mirror/source is waiting in line, fail fast on dead connections
            # and keep full retry allowance for the final source or resumed partial transfers.
            eff_timeout = min(chunk_timeout, 8) if has_fallback else chunk_timeout
            eff_retries = 1 if has_fallback else max(1, int(max_retries))

            for attempt in range(1, eff_retries + 1):
                existing = dest.stat().st_size if dest.is_file() else 0
                if existing > max_bytes:
                    dest.unlink(missing_ok=True)
                    existing = 0
                headers = {"User-Agent": f"nursing-home-montage-workbench/{self.current_version()}"}
                if token and host in ("api.github.com", "github.com"):
                    headers["Authorization"] = f"Bearer {token}"
                resumed = False
                if existing > 0:
                    headers["Range"] = f"bytes={existing}-"

                req = urllib.request.Request(target_url, headers=headers, method="GET")
                try:
                    with opener.open(req, timeout=eff_timeout) as resp:
                        status = getattr(resp, "status", None) or resp.getcode()
                        if status == 206 and existing > 0:
                            resumed = True
                            written = existing
                            file_mode = "ab"
                            cr = str(resp.headers.get("Content-Range") or "")
                            m_cr = re.search(r"/(\d+)$", cr)
                            if m_cr:
                                total_bytes = int(m_cr.group(1))
                            else:
                                cl = resp.headers.get("Content-Length")
                                total_bytes = (existing + int(cl)) if (cl and cl.isdigit()) else int(expected_size or 0)
                        else:
                            written = 0
                            file_mode = "wb"
                            cl = resp.headers.get("Content-Length")
                            total_bytes = int(cl) if (cl and cl.isdigit()) else int(expected_size or 0)

                        if total_bytes > max_bytes:
                            raise ValueError("下载的更新包体积异常过大，已中止。")

                        started_at = time.monotonic()
                        session_bytes = 0
                        last_emit = 0.0
                        # Only enforce slow-speed failover for meaningful payloads when a backup source exists
                        check_slow = bool(has_fallback and min_speed > 0 and (total_bytes == 0 or total_bytes >= 128 * 1024))
                        if progress_cb:
                            progress_cb(written, total_bytes, 0.0, attempt, resumed)

                        with dest.open(file_mode) as out:
                            while True:
                                chunk = resp.read(64 * 1024)
                                if not chunk:
                                    break
                                written += len(chunk)
                                session_bytes += len(chunk)
                                if written > max_bytes:
                                    raise ValueError("下载的更新包体积异常过大，已中止。")
                                out.write(chunk)
                                now_m = time.monotonic()
                                elapsed = max(0.05, now_m - started_at)
                                avg_speed = session_bytes / elapsed
                                if progress_cb:
                                    if (now_m - last_emit) >= 0.2 or (total_bytes > 0 and written >= total_bytes):
                                        progress_cb(written, total_bytes, avg_speed, attempt, resumed)
                                        last_emit = now_m
                                if check_slow and elapsed >= grace_sec and (total_bytes == 0 or written < total_bytes):
                                    if avg_speed < min_speed:
                                        raise _SlowDownloadError(
                                            f"下载源 {source_label} 速度过慢（{_format_speed(avg_speed)} < {_format_speed(min_speed)}），自动切换备用加速源"
                                        )

                        if total_bytes > 0 and written < total_bytes:
                            raise IOError(f"下载连接提前中断（已接收 {written}/{total_bytes} 字节）")
                        if progress_cb:
                            elapsed = max(0.05, time.monotonic() - started_at)
                            progress_cb(written, total_bytes or written, session_bytes / elapsed, attempt, resumed)
                        return
                except _SlowDownloadError as exc:
                    last_exc = exc
                    dest.unlink(missing_ok=True)
                    break
                except urllib.error.HTTPError as exc:
                    if exc.code == 416 and existing > 0:
                        dest.unlink(missing_ok=True)
                        last_exc = exc
                        continue
                    last_exc = exc
                    # 4xx from mirror -> switch to next source immediately
                    if 400 <= exc.code < 500 and exc.code not in (408, 429):
                        dest.unlink(missing_ok=True)
                        break
                    if attempt < eff_retries:
                        time.sleep(min(4.0, float(attempt)))
                except ValueError:
                    dest.unlink(missing_ok=True)
                    raise
                except Exception as exc:
                    last_exc = exc
                    if attempt < eff_retries:
                        time.sleep(min(4.0, float(attempt)))
            # Switching mirror/source: discard partial file to avoid cross-origin range mismatch
            dest.unlink(missing_ok=True)

        if last_exc is not None:
            raise last_exc
        raise RuntimeError("未能下载更新文件。")

    def _hydrate_reused_assets(self, candidate: Path, skill_dir: Path, expected_ver: str) -> tuple[bool, str]:
        """Populate omitted large static assets in a lightweight -code.zip by SHA-256 verification from local install."""
        meta_path = candidate / ".reuse-assets.json"
        if not meta_path.is_file():
            return True, ""
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, f"轻量更新包资源清单解析失败（{exc}）"
        finally:
            meta_path.unlink(missing_ok=True)

        if not isinstance(meta, dict) or meta.get("schema") != 1 or str(meta.get("version") or "").strip() != expected_ver:
            return False, "轻量更新包资源清单版本不匹配"
        reused = meta.get("reusedAssets")
        if not isinstance(reused, dict):
            return False, "轻量更新包资源清单格式无效"

        cand_root = candidate.resolve()
        skill_root = skill_dir.resolve()
        for rel_raw, spec in reused.items():
            rel = str(rel_raw or "").strip()
            if not rel or rel.startswith(("/", "\\")) or ".." in Path(rel).parts or not isinstance(spec, dict):
                return False, f"轻量更新包包含非法资源路径：{rel}"
            expected_sha = str(spec.get("sha256") or "").strip().lower()
            expected_bytes = int(spec.get("bytes") or 0)
            if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
                return False, f"轻量更新包资源哈希格式无效：{rel}"

            src = (skill_root / rel).resolve()
            dst = (cand_root / rel).resolve()
            if not src.is_relative_to(skill_root) or not dst.is_relative_to(cand_root):
                return False, f"轻量更新包资源路径越界：{rel}"
            if not src.is_file() or src.is_symlink():
                return False, f"本地缺少静态资源 {rel}"
            if expected_bytes > 0 and src.stat().st_size != expected_bytes:
                return False, f"本地静态资源大小已变更：{rel}"
            if _sha256_file(src) != expected_sha:
                return False, f"本地静态资源哈希已变更：{rel}"

            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                dst.unlink()
            try:
                os.link(src, dst)
            except OSError:
                shutil.copy2(src, dst)
        return True, ""

    def _validate_and_extract_zip(
        self,
        zip_path: Path,
        extract_dir: Path,
        expected_ver: str,
        *,
        reuse_source_dir: Path | None = None,
    ) -> tuple[Path, bool, str]:
        with zipfile.ZipFile(zip_path, "r") as zf:
            bad = zf.testzip()
            if bad:
                raise ValueError(f"更新压缩包损坏（{bad}），已中止升级。")
            infos = zf.infolist()
            if not infos:
                raise ValueError("更新压缩包为空，已中止升级。")
            top_dirs: set[str] = set()
            for info in infos:
                name = info.filename
                if name.startswith("/") or name.startswith("\\") or re.match(r"^[A-Za-z]:", name):
                    raise ValueError("更新包包含非法绝对路径，已拒绝解压。")
                parts = Path(name).parts
                if any(p == ".." for p in parts):
                    raise ValueError("更新包包含越界路径，已拒绝解压。")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    raise ValueError("更新包包含软链接文件，已拒绝解压。")
                if parts:
                    top_dirs.add(parts[0])
            if top_dirs != {"nursing-home-montage"}:
                raise ValueError("更新包根目录结构不符合 nursing-home-montage 规范。")

            extract_root = extract_dir.resolve()
            extract_root.mkdir(parents=True, exist_ok=True)
            for info in infos:
                target = (extract_root / info.filename).resolve()
                if not target.is_relative_to(extract_root):
                    raise ValueError("更新包解压路径越界，已拒绝。")
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst, length=256 * 1024)
                    perm = (info.external_attr >> 16) & 0o777
                    if perm & 0o111:
                        try:
                            target.chmod(perm)
                        except OSError:
                            pass

        candidate = extract_root / "nursing-home-montage"
        for forbidden in FORBIDDEN_TOP_ENTRIES:
            if (candidate / forbidden).exists():
                raise ValueError(f"更新包异常包含禁带目录 {forbidden}，已拒绝。")

        if (candidate / ".reuse-assets.json").is_file():
            if reuse_source_dir is None:
                return candidate, False, "缺少本地安装目录，无法复用轻量包静态资源"
            ok_reuse, reuse_reason = self._hydrate_reused_assets(candidate, reuse_source_dir, expected_ver)
            if not ok_reuse:
                return candidate, False, reuse_reason

        for req_name in REQUIRED_RELEASE_ENTRIES:
            if not (candidate / req_name).exists():
                raise ValueError(f"更新包缺少必要运行文件 {req_name}，已拒绝。")

        pkg_ver = (candidate / "VERSION").read_text(encoding="utf-8").strip()
        rel_doc = json.loads((candidate / "release.json").read_text(encoding="utf-8"))
        rel_ver = str(rel_doc.get("version") or "").strip()
        if pkg_ver != expected_ver or rel_ver != expected_ver:
            raise ValueError(f"更新包内部版本（{pkg_ver}/{rel_ver}）与目标版本 v{expected_ver} 不一致。")

        skill_md = (candidate / "SKILL.md").read_text(encoding="utf-8")
        if "name: nursing-home-montage" not in skill_md:
            raise ValueError("更新包 SKILL.md 标识校验失败。")

        min_py = _parse_min_python(rel_doc.get("minimum_python"))
        if min_py and sys.version_info[:2] < min_py:
            raise ValueError(f"新版本要求 Python {min_py[0]}.{min_py[1]}+，当前环境为 {sys.version_info[0]}.{sys.version_info[1]}，无法升级。")

        cfg_schema = rel_doc.get("config_schema")
        if cfg_schema != SUPPORTED_CONFIG_SCHEMA:
            raise ValueError(f"新版本配置架构（schema {cfg_schema}）暂不支持自动迁移，已保留原版本。")

        return candidate, True, ""

    def _collect_relative_files(self, root: Path) -> dict[str, Path]:
        out: dict[str, Path] = {}
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root)
            if any(part in (".git", "__pycache__", ".DS_Store") for part in rel.parts) or p.suffix == ".pyc":
                continue
            out[rel.as_posix()] = p
        return out

    def _collect_existing_runtime_files(self, skill_dir: Path) -> list[str]:
        manifest = self.read(self.manifest_path, {}) or {}
        if isinstance(manifest.get("files"), list) and manifest["files"]:
            return [str(x) for x in manifest["files"] if (skill_dir / x).is_file()]
        try:
            return [p.relative_to(skill_dir).as_posix() for p in self.app.pc.runtime_files(skill_dir)]
        except Exception:
            return list(self._collect_relative_files(skill_dir).keys())

    def _prune_old_backups(self):
        if not self.backups_root.is_dir():
            return
        dirs = sorted([d for d in self.backups_root.iterdir() if d.is_dir()], key=lambda d: d.stat().st_mtime, reverse=True)
        for old in dirs[MAX_BACKUPS:]:
            shutil.rmtree(old, ignore_errors=True)

    def _copy_file_atomic(self, src: Path, dst: Path):
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.name}.upd-{uuid.uuid4().hex[:8]}.tmp")
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _restore_from_backup(self, backup_dir: Path, skill_dir: Path, newly_added: list[str]):
        for rel in newly_added:
            p = skill_dir / rel
            if p.is_file():
                try:
                    p.unlink()
                except OSError:
                    pass
        backup_files_dir = backup_dir / "files"
        if backup_files_dir.is_dir():
            for src in backup_files_dir.rglob("*"):
                if src.is_file():
                    rel = src.relative_to(backup_files_dir)
                    self._copy_file_atomic(src, skill_dir / rel)

    def _fail_upgrade(self, from_ver: str, to_ver: str, actor_name: str, message: str, code: str, backup_name: str = "", rolled_back: bool = False):
        with self.lock:
            self._upgrading = False
            self._maintenance_lock = False
            self._phase = "failed"
            self._error = message
            self._error_code = code
            self._message = message
            self._download_info = None
        self._record_history(
            from_ver=from_ver,
            to_ver=to_ver,
            status="rolled_back" if rolled_back else "failed",
            actor_name=actor_name,
            backup_name=backup_name,
            error=message,
        )

    def mark_boot_healthy(self) -> None:
        """Called by server.py once listening & initialized; clears pending rollback watchdog."""
        if not self.pending_boot_path.is_file():
            return
        try:
            pending = self.read(self.pending_boot_path, {}) or {}
            if isinstance(pending, dict) and pending.get("toVersion"):
                pending["healthy"] = True
                pending["healthyAt"] = time.time()
                self.write(self.pending_boot_path, pending)
            self.pending_boot_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _preflight_candidate(self, candidate: Path) -> None:
        """Compile every .py file and run a read-only import smoke check before replacing live files."""
        py_files = sorted(candidate.rglob("*.py"))
        for pyf in py_files:
            try:
                py_compile.compile(str(pyf), doraise=True)
            except py_compile.PyCompileError as exc:
                rel = pyf.relative_to(candidate).as_posix()
                raise RuntimeError(f"新版本源码语法预检失败（{rel}）：{exc.msg}") from None

        # Read-only import smoke test for core entrypoints in an isolated subprocess
        scripts_dir = candidate / "scripts"
        wb_dir = scripts_dir / "workbench"
        check_targets = []
        if (scripts_dir / "project_config.py").is_file():
            check_targets.append("project_config")
        if (wb_dir / "server.py").is_file():
            check_targets.append("server")
        if (wb_dir / "auth.py").is_file():
            check_targets.append("auth")
        if (wb_dir / "updater.py").is_file():
            check_targets.append("updater")
        if not check_targets:
            return
        probe = (
            "import importlib, sys\n"
            "for mod in sys.argv[1:]:\n"
            "    importlib.import_module(mod)\n"
        )
        env = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join([str(wb_dir), str(scripts_dir)]),
        }
        res = subprocess.run(
            [sys.executable, "-S", "-c", "import site; " + probe, *check_targets],
            env=env,
            capture_output=True,
            text=True,
            timeout=25,
        )
        if res.returncode != 0:
            err_tail = (res.stderr or res.stdout).strip().splitlines()
            msg = err_tail[-1] if err_tail else f"exit={res.returncode}"
            raise RuntimeError(f"新版本模块导入预检失败，已中止覆盖：{msg[:240]}")

    def run_runtime_smoke(self, target_dir: Path | None = None, *, strict: bool = False, browser_timeout: float = 20.0) -> dict[str, Any]:
        """Run zero-cost synthetic runtime smoke probe on target_dir (defaults to current installed skill)."""
        target = Path(target_dir or self.app.skill).resolve()
        smoke_script = target / "scripts" / "runtime_smoke.py"
        if not smoke_script.is_file():
            return {
                "ok": True,
                "skipped": True,
                "severity": "ok",
                "summary": "该版本未内置渲染冒烟探针，已跳过",
                "checks": [],
                "diagnosticText": "",
            }
        cmd = [
            sys.executable,
            str(smoke_script),
            "--skill",
            str(target),
            "--project",
            str(self.app.project),
            "--browser-timeout",
            str(browser_timeout),
            "--json",
        ]
        if strict:
            cmd.append("--strict")
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(45.0, browser_timeout + 30.0),
            )
        except subprocess.TimeoutExpired:
            payload = {
                "ok": False,
                "severity": "error",
                "version": (target / "VERSION").read_text(encoding="utf-8").strip() if (target / "VERSION").is_file() else "",
                "checkedAt": time.time(),
                "summary": "本机渲染环境自检整体超时，已中止切换",
                "failedReasonCode": "smoke_timeout",
                "failedStep": "整体自检",
                "checks": [],
                "diagnosticText": f"本机渲染环境自检整体超过 {int(max(45.0, browser_timeout + 30.0))} 秒未返回。",
            }
            with self.lock:
                self._last_smoke = payload
            return payload

        raw = (res.stdout or "").strip()
        parsed: dict[str, Any] | None = None
        if raw:
            try:
                parsed = json.loads(raw[raw.index("{"):])
            except Exception:
                parsed = None
        if not isinstance(parsed, dict):
            err_tail = ((res.stderr or res.stdout or "").strip().splitlines() or [f"exit={res.returncode}"])[-1]
            parsed = {
                "ok": False,
                "severity": "error",
                "checkedAt": time.time(),
                "summary": f"本机渲染环境自检异常退出：{err_tail[:220]}",
                "failedReasonCode": "smoke_crash",
                "failedStep": "自检启动",
                "checks": [],
                "diagnosticText": (res.stderr or res.stdout or f"exit={res.returncode}")[-1200:],
            }
        with self.lock:
            self._last_smoke = parsed
        return parsed

    def _run_upgrade_worker(self, from_ver: str, latest: dict[str, Any], actor_name: str, *, skip_smoke: bool = False):
        to_ver = str(latest["version"])
        stage_dir = self.staging_root / f"v{to_ver}-{uuid.uuid4().hex[:8]}"
        backup_dir: Path | None = None
        backup_name = ""
        newly_added: list[str] = []
        skill_dir = self.app.skill

        try:
            stage_dir.mkdir(parents=True, exist_ok=True)

            # ---- Phase 1: Download & Verify (non-destructive) ----
            full_zip_name = str(latest["zipName"])
            full_zip_url = str(latest["zipUrl"])
            full_zip_size = int(latest.get("zipSize") or 0)
            code_zip_name = str(latest.get("codeZipName") or "").strip()
            code_zip_url = str(latest.get("codeZipUrl") or "").strip()
            code_zip_size = int(latest.get("codeZipSize") or 0)
            sums_path = stage_dir / "SHA256SUMS"
            self._download_file(str(latest["sumsUrl"]), sums_path, max_bytes=1024 * 1024)

            # Optional / enforced Ed25519 signature verification on SHA256SUMS
            pubkey_pem = _load_release_public_key(skill_dir)
            sig_url = str(latest.get("sigUrl") or "").strip()
            require_sig = str(os.environ.get("MONTAGE_REQUIRE_RELEASE_SIG") or "").strip() == "1"
            if require_sig and (not pubkey_pem or not sig_url):
                self._fail_upgrade(from_ver, to_ver, actor_name, "已开启强制公钥验签，但缺少发布公钥或 SHA256SUMS.sig 签名文件。", "signature_missing")
                return
            if pubkey_pem and sig_url:
                sig_path = stage_dir / "SHA256SUMS.sig"
                self._download_file(sig_url, sig_path, max_bytes=16 * 1024)
                ok_sig, sig_detail = _verify_ed25519_signature(sums_path, sig_path.read_bytes(), pubkey_pem)
                if not ok_sig:
                    self._fail_upgrade(from_ver, to_ver, actor_name, f"更新包 Ed25519 公钥验签失败（{sig_detail}），已中止升级。", "signature_invalid")
                    return

            sums_text = sums_path.read_text(encoding="utf-8")
            full_expected_sha = _parse_sha256sums(sums_text, full_zip_name)
            if not full_expected_sha:
                self._fail_upgrade(from_ver, to_ver, actor_name, "SHA256SUMS 校验文件缺少唯一匹配的哈希值，已中止升级。", "checksum_invalid")
                return

            force_full = str(os.environ.get("MONTAGE_UPDATE_FORCE_FULL") or "").strip() == "1"
            code_expected_sha = _parse_sha256sums(sums_text, code_zip_name) if (code_zip_name and code_zip_url and not force_full) else None

            def _make_progress_cb(pkg_kind: str, pkg_name: str, fallback_total: int):
                kind_label = "轻量代码包" if pkg_kind == "code" else "完整发行包"

                def _cb(written: int, total: int, speed_bps: float, attempt: int, resumed: bool):
                    eff_total = total or fallback_total
                    ratio = min(1.0, written / float(eff_total)) if eff_total > 0 else 0.0
                    pct = 15 + int(round(ratio * 25))  # 15% -> 40% during download
                    parts = [_format_size(written) or f"{written} B"]
                    if eff_total > 0:
                        parts[0] = f"{parts[0]} / {_format_size(eff_total)}"
                    spd = _format_speed(speed_bps)
                    if spd:
                        parts.append(spd)
                    if attempt > 1:
                        parts.append(f"断点续传第 {attempt} 次" if resumed else f"第 {attempt} 次重试")
                    with self.lock:
                        src_host = self._active_download_source
                        msg_parts = ([f"经 {src_host}", *parts] if src_host else parts)
                        self._progress = max(self._progress, min(40, pct)) if pkg_kind == "code" else min(40, pct)
                        self._download_info = {
                            "packageKind": pkg_kind,
                            "packageName": pkg_name,
                            "sourceHost": src_host,
                            "downloadedBytes": written,
                            "totalBytes": eff_total,
                            "speedBps": int(round(speed_bps)),
                            "attempt": attempt,
                            "resumed": resumed,
                        }
                        self._message = f"正在下载{kind_label} {pkg_name}（{' · '.join(msg_parts)}）"

                return _cb

            candidate: Path | None = None
            if code_expected_sha:
                code_zip_path = stage_dir / code_zip_name
                with self.lock:
                    self._progress = 16
                    self._message = f"正在下载轻量代码包 {code_zip_name}…"
                self._download_file(
                    code_zip_url,
                    code_zip_path,
                    expected_size=code_zip_size,
                    progress_cb=_make_progress_cb("code", code_zip_name, code_zip_size),
                )
                actual_code_sha = _sha256_file(code_zip_path)
                if actual_code_sha != code_expected_sha:
                    self._fail_upgrade(from_ver, to_ver, actor_name, f"轻量更新包 {code_zip_name} SHA-256 校验不一致，原版本 v{from_ver} 未受影响。", "checksum_mismatch")
                    return
                code_extract_dir = stage_dir / "extracted-code"
                cand_try, reuse_ok, reuse_reason = self._validate_and_extract_zip(
                    code_zip_path,
                    code_extract_dir,
                    to_ver,
                    reuse_source_dir=skill_dir,
                )
                if reuse_ok:
                    candidate = cand_try
                else:
                    shutil.rmtree(code_extract_dir, ignore_errors=True)
                    with self.lock:
                        self._progress = 18
                        self._message = f"{reuse_reason}，正在自动回退下载完整发行包 {full_zip_name}…"

            if candidate is None:
                zip_path = stage_dir / full_zip_name
                with self.lock:
                    self._progress = 18
                    self._message = f"正在下载完整发行包 {full_zip_name} 并校验 SHA-256…"
                self._download_file(
                    full_zip_url,
                    zip_path,
                    expected_size=full_zip_size,
                    progress_cb=_make_progress_cb("full", full_zip_name, full_zip_size),
                )
                actual_sha = _sha256_file(zip_path)
                if actual_sha != full_expected_sha:
                    self._fail_upgrade(from_ver, to_ver, actor_name, f"更新包 {full_zip_name} SHA-256 校验不一致，原版本 v{from_ver} 未受影响。", "checksum_mismatch")
                    return
                candidate, _, _ = self._validate_and_extract_zip(zip_path, stage_dir / "extracted", to_ver)

            with self.lock:
                self._download_info = None
                self._progress = 42
                self._message = "正在对新版本执行语法与只读导入预检…"
            try:
                self._preflight_candidate(candidate)
            except Exception as pre_exc:
                self._fail_upgrade(from_ver, to_ver, actor_name, str(pre_exc), "preflight_failed")
                return

            if not skip_smoke and str(os.environ.get("MONTAGE_UPDATE_SKIP_SMOKE") or "").strip() != "1":
                if (candidate / "scripts" / "runtime_smoke.py").is_file():
                    with self.lock:
                        self._progress = 46
                        self._message = "正在验证新版本本机渲染环境（约 5 秒，不消耗额度）…"
                    smoke = self.run_runtime_smoke(candidate, strict=False, browser_timeout=20.0)
                    if not smoke.get("ok"):
                        diag_text = str(smoke.get("diagnosticText") or "")
                        self.updates_root.mkdir(parents=True, exist_ok=True)
                        try:
                            self.write(self.smoke_failure_path, {
                                "fromVersion": from_ver,
                                "toVersion": to_ver,
                                "at": time.time(),
                                "smoke": smoke,
                            })
                        except OSError:
                            pass
                        with self.lock:
                            self._smoke_diagnostic = diag_text
                        reason = str(smoke.get("summary") or "本机渲染环境自检未通过")
                        self._fail_upgrade(
                            from_ver,
                            to_ver,
                            actor_name,
                            f"切换前本机试渲染未通过（{reason}）。为不影响正常制作视频，已自动取消更新并保留当前可用版本 v{from_ver}。",
                            "smoke_failed",
                        )
                        return

            candidate_files = self._collect_relative_files(candidate)
            candidate_hashes = {rel: _sha256_file(p) for rel, p in candidate_files.items()}

            # ---- Phase 2: Maintenance Lock + Secondary Blocker Check + Backup ----
            with self.lock:
                self._phase = "backing_up"
                self._step = 2
                self._progress = 50
                self._message = "正在锁定新任务并备份当前版本…"

            with self.app.lifecycle:
                with self.lock:
                    self._maintenance_lock = True
                blockers = self.list_active_blockers(exclude_current_request=False)
                if blockers:
                    names = "、".join(b["title"] for b in blockers[:2])
                    self._fail_upgrade(
                        from_ver, to_ver, actor_name,
                        f"下载期间检测到新的运行中任务（{names}），已中止切换并解除锁定。",
                        "tasks_running_during_swap",
                    )
                    return

            dirty = self.check_git_dirty()
            if dirty:
                with self.lock:
                    self._dirty_files = dirty
                self._fail_upgrade(
                    from_ver, to_ver, actor_name,
                    f"检测到本地源码目录存在 {len(dirty)} 处未提交改动，已中止覆盖。",
                    "dirty_git",
                )
                return

            ts_tag = time.strftime("%Y%m%d-%H%M%S", time.localtime())
            backup_name = f"v{from_ver}-{ts_tag}-{uuid.uuid4().hex[:6]}"
            backup_dir = self.backups_root / backup_name
            backup_files_root = backup_dir / "files"
            existing_rels = self._collect_existing_runtime_files(skill_dir)
            for rel in existing_rels:
                src = skill_dir / rel
                if src.is_file():
                    dst = backup_files_root / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
            self.write(backup_dir / "meta.json", {
                "version": from_ver,
                "targetVersion": to_ver,
                "createdAt": time.time(),
                "fileCount": len(existing_rels),
                "skillDir": str(skill_dir),
            })
            self._prune_old_backups()

            # ---- Phase 3: Atomic Replacement + Post-Verification ----
            with self.lock:
                self._phase = "replacing"
                self._step = 3
                self._progress = 75
                self._message = "正在原子替换运行文件并逐文件校验哈希…"

            existing_set = set(existing_rels)
            candidate_set = set(candidate_files.keys())
            newly_added = sorted(candidate_set - existing_set)
            obsolete = sorted(existing_set - candidate_set)

            try:
                for rel, src in candidate_files.items():
                    dst = skill_dir / rel
                    if dst.is_file() and not dst.is_symlink():
                        try:
                            if dst.stat().st_size == src.stat().st_size and _sha256_file(dst) == candidate_hashes[rel]:
                                continue
                        except OSError:
                            pass
                    self._copy_file_atomic(src, dst)
                for rel in obsolete:
                    target = skill_dir / rel
                    if target.is_file():
                        target.unlink()
                # Post-verify every single installed file hash & VERSION
                installed_ver = (skill_dir / "VERSION").read_text(encoding="utf-8").strip()
                if installed_ver != to_ver:
                    raise RuntimeError(f"替换后版本回读不一致（期望 {to_ver}，实际 {installed_ver}）")
                for rel, expected_h in candidate_hashes.items():
                    installed_path = skill_dir / rel
                    if not installed_path.is_file() or _sha256_file(installed_path) != expected_h:
                        raise RuntimeError(f"文件校验失败：{rel}")
            except Exception as swap_exc:
                # Automatic rollback!
                try:
                    self._restore_from_backup(backup_dir, skill_dir, newly_added)
                    restored_ver = (skill_dir / "VERSION").read_text(encoding="utf-8").strip()
                    rb_msg = f"替换文件失败（{swap_exc}），已自动回滚至原版本 v{restored_ver}。"
                except Exception as rb_exc:
                    rb_msg = f"替换失败且自动回滚异常（{rb_exc}），旧版本备份保留在：{backup_dir}"
                self._fail_upgrade(from_ver, to_ver, actor_name, rb_msg, "swap_rollback", backup_name=backup_name, rolled_back=True)
                return

            # Persist installed manifest & success history
            self.write(self.manifest_path, {
                "version": to_ver,
                "installedAt": time.time(),
                "files": sorted(candidate_set),
                "backupName": backup_name,
            })
            # Write pending boot sentinel so boot_guard.py auto-rolls back if new version fails to start twice
            self.write(self.pending_boot_path, {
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
            })
            self._record_history(
                from_ver=from_ver,
                to_ver=to_ver,
                status="success",
                actor_name=actor_name,
                backup_name=backup_name,
            )

            # ---- Phase 4: Graceful Restart ----
            with self.lock:
                self._phase = "restarting"
                self._step = 4
                self._progress = 96
                mode = self.restart_mode()
                self._message = (
                    "文件校验通过，正在优雅重启工作台（systemd 约 3 秒自动拉起）…"
                    if mode == "systemd"
                    else "文件校验通过，正在自动重启工作台服务…"
                )

            if str(os.environ.get("MONTAGE_UPDATE_NO_RESTART") or "").strip() == "1":
                with self.lock:
                    self._upgrading = False
                    self._maintenance_lock = False
                    self._phase = "idle"
                    self._step = 0
                    self._progress = 100
                    self._message = f"已升级至 v{to_ver}"
                return

            # Brief grace period so polling clients receive step 4 ("restarting") before socket closes
            time.sleep(0.8)
            self._trigger_process_restart()
        except Exception as exc:
            self._fail_upgrade(from_ver, to_ver, actor_name, f"升级过程出现异常：{exc}", "upgrade_error", backup_name=backup_name)
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

    def _trigger_process_restart(self):
        mode = self.restart_mode()
        if mode != "systemd":
            self._spawn_relaunch_helper()
        with self.app.lifecycle:
            self.app.exiting = True
        if self.server_ref is not None:
            threading.Thread(target=self.server_ref.shutdown, daemon=True, name="workbench-restart-shutdown").start()

    def _spawn_relaunch_helper(self):
        """Spawn a detached helper process that waits for old PID & service.lock, then launches new server.py."""
        old_pid = os.getpid()
        project_dir = str(self.app.project)
        guard_script = (self.app.skill / "scripts" / "workbench" / "boot_guard.py").resolve()
        entry_script = str(guard_script if guard_script.is_file() else (self.app.skill / "scripts" / "workbench" / "server.py").resolve())
        # Filter out one-shot flags like --open-page when relaunching
        raw_argv = list(sys.argv[1:])
        cleaned_argv: list[str] = []
        skip_next = False
        for arg in raw_argv:
            if skip_next:
                skip_next = False
                continue
            if arg == "--open-page":
                continue
            cleaned_argv.append(arg)
        # Ensure --project is explicitly passed
        if "--project" not in cleaned_argv:
            cleaned_argv = ["--project", project_dir, *cleaned_argv]

        cmd = [sys.executable, entry_script, *cleaned_argv]

        log_path = str(self.app.data / "server.log")
        lock_path = str(self.app.data / "service.lock")
        helper_code = (
            "import os, sys, time, json, subprocess\n"
            "old_pid, lock_path, log_path, cwd, cmd = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4], json.loads(sys.argv[5])\n"
            "def pid_alive(pid):\n"
            "    try:\n"
            "        os.kill(pid, 0)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "for _ in range(120):\n"
            "    if not pid_alive(old_pid):\n"
            "        break\n"
            "    time.sleep(0.25)\n"
            "time.sleep(0.35)\n"
            "fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)\n"
            "kw = {'creationflags': subprocess.DETACHED_PROCESS} if sys.platform == 'win32' else {'start_new_session': True}\n"
            "with os.fdopen(fd, 'a') as log:\n"
            "    subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **kw)\n"
        )
        background = {"creationflags": subprocess.DETACHED_PROCESS} if sys.platform == "win32" else {"start_new_session": True}
        subprocess.Popen(
            [sys.executable, "-c", helper_code, str(old_pid), lock_path, log_path, project_dir, json.dumps(cmd)],
            cwd=project_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **background,
        )

    # ---- Public Status Serialization (RBAC-aware) ----
    def public_health(self) -> dict[str, Any]:
        with self.lock:
            return {
                "ok": True,
                "version": self.current_version(),
                "upgrading": bool(self._upgrading or self._maintenance_lock),
                "phase": self._phase,
                "targetVersion": self._target_version if (self._upgrading or self._maintenance_lock) else "",
            }

    def state_summary_for_actor(self, actor) -> dict[str, Any]:
        """Lightweight summary attached to /api/state.
        Non-super-admins NEVER see update availability or settings — only active restart maintenance notice.
        """
        with self.lock:
            upgrading = bool(self._upgrading or self._maintenance_lock)
            phase = self._phase
            step = self._step
            progress = self._progress
            message = self._message
            target_ver = self._target_version

        if not getattr(actor, "is_super_admin", False):
            return {
                "canManage": False,
                "upgrading": upgrading,
                "phase": phase if upgrading else "idle",
                "targetVersion": target_ver if upgrading else "",
                "message": message if upgrading else "",
            }

        cur_ver = self.current_version()
        st = self.load_state()
        settings = self.load_settings()
        latest = st.get("latest")
        latest_ver = str((latest or {}).get("version") or "")
        has_update = bool(latest_ver and is_newer_version(latest_ver, cur_ver))

        with self.lock:
            scheduled = bool(self._scheduled and has_update)
            scheduled_ver = self._scheduled_version if scheduled else ""
            checking = self._checking
            err_msg = self._error
            err_code = self._error_code

        return {
            "canManage": True,
            "currentVersion": cur_ver,
            "latestVersion": latest_ver,
            "hasUpdate": has_update,
            "ignoredVersion": settings.get("ignoredVersion", ""),
            "isIgnored": bool(has_update and settings.get("ignoredVersion") == latest_ver),
            "checking": checking,
            "upgrading": upgrading,
            "phase": phase,
            "step": step,
            "progress": progress,
            "targetVersion": target_ver or (latest_ver if has_update else ""),
            "message": message,
            "error": err_msg,
            "errorCode": err_code,
            "scheduled": scheduled,
            "scheduledVersion": scheduled_ver,
            "lastCheckedAt": st.get("lastCheckedAt"),
            "lastError": st.get("lastError", ""),
            "lastErrorCode": st.get("lastErrorCode", ""),
            "restartMode": self.restart_mode(),
        }

    def full_status(self, *, include_blockers: bool = True, exclude_current_request: bool = False) -> dict[str, Any]:
        cur_ver = self.current_version()
        st = self.load_state()
        settings = self.load_settings()
        latest = st.get("latest")
        latest_ver = str((latest or {}).get("version") or "")
        has_update = bool(latest_ver and is_newer_version(latest_ver, cur_ver))
        blockers = self.list_active_blockers(exclude_current_request=exclude_current_request) if include_blockers else []
        dirty = self.check_git_dirty() if include_blockers else list(self._dirty_files)

        with self.lock:
            upgrading = bool(self._upgrading or self._maintenance_lock)
            return {
                "currentVersion": cur_ver,
                "hasUpdate": has_update,
                "latest": latest,
                "settings": settings,
                "acceleration": self.acceleration_info(settings),
                "checking": self._checking,
                "upgrading": upgrading,
                "maintenanceLocked": self._maintenance_lock,
                "phase": self._phase,
                "step": self._step,
                "progress": self._progress,
                "targetVersion": self._target_version or (latest_ver if has_update else ""),
                "message": self._message,
                "download": dict(self._download_info) if isinstance(self._download_info, dict) else None,
                "error": self._error,
                "errorCode": self._error_code,
                "smokeDiagnostic": self._smoke_diagnostic,
                "lastSmoke": self._last_smoke,
                "dirtyFiles": dirty,
                "scheduled": bool(self._scheduled and has_update),
                "scheduledVersion": self._scheduled_version if (self._scheduled and has_update) else "",
                "scheduledBy": self._scheduled_by if self._scheduled else "",
                "scheduledAt": self._scheduled_at if self._scheduled else None,
                "blockers": blockers,
                "lastCheckedAt": st.get("lastCheckedAt"),
                "lastError": st.get("lastError", ""),
                "lastErrorCode": st.get("lastErrorCode", ""),
                "history": st.get("history", []),
                "restartMode": self.restart_mode(),
                "deployMode": getattr(self.app, "deploy_mode", "local"),
                "repo": self.repo_slug(),
            }
