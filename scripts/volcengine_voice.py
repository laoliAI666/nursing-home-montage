"""Volcengine Doubao Seed-TTS 3.0 (and 2.0 model helpers) HTTP streaming synthesis & cloning client."""
import base64
import http.client
import json
from pathlib import Path
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

MODEL_3_0 = 'doubao-seed-tts-3.0'
MODEL_2_0 = 'seed-tts-2.0'
MODELS = (MODEL_3_0, MODEL_2_0)
DEFAULT_MODEL = MODEL_3_0
LEGACY_MODEL = MODEL_2_0

V2_CLONE_BASE = 'https://openspeech.bytedance.com/api/v3/tts/'
V3_CLONE_BASE = 'https://voice.cn-beijing.volces.com/api/v3/tts/'
V2_TTS_ENDPOINT = 'https://openspeech.bytedance.com/api/v3/tts/unidirectional'
V3_TTS_ENDPOINT_TEMPLATE = 'https://voice.cn-beijing.volces.com/api/v3/text-to-speech/{voice_id}/streaming'

_PRESET_PREFIX_RE = re.compile(
    r'^(?:BV|[a-z]{2}_|multi_|(?:s|icl|mix|dit|wvae|moon|mercury|venus|earth|mars|jupiter|saturn|uranus|neptune|pluto|umm)_)',
    re.I,
)
_PRESET_SUFFIX_RE = re.compile(r'_(?:bigtts|bigtts_cc|tob|cs_tob|streaming)$', re.I)


class Rejected(RuntimeError):
    """A definitive provider rejection that should not be retried blindly."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def model_id(value):
    if value not in MODELS:
        raise ValueError('请选择受支持的火山语音模型。')
    return value


def is_v3(model):
    return model == MODEL_3_0


def person_model(person, cfg=None):
    """Resolve effective Volcengine model for a person, keeping legacy bound people on 2.0."""
    explicit = (person or {}).get('volcengine_model')
    if explicit:
        return model_id(explicit)
    if (person or {}).get('speaker') and ((person or {}).get('voice_provider') or 'volcengine') == 'volcengine':
        return LEGACY_MODEL
    configured = ((cfg or {}).get('settings') or {}).get('volcengine_model')
    if configured in MODELS:
        return configured
    return DEFAULT_MODEL


def clone_base_url(model):
    return V3_CLONE_BASE if is_v3(model) else V2_CLONE_BASE


def effective_voice_id(speaker, custom_speaker_id=None):
    raw = str(speaker or '').strip()
    if raw == 'custom_speaker_id':
        custom = str(custom_speaker_id or '').strip()
        if not custom:
            raise ValueError('缺少火山自定义音色 ID。')
        return custom
    if not raw:
        raise ValueError('缺少火山音色 ID。')
    return raw


def speech_rate_to_speed(speech_rate):
    try:
        rate = float(speech_rate or 0)
    except (TypeError, ValueError):
        rate = 0.0
    return round(max(0.5, min(2.0, 1.0 + rate / 100.0)), 3)


def is_cloned_voice_id(voice_id):
    vid = str(voice_id or '').strip()
    if not vid:
        return False
    if vid.startswith('S_'):
        return True
    if _PRESET_SUFFIX_RE.search(vid):
        return False
    if _PRESET_PREFIX_RE.match(vid):
        return False
    return True


def _retry_delay(attempt, retry_after=None):
    if retry_after is not None:
        try:
            sec = float(str(retry_after).strip())
            if sec > 0:
                return max(1.0, min(30.0, sec))
        except (TypeError, ValueError):
            pass
    return min(20.0, 2.0 ** (attempt + 1)) + random.uniform(0.1, 0.8)


def _sanitize_error_text(text, key):
    cleaned = str(text or '')
    if key:
        cleaned = cleaned.replace(key, '[REDACTED]')
    return cleaned.strip()[:260]


def _extract_error_info(raw):
    try:
        text = raw.decode('utf-8', errors='replace') if isinstance(raw, (bytes, bytearray)) else str(raw or '')
    except Exception:
        return '', '', ''
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            err = obj.get('error') if isinstance(obj.get('error'), dict) else obj
            code = str(err.get('code') or '').strip()
            err_type = str(err.get('type') or '').strip()
            msg = str(err.get('message') or '').strip()
            if code or msg or err_type:
                return err_type, code, msg
    return '', '', text.strip()[:200]


def _friendly_http_error(http_code, err_type, code, message):
    suffix = f'（{code}）' if code else ''
    if http_code == 401 or err_type == 'authentication_error':
        return f'火山语音 3.0 鉴权失败（HTTP 401{suffix}），请检查 API Key。'
    if http_code == 402 or code == 'insufficient_credits':
        return f'火山语音 3.0 账户余额不足（HTTP 402{suffix}），请先充值后再试。'
    if http_code == 403 or err_type == 'authorization_error':
        return f'火山语音 3.0 权限不足（HTTP 403{suffix}），请确认已在火山控制台开通「豆包语音合成模型 3.0」且拥有该音色权限。'
    if http_code == 404 or err_type == 'not_found':
        return f'火山语音 3.0 未找到该音色或模型（HTTP 404{suffix}），请确认音色已在 3.0 完成复刻。'
    detail = f'：{message[:120]}' if message else ''
    return f'火山语音 3.0 拒绝请求（HTTP {http_code}{suffix}）{detail}。'


import threading as _threading
_LAST_WORD_TIMESTAMPS = _threading.local()


def pop_last_word_timestamps():
    val = getattr(_LAST_WORD_TIMESTAMPS, 'value', None)
    _LAST_WORD_TIMESTAMPS.value = None
    return val


def _extract_word_timestamps_from_v3_event(obj):
    """Extract normalized word timestamps (seconds) from Seed-TTS 3.0 subtitle/timestamp stream frames."""
    items = []
    candidates = []
    for key in ('words', 'timestamps', 'subtitles'):
        val = obj.get(key)
        if isinstance(val, list):
            candidates.extend(val)
    for container_key in ('sentence', 'subtitle', 'timestamp', 'alignment'):
        cont = obj.get(container_key)
        if isinstance(cont, dict):
            if isinstance(cont.get('words'), list):
                candidates.extend(cont['words'])
            elif isinstance(cont.get('characters'), list) and isinstance(cont.get('character_start_times_seconds'), list):
                chars = cont['characters']
                starts = cont['character_start_times_seconds']
                ends = cont.get('character_end_times_seconds') or starts
                for ch, st, ed in zip(chars, starts, ends):
                    tok = str(ch or '').strip()
                    if tok:
                        s_val = float(st)
                        e_val = max(s_val + 0.01, float(ed))
                        items.append({'word': tok, 'start': round(s_val, 4), 'end': round(e_val, 4)})
        elif isinstance(cont, list):
            candidates.extend(cont)
    for w in candidates:
        if not isinstance(w, dict):
            continue
        tok = str(w.get('word') or w.get('text') or w.get('char') or '').strip()
        if not tok:
            continue
        raw_start = w.get('start_time', w.get('begin_time', w.get('start')))
        raw_end = w.get('end_time', w.get('end'))
        if raw_start is None:
            continue
        st = float(raw_start)
        ed = float(raw_end) if raw_end is not None else st
        # Heuristic: integer or > 300 values with ms field names are milliseconds.
        is_ms = ('begin_time' in w or 'start_time' in w) and (st > 20.0 or ed > 20.0 or isinstance(raw_start, int))
        if is_ms:
            st /= 1000.0
            ed /= 1000.0
        ed = max(st + 0.01, ed)
        items.append({'word': tok, 'start': round(st, 4), 'end': round(ed, 4)})
    return items


def parse_v3_stream(raw, *, return_timestamps=False):
    """Parse JSONL streaming response from Seed-TTS 3.0 HTTP unidirectional endpoint."""
    chunks = []
    errors = []
    words = []
    session_id = None
    for line in raw.decode('utf-8', errors='strict').splitlines():
        line = line.strip()
        if not line:
            continue
        obj = json.loads(line)
        if not isinstance(obj, dict):
            continue
        event = obj.get('event')
        if event == 'ready':
            if isinstance(obj.get('session_id'), str) and obj['session_id']:
                session_id = obj['session_id']
        elif event == 'audio':
            chunk = obj.get('audio')
            if isinstance(chunk, str) and chunk:
                chunks.append(base64.b64decode(chunk, validate=True))
            if return_timestamps:
                words.extend(_extract_word_timestamps_from_v3_event(obj))
        elif event == 'error':
            err = obj.get('error') if isinstance(obj.get('error'), dict) else {}
            errors.append({
                'type': err.get('type'),
                'code': err.get('code'),
                'message': err.get('message'),
                'request_id': err.get('request_id'),
            })
        elif event == 'final':
            if return_timestamps:
                words.extend(_extract_word_timestamps_from_v3_event(obj))
            continue
        elif return_timestamps:
            words.extend(_extract_word_timestamps_from_v3_event(obj))
    if errors:
        first = errors[0]
        code = str(first.get('code') or '').strip()
        msg = str(first.get('message') or '').strip()
        suffix = f'（{code}）' if code else ''
        detail = f'：{msg[:140]}' if msg else ''
        raise RuntimeError(f'火山语音 3.0 合成失败{suffix}{detail}。')
    if not chunks:
        raise RuntimeError('火山语音 3.0 未返回有效音频数据。')
    if return_timestamps:
        return b''.join(chunks), session_id, (words or None)
    return b''.join(chunks), session_id


def synthesize_v3(
    text,
    speaker,
    speech_rate,
    key,
    *,
    custom_speaker_id=None,
    dialect=None,
    pronunciation_dict=None,
    sample_rate=24000,
    bit_rate=160000,
    timeout=60,
    enable_timestamps=False,
    return_timestamps=False,
):
    """Synthesize MP3 audio via Volcengine Doubao Seed-TTS 3.0 HTTP streaming API."""
    if not key:
        raise ValueError('请先在工作台设置保存火山语音 API Key。')
    from voice_dialects import volcengine_dialect_instruction, volcengine_language_code

    voice_id = effective_voice_id(speaker, custom_speaker_id)
    language_code = volcengine_language_code(dialect, MODEL_3_0)
    instruction = volcengine_dialect_instruction(dialect, MODEL_3_0)

    voice_settings = {'speed': speech_rate_to_speed(speech_rate)}
    if is_cloned_voice_id(voice_id):
        voice_settings['similarity_boost'] = True
    if instruction:
        voice_settings['instructions'] = [instruction]
        voice_settings['dialect_boost'] = True

    payload = {
        'text': text,
        'model_id': MODEL_3_0,
        'language_code': language_code,
        'output_format': {
            'format': 'mp3',
            'sample_rate': int(sample_rate or 24000),
            'bit_rate': int(bit_rate or 160000),
        },
        'voice_settings': voice_settings,
        'enable_inline_tag': False,
    }
    import os
    _LAST_WORD_TIMESTAMPS.value = None
    want_ts = (
        os.environ.get('MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS') != '1'
        and (bool(enable_timestamps or return_timestamps) or getattr(urllib.request.build_opener, '__module__', '') == 'urllib.request')
    )
    if want_ts:
        payload['enable_timestamp'] = True
    tones = (pronunciation_dict or {}).get('tone') if isinstance(pronunciation_dict, dict) else None
    if tones:
        payload['pronunciation_dictionary'] = {'tone': list(tones)}

    endpoint = V3_TTS_ENDPOINT_TEMPLATE.format(voice_id=urllib.parse.quote(voice_id, safe=''))
    opener = urllib.request.build_opener(NoRedirect())

    max_rate_attempts = 4
    transient_retries = 0
    rate_attempts = 0
    dropped_ts_flag = False
    while True:
        body_bytes = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        req_id = str(uuid.uuid4())
        req = urllib.request.Request(
            endpoint,
            data=body_bytes,
            method='POST',
            headers={
                'Content-Type': 'application/json',
                'X-Api-Key': key,
                'X-Request-Id': req_id,
            },
        )
        try:
            with opener.open(req, timeout=timeout) as response:
                raw = response.read(32_000_000)
                logid = response.headers.get('X-Tt-Logid') or ''
            audio, session_id, words = parse_v3_stream(raw, return_timestamps=True)
            _LAST_WORD_TIMESTAMPS.value = words
            if return_timestamps:
                return audio, payload, (logid or session_id or req_id), words
            return audio, payload, (logid or session_id or req_id)
        except urllib.error.HTTPError as exc:
            http_code = exc.code
            retry_after = exc.headers.get('Retry-After') if exc.headers else None
            err_body = b''
            try:
                err_body = exc.read(65536)
            except Exception:
                pass
            finally:
                exc.close()
            if http_code in (400, 422) and payload.get('enable_timestamp') and not dropped_ts_flag:
                payload.pop('enable_timestamp', None)
                dropped_ts_flag = True
                continue
            if http_code == 429:
                if rate_attempts < max_rate_attempts:
                    time.sleep(_retry_delay(rate_attempts, retry_after))
                    rate_attempts += 1
                    continue
                raise RuntimeError('火山语音 3.0 触发限流（HTTP 429），重试后仍未恢复，请稍后重试。') from None
            if http_code in (408, 500, 502, 503, 504) and transient_retries < 2:
                time.sleep(1 + 2 * transient_retries)
                transient_retries += 1
                continue
            err_type, err_code, err_msg = _extract_error_info(err_body)
            err_msg = _sanitize_error_text(err_msg, key)
            if http_code in (400, 401, 402, 403, 404, 422):
                raise Rejected(_friendly_http_error(http_code, err_type, err_code, err_msg)) from None
            raise RuntimeError(f'火山语音 3.0 请求失败（HTTP {http_code}）：{err_msg}') from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            if transient_retries < 2:
                time.sleep(1 + 2 * transient_retries)
                transient_retries += 1
                continue
            raise RuntimeError('火山语音 3.0 连接超时或中断：' + _sanitize_error_text(str(exc), key)) from None
