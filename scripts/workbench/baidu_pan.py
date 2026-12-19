"""Baidu Netdisk (百度网盘开放平台) official OAuth 2.0 client & background import manager."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import posixpath
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any


SECRET_APP_KEY = "baidu_pan.app_key"
SECRET_SECRET_KEY = "baidu_pan.secret_key"
SECRET_ACCESS_TOKEN = "baidu_pan.access_token"
SECRET_REFRESH_TOKEN = "baidu_pan.refresh_token"
ALL_SECRET_SLOTS = (SECRET_APP_KEY, SECRET_SECRET_KEY, SECRET_ACCESS_TOKEN, SECRET_REFRESH_TOKEN)

OAUTH_AUTHORIZE_URL = "https://openapi.baidu.com/oauth/2.0/authorize"
OAUTH_TOKEN_URL = "https://openapi.baidu.com/oauth/2.0/token"
PAN_API_BASE = "https://pan.baidu.com/rest/2.0"
BAIDU_USER_AGENT = "pan.baidu.com"

ARCHIVE_FOLDER_NAME = "_已导入"
MAX_SCAN_FILES = 5000
DISK_RESERVE_BYTES = 5 * 1024 * 1024 * 1024  # 5 GiB safety headroom
TOKEN_REFRESH_MARGIN_SECONDS = 24 * 3600
MAX_CONCURRENT_JOBS = 2
DOWNLOAD_CHUNK_BYTES = 256 * 1024
MAX_FILE_RETRIES = 3

SUPPORTED_TEXT_EXTS = frozenset({".txt", ".md", ".docx", ".pdf"})
SUPPORTED_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"})
SUPPORTED_VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"})
SUPPORTED_MEDIA_EXTS = SUPPORTED_TEXT_EXTS | SUPPORTED_IMAGE_EXTS | SUPPORTED_VIDEO_EXTS
SENSITIVE_NAME_RE = re.compile(r"secret|credential|access.?key|凭据|密钥", re.I)

VIP_LABELS = {
    0: "普通账号",
    1: "普通会员 (VIP)",
    2: "超级会员 (SVIP)",
}

BAIDU_ERRNO_MESSAGES = {
    -6: "百度网盘授权已过期或失效，请前往「设置」重新授权绑定",
    -7: "网盘文件或文件夹名称包含非法字符",
    -8: "网盘目标路径已存在同名文件或目录",
    -9: "网盘目录不存在（首次使用请先在百度网盘向「我的应用数据/<应用目录>」转存资料）",
    110: "百度网盘授权令牌无效，请重新授权",
    111: "百度网盘授权令牌已过期，正在或需要重新授权",
    31023: "请求参数不正确",
    31024: "没有该目录的访问权限（仅支持访问「我的应用数据/<应用目录>」）",
    31034: "百度网盘接口触发频控，请稍后再试",
    31066: "所选网盘文件不存在或已被删除",
    31326: "触发百度网盘防盗链校验，请重试下载",
    31362: "下载签名校验失败，请重试",
    42001: "随机校验失败，请稍后重试",
}


class BaiduPanError(ValueError):
    """User-facing Baidu Netdisk integration error."""

    def __init__(self, message: str, errno: int | None = None):
        super().__init__(message)
        self.errno = errno


def normalize_app_dir(raw: str) -> str:
    """Normalize user-entered Baidu Netdisk app directory name."""
    text = str(raw or "").strip().replace("\\", "/")
    text = re.sub(r"^/+", "", text)
    for prefix in ("apps/", "我的应用数据/"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    text = text.strip("/")
    if not text:
        raise BaiduPanError("请填写百度网盘应用目录名（与开放平台应用名称一致）")
    if "/" in text or text in (".", "..") or ".." in text or any(ord(ch) < 32 for ch in text):
        raise BaiduPanError("应用目录名只需填写单级名称（例如：数智CLP），不能包含斜杠或特殊路径字符")
    if len(text) > 100:
        raise BaiduPanError("应用目录名长度不能超过 100 个字符")
    return text


def app_root_path(app_dir: str) -> str:
    return "/apps/" + normalize_app_dir(app_dir)


def normalize_pan_path(raw: str, app_dir: str) -> str:
    """Strictly validate and normalize a remote path inside /apps/<app_dir>."""
    root = app_root_path(app_dir)
    text = str(raw or "").strip().replace("\\", "/")
    if not text or text == "/":
        return root
    if text.startswith("我的应用数据/"):
        text = "/apps/" + text[len("我的应用数据/"):]
    elif text == "我的应用数据":
        return root
    if not text.startswith("/"):
        text = root + "/" + text
    norm = posixpath.normpath(text)
    if norm != root and not norm.startswith(root + "/"):
        raise BaiduPanError(f"只能访问应用专属目录（我的应用数据/{normalize_app_dir(app_dir)}）内的文件")
    return norm


def classify_media_file(filename: str, rel_parts: tuple[str, ...] = ()) -> tuple[bool, str, str]:
    """Return (supported, kind, skip_reason) aligned with workbench App.scan()."""
    if any(part.startswith(".") for part in rel_parts if part) or filename.startswith("."):
        return False, "other", "隐藏文件"
    if SENSITIVE_NAME_RE.search(filename):
        return False, "other", "包含敏感词，已按安全策略跳过"
    ext = Path(filename).suffix.lower()
    if ext in SUPPORTED_TEXT_EXTS:
        return True, "text", ""
    if ext in SUPPORTED_IMAGE_EXTS:
        return True, "image", ""
    if ext in SUPPORTED_VIDEO_EXTS:
        return True, "video", ""
    return False, "other", f"暂不支持的文件类型（{ext or '无后缀'}）"


def _safe_local_relpath(raw_rel: str) -> Path:
    parts = [p for p in str(raw_rel or "").replace("\\", "/").split("/") if p not in ("", ".", "..")]
    if not parts:
        raise BaiduPanError("网盘文件路径无效")
    cleaned = []
    for part in parts:
        # Remove control chars and path separators
        safe = re.sub(r"[\x00-\x1f]", "", part).strip()
        if not safe or safe in (".", ".."):
            raise BaiduPanError("网盘文件名包含非法路径片段")
        cleaned.append(safe)
    return Path(*cleaned)


class _KeepUAHTTPRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Preserve User-Agent & restrict redirects to http/https only."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme not in ("http", "https"):
            raise urllib.error.HTTPError(newurl, code, "不支持的重定向协议", headers, fp)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            ua = req.get_header("User-agent") or BAIDU_USER_AGENT
            new_req.add_unredirected_header("User-Agent", ua)
            rng = req.get_header("Range")
            if rng:
                new_req.add_unredirected_header("Range", rng)
        return new_req


def _default_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_KeepUAHTTPRedirectHandler())


class BaiduPanService:
    """Official Baidu Netdisk OAuth client and background institution import manager."""

    def __init__(
        self,
        app,
        read_fn,
        write_fn,
        *,
        opener_factory=None,
        recover: bool = True,
        disk_usage_fn=None,
    ):
        self.app = app
        self.read = read_fn
        self.write = write_fn
        self._opener_factory = opener_factory or _default_opener
        self._disk_usage = disk_usage_fn or shutil.disk_usage
        self._token_lock = threading.Lock()
        self._jobs_lock = threading.Lock()
        self._state_path = app.data / "baidu-pan-state.json"
        self._imports_path = app.data / "baidu-pan-imports.json"
        self._staging_root = app.data / "uploads" / "baidu_pan"
        self._cancel_events: dict[str, threading.Event] = {}
        self._active_threads: dict[str, threading.Thread] = {}
        if recover:
            self._recover_interrupted_jobs()

    # ---- Credentials & settings ----

    def _secrets_path(self) -> Path:
        return self.app.pc.directory() / "secrets.json"

    def _load_secrets(self) -> dict[str, Any]:
        data = self.read(self._secrets_path(), {})
        return data if isinstance(data, dict) else {}

    def _update_secrets(self, updates: dict[str, str | None]) -> None:
        with self.app.transaction():
            data = self._load_secrets()
            for key, val in updates.items():
                if val is None or val == "":
                    data.pop(key, None)
                else:
                    data[key] = str(val)
            self.app.pc.write(self._secrets_path(), data, private=True)

    def _load_state(self) -> dict[str, Any]:
        raw = self.read(self._state_path, {})
        return raw if isinstance(raw, dict) else {}

    def _save_state(self, state: dict[str, Any]) -> None:
        with self.app.transaction():
            self.write(self._state_path, state)

    def secret_values(self) -> list[str]:
        secrets = self._load_secrets()
        out = []
        for slot in ALL_SECRET_SLOTS:
            v = str(secrets.get(slot) or "").strip()
            if v:
                out.append(v)
        return out

    def public_settings(self) -> dict[str, Any]:
        secrets = self._load_secrets()
        st = self._load_state()
        app_key = str(secrets.get(SECRET_APP_KEY) or "").strip()
        secret_key = str(secrets.get(SECRET_SECRET_KEY) or "").strip()
        access_token = str(secrets.get(SECRET_ACCESS_TOKEN) or "").strip()
        refresh_token = str(secrets.get(SECRET_REFRESH_TOKEN) or "").strip()
        app_dir = str(st.get("appDir") or "").strip()
        configured = bool(app_key and secret_key and app_dir)
        authorized = bool(configured and access_token and refresh_token)
        vip_type = int(st.get("vipType") or 0)
        expires_at = float(st.get("expiresAt") or 0)
        display_dir = f"我的应用数据/{app_dir}" if app_dir else ""
        root_dir = f"/apps/{app_dir}" if app_dir else ""
        return {
            "configured": configured,
            "authorized": authorized,
            "appKeyConfigured": bool(app_key),
            "appKeyMasked": (app_key[:4] + "••••" + app_key[-4:]) if len(app_key) >= 10 else ("••••" if app_key else ""),
            "secretKeyConfigured": bool(secret_key),
            "appDir": app_dir,
            "rootPath": root_dir,
            "displayPath": display_dir,
            "accountName": str(st.get("accountName") or ""),
            "uk": str(st.get("uk") or ""),
            "vipType": vip_type,
            "vipLabel": VIP_LABELS.get(vip_type, "普通账号"),
            "isSvip": vip_type == 2,
            "expiresAt": expires_at,
            "authorizedAt": float(st.get("authorizedAt") or 0),
            "lastCheckedAt": float(st.get("lastCheckedAt") or 0),
            "defaultArchiveAfterImport": bool(st.get("defaultArchiveAfterImport", True)),
            "authorizeUrl": self._build_authorize_url(app_key) if configured else "",
        }

    def _build_authorize_url(self, app_key: str) -> str:
        params = urllib.parse.urlencode({
            "response_type": "code",
            "client_id": app_key,
            "redirect_uri": "oob",
            "scope": "basic,netdisk",
            "display": "popup",
        })
        return f"{OAUTH_AUTHORIZE_URL}?{params}"

    def save_config(self, values: dict[str, Any]) -> dict[str, Any]:
        secrets = self._load_secrets()
        st = self._load_state()
        app_dir = normalize_app_dir(values.get("appDir", st.get("appDir", "")))
        app_key = str(values.get("appKey") or "").strip() or str(secrets.get(SECRET_APP_KEY) or "").strip()
        secret_key = str(values.get("secretKey") or "").strip() or str(secrets.get(SECRET_SECRET_KEY) or "").strip()
        if not app_key:
            raise BaiduPanError("请填写百度网盘开放平台 AppKey")
        if not secret_key:
            raise BaiduPanError("请填写百度网盘开放平台 SecretKey")
        key_changed = (
            app_key != str(secrets.get(SECRET_APP_KEY) or "").strip()
            or secret_key != str(secrets.get(SECRET_SECRET_KEY) or "").strip()
        )
        updates: dict[str, str | None] = {
            SECRET_APP_KEY: app_key,
            SECRET_SECRET_KEY: secret_key,
        }
        if key_changed:
            updates[SECRET_ACCESS_TOKEN] = None
            updates[SECRET_REFRESH_TOKEN] = None
        self._update_secrets(updates)
        new_state = dict(st)
        new_state["appDir"] = app_dir
        if "defaultArchiveAfterImport" in values:
            new_state["defaultArchiveAfterImport"] = bool(values.get("defaultArchiveAfterImport"))
        if key_changed:
            new_state.update({"accountName": "", "uk": "", "vipType": 0, "expiresAt": 0, "authorizedAt": 0})
        self._save_state(new_state)
        return self.public_settings()

    def disconnect(self) -> dict[str, Any]:
        self._update_secrets({
            SECRET_ACCESS_TOKEN: None,
            SECRET_REFRESH_TOKEN: None,
        })
        st = self._load_state()
        st.update({"accountName": "", "uk": "", "vipType": 0, "expiresAt": 0, "authorizedAt": 0})
        self._save_state(st)
        return self.public_settings()

    # ---- HTTP & OAuth helpers ----

    def _http_json(
        self,
        url: str,
        *,
        method: str = "GET",
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        req_headers = {"User-Agent": BAIDU_USER_AGENT}
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        opener = self._opener_factory()
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            try:
                parsed = json.loads(body) if body else {}
            except json.JSONDecodeError:
                parsed = {}
            desc = parsed.get("error_description") or parsed.get("errmsg") or parsed.get("error") or str(exc.reason)
            raise BaiduPanError(f"百度网盘接口返回 HTTP {exc.code}：{desc}") from exc
        except urllib.error.URLError as exc:
            raise BaiduPanError(f"无法连接百度网盘服务：{exc.reason}") from exc
        except TimeoutError as exc:
            raise BaiduPanError("连接百度网盘超时，请稍后重试") from exc
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise BaiduPanError("百度网盘返回数据格式异常") from exc

    def _check_pan_errno(self, payload: dict[str, Any], *, action: str = "请求") -> dict[str, Any]:
        errno = payload.get("errno")
        if errno in (None, 0):
            return payload
        try:
            code = int(errno)
        except (TypeError, ValueError):
            code = -1
        msg = BAIDU_ERRNO_MESSAGES.get(code) or payload.get("errmsg") or f"错误码 {code}"
        raise BaiduPanError(f"{action}失败：{msg}", errno=code)

    def authorize(self, code: str) -> dict[str, Any]:
        auth_code = str(code or "").strip()
        if not auth_code:
            raise BaiduPanError("请粘贴从百度授权页面复制的授权码")
        secrets = self._load_secrets()
        st = self._load_state()
        app_key = str(secrets.get(SECRET_APP_KEY) or "").strip()
        secret_key = str(secrets.get(SECRET_SECRET_KEY) or "").strip()
        app_dir = str(st.get("appDir") or "").strip()
        if not (app_key and secret_key and app_dir):
            raise BaiduPanError("请先填写并保存 AppKey、SecretKey 和应用目录名")
        params = urllib.parse.urlencode({
            "grant_type": "authorization_code",
            "code": auth_code,
            "client_id": app_key,
            "client_secret": secret_key,
            "redirect_uri": "oob",
        })
        payload = self._http_json(f"{OAUTH_TOKEN_URL}?{params}")
        if payload.get("error"):
            desc = payload.get("error_description") or payload.get("error")
            raise BaiduPanError(f"授权码兑换失败：{desc}（授权码有效期较短且仅可用一次，请重新点击授权链接获取）")
        access_token = str(payload.get("access_token") or "").strip()
        refresh_token = str(payload.get("refresh_token") or "").strip()
        expires_in = int(payload.get("expires_in") or 2592000)
        if not access_token or not refresh_token:
            raise BaiduPanError("百度网盘未返回有效的访问令牌")
        now = time.time()
        self._update_secrets({
            SECRET_ACCESS_TOKEN: access_token,
            SECRET_REFRESH_TOKEN: refresh_token,
        })
        new_state = dict(st)
        new_state["expiresAt"] = now + expires_in
        new_state["authorizedAt"] = now
        self._save_state(new_state)
        # Fetch account profile & ensure directory
        info = self.test_connection(ensure_dir=True)
        return info

    def _get_valid_token(self, *, force_refresh: bool = False) -> str:
        secrets = self._load_secrets()
        st = self._load_state()
        access_token = str(secrets.get(SECRET_ACCESS_TOKEN) or "").strip()
        refresh_token = str(secrets.get(SECRET_REFRESH_TOKEN) or "").strip()
        if not access_token or not refresh_token:
            raise BaiduPanError("尚未绑定百度网盘账号，请先在「设置 → 百度网盘导入」完成授权")
        expires_at = float(st.get("expiresAt") or 0)
        now = time.time()
        if not force_refresh and expires_at > now + TOKEN_REFRESH_MARGIN_SECONDS:
            return access_token
        with self._token_lock:
            # Double-check after acquiring lock to avoid concurrent refresh clobbering refresh_token
            secrets = self._load_secrets()
            st = self._load_state()
            access_token = str(secrets.get(SECRET_ACCESS_TOKEN) or "").strip()
            refresh_token = str(secrets.get(SECRET_REFRESH_TOKEN) or "").strip()
            expires_at = float(st.get("expiresAt") or 0)
            now = time.time()
            if not force_refresh and expires_at > now + TOKEN_REFRESH_MARGIN_SECONDS:
                return access_token
            app_key = str(secrets.get(SECRET_APP_KEY) or "").strip()
            secret_key = str(secrets.get(SECRET_SECRET_KEY) or "").strip()
            if not (app_key and secret_key and refresh_token):
                raise BaiduPanError("百度网盘凭据不完整，请重新授权")
            params = urllib.parse.urlencode({
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": app_key,
                "client_secret": secret_key,
            })
            payload = self._http_json(f"{OAUTH_TOKEN_URL}?{params}")
            if payload.get("error"):
                desc = payload.get("error_description") or payload.get("error")
                raise BaiduPanError(f"自动续期百度网盘授权失败（{desc}），请前往「设置」重新授权")
            new_access = str(payload.get("access_token") or "").strip()
            new_refresh = str(payload.get("refresh_token") or refresh_token).strip()
            expires_in = int(payload.get("expires_in") or 2592000)
            if not new_access:
                raise BaiduPanError("自动续期百度网盘授权未返回有效令牌，请重新授权")
            self._update_secrets({
                SECRET_ACCESS_TOKEN: new_access,
                SECRET_REFRESH_TOKEN: new_refresh,
            })
            st["expiresAt"] = time.time() + expires_in
            self._save_state(st)
            return new_access

    def _pan_call(
        self,
        endpoint: str,
        params: dict[str, Any],
        *,
        method: str = "GET",
        form_data: dict[str, Any] | None = None,
        action: str = "调用百度网盘接口",
        allow_errno: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        for attempt in range(2):
            token = self._get_valid_token(force_refresh=(attempt == 1))
            query = dict(params)
            query["access_token"] = token
            url = f"{PAN_API_BASE}{endpoint}?{urllib.parse.urlencode(query)}"
            body = None
            headers = None
            if form_data is not None:
                body = urllib.parse.urlencode(form_data).encode("utf-8")
                headers = {"Content-Type": "application/x-www-form-urlencoded"}
            payload = self._http_json(url, method=method, data=body, headers=headers)
            errno = payload.get("errno")
            if errno in (110, 111, -6) and attempt == 0:
                continue
            if errno is not None and int(errno) in allow_errno:
                return payload
            return self._check_pan_errno(payload, action=action)
        raise BaiduPanError(f"{action}失败：百度网盘授权校验未通过，请重新授权")

    def _ensure_remote_dir(self, pan_path: str) -> None:
        """Create a directory inside /apps/<app_dir> if it does not exist yet."""
        self._pan_call(
            "/xpan/file",
            {"method": "create"},
            method="POST",
            form_data={"path": pan_path, "isdir": "1", "rtype": "0"},
            action="创建网盘目录",
            allow_errno=(-8,),
        )

    def test_connection(self, *, ensure_dir: bool = False) -> dict[str, Any]:
        uinfo = self._pan_call("/xpan/nas", {"method": "uinfo"}, action="读取百度网盘账号信息")
        st = self._load_state()
        app_dir = str(st.get("appDir") or "").strip()
        if not app_dir:
            raise BaiduPanError("请先配置百度网盘应用目录名")
        account_name = str(uinfo.get("netdisk_name") or uinfo.get("baidu_name") or "").strip()
        vip_type = int(uinfo.get("vip_type") or 0)
        st["accountName"] = account_name
        st["uk"] = str(uinfo.get("uk") or "")
        st["vipType"] = vip_type
        st["lastCheckedAt"] = time.time()
        self._save_state(st)

        root = app_root_path(app_dir)
        dir_exists = True
        dir_note = ""
        res = self._pan_call(
            "/xpan/file",
            {"method": "list", "dir": root, "start": 0, "limit": 1, "order": "name", "desc": 0, "web": 0},
            action="检测应用目录",
            allow_errno=(-9,),
        )
        if res.get("errno") == -9:
            if ensure_dir:
                try:
                    self._ensure_remote_dir(root)
                    dir_exists = True
                except BaiduPanError:
                    dir_exists = False
                    dir_note = f"授权已生效；首次使用时请在百度网盘中向「我的应用数据/{app_dir}」转存任意资料夹即可自动激活目录。"
            else:
                dir_exists = False
                dir_note = f"「我的应用数据/{app_dir}」目前为空或尚未生成，在百度网盘转存资料到此目录后即可浏览。"
        return {
            "ok": True,
            "dirExists": dir_exists,
            "dirNote": dir_note,
            "settings": self.public_settings(),
        }

    # ---- Directory browsing ----

    def list_dir(self, raw_path: str = "", *, start: int = 0, limit: int = 200) -> dict[str, Any]:
        st = self._load_state()
        app_dir = str(st.get("appDir") or "").strip()
        if not app_dir:
            raise BaiduPanError("尚未配置百度网盘应用目录，请先前往「设置」绑定")
        root = app_root_path(app_dir)
        target = normalize_pan_path(raw_path, app_dir)
        start = max(0, int(start))
        limit = max(1, min(500, int(limit)))
        res = self._pan_call(
            "/xpan/file",
            {
                "method": "list",
                "dir": target,
                "order": "name",
                "desc": 0,
                "start": start,
                "limit": limit,
                "web": 0,
                "folder": 0,
            },
            action="读取网盘目录",
            allow_errno=(-9,),
        )
        if res.get("errno") == -9:
            return {
                "path": target,
                "rootPath": root,
                "displayPath": target.replace("/apps/", "我的应用数据/", 1),
                "breadcrumbs": self._breadcrumbs(target, root, app_dir),
                "items": [],
                "dirMissing": True,
                "hasMore": False,
            }
        raw_items = res.get("list") or []
        items = []
        for row in raw_items:
            name = str(row.get("server_filename") or "")
            path = str(row.get("path") or "")
            is_dir = bool(int(row.get("isdir") or 0))
            if not name or name.startswith("."):
                continue
            if is_dir:
                items.append({
                    "fsId": str(row.get("fs_id") or ""),
                    "name": name,
                    "path": path,
                    "isDir": True,
                    "isArchive": (target == root and name == ARCHIVE_FOLDER_NAME),
                    "size": 0,
                    "mtime": int(row.get("server_mtime") or 0),
                    "supported": True,
                    "kind": "dir",
                    "skipReason": "",
                })
            else:
                supported, kind, reason = classify_media_file(name)
                items.append({
                    "fsId": str(row.get("fs_id") or ""),
                    "name": name,
                    "path": path,
                    "isDir": False,
                    "isArchive": False,
                    "size": int(row.get("size") or 0),
                    "mtime": int(row.get("server_mtime") or 0),
                    "supported": supported,
                    "kind": kind,
                    "skipReason": reason,
                })
        # Folders first (archive folder last among folders), then supported files, then unsupported
        items.sort(key=lambda x: (
            0 if (x["isDir"] and not x["isArchive"]) else 1 if x["isDir"] else 2 if x["supported"] else 3,
            x["name"].lower(),
        ))
        return {
            "path": target,
            "rootPath": root,
            "displayPath": target.replace("/apps/", "我的应用数据/", 1),
            "breadcrumbs": self._breadcrumbs(target, root, app_dir),
            "items": items,
            "dirMissing": False,
            "hasMore": len(raw_items) >= limit,
        }

    def _breadcrumbs(self, target: str, root: str, app_dir: str) -> list[dict[str, str]]:
        crumbs = [{"label": f"我的应用数据 / {app_dir}", "path": root}]
        if target == root:
            return crumbs
        rel = target[len(root) + 1:]
        cur = root
        for part in rel.split("/"):
            if not part:
                continue
            cur = cur + "/" + part
            crumbs.append({"label": part, "path": cur})
        return crumbs

    # ---- Import job persistence ----

    def _load_jobs(self) -> list[dict[str, Any]]:
        raw = self.read(self._imports_path, [])
        return raw if isinstance(raw, list) else []

    def _save_jobs(self, jobs: list[dict[str, Any]]) -> None:
        self.write(self._imports_path, jobs[-40:])

    def _recover_interrupted_jobs(self) -> None:
        with self._jobs_lock:
            jobs = self._load_jobs()
            changed = False
            for job in jobs:
                if job.get("status") in ("queued", "scanning", "downloading", "importing"):
                    job["status"] = "failed"
                    job["error"] = "工作台曾重新启动，导入任务已中断，请重新发起导入"
                    job["updatedAt"] = time.time()
                    changed = True
                    staging = self._staging_root / str(job.get("id") or "")
                    if staging.is_dir():
                        shutil.rmtree(staging, ignore_errors=True)
            if changed:
                self._save_jobs(jobs)

    def all_jobs(self) -> list[dict[str, Any]]:
        with self._jobs_lock:
            return [dict(j) for j in reversed(self._load_jobs())]

    def get_job(self, job_id: str) -> dict[str, Any]:
        with self._jobs_lock:
            for job in self._load_jobs():
                if job.get("id") == job_id:
                    return dict(job)
        raise BaiduPanError("导入任务不存在")

    def active_any(self) -> bool:
        with self._jobs_lock:
            return any(j.get("status") in ("queued", "scanning", "downloading", "importing") for j in self._load_jobs())

    def active_for_institution(self, institution_id: str) -> dict[str, Any] | None:
        with self._jobs_lock:
            for job in reversed(self._load_jobs()):
                if job.get("institutionId") == institution_id and job.get("status") in ("queued", "scanning", "downloading", "importing"):
                    return dict(job)
        return None

    def _update_job(self, job_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._jobs_lock:
            jobs = self._load_jobs()
            target = None
            for job in jobs:
                if job.get("id") == job_id:
                    job.update(fields)
                    job["updatedAt"] = time.time()
                    target = dict(job)
                    break
            if target is not None:
                self._save_jobs(jobs)
            return target

    def validate_import_request(self, paths: list[str] | Any) -> list[str]:
        """Validate auth state and requested paths before creating an institution or job."""
        settings = self.public_settings()
        if not settings["authorized"]:
            raise BaiduPanError("尚未绑定百度网盘账号，请先前往「设置 → 百度网盘导入」完成授权")
        if not isinstance(paths, list) or not paths:
            raise BaiduPanError("请至少选择 1 个百度网盘文件夹或文件")
        app_dir = settings["appDir"]
        root = app_root_path(app_dir)
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in paths:
            p = normalize_pan_path(str(raw or ""), app_dir)
            if p == root:
                raise BaiduPanError("请选择具体的机构文件夹或文件，不能直接导入整个应用根目录")
            if p not in seen:
                seen.add(p)
                normalized.append(p)
        # Drop nested paths whose ancestor folder is already selected
        pruned = [
            p for p in normalized
            if not any(other != p and p.startswith(other + "/") for other in normalized)
        ]
        return pruned

    def start_import(
        self,
        institution_id: str,
        paths: list[str],
        *,
        archive_after_import: bool | None = None,
        actor=None,
    ) -> dict[str, Any]:
        inst = self.app.library.get(institution_id)
        normalized_paths = self.validate_import_request(paths)
        settings = self.public_settings()
        if archive_after_import is None:
            archive_after_import = bool(settings.get("defaultArchiveAfterImport", True))

        with self._jobs_lock:
            jobs = self._load_jobs()
            active_jobs = [j for j in jobs if j.get("status") in ("queued", "scanning", "downloading", "importing")]
            if any(j.get("institutionId") == institution_id for j in active_jobs):
                raise BaiduPanError("这家机构正在从百度网盘拉取素材，请等待当前任务完成或取消后再试")
            if len(active_jobs) >= MAX_CONCURRENT_JOBS:
                raise BaiduPanError(f"当前已有 {len(active_jobs)} 个网盘导入任务在进行中，请稍候再发起新导入")

            now = time.time()
            job_id = uuid.uuid4().hex[:12]
            job = {
                "id": job_id,
                "institutionId": institution_id,
                "institutionName": inst.get("name", ""),
                "paths": normalized_paths,
                "displayPaths": [p.replace("/apps/", "我的应用数据/", 1) for p in normalized_paths],
                "archiveAfterImport": bool(archive_after_import),
                "isSvip": bool(settings.get("isSvip")),
                "status": "queued",
                "phaseText": "准备扫描百度网盘目录…",
                "totalFiles": 0,
                "downloadedFiles": 0,
                "skippedUnsupported": 0,
                "skippedDuplicate": 0,
                "failedFiles": 0,
                "totalBytes": 0,
                "downloadedBytes": 0,
                "speedBps": 0,
                "percent": 0,
                "currentFile": "",
                "warnings": [],
                "error": "",
                "importResult": None,
                "archived": False,
                "createdAt": now,
                "updatedAt": now,
                "completedAt": 0,
                "createdByName": getattr(actor, "display_name", "") if actor else "",
            }
            jobs.append(job)
            self._save_jobs(jobs)
            cancel_event = threading.Event()
            self._cancel_events[job_id] = cancel_event

        worker = threading.Thread(
            target=self._run_import_job,
            args=(job_id, cancel_event),
            name=f"baidu-pan-import-{job_id}",
            daemon=True,
        )
        self._active_threads[job_id] = worker
        worker.start()
        return job

    def cancel_import(self, job_id: str) -> dict[str, Any]:
        with self._jobs_lock:
            jobs = self._load_jobs()
            target = next((j for j in jobs if j.get("id") == job_id), None)
            if not target:
                raise BaiduPanError("导入任务不存在")
            if target.get("status") not in ("queued", "scanning", "downloading"):
                raise BaiduPanError("当前导入任务已结束或正在最后入库，无法取消")
            ev = self._cancel_events.get(job_id)
            if ev is not None:
                ev.set()
            target["phaseText"] = "正在取消导入…"
            target["updatedAt"] = time.time()
            self._save_jobs(jobs)
            return dict(target)

    # ---- Worker execution ----

    def _scan_selected_paths(
        self,
        paths: list[str],
        app_dir: str,
        existing_sources: dict[str, dict[str, Any]],
        current_asset_ids: set[str],
        cancel_event: threading.Event,
    ) -> tuple[list[dict[str, Any]], int, int, list[str]]:
        """Enumerate files from selected remote paths and filter out unsupported/unchanged files."""
        to_download: list[dict[str, Any]] = []
        skipped_unsupported = 0
        skipped_duplicate = 0
        warnings: list[str] = []
        seen_fsids: set[str] = set()
        multiple_roots = len(paths) > 1

        for selected in paths:
            if cancel_event.is_set():
                return [], skipped_unsupported, skipped_duplicate, warnings
            parent_dir = posixpath.dirname(selected)
            base_name = posixpath.basename(selected)
            # Determine if selected path is a folder or a single file by inspecting parent listing
            selected_entry = self._lookup_entry(parent_dir, selected)
            if selected_entry is None:
                warnings.append(f"未找到网盘路径：{selected.replace('/apps/', '我的应用数据/', 1)}")
                continue
            if not int(selected_entry.get("isdir") or 0):
                entries = [(selected_entry, base_name)]
            else:
                raw_files = self._listall_recursive(selected, cancel_event)
                entries = []
                for item in raw_files:
                    if int(item.get("isdir") or 0):
                        continue
                    item_path = str(item.get("path") or "")
                    if not item_path.startswith(selected + "/"):
                        continue
                    rel = item_path[len(selected) + 1:]
                    if multiple_roots:
                        rel = f"{base_name}/{rel}"
                    entries.append((item, rel))

            for item, rel_name in entries:
                if cancel_event.is_set():
                    return [], skipped_unsupported, skipped_duplicate, warnings
                fs_id = str(item.get("fs_id") or "")
                if not fs_id or fs_id in seen_fsids:
                    continue
                seen_fsids.add(fs_id)
                rel_parts = tuple(p for p in rel_name.split("/") if p)
                filename = str(item.get("server_filename") or posixpath.basename(rel_name))
                supported, kind, _reason = classify_media_file(filename, rel_parts)
                if not supported:
                    skipped_unsupported += 1
                    continue
                size = int(item.get("size") or 0)
                mtime = int(item.get("server_mtime") or 0)
                prev = existing_sources.get(fs_id)
                if (
                    isinstance(prev, dict)
                    and prev.get("assetId") in current_asset_ids
                    and int(prev.get("mtime") or -1) == mtime
                    and int(prev.get("size") or -1) == size
                ):
                    skipped_duplicate += 1
                    continue
                to_download.append({
                    "fsId": fs_id,
                    "path": str(item.get("path") or ""),
                    "name": filename,
                    "relName": rel_name,
                    "kind": kind,
                    "size": size,
                    "mtime": mtime,
                })
                if len(to_download) > MAX_SCAN_FILES:
                    raise BaiduPanError(f"单次导入文件数超过 {MAX_SCAN_FILES} 个，请分批选择更具体的机构子文件夹")
        return to_download, skipped_unsupported, skipped_duplicate, warnings

    def _lookup_entry(self, parent_dir: str, full_path: str) -> dict[str, Any] | None:
        start = 0
        limit = 500
        while True:
            res = self._pan_call(
                "/xpan/file",
                {"method": "list", "dir": parent_dir, "start": start, "limit": limit, "order": "name", "desc": 0, "web": 0},
                action="查找网盘目录项",
                allow_errno=(-9,),
            )
            if res.get("errno") == -9:
                return None
            rows = res.get("list") or []
            for row in rows:
                if str(row.get("path") or "") == full_path:
                    return row
            if len(rows) < limit:
                return None
            start += len(rows)

    def _listall_recursive(self, folder_path: str, cancel_event: threading.Event) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        start = 0
        limit = 1000
        while not cancel_event.is_set():
            res = self._pan_call(
                "/xpan/multimedia",
                {
                    "method": "listall",
                    "path": folder_path,
                    "recursion": 1,
                    "start": start,
                    "limit": limit,
                    "web": 0,
                },
                action="递归扫描网盘文件夹",
            )
            rows = res.get("list") or []
            collected.extend(rows)
            if len(collected) > MAX_SCAN_FILES * 2:
                raise BaiduPanError(f"所选文件夹内文件总数过多，请选择更具体的机构目录")
            has_more = int(res.get("has_more") or 0)
            cursor = int(res.get("cursor") or 0)
            if not has_more or not rows or cursor <= start:
                break
            start = cursor
        return collected

    def _fetch_dlinks(self, fsids: list[str]) -> dict[str, str]:
        dlinks: dict[str, str] = {}
        for i in range(0, len(fsids), 100):
            chunk = [int(x) for x in fsids[i:i + 100]]
            res = self._pan_call(
                "/xpan/multimedia",
                {"method": "filemetas", "fsids": json.dumps(chunk, separators=(",", ":")), "dlink": 1},
                action="获取文件下载链接",
            )
            for row in res.get("list") or []:
                fid = str(row.get("fs_id") or "")
                link = str(row.get("dlink") or "").strip()
                if fid and link:
                    dlinks[fid] = link
        return dlinks

    def _download_single_file(
        self,
        item: dict[str, Any],
        dlink: str,
        dest: Path,
        cancel_event: threading.Event,
        on_chunk,
    ) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        current_dlink = dlink
        expected_size = int(item.get("size") or 0)

        for attempt in range(MAX_FILE_RETRIES):
            if cancel_event.is_set():
                return
            if attempt > 0:
                time.sleep(min(2.0 * attempt, 5.0))
                refreshed = self._fetch_dlinks([item["fsId"]])
                if refreshed.get(item["fsId"]):
                    current_dlink = refreshed[item["fsId"]]
            token = self._get_valid_token()
            sep = "&" if "?" in current_dlink else "?"
            url = f"{current_dlink}{sep}{urllib.parse.urlencode({'access_token': token})}"
            offset = part.stat().st_size if part.is_file() else 0
            if expected_size > 0 and offset > expected_size:
                part.unlink(missing_ok=True)
                offset = 0
            headers = {"User-Agent": BAIDU_USER_AGENT}
            if offset > 0:
                headers["Range"] = f"bytes={offset}-"
            req = urllib.request.Request(url, headers=headers, method="GET")
            opener = self._opener_factory()
            try:
                with opener.open(req, timeout=60.0) as resp:
                    status = getattr(resp, "status", 200)
                    # If server ignored Range and returned 200, restart from 0
                    if offset > 0 and status == 200:
                        on_chunk(-offset)
                        offset = 0
                        mode = "wb"
                    else:
                        mode = "ab" if offset > 0 else "wb"
                    with part.open(mode) as out:
                        while True:
                            if cancel_event.is_set():
                                return
                            buf = resp.read(DOWNLOAD_CHUNK_BYTES)
                            if not buf:
                                break
                            out.write(buf)
                            on_chunk(len(buf))
                actual_size = part.stat().st_size if part.is_file() else 0
                if expected_size > 0 and actual_size != expected_size:
                    raise BaiduPanError(f"文件下载不完整（预期 {expected_size} 字节，实际 {actual_size} 字节）")
                part.replace(dest)
                return
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, BaiduPanError) as exc:
                if cancel_event.is_set():
                    return
                if attempt + 1 >= MAX_FILE_RETRIES:
                    raise BaiduPanError(f"下载文件「{item['name']}」失败：{exc}") from exc

    def _archive_remote_paths(self, paths: list[str], app_dir: str) -> tuple[bool, str]:
        root = app_root_path(app_dir)
        archive_dir = f"{root}/{ARCHIVE_FOLDER_NAME}"
        movable = [p for p in paths if p != archive_dir and not p.startswith(archive_dir + "/")]
        if not movable:
            return False, ""
        try:
            self._ensure_remote_dir(archive_dir)
            filelist = [
                {"path": p, "dest": archive_dir, "newname": posixpath.basename(p), "ondup": "newcopy"}
                for p in movable
            ]
            self._pan_call(
                "/xpan/file",
                {"method": "filemanager", "opera": "move"},
                method="POST",
                form_data={"async": "0", "filelist": json.dumps(filelist, ensure_ascii=False)},
                action="归档网盘源目录",
            )
            return True, ""
        except BaiduPanError as exc:
            return False, f"素材已入库，但自动移入「{ARCHIVE_FOLDER_NAME}」失败：{exc}"

    def _run_import_job(self, job_id: str, cancel_event: threading.Event) -> None:
        staging_dir = self._staging_root / job_id
        try:
            job = self.get_job(job_id)
            inst_id = job["institutionId"]
            inst = self.app.library.get(inst_id)
            st = self._load_state()
            app_dir = str(st.get("appDir") or "").strip()
            existing_sources = inst.get("baiduSources") or {}
            current_asset_ids = {a["id"] for a in inst.get("assets", []) if a.get("current")}

            self._update_job(job_id, status="scanning", phaseText="正在扫描百度网盘目录与过滤素材…")
            items, skipped_unsup, skipped_dup, warnings = self._scan_selected_paths(
                job["paths"], app_dir, existing_sources, current_asset_ids, cancel_event
            )
            if cancel_event.is_set():
                self._update_job(job_id, status="cancelled", phaseText="已取消网盘导入", completedAt=time.time())
                return

            total_bytes = sum(int(x.get("size") or 0) for x in items)
            if not items:
                msg = (
                    f"所选目录中的 {skipped_dup} 个素材均已导入且无变化"
                    if skipped_dup
                    else "所选目录中没有可用的视频、照片或介绍文档"
                )
                self._update_job(
                    job_id,
                    status="completed",
                    phaseText=msg,
                    totalFiles=0,
                    downloadedFiles=0,
                    skippedUnsupported=skipped_unsup,
                    skippedDuplicate=skipped_dup,
                    totalBytes=0,
                    downloadedBytes=0,
                    percent=100,
                    warnings=warnings,
                    importResult={"added": 0, "updated": 0, "unchanged": skipped_dup},
                    completedAt=time.time(),
                )
                return

            # Check available disk space before starting download
            self._staging_root.mkdir(parents=True, exist_ok=True)
            usage = self._disk_usage(self._staging_root)
            if usage.free < total_bytes + DISK_RESERVE_BYTES:
                need_gb = (total_bytes + DISK_RESERVE_BYTES) / (1024 ** 3)
                free_gb = usage.free / (1024 ** 3)
                raise BaiduPanError(
                    f"服务器磁盘剩余空间不足（当前剩余 {free_gb:.1f} GB，本次拉取含安全余量需要 {need_gb:.1f} GB），请先清理空间或扩容磁盘"
                )

            self._update_job(
                job_id,
                status="downloading",
                phaseText=f"正在获取 {len(items)} 个文件的下载通道…",
                totalFiles=len(items),
                skippedUnsupported=skipped_unsup,
                skippedDuplicate=skipped_dup,
                totalBytes=total_bytes,
                warnings=warnings,
            )

            dlinks = self._fetch_dlinks([x["fsId"] for x in items])
            staging_dir.mkdir(parents=True, exist_ok=True)
            staging_resolved = staging_dir.resolve()

            # Refresh VIP level for concurrency selection
            is_svip = bool(self._load_state().get("vipType") == 2)
            max_workers = 3 if is_svip else 1

            progress_lock = threading.Lock()
            downloaded_bytes = 0
            downloaded_files = 0
            started_at = time.monotonic()
            last_persist = 0.0
            current_file = items[0]["name"]

            def report_progress(delta_bytes: int = 0, *, file_done: str | None = None, file_start: str | None = None, force: bool = False):
                nonlocal downloaded_bytes, downloaded_files, last_persist, current_file
                now_mono = time.monotonic()
                with progress_lock:
                    downloaded_bytes = max(0, downloaded_bytes + delta_bytes)
                    if file_done is not None:
                        downloaded_files += 1
                    if file_start is not None:
                        current_file = file_start
                    if not force and (now_mono - last_persist) < 0.45:
                        return
                    last_persist = now_mono
                    elapsed = max(0.2, now_mono - started_at)
                    speed = int(downloaded_bytes / elapsed)
                    pct = int(min(99, round(downloaded_bytes * 100 / total_bytes))) if total_bytes > 0 else int(min(99, round(downloaded_files * 100 / len(items))))
                    snap_files = downloaded_files
                    snap_bytes = downloaded_bytes
                    snap_file = current_file
                self._update_job(
                    job_id,
                    downloadedFiles=snap_files,
                    downloadedBytes=snap_bytes,
                    speedBps=speed,
                    percent=pct,
                    currentFile=snap_file,
                    phaseText=f"正在拉取素材 {snap_files}/{len(items)}：{snap_file}",
                )

            def download_task(entry: dict[str, Any]) -> tuple[dict[str, Any], Path]:
                if cancel_event.is_set():
                    return entry, staging_dir
                rel_path = _safe_local_relpath(entry["relName"])
                dest = (staging_dir / rel_path).resolve()
                if not dest.is_relative_to(staging_resolved):
                    raise BaiduPanError(f"非法文件路径：{entry['relName']}")
                link = dlinks.get(entry["fsId"])
                if not link:
                    refreshed = self._fetch_dlinks([entry["fsId"]])
                    link = refreshed.get(entry["fsId"])
                if not link:
                    raise BaiduPanError(f"无法获取文件「{entry['name']}」的下载地址")
                report_progress(file_start=entry["name"])
                self._download_single_file(entry, link, dest, cancel_event, lambda n: report_progress(n))
                if not cancel_event.is_set():
                    report_progress(file_done=entry["name"], force=True)
                return entry, dest

            downloaded_entries: list[tuple[dict[str, Any], Path]] = []
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = [pool.submit(download_task, entry) for entry in items]
                for fut in as_completed(futures):
                    entry, dest = fut.result()
                    if not cancel_event.is_set():
                        downloaded_entries.append((entry, dest))

            if cancel_event.is_set():
                self._update_job(job_id, status="cancelled", phaseText="已取消网盘导入", completedAt=time.time())
                return

            self._update_job(job_id, status="importing", phaseText="下载完成，正在写入机构资料库并启动整理…", percent=99)
            result = self.app.library.add_source(inst_id, str(staging_dir))

            # Record fs_id -> asset mapping for future deduplication before download
            self._record_baidu_sources(inst_id, downloaded_entries, result)

            archived = False
            if job.get("archiveAfterImport"):
                archived, warn = self._archive_remote_paths(job["paths"], app_dir)
                if warn:
                    warnings.append(warn)

            ir = result.get("importResult") or {"added": 0, "updated": 0, "unchanged": 0}
            ir["unchanged"] = int(ir.get("unchanged") or 0) + skipped_dup
            done_text = f"导入完成：新增 {ir['added']} 个，更新 {ir['updated']} 个，跳过 {ir['unchanged']} 个"
            if archived:
                done_text += f"；网盘源目录已移入「{ARCHIVE_FOLDER_NAME}」"
            self._update_job(
                job_id,
                status="completed",
                phaseText=done_text,
                downloadedFiles=len(items),
                downloadedBytes=total_bytes,
                percent=100,
                speedBps=0,
                warnings=warnings,
                importResult=ir,
                archived=archived,
                completedAt=time.time(),
            )
        except Exception as exc:
            if cancel_event.is_set():
                self._update_job(job_id, status="cancelled", phaseText="已取消网盘导入", completedAt=time.time())
            else:
                self._update_job(
                    job_id,
                    status="failed",
                    phaseText="网盘导入未完成",
                    error=str(exc),
                    speedBps=0,
                    completedAt=time.time(),
                )
        finally:
            if staging_dir.is_dir():
                shutil.rmtree(staging_dir, ignore_errors=True)
            with self._jobs_lock:
                self._cancel_events.pop(job_id, None)
                self._active_threads.pop(job_id, None)

    def _record_baidu_sources(
        self,
        institution_id: str,
        downloaded_entries: list[tuple[dict[str, Any], Path]],
        library_result: dict[str, Any],
    ) -> None:
        assets = sorted(library_result.get("assets") or [], key=lambda a: float(a.get("added") or 0))
        by_name: dict[str, dict[str, Any]] = {}
        for asset in assets:
            by_name[str(asset.get("name") or "").lower()] = asset
            if asset.get("originalName"):
                by_name[str(asset.get("originalName") or "").lower()] = asset
        mapping: dict[str, dict[str, Any]] = {}
        for entry, _dest in downloaded_entries:
            rel_norm = _safe_local_relpath(entry["relName"]).as_posix().lower()
            matched = by_name.get(rel_norm)
            if matched:
                mapping[entry["fsId"]] = {
                    "assetId": matched["id"],
                    "mtime": int(entry.get("mtime") or 0),
                    "size": int(entry.get("size") or 0),
                    "path": entry.get("path", ""),
                }
        if not mapping:
            return
        with self.app.transaction():
            value = self.app.library.get(institution_id)
            sources = value.setdefault("baiduSources", {})
            sources.update(mapping)
            self.write(self.app.library.path(institution_id), value)
