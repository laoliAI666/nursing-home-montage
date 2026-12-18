"""Persistent resident Python engine worker for frozen montage engines.

Eliminates per-step Python cold starts and keeps heavy models warm across videos:
  - faster-whisper model cache (workflow._WHISPER_MODEL_CACHE)
  - onnxruntime u2net_human_seg CoreML/CPU session pool (outline_presenter._ORT_SESSION_POOL)
  - warm locked HyperFrames 0.9.44 Chromium overlay/cover daemon (native_render._DAEMON_CLIENT)
  - preflight environment fingerprint cache & media probe cache
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import traceback
from pathlib import Path

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import montage  # noqa: E402


_MANAGED_ENV_KEYS = (
    'MONTAGE_PROJECT_ROOT',
    'MONTAGE_WORKBENCH_MODE',
    'UV_CACHE_DIR',
    'MONTAGE_QUEUE_ITEM',
    'MONTAGE_QUEUE_LEASE',
    'MONTAGE_TARGET_DURATION_SECONDS',
    'MONTAGE_ALLOW_DURATION_OVERRUN',
    'MONTAGE_WORKBENCH_DELIVERY',
    'MONTAGE_RENDER_ENGINE',
    'MONTAGE_VLM_REVIEW_MODE',
    'MONTAGE_ASR_BACKEND',
    'MONTAGE_MATTE_BACKEND',
    'MONTAGE_RVM_MODEL',
    'MONTAGE_MODNET_MODEL',
    'MONTAGE_U2NET_MODEL',
    'MONTAGE_ENABLE_BGDIFF_AUTO',
    'MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS',
    'MONTAGE_SKIP_NUMERAL_SENTINEL',
    'MONTAGE_MEZZANINE_HEAVY_ONLY',
)


def _execute_warmup(req: dict) -> dict:
    import time
    targets = list(req.get('targets') or ['onnx'])
    env_patch = req.get('env') or {}
    saved_env = {k: os.environ.get(k) for k in env_patch.keys()}
    report = {}
    t0 = time.monotonic()
    try:
        for k, v in env_patch.items():
            if v is not None:
                os.environ[str(k)] = str(v)
        if 'onnx' in targets:
            t_s = time.monotonic()
            try:
                import outline_presenter as _op
                res = _op.warmup_matting_backend()
                report['onnx'] = {**res, 'seconds': round(time.monotonic() - t_s, 3)}
            except Exception as exc:
                report['onnx'] = {'warmed': False, 'error': str(exc)[:180]}
        if 'whisper' in targets:
            t_s = time.monotonic()
            try:
                import project_config as _pc
                import workflow as _wf
                cfg = _pc.merge(_wf.read(_wf.SKILL / 'preset.json'), _pc.load().get('settings', {}))
                _wf._get_cached_whisper_model(cfg)
                report['whisper'] = {'warmed': True, 'seconds': round(time.monotonic() - t_s, 3)}
            except Exception as exc:
                report['whisper'] = {'warmed': False, 'error': str(exc)[:180]}
        if 'overlay_daemon' in targets:
            t_s = time.monotonic()
            try:
                import native_render as _nr
                res = _nr.warmup_overlay_daemon()
                report['overlay_daemon'] = {**res, 'seconds': round(time.monotonic() - t_s, 3)}
            except Exception as exc:
                report['overlay_daemon'] = {'warmed': False, 'error': str(exc)[:180]}
    finally:
        for k, prev in saved_env.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev
    report['totalSeconds'] = round(time.monotonic() - t0, 3)
    return report


def _execute_request(req: dict) -> tuple[int, dict]:
    argv = [str(x) for x in (req.get('args') or [])]
    env_patch = req.get('env') or {}
    cwd = req.get('cwd')
    stdout_path = Path(req['stdoutPath'])
    stderr_path = Path(req['stderrPath'])
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.parent.mkdir(parents=True, exist_ok=True)

    saved_env = {k: os.environ.get(k) for k in set(_MANAGED_ENV_KEYS) | set(env_patch.keys())}
    saved_cwd = os.getcwd()
    try:
        for k in _MANAGED_ENV_KEYS:
            if k not in env_patch:
                os.environ.pop(k, None)
        for k, v in env_patch.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[str(k)] = str(v)
        if cwd and Path(cwd).is_dir():
            os.chdir(cwd)

        with stdout_path.open('w', encoding='utf-8') as out_fh, stderr_path.open('w', encoding='utf-8') as err_fh:
            with contextlib.redirect_stdout(out_fh), contextlib.redirect_stderr(err_fh):
                try:
                    result = montage.main(argv)
                    out_fh.write(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
                    out_fh.flush()
                    rc = 2 if (isinstance(result, dict) and result.get('pending')) else 0
                    return rc, (result if isinstance(result, dict) else {'result': result})
                except SystemExit as exc:
                    rc = int(exc.code) if isinstance(exc.code, int) else (0 if exc.code is None else 1)
                    out_fh.flush()
                    err_fh.flush()
                    try:
                        parsed = json.loads(stdout_path.read_text(encoding='utf-8'))
                    except Exception:
                        parsed = {'status': 'stopped', 'error': f'exit({rc})'}
                    return rc, parsed
                except Exception as exc:
                    err_obj = {'status': 'stopped', 'error': str(exc)}
                    out_fh.write(json.dumps(err_obj, ensure_ascii=False, indent=2) + '\n')
                    err_fh.write(traceback.format_exc() + '\n')
                    out_fh.flush()
                    err_fh.flush()
                    return 1, err_obj
    finally:
        try:
            os.chdir(saved_cwd)
        except OSError:
            pass
        for k, prev in saved_env.items():
            if prev is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = prev


def serve() -> None:
    proto_fd = os.dup(1)
    proto_out = os.fdopen(proto_fd, 'w', buffering=1, encoding='utf-8')
    # Redirect raw fd 1 to stderr so stray C-library stdout never corrupts JSON-RPC framing.
    os.dup2(2, 1)
    proto_out.write(json.dumps({'ready': True, 'pid': os.getpid()}) + '\n')
    proto_out.flush()

    for line in sys.stdin:
        text = line.strip()
        if not text:
            continue
        try:
            req = json.loads(text)
        except ValueError as exc:
            proto_out.write(json.dumps({'done': True, 'returncode': 1, 'result': {'error': f'bad request: {exc}'}}) + '\n')
            proto_out.flush()
            continue
        if req.get('cmd') == 'quit':
            try:
                import native_render
                native_render.shutdown_overlay_daemon()
            except Exception:
                pass
            proto_out.write(json.dumps({'done': True, 'quit': True}) + '\n')
            proto_out.flush()
            break
        if req.get('cmd') == 'ping':
            proto_out.write(json.dumps({'done': True, 'pong': True, 'pid': os.getpid()}) + '\n')
            proto_out.flush()
            continue
        if req.get('cmd') == 'warmup':
            w_res = _execute_warmup(req)
            proto_out.write(json.dumps({'done': True, 'returncode': 0, 'result': w_res}, ensure_ascii=False) + '\n')
            proto_out.flush()
            continue
        rc, result = _execute_request(req)
        proto_out.write(json.dumps({'done': True, 'returncode': rc, 'result': result}, ensure_ascii=False) + '\n')
        proto_out.flush()


if __name__ == '__main__':
    serve()
