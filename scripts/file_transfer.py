"""Audio handoff for avatar services: domestic private TOS / OSS recommended, optional tmpfile."""
import base64
from email.utils import formatdate
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

UPLOAD_ENDPOINT = 'https://tmpfile.link/api/upload'
MAX_BYTES = 100_000_000
RETENTION_SECONDS = 7 * 24 * 3600
DEFAULT_SIGNED_URL_EXPIRES = 1800  # 30 minutes
MAX_SIGNED_URL_EXPIRES = 1800
# Identify this API client explicitly; the default Python urllib UA received CF 1010.
USER_AGENT = 'nursing-home-montage/2.4'
SUPPORTED_PROVIDERS = ('tmpfile', 'tos', 'oss')


def effective_url_expires(value=None):
    """Clamp private signed URL TTL to at most 1800 seconds (30 minutes)."""
    try:
        raw = int(value) if value is not None else DEFAULT_SIGNED_URL_EXPIRES
    except (TypeError, ValueError):
        raw = DEFAULT_SIGNED_URL_EXPIRES
    return max(60, min(MAX_SIGNED_URL_EXPIRES, raw))


def storage_settings(value=None, *, deploy_mode='local'):
    settings = dict(value or {})
    # Existing bucket-only connections keep their behaviour; server mode defaults to TOS.
    if 'provider' not in settings or not settings.get('provider'):
        if settings.get('bucket'):
            ep = str(settings.get('endpoint') or '').lower()
            settings['provider'] = 'oss' if 'aliyuncs.com' in ep else 'tos'
        elif deploy_mode == 'server':
            settings['provider'] = 'tos'
        else:
            settings['provider'] = 'tmpfile'
    if settings['provider'] not in SUPPORTED_PROVIDERS:
        raise ValueError('文件中转服务只能为 tmpfile、tos 或 oss。')
    if settings['provider'] == 'tos':
        settings.setdefault('region', 'cn-beijing')
        settings.setdefault('endpoint', 'tos-' + settings['region'] + '.volces.com')
        settings.setdefault('prefix', 'nursing-home-montage')
        settings['url_expires_seconds'] = effective_url_expires(settings.get('url_expires_seconds'))
    elif settings['provider'] == 'oss':
        settings.setdefault('region', 'cn-beijing')
        settings.setdefault('endpoint', 'oss-' + settings['region'] + '.aliyuncs.com')
        settings.setdefault('prefix', 'nursing-home-montage')
        settings['url_expires_seconds'] = effective_url_expires(settings.get('url_expires_seconds'))
    return settings


def require_tmpfile_allowed(settings, *, deploy_mode=None):
    mode = deploy_mode or os.environ.get('MONTAGE_WORKBENCH_MODE', 'local')
    if mode == 'server' and settings.get('provider') == 'tmpfile' and not settings.get('tmpfile_risk_confirmed'):
        raise RuntimeError(
            '云端服务器模式禁止默认通过海外公网图床 tmpfile.link 传输音频（存在语音外泄与国内超时风险）。'
            '请在「设置 → 数字人音频中转」配置国内私有火山 TOS 或阿里云 OSS，或在风险提示中显式确认后再启用 tmpfile。'
        )


def _download_url(value):
    if not isinstance(value, str):
        raise RuntimeError('tmpfile 未返回有效下载直链。')
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme != 'https' or parsed.hostname != 'd.tmpfile.link'
            or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not parsed.path.startswith('/public/')):
        raise RuntimeError('tmpfile 返回了非预期的下载直链。')
    return value


def _check_download(url, prefix):
    request = urllib.request.Request(url, headers={
        'Range': 'bytes=0-' + str(len(prefix) - 1), 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        _download_url(response.geturl())
        if response.status not in (200, 206) or response.read(len(prefix)) != prefix:
            raise RuntimeError('tmpfile 直链下载校验失败；未提交数字人任务。')


def _private_write(path, value):
    temporary = path.with_suffix('.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.chmod(temporary, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as output:
        json.dump(value, output)
    temporary.replace(path)


def tmpfile_audio(directory, audio):
    """Return a checked direct URL plus non-secret metadata; never call the avatar API."""
    directory, audio = Path(directory), Path(audio)
    size = audio.stat().st_size
    if not 0 < size <= MAX_BYTES:
        raise ValueError('tmpfile 音频须大于 0 且不超过 100MB。')
    content = audio.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    record = directory / 'transfer-link.json'
    cached = json.loads(record.read_text(encoding='utf-8')) if record.exists() else {}
    try:
        if (cached.get('sha256') == digest and cached.get('expires_at', 0) > time.time() + 60):
            url = _download_url(cached.get('url'))
            try:
                _check_download(url, content[:128])
                return url, {k: v for k, v in cached.items() if k != 'url'}
            except urllib.error.HTTPError as error:
                if error.code not in (404, 410):
                    raise
        boundary = 'montage-' + uuid.uuid4().hex
        filename = 'audio-' + uuid.uuid4().hex + '.mp3'
        body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
                f'filename="{filename}"\r\nContent-Type: audio/mpeg\r\n\r\n').encode()
        body += content + f'\r\n--{boundary}--\r\n'.encode()
        request = urllib.request.Request(UPLOAD_ENDPOINT, data=body, headers={
            'Content-Type': 'multipart/form-data; boundary=' + boundary,
            'User-Agent': USER_AGENT, 'Accept': 'application/json'}, method='POST')
        with urllib.request.urlopen(request, timeout=60) as response:
            result = json.loads(response.read(65536))
        url = _download_url(result.get('downloadLinkEncoded') or result.get('downloadLink'))
        uploaded = time.time()
        cached = {'provider': 'tmpfile', 'sha256': digest, 'bytes': size,
                  'uploaded_at': uploaded, 'expires_at': uploaded + RETENTION_SECONDS,
                  'deletion': 'automatic_after_7_days', 'url': url}
        # A failed download check can resume from this upload without uploading again.
        _private_write(record, cached)
        _check_download(url, content[:128])
        return url, {k: v for k, v in cached.items() if k != 'url'}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, RuntimeError) as error:
        # Never echo third-party response bodies or private download URLs.
        status = f' HTTP {error.code}' if isinstance(error, urllib.error.HTTPError) else ''
        raise RuntimeError('tmpfile 文件中转失败' + status + '；未提交数字人任务，可稍后恢复。') from None


# ---------------------------------------------------------------------------
# Lightweight zero-dependency Aliyun OSS V1 signed PUT / GET presign / DELETE
# ---------------------------------------------------------------------------

def _normalize_oss_endpoint(endpoint):
    ep = str(endpoint or '').strip()
    ep = re.sub(r'^https?://', '', ep, flags=re.I).rstrip('/')
    if not ep or not re.fullmatch(r'[a-z0-9.-]{3,128}', ep, re.I):
        raise ValueError('阿里云 OSS Endpoint 格式不正确（示例：oss-cn-beijing.aliyuncs.com）。')
    return ep


def _oss_sign(secret_key, string_to_sign):
    mac = hmac.new(secret_key.encode('utf-8'), string_to_sign.encode('utf-8'), hashlib.sha1).digest()
    return base64.b64encode(mac).decode('ascii')


def oss_presign_get(bucket, key, endpoint, access_key, secret_key, expires=DEFAULT_SIGNED_URL_EXPIRES):
    ep = _normalize_oss_endpoint(endpoint)
    ttl = effective_url_expires(expires)
    expires_at = int(time.time()) + ttl
    clean_key = key.lstrip('/')
    canonical = f'/{bucket}/{clean_key}'
    string_to_sign = f'GET\n\n\n{expires_at}\n{canonical}'
    signature = _oss_sign(secret_key, string_to_sign)
    quoted_key = urllib.parse.quote(clean_key, safe='/')
    query = urllib.parse.urlencode({
        'OSSAccessKeyId': access_key,
        'Expires': str(expires_at),
        'Signature': signature,
    })
    return f'https://{bucket}.{ep}/{quoted_key}?{query}'


def oss_put_object(bucket, key, audio_path, endpoint, access_key, secret_key, content_type='audio/mpeg'):
    ep = _normalize_oss_endpoint(endpoint)
    content = Path(audio_path).read_bytes()
    if not 0 < len(content) <= MAX_BYTES:
        raise ValueError('OSS 上传音频须大于 0 且不超过 100MB。')
    clean_key = key.lstrip('/')
    date_hdr = formatdate(timeval=None, localtime=False, usegmt=True)
    content_md5 = base64.b64encode(hashlib.md5(content).digest()).decode('ascii')
    canonical = f'/{bucket}/{clean_key}'
    string_to_sign = f'PUT\n{content_md5}\n{content_type}\n{date_hdr}\n{canonical}'
    signature = _oss_sign(secret_key, string_to_sign)
    quoted_key = urllib.parse.quote(clean_key, safe='/')
    url = f'https://{bucket}.{ep}/{quoted_key}'
    req = urllib.request.Request(
        url,
        data=content,
        method='PUT',
        headers={
            'Date': date_hdr,
            'Content-Type': content_type,
            'Content-MD5': content_md5,
            'Authorization': f'OSS {access_key}:{signature}',
            'User-Agent': USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f'OSS 上传返回异常状态 HTTP {resp.status}')


def oss_delete_object(bucket, key, endpoint, access_key, secret_key):
    ep = _normalize_oss_endpoint(endpoint)
    clean_key = key.lstrip('/')
    date_hdr = formatdate(timeval=None, localtime=False, usegmt=True)
    canonical = f'/{bucket}/{clean_key}'
    string_to_sign = f'DELETE\n\n\n{date_hdr}\n{canonical}'
    signature = _oss_sign(secret_key, string_to_sign)
    quoted_key = urllib.parse.quote(clean_key, safe='/')
    url = f'https://{bucket}.{ep}/{quoted_key}'
    req = urllib.request.Request(
        url,
        method='DELETE',
        headers={
            'Date': date_hdr,
            'Authorization': f'OSS {access_key}:{signature}',
            'User-Agent': USER_AGENT,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status not in (200, 204, 404):
                raise RuntimeError(f'OSS 删除返回异常状态 HTTP {resp.status}')
    except urllib.error.HTTPError as err:
        if err.code == 404:
            return
        raise
