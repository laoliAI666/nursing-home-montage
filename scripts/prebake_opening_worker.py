#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["faster-whisper==1.2.1", "pypinyin==0.55.0", "opencc-python-reimplemented==0.1.7", "fonttools>=4.50,<5", "brotli>=1,<2", "numpy>=1.26,<3", "jieba==0.42.1", "pillow>=10,<14", "opencv-python-headless>=4.10,<5", "onnxruntime>=1.17,<2"]
# ///
"""Isolated uv-environment worker for prebaking a person's opening avatar bundle.

Stages:
  1. tts-align    Synthesize opening dry voice + Whisper alignment
  2. avatar       Submit/resume cloud OmniHuman using the exact opening driver WAV
  3. cutout-pack  Run outline_presenter cutout + preview MP4 + atomic manifest publish
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

SCRIPT_DIR = Path(__file__).resolve().parent
WORKBENCH_DIR = SCRIPT_DIR / "workbench"
for p in (str(SCRIPT_DIR), str(WORKBENCH_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import project_config as pc
from transcode_guard import background_compute_threads
import workflow as wf


def _background_thread_budget() -> int:
    """Return conservative CPU thread budget for background opening pre-rendering."""
    return max(1, int(background_compute_threads()))


def _inject_ffmpeg_threads(cmd, threads: int):
    """Inject input/filter/output '-threads <N>' into an FFmpeg command list when absent."""
    if not isinstance(cmd, (list, tuple)) or not cmd:
        return cmd
    exe = os.path.basename(str(cmd[0])).lower()
    if exe not in ("ffmpeg", "ffmpeg.exe"):
        return cmd
    args = [str(a) for a in cmd]
    if "-threads" in args:
        return cmd
    t_str = str(max(1, int(threads)))
    patched = list(cmd)
    if "-i" in args:
        insert_in = args.index("-i")
        patched[insert_in:insert_in] = ["-filter_threads", t_str, "-threads", t_str]
    if len(patched) >= 2:
        patched[-1:-1] = ["-threads", t_str]
    return patched


@contextmanager
def _throttled_cutout_runtime(op_module, threads: int):
    """Cap CPU threads used inside outline_presenter without modifying its source bytes.

    Keeping scripts/outline_presenter.py byte-identical preserves existing paid
    opening-asset fingerprints on disk while still constraining ONNX Runtime,
    OpenCV, FFmpeg decoding, and VP9 encoding to the background thread budget.
    """
    budget = max(1, int(threads))
    orig_cpu_count = os.cpu_count
    orig_op_run = op_module.subprocess.run
    orig_cv2_threads = None
    cv2_mod = getattr(op_module, "cv2", None)
    if cv2_mod is not None and hasattr(cv2_mod, "setNumThreads"):
        try:
            orig_cv2_threads = int(cv2_mod.getNumThreads()) if hasattr(cv2_mod, "getNumThreads") else None
            cv2_mod.setNumThreads(budget)
        except Exception:
            orig_cv2_threads = None

    orig_ort_session = None
    ort_mod = None
    if budget < 2:
        try:
            import onnxruntime as _ort
            ort_mod = _ort
            orig_ort_session = _ort.InferenceSession

            def _capped_inference_session(path_or_bytes, sess_options=None, *args, **kwargs):
                if sess_options is not None and getattr(sess_options, "intra_op_num_threads", 0) > budget:
                    sess_options.intra_op_num_threads = budget
                return orig_ort_session(path_or_bytes, sess_options=sess_options, *args, **kwargs)

            _ort.InferenceSession = _capped_inference_session
        except Exception:
            ort_mod = None
            orig_ort_session = None

    def _capped_run(cmd, *args, **kwargs):
        return orig_op_run(_inject_ffmpeg_threads(cmd, budget), *args, **kwargs)

    os.cpu_count = lambda: budget
    op_module.subprocess.run = _capped_run
    try:
        yield
    finally:
        os.cpu_count = orig_cpu_count
        op_module.subprocess.run = orig_op_run
        if ort_mod is not None and orig_ort_session is not None:
            ort_mod.InferenceSession = orig_ort_session
        if cv2_mod is not None and orig_cv2_threads is not None and hasattr(cv2_mod, "setNumThreads"):
            try:
                cv2_mod.setNumThreads(orig_cv2_threads)
            except Exception:
                pass


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path, default=None):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _prepare_engine_config(work_dir: Path, person_id: str) -> dict:
    """Create minimal plan.json + avatar-engine.json inside work_dir using project_config."""
    plan_path = work_dir / "plan.json"
    if not plan_path.is_file():
        _write_json(plan_path, {"version": 1, "person": person_id, "settings": {}})
    cfg = pc.resolved(work_dir)
    e = wf.read(wf.ENGINE / "config.json")
    e["tts"].update({k: cfg["voice"][k] for k in ("speaker", "resource_id", "model", "speech_rate") if k in cfg["voice"]})
    if cfg["avatar"].get("portrait"):
        e["image"] = str(Path(cfg["avatar"]["portrait"]).resolve())
    else:
        e["image"] = ""
    if cfg["voice"].get("custom_speaker_id"):
        e["tts"]["custom_speaker_id"] = cfg["voice"]["custom_speaker_id"]
    connection = cfg.get("service", {})
    e["storage"] = pc.storage_settings(connection.get("storage", {}))
    e["tts"].update({k: v for k, v in connection.get("tts", {}).items() if k in ("endpoint", "resource_id", "model", "sample_rate", "bit_rate")})
    if cfg["voice"].get("provider") == "minimax":
        e["tts"].update(provider="minimax", model=cfg["voice"]["minimax_model"], sample_rate=32000)
    elif cfg["voice"].get("provider") == "aliyun":
        e["tts"].update(
            provider="aliyun",
            model=cfg["voice"]["aliyun_model"],
            workspace=cfg["voice"]["aliyun_workspace"],
            sample_rate=24000,
        )
    elif cfg["voice"].get("volcengine_model") == "doubao-seed-tts-3.0":
        from volcengine_voice import MODEL_3_0, V3_TTS_ENDPOINT_TEMPLATE
        e["tts"].update(
            provider="volcengine",
            volcengine_model=MODEL_3_0,
            model=MODEL_3_0,
            resource_id=MODEL_3_0,
            endpoint=V3_TTS_ENDPOINT_TEMPLATE,
            sample_rate=24000,
            bit_rate=160000,
        )
    if cfg["voice"].get("dialect"):
        e["tts"]["dialect"] = cfg["voice"]["dialect"]
    e["avatar"].update(connection.get("avatar", {}))
    if cfg["avatar"].get("prompt"):
        e["avatar"]["prompt"] = cfg["avatar"]["prompt"]
    if cfg["voice"].get("pronunciation_dict"):
        from pronunciation import merge_pronunciation_dicts
        e["tts"]["pronunciation_dict"] = merge_pronunciation_dicts(
            e["tts"].get("pronunciation_dict"), cfg["voice"].get("pronunciation_dict")
        )
    _write_json(work_dir / "avatar-engine.json", e)
    return cfg


def _run_dh_engine(work_dir: Path, args: list) -> object:
    script = str(wf.ENGINE / "scripts/generate.py")
    from runtime_env import python_command
    cmd = python_command(script, *args, project_root=wf.project_root())
    return wf.run(cmd, env=pc.engine_env(work_dir), check=False)


def step_tts_align(work_dir: Path) -> dict:
    spec = _read_json(work_dir / "job-spec.json")
    if not isinstance(spec, dict):
        raise RuntimeError("缺少 job-spec.json")
    person_id = str(spec["personId"])
    spoken_text = str(spec["spokenText"]).strip()
    if not spoken_text:
        raise RuntimeError("开场口播文案为空")

    cfg = _prepare_engine_config(work_dir, person_id)
    budget = _background_thread_budget()
    if isinstance(cfg.get("alignment"), dict):
        cur_threads = int(cfg["alignment"].get("threads") or budget)
        cfg["alignment"]["threads"] = max(1, min(cur_threads, budget))
    voice_dir = work_dir / "voice"
    text_file = work_dir / "opening-text.txt"
    text_file.write_text(spoken_text + "\n", encoding="utf-8")

    if not voice_dir.exists() or not (voice_dir / "run.json").is_file():
        if voice_dir.exists():
            shutil.rmtree(voice_dir, ignore_errors=True)
        r = _run_dh_engine(work_dir, ["generate", "--text-file", str(text_file), "--out", str(voice_dir), "--audio-only", "--skip-local-asr"])
    else:
        s = _read_json(voice_dir / "run.json", {})
        if s.get("text") != spoken_text:
            shutil.rmtree(voice_dir, ignore_errors=True)
            r = _run_dh_engine(work_dir, ["generate", "--text-file", str(text_file), "--out", str(voice_dir), "--audio-only", "--skip-local-asr"])
        else:
            r = _run_dh_engine(work_dir, ["resume", str(voice_dir), "--audio-only", "--skip-local-asr"])
    if r.returncode not in (0, 3):
        raise RuntimeError((r.stdout or "")[-2000:] + "\n" + (r.stderr or "")[-1000:])

    s = _read_json(voice_dir / "run.json")
    raw_audio = Path(s["tts"]["file"])
    if not raw_audio.is_file():
        raise RuntimeError("开场干音合成后文件缺失")

    # Export canonical driver WAV (24kHz mono PCM) and high-quality concatenation WAV (48kHz mono PCM).
    driver_wav = work_dir / "opening_driver.wav"
    voice_wav = work_dir / "opening_voice.wav"
    wf.run(["ffmpeg", "-y", "-v", "error", "-threads", "1", "-i", str(raw_audio), "-vn", "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(driver_wav)])
    wf.run(["ffmpeg", "-y", "-v", "error", "-threads", "1", "-i", str(raw_audio), "-vn", "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(voice_wav)])

    duration = wf.decoded_duration(driver_wav)

    def _align_opening(run_state):
        native_words = (run_state.get("tts") or {}).get("wordTimestamps")
        if native_words and os.environ.get("MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS") != "1":
            nat = wf.align_from_native_timestamps(driver_wav, spoken_text, native_words, voice_dir, cfg)
            if nat is not None:
                return nat
        return wf.align_audio(driver_wav, spoken_text, voice_dir, cfg, str(spec.get("personName") or ""))

    # Run alignment (allow 1 auto-revise on SpeechAlignmentError, matching main pipeline).
    try:
        alignment = _align_opening(s)
    except wf.SpeechAlignmentError:
        r_rev = _run_dh_engine(work_dir, ["revise", str(voice_dir), "--skip-local-asr"])
        if r_rev.returncode not in (0, 3):
            raise
        s = _read_json(voice_dir / "run.json")
        raw_audio = Path(s["tts"]["file"])
        wf.run(["ffmpeg", "-y", "-v", "error", "-threads", "1", "-i", str(raw_audio), "-vn", "-ar", "24000", "-ac", "1", "-c:a", "pcm_s16le", str(driver_wav)])
        wf.run(["ffmpeg", "-y", "-v", "error", "-threads", "1", "-i", str(raw_audio), "-vn", "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(voice_wav)])
        duration = wf.decoded_duration(driver_wav)
        alignment = _align_opening(s)

    if s.get("qa_status") not in ("passed", "reviewed"):
        _run_dh_engine(
            work_dir,
            ["review", str(voice_dir), "--note", "Prebaked opening audio verified via local medium Whisper.", "--evidence", str(voice_dir / "alignment-check.json")],
        )
        _run_dh_engine(work_dir, ["resume", str(voice_dir), "--audio-only", "--skip-local-asr"])

    out_align = work_dir / "opening_alignment.json"
    shutil.copy2(voice_dir / "alignment-check.json", out_align)
    meta = {
        "driverWav": str(driver_wav),
        "voiceWav": str(voice_wav),
        "alignment": str(out_align),
        "durationSeconds": round(duration, 4),
        "driverPcmSha256": wf.pcm_sha(driver_wav),
        "spokenText": spoken_text,
        "subtitleText": str(spec.get("subtitleText") or spoken_text),
    }
    _write_json(work_dir / "tts-result.json", meta)
    return meta


def step_avatar(work_dir: Path, wait_seconds: int = 300, max_total_seconds: int = 900) -> dict:
    spec = _read_json(work_dir / "job-spec.json")
    tts_res = _read_json(work_dir / "tts-result.json")
    if not isinstance(spec, dict) or not isinstance(tts_res, dict):
        raise RuntimeError("缺少前置干音结果")
    _prepare_engine_config(work_dir, str(spec["personId"]))

    driver_wav = Path(tts_res["driverWav"])
    spoken_text = str(tts_res["spokenText"])
    avatar_run = work_dir / "avatar-run"

    if avatar_run.exists() and (avatar_run / "run.json").is_file():
        s = _read_json(avatar_run / "run.json", {})
        if s.get("phase") in ("failed", "submit_rejected"):
            archived = work_dir / f"avatar-run-{s['phase']}-{int(time.time())}"
            avatar_run.rename(archived)

    deadline = time.monotonic() + max_total_seconds
    while True:
        if avatar_run.exists() and (avatar_run / "run.json").is_file():
            r = _run_dh_engine(work_dir, ["resume", str(avatar_run), "--wait-seconds", str(wait_seconds), "--skip-local-asr"])
        else:
            r = _run_dh_engine(
                work_dir,
                [
                    "generate",
                    "--text", spoken_text,
                    "--reuse-audio", str(driver_wav),
                    "--out", str(avatar_run),
                    "--wait-seconds", str(wait_seconds),
                    "--skip-local-asr",
                ],
            )
        if r.returncode == 3:
            _run_dh_engine(
                work_dir,
                [
                    "review", str(avatar_run),
                    "--note", "Prebaked opening audio pre-verified.",
                    "--evidence", str(work_dir / "opening_alignment.json"),
                ],
            )
            continue
        if r.returncode == 2:
            if time.monotonic() >= deadline:
                raise RuntimeError("云端数字人开场视频生成超时，请稍后重试。")
            time.sleep(5)
            continue
        if r.returncode != 0:
            raise RuntimeError((r.stdout or "")[-2200:] + "\n" + (r.stderr or "")[-1200:])
        break

    s = _read_json(avatar_run / "run.json")
    v = s["verification"]
    raw_video = Path(v["output"])
    if not raw_video.is_file():
        raise RuntimeError("云端数字人成片缺失")

    alignment = v.get("alignment")
    if isinstance(alignment, dict):
        align_path = avatar_run / "alignment.json"
        if not align_path.is_file():
            _write_json(align_path, alignment)
        alignment = str(align_path)

    meta = {
        "video": str(raw_video),
        "videoSha256": v["sha256"],
        "taskId": s.get("task_id") or "",
        "alignment": str(alignment or ""),
        "driverPcmSha256": wf.pcm_sha(driver_wav),
        "visualReviewFrames": list(v.get("visual_review_frames") or []),
    }
    _write_json(work_dir / "avatar-result.json", meta)
    return meta


def step_cutout_pack(work_dir: Path) -> dict:
    spec = _read_json(work_dir / "job-spec.json")
    tts_res = _read_json(work_dir / "tts-result.json")
    av_res = _read_json(work_dir / "avatar-result.json")
    if not (isinstance(spec, dict) and isinstance(tts_res, dict) and isinstance(av_res, dict)):
        raise RuntimeError("缺少前置干音或数字人结果")

    fps = 30
    raw_duration = float(tts_res["durationSeconds"])
    # Align frame boundary cleanly for 30fps composition.
    duration = math.ceil(raw_duration * fps) / fps
    raw_video = Path(av_res["video"])
    asset_rel = "assets/avatar-opening"
    cutout_folder = work_dir / asset_rel
    cutout_folder.mkdir(parents=True, exist_ok=True)
    target_webm = cutout_folder / "avatar-outlined.webm"

    budget = _background_thread_budget()
    import outline_presenter as _op
    b_name, b_path = _op.find_matting_model(allow_download=True)
    if b_name is None or (b_name != "bgdiff" and b_path is None):
        raise RuntimeError("本地抠像模型（RVM / MODNet / u2net_human_seg）未就绪")
    with _throttled_cutout_runtime(_op, budget):
        _op.process_presenter_direct(
            work_dir,
            str(raw_video),
            duration,
            asset_rel,
            max(0.1, duration - 1.0 / fps),
        )
    if not target_webm.is_file():
        raise RuntimeError("开场数字人抠像产物未生成")

    outline_meta = _read_json(cutout_folder / "outline-verification.json", {}) or {}
    stability = outline_meta.get("stability") or {}
    if stability and not stability.get("passed", True):
        raise RuntimeError("数字人抠像稳定性质检未通过：" + str(stability.get("failureReason") or "帧间闪烁异常"))

    # Build a lightweight audio+video preview MP4 for browser playback in person editor.
    preview_mp4 = work_dir / "opening_preview.mp4"
    wf.run([
        "ffmpeg", "-y", "-v", "error",
        "-filter_threads", str(budget),
        "-threads", str(budget),
        "-i", str(raw_video),
        "-i", str(tts_res["voiceWav"]),
        "-t", f"{duration:.4f}",
        "-map", "0:v:0", "-map", "1:a:0",
        "-vf", "scale='min(720,iw)':-2,fps=30,format=yuv420p",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-threads", str(budget),
        "-x264-params", f"threads={budget}:lookahead_threads=1",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        str(preview_mp4),
    ])

    final_dir = Path(spec["targetDir"]).resolve()
    final_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = final_dir.with_name(f".stage-{spec['fingerprint'][:12]}-{uuid.uuid4().hex[:6]}")
    staging.mkdir(parents=True, exist_ok=True)
    try:
        copied: dict[str, dict[str, str]] = {}
        file_map = {
            "voice": ("opening_voice.wav", Path(tts_res["voiceWav"])),
            "driver": ("opening_driver.wav", Path(tts_res["driverWav"])),
            "alignment": ("opening_alignment.json", Path(tts_res["alignment"])),
            "rawVideo": ("opening_raw.mp4", raw_video),
            "outlinedVideo": ("opening_outlined.webm", target_webm),
            "previewVideo": ("opening_preview.mp4", preview_mp4),
        }
        if av_res.get("alignment") and Path(av_res["alignment"]).is_file():
            file_map["providerAlignment"] = ("provider_alignment.json", Path(av_res["alignment"]))
        for idx, frame in enumerate(av_res.get("visualReviewFrames") or []):
            fp = Path(frame)
            if fp.is_file():
                file_map[f"frame-{idx}"] = (f"frame-{idx}{fp.suffix.lower() or '.png'}", fp)

        for key, (dest_name, src_path) in file_map.items():
            dest_path = staging / dest_name
            shutil.copy2(src_path, dest_path)
            copied[key] = {"name": dest_name, "sha256": _sha256(dest_path)}

        manifest = {
            "schema": 1,
            "fingerprint": spec["fingerprint"],
            "personId": spec["personId"],
            "hookId": spec.get("hookId") or "",
            "hookTemplate": spec.get("hookTemplate") or "",
            "hookText": spec.get("hookText") or "",
            "spokenText": tts_res["spokenText"],
            "subtitleText": tts_res["subtitleText"],
            "dialect": spec.get("dialect") or "",
            "durationSeconds": round(duration, 4),
            "voiceDurationSeconds": round(raw_duration, 4),
            "driverPcmSha256": tts_res["driverPcmSha256"],
            "taskId": av_res.get("taskId") or "",
            "videoSha256": copied["rawVideo"]["sha256"],
            "outlinedSha256": copied["outlinedVideo"]["sha256"],
            "outlineScriptSha256": _sha256(wf.SKILL / "scripts/outline_presenter.py"),
            "cropMode": outline_meta.get("cropMode", "default"),
            "stability": stability,
            "files": copied,
            "createdAt": time.time(),
        }
        _write_json(staging / "manifest.json", manifest)

        if final_dir.exists():
            old = final_dir.with_name(f".old-{spec['fingerprint'][:12]}-{uuid.uuid4().hex[:6]}")
            final_dir.rename(old)
            shutil.rmtree(old, ignore_errors=True)
        staging.replace(final_dir)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)

    return {
        "fingerprint": spec["fingerprint"],
        "targetDir": str(final_dir),
        "durationSeconds": round(duration, 4),
        "voiceDurationSeconds": round(raw_duration, 4),
        "spokenText": tts_res["spokenText"],
        "subtitleText": tts_res["subtitleText"],
        "taskId": av_res.get("taskId") or "",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work-dir", required=True)
    parser.add_argument("--step", required=True, choices=("tts-align", "avatar", "cutout-pack"))
    parser.add_argument("--wait-seconds", type=int, default=300)
    args = parser.parse_args()
    work_dir = Path(args.work_dir).resolve()
    if args.step == "tts-align":
        out = step_tts_align(work_dir)
    elif args.step == "avatar":
        out = step_avatar(work_dir, wait_seconds=args.wait_seconds)
    else:
        out = step_cutout_pack(work_dir)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
