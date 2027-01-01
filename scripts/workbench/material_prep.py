"""Institution-level asynchronous material preparation, caching, manual editing and task reuse."""
from pathlib import Path
import threading
import time
import uuid


MEDIA_KINDS = ("video", "image")
ANALYSIS_VERSION = 1
MAX_DESCRIPTION_LEN = 700
MAX_PREVIEW_LEN = 320
VISUAL_BATCH_SIZE = 4


class MaterialPreparation:
    """Prepares and caches per-institution asset metadata and vision summaries."""

    def __init__(self, app, read, write):
        from concurrent.futures import ThreadPoolExecutor
        self.app, self.read, self.write = app, read, write
        self.lock = threading.RLock()
        self.threads = {}
        self.active_runs = {}
        self._pending_rerun = set()
        self._mezz_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mezz-prep")
        self._mezz_inflight = set()
        self._mezz_lock = threading.Lock()

    def _wait_for_foreground_idle(self, max_wait: float = 1800.0, poll_interval: float = 2.0) -> None:
        """Yield background mezzanine pre-transcodes while foreground production jobs are active."""
        queue = getattr(self.app, "queue", None)
        if queue is None or not hasattr(queue, "active_production_rows"):
            return
        deadline = time.monotonic() + max(0.0, float(max_wait))
        while time.monotonic() < deadline:
            try:
                if not queue.active_production_rows():
                    return
            except Exception:
                return
            time.sleep(poll_interval)

    def _enqueue_mezzanine(self, stored: Path, asset_sha: str | None) -> None:
        if not stored or not Path(stored).is_file():
            return
        key = str(asset_sha or Path(stored).resolve())
        with self._mezz_lock:
            if key in self._mezz_inflight:
                return
            self._mezz_inflight.add(key)

        def _build():
            try:
                self._wait_for_foreground_idle()
                from native_render import ensure_mezzanine
                ensure_mezzanine(
                    Path(stored),
                    project_dir=self.app.project,
                    asset_sha=asset_sha,
                    background=True,
                )
            except Exception:
                pass
            finally:
                with self._mezz_lock:
                    self._mezz_inflight.discard(key)

        try:
            self._mezz_pool.submit(_build)
        except RuntimeError:
            with self._mezz_lock:
                self._mezz_inflight.discard(key)

    def _delete_orphan_mezzanine(self, deleted_sha: str) -> None:
        if not deleted_sha:
            return
        try:
            from workflow import digest
            key = digest({'sha256': deleted_sha, 'w': 1080, 'h': 1920, 'fps': 30, 'v': 1})
            mezz_path = self.app.project / '.montage' / 'workbench' / 'mezzanine' / f'{key[:24]}.mp4'
            mezz_path.unlink(missing_ok=True)
        except Exception:
            pass

    def _path(self, ident):
        return self.app.library.path(ident).parent / "material-analysis.json"

    def _load(self, ident):
        data = self.read(self._path(ident), {})
        if not isinstance(data, dict):
            data = {}
        items = data.get("items")
        if not isinstance(items, dict):
            items = {}
        return {
            "version": data.get("version", ANALYSIS_VERSION),
            "status": data.get("status", "idle"),
            "mode": data.get("mode", "incremental"),
            "runId": data.get("runId"),
            "startedAt": data.get("startedAt"),
            "updatedAt": data.get("updatedAt"),
            "completedAt": data.get("completedAt"),
            "total": int(data.get("total", 0) or 0),
            "processed": int(data.get("processed", 0) or 0),
            "currentName": data.get("currentName") or "",
            "currentStage": data.get("currentStage") or "",
            "error": data.get("error"),
            "needsModel": bool(data.get("needsModel")),
            "targetAssetId": data.get("targetAssetId"),
            "items": items,
        }

    def _save(self, ident, data):
        data["version"] = ANALYSIS_VERSION
        data["updatedAt"] = time.time()
        self.write(self._path(ident), data)

    def _is_thread_alive(self, ident):
        with self.lock:
            thread = self.threads.get(ident)
            return bool(thread and thread.is_alive())

    def active_any(self):
        with self.lock:
            return any(t.is_alive() for t in self.threads.values())

    def is_running(self, ident):
        return self._is_thread_alive(ident)

    def forget_institution(self, ident):
        """Drop in-memory preparation handles after an institution directory has been deleted."""
        with self.lock:
            thread = self.threads.get(ident)
            if not (thread and thread.is_alive()):
                self.threads.pop(ident, None)
                self.active_runs.pop(ident, None)

    def prune_deleted_asset(self, ident, value, deleted_sha):
        """Remove unreferenced cached analysis for a deleted asset and refresh prep status."""
        if not ident or not self._path(ident).is_file():
            return
        data = self._load(ident)
        changed = False
        remaining_assets = value.get("assets") or []
        if deleted_sha and not any(a.get("sha256") == deleted_sha for a in remaining_assets):
            if deleted_sha in data["items"]:
                data["items"].pop(deleted_sha, None)
                changed = True
            self._delete_orphan_mezzanine(deleted_sha)
        enabled = [a for a in remaining_assets if a.get("current") and a.get("enabled")]
        if not self._is_thread_alive(ident):
            if not enabled:
                if data.get("status") != "idle" or data.get("error"):
                    data.update(status="idle", total=0, processed=0, currentName="", currentStage="", error=None, needsModel=False)
                    changed = True
            elif all(self._asset_ready(a, data["items"].get(a["sha256"])) for a in enabled):
                if data.get("status") != "ready" or data.get("error"):
                    data.update(status="ready", total=len(enabled), processed=len(enabled), error=None, needsModel=False, completedAt=data.get("completedAt") or time.time())
                    changed = True
        if changed:
            self._save(ident, data)

    def _asset_ready(self, asset, entry):
        if not isinstance(entry, dict):
            return False
        if asset["kind"] in MEDIA_KINDS:
            return bool(str(entry.get("description") or "").strip())
        if asset["kind"] == "text":
            return entry.get("analyzedAt") is not None and not entry.get("blocked")
        return True

    def _asset_has_metadata(self, asset, entry):
        if not isinstance(entry, dict):
            return False
        if asset["kind"] in MEDIA_KINDS:
            return bool(entry.get("width") and entry.get("height"))
        if asset["kind"] == "text":
            return entry.get("analyzedAt") is not None
        return True

    def asset_view(self, ident, asset, data=None):
        """Return public analysis payload for one asset."""
        data = data if data is not None else self._load(ident)
        entry = data["items"].get(asset["sha256"])
        running = self._is_thread_alive(ident)
        target_id = data.get("targetAssetId") if running else None
        is_analyzing = running and (
            target_id == asset["id"]
            or (target_id is None and asset.get("enabled") and not self._asset_ready(asset, entry))
        )
        if not isinstance(entry, dict):
            return {
                "status": "running" if is_analyzing else "pending",
                "description": "",
                "motion": False,
                "width": None,
                "height": None,
                "duration": None,
                "textLength": 0,
                "textPreview": "",
                "blocked": None,
                "source": None,
                "analyzedAt": None,
                "editedAt": None,
            }
        ready = self._asset_ready(asset, entry)
        status = "running" if is_analyzing else ("blocked" if entry.get("blocked") else ("ready" if ready else "pending"))
        from media_normalize import classify_media_semantics
        sem = (
            classify_media_semantics(
                str(entry.get("description") or ""),
                asset.get("name", ""),
                scene_type=entry.get("sceneType"),
                generic_safe=entry.get("genericSafe"),
            )
            if asset["kind"] in MEDIA_KINDS and ready
            else {"sceneType": entry.get("sceneType") or "", "genericSafe": bool(entry.get("genericSafe"))}
        )
        return {
            "status": status,
            "description": str(entry.get("description") or ""),
            "motion": bool(entry.get("motion")) if asset["kind"] == "video" else False,
            "width": entry.get("width"),
            "height": entry.get("height"),
            "rotation": int(entry.get("rotation") or 0),
            "lowRes": bool(entry.get("lowRes")),
            "needsTranscode": bool(entry.get("needsTranscode")),
            "sceneType": sem["sceneType"],
            "genericSafe": sem["genericSafe"],
            "duration": entry.get("duration"),
            "textLength": int(entry.get("textLength") or 0),
            "textPreview": str(entry.get("textPreview") or ""),
            "blocked": entry.get("blocked"),
            "source": entry.get("source") or "ai",
            "analyzedAt": entry.get("analyzedAt"),
            "editedAt": entry.get("editedAt"),
        }

    def summary(self, value, data=None):
        """Compute live preparation summary for an institution record."""
        ident = value["id"]
        data = data if data is not None else self._load(ident)
        running = self._is_thread_alive(ident)
        current = [a for a in value.get("assets", []) if a.get("current")]
        enabled = [a for a in current if a.get("enabled")]
        items = data.get("items", {})
        enabled_media = [a for a in enabled if a["kind"] in MEDIA_KINDS]
        enabled_videos = [a for a in enabled if a["kind"] == "video"]
        enabled_text = [a for a in enabled if a["kind"] == "text"]

        analyzed_count = 0
        pending_count = 0
        blocked_count = 0
        motion_videos = 0
        edited_count = 0
        latest_at = data.get("completedAt")

        for asset in enabled:
            entry = items.get(asset["sha256"])
            if isinstance(entry, dict):
                if entry.get("source") == "manual":
                    edited_count += 1
                if entry.get("blocked"):
                    blocked_count += 1
                if entry.get("analyzedAt") and (latest_at is None or entry["analyzedAt"] > latest_at):
                    latest_at = entry["analyzedAt"]
            if self._asset_ready(asset, entry):
                analyzed_count += 1
                if asset["kind"] == "video" and entry.get("motion"):
                    motion_videos += 1
            else:
                pending_count += 1

        total_enabled = len(enabled)
        model_configured = bool(self.app.models.public().get("configured"))

        if running:
            status = "running"
        elif total_enabled == 0:
            status = "empty"
        elif pending_count == 0:
            status = "ready"
        elif data.get("status") == "failed" or data.get("error"):
            status = "failed"
        else:
            status = "pending"

        total = data.get("total", 0) if running else total_enabled
        processed = min(data.get("processed", 0), total) if running else analyzed_count
        percent = int(round(processed / total * 100)) if total > 0 else (100 if status == "ready" else 0)

        error = data.get("error") if status == "failed" else None
        needs_model = bool((not model_configured) and (status in ("pending", "failed") or data.get("needsModel")))
        if needs_model and not error and status == "failed":
            error = "请先在「设置」中填写制作模型的 API Key，再整理素材。"

        block_reason = ""
        if status == "running":
            block_reason = f"「{value['name']}」正在后台整理素材（{processed}/{total}），完成后即可开始制作。"
        elif status == "failed":
            block_reason = error or "素材整理尚未完成，请先重新整理素材后再开始制作。"
        elif status == "pending":
            if needs_model:
                block_reason = "请先在「设置」中配置制作大模型，再完成这家机构的素材整理。"
            else:
                block_reason = "这家机构有尚未整理的素材，请先完成素材整理再开始制作。"

        motion_warning = status == "ready" and len(enabled_videos) > 0 and motion_videos == 0
        low_res_count = sum(
            1 for a in enabled_media
            if isinstance(items.get(a["sha256"]), dict) and items[a["sha256"]].get("lowRes")
        )
        coverage_gaps = []
        if status == "ready" and enabled_media:
            from media_normalize import compute_coverage_gaps
            text_corpus = [value.get("description") or ""]
            for a in enabled_text:
                entry = items.get(a["sha256"])
                if isinstance(entry, dict) and entry.get("textPreview"):
                    text_corpus.append(entry["textPreview"])
                elif isinstance(entry, dict) and entry.get("fullText"):
                    text_corpus.append(entry["fullText"])
            media_entries = []
            for a in enabled_media:
                entry = items.get(a["sha256"])
                if isinstance(entry, dict) and entry.get("description"):
                    media_entries.append({**entry, "name": a.get("name", "")})
            coverage_gaps = compute_coverage_gaps(text_corpus, media_entries)

        return {
            "institutionId": ident,
            "institutionName": value.get("name", ""),
            "status": status,
            "mode": data.get("mode", "incremental"),
            "runId": data.get("runId"),
            "total": total,
            "processed": processed,
            "percent": max(0, min(100, percent)),
            "totalEnabled": total_enabled,
            "analyzedCount": analyzed_count,
            "pendingCount": pending_count,
            "blockedCount": blocked_count,
            "videoCount": len(enabled_videos),
            "imageCount": len(enabled_media) - len(enabled_videos),
            "textCount": len(enabled_text),
            "motionVideoCount": motion_videos,
            "motionWarning": motion_warning,
            "lowResCount": low_res_count,
            "coverageGaps": coverage_gaps,
            "editedCount": edited_count,
            "currentName": data.get("currentName", "") if running else "",
            "currentStage": data.get("currentStage", "") if running else "",
            "startedAt": data.get("startedAt"),
            "updatedAt": data.get("updatedAt"),
            "completedAt": latest_at,
            "error": error,
            "needsModel": needs_model,
            "targetAssetId": data.get("targetAssetId") if running else None,
            "canCreate": status == "ready",
            "blockReason": block_reason,
        }

    def all_jobs(self):
        """Return preparation summaries for all institutions for global UI polling."""
        jobs = []
        for value in self.app.library.records():
            summary = self.summary(value)
            if summary["status"] != "empty":
                jobs.append(summary)
        return jobs

    def assert_ready_for_task(self, ident):
        """Block task creation/start while preparation is running or incomplete."""
        value = self.app.library.get(ident)
        info = self.summary(value)
        if info["status"] == "running":
            raise ValueError(info["blockReason"] or "机构素材正在后台整理中，请等待整理完成后再制作。")
        if self.app.workbench_host == "local" and info["status"] in ("pending", "failed"):
            raise ValueError(info["blockReason"] or "请先完成这家机构的素材整理，再开始制作。")
        return info

    def needs_incremental(self, value):
        data = self._load(value["id"])
        items = data.get("items", {})
        enabled = [a for a in value.get("assets", []) if a.get("current") and a.get("enabled")]
        return any(not self._asset_ready(a, items.get(a["sha256"])) for a in enabled)

    def start(self, ident, *, mode="incremental", asset_id=None, auto=False):
        """Start asynchronous preparation for one institution."""
        if mode not in ("incremental", "full", "single"):
            raise ValueError("整理模式无效")
        if asset_id:
            mode = "single"
        with self.app.transaction():
            value = self.app.library.get(ident)
            enabled = [a for a in value.get("assets", []) if a.get("current") and a.get("enabled")]
            if mode == "single":
                target = next((a for a in value.get("assets", []) if a.get("current") and a["id"] == asset_id), None)
                if not target:
                    raise ValueError("找不到要重新识别的素材")
                targets = [target]
            else:
                targets = enabled

        if not targets:
            return self.summary(value)

        with self.lock:
            existing = self.threads.get(ident)
            if existing and existing.is_alive():
                if auto:
                    self._pending_rerun.add(ident)
                    return self.summary(value)
                raise ValueError("这家机构正在后台整理素材，请等待当前整理完成。")
            self._pending_rerun.discard(ident)

            data = self._load(ident)
            items = data.setdefault("items", {})
            if mode == "incremental":
                pending = [a for a in targets if not self._asset_ready(a, items.get(a["sha256"]))]
                if not pending:
                    # Backfill missing Mezzanine masters asynchronously for ready institutions.
                    for a in targets:
                        if a.get("kind") == "video":
                            try:
                                stored = self.app.library.asset_path(ident, a)
                                self._enqueue_mezzanine(stored, a.get("sha256"))
                            except Exception:
                                pass
                    data.update(status="ready", error=None, needsModel=False, currentName="", currentStage="done",
                                targetAssetId=None, total=len(targets), processed=len(targets),
                                completedAt=data.get("completedAt") or time.time())
                    self._save(ident, data)
                    self._refresh_auto_cover(ident, data, client=None)
                    return self.summary(value, data)
            else:
                pending = list(targets)

            needs_vision = any(a["kind"] in MEDIA_KINDS for a in pending)
            model_ok = bool(self.app.models.public().get("configured"))
            if needs_vision and not model_ok:
                # Extract local metadata & text immediately even without an LLM key.
                self._extract_local_only(ident, pending, data)
                data.update(
                    status="failed",
                    mode=mode,
                    error="请先在「设置」中填写制作模型的 API Key，再整理实拍画面。",
                    needsModel=True,
                    currentName="",
                    currentStage="needs_model",
                    targetAssetId=asset_id,
                    total=len(pending),
                    processed=0,
                )
                self._save(ident, data)
                return self.summary(value, data)

            run_id = uuid.uuid4().hex[:12]
            data.update(
                status="running",
                mode=mode,
                runId=run_id,
                startedAt=time.time(),
                total=len(pending),
                processed=0,
                currentName=pending[0]["name"],
                currentStage="metadata",
                error=None,
                needsModel=False,
                targetAssetId=asset_id,
            )
            self._save(ident, data)
            thread = threading.Thread(
                target=self._worker,
                args=(ident, run_id, mode, asset_id),
                name=f"material-prep-{ident}",
                daemon=True,
            )
            self.threads[ident] = thread
            self.active_runs[ident] = run_id
            thread.start()
        return self.summary(value, data)

    def _extract_local_asset(self, ident, asset):
        _, stored = self.app.library.asset(ident, asset["id"])
        if not stored.is_file():
            raise ValueError(f"素材文件缺失：{asset['name']}")
        from shared_cache import SharedCache
        import workflow

        cache = SharedCache(self.app.project)

        def analyze(path):
            ext = path.suffix.lower()
            if ext in (".txt", ".md", ".docx", ".pdf"):
                return {"kind": "text", "text": workflow.extract_text(path)}
            from media_normalize import probe_media_details
            meta = workflow.probe(path)
            return probe_media_details(path, meta)

        analyzer_version = "inventory-v3-" + workflow.sha(Path(workflow.__file__))
        details, _, content_hash = cache.material(stored, analyze, analyzer_version)
        # Only convert incompatible still photos (HEIC/HEIF) during institution prep.
        # Rotated videos are autorotated directly by FFmpeg during frame extraction and
        # only normalized on demand during build_job when actually selected for rendering.
        if details.get("needsTranscode") and details.get("kind") != "video":
            from media_normalize import ensure_compatible_media
            norm_cache = self.app.pc.directory() / "cache" / "normalized-media"
            try:
                working, converted = ensure_compatible_media(
                    stored,
                    content_hash,
                    norm_cache,
                    rotation=int(details.get("rotation") or 0),
                    expected_w=int(details.get("width") or 0),
                    expected_h=int(details.get("height") or 0),
                )
                if converted:
                    details = {**details, "normalizedPath": str(working)}
            except Exception as exc:
                raise RuntimeError(f"素材兼容转码失败（{asset['name']}）：{exc}") from exc
        return stored, details

    def _extract_local_only(self, ident, pending, data):
        items = data.setdefault("items", {})
        for asset in pending:
            sha = asset["sha256"]
            try:
                _, details = self._extract_local_asset(ident, asset)
            except Exception as exc:
                if asset["kind"] == "text":
                    items[sha] = {
                        "sha256": sha,
                        "kind": "text",
                        "blocked": self.app.redact(str(exc))[:300],
                        "textLength": 0,
                        "textPreview": "",
                        "source": "ai",
                        "analyzedAt": time.time(),
                        "editedAt": None,
                    }
                continue
            if asset["kind"] == "text":
                text = str(details.get("text") or "").strip()
                items[sha] = {
                    "sha256": sha,
                    "kind": "text",
                    "textLength": len(text),
                    "textPreview": text[:MAX_PREVIEW_LEN],
                    "blocked": None,
                    "source": "ai",
                    "analyzedAt": time.time(),
                    "editedAt": None,
                }
            else:
                prev = items.get(sha) or {}
                items[sha] = {
                    **prev,
                    "sha256": sha,
                    "kind": asset["kind"],
                    "width": details.get("width"),
                    "height": details.get("height"),
                    "rotation": int(details.get("rotation") or 0),
                    "lowRes": bool(details.get("lowRes")),
                    "needsTranscode": bool(details.get("needsTranscode")),
                    "duration": details.get("duration"),
                }

    def _worker(self, ident, run_id, mode, asset_id):
        try:
            current_mode = mode
            current_asset_id = asset_id
            max_followup_rounds = 20
            rounds = 0
            while True:
                value = self.app.library.get(ident)
                data = self._load(ident)
                items = data.setdefault("items", {})

                if current_mode == "single":
                    targets = [a for a in value.get("assets", []) if a.get("current") and a["id"] == current_asset_id]
                else:
                    targets = [a for a in value.get("assets", []) if a.get("current") and a.get("enabled")]

                if current_mode == "incremental":
                    pending = [a for a in targets if not self._asset_ready(a, items.get(a["sha256"]))]
                else:
                    pending = list(targets)

                if rounds > 0:
                    if not pending:
                        with self.lock:
                            if ident in self._pending_rerun and rounds < max_followup_rounds:
                                self._pending_rerun.discard(ident)
                                rounds += 1
                                continue
                            now = time.time()
                            data.update(
                                status="ready",
                                processed=len(targets),
                                total=len(targets),
                                currentName="",
                                currentStage="done",
                                completedAt=now,
                                error=None,
                                needsModel=False,
                                targetAssetId=None,
                            )
                            self._save(ident, data)
                            if self.active_runs.get(ident) == run_id:
                                self.active_runs.pop(ident, None)
                                self.threads.pop(ident, None)
                            return
                    needs_vision = any(a["kind"] in MEDIA_KINDS for a in pending)
                    model_ok = bool(self.app.models.public().get("configured"))
                    if needs_vision and not model_ok:
                        self._extract_local_only(ident, pending, data)
                        data.update(
                            status="failed",
                            mode="incremental",
                            error="请先在「设置」中填写制作模型的 API Key，再整理实拍画面。",
                            needsModel=True,
                            currentName="",
                            currentStage="needs_model",
                            targetAssetId=None,
                            total=len(pending),
                            processed=0,
                        )
                        self._save(ident, data)
                        return

                total = len(pending)
                processed = 0
                data.update(mode=current_mode, total=total, processed=0, currentStage="metadata", error=None, needsModel=False, targetAssetId=current_asset_id)
                self._save(ident, data)

                self._run_prep_round(ident, data, items, pending)

                with self.lock:
                    if ident in self._pending_rerun and rounds < max_followup_rounds:
                        self._pending_rerun.discard(ident)
                        rounds += 1
                        current_mode = "incremental"
                        current_asset_id = None
                        continue
                    now = time.time()
                    data.update(
                        status="ready",
                        processed=total,
                        currentName="",
                        currentStage="done",
                        completedAt=now,
                        error=None,
                        needsModel=False,
                        targetAssetId=None,
                    )
                    self._save(ident, data)
                    if self.active_runs.get(ident) == run_id:
                        self.active_runs.pop(ident, None)
                        self.threads.pop(ident, None)
                    break
        except Exception as exc:
            msg = self.app.redact(str(exc))[:500] or "素材整理出现异常，请重试。"
            data = self._load(ident)
            data.update(
                status="failed",
                error=msg,
                needsModel="API Key" in msg or "模型" in msg and "配置" in msg,
                currentStage="failed",
                targetAssetId=None,
            )
            self._save(ident, data)
        finally:
            with self.lock:
                if self.active_runs.get(ident) == run_id:
                    self.active_runs.pop(ident, None)
                    self.threads.pop(ident, None)
                    self._pending_rerun.discard(ident)

    def _run_prep_round(self, ident, data, items, pending):
            total = len(pending)
            processed = 0
            text_assets = [a for a in pending if a["kind"] == "text"]
            media_assets = [a for a in pending if a["kind"] in MEDIA_KINDS]

            # Step 1: Extract text documents.
            for asset in text_assets:
                data.update(currentName=asset["name"], currentStage="text", processed=processed)
                self._save(ident, data)
                sha = asset["sha256"]
                try:
                    _, details = self._extract_local_asset(ident, asset)
                    text = str(details.get("text") or "").strip()
                    items[sha] = {
                        "sha256": sha,
                        "kind": "text",
                        "textLength": len(text),
                        "textPreview": text[:MAX_PREVIEW_LEN],
                        "blocked": None,
                        "source": "ai",
                        "analyzedAt": time.time(),
                        "editedAt": None,
                    }
                except Exception as exc:
                    items[sha] = {
                        "sha256": sha,
                        "kind": "text",
                        "textLength": 0,
                        "textPreview": "",
                        "blocked": self.app.redact(str(exc))[:300],
                        "source": "ai",
                        "analyzedAt": time.time(),
                        "editedAt": None,
                    }
                processed += 1
                data.update(processed=processed)
                self._save(ident, data)

            # Step 2: Probe media metadata + extract frames + call vision model.
            client = None
            probed = {}
            if media_assets:
                from auto_editor import frame as read_frame
                from model_api import ModelResponseError, image_part

                client = self.app.models.client()
                for asset in media_assets:
                    data.update(currentName=asset["name"], currentStage="probe", processed=processed)
                    self._save(ident, data)
                    stored, details = self._extract_local_asset(ident, asset)
                    probed[asset["id"]] = (stored, details)
                    if asset["kind"] == "video":
                        self._enqueue_mezzanine(stored, asset.get("sha256"))

                state_lock = threading.Lock()

                def observe_group(group):
                    nonlocal processed
                    candidates = {f"M{i}": a for i, a in enumerate(group, 1)}
                    visuals = []
                    for code, asset in candidates.items():
                        stored, details = probed[asset["id"]]
                        frame_src = Path(details["normalizedPath"]) if details.get("normalizedPath") and Path(details["normalizedPath"]).is_file() else stored
                        duration = float(details.get("duration") or 0)
                        times = (round(0.2 * duration, 3), round(0.65 * duration, 3)) if asset["kind"] == "video" else (None,)
                        for idx, sec in enumerate(times, 1):
                            raw = read_frame(frame_src, sec, timeout=45)
                            visuals.extend([{"type": "text", "text": f"{code} 图 {idx}"}, image_part(raw)])
                    instruction = (
                        "按素材短编号观察实拍画面。每个编号返回一条客观、简洁的可见内容描述（40–100 字，说明场景、设施或人物活动），"
                        "视频对照两个时点判断镜头或主体是否有明显移动（motion: true/false）；"
                        "同时标注场景类别 sceneType（exterior/lobby/corridor/lounge/room/dining/garden/activity/medical/bathroom/detail/other 之一）、"
                        "genericSafe（true 表示适合作为院区环境/大堂/走廊/公区通用背景空镜，卫生间、门牌、展柜或局部特写填 false）、"
                        "hasSignage（true 表示画面中清晰完整出现机构门头招牌或前台形象墙/Logo，斑驳残缺字或角落小牌填 false）、"
                        "coverScore（1–5 整数，作为机构代表封面图的美观度与构图完整度：完整明亮有辨识度填 4–5，白墙/卫生间/台阶/拼图/杂乱局部填 1–2），"
                        "视频额外标注 bestFrame（\"frame1\" 或 \"frame2\"，代表图 1 与图 2 中构图更清晰完整的一帧）。"
                        "不凭图片推断护理水平、价格或人员身份。"
                        'JSON {"media":[{"id":"M1","description":"可见细节","motion":true,"sceneType":"lobby","genericSafe":true,"hasSignage":false,"coverScore":4,"bestFrame":"frame1"}]}。'
                    )
                    payload = {"media": {code: candidates[code]["kind"] for code in candidates}}
                    response = client.ask(instruction, payload, visuals, max_tokens=2600)
                    rows = response.get("media") if isinstance(response, dict) else None
                    if not isinstance(rows, list):
                        return set()
                    from media_normalize import classify_media_semantics
                    seen = set()
                    now = time.time()
                    updates = {}
                    for row in rows:
                        if not isinstance(row, dict):
                            continue
                        code, desc = row.get("id"), row.get("description")
                        if (not isinstance(code, str) or code not in candidates or code in seen
                                or not isinstance(desc, str) or not desc.strip()):
                            continue
                        asset = candidates[code]
                        _, details = probed[asset["id"]]
                        sha = asset["sha256"]
                        sem = classify_media_semantics(
                            desc.strip(),
                            asset.get("name", ""),
                            scene_type=row.get("sceneType"),
                            generic_safe=row.get("genericSafe") if isinstance(row.get("genericSafe"), bool) else None,
                        )
                        raw_cs = row.get("coverScore")
                        try:
                            cover_score = max(1, min(5, int(round(float(raw_cs))))) if raw_cs is not None else None
                        except (TypeError, ValueError):
                            cover_score = None
                        raw_bf = str(row.get("bestFrame") or "").strip().lower()
                        best_frame = raw_bf if (asset["kind"] == "video" and raw_bf in ("frame1", "frame2")) else None
                        updates[sha] = {
                            "sha256": sha,
                            "kind": asset["kind"],
                            "width": details.get("width"),
                            "height": details.get("height"),
                            "rotation": int(details.get("rotation") or 0),
                            "lowRes": bool(details.get("lowRes")),
                            "needsTranscode": bool(details.get("needsTranscode")),
                            "duration": details.get("duration"),
                            "description": desc.strip()[:MAX_DESCRIPTION_LEN],
                            "motion": asset["kind"] == "video" and row.get("motion") is True,
                            "sceneType": sem["sceneType"],
                            "genericSafe": sem["genericSafe"],
                            "hasSignage": row.get("hasSignage") is True if isinstance(row.get("hasSignage"), bool) else None,
                            "coverScore": cover_score,
                            "bestFrame": best_frame,
                            "blocked": None,
                            "source": "ai",
                            "analyzedAt": now,
                            "editedAt": None,
                        }
                        seen.add(code)
                    if updates:
                        with state_lock:
                            items.update(updates)
                            processed += len(updates)
                            data.update(processed=min(processed, total))
                            self._save(ident, data)
                    return seen

                batches = [media_assets[i:i + VISUAL_BATCH_SIZE] for i in range(0, len(media_assets), VISUAL_BATCH_SIZE)]

                def process_batch(batch):
                    with state_lock:
                        data.update(currentName=batch[0]["name"], currentStage="vision", processed=min(processed, total))
                        self._save(ident, data)
                    done_codes = set()
                    try:
                        done_codes = observe_group(batch)
                    except ModelResponseError:
                        done_codes = set()
                    missing_assets = [a for i, a in enumerate(batch, 1) if f"M{i}" not in done_codes]
                    for single in missing_assets:
                        with state_lock:
                            data.update(currentName=single["name"], currentStage="vision", processed=min(processed, total))
                            self._save(ident, data)
                        retry_codes = observe_group([single])
                        if not retry_codes:
                            raise ValueError(f"视觉模型未返回素材「{single['name']}」的画面描述，请点击重试。")

                if len(batches) > 1:
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        futures = [pool.submit(process_batch, batch) for batch in batches]
                        for fut in futures:
                            fut.result()
                elif batches:
                    process_batch(batches[0])

            # Step 3: Automatically pick the most representative cover (non-fatal, guaranteed fallback).
            try:
                data.update(currentName="优选机构封面", currentStage="cover", processed=min(processed, total))
                self._save(ident, data)
                if client is None and bool(self.app.models.public().get("configured")):
                    try:
                        client = self.app.models.client()
                    except Exception:
                        client = None
                self._refresh_auto_cover(ident, data, client=client, probed=probed)
            except Exception:
                pass

    def _refresh_auto_cover(self, ident, data, *, client=None, probed=None):
        """Select and persist an automatic representative cover without overriding manual selection."""
        try:
            value = self.app.library.get(ident)
        except Exception:
            return None
        enabled_media = [
            a for a in value.get("assets", [])
            if a.get("current") and a.get("enabled") and a.get("kind") in MEDIA_KINDS
        ]
        if not enabled_media:
            return None
        # Respect explicit manual cover selection when the chosen asset is still enabled.
        manual_id = value.get("coverAsset")
        if manual_id and any(a["id"] == manual_id for a in enabled_media):
            return None

        from institution_cover import select_visual_cover

        picked = select_visual_cover(self.app, value, data, client=client, probed=probed)
        if not picked:
            return None
        with self.app.transaction():
            latest = self.app.library.get(ident)
            latest_enabled = [
                a for a in latest.get("assets", [])
                if a.get("current") and a.get("enabled") and a.get("kind") in MEDIA_KINDS
            ]
            latest_manual = latest.get("coverAsset")
            if latest_manual and any(a["id"] == latest_manual for a in latest_enabled):
                return None
            if not any(a["id"] == picked["assetId"] for a in latest_enabled):
                return None
            latest["autoCover"] = picked
            self.write(self.app.library.path(ident), latest)
            if hasattr(self.app, "store"):
                self.app.store.sync_institution(ident)
        return picked

    def update_asset_analysis(self, ident, asset_id, *, description=None, motion=None):
        """Manually update one asset's visual summary and motion flag."""
        with self.app.transaction():
            value = self.app.library.get(ident)
            asset = next((a for a in value.get("assets", []) if a.get("current") and a["id"] == asset_id), None)
            if not asset:
                raise ValueError("素材不存在或已被新版本替代")
            if asset["kind"] not in MEDIA_KINDS:
                raise ValueError("仅支持修改视频或照片的画面摘要")
            text = str(description if description is not None else "").strip()
            if not text:
                raise ValueError("请填写画面摘要内容")
            if len(text) > MAX_DESCRIPTION_LEN:
                raise ValueError(f"画面摘要最多 {MAX_DESCRIPTION_LEN} 字")

            data = self._load(ident)
            sha = asset["sha256"]
            prev = data["items"].get(sha) or {}
            if not (prev.get("width") and prev.get("height")):
                try:
                    _, details = self._extract_local_asset(ident, asset)
                    prev = {
                        **prev,
                        "width": details.get("width"),
                        "height": details.get("height"),
                        "duration": details.get("duration"),
                    }
                except Exception:
                    pass
            now = time.time()
            from media_normalize import classify_media_semantics
            sem = classify_media_semantics(text, asset.get("name", ""))
            data["items"][sha] = {
                **prev,
                "sha256": sha,
                "kind": asset["kind"],
                "description": text,
                "motion": bool(motion) if asset["kind"] == "video" else False,
                "sceneType": sem["sceneType"],
                "genericSafe": sem["genericSafe"],
                "blocked": None,
                "source": "manual",
                "analyzedAt": prev.get("analyzedAt") or now,
                "editedAt": now,
            }
            # Refresh top-level status if all enabled assets are now ready.
            enabled = [a for a in value.get("assets", []) if a.get("current") and a.get("enabled")]
            if enabled and all(self._asset_ready(a, data["items"].get(a["sha256"])) for a in enabled):
                data.update(status="ready", error=None, needsModel=False, completedAt=now)
            self._save(ident, data)
            return self.app.library.public(value, True)

    def cached_media_map(self, ident):
        """Return sha256 -> {description, motion, sceneType, genericSafe, lowRes} map for task execution reuse."""
        if not ident:
            return {}
        try:
            data = self._load(ident)
        except Exception:
            return {}
        from media_normalize import classify_media_semantics
        result = {}
        for sha, entry in (data.get("items") or {}).items():
            if not isinstance(entry, dict):
                continue
            desc = str(entry.get("description") or "").strip()
            if desc and entry.get("kind") in MEDIA_KINDS:
                sem = classify_media_semantics(
                    desc,
                    scene_type=entry.get("sceneType"),
                    generic_safe=entry.get("genericSafe") if isinstance(entry.get("genericSafe"), bool) else None,
                )
                result[sha] = {
                    "description": desc[:MAX_DESCRIPTION_LEN],
                    "motion": entry.get("kind") == "video" and entry.get("motion") is True,
                    "sceneType": sem["sceneType"],
                    "genericSafe": sem["genericSafe"],
                    "lowRes": bool(entry.get("lowRes")),
                }
        return result

    def seed_media_cache(self, task, folder):
        """Pre-populate task independent-media-review.json from institution cache."""
        ident = task.get("institutionId")
        if not ident:
            return 0
        cached = self.cached_media_map(ident)
        if not cached:
            return 0
        folder = Path(folder)
        cache_path = folder / "independent-media-review.json"
        stored = self.read(cache_path, {})
        if not isinstance(stored, dict):
            stored = {}
        inventory = self.read(folder / "inventory.json", {})
        files = inventory.get("files") if isinstance(inventory, dict) else None
        allowed_shas = {row.get("sha256") for row in files if isinstance(row, dict) and row.get("sha256")} if files else None
        seeded = 0
        for sha, value in cached.items():
            if allowed_shas is not None and sha not in allowed_shas:
                continue
            if sha not in stored:
                stored[sha] = value
                seeded += 1
        if seeded:
            self.write(cache_path, stored)
        return seeded
