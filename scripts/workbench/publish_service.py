"""Multi-platform publishing configuration, account sync, batch queue and product status."""
from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path
import random
import re
import threading
import time
import uuid
from typing import Any

from publish_providers import (
    PLATFORMS,
    PLATFORM_KEY_TO_CN,
    PublishError,
    YixiaoerProvider,
    build_video_payload,
    classify_publish_error,
    find_yxer_binary,
    is_kuaishou_topic_error,
    strip_plain_hashtags,
)


SECRET_SLOT = "yixiaoer.api_key"
DEFAULT_PUBLISH_SETTINGS = {
    "provider": "yixiaoer",
    "channel": "local",
    "client_id": "",
    "auto_fallback_local": False,
    "visibility": "private",
    "ai_declaration": True,
    "concurrency": 2,
    "platform_interval_seconds": 20,
    "risk_circuit_breaker": True,
}
ACTIVE_ITEM_STATUSES = ("queued", "checking", "uploading", "validating", "submitting", "polling")
POLL_INTERVAL_SECONDS = 8.0
POLL_TIMEOUT_SECONDS = 900.0
REVIEW_POLL_INTERVAL_SECONDS = 30.0
REVIEW_POLL_TIMEOUT_SECONDS = 2700.0
AUTO_RECONCILE_WINDOW_SECONDS = 48 * 3600.0
AUTO_RECONCILE_ITEM_COOLDOWN_SECONDS = 600.0
AUTO_RECONCILE_GLOBAL_MIN_INTERVAL_SECONDS = 15.0
RISK_CIRCUIT_THRESHOLD = 3
SCHEDULE_GRACE_SECONDS = 15 * 60.0
MAX_SCHEDULE_HORIZON_SECONDS = 90 * 24 * 3600.0
_EVENT_TASK_SET_ID_RE = re.compile(r"taskSetId\s*[:=]\s*([A-Za-z0-9._-]+)")


def format_schedule_time(ts: float | None) -> str:
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except Exception:
        return ""


def parse_scheduled_at(raw: Any, *, now: float | None = None, require_future: bool = True) -> float | None:
    """Parse an optional scheduled publish timestamp (Unix seconds, 13-digit ms, or ISO-8601 string)."""
    if raw is None or raw == "" or raw is False:
        return None
    ts: float | None = None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val <= 0:
            return None
        ts = val / 1000.0 if val > 1e12 else val
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            num = float(text)
            if num <= 0:
                return None
            ts = num / 1000.0 if num > 1e12 else num
        except ValueError:
            iso = text[:-1] + "+00:00" if text.endswith("Z") else text
            try:
                dt = datetime.fromisoformat(iso)
            except ValueError:
                raise ValueError("定时发布时间格式不正确，请重新选择日期和时间。") from None
            ts = dt.timestamp()
    else:
        raise ValueError("定时发布时间格式不正确。")
    if ts is None:
        return None
    ref_now = time.time() if now is None else float(now)
    if require_future:
        if ts <= ref_now:
            raise ValueError("定时发布时间必须晚于当前时间。")
        if ts > ref_now + MAX_SCHEDULE_HORIZON_SECONDS:
            raise ValueError("定时发布时间不能超过未来 90 天。")
    return round(ts, 3)


def collect_item_task_set_ids(item: dict[str, Any]) -> list[str]:
    """Return all known remote taskSetIds for an item, newest-first and deduplicated."""
    out: list[str] = []
    seen: set[str] = set()

    def _add(val: Any) -> None:
        tid = str(val or "").strip()
        if tid and tid not in seen:
            seen.add(tid)
            out.append(tid)

    _add(item.get("taskSetId"))
    hist = item.get("historyTaskSetIds")
    if isinstance(hist, list):
        for tid in reversed(hist):
            _add(tid)
    events = item.get("events")
    if isinstance(events, list):
        for ev in reversed(events):
            if not isinstance(ev, dict):
                continue
            msg = str(ev.get("message") or "")
            for match in reversed(_EVENT_TASK_SET_ID_RE.findall(msg)):
                _add(match)
    return out


def record_item_task_set_id(item: dict[str, Any], task_set_id: str) -> None:
    tid = str(task_set_id or "").strip()
    if not tid:
        return
    hist = item.get("historyTaskSetIds")
    if not isinstance(hist, list):
        hist = []
    if tid not in hist:
        hist.append(tid)
    item["historyTaskSetIds"] = hist[-20:]


def enrich_item_error_meta(item: dict[str, Any]) -> dict[str, Any]:
    """Attach errorCategory / errorLabel / errorActionHint & historyTaskSetIds for API display."""
    row = dict(item)
    st = str(row.get("status") or "")
    if st in ("failed", "needs_verification", "paused"):
        if not row.get("errorCategory"):
            info = classify_publish_error(str(row.get("message") or ""), status=st)
            if info["category"]:
                row["errorCategory"] = info["category"]
                row["errorLabel"] = info["label"]
                row["errorActionHint"] = info["actionHint"]
    else:
        row.pop("errorCategory", None)
        row.pop("errorLabel", None)
        row.pop("errorActionHint", None)
    hist = collect_item_task_set_ids(row)
    if hist:
        row["historyTaskSetIds"] = list(reversed(hist))
    return row


def product_key(task_id: str, index: int, version: str = "original") -> str:
    return f"{task_id}:{int(index)}:{version or 'original'}"


def parse_publication_text(raw: str, fallback_title: str = "") -> dict[str, Any]:
    text = (raw or "").replace("\r\n", "\n").strip()
    if not text:
        return {"title": fallback_title, "description": "", "topics": [], "fullDescription": ""}
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    title = blocks[0] if blocks else fallback_title
    title = re.sub(r"^(?:标题|发布标题)[:：]\s*", "", title).strip() or fallback_title
    body_parts: list[str] = []
    topics: list[str] = []
    for block in blocks[1:]:
        cleaned = re.sub(r"^(?:正文|文案|描述|发布描述|话题|标签)[:：]\s*", "", block).strip()
        tokens = cleaned.split()
        if tokens and all(tok.startswith("#") and len(tok) > 1 for tok in tokens):
            topics.extend(tokens)
        else:
            body_parts.append(cleaned)
    body = "\n".join(body_parts).strip()
    topic_str = " ".join(topics).strip()
    full_desc = "\n\n".join(x for x in (body, topic_str) if x).strip()
    return {
        "title": title,
        "description": body,
        "topics": topics,
        "fullDescription": full_desc or title,
    }


def normalize_bindings(raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, _ in PLATFORMS:
        item = raw.get(key)
        if not isinstance(item, dict):
            continue
        aid = str(item.get("accountId") or "").strip()
        if not aid:
            continue
        out[key] = {
            "provider": str(item.get("provider") or "yixiaoer"),
            "accountId": aid,
            "authorId": str(item.get("authorId") or "").strip(),
            "accountName": str(item.get("accountName") or "").strip(),
        }
    return out


class PublishService:
    def __init__(
        self,
        app,
        read_fn,
        write_fn,
        *,
        provider_factory=None,
        recover: bool = True,
        jitter: bool = True,
        pacing: bool | None = None,
        auto_reconcile_cooldown: float = AUTO_RECONCILE_ITEM_COOLDOWN_SECONDS,
        auto_reconcile_global_interval: float = AUTO_RECONCILE_GLOBAL_MIN_INTERVAL_SECONDS,
        schedule_grace_seconds: float = SCHEDULE_GRACE_SECONDS,
        now_fn=None,
    ):
        self.app = app
        self.read = read_fn
        self.write = write_fn
        self.provider_factory = provider_factory
        self.jitter = jitter
        self.pacing = bool(jitter) if pacing is None else bool(pacing)
        self.auto_reconcile_cooldown = float(auto_reconcile_cooldown)
        self.auto_reconcile_global_interval = float(auto_reconcile_global_interval)
        self.schedule_grace_seconds = max(0.0, float(schedule_grace_seconds))
        self._now = now_fn if callable(now_fn) else time.time
        self.root = app.data / "publish"
        self.batches_dir = self.root / "batches"
        self.accounts_path = self.root / "accounts.json"
        self.app.ensure_dir(self.batches_dir)
        self._dispatch_lock = threading.Lock()
        self._accounts_lock = threading.Lock()
        self._account_locks: dict[str, threading.Lock] = {}
        self._account_locks_guard = threading.Lock()
        self._upload_locks: dict[str, threading.Lock] = {}
        self._running_items: set[str] = set()
        self._platform_next_allowed_at: dict[str, float] = {}
        self._dry_run_expired_accounts: dict[str, float] = {}
        self._last_auto_reconcile_at: float = 0.0
        self._item_auto_reconcile_at: dict[str, float] = {}
        self._auto_reconcile_running: bool = False
        if recover:
            self._recover_batches()

    def _account_lock(self, account_id: str) -> threading.Lock:
        with self._account_locks_guard:
            lock = self._account_locks.get(account_id)
            if lock is None:
                lock = threading.Lock()
                self._account_locks[account_id] = lock
            return lock

    # ---- Settings & credentials ----
    def _secrets_path(self) -> Path:
        return self.app.pc.directory() / "secrets.json"

    def api_key(self) -> str:
        secrets_data = self.read(self._secrets_path(), {}) or {}
        return str(secrets_data.get(SECRET_SLOT) or "").strip()

    def secret_values(self) -> list[str]:
        val = self.api_key()
        return [val] if val else []

    def raw_settings(self) -> dict[str, Any]:
        cfg = self.app.pc.load()
        stored = ((cfg.get("settings") or {}).get("publish") or {})
        merged = dict(DEFAULT_PUBLISH_SETTINGS)
        if getattr(self.app, "deploy_mode", "local") == "server":
            merged["channel"] = "cloud"
        if isinstance(stored, dict):
            for k in DEFAULT_PUBLISH_SETTINGS:
                if k in stored and stored[k] is not None:
                    merged[k] = stored[k]
        merged["channel"] = merged["channel"] if merged["channel"] in ("local", "cloud") else (
            "cloud" if getattr(self.app, "deploy_mode", "local") == "server" else "local"
        )
        merged["visibility"] = merged["visibility"] if merged["visibility"] in ("private", "public") else "private"
        merged["client_id"] = str(merged.get("client_id") or "").strip()
        merged["auto_fallback_local"] = bool(merged.get("auto_fallback_local"))
        merged["ai_declaration"] = bool(merged.get("ai_declaration", True))
        try:
            merged["concurrency"] = max(1, min(4, int(merged.get("concurrency", 2))))
        except (TypeError, ValueError):
            merged["concurrency"] = 2
        try:
            merged["platform_interval_seconds"] = max(0, min(300, int(merged.get("platform_interval_seconds", 20))))
        except (TypeError, ValueError):
            merged["platform_interval_seconds"] = 20
        merged["risk_circuit_breaker"] = bool(merged.get("risk_circuit_breaker", True))
        return merged

    def public_settings(self) -> dict[str, Any]:
        s = self.raw_settings()
        cli_bin = find_yxer_binary()
        return {
            "provider": s["provider"],
            "channel": s["channel"],
            "clientId": s["client_id"],
            "autoFallbackLocal": s["auto_fallback_local"],
            "visibility": s["visibility"],
            "aiDeclaration": s["ai_declaration"],
            "concurrency": s["concurrency"],
            "platformIntervalSeconds": s["platform_interval_seconds"],
            "riskCircuitBreaker": s["risk_circuit_breaker"],
            "riskCircuitThreshold": RISK_CIRCUIT_THRESHOLD,
            "apiKeyConfigured": bool(self.api_key()),
            "cliInstalled": bool(cli_bin),
            "cliPath": cli_bin,
        }

    def save_settings(self, values: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(values, dict):
            raise ValueError("发布配置格式不正确。")
        with self.app.transaction():
            current = self.raw_settings()
            api_key = values.get("apiKey")
            if api_key is None:
                api_key = values.get("yixiaoer_api_key")
            if api_key is not None:
                if not isinstance(api_key, str) or len(api_key) > 512 or any(c in api_key for c in "\r\n"):
                    raise ValueError("蚁小二 API Key 格式不正确。")
                if api_key.strip():
                    secrets_path = self._secrets_path()
                    secrets_data = self.read(secrets_path, {}) or {}
                    secrets_data[SECRET_SLOT] = api_key.strip()
                    self.app.pc.write(secrets_path, secrets_data, private=True)

            if "channel" in values or "publish_channel" in values:
                ch = str(values.get("channel") or values.get("publish_channel") or "local").strip()
                if ch not in ("local", "cloud"):
                    raise ValueError("发布通道只支持 local（本机客户端）或 cloud（云发布）。")
                current["channel"] = ch
            if "clientId" in values or "yixiaoer_client_id" in values:
                cid = str(values.get("clientId") if "clientId" in values else values.get("yixiaoer_client_id") or "").strip()
                if len(cid) > 120 or any(c in cid for c in "\r\n"):
                    raise ValueError("ClientID 格式不正确。")
                current["client_id"] = cid
            if "autoFallbackLocal" in values:
                current["auto_fallback_local"] = bool(values["autoFallbackLocal"])
            if "visibility" in values:
                vis = str(values["visibility"] or "private").strip()
                if vis not in ("private", "public"):
                    raise ValueError("发布可见性只支持 private 或 public。")
                current["visibility"] = vis
            if "aiDeclaration" in values:
                current["ai_declaration"] = bool(values["aiDeclaration"])
            if "concurrency" in values:
                try:
                    conc = int(values["concurrency"])
                except (TypeError, ValueError):
                    raise ValueError("并发路数必须为 1–4 之间的整数。") from None
                if not 1 <= conc <= 4:
                    raise ValueError("并发路数必须在 1–4 之间。")
                current["concurrency"] = conc
            if "platformIntervalSeconds" in values or "platform_interval_seconds" in values:
                raw_intv = values["platformIntervalSeconds"] if "platformIntervalSeconds" in values else values["platform_interval_seconds"]
                try:
                    intv = int(raw_intv)
                except (TypeError, ValueError):
                    raise ValueError("同平台发帖间隔必须为 0–300 之间的整数秒。") from None
                if not 0 <= intv <= 300:
                    raise ValueError("同平台发帖间隔必须在 0–300 秒之间。")
                current["platform_interval_seconds"] = intv
            if "riskCircuitBreaker" in values or "risk_circuit_breaker" in values:
                raw_cb = values["riskCircuitBreaker"] if "riskCircuitBreaker" in values else values["risk_circuit_breaker"]
                current["risk_circuit_breaker"] = bool(raw_cb)

            if getattr(self.app, "deploy_mode", "local") == "server" and current["channel"] == "local" and not current["client_id"]:
                raise ValueError("Linux 服务器部署模式下使用 local 通道必须配置 ClientID；推荐直接切换为 cloud（云发布）通道。")

            cfg = self.app.pc.load()
            cfg.setdefault("settings", {})["publish"] = current
            self.app.pc.write(self.app.pc.directory() / "project.json", cfg)
        return self.public_settings()

    def make_provider(self, override: dict[str, Any] | None = None):
        s = self.raw_settings()
        ov = override or {}
        api_key = str(ov.get("apiKey") or "").strip() or self.api_key()
        channel = str(ov.get("channel") or s["channel"]).strip()
        client_id = str(ov.get("clientId") if ov.get("clientId") is not None else s["client_id"]).strip()
        auto_fb = bool(ov["autoFallbackLocal"]) if "autoFallbackLocal" in ov else s["auto_fallback_local"]
        if self.provider_factory is not None:
            return self.provider_factory(
                api_key=api_key,
                channel=channel,
                client_id=client_id,
                auto_fallback_local=auto_fb,
            )
        return YixiaoerProvider(
            api_key=api_key,
            channel=channel,
            client_id=client_id,
            auto_fallback_local=auto_fb,
        )

    # ---- Accounts cache & matching ----
    def cached_accounts(self) -> dict[str, Any]:
        raw = self.read(self.accounts_path, {}) or {}
        items = raw.get("items") if isinstance(raw.get("items"), list) else []
        return {
            "syncedAt": raw.get("syncedAt"),
            "version": raw.get("version") or "",
            "items": items,
            "summary": self._summarize_accounts(items),
        }

    def _summarize_accounts(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        by_platform: dict[str, dict[str, int]] = {}
        dedicated_total = 0
        default_total = 0
        none_total = 0
        for key, _ in PLATFORMS:
            rows = [a for a in items if a.get("platform") == key]
            online = sum(1 for a in rows if a.get("online"))
            ded = sum(1 for a in rows if a.get("proxyMode") == "dedicated")
            dft = sum(1 for a in rows if a.get("proxyMode") == "default")
            non = len(rows) - ded - dft
            dedicated_total += ded
            default_total += dft
            none_total += non
            by_platform[key] = {
                "total": len(rows),
                "online": online,
                "expired": len(rows) - online,
                "dedicatedProxy": ded,
                "defaultProxy": dft,
                "noProxy": non,
            }
        total = len(items)
        online_total = sum(v["online"] for v in by_platform.values())
        return {
            "total": total,
            "online": online_total,
            "expired": total - online_total,
            "proxySummary": {"dedicated": dedicated_total, "default": default_total, "none": none_total},
            "byPlatform": by_platform,
        }

    def _write_accounts_cache(
        self,
        accounts: list[dict[str, Any]],
        *,
        version: str | None = None,
        preserve_recent_offline: bool = False,
    ) -> None:
        now = time.time()
        with self._accounts_lock:
            existing = self.read(self.accounts_path, {}) or {}
            merged_items = [dict(a) if isinstance(a, dict) else a for a in accounts]
            if preserve_recent_offline and self._dry_run_expired_accounts:
                expired_cutoff = now - 120.0
                self._dry_run_expired_accounts = {
                    aid: ts for aid, ts in self._dry_run_expired_accounts.items() if ts >= expired_cutoff
                }
                for row in merged_items:
                    if not isinstance(row, dict):
                        continue
                    aid = str(row.get("id") or "")
                    if aid not in self._dry_run_expired_accounts:
                        continue
                    if not row.get("online"):
                        # Yixiaoer server-side cache caught up; no longer need local override.
                        self._dry_run_expired_accounts.pop(aid, None)
                    else:
                        row["online"] = False
                        row["status"] = 2
                        row["statusLabel"] = "登录已过期"
            elif not preserve_recent_offline:
                self._dry_run_expired_accounts.clear()
            self.write(
                self.accounts_path,
                {
                    "syncedAt": now,
                    "version": existing.get("version", "") if version is None else version,
                    "items": merged_items,
                },
            )

    def _clear_account_recent_offline(self, account_id: str) -> None:
        aid = str(account_id or "").strip()
        if not aid:
            return
        with self._accounts_lock:
            self._dry_run_expired_accounts.pop(aid, None)

    def _mark_account_offline(self, account_id: str) -> None:
        aid = str(account_id or "").strip()
        if not aid:
            return
        with self._accounts_lock:
            self._dry_run_expired_accounts[aid] = time.time()
            raw = self.read(self.accounts_path, {}) or {}
            items = raw.get("items") if isinstance(raw.get("items"), list) else []
            changed = False
            for row in items:
                if isinstance(row, dict) and str(row.get("id") or "") == aid:
                    if row.get("online") or row.get("status") == 1:
                        row["online"] = False
                        row["status"] = 2
                        row["statusLabel"] = "登录已过期"
                        changed = True
            if changed:
                raw["items"] = items
                self.write(self.accounts_path, raw)

    def test_and_sync(self, override: dict[str, Any] | None = None) -> dict[str, Any]:
        provider = self.make_provider(override)
        doc = provider.doctor()
        if not doc.get("authenticated"):
            return {"ok": False, "doctor": doc, "accounts": self.cached_accounts(), "suggestions": []}
        accounts = provider.list_accounts()
        self._write_accounts_cache(accounts, version=doc.get("version") or "")
        suggestions = self.match_suggestions(accounts)
        return {
            "ok": True,
            "doctor": doc,
            "accounts": self.cached_accounts(),
            "suggestions": suggestions,
        }

    def match_suggestions(self, accounts: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        if accounts is None:
            accounts = self.cached_accounts()["items"]
        cfg = self.app.pc.load()
        out = []
        for pid, person in (cfg.get("people") or {}).items():
            manual = person.get("platform_accounts") or {}
            bindings = normalize_bindings(person.get("platform_bindings"))
            for pkey, pcn in PLATFORMS:
                if pkey in bindings:
                    continue
                target_id = str(manual.get(pkey) or "").strip()
                if not target_id:
                    continue
                hit = next(
                    (
                        a
                        for a in accounts
                        if a.get("platform") == pkey and target_id in (a.get("id"), a.get("authorId"), a.get("name"))
                    ),
                    None,
                )
                if hit:
                    out.append({
                        "personId": pid,
                        "personName": person.get("name") or pid,
                        "platform": pkey,
                        "platformName": pcn,
                        "manualId": target_id,
                        "account": hit,
                    })
        return out

    def _find_account(self, account_id: str, accounts: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
        pool = accounts if accounts is not None else self.cached_accounts()["items"]
        return next((a for a in pool if str(a.get("id")) == str(account_id)), None)

    # ---- Accepted products resolution ----
    def _resolve_person_for_product(self, task: dict[str, Any] | None, archive_item: dict[str, Any] | None, archive_prod: dict[str, Any] | None, index: int) -> tuple[str, str]:
        cfg = self.app.pc.load()
        people = cfg.get("people") or {}
        person_id = ""
        person_name = ""
        if task:
            for list_key in ("videoSpecs", "videoPeople"):
                vp = task.get(list_key) or []
                if 0 <= index < len(vp) and isinstance(vp[index], dict):
                    person_id = str(vp[index].get("person") or "")
                    person_name = str(vp[index].get("personName") or "")
                    if person_id:
                        break
            if not person_id:
                person_id = str(task.get("person") or "")
                person_name = str(task.get("personName") or "")
        if not person_id and archive_prod:
            person_id = str(archive_prod.get("personId") or "")
            person_name = str(archive_prod.get("personName") or "")
        if not person_name and archive_item:
            person_name = str(archive_item.get("personName") or "")
        if not person_id and person_name:
            matches = [pid for pid, p in people.items() if p.get("name") == person_name]
            if len(matches) == 1:
                person_id = matches[0]
        if person_id and person_id in people and not person_name:
            person_name = str(people[person_id].get("name") or "")
        return person_id, person_name

    def resolve_accepted_product(self, task_id: str, index: int, version: str | None = None) -> dict[str, Any]:
        if task_id == "reference":
            raise ValueError("已认可样片受保护，不支持直接发布。")
        self.app.task_path(task_id)
        index = int(index)
        task = self.read(self.app.task_path(task_id), None)
        archive_manifest = self.read(self.app.archive.root / task_id / "manifest.json", None)

        # Enforce strict accepted-only rule: either archived (only happens post-acceptance) OR task.status == 'accepted'.
        if archive_manifest:
            ver = version or archive_manifest.get("currentVersions", {}).get(str(index), "original")
            prod = next(
                (p for p in archive_manifest.get("products", []) if p.get("index") == index and p.get("version") == ver),
                None,
            )
            if prod is None:
                raise ValueError("所选归档成品不存在或已被删除。")
            from media_variants import find_cover_file
            ws = self.app.archive.workspace_media(task_id, index, ver) if archive_manifest.get("workspace") else None
            if ws:
                folder = ws[0]
            else:
                folder = self.app.archive.root / task_id / str(index) / ver
            video_path = folder / "final.mp4"
            cover_path = find_cover_file(folder)
            copy_path = folder / "发布文案.txt"
            if not video_path.is_file() or cover_path is None or not cover_path.is_file():
                raise ValueError("归档成品的视频或封面文件缺失，无法发布。")
            raw_copy = copy_path.read_text(encoding="utf-8") if copy_path.is_file() else ""
            title = str(prod.get("title") or archive_manifest.get("title") or "养老院探访")
            person_id, person_name = self._resolve_person_for_product(task, archive_manifest, prod, index)
            from product_archive import sha as file_sha
            hashes = prod.get("sha256") or {}
            video_sha = str(hashes.get("final.mp4") or "").strip() or file_sha(video_path)
            cover_sha = str(hashes.get(cover_path.name) or hashes.get("cover.jpg") or hashes.get("cover.png") or "").strip() or file_sha(cover_path)
            return {
                "productKey": product_key(task_id, index, ver),
                "taskId": task_id,
                "index": index,
                "version": ver,
                "revision": int(prod.get("revision") or 1),
                "title": title,
                "institutionId": archive_manifest.get("institutionId") or "",
                "institutionName": archive_manifest.get("institutionName") or "",
                "personId": person_id,
                "personName": person_name,
                "videoPath": str(video_path),
                "coverPath": str(cover_path),
                "videoSha256": video_sha,
                "coverSha256": cover_sha,
                "copy": parse_publication_text(raw_copy, fallback_title=title),
                "coverUrl": f"/media/archive/{task_id}/{index}/{ver}/cover-thumb?v={cover_sha[:12]}",
            }

        if not task:
            raise ValueError("所选成品不存在。")
        from product_archive import product_deletion
        if product_deletion(task, index):
            raise ValueError("该条成品已删除或正在删除中，无法发布。")
        rows = self.app.queue.for_task(task_id)
        item_ready = task.get("status") in ("completed", "partial", "accepted") or any(
            row.get("index") == index and row.get("status") == "completed" for row in rows
        )
        if not item_ready:
            raise ValueError("该条视频尚未制作完成，无法发布。")

        ver = version or self.read(self.app.edits.root / task_id / str(index) / "current.json", {}).get("version", "original")
        from workspace import delivery_folder
        d_folder = delivery_folder(task, index, ver)
        raw_copy = ""
        title = str(task.get("title") or "养老院探访")
        from media_variants import find_cover_file
        d_cover = find_cover_file(d_folder) if d_folder is not None else None
        if d_folder is not None and (d_folder / "final.mp4").is_file() and d_cover is not None:
            video_path, cover_path, copy_path = d_folder / "final.mp4", d_cover, d_folder / "发布文案.txt"
        else:
            ws = self.app.edits.workspace_media(task_id, index, ver)
            if ws is not None:
                folder, title = ws
                video_path, cover_path, copy_path = folder / "final.mp4", find_cover_file(folder), folder / "发布文案.txt"
            else:
                video_path = Path(self.app.edits.media(task_id, index, "video", ver))
                cover_path = Path(self.app.edits.media(task_id, index, "cover", ver))
                copy_path = video_path.parent / "发布文案.txt"
                pub = self.read(video_path.parent / "plan.json", {}).get("publication") or {}
                title = str(pub.get("title") or task.get("title") or "养老院探访")
                if not copy_path.is_file() and pub:
                    from publish_assets import publication_text
                    raw_copy = publication_text(pub)
        if not video_path.is_file() or cover_path is None or not cover_path.is_file():
            raise ValueError("成品视频或封面文件缺失，无法发布。")
        if copy_path.is_file():
            raw_copy = copy_path.read_text(encoding="utf-8")
        parsed_copy = parse_publication_text(raw_copy, fallback_title=title)
        title = parsed_copy["title"] or title
        person_id, person_name = self._resolve_person_for_product(task, None, None, index)
        from product_archive import sha as file_sha
        video_sha = file_sha(video_path)
        cover_sha = file_sha(cover_path)
        return {
            "productKey": product_key(task_id, index, ver),
            "taskId": task_id,
            "index": index,
            "version": ver,
            "revision": 1,
            "title": title,
            "institutionId": task.get("institutionId") or "",
            "institutionName": task.get("institutionName") or "",
            "personId": person_id,
            "personName": person_name,
            "videoPath": str(video_path),
            "coverPath": str(cover_path),
            "videoSha256": video_sha,
            "coverSha256": cover_sha,
            "copy": parsed_copy,
            "coverUrl": f"/media/video/{task_id}/{index}/cover-thumb?version={ver}",
        }

    def prepare_publish(self, selections: list[dict[str, Any]], *, refresh_accounts: bool = False) -> dict[str, Any]:
        if not isinstance(selections, list) or not selections:
            raise ValueError("请至少勾选一条成品。")
        if len(selections) > 50:
            raise ValueError("单次最多勾选 50 条成品。")
        if refresh_accounts and self.api_key():
            try:
                self.test_and_sync()
            except Exception:
                pass
        accounts_cache = self.cached_accounts()
        accounts = accounts_cache["items"]
        cfg = self.app.pc.load()
        people = cfg.get("people") or {}
        statuses = self.product_statuses()
        settings = self.public_settings()

        prepared = []
        for sel in selections:
            task_id = str(sel.get("taskId") or "").strip()
            index = int(sel.get("index", 0))
            ver = sel.get("version") or None
            try:
                prod = self.resolve_accepted_product(task_id, index, ver)
            except ValueError as exc:
                prepared.append({
                    "taskId": task_id,
                    "index": index,
                    "version": ver or "original",
                    "eligible": False,
                    "blockedReason": str(exc),
                    "platforms": [],
                })
                continue

            person = people.get(prod["personId"]) if prod["personId"] else None
            bindings = normalize_bindings((person or {}).get("platform_bindings"))
            manual = (person or {}).get("platform_accounts") or {}
            existing_map = (statuses.get(prod["productKey"]) or {}).get("platforms") or {}

            platform_rows = []
            for pkey, pcn in PLATFORMS:
                binding = bindings.get(pkey)
                manual_id = str(manual.get(pkey) or "").strip()
                live = self._find_account(binding["accountId"], accounts) if binding else None
                if not binding and manual_id:
                    # Fallback lookup by authorId or id in cached accounts.
                    live = next((a for a in accounts if a.get("platform") == pkey and manual_id in (a.get("id"), a.get("authorId"))), None)
                account_id = (binding or {}).get("accountId") or (live or {}).get("id") or ""
                account_name = (live or {}).get("name") or (binding or {}).get("accountName") or manual_id
                online = bool(live.get("online")) if live else None
                existing = existing_map.get(pkey)
                already_published = bool(existing and existing.get("status") == "published")
                in_progress = bool(existing and existing.get("status") in ACTIVE_ITEM_STATUSES)
                is_scheduled = bool(existing and existing.get("status") == "scheduled")
                needs_verify = bool(existing and existing.get("status") == "needs_verification")
                paused_circuit = bool(existing and existing.get("status") == "paused")

                reason = ""
                if not person:
                    reason = "无法识别出镜数字人，请检查人物配置"
                elif not account_id:
                    reason = "该数字人尚未绑定蚁小二账号"
                elif live is None and accounts:
                    reason = "绑定的账号不在当前蚁小二列表中，请重新同步并绑定"
                elif online is False:
                    reason = "账号登录已过期，请先到蚁小二扫码续期"
                elif in_progress:
                    reason = "该平台已有发布任务进行中"
                elif is_scheduled:
                    sched_txt = format_schedule_time(existing.get("scheduledAt"))
                    reason = f"该平台已设定时发布（{sched_txt or '待触发'}），如需调整请到「发布任务」改期或取消"
                elif needs_verify:
                    reason = "该平台有待核实的历史发布，请先在「发布任务」核实结果，避免重复发帖"
                elif paused_circuit:
                    reason = "该平台有因风控熔断暂停的发布项，请先在「发布任务」核实后恢复"

                proxy_mode = str((live or {}).get("proxyMode") or "")
                if not proxy_mode and live:
                    if live.get("proxyIp") or live.get("proxyId"):
                        proxy_mode = "dedicated"
                    elif live.get("proxyName") or live.get("kuaidailiArea"):
                        proxy_mode = "default"
                    else:
                        proxy_mode = "none"

                platform_rows.append({
                    "platform": pkey,
                    "platformName": pcn,
                    "accountId": account_id,
                    "accountName": account_name,
                    "online": online,
                    "proxyMode": proxy_mode,
                    "proxyName": str((live or {}).get("proxyName") or ""),
                    "existingStatus": existing.get("status") if existing else None,
                    "alreadyPublished": already_published,
                    "canSelect": not reason,
                    "defaultChecked": (not reason) and (not already_published),
                    "blockedReason": reason,
                })

            prepared.append({
                "productKey": prod["productKey"],
                "taskId": prod["taskId"],
                "index": prod["index"],
                "version": prod["version"],
                "title": prod["copy"]["title"] or prod["title"],
                "description": prod["copy"]["fullDescription"],
                "institutionName": prod["institutionName"],
                "personId": prod["personId"],
                "personName": prod["personName"],
                "coverUrl": prod["coverUrl"],
                "eligible": True,
                "blockedReason": "",
                "platforms": platform_rows,
            })

        return {
            "settings": settings,
            "accountsSyncedAt": accounts_cache["syncedAt"],
            "items": prepared,
        }

    # ---- Batch persistence & queue ----
    def _batch_path(self, batch_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{12}", batch_id):
            raise ValueError("发布批次不存在。")
        return self.batches_dir / f"{batch_id}.json"

    def batches(self) -> list[dict[str, Any]]:
        rows = []
        for path in self.batches_dir.glob("*.json"):
            data = self.read(path, None)
            if isinstance(data, dict) and data.get("id"):
                rows.append(data)
        return sorted(rows, key=lambda b: b.get("created", 0), reverse=True)

    def _save_batch(self, batch: dict[str, Any]) -> dict[str, Any]:
        batch["updated"] = time.time()
        batch["summary"] = self._batch_summary(batch)
        self.write(self._batch_path(batch["id"]), batch)
        if hasattr(self.app, "store"):
            self.app.store.sync_publish_batch(batch)
        return batch

    def _batch_summary(self, batch: dict[str, Any]) -> dict[str, Any]:
        items = batch.get("items") or []
        total = len(items)
        published = sum(1 for i in items if i.get("status") == "published")
        failed = sum(1 for i in items if i.get("status") == "failed")
        paused = sum(1 for i in items if i.get("status") == "paused")
        needs_verification = sum(1 for i in items if i.get("status") == "needs_verification")
        active = sum(1 for i in items if i.get("status") in ACTIVE_ITEM_STATUSES)
        scheduled_times = [
            float(i["scheduledAt"])
            for i in items
            if i.get("status") == "scheduled" and i.get("scheduledAt")
        ]
        scheduled = sum(1 for i in items if i.get("status") == "scheduled")
        cancelled = sum(1 for i in items if i.get("status") == "cancelled")
        next_scheduled_at = min(scheduled_times) if scheduled_times else None
        breakers = batch.get("platformCircuitBreakers") or {}
        tripped_platforms = sorted(
            pkey for pkey, info in breakers.items()
            if isinstance(info, dict) and info.get("tripped")
        )
        if active:
            status = "running" if any(i.get("status") != "queued" for i in items) else "queued"
        elif scheduled:
            status = "scheduled"
        elif total and published == total:
            status = "published"
        elif needs_verification:
            status = "needs_verification"
        elif paused:
            status = "paused"
        elif published and failed:
            status = "partial"
        elif failed:
            status = "failed"
        elif total and cancelled == total:
            status = "cancelled"
        elif published:
            status = "partial"
        else:
            status = "published"
        return {
            "total": total,
            "published": published,
            "failed": failed,
            "paused": paused,
            "needsVerification": needs_verification,
            "active": active,
            "scheduled": scheduled,
            "cancelled": cancelled,
            "nextScheduledAt": next_scheduled_at,
            "trippedPlatforms": tripped_platforms,
            "status": status,
        }

    def _recover_batches(self) -> None:
        now = float(self._now())
        for batch in self.batches():
            changed = False
            for item in batch.get("items") or []:
                st = item.get("status")
                if st in ("checking", "uploading", "validating"):
                    item["status"] = "failed"
                    item["step"] = "发布失败"
                    item["message"] = "工作台已重启，该条发布在提交前中断，可安全点击重试。"
                    item["updated"] = now
                    changed = True
                elif st == "submitting" or (st == "polling" and not item.get("taskSetId")):
                    item["status"] = "needs_verification"
                    item["step"] = "状态不明 · 待核实"
                    item["message"] = "提交发布时工作台重启或未收到任务回执，无法确认是否已发帖。请先登录蚁小二后台核实，再选择登记单号或确认未发出后强制重发。"
                    item["updated"] = now
                    changed = True
                elif st == "failed" and item.get("step") == "查询超时" and item.get("taskSetId"):
                    item["status"] = "needs_verification"
                    item["step"] = "查询超时 · 待核实"
                    item["message"] = "等待平台回传超时（超过 15 分钟），原任务仍可能在平台处理中，已拦截直接重试。请点击「刷新状态」或在蚁小二后台核实后再登记单号或确认重发。"
                    item["updated"] = now
                    changed = True
                elif st == "scheduled" and item.get("scheduledAt"):
                    sched_at = float(item["scheduledAt"])
                    if now - sched_at > self.schedule_grace_seconds:
                        self._mark_item_schedule_missed(item, now=now, reason_prefix="工作台离线或重启导致")
                        changed = True
            if changed:
                self._save_batch(batch)

    def _mark_item_schedule_missed(self, item: dict[str, Any], *, now: float, reason_prefix: str = "工作台离线导致") -> None:
        sched_at = float(item.get("scheduledAt") or 0)
        lag_mins = max(1, int(round(max(0.0, now - sched_at) / 60.0)))
        sched_str = format_schedule_time(sched_at) or "原定时间"
        msg = f"{reason_prefix}错过预定发布时间（原定 {sched_str}，已超时约 {lag_mins} 分钟），未自动补发。请点击「改期」重新设定时间，或点击「重试」立即补发。"
        info = classify_publish_error(msg, code="SCHEDULE_MISSED", status="failed")
        item.update(
            status="failed",
            step="已错过定时",
            message=msg,
            errorCategory=info["category"],
            errorLabel=info["label"],
            errorActionHint=info["actionHint"],
            updated=now,
        )
        item.setdefault("events", []).append({"time": now, "kind": "warning", "message": msg})
        item["events"] = item["events"][-40:]

    def _refresh_item_product_paths(self, item: dict[str, Any]) -> tuple[bool, str]:
        """Refresh latest video/cover paths before triggering a scheduled item (handles cover edits or deletions)."""
        try:
            prod = self.resolve_accepted_product(
                str(item.get("taskId") or ""),
                int(item.get("index", 0)),
                item.get("version") or None,
            )
        except ValueError as exc:
            return False, str(exc)
        item["videoPath"] = prod["videoPath"]
        item["coverPath"] = prod["coverPath"]
        item["videoSha256"] = prod.get("videoSha256") or item.get("videoSha256") or ""
        item["coverSha256"] = prod.get("coverSha256") or item.get("coverSha256") or ""
        item["coverUrl"] = prod.get("coverUrl") or item.get("coverUrl") or ""
        return True, ""

    def _process_due_scheduled_items(self, now: float) -> int:
        """Promote due scheduled items to queued (within grace window) or mark missed if overdue."""
        due_pairs: list[tuple[str, str]] = []
        if hasattr(self.app, "store") and hasattr(self.app.store, "due_scheduled_publish_items"):
            due_pairs = self.app.store.due_scheduled_publish_items(now)
        else:
            for batch in self.batches():
                bid = str(batch.get("id") or "")
                for item in batch.get("items") or []:
                    if item.get("status") == "scheduled" and item.get("scheduledAt") and float(item["scheduledAt"]) <= now:
                        due_pairs.append((bid, str(item.get("id") or "")))
        if not due_pairs:
            return 0

        by_batch: dict[str, list[str]] = {}
        for bid, iid in due_pairs:
            by_batch.setdefault(bid, []).append(iid)

        processed = 0
        for bid, item_ids in by_batch.items():
            id_set = set(item_ids)
            with self.app.transaction():
                batch = self.read(self._batch_path(bid), None)
                if not batch:
                    continue
                changed = False
                for item in batch.get("items") or []:
                    if item.get("id") not in id_set:
                        continue
                    if item.get("status") != "scheduled":
                        continue
                    sched_at = float(item.get("scheduledAt") or 0)
                    if not sched_at or sched_at > now:
                        continue
                    lag = now - sched_at
                    if lag > self.schedule_grace_seconds:
                        self._mark_item_schedule_missed(item, now=now)
                    else:
                        ok_media, media_err = self._refresh_item_product_paths(item)
                        if not ok_media:
                            msg = f"到达预定发布时间，但原成品不可用：{media_err}"
                            item.update(
                                status="failed",
                                step="发布失败",
                                message=msg,
                                errorCategory="other",
                                errorLabel="成品文件缺失",
                                errorActionHint="原成品视频或封面已被删除，无法继续发布。",
                                updated=now,
                            )
                            item.setdefault("events", []).append({"time": now, "kind": "error", "message": msg})
                            item["events"] = item["events"][-40:]
                        else:
                            sched_str = format_schedule_time(sched_at)
                            item.update(
                                status="queued",
                                step="排队中",
                                message=f"已到达预定时间（{sched_str}），已自动进入发布队列",
                                triggeredAt=now,
                                errorCategory="",
                                errorLabel="",
                                errorActionHint="",
                                nextPollAt=0.0,
                                pollStartedAt=0.0,
                                updated=now,
                            )
                            item.setdefault("events", []).append({
                                "time": now,
                                "kind": "info",
                                "message": f"已到达预定发布时间（{sched_str}），自动进入发布队列",
                            })
                            item["events"] = item["events"][-40:]
                    changed = True
                    processed += 1
                if changed:
                    self._save_batch(batch)
        return processed

    def active_count(self) -> int:
        return sum(1 for b in self.batches() for i in (b.get("items") or []) if i.get("status") in ACTIVE_ITEM_STATUSES)

    def has_blocking_active(self) -> bool:
        return any(
            i.get("status") in ("queued", "checking", "uploading", "validating", "submitting")
            for b in self.batches()
            for i in (b.get("items") or [])
        )

    def create_batch(self, values: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(values, dict):
            raise ValueError("发布参数格式不正确。")
        settings = self.raw_settings()
        if not self.api_key():
            raise ValueError("请先在「设置 → 多平台分发（蚁小二）」保存 API Key。")
        channel = str(values.get("channel") or settings["channel"]).strip()
        if channel not in ("local", "cloud"):
            raise ValueError("发布通道无效。")
        if channel == "local" and not settings["client_id"]:
            raise ValueError("当前为本机客户端发布模式，请先在设置中填写蚁小二 ClientID。")
        visibility = str(values.get("visibility") or settings["visibility"]).strip()
        if visibility not in ("private", "public"):
            raise ValueError("发布可见性只支持私密或公开。")
        ai_declaration = bool(values.get("aiDeclaration", settings["ai_declaration"]))

        entries = values.get("items")
        if not isinstance(entries, list) or not entries:
            raise ValueError("请至少选择一条要发布的成品和目标平台。")

        now = float(self._now())
        raw_mode = str(values.get("scheduleMode") or "").strip().lower()
        batch_scheduled_at = parse_scheduled_at(values.get("scheduledAt"), now=now, require_future=True)
        if raw_mode == "scheduled" and batch_scheduled_at is None:
            has_entry_sched = any(
                isinstance(e, dict) and e.get("scheduledAt") not in (None, "", 0, False)
                for e in entries
            )
            if not has_entry_sched:
                raise ValueError("已选择定时发布，请先设定晚于当前时间的发布时间。")
        if raw_mode == "immediate":
            batch_scheduled_at = None

        cfg = self.app.pc.load()
        people = cfg.get("people") or {}
        accounts = self.cached_accounts()["items"]

        batch_id = uuid.uuid4().hex[:12]
        atomic_items: list[dict[str, Any]] = []
        seen_pairs: set[tuple[str, str]] = set()
        resolved_titles: dict[tuple[str, str], str] = {}

        for entry in entries:
            task_id = str(entry.get("taskId") or "").strip()
            index = int(entry.get("index", 0))
            ver = entry.get("version") or None
            prod = self.resolve_accepted_product(task_id, index, ver)
            platforms = entry.get("platforms")
            if not isinstance(platforms, list) or not platforms:
                continue
            title = str(entry.get("title") or prod["copy"]["title"] or prod["title"]).strip()
            description = str(entry.get("description") if entry.get("description") is not None else prod["copy"]["fullDescription"]).strip()
            if raw_mode == "immediate":
                entry_scheduled_at = None
            elif "scheduledAt" in entry and entry.get("scheduledAt") not in (None, "", 0, False):
                entry_scheduled_at = parse_scheduled_at(entry.get("scheduledAt"), now=now, require_future=True)
            else:
                entry_scheduled_at = batch_scheduled_at
            person = people.get(prod["personId"]) if prod["personId"] else None
            bindings = normalize_bindings((person or {}).get("platform_bindings"))
            manual = (person or {}).get("platform_accounts") or {}

            for pkey in platforms:
                pkey = str(pkey).strip()
                if pkey not in PLATFORM_KEY_TO_CN:
                    raise ValueError(f"不支持的平台：{pkey}")
                pair = (prod["productKey"], pkey)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                resolved_titles[pair] = prod["title"]

                override_account_id = str((entry.get("accountIds") or {}).get(pkey) or "").strip()
                binding = bindings.get(pkey)
                manual_id = str(manual.get(pkey) or "").strip()
                live = None
                if override_account_id:
                    live = self._find_account(override_account_id, accounts)
                elif binding:
                    live = self._find_account(binding["accountId"], accounts)
                elif manual_id:
                    live = next((a for a in accounts if a.get("platform") == pkey and manual_id in (a.get("id"), a.get("authorId"))), None)

                account_id = override_account_id or (binding or {}).get("accountId") or (live or {}).get("id") or ""
                if not account_id:
                    raise ValueError(f"数字人「{prod['personName'] or '未命名'}」尚未绑定{PLATFORM_KEY_TO_CN[pkey]}的蚁小二账号。")
                if live is not None and not live.get("online"):
                    raise ValueError(f"{PLATFORM_KEY_TO_CN[pkey]}账号「{live.get('name') or account_id}」登录已过期，请先到蚁小二扫码。")

                account_name = (live or {}).get("name") or (binding or {}).get("accountName") or account_id
                is_sched = entry_scheduled_at is not None
                sched_str = format_schedule_time(entry_scheduled_at) if is_sched else ""
                vis_cn = "私密" if visibility == "private" else "公开"
                ch_cn = "本机客户端" if channel == "local" else "云发布"
                atomic_items.append({
                    "id": uuid.uuid4().hex[:12],
                    "productKey": prod["productKey"],
                    "taskId": prod["taskId"],
                    "index": prod["index"],
                    "version": prod["version"],
                    "revision": int(prod.get("revision") or 1),
                    "institutionName": prod["institutionName"],
                    "personId": prod["personId"],
                    "personName": prod["personName"],
                    "videoPath": prod["videoPath"],
                    "coverPath": prod["coverPath"],
                    "videoSha256": prod.get("videoSha256") or "",
                    "coverSha256": prod.get("coverSha256") or "",
                    "coverUrl": prod["coverUrl"],
                    "title": title,
                    "description": description,
                    "platform": pkey,
                    "platformName": PLATFORM_KEY_TO_CN[pkey],
                    "accountId": account_id,
                    "accountName": account_name,
                    "visibility": visibility,
                    "channel": channel,
                    "aiDeclaration": ai_declaration,
                    "status": "scheduled" if is_sched else "queued",
                    "step": "定时待发" if is_sched else "排队中",
                    "message": f"已定时，将于 {sched_str} 自动发布" if is_sched else "已加入发布队列，等待执行",
                    "scheduledAt": entry_scheduled_at,
                    "triggeredAt": None,
                    "taskSetId": "",
                    "historyTaskSetIds": [],
                    "publishUrl": "",
                    "remoteStatus": None,
                    "attempts": 0,
                    "created": now,
                    "updated": now,
                    "publishedAt": None,
                    "nextPollAt": 0.0,
                    "pollStartedAt": 0.0,
                    "events": [{
                        "time": now,
                        "kind": "info",
                        "message": (
                            f"已创建{PLATFORM_KEY_TO_CN[pkey]}定时发布任务，预定 {sched_str} 自动发布（{vis_cn} · {ch_cn}）"
                            if is_sched
                            else f"已提交{PLATFORM_KEY_TO_CN[pkey]}发布任务（{vis_cn} · {ch_cn}）"
                        ),
                    }],
                })

        if not atomic_items:
            raise ValueError("没有可提交的发布子项，请检查目标平台勾选情况。")

        has_scheduled = any(i.get("status") == "scheduled" for i in atomic_items)
        batch = {
            "id": batch_id,
            "created": now,
            "updated": now,
            "channel": channel,
            "visibility": visibility,
            "aiDeclaration": ai_declaration,
            "scheduleMode": "scheduled" if has_scheduled else "immediate",
            "scheduledAt": batch_scheduled_at,
            "createdBy": str(values.get("_actorId") or ""),
            "createdByName": str(values.get("_actorName") or ""),
            "uploadedVideos": {},
            "platformCircuitBreakers": {},
            "items": atomic_items,
        }
        with self.app.transaction():
            existing_statuses = self.product_statuses()
            for item in atomic_items:
                pkey = item["platform"]
                pk = item["productKey"]
                existing = ((existing_statuses.get(pk) or {}).get("platforms") or {}).get(pkey)
                prod_title = resolved_titles.get((pk, pkey)) or item["title"]
                if existing and existing.get("status") in ACTIVE_ITEM_STATUSES:
                    raise ValueError(f"「{prod_title}」在{PLATFORM_KEY_TO_CN[pkey]}已有发布任务进行中，请勿重复提交。")
                if existing and existing.get("status") == "scheduled":
                    sched_txt = format_schedule_time(existing.get("scheduledAt"))
                    raise ValueError(f"「{prod_title}」在{PLATFORM_KEY_TO_CN[pkey]}已设定时发布（{sched_txt or '待触发'}），请先改期或取消后再提交。")
                if existing and existing.get("status") == "needs_verification":
                    raise ValueError(f"「{prod_title}」在{PLATFORM_KEY_TO_CN[pkey]}存在状态不明待核实的发布记录，请先在发布任务中核实，避免重复发帖。")
                if existing and existing.get("status") == "paused":
                    raise ValueError(f"「{prod_title}」在{PLATFORM_KEY_TO_CN[pkey]}有因风控熔断暂停的发布项，请先在发布任务中处理后恢复。")
            self._save_batch(batch)
        self.tick()
        return self.public_batch(batch)

    def _assert_no_conflicting_publish_locked(self, product_key_val: str, platform_key: str, *, exclude_item_id: str = "") -> None:
        """Must be called inside self.app.transaction()."""
        for b in self.batches():
            for other in b.get("items") or []:
                if exclude_item_id and other.get("id") == exclude_item_id:
                    continue
                if other.get("productKey") != product_key_val or other.get("platform") != platform_key:
                    continue
                st = other.get("status")
                if st in ACTIVE_ITEM_STATUSES:
                    raise ValueError(f"该成品在{PLATFORM_KEY_TO_CN.get(platform_key, platform_key)}已有发布任务进行中，请勿重复提交。")
                if st == "scheduled":
                    sched_txt = format_schedule_time(other.get("scheduledAt"))
                    raise ValueError(f"该成品在{PLATFORM_KEY_TO_CN.get(platform_key, platform_key)}已设定时发布（{sched_txt or '待触发'}），请先取消或改期。")
                if st == "needs_verification":
                    raise ValueError(f"该成品在{PLATFORM_KEY_TO_CN.get(platform_key, platform_key)}存在待核实的发布记录，请先核实结果，避免重复发帖。")
                if st == "paused":
                    raise ValueError(f"该成品在{PLATFORM_KEY_TO_CN.get(platform_key, platform_key)}有因风控熔断暂停的发布项，请先处理后恢复。")

    def _reconcile_item_remote_status(
        self,
        batch_id: str,
        item: dict[str, Any],
        *,
        apply_failed: bool = False,
        source_label: str = "防重发反查",
    ) -> dict[str, Any]:
        """Query Yixiaoer across all known taskSetIds for an item before retrying or on refresh."""
        tids = collect_item_task_set_ids(item)
        if not tids:
            return {"checked": False, "outcome": "none", "taskSetId": "", "result": None}
        provider = self.make_provider({"channel": item.get("channel")})
        account_id = str(item.get("accountId") or "")
        latest_failed: tuple[str, dict[str, Any]] | None = None
        first_error: tuple[str, str] | None = None
        for tid in tids:
            try:
                res = provider.query_details(tid, account_id=account_id)
            except Exception as exc:
                if first_error is None:
                    first_error = (tid, str(exc))
                continue
            state = res.get("state")
            if state == "published":
                ev_suffix = "并拦截重发" if source_label == "防重发反查" else ""
                self._apply_poll_result(
                    batch_id,
                    item["id"],
                    res,
                    resolved_task_set_id=tid,
                    reconciled_event=f"{source_label}：蚁小二原单（{tid}）已发布成功，已自动同步为「已发布」{ev_suffix}",
                )
                return {"checked": True, "outcome": "published", "taskSetId": tid, "result": res}
            if state == "polling":
                if item.get("status") in ("polling", "needs_verification"):
                    self._apply_poll_result(batch_id, item["id"], res, resolved_task_set_id=tid)
                else:
                    now = time.time()
                    is_reviewing = bool(res.get("reviewing"))
                    next_step = "平台审核中" if is_reviewing else "等待平台确认"
                    next_interval = (REVIEW_POLL_INTERVAL_SECONDS if is_reviewing else POLL_INTERVAL_SECONDS) if self.jitter else 0.0
                    ev_tail = "，已恢复跟踪并拦截重发" if source_label == "防重发反查" else "，已自动恢复跟踪"
                    state_desc = "已推送至平台，正在审核放出" if is_reviewing else "仍在平台处理中"
                    self._update_item(
                        batch_id,
                        item["id"],
                        status="polling",
                        step=next_step,
                        message=self.app.redact(str(res.get("message") or ("已推送至平台，等待平台审核放出…" if is_reviewing else "蚁小二原单仍在处理中，已恢复跟踪…")))[:600],
                        taskSetId=tid,
                        remoteStatus=res.get("rawStatus"),
                        pollStartedAt=now,
                        nextPollAt=now + next_interval,
                        errorCategory="",
                        errorLabel="",
                        errorActionHint="",
                        record_task_set_id=tid,
                        event=f"{source_label}：蚁小二原单（{tid}）{state_desc}{ev_tail}",
                        event_kind="info" if is_reviewing else "warning",
                    )
                return {"checked": True, "outcome": "polling", "taskSetId": tid, "result": res}
            if latest_failed is None:
                latest_failed = (tid, res)

        if first_error is not None:
            return {
                "checked": True,
                "outcome": "error",
                "taskSetId": first_error[0],
                "error": first_error[1],
                "result": None,
            }
        if apply_failed and latest_failed is not None:
            self._apply_poll_result(batch_id, item["id"], latest_failed[1], resolved_task_set_id=latest_failed[0])
        return {
            "checked": True,
            "outcome": "failed",
            "taskSetId": latest_failed[0] if latest_failed else tids[0],
            "result": latest_failed[1] if latest_failed else None,
        }

    def retry_item_with_meta(self, batch_id: str, item_id: str) -> dict[str, Any]:
        batch = self.read(self._batch_path(batch_id), None)
        if not batch:
            raise ValueError("发布批次不存在。")
        item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
        if not item:
            raise ValueError("发布子项不存在。")
        if item.get("status") in ACTIVE_ITEM_STATUSES:
            raise ValueError("该条正在发布中，无需重复重试。")
        if item.get("status") == "published":
            raise ValueError("该条已发布成功，无需重试。")
        if item.get("status") == "needs_verification" or (item.get("taskSetId") and item.get("step") == "查询超时"):
            raise ValueError("该条发布状态不明，禁止一键盲目重试。请先点击「刷新状态」或核实蚁小二后台，再选择「标记已提交/填单号」或「确认未发出·强制重发」。")

        reconciled = self._reconcile_item_remote_status(batch_id, item, apply_failed=False)
        if reconciled["outcome"] == "published":
            latest = self.read(self._batch_path(batch_id), batch)
            return {
                "batch": self.public_batch(latest),
                "retried": False,
                "reconciled": "published",
                "message": "防重发拦截：蚁小二原单已发布成功，已自动同步为「已发布」，未重复发送。",
            }
        if reconciled["outcome"] == "polling":
            latest = self.read(self._batch_path(batch_id), batch)
            return {
                "batch": self.public_batch(latest),
                "retried": False,
                "reconciled": "polling",
                "message": "防重发拦截：蚁小二原单仍在平台处理中，已恢复状态跟踪，未重复发送。",
            }
        if reconciled["outcome"] == "error":
            err_txt = self.app.redact(str(reconciled.get("error") or ""))[:180]
            raise ValueError(f"重试前反查蚁小二原单状态失败（{err_txt}），为防重复发帖已拦截重发，请稍后点「刷新状态」或在蚁小二后台核实。")

        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item:
                raise ValueError("发布子项不存在。")
            if item.get("status") in ACTIVE_ITEM_STATUSES:
                raise ValueError("该条正在发布中，无需重复重试。")
            if item.get("status") == "published":
                return {
                    "batch": self.public_batch(batch),
                    "retried": False,
                    "reconciled": "published",
                    "message": "该条已发布成功，无需重复发送。",
                }
            if item.get("status") == "needs_verification" or (item.get("taskSetId") and item.get("step") == "查询超时"):
                raise ValueError("该条发布状态不明，禁止一键盲目重试。请先点击「刷新状态」或核实蚁小二后台，再选择「标记已提交/填单号」或「确认未发出·强制重发」。")
            self._assert_no_conflicting_publish_locked(item.get("productKey", ""), item.get("platform", ""), exclude_item_id=item_id)
            now = time.time()
            self._clear_account_recent_offline(str(item.get("accountId") or ""))
            if item.get("taskSetId"):
                record_item_task_set_id(item, item["taskSetId"])
            item.update(
                status="queued",
                step="排队中",
                message="已重新加入发布队列",
                taskSetId="",
                remoteStatus=None,
                errorCategory="",
                errorLabel="",
                errorActionHint="",
                nextPollAt=0.0,
                pollStartedAt=0.0,
                updated=now,
            )
            item.setdefault("events", []).append({"time": now, "kind": "info", "message": "手动发起重试（已反查旧单确认未发出）" if reconciled["checked"] else "手动发起重试"})
            item["events"] = item["events"][-40:]
            self._save_batch(batch)
        self.tick()
        return {
            "batch": self.public_batch(batch),
            "retried": True,
            "reconciled": "",
            "message": "已重新加入发布队列",
        }

    def retry_item(self, batch_id: str, item_id: str) -> dict[str, Any]:
        return self.retry_item_with_meta(batch_id, item_id)["batch"]

    def confirm_submitted(
        self,
        batch_id: str,
        item_id: str,
        *,
        task_set_id: str = "",
        publish_url: str = "",
        note: str = "",
    ) -> dict[str, Any]:
        """Resolve a needs_verification item after operator verifies Yixiaoer backend."""
        task_set_id = str(task_set_id or "").strip()
        publish_url = str(publish_url or "").strip()
        note = str(note or "").strip()[:300]
        if len(task_set_id) > 120 or any(c in task_set_id for c in "\r\n"):
            raise ValueError("远端任务单号格式不正确。")
        if publish_url and not re.match(r"^https?://", publish_url, re.I):
            raise ValueError("作品链接需以 http:// 或 https:// 开头。")
        should_tick = False
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item:
                raise ValueError("发布子项不存在。")
            if item.get("status") not in ("needs_verification", "failed"):
                raise ValueError("仅待核实或失败状态的发布项可执行人工核实登记。")
            now = time.time()
            if task_set_id:
                record_item_task_set_id(item, task_set_id)
                item.update(
                    status="polling",
                    step="等待平台确认",
                    message=f"已登记远端单号（{task_set_id}），正在查询平台最终结果…",
                    taskSetId=task_set_id,
                    errorCategory="",
                    errorLabel="",
                    errorActionHint="",
                    pollStartedAt=now,
                    nextPollAt=now,
                    updated=now,
                )
                msg = f"人工核实补录 taskSetId={task_set_id}" + (f"（{note}）" if note else "")
                item.setdefault("events", []).append({"time": now, "kind": "info", "message": msg})
                should_tick = True
            else:
                item.update(
                    status="published",
                    step="已发布（人工核实）",
                    message=note or "运营已在蚁小二后台核实确认已提交/发布。",
                    publishUrl=publish_url or item.get("publishUrl") or "",
                    publishedAt=now,
                    updated=now,
                )
                msg = "运营已核实并标记为已提交/已发布" + (f"（{note}）" if note else "")
                item.setdefault("events", []).append({"time": now, "kind": "info", "message": msg})
            item["events"] = item["events"][-40:]
            self._save_batch(batch)
        if should_tick:
            self.tick()
        return self.public_batch(batch)

    def force_retry_item(self, batch_id: str, item_id: str, *, confirmed: bool = False) -> dict[str, Any]:
        """Allow explicit force-resend from needs_verification only after operator confirms nothing was posted."""
        if not confirmed:
            raise ValueError("强制重发前必须显式确认已在蚁小二后台核实未发帖。")
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item:
                raise ValueError("发布子项不存在。")
            if item.get("status") != "needs_verification":
                raise ValueError("仅状态不明·待核实的发布项需要强制重发。")
            self._assert_no_conflicting_publish_locked(item.get("productKey", ""), item.get("platform", ""), exclude_item_id=item_id)
            now = time.time()
            self._clear_account_recent_offline(str(item.get("accountId") or ""))
            if item.get("taskSetId"):
                record_item_task_set_id(item, item["taskSetId"])
            item.update(
                status="queued",
                step="排队中",
                message="运营已核实未发帖，已重新加入发布队列",
                taskSetId="",
                remoteStatus=None,
                errorCategory="",
                errorLabel="",
                errorActionHint="",
                nextPollAt=0.0,
                pollStartedAt=0.0,
                updated=now,
            )
            item.setdefault("events", []).append({"time": now, "kind": "warning", "message": "运营已核实后台未发出，确认强制重发"})
            item["events"] = item["events"][-40:]
            self._save_batch(batch)
        self.tick()
        return self.public_batch(batch)

    def refresh_item(self, batch_id: str, item_id: str) -> dict[str, Any]:
        batch = self.read(self._batch_path(batch_id), None)
        if not batch:
            raise ValueError("发布批次不存在。")
        item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
        if not item:
            raise ValueError("发布子项不存在。")
        tids = collect_item_task_set_ids(item)
        if not tids:
            raise ValueError("该条尚未提交到蚁小二平台，暂无远端任务编号可查询。")
        rec = self._reconcile_item_remote_status(batch_id, item, apply_failed=True, source_label="手动刷新状态")
        if rec["outcome"] == "error":
            raise PublishError(f"查询蚁小二状态失败：{rec.get('error') or '未知错误'}")
        return self.public_batch(self.read(self._batch_path(batch_id), batch))

    def refresh_product_items(self, product_key_val: str) -> dict[str, Any]:
        """Refresh all non-published remote publish records for a single product across batches."""
        pk = str(product_key_val or "").strip()
        if not pk:
            raise ValueError("缺少作品标识（productKey）。")
        targets: list[tuple[str, dict[str, Any]]] = []
        for batch in self.batches():
            bid = str(batch.get("id") or "")
            if not bid:
                continue
            for item in batch.get("items") or []:
                if item.get("productKey") != pk:
                    continue
                if item.get("status") == "published":
                    continue
                if collect_item_task_set_ids(item):
                    targets.append((bid, dict(item)))
        checked = 0
        synced_published = 0
        synced_polling = 0
        errors: list[dict[str, str]] = []
        for bid, item in targets:
            apply_failed = item.get("status") == "needs_verification"
            rec = self._reconcile_item_remote_status(
                bid,
                item,
                apply_failed=apply_failed,
                source_label="手动同步状态",
            )
            if rec["outcome"] == "error":
                errors.append({"itemId": str(item.get("id") or ""), "error": self.app.redact(str(rec.get("error") or ""))[:240]})
            elif rec["checked"]:
                checked += 1
                if rec["outcome"] == "published":
                    synced_published += 1
                elif rec["outcome"] == "polling":
                    synced_polling += 1
        return {
            "productKey": pk,
            "checked": checked,
            "syncedPublished": synced_published,
            "syncedPolling": synced_polling,
            "errors": errors,
            "productStatus": self.product_statuses().get(pk),
        }

    def resume_platform_circuit(self, batch_id: str, platform: str) -> dict[str, Any]:
        """Reset a tripped per-platform risk circuit breaker and resume paused items."""
        pkey = str(platform or "").strip()
        if pkey not in PLATFORM_KEY_TO_CN:
            raise ValueError(f"不支持的平台：{pkey}")
        resumed = 0
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            now = time.time()
            breakers = batch.setdefault("platformCircuitBreakers", {})
            breakers[pkey] = {
                "tripped": False,
                "trippedAt": 0.0,
                "consecutiveCount": 0,
                "accounts": [],
                "reason": "",
                "resumedAt": now,
            }
            for item in batch.get("items") or []:
                if item.get("platform") != pkey or item.get("status") != "paused":
                    continue
                item.update(
                    status="queued",
                    step="排队中",
                    message="已解除风控熔断，重新加入发布队列",
                    errorCategory="",
                    errorLabel="",
                    errorActionHint="",
                    nextPollAt=0.0,
                    pollStartedAt=0.0,
                    updated=now,
                )
                item.setdefault("events", []).append({"time": now, "kind": "info", "message": "手动解除同平台风控熔断，恢复排队发布"})
                item["events"] = item["events"][-40:]
                resumed += 1
            self._save_batch(batch)
        if resumed > 0:
            self.tick()
        return {
            "batch": self.public_batch(batch),
            "platform": pkey,
            "platformName": PLATFORM_KEY_TO_CN[pkey],
            "resumed": resumed,
        }

    def reschedule_item(self, batch_id: str, item_id: str, *, scheduled_at: Any) -> dict[str, Any]:
        """Update the scheduled time of a pending scheduled item or a failed item (e.g. missed schedule)."""
        now = float(self._now())
        new_ts = parse_scheduled_at(scheduled_at, now=now, require_future=True)
        if new_ts is None:
            raise ValueError("请选择有效的未来发布时间。")
        new_str = format_schedule_time(new_ts)
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item:
                raise ValueError("发布子项不存在。")
            st = item.get("status")
            if st not in ("scheduled", "failed"):
                raise ValueError("仅「定时待发」或「发布失败 / 错过定时」的子项支持修改定时时间。")
            if st == "failed" and collect_item_task_set_ids(item):
                raise ValueError("该失败项已有蚁小二远端单号，为防重复发帖请先「刷新状态」或点「重试」反查。")
            self._assert_no_conflicting_publish_locked(item.get("productKey", ""), item.get("platform", ""), exclude_item_id=item_id)
            old_str = format_schedule_time(item.get("scheduledAt"))
            item.update(
                status="scheduled",
                step="定时待发",
                message=f"已定时，将于 {new_str} 自动发布",
                scheduledAt=new_ts,
                triggeredAt=None,
                errorCategory="",
                errorLabel="",
                errorActionHint="",
                nextPollAt=0.0,
                pollStartedAt=0.0,
                updated=now,
            )
            ev_msg = f"修改定时发布时间：{old_str} → {new_str}" if old_str else f"重新设定定时发布时间：{new_str}"
            item.setdefault("events", []).append({"time": now, "kind": "info", "message": ev_msg})
            item["events"] = item["events"][-40:]
            batch["scheduleMode"] = "scheduled"
            self._save_batch(batch)
        return self.public_batch(batch)

    def cancel_scheduled_item(self, batch_id: str, item_id: str) -> dict[str, Any]:
        """Cancel a single pending scheduled publish item before it fires."""
        now = float(self._now())
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item:
                raise ValueError("发布子项不存在。")
            if item.get("status") != "scheduled":
                raise ValueError("仅尚未触发的「定时待发」子项可以取消定时。")
            old_str = format_schedule_time(item.get("scheduledAt"))
            item.update(
                status="cancelled",
                step="已取消",
                message=f"已手动取消定时发布（原定 {old_str}）" if old_str else "已手动取消定时发布",
                errorCategory="",
                errorLabel="",
                errorActionHint="",
                updated=now,
            )
            item.setdefault("events", []).append({
                "time": now,
                "kind": "warning",
                "message": f"手动取消定时发布（原定 {old_str}）" if old_str else "手动取消定时发布",
            })
            item["events"] = item["events"][-40:]
            self._save_batch(batch)
        return self.public_batch(batch)

    def trigger_scheduled_item_now(self, batch_id: str, item_id: str) -> dict[str, Any]:
        """Immediately trigger a pending scheduled item without waiting for scheduledAt."""
        now = float(self._now())
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item:
                raise ValueError("发布子项不存在。")
            if item.get("status") != "scheduled":
                raise ValueError("仅「定时待发」状态的子项支持立即发布。")
            ok_media, media_err = self._refresh_item_product_paths(item)
            if not ok_media:
                raise ValueError(f"原成品不可用，无法立即发布：{media_err}")
            self._assert_no_conflicting_publish_locked(item.get("productKey", ""), item.get("platform", ""), exclude_item_id=item_id)
            old_str = format_schedule_time(item.get("scheduledAt"))
            item.update(
                status="queued",
                step="排队中",
                message="已手动提前触发，正在排队发布",
                triggeredAt=now,
                errorCategory="",
                errorLabel="",
                errorActionHint="",
                nextPollAt=0.0,
                pollStartedAt=0.0,
                updated=now,
            )
            item.setdefault("events", []).append({
                "time": now,
                "kind": "info",
                "message": f"手动提前立即发布（原定 {old_str}）" if old_str else "手动提前立即发布",
            })
            item["events"] = item["events"][-40:]
            self._save_batch(batch)
        self.tick()
        return self.public_batch(batch)

    def cancel_batch_scheduled(
        self,
        batch_id: str,
        *,
        item_ids: list[str] | None = None,
        product_keys: list[str] | None = None,
    ) -> dict[str, Any]:
        """Cancel all (or selected) pending scheduled items in a batch."""
        item_id_set = {str(x).strip() for x in (item_ids or []) if str(x).strip()} if item_ids else None
        product_key_set = {str(x).strip() for x in (product_keys or []) if str(x).strip()} if product_keys else None
        now = float(self._now())
        cancelled = 0
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            for item in batch.get("items") or []:
                if item_id_set is not None and item.get("id") not in item_id_set:
                    continue
                if product_key_set is not None and item.get("productKey") not in product_key_set:
                    continue
                if item.get("status") != "scheduled":
                    continue
                old_str = format_schedule_time(item.get("scheduledAt"))
                item.update(
                    status="cancelled",
                    step="已取消",
                    message=f"已批量取消定时发布（原定 {old_str}）" if old_str else "已批量取消定时发布",
                    errorCategory="",
                    errorLabel="",
                    errorActionHint="",
                    updated=now,
                )
                item.setdefault("events", []).append({
                    "time": now,
                    "kind": "warning",
                    "message": f"批量取消定时发布（原定 {old_str}）" if old_str else "批量取消定时发布",
                })
                item["events"] = item["events"][-40:]
                cancelled += 1
            if cancelled > 0:
                self._save_batch(batch)
        return {"batch": self.public_batch(batch), "cancelled": cancelled}

    def reschedule_batch_scheduled(
        self,
        batch_id: str,
        *,
        scheduled_at: Any,
        item_ids: list[str] | None = None,
        product_keys: list[str] | None = None,
        include_missed: bool = True,
    ) -> dict[str, Any]:
        """Batch-reschedule pending scheduled (and optionally schedule_missed failed) items in a batch."""
        now = float(self._now())
        new_ts = parse_scheduled_at(scheduled_at, now=now, require_future=True)
        if new_ts is None:
            raise ValueError("请选择有效的未来发布时间。")
        new_str = format_schedule_time(new_ts)
        item_id_set = {str(x).strip() for x in (item_ids or []) if str(x).strip()} if item_ids else None
        product_key_set = {str(x).strip() for x in (product_keys or []) if str(x).strip()} if product_keys else None
        rescheduled = 0
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            for item in batch.get("items") or []:
                if item_id_set is not None and item.get("id") not in item_id_set:
                    continue
                if product_key_set is not None and item.get("productKey") not in product_key_set:
                    continue
                st = item.get("status")
                can_reschedule_missed = (
                    include_missed
                    and st == "failed"
                    and item.get("errorCategory") == "schedule_missed"
                    and not collect_item_task_set_ids(item)
                )
                if st != "scheduled" and not can_reschedule_missed:
                    continue
                self._assert_no_conflicting_publish_locked(
                    item.get("productKey", ""),
                    item.get("platform", ""),
                    exclude_item_id=str(item.get("id") or ""),
                )
                old_str = format_schedule_time(item.get("scheduledAt"))
                item.update(
                    status="scheduled",
                    step="定时待发",
                    message=f"已定时，将于 {new_str} 自动发布",
                    scheduledAt=new_ts,
                    triggeredAt=None,
                    errorCategory="",
                    errorLabel="",
                    errorActionHint="",
                    nextPollAt=0.0,
                    pollStartedAt=0.0,
                    updated=now,
                )
                ev_msg = f"批量修改定时发布时间：{old_str} → {new_str}" if old_str else f"批量设定定时发布时间：{new_str}"
                item.setdefault("events", []).append({"time": now, "kind": "info", "message": ev_msg})
                item["events"] = item["events"][-40:]
                rescheduled += 1
            if rescheduled > 0:
                batch["scheduleMode"] = "scheduled"
                self._save_batch(batch)
        return {"batch": self.public_batch(batch), "rescheduled": rescheduled, "scheduledAt": new_ts}

    def trigger_batch_scheduled_now(
        self,
        batch_id: str,
        *,
        item_ids: list[str] | None = None,
        product_keys: list[str] | None = None,
    ) -> dict[str, Any]:
        """Immediately trigger pending scheduled items in a batch (or for specific works)."""
        now = float(self._now())
        item_id_set = {str(x).strip() for x in (item_ids or []) if str(x).strip()} if item_ids else None
        product_key_set = {str(x).strip() for x in (product_keys or []) if str(x).strip()} if product_keys else None
        triggered = 0
        skipped: list[dict[str, str]] = []
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            for item in batch.get("items") or []:
                if item_id_set is not None and item.get("id") not in item_id_set:
                    continue
                if product_key_set is not None and item.get("productKey") not in product_key_set:
                    continue
                if item.get("status") != "scheduled":
                    continue
                ok_media, media_err = self._refresh_item_product_paths(item)
                if not ok_media:
                    skipped.append({"itemId": str(item.get("id") or ""), "reason": media_err})
                    continue
                try:
                    self._assert_no_conflicting_publish_locked(
                        item.get("productKey", ""),
                        item.get("platform", ""),
                        exclude_item_id=str(item.get("id") or ""),
                    )
                except ValueError as exc:
                    skipped.append({"itemId": str(item.get("id") or ""), "reason": str(exc)})
                    continue
                old_str = format_schedule_time(item.get("scheduledAt"))
                item.update(
                    status="queued",
                    step="排队中",
                    message="已手动提前触发，正在排队发布",
                    triggeredAt=now,
                    errorCategory="",
                    errorLabel="",
                    errorActionHint="",
                    nextPollAt=0.0,
                    pollStartedAt=0.0,
                    updated=now,
                )
                item.setdefault("events", []).append({
                    "time": now,
                    "kind": "info",
                    "message": f"手动提前立即发布（原定 {old_str}）" if old_str else "手动提前立即发布",
                })
                item["events"] = item["events"][-40:]
                triggered += 1
            if triggered > 0:
                self._save_batch(batch)
        if triggered > 0:
            self.tick()
        return {"batch": self.public_batch(batch), "triggered": triggered, "skipped": skipped}

    def delete_batch(self, batch_id: str) -> dict[str, Any]:
        with self.app.transaction():
            path = self._batch_path(batch_id)
            batch = self.read(path, None)
            if not batch:
                raise ValueError("发布批次不存在。")
            if any(i.get("status") in ACTIVE_ITEM_STATUSES for i in batch.get("items") or []):
                raise ValueError("该批次还有发布任务进行中，请完成后再删除记录。")
            if any(i.get("status") == "scheduled" for i in batch.get("items") or []):
                raise ValueError("该批次还有未触发的定时发布任务，请先取消定时后再删除记录。")
            path.unlink(missing_ok=True)
            if hasattr(self.app, "store"):
                self.app.store.delete_publish_batch(batch_id)
        return {"deleted": True, "id": batch_id}

    def retry_batch_failed(
        self,
        batch_id: str,
        *,
        item_ids: list[str] | None = None,
        product_keys: list[str] | None = None,
        skip_risk_control: bool = False,
    ) -> dict[str, Any]:
        """Safely retry failed items in a batch (pre-checks remote status to prevent duplicates)."""
        item_id_set = {str(x).strip() for x in (item_ids or []) if str(x).strip()} if item_ids else None
        product_key_set = {str(x).strip() for x in (product_keys or []) if str(x).strip()} if product_keys else None
        batch_snapshot = self.read(self._batch_path(batch_id), None)
        if not batch_snapshot:
            raise ValueError("发布批次不存在。")

        retried = 0
        skipped_verify = 0
        skipped_risk = 0
        reconciled_published = 0
        reconciled_polling = 0
        skipped: list[dict[str, str]] = []
        verified_retry_ids: set[str] = set()

        for item in batch_snapshot.get("items") or []:
            if item_id_set is not None and item.get("id") not in item_id_set:
                continue
            if product_key_set is not None and item.get("productKey") not in product_key_set:
                continue
            st = item.get("status")
            if st == "needs_verification" or (item.get("taskSetId") and item.get("step") == "查询超时"):
                skipped_verify += 1
                continue
            if st != "failed":
                continue
            if skip_risk_control:
                cat = item.get("errorCategory") or classify_publish_error(str(item.get("message") or ""), status="failed")["category"]
                if cat == "risk_control":
                    skipped_risk += 1
                    continue
            rec = self._reconcile_item_remote_status(batch_id, item, apply_failed=False)
            if rec["outcome"] == "published":
                reconciled_published += 1
                continue
            if rec["outcome"] == "polling":
                reconciled_polling += 1
                continue
            if rec["outcome"] == "error":
                skipped.append({
                    "itemId": str(item.get("id") or ""),
                    "reason": f"反查蚁小二原单失败，为防重复发帖已跳过（{self.app.redact(str(rec.get('error') or ''))[:120]}）",
                })
                continue
            verified_retry_ids.add(str(item.get("id") or ""))

        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                raise ValueError("发布批次不存在。")
            now = time.time()
            for item in batch.get("items") or []:
                if str(item.get("id") or "") not in verified_retry_ids:
                    continue
                if item.get("status") != "failed":
                    continue
                try:
                    self._assert_no_conflicting_publish_locked(
                        item.get("productKey", ""),
                        item.get("platform", ""),
                        exclude_item_id=str(item.get("id") or ""),
                    )
                except ValueError as exc:
                    skipped.append({"itemId": str(item.get("id") or ""), "reason": str(exc)})
                    continue
                self._clear_account_recent_offline(str(item.get("accountId") or ""))
                if item.get("taskSetId"):
                    record_item_task_set_id(item, item["taskSetId"])
                item.update(
                    status="queued",
                    step="排队中",
                    message="批量重试：已重新加入发布队列",
                    taskSetId="",
                    remoteStatus=None,
                    errorCategory="",
                    errorLabel="",
                    errorActionHint="",
                    nextPollAt=0.0,
                    pollStartedAt=0.0,
                    updated=now,
                )
                item.setdefault("events", []).append({"time": now, "kind": "info", "message": "手动发起批量重试"})
                item["events"] = item["events"][-40:]
                retried += 1
            if retried > 0:
                self._save_batch(batch)
        if retried > 0:
            self.tick()
        latest = self.read(self._batch_path(batch_id), batch)
        return {
            "batch": self.public_batch(latest),
            "retried": retried,
            "reconciledPublished": reconciled_published,
            "reconciledPolling": reconciled_polling,
            "skippedRiskControl": skipped_risk,
            "skippedNeedsVerification": skipped_verify,
            "skipped": skipped,
        }

    def refresh_batch_items(
        self,
        batch_id: str,
        *,
        item_ids: list[str] | None = None,
        product_keys: list[str] | None = None,
    ) -> dict[str, Any]:
        """Refresh remote status for non-published items in a batch across all known taskSetIds."""
        item_id_set = {str(x).strip() for x in (item_ids or []) if str(x).strip()} if item_ids else None
        product_key_set = {str(x).strip() for x in (product_keys or []) if str(x).strip()} if product_keys else None
        batch = self.read(self._batch_path(batch_id), None)
        if not batch:
            raise ValueError("发布批次不存在。")
        targets = []
        for item in batch.get("items") or []:
            if item_id_set is not None and item.get("id") not in item_id_set:
                continue
            if product_key_set is not None and item.get("productKey") not in product_key_set:
                continue
            if collect_item_task_set_ids(item) and item.get("status") != "published":
                targets.append(dict(item))
        refreshed = 0
        synced_published = 0
        errors: list[dict[str, str]] = []
        for item in targets:
            rec = self._reconcile_item_remote_status(batch_id, item, apply_failed=True, source_label="批量刷新状态")
            if rec["outcome"] == "error":
                errors.append({"itemId": str(item.get("id") or ""), "error": self.app.redact(str(rec.get("error") or ""))[:240]})
            elif rec["checked"]:
                refreshed += 1
                if rec["outcome"] == "published":
                    synced_published += 1
        latest = self.read(self._batch_path(batch_id), batch)
        return {
            "batch": self.public_batch(latest),
            "refreshed": refreshed,
            "syncedPublished": synced_published,
            "errors": errors,
        }

    def _normalize_batch_ids(self, batch_ids: Any) -> list[str]:
        if not isinstance(batch_ids, list) or not batch_ids:
            raise ValueError("请至少勾选一个发布批次。")
        out: list[str] = []
        for raw in batch_ids:
            bid = str(raw or "").strip()
            if bid and bid not in out:
                out.append(bid)
        if not out:
            raise ValueError("请至少勾选一个发布批次。")
        if len(out) > 50:
            raise ValueError("单次最多批量操作 50 个批次。")
        return out

    def batch_retry_batches_failed(self, batch_ids: list[str], *, skip_risk_control: bool = False) -> dict[str, Any]:
        ids = self._normalize_batch_ids(batch_ids)
        total_retried = 0
        total_reconciled_published = 0
        total_reconciled_polling = 0
        total_skipped_risk = 0
        total_skipped_verify = 0
        batches_affected = 0
        skipped: list[dict[str, str]] = []
        for bid in ids:
            try:
                res = self.retry_batch_failed(bid, skip_risk_control=skip_risk_control)
            except ValueError as exc:
                skipped.append({"batchId": bid, "reason": str(exc)})
                continue
            if res["retried"] > 0 or res.get("reconciledPublished", 0) > 0:
                batches_affected += 1
            total_retried += int(res["retried"])
            total_reconciled_published += int(res.get("reconciledPublished") or 0)
            total_reconciled_polling += int(res.get("reconciledPolling") or 0)
            total_skipped_risk += int(res.get("skippedRiskControl") or 0)
            total_skipped_verify += int(res["skippedNeedsVerification"])
            for s in res.get("skipped") or []:
                skipped.append({"batchId": bid, **s})
        return {
            "retried": total_retried,
            "reconciledPublished": total_reconciled_published,
            "reconciledPolling": total_reconciled_polling,
            "skippedRiskControl": total_skipped_risk,
            "batchesAffected": batches_affected,
            "skippedNeedsVerification": total_skipped_verify,
            "skipped": skipped,
        }

    def batch_refresh_batches(self, batch_ids: list[str]) -> dict[str, Any]:
        ids = self._normalize_batch_ids(batch_ids)
        total_refreshed = 0
        total_synced_published = 0
        batches_affected = 0
        errors: list[dict[str, str]] = []
        for bid in ids:
            try:
                res = self.refresh_batch_items(bid)
            except ValueError as exc:
                errors.append({"batchId": bid, "error": str(exc)})
                continue
            if res["refreshed"] > 0:
                batches_affected += 1
            total_refreshed += int(res["refreshed"])
            total_synced_published += int(res.get("syncedPublished") or 0)
            for err in res.get("errors") or []:
                errors.append({"batchId": bid, **err})
        return {
            "refreshed": total_refreshed,
            "syncedPublished": total_synced_published,
            "batchesAffected": batches_affected,
            "errors": errors,
        }

    def batch_delete_batches(self, batch_ids: list[str]) -> dict[str, Any]:
        ids = self._normalize_batch_ids(batch_ids)
        deleted: list[str] = []
        skipped: list[dict[str, str]] = []
        for bid in ids:
            try:
                self.delete_batch(bid)
                deleted.append(bid)
            except ValueError as exc:
                skipped.append({"batchId": bid, "reason": str(exc)})
        return {"deleted": deleted, "skipped": skipped}

    # ---- Worker dispatch & execution ----
    def tick(self) -> None:
        settings = self.raw_settings()
        max_workers = settings["concurrency"]
        platform_interval = float(settings.get("platform_interval_seconds") or 0) if self.pacing else 0.0
        risk_cb_enabled = bool(settings.get("risk_circuit_breaker", True))
        now = float(self._now())
        self._process_due_scheduled_items(now)
        to_launch: list[tuple[str, str, str]] = []
        with self._dispatch_lock:
            running_count = len(self._running_items)
            if hasattr(self.app, "store") and hasattr(self.app.store, "pending_publish_work_detailed"):
                candidates = self.app.store.pending_publish_work_detailed(now)
            else:
                candidates = []
                for batch in self.batches():
                    for item in batch.get("items") or []:
                        st = item.get("status")
                        plat = str(item.get("platform") or "")
                        if st == "polling" and now >= float(item.get("nextPollAt") or 0):
                            candidates.append((batch["id"], item["id"], "poll", plat))
                        elif st == "queued":
                            candidates.append((batch["id"], item["id"], "execute", plat))
                candidates.sort(key=lambda x: 0 if x[2] == "poll" else 1)

            batch_cache: dict[str, dict[str, Any] | None] = {}
            inflight_counts: dict[tuple[str, str], int] = {}

            def _get_batch_cached(bid: str) -> dict[str, Any] | None:
                if bid not in batch_cache:
                    batch_cache[bid] = self.read(self._batch_path(bid), None)
                return batch_cache[bid]

            def _inflight_for(bid: str, plat: str) -> int:
                k = (bid, plat)
                if k not in inflight_counts:
                    b = _get_batch_cached(bid)
                    cnt = 0
                    for it in (b or {}).get("items") or []:
                        if it.get("platform") == plat and it.get("status") in ("checking", "uploading", "validating", "submitting", "polling"):
                            cnt += 1
                    inflight_counts[k] = cnt
                return inflight_counts[k]

            for batch_id, item_id, mode, plat in candidates:
                key = f"{batch_id}:{item_id}"
                if key in self._running_items:
                    continue
                if mode == "execute":
                    if running_count >= max_workers:
                        continue
                    if risk_cb_enabled and plat:
                        b_obj = _get_batch_cached(batch_id)
                        b_cb = ((b_obj or {}).get("platformCircuitBreakers") or {}).get(plat) or {}
                        if not b_cb.get("tripped"):
                            cc = int(b_cb.get("consecutiveCount") or 0)
                            inflight = _inflight_for(batch_id, plat)
                            if inflight > 0 and (cc + inflight) >= RISK_CIRCUIT_THRESHOLD:
                                continue
                    if platform_interval > 0 and plat:
                        next_allowed = self._platform_next_allowed_at.get(plat, 0.0)
                        if now < next_allowed:
                            continue
                        extra_jitter = random.uniform(0.3, 1.5) if self.jitter else 0.0
                        self._platform_next_allowed_at[plat] = now + platform_interval + extra_jitter
                    if risk_cb_enabled and plat:
                        inflight_counts[(batch_id, plat)] = _inflight_for(batch_id, plat) + 1
                    self._running_items.add(key)
                    running_count += 1
                    to_launch.append((batch_id, item_id, "execute"))
                else:
                    self._running_items.add(key)
                    to_launch.append((batch_id, item_id, "poll"))
        for batch_id, item_id, mode in to_launch:
            target = self._run_item if mode == "execute" else self._poll_item
            threading.Thread(target=target, args=(batch_id, item_id), daemon=True).start()
        self._maybe_launch_auto_reconcile(now)

    def _pick_auto_reconcile_candidate(self, now: float) -> tuple[str, str] | None:
        """Pick at most one recent failed/needs_verification item eligible for background Yixiaoer reconciliation."""
        cooldown = max(0.0, self.auto_reconcile_cooldown)
        cutoff = now - AUTO_RECONCILE_WINDOW_SECONDS
        raw_candidates: list[tuple[str, str, str, str, float]] = []
        if hasattr(self.app, "store") and hasattr(self.app.store, "reconcilable_failed_publish_items"):
            raw_candidates = self.app.store.reconcilable_failed_publish_items(now, window_seconds=AUTO_RECONCILE_WINDOW_SECONDS)
        else:
            resolved_pairs: set[tuple[str, str]] = set()
            all_batches = self.batches()
            for batch in all_batches:
                for item in batch.get("items") or []:
                    st = item.get("status")
                    if st == "published" or st in ACTIVE_ITEM_STATUSES:
                        resolved_pairs.add((str(item.get("productKey") or ""), str(item.get("platform") or "")))
            for batch in all_batches:
                bid = str(batch.get("id") or "")
                for item in batch.get("items") or []:
                    st = item.get("status")
                    pk = str(item.get("productKey") or "")
                    plat = str(item.get("platform") or "")
                    updated = float(item.get("updated") or item.get("created") or 0.0)
                    if st in ("failed", "needs_verification") and updated >= cutoff and (pk, plat) not in resolved_pairs:
                        raw_candidates.append((
                            bid,
                            str(item.get("id") or ""),
                            pk,
                            plat,
                            updated,
                        ))
            raw_candidates.sort(key=lambda r: r[4], reverse=True)

        if not raw_candidates:
            return None

        batch_cache: dict[str, dict[str, Any] | None] = {}
        for bid, iid, _pk, _plat, updated in raw_candidates:
            key = f"{bid}:{iid}"
            if key in self._running_items:
                continue
            if cooldown > 0.0 and (now - updated) < cooldown:
                continue
            last_checked = self._item_auto_reconcile_at.get(key, 0.0)
            if cooldown > 0.0 and (now - last_checked) < cooldown:
                continue
            if bid not in batch_cache:
                batch_cache[bid] = self.read(self._batch_path(bid), None)
            batch = batch_cache[bid]
            if not batch:
                continue
            item = next((i for i in batch.get("items") or [] if i.get("id") == iid), None)
            if not item or item.get("status") not in ("failed", "needs_verification"):
                continue
            if not collect_item_task_set_ids(item):
                continue
            return (bid, iid)
        return None

    def _maybe_launch_auto_reconcile(self, now: float) -> None:
        if self.auto_reconcile_cooldown < 0 or not self.api_key():
            return
        chosen: tuple[str, str] | None = None
        with self._dispatch_lock:
            if self._auto_reconcile_running:
                return
            if self.auto_reconcile_global_interval > 0.0 and (now - self._last_auto_reconcile_at) < self.auto_reconcile_global_interval:
                return
            chosen = self._pick_auto_reconcile_candidate(now)
            if not chosen:
                return
            bid, iid = chosen
            key = f"{bid}:{iid}"
            self._auto_reconcile_running = True
            self._last_auto_reconcile_at = now
            self._item_auto_reconcile_at[key] = now
            self._running_items.add(key)
        threading.Thread(target=self._auto_reconcile_item, args=chosen, daemon=True).start()

    def _auto_reconcile_item(self, batch_id: str, item_id: str) -> None:
        run_key = f"{batch_id}:{item_id}"
        try:
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                return
            item = next((i for i in batch.get("items") or [] if i.get("id") == item_id), None)
            if not item or item.get("status") not in ("failed", "needs_verification"):
                return
            self._reconcile_item_remote_status(
                batch_id,
                item,
                apply_failed=False,
                source_label="后台自动对账",
            )
        except Exception:
            pass
        finally:
            with self._dispatch_lock:
                self._running_items.discard(run_key)
                self._auto_reconcile_running = False

    def _update_item(
        self,
        batch_id: str,
        item_id: str,
        *,
        event: str = "",
        event_kind: str = "info",
        record_task_set_id: str = "",
        **patch,
    ) -> dict[str, Any] | None:
        with self.app.transaction():
            path = self._batch_path(batch_id)
            batch = self.read(path, None)
            if not batch:
                return None
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item:
                return None
            now = time.time()
            item.update(patch)
            if record_task_set_id:
                record_item_task_set_id(item, record_task_set_id)
            item["updated"] = now
            if event:
                safe_msg = self.app.redact(str(event))[:600]
                item.setdefault("events", []).append({"time": now, "kind": event_kind, "message": safe_msg})
                item["events"] = item["events"][-40:]
            self._save_batch(batch)
            return copy.deepcopy(item)

    def _reset_risk_control_streak(self, batch_id: str, platform: str) -> None:
        if not platform:
            return
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                return
            breakers = batch.get("platformCircuitBreakers")
            if not isinstance(breakers, dict) or platform not in breakers:
                return
            info = breakers.get(platform)
            if isinstance(info, dict) and not info.get("tripped") and info.get("consecutiveCount"):
                info["consecutiveCount"] = 0
                info["accounts"] = []
                self._save_batch(batch)

    def _record_risk_control_hit(self, batch_id: str, item: dict[str, Any]) -> bool:
        """Track consecutive distinct-account risk failures per batch+platform; trip breaker at threshold."""
        platform = str(item.get("platform") or "")
        account_id = str(item.get("accountId") or item.get("id") or "")
        if not platform:
            return False
        settings = self.raw_settings()
        if not settings.get("risk_circuit_breaker", True):
            return False
        tripped_now = False
        with self.app.transaction():
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                return False
            breakers = batch.setdefault("platformCircuitBreakers", {})
            info = breakers.get(platform)
            if not isinstance(info, dict):
                info = {"tripped": False, "trippedAt": 0.0, "consecutiveCount": 0, "accounts": [], "reason": ""}
                breakers[platform] = info
            accounts = list(info.get("accounts") or [])
            if account_id and account_id not in accounts:
                accounts.append(account_id)
            info["accounts"] = accounts[-20:]
            info["consecutiveCount"] = len(accounts)
            if not info.get("tripped") and len(accounts) >= RISK_CIRCUIT_THRESHOLD:
                now = time.time()
                plat_cn = PLATFORM_KEY_TO_CN.get(platform, platform)
                reason = f"{plat_cn}连续 {len(accounts)} 个账号触发平台风控验证，已自动暂停该平台剩余排队任务，避免继续撞墙。"
                info["tripped"] = True
                info["trippedAt"] = now
                info["reason"] = reason
                paused_n = 0
                for other in batch.get("items") or []:
                    if other.get("platform") == platform and other.get("status") == "queued":
                        other.update(
                            status="paused",
                            step="风控已暂停",
                            message=reason,
                            errorCategory="risk_control",
                            errorLabel="风控熔断已暂停",
                            errorActionHint="请先检查代理配置或到蚁小二「打开创作中心」过完验证后，点击顶部「解除熔断并继续」。",
                            updated=now,
                        )
                        other.setdefault("events", []).append({"time": now, "kind": "warning", "message": reason})
                        other["events"] = other["events"][-40:]
                        paused_n += 1
                info["pausedCount"] = paused_n
                tripped_now = True
            self._save_batch(batch)
        return tripped_now

    def _upload_lock(self, key: str) -> threading.Lock:
        with self._account_locks_guard:
            lock = self._upload_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._upload_locks[key] = lock
            return lock

    def _get_or_upload_video(self, batch_id: str, item: dict[str, Any], provider) -> dict[str, Any]:
        pkey = item["productKey"]
        vpath = Path(item["videoPath"])
        vsha = str(item.get("videoSha256") or "").strip()
        if not vsha and vpath.is_file():
            from product_archive import sha as file_sha
            vsha = file_sha(vpath)
        cache_key = f"{pkey}:{vsha}" if vsha else pkey
        with self._upload_lock(f"{batch_id}:{cache_key}"):
            batch = self.read(self._batch_path(batch_id), {})
            cached = (batch.get("uploadedVideos") or {}).get(cache_key)
            if isinstance(cached, dict) and cached.get("key"):
                return cached
            uploaded = provider.upload_file(vpath, platform_key=item["platform"], usage="video")
            with self.app.transaction():
                b = self.read(self._batch_path(batch_id), None)
                if b:
                    b.setdefault("uploadedVideos", {})[cache_key] = uploaded
                    self._save_batch(b)
            return uploaded

    def _run_item(self, batch_id: str, item_id: str) -> None:
        run_key = f"{batch_id}:{item_id}"
        try:
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                return
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item or item.get("status") != "queued":
                return
            account_lock = self._account_lock(str(item.get("accountId") or item_id))
            with account_lock:
                provider = self.make_provider({"channel": item.get("channel")})
                self._update_item(
                    batch_id,
                    item_id,
                    status="checking",
                    step="校验账号",
                    message="正在核验蚁小二账号登录状态…",
                    attempts=int(item.get("attempts") or 0) + 1,
                    event="开始校验账号在线状态",
                )
                accounts = provider.list_accounts()
                self._write_accounts_cache(accounts, preserve_recent_offline=True)
                live = self._find_account(item["accountId"], accounts)
                if not live:
                    raise PublishError("在蚁小二中未找到已绑定的目标账号，请先重新同步并绑定。")
                if not live.get("online"):
                    raise PublishError(f"账号「{live.get('name') or item['accountName']}」登录已过期，请先到蚁小二扫码后重试。")

                self._update_item(
                    batch_id,
                    item_id,
                    status="uploading",
                    step="上传素材",
                    message="正在上传视频与封面到蚁小二…",
                    event="账号在线，开始上传视频与封面",
                )
                video_meta = self._get_or_upload_video(batch_id, item, provider)
                from media_variants import ensure_cover_3x4
                raw_cover_path = Path(item["coverPath"])
                upload_cover_path = ensure_cover_3x4(raw_cover_path)
                cover_meta = provider.upload_file(upload_cover_path, platform_key=item["platform"], usage="cover")

                self._update_item(
                    batch_id,
                    item_id,
                    status="validating",
                    step="参数校验",
                    message="正在校验平台字段并执行预演…",
                    event="素材上传完成，开始校验参数与预演",
                )
                payload = build_video_payload(
                    platform_key=item["platform"],
                    account_id=item["accountId"],
                    video_meta=video_meta,
                    cover_meta=cover_meta,
                    title=item["title"],
                    description=item["description"],
                    channel=item.get("channel", "local"),
                    visibility=item.get("visibility", "private"),
                    ai_declaration=bool(item.get("aiDeclaration", True)),
                )
                try:
                    provider.validate_payload(item["platform"], payload)
                    provider.dry_run_publish(item["platform"], payload)
                except PublishError as exc:
                    fallback_desc = strip_plain_hashtags(item["description"]) if item["platform"] == "kuaishou" else item["description"]
                    if item["platform"] == "kuaishou" and fallback_desc != item["description"] and is_kuaishou_topic_error(exc):
                        self._update_item(
                            batch_id,
                            item_id,
                            message="快手话题库未匹配到部分自定义话题，已转为正文关键词重新校验…",
                            event="快手话题库未匹配到部分自定义 #话题，已自动去除 # 转为正文关键词并重新校验",
                            event_kind="warning",
                        )
                        payload = build_video_payload(
                            platform_key=item["platform"],
                            account_id=item["accountId"],
                            video_meta=video_meta,
                            cover_meta=cover_meta,
                            title=item["title"],
                            description=fallback_desc,
                            channel=item.get("channel", "local"),
                            visibility=item.get("visibility", "private"),
                            ai_declaration=bool(item.get("aiDeclaration", True)),
                        )
                        provider.validate_payload(item["platform"], payload)
                        provider.dry_run_publish(item["platform"], payload)
                    else:
                        raise

                if self.jitter:
                    time.sleep(random.uniform(0.4, 1.2))

                self._update_item(
                    batch_id,
                    item_id,
                    status="submitting",
                    step="提交发布",
                    message="预演通过，正在向平台提交发布任务…",
                    event="参数校验与预演通过，正式提交发布",
                )
                submitting_uncertain = True
                try:
                    submitted = provider.submit_publish(item["platform"], payload)
                except PublishError as exc:
                    if exc.code in ("YIXIAOER_TIMEOUT", "YIXIAOER_NETWORK_ERR") or "超时" in str(exc):
                        msg = self.app.redact(str(exc))[:500]
                        self._update_item(
                            batch_id,
                            item_id,
                            status="needs_verification",
                            step="状态不明 · 待核实",
                            message=f"提交发布超时或连接中断，无法确认是否已发帖，禁止自动重试。请先核实蚁小二后台。（{msg}）",
                            event=f"提交阶段异常，已转入待核实防重复发帖：{msg}",
                            event_kind="warning",
                        )
                        return
                    raise
                task_set_id = str(submitted.get("taskSetId") or "").strip()
                if not task_set_id:
                    self._update_item(
                        batch_id,
                        item_id,
                        status="needs_verification",
                        step="状态不明 · 待核实",
                        message="提交已返回但缺少 taskSetId，为避免重复发帖已转入待核实。请在蚁小二发布记录中核实后登记单号或确认重发。",
                        event="提交未返回 taskSetId，已转入待核实防重复发帖",
                        event_kind="warning",
                    )
                    return

                now = time.time()
                self._update_item(
                    batch_id,
                    item_id,
                    status="polling",
                    step="等待平台确认",
                    message="已提交至蚁小二，正在等待平台返回最终发布结果…",
                    taskSetId=task_set_id,
                    pollStartedAt=now,
                    nextPollAt=now + (4.0 if self.jitter else 0.0),
                    record_task_set_id=task_set_id,
                    event=f"任务已受理（taskSetId: {task_set_id}），等待平台确认",
                )
        except Exception as exc:
            msg = self.app.redact(str(exc))[:600]
            err_code = str(getattr(exc, "code", "") or "")
            err_info = classify_publish_error(msg, code=err_code, status="failed")
            updated_item = self._update_item(
                batch_id,
                item_id,
                status="failed",
                step="发布失败",
                message=msg,
                errorCategory=err_info["category"],
                errorLabel=err_info["label"],
                errorActionHint=err_info["actionHint"],
                event=f"发布失败：{msg}",
                event_kind="error",
            )
            if updated_item and err_info["category"] == "auth_expired":
                self._mark_account_offline(str(updated_item.get("accountId") or ""))
            elif updated_item and err_info["category"] == "risk_control":
                self._record_risk_control_hit(batch_id, updated_item)
        finally:
            with self._dispatch_lock:
                self._running_items.discard(run_key)

    def _apply_poll_result(
        self,
        batch_id: str,
        item_id: str,
        result: dict[str, Any],
        *,
        resolved_task_set_id: str = "",
        reconciled_event: str = "",
    ) -> None:
        state = result.get("state")
        msg = self.app.redact(str(result.get("message") or ""))[:600]
        now = time.time()
        extra_tid = {"taskSetId": resolved_task_set_id} if resolved_task_set_id else {}
        if state == "published":
            updated_item = self._update_item(
                batch_id,
                item_id,
                status="published",
                step="已发布",
                message=msg or "平台已确认发布成功",
                remoteStatus=result.get("rawStatus"),
                publishUrl=str(result.get("publishUrl") or ""),
                publishedAt=now,
                errorCategory="",
                errorLabel="",
                errorActionHint="",
                record_task_set_id=resolved_task_set_id,
                event=reconciled_event or f"发布成功：{msg or '平台已确认'}",
                **extra_tid,
            )
            if updated_item:
                self._reset_risk_control_streak(batch_id, str(updated_item.get("platform") or ""))
        elif state == "failed":
            err_info = classify_publish_error(msg or "平台返回发布失败", status="failed")
            updated_item = self._update_item(
                batch_id,
                item_id,
                status="failed",
                step="发布失败",
                message=msg or "平台返回发布失败",
                remoteStatus=result.get("rawStatus"),
                errorCategory=err_info["category"],
                errorLabel=err_info["label"],
                errorActionHint=err_info["actionHint"],
                record_task_set_id=resolved_task_set_id,
                event=f"平台发布失败：{msg or '请检查蚁小二发布记录'}",
                event_kind="error",
                **extra_tid,
            )
            if updated_item and err_info["category"] == "auth_expired":
                self._mark_account_offline(str(updated_item.get("accountId") or ""))
            elif updated_item and err_info["category"] == "risk_control":
                self._record_risk_control_hit(batch_id, updated_item)
        else:
            batch = self.read(self._batch_path(batch_id), {})
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), {})
            started = float(item.get("pollStartedAt") or item.get("updated") or now)
            is_reviewing = bool(result.get("reviewing"))
            if is_reviewing:
                publish_id = str(result.get("publishId") or "").strip()
                id_note = f"（作品 ID: {publish_id}）" if publish_id else ""
                if now - started > REVIEW_POLL_TIMEOUT_SECONDS:
                    updated_item = self._update_item(
                        batch_id,
                        item_id,
                        status="published",
                        step="已发布",
                        message=f"已推送至平台（平台暂未回传公开链接，请以平台主页为准）{id_note}",
                        remoteStatus=result.get("rawStatus") or "push:success",
                        publishUrl=str(result.get("publishUrl") or ""),
                        publishedAt=now,
                        errorCategory="",
                        errorLabel="",
                        errorActionHint="",
                        record_task_set_id=resolved_task_set_id,
                        event=f"平台审核跟踪已满 45 分钟，作品已推送至平台{id_note}，自动归档为「已发布」",
                        **extra_tid,
                    )
                    if updated_item:
                        self._reset_risk_control_streak(batch_id, str(updated_item.get("platform") or ""))
                else:
                    entering_review = item.get("step") != "平台审核中"
                    next_delay = REVIEW_POLL_INTERVAL_SECONDS if self.jitter else 0.0
                    self._update_item(
                        batch_id,
                        item_id,
                        status="polling",
                        step="平台审核中",
                        message=msg or f"已推送至平台，等待平台审核放出{id_note}",
                        remoteStatus=result.get("rawStatus") or "push:success",
                        nextPollAt=now + next_delay,
                        record_task_set_id=resolved_task_set_id,
                        event=f"已推送至平台，等待平台审核放出{id_note}" if entering_review else "",
                        **extra_tid,
                    )
            elif now - started > POLL_TIMEOUT_SECONDS:
                self._update_item(
                    batch_id,
                    item_id,
                    status="needs_verification",
                    step="查询超时 · 待核实",
                    message="等待平台回传超时（超过 15 分钟），原任务仍可能在平台处理中，已拦截直接重试。请点击「刷新状态」或在蚁小二后台核实后再登记单号或确认重发。",
                    remoteStatus=result.get("rawStatus"),
                    event="平台状态查询超时（已保留原任务单号），已转入待核实防重复发帖",
                    event_kind="warning",
                )
            else:
                self._update_item(
                    batch_id,
                    item_id,
                    status="polling",
                    step="等待平台确认",
                    message=msg or "等待平台回传最终发布结果…",
                    remoteStatus=result.get("rawStatus"),
                    nextPollAt=now + (POLL_INTERVAL_SECONDS if self.jitter else 0.0),
                )

    def _poll_item(self, batch_id: str, item_id: str) -> None:
        run_key = f"{batch_id}:{item_id}"
        try:
            batch = self.read(self._batch_path(batch_id), None)
            if not batch:
                return
            item = next((i for i in batch.get("items") or [] if i["id"] == item_id), None)
            if not item or item.get("status") != "polling":
                return
            provider = self.make_provider({"channel": item.get("channel")})
            res = provider.query_details(item["taskSetId"], account_id=item.get("accountId", ""))
            self._apply_poll_result(batch_id, item_id, res)
        except Exception as exc:
            msg = self.app.redact(str(exc))[:300]
            self._update_item(
                batch_id,
                item_id,
                nextPollAt=time.time() + POLL_INTERVAL_SECONDS * 2,
                message=f"查询状态暂时失败（{msg}），稍后自动重试…",
            )
        finally:
            with self._dispatch_lock:
                self._running_items.discard(run_key)

    # ---- Public state & product status aggregation ----
    def scheduled_offline_accounts(self) -> list[dict[str, Any]]:
        """List cached offline accounts that currently have pending scheduled publish items."""
        accounts = self.cached_accounts()["items"]
        if not accounts:
            return []
        acc_map = {str(a.get("id") or ""): a for a in accounts if isinstance(a, dict)}
        counts: dict[str, dict[str, Any]] = {}
        for batch in self.batches():
            for item in batch.get("items") or []:
                if item.get("status") != "scheduled":
                    continue
                aid = str(item.get("accountId") or "")
                live = acc_map.get(aid)
                if live is not None and not live.get("online"):
                    entry = counts.setdefault(aid, {
                        "accountId": aid,
                        "accountName": live.get("name") or item.get("accountName") or aid,
                        "platform": item.get("platform") or live.get("platform") or "",
                        "platformName": item.get("platformName") or live.get("platformName") or "",
                        "count": 0,
                        "nextScheduledAt": None,
                    })
                    entry["count"] += 1
                    sched = item.get("scheduledAt")
                    if sched and (entry["nextScheduledAt"] is None or float(sched) < float(entry["nextScheduledAt"])):
                        entry["nextScheduledAt"] = float(sched)
        return sorted(counts.values(), key=lambda x: float(x.get("nextScheduledAt") or 0))

    def public_batch(self, batch: dict[str, Any]) -> dict[str, Any]:
        items = []
        for i in batch.get("items") or []:
            row = {k: v for k, v in i.items() if k not in ("videoPath", "coverPath")}
            items.append(enrich_item_error_meta(row))
        return {
            "id": batch["id"],
            "created": batch.get("created"),
            "updated": batch.get("updated"),
            "channel": batch.get("channel", "local"),
            "visibility": batch.get("visibility", "private"),
            "aiDeclaration": bool(batch.get("aiDeclaration", True)),
            "scheduleMode": batch.get("scheduleMode") or ("scheduled" if any(i.get("scheduledAt") for i in items) else "immediate"),
            "scheduledAt": batch.get("scheduledAt"),
            "createdBy": batch.get("createdBy") or "",
            "createdByName": batch.get("createdByName") or "",
            "platformCircuitBreakers": batch.get("platformCircuitBreakers") or {},
            "summary": self._batch_summary(batch),
            "items": items,
        }

    def product_statuses(self) -> dict[str, dict[str, Any]]:
        """Aggregate publish state per productKey across all batches (newest item per platform wins)."""
        by_product: dict[str, dict[str, dict[str, Any]]] = {}
        # Batches are newest first; keep the newest non-trivial record per (productKey, platform),
        # while preferring an already-published record over a later failed/cancelled attempt unless currently active/scheduled.
        for batch in self.batches():
            for item in batch.get("items") or []:
                pk = item.get("productKey")
                plat = item.get("platform")
                if not pk or not plat:
                    continue
                bucket = by_product.setdefault(pk, {})
                prev = bucket.get(plat)
                entry = {
                    "platform": plat,
                    "platformName": item.get("platformName") or PLATFORM_KEY_TO_CN.get(plat, plat),
                    "status": item.get("status"),
                    "step": item.get("step") or "",
                    "visibility": item.get("visibility") or "private",
                    "accountName": item.get("accountName") or "",
                    "scheduledAt": item.get("scheduledAt"),
                    "publishedAt": item.get("publishedAt"),
                    "updated": item.get("updated"),
                    "batchId": batch["id"],
                    "itemId": item["id"],
                    "publishUrl": item.get("publishUrl") or "",
                    "message": item.get("message") or "",
                }
                if prev is None:
                    bucket[plat] = entry
                elif (
                    prev["status"] != "published"
                    and entry["status"] == "published"
                    and prev["status"] not in ACTIVE_ITEM_STATUSES
                    and prev["status"] not in ("needs_verification", "scheduled")
                ):
                    bucket[plat] = entry
                elif prev["status"] == "cancelled" and entry["status"] != "cancelled":
                    bucket[plat] = entry

        out: dict[str, dict[str, Any]] = {}
        for pk, plat_map in by_product.items():
            # Hide cancelled-only entries from platform chips so works return cleanly to unpublished if all cancelled
            effective_map = {p: v for p, v in plat_map.items() if v["status"] != "cancelled"}
            vals = list(effective_map.values())
            published_n = sum(1 for v in vals if v["status"] == "published")
            active_n = sum(1 for v in vals if v["status"] in ACTIVE_ITEM_STATUSES)
            scheduled_times = [float(v["scheduledAt"]) for v in vals if v["status"] == "scheduled" and v.get("scheduledAt")]
            scheduled_n = sum(1 for v in vals if v["status"] == "scheduled")
            needs_verify_n = sum(1 for v in vals if v["status"] == "needs_verification")
            paused_n = sum(1 for v in vals if v["status"] == "paused")
            failed_n = sum(1 for v in vals if v["status"] == "failed")
            if active_n:
                overall = "publishing"
            elif scheduled_n:
                overall = "scheduled"
            elif published_n and published_n == len(vals):
                overall = "published"
            elif published_n:
                overall = "partial"
            elif needs_verify_n:
                overall = "needs_verification"
            elif failed_n or paused_n:
                overall = "failed"
            else:
                overall = "unpublished"
            out[pk] = {
                "overall": overall,
                "publishedCount": published_n,
                "activeCount": active_n,
                "scheduledCount": scheduled_n,
                "nextScheduledAt": min(scheduled_times) if scheduled_times else None,
                "needsVerificationCount": needs_verify_n,
                "pausedCount": paused_n,
                "failedCount": failed_n,
                "totalPlatforms": len(vals),
                "platforms": effective_map,
            }
        return out

    def public_state(self) -> dict[str, Any]:
        batches = [self.public_batch(b) for b in self.batches()]
        statuses = self.product_statuses()
        return {
            "settings": self.public_settings(),
            "accounts": self.cached_accounts(),
            "batches": batches[:80],
            "productStatuses": statuses,
            "activeCount": sum(b["summary"]["active"] for b in batches),
            "scheduledCount": sum(b["summary"].get("scheduled", 0) for b in batches),
            "scheduledOfflineAccounts": self.scheduled_offline_accounts(),
        }
