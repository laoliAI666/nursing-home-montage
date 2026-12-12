"""Thread-safe API concurrency queue, global 429 cooldown gate, and backoff helpers."""
from __future__ import annotations

from contextlib import contextmanager
import email.utils
import random
import threading
import time
from typing import Callable


def parse_retry_after(value, *, max_seconds: float = 60.0) -> float | None:
    """Parse HTTP Retry-After header (delta-seconds or HTTP-date) into bounded seconds."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        sec = float(raw)
        if sec > 0:
            return max(0.5, min(sec, max_seconds))
        return 0.5
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt is not None:
            delta = dt.timestamp() - time.time()
            return max(0.5, min(delta, max_seconds))
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def backoff_delay(
    attempt: int,
    *,
    retry_after=None,
    base: float = 3.0,
    cap: float = 40.0,
    jitter: float = 0.25,
) -> float:
    """Compute bounded exponential backoff with jitter, respecting Retry-After when present."""
    parsed = parse_retry_after(retry_after, max_seconds=cap)
    if parsed is not None:
        return parsed + random.uniform(0.1, 0.5)
    raw = min(cap, base * (2 ** max(0, int(attempt))))
    spread = raw * max(0.0, float(jitter))
    return max(0.5, raw + random.uniform(-spread * 0.3, spread))


class AdaptiveConcurrencyGate:
    """Shared concurrency limiter with global 429 cooldown and temporary degradation to 1.

    - Caps concurrent in-flight requests to `max_concurrency` (e.g. 2 for LLM APIs).
    - On HTTP 429, sets a shared `cooldown_until` so queued callers wait calmly instead
      of stampeding the upstream API, and temporarily drops effective concurrency to 1
      for `degrade_seconds` until requests succeed cleanly again.
    """

    def __init__(
        self,
        max_concurrency: int = 2,
        *,
        degrade_seconds: float = 120.0,
        recover_after_successes: int = 4,
    ):
        self.max_concurrency = max(1, int(max_concurrency))
        self.degrade_seconds = max(10.0, float(degrade_seconds))
        self.recover_after_successes = max(1, int(recover_after_successes))
        self._cond = threading.Condition(threading.Lock())
        self._in_flight = 0
        self._cooldown_until = 0.0
        self._degraded_until = 0.0
        self._rate_limit_streak = 0
        self._success_streak = 0

    def effective_limit(self, now: float | None = None) -> int:
        now = time.monotonic() if now is None else now
        if self.max_concurrency <= 1:
            return 1
        if now < self._degraded_until:
            return 1
        return self.max_concurrency

    def record_rate_limit(self, retry_after=None, *, base: float = 3.0, cap: float = 40.0) -> float:
        with self._cond:
            attempt = self._rate_limit_streak
            self._rate_limit_streak = min(attempt + 1, 6)
            self._success_streak = 0
            delay = backoff_delay(attempt, retry_after=retry_after, base=base, cap=cap)
            now = time.monotonic()
            self._cooldown_until = max(self._cooldown_until, now + delay)
            if self.max_concurrency > 1:
                self._degraded_until = max(self._degraded_until, now + self.degrade_seconds)
            self._cond.notify_all()
            return delay

    def record_success(self) -> None:
        with self._cond:
            self._rate_limit_streak = 0
            self._success_streak += 1
            if self._success_streak >= self.recover_after_successes:
                self._degraded_until = 0.0
            self._cond.notify_all()

    def snapshot(self) -> dict:
        with self._cond:
            now = time.monotonic()
            return {
                "maxConcurrency": self.max_concurrency,
                "effectiveLimit": self.effective_limit(now),
                "inFlight": self._in_flight,
                "cooldownRemaining": round(max(0.0, self._cooldown_until - now), 2),
                "degraded": now < self._degraded_until,
                "rateLimitStreak": self._rate_limit_streak,
            }

    @contextmanager
    def acquire(
        self,
        *,
        time_budget: Callable[[float], float] | None = None,
        poll_interval: float = 0.5,
    ):
        with self._cond:
            while True:
                now = time.monotonic()
                cooldown_left = self._cooldown_until - now
                limit = self.effective_limit(now)
                if cooldown_left <= 0.0 and self._in_flight < limit:
                    self._in_flight += 1
                    break
                wait_for = min(poll_interval, cooldown_left) if cooldown_left > 0.0 else poll_interval
                wait_for = max(0.05, wait_for)
                if time_budget is not None:
                    # Release lock while invoking caller budget/checkpoint hook to avoid lock inversion.
                    self._cond.release()
                    try:
                        budgeted = float(time_budget(wait_for))
                    finally:
                        self._cond.acquire()
                    wait_for = max(0.01, min(wait_for, budgeted))
                self._cond.wait(timeout=wait_for)
        try:
            yield
        finally:
            with self._cond:
                self._in_flight = max(0, self._in_flight - 1)
                self._cond.notify_all()


import os

_MODEL_GATES_LOCK = threading.Lock()
_MODEL_GATES: dict[tuple[str, str], AdaptiveConcurrencyGate] = {}
try:
    _env_model_conc = int(os.environ.get("MONTAGE_MODEL_CONCURRENCY") or "8")
except ValueError:
    _env_model_conc = 8
DEFAULT_MODEL_CONCURRENCY = max(1, min(16, _env_model_conc))


def get_model_gate(name: str, endpoint: str, max_concurrency: int = DEFAULT_MODEL_CONCURRENCY) -> AdaptiveConcurrencyGate:
    key = (str(name or ""), str(endpoint or ""))
    with _MODEL_GATES_LOCK:
        gate = _MODEL_GATES.get(key)
        if gate is None or gate.max_concurrency != max(1, int(max_concurrency)):
            gate = AdaptiveConcurrencyGate(max_concurrency=max_concurrency)
            _MODEL_GATES[key] = gate
        return gate


def reset_model_gates() -> None:
    """Test helper to clear module-level gate state."""
    with _MODEL_GATES_LOCK:
        _MODEL_GATES.clear()
