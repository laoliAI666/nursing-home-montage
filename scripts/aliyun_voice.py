"""Beijing Aliyun Model Studio voice enrollment and non-streaming TTS."""
import base64
import http.client
import json
import math
import random
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave

MODELS = ('qwen-audio-3.1-tts-plus', 'cosyvoice-v3.5-flash')
DEFAULT_MODEL = MODELS[0]
CONNECT_FALLBACK_TIMEOUT = 10.0


def _create_fast_connection(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """Prefer IPv4 over IPv6 and cap per-address connect timeout to avoid 55-75s blackhole stalls."""
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    if not infos:
        raise OSError('getaddrinfo returns an empty list')
    ordered = sorted(infos, key=lambda item: 0 if item[0] == socket.AF_INET else 1)
    deadline = None
    if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT and timeout is not None:
        deadline = time.monotonic() + float(timeout)
    last_err = None
    for idx, (af, socktype, proto, _, sa) in enumerate(ordered):
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            remaining = None if deadline is None else max(0.5, deadline - time.monotonic())
            if len(ordered) > 1 and idx < len(ordered) - 1:
                step_timeout = CONNECT_FALLBACK_TIMEOUT if remaining is None else min(remaining, CONNECT_FALLBACK_TIMEOUT)
                sock.settimeout(step_timeout)
            elif remaining is not None:
                sock.settimeout(remaining)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            if deadline is not None:
                sock.settimeout(max(1.0, deadline - time.monotonic()))
            elif timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                sock.close()
    if last_err is not None:
        raise last_err
    raise OSError('Unable to connect to remote host')


class _FastHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        sock = _create_fast_connection((self.host, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            server_hostname = self._tunnel_host
        else:
            server_hostname = self.host
        self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)


class _FastHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_FastHTTPSConnection, req, context=self._context)


class Rejected(RuntimeError):
    """A definitive provider rejection, safe to retry after correction."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        return None


def workspace_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9-]{0,62}', value.strip()):
        raise ValueError('请填写阿里百炼北京区的业务空间 ID。')
    return value.strip().lower()


def model_id(value):
    if value not in MODELS:
        raise ValueError('请选择受支持的阿里百炼语音模型。')
    return value


def _retry_delay(attempt, retry_after=None):
    """Exponential backoff with jitter for HTTP 429 / throttling, respecting Retry-After header."""
    if retry_after is not None:
        try:
            sec = float(str(retry_after).strip())
            if sec > 0:
                return max(1.0, min(30.0, sec))
        except (TypeError, ValueError):
            pass
    return min(20.0, 2.0 ** (attempt + 1)) + random.uniform(0.1, 0.8)


def _is_throttling_code(code):
    low = str(code or '').strip().lower()
    return any(tok in low for tok in ('throttl', 'ratequota', 'toomanyrequests', 'ratelimit', 'limitexceeded'))


def request(action, workspace, key, payload):
    host = workspace_id(workspace) + '.cn-beijing.maas.aliyuncs.com'
    if not key:
        raise ValueError('请先保存阿里百炼 API Key。')
    req = urllib.request.Request(
        f'https://{host}/api/v1/services/audio/tts/{action}',
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'},
    )
    result = None
    max_attempts = 5
    transient_retries = 0
    for attempt in range(max_attempts):
        try:
            with urllib.request.build_opener(NoRedirect(), _FastHTTPSHandler()).open(req, timeout=55) as response:
                result = json.loads(response.read(2_000_000))
        except urllib.error.HTTPError as error:
            code = error.code
            retry_after = error.headers.get('Retry-After') if error.headers else None
            error.close()
            if code in (400, 401, 403, 404, 422):
                raise Rejected(f'阿里百炼拒绝请求（HTTP {code}）。请检查业务空间、API Key、额度和音色。') from None
            if code == 429:
                if attempt < max_attempts - 1:
                    time.sleep(_retry_delay(attempt, retry_after))
                    continue
                raise RuntimeError('阿里百炼触发限流（HTTP 429），退避重试后仍未恢复，请稍后重试。') from None
            if transient_retries < 2 and code in (408, 500, 502, 503, 504):
                transient_retries += 1
                time.sleep(1 + 2 * (transient_retries - 1))
                continue
            raise RuntimeError(f'阿里百炼请求中断（HTTP {code}）。') from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            if transient_retries < 2:
                transient_retries += 1
                time.sleep(1 + 2 * (transient_retries - 1))
                continue
            raise RuntimeError('阿里百炼请求连接超时或中断。') from None

        if isinstance(result, dict) and isinstance(result.get('output'), dict):
            return result
        err_code = result.get('code') if isinstance(result, dict) else None
        if _is_throttling_code(err_code):
            if attempt < max_attempts - 1:
                time.sleep(_retry_delay(attempt))
                continue
            raise RuntimeError(f'阿里百炼触发限流（{err_code}），退避重试后仍未恢复，请稍后重试。')
        if isinstance(err_code, str) and re.fullmatch(r'[A-Za-z0-9._-]{1,64}', err_code):
            raise Rejected(f'阿里百炼拒绝请求（{err_code}）。')
        raise RuntimeError('阿里百炼返回了无法确认的结果。')
    raise RuntimeError('阿里百炼请求重试耗尽，未获得有效响应。')


def enrollment(workspace, key, action, **fields):
    return request('customization', workspace, key, {
        'model': 'voice-enrollment', 'input': {'action': action, **fields}
    })['output']


def sample_audio(sample):
    with wave.open(str(sample)) as wav:
        if not 5 <= wav.getnframes() / wav.getframerate() <= 60 or wav.getsampwidth() != 2 or wav.getframerate() < 16000:
            raise ValueError('阿里百炼复刻需要 5–60 秒录音，建议使用 10–20 秒清晰单人朗读。')
    return 'data:audio/wav;base64,' + base64.b64encode(sample.read_bytes()).decode('ascii')


def create(workspace, key, model, prefix, audio):
    result = enrollment(
        workspace, key, 'create_voice',
        target_model=model_id(model), prefix=prefix, audio=audio, language_hints=['zh'],
    )
    voice = result.get('voice_id')
    if not isinstance(voice, str) or not voice:
        raise RuntimeError('阿里百炼未返回音色 ID。')
    return voice


def find_voice(workspace, key, model, prefix):
    result = enrollment(workspace, key, 'list_voice', prefix=prefix, page_size=10, page_index=0)
    voices = [voice['voice_id'] for voice in result.get('voice_list', [])
              if voice.get('target_model') == model and isinstance(voice.get('voice_id'), str)
              and f'-{prefix}-' in voice['voice_id']]
    return voices[0] if len(voices) == 1 else None


def download_audio(url):
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme not in ('http', 'https') or not parts.hostname
            or parts.netloc != parts.hostname
            or not re.fullmatch(r'[a-z0-9-]+\.oss-cn-beijing\.aliyuncs\.com', parts.hostname)):
        raise RuntimeError('阿里百炼返回了非北京 OSS 的音频地址。')
    data = b''
    transient_retries = 0
    for attempt in range(5):
        try:
            with urllib.request.build_opener(NoRedirect(), _FastHTTPSHandler()).open(parts._replace(scheme='https').geturl(), timeout=50) as response:
                data = response.read(32_000_001)
            break
        except urllib.error.HTTPError as error:
            code = error.code
            retry_after = error.headers.get('Retry-After') if error.headers else None
            error.close()
            if code == 429 and attempt < 4:
                time.sleep(_retry_delay(attempt, retry_after))
                continue
            if transient_retries < 2 and code in (408, 500, 502, 503, 504):
                transient_retries += 1
                time.sleep(1 + 2 * (transient_retries - 1))
                continue
            raise RuntimeError(f'阿里百炼音频下载失败（HTTP {code}）。') from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            if transient_retries < 2:
                transient_retries += 1
                time.sleep(1 + 2 * (transient_retries - 1))
                continue
            raise RuntimeError('阿里百炼音频下载超时或中断。') from None
    if (len(data) > 32_000_000 or len(data) < 3
            or not (data.startswith(b'ID3') or data[0] == 255 and data[1] & 224 == 224)):
        raise RuntimeError('阿里百炼没有返回有效的 MP3。')
    return data


import subprocess
import tempfile
from pathlib import Path


def _net_len(text):
    return len(re.findall(r'[\u3400-\u9fffA-Za-z0-9]', str(text or '')))


def normalize_tts_text(text):
    """Strip hard newlines that trigger prosody/timbre resets in Qwen-Audio TTS."""
    lines = [re.sub(r'[ \t]+', ' ', s).strip() for s in re.split(r'[\r\n]+', str(text or '')) if s.strip()]
    if not lines:
        return ''
    out = lines[0]
    for piece in lines[1:]:
        sep = '' if re.search(r'[，,；;：:。！？!?、]$', out) else '，'
        out = out + sep + piece
    return out


def split_tts_chunks(text, max_chars=48, *, dialect=None):
    """Split long scripts at sentence boundaries into short speaker-anchored segments.

    In dialect mode, keep each sentence in its own short chunk (~15-32 chars) so every sentence
    re-anchors language_hints cleanly and avoids long-range Mandarin drift or skipped clauses.
    """
    cleaned = normalize_tts_text(text)
    if not cleaned:
        return []
    is_dialect = bool(str(dialect or '').strip())
    eff_max = 32 if is_dialect else max_chars
    single_limit = 34 if is_dialect else 62
    clause_limit = 32 if is_dialect else 52
    if _net_len(cleaned) <= eff_max and (not is_dialect or len(re.findall(r'[。！？!?；;]', cleaned)) <= 1):
        return [cleaned]
    raw_sentences = [s.strip() for s in re.split(r'(?<=[。！？!?；;])', cleaned) if s.strip()]
    units = []
    for sent in raw_sentences:
        if _net_len(sent) <= single_limit:
            units.append(sent)
            continue
        clauses = [c.strip() for c in re.split(r'(?<=[，,：:])', sent) if c.strip()]
        buf = ''
        for cl in clauses:
            if buf and _net_len(buf) + _net_len(cl) > clause_limit:
                units.append(buf)
                buf = cl
            else:
                buf += cl
        if buf:
            units.append(buf)
    if is_dialect:
        chunks = []
        for unit in units:
            if chunks and _net_len(unit) < 7 and _net_len(chunks[-1]) + _net_len(unit) <= single_limit:
                chunks[-1] += unit
            else:
                chunks.append(unit)
        return chunks
    chunks = []
    cur = ''
    for unit in units:
        if cur and _net_len(cur) + _net_len(unit) > eff_max:
            chunks.append(cur)
            cur = unit
        else:
            cur += unit
    if cur:
        if chunks and _net_len(cur) < 8 and _net_len(chunks[-1]) + _net_len(cur) <= 64:
            chunks[-1] += cur
        else:
            chunks.append(cur)
    return chunks


_MANDARIN_DRIFT_DIALECTS = frozenset({'changsha', 'chongqing', 'shaanxi'})


def _load_chunk_whisper_model():
    """Prefer local cached faster-whisper base (~0.55s/chunk), falling back to local medium; return None if unavailable."""
    try:
        from faster_whisper import WhisperModel
    except Exception:
        return None
    try:
        return (WhisperModel('base', device='cpu', compute_type='int8', cpu_threads=6, local_files_only=True), 'base')
    except Exception:
        pass
    cache = Path.home() / '.cache/watch/models/medium'
    model_path = str(cache) if cache.exists() else 'medium'
    try:
        return (WhisperModel(model_path, device='cpu', compute_type='int8', cpu_threads=6, local_files_only=True), 'medium')
    except Exception:
        return None


def _clean_zh_alnum(text):
    """Lightweight Chinese/alnum normalization matching spoken_characters for chunk integrity checks."""
    try:
        from workflow import clean as wf_clean
        return wf_clean(text)
    except Exception:
        return ''.join(re.findall(r'[\u3400-\u9fffA-Za-z0-9]', str(text or ''))).lower()


def _phonemes_zh(text):
    try:
        from workflow import phonemes as wf_phonemes
        return wf_phonemes(text)
    except Exception:
        return list(_clean_zh_alnum(text))


def _inspect_chunk_audio(model_entry, audio_bytes, expected_text, dialect):
    """Run fast offline Whisper (beam_size=1, no word timestamps) on one chunk to catch skipped clauses or Mandarin drift."""
    import difflib
    if isinstance(model_entry, tuple) and len(model_entry) == 2:
        model, model_size = model_entry
    else:
        model, model_size = model_entry, 'base'
    try:
        from opencc import OpenCC
        cc = OpenCC('t2s')
    except Exception:
        cc = None
    with tempfile.TemporaryDirectory(prefix='aliyun-chunk-qc-') as tmp:
        mp3_path = Path(tmp) / 'chunk.mp3'
        mp3_path.write_bytes(audio_bytes)
        parts, _ = model.transcribe(
            str(mp3_path), language='zh', beam_size=1, word_timestamps=False, vad_filter=False
        )
        rows = list(parts)
    rec_parts = [cc.convert(seg.text) if cc else seg.text for seg in rows]
    recognized = ''.join(rec_parts)
    exp_clean = _clean_zh_alnum(expected_text)
    act_clean = _clean_zh_alnum(recognized)
    len_exp = len(exp_clean)
    len_act = len(act_clean)
    len_ratio = (len_act / len_exp) if len_exp else 1.0
    char_ratio = difflib.SequenceMatcher(None, exp_clean, act_clean, autojunk=False).ratio() if (len_exp and len_act) else 0.0
    exp_ph = _phonemes_zh(expected_text)
    act_ph = _phonemes_zh(recognized)
    ph_ratio = difflib.SequenceMatcher(None, exp_ph, act_ph, autojunk=False).ratio() if (exp_ph and act_ph) else 0.0
    logprobs = [float(seg.avg_logprob) for seg in rows if getattr(seg, 'avg_logprob', None) is not None]
    avg_prob = math.exp(sum(logprobs) / len(logprobs)) if logprobs else 0.0

    issue = ''
    if len_exp >= 6 and len_act == 0:
        issue = 'empty_recognition'
    elif len_exp >= 10 and (len_ratio < 0.78 or len_ratio > 1.25 or (len_exp - len_act) >= 5):
        issue = 'truncated_or_skipped'
    elif str(dialect or '').strip().lower() in _MANDARIN_DRIFT_DIALECTS and len_exp >= 14:
        if model_size == 'base':
            is_drift = (char_ratio >= 0.62 and ph_ratio >= 0.88 and avg_prob >= 0.68)
        else:
            is_drift = (char_ratio >= 0.84 and avg_prob >= 0.72)
        if is_drift:
            issue = 'mandarin_drift'
    return {
        'ok': not issue,
        'issue': issue,
        'model': model_size,
        'expectedLen': len_exp,
        'actualLen': len_act,
        'lenRatio': round(len_ratio, 3),
        'charRatio': round(char_ratio, 3),
        'phonemeRatio': round(ph_ratio, 3),
        'avgProb': round(avg_prob, 3),
    }


def _chunk_candidate_rank(qc, dialect):
    """Lower tuple is better: prefer complete length first, then stronger dialect (lower Mandarin char match)."""
    issue = qc.get('issue', '')
    severe = 1 if issue in ('empty_recognition', 'truncated_or_skipped') else 0
    drift = 1 if issue == 'mandarin_drift' else 0
    len_err = abs(1.0 - float(qc.get('lenRatio', 1.0)))
    if str(dialect or '').strip().lower() in _MANDARIN_DRIFT_DIALECTS:
        return (severe, drift, round(len_err, 2), float(qc.get('charRatio', 1.0)))
    return (severe, drift, round(len_err, 2), -float(qc.get('charRatio', 0.0)))


def _normalize_dashscope_sse_words(sentences_by_idx):
    """Merge DashScope SSE sentence.words lists into a monotonic list of {word, start, end} in seconds."""
    if not sentences_by_idx:
        return None
    merged = []
    offset_ms = 0.0
    last_end_ms = 0.0
    for idx in sorted(sentences_by_idx.keys()):
        raw_words = sentences_by_idx[idx] or []
        if not raw_words:
            continue
        first_begin = None
        for w in raw_words:
            if isinstance(w, dict) and w.get('begin_time') is not None:
                try:
                    first_begin = float(w['begin_time'])
                    break
                except (TypeError, ValueError):
                    pass
        if merged and first_begin is not None and first_begin + 1.0 < last_end_ms:
            offset_ms = last_end_ms
        sent_max_end = last_end_ms
        for w in raw_words:
            if not isinstance(w, dict):
                continue
            tok = str(w.get('text') or w.get('word') or '').strip()
            if not tok:
                continue
            try:
                bt = float(w.get('begin_time', 0.0)) + offset_ms
                et = float(w.get('end_time', bt + 40.0)) + offset_ms
            except (TypeError, ValueError):
                continue
            if et <= bt:
                et = bt + 20.0
            sent_max_end = max(sent_max_end, et)
            merged.append({
                'word': tok,
                'start': round(bt / 1000.0, 4),
                'end': round(et / 1000.0, 4),
            })
        last_end_ms = max(last_end_ms, sent_max_end)
    return merged or None


def request_sse_tts(workspace, key, payload, timeout=60):
    """Call DashScope SpeechSynthesizer over SSE with word_timestamp_enabled=True.

    Returns (audio_bytes, request_id, word_timestamps). Raises on transport/HTTP error
    so the caller can fall back cleanly to non-SSE synthesis.
    """
    host = workspace_id(workspace) + '.cn-beijing.maas.aliyuncs.com'
    if not key:
        raise ValueError('请先保存阿里百炼 API Key。')
    sse_payload = {
        **payload,
        'parameters': {**(payload.get('parameters') or {}), 'word_timestamp_enabled': True},
    }
    url = f'https://{host}/api/v1/services/audio/tts/SpeechSynthesizer'
    body = json.dumps(sse_payload, ensure_ascii=False).encode('utf-8')
    opener = urllib.request.build_opener(NoRedirect(), _FastHTTPSHandler())
    max_attempts = 4
    for attempt in range(max_attempts):
        req = urllib.request.Request(
            url,
            data=body,
            method='POST',
            headers={
                'Authorization': 'Bearer ' + key,
                'Content-Type': 'application/json',
                'X-DashScope-SSE': 'enable',
            },
        )
        audio_parts = []
        sentences_by_idx = {}
        fallback_url = None
        request_id = None
        try:
            with opener.open(req, timeout=timeout) as resp:
                for raw_line in resp:
                    line = raw_line.decode('utf-8', errors='replace').strip()
                    if not line.startswith('data:'):
                        continue
                    data_str = line[5:].strip()
                    if not data_str or data_str == '[DONE]':
                        continue
                    try:
                        obj = json.loads(data_str)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if obj.get('code') and str(obj.get('code')) not in ('200', '0', 'OK'):
                        if _is_throttling_code(obj.get('code')) and attempt < max_attempts - 1:
                            raise urllib.error.HTTPError(url, 429, 'Throttled', {}, None)
                        raise RuntimeError(f"SSE error {obj.get('code')}: {obj.get('message', '')}")
                    if obj.get('request_id'):
                        request_id = str(obj['request_id'])
                    out = obj.get('output') or {}
                    audio_obj = out.get('audio') or {}
                    b64 = audio_obj.get('data') or ''
                    if isinstance(b64, str) and b64:
                        audio_parts.append(base64.b64decode(b64))
                    if isinstance(audio_obj.get('url'), str) and audio_obj['url']:
                        fallback_url = audio_obj['url']
                    sent = out.get('sentence')
                    if isinstance(sent, dict) and isinstance(sent.get('words'), list) and sent['words']:
                        s_idx = int(sent.get('index', 0) or 0)
                        sentences_by_idx[s_idx] = sent['words']
            break
        except urllib.error.HTTPError as err:
            code = err.code
            retry_after = err.headers.get('Retry-After') if err.headers else None
            if hasattr(err, 'close'):
                err.close()
            if code == 429 and attempt < max_attempts - 1:
                time.sleep(_retry_delay(attempt, retry_after))
                continue
            raise
    audio_bytes = b''.join(audio_parts)
    if not audio_bytes and fallback_url:
        audio_bytes = download_audio(fallback_url)
    if not audio_bytes:
        raise RuntimeError('阿里百炼 SSE 未返回有效音频。')
    words = _normalize_dashscope_sse_words(sentences_by_idx)
    return audio_bytes, request_id, words


def _trim_pcm_s16le(raw_bytes, sample_rate=24000, *, threshold=64, pre_ms=85, post_ms=175, is_first=False, is_last=False, return_meta=False):
    """Trim only pure digital zero padding while keeping generous pre/post-roll so soft glides (e.g. '入' jap6) are never clipped."""
    import array
    import sys
    samples = array.array('h')
    samples.frombytes(raw_bytes)
    if sys.byteorder != 'little':
        samples.byteswap()
    n = len(samples)
    if n == 0:
        return (raw_bytes, 0.0, 0.0) if return_meta else raw_bytes
    first = 0
    while first < n and abs(samples[first]) <= threshold:
        first += 1
    if first >= n:
        dur = n / float(sample_rate)
        return (raw_bytes, 0.0, dur) if return_meta else raw_bytes
    last = n - 1
    while last > first and abs(samples[last]) <= threshold:
        last -= 1
    pre_samples = int(sample_rate * (0.04 if is_first else pre_ms / 1000.0))
    post_samples = int(sample_rate * (0.14 if is_last else post_ms / 1000.0))
    start_idx = max(0, first - pre_samples)
    end_idx = min(n, last + 1 + post_samples)
    trimmed = samples[start_idx:end_idx]
    need_tail = max(0, (last + 1 + post_samples) - n)
    if need_tail > 0 and not is_last:
        trimmed.extend([0] * need_tail)
    trimmed_len = len(trimmed)
    if sys.byteorder != 'little':
        trimmed.byteswap()
    out_bytes = trimmed.tobytes()
    if return_meta:
        return out_bytes, start_idx / float(sample_rate), trimmed_len / float(sample_rate)
    return out_bytes


def _concat_mp3_chunks(blobs, sample_rate=24000, *, chunk_words_list=None):
    if len(blobs) == 1:
        if chunk_words_list is not None:
            return blobs[0], (chunk_words_list[0] if chunk_words_list else None)
        return blobs[0]
    with tempfile.TemporaryDirectory(prefix='aliyun-tts-chunks-') as tmp:
        root = Path(tmp)
        pcm_parts = []
        total = len(blobs)
        can_merge_words = (
            isinstance(chunk_words_list, list)
            and len(chunk_words_list) == total
            and all(isinstance(w, list) and len(w) > 0 for w in chunk_words_list)
        )
        merged_words = [] if can_merge_words else None
        cursor_sec = 0.0
        for idx, blob in enumerate(blobs):
            mp3_path = root / f'chunk-{idx:03d}.mp3'
            pcm_path = root / f'chunk-{idx:03d}.pcm'
            mp3_path.write_bytes(blob)
            subprocess.run(
                ['ffmpeg', '-y', '-v', 'error', '-i', str(mp3_path), '-vn',
                 '-ar', str(sample_rate), '-ac', '1', '-f', 's16le', str(pcm_path)],
                check=True,
            )
            trimmed_pcm, trim_head_sec, trimmed_dur_sec = _trim_pcm_s16le(
                pcm_path.read_bytes(), sample_rate=sample_rate,
                is_first=(idx == 0), is_last=(idx == total - 1),
                return_meta=True,
            )
            pcm_parts.append(trimmed_pcm)
            if merged_words is not None:
                for w in chunk_words_list[idx]:
                    ws = max(0.0, float(w.get('start', 0.0)) - trim_head_sec)
                    we = max(ws + 0.01, float(w.get('end', ws + 0.05)) - trim_head_sec)
                    if trimmed_dur_sec > 0.02:
                        ws = min(ws, max(0.0, trimmed_dur_sec - 0.02))
                        we = min(we, trimmed_dur_sec)
                        if we <= ws:
                            we = min(trimmed_dur_sec, ws + 0.01)
                    merged_words.append({
                        'word': str(w.get('word') or w.get('text') or ''),
                        'start': round(cursor_sec + ws, 4),
                        'end': round(cursor_sec + we, 4),
                    })
            cursor_sec += trimmed_dur_sec
        merged_pcm = root / 'merged.pcm'
        merged_mp3 = root / 'merged.mp3'
        merged_pcm.write_bytes(b''.join(pcm_parts))
        subprocess.run(
            ['ffmpeg', '-y', '-v', 'error', '-f', 's16le', '-ar', str(sample_rate), '-ac', '1',
             '-i', str(merged_pcm), '-c:a', 'libmp3lame', '-b:a', '160k', str(merged_mp3)],
            check=True,
        )
        out_mp3 = merged_mp3.read_bytes()
        if chunk_words_list is not None:
            return out_mp3, merged_words
        return out_mp3


def _chunk_cache_key(model, voice, dialect, rate, chunk_text, *, ssml_text=None):
    import hashlib
    payload = {
        'model': str(model or ''),
        'voice': str(voice or ''),
        'dialect': str(dialect or ''),
        'rate': round(float(rate), 4),
        'text': str(chunk_text or ''),
    }
    if ssml_text and ssml_text != chunk_text:
        payload['ssml'] = str(ssml_text)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:24]


def _load_cached_chunk(cache_dir, key):
    if not cache_dir:
        return None
    import hashlib
    root = Path(cache_dir)
    mp3_path = root / f'{key}.mp3'
    meta_path = root / f'{key}.json'
    if not (mp3_path.is_file() and meta_path.is_file()):
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        blob = mp3_path.read_bytes()
        if not blob or hashlib.sha256(blob).hexdigest() != meta.get('sha256'):
            return None
        return blob, meta.get('requestId'), meta.get('guard'), meta.get('wordTimestamps')
    except (OSError, ValueError):
        return None


def _save_cached_chunk(cache_dir, key, blob, request_id, guard_entry=None, word_timestamps=None):
    if not cache_dir:
        return
    import hashlib
    root = Path(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    mp3_path = root / f'{key}.mp3'
    meta_path = root / f'{key}.json'
    nonce = uuid.uuid4().hex[:8]
    tmp_mp3 = root / f'.{key}.{nonce}.mp3.tmp'
    tmp_meta = root / f'.{key}.{nonce}.json.tmp'
    tmp_mp3.write_bytes(blob)
    tmp_mp3.replace(mp3_path)
    meta = {
        'key': key,
        'sha256': hashlib.sha256(blob).hexdigest(),
        'bytes': len(blob),
        'requestId': request_id,
        'guard': guard_entry,
        'wordTimestamps': word_timestamps,
        'cachedAt': time.time(),
    }
    tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    tmp_meta.replace(meta_path)


import threading as _threading


class _TokenBucket:
    """Thread-safe rate limiter to keep DashScope chunk bursts safely below 180 RPM (3 QPS)."""

    def __init__(self, rate=2.5, capacity=3.0):
        self.rate = max(0.2, float(rate))
        self.capacity = max(1.0, float(capacity))
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = _threading.Lock()

    def acquire(self):
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = max(0.0, now - self._updated)
                self._updated = now
                self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait_s = (1.0 - self._tokens) / self.rate
            time.sleep(min(0.5, max(0.02, wait_s)))


_ALIYUN_TTS_BUCKET = None
_ALIYUN_TTS_BUCKET_LOCK = _threading.Lock()
_LAST_WORD_TIMESTAMPS = _threading.local()


def pop_last_word_timestamps():
    val = getattr(_LAST_WORD_TIMESTAMPS, 'value', None)
    _LAST_WORD_TIMESTAMPS.value = None
    return val


def _tts_bucket():
    global _ALIYUN_TTS_BUCKET
    with _ALIYUN_TTS_BUCKET_LOCK:
        if _ALIYUN_TTS_BUCKET is None:
            import os
            try:
                qps = float(os.environ.get('MONTAGE_ALIYUN_TTS_QPS') or '2.5')
            except ValueError:
                qps = 2.5
            qps = max(0.5, min(10.0, qps))
            _ALIYUN_TTS_BUCKET = _TokenBucket(rate=qps, capacity=max(2.0, min(4.0, qps + 0.5)))
        return _ALIYUN_TTS_BUCKET


def synthesize(text, voice, model, speech_rate, key, workspace, dialect=None, *, verify_chunks=None, cache_dir=None, return_timestamps=False, pronunciation_dict=None):
    import os
    import sys
    from concurrent.futures import ThreadPoolExecutor
    from pronunciation import build_aliyun_ssml, restore_aliyun_ssml_word_timestamps

    target_model = model_id(model)
    normalized = normalize_tts_text(text)
    if not normalized:
        raise ValueError('合成文本不能为空。')
    dialect_params = {}
    if dialect:
        from voice_dialects import aliyun_synthesis_params
        dialect_params = aliyun_synthesis_params(dialect, target_model)
    chunks = (
        split_tts_chunks(normalized, max_chars=48, dialect=dialect)
        if target_model == 'qwen-audio-3.1-tts-plus'
        else [normalized]
    )
    _LAST_WORD_TIMESTAMPS.value = None
    want_native_ts = (
        os.environ.get('MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS') != '1'
        and (bool(return_timestamps) or getattr(request, '__module__', '') == __name__)
    )
    if verify_chunks is None:
        verify_chunks = (
            target_model == 'qwen-audio-3.1-tts-plus'
            and bool(dialect)
            and _net_len(normalized) >= 60
            and os.environ.get('MONTAGE_DISABLE_CHUNK_GUARD') != '1'
        )
    rate_val = max(0.5, min(2.0, 1 + speech_rate / 100))

    results_by_idx = {}
    first_payload = None
    cache_hits = 0
    pending_jobs = []
    any_ssml = False
    for idx, chunk_text in enumerate(chunks):
        ssml_text, use_ssml, ssml_spans = build_aliyun_ssml(chunk_text, pronunciation_dict, dialect=dialect)
        if use_ssml:
            any_ssml = True
        payload_input = {
            'text': ssml_text if use_ssml else chunk_text,
            'voice': voice, 'format': 'mp3', 'sample_rate': 24000,
            'rate': rate_val,
            **dialect_params,
        }
        if use_ssml:
            payload_input['enable_ssml'] = True
        payload = {'model': target_model, 'input': payload_input}
        if first_payload is None:
            first_payload = payload

        ckey = _chunk_cache_key(target_model, voice, dialect, rate_val, chunk_text, ssml_text=(ssml_text if use_ssml else None))
        cached = _load_cached_chunk(cache_dir, ckey)
        if cached is not None:
            best_blob, best_rid, cached_guard, cached_words = cached
            if not (want_native_ts and not cached_words):
                cache_hits += 1
                guard_out = ({**cached_guard, 'index': idx, 'fromCache': True} if isinstance(cached_guard, dict) else None)
                results_by_idx[idx] = (best_blob, best_rid, guard_out, cached_words)
                print(f'[voice-chunk] {idx + 1}/{len(chunks)} cache-hit ({ckey})', file=sys.stderr, flush=True)
                continue
        pending_jobs.append((idx, chunk_text, payload, ckey, ssml_spans))

    qc_model = None
    max_chunk_retries = 0
    qc_lock = _threading.Lock()
    if pending_jobs and verify_chunks:
        qc_model = _load_chunk_whisper_model()
        max_chunk_retries = 2 if qc_model is not None else 0

    bucket = _tts_bucket()

    def _run_chunk(item):
        idx, chunk_text, payload, ckey, ssml_spans = item
        best_blob = None
        best_rid = None
        best_qc = None
        best_words = None
        attempts_log = []
        for attempt in range(max_chunk_retries + 1):
            if len(pending_jobs) > 1:
                bucket.acquire()
            words = None
            blob = None
            rid = None
            if want_native_ts:
                try:
                    blob, rid, words = request_sse_tts(workspace, key, payload)
                    if words and ssml_spans:
                        words = restore_aliyun_ssml_word_timestamps(words, ssml_spans)
                except Exception:
                    blob = None
                    words = None
            if blob is None:
                result = request('SpeechSynthesizer', workspace, key, payload)
                url = result['output'].get('audio', {}).get('url')
                if not isinstance(url, str) or not url:
                    raise RuntimeError('阿里百炼未返回合成音频。')
                blob = download_audio(url)
                rid = str(result['request_id']) if result.get('request_id') else None
            if qc_model is None:
                best_blob, best_rid, best_words = blob, rid, words
                break
            try:
                with qc_lock:
                    qc = _inspect_chunk_audio(qc_model, blob, chunk_text, dialect)
            except Exception:
                best_blob, best_rid, best_words = blob, rid, words
                break
            attempts_log.append({'attempt': attempt + 1, **qc})
            if best_qc is None or _chunk_candidate_rank(qc, dialect) < _chunk_candidate_rank(best_qc, dialect):
                best_blob, best_rid, best_qc, best_words = blob, rid, qc, words
            if qc['ok']:
                break
        guard_entry = None
        if attempts_log:
            guard_entry = {
                'index': idx,
                'attempts': len(attempts_log),
                'retried': len(attempts_log) > 1,
                'selected': best_qc,
                'history': attempts_log,
            }
        _save_cached_chunk(cache_dir, ckey, best_blob, best_rid, guard_entry, word_timestamps=best_words)
        print(f'[voice-chunk] {idx + 1}/{len(chunks)} synthesized ({ckey})', file=sys.stderr, flush=True)
        return idx, best_blob, best_rid, guard_entry, best_words

    if len(pending_jobs) > 1:
        max_workers = min(3, len(pending_jobs))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            for idx, best_blob, best_rid, guard_entry, best_words in pool.map(_run_chunk, pending_jobs):
                results_by_idx[idx] = (best_blob, best_rid, guard_entry, best_words)
    else:
        for item in pending_jobs:
            idx, best_blob, best_rid, guard_entry, best_words = _run_chunk(item)
            results_by_idx[idx] = (best_blob, best_rid, guard_entry, best_words)

    blobs = []
    req_ids = []
    chunk_guard_log = []
    chunk_words_list = []
    for idx in range(len(chunks)):
        best_blob, best_rid, guard_entry, best_words = results_by_idx[idx]
        blobs.append(best_blob)
        chunk_words_list.append(best_words)
        if best_rid:
            req_ids.append(best_rid)
        if guard_entry is not None:
            chunk_guard_log.append(guard_entry)

    if len(chunks) == 1:
        if chunk_guard_log:
            first_payload = {**first_payload, 'chunkGuard': chunk_guard_log}
        if cache_hits:
            first_payload = {**first_payload, 'chunkCacheHits': cache_hits}
        _LAST_WORD_TIMESTAMPS.value = chunk_words_list[0]
        if return_timestamps:
            return blobs[0], first_payload, (req_ids[0] if req_ids else None), chunk_words_list[0]
        return blobs[0], first_payload, (req_ids[0] if req_ids else None)
    audit_input = {k: v for k, v in first_payload['input'].items() if k != 'enable_ssml'}
    audit_input['text'] = normalized
    audit_payload = {
        'model': target_model,
        'input': audit_input,
        'chunks': chunks,
        'chunkCacheHits': cache_hits,
    }
    if any_ssml:
        audit_payload['ssmlApplied'] = True
    if chunk_guard_log:
        audit_payload['chunkGuard'] = chunk_guard_log
    if return_timestamps or any(isinstance(w, list) and w for w in chunk_words_list):
        merged_mp3, merged_words = _concat_mp3_chunks(blobs, sample_rate=24000, chunk_words_list=chunk_words_list)
        _LAST_WORD_TIMESTAMPS.value = merged_words
        if return_timestamps:
            return merged_mp3, audit_payload, (','.join(req_ids) or None), merged_words
        return merged_mp3, audit_payload, (','.join(req_ids) or None)
    return _concat_mp3_chunks(blobs, sample_rate=24000), audit_payload, (','.join(req_ids) or None)
