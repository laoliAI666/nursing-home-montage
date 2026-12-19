#!/usr/bin/env python3
"""Zero-cost synthetic runtime smoke probe (stdlib only).

Used in three places with the exact same verification logic:
  1. GitHub Actions (Ubuntu Linux + public network) on every push/release (`--strict`).
  2. Built-in updater pre-swap gate (`updater.py`) before overwriting a healthy install.
  3. Workbench "检测本机渲染环境" diagnostics button (`POST /api/update/smoke`).

Never invokes any paid API (LLM/TTS/digital-human/cloud storage) and never mutates
user data or works; runs strictly inside a disposable temporary directory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
from typing import Any


TEXT_SCAN_EXTS = frozenset({
    '.py', '.js', '.mjs', '.json', '.html', '.css', '.md', '.sh', '.yml', '.yaml', '.txt',
})
FORBIDDEN_INTERNAL_PATTERNS = (
    (re.compile(r'https?://[a-z0-9.-]*\.byted\.org\b', re.IGNORECASE), '包含内网域名 (.byted.org)'),
    (re.compile(r'https?://[a-z0-9.-]*\.bytedance\.net\b', re.IGNORECASE), '包含内网域名 (.bytedance.net)'),
    (re.compile(r'/Users/bytedance/'), '包含开发机本机绝对路径'),
)
SELF_SCAN_SKIP = frozenset({'scripts/runtime_smoke.py'})


def _redact_text(text: str, *, max_lines: int = 18, max_chars: int = 1600) -> str:
    raw = str(text or '').strip()
    if not raw:
        return ''
    raw = re.sub(r'(?i)(authorization|api[_-]?key|token|secret|password)\s*[:=]\s*[^\s,;"]+', r'\1=<redacted>', raw)
    lines = raw.splitlines()[-max_lines:]
    out = '\n'.join(lines)
    if len(out) > max_chars:
        out = out[-max_chars:]
    return out


def _run_with_timeout(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> tuple[int, str, str, bool]:
    """Run subprocess in its own process group so timeouts cleanly reap child browsers."""
    kwargs: dict[str, Any] = {
        'cwd': str(cwd) if cwd else None,
        'env': env,
        'stdin': subprocess.DEVNULL,
        'stdout': subprocess.PIPE,
        'stderr': subprocess.PIPE,
        'text': True,
        'encoding': 'utf-8',
        'errors': 'replace',
    }
    if os.name != 'nt':
        kwargs['start_new_session'] = True
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        out, err = proc.communicate(timeout=timeout)
        return int(proc.returncode or 0), out or '', err or '', False
    except subprocess.TimeoutExpired:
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
            out, err = proc.communicate(timeout=3)
        except Exception:
            out, err = '', ''
        return -1, out or '', err or '', True


def _find_hyperframes_package(project: Path | None = None) -> Path | None:
    """Locate pinned hyperframes@0.9.44 package.json without triggering network install."""
    candidates: list[Path] = []
    env_pkg = str(os.environ.get('HYPERFRAMES_PKG') or '').strip()
    if env_pkg:
        candidates.append(Path(env_pkg))
    npx_root = Path.home() / '.npm' / '_npx'
    if npx_root.is_dir():
        candidates.extend(sorted(npx_root.glob('*/node_modules/hyperframes/package.json'), key=lambda p: p.stat().st_mtime, reverse=True))
    if project is not None:
        deps_root = Path(project) / '.montage' / 'cache' / 'v1' / 'dependencies'
        if deps_root.is_dir():
            candidates.extend(sorted(deps_root.glob('*/node_modules/hyperframes/package.json'), key=lambda p: p.stat().st_mtime, reverse=True))
    npm_prefix = shutil.which('npm')
    if npm_prefix:
        for base in (Path('/usr/local/lib/node_modules'), Path('/usr/lib/node_modules'), Path.home() / '.npm-global/lib/node_modules'):
            candidates.append(base / 'hyperframes' / 'package.json')
    for p in candidates:
        try:
            if p.is_file():
                data = json.loads(p.read_text(encoding='utf-8'))
                if data.get('name') == 'hyperframes' and data.get('version') == '0.9.44':
                    return p.resolve()
        except Exception:
            continue
    return None


def _check_lockfile_and_hygiene(skill_dir: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    lock_path = skill_dir / 'assets' / 'render-project' / 'package-lock.json'
    if not lock_path.is_file():
        return {
            'id': 'lockfile_public',
            'name': '锁文件与公网资源校验',
            'status': 'failed',
            'reasonCode': 'lockfile_missing',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': '缺少 assets/render-project/package-lock.json',
        }
    try:
        data = json.loads(lock_path.read_text(encoding='utf-8'))
        resolved = [
            str(entry['resolved'])
            for entry in data.get('packages', {}).values()
            if isinstance(entry, dict) and entry.get('resolved')
        ]
        bad_urls = [u for u in resolved if not u.startswith('https://registry.npmjs.org/')]
        if bad_urls:
            return {
                'id': 'lockfile_public',
                'name': '锁文件与公网资源校验',
                'status': 'failed',
                'reasonCode': 'non_public_registry',
                'durationSeconds': round(time.monotonic() - t0, 3),
                'detail': f'package-lock.json 含 {len(bad_urls)} 处非公网 npm 源地址（例如 {bad_urls[0]}）',
            }
    except Exception as exc:
        return {
            'id': 'lockfile_public',
            'name': '锁文件与公网资源校验',
            'status': 'failed',
            'reasonCode': 'lockfile_invalid',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': f'package-lock.json 解析失败：{exc}',
        }

    # Static hygiene scan over runtime files
    leaks: list[str] = []
    for p in sorted(skill_dir.rglob('*')):
        if not p.is_file():
            continue
        rel = p.relative_to(skill_dir).as_posix()
        if any(part in ('.git', 'node_modules', '__pycache__') for part in p.parts):
            continue
        if rel in SELF_SCAN_SKIP or p.suffix.lower() not in TEXT_SCAN_EXTS:
            continue
        try:
            text = p.read_text(encoding='utf-8', errors='ignore')
        except OSError:
            continue
        for pat, desc in FORBIDDEN_INTERNAL_PATTERNS:
            if pat.search(text):
                leaks.append(f'{rel}（{desc}）')
                break
        if len(leaks) >= 5:
            break

    if leaks:
        return {
            'id': 'lockfile_public',
            'name': '锁文件与公网资源校验',
            'status': 'failed',
            'reasonCode': 'internal_reference_leak',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': '检测到内网或开发机私有路径残留：' + '；'.join(leaks),
        }

    return {
        'id': 'lockfile_public',
        'name': '锁文件与公网资源校验',
        'status': 'passed',
        'reasonCode': 'ok',
        'durationSeconds': round(time.monotonic() - t0, 3),
        'detail': f'锁文件 {len(resolved)} 项依赖均为公网官方源，无内网残留',
    }


def _check_readonly_overwrite(skill_dir: Path, tmp_root: Path) -> dict[str, Any]:
    t0 = time.monotonic()
    sc_path = skill_dir / 'scripts' / 'shared_cache.py'
    if not sc_path.is_file():
        return {
            'id': 'readonly_overwrite',
            'name': '只读缓存覆写安全校验',
            'status': 'failed',
            'reasonCode': 'shared_cache_missing',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': '缺少 scripts/shared_cache.py',
        }
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location('_smoke_shared_cache', sc_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        copy_fn = getattr(mod, '_copy_writable', None)
        if not callable(copy_fn):
            raise RuntimeError('shared_cache._copy_writable 缺失')
        box = tmp_root / 'readonly-test'
        box.mkdir(parents=True, exist_ok=True)
        src = box / 'src.json'
        dst = box / 'dst.json'
        src.write_text('{"ok": true}\n', encoding='utf-8')
        dst.write_text('{"old": true}\n', encoding='utf-8')
        if os.name != 'nt':
            src.chmod(0o400)
            dst.chmod(0o400)
        copy_fn(src, dst)
        copy_fn(src, dst)
        assert dst.read_text(encoding='utf-8') == '{"ok": true}\n'
        return {
            'id': 'readonly_overwrite',
            'name': '只读缓存覆写安全校验',
            'status': 'passed',
            'reasonCode': 'ok',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': '0400 只读源文件与目标文件二次原子覆写通过',
        }
    except Exception as exc:
        return {
            'id': 'readonly_overwrite',
            'name': '只读缓存覆写安全校验',
            'status': 'failed',
            'reasonCode': 'readonly_overwrite_failed',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': f'只读缓存覆写失败：{exc}',
        }


def _check_browser_rasterize(
    skill_dir: Path,
    tmp_root: Path,
    *,
    project: Path | None,
    strict: bool,
    timeout: float,
) -> tuple[dict[str, Any], Path | None]:
    t0 = time.monotonic()
    node_bin = shutil.which('node')
    daemon_script = skill_dir / 'scripts' / 'overlay_daemon.mjs'
    if not daemon_script.is_file():
        return ({
            'id': 'browser_rasterize',
            'name': '无头浏览器叠层渲染',
            'status': 'failed',
            'reasonCode': 'daemon_missing',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': '缺少 scripts/overlay_daemon.mjs',
        }, None)

    if not node_bin:
        return ({
            'id': 'browser_rasterize',
            'name': '无头浏览器叠层渲染',
            'status': 'failed' if strict else 'warning',
            'reasonCode': 'environment_missing',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': '本机未检测到 Node.js，跳过无头浏览器出图校验',
        }, None)

    pkg = _find_hyperframes_package(project)
    if pkg is None:
        return ({
            'id': 'browser_rasterize',
            'name': '无头浏览器叠层渲染',
            'status': 'failed' if strict else 'warning',
            'reasonCode': 'environment_missing',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': '本机尚未安装 hyperframes@0.9.44 浏览器运行包（首次制作时会自动安装）',
        }, None)

    job_dir = tmp_root / 'smoke-job'
    (job_dir / 'compositions').mkdir(parents=True, exist_ok=True)
    out_dir = tmp_root / 'smoke-out'
    (job_dir / 'index.html').write_text(
        '<!doctype html><html><head><meta charset="utf-8"><style>body{margin:0;background:transparent}</style></head><body></body></html>\n',
        encoding='utf-8',
    )
    (job_dir / 'compositions' / 'orange-ui.html').write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1920" width="1080" height="1920">'
        '<rect x="120" y="160" width="840" height="120" rx="20" fill="#FA8D1B"/>'
        '<g class="clip" id="chapter-0" data-start="0" data-duration="1">'
        '<rect x="80" y="900" width="220" height="64" rx="12" fill="#FA8D1B"/>'
        '</g></svg>\n',
        encoding='utf-8',
    )
    (job_dir / 'compositions' / 'orange-captions.html').write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1080 1920" width="1080" height="1920">'
        '<g class="clip" id="caption-0" data-start="0" data-duration="1">'
        '<rect x="240" y="1380" width="600" height="80" rx="12" fill="#FFFFFF"/>'
        '</g></svg>\n',
        encoding='utf-8',
    )

    rc, out, err, timed_out = _run_with_timeout(
        [node_bin, str(daemon_script), '--mode', 'rasterize', '--pkg', str(pkg), '--job', str(job_dir), '--out', str(out_dir)],
        cwd=job_dir,
        env=dict(os.environ),
        timeout=timeout,
    )
    dur = round(time.monotonic() - t0, 3)
    if timed_out:
        return ({
            'id': 'browser_rasterize',
            'name': '无头浏览器叠层渲染',
            'status': 'failed',
            'reasonCode': 'browser_timeout',
            'durationSeconds': dur,
            'detail': f'无头浏览器出图超过 {int(timeout)} 秒未响应（疑似 BeginFrame 或图形参数挂死）',
            'stderrTail': _redact_text(err),
        }, None)

    header_png = out_dir / 'header.png'
    if rc != 0 or not header_png.is_file():
        return ({
            'id': 'browser_rasterize',
            'name': '无头浏览器叠层渲染',
            'status': 'failed',
            'reasonCode': 'browser_failed',
            'durationSeconds': dur,
            'detail': f'无头浏览器出图失败（exit={rc}）：{_redact_text(err or out, max_lines=3, max_chars=240)}',
            'stderrTail': _redact_text(err or out),
        }, None)

    raw = header_png.read_bytes()
    if len(raw) < 100 or not raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return ({
            'id': 'browser_rasterize',
            'name': '无头浏览器叠层渲染',
            'status': 'failed',
            'reasonCode': 'browser_invalid_png',
            'durationSeconds': dur,
            'detail': f'无头浏览器输出的 PNG 无效（{len(raw)} 字节）',
        }, None)

    return ({
        'id': 'browser_rasterize',
        'name': '无头浏览器叠层渲染',
        'status': 'passed',
        'reasonCode': 'ok',
        'durationSeconds': dur,
        'detail': f'无头浏览器出图正常（{dur:.2f} 秒，PNG {len(raw)} 字节）',
    }, header_png)


def _check_ffmpeg_compose(tmp_root: Path, overlay_png: Path | None, *, strict: bool, timeout: float = 15.0) -> dict[str, Any]:
    t0 = time.monotonic()
    ffmpeg = shutil.which('ffmpeg')
    ffprobe = shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        return {
            'id': 'ffmpeg_compose',
            'name': 'FFmpeg 视频合成与解码',
            'status': 'failed' if strict else 'warning',
            'reasonCode': 'environment_missing',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': '本机未检测到 ffmpeg / ffprobe，跳过合成探针',
        }

    out_mp4 = tmp_root / 'smoke.mp4'
    if overlay_png is not None and overlay_png.is_file():
        cmd = [
            ffmpeg, '-y', '-nostdin', '-v', 'error',
            '-f', 'lavfi', '-i', 'color=c=black:s=360x640:r=30:d=0.2',
            '-loop', '1', '-i', str(overlay_png),
            '-filter_complex', '[1:v]scale=320:-1[ov];[0:v][ov]overlay=20:20:shortest=1[v]',
            '-map', '[v]', '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
            '-t', '0.2', '-threads', '1', str(out_mp4),
        ]
    else:
        cmd = [
            ffmpeg, '-y', '-nostdin', '-v', 'error',
            '-f', 'lavfi', '-i', 'color=c=black:s=360x640:r=30:d=0.2',
            '-c:v', 'libx264', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
            '-t', '0.2', '-threads', '1', str(out_mp4),
        ]
    rc, _, err, timed_out = _run_with_timeout(cmd, timeout=timeout)
    if timed_out or rc != 0 or not out_mp4.is_file() or out_mp4.stat().st_size < 500:
        return {
            'id': 'ffmpeg_compose',
            'name': 'FFmpeg 视频合成与解码',
            'status': 'failed',
            'reasonCode': 'ffmpeg_timeout' if timed_out else 'ffmpeg_failed',
            'durationSeconds': round(time.monotonic() - t0, 3),
            'detail': f'FFmpeg 合成探针失败（exit={rc}）：{_redact_text(err, max_lines=3, max_chars=240)}',
            'stderrTail': _redact_text(err),
        }

    rc2, out2, err2, timed_out2 = _run_with_timeout(
        [ffprobe, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=codec_name,width,height', '-of', 'json', str(out_mp4)],
        timeout=10.0,
    )
    dur = round(time.monotonic() - t0, 3)
    if timed_out2 or rc2 != 0:
        return {
            'id': 'ffmpeg_compose',
            'name': 'FFmpeg 视频合成与解码',
            'status': 'failed',
            'reasonCode': 'ffprobe_failed',
            'durationSeconds': dur,
            'detail': f'ffprobe 解码校验失败：{_redact_text(err2, max_lines=3, max_chars=240)}',
        }
    return {
        'id': 'ffmpeg_compose',
        'name': 'FFmpeg 视频合成与解码',
        'status': 'passed',
        'reasonCode': 'ok',
        'durationSeconds': dur,
        'detail': f'FFmpeg 合成与解码校验通过（{dur:.2f} 秒，MP4 {out_mp4.stat().st_size} 字节）',
    }


def _tool_version(cmd: list[str]) -> str:
    try:
        rc, out, _, timed_out = _run_with_timeout(cmd, timeout=5.0)
        if not timed_out and rc == 0 and out.strip():
            return out.strip().splitlines()[0][:80]
    except Exception:
        pass
    return 'unavailable'


def run_smoke(
    skill_dir: Path,
    *,
    project: Path | None = None,
    strict: bool = False,
    browser_timeout: float = 20.0,
) -> dict[str, Any]:
    started = time.monotonic()
    skill_dir = Path(skill_dir).resolve()
    version = ''
    ver_file = skill_dir / 'VERSION'
    if ver_file.is_file():
        version = ver_file.read_text(encoding='utf-8').strip()

    checks: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix='montage-smoke-') as td:
        tmp_root = Path(td)
        checks.append(_check_lockfile_and_hygiene(skill_dir))
        checks.append(_check_readonly_overwrite(skill_dir, tmp_root))
        browser_res, overlay_png = _check_browser_rasterize(
            skill_dir,
            tmp_root,
            project=project,
            strict=strict,
            timeout=browser_timeout,
        )
        checks.append(browser_res)
        checks.append(_check_ffmpeg_compose(tmp_root, overlay_png, strict=strict))

    failed = [c for c in checks if c['status'] == 'failed']
    warned = [c for c in checks if c['status'] == 'warning']
    ok = len(failed) == 0
    severity = 'error' if failed else ('warning' if warned else 'ok')
    total_sec = round(time.monotonic() - started, 3)

    if ok and not warned:
        summary = f'本机渲染环境自检全部通过（共 {len(checks)} 项，耗时 {total_sec:.1f} 秒）'
    elif ok:
        summary = f'核心代码校验通过，有 {len(warned)} 项环境提示（{warned[0]["detail"]}）'
    else:
        summary = f'本机渲染环境自检未通过（{failed[0]["name"]}：{failed[0]["detail"]}）'

    env_meta = {
        'version': version or 'unknown',
        'os': f'{platform.system()} {platform.release()} ({platform.machine()})',
        'python': platform.python_version(),
        'node': _tool_version(['node', '--version']) if shutil.which('node') else 'unavailable',
        'ffmpeg': _tool_version(['ffmpeg', '-version']) if shutil.which('ffmpeg') else 'unavailable',
        'browserPath': os.environ.get('HYPERFRAMES_BROWSER_PATH') or os.environ.get('PUPPETEER_EXECUTABLE_PATH') or 'auto',
    }

    diag_lines = [
        f'版本: v{env_meta["version"]}',
        f'系统: {env_meta["os"]}',
        f'Python: {env_meta["python"]} | Node: {env_meta["node"]}',
        f'FFmpeg: {env_meta["ffmpeg"]}',
        f'结论: {summary}',
        '分项结果:',
    ]
    for c in checks:
        diag_lines.append(f'  - [{c["status"]}] {c["name"]} ({c["durationSeconds"]}s): {c["detail"]}')
        if c.get('stderrTail'):
            diag_lines.append('    日志尾部: ' + c['stderrTail'].replace('\n', ' | ')[:400])

    return {
        'ok': ok,
        'severity': severity,
        'version': version,
        'checkedAt': time.time(),
        'durationSeconds': total_sec,
        'summary': summary,
        'failedReasonCode': failed[0]['reasonCode'] if failed else '',
        'failedStep': failed[0]['name'] if failed else '',
        'checks': checks,
        'environment': env_meta,
        'diagnosticText': '\n'.join(diag_lines),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Zero-cost runtime smoke probe')
    parser.add_argument('--skill', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--project', type=Path, default=None)
    parser.add_argument('--strict', action='store_true', help='Fail if Node/HyperFrames/FFmpeg are missing')
    parser.add_argument('--browser-timeout', type=float, default=20.0)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)

    result = run_smoke(
        args.skill,
        project=args.project,
        strict=args.strict,
        browser_timeout=args.browser_timeout,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
