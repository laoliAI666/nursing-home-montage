"""Bounded deterministic execution, with native Agent review gates.

This worker runs inside the authorized local service. It never starts an LLM,
accepts arbitrary shell text, or declares a visual review on the Agent's behalf.
"""
import contextlib
import hashlib
import html
import json
import os
from pathlib import Path
import re
import threading

from duration import measured_duration
from narration_timing import duration_rule, within_target
import shutil
import signal
import subprocess
import sys
import time
import weakref

STEPS = ['validate-plan', 'setup', 'content-review', 'preflight', 'voice', 'build',
         'avatars', 'provider-review', 'cutouts', 'cover', 'carve', 'check',
         'snapshot', 'layout-review', 'render', 'verify', 'final-review', 'package']
PHASE = {'validate-plan':1, 'setup':1, 'preflight':2, 'content-review':1, 'voice':2,
         'build':2, 'avatars':2, 'provider-review':2, 'cutouts':3, 'cover':3,
         'carve':3, 'check':3, 'snapshot':3, 'layout-review':3, 'render':4,
         'verify':4, 'final-review':4, 'package':5}
REVIEW_ACTIONS = {'content':'review-content', 'provider':'review-provider',
                  'final':'review', 'contrast':'review-contrast'}

class PreparationTimeout(ValueError):
    pass


class StepTimeout(PreparationTimeout):
    pass


STEP_TIMEOUTS = {
    'inventory': 600,
    'revise': 600,
    'validate-plan': 120,
    'setup': 300,
    'preflight': 300,
    'voice': 720,
    'voice-tts': 420,
    'voice-align': 420,
    'build': 300,
    'avatars': 300,
    'cutouts': 900,
    'cover': 300,
    'cover-generate': 300,
    'carve': 300,
    'check': 300,
    'snapshot': 300,
    'render': 1200,
    'verify': 300,
    'package': 300,
    'repair-audio-peak': 300,
}

# Stages with long CPU/network work use a stall watchdog in addition to the overall cap.
STEP_STALL_TIMEOUTS = {
    'voice': 180,
    'voice-tts': 180,
    'voice-align': 180,
}

# Local CPU/memory-heavy steps share controlled slots to prevent OOM when videos run in parallel.
# Note: 'voice-tts' and 'avatars' are cloud I/O and intentionally excluded so cloud waits overlap with local rendering.
# 'cover', 'cover-generate' (second Chromium browser) and 'carve' (Node/FFmpeg audio mix) are included so they never
# stack ~1GB+ on top of an active FFmpeg render on memory-constrained servers.
HEAVY_LOCAL_STEPS = frozenset({
    'voice', 'voice-align', 'cutouts', 'cover', 'cover-generate', 'carve',
    'check', 'snapshot', 'render', 'verify', 'repair-audio-peak',
})
WORKER_HEAVY_ACTIONS = frozenset({'voice-align', 'cutouts', 'check', 'snapshot', 'render', 'verify'})
WORKER_MODEL_ACTIONS = frozenset({'voice-align', 'cutouts'})
WORKER_BROWSER_ACTIONS = frozenset({'cover', 'cover-generate'})
WORKER_LIGHT_ACTIONS = frozenset({
    'validate-plan', 'setup', 'preflight', 'build',
    'carve', 'package', 'review-content', 'review-provider', 'review-contrast', 'review',
})
AVATAR_WAIT_SECONDS = 180
DEFAULT_HEAVY_IDLE_TTL_SECONDS = 180.0
DEFAULT_LIGHT_IDLE_TTL_SECONDS = 120.0
DEFAULT_HEAVY_MAX_JOBS = 12
DEFAULT_HEAVY_MAX_RSS_MB = 6144
CONSTRAINED_MEMORY_BUDGET_MB = 10240
RENDER_EVICT_MEMORY_BUDGET_MB = 12288


class _SlotWaitAborted(Exception):
    """Internal signal used to stop background prep threads cleanly if the main step finishes first."""
    pass
_POOL_ATTACH_LOCK = threading.RLock()
_ATEXIT_LOCK = threading.Lock()
_LIVE_POOLS = weakref.WeakSet()
_ATEXIT_REGISTERED = False


def _shutdown_live_pools():
    for pool in list(_LIVE_POOLS):
        try:
            pool.shutdown_all()
        except Exception:
            pass


def _ensure_pool_atexit():
    global _ATEXIT_REGISTERED
    with _ATEXIT_LOCK:
        if not _ATEXIT_REGISTERED:
            import atexit
            atexit.register(_shutdown_live_pools)
            _ATEXIT_REGISTERED = True


def _env_int(name, default, *, minimum=0, maximum=16):
    raw = str(os.environ.get(name) or '').strip()
    if raw:
        try:
            return max(minimum, min(maximum, int(raw)))
        except ValueError:
            pass
    return default


def _env_float(name, default, *, minimum=0.0):
    raw = str(os.environ.get(name) or '').strip()
    if raw:
        try:
            return max(minimum, float(raw))
        except ValueError:
            pass
    return default


def _role_for_action(action):
    if action in WORKER_HEAVY_ACTIONS:
        return 'heavy'
    if action in WORKER_BROWSER_ACTIONS:
        return 'browser'
    return 'light'


def _parse_cgroup_bytes(path):
    try:
        raw = Path(path).read_text(encoding='utf-8', errors='ignore').strip()
        if not raw or raw == 'max':
            return None
        val = int(raw)
        if val <= 0 or val >= (1 << 50):
            return None
        return val
    except (OSError, ValueError):
        return None


def _cgroup_memory_limit_mb():
    """Return the lowest Linux cgroup memory.high/memory.max limit in MB, or None if unbounded/non-Linux."""
    if not sys.platform.startswith('linux'):
        return None
    limits = []
    cg_root = Path('/sys/fs/cgroup')
    # Inspect current process cgroup v2 hierarchy (and root fallback) for memory.high / memory.max
    v2_dirs = []
    try:
        for line in Path('/proc/self/cgroup').read_text(encoding='utf-8', errors='ignore').splitlines():
            parts = line.split(':', 2)
            if len(parts) == 3 and parts[0] == '0' and parts[1] == '':
                rel = parts[2].strip().lstrip('/')
                cur = cg_root / rel if rel else cg_root
                while True:
                    v2_dirs.append(cur)
                    if cur == cg_root or cur.parent == cur:
                        break
                    cur = cur.parent
                break
    except OSError:
        pass
    if cg_root not in v2_dirs:
        v2_dirs.append(cg_root)
    for directory in v2_dirs:
        for fname in ('memory.high', 'memory.max'):
            val = _parse_cgroup_bytes(directory / fname)
            if val is not None:
                limits.append(val)
    # Also check legacy cgroup v1 limit if present
    v1_val = _parse_cgroup_bytes('/sys/fs/cgroup/memory/memory.limit_in_bytes')
    if v1_val is not None:
        limits.append(v1_val)
    if not limits:
        return None
    return max(256, int(min(limits) // (1024 * 1024)))


def _host_memory_mb():
    """Best-effort total physical memory of the host in MB, or None if unavailable."""
    if sys.platform.startswith('linux'):
        try:
            for line in Path('/proc/meminfo').read_text(encoding='utf-8', errors='ignore').splitlines():
                if line.startswith('MemTotal:'):
                    kb = int(line.split()[1])
                    if kb > 0:
                        return max(256, int(kb // 1024))
        except (OSError, ValueError, IndexError):
            pass
    try:
        pages = os.sysconf('SC_PHYS_PAGES')
        page_size = os.sysconf('SC_PAGE_SIZE')
        if isinstance(pages, int) and isinstance(page_size, int) and pages > 0 and page_size > 0:
            return max(256, int((pages * page_size) // (1024 * 1024)))
    except (AttributeError, OSError, ValueError):
        pass
    return None


def _effective_memory_budget_mb():
    """Return effective memory budget (MB), accounting for env override, Linux cgroup quotas, and host RAM."""
    raw = str(os.environ.get('MONTAGE_MEMORY_BUDGET_MB') or '').strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    candidates = [v for v in (_host_memory_mb(), _cgroup_memory_limit_mb()) if isinstance(v, int) and v > 0]
    return min(candidates) if candidates else None


def _is_constrained_memory(budget_mb):
    raw = str(os.environ.get('MONTAGE_LOW_MEMORY_MODE') or '').strip().lower()
    if raw in ('1', 'true', 'yes', 'on'):
        return True
    if raw in ('0', 'false', 'no', 'off'):
        return False
    return budget_mb is not None and budget_mb <= CONSTRAINED_MEMORY_BUDGET_MB


def _default_heavy_max_rss_mb(budget_mb=None):
    raw = str(os.environ.get('MONTAGE_HEAVY_WORKER_MAX_RSS_MB') or '').strip()
    if raw:
        try:
            return max(0, min(65536, int(raw)))
        except ValueError:
            pass
    if budget_mb is not None:
        if budget_mb <= 8192:
            return max(768, min(1400, int(budget_mb * 0.18)))
        if budget_mb <= 16384:
            return min(DEFAULT_HEAVY_MAX_RSS_MB, max(1536, int(budget_mb * 0.22)))
    return DEFAULT_HEAVY_MAX_RSS_MB


def _render_clean_worker_rss_mb(budget_mb=None):
    raw = str(os.environ.get('MONTAGE_RENDER_CLEAN_WORKER_RSS_MB') or '').strip()
    if raw:
        try:
            return max(0, min(65536, int(raw)))
        except ValueError:
            pass
    if _is_constrained_memory(budget_mb) or (budget_mb is not None and budget_mb <= RENDER_EVICT_MEMORY_BUDGET_MB):
        eff = budget_mb if (budget_mb is not None and budget_mb > 0) else 8192
        return max(512, min(900, int(eff * 0.12)))
    return 0


def _process_rss_mb(pid):
    """Best-effort current resident memory (MB) of a child worker process; returns None if unavailable."""
    if not pid or pid <= 0:
        return None
    if sys.platform.startswith('linux'):
        try:
            for line in Path(f'/proc/{pid}/status').read_text(encoding='utf-8', errors='ignore').splitlines():
                if line.startswith('VmRSS:'):
                    kb = int(line.split()[1])
                    return kb / 1024.0
        except (OSError, ValueError, IndexError):
            return None
        return None
    if sys.platform == 'darwin':
        try:
            out = subprocess.check_output(['ps', '-o', 'rss=', '-p', str(pid)], text=True, timeout=2).strip()
            if out:
                return int(out) / 1024.0
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    return None


class _ResidentWorker:
    """One persistent engine_worker.py process bound to a specific frozen engine."""

    def __init__(self, cmd, cwd, env, *, engine_dir='', role='light'):
        self.cmd = list(cmd)
        self.cwd = str(cwd)
        self.engine_dir = str(engine_dir)
        self.role = str(role)
        self.last_used = time.monotonic()
        self.jobs_run = 0
        self.has_model_cache = False
        self.proc = subprocess.Popen(
            self.cmd,
            cwd=self.cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding='utf-8',
            bufsize=1,
            start_new_session=sys.platform != 'win32',
        )
        self.pid = self.proc.pid
        ready_line = self.proc.stdout.readline() if self.proc.stdout else ''
        if not ready_line:
            stop_process(self.proc, grace_seconds=2)
            raise RuntimeError('engine_worker failed to emit ready handshake')
        data = json.loads(ready_line)
        if not data.get('ready'):
            stop_process(self.proc, grace_seconds=2)
            raise RuntimeError('engine_worker unexpected handshake')

    def alive(self):
        return self.proc.poll() is None

    def request_quit(self):
        if self.proc.poll() is None and self.proc.stdin:
            try:
                self.proc.stdin.write('{"cmd":"quit"}\n')
                self.proc.stdin.flush()
            except Exception:
                pass

    def close(self, *, grace_seconds=3, quit_sent=False):
        if self.proc.poll() is None:
            if not quit_sent:
                self.request_quit()
            try:
                self.proc.wait(timeout=max(0.1, grace_seconds))
            except Exception:
                pass
        if self.proc.poll() is None:
            stop_process(self.proc, grace_seconds=max(1, int(grace_seconds)))
        for fh in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass


def _close_workers(workers, *, grace_seconds=3):
    live = [w for w in workers if w is not None]
    if not live:
        return
    for w in live:
        try:
            w.request_quit()
        except Exception:
            pass
    deadline = time.monotonic() + max(0.2, grace_seconds)
    for w in live:
        remaining = max(0.05, deadline - time.monotonic())
        try:
            w.close(grace_seconds=remaining, quit_sent=True)
        except Exception:
            pass


class _EngineWorkerPool:
    """App-shared, bounded pool of resident engine_worker.py processes with idle TTL reaping.

    Capacities are enforced globally per role across all engine directories so switching
    frozen engines or running many videos never accumulates leaked processes.
    """

    def __init__(
        self,
        *,
        worker_factory=_ResidentWorker,
        clock=time.monotonic,
        rss_probe=_process_rss_mb,
        memory_budget_probe=_effective_memory_budget_mb,
    ):
        self._lock = threading.Lock()
        # role -> list of (engine_dir_str, worker), ordered oldest -> newest (LRU at index 0)
        self._idle = {}
        self._active = set()
        self._worker_factory = worker_factory
        self._clock = clock
        self._rss_probe = rss_probe
        self._memory_budget_probe = memory_budget_probe
        _ensure_pool_atexit()
        _LIVE_POOLS.add(self)

    def _memory_budget_mb(self):
        if self._memory_budget_probe is None:
            return None
        try:
            val = self._memory_budget_probe()
            return int(val) if isinstance(val, (int, float)) and val > 0 else None
        except Exception:
            return None

    def _should_recycle_on_release(self, role, worker):
        if role != 'heavy':
            return False
        max_jobs = _env_int('MONTAGE_HEAVY_WORKER_MAX_JOBS', DEFAULT_HEAVY_MAX_JOBS, minimum=0, maximum=1000)
        if max_jobs > 0 and getattr(worker, 'jobs_run', 0) >= max_jobs:
            return True
        max_rss_mb = _default_heavy_max_rss_mb(self._memory_budget_mb())
        if max_rss_mb > 0 and self._rss_probe is not None:
            rss = self._rss_probe(getattr(worker, 'pid', None))
            if rss is not None and rss >= max_rss_mb:
                return True
        return False

    def evict_idle_roles(self, roles):
        """Immediately close idle resident workers in the given roles to free RAM before memory spikes."""
        role_set = {str(r) for r in roles}
        to_close = []
        with self._lock:
            for r in role_set:
                bucket = self._idle.pop(r, None)
                if bucket:
                    to_close.extend(w for _, w in bucket)
        if to_close:
            _close_workers(to_close)
        return len(to_close)

    def prepare_for_render(self, engine_dir=None):
        """Reclaim cached model/browser memory before spawning a peak-RAM FFmpeg render."""
        budget = self._memory_budget_mb()
        constrained = _is_constrained_memory(budget)
        tight = constrained or (budget is not None and budget <= RENDER_EVICT_MEMORY_BUDGET_MB)
        clean_rss_mb = _render_clean_worker_rss_mb(budget)
        evict_roles = ('browser', 'light') if tight else ('browser',)
        to_close = []
        with self._lock:
            for r in evict_roles:
                bucket = self._idle.pop(r, None)
                if bucket:
                    to_close.extend(w for _, w in bucket)
            if tight or clean_rss_mb > 0:
                heavy_bucket = self._idle.get('heavy') or []
                if heavy_bucket:
                    kept = []
                    for eng, w in heavy_bucket:
                        recycle = False
                        if not w.alive():
                            recycle = True
                        elif tight and getattr(w, 'has_model_cache', False):
                            recycle = True
                        elif clean_rss_mb > 0 and self._rss_probe is not None:
                            rss = self._rss_probe(getattr(w, 'pid', None))
                            if rss is not None and rss >= clean_rss_mb:
                                recycle = True
                        if recycle:
                            to_close.append(w)
                        else:
                            kept.append((eng, w))
                    if kept:
                        self._idle['heavy'] = kept
                    else:
                        self._idle.pop('heavy', None)
        if to_close:
            _close_workers(to_close)
        return len(to_close)

    def _max_idle_for(self, role):
        if role == 'heavy':
            from job_queue import heavy_concurrency_limit
            cap = heavy_concurrency_limit()
            return min(cap, _env_int('MONTAGE_MAX_IDLE_HEAVY_WORKERS', 1, minimum=0, maximum=4))
        if role == 'browser':
            return _env_int('MONTAGE_MAX_IDLE_BROWSER_WORKERS', 1, minimum=0, maximum=2)
        return _env_int('MONTAGE_MAX_IDLE_LIGHT_WORKERS', 2, minimum=0, maximum=4)

    def _idle_ttl_for(self, role):
        unified = str(os.environ.get('MONTAGE_WORKER_IDLE_TTL_SECONDS') or '').strip()
        if unified:
            return _env_float('MONTAGE_WORKER_IDLE_TTL_SECONDS', DEFAULT_HEAVY_IDLE_TTL_SECONDS, minimum=0.0)
        if role == 'heavy':
            return _env_float('MONTAGE_HEAVY_WORKER_IDLE_TTL_SECONDS', DEFAULT_HEAVY_IDLE_TTL_SECONDS, minimum=0.0)
        return _env_float('MONTAGE_LIGHT_WORKER_IDLE_TTL_SECONDS', DEFAULT_LIGHT_IDLE_TTL_SECONDS, minimum=0.0)

    def _collect_expired_locked(self, now):
        to_close = []
        for role, bucket in list(self._idle.items()):
            ttl = self._idle_ttl_for(role)
            kept = []
            for eng, w in bucket:
                if not w.alive():
                    to_close.append(w)
                elif ttl <= 0 or (now - getattr(w, 'last_used', now)) >= ttl:
                    to_close.append(w)
                else:
                    kept.append((eng, w))
            if kept:
                self._idle[role] = kept
            else:
                self._idle.pop(role, None)
        return to_close

    def borrow(self, engine_dir, role, cmd, cwd, env):
        eng_key = str(Path(engine_dir).resolve())
        role = str(role)
        to_close = []
        with self._lock:
            now = self._clock()
            to_close.extend(self._collect_expired_locked(now))
            bucket = self._idle.get(role) or []
            for idx in range(len(bucket) - 1, -1, -1):
                eng, w = bucket[idx]
                if eng == eng_key:
                    bucket.pop(idx)
                    if not bucket:
                        self._idle.pop(role, None)
                    if w.alive():
                        w.last_used = now
                        self._active.add(w)
                        found = w
                        break
                    to_close.append(w)
            else:
                found = None
                # Before spawning a new heavy/browser worker for a different engine,
                # evict stale idle workers of the same role first to avoid double peak memory.
                if role in ('heavy', 'browser') and bucket:
                    for _, stale in bucket:
                        to_close.append(stale)
                    self._idle.pop(role, None)
        if to_close:
            _close_workers(to_close)
        if found is not None:
            return found
        w = self._worker_factory(cmd, cwd, env, engine_dir=eng_key, role=role)
        w.last_used = self._clock()
        with self._lock:
            self._active.add(w)
        return w

    def release(self, engine_dir, role, worker, *, healthy=True):
        eng_key = str(Path(engine_dir).resolve())
        role = str(role)
        if healthy:
            worker.jobs_run = getattr(worker, 'jobs_run', 0) + 1
        recycle = bool(healthy and worker.alive() and self._should_recycle_on_release(role, worker))
        to_close = []
        with self._lock:
            now = self._clock()
            self._active.discard(worker)
            to_close.extend(self._collect_expired_locked(now))
            max_idle = self._max_idle_for(role)
            ttl = self._idle_ttl_for(role)
            if healthy and not recycle and worker.alive() and max_idle > 0 and ttl > 0:
                worker.last_used = now
                bucket = self._idle.setdefault(role, [])
                bucket.append((eng_key, worker))
                while len(bucket) > max_idle:
                    _, evicted = bucket.pop(0)
                    to_close.append(evicted)
            else:
                to_close.append(worker)
        if to_close:
            _close_workers(to_close)

    def reap_idle(self, now=None):
        with self._lock:
            ts = self._clock() if now is None else now
            to_close = self._collect_expired_locked(ts)
        if to_close:
            _close_workers(to_close)
        return len(to_close)

    def stats(self):
        with self._lock:
            return {
                'active': len(self._active),
                'idleByRole': {role: len(bucket) for role, bucket in self._idle.items()},
                'idleTotal': sum(len(bucket) for bucket in self._idle.values()),
            }

    def warmup_async(self, engine_dir, role, worker_cmd, cwd, env, targets=('onnx', 'whisper', 'overlay_daemon')):
        """Asynchronously spin up and warm an idle resident worker if none exists for this role."""
        eng_key = str(Path(engine_dir).resolve())
        with self._lock:
            if self._idle.get(role):
                return False
            if any(w.role == role and w.engine_dir == eng_key for w in self._active):
                return False
            if getattr(self, '_warming_roles', None) is None:
                self._warming_roles = set()
            warm_key = (role, eng_key)
            if warm_key in self._warming_roles:
                return False
            self._warming_roles.add(warm_key)

        def _do_warmup():
            worker = None
            healthy = False
            try:
                worker = self.borrow(engine_dir, role, worker_cmd, cwd, env)
                if any(t in ('onnx', 'whisper') for t in targets):
                    worker.has_model_cache = True
                req = {
                    'cmd': 'warmup',
                    'targets': list(targets),
                    'env': {
                        k: env.get(k)
                        for k in (
                            'MONTAGE_PROJECT_ROOT', 'MONTAGE_WORKBENCH_MODE', 'UV_CACHE_DIR',
                            'MONTAGE_MATTE_BACKEND', 'MONTAGE_RVM_MODEL', 'MONTAGE_MODNET_MODEL',
                            'MONTAGE_U2NET_MODEL', 'MONTAGE_ASR_BACKEND',
                        )
                        if k in env
                    },
                }
                worker.proc.stdin.write(json.dumps(req, ensure_ascii=False) + '\n')
                worker.proc.stdin.flush()
                line = worker.proc.stdout.readline()
                if line:
                    resp = json.loads(line)
                    healthy = bool(resp.get('done'))
            except Exception:
                healthy = False
            finally:
                if worker is not None:
                    self.release(engine_dir, role, worker, healthy=healthy)
                with self._lock:
                    self._warming_roles.discard(warm_key)

        t = threading.Thread(target=_do_warmup, name=f'worker-warmup-{role}', daemon=True)
        t.start()
        return True

    def shutdown_all(self):
        with self._lock:
            workers = list(self._active)
            for bucket in self._idle.values():
                workers.extend(w for _, w in bucket)
            self._active.clear()
            self._idle.clear()
        _close_workers(workers, grace_seconds=3)


def get_shared_worker_pool(app):
    """Return the single _EngineWorkerPool attached to `app`, creating it lazily once."""
    pool = getattr(app, 'worker_pool', None)
    if isinstance(pool, _EngineWorkerPool):
        return pool
    with _POOL_ATTACH_LOCK:
        pool = getattr(app, 'worker_pool', None)
        if isinstance(pool, _EngineWorkerPool):
            return pool
        pool = _EngineWorkerPool()
        try:
            setattr(app, 'worker_pool', pool)
        except Exception:
            pass
        return pool


def _rotate_log(path, keep=3):
    """Keep the most recent `keep` historical attempt logs (.1 .. .keep) instead of overwriting."""
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        return
    for idx in range(keep, 0, -1):
        src = path if idx == 1 else path.with_name(f'{path.name}.{idx - 1}')
        dst = path.with_name(f'{path.name}.{idx}')
        if src.is_file():
            try:
                src.replace(dst)
            except OSError:
                pass


def _activity_signature(job, action, stdout, stderr):
    """Cheap progress signature for stall detection (stdout/stderr growth + voice artifacts)."""
    sig = []
    for p in (stdout, stderr):
        try:
            st = p.stat()
            sig.append((st.st_size, int(st.st_mtime_ns)))
        except OSError:
            sig.append((0, 0))
    if action in ('voice', 'voice-tts', 'voice-align'):
        voice_dir = Path(job) / 'runs' / 'voice'
        if voice_dir.is_dir():
            latest_mtime = 0
            file_count = 0
            total_size = 0
            for sub in (voice_dir, voice_dir / 'chunks'):
                if sub.is_dir():
                    try:
                        for child in sub.iterdir():
                            try:
                                st = child.stat()
                                file_count += 1
                                total_size += st.st_size
                                if st.st_mtime_ns > latest_mtime:
                                    latest_mtime = st.st_mtime_ns
                            except OSError:
                                pass
                    except OSError:
                        pass
            sig.append((file_count, total_size, latest_mtime))
    return tuple(sig)


def stop_process(process, grace_seconds=12):
    if sys.platform == 'win32':
        try:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                           capture_output=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=grace_seconds)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait()


def fingerprint(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def review_notices(job, read):
    records = read(job / 'review-notices.json', {})
    return [dict(stage=stage, text=text) for stage, record in records.items()
            for text in record.get('findings', [])]


class Pipeline:
    def __init__(self, app, read, write, invoke=None):
        self.app, self.read, self.write = app, read, write
        self.invoke_override = invoke
        self._workers = get_shared_worker_pool(app)

    def shutdown_workers(self):
        self._workers.shutdown_all()

    def row(self, ident, lease):
        self.app.queue.expire_head()
        _, row = self.app.queue.checked(ident, lease)
        if row['status'] not in ('running', 'stopping'): raise ValueError('请先由当前子 Agent 领取作业')
        return row

    def engine(self, job):
        runtime = self.read(job / 'runtime.json', {})
        skill = Path(runtime.get('engine', self.app.skill))
        entry = skill / 'scripts/montage.py'
        if not entry.is_file(): raise ValueError('原冻结引擎缺失，不改用新版继续付费生成')
        return entry

    def _refresh_pre_setup_runtime(self, job, journal):
        """If setup has never finished and no paid/render artifacts exist, unfreeze stale engine after workbench upgrade."""
        job = Path(job)
        steps = set(journal.get('steps') or [])
        if 'setup' in steps or not steps.issubset({'validate-plan', 'content-review'}):
            return None
        runtime_path = job / 'runtime.json'
        if not runtime_path.is_file():
            return None
        for paid_marker in ('voice.json', 'avatars.json', 'cover.png', 'renders', 'runs'):
            if (job / paid_marker).exists():
                return None
        runtime = self.read(runtime_path, {})
        if not isinstance(runtime, dict):
            return None
        version_file = self.app.skill / 'VERSION'
        current_version = version_file.read_text(encoding='utf-8').strip() if version_file.is_file() else ''
        frozen_version = str(runtime.get('version') or '').strip()
        frozen_engine = Path(runtime.get('engine') or '')
        lock_differs = False
        try:
            cur_lock = self.app.skill / 'assets/render-project/package-lock.json'
            old_lock = frozen_engine / 'assets/render-project/package-lock.json'
            if cur_lock.is_file() and old_lock.is_file() and fingerprint(cur_lock) != fingerprint(old_lock):
                lock_differs = True
        except OSError:
            lock_differs = True
        if not lock_differs and (not current_version or frozen_version == current_version):
            return None
        runtime_path.unlink(missing_ok=True)
        for rel in (
            'package.json',
            'package-lock.json',
            'hyperframes.json',
            'dependencies-cache.json',
            'assets/gsap.min.js',
        ):
            p = job / rel
            if p.exists() or p.is_symlink():
                p.unlink(missing_ok=True)
        nm = job / 'node_modules'
        if nm.is_symlink():
            nm.unlink(missing_ok=True)
        return {'fromVersion': frozen_version or 'unknown', 'toVersion': current_version or 'current'}

    def _upgrade_engine_on_retry(self, job, row):
        """When retrying a failed/interrupted video after workbench upgrade, advance frozen engine code snapshot
        forward while preserving frozen settings, adapters, paid artifacts, and completed checkpoints."""
        if self.invoke_override or not isinstance(row, dict) or not row.get('upgradeEngineOnRetry'):
            return None
        job = Path(job)
        runtime_path = job / 'runtime.json'
        if not runtime_path.is_file():
            return None
        runtime = self.read(runtime_path, {})
        if not isinstance(runtime, dict):
            return None
        skill = Path(self.app.skill).resolve()
        version_file = skill / 'VERSION'
        current_version = version_file.read_text(encoding='utf-8').strip() if version_file.is_file() else ''
        frozen_version = str(runtime.get('version') or '').strip()
        from updater import is_newer_version
        if not current_version or not is_newer_version(current_version, frozen_version):
            return None
        frozen_engine = Path(runtime.get('engine') or '')
        try:
            cur_lock = skill / 'assets/render-project/package-lock.json'
            old_lock = frozen_engine / 'assets/render-project/package-lock.json'
            if cur_lock.is_file() and old_lock.is_file() and fingerprint(cur_lock) != fingerprint(old_lock):
                return None
        except OSError:
            return None
        scripts_dir = str(skill / 'scripts')
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        import uuid
        import project_config as pc
        from shared_cache import SharedCache, file_lock

        files = pc.runtime_files(skill, include_workbench=False)
        manifest = {str(p.relative_to(skill)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}
        ident = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:20]
        engines_dir = Path(self.app.project) / '.montage' / 'engines'
        engines_dir.mkdir(parents=True, exist_ok=True)
        engine = engines_dir / ident
        if not engine.exists():
            cache = SharedCache(Path(self.app.project))
            with file_lock(engine.with_suffix('.lock')):
                if not engine.exists():
                    staging = engine.with_name(f'.{ident}.{uuid.uuid4().hex[:8]}.tmp')
                    try:
                        staging.mkdir(parents=True)
                        for p in files:
                            relative = p.relative_to(skill)
                            dest = staging / relative
                            if relative.parts[0] == 'assets':
                                cache.share_immutable(p, dest, engine, namespace='assets')
                            else:
                                dest.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(p, dest)
                        staging.replace(engine)
                    finally:
                        if staging.exists():
                            shutil.rmtree(staging, ignore_errors=True)
        updated_runtime = {
            **runtime,
            'version': current_version,
            'engine': str(engine),
            'manifest': manifest,
        }
        self.write(runtime_path, updated_runtime)
        return {'fromVersion': frozen_version or 'unknown', 'toVersion': current_version, 'engine': str(engine)}

    def _ensure_cover_avatar_cached(self, job):
        """Pre-populate person cover-cache with current local ONNX matting before cover runs.

        Ensures both new jobs and pre-upgrade jobs frozen on older engines bypass the slow
        `hyperframes remove-background` (npm install onnxruntime-node) fallback.
        """
        if os.environ.get('MONTAGE_DISABLE_DIRECT_CUTOUT') == '1':
            return False
        job = Path(job)
        runtime = self.read(job / 'runtime.json', {})
        cfg = runtime.get('settings') if isinstance(runtime, dict) else None
        if not isinstance(cfg, dict):
            return False
        if not (cfg.get('cover') or {}).get('enabled'):
            return False
        person = cfg.get('person') or {}
        if person.get('coverPortrait'):
            return False
        person_id = str(person.get('id') or '').strip()
        portrait_raw = (cfg.get('avatar') or {}).get('portrait')
        if not person_id or not portrait_raw:
            return False
        portrait = Path(str(portrait_raw))
        if not portrait.is_file():
            return False
        cache_dir = self.app.project / '.montage' / 'people' / person_id / 'cover-cache' / fingerprint(portrait)
        target = cache_dir / 'portrait.png'
        if target.is_file() and target.stat().st_size > 0:
            return False
        script = self.app.skill / 'scripts/cover_matting.py'
        if not script.is_file():
            return False
        cache_dir.mkdir(parents=True, exist_ok=True)
        if os.name != 'nt':
            try:
                cache_dir.parent.chmod(0o755)
                cache_dir.chmod(0o755)
            except OSError:
                pass
        env = dict(os.environ)
        env['MONTAGE_PROJECT_ROOT'] = str(self.app.project)
        uv_cache = self.app.data / 'uv-cache'
        env['UV_CACHE_DIR'] = str(uv_cache)
        try:
            from runtime_env import ensure_shared_venv
            shared_py = ensure_shared_venv(
                self.app.skill / 'scripts/montage.py',
                project_root=self.app.project,
                uv_cache_dir=uv_cache,
            )
            if shared_py is not None:
                cmd = [str(shared_py), str(script), '--portrait-cutout', str(portrait), '--output', str(target)]
            else:
                cmd = self.command(script, '--portrait-cutout', str(portrait), '--output', str(target))
            res = subprocess.run(cmd, cwd=str(job), env=env, capture_output=True, text=True, timeout=180)
            return res.returncode == 0 and target.is_file() and target.stat().st_size > 0
        except Exception:
            return False

    def command(self, entry, *args):
        if getattr(self.app,'service_mode','standalone')=='host':
            # Retain the target's declared uv environment and the narrow mkdir
            # compatibility fix; native host permissions still apply unchanged.
            return [sys.executable,str(Path(__file__).with_name('runtime_compat.py')),str(entry),*map(str,args)]
        from runtime_env import python_command
        return python_command(
            entry,
            *args,
            project_root=self.app.project,
            uv_cache_dir=self.app.data / 'uv-cache',
        )

    def _slot_for(self, action):
        if action in HEAVY_LOCAL_STEPS:
            slot = getattr(self.app, 'heavy_slot', None)
            return slot, '等待本地计算/渲染槽位（另一条视频正在占用）'
        return None, ''

    def _bound_avatar_account_id(self, job):
        """Return the Volcengine account_id bound to any in-flight avatar task_id in this job."""
        runs_dir = Path(job) / 'runs'
        if not runs_dir.is_dir():
            return None
        for run_file in sorted(runs_dir.glob('avatar-*/run.json')):
            data = self.read(run_file, {})
            if isinstance(data, dict) and data.get('task_id') and data.get('avatar_account_id'):
                if data.get('phase') not in ('downloaded', 'failed', 'submit_rejected'):
                    return str(data['avatar_account_id']).strip() or None
        return None

    def _has_inflight_avatar_task(self, job):
        runs_dir = Path(job) / 'runs'
        if not runs_dir.is_dir():
            return False
        for run_file in runs_dir.glob('avatar-*/run.json'):
            data = self.read(run_file, {})
            if isinstance(data, dict) and data.get('task_id') and data.get('phase') not in ('failed', 'submit_rejected'):
                return True
        return False

    @contextlib.contextmanager
    def _hold_avatar_lease(self, row, lease, pool, wait_label, *, preferred_account_id=None, excluded_ids=(), phase=0):
        if pool is None:
            yield None
            return
        if not hasattr(pool, 'acquire_lease'):
            with self._hold_slot(row, lease, pool, wait_label, phase=phase):
                yield None
            return
        av_lease = pool.acquire_lease(
            preferred_account_id=preferred_account_id,
            excluded_ids=excluded_ids,
            blocking=False,
        )
        if av_lease is None:
            last_report = time.monotonic()
            self.app.queue.report(row['id'], lease, phase, 'running', wait_label)
            while av_lease is None:
                av_lease = pool.acquire_lease(
                    preferred_account_id=preferred_account_id,
                    excluded_ids=excluded_ids,
                    blocking=True,
                    timeout=0.5,
                )
                if av_lease is not None:
                    break
                self.app.queue.expire_head()
                current = self.app.queue.item(row['id'])
                if current.get('lease') != lease or current['status'] != 'running' or getattr(self.app, 'exiting', False):
                    raise ValueError('当前阶段已停止，云端任务 ID 与已有资产保留')
                now_mono = time.monotonic()
                if now_mono - last_report >= 60:
                    self.app.queue.report(row['id'], lease, phase, 'running', wait_label)
                    last_report = now_mono
        try:
            yield av_lease
        finally:
            pool.release_lease(av_lease)

    @contextlib.contextmanager
    def _hold_slot(self, row, lease, slot, wait_label, *, phase=0, abort_event=None):
        if slot is None:
            yield
            return
        if abort_event is not None and abort_event.is_set():
            raise _SlotWaitAborted()
        acquired = slot.acquire(blocking=False)
        if not acquired:
            last_report = time.monotonic()
            if abort_event is None:
                try:
                    self.app.queue.report(row['id'], lease, phase, 'running', wait_label)
                except ValueError:
                    raise
            while not acquired:
                if abort_event is not None and abort_event.is_set():
                    raise _SlotWaitAborted()
                acquired = slot.acquire(timeout=0.5)
                if acquired:
                    if abort_event is not None and abort_event.is_set():
                        slot.release()
                        raise _SlotWaitAborted()
                    break
                self.app.queue.expire_head()
                current = self.app.queue.item(row['id'])
                if current.get('lease') != lease or current['status'] != 'running' or getattr(self.app, 'exiting', False):
                    raise ValueError('当前阶段已停止，云端任务 ID 与已有资产保留')
                now_mono = time.monotonic()
                if abort_event is None and now_mono - last_report >= 60:
                    self.app.queue.report(row['id'], lease, phase, 'running', wait_label)
                    last_report = now_mono
        try:
            yield
        finally:
            slot.release()

    def _avatars_cached_locally(self, job):
        """Return True when every entry in avatars.json already has a hash-verified local video (or avatars is empty)."""
        try:
            avatars_path = job / 'avatars.json'
            if not avatars_path.is_file():
                return False
            avatars = self.read(avatars_path, None)
            if not isinstance(avatars, list):
                return False
            if not avatars:
                return True
            for avatar in avatars:
                if not isinstance(avatar, dict) or not avatar.get('id'):
                    return False
                record = self.read(job / 'assets' / ('avatar-' + str(avatar['id'])) / 'generation-source.json', {})
                if not isinstance(record, dict):
                    return False
                raw_video = str(record.get('video') or '').strip()
                expected_sha = str(record.get('videoSha256') or '').strip()
                if not raw_video or not expected_sha:
                    return False
                video = Path(raw_video)
                if not video.is_file() or fingerprint(video) != expected_sha:
                    return False
            return True
        except Exception:
            return False

    def _cutouts_cached_locally(self, job):
        """Return True when avatars is empty or every avatar cutout & composed HTML are already hash-verified."""
        try:
            avatars_path = job / 'avatars.json'
            if not avatars_path.is_file() or not (job / 'index.html').is_file():
                return False
            avatars = self.read(avatars_path, None)
            if not isinstance(avatars, list):
                return False
            if not avatars:
                return True
            if not self._avatars_cached_locally(job):
                return False
            for avatar in avatars:
                if not isinstance(avatar, dict) or not avatar.get('id') or not avatar.get('video'):
                    return False
                target = job / str(avatar['video'])
                if not target.is_file():
                    return False
                cut_rec = self.read(target.parent / 'cutout-source.json', {})
                if not isinstance(cut_rec, dict) or not cut_rec.get('sha256'):
                    return False
                if fingerprint(target) != str(cut_rec['sha256']):
                    return False
                stability = cut_rec.get('stability') or {}
                if isinstance(stability, dict) and stability and not stability.get('passed', True):
                    return False
            return True
        except Exception:
            return False

    def _avatar_wait_seconds(self, entry):
        try:
            if '0..300' in Path(entry).read_text(encoding='utf-8', errors='ignore'):
                return AVATAR_WAIT_SECONDS
        except OSError:
            pass
        return 45

    def _engine_supports(self, entry, subcommand):
        try:
            text = Path(entry).read_text(encoding='utf-8', errors='ignore')
            return f"'{subcommand}'" in text or f'"{subcommand}"' in text
        except OSError:
            return False

    def _worker_command(self, entry):
        worker_script = Path(entry).with_name('engine_worker.py')
        if not worker_script.is_file():
            return None
        if getattr(self.app, 'service_mode', 'standalone') == 'host':
            return [sys.executable, str(Path(__file__).with_name('runtime_compat.py')), str(worker_script)]
        from runtime_env import ensure_shared_venv
        py_exe = ensure_shared_venv(
            Path(entry),
            project_root=self.app.project,
            uv_cache_dir=self.app.data / 'uv-cache',
        )
        if py_exe is not None and py_exe.is_file():
            return [str(py_exe), str(worker_script)]
        return None

    def _run_via_resident_worker(self, row, lease, action, entry, cli_tail, env, stdout, stderr, receipt, job):
        role = _role_for_action(action)
        worker_cmd = self._worker_command(entry)
        if not worker_cmd:
            return None
        engine_dir = Path(entry).parents[1]
        if action == 'render':
            try:
                self._workers.prepare_for_render(engine_dir)
            except Exception:
                pass
        try:
            worker = self._workers.borrow(engine_dir, role, worker_cmd, self.app.project, env)
        except Exception:
            return None
        if action in WORKER_MODEL_ACTIONS:
            worker.has_model_cache = True
        env_patch = {
            k: env.get(k)
            for k in (
                'MONTAGE_PROJECT_ROOT', 'MONTAGE_WORKBENCH_MODE', 'UV_CACHE_DIR',
                'MONTAGE_QUEUE_ITEM', 'MONTAGE_QUEUE_LEASE',
                'MONTAGE_TARGET_DURATION_SECONDS', 'MONTAGE_ALLOW_DURATION_OVERRUN',
                'MONTAGE_WORKBENCH_DELIVERY', 'MONTAGE_RENDER_ENGINE',
                'MONTAGE_VLM_REVIEW_MODE', 'MONTAGE_ASR_BACKEND',
                'MONTAGE_MATTE_BACKEND', 'MONTAGE_RVM_MODEL', 'MONTAGE_MODNET_MODEL',
                'MONTAGE_U2NET_MODEL', 'MONTAGE_ENABLE_BGDIFF_AUTO',
                'MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS', 'MONTAGE_SKIP_NUMERAL_SENTINEL',
                'MONTAGE_MEZZANINE_HEAVY_ONLY',
            )
            if k in env
        }
        payload = {
            'args': [str(x) for x in cli_tail],
            'env': env_patch,
            'cwd': str(self.app.project),
            'stdoutPath': str(stdout),
            'stderrPath': str(stderr),
        }
        self.write(receipt, {
            'pid': worker.pid, 'state': 'running', 'action': action, 'residentWorker': role,
            'leaseHash': hashlib.sha256(lease.encode()).hexdigest(), 'started': time.time(),
        })
        done_ev = threading.Event()
        holder = {}

        def _reader():
            try:
                worker.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + '\n')
                worker.proc.stdin.flush()
                line = worker.proc.stdout.readline()
                if not line:
                    holder['broken'] = True
                else:
                    holder['resp'] = json.loads(line)
            except Exception as exc:
                holder['broken'] = True
                holder['exc'] = exc
            finally:
                done_ev.set()

        t_read = threading.Thread(target=_reader, name=f'worker-rpc-{action}', daemon=True)
        t_read.start()

        last_report = time.monotonic()
        step_timeout = STEP_TIMEOUTS.get(action, 600)
        stall_timeout = STEP_STALL_TIMEOUTS.get(action)
        deadline = last_report + step_timeout
        last_progress = last_report
        last_sig = _activity_signature(job, action, stdout, stderr) if stall_timeout else None

        while not done_ev.wait(timeout=0.5):
            self.app.queue.expire_head()
            current = self.app.queue.item(row['id'])
            now_mono = time.monotonic()
            if stall_timeout:
                sig = _activity_signature(job, action, stdout, stderr)
                if sig != last_sig:
                    last_sig = sig
                    last_progress = now_mono
            timed_out = deadline is not None and now_mono >= deadline
            stalled = bool(stall_timeout and (now_mono - last_progress) >= stall_timeout)
            exiting = bool(getattr(self.app, 'exiting', False))
            if current.get('lease') != lease or current['status'] != 'running' or timed_out or stalled or exiting:
                self._workers.release(engine_dir, role, worker, healthy=False)
                self.write(receipt, {
                    'pid': worker.pid, 'state': 'exited', 'action': action, 'residentWorker': role,
                    'cancelled': True, 'timedOut': bool(timed_out or stalled), 'stalled': bool(stalled), 'ended': time.time(),
                })
                if (timed_out or stalled) and current['status'] == 'running':
                    if stalled:
                        raise StepTimeout(f'{action} 阶段连续 {stall_timeout} 秒无新进展，已终止进程（已有分块缓存将自动续传）。')
                    raise StepTimeout(f'{action} 阶段超过 {step_timeout} 秒未返回，已终止进程。')
                raise ValueError('当前阶段已停止，云端任务 ID 与已有资产保留')
            if now_mono - last_report >= 60:
                try:
                    self.app.queue.report(row['id'], lease, PHASE.get(action, 0), 'running', '仍在执行本地步骤：' + action)
                except ValueError:
                    self._workers.release(engine_dir, role, worker, healthy=False)
                    self.write(receipt, {'pid': worker.pid, 'state': 'exited', 'action': action, 'cancelled': True, 'ended': time.time()})
                    raise
                last_report = now_mono

        t_read.join(timeout=2)
        if holder.get('broken') or 'resp' not in holder:
            self._workers.release(engine_dir, role, worker, healthy=False)
            self.write(receipt, {'pid': worker.pid, 'state': 'exited', 'action': action, 'returnCode': 1, 'ended': time.time()})
            return None

        resp = holder['resp']
        rc = int(resp.get('returncode', 0))
        self._workers.release(engine_dir, role, worker, healthy=worker.alive())
        self.write(receipt, {'pid': worker.pid, 'state': 'exited', 'action': action, 'residentWorker': role, 'returnCode': rc, 'ended': time.time()})
        result = resp.get('result')
        if not isinstance(result, dict):
            try:
                result = json.loads(stdout.read_text(encoding='utf-8'))
            except ValueError:
                result = {'error': self.app.redact(stderr.read_text()[-1500:] or stdout.read_text()[-1500:])}
        return rc, result

    def invoke(self, row, lease, action, extra=None, job=None, cli_args=None, *, lock_suffix=None, extra_env=None, slot_abort_event=None):
        if self.invoke_override: return self.invoke_override(row, lease, action, extra or [], job)
        job = Path(job or row['job'])
        if action == 'repair-audio-peak':
            entry = None
            cli_tail = None
            args = [sys.executable, str(Path(__file__).with_name('audio_peak.py')), str(job)]
        else:
            entry = self.engine(job)
            cli_tail = list(cli_args or [action, job, *(extra or [])])
            if action == 'setup': cli_tail.append('--install')
            if action == 'avatars': cli_tail += ['--wait-seconds', str(self._avatar_wait_seconds(entry))]
            args = self.command(entry, *cli_tail)
        env = {**os.environ, 'MONTAGE_PROJECT_ROOT':str(self.app.project),
               'MONTAGE_WORKBENCH_MODE':getattr(self.app, 'deploy_mode', 'local'),
               'UV_CACHE_DIR':str(self.app.data / 'uv-cache'),
               'MONTAGE_QUEUE_ITEM':row['id'], 'MONTAGE_QUEUE_LEASE':lease}
        if isinstance(extra_env, dict):
            for ek, ev in extra_env.items():
                if ev is None:
                    env.pop(str(ek), None)
                else:
                    env[str(ek)] = str(ev)
        from workspace import delivery_folder
        task = self.app.task(row['taskId'])
        target = task.get('targetDurationSeconds')
        env.pop('MONTAGE_TARGET_DURATION_SECONDS', None)
        env.pop('MONTAGE_ALLOW_DURATION_OVERRUN', None)
        if action in ('voice', 'voice-tts', 'voice-align') and target is not None:
            if self.read(job / 'duration-revision.json', {}).get('acceptedOutsideTarget'):
                # Drop target duration env so both current and legacy frozen engines accept the current audio.
                env['MONTAGE_ALLOW_DURATION_OVERRUN'] = '1'
            else:
                env['MONTAGE_TARGET_DURATION_SECONDS'] = str(target)
        if row['kind'] == 'video' and (output := delivery_folder(task,row['index'])):
            env['MONTAGE_WORKBENCH_DELIVERY'] = str(output)
        else:
            env.pop('MONTAGE_WORKBENCH_DELIVERY', None)
        owner=Path(row['job'])
        if action=='revise':
            owner=self.app.data/'queue-workers'/row['id']
        log_dir = (owner if action=='revise' else job) / 'pipeline-logs'; self.app.ensure_dir(log_dir)
        stdout, stderr = log_dir / (action+'.out'), log_dir / (action+'.err')
        _rotate_log(stdout, keep=3)
        _rotate_log(stderr, keep=3)
        receipt=owner/(f'pipeline-process-{lock_suffix}.json' if lock_suffix else 'pipeline-process.json')
        lock_path=owner/(f'pipeline-{lock_suffix}.lock' if lock_suffix else 'pipeline.lock')
        slot, wait_label = self._slot_for(action)
        from proc_lock import hold_lock
        with self._hold_slot(row, lease, slot, wait_label, phase=PHASE.get(action, 0), abort_event=slot_abort_event):
            with hold_lock(lock_path, nonblocking=True) as acquired:
                if not acquired:
                    raise ValueError('上次本地执行进程尚未确认退出，不能重复启动阶段')
                if action in ('cover', 'cover-generate'):
                    self._ensure_cover_avatar_cached(job)
                use_worker = (
                    entry is not None
                    and cli_tail is not None
                    and os.environ.get('MONTAGE_DISABLE_ENGINE_WORKER') != '1'
                    and action in (WORKER_HEAVY_ACTIONS | WORKER_BROWSER_ACTIONS | WORKER_LIGHT_ACTIONS)
                )
                if use_worker:
                    w_res = self._run_via_resident_worker(row, lease, action, entry, cli_tail, env, stdout, stderr, receipt, job)
                    if w_res is not None:
                        return w_res
                with stdout.open('w') as out, stderr.open('w') as err:
                    process = subprocess.Popen(args, cwd=self.app.project, env=env, stdout=out, stderr=err,start_new_session=sys.platform!='win32')
                    self.write(receipt,{'pid':process.pid,'state':'running','action':action,'leaseHash':hashlib.sha256(lease.encode()).hexdigest(),'started':time.time()})
                    last_report = time.monotonic()
                    step_timeout = STEP_TIMEOUTS.get(action, 600)
                    stall_timeout = STEP_STALL_TIMEOUTS.get(action)
                    deadline = last_report + step_timeout
                    last_progress = last_report
                    last_sig = _activity_signature(job, action, stdout, stderr) if stall_timeout else None
                    while process.poll() is None:
                        self.app.queue.expire_head()
                        current = self.app.queue.item(row['id'])
                        now_mono = time.monotonic()
                        if stall_timeout:
                            sig = _activity_signature(job, action, stdout, stderr)
                            if sig != last_sig:
                                last_sig = sig
                                last_progress = now_mono
                        timed_out = deadline is not None and now_mono >= deadline
                        stalled = bool(stall_timeout and (now_mono - last_progress) >= stall_timeout)
                        exiting = bool(getattr(self.app, 'exiting', False))
                        if current.get('lease') != lease or current['status']!='running' or timed_out or stalled or exiting:
                            stop_process(process)
                            self.write(receipt,{'pid':process.pid,'state':'exited','action':action,'cancelled':True,'timedOut':bool(timed_out or stalled),'stalled':bool(stalled),'ended':time.time()})
                            if (timed_out or stalled) and current['status']=='running':
                                if action == 'inventory':
                                    raise PreparationTimeout('素材准备超时。')
                                if stalled:
                                    raise StepTimeout(f'{action} 阶段连续 {stall_timeout} 秒无新进展，已终止进程（已有分块缓存将自动续传）。')
                                raise StepTimeout(f'{action} 阶段超过 {step_timeout} 秒未返回，已终止进程。')
                            raise ValueError('当前阶段已停止，云端任务 ID 与已有资产保留')
                        if now_mono-last_report >= 60:
                            try:
                                self.app.queue.report(row['id'],lease,PHASE.get(action,0),'running','仍在执行本地步骤：'+action)
                            except ValueError:
                                stop_process(process)
                                self.write(receipt,{'pid':process.pid,'state':'exited','action':action,'cancelled':True,'ended':time.time()})
                                raise
                            last_report=now_mono
                        time.sleep(.5)
                self.write(receipt,{'pid':process.pid,'state':'exited','action':action,'returnCode':process.returncode,'ended':time.time()})
        try: result = json.loads(stdout.read_text())
        except ValueError: result = {'error':self.app.redact(stderr.read_text()[-1500:] or stdout.read_text()[-1500:])}
        return process.returncode, result

    def gate(self, job, step):
        if step == 'content-review':
            review=self.read(job/'content-review.json',{})
            value={'plan':self.read(job/'plan.json'),'inventory':self.read(job/'inventory.json')}
            expected=hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            return review.get('inputFingerprint')==expected
        if step == 'provider-review':
            fallback = self.read(job / 'review-notices.json', {}).get('provider', {}).get('incomplete')
            sources = self.verified_providers(job)
            return (not any(data.get('visualReviewPending', True) for data in sources)
                    or fallback == [data['videoSha256'] for data in sources])
        if step == 'layout-review':
            review=self.read(job/'layout-review.json',{})
            composition = fingerprint(job/'index.html')
            fallback = self.read(job / 'review-notices.json', {}).get('layout', {}).get('incomplete')
            if fallback == composition: return True
            if review.get('composition')!=composition: return False
            return bool(review.get('frames')) and all(Path(f['file']).is_file() and fingerprint(f['file'])==f['sha256'] for f in review['frames'])
        if step == 'final-review':
            verify=self.read(job/'verification.json',{})
            if verify.get('visualReviewPending',True) or not verify.get('fullDecode'): return False
            path=Path(verify.get('video',''))
            return path.is_file() and fingerprint(path)==verify.get('sha256')
        return False

    def prewarm_heavy_worker(self, job=None):
        """Kick off background warmup of heavy resident worker (ONNX + Whisper + overlay daemon)."""
        if self.invoke_override or os.environ.get('MONTAGE_DISABLE_ENGINE_WORKER') == '1' or os.environ.get('MONTAGE_DISABLE_PREWARM') == '1':
            return False
        try:
            entry = self.engine(Path(job)) if job is not None else (self.app.skill / 'scripts/montage.py')
            if not entry.is_file():
                return False
            worker_cmd = self._worker_command(entry)
            if not worker_cmd:
                return False
            env = {
                **os.environ,
                'MONTAGE_PROJECT_ROOT': str(self.app.project),
                'MONTAGE_WORKBENCH_MODE': getattr(self.app, 'deploy_mode', 'local'),
                'UV_CACHE_DIR': str(self.app.data / 'uv-cache'),
            }
            budget_mb = self._workers._memory_budget_mb()
            targets = ('overlay_daemon',) if _is_constrained_memory(budget_mb) else ('onnx', 'whisper', 'overlay_daemon')
            return self._workers.warmup_async(
                Path(entry).parents[1],
                'heavy',
                worker_cmd,
                self.app.project,
                env,
                targets=targets,
            )
        except Exception:
            return False

    def render_input_fingerprint(self, job):
        """Stable fingerprint of all composition inputs to validate speculative renders safely."""
        job = Path(job)
        parts = {}
        for rel in (
            'index.html',
            'shot-list.json',
            'avatars.json',
            'natural-timeline.json',
            'bgm-timeline.json',
            'compositions/orange-ui.html',
            'compositions/orange-captions.html',
            'cover.png',
        ):
            p = job / rel
            if p.is_file():
                parts[rel] = fingerprint(p)
        return hashlib.sha256(json.dumps(parts, sort_keys=True).encode('utf-8')).hexdigest()

    def _speculative_render_valid(self, job):
        job = Path(job)
        spec_path = job / 'speculative-render.json'
        out_mp4 = job / 'renders/final.mp4'
        if not (spec_path.is_file() and out_mp4.is_file() and out_mp4.stat().st_size > 1024):
            return False
        meta = self.read(spec_path, {})
        if not isinstance(meta, dict):
            return False
        return (
            meta.get('inputFingerprint') == self.render_input_fingerprint(job)
            and meta.get('outputSha256') == fingerprint(out_mp4)
        )

    def advance(self, ident, lease, max_seconds=600):
        row=self.row(ident,lease)
        if row['kind']!='video': raise ValueError('策划任务不运行视频流水线')
        job=Path(row['job']);self.app.ensure_dir(job)
        journal_path=job/'pipeline.json';journal=self.read(journal_path,{'steps':[]})
        if not (job/'plan.json').is_file(): raise ValueError('缺少本条批准计划')
        if journal.get('plan') and journal['plan']!=fingerprint(job/'plan.json'):
            raise ValueError('执行期间计划发生变化，请另存重做或先复核受影响资产')
        deadline=time.monotonic()+max_seconds
        task = self.app.task(row['taskId'])
        target = task.get('targetDurationSeconds')
        legacy_minute = not task.get('narrationPolicy')
        for step in STEPS:
            current=self.row(ident,lease)
            if current['status']=='stopping':
                self.app.queue.report(ident,lease,PHASE[step],'running','已到停止检查点')
            if step in journal['steps']: continue
            accepted_outside = bool(self.read(job / 'duration-revision.json', {}).get('acceptedOutsideTarget'))
            if step == 'build' and target is not None and not accepted_outside and (job/'voice.json').is_file():
                duration = measured_duration(job, self.read)
                if not within_target(duration, target, legacy_minute=legacy_minute):
                    return {'state':'revise_duration','duration':duration,'target':target}
            if step in ('final-review', 'package') and target is not None and not accepted_outside:
                rendered = self.read(job/'verification.json', {}).get('duration')
                if rendered is not None and not within_target(rendered, target, legacy_minute=legacy_minute):
                    raise ValueError(f'成片实测 {rendered:.1f} 秒，本条要求 {duration_rule(target)}。')
            if step=='check' and journal.get('reviewedCheck') and (job/'check.json').is_file() and journal['reviewedCheck']==fingerprint(job/'check.json'):
                journal.pop('reviewedCheck')
            elif step.endswith('-review'):
                if not self.gate(job,step):
                    self.write(journal_path,{**journal,'plan':fingerprint(job/'plan.json'),'waiting':step})
                    return {'state':'needs_review','gate':step,'job':str(job),'phase':PHASE[step]}
            elif step == 'avatars' and not self.invoke_override and self._avatars_cached_locally(job):
                avatars_list = self.read(job / 'avatars.json', [])
                note = '已关闭开场数字人，跳过数字人生成' if not avatars_list else '复用预渲染开场数字人，跳过云端生成'
                self.app.queue.report(ident, lease, PHASE[step], 'running', note)
                self.write(job / 'state.json', {**self.read(job / 'state.json', {}), 'phase': 'avatars_ready', 'pending': []})
            elif step == 'cutouts' and not self.invoke_override and self._cutouts_cached_locally(job):
                avatars_list = self.read(job / 'avatars.json', [])
                note = '无数字人图层，跳过抠像处理' if not avatars_list else '复用预渲染开场抠像，跳过本地抠像'
                self.app.queue.report(ident, lease, PHASE[step], 'running', note)
                self.write(job / 'state.json', {**self.read(job / 'state.json', {}), 'phase': 'composed'})
            elif step == 'render' and not self.invoke_override and self._speculative_render_valid(job):
                self.app.queue.report(ident, lease, PHASE[step], 'running', '采纳排版复核期间已完成的投机渲染成品')
                self.write(job / 'state.json', {**self.read(job / 'state.json', {}), 'phase': 'rendered', 'next': 'Verify rendered frames and loudness'})
                (job / 'speculative-render.json').unlink(missing_ok=True)
            else:
                if step == 'setup' and not self.invoke_override:
                    refreshed = self._refresh_pre_setup_runtime(job, journal)
                    if refreshed:
                        self.app.queue.report(
                            ident,
                            lease,
                            PHASE[step],
                            'running',
                            f"检测到工作台已更新至 v{refreshed['toVersion']}，自动刷新引擎后继续执行 setup",
                        )
                elif not self.invoke_override:
                    upgraded = self._upgrade_engine_on_retry(job, current)
                    if upgraded:
                        note = f"检测到工作台已更新（v{upgraded['fromVersion']} → v{upgraded['toVersion']}），重试时已切换至新版引擎继续断点制作"
                        self.app.queue.report(ident, lease, PHASE[step], 'running', note)
                        self.app.event(row['taskId'], note)
                if step == 'voice' and not self.invoke_override:
                    plan_doc = self.read(job / 'plan.json', {})
                    plan_person = str(plan_doc.get('person') or task.get('person') or '').strip()
                    if plan_person and hasattr(self.app, 'voice_training'):
                        if self.app.voice_training.active(plan_person):
                            self.app.queue.report(ident, lease, PHASE[step], 'running', '等待数字人新录音后台复刻完成')
                        settled = self.app.voice_training.wait_until_settled(plan_person, timeout=300)
                        if settled.get('waited') and hasattr(self.app, 'opening_prebake'):
                            pre_cfg = (plan_doc.get('settings') or {}).get('prebaked_opening')
                            if isinstance(pre_cfg, dict) and pre_cfg.get('personId') == plan_person:
                                cfg_now = self.app.pc.load()
                                p_now = cfg_now.get('people', {}).get(plan_person)
                                if p_now:
                                    from person_hooks import inspect_person_opening_state
                                    fresh_oa = inspect_person_opening_state(
                                        cfg_now,
                                        p_now,
                                        montage_dir=self.app.pc.directory().resolve(),
                                        skill_dir=self.app.skill.resolve(),
                                    )
                                    new_fp = fresh_oa.get('fingerprint')
                                    if new_fp and new_fp != pre_cfg.get('fingerprint'):
                                        self.app.opening_prebake.enqueue_if_needed(plan_person)
                                        self.app.queue.report(ident, lease, PHASE[step], 'running', '新音色已就绪，等待开场数字人视频同步更新')
                                        waited_oa = self.app.opening_prebake.wait_until_ready(plan_person, new_fp, timeout=900)
                                        pre_cfg['fingerprint'] = new_fp
                                        if waited_oa and waited_oa.get('dir'):
                                            pre_cfg['assetDir'] = str(Path(waited_oa['dir']).resolve())
                                        elif fresh_oa.get('dir'):
                                            pre_cfg['assetDir'] = str(Path(fresh_oa['dir']).resolve())
                                        if waited_oa and isinstance(waited_oa.get('manifest'), dict):
                                            man = waited_oa['manifest']
                                            if man.get('spokenText'):
                                                pre_cfg['spokenText'] = str(man['spokenText'])
                                            if man.get('subtitleText'):
                                                pre_cfg['subtitleText'] = str(man['subtitleText'])
                                            if man.get('durationSeconds') is not None:
                                                pre_cfg['durationSeconds'] = man['durationSeconds']
                                        self.write(job / 'plan.json', plan_doc)
                                        journal['plan'] = fingerprint(job / 'plan.json')
                                        self.write(journal_path, journal)
                    if hasattr(self.app, 'opening_prebake'):
                        pre_cfg = (self.read(job / 'plan.json', {}).get('settings') or {}).get('prebaked_opening')
                        if isinstance(pre_cfg, dict) and pre_cfg.get('personId') and pre_cfg.get('fingerprint'):
                            self.app.queue.report(ident, lease, PHASE[step], 'running', '检查并等待数字人开场预渲染视频就绪')
                            self.app.opening_prebake.wait_until_ready(str(pre_cfg['personId']), str(pre_cfg['fingerprint']), timeout=900)
                avatar_slot = (
                    None
                    if (step != 'avatars' or self._avatars_cached_locally(job))
                    else (getattr(self.app, 'avatar_pool', None) or getattr(self.app, 'avatar_slot', None))
                )
                pre_threads = []
                pre_done = {}
                pre_abort = threading.Event()
                if step == 'avatars' and not self.invoke_override and os.environ.get('MONTAGE_DISABLE_PARALLEL_PREP') != '1':
                    try:
                        entry_path = self.engine(job)
                    except Exception:
                        entry_path = None
                    if entry_path and self._engine_supports(entry_path, 'cover-generate'):
                        if 'cover' not in journal['steps'] and (job / 'orange-font-match.json').is_file():
                            def _run_cover_prep():
                                try:
                                    c_code, _ = self.invoke(
                                        row, lease, 'cover-generate',
                                        job=job, lock_suffix='cover', slot_abort_event=pre_abort,
                                    )
                                    if c_code == 0:
                                        pre_done['cover'] = True
                                except (_SlotWaitAborted, Exception):
                                    pass
                            t_cov = threading.Thread(target=_run_cover_prep, name=f"prep-cover-{row['id'][:8]}", daemon=True)
                            t_cov.start()
                            pre_threads.append(t_cov)
                        if 'carve' not in journal['steps'] and (job / 'index.html').is_file() and (job / 'bgm-timeline.json').is_file():
                            def _run_carve_prep():
                                try:
                                    k_code, _ = self.invoke(
                                        row, lease, 'carve',
                                        job=job, lock_suffix='carve', slot_abort_event=pre_abort,
                                    )
                                    if k_code == 0:
                                        pre_done['carve'] = True
                                except (_SlotWaitAborted, Exception):
                                    pass
                            t_carve = threading.Thread(target=_run_carve_prep, name=f"prep-carve-{row['id'][:8]}", daemon=True)
                            t_carve.start()
                            pre_threads.append(t_carve)
                try:
                    excluded_accounts = set()
                    max_failovers = (
                        max(1, min(6, len(avatar_slot.snapshot().get('accounts') or [])))
                        if (step == 'avatars' and avatar_slot is not None and hasattr(avatar_slot, 'snapshot'))
                        else 1
                    )
                    failover_attempt = 0
                    while True:
                        failover_attempt += 1
                        preferred_account = self._bound_avatar_account_id(job) if step == 'avatars' else None
                        with self._hold_avatar_lease(
                            row,
                            lease,
                            avatar_slot,
                            '等待数字人并发槽位（另一条视频正在生成）',
                            preferred_account_id=preferred_account,
                            excluded_ids=excluded_accounts,
                            phase=PHASE[step],
                        ) as av_lease:
                            step_env = None
                            if step == 'avatars' and av_lease is not None:
                                step_env = {'MONTAGE_AVATAR_ACCOUNT_ID': av_lease.account_id}
                                if hasattr(avatar_slot, 'has_multiple_accounts') and avatar_slot.has_multiple_accounts():
                                    step_env['MONTAGE_AVATAR_POOL_FAILOVER'] = '1'
                            self.app.queue.report(ident,lease,PHASE[step],'running','正在执行：'+step)
                            try:
                                if step == 'voice' and not self.invoke_override:
                                    entry_path = self.engine(job)
                                    if self._engine_supports(entry_path, 'voice-tts') and self._engine_supports(entry_path, 'voice-align'):
                                        t_code, t_result = self.invoke(row, lease, 'voice-tts')
                                        if t_code:
                                            code, result = t_code, t_result
                                        elif isinstance(t_result, dict) and t_result.get('cached') and isinstance(t_result.get('voice'), dict):
                                            code, result = 0, t_result['voice']
                                        else:
                                            code, result = self.invoke(row, lease, 'voice-align')
                                    else:
                                        code, result = self.invoke(row, lease, step)
                                else:
                                    code,result=self.invoke(row,lease,step, extra_env=step_env)
                            except StepTimeout as exc:
                                return {'state':'failed','step':step,'result':{'error':str(exc),'timeout':True,'recoverable':True},'job':str(job)}
                            if not code and step == 'voice' and target is not None and not accepted_outside and 'durationAdjustmentRequired' in result:
                                return {'state':'revise_duration','duration':result['durationAdjustmentRequired'],'target':target}
                            if not code and step == 'voice':
                                if tempo := result.get('tempoAdjustment'):
                                    self.app.event(row['taskId'], f"配音实测 {tempo['beforeSeconds']:.2f} 秒，"
                                                   f"已按 {tempo['rate']:.3f} 倍微加速至 {tempo['afterSeconds']:.2f} 秒。")
                                voice_warnings = (
                                    result.get('reviewWarnings')
                                    or self.read(job / 'runs/voice/alignment-check.json', {}).get('reviewWarnings')
                                    or []
                                )
                                if isinstance(voice_warnings, list) and voice_warnings:
                                    self.save_notices(job, 'voice', [str(w) for w in voice_warnings if str(w).strip()])
                                    for note in voice_warnings:
                                        if str(note).strip():
                                            self.app.event(row['taskId'], str(note), 'warning')
                                elif 'voice' in self.read(job / 'review-notices.json', {}):
                                    self.save_notices(job, 'voice', [])
                                self.calibrate_person_pace(job)
                            poll_deadline = (
                                time.monotonic() + min(2400.0, max(60.0, float(current.get('deadline', float('inf')) - time.time())))
                                if step == 'avatars'
                                else deadline
                            )
                            is_pending = lambda c, res: bool(isinstance(res, dict) and res.get('pending'))
                            while is_pending(code, result) and time.monotonic()+10<poll_deadline:
                                # Poll the same registered provider task; no model round trip.
                                time.sleep(max(0, min(5, current.get('deadline', float('inf')) - time.time())))
                                current=self.row(ident,lease)
                                if current['status']=='stopping':self.app.queue.report(ident,lease,PHASE[step],'running','已到停止检查点')
                                try:
                                    code,result=self.invoke(row,lease,step, extra_env=step_env)
                                except StepTimeout as exc:
                                    return {'state':'failed','step':step,'result':{'error':str(exc),'timeout':True,'recoverable':True},'job':str(job)}
                            if is_pending(code, result):
                                self.write(journal_path,{**journal,'plan':fingerprint(job/'plan.json'),'waiting':step})
                                return {'state':'pending','step':step,'result':result}
                            if step == 'avatars' and av_lease is not None and hasattr(avatar_slot, 'report_rate_limit'):
                                if code == 0:
                                    avatar_slot.report_success(av_lease.account_id)
                                else:
                                    from avatar_pool import classify_avatar_submit_error
                                    err_text = json.dumps(result, ensure_ascii=False) if isinstance(result, dict) else str(result or '')
                                    err_kind, err_code, err_acct = classify_avatar_submit_error(err_text)
                                    bad_id = err_acct or av_lease.account_id
                                    if err_kind == 'rate_limit':
                                        avatar_slot.report_rate_limit(bad_id, code=int(err_code or 50430))
                                    elif err_kind == 'billing':
                                        avatar_slot.report_billing_error(bad_id, reason=f'账号异常/欠费({err_code})')
                                    if (
                                        err_kind in ('rate_limit', 'billing')
                                        and not self._has_inflight_avatar_task(job)
                                        and avatar_slot.has_multiple_accounts()
                                        and failover_attempt < max_failovers
                                    ):
                                        excluded_accounts.add(bad_id)
                                        self.app.event(
                                            row['taskId'],
                                            f'数字人账号「{av_lease.label}」触发{ "限流" if err_kind == "rate_limit" else "异常" }，自动切换至池内其他健康账号重试。',
                                            'warning',
                                        )
                                        continue
                        break
                finally:
                    pre_abort.set()
                    for t_pre in pre_threads:
                        t_pre.join(timeout=60)
                    for pre_step in ('cover', 'carve'):
                        if pre_done.get(pre_step) and pre_step not in journal['steps']:
                            journal['steps'].append(pre_step)
                            if pre_step == 'cover':
                                self._record_cover_notices(row, job)
                            journal['plan'] = fingerprint(job / 'plan.json')
                            self.write(journal_path, journal)
                if code and step == 'check':
                    if self.fit_overflowing_headers(job):
                        self.app.event(row['taskId'], '片中标题或机构名超出画布，已适配宽度并重新检查。')
                        try:
                            code, result = self.invoke(row,lease,step)
                        except StepTimeout as exc:
                            return {'state':'failed','step':step,'result':{'error':str(exc),'timeout':True,'recoverable':True},'job':str(job)}
                    if code and self.accept_contrast_notice(row, lease, job):
                        code = 0
                if code and step == 'verify' and result.get('error') == 'Audio peak too high':
                    self.app.queue.report(ident, lease, PHASE[step], 'running', '混音峰值超标，正在修正音轨并保留原画面')
                    try:
                        code, result = self.invoke(row, lease, 'repair-audio-peak')
                        if not code:
                            if result.get('changed'):
                                note = f"混音峰值由 {result['beforeDbtp']:.2f} 调整为 {result['afterDbtp']:.2f} dBTP，画面与时间轴保持一致。"
                                self.app.event(row['taskId'], note)
                            code, result = self.invoke(row, lease, step)
                    except StepTimeout as exc:
                        return {'state':'failed','step':step,'result':{'error':str(exc),'timeout':True,'recoverable':True},'job':str(job)}
                if code:
                    return {'state':'failed','step':step,'result':result,'job':str(job)}
                if step == 'build':
                    audit = self.read(job/'shot-audit.json', {})
                    inv_visuals = [x for x in self.read(job/'inventory.json', {}).get('files', [])
                                   if x.get('kind') in ('video', 'image')]
                    if len(inv_visuals) >= 2:
                        shot_notes = []
                        if audit.get('adjacentOverlaps'):
                            shot_notes.append(f"检测到 {len(audit['adjacentOverlaps'])} 处相邻分镜源画面重叠。")
                        if audit.get('shortShots'):
                            shot_notes.append(f"检测到 {len(audit['shortShots'])} 个不足 1 秒的短切镜头。")
                        if shot_notes:
                            self.save_notices(job, 'shots', shot_notes)
                            self.app.event(row['taskId'], ' '.join(shot_notes), 'warning')
                if step == 'cover':
                    self._record_cover_notices(row, job)
                if step == 'package':
                    verified, _ = self.verified_render(job)
                    final = job / 'final.mp4'
                    if not final.is_file() or fingerprint(final) != verified['sha256']:
                        raise ValueError('交付视频与技术核验记录不一致。')
                    self.write(job / 'state.json', {**self.read(job / 'state.json', {}),
                               'phase': 'complete', 'video': str(final), 'sha256': verified['sha256'],
                               'next': 'Deliver the publish-ready files'})
            journal['steps'].append(step);journal['plan']=fingerprint(job/'plan.json');journal.pop('waiting',None)
            self.write(journal_path,journal)
            if time.monotonic()>=deadline: return {'state':'checkpoint','step':step,'job':str(job)}
        self.app.verify_job(job)
        self.app.queue.report(ident,lease,5,'completed','视频已核验完成，成品已自动入库')
        return {'state':'completed','job':str(job)}

    def _record_cover_notices(self, row, job):
        layout = self.read(job/'cover.json', {}).get('layout', {})
        cover_notes = []
        if layout.get('titleAdjustment'):
            cover_notes.append('原封面标题超出两行空间，已自动排入两行：' + layout['title_text'].replace('\n', ' '))
        if layout.get('tagAdjustment'):
            cover_notes.append('原封面标签过长，已自动精简以适配 48px 卡片：' + ' / '.join(layout['label_texts']))
        if cover_notes:
            self.save_notices(job, 'cover', cover_notes)
            for note in cover_notes:
                self.app.event(row['taskId'], note)

    def calibrate_person_pace(self, job):
        """Record measured characters-per-second for people without a matching pace reference."""
        try:
            voice = self.read(job/'voice.json', {})
            runtime = self.read(job/'runtime.json', {})
            plan = self.read(job/'plan.json', {})
            person_id = plan.get('person')
            narration_path = job/'narration.txt'
            if not person_id or not voice or not narration_path.is_file():
                return
            from workflow import spoken_characters
            spoken = len(spoken_characters(narration_path.read_text(encoding='utf-8')))
            settings = runtime.get('settings', {})
            voice_cfg = settings.get('voice', {})
            lead = float(voice_cfg.get('start', 0))
            tempo = voice.get('tempoAdjustment') or {}
            raw_seconds = float(tempo['beforeSeconds']) - lead if tempo.get('beforeSeconds') else float(voice.get('duration', 0))
            if spoken < 60 or raw_seconds < 15:
                return
            cps = round(spoken / raw_seconds, 5)
            if not 1.5 <= cps <= 8.0:
                return
            with self.app.transaction():
                cfg = self.app.pc.load()
                person = cfg.get('people', {}).get(person_id)
                if not person or person.get('speaker') != voice_cfg.get('speaker'):
                    return
                existing = person.get('narration_reference') or {}
                same_voice = (
                    existing.get('speaker') == person.get('speaker')
                    and existing.get('speech_rate') == person.get('speech_rate')
                    and (existing.get('voice_dialect') or '') == (person.get('voice_dialect') or '')
                )
                if same_voice and existing.get('baseline'):
                    return
                prev_cps = existing.get('characters_per_second') if same_voice else None
                prev_samples = int(existing.get('samples') or 1) if (same_voice and isinstance(prev_cps, (int, float))) else 0
                if isinstance(prev_cps, (int, float)) and 1.5 <= prev_cps <= 8.0 and prev_samples > 0:
                    alpha = max(0.3, 1.0 / (prev_samples + 1))
                    smoothed_cps = round(prev_cps * (1.0 - alpha) + cps * alpha, 5)
                    samples = min(prev_samples + 1, 50)
                else:
                    smoothed_cps = cps
                    samples = 1
                lower = max(140, round(58 * smoothed_cps))
                upper = max(lower + 25, round(68 * smoothed_cps))
                person['narration_reference'] = {
                    'purpose': '工作台按实测配音自动校准的写稿容量参考；人物、方言或语速变化后自动更新。',
                    'speaker': person.get('speaker'),
                    'speech_rate': person.get('speech_rate'),
                    'voice_dialect': person.get('voice_dialect') or '',
                    'spoken_characters': spoken,
                    'voice_duration_seconds': round(raw_seconds, 3),
                    'characters_per_second': smoothed_cps,
                    'last_characters_per_second': cps,
                    'samples': samples,
                    'draft_characters': round(62 * smoothed_cps),
                    'draft_character_range': [lower, upper],
                    'target_duration_seconds': [55, 70],
                }
                self.app.pc.write(self.app.pc.directory()/'project.json', cfg)
        except Exception:
            pass

    def fit_overflowing_headers(self, job):
        check = self.read(job/'check.json', {})
        if check.get('browserSkipped') is not False:
            return False
        errors = [item for item in check.get('layout', {}).get('findings', [])
                  if item.get('severity') == 'error']
        institution = self.read(job/'institution.json', {})
        headers = {
            institution.get('headline'): 'TitleFace',
            re.sub(r'\s*·\s*', ' · ', institution.get('displayName', '')).strip(): 'BrandFace',
        }
        if not errors or any(item.get('code') != 'text_box_overflow'
                or item.get('sourceFile') != 'compositions/orange-ui.html'
                or not item.get('text') or item['text'] not in headers for item in errors):
            return False
        scales = {}
        for item in errors:
            rect = item.get('rect', {})
            container = item.get('containerRect', {})
            if any(not isinstance(bounds.get(k), (int,float)) for bounds in (rect,container) for k in ('left','right')):
                return False
            width = rect['right']-rect['left']
            center = (rect['right']+rect['left'])/2
            room = min(center-container['left'],container['right']-center)
            if width <= 0 or room <= 24:
                return False
            text = item['text']
            scales[text] = min(scales.get(text,0.98), 2*(room-24)/width)
        path = job/'compositions/orange-ui.html'
        markup = path.read_text(encoding='utf-8')
        for text, scale in scales.items():
            if scale < 0.72:
                return False
            font = headers[text]
            title = re.search(rf'(<text\b[^>]*font-family="{font}"[^>]*>)([^<]+)</text>',markup)
            if not title or html.unescape(title[2]) != text:
                return False
            tag, count = re.subn(r'(font-size|textLength)="([0-9.]+)"',
                        lambda match: f'{match[1]}="{float(match[2])*scale:.3f}"', title[1])
            if count != 2:
                return False
            markup = markup[:title.start(1)] + tag + markup[title.end(1):]
        temporary = path.with_suffix('.html.tmp')
        temporary.write_text(markup, encoding='utf-8')
        temporary.replace(path)
        self.write(job/'header-fit.json', {'scales':scales, 'source':'browser-layout-check'})
        return True

    def prune_checks(self, job):
        notices = self.read(job / 'review-notices.json', {})
        receipt = job / 'qc-retention.json'
        if receipt.is_file():
            return
        kept = {}
        remove = []
        for folder, kind in (('qc-layout','layout'), ('qc-final','final')):
            frames = sorted([*(job/folder).glob('frame-*.jpg'), *(job/folder).glob('frame-*.png')])
            required = {f for f in frames[:2]}
            timed = [(frame, float(match[1])) for frame in frames
                     if (match := re.search(r'-(?:at-)?(\d+(?:\.\d+)?)s\.(?:png|jpg)$',frame.name))]
            for note in notices.get(kind, {}).get('findings', []):
                indices = {int(number) for number in re.findall(r'(?<![A-Za-z0-9])F(\d{1,3})',note)}
                for start, end in re.findall(r'F(\d{1,3})\s*[-–—～至]\s*F(\d{1,3})',note):
                    indices.update(range(int(start),min(len(frames),int(end))+1))
                required.update(frames[index-1] for index in indices if 1 <= index <= len(frames))
                times = [float(n) for n in re.findall(r'(?<![\d:])(\d+(?:\.\d+)?)\s*(?:秒|s\b)',note)]
                times.extend(int(m)*60+float(s) for m,s in re.findall(r'(?<!\d)(\d+):(\d+(?:\.\d+)?)',note))
                for moment in times:
                    if timed:
                        required.add(min(timed,key=lambda item:abs(item[1]-moment))[0])
                if not indices and not times:
                    # No exact location was reported. Keep representative frames.
                    required.update(frames[::max(1, len(frames)//5)])
            kept[folder] = [p.name for p in sorted(required)]
            remove.extend(p for p in frames if p not in required)
        for frame in remove:
            frame.unlink(missing_ok=True)
        self.write(receipt, {'retained': kept, 'removedCount':len(remove),
                              'contrastEvidence':str(job/'qc-layout/contrast-evidence')})

    def save_notices(self, job, kind, findings, *, incomplete=None):
        if not isinstance(findings, list) or any(not isinstance(text, str) for text in findings):
            raise ValueError('画面提醒须为文字数组。')
        path = job / 'review-notices.json'
        records = self.read(path, {})
        records[kind] = {'findings': list(dict.fromkeys(self.app.redact(text).strip()[:900]
                                                       for text in findings if text.strip()))[:80]}
        if incomplete is not None:
            records[kind]['incomplete'] = incomplete
        self.write(path, records)

    def verified_render(self, job):
        report = self.read(job / 'verification.json', {})
        video = Path(report.get('video', '')).resolve()
        if (report.get('fullDecode') is not True or not video.is_relative_to(job.resolve())
                or not video.is_file() or fingerprint(video) != report.get('sha256')):
            raise ValueError('实际成片未通过完整性核验。')
        return report, video

    def verified_providers(self, job):
        sources = []
        for avatar in self.read(job / 'avatars.json', []):
            data = self.read(job / 'assets' / ('avatar-' + avatar['id']) / 'generation-source.json', {})
            video = Path(data.get('video', ''))
            if not video.is_file() or fingerprint(video) != data.get('videoSha256'):
                raise ValueError('数字人原片未通过完整性校验。')
            sources.append(data)
        return sources

    def finalize_without_full_visual_review(self, job, findings, unavailable):
        report, video = self.verified_render(job)
        final = job / 'final.mp4'
        if final.is_symlink() or (final.exists() and fingerprint(final) != report['sha256']):
            raise ValueError('已有交付视频与技术核验记录不一致。')
        if not final.exists():
            temporary = job / '.final.mp4.tmp'
            temporary.unlink(missing_ok=True)
            try:
                try: os.link(video, temporary)
                except OSError: shutil.copy2(video, temporary)
                temporary.replace(final)
            finally:
                temporary.unlink(missing_ok=True)
        self.save_notices(job, 'final', findings + ([f'成片画面复核经重试仍不可用，已兜底产出成片，建议人工抽查确认。{unavailable}'] if unavailable else []))
        self.write(job / 'verification.json', {**report, 'visualReviewPending': False,
                   'visualReview': {
                       'status': 'unavailable_fallback',
                       'needsManualCheck': True,
                       'unavailableReason': str(unavailable or '')[:400],
                       'videoSha256': report['sha256'],
                   }})

    def visual_advice(self, ident, lease, kind, findings, *, unavailable):
        row = self.row(ident, lease)
        job = Path(row['job'])
        if kind == 'final':
            self.finalize_without_full_visual_review(job, findings, unavailable)
            return
        if kind == 'provider':
            binding = [data['videoSha256'] for data in self.verified_providers(job)]
        elif kind == 'layout':
            binding = fingerprint(job / 'index.html')
        else:
            raise ValueError('未知画面复核阶段。')
        self.save_notices(job, kind, findings + [f'画面复核未完整结束。{unavailable}'], incomplete=binding)

    def accept_contrast_notice(self, row, lease, job):
        check = self.read(job / 'check.json', {})
        if check.get('browserSkipped') is not False or any(
                value.get('errorCount') for name, value in check.items()
                if name not in ('contrast', 'visualContrastReview') and isinstance(value, dict)):
            return False
        errors = [f for f in check.get('contrast', {}).get('findings', []) if f.get('severity') == 'error']
        if not errors or any(f.get('code') != 'contrast_aa_failure' or not isinstance(f.get('time'), (int, float))
                             for f in errors):
            return False
        times = sorted({round(f['time'], 3) for f in errors})
        code, _ = self.invoke(row, lease, 'snapshot', extra=['--at', ','.join(map(str, times))])
        if code: return False
        frames = []
        for path in sorted([*(job / 'qc-layout').glob('frame-*.jpg'), *(job / 'qc-layout').glob('frame-*.png')]):
            sample = re.search(r'-at-([0-9.]+)s', path.name)
            if sample and any(abs(float(sample[1])-t)<.004 for t in times):
                frames.append(path)
        if not frames: return False
        evidence = job / 'qc-layout' / 'contrast-evidence'
        evidence.mkdir(exist_ok=True)
        kept = [str(shutil.copy2(path, evidence / path.name)) for path in frames]
        note = '浏览器仅报告对比度提示，测量和对应画面已保留，随成片预览展示。'
        code, result = self.invoke(row, lease, 'review-contrast', extra=['--note',note,'--frames',*kept])
        if code or result.get('renderAcceptedWithVisualContrastReview') is not True: return False
        self.save_notices(job, 'contrast', [f'{f["time"]:.3f} 秒 · {f.get("text") or "画面文字"}：'
                           f'浏览器测得的对比度低于阈值{("（" + str(f["ratio"]) + ":1）") if f.get("ratio") else ""}。'
                           for f in errors])
        return True

    def review(self, ident, lease, kind, note, frames=None, *, findings=None, blocking=None, repair_attempted=False):
        row=self.row(ident,lease);job=Path(row['job'])
        if not isinstance(note,str) or not note.strip(): raise ValueError('请记录实际查看后的具体观察')
        if not isinstance(frames or [],list): raise ValueError('检查帧格式错误')
        if kind in ('provider','layout','final') and not frames and findings is not None:
            self.visual_advice(ident, lease, kind, findings, unavailable=note)
            return {'recorded': True, 'visualReviewIncomplete': True}
        for path in frames or []:
            if not Path(path).resolve().is_relative_to(job.resolve()) or not Path(path).is_file():
                raise ValueError('仅接受当前工程的实际检查帧')
        if kind=='layout':
            if not frames or any(not Path(p).resolve().is_relative_to((job/'qc-layout').resolve()) for p in frames):
                raise ValueError('请提供当前工程 qc-layout 的实际排版检查帧')
            self.write(job/'layout-review.json',{'composition':fingerprint(job/'index.html'),
                       'frames':[{'file':str(Path(p).resolve()),'sha256':fingerprint(p)} for p in frames],
                       'note':note, 'blockingIssues': list(blocking or []), 'repairAttempted': bool(repair_attempted)})
            if findings is not None: self.save_notices(job, kind, findings)
            return {'recorded':True}
        if kind not in REVIEW_ACTIONS: raise ValueError('未知审核类型')
        if kind == 'final':
            self.verified_render(job)
        if kind in ('provider','final') and findings is not None:
            self.save_notices(job, kind, findings)
        extra=['--note',note]
        if kind!='content':extra+=['--frames',*(frames or [])]
        code,result=self.invoke(row,lease,REVIEW_ACTIONS[kind],extra)
        if code: raise ValueError(str(result))
        if kind == 'final':
            vdoc = self.read(job / 'verification.json', {})
            vr = dict(vdoc.get('visualReview') or {})
            if blocking:
                vr.update({
                    'status': 'flagged',
                    'needsManualCheck': True,
                    'blockingIssues': list(blocking),
                    'repairAttempted': bool(repair_attempted),
                })
            else:
                vr.update({
                    'status': 'passed',
                    'needsManualCheck': False,
                    'blockingIssues': [],
                    'repairAttempted': bool(repair_attempted),
                })
            vdoc['visualReview'] = vr
            self.write(job / 'verification.json', vdoc)
        if kind=='contrast' and result.get('renderAcceptedWithVisualContrastReview'):
            journal_path=job/'pipeline.json'
            journal=self.read(journal_path,{})
            if journal.get('plan')==fingerprint(job/'plan.json') and 'carve' in journal.get('steps',[]) and 'check' not in journal['steps']:
                self.write(journal_path,{**journal,'reviewedCheck':fingerprint(job/'check.json')})
        return result
