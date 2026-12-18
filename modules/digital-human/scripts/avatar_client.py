"""Volcengine visual async tasks with durable state and selectable audio handoff."""
import ast
import base64
import contextlib
import hashlib
import http.client
import io
import json
import os
import random
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from common import access_keys, now, sanitized, save_state

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'scripts'))
from file_transfer import (
    effective_url_expires,
    oss_delete_object,
    oss_presign_get,
    oss_put_object,
    require_tmpfile_allowed,
    storage_settings,
    tmpfile_audio,
)

RETRYABLE_SUBMIT_CODES = frozenset({50429, 50430, 50500, 50501})
BILLING_OR_AUTH_SUBMIT_CODES = frozenset({50400, 50401, 50403, 50411, 50412, 50413, 100009, 100010, 100013})
MAX_SUBMIT_RATE_RETRIES = 4


def _is_billing_or_auth_response(code, response) -> bool:
    if code in BILLING_OR_AUTH_SUBMIT_CODES:
        return True
    text = json.dumps(response, ensure_ascii=False).lower() if isinstance(response, dict) else str(response or "").lower()
    return any(
        tok in text
        for tok in (
            "insufficientbalance",
            "accountarrears",
            "余额不足",
            "欠费",
            "signaturedoesnotmatch",
            "invalidaccesskey",
            "accessdenied",
        )
    )


@contextlib.contextmanager
def _defer_sigterm():
    """Defer SIGTERM during the HTTP submit -> save_state(task_id) critical section."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, 'SIGTERM'):
        yield
        return
    received = []
    previous = signal.getsignal(signal.SIGTERM)

    def _handler(signum, frame):
        received.append((signum, frame))

    signal.signal(signal.SIGTERM, _handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
        if received:
            if callable(previous):
                previous(*received[0])
            elif previous == signal.SIG_DFL:
                os.kill(os.getpid(), signal.SIGTERM)


def _oss_credentials(cfg):
    storage = (cfg or {}).get('storage') or {}
    ak = os.environ.get('OSS_ACCESS_KEY_ID', '').strip() or str(storage.get('oss_ak') or '').strip()
    sk = os.environ.get('OSS_ACCESS_KEY_SECRET', '').strip() or str(storage.get('oss_sk') or '').strip()
    return ak, sk


class AvatarClient:
    def __init__(self, cfg):
        from volcengine.visual.VisualService import VisualService
        self.cfg = cfg
        self.ak, self.sk = access_keys(cfg)
        self.service = VisualService()
        self.service.set_ak(self.ak)
        self.service.set_sk(self.sk)
        self.service.set_scheme("https")

    def call(self, action, payload):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                value = getattr(self.service, action)(payload)
                return value if isinstance(value, dict) else json.loads(value)
            except Exception as error:
                message = str(error)
                try:
                    value = ast.literal_eval(message)
                    parsed = json.loads(value.decode() if isinstance(value, bytes) else value)
                    if isinstance(parsed, dict):
                        return parsed
                except (ValueError, SyntaxError, TypeError, UnicodeError):
                    pass
                raise RuntimeError(sanitized(message, (self.ak, self.sk))) from None

    def query(self, task_id):
        return self.call("cv_sync2async_get_result", {"req_key": self.cfg["avatar"]["req_key"], "task_id": task_id})

    def _tos_credentials(self):
        ak = os.environ.get("TOS_ACCESS_KEY_ID", "").strip() or self.ak
        sk = os.environ.get("TOS_SECRET_ACCESS_KEY", "").strip() or self.sk
        return ak, sk

    def storage_client(self):
        import tos
        settings = storage_settings(self.cfg.get("storage"))
        tos_ak, tos_sk = self._tos_credentials()
        return tos.TosClientV2(tos_ak, tos_sk, settings["endpoint"], settings["region"])

    def cleanup(self, directory, state):
        entry = state.get("upload")
        if not entry or entry.get("deleted"):
            return
        provider = entry.get("provider", "tos")
        if provider == "tmpfile":
            # Anonymous files expire on the service; do not claim remote deletion.
            (Path(directory) / "transfer-link.json").unlink(missing_ok=True)
            entry["local_link_removed"] = True
            save_state(directory, state)
            return
        if provider == "oss":
            oss_ak, oss_sk = _oss_credentials(self.cfg)
            try:
                endpoint = entry.get("endpoint") or storage_settings(self.cfg.get("storage")).get("endpoint")
                oss_delete_object(entry["bucket"], entry["key"], endpoint, oss_ak, oss_sk)
                entry["deleted"] = True
                entry.pop("cleanup_error", None)
            except Exception as error:
                entry["cleanup_error"] = sanitized(str(error), (self.ak, self.sk, oss_ak, oss_sk))
            save_state(directory, state)
            return
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.storage_client().delete_object(entry["bucket"], entry["key"])
            entry["deleted"] = True
            entry.pop("cleanup_error", None)
        except Exception as error:
            tos_ak, tos_sk = self._tos_credentials()
            entry["cleanup_error"] = sanitized(str(error), (self.ak, self.sk, tos_ak, tos_sk))
        save_state(directory, state)

    def _upload_tos(self, directory, state, settings, *, fallback_from=None):
        import tos
        expires = effective_url_expires(settings.get("url_expires_seconds"))
        if not state.get("upload") or state["upload"].get("provider") != "tos":
            state["upload"] = {
                "provider": "tos",
                "bucket": settings["bucket"],
                "key": settings["prefix"].rstrip("/") + "/" + uuid.uuid4().hex + "/narration.mp3",
                "expires_seconds": expires,
                "deleted": False,
            }
            if fallback_from:
                state["upload"]["fallback_from"] = fallback_from
        save_state(directory, state)
        last_error = None
        for attempt in range(3):
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    storage = self.storage_client()
                    storage.put_object_from_file(state["upload"]["bucket"], state["upload"]["key"],
                                                 state["submitted_audio"], content_type="audio/mpeg")
                    return storage.pre_signed_url(tos.HttpMethodType.Http_Method_Get,
                        bucket=state["upload"]["bucket"], key=state["upload"]["key"],
                        expires=expires).signed_url
            except Exception as error:
                last_error = error
                if attempt < 2:
                    time.sleep(1 + 2 * attempt)
        tos_ak, tos_sk = self._tos_credentials()
        raise RuntimeError("TOS 音频上传失败：" + sanitized(str(last_error), (self.ak, self.sk, tos_ak, tos_sk))) from None

    def _upload_oss(self, directory, state, settings, *, fallback_from=None):
        oss_ak, oss_sk = _oss_credentials(self.cfg)
        if not (oss_ak and oss_sk):
            raise RuntimeError("请先在工作台设置中保存阿里云 OSS 的 AccessKey ID 和 AccessKey Secret。")
        expires = effective_url_expires(settings.get("url_expires_seconds"))
        if not state.get("upload") or state["upload"].get("provider") != "oss":
            state["upload"] = {
                "provider": "oss",
                "bucket": settings["bucket"],
                "endpoint": settings["endpoint"],
                "key": settings["prefix"].rstrip("/") + "/" + uuid.uuid4().hex + "/narration.mp3",
                "expires_seconds": expires,
                "deleted": False,
            }
            if fallback_from:
                state["upload"]["fallback_from"] = fallback_from
        save_state(directory, state)
        last_error = None
        for attempt in range(3):
            try:
                oss_put_object(
                    state["upload"]["bucket"],
                    state["upload"]["key"],
                    state["submitted_audio"],
                    settings["endpoint"],
                    oss_ak,
                    oss_sk,
                )
                return oss_presign_get(
                    state["upload"]["bucket"],
                    state["upload"]["key"],
                    settings["endpoint"],
                    oss_ak,
                    oss_sk,
                    expires=expires,
                )
            except Exception as error:
                last_error = error
                if attempt < 2:
                    time.sleep(1 + 2 * attempt)
        raise RuntimeError("OSS 音频上传失败：" + sanitized(str(last_error), (self.ak, self.sk, oss_ak, oss_sk))) from None

    def _download_video(self, url, target):
        temporary = target.with_suffix(".download")
        last_error = None
        for attempt in range(3):
            try:
                temporary.unlink(missing_ok=True)
                with urllib.request.urlopen(url, timeout=120) as response, temporary.open("wb") as out:
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        out.write(chunk)
                if not temporary.is_file() or not temporary.stat().st_size:
                    raise RuntimeError("下载的数字人视频为空")
                temporary.replace(target)
                return
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException, RuntimeError) as error:
                last_error = error
                temporary.unlink(missing_ok=True)
                if attempt < 2:
                    time.sleep(2 * (attempt + 1))
        raise RuntimeError("数字人成片下载失败（已重试 3 次），可稍后恢复查询：" + sanitized(str(last_error), (self.ak, self.sk, url))) from None

    def submit(self, directory, state):
        if state.get("task_id"):
            return
        if state["phase"] in ("submitting", "submission_unknown"):
            raise RuntimeError("上次提交状态不明，不能自动重提。先核查请求记录，取得任务ID后再继续。")
        if state.get("qa_status") not in ("passed", "reviewed"):
            raise RuntimeError("配音核对尚未通过，不能提交视频。")
        if hashlib.sha256(Path(state["submitted_audio"]).read_bytes()).hexdigest() != state["submitted_audio_sha256"]:
            raise RuntimeError("提交音频在核验后发生变化，先重新核验。")
        if hashlib.sha256(Path(state["image"]).read_bytes()).hexdigest() != state["image_sha256"]:
            raise RuntimeError("人物图在准备后发生变化，先核对新的图像。")
        deploy_mode = os.environ.get("MONTAGE_WORKBENCH_MODE", "local")
        settings = storage_settings(self.cfg.get("storage"), deploy_mode=deploy_mode)
        require_tmpfile_allowed(settings, deploy_mode=deploy_mode)
        if settings["provider"] == "tmpfile":
            url = None
            last_error = None
            for attempt in range(3):
                try:
                    url, state["upload"] = tmpfile_audio(directory, state["submitted_audio"])
                    save_state(directory, state)
                    break
                except RuntimeError as error:
                    last_error = error
                    if attempt < 2:
                        time.sleep(1 + 2 * attempt)
            if url is None:
                raw_storage = self.cfg.get("storage") or {}
                tos_ak, tos_sk = self._tos_credentials()
                if raw_storage.get("bucket") and tos_ak and tos_sk:
                    tos_cfg = storage_settings({**raw_storage, "provider": "tos"})
                    url = self._upload_tos(directory, state, tos_cfg, fallback_from="tmpfile")
                else:
                    raise last_error
        elif settings["provider"] == "oss":
            url = self._upload_oss(directory, state, settings)
        else:
            url = self._upload_tos(directory, state, settings)
        avatar = self.cfg["avatar"]
        body = {"req_key": avatar["req_key"], "binary_data_base64": [base64.b64encode(
                    Path(state["image"]).read_bytes()).decode()], "audio_url": url,
                "prompt": avatar["prompt"], "enable_watermark": avatar["enable_watermark"]}
        account_id = os.environ.get("MONTAGE_AVATAR_ACCOUNT_ID", "").strip() or "main"
        pool_failover = os.environ.get("MONTAGE_AVATAR_POOL_FAILOVER", "").strip() == "1"
        max_retries = 1 if pool_failover else MAX_SUBMIT_RATE_RETRIES
        state["avatar_account_id"] = account_id
        response = None
        for attempt in range(max_retries + 1):
            with _defer_sigterm():
                state["phase"] = "submitting"
                state["avatar_account_id"] = account_id
                save_state(directory, state)
                try:
                    response = self.call("cv_sync2async_submit_task", body)
                except Exception as error:
                    state["phase"] = "submission_unknown"
                    state["error"] = sanitized(str(error), (self.ak, self.sk, url))
                    state["submission_unknown_at"] = now()
                    save_state(directory, state)
                    raise RuntimeError(state["error"]) from None
                state["submit_response"] = sanitized(response, (self.ak, self.sk, url))
                code = response.get("code")
                task_id = (response.get("data") or {}).get("task_id")
                if code == 10000 and task_id:
                    state.update(task_id=task_id, phase="generating", avatar_account_id=account_id)
                    state.pop("error", None)
                    save_state(directory, state)
                    return
                if code in RETRYABLE_SUBMIT_CODES and not task_id and attempt < max_retries:
                    # Explicit transient rate-limit/gateway refusal without creating a task: safe to retry.
                    state["phase"] = "audio_ready"
                    state["submit_retries"] = attempt + 1
                    save_state(directory, state)
                else:
                    state["phase"] = "submit_rejected"
                    save_state(directory, state)
                    self.cleanup(directory, state)
                    detail_json = json.dumps(state["submit_response"], ensure_ascii=False)
                    if code in (50429, 50430) and not task_id:
                        raise RuntimeError(f"[AVATAR_RATE_LIMITED code={code} account={account_id}] 提交限流：{detail_json}")
                    if _is_billing_or_auth_response(code, state["submit_response"]) and not task_id:
                        raise RuntimeError(f"[AVATAR_BILLING_ERROR code={code} account={account_id}] 账号异常或余额不足：{detail_json}")
                    raise RuntimeError("提交被拒绝：" + detail_json)
            if code == 50430:
                # Account-level concurrent task cap reached: wait calmly instead of hammering SubmitTask.
                delay = (4.0 if pool_failover else min(45.0, 10.0 * (attempt + 1))) + random.uniform(0.5, 1.5)
            else:
                delay = min(30.0, (2.0 ** (attempt + 1))) + random.uniform(0.2, 0.8)
            time.sleep(delay)

    def poll(self, directory, state, wait_seconds=180, poll_interval=7):
        if not state.get("task_id"):
            raise RuntimeError("尚无 task_id；不能恢复查询。")
        poll_interval = max(4.0, min(15.0, float(poll_interval)))
        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        while True:
            try:
                response = self.query(state["task_id"])
            except RuntimeError as error:
                state["last_query_error"] = str(error)
                save_state(directory, state)
                return False
            data = response.get("data") or {}
            status = data.get("status")
            code = response.get("code")
            state.setdefault("polls", []).append({"at": now(), "response": sanitized(response, (self.ak, self.sk))})
            save_state(directory, state)
            print(json.dumps({"task_id": state["task_id"], "code": code, "status": status},
                             ensure_ascii=False), flush=True)
            if code == 10000 and status == "done" and data.get("video_url"):
                target = Path(directory) / "provider-video.mp4"
                self._download_video(data["video_url"], target)
                state["phase"] = "downloaded"
                save_state(directory, state)
                self.cleanup(directory, state)
                return True
            if ((code not in (10000, 50429, 50430, 50500, 50501)) or
                    status in ("expired", "not_found") or
                    (status == "done" and code == 10000)):
                state["phase"] = "failed"
                save_state(directory, state)
                self.cleanup(directory, state)
                raise RuntimeError("视频任务失败或未返回视频：" + json.dumps(sanitized(response), ensure_ascii=False))
            step_sleep = (15.0 + random.uniform(0.5, 2.5)) if code in (50429, 50430) else poll_interval
            if time.monotonic() + step_sleep > deadline:
                return False
            time.sleep(step_sleep)
