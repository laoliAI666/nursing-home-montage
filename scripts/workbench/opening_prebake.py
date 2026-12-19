"""Background pre-renderer for per-person opening digital human clips.

Triggered when a person is saved with opening_avatar_enabled=True and a bound
opening hook whose fingerprint does not yet have a verified local bundle.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

from person_hooks import (
    estimate_opening_avatar_cost,
    inspect_person_opening_state,
    opening_asset_dir,
    opening_asset_fingerprint,
    opening_assets_root,
    person_opening_avatar_enabled,
    person_opening_hook_info,
    read_verified_opening_manifest,
)


class OpeningPrebakeManager:
    def __init__(self, app):
        self.app = app
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queue: list[tuple[str, str]] = []  # [(person_id, fingerprint)]
        self._active: dict[str, str] = {}  # person_id -> fingerprint
        self._stop = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = False
            self._thread = threading.Thread(target=self._loop, name="opening-prebake", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._stop = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=3)

    def _montage_dir(self) -> Path:
        return self.app.pc.directory().resolve()

    def _skill_dir(self) -> Path:
        return self.app.skill.resolve()

    def _update_person_asset_state(self, person_id: str, fingerprint: str, patch: dict) -> None:
        try:
            with self.app.transaction():
                cfg = self.app.pc.load()
                person = cfg.get("people", {}).get(person_id)
                if not person:
                    return
                current = dict(person.get("opening_asset") or {})
                # Never overwrite state if user has already switched to a newer fingerprint.
                live_fp = opening_asset_fingerprint(
                    cfg,
                    person,
                    montage_dir=self._montage_dir(),
                    skill_dir=self._skill_dir(),
                )
                if live_fp and live_fp != fingerprint and patch.get("status") != "ready":
                    return
                current.update(patch)
                current["fingerprint"] = fingerprint
                current["updatedAt"] = time.time()
                person["opening_asset"] = current
                self.app.pc.write(self.app.pc.directory() / "project.json", cfg)
        except Exception:
            pass

    def _adapt_cantonese_opening(self, text: str, person_name: str = "") -> str:
        """Scheme A: auto-translate Mandarin opening hook into authentic Cantonese vernacular via LLM."""
        clean_src = str(text or "").strip()
        if not clean_src:
            return clean_src
        try:
            client = self.app.models.client()
            resp = client.ask_json(
                "将下面这句养老院探访短视频开场白，自然改写为地道广东话（粤语）口语，供粤语数字人直接朗读。"
                "要求：1）保留原意和亲切带看口吻，严格保留出镜人称呼（如有）；"
                "2）使用地道粤语口语词（如：今日、睇下、呢间、屋企、长辈/老人家、带你、去睇下）；"
                "3）禁止出现任何括号、注释或多余解释，只输出 1 句顺口短句；"
                '返回 JSON {"cantonese":"改写后的粤语开场白"}。',
                {"mandarin": clean_src, "personName": person_name},
                max_tokens=300,
            )
            adapted = str((resp or {}).get("cantonese") or "").strip()
            adapted = re.sub(r"（[^（）]*）|\([^()]*\)", "", adapted)
            adapted = re.sub(r"[\r\n\s]+", " ", adapted).strip()
            if adapted and len(adapted) >= 6:
                if adapted[-1] not in "。！？!?":
                    adapted += "。"
                return adapted
        except Exception:
            pass
        return clean_src

    def enqueue_if_needed(self, person_id: str, *, force: bool = False) -> dict:
        """Inspect person; reuse verified cache if present, else queue background rendering."""
        cfg = self.app.pc.load()
        person = cfg.get("people", {}).get(person_id)
        if not person:
            raise ValueError("人物不存在")
        montage_dir = self._montage_dir()
        skill_dir = self._skill_dir()
        state = inspect_person_opening_state(cfg, person, montage_dir=montage_dir, skill_dir=skill_dir)
        if not state["enabled"]:
            return {**state, "enqueued": False, "reused": False}
        if not state["hookText"] or state["status"] == "needs_voice":
            return {**state, "enqueued": False, "reused": False}
        fp = state["fingerprint"]
        if not fp:
            return {**state, "enqueued": False, "reused": False}

        # Reuse already verified bundle on disk (even after toggling off and back on, or switching hooks back).
        target_dir = opening_asset_dir(montage_dir, person_id, fp)
        manifest = read_verified_opening_manifest(target_dir, fp)
        if manifest is not None and not force:
            self._update_person_asset_state(
                person_id,
                fp,
                {
                    "status": "ready",
                    "error": "",
                    "hookText": state["hookText"],
                    "spokenText": manifest.get("spokenText") or state["hookText"],
                    "subtitleText": manifest.get("subtitleText") or state["hookText"],
                    "durationSeconds": manifest.get("durationSeconds") or state["estimatedSeconds"],
                    "assetDir": str(target_dir.relative_to(montage_dir)),
                },
            )
            fresh = inspect_person_opening_state(self.app.pc.load(), self.app.pc.load()["people"][person_id], montage_dir=montage_dir, skill_dir=skill_dir)
            return {**fresh, "enqueued": False, "reused": True}

        if force and target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)

        self._update_person_asset_state(
            person_id,
            fp,
            {
                "status": "pending",
                "error": "",
                "hookText": state["hookText"],
                "spokenText": state["hookText"],
                "subtitleText": state["hookText"],
                "estimatedSeconds": state["estimatedSeconds"],
                "estimatedCostYuan": state["estimatedCostYuan"],
            },
        )
        with self._lock:
            self._queue = [(pid, f) for pid, f in self._queue if pid != person_id]
            if self._active.get(person_id) != fp:
                self._queue.append((person_id, fp))
                self._cond.notify_all()
        self.start()
        fresh_cfg = self.app.pc.load()
        fresh = inspect_person_opening_state(fresh_cfg, fresh_cfg["people"][person_id], montage_dir=montage_dir, skill_dir=skill_dir)
        return {**fresh, "enqueued": True, "reused": False}

    def recover_pending(self) -> int:
        """Resume any opening renders that were pending/rendering before server restart."""
        try:
            cfg = self.app.pc.load()
        except Exception:
            return 0
        count = 0
        montage_dir = self._montage_dir()
        skill_dir = self._skill_dir()
        for pid, person in (cfg.get("people") or {}).items():
            stored = person.get("opening_asset") if isinstance(person.get("opening_asset"), dict) else {}
            if not person_opening_avatar_enabled(person):
                continue
            if stored.get("status") not in ("pending", "rendering"):
                continue
            fp = opening_asset_fingerprint(cfg, person, montage_dir=montage_dir, skill_dir=skill_dir)
            if not fp:
                continue
            res = self.enqueue_if_needed(pid)
            if res.get("enqueued"):
                count += 1
        return count

    def wait_until_ready(self, person_id: str, expected_fingerprint: str = "", *, timeout: float = 900.0) -> dict | None:
        """Wait for a person's prebaked opening asset to finish rendering; auto-trigger if idle/failed once."""
        montage_dir = self._montage_dir()
        skill_dir = self._skill_dir()
        retried_once = False
        deadline = time.monotonic() + timeout
        while True:
            cfg = self.app.pc.load()
            person = cfg.get("people", {}).get(person_id)
            if not person:
                return None
            if not person_opening_avatar_enabled(person):
                return None
            fp = expected_fingerprint or opening_asset_fingerprint(cfg, person, montage_dir=montage_dir, skill_dir=skill_dir)
            if not fp:
                return None
            target_dir = opening_asset_dir(montage_dir, person_id, fp)
            manifest = read_verified_opening_manifest(target_dir, fp)
            if manifest is not None:
                return {"dir": str(target_dir), "manifest": manifest}

            state = inspect_person_opening_state(cfg, person, montage_dir=montage_dir, skill_dir=skill_dir)
            if state["status"] in ("idle", "failed"):
                if state["status"] == "failed" and retried_once:
                    raise RuntimeError("开场数字人预渲染失败：" + (state.get("error") or "请前往数字人页面重试"))
                retried_once = True
                self.enqueue_if_needed(person_id)
            elif state["status"] not in ("pending", "rendering"):
                return None

            if time.monotonic() >= deadline:
                raise RuntimeError("等待开场数字人预渲染超时，请稍后重试。")
            time.sleep(2.0)

    def _worker_cmd(self, work_dir: Path, step: str) -> list[str]:
        worker_script = self._skill_dir() / "scripts/prebake_opening_worker.py"
        if getattr(self.app, "service_mode", "standalone") == "host":
            return [
                sys.executable,
                str(Path(__file__).with_name("runtime_compat.py")),
                str(worker_script),
                "--work-dir", str(work_dir),
                "--step", step,
            ]
        from runtime_env import python_command
        return python_command(
            worker_script,
            "--work-dir", str(work_dir),
            "--step", step,
            project_root=self.app.project,
            uv_cache_dir=self.app.data / "uv-cache",
        )

    def _run_step(self, work_dir: Path, step: str, slot, *, timeout: int = 900, extra_env: dict | None = None) -> dict:
        from contextlib import nullcontext
        from transcode_guard import (
            background_compute_threads,
            background_env_overrides,
            background_transcode_slot,
            background_worker_preexec,
        )

        cmd = self._worker_cmd(work_dir, step)
        is_local_heavy = step in ("tts-align", "cutout-pack")
        budget = background_compute_threads() if is_local_heavy else None
        env = {
            **os.environ,
            "MONTAGE_PROJECT_ROOT": str(self.app.project),
            "MONTAGE_WORKBENCH_MODE": getattr(self.app, "deploy_mode", "local"),
            "UV_CACHE_DIR": str(self.app.data / "uv-cache"),
        }
        if is_local_heavy and budget is not None:
            env.update(background_env_overrides(budget))
        if isinstance(extra_env, dict):
            for ek, ev in extra_env.items():
                if ev is not None:
                    env[str(ek)] = str(ev)
        log_dir = work_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        out_path = log_dir / f"{step}.out"
        err_path = log_dir / f"{step}.err"
        preexec = background_worker_preexec(nice_level=12, cpu_limit=budget) if is_local_heavy else None
        transcode_ctx = background_transcode_slot() if step == "cutout-pack" else nullcontext()
        if slot is not None:
            slot.acquire()
        try:
            with transcode_ctx:
                proc = subprocess.run(
                    cmd,
                    cwd=str(self.app.project),
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=timeout,
                    preexec_fn=preexec,
                )
        finally:
            if slot is not None:
                slot.release()
        out_path.write_text(proc.stdout or "", encoding="utf-8")
        err_path.write_text(proc.stderr or "", encoding="utf-8")
        if proc.returncode != 0:
            raw_err = ((proc.stderr or "").strip() or (proc.stdout or "").strip())[-1200:]
            raise RuntimeError(self.app.redact(raw_err) or f"开场预渲染步骤 {step} 失败（退出码 {proc.returncode}）")
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        for ln in reversed(lines):
            try:
                parsed = json.loads(ln)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                continue
        return {}

    def _run_avatar_step_with_pool(self, work_dir: Path, *, timeout: int = 960) -> dict:
        pool = getattr(self.app, "avatar_pool", None) or getattr(self.app, "avatar_slot", None)
        if pool is None or not hasattr(pool, "acquire_lease"):
            return self._run_step(work_dir, "avatar", pool, timeout=timeout)
        from avatar_pool import classify_avatar_submit_error
        excluded: set[str] = set()
        max_attempts = max(1, min(6, len(pool.snapshot().get("accounts") or [])))
        for attempt in range(max_attempts):
            preferred = None
            has_task = False
            run_file = work_dir / "avatar-run" / "run.json"
            if run_file.is_file():
                try:
                    rd = json.loads(run_file.read_text(encoding="utf-8"))
                    if isinstance(rd, dict) and rd.get("task_id") and rd.get("phase") not in ("failed", "submit_rejected"):
                        has_task = True
                        preferred = str(rd.get("avatar_account_id") or "").strip() or None
                except (OSError, ValueError):
                    pass
            lease = pool.acquire_lease(preferred_account_id=preferred, excluded_ids=excluded, blocking=True)
            extra_env = {"MONTAGE_AVATAR_ACCOUNT_ID": lease.account_id} if lease else {}
            if pool.has_multiple_accounts():
                extra_env["MONTAGE_AVATAR_POOL_FAILOVER"] = "1"
            try:
                res = self._run_step(work_dir, "avatar", None, timeout=timeout, extra_env=extra_env)
                if lease:
                    pool.report_success(lease.account_id)
                return res
            except Exception as exc:
                err_kind, err_code, err_acct = classify_avatar_submit_error(str(exc))
                bad_id = err_acct or (lease.account_id if lease else "main")
                if err_kind == "rate_limit":
                    pool.report_rate_limit(bad_id, code=int(err_code or 50430))
                elif err_kind == "billing":
                    pool.report_billing_error(bad_id, reason=f"账号异常/欠费({err_code})")
                if err_kind in ("rate_limit", "billing") and not has_task and pool.has_multiple_accounts() and attempt + 1 < max_attempts:
                    excluded.add(bad_id)
                    continue
                raise
            finally:
                if lease is not None:
                    pool.release_lease(lease)
        return self._run_step(work_dir, "avatar", None, timeout=timeout)

    def _process_one(self, person_id: str, fingerprint: str) -> None:
        montage_dir = self._montage_dir()
        skill_dir = self._skill_dir()
        cfg = self.app.pc.load()
        person = cfg.get("people", {}).get(person_id)
        if not person or not person_opening_avatar_enabled(person):
            return
        live_fp = opening_asset_fingerprint(cfg, person, montage_dir=montage_dir, skill_dir=skill_dir)
        if live_fp != fingerprint:
            return
        target_dir = opening_asset_dir(montage_dir, person_id, fingerprint)
        if read_verified_opening_manifest(target_dir, fingerprint) is not None:
            self._update_person_asset_state(person_id, fingerprint, {"status": "ready", "error": ""})
            return

        hook_info = person_opening_hook_info(person, cfg)
        dialect = str(person.get("voice_dialect") or "").strip().lower()
        person_name = str(person.get("spoken_name") or person.get("name") or "").strip()
        work_dir = opening_assets_root(montage_dir, person_id) / f".work-{fingerprint[:16]}"
        work_dir.mkdir(parents=True, exist_ok=True)
        spec_path = work_dir / "job-spec.json"

        # Preserve previously adapted Cantonese spokenText across retries/restarts so audio & cloud task stay consistent.
        existing_spec = None
        if spec_path.is_file():
            try:
                existing_spec = json.loads(spec_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing_spec = None

        subtitle_text = hook_info["text"]
        if isinstance(existing_spec, dict) and existing_spec.get("fingerprint") == fingerprint and existing_spec.get("spokenText"):
            spoken_text = str(existing_spec["spokenText"])
        else:
            from voice_dialects import adapts_closing_hook_for_dialect
            if dialect and adapts_closing_hook_for_dialect(dialect):
                spoken_text = self._adapt_cantonese_opening(subtitle_text, person_name=person_name)
            else:
                spoken_text = subtitle_text

        spec = {
            "personId": person_id,
            "personName": person_name,
            "fingerprint": fingerprint,
            "hookId": hook_info["id"],
            "hookTemplate": hook_info["template"],
            "hookText": hook_info["text"],
            "spokenText": spoken_text,
            "subtitleText": subtitle_text,
            "dialect": dialect,
            "targetDir": str(target_dir),
        }
        tmp_spec = spec_path.with_name(spec_path.name + "." + uuid.uuid4().hex[:6] + ".tmp")
        tmp_spec.write_text(json.dumps(spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp_spec.replace(spec_path)

        self._update_person_asset_state(
            person_id,
            fingerprint,
            {
                "status": "rendering",
                "stage": "tts-align",
                "error": "",
                "hookText": hook_info["text"],
                "spokenText": spoken_text,
                "subtitleText": subtitle_text,
            },
        )
        try:
            self._run_step(work_dir, "tts-align", getattr(self.app, "heavy_slot", None), timeout=360)
            self._update_person_asset_state(person_id, fingerprint, {"status": "rendering", "stage": "avatar", "error": ""})
            self._run_avatar_step_with_pool(work_dir, timeout=960)
            self._update_person_asset_state(person_id, fingerprint, {"status": "rendering", "stage": "cutout-pack", "error": ""})
            packed = self._run_step(work_dir, "cutout-pack", getattr(self.app, "heavy_slot", None), timeout=480)
            self._update_person_asset_state(
                person_id,
                fingerprint,
                {
                    "status": "ready",
                    "stage": "done",
                    "error": "",
                    "hookText": hook_info["text"],
                    "spokenText": packed.get("spokenText") or spoken_text,
                    "subtitleText": packed.get("subtitleText") or subtitle_text,
                    "durationSeconds": packed.get("durationSeconds"),
                    "voiceDurationSeconds": packed.get("voiceDurationSeconds"),
                    "taskId": packed.get("taskId") or "",
                    "assetDir": str(target_dir.relative_to(montage_dir)),
                },
            )
            # Clean work directory after atomic manifest publication succeeds.
            shutil.rmtree(work_dir, ignore_errors=True)
        except Exception as exc:
            self._update_person_asset_state(
                person_id,
                fingerprint,
                {
                    "status": "failed",
                    "error": str(exc)[:600],
                },
            )

    def _loop(self) -> None:
        while True:
            with self._lock:
                while not self._stop and not self._queue:
                    self._cond.wait(timeout=2.0)
                if self._stop:
                    return
                person_id, fingerprint = self._queue.pop(0)
                self._active[person_id] = fingerprint
            try:
                self._process_one(person_id, fingerprint)
            except Exception:
                pass
            finally:
                with self._lock:
                    if self._active.get(person_id) == fingerprint:
                        self._active.pop(person_id, None)
