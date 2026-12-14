"""Automatic representative cover selection for institutions in the library."""
from __future__ import annotations

from pathlib import Path
import re
import time


MEDIA_KINDS = ("image", "video")
MAX_VISUAL_CANDIDATES = 5

SCENE_BASE_SCORE = {
    "exterior": 42,
    "lobby": 36,
    "garden": 32,
    "lounge": 26,
    "activity": 20,
    "dining": 18,
    "room": 14,
    "corridor": 4,
    "medical": 3,
    "other": 2,
    "detail": -12,
    "bathroom": -30,
}

_SIGNAGE_DESC_RE = re.compile(
    r"门头|大门|正门|招牌|牌匾|院名|形象墙|背景墙|标志墙|Logo|logo|LOGO|"
    r"园区入口|院区入口|金属字|大字招牌|标牌.*大门|前台.*字|前台.*标志"
)
_LANDMARK_DESC_RE = re.compile(
    r"建筑外观|外立面|独栋|院区全景|楼宇外观|庭院全景|花园全景|入口广场|宽敞.*大厅|宽敞.*大堂"
)
_FILENAME_GOOD_RE = re.compile(
    r"门头|大门|正门|入口|外观|外立面|招牌|全景|院区|大楼|建筑|前台|大堂|大厅|形象墙|花园|庭院|封面|cover",
    re.IGNORECASE,
)
_FILENAME_BAD_RE = re.compile(
    r"卫生间|洗手间|厕所|浴室|马桶|淋浴|澡堂|走廊|过道|楼梯|电梯|特写|细节|墙角|床头|海报|二维码|拼图|截图|微信截图",
    re.IGNORECASE,
)
_SEVERE_DEFECT_RE = re.compile(
    r"卫生间|洗手间|厕所|马桶|淋浴|花洒|淋浴椅|洗澡椅|助浴|"
    r"白墙|空墙|墙面空白|空白墙|墙角|天花板|地板特写|地面特写|仅见台阶|只有台阶|石墩|"
    r"模糊|虚焦|虚化|过暗|逆光严重|黑屏|全黑|杂物|堆放|"
    r"斑驳|剥落|掉漆|破旧|残墙|残缺|半截|裁切不全|被截断|遮挡不全|"
    r"拼图|拼接|多图|长图|拼贴|截图|截屏|宣传单|纯文字|海报文字|二维码"
)
_MILD_DEFECT_RE = re.compile(
    r"局部|特写|近景|背影|电梯门|消防栓|空调外机|晾衣|杂乱|阴影较重|偏暗|围墙"
)
_BRAND_STRIP_RE = re.compile(
    r"(?:中国|北京|上海|天津|重庆|广东|江苏|浙江|山东|河南|四川|湖北|湖南|福建|安徽|河北|陕西|江西|辽宁|山西|云南|广西|贵州|吉林|黑龙江|海南|甘肃|宁夏|青海|西藏|新疆|内蒙古)?"
    r"(?:[\u4e00-\u9fff]{2,4}(?:省|市|区|县))?"
)
_GENERIC_INST_SUFFIX_RE = re.compile(
    r"养老服务服务中心|养老服务中心|综合养老服务中心|长者照护中心|老年养护院|老年公寓|养老公寓|"
    r"颐养院|颐养中心|康养中心|护理院|养护院|养老院|福利院|敬老院|服务中心|照护中心|养老服务|养老|老年|公寓|中心|机构"
)


def _clamp_focus_y(value, default: int = 50) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(15, min(85, num))


def _brand_tokens(institution_name: str) -> list[str]:
    """Extract distinctive brand keywords from an institution name."""
    raw = str(institution_name or "").strip()
    if not raw:
        return []
    cleaned = re.sub(r"[（）()\[\]【】·\-—_\s]+", " ", raw)
    cleaned = _GENERIC_INST_SUFFIX_RE.sub(" ", cleaned)
    # Remove common city/district prefixes while keeping remaining brand core.
    parts = []
    for seg in cleaned.split():
        seg = re.sub(r"^(?:[\u4e00-\u9fff]{2,3}(?:省|市|区|县))+", "", seg).strip()
        if len(seg) >= 2:
            parts.append(seg)
    tokens: list[str] = []
    for seg in parts:
        if seg not in tokens:
            tokens.append(seg)
        if len(seg) >= 4:
            # Also allow matching the first 2-3 chars (e.g. "莱康湘林" -> "莱康").
            for prefix_len in (2, 3):
                sub = seg[:prefix_len]
                if sub not in tokens:
                    tokens.append(sub)
    return tokens


def recommended_thumb_time(asset: dict, entry: dict | None) -> float | None:
    """Return a representative extraction timestamp (seconds) for a video asset."""
    if not asset or asset.get("kind") != "video":
        return None
    if not isinstance(entry, dict):
        return None
    try:
        duration = float(entry.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0.0:
        return None

    best_frame = entry.get("bestFrame")
    if isinstance(best_frame, int):
        best_frame = f"frame{best_frame}"
    elif isinstance(best_frame, str):
        best_frame = best_frame.strip().lower()
    else:
        best_frame = ""

    if best_frame in ("frame1", "1", "early"):
        sec = 0.2 * duration
    elif best_frame in ("frame2", "2", "late"):
        sec = 0.65 * duration
    else:
        # Avoid unstable first ~0.3s camera lift-up shots; favor mid-early stable framing.
        if duration < 1.0:
            sec = 0.5 * duration
        else:
            sec = min(max(0.5, 0.35 * duration), max(0.3, duration - 0.2))

    sec = max(0.0, min(sec, max(0.0, duration - 0.1)))
    return round(sec, 2)


def default_focus_y(asset: dict, entry: dict | None) -> int:
    """Estimate vertical crop anchor (CSS object-position Y%) for a 16:9 card."""
    if not isinstance(entry, dict):
        return 50
    try:
        w = int(entry.get("width") or 0)
        h = int(entry.get("height") or 0)
    except (TypeError, ValueError):
        w, h = 0, 0
    portrait = w > 0 and h > 0 and h > w * 1.15
    if not portrait:
        return 50
    scene_type = str(entry.get("sceneType") or "")
    desc = str(entry.get("description") or "")
    has_signage = entry.get("hasSignage") is True or bool(_SIGNAGE_DESC_RE.search(desc))
    if has_signage or scene_type == "exterior":
        # Exterior/signage vertical shots typically place the signboard/building top in upper half.
        return 28
    if scene_type in ("lobby", "garden", "lounge"):
        return 42
    return 50


def score_cover_candidate(asset: dict, entry: dict | None, institution_name: str = "") -> float:
    """Compute a deterministic representativeness + visual quality score for one media asset."""
    score = 0.0
    name = str(asset.get("name") or "")
    entry = entry if isinstance(entry, dict) else {}
    desc = str(entry.get("description") or "").strip()
    scene_type = str(entry.get("sceneType") or "").strip()

    if not scene_type and desc:
        try:
            from media_normalize import classify_media_semantics
            scene_type = classify_media_semantics(desc, name)["sceneType"]
        except Exception:
            scene_type = ""

    # 1. Scene priority pyramid (T1-T4; demote poor types without ever hard-excluding them).
    if scene_type:
        score += SCENE_BASE_SCORE.get(scene_type, 2)

    # 2. Signage / institution identity recognition (highest value when clean and complete).
    has_signage_flag = entry.get("hasSignage")
    signage_in_desc = bool(_SIGNAGE_DESC_RE.search(desc))
    if has_signage_flag is True:
        score += 45.0
    elif has_signage_flag is None and signage_in_desc:
        score += 22.0

    if desc and _LANDMARK_DESC_RE.search(desc):
        score += 12.0

    if desc and institution_name:
        brand_tokens = _brand_tokens(institution_name)
        if any(tok in desc for tok in brand_tokens):
            score += 16.0 if has_signage_flag is True else 18.0

    # 3. Vision aesthetics / framing score (1..5) from material preparation.
    raw_cover_score = entry.get("coverScore")
    if isinstance(raw_cover_score, (int, float)) and 1 <= raw_cover_score <= 5:
        score += (float(raw_cover_score) - 3.0) * 10.0

    if entry.get("genericSafe") is True:
        score += 4.0
    elif entry.get("genericSafe") is False and has_signage_flag is not True:
        score -= 8.0

    # 4. Filename heuristics (especially valuable before AI prep completes or as tie-breaker).
    if _FILENAME_GOOD_RE.search(name):
        score += 14.0 if not desc else 6.0
    if _FILENAME_BAD_RE.search(name):
        score -= 22.0 if not desc else 10.0

    # 5. Severe & mild visual defect penalties (white wall, bathroom, collage, damaged wall text, steps).
    if desc:
        severe_hits = len(set(_SEVERE_DEFECT_RE.findall(desc)))
        if severe_hits:
            score -= min(45.0, severe_hits * 18.0)
        mild_hits = len(set(_MILD_DEFECT_RE.findall(desc)))
        if mild_hits:
            score -= min(16.0, mild_hits * 8.0)

    # 6. Resolution & aspect ratio fit for horizontal library card (aspect ~1.78).
    if entry.get("lowRes"):
        score -= 10.0
    try:
        w = int(entry.get("width") or 0)
        h = int(entry.get("height") or 0)
    except (TypeError, ValueError):
        w, h = 0, 0
    if w > 0 and h > 0:
        ratio = w / h
        if 1.15 <= ratio <= 2.35:
            score += 12.0
        elif 0.75 <= ratio < 1.15:
            score += 4.0
        elif 0.48 <= ratio < 0.75:
            score += 0.0
        else:
            # Extreme vertical collage / ultra-narrow strip crops poorly in cards.
            score -= 22.0

    # 7. When no AI analysis exists yet, give photos a slight edge over raw video start frames.
    if not desc and asset.get("kind") == "image":
        score += 2.0

    return round(score, 2)


def select_rule_cover(value: dict, prep_data: dict | None = None) -> dict | None:
    """Rank all enabled media assets and ALWAYS return at least one fallback when media exists."""
    assets = [
        a for a in (value.get("assets") or [])
        if a.get("current") and a.get("enabled") and a.get("kind") in MEDIA_KINDS
    ]
    if not assets:
        return None

    items = (prep_data.get("items") or {}) if isinstance(prep_data, dict) else {}
    inst_name = str(value.get("name") or "")

    ranked = []
    for idx, asset in enumerate(assets):
        entry = items.get(asset.get("sha256"))
        sc = score_cover_candidate(asset, entry, inst_name)
        ranked.append({
            "asset": asset,
            "entry": entry if isinstance(entry, dict) else {},
            "score": sc,
            "order": idx,
            "time": recommended_thumb_time(asset, entry),
            "focusY": default_focus_y(asset, entry),
        })

    # Stable deterministic sort: highest score first, then original import order.
    ranked.sort(key=lambda row: (-row["score"], row["order"]))
    top = ranked[0]
    return {
        "asset": top["asset"],
        "assetId": top["asset"]["id"],
        "assetSha256": top["asset"].get("sha256"),
        "time": top["time"],
        "focusY": top["focusY"],
        "score": top["score"],
        "source": "rule",
        "ranked": ranked,
    }


def _usable_stored_cover(auto_cover: dict | None, enabled_by_id: dict[str, dict]) -> dict | None:
    if not isinstance(auto_cover, dict):
        return None
    aid = auto_cover.get("assetId")
    if not aid or aid not in enabled_by_id:
        return None
    asset = enabled_by_id[aid]
    if asset.get("kind") not in MEDIA_KINDS:
        return None
    expected_sha = auto_cover.get("assetSha256")
    if expected_sha and asset.get("sha256") != expected_sha:
        return None
    t = auto_cover.get("time")
    if asset.get("kind") != "video":
        t = None
    elif t is not None:
        try:
            t = max(0.0, round(float(t), 2))
        except (TypeError, ValueError):
            t = None
    return {
        "asset": asset,
        "time": t,
        "focusY": _clamp_focus_y(auto_cover.get("focusY"), 50),
        "source": str(auto_cover.get("source") or "auto"),
    }


def resolve_institution_cover(value: dict, prep_data: dict | None = None) -> tuple[dict | None, float | None, int]:
    """Resolve the active cover asset, optional video timestamp, and vertical focusY%.

    Priority:
      1. User manually chosen `coverAsset` (never overridden automatically).
      2. Persisted `autoCover` selected during material preparation.
      3. Live rule-based best pick (also acts as guaranteed fallback whenever any media exists).
    """
    enabled_media = [
        a for a in (value.get("assets") or [])
        if a.get("current") and a.get("enabled") and a.get("kind") in MEDIA_KINDS
    ]
    if not enabled_media:
        return None, None, 50

    enabled_by_id = {a["id"]: a for a in enabled_media}
    items = (prep_data.get("items") or {}) if isinstance(prep_data, dict) else {}

    # 1. Explicit manual selection always wins.
    manual_id = value.get("coverAsset")
    if manual_id and manual_id in enabled_by_id:
        asset = enabled_by_id[manual_id]
        entry = items.get(asset.get("sha256"))
        return asset, recommended_thumb_time(asset, entry), default_focus_y(asset, entry)

    # 2. Automatic cover selected & saved by material prep.
    stored = _usable_stored_cover(value.get("autoCover"), enabled_by_id)
    if stored is not None:
        return stored["asset"], stored["time"], stored["focusY"]

    # 3. Rule-based ranking (instant upgrade for existing/unprepped institutions + guaranteed fallback).
    picked = select_rule_cover(value, prep_data)
    if picked is not None:
        return picked["asset"], picked["time"], picked["focusY"]

    # Final safety fallback (unreachable when enabled_media is non-empty, kept defensively).
    return enabled_media[0], None, 50


def select_visual_cover(
    app,
    value: dict,
    prep_data: dict | None,
    *,
    client=None,
    probed: dict | None = None,
) -> dict | None:
    """Select the single most representative cover for an institution, with rule fallback.

    Runs at the end of material preparation. Uses at most 1 compact vision call over the
    top rule-filtered candidates (<=5). Any vision error silently falls back to the top rule pick.
    """
    rule_pick = select_rule_cover(value, prep_data)
    if rule_pick is None:
        return None

    now = time.time()
    fallback_record = {
        "assetId": rule_pick["assetId"],
        "assetSha256": rule_pick["assetSha256"],
        "time": rule_pick["time"],
        "focusY": rule_pick["focusY"],
        "source": "rule",
        "updatedAt": now,
    }

    ranked = rule_pick["ranked"]
    if len(ranked) < 2 or client is None:
        return fallback_record

    # Fast-path: when Top-1 already wins decisively and runner-up is not a strong T1/T2 contender,
    # skip the extra vision call to save latency and tokens.
    top1_score = ranked[0]["score"]
    top2_score = ranked[1]["score"]
    if (top1_score - top2_score) >= 18.0 and top2_score < 30.0:
        return fallback_record

    top_candidates = ranked[:MAX_VISUAL_CANDIDATES]

    try:
        from auto_editor import frame as read_frame
        from model_api import image_part

        ident = value["id"]
        probed = probed if isinstance(probed, dict) else {}
        visuals = []
        code_map: dict[str, dict] = {}
        meta_list = []

        for idx, cand in enumerate(top_candidates, 1):
            asset = cand["asset"]
            entry = cand["entry"]
            code = f"C{idx}"
            try:
                if asset["id"] in probed:
                    stored, details = probed[asset["id"]]
                    norm_path = details.get("normalizedPath") if isinstance(details, dict) else None
                    frame_src = Path(norm_path) if norm_path and Path(norm_path).is_file() else Path(stored)
                else:
                    _, frame_src = app.library.asset(ident, asset["id"])
                if not frame_src.is_file():
                    continue
                sec = cand["time"] if asset["kind"] == "video" else None
                raw = read_frame(frame_src, sec, timeout=20)
            except Exception:
                continue

            code_map[code] = cand
            w = entry.get("width")
            h = entry.get("height")
            orient = "横屏" if (w and h and w >= h) else ("竖屏" if (w and h and h > w) else "未知")
            meta_list.append({
                "id": code,
                "kind": asset["kind"],
                "orientation": orient,
                "sceneType": entry.get("sceneType") or "",
            })
            visuals.extend([{"type": "text", "text": f"候选 {code}（{orient}）"}, image_part(raw)])

        if len(code_map) < 2:
            return fallback_record

        inst_name = str(value.get("name") or "").strip()
        instruction = (
            f"你是养老机构资料库封面筛选助手。以下候选图均来自「{inst_name}」。\n"
            "请从中选出【最能代表这家机构门面与环境气质、构图完整清晰美观、让人一眼认出/记住机构】的 1 张，用于横版（16:9）机构卡片封面：\n"
            "1) 优先顺序：正面完整的机构门头招牌或大堂前台形象墙 > 建筑外立面/庭院花园全景 > 明亮大气的大堂/公共休闲区 > 活动室/餐厅/卧室全景。\n"
            "2) 坚决避开：白墙/空地/空台阶/石墩、卫生间/淋浴椅、斑驳破旧墙面残缺字、模糊或过暗画面、多图拼接长图、杂乱局部特写。\n"
            "3) 同时给出横版裁切时的纵向重点位置 focusY（15–85 整数：招牌/建筑顶部在画面上方填 20–30，主体居中填 50，主体偏下填 65–75）。\n"
            '严格返回 JSON：{"id":"C1","focusY":50}。'
        )
        payload = {"institution": inst_name, "candidates": meta_list}
        response = client.ask(instruction, payload, visuals, max_tokens=160)
        chosen_code = response.get("id") if isinstance(response, dict) else None
        if not isinstance(chosen_code, str) or chosen_code not in code_map:
            return fallback_record

        chosen = code_map[chosen_code]
        focus_y = _clamp_focus_y(response.get("focusY"), chosen["focusY"])
        return {
            "assetId": chosen["asset"]["id"],
            "assetSha256": chosen["asset"].get("sha256"),
            "time": chosen["time"],
            "focusY": focus_y,
            "source": "vision",
            "updatedAt": time.time(),
        }
    except Exception:
        return fallback_record
