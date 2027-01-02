"""Per-person opening & closing hook libraries, cost estimation, and prebaked opening asset manifests."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import random
import re
from typing import Any
import uuid


OPENING_AVATAR_COST_PER_SECOND = 0.5
DEFAULT_CHARS_PER_SECOND = 4.0
MIN_ESTIMATED_OPENING_SECONDS = 4.0
OPENING_PAUSE_SECONDS = 0.24

DEFAULT_PERSON_OPENING_HOOKS: list[dict[str, Any]] = [
    {"id": "poh-01", "text": "正在给家里长辈挑养老院的，今天{人物}带你实地看一家。", "builtin": True},
    {"id": "poh-02", "text": "想给父母找家住得舒心的养老院，今天{人物}带你去看看。", "builtin": True},
    {"id": "poh-03", "text": "不少子女都在打听养老院怎么选，今天{人物}带你实地逛逛。", "builtin": True},
    {"id": "poh-04", "text": "替家里老人操心养老去处的，今天{人物}先替你踩踩点。", "builtin": True},
    {"id": "poh-05", "text": "想看看现在靠谱的养老院里啥样，今天{人物}带你走进看看。", "builtin": True},
    {"id": "poh-06", "text": "给长辈选养老院怕走弯路的，今天{人物}带你实地探一家。", "builtin": True},
    {"id": "poh-07", "text": "打算给爸妈多对比几家养老院的，今天{人物}带你看看这家。", "builtin": True},
    {"id": "poh-08", "text": "家里长辈想找个踏实养老地方的，今天{人物}带你实地了解。", "builtin": True},
    {"id": "poh-09", "text": "总在手机刷到养老院却没实地看过的，今天{人物}带你逛一家。", "builtin": True},
    {"id": "poh-10", "text": "准备带长辈实地看养老院的，今天{人物}先带你提前看看。", "builtin": True},
]

DEFAULT_PERSON_CLOSING_HOOKS: list[dict[str, Any]] = [
    {"id": "pch-01", "text": "想了解这家养老院收费和房型的，评论区留言养老院，我发你详细资料。", "builtin": True},
    {"id": "pch-02", "text": "想带家里长辈实地去看看的，评论区留言养老院，我帮你安排参观。", "builtin": True},
    {"id": "pch-03", "text": "家里老人正需要找养老院的，评论区留言养老院，我给你介绍清楚。", "builtin": True},
    {"id": "pch-04", "text": "想知道这家具体位置和收费标准的，评论区留言养老院，我逐一回复你。", "builtin": True},
    {"id": "pch-05", "text": "想对比看看哪家养老院更适合爸妈的，评论区留言养老院，我帮你参谋。", "builtin": True},
    {"id": "pch-06", "text": "想预约实地参观和了解照护服务的，评论区留言养老院，我来对接安排。", "builtin": True},
    {"id": "pch-07", "text": "正在给长辈物色养老去处的，评论区留言养老院，我把详细信息发给你。", "builtin": True},
    {"id": "pch-08", "text": "想进一步了解入住条件和环境的，评论区留言养老院，我详细给你讲讲。", "builtin": True},
    {"id": "pch-09", "text": "想帮父母多了解几家靠谱养老院的，评论区留言养老院，咱们细聊。", "builtin": True},
    {"id": "pch-10", "text": "我是{人物}，想看这家具体情况或约参观的，评论区留言养老院，我来安排。", "builtin": True},
]

_BUILTIN_OPENING_IDS = {row["id"] for row in DEFAULT_PERSON_OPENING_HOOKS}
_BUILTIN_CLOSING_IDS = {row["id"] for row in DEFAULT_PERSON_CLOSING_HOOKS}
_PAREN_RE = re.compile(r"（[^（）]*）|\([^()]*\)")


def _strip_parens(text: str) -> str:
    out = str(text or "")
    prev = None
    while prev != out:
        prev = out
        out = _PAREN_RE.sub("", out)
    return out.translate(str.maketrans("", "", "（）()"))


def _clean_hook_text(raw: Any, *, max_len: int = 120) -> str:
    text = re.sub(r"[\r\n\s]+", " ", str(raw or "")).strip()[:max_len]
    return text


def _normalize_hook_library(
    raw: Any,
    defaults: list[dict[str, Any]],
    builtin_ids: set[str],
    id_prefix: str,
    *,
    max_items: int = 80,
) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return deepcopy(defaults)
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_texts: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            text = _clean_hook_text(item)
            hid = ""
            builtin = False
        elif isinstance(item, dict):
            text = _clean_hook_text(item.get("text"))
            hid = str(item.get("id") or "").strip()[:40]
            builtin = bool(item.get("builtin")) or (hid in builtin_ids)
        else:
            continue
        if not text or text in seen_texts:
            continue
        if not hid or hid in seen_ids:
            hid = f"{id_prefix}-{uuid.uuid4().hex[:8]}"
            builtin = False
        seen_ids.add(hid)
        seen_texts.add(text)
        out.append({"id": hid, "text": text, "builtin": builtin})
        if len(out) >= max_items:
            break
    return out


def load_person_opening_hooks(cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    raw = ((cfg or {}).get("settings") or {}).get("person_opening_hooks")
    return _normalize_hook_library(raw, DEFAULT_PERSON_OPENING_HOOKS, _BUILTIN_OPENING_IDS, "poh")


def load_person_closing_hooks(cfg: dict[str, Any] | None) -> list[dict[str, Any]]:
    raw = ((cfg or {}).get("settings") or {}).get("person_closing_hooks")
    return _normalize_hook_library(raw, DEFAULT_PERSON_CLOSING_HOOKS, _BUILTIN_CLOSING_IDS, "pch")


def save_person_opening_hooks(cfg: dict[str, Any], payload: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("片头钩子库配置格式不正确。")
    if payload.get("resetDefault") is True:
        items = deepcopy(DEFAULT_PERSON_OPENING_HOOKS)
    elif payload.get("addText") is not None:
        text = _clean_hook_text(payload.get("addText"))
        if not text:
            raise ValueError("请输入片头钩子文案。")
        if re.search(r"[（()）]", text):
            raise ValueError("片头钩子请不要包含括号。")
        if "{养老院}" in text or "{{养老院}}" in text:
            raise ValueError("数字人专属片头钩子用于跨养老院复用，请不要使用 {养老院} 占位符。")
        items = load_person_opening_hooks(cfg)
        existing = next((row for row in items if row["text"] == text), None)
        if not existing:
            items.append({"id": f"poh-{uuid.uuid4().hex[:8]}", "text": text, "builtin": False})
    else:
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise ValueError("请提供有效的片头钩子列表。")
        for entry in raw_items:
            t = entry if isinstance(entry, str) else (entry.get("text") if isinstance(entry, dict) else "")
            t = _clean_hook_text(t)
            if re.search(r"[（()）]", t):
                raise ValueError("片头钩子请不要包含括号。")
            if "{养老院}" in t or "{{养老院}}" in t:
                raise ValueError("数字人专属片头钩子用于跨养老院复用，请不要使用 {养老院} 占位符。")
        items = _normalize_hook_library(raw_items, DEFAULT_PERSON_OPENING_HOOKS, _BUILTIN_OPENING_IDS, "poh")
        if not items:
            raise ValueError("片头钩子库至少需要保留 1 条模板。")
    cfg.setdefault("settings", {})["person_opening_hooks"] = items
    return items


def save_person_closing_hooks(cfg: dict[str, Any], payload: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError("片尾钩子库配置格式不正确。")
    if payload.get("resetDefault") is True:
        items = deepcopy(DEFAULT_PERSON_CLOSING_HOOKS)
    elif payload.get("addText") is not None:
        text = _clean_hook_text(payload.get("addText"))
        if not text:
            raise ValueError("请输入片尾钩子文案。")
        if re.search(r"[（()）]", text):
            raise ValueError("片尾钩子请不要包含括号。")
        items = load_person_closing_hooks(cfg)
        existing = next((row for row in items if row["text"] == text), None)
        if not existing:
            items.append({"id": f"pch-{uuid.uuid4().hex[:8]}", "text": text, "builtin": False})
    else:
        raw_items = payload.get("items")
        if not isinstance(raw_items, list):
            raise ValueError("请提供有效的片尾钩子列表。")
        for entry in raw_items:
            t = entry if isinstance(entry, str) else (entry.get("text") if isinstance(entry, dict) else "")
            if re.search(r"[（()）]", _clean_hook_text(t)):
                raise ValueError("片尾钩子请不要包含括号。")
        items = _normalize_hook_library(raw_items, DEFAULT_PERSON_CLOSING_HOOKS, _BUILTIN_CLOSING_IDS, "pch")
        if not items:
            raise ValueError("片尾钩子库至少需要保留 1 条模板。")
    cfg.setdefault("settings", {})["person_closing_hooks"] = items
    return items


def render_person_hook(template: str, person_name: str = "") -> str:
    """Resolve {人物} placeholder in a person-level opening/closing hook."""
    text = _clean_hook_text(template)
    if not text:
        return ""
    person = _strip_parens(str(person_name or "")).strip()
    out = text
    if person:
        out = out.replace("{{人物}}", person).replace("{人物}", person)
    else:
        out = out.replace("我是{{人物}}，", "").replace("我是{人物}，", "")
        out = out.replace("今天{{人物}}先", "今天我先").replace("今天{人物}先", "今天我先")
        out = out.replace("今天{{人物}}", "今天我").replace("今天{人物}", "今天我")
        out = out.replace("{{人物}}", "我").replace("{人物}", "我")
    out = _strip_parens(out)
    out = re.sub(r"\s+", " ", out).strip()
    if out and out[-1] not in "。！？!?":
        out += "。"
    return out


def pick_random_hook(items: list[dict[str, Any]], seed: str | None = None) -> dict[str, Any] | None:
    if not items:
        return None
    rng = random.Random(seed) if seed is not None else random
    return dict(rng.choice(items))


def person_opening_avatar_enabled(person: dict[str, Any] | None) -> bool:
    if not isinstance(person, dict):
        return True
    if "opening_avatar_enabled" not in person or person.get("opening_avatar_enabled") is None:
        return True
    return bool(person.get("opening_avatar_enabled"))


def person_opening_hook_info(person: dict[str, Any] | None, cfg: dict[str, Any] | None = None) -> dict[str, str]:
    """Return {'id': hook_id, 'template': raw_template, 'text': resolved_text}."""
    if not isinstance(person, dict):
        return {"id": "", "template": "", "text": ""}
    hook_id = str(person.get("opening_hook_id") or "").strip()
    template = _clean_hook_text(person.get("opening_hook_text") or "")
    if hook_id and not template and cfg is not None:
        found = next((row for row in load_person_opening_hooks(cfg) if row["id"] == hook_id), None)
        if found:
            template = found["text"]
    if not template:
        return {"id": "", "template": "", "text": ""}
    person_name = str(person.get("spoken_name") or person.get("name") or "").strip()
    resolved = render_person_hook(template, person_name)
    return {"id": hook_id, "template": template, "text": resolved}


def estimate_opening_avatar_cost(
    hook_text: str,
    *,
    person: dict[str, Any] | None = None,
    speech_rate: int | float | None = None,
    cost_per_second: float = OPENING_AVATAR_COST_PER_SECOND,
) -> dict[str, Any]:
    """Estimate duration (s) and cloud avatar cost (CNY) at 0.5 CNY/s."""
    text = _clean_hook_text(hook_text)
    spoken_chars = len(re.findall(r"[\u3400-\u9fffA-Za-z0-9]", _strip_parens(text)))
    if spoken_chars <= 0:
        return {
            "spokenChars": 0,
            "estimatedSeconds": 0.0,
            "costPerSecond": cost_per_second,
            "estimatedCostYuan": 0.0,
        }
    cps = DEFAULT_CHARS_PER_SECOND
    ref = (person or {}).get("narration_reference") if isinstance(person, dict) else None
    if isinstance(ref, dict) and isinstance(ref.get("characters_per_second"), (int, float)):
        measured = float(ref["characters_per_second"])
        if 2.0 <= measured <= 6.5:
            cps = measured
    rate_val = speech_rate if speech_rate is not None else ((person or {}).get("speech_rate") if isinstance(person, dict) else 0)
    try:
        rate_num = max(-50.0, min(100.0, float(rate_val or 0)))
    except (TypeError, ValueError):
        rate_num = 0.0
    # Only apply speech_rate ratio when not already baked into measured cps.
    ref_rate = (ref or {}).get("speech_rate") if isinstance(ref, dict) else None
    if ref_rate is None or float(ref_rate or 0) != rate_num:
        factor = max(0.65, min(1.5, 1.0 + rate_num / 100.0))
        cps = cps * factor
    est_seconds = max(MIN_ESTIMATED_OPENING_SECONDS, round(spoken_chars / max(2.2, cps) + 0.35, 1))
    est_cost = round(est_seconds * cost_per_second, 2)
    return {
        "spokenChars": spoken_chars,
        "estimatedSeconds": est_seconds,
        "costPerSecond": cost_per_second,
        "estimatedCostYuan": est_cost,
    }


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve_asset_path(montage_dir: Path, raw_ref: Any) -> Path | None:
    if not raw_ref:
        return None
    p = Path(str(raw_ref)).expanduser()
    return p if p.is_absolute() else (montage_dir / p)


def opening_asset_fingerprint(
    cfg: dict[str, Any],
    person: dict[str, Any],
    *,
    montage_dir: Path,
    skill_dir: Path,
) -> str:
    """Compute a deterministic cache key for a person's prebaked opening avatar bundle."""
    hook_info = person_opening_hook_info(person, cfg)
    resolved_text = hook_info["text"]
    if not resolved_text or not person.get("speaker"):
        return ""
    portrait_path = _resolve_asset_path(montage_dir, person.get("portrait"))
    if not portrait_path or not portrait_path.is_file():
        return ""
    portrait_sha = _file_sha256(portrait_path)

    provider = str(person.get("voice_provider") or "volcengine").strip()
    settings = cfg.get("settings") or {}
    if provider == "aliyun":
        model = str(person.get("aliyun_model") or settings.get("aliyun_model") or "")
    elif provider == "minimax":
        model = str(settings.get("minimax_model") or "speech-2.8-hd")
    else:
        from volcengine_voice import person_model as volc_person_model
        model = str(volc_person_model(person, cfg) or "")

    outline_script = skill_dir / "scripts/outline_presenter.py"
    outline_sha = _file_sha256(outline_script) if outline_script.is_file() else ""

    engine_cfg_path = skill_dir / "modules/digital-human/config.json"
    avatar_req_key = ""
    if engine_cfg_path.is_file():
        try:
            avatar_req_key = str(json.loads(engine_cfg_path.read_text(encoding="utf-8")).get("avatar", {}).get("req_key") or "")
        except (OSError, ValueError):
            avatar_req_key = ""

    conn_name = str(person.get("connection") or "main")
    conn_avatar = ((cfg.get("connections") or {}).get(conn_name) or {}).get("avatar") or {}
    if conn_avatar.get("req_key"):
        avatar_req_key = str(conn_avatar["req_key"])

    payload = {
        "schema": 1,
        "text": resolved_text,
        "portraitSha256": portrait_sha,
        "voiceProvider": provider,
        "voiceModel": model,
        "speaker": str(person.get("speaker") or ""),
        "customSpeakerId": str(person.get("custom_speaker_id") or ""),
        "voiceDialect": str(person.get("voice_dialect") or ""),
        "speechRate": int(person.get("speech_rate") or 0),
        "avatarReqKey": avatar_req_key,
        "avatarPrompt": str((settings.get("avatar") or {}).get("prompt") or ""),
        "outlineSha256": outline_sha,
        "matte": "u2net_human_seg",
        "size": [320, 440],
    }
    from pronunciation import matched_rules_for_text, resolve_pronunciation_dict
    eff_pron = resolve_pronunciation_dict(cfg, person, skill_dir=skill_dir)
    matched_pron = matched_rules_for_text(resolved_text, eff_pron, dialect=person.get("voice_dialect"))
    if matched_pron:
        payload["pronunciationRules"] = matched_pron
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def opening_assets_root(montage_dir: Path, person_id: str) -> Path:
    return montage_dir / "people" / str(person_id) / "opening-assets"


def opening_asset_dir(montage_dir: Path, person_id: str, fingerprint: str) -> Path:
    return opening_assets_root(montage_dir, person_id) / str(fingerprint)


def read_verified_opening_manifest(asset_dir: Path, expected_fingerprint: str = "") -> dict[str, Any] | None:
    """Read and hash-verify a prebaked opening asset directory. Returns manifest dict or None."""
    manifest_path = asset_dir / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    if expected_fingerprint and manifest.get("fingerprint") != expected_fingerprint:
        return None
    files = manifest.get("files")
    if not isinstance(files, dict):
        return None
    required = ("voice", "driver", "alignment", "rawVideo", "outlinedVideo")
    for key in required:
        entry = files.get(key)
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("sha256"):
            return None
        target = asset_dir / str(entry["name"])
        if not target.is_file() or target.is_symlink() or target.parent.resolve() != asset_dir.resolve():
            return None
        if _file_sha256(target) != entry["sha256"]:
            return None
    return manifest


def inspect_person_opening_state(
    cfg: dict[str, Any],
    person: dict[str, Any],
    *,
    montage_dir: Path,
    skill_dir: Path,
) -> dict[str, Any]:
    """Build the live public opening-avatar status for a person (reusing matching local cache)."""
    enabled = person_opening_avatar_enabled(person)
    hook_info = person_opening_hook_info(person, cfg)
    est = estimate_opening_avatar_cost(hook_info["text"], person=person)
    stored = person.get("opening_asset") if isinstance(person.get("opening_asset"), dict) else {}
    has_portrait = bool(_resolve_asset_path(montage_dir, person.get("portrait")) and _resolve_asset_path(montage_dir, person.get("portrait")).is_file())
    has_speaker = bool(person.get("speaker"))

    fp = opening_asset_fingerprint(cfg, person, montage_dir=montage_dir, skill_dir=skill_dir) if (hook_info["text"] and has_portrait and has_speaker) else ""
    cached_manifest = read_verified_opening_manifest(opening_asset_dir(montage_dir, person["id"], fp), fp) if fp else None

    if cached_manifest is not None:
        status = "ready"
        error = ""
        duration = float(cached_manifest.get("durationSeconds") or est["estimatedSeconds"])
        spoken_text = str(cached_manifest.get("spokenText") or hook_info["text"])
        subtitle_text = str(cached_manifest.get("subtitleText") or hook_info["text"])
        preview_name = ((cached_manifest.get("files") or {}).get("previewVideo") or {}).get("name") or ""
        has_preview = bool(preview_name and (opening_asset_dir(montage_dir, person["id"], fp) / preview_name).is_file())
        updated_at = cached_manifest.get("createdAt") or stored.get("updatedAt")
    elif not enabled:
        status = "disabled"
        error = ""
        duration = est["estimatedSeconds"]
        spoken_text = hook_info["text"]
        subtitle_text = hook_info["text"]
        has_preview = False
        updated_at = stored.get("updatedAt")
    elif not hook_info["text"]:
        status = "no_hook"
        error = ""
        duration = 0.0
        spoken_text = ""
        subtitle_text = ""
        has_preview = False
        updated_at = stored.get("updatedAt")
    elif not has_speaker or not has_portrait:
        status = "needs_voice"
        error = ""
        duration = est["estimatedSeconds"]
        spoken_text = hook_info["text"]
        subtitle_text = hook_info["text"]
        has_preview = False
        updated_at = stored.get("updatedAt")
    elif stored.get("fingerprint") == fp and stored.get("status") in ("pending", "rendering", "failed"):
        status = str(stored["status"])
        error = str(stored.get("error") or "")
        duration = est["estimatedSeconds"]
        spoken_text = str(stored.get("spokenText") or hook_info["text"])
        subtitle_text = str(stored.get("subtitleText") or hook_info["text"])
        has_preview = False
        updated_at = stored.get("updatedAt")
    else:
        status = "idle"
        error = ""
        duration = est["estimatedSeconds"]
        spoken_text = hook_info["text"]
        subtitle_text = hook_info["text"]
        has_preview = False
        updated_at = stored.get("updatedAt")

    return {
        "enabled": enabled,
        "status": status,
        "fingerprint": fp,
        "cachedReady": cached_manifest is not None,
        "hasPreview": has_preview,
        "hookId": hook_info["id"],
        "hookTemplate": hook_info["template"],
        "hookText": hook_info["text"],
        "spokenText": spoken_text,
        "subtitleText": subtitle_text,
        "durationSeconds": round(duration, 2),
        "estimatedSeconds": est["estimatedSeconds"],
        "costPerSecond": est["costPerSecond"],
        "estimatedCostYuan": est["estimatedCostYuan"],
        "error": error,
        "updatedAt": updated_at,
    }
