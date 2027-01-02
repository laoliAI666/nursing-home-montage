"""Explicit cloned-speaker TTS; no voice training or client-side time stretching."""
import base64
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from common import sanitized, tts_key, write_json


def parse_audio(raw, *, return_timestamps=False):
    chunks, errors, words = [], [], []
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        message = json.loads(line)
        code = message.get("code")
        if code not in (None, 0, 20000000):
            errors.append({"code": code, "message": message.get("message")})
        if message.get("data"):
            chunks.append(base64.b64decode(message["data"], validate=True))
        if return_timestamps:
            sent = message.get("sentence")
            if isinstance(sent, dict) and isinstance(sent.get("words"), list):
                for w in sent["words"]:
                    if not isinstance(w, dict):
                        continue
                    tok = str(w.get("word") or w.get("text") or "").strip()
                    if not tok:
                        continue
                    st = float(w.get("startTime", w.get("start_time", w.get("start", 0.0))))
                    ed = float(w.get("endTime", w.get("end_time", w.get("end", st))))
                    if st > 20.0 or ed > 20.0 or "startTime" in w or "start_time" in w:
                        st /= 1000.0
                        ed /= 1000.0
                    words.append({"word": tok, "start": round(st, 4), "end": round(max(st + 0.01, ed), 4)})
    if errors or not chunks:
        raise RuntimeError("TTS 合成失败：" + json.dumps(errors, ensure_ascii=False))
    if return_timestamps:
        return b"".join(chunks), (words or None)
    return b"".join(chunks)


def speech_key(settings):
    if settings.get('provider') == 'minimax':
        key = os.environ.get('MINIMAX_TTS_API_KEY', '').strip()
        if not key:
            raise ValueError('请在工作台保存 MiniMax API Key。')
        return key
    if settings.get('provider') == 'aliyun':
        key = os.environ.get('DASHSCOPE_API_KEY', '').strip()
        if not key:
            raise ValueError('请在工作台保存阿里百炼 API Key。')
        return key
    return tts_key()


def synthesize(text, cfg, directory, revision=0):
    settings = cfg["tts"]
    key = speech_key(settings)
    provider = settings.get('provider')
    want_ts = os.environ.get('MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS') != '1'
    if provider in ('minimax', 'aliyun'):
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'scripts'))
        dialect = settings.get('dialect') or None
        directory = Path(directory)
        word_timestamps = None
        if provider == 'aliyun':
            import aliyun_voice
            extra = settings['workspace']
            chunk_cache = directory / 'chunks' if revision == 0 else None
            syn_kwargs = {'dialect': dialect, 'cache_dir': chunk_cache}
            if settings.get('pronunciation_dict'):
                syn_kwargs['pronunciation_dict'] = settings.get('pronunciation_dict')
            data, payload, trace = aliyun_voice.synthesize(
                text, settings['speaker'], settings['model'],
                settings['speech_rate'], key, extra,
                **syn_kwargs,
            )
            if want_ts and hasattr(aliyun_voice, 'pop_last_word_timestamps'):
                word_timestamps = aliyun_voice.pop_last_word_timestamps()
        else:
            import minimax_voice
            extra = settings.get('pronunciation_dict')
            data, payload, trace = minimax_voice.synthesize(
                text, settings['speaker'], settings['model'],
                settings['speech_rate'], key, extra, dialect=dialect,
            )
            if want_ts and hasattr(minimax_voice, 'pop_last_word_timestamps'):
                word_timestamps = minimax_voice.pop_last_word_timestamps()
        write_json(directory / f"tts-request-{revision}.json", payload)
        output = directory / f"narration-{revision}.mp3"
        output.write_bytes(data)
        result = {'file': str(output), 'provider': provider, 'speaker': settings['speaker'],
                  'resource_id': settings['model'], 'speech_rate': settings['speech_rate'],
                  'logid': trace, 'revision': revision}
        if word_timestamps:
            result['wordTimestamps'] = word_timestamps
            write_json(directory / f"tts-timestamps-{revision}.json", word_timestamps)
        if dialect:
            result['dialect'] = dialect
        return result
    volc_model = settings.get('volcengine_model') or ('doubao-seed-tts-3.0' if settings.get('model') == 'doubao-seed-tts-3.0' else 'seed-tts-2.0')
    if volc_model == 'doubao-seed-tts-3.0':
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'scripts'))
        import volcengine_voice
        dialect = settings.get('dialect') or None
        directory = Path(directory)
        data, payload, trace = volcengine_voice.synthesize_v3(
            text,
            settings['speaker'],
            settings['speech_rate'],
            key,
            custom_speaker_id=settings.get('custom_speaker_id'),
            dialect=dialect,
            pronunciation_dict=settings.get('pronunciation_dict'),
            sample_rate=settings.get('sample_rate', 24000),
            bit_rate=settings.get('bit_rate', 160000),
        )
        word_timestamps = volcengine_voice.pop_last_word_timestamps() if (want_ts and hasattr(volcengine_voice, 'pop_last_word_timestamps')) else None
        MODEL_3_0 = volcengine_voice.MODEL_3_0
        write_json(directory / f"tts-request-{revision}.json", payload)
        output = directory / f"narration-{revision}.mp3"
        output.write_bytes(data)
        result = {'file': str(output), 'provider': 'volcengine', 'speaker': settings['speaker'],
                  'model': MODEL_3_0, 'resource_id': MODEL_3_0, 'speech_rate': settings['speech_rate'],
                  'logid': trace, 'revision': revision}
        if word_timestamps:
            result['wordTimestamps'] = word_timestamps
            write_json(directory / f"tts-timestamps-{revision}.json", word_timestamps)
        if dialect:
            result['dialect'] = dialect
        return result
    if settings.get('dialect'):
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'scripts'))
        from voice_dialects import validate_dialect
        validate_dialect(settings['dialect'], 'volcengine', volc_model)
    audio_params = {"format": "mp3", "sample_rate": settings["sample_rate"],
                    "speech_rate": settings["speech_rate"], "bit_rate": settings["bit_rate"]}
    if want_ts:
        audio_params["enable_timestamp"] = True
    payload = {"user": {"uid": "project-text-to-digital-human"}, "req_params": {
        "text": text, "speaker": settings["speaker"], "model": settings["model"],
        "audio_params": audio_params,
        "additions": json.dumps({"pronunciation_dict": settings["pronunciation_dict"]}, ensure_ascii=False)}}
    if settings.get("custom_speaker_id"):payload["req_params"]["custom_speaker_id"]=settings["custom_speaker_id"]
    directory = Path(directory)
    write_json(directory / f"tts-request-{revision}.json", payload)
    data, logid, word_timestamps = None, None, None
    dropped_ts = False
    for attempt in range(3):
        request = urllib.request.Request(settings["endpoint"], data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json", "X-Api-Key": key,
                     "X-Api-Resource-Id": settings["resource_id"], "X-Api-Request-Id": str(uuid.uuid4())})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                logid = response.headers.get("X-Tt-Logid")
            if want_ts and not dropped_ts:
                data, word_timestamps = parse_audio(raw, return_timestamps=True)
            else:
                data = parse_audio(raw)
            break
        except urllib.error.HTTPError as error:
            code = error.code
            body = sanitized(error.read().decode(errors="replace"), (key,))
            if code in (400, 422) and payload["req_params"]["audio_params"].pop("enable_timestamp", None) and not dropped_ts:
                dropped_ts = True
                continue
            if code in (408, 429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1 + 2 * attempt)
                continue
            raise RuntimeError(f"TTS HTTP {code}: {body}") from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as error:
            if attempt < 2:
                time.sleep(1 + 2 * attempt)
                continue
            raise RuntimeError(sanitized(str(error), (key,))) from None
        except Exception as error:
            raise RuntimeError(sanitized(str(error), (key,))) from None
    output = directory / f"narration-{revision}.mp3"
    output.write_bytes(data)
    result = {"file": str(output), "speaker": settings["speaker"], "resource_id": settings["resource_id"],
              "speech_rate": settings["speech_rate"], "logid": logid, "revision": revision}
    if word_timestamps:
        result["wordTimestamps"] = word_timestamps
        write_json(directory / f"tts-timestamps-{revision}.json", word_timestamps)
    return result
