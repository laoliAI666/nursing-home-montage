"""Machine load telemetry and history-calibrated ETA estimation for workbench dashboards.

Zero external dependencies: uses Linux /proc, macOS sysctl/vm_stat/ps, Windows kernel32,
and stdlib shutil.disk_usage with short TTL caching so polling stays lightweight.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import threading
import time
from typing import Any

from job_queue import avatar_concurrency_limit, local_concurrency_limit
from runtime_gc import disk_status

# ---------------------------------------------------------------------------
# 1. Cross-platform zero-dependency machine load sampler (CPU / Memory / Disk)
# ---------------------------------------------------------------------------

_MACHINE_CACHE_TTL = 2.5
_machine_lock = threading.Lock()
_machine_cache: dict[str, Any] = {"at": 0.0, "data": None}
_prev_linux_cpu: tuple[int, int] | None = None
_prev_win_cpu: tuple[int, int] | None = None


def _read_linux_cpu_percent() -> float | None:
    global _prev_linux_cpu
    try:
        with open("/proc/stat", "r", encoding="utf-8") as fh:
            first = fh.readline().strip()
        if not first.startswith("cpu "):
            return None
        parts = [int(x) for x in first.split()[1:]]
        if len(parts) < 4:
            return None
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total = sum(parts)
        prev = _prev_linux_cpu
        _prev_linux_cpu = (idle, total)
        if prev is None:
            # First sample: take a brief 60ms delta once so the initial paint has a real reading.
            time.sleep(0.06)
            with open("/proc/stat", "r", encoding="utf-8") as fh:
                second = fh.readline().strip()
            parts2 = [int(x) for x in second.split()[1:]]
            idle2 = parts2[3] + (parts2[4] if len(parts2) > 4 else 0)
            total2 = sum(parts2)
            _prev_linux_cpu = (idle2, total2)
            d_total = total2 - total
            d_idle = idle2 - idle
        else:
            d_total = total - prev[1]
            d_idle = idle - prev[0]
        if d_total <= 0:
            return None
        busy = max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0))
        return round(busy, 1)
    except Exception:
        return None


def _read_linux_memory() -> dict[str, float] | None:
    try:
        info: dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                toks = v.strip().split()
                if toks and toks[0].isdigit():
                    info[k] = int(toks[0]) * 1024  # kB -> bytes
        total = info.get("MemTotal", 0)
        if total <= 0:
            return None
        avail = info.get("MemAvailable")
        if avail is None:
            avail = info.get("MemFree", 0) + info.get("Buffers", 0) + info.get("Cached", 0)
        used = max(0, total - avail)
        gb = 1024 ** 3
        return {
            "totalGb": round(total / gb, 1),
            "usedGb": round(used / gb, 1),
            "availableGb": round(avail / gb, 1),
            "percent": round((used / total) * 100.0, 1),
        }
    except Exception:
        return None


def _read_macos_cpu_percent(cores: int) -> float | None:
    try:
        out = subprocess.check_output(
            ["ps", "-A", "-o", "%cpu"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
        )
        total_pct = 0.0
        for line in out.splitlines()[1:]:
            s = line.strip()
            if not s:
                continue
            try:
                total_pct += float(s)
            except ValueError:
                continue
        norm = max(0.0, min(100.0, total_pct / max(1, cores)))
        return round(norm, 1)
    except Exception:
        return None


def _read_macos_memory() -> dict[str, float] | None:
    try:
        total_bytes = int(
            subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=1.0,
            ).strip()
        )
        vm_out = subprocess.check_output(
            ["vm_stat"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=1.0,
        )
        page_match = re.search(r"page size of (\d+) bytes", vm_out)
        page_size = int(page_match.group(1)) if page_match else 4096
        pages: dict[str, int] = {}
        for line in vm_out.splitlines():
            m = re.match(r'^"?([^":]+)"?:\s+(\d+)\.', line.strip())
            if m:
                pages[m.group(1).strip().lower()] = int(m.group(2))
        if total_bytes <= 0:
            return None
        # Match Activity Monitor semantics: active + wired + occupied by compressor (exclude purgeable/file cache).
        active = pages.get("pages active", 0)
        wired = pages.get("pages wired down", 0)
        compressed = pages.get("pages occupied by compressor", 0)
        used = (active + wired + compressed) * page_size
        if used <= 0:
            free = (pages.get("pages free", 0) + pages.get("pages inactive", 0) + pages.get("pages speculative", 0)) * page_size
            used = max(0, total_bytes - free)
        used = max(0, min(total_bytes, used))
        avail = max(0, total_bytes - used)
        gb = 1024 ** 3
        return {
            "totalGb": round(total_bytes / gb, 1),
            "usedGb": round(used / gb, 1),
            "availableGb": round(avail / gb, 1),
            "percent": round((used / total_bytes) * 100.0, 1),
        }
    except Exception:
        return None


def _read_windows_cpu_percent() -> float | None:
    global _prev_win_cpu
    if os.name != "nt":
        return None
    try:
        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

        def _ft(ft: FILETIME) -> int:
            return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

        idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        i1, t1 = _ft(idle), _ft(kernel) + _ft(user)
        prev = _prev_win_cpu
        _prev_win_cpu = (i1, t1)
        if prev is None:
            time.sleep(0.06)
            if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            i2, t2 = _ft(idle), _ft(kernel) + _ft(user)
            _prev_win_cpu = (i2, t2)
            d_idle, d_total = i2 - i1, t2 - t1
        else:
            d_idle, d_total = i1 - prev[0], t1 - prev[1]
        if d_total <= 0:
            return None
        return round(max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0)), 1)
    except Exception:
        return None


def _read_windows_memory() -> dict[str, float] | None:
    if os.name != "nt":
        return None
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_uint32),
                ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64),
                ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64),
                ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64),
                ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64),
            ]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            return None
        total = int(st.ullTotalPhys)
        avail = int(st.ullAvailPhys)
        if total <= 0:
            return None
        used = max(0, total - avail)
        gb = 1024 ** 3
        return {
            "totalGb": round(total / gb, 1),
            "usedGb": round(used / gb, 1),
            "availableGb": round(avail / gb, 1),
            "percent": round((used / total) * 100.0, 1),
        }
    except Exception:
        return None


def sample_machine_load(project_path: Path, *, force: bool = False) -> dict[str, Any]:
    """Return lightweight CPU, memory, and disk telemetry (safe for all logged-in users)."""
    now = time.time()
    with _machine_lock:
        if not force and _machine_cache["data"] is not None and (now - _machine_cache["at"]) < _MACHINE_CACHE_TTL:
            return dict(_machine_cache["data"])

    cores = max(1, int(os.cpu_count() or 1))
    load1: float | None = None
    try:
        if hasattr(os, "getloadavg"):
            load1 = round(float(os.getloadavg()[0]), 2)
    except OSError:
        load1 = None

    cpu_pct: float | None = None
    mem: dict[str, float] | None = None
    plat = sys.platform
    if plat.startswith("linux"):
        cpu_pct = _read_linux_cpu_percent()
        mem = _read_linux_memory()
    elif plat == "darwin":
        cpu_pct = _read_macos_cpu_percent(cores)
        mem = _read_macos_memory()
    elif os.name == "nt":
        cpu_pct = _read_windows_cpu_percent()
        mem = _read_windows_memory()

    if cpu_pct is None and load1 is not None:
        cpu_pct = round(max(0.0, min(100.0, (load1 / cores) * 100.0)), 1)

    raw_disk = disk_status(project_path)
    disk = {
        "freeGb": raw_disk["freeGb"],
        "totalGb": raw_disk["totalGb"],
        "usedPercent": raw_disk["usedPercent"],
        "minFreeGb": raw_disk["minFreeGb"],
        "lowDisk": bool(raw_disk["lowDisk"]),
        "warning": raw_disk.get("warning") or "",
    }

    level = "normal"
    if (
        disk["lowDisk"]
        or (cpu_pct is not None and cpu_pct >= 90.0)
        or (mem is not None and mem["percent"] >= 90.0)
    ):
        level = "critical"
    elif (
        (cpu_pct is not None and cpu_pct >= 75.0)
        or (mem is not None and mem["percent"] >= 80.0)
        or disk["usedPercent"] >= 85.0
    ):
        level = "warn"

    if disk["lowDisk"]:
        status_text = "磁盘空间不足"
    elif level == "critical":
        status_text = "负载吃紧"
    elif level == "warn":
        status_text = "负载偏高"
    else:
        status_text = "运行平稳"

    result = {
        "sampledAt": round(now, 1),
        "level": level,
        "statusText": status_text,
        "cpu": {
            "percent": cpu_pct,
            "cores": cores,
            "load1": load1,
        },
        "memory": mem or {
            "totalGb": None,
            "usedGb": None,
            "availableGb": None,
            "percent": None,
        },
        "disk": disk,
    }
    with _machine_lock:
        _machine_cache["at"] = now
        _machine_cache["data"] = result
    return dict(result)


# ---------------------------------------------------------------------------
# 2. History-calibrated, step-aware ETA engine
# ---------------------------------------------------------------------------

DEFAULT_VIDEO_SECONDS = 420.0
DEFAULT_PLANNING_SECONDS = 90.0
MIN_VALID_VIDEO_SECONDS = 35.0
MAX_VALID_VIDEO_SECONDS = 3600.0

# Progress bands (floor, ceil) along a single video's wall-clock lifecycle.
# Avatar driving & local cutout/rendering dominate real runtime; keeping explicit
# step bands prevents elapsed slot-wait time from collapsing ETA to ~1 min.
_STEP_BANDS: tuple[tuple[str, float, float], ...] = (
    ("等待数字人并发槽位", 0.16, 0.20),
    ("等待本地重算槽位", 0.50, 0.56),
    ("validate-plan", 0.02, 0.05),
    ("setup", 0.04, 0.07),
    ("content-review", 0.06, 0.09),
    ("审核文案", 0.06, 0.09),
    ("preflight", 0.09, 0.11),
    ("voice-tts", 0.11, 0.15),
    ("voice-align", 0.15, 0.19),
    ("voice", 0.11, 0.19),
    ("build", 0.19, 0.22),
    ("avatars", 0.22, 0.48),
    ("provider-review", 0.49, 0.53),
    ("数字人原片", 0.49, 0.53),
    ("cutouts", 0.54, 0.68),
    ("cover", 0.69, 0.72),
    ("carve", 0.72, 0.74),
    ("check", 0.74, 0.76),
    ("snapshot", 0.76, 0.78),
    ("layout-review", 0.78, 0.80),
    ("封面和排版", 0.78, 0.80),
    ("render", 0.80, 0.91),
    ("verify", 0.92, 0.94),
    ("final-review", 0.94, 0.96),
    ("成片检查帧", 0.94, 0.96),
    ("package", 0.96, 0.99),
)

_PHASE_BANDS: dict[int, tuple[float, float]] = {
    0: (0.00, 0.04),
    1: (0.04, 0.11),
    2: (0.14, 0.48),
    3: (0.54, 0.78),
    4: (0.80, 0.95),
    5: (0.95, 0.99),
    6: (1.00, 1.00),
}

_ACTIVE_ITEM_STATUSES = frozenset({"assigned", "running", "stopping"})
_ATTENTION_ITEM_STATUSES = frozenset({"failed", "interrupted", "needs_input", "timed_out", "billing_hold"})
_ACTIVE_TASK_STATUSES = frozenset({"running", "queued", "stopping"})
_ATTENTION_TASK_STATUSES = frozenset({"interrupted", "failed", "needs_input", "billing_hold"})


def _row_elapsed_seconds(row: dict[str, Any]) -> float | None:
    el = row.get("elapsedSeconds")
    if el is not None:
        try:
            val = float(el)
            if val > 0:
                return val
        except (TypeError, ValueError):
            pass
    st = row.get("started")
    fn = row.get("finished")
    if st is not None and fn is not None:
        try:
            diff = float(fn) - float(st)
            if diff > 0:
                return diff
        except (TypeError, ValueError):
            pass
    attempts = row.get("attempts") or []
    if attempts:
        starts = [float(a["started"]) for a in attempts if a.get("started") is not None]
        ends = [float(a["ended"]) for a in attempts if a.get("ended") is not None]
        if starts and ends and max(ends) > min(starts):
            return max(ends) - min(starts)
    return None


def _row_started_at(row: dict[str, Any]) -> float | None:
    if row.get("started") is not None:
        try:
            return float(row["started"])
        except (TypeError, ValueError):
            pass
    attempts = row.get("attempts") or []
    for a in attempts:
        v = a.get("started") or a.get("assigned")
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return None


def _row_finished_at(row: dict[str, Any]) -> float | None:
    if row.get("finished") is not None:
        try:
            return float(row["finished"])
        except (TypeError, ValueError):
            pass
    attempts = row.get("attempts") or []
    for a in reversed(attempts):
        if a.get("ended") is not None:
            try:
                return float(a["ended"])
            except (TypeError, ValueError):
                pass
    return None


def _robust_typical(values: list[float], default: float) -> float:
    if not values:
        return default
    clean = sorted(values)
    if len(clean) >= 6:
        # Trim top/bottom 10% to resist rare retries or stalled runs.
        trim = max(1, len(clean) // 10)
        core = clean[trim:-trim] or clean
    else:
        core = clean
    med = statistics.median(core)
    mean = statistics.mean(core)
    return round(0.6 * med + 0.4 * mean, 1)


def compute_timing_baseline(queue_items: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute historical single-video and multi-video parallel pacing baselines."""
    completed_videos: list[tuple[float, dict[str, Any], float]] = []
    completed_planning: list[tuple[float, float]] = []

    for row in queue_items:
        if row.get("status") != "completed":
            continue
        el = _row_elapsed_seconds(row)
        if el is None:
            continue
        ts = _row_finished_at(row) or float(row.get("updated") or row.get("created") or 0.0)
        kind = row.get("kind") or "video"
        if kind == "video" and MIN_VALID_VIDEO_SECONDS <= el <= MAX_VALID_VIDEO_SECONDS:
            completed_videos.append((ts, row, el))
        elif kind == "planning" and 5.0 <= el <= 1800.0:
            completed_planning.append((ts, el))

    completed_videos.sort(key=lambda x: x[0])
    completed_planning.sort(key=lambda x: x[0])

    # Favor the most recent 24 videos so engine upgrades immediately reflect in ETA.
    recent_videos = completed_videos[-24:]
    recent_elaps = [x[2] for x in recent_videos]
    avg_video = _robust_typical(recent_elaps, DEFAULT_VIDEO_SECONDS)

    # Also measure first-item vs subsequent-item historical durations.
    # Subsequent items in multi-video batches often run slower (slot contention / heavier warmth).
    idx0_vals = [x[2] for x in recent_videos if int(x[1].get("index") or 0) == 0]
    sub_vals = [x[2] for x in recent_videos if int(x[1].get("index") or 0) > 0]
    first_video_avg = _robust_typical(idx0_vals, avg_video) if len(idx0_vals) >= 3 else avg_video
    subsequent_video_avg = _robust_typical(sub_vals, avg_video) if len(sub_vals) >= 3 else avg_video
    # If subsequent videos historically take longer than the overall average, keep that realistic floor.
    subsequent_video_avg = max(avg_video, subsequent_video_avg)

    # Measure empirical multi-video wall-clock throughput (wall / count) across recent batches.
    by_task: dict[str, list[dict[str, Any]]] = {}
    for _, row, _ in completed_videos[-60:]:
        tid = str(row.get("taskId") or "")
        if tid:
            by_task.setdefault(tid, []).append(row)

    pace_samples: list[tuple[float, float]] = []
    for rows in by_task.values():
        if len(rows) < 2:
            continue
        starts = [s for r in rows if (s := _row_started_at(r)) is not None]
        ends = [e for r in rows if (e := _row_finished_at(r)) is not None]
        if len(starts) < len(rows) or len(ends) < len(rows):
            continue
        wall = max(ends) - min(starts)
        if 30.0 <= wall <= len(rows) * MAX_VALID_VIDEO_SECONDS:
            pace = wall / len(rows)
            if 30.0 <= pace <= avg_video * 1.6:
                pace_samples.append((max(ends), pace))

    pace_samples.sort(key=lambda x: x[0])
    recent_paces = [p for _, p in pace_samples[-12:]]
    conc_cap = max(1, local_concurrency_limit())
    avatar_cap = max(1, avatar_concurrency_limit())
    # Real-world effective parallelism is bounded by both video concurrency and avatar slot limit.
    theoretical_eff = min(float(conc_cap), max(1.0, float(avatar_cap) * 1.45))
    fallback_pace = round(avg_video / max(1.0, theoretical_eff), 1)
    if len(recent_paces) >= 2:
        pace_sec = _robust_typical(recent_paces, fallback_pace)
        # Clamp pace within sensible bounds relative to avg_video.
        pace_sec = round(max(avg_video / max(1.5, float(conc_cap)), min(avg_video, pace_sec)), 1)
    else:
        pace_sec = fallback_pace

    recent_plan_vals = [x[1] for x in completed_planning[-15:]]
    avg_planning = _robust_typical(recent_plan_vals, DEFAULT_PLANNING_SECONDS)

    return {
        "avgVideoSeconds": round(avg_video, 1),
        "firstVideoSeconds": round(first_video_avg, 1),
        "subsequentVideoSeconds": round(subsequent_video_avg, 1),
        "parallelPaceSeconds": round(pace_sec, 1),
        "avgPlanningSeconds": round(avg_planning, 1),
        "videoSampleCount": len(recent_videos),
        "paceSampleCount": len(recent_paces),
        "concurrencyLimit": conc_cap,
        "avatarConcurrencyLimit": avatar_cap,
    }


def _step_progress_band(row: dict[str, Any]) -> tuple[float, float, bool]:
    """Return (floor, ceil, waiting_for_slot) for a running/active video item."""
    msg = str(row.get("message") or "")
    for needle, lo, hi in _STEP_BANDS:
        if needle in msg:
            waiting = needle.startswith("等待")
            return lo, hi, waiting
    phase = max(0, min(6, int(row.get("phase") or 0)))
    lo, hi = _PHASE_BANDS.get(phase, (0.0, 0.1))
    return lo, hi, ("等待" in msg and "槽位" in msg)


def estimate_video_item_progress(row: dict[str, Any], baseline: dict[str, Any], now: float) -> tuple[float, float]:
    """Return (effective_progress_0_to_1, remaining_seconds) for a single video queue item."""
    status = str(row.get("status") or "")
    if status == "completed":
        return 1.0, 0.0
    if status == "cancelled" and row.get("settled"):
        return 1.0, 0.0

    is_subsequent = int(row.get("index") or 0) > 0
    base_sec = float(
        baseline["subsequentVideoSeconds"] if is_subsequent else baseline["avgVideoSeconds"]
    )

    if status == "queued":
        return 0.0, base_sec

    if status not in _ACTIVE_ITEM_STATUSES and row.get("settled"):
        return 0.0, 0.0

    lo, hi, waiting_slot = _step_progress_band(row)

    # Estimate intra-step progress conservatively without letting slot-wait time eat future steps.
    if waiting_slot:
        eff_prog = lo
    else:
        step_span = max(0.02, hi - lo)
        step_budget = max(20.0, base_sec * step_span)
        # Use stepStartedAt if recorded, else fall back gently to time since last message/update
        # capped at 60% of the current step so we never assume a running step is already finished.
        step_start = row.get("stepStartedAt")
        if step_start is not None:
            try:
                in_step = max(0.0, now - float(step_start))
            except (TypeError, ValueError):
                in_step = 0.0
            frac = min(0.82, in_step / step_budget)
        else:
            updated = row.get("updated")
            started = _row_started_at(row)
            if updated is not None:
                try:
                    in_step = max(0.0, now - float(updated))
                except (TypeError, ValueError):
                    in_step = 0.0
                # Heartbeats refresh `updated` periodically, so add a conservative 0.35 midpoint floor
                # plus elapsed time since update, capped below step ceiling.
                frac = min(0.75, 0.25 + (in_step / step_budget) * 0.5)
            elif started is not None:
                in_step = max(0.0, now - started)
                frac = min(0.70, (in_step / max(60.0, base_sec)) * 0.5)
            else:
                frac = 0.30
        eff_prog = lo + step_span * frac

    eff_prog = max(0.0, min(0.98, eff_prog))
    rem = max(15.0, base_sec * (1.0 - eff_prog))
    return round(eff_prog, 4), round(rem, 1)


def _estimate_avatar_slot_wait(
    running_items: list[dict[str, Any]],
    baseline: dict[str, Any],
    now: float,
) -> float:
    """Estimate how long a video waiting for the avatar slot must wait for a slot holder."""
    avatar_holders = [
        r for r in running_items
        if "avatars" in str(r.get("message") or "") and "等待" not in str(r.get("message") or "")
    ]
    if not avatar_holders:
        return 0.0
    holder_rems = []
    avg_sec = float(baseline["avgVideoSeconds"])
    avatar_stage_budget = max(60.0, avg_sec * 0.26)
    for h in avatar_holders:
        step_start = h.get("stepStartedAt") or h.get("updated") or _row_started_at(h)
        if step_start is not None:
            try:
                spent = max(0.0, now - float(step_start))
            except (TypeError, ValueError):
                spent = 0.0
            holder_rems.append(max(20.0, avatar_stage_budget - min(spent, avatar_stage_budget * 0.85)))
        else:
            holder_rems.append(avatar_stage_budget * 0.5)
    return round(min(holder_rems), 1) if holder_rems else 0.0


def _estimate_planning_remaining(planning: dict[str, Any] | None, baseline: dict[str, Any], now: float) -> float:
    if not planning:
        return 0.0
    st = str(planning.get("status") or "")
    if st in ("completed", "cancelled") and planning.get("settled"):
        return 0.0
    avg_plan = float(baseline["avgPlanningSeconds"])
    if st == "queued":
        return avg_plan
    if st in _ACTIVE_ITEM_STATUSES:
        started = _row_started_at(planning)
        if started is not None:
            spent = max(0.0, now - started)
            return round(max(10.0, avg_plan - min(spent, avg_plan * 0.85)), 1)
        return round(avg_plan * 0.5, 1)
    return 0.0


def format_eta_duration_zh(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return f"{sec} 秒"
    mins, rem = divmod(sec, 60)
    if mins < 60:
        return f"{mins} 分 {rem:02d} 秒" if (mins < 10 and rem > 0) else f"{mins} 分"
    hrs, m = divmod(mins, 60)
    return f"{hrs} 小时 {m} 分" if m else f"{hrs} 小时"


def estimate_batch_eta(
    task_pub: dict[str, Any],
    all_queue_items: list[dict[str, Any]],
    baseline: dict[str, Any],
    *,
    now: float | None = None,
) -> dict[str, Any]:
    """Estimate remaining seconds for a single batch using historical baseline + live step state."""
    now_sec = time.time() if now is None else float(now)
    rows = list(task_pub.get("queueItems") or [])
    planning = task_pub.get("planning")
    total = len(rows) or int(task_pub.get("count") or 0)
    completed = sum(1 for r in rows if r.get("status") == "completed") if rows else int(task_pub.get("completedCount") or 0)
    cancelled = sum(1 for r in rows if r.get("status") == "cancelled" and r.get("settled"))
    pending = max(0, total - completed - cancelled)

    running_rows = [
        r for r in rows
        if r.get("status") in _ACTIVE_ITEM_STATUSES
        or (not r.get("settled") and r.get("status") not in ("completed", "cancelled"))
    ]
    queued_rows = [r for r in rows if r.get("status") == "queued"]
    failed_rows = [r for r in rows if r.get("status") in _ATTENTION_ITEM_STATUSES]

    status = str(task_pub.get("status") or "")
    is_terminal = status in ("completed", "partial", "cancelled", "timed_out") or (bool(rows) and pending == 0)
    planning_active = bool(planning and planning.get("status") in _ACTIVE_ITEM_STATUSES)
    is_active = status in ("running", "stopping") or bool(running_rows) or planning_active
    is_paused = (not is_active) and (not is_terminal) and bool(failed_rows)

    avg_video = float(baseline["avgVideoSeconds"])
    pace_sec = float(baseline["parallelPaceSeconds"])
    sample_count = int(baseline["videoSampleCount"])
    ref_label = f"近 {sample_count} 条均条 {format_eta_duration_zh(avg_video)}" if sample_count > 0 else f"参考均条 {format_eta_duration_zh(avg_video)}"

    if is_terminal or pending == 0:
        return {
            "state": "done",
            "etaSeconds": 0,
            "avgVideoSeconds": avg_video,
            "paceSeconds": pace_sec,
            "sampleCount": sample_count,
            "text": "已完成" if (completed == total and total > 0) else "已结束",
            "sub": ref_label if total > 0 else "",
        }
    if is_paused:
        return {
            "state": "paused",
            "etaSeconds": None,
            "avgVideoSeconds": avg_video,
            "paceSeconds": pace_sec,
            "sampleCount": sample_count,
            "text": "已暂停",
            "sub": f"{len(failed_rows)} 条需处理",
        }
    if not is_active:
        # Queued batch not started yet: estimate its own execution duration cleanly as hint.
        own_est = round(
            _estimate_planning_remaining(planning, baseline, now_sec)
            + (avg_video if pending == 1 else avg_video + (pending - 1) * pace_sec),
            1,
        )
        return {
            "state": "queued",
            "etaSeconds": None,
            "estimatedDurationSeconds": int(round(own_est)),
            "avgVideoSeconds": avg_video,
            "paceSeconds": pace_sec,
            "sampleCount": sample_count,
            "text": "待开始",
            "sub": f"排队中 · 约需 {format_eta_duration_zh(own_est)}",
        }

    # Active batch: compute per-item step-calibrated remaining time.
    all_active_videos = [
        r for r in all_queue_items
        if (r.get("kind") or "video") == "video" and r.get("status") in _ACTIVE_ITEM_STATUSES
    ]
    slot_wait = _estimate_avatar_slot_wait(all_active_videos, baseline, now_sec)
    plan_rem = _estimate_planning_remaining(planning, baseline, now_sec)

    running_rems: list[float] = []
    for r in running_rows:
        _, rem = estimate_video_item_progress(r, baseline, now_sec)
        if "等待数字人并发槽位" in str(r.get("message") or ""):
            rem += slot_wait
        running_rems.append(rem)

    waiting_count = len(queued_rows)
    if running_rems:
        # Parallel running items finish when the slowest running item finishes;
        # additional queued videos extend the tail by empirical parallel pace.
        active_tail = max(running_rems)
        if waiting_count > 0:
            # Overlap: a queued item starts as soon as the earliest running slot frees up.
            earliest_free = min(running_rems)
            queued_tail = earliest_free + waiting_count * pace_sec
            total_rem = max(active_tail, queued_tail)
        else:
            total_rem = active_tail
    else:
        # Currently in planning before any video has claimed a slot.
        if pending <= 1:
            total_rem = plan_rem + avg_video
        else:
            total_rem = plan_rem + avg_video + (pending - 1) * pace_sec

    eta_sec = max(15, int(round(total_rem)))
    return {
        "state": "running",
        "etaSeconds": eta_sec,
        "avgVideoSeconds": avg_video,
        "paceSeconds": pace_sec,
        "sampleCount": sample_count,
        "text": "约 " + format_eta_duration_zh(eta_sec),
        "sub": ref_label,
    }


def compute_global_dashboard(app, *, now: float | None = None) -> dict[str, Any]:
    """Compute global task dashboard metrics (task-count primary, active-batch completed, machine load)."""
    now_sec = time.time() if now is None else float(now)
    queue_items = list((app.queue.public() or {}).get("items") or [])
    raw_queue_items = list((app.queue.data() or {}).get("items") or [])
    baseline = compute_timing_baseline(raw_queue_items)
    machine = sample_machine_load(app.project)

    # Read all tasks cleanly via existing SQLite store (fast indexed read).
    app.store.ensure_synced()
    conn = app.store._conn()
    rows = conn.execute(
        "SELECT id, status, count, completed_count, progress, title, updated_at FROM tasks"
    ).fetchall()

    # Group queue items by taskId for accurate per-task video counts and step progress.
    videos_by_task: dict[str, list[dict[str, Any]]] = {}
    planning_by_task: dict[str, dict[str, Any]] = {}
    for item in queue_items:
        tid = str(item.get("taskId") or "")
        if not tid:
            continue
        if item.get("kind") == "planning":
            planning_by_task[tid] = item
        elif (item.get("kind") or "video") == "video":
            videos_by_task.setdefault(tid, []).append(item)

    running_tasks = 0
    queued_tasks = 0
    attention_tasks = 0
    planning_tasks = 0

    running_videos = 0
    queued_videos = 0
    attention_videos = 0
    active_total_videos = 0
    active_completed_videos = 0

    active_progress_units = 0.0
    active_running_items: list[dict[str, Any]] = []
    active_queued_video_count = 0
    pending_plan_rems: list[float] = []

    for row in rows:
        tid = str(row["id"])
        st = str(row["status"] or "")
        task_count = max(0, int(row["count"] or 0))
        task_completed = max(0, int(row["completed_count"] or 0))
        vrows = videos_by_task.get(tid) or []
        plan = planning_by_task.get(tid)

        v_running = [
            v for v in vrows
            if v.get("status") in _ACTIVE_ITEM_STATUSES
            or (not v.get("settled") and v.get("status") not in ("completed", "cancelled", "queued"))
        ]
        v_queued = [v for v in vrows if v.get("status") == "queued"]
        v_completed = [v for v in vrows if v.get("status") == "completed"]
        v_attention = [v for v in vrows if v.get("status") in _ATTENTION_ITEM_STATUSES]
        v_cancelled = [v for v in vrows if v.get("status") == "cancelled" and v.get("settled")]

        plan_running = bool(plan and plan.get("status") in _ACTIVE_ITEM_STATUSES)
        is_running_task = st in ("running", "stopping") or bool(v_running) or plan_running
        is_queued_task = (not is_running_task) and (st == "queued" or bool(v_queued))
        is_attention_task = (st in _ATTENTION_TASK_STATUSES) or bool(v_attention)

        if is_attention_task:
            attention_tasks += 1
            attention_videos += len(v_attention) if v_attention else max(1, task_count - task_completed)

        if is_running_task:
            running_tasks += 1
            if plan_running and not v_running:
                planning_tasks += 1
            tot = max(0, (len(vrows) - len(v_cancelled)) if vrows else task_count)
            comp = len(v_completed) if vrows else min(tot, task_completed)
            active_total_videos += tot
            active_completed_videos += comp
            running_videos += len(v_running) if v_running else (0 if plan_running else max(0, tot - comp))
            queued_videos += len(v_queued)
            active_queued_video_count += len(v_queued)

            if vrows:
                for v in vrows:
                    if v.get("status") == "cancelled" and v.get("settled"):
                        continue
                    prog, _ = estimate_video_item_progress(v, baseline, now_sec)
                    active_progress_units += prog
                active_running_items.extend(v_running)
            else:
                active_progress_units += tot * max(0.0, min(1.0, float(row["progress"] or 0) / 100.0))

            if plan and not v_running:
                pending_plan_rems.append(_estimate_planning_remaining(plan, baseline, now_sec))

        elif is_queued_task:
            queued_tasks += 1
            tot = max(0, (len(vrows) - len(v_cancelled)) if vrows else task_count)
            comp = len(v_completed) if vrows else min(tot, task_completed)
            rem_q = len(v_queued) if vrows else max(0, tot - comp)
            active_total_videos += tot
            active_completed_videos += comp
            queued_videos += rem_q
            active_queued_video_count += rem_q
            active_progress_units += comp
            if plan:
                pending_plan_rems.append(_estimate_planning_remaining(plan, baseline, now_sec))

    active_tasks = running_tasks + queued_tasks
    pending_videos = max(0, active_total_videos - active_completed_videos)
    active_completion_rate = (
        int(round((active_completed_videos / active_total_videos) * 100))
        if active_total_videos > 0
        else 0
    )
    active_progress_percent = (
        max(0, min(100, int(round((active_progress_units / active_total_videos) * 100))))
        if active_total_videos > 0
        else 0
    )

    # Global ETA for clearing all currently active (running + queued) tasks.
    avg_video = float(baseline["avgVideoSeconds"])
    pace_sec = float(baseline["parallelPaceSeconds"])
    sample_count = int(baseline["videoSampleCount"])
    avg_ref_text = format_eta_duration_zh(avg_video)

    eta_seconds: int | None = None
    eta_text = "当前空闲"
    eta_sub = f"参考均条 {avg_ref_text}" if sample_count > 0 else "暂无进行中任务"

    if active_tasks > 0 and pending_videos > 0:
        slot_wait = _estimate_avatar_slot_wait(active_running_items, baseline, now_sec)
        running_rems: list[float] = []
        for item in active_running_items:
            _, rem = estimate_video_item_progress(item, baseline, now_sec)
            if "等待数字人并发槽位" in str(item.get("message") or ""):
                rem += slot_wait
            running_rems.append(rem)

        if running_rems:
            active_tail = max(running_rems)
            if active_queued_video_count > 0:
                earliest_free = min(running_rems)
                queued_tail = earliest_free + active_queued_video_count * pace_sec
                total_rem = max(active_tail, queued_tail)
            else:
                total_rem = active_tail
        else:
            # All active tasks are in planning or queued waiting to start.
            lead_plan = min(pending_plan_rems) if pending_plan_rems else 0.0
            if pending_videos <= 1:
                total_rem = lead_plan + avg_video
            else:
                total_rem = lead_plan + avg_video + (pending_videos - 1) * pace_sec

        eta_seconds = max(15, int(round(total_rem)))
        eta_text = "约 " + format_eta_duration_zh(eta_seconds)
        eta_sub = f"待完 {pending_videos} 条 · 均条约 {avg_ref_text}"
    elif attention_tasks > 0 and active_tasks == 0:
        eta_text = "已暂停"
        eta_sub = f"{attention_tasks} 个任务待处理"

    # Headline status line
    if running_tasks > 0:
        parts = [f"{running_tasks} 个任务制作中"]
        if running_videos > 0:
            parts[0] += f"（{running_videos} 条视频并行）" if running_videos > 1 else "（1 条视频运行中）"
        elif planning_tasks > 0:
            parts[0] += f"（{planning_tasks} 个策划中）"
        if queued_tasks > 0:
            parts.append(f"{queued_tasks} 个任务排队")
        if attention_tasks > 0:
            parts.append(f"{attention_tasks} 个异常待处理")
        status_line = " · ".join(parts)
    elif queued_tasks > 0:
        status_line = f"{queued_tasks} 个任务排队等待中（共 {queued_videos} 条视频）"
    elif attention_tasks > 0:
        status_line = f"{attention_tasks} 个任务出现异常或中断，请及时查看处理"
    else:
        status_line = "当前没有进行中的制作任务，产线空闲"

    return {
        "sampledAt": round(now_sec, 1),
        "hasActive": active_tasks > 0,
        "hasAttention": attention_tasks > 0,
        "statusLine": status_line,
        "activeProgressPercent": active_progress_percent,
        "activeTasks": active_tasks,
        "runningTasks": running_tasks,
        "planningTasks": planning_tasks,
        "queuedTasks": queued_tasks,
        "attentionTasks": attention_tasks,
        "runningVideos": running_videos,
        "queuedVideos": queued_videos,
        "attentionVideos": attention_videos,
        "activeTotalVideos": active_total_videos,
        "activeCompletedVideos": active_completed_videos,
        "activePendingVideos": pending_videos,
        "activeCompletionRate": active_completion_rate,
        "etaSeconds": eta_seconds,
        "etaText": eta_text,
        "etaSub": eta_sub,
        "baseline": baseline,
        "machine": machine,
    }
