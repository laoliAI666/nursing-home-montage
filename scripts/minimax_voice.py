"""MiniMax mainland Speech API client for cloning and MP3 synthesis."""
import http.client
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
import wave

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

API = 'https://api.minimax.cn/v1/'
MODELS = ('speech-2.8-hd', 'speech-2.8-turbo')


class Rejected(RuntimeError):
    """The provider explicitly declined the operation."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(action, key, payload, content_type='application/json'):
    if not key:
        raise ValueError('请在语音设置保存 MiniMax API Key。')
    from api_limiter import backoff_delay
    body = json.dumps(payload, ensure_ascii=False).encode() if isinstance(payload, dict) else payload
    req = urllib.request.Request(API + action, data=body, method='POST',
                                 headers={'Content-Type': content_type, 'Authorization': 'Bearer ' + key})
    result = None
    transient_retries = 0
    rate_retries = 0
    max_rate_retries = 4
    total_backoff = 0.0
    max_backoff_budget = 60.0
    while True:
        try:
            with urllib.request.build_opener(NoRedirect()).open(req, timeout=90) as response:
                result = json.loads(response.read(32_000_000))
            break
        except urllib.error.HTTPError as error:
            code = error.code
            retry_after = error.headers.get('Retry-After') if error.headers else None
            error.close()
            if code == 429:
                if rate_retries < max_rate_retries and total_backoff < max_backoff_budget:
                    delay = min(backoff_delay(rate_retries, retry_after=retry_after, base=3.0, cap=25.0),
                                max(0.5, max_backoff_budget - total_backoff))
                    rate_retries += 1
                    total_backoff += delay
                    time.sleep(delay)
                    continue
                raise RuntimeError('MiniMax 触发限流（HTTP 429），退避重试后仍未恢复，请稍后重试。') from None
            if code in (400, 401, 403, 422):
                raise Rejected(f'MiniMax 拒绝了请求（HTTP {code}）。') from None
            if transient_retries < 2 and code in (408, 500, 502, 503, 504):
                transient_retries += 1
                time.sleep(1 + 2 * (transient_retries - 1))
                continue
            raise RuntimeError(f'MiniMax 请求中断（HTTP {code}）。') from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            if transient_retries < 2:
                transient_retries += 1
                time.sleep(1 + 2 * (transient_retries - 1))
                continue
            raise RuntimeError('MiniMax 请求连接超时或中断。') from None
    metadata = result.get('base_resp', {})
    code = metadata.get('status_code')
    if type(code) is not int:
        raise RuntimeError('MiniMax 返回了无法确认的响应。')
    if code:
        raise Rejected(f'MiniMax 拒绝了请求（代码 {code}）。')
    return result


def upload(sample, key):
    with wave.open(str(sample)) as wav:
        seconds = wav.getnframes() / wav.getframerate()
    if not 10 <= seconds <= 300:
        raise ValueError('MiniMax 复刻需要 10 秒至 5 分钟的录音。')
    fence = uuid.uuid4().hex
    lead = (
        f'--{fence}\r\nContent-Disposition: form-data; name="purpose"\r\n\r\nvoice_clone\r\n'
        f'--{fence}\r\nContent-Disposition: form-data; name="file"; filename="sample.wav"\r\n'
        'Content-Type: audio/wav\r\n\r\n'
    ).encode()
    body = lead + sample.read_bytes() + f'\r\n--{fence}--\r\n'.encode()
    result = request('files/upload', key, body, f'multipart/form-data; boundary={fence}')
    file_id = result.get('file', {}).get('file_id')
    if not re.fullmatch(r'[0-9]+', str(file_id or '')):
        raise RuntimeError('MiniMax 未返回可用的录音文件 ID。')
    return int(file_id)


def clone(file_id, voice_id, key):
    result = request('voice_clone', key, {'file_id': file_id, 'voice_id': voice_id})
    if result.get('input_sensitive'):
        raise Rejected('MiniMax 未接受这段录音，请更换录音。')
    return result


import threading as _threading
_LAST_WORD_TIMESTAMPS = _threading.local()


def pop_last_word_timestamps():
    val = getattr(_LAST_WORD_TIMESTAMPS, 'value', None)
    _LAST_WORD_TIMESTAMPS.value = None
    return val


def _parse_minimax_subtitles(raw_items):
    """Normalize MiniMax word/sentence subtitle items into [{word, start, end}] (seconds)."""
    if not isinstance(raw_items, list) or not raw_items:
        return None
    words = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        sub_words = item.get('words')
        if isinstance(sub_words, list) and sub_words:
            for w in sub_words:
                if not isinstance(w, dict):
                    continue
                tok = str(w.get('text') or w.get('word') or '').strip()
                if not tok:
                    continue
                st = float(w.get('time_begin', w.get('start_time', w.get('start', 0.0))))
                ed = float(w.get('time_end', w.get('end_time', w.get('end', st))))
                if 'time_begin' in w or 'start_time' in w or st > 20.0 or ed > 20.0:
                    st /= 1000.0
                    ed /= 1000.0
                words.append({'word': tok, 'start': round(st, 4), 'end': round(max(st + 0.01, ed), 4)})
            continue
        tok = str(item.get('text') or item.get('word') or '').strip()
        if not tok:
            continue
        st = float(item.get('time_begin', item.get('start_time', item.get('start', 0.0))))
        ed = float(item.get('time_end', item.get('end_time', item.get('end', st))))
        if 'time_begin' in item or 'start_time' in item or st > 20.0 or ed > 20.0:
            st /= 1000.0
            ed /= 1000.0
        # Split multi-character sentence intervals uniformly only if short; long coarse blocks defer to ASR.
        if len(tok) <= 12:
            dur = max(0.02, ed - st)
            chars = list(tok)
            for ci, ch in enumerate(chars):
                words.append({
                    'word': ch,
                    'start': round(st + dur * ci / len(chars), 4),
                    'end': round(st + dur * (ci + 1) / len(chars), 4),
                })
        else:
            return None
    return words or None


def _fetch_minimax_subtitle_file(url):
    if not isinstance(url, str) or not url.startswith('https://'):
        return None
    try:
        opener = urllib.request.build_opener(NoRedirect())
        req = urllib.request.Request(url, method='GET')
        with opener.open(req, timeout=15) as resp:
            raw = resp.read(4_000_000)
        parsed = json.loads(raw.decode('utf-8'))
        if isinstance(parsed, list):
            return _parse_minimax_subtitles(parsed)
        if isinstance(parsed, dict):
            for k in ('subtitles', 'words', 'sentences'):
                if isinstance(parsed.get(k), list):
                    return _parse_minimax_subtitles(parsed[k])
    except Exception:
        return None
    return None


def synthesize(text, voice_id, model, speech_rate, key, rules=None, dialect=None, *, enable_timestamps=False, return_timestamps=False):
    if model not in MODELS:
        raise ValueError('请选择受支持的 MiniMax 语音模型。')
    speed = max(0.5, min(2.0, 1 + speech_rate / 100))
    payload = {'model': model, 'text': text, 'stream': False, 'output_format': 'hex',
               'voice_setting': {'voice_id': voice_id, 'speed': speed, 'vol': 1, 'pitch': 0},
               'audio_setting': {'format': 'mp3', 'sample_rate': 32000, 'bitrate': 128000, 'channel': 1}}
    import os
    _LAST_WORD_TIMESTAMPS.value = None
    want_ts = (
        os.environ.get('MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS') != '1'
        and (bool(enable_timestamps or return_timestamps) or getattr(request, '__module__', '') == __name__)
    )
    if want_ts:
        payload['subtitle_enable'] = True
    if dialect:
        from voice_dialects import minimax_language_boost
        boost = minimax_language_boost(dialect, model)
        if boost:
            payload['language_boost'] = boost
    if rules and rules.get('tone'):
        payload['pronunciation_dict'] = {'tone': rules['tone']}
    try:
        response = request('t2a_v2', key, payload)
    except Exception:
        if payload.pop('subtitle_enable', None):
            response = request('t2a_v2', key, payload)
        else:
            raise
    try:
        data = bytes.fromhex(response['data']['audio'])
    except (KeyError, TypeError, ValueError):
        raise RuntimeError('MiniMax 未返回有效的 MP3 音频。') from None
    if not data:
        raise RuntimeError('MiniMax 返回了空音频。')
    word_timestamps = None
    resp_data = response.get('data') or {}
    if isinstance(resp_data.get('subtitles'), list):
        word_timestamps = _parse_minimax_subtitles(resp_data['subtitles'])
    elif resp_data.get('subtitle_file'):
        word_timestamps = _fetch_minimax_subtitle_file(resp_data['subtitle_file'])
    _LAST_WORD_TIMESTAMPS.value = word_timestamps
    if return_timestamps:
        return data, payload, response.get('trace_id'), word_timestamps
    return data, payload, response.get('trace_id')
