"""Native FFmpeg + warm-Chromium-overlay compositor and fast snapshot/check engine.

Replaces per-frame Chromium captureScreenshot with:
  1. Single-page warm Chromium rasterization of static header, chapters & captions (0 video elements);
  2. Pure-Node @hyperframes/core audio DSP mixing (bit-exact carve EQ, ducking & true-peak guard);
  3. Single FFmpeg filter_complex with concat-demuxer single chapter/caption streams and exact sRGB->BT.709 output;
  4. Fast shot Mezzanine caching and Pillow/FFmpeg qc-layout snapshot generation.
"""
from __future__ import annotations

import atexit
import json
import math
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from workflow import SKILL, digest, probe, project_root, read, run, settings, sha, write

VIDEO_EXTS = frozenset({'.mp4', '.mov', '.m4v', '.mkv', '.avi', '.webm'})
_PROBE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_DAEMON_LOCK = threading.Lock()
_DAEMON_CLIENT: "OverlayDaemonClient | None" = None


def _overlay_start_timeout() -> float:
    try:
        return max(5.0, float(os.environ.get('MONTAGE_OVERLAY_START_TIMEOUT', '30')))
    except (TypeError, ValueError):
        return 30.0


def _overlay_rpc_timeout() -> float:
    try:
        return max(5.0, float(os.environ.get('MONTAGE_OVERLAY_RPC_TIMEOUT', '60')))
    except (TypeError, ValueError):
        return 60.0


def _kill_proc_group(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    try:
        if os.name != 'nt':
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=3)
    except Exception:
        pass


def _readline_with_timeout(stream, timeout: float) -> tuple[str | None, bool]:
    """Read one line from a pipe with hard timeout (POSIX + Windows safe)."""
    box: queue.Queue[tuple[str | None, BaseException | None]] = queue.Queue(maxsize=1)

    def _reader() -> None:
        try:
            box.put((stream.readline(), None))
        except BaseException as exc:
            box.put((None, exc))

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        line, err = box.get(timeout=timeout)
    except queue.Empty:
        return None, True
    if err is not None:
        raise err
    return line, False


class OverlayDaemonClient:
    """Persistent stdin/stdout JSON-RPC client for scripts/overlay_daemon.mjs."""

    def __init__(self, pkg_path: Path, env: dict[str, str] | None = None):
        self.pkg_path = Path(pkg_path).resolve()
        self.env = dict(env or os.environ)
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()

    def _start(self) -> None:
        self.close()
        script = SKILL / 'scripts' / 'overlay_daemon.mjs'
        popen_kw: dict[str, Any] = {
            'stdin': subprocess.PIPE,
            'stdout': subprocess.PIPE,
            'stderr': subprocess.PIPE,
            'text': True,
            'encoding': 'utf-8',
            'env': self.env,
            'bufsize': 1,
        }
        if os.name != 'nt':
            popen_kw['start_new_session'] = True
        proc = subprocess.Popen(
            ['node', str(script), '--daemon', '--pkg', str(self.pkg_path)],
            **popen_kw,
        )
        assert proc.stdout is not None
        start_timeout = _overlay_start_timeout()
        ready_line, timed_out = _readline_with_timeout(proc.stdout, start_timeout)
        if timed_out:
            _kill_proc_group(proc)
            raise TimeoutError(f'overlay_daemon 启动握手超过 {int(start_timeout)} 秒未响应，已终止挂起进程')
        if not ready_line:
            err = proc.stderr.read() if proc.stderr else ''
            proc.wait()
            raise RuntimeError(f'overlay_daemon failed to start: {err[-800:]}')
        ready = json.loads(ready_line)
        if not ready.get('ready'):
            _kill_proc_group(proc)
            raise RuntimeError(f'overlay_daemon unexpected handshake: {ready_line[:200]}')
        self._proc = proc

    def request(self, payload: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        rpc_timeout = _overlay_rpc_timeout() if timeout is None else max(1.0, float(timeout))
        with self._lock:
            for attempt in range(2):
                if self._proc is None or self._proc.poll() is not None:
                    self._start()
                assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                try:
                    self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + '\n')
                    self._proc.stdin.flush()
                    line, timed_out = _readline_with_timeout(self._proc.stdout, rpc_timeout)
                    if timed_out:
                        _kill_proc_group(self._proc)
                        self.close()
                        raise TimeoutError(
                            f'overlay_daemon 执行 {payload.get("cmd", "request")} 超过 {int(rpc_timeout)} 秒未响应，已强制终止挂起浏览器进程'
                        )
                    if not line:
                        raise BrokenPipeError('overlay_daemon closed stdout')
                    data = json.loads(line)
                    if not data.get('ok'):
                        raise RuntimeError(data.get('error') or 'overlay_daemon request failed')
                    return data
                except (BrokenPipeError, OSError, json.JSONDecodeError):
                    self.close()
                    if attempt == 1:
                        raise
            raise RuntimeError('overlay_daemon request exhausted retries')

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write('{"cmd":"quit"}\n')
                proc.stdin.flush()
                proc.wait(timeout=3)
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                _kill_proc_group(proc)
        if proc.poll() is None:
            _kill_proc_group(proc)
        for fh in (proc.stdin, proc.stdout, proc.stderr):
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass


def shutdown_overlay_daemon() -> None:
    global _DAEMON_CLIENT
    with _DAEMON_LOCK:
        if _DAEMON_CLIENT is not None:
            _DAEMON_CLIENT.close()
            _DAEMON_CLIENT = None


atexit.register(shutdown_overlay_daemon)


def _get_daemon(pkg_path: Path, env: dict[str, str]) -> OverlayDaemonClient | None:
    global _DAEMON_CLIENT
    if os.environ.get('MONTAGE_DISABLE_OVERLAY_DAEMON') == '1':
        return None
    with _DAEMON_LOCK:
        if _DAEMON_CLIENT is not None and _DAEMON_CLIENT.pkg_path == Path(pkg_path).resolve():
            return _DAEMON_CLIENT
        if _DAEMON_CLIENT is not None:
            _DAEMON_CLIENT.close()
            _DAEMON_CLIENT = None
        try:
            _DAEMON_CLIENT = OverlayDaemonClient(pkg_path, env)
            return _DAEMON_CLIENT
        except Exception:
            _DAEMON_CLIENT = None
            return None


def daemon_render_cover(job: Path, cfg: dict[str, Any], html_path: Path, png_path: Path, report_path: Path) -> bool:
    """Render cover.png via the warm overlay browser daemon if enabled; returns False to fall back."""
    if os.environ.get('MONTAGE_DISABLE_OVERLAY_DAEMON') == '1':
        return False
    from cover import browser_package
    import project_config as pc
    pkg = browser_package(cfg, job)
    client = _get_daemon(pkg, pc.render_env(job))
    if client is None:
        return False
    try:
        client.request({
            'cmd': 'cover',
            'htmlPath': str(Path(html_path).resolve()),
            'pngPath': str(Path(png_path).resolve()),
            'reportPath': str(Path(report_path).resolve()),
        })
        return Path(png_path).is_file() and Path(report_path).is_file()
    except Exception:
        shutdown_overlay_daemon()
        return False


def should_use_native_render(job: Path, cfg: dict[str, Any] | None = None) -> bool:
    """Determine if this job is eligible for the native FFmpeg + warm overlay engine."""
    mode = str(os.environ.get('MONTAGE_RENDER_ENGINE') or '').strip().lower()
    if mode == 'hyperframes':
        return False
    if mode == 'native':
        return True
    cfg = cfg or settings(job)
    render_cfg = cfg.get('render') or {}
    if str(render_cfg.get('engine') or '').strip().lower() == 'hyperframes':
        return False
    # Check style catalog / frozen entry for any animated/non-native flag.
    tmpl_cfg = cfg.get('template') or {}
    tmpl_id = tmpl_cfg.get('id')
    if tmpl_id:
        try:
            import style_registry as sr
            entry = sr.get_video(tmpl_id) if sr.video_exists(tmpl_id) else tmpl_cfg.get('_frozenEntry')
            if isinstance(entry, dict):
                vspec = entry.get('videoSpec') or {}
                if entry.get('animated') or vspec.get('animated') or entry.get('renderEngine') == 'hyperframes':
                    return False
        except Exception:
            pass
    # Verify index.html has no custom GSAP animations outside presenter-*-wrap fadeIn/fadeOut.
    index_path = job / 'index.html'
    if not index_path.is_file():
        return False
    index_text = index_path.read_text(encoding='utf-8')
    script_m = re.search(r'<script>const tl=gsap\.timeline\(\{paused:true\}\);([\s\S]*?)window\.__timelines\["main"\]=tl;</script>', index_text)
    if script_m:
        body = script_m.group(1).strip()
        if body:
            # Allow only presenter fadeIn/fadeOut calls generated by composition.py.
            cleaned = re.sub(r'tl\.(?:fromTo|to)\("#presenter-[^"]+-wrap",[^;]+;\s*', '', body)
            if cleaned.strip():
                return False
    return True


def _extract_index_font_styles(index_path: Path) -> str:
    """Extract only inline <style> blocks from index.html so shot-only changes do not invalidate overlays."""
    if not index_path.is_file():
        return ''
    raw = index_path.read_text(encoding='utf-8', errors='ignore')
    return '\n'.join(re.findall(r'<style[^>]*>[\s\S]*?</style>', raw, flags=re.I))


def _overlay_fingerprint(job: Path) -> str:
    parts = {}
    idx = job / 'index.html'
    if idx.is_file():
        parts['fontStyles'] = digest(_extract_index_font_styles(idx))
    for rel in ('compositions/orange-ui.html', 'compositions/orange-captions.html'):
        p = job / rel
        if p.is_file():
            parts[rel] = sha(p)
    parts['script'] = sha(SKILL / 'scripts' / 'overlay_daemon.mjs')
    return digest(parts)


def warmup_overlay_daemon(cfg: dict[str, Any] | None = None, job: Path | None = None) -> dict[str, Any]:
    """Pre-launch the persistent Chromium overlay daemon so first rasterize/cover has zero cold start."""
    try:
        from cover import browser_package
        import project_config as pc
        eff_cfg = cfg or pc.merge(read(SKILL / 'preset.json'), pc.load().get('settings', {}))
        pkg = browser_package(eff_cfg, job)
        env = pc.render_env(job) if job is not None else os.environ.copy()
        client = _get_daemon(pkg, env)
        return {'warmed': client is not None}
    except Exception as exc:
        return {'warmed': False, 'error': str(exc)[:180]}


def ensure_overlays(job: Path, cfg: dict[str, Any] | None = None) -> tuple[Path, dict[str, Any]]:
    """Rasterize static header, chapters & captions once per composition fingerprint."""
    cfg = cfg or settings(job)
    fp = _overlay_fingerprint(job)
    cache_dir = job / '.native-cache' / fp[:20]
    manifest_path = cache_dir / 'manifest.json'
    if manifest_path.is_file():
        manifest = read(manifest_path)
        if manifest.get('fingerprint') == fp:
            ok = True
            if manifest.get('header') and not (cache_dir / manifest['header']['file']).is_file():
                ok = False
            if ok and any(not (cache_dir / c['file']).is_file() for c in manifest.get('chapters', [])):
                ok = False
            if ok and any(not (cache_dir / c['file']).is_file() for c in manifest.get('captions', [])):
                ok = False
            if ok:
                return cache_dir, manifest

    from cover import browser_package
    import project_config as pc
    pkg = browser_package(cfg, job)
    env = pc.render_env(job)
    cache_dir.mkdir(parents=True, exist_ok=True)

    client = _get_daemon(pkg, env)
    used_daemon = False
    if client is not None:
        try:
            client.request({'cmd': 'rasterize', 'job': str(job.resolve()), 'outDir': str(cache_dir.resolve())})
            used_daemon = True
        except Exception:
            shutdown_overlay_daemon()
    if not used_daemon:
        oneshot_timeout = max(30.0, _overlay_rpc_timeout())
        popen_kw: dict[str, Any] = {
            'env': env,
            'stdin': subprocess.DEVNULL,
            'stdout': subprocess.PIPE,
            'stderr': subprocess.PIPE,
            'text': True,
            'encoding': 'utf-8',
        }
        if os.name != 'nt':
            popen_kw['start_new_session'] = True
        proc = subprocess.Popen(
            ['node', str(SKILL / 'scripts' / 'overlay_daemon.mjs'), '--mode', 'rasterize',
             '--job', str(job), '--out', str(cache_dir), '--pkg', str(pkg)],
            **popen_kw,
        )
        try:
            out_s, err_s = proc.communicate(timeout=oneshot_timeout)
        except subprocess.TimeoutExpired:
            _kill_proc_group(proc)
            raise TimeoutError(f'overlay_daemon 一次性光栅化超过 {int(oneshot_timeout)} 秒未响应，已强制终止挂起进程')
        if proc.returncode:
            raise RuntimeError(str(err_s)[-3500:] + '\n' + str(out_s)[-1500:])

    manifest = read(manifest_path)
    manifest['fingerprint'] = fp
    write(manifest_path, manifest)
    return cache_dir, manifest


def _probe_media_cached(path: Path) -> dict[str, Any]:
    path = Path(path).resolve()
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    cached = _PROBE_CACHE.get(key)
    if cached is not None:
        return cached
    meta = probe(path)
    v = next((s for s in meta.get('streams', []) if s.get('codec_type') == 'video'), None)
    if v is None:
        raise RuntimeError(f'Missing video/image stream: {path}')
    iw, ih = int(v['width']), int(v['height'])
    rot = 0
    for sd in v.get('side_data_list') or []:
        if 'rotation' in sd:
            try:
                rot = abs(int(round(float(sd['rotation'])))) % 360
            except (TypeError, ValueError):
                pass
    if rot == 0 and isinstance(v.get('tags'), dict) and v['tags'].get('rotate'):
        try:
            rot = abs(int(round(float(v['tags']['rotate'])))) % 360
        except (TypeError, ValueError):
            pass
    dw, dh = (ih, iw) if rot in (90, 270) else (iw, ih)
    rfr = str(v.get('r_frame_rate') or '30/1')
    try:
        num, den = rfr.split('/')
        fps_val = float(num) / max(1.0, float(den))
    except Exception:
        fps_val = 30.0
    info = {
        'width': dw,
        'height': dh,
        'codec': str(v.get('codec_name') or ''),
        'fps': fps_val,
        'rotation': rot,
        'duration': float(v.get('duration') or meta.get('format', {}).get('duration') or 0.0),
    }
    _PROBE_CACHE[key] = info
    return info


def _cover_crop_params(dw: int, dh: int, position_y: float = 50.0, target_w: int = 1080, target_h: int = 1920) -> tuple[int, int, int, int]:
    """Compute exact CSS object-fit:cover + object-position:50% {position_y}% scale & crop."""
    scale = max(target_w / float(dw), target_h / float(dh))
    sw = max(target_w, int(round(dw * scale)))
    sh = max(target_h, int(round(dh * scale)))
    cx = max(0, min(sw - target_w, int(round((sw - target_w) * 0.5))))
    cy = max(0, min(sh - target_h, int(round((sh - target_h) * (float(position_y) / 100.0)))))
    return sw, sh, cx, cy


def ensure_mezzanine(
    asset_path: Path,
    *,
    project_dir: Path | None = None,
    asset_sha: str | None = None,
    background: bool = False,
    threads: int | None = None,
) -> Path | None:
    """Build or reuse a fast-decode 1080x1920@30fps H.264 Mezzanine master for heavy/non-standard videos.

    Only applies when source aspect ratio is not ultra-tall (dh/dw <= 1920/1080 + 0.02),
    so vertical object-position (positionY) has zero crop difference across shots.
    """
    if os.environ.get('MONTAGE_DISABLE_MEZZANINE') == '1':
        return None
    if background and os.environ.get('MONTAGE_PREP_PREBUILD_MEZZANINE') == '0':
        return None
    asset_path = Path(asset_path).resolve()
    if asset_path.suffix.lower() not in VIDEO_EXTS or not asset_path.is_file():
        return None
    try:
        info = _probe_media_cached(asset_path)
    except Exception:
        return None
    dw, dh = info['width'], info['height']
    if dw <= 0 or dh <= 0:
        return None
    # Ultra-tall clips depend on per-shot positionY; skip shared mezzanine.
    if (dh / float(dw)) > (1920.0 / 1080.0 + 0.02):
        return None
    # Background prep only pre-transcodes heavy assets (HEVC/rotated/>1080p/non-30fps) by default
    # so importing/organizing standard 720p H.264 libraries does not spike CPU.
    heavy_env = os.environ.get('MONTAGE_MEZZANINE_HEAVY_ONLY')
    heavy_only = (heavy_env != '0') if background else (heavy_env == '1')
    needs_mezz = (
        info['codec'] not in ('h264',)
        or info['rotation'] != 0
        or dw > 1920
        or dh > 1920
        or abs(info['fps'] - 30.0) > 0.5
        or (not heavy_only and (dw != 1080 or dh != 1920))
        or os.environ.get('MONTAGE_MEZZANINE_ALL') == '1'
    )
    if not needs_mezz:
        return None

    root = Path(project_dir).resolve() if project_dir else project_root()
    src_sha = asset_sha or sha(asset_path)
    key = digest({'sha256': src_sha, 'w': 1080, 'h': 1920, 'fps': 30, 'v': 1})
    mezz_dir = root / '.montage' / 'workbench' / 'mezzanine'
    mezz_path = mezz_dir / f'{key[:24]}.mp4'
    if mezz_path.is_file() and mezz_path.stat().st_size > 1024:
        return mezz_path

    from transcode_guard import (
        background_ffmpeg_threads,
        background_transcode_slot,
        low_priority_preexec,
    )

    mezz_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = mezz_dir / f'.{key[:24]}.{os.getpid()}.{threading.get_ident()}.tmp.mp4'
    sw, sh, cx, cy = _cover_crop_params(dw, dh, 50.0)
    vf = f'fps=30,scale={sw}:{sh}:flags=lanczos,crop=1080:1920:{cx}:{cy},setsar=1,format=yuv420p'
    ffmpeg_threads = int(threads) if (threads is not None and threads > 0) else background_ffmpeg_threads()
    cmd = [
        'ffmpeg', '-nostdin', '-y', '-v', 'error', '-i', str(asset_path),
        '-an', '-vf', vf,
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '16',
        '-g', '30', '-keyint_min', '30',
        '-threads', str(max(1, ffmpeg_threads)),
        '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709', '-color_range', 'tv',
        '-movflags', '+faststart',
        str(tmp_path),
    ]
    if background:
        with background_transcode_slot(project_dir=root):
            r = run(cmd, check=False, preexec_fn=low_priority_preexec())
    else:
        r = run(cmd, check=False)
    if r.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 1024:
        try:
            tmp_path.replace(mezz_path)
            return mezz_path
        except OSError:
            tmp_path.unlink(missing_ok=True)
            if mezz_path.is_file():
                return mezz_path
    else:
        tmp_path.unlink(missing_ok=True)
    return None


def _shot_source_sha_map(job: Path, shots: list[dict[str, Any]]) -> dict[str, str]:
    """Map resolved footage path -> original source SHA-256 (avoids rotated -norm.mp4 mezzanine miss)."""
    mapping: dict[str, str] = {}
    for sh in shots:
        rel = sh.get('asset')
        s_sha = str(sh.get('sourceSha256') or '').strip()
        if rel and s_sha:
            mapping[str((job / rel).resolve())] = s_sha
    sources_path = job / 'asset-sources.json'
    if sources_path.is_file():
        try:
            for item in read(sources_path):
                rel = item.get('file')
                s_sha = str(item.get('sha256') or '').strip()
                if rel and s_sha:
                    mapping.setdefault(str((job / rel).resolve()), s_sha)
        except Exception:
            pass
    return mapping


def _build_mezzanine_map(job: Path, shots: list[dict[str, Any]], *, proj_root: Path | None = None) -> dict[str, Path | None]:
    root = proj_root or project_root()
    sha_map = _shot_source_sha_map(job, shots)
    unique_vids = sorted({
        str((job / sh['asset']).resolve())
        for sh in shots
        if (job / sh['asset']).suffix.lower() in VIDEO_EXTS
    })
    if not unique_vids:
        return {}
    cpus = max(1, os.cpu_count() or 2)
    workers = min(max(1, min(4, cpus // 2 or 1)), len(unique_vids))
    per_worker_threads = max(1, min(4, cpus // workers))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        res_list = list(pool.map(
            lambda p: ensure_mezzanine(
                Path(p),
                project_dir=root,
                asset_sha=sha_map.get(p),
                threads=per_worker_threads,
            ),
            unique_vids,
        ))
    return dict(zip(unique_vids, res_list))


def _write_transparent_png(path: Path, width: int, height: int) -> None:
    if path.is_file():
        return
    from PIL import Image
    Image.new('RGBA', (int(width), int(height)), (0, 0, 0, 0)).save(path, format='PNG', compress_level=1)


def _build_overlay_ffconcat(
    items: list[dict[str, Any]],
    total_frames: int,
    fps: int,
    cache_dir: Path,
    blank_name: str,
    out_path: Path,
) -> Path:
    """Build frame-exact FFmpeg concat demuxer script for non-overlapping overlay clips."""
    frame_files: list[str] = []
    # Pre-convert clip windows for fast O(N) scan.
    windows = [
        (float(it['start']), float(it['start']) + float(it['duration']), str(it['file']))
        for it in items
        if float(it.get('duration') or 0) > 0
    ]
    for n in range(total_frames):
        t = n / float(fps)
        chosen = blank_name
        for st, ed, fname in windows:
            if st - 1e-6 <= t < ed - 1e-6:
                chosen = fname
                break
        frame_files.append(chosen)

    # Run-length compress into ffconcat entries.
    runs: list[tuple[str, int]] = []
    for fname in frame_files:
        if runs and runs[-1][0] == fname:
            runs[-1] = (fname, runs[-1][1] + 1)
        else:
            runs.append((fname, 1))

    lines = ['ffconcat version 1.0']
    for fname, count in runs:
        full = str((cache_dir / fname).resolve()).replace("'", "'\\''")
        lines.append(f"file '{full}'")
        lines.append(f'duration {count / float(fps):.10f}')
    if runs:
        last_full = str((cache_dir / runs[-1][0]).resolve()).replace("'", "'\\''")
        lines.append(f"file '{last_full}'")
    out_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return out_path


def native_check(job: Path) -> dict[str, Any]:
    """Fast browser-verified layout check compatible with check.json and fit_overflowing_headers."""
    from cover import require_current
    from production import input_fingerprint, require_cutouts

    require_current(job)
    require_cutouts(job)
    cfg = settings(job)

    t0 = time.monotonic()
    _, manifest = ensure_overlays(job, cfg)
    overflows = list(manifest.get('overflowFindings') or [])

    # Verify required media assets exist cleanly.
    runtime_errors = []
    for shot in read(job / 'shot-list.json'):
        if not (job / shot['asset']).is_file():
            runtime_errors.append({'severity': 'error', 'code': 'missing_asset', 'message': f"Missing shot asset: {shot['asset']}"})
    timeline = read(job / 'natural-timeline.json')
    if not (job / timeline['audio']).is_file():
        runtime_errors.append({'severity': 'error', 'code': 'missing_audio', 'message': f"Missing narration audio: {timeline['audio']}"})
    bgm = read(job / 'bgm-timeline.json') if (job / 'bgm-timeline.json').is_file() else {}
    if bgm.get('enabled') and not (job / bgm['audio']).is_file():
        runtime_errors.append({'severity': 'error', 'code': 'missing_audio', 'message': f"Missing BGM audio: {bgm['audio']}"})

    ok = not runtime_errors and not overflows
    report = {
        'ok': ok,
        'engine': 'native-ffmpeg',
        'browserSkipped': False,
        'elapsedSeconds': round(time.monotonic() - t0, 3),
        'runtime': {'errorCount': len(runtime_errors), 'warningCount': 0, 'findings': runtime_errors},
        'layout': {'errorCount': len(overflows), 'warningCount': 0, 'findings': overflows},
        'lint': {'errorCount': 0, 'warningCount': 0, 'findings': []},
        'contrast': {'errorCount': 0, 'warningCount': 0, 'findings': []},
        'audio': {'errorCount': 0, 'warningCount': 0, 'findings': []},
        'inputFingerprint': input_fingerprint(job),
    }
    write(job / 'check.json', report)
    (job / 'check.log').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    if not ok:
        section = 'runtime' if runtime_errors else 'layout'
        msg = (runtime_errors or overflows)[0].get('message', '检查未通过')
        raise RuntimeError(f'{section} 检查失败：{msg}；查看 check.json/check.log。')
    return {'ok': True, 'engine': 'native-ffmpeg', 'warnings': {}}


def _extract_video_frame_rgb(src: Path, source_sec: float) -> Any:
    from PIL import Image
    r = run(
        ['ffmpeg', '-v', 'error', '-ss', f'{max(0.0, source_sec):.4f}', '-i', str(src),
         '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-'],
        binary=True,
        check=False,
    )
    if r.returncode != 0 or not r.stdout:
        # Retry at t=0 if near EOF
        r = run(
            ['ffmpeg', '-v', 'error', '-i', str(src), '-frames:v', '1',
             '-f', 'image2pipe', '-vcodec', 'png', '-'],
            binary=True,
        )
    import io
    return Image.open(io.BytesIO(r.stdout)).convert('RGB')


def _extract_vp9_alpha_frame(src: Path, sec: float) -> Any:
    from PIL import Image
    import io
    r = run(
        ['ffmpeg', '-v', 'error', '-ss', f'{max(0.0, sec):.4f}', '-c:v', 'libvpx-vp9', '-i', str(src),
         '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-'],
        binary=True,
        check=False,
    )
    if r.returncode != 0 or not r.stdout:
        r = run(
            ['ffmpeg', '-v', 'error', '-c:v', 'libvpx-vp9', '-i', str(src),
             '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-'],
            binary=True,
            check=False,
        )
    if r.returncode != 0 or not r.stdout:
        return None
    return Image.open(io.BytesIO(r.stdout)).convert('RGBA')


def _fit_cover_pil(img: Any, position_y: float = 50.0, target_w: int = 1080, target_h: int = 1920) -> Any:
    from PIL import Image, ImageOps
    img = ImageOps.exif_transpose(img).convert('RGB')
    sw, sh, cx, cy = _cover_crop_params(img.width, img.height, position_y, target_w, target_h)
    if img.width != sw or img.height != sh:
        img = img.resize((sw, sh), Image.Resampling.LANCZOS)
    return img.crop((cx, cy, cx + target_w, cy + target_h))


def native_snapshot(job: Path, times: str | None = None) -> dict[str, Any]:
    """Composite qc-layout inspection frames in ~2-3s using cached overlay PNGs + FFmpeg + Pillow."""
    from PIL import Image
    from production import review_times

    t0 = time.monotonic()
    cfg = settings(job)
    timeline = read(job / 'natural-timeline.json')
    total = float(timeline['duration'])
    fps = int(cfg.get('video', {}).get('fps', 30))
    if not times:
        points = review_times(job, total)
        sample_times = sorted(set(max(0.0, min(total - 1.0 / fps, x)) for x in points))
    else:
        sample_times = sorted(set(max(0.0, min(total - 1.0 / fps, float(x))) for x in str(times).split(',') if x.strip()))

    cache_dir, manifest = ensure_overlays(job, cfg)
    shots = read(job / 'shot-list.json')
    avatars = read(job / 'avatars.json') if (job / 'avatars.json').is_file() else []
    cover_enabled = bool(cfg.get('cover', {}).get('enabled') and (job / 'cover.png').is_file())

    out_dir = job / 'qc-layout'
    out_dir.mkdir(exist_ok=True)
    for stale in [*out_dir.glob('frame-*.jpg'), *out_dir.glob('frame-*.png'), *out_dir.glob('contact-sheet-*.jpg')]:
        stale.unlink(missing_ok=True)

    # Pre-load overlay PNGs into memory (small cropped images, ~3-5 MB total).
    hdr_img = None
    hdr_pos = (0, 0)
    if manifest.get('header'):
        h = manifest['header']
        hdr_img = Image.open(cache_dir / h['file']).convert('RGBA')
        hdr_pos = (int(h['x']), int(h['y']))

    ch_box = manifest.get('chapterBox') or {}
    ch_pos = (int(ch_box.get('x', 0)), int(ch_box.get('y', 0)))
    ch_items = []
    for ch in manifest.get('chapters', []):
        ch_items.append((float(ch['start']), float(ch['start']) + float(ch['duration']), Image.open(cache_dir / ch['file']).convert('RGBA')))

    cap_box = manifest.get('captionBox') or {}
    cap_pos = (int(cap_box.get('x', 0)), int(cap_box.get('y', 0)))
    cap_items = []
    for cp in manifest.get('captions', []):
        cap_items.append((float(cp['start']), float(cp['start']) + float(cp['duration']), Image.open(cache_dir / cp['file']).convert('RGBA')))

    # Cache still images once.
    still_cache: dict[str, Any] = {}
    img_lock = threading.Lock()

    def _get_still(asset_rel: str, pos_y: float) -> Any:
        key = f'{asset_rel}:{pos_y}'
        with img_lock:
            if key in still_cache:
                return still_cache[key]
        im = _fit_cover_pil(Image.open(job / asset_rel), pos_y)
        with img_lock:
            still_cache[key] = im
        return im

    cover_rgb = Image.open(job / 'cover.png').convert('RGB') if cover_enabled else None
    mezz_map = _build_mezzanine_map(job, shots)

    def _render_one(idx_t: tuple[int, float]) -> str:
        idx, t = idx_t
        out_path = out_dir / f'frame-{idx:02d}-at-{t:.3f}s.jpg'
        frame_n = int(round(t * fps))
        if frame_n == 0 and cover_rgb is not None:
            cover_rgb.save(out_path, format='JPEG', quality=85)
            return str(out_path)

        # Find active shot.
        shot = shots[-1]
        for sh in shots:
            if float(sh['start']) - 1e-6 <= t < float(sh['start']) + float(sh['duration']) - 1e-6:
                shot = sh
                break
        asset_path = (job / shot['asset']).resolve()
        pos_y = float(shot.get('positionY', 50))
        if asset_path.suffix.lower() in VIDEO_EXTS:
            local_t = max(0.0, t - float(shot['start'])) + float(shot.get('sourceStart', 0))
            mezz = mezz_map.get(str(asset_path))
            if mezz is not None:
                base = _extract_video_frame_rgb(mezz, local_t)
            else:
                base = _fit_cover_pil(_extract_video_frame_rgb(asset_path, local_t), pos_y)
        else:
            base = _get_still(shot['asset'], pos_y).copy()

        canvas = base.convert('RGBA')
        if hdr_img is not None:
            canvas.alpha_composite(hdr_img, dest=hdr_pos)
        for st, ed, cim in ch_items:
            if st - 1e-6 <= t < ed - 1e-6:
                canvas.alpha_composite(cim, dest=ch_pos)
                break
        for av in avatars:
            a_st = float(av['start'])
            a_du = float(av['duration'])
            if a_st - 1e-6 <= t < a_st + a_du - 1e-6:
                rel_t = max(0.0, t - a_st)
                av_im = _extract_vp9_alpha_frame(job / av['video'], rel_t)
                if av_im is not None:
                    aw, ah = int(av['width']), int(av['height'])
                    scale = min(aw / float(av_im.width), ah / float(av_im.height))
                    nw = max(1, int(round(av_im.width * scale)))
                    nh = max(1, int(round(av_im.height * scale)))
                    if nw != av_im.width or nh != av_im.height:
                        av_im = av_im.resize((nw, nh), Image.Resampling.LANCZOS)
                    opacity = 1.0
                    fade_in = float(av.get('fadeIn') or 0)
                    fade_out = float(av.get('fadeOut') or 0)
                    if fade_in > 0 and rel_t < fade_in:
                        opacity = min(opacity, max(0.0, rel_t / fade_in))
                    if fade_out > 0 and rel_t > a_du - fade_out:
                        opacity = min(opacity, max(0.0, (a_du - rel_t) / fade_out))
                    if opacity < 0.999:
                        r_c, g_c, b_c, a_c = av_im.split()
                        a_c = a_c.point(lambda v: int(round(v * opacity)))
                        av_im = Image.merge('RGBA', (r_c, g_c, b_c, a_c))
                    dx = int(av['x']) + (aw - nw) // 2
                    dy = int(av['y']) + (ah - nh) // 2
                    canvas.alpha_composite(av_im, dest=(dx, dy))
        for st, ed, cap_im in cap_items:
            if st - 1e-6 <= t < ed - 1e-6:
                canvas.alpha_composite(cap_im, dest=cap_pos)
                break
        canvas.convert('RGB').save(out_path, format='JPEG', quality=85)
        return str(out_path)

    workers = max(1, min(8, os.cpu_count() or 4, len(sample_times)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        frames = list(pool.map(_render_one, enumerate(sample_times)))

    elapsed = round(time.monotonic() - t0, 3)
    return {
        'output': str(out_dir),
        'engine': 'native-ffmpeg',
        'frames': len(frames),
        'elapsedSeconds': elapsed,
        'result': f'native_snapshot generated {len(frames)} frames in {elapsed}s',
    }


def _audio_fingerprint(job: Path) -> str:
    parts = {}
    for rel in ('natural-timeline.json', 'bgm-timeline.json'):
        p = job / rel
        if p.is_file():
            parts[rel] = sha(p)
    tl = read(job / 'natural-timeline.json')
    if (job / tl['audio']).is_file():
        parts['voice'] = sha(job / tl['audio'])
    bgm = read(job / 'bgm-timeline.json') if (job / 'bgm-timeline.json').is_file() else {}
    if bgm.get('enabled') and (job / bgm['audio']).is_file():
        parts['bgm'] = sha(job / bgm['audio'])
    parts['script'] = sha(SKILL / 'scripts' / 'mix_audio.mjs')
    return digest(parts)


def ensure_mixed_audio(job: Path, cfg: dict[str, Any] | None = None) -> tuple[Path, dict[str, Any]]:
    """Build or reuse cached pure-Node DSP mixed-audio.m4a (pre-warmed during carve/avatar wait)."""
    cfg = cfg or settings(job)
    fp = _audio_fingerprint(job)
    cache_dir = job / '.native-cache'
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_audio = cache_dir / f'mixed-audio-{fp[:16]}.m4a'
    meta_path = cache_dir / f'mixed-audio-{fp[:16]}.json'
    if out_audio.is_file() and out_audio.stat().st_size > 1024 and meta_path.is_file():
        meta = read(meta_path)
        if meta.get('fingerprint') == fp:
            return out_audio, {**meta, 'cached': True}
    from cover import browser_package
    pkg = browser_package(cfg, job)
    r = run(['node', SKILL / 'scripts' / 'mix_audio.mjs', '--job', job, '--out', out_audio, '--pkg', pkg])
    info = json.loads(r.stdout.strip().splitlines()[-1])
    info['fingerprint'] = fp
    write(meta_path, info)
    return out_audio, info


def native_render(job: Path) -> dict[str, Any]:
    """Render final.mp4 via native FFmpeg filter_complex with exact CRF/bitrate and sRGB->BT.709 color."""
    from cover import require_current
    from production import accepted_check, check, require_cutouts, state

    t0 = time.monotonic()
    require_current(job)
    require_cutouts(job)
    c = read(job / 'check.json') if (job / 'check.json').exists() else {}
    if not accepted_check(job, c):
        check(job)

    cfg = settings(job)
    timeline = read(job / 'natural-timeline.json')
    total = float(timeline['duration'])
    fps = int(cfg.get('video', {}).get('fps', 30))
    total_frames = int(round(total * fps))
    shots = read(job / 'shot-list.json')
    avatars = read(job / 'avatars.json') if (job / 'avatars.json').is_file() else []
    cover_enabled = bool(cfg.get('cover', {}).get('enabled') and (job / 'cover.png').is_file())

    out = job / 'renders' / 'final.mp4'
    out.parent.mkdir(exist_ok=True)
    if out.is_file() and out.stat().st_nlink > 1:
        out.unlink()

    work_dir = job / '.native-cache' / 'render-work'
    work_dir.mkdir(parents=True, exist_ok=True)
    # Run overlay rasterization and DSP audio mix in parallel (both instant 0s hits when pre-warmed by check/carve!).
    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_ov = pool.submit(ensure_overlays, job, cfg)
        fut_aud = pool.submit(ensure_mixed_audio, job, cfg)
        cache_dir, manifest = fut_ov.result()
        mixed_audio, audio_info = fut_aud.result()

    t_prep = round(time.monotonic() - t0, 3)

    # Compute exact frame spans for each shot so sum == total_frames.
    shot_spans = []
    acc_frames = 0
    for idx, sh in enumerate(shots):
        start_f = int(round(float(sh['start']) * fps))
        end_f = total_frames if idx == len(shots) - 1 else int(round((float(sh['start']) + float(sh['duration'])) * fps))
        if idx == 0:
            start_f = 0
        else:
            start_f = acc_frames
        n_f = max(1, end_f - start_f)
        acc_frames = start_f + n_f
        shot_spans.append((sh, n_f))
    # Guarantee exact total_frames even if rounding drifted by 1 frame.
    if acc_frames != total_frames and shot_spans:
        last_sh, last_n = shot_spans[-1]
        shot_spans[-1] = (last_sh, max(1, last_n + (total_frames - acc_frames)))

    # Optionally build/reuse Mezzanine for video clips (pass original sourceSha256 so rotated clips hit cache).
    proj_root = project_root()
    mezz_map = _build_mezzanine_map(job, [sh for sh, _ in shot_spans], proj_root=proj_root)

    # Build FFmpeg inputs & filter_complex.
    inputs: list[str] = []
    filters: list[str] = []
    next_idx = 0

    # 1) Footage shots -> [bg]
    shot_labels = []
    for i, (sh, n_f) in enumerate(shot_spans):
        asset_path = (job / sh['asset']).resolve()
        dur_s = n_f / float(fps)
        pos_y = float(sh.get('positionY', 50))
        if asset_path.suffix.lower() in VIDEO_EXTS:
            mezz = mezz_map.get(str(asset_path))
            use_src = mezz if mezz is not None else asset_path
            src_start = max(0.0, float(sh.get('sourceStart', 0)))
            # Snap seek down to exact source frame boundary (matching browser <video>.currentTime active frame).
            src_info = _probe_media_cached(use_src)
            src_fps = src_info['fps'] if src_info['fps'] > 1.0 else float(fps)
            snapped_start = math.floor(src_start * src_fps + 1e-6) / src_fps
            inputs += ['-ss', f'{snapped_start:.6f}', '-t', f'{dur_s + 1.5:.4f}', '-i', str(use_src)]
            if mezz is not None:
                filters.append(
                    f'[{next_idx}:v]setpts=PTS-STARTPTS,fps={fps},setsar=1,tpad=stop_mode=clone:stop_duration=2,'
                    f'trim=end_frame={n_f},setpts=PTS-STARTPTS[s{i}]'
                )
            else:
                sw, sh_h, cx, cy = _cover_crop_params(src_info['width'], src_info['height'], pos_y)
                filters.append(
                    f'[{next_idx}:v]setpts=PTS-STARTPTS,fps={fps},scale={sw}:{sh_h}:flags=lanczos,crop=1080:1920:{cx}:{cy},'
                    f'setsar=1,tpad=stop_mode=clone:stop_duration=2,trim=end_frame={n_f},setpts=PTS-STARTPTS[s{i}]'
                )
        else:
            info = _probe_media_cached(asset_path)
            sw, sh_h, cx, cy = _cover_crop_params(info['width'], info['height'], pos_y)
            inputs += ['-loop', '1', '-framerate', str(fps), '-t', f'{dur_s + 0.2:.4f}', '-i', str(asset_path)]
            filters.append(
                f'[{next_idx}:v]scale={sw}:{sh_h}:flags=lanczos,crop=1080:1920:{cx}:{cy},'
                f'setsar=1,trim=end_frame={n_f},setpts=PTS-STARTPTS[s{i}]'
            )
        shot_labels.append(f'[s{i}]')
        next_idx += 1

    # Composite in pure sRGB (rgb24) so all browser-rasterized RGBA strokes/shadows match Chromium 1:1,
    # then convert once using HyperFrames' exact SDR_RGB_TO_TAGGED_BT709_FILTER.
    if len(shot_labels) == 1:
        filters.append(f'{shot_labels[0]}format=rgb24[v0]')
    else:
        filters.append(''.join(shot_labels) + f'concat=n={len(shot_labels)}:v=1:a=0,format=rgb24[v0]')
    cur = '[v0]'
    stage = 0

    # 2) Static header + scrims (z-index 1000)
    if manifest.get('header'):
        h = manifest['header']
        hdr_path = (cache_dir / h['file']).resolve()
        inputs += ['-loop', '1', '-framerate', str(fps), '-t', f'{total + 0.1:.4f}', '-i', str(hdr_path)]
        nxt = f'[v{stage + 1}]'
        filters.append(f'{cur}[{next_idx}:v]overlay={int(h["x"])}:{int(h["y"])}:format=rgb:shortest=0{nxt}')
        cur = nxt
        stage += 1
        next_idx += 1

    # 3) Single concat chapter stream (z-index 1000)
    if manifest.get('chapters') and manifest.get('chapterBox'):
        ch_box = manifest['chapterBox']
        blank_ch = 'blank-chapter.png'
        _write_transparent_png(cache_dir / blank_ch, ch_box['width'], ch_box['height'])
        ch_concat = _build_overlay_ffconcat(
            manifest['chapters'], total_frames, fps, cache_dir, blank_ch, work_dir / 'chapters.ffconcat'
        )
        inputs += ['-f', 'concat', '-safe', '0', '-i', str(ch_concat)]
        nxt = f'[v{stage + 1}]'
        filters.append(f'[{next_idx}:v]fps={fps},format=rgba[ch_s]')
        filters.append(f'{cur}[ch_s]overlay={int(ch_box["x"])}:{int(ch_box["y"])}:format=rgb:eof_action=pass{nxt}')
        cur = nxt
        stage += 1
        next_idx += 1

    # 4) Digital human transparent overlay (z-index 1100)
    for av_i, av in enumerate(avatars):
        av_path = (job / av['video']).resolve()
        a_st = float(av['start'])
        a_du = float(av['duration'])
        aw, ah = int(av['width']), int(av['height'])
        ax, ay = int(av['x']), int(av['y'])
        fade_in = float(av.get('fadeIn') or 0)
        fade_out = float(av.get('fadeOut') or 0)
        inputs += ['-c:v', 'libvpx-vp9', '-i', str(av_path)]
        chain = [
            f'fps={fps}',
            'format=rgba',
            f'scale={aw}:{ah}:force_original_aspect_ratio=decrease:flags=lanczos',
            f'pad={aw}:{ah}:(ow-iw)/2:(oh-ih)/2:color=0x00000000',
            f'trim=duration={a_du:.6f}',
            'setpts=PTS-STARTPTS',
        ]
        if fade_in > 0:
            chain.append(f'fade=t=in:st=0:d={fade_in:.4f}:alpha=1')
        if fade_out > 0 and a_du > fade_out:
            chain.append(f'fade=t=out:st={a_du - fade_out:.4f}:d={fade_out:.4f}:alpha=1')
        chain.append(f'setpts=PTS+{a_st:.6f}/TB')
        av_lbl = f'[av{av_i}]'
        filters.append(f'[{next_idx}:v]' + ','.join(chain) + av_lbl)
        nxt = f'[v{stage + 1}]'
        en_start = max(0, int(round(a_st * fps)))
        en_end = min(total_frames - 1, int(round((a_st + a_du) * fps)) - 1)
        filters.append(f"{cur}{av_lbl}overlay={ax}:{ay}:format=rgb:eof_action=pass:enable='between(n,{en_start},{en_end})'{nxt}")
        cur = nxt
        stage += 1
        next_idx += 1

    # 5) Single concat caption stream (z-index 1200)
    if manifest.get('captions') and manifest.get('captionBox'):
        cap_box = manifest['captionBox']
        blank_cap = 'blank-caption.png'
        _write_transparent_png(cache_dir / blank_cap, cap_box['width'], cap_box['height'])
        cap_concat = _build_overlay_ffconcat(
            manifest['captions'], total_frames, fps, cache_dir, blank_cap, work_dir / 'captions.ffconcat'
        )
        inputs += ['-f', 'concat', '-safe', '0', '-i', str(cap_concat)]
        nxt = f'[v{stage + 1}]'
        filters.append(f'[{next_idx}:v]fps={fps},format=rgba[cap_s]')
        filters.append(f'{cur}[cap_s]overlay={int(cap_box["x"])}:{int(cap_box["y"])}:format=rgb:eof_action=pass{nxt}')
        cur = nxt
        stage += 1
        next_idx += 1

    # 6) First-frame cover overlay (z-index 9999, frame 0 ONLY)
    if cover_enabled:
        inputs += ['-loop', '1', '-framerate', str(fps), '-t', f'{2.0 / fps:.4f}', '-i', str((job / 'cover.png').resolve())]
        nxt = f'[v{stage + 1}]'
        filters.append(f"{cur}[{next_idx}:v]overlay=0:0:format=rgb:eof_action=pass:enable='eq(n,0)'{nxt}")
        cur = nxt
        stage += 1
        next_idx += 1

    # 7) Exact BT.709 TV-range yuv420p conversion (bicubic chroma preserves crisp chapter/caption edges).
    filters.append(f'{cur}scale=out_color_matrix=bt709:out_range=tv,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,format=yuv420p[vout]')

    # 8) Mixed audio input.
    audio_idx = next_idx
    inputs += ['-i', str(mixed_audio)]

    filter_script = work_dir / 'filter_complex.txt'
    filter_script.write_text(';\n'.join(filters) + '\n', encoding='utf-8')

    crf_val = cfg.get('render', {}).get('crf', 18)
    crf_num = float(crf_val)
    preset = str(os.environ.get('MONTAGE_X264_PRESET') or 'veryfast')
    threads = max(2, min(12, os.cpu_count() or 4))

    cmd = [
        'ffmpeg', '-y', '-hide_banner',
        *inputs,
        '-filter_complex_script', str(filter_script),
        '-map', '[vout]',
        '-map', f'{audio_idx}:a:0',
        '-r', str(fps),
        '-frames:v', str(total_frames),
        '-c:v', 'libx264',
        '-preset', preset,
        '-crf', str(crf_val),
        '-profile:v', 'high',
        '-level:v', '4.0',
        '-threads', str(threads),
        '-pix_fmt', 'yuv420p',
        '-colorspace', 'bt709',
        '-color_primaries', 'bt709',
        '-color_trc', 'bt709',
        '-color_range', 'tv',
    ]
    if crf_num > 15:
        if cfg.get('render', {}).get('max_bitrate'):
            cmd += ['-maxrate', str(cfg['render']['max_bitrate'])]
        if cfg.get('render', {}).get('buffer_size'):
            cmd += ['-bufsize', str(cfg['render']['buffer_size'])]
    cmd += [
        '-c:a', 'copy',
        '-movflags', '+faststart',
        str(out),
    ]

    t_enc0 = time.monotonic()
    r = run(cmd, check=False)
    t_enc = round(time.monotonic() - t_enc0, 3)
    t_total = round(time.monotonic() - t0, 3)

    log_lines = [
        f'[native_render] engine=native-ffmpeg preset={preset} crf={crf_val} frames={total_frames} prep={t_prep}s encode={t_enc}s total={t_total}s',
        f'[native_render] audio={json.dumps(audio_info, ensure_ascii=False)}',
        f'[native_render] mezzanineHits={sum(1 for v in mezz_map.values() if v is not None)}/{len(mezz_map)}',
        r.stdout,
        r.stderr,
    ]
    (job / 'render.log').write_text('\n'.join(log_lines), encoding='utf-8')
    if r.returncode != 0 or not out.is_file():
        raise RuntimeError(f'Native FFmpeg render failed (rc={r.returncode}); see render.log')

    state(job, phase='rendered', video=str(out), next='verify, inspect actual rendered frames, review')
    return {
        'video': str(out),
        'engine': 'native-ffmpeg',
        'prepSeconds': t_prep,
        'encodeSeconds': t_enc,
        'elapsedSeconds': t_total,
    }
