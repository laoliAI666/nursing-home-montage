"""Credential-aware concurrency pool for Volcengine OmniHuman avatar tasks."""
from __future__ import annotations

from dataclasses import dataclass
import os
import re
import threading
import time


RATE_LIMIT_RE = re.compile(r"\[AVATAR_RATE_LIMITED\s+code=(\d+)(?:\s+account=([^\]]+))?\]")
BILLING_ERROR_RE = re.compile(r"\[AVATAR_BILLING_ERROR\s+code=([^\s\]]+)(?:\s+account=([^\]]+))?\]")


def classify_avatar_submit_error(detail: str) -> tuple[str | None, int | str | None, str | None]:
    """Classify structured submit errors emitted by avatar_client.py.

    Returns (kind, code, account_id) where kind is 'rate_limit', 'billing', or None.
    """
    text = str(detail or "")
    m = RATE_LIMIT_RE.search(text)
    if m:
        return "rate_limit", int(m.group(1)), (m.group(2) or "").strip() or None
    m = BILLING_ERROR_RE.search(text)
    if m:
        raw_code = (m.group(1) or "").strip()
        code: int | str = int(raw_code) if raw_code.isdigit() else raw_code
        return "billing", code, (m.group(2) or "").strip() or None
    if '"code": 50430' in text or '"code":50430' in text:
        return "rate_limit", 50430, None
    if '"code": 50429' in text or '"code":50429' in text:
        return "rate_limit", 50429, None
    lower = text.lower()
    if any(tok in lower for tok in ("insufficientbalance", "accountarrears", "余额不足", "欠费", "signaturedoesnotmatch", "invalidaccesskey")):
        return "billing", "billing_or_auth", None
    return None, None, None


@dataclass(frozen=True)
class AvatarLease:
    account_id: str
    label: str
    ak: str
    sk: str
    acquired_at: float


class AvatarCredentialPool:
    """Concurrency pool with per-account slot caps, lease affinity, and cooldown failover.

    Also supports simple Semaphore-like acquire(blocking, timeout)/release() calls
    so legacy callers and tests keep working seamlessly.
    """

    def __init__(self, pc, *, clock=None):
        self._pc = pc
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._accounts: list[dict] = []
        self._in_use: dict[str, int] = {}
        self._cooldown_until: dict[str, float] = {}
        self._cooldown_reason: dict[str, str] = {}
        self._disabled_until: dict[str, float] = {}
        self._disabled_reason: dict[str, str] = {}
        self._rr_cursor = 0
        self._legacy_leases: list[AvatarLease] = []
        self.reload()

    def _load_accounts_locked(self) -> list[dict]:
        try:
            cfg = self._pc.load()
            conn = (cfg.get("connections") or {}).get("main") or {}
            accounts = self._pc.avatar_account_pool(conn)
        except Exception:
            accounts = []
        if not accounts:
            accounts = [{
                "id": "main",
                "label": "主账号",
                "ak": "",
                "sk": "",
                "concurrency": 1,
                "enabled": True,
                "is_primary": True,
                "configured": False,
            }]
        env_raw = str(os.environ.get("MONTAGE_AVATAR_CONCURRENCY") or "").strip()
        if env_raw:
            try:
                env_cap = max(1, min(12, int(env_raw)))
                if len(accounts) == 1:
                    accounts[0]["concurrency"] = max(accounts[0].get("concurrency", 1), env_cap)
            except ValueError:
                pass
        return accounts

    def reload(self, *, reset_health: bool = False) -> None:
        with self._cond:
            self._accounts = self._load_accounts_locked()
            valid_ids = {a["id"] for a in self._accounts}
            for stale in list(self._in_use):
                if stale not in valid_ids and self._in_use.get(stale, 0) <= 0:
                    self._in_use.pop(stale, None)
            if reset_health:
                self._cooldown_until.clear()
                self._cooldown_reason.clear()
                self._disabled_until.clear()
                self._disabled_reason.clear()
            else:
                for stale in list(self._cooldown_until):
                    if stale not in valid_ids:
                        self._cooldown_until.pop(stale, None)
                        self._cooldown_reason.pop(stale, None)
                for stale in list(self._disabled_until):
                    if stale not in valid_ids:
                        self._disabled_until.pop(stale, None)
                        self._disabled_reason.pop(stale, None)
            self._cond.notify_all()

    def total_slots(self) -> int:
        with self._lock:
            enabled = [a for a in self._accounts if a.get("enabled") and a.get("configured")]
            if not enabled:
                enabled = [a for a in self._accounts if a.get("enabled")]
            total = sum(max(1, int(a.get("concurrency") or 1)) for a in enabled)
            return max(1, min(24, total))

    def has_multiple_accounts(self) -> bool:
        with self._lock:
            usable = [a for a in self._accounts if a.get("enabled") and a.get("configured")]
            return len(usable) > 1

    def _eligible_accounts_locked(self, *, preferred_account_id=None, excluded_ids=()):
        now = self._clock()
        excluded = {str(x).strip() for x in (excluded_ids or ()) if str(x).strip()}
        configured = [a for a in self._accounts if a.get("enabled") and a.get("configured")]
        candidates = configured if configured else [a for a in self._accounts if a.get("enabled")]
        if not candidates:
            candidates = list(self._accounts)

        if preferred_account_id:
            pref = str(preferred_account_id).strip()
            for acc in self._accounts:
                if acc["id"] == pref:
                    # Resuming an existing task_id MUST stay on the same submitting account.
                    return [acc], True

        filtered = [a for a in candidates if a["id"] not in excluded]
        if not filtered:
            filtered = candidates

        healthy = []
        cooling = []
        for a in filtered:
            aid = a["id"]
            if self._disabled_until.get(aid, 0.0) > now:
                continue
            if self._cooldown_until.get(aid, 0.0) > now:
                cooling.append(a)
                continue
            healthy.append(a)
        if healthy:
            return healthy, False
        if cooling:
            # All candidates are cooling down; caller may wait until earliest cooldown expires.
            return cooling, False
        # Every candidate was circuit-broken; allow fallback to avoid permanent deadlock if only 1 account exists.
        return filtered, False

    def _pick_free_locked(self, candidates: list[dict], *, strict_affinity: bool) -> dict | None:
        now = self._clock()
        free = []
        for a in candidates:
            aid = a["id"]
            cap = max(1, int(a.get("concurrency") or 1))
            used = self._in_use.get(aid, 0)
            if used >= cap:
                continue
            if not strict_affinity:
                if self._disabled_until.get(aid, 0.0) > now:
                    continue
                if self._cooldown_until.get(aid, 0.0) > now:
                    continue
            free.append((used / cap, used, a))
        if not free:
            return None
        free.sort(key=lambda item: (item[0], item[1]))
        min_ratio = free[0][0]
        tied = [item[2] for item in free if item[0] == min_ratio]
        chosen = tied[self._rr_cursor % len(tied)]
        self._rr_cursor = (self._rr_cursor + 1) % 1000000
        return chosen

    def acquire_lease(
        self,
        *,
        preferred_account_id: str | None = None,
        excluded_ids: tuple[str, ...] | list[str] | set[str] = (),
        blocking: bool = True,
        timeout: float | None = None,
    ) -> AvatarLease | None:
        deadline = None if timeout is None else (self._clock() + max(0.0, float(timeout)))
        with self._cond:
            while True:
                candidates, strict_affinity = self._eligible_accounts_locked(
                    preferred_account_id=preferred_account_id,
                    excluded_ids=excluded_ids,
                )
                chosen = self._pick_free_locked(candidates, strict_affinity=strict_affinity)
                if chosen is not None:
                    aid = chosen["id"]
                    self._in_use[aid] = self._in_use.get(aid, 0) + 1
                    return AvatarLease(
                        account_id=aid,
                        label=str(chosen.get("label") or aid),
                        ak=str(chosen.get("ak") or ""),
                        sk=str(chosen.get("sk") or ""),
                        acquired_at=self._clock(),
                    )
                if not blocking:
                    return None
                now = self._clock()
                wait_for = 1.0
                # Wake up right when the earliest cooldown expires if all slots are cooling.
                cool_times = [
                    self._cooldown_until[a["id"]] - now
                    for a in candidates
                    if self._cooldown_until.get(a["id"], 0.0) > now
                ]
                if cool_times:
                    wait_for = max(0.05, min(wait_for, min(cool_times)))
                if deadline is not None:
                    remaining = deadline - now
                    if remaining <= 0:
                        return None
                    wait_for = min(wait_for, remaining)
                self._cond.wait(timeout=wait_for)

    def release_lease(self, lease: AvatarLease | None) -> None:
        if lease is None:
            return
        with self._cond:
            cur = self._in_use.get(lease.account_id, 0)
            if cur > 0:
                self._in_use[lease.account_id] = cur - 1
            self._cond.notify_all()

    # Semaphore-compatible fallback methods for legacy call sites / tests.
    def acquire(self, blocking: bool = True, timeout: float | None = None) -> bool:
        lease = self.acquire_lease(blocking=blocking, timeout=timeout)
        if lease is None:
            return False
        with self._lock:
            self._legacy_leases.append(lease)
        return True

    def release(self) -> None:
        lease = None
        with self._lock:
            if self._legacy_leases:
                lease = self._legacy_leases.pop()
        if lease is not None:
            self.release_lease(lease)

    def report_rate_limit(self, account_id: str, *, code: int = 50430, cooldown_seconds: float | None = None) -> None:
        aid = str(account_id or "main").strip() or "main"
        seconds = float(cooldown_seconds if cooldown_seconds is not None else (45.0 if int(code) == 50430 else 25.0))
        with self._cond:
            self._cooldown_until[aid] = max(self._cooldown_until.get(aid, 0.0), self._clock() + max(5.0, seconds))
            self._cooldown_reason[aid] = f"限流冷却（代码 {code}）"
            self._cond.notify_all()

    def report_billing_error(self, account_id: str, *, reason: str = "欠费或鉴权异常", disable_seconds: float = 600.0) -> None:
        aid = str(account_id or "main").strip() or "main"
        with self._cond:
            self._disabled_until[aid] = max(self._disabled_until.get(aid, 0.0), self._clock() + max(30.0, float(disable_seconds)))
            self._disabled_reason[aid] = str(reason or "欠费或鉴权异常")[:120]
            self._cond.notify_all()

    def report_success(self, account_id: str) -> None:
        aid = str(account_id or "main").strip() or "main"
        with self._cond:
            self._cooldown_until.pop(aid, None)
            self._cooldown_reason.pop(aid, None)
            self._disabled_until.pop(aid, None)
            self._disabled_reason.pop(aid, None)
            self._cond.notify_all()

    def snapshot(self) -> dict:
        with self._lock:
            now = self._clock()
            items = []
            total_cap = 0
            total_used = 0
            healthy_cap = 0
            for a in self._accounts:
                aid = a["id"]
                cap = max(1, int(a.get("concurrency") or 1))
                used = self._in_use.get(aid, 0)
                cool_rem = max(0.0, self._cooldown_until.get(aid, 0.0) - now)
                dis_rem = max(0.0, self._disabled_until.get(aid, 0.0) - now)
                if not a.get("enabled"):
                    status = "disabled"
                    status_label = "已停用"
                elif not a.get("configured"):
                    status = "unconfigured"
                    status_label = "未配置"
                elif dis_rem > 0:
                    status = "circuit_open"
                    status_label = self._disabled_reason.get(aid) or "异常熔断"
                elif cool_rem > 0:
                    status = "cooling"
                    status_label = self._cooldown_reason.get(aid) or "限流冷却中"
                else:
                    status = "healthy"
                    status_label = "健康"
                if a.get("enabled") and a.get("configured"):
                    total_cap += cap
                    total_used += used
                    if status == "healthy":
                        healthy_cap += cap
                items.append({
                    "id": aid,
                    "label": a.get("label") or aid,
                    "isPrimary": bool(a.get("is_primary")),
                    "enabled": bool(a.get("enabled")),
                    "configured": bool(a.get("configured")),
                    "concurrency": cap,
                    "inUse": used,
                    "status": status,
                    "statusLabel": status_label,
                    "cooldownSeconds": round(cool_rem, 1),
                    "disabledSeconds": round(dis_rem, 1),
                })
            return {
                "totalSlots": max(1, total_cap) if total_cap else 1,
                "configuredSlots": total_cap,
                "healthySlots": healthy_cap,
                "inUse": total_used,
                "accounts": items,
            }
