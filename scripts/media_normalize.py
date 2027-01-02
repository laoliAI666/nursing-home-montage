"""Media normalization (P1-2) and scene-semantics/label guardrails (P1-1)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid


IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"})
HEIF_EXTS = frozenset({".heic", ".heif"})
VIDEO_EXTS = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"})
TEXT_EXTS = frozenset({".txt", ".md", ".docx", ".pdf"})
ALL_MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS | TEXT_EXTS
LOW_RES_SHORT_EDGE = 720
NORMALIZED_MAX_LONG_EDGE = 1920
NORMALIZED_MAX_SHORT_EDGE = 1080


def _compute_normalized_scale(disp_w: int, disp_h: int) -> tuple[int, int] | None:
    """Downscale >1080p rotated sources to match 1080x1920 delivery ceiling and avoid 4K CPU transcodes."""
    if disp_w <= 0 or disp_h <= 0:
        return None
    raw_limit = os.environ.get("MONTAGE_NORMALIZE_MAX_LONG_EDGE")
    if raw_limit is not None:
        try:
            max_long = int(raw_limit.strip())
        except ValueError:
            max_long = NORMALIZED_MAX_LONG_EDGE
        if max_long <= 0:
            return None
        max_short = max(2, int(round(max_long * 9.0 / 16.0)))
    else:
        max_long = NORMALIZED_MAX_LONG_EDGE
        max_short = NORMALIZED_MAX_SHORT_EDGE
    long_edge = max(disp_w, disp_h)
    short_edge = min(disp_w, disp_h)
    if long_edge <= max_long and short_edge <= max_short:
        return None
    ratio = min(max_long / float(long_edge), max_short / float(short_edge))
    out_w = max(2, int(round((disp_w * ratio) / 2.0)) * 2)
    out_h = max(2, int(round((disp_h * ratio) / 2.0)) * 2)
    return out_w, out_h


def _run_cmd(args: list[str], *, timeout: int = 180, preexec_fn=None) -> subprocess.CompletedProcess:
    kwargs: dict = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if preexec_fn is not None and os.name == "posix":
        kwargs["preexec_fn"] = preexec_fn
    return subprocess.run([str(x) for x in args], **kwargs)


def ffprobe_json(path: Path) -> dict:
    res = _run_cmd(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        timeout=45,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(f"无法读取媒体信息：{path.name}（{(res.stderr or '').strip()[:240]}）")
    return json.loads(res.stdout)


def extract_rotation(stream: dict) -> int:
    """Return normalized clockwise display rotation in {0, 90, 180, 270}."""
    if not isinstance(stream, dict):
        return 0
    raw = None
    tags = stream.get("tags")
    if isinstance(tags, dict):
        for key in ("rotate", "ROTATE"):
            if tags.get(key) is not None:
                raw = tags.get(key)
                break
    if raw is None:
        for side in stream.get("side_data_list") or []:
            if not isinstance(side, dict):
                continue
            if side.get("rotation") is not None:
                raw = side.get("rotation")
                break
            stype = str(side.get("side_data_type") or "").lower()
            if "display matrix" in stype and side.get("rotation") is not None:
                raw = side.get("rotation")
                break
    if raw is None:
        return 0
    try:
        angle = int(round(float(raw)))
    except (TypeError, ValueError):
        return 0
    # Normalize to 0/90/180/270
    norm = (-angle if angle < 0 else angle) % 360
    if norm not in (0, 90, 180, 270):
        norm = int(round(norm / 90.0) * 90) % 360
    return norm


def probe_media_details(path: Path, meta: dict | None = None) -> dict:
    """Return true display dimensions (accounting for displaymatrix rotation) and lowRes flag."""
    path = Path(path)
    ext = path.suffix.lower()
    if meta is None:
        meta = ffprobe_json(path)
    stream = next((s for s in meta.get("streams", []) if s.get("codec_type") == "video"), None)
    if not stream:
        raise RuntimeError(f"未检测到有效画面流：{path.name}")
    raw_w = int(stream.get("width") or 0)
    raw_h = int(stream.get("height") or 0)
    rotation = extract_rotation(stream)
    if rotation in (90, 270):
        disp_w, disp_h = raw_h, raw_w
    else:
        disp_w, disp_h = raw_w, raw_h
    short_edge = min(disp_w, disp_h) if disp_w > 0 and disp_h > 0 else 0
    low_res = bool(short_edge and short_edge < LOW_RES_SHORT_EDGE)
    kind = "image" if ext in IMAGE_EXTS else "video"
    duration = 0.0 if kind == "image" else round(float((meta.get("format") or {}).get("duration", 0) or 0), 2)
    return {
        "kind": kind,
        "width": disp_w,
        "height": disp_h,
        "rawWidth": raw_w,
        "rawHeight": raw_h,
        "rotation": rotation,
        "shortEdge": short_edge,
        "lowRes": low_res,
        "duration": duration,
        "needsTranscode": bool((ext in HEIF_EXTS) or (kind == "video" and rotation != 0)),
    }


def _convert_heif_to_jpg(src: Path, dst: Path) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.jpg")
    try:
        # 1) Try ffmpeg first (works on Linux/macOS builds with libheif/hevc)
        res = _run_cmd(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src), "-frames:v", "1", "-q:v", "2", str(tmp)],
            timeout=60,
        )
        if res.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            # 2) Fallback to macOS sips
            if shutil.which("sips"):
                res2 = _run_cmd(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "92", str(src), "--out", str(tmp)], timeout=60)
                if res2.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
                    tmp.unlink(missing_ok=True)
            # 3) Fallback to pillow / pillow-heif
            if not tmp.is_file():
                try:
                    try:
                        import pillow_heif  # type: ignore
                        pillow_heif.register_heif_opener()
                    except ImportError:
                        pass
                    from PIL import Image, ImageOps  # type: ignore
                    with Image.open(src) as img:
                        img = ImageOps.exif_transpose(img).convert("RGB")
                        img.save(tmp, format="JPEG", quality=92)
                except Exception as exc:
                    raise RuntimeError(f"无法将 HEIC/HEIF 照片转换为兼容 JPG：{src.name}（{exc}）") from exc
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise RuntimeError(f"HEIC/HEIF 转换输出为空：{src.name}")
        # Verify converted JPG is readable by ffprobe
        probe_media_details(tmp)
        os.replace(tmp, dst)
        return dst
    finally:
        tmp.unlink(missing_ok=True)


def _normalize_rotated_video(src: Path, dst: Path, expected_w: int = 0, expected_h: int = 0) -> Path:
    from transcode_guard import (
        background_ffmpeg_threads,
        background_transcode_slot,
        low_priority_preexec,
    )

    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.stem}.{uuid.uuid4().hex[:8]}.mp4")
    try:
        meta = ffprobe_json(src)
        src_info = probe_media_details(src, meta)
        has_audio = any(s.get("codec_type") == "audio" for s in meta.get("streams", []))
        scale_dims = _compute_normalized_scale(
            int(src_info.get("width") or expected_w or 0),
            int(src_info.get("height") or expected_h or 0),
        )
        threads = str(background_ffmpeg_threads())
        cmd = [
            "ffmpeg", "-nostdin", "-y", "-v", "error",
            "-i", str(src),
            "-map", "0:v:0",
        ]
        if has_audio:
            cmd += ["-map", "0:a:0?", "-c:a", "aac", "-b:a", "128k"]
        else:
            cmd += ["-an"]
        if scale_dims is not None:
            cmd += ["-vf", f"scale={scale_dims[0]}:{scale_dims[1]}:flags=lanczos"]
        # ffmpeg autorotates pixels by default; clear rotation metadata so downstream players/Chromium match pixels.
        cmd += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p",
            "-threads", threads,
            "-metadata:s:v:0", "rotate=0",
            "-movflags", "+faststart",
            str(tmp),
        ]
        with background_transcode_slot():
            res = _run_cmd(cmd, timeout=300, preexec_fn=low_priority_preexec())
        if res.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            raise RuntimeError(f"旋转视频校正失败：{src.name}（{(res.stderr or '').strip()[:300]}）")
        out_info = probe_media_details(tmp)
        if out_info["rotation"] != 0:
            raise RuntimeError(f"旋转视频校正后仍残留旋转元数据：{src.name}")
        if expected_w > 0 and expected_h > 0:
            # Verify orientation matches expected portrait/landscape aspect
            if (expected_w > expected_h) != (out_info["width"] > out_info["height"]):
                raise RuntimeError(
                    f"旋转视频校正后方向异常：{src.name} 预期 {expected_w}x{expected_h}，实得 {out_info['width']}x{out_info['height']}"
                )
        os.replace(tmp, dst)
        return dst
    finally:
        tmp.unlink(missing_ok=True)


def ensure_compatible_media(
    source_path: Path,
    content_sha: str,
    cache_root: Path,
    *,
    rotation: int | None = None,
    expected_w: int = 0,
    expected_h: int = 0,
) -> tuple[Path, bool]:
    """Return a Chromium/Linux-compatible working copy (preserving original untouched).

    Returns (working_path, converted_flag).
    """
    src = Path(source_path)
    ext = src.suffix.lower()
    if ext in HEIF_EXTS:
        dst = Path(cache_root) / f"{content_sha[:24]}.jpg"
        if dst.is_file() and dst.stat().st_size > 0:
            return dst, True
        return _convert_heif_to_jpg(src, dst), True
    if ext in VIDEO_EXTS:
        rot = rotation
        exp_w, exp_h = expected_w, expected_h
        if rot is None:
            info = probe_media_details(src)
            rot = info["rotation"]
            exp_w, exp_h = info["width"], info["height"]
        if rot % 360 != 0:
            dst = Path(cache_root) / f"{content_sha[:24]}-rot{rot}.mp4"
            if dst.is_file() and dst.stat().st_size > 0:
                return dst, True
            return _normalize_rotated_video(src, dst, exp_w, exp_h), True
    return src, False


# ---- P1-1: Scene semantic classification, safe generic B-roll pool & label guardrails ----

VALID_SCENE_TYPES = (
    "exterior", "lobby", "corridor", "lounge", "room",
    "dining", "garden", "activity", "medical", "bathroom", "detail", "other",
)

_UNSAFE_GENERIC_RE = re.compile(
    r"卫生间|洗手间|厕所|马桶|浴室|淋浴|洗漱台|垃圾桶|储物间|杂物间|消防栓|配电箱|"
    r"门牌特写|科室牌|海报特写|价格表|二维码|药品|针剂|病床|医疗器械特写|展柜特写|床单特写"
)

_SCENE_PATTERNS: tuple[tuple[str, re.Pattern], ...] = (
    ("bathroom", re.compile(r"卫生间|洗手间|厕所|浴室|淋浴|马桶|洗漱|适老化扶手.*浴|如厕")),
    ("medical", re.compile(r"康复|理疗|医务室|诊室|护士站|护理站|评估室|体检|理疗床|康复器械|诊疗|医疗")),
    ("dining", re.compile(r"餐厅|食堂|用餐|就餐|餐桌|美食|营养餐|膳食|点餐|厨房|菜品")),
    ("room", re.compile(r"居室|卧室|房间|单人间|双人间|套房|床位|床头|衣柜|居家空间|样板间|阳台房")),
    (
        "garden",
        re.compile(
            r"户外|花园|庭院|草坪|步道|凉亭|绿化|广场|露台|屋顶花园|树荫|公园|室外|农场|院内空地|"
            r"楼外.*(?:遮阳伞|竹椅|座椅|树木|花坛|休闲)|遮阳伞.*(?:竹椅|座椅|户外|楼外)"
        ),
    ),
    ("activity", re.compile(r"活动室|书画|棋牌|麻将|台球|乒乓|影音|电影|手工|唱歌|舞蹈|瑜伽|健身|阅览|图书|多感官|娱乐")),
    ("lobby", re.compile(r"大厅|前厅|大堂|接待|前台|入口大厅|中庭")),
    ("corridor", re.compile(r"走廊|过道|通道|电梯厅|连廊|楼梯")),
    ("lounge", re.compile(r"公共休闲|休息区|会客厅|茶吧|阳光房|咖啡吧|公共区域|公区|客厅")),
    ("exterior", re.compile(r"外立面|门头|外观|大楼|建筑|院区全景|大门|航拍|楼宇|园区入口|金属字.*墙面|招牌")),
    ("detail", re.compile(r"特写|展柜|相框|荣誉墙|奖牌|标牌|门牌|海报|宣传栏|证书")),
)

GENERIC_SAFE_SCENE_TYPES = frozenset({"exterior", "lobby", "corridor", "lounge"})

_SENTENCE_SCENE_RULES: tuple[tuple[re.Pattern, tuple[str, ...]], ...] = (
    (re.compile(r"户外|休闲广场|广场|花园|空中花园|庭院|步道|散步|绿化|露台|公园|室外|院区环境"), ("garden", "exterior")),
    (re.compile(r"餐厅|食堂|膳食|营养餐|餐食|三餐|就餐|用餐|低盐|低脂|饮食"), ("dining", "lounge")),
    (re.compile(r"浴室|卫生间|洗手间|淋浴|沐浴|马桶|洗漱"), ("bathroom", "room")),
    (re.compile(r"居室|房间|卧室|单人间|双人间|套房|床位|房型|分区住|自理生活区|生活照护区|适老"), ("room", "corridor", "lounge")),
    (re.compile(r"活动室|书画|棋牌|台球|乒乓|影音|阅览|阅读|手工|文娱|多功能活动|娱乐|社交"), ("activity", "lounge")),
    (re.compile(r"医务室|康复|理疗|医护|护理|健康监测|慢病|诊疗|三甲|就医|急救|救助"), ("medical", "lounge", "corridor")),
    (re.compile(r"大堂|大厅|前台|接待|会客"), ("lobby", "lounge")),
    (re.compile(r"位置|位于|坐落|地址|街道|轨道|地铁|公交|交通|区位|出门坐车|大门"), ("exterior", "garden", "lobby")),
)

_GENERIC_FILE_STEM_RE = re.compile(
    r"^(?:微信视频|微信图片|wechat|img|vid|mov|dsc|pxl|dcim|screenshot|screenrecording|"
    r"video|image|photo|clip|file|media|asset|cut|shot|render|final|export|mmexport|tmp|"
    r"[0-9a-f]{6,})$",
    re.IGNORECASE,
)

_STOP_DESC_WORDS = frozenset({
    "画面", "显示", "可见", "镜头", "两帧", "之间", "移动", "视角", "发生", "左右", "左侧", "右侧",
    "上方", "下方", "远处", "旁边", "内部", "区域", "空间", "环境", "背景", "配有", "设有", "摆放",
    "铺有", "装有", "带有", "进入", "露出", "转向", "摇向", "平移", "摇摄", "室内", "墙面", "地面",
    "门前", "实景", "机构", "养老", "公寓", "老年", "仅作", "同机构",
})

_SIGNAGE_EXTERIOR_RE = re.compile(r"大门|门头|门牌|招牌|金属字|石材墙面|院墙|园区入口|入口|门禁")


def infer_sentence_scene_types(text: str) -> tuple[str, ...]:
    """Infer preferred media sceneTypes (ordered by relevance) from a narration sentence."""
    content = str(text or "").strip()
    if not content:
        return ()
    ordered: list[str] = []
    for pat, scenes in _SENTENCE_SCENE_RULES:
        if pat.search(content):
            for st in scenes:
                if st not in ordered:
                    ordered.append(st)
    return tuple(ordered)


def _meaningful_filename_stem(path: str) -> str:
    base = Path(str(path or "")).stem.strip()
    if not base:
        return ""
    # Strip trailing copy/index suffixes like "大门1", "大门_02", "门头 (2)", "大门-2".
    cleaned = re.sub(r"(?:[\s_\-–—]*(?:\(\d+\)|（\d+）|\d+|copy|副本|新版|旧版))+$", "", base, flags=re.IGNORECASE).strip()
    cleaned = re.sub(r"[\s_\-–—]+", "", cleaned)
    if len(cleaned) < 2 or _GENERIC_FILE_STEM_RE.match(cleaned):
        return ""
    return cleaned.lower()


def _desc_bigrams(text: str) -> set[str]:
    clean_text = re.sub(r"仅作同机构环境背景[。．.]*", "", str(text or ""))
    # Strip quoted institution names so different shots mentioning the brand don't falsely collide
    # unless they also share visual subject terms.
    tokens = re.findall(r"[\u4e00-\u9fff]{2,}", clean_text)
    grams: set[str] = set()
    for tok in tokens:
        if tok in _STOP_DESC_WORDS:
            continue
        if len(tok) <= 2:
            grams.add(tok)
        else:
            for i in range(len(tok) - 1):
                bg = tok[i : i + 2]
                if bg not in _STOP_DESC_WORDS:
                    grams.add(bg)
    return grams


def compute_scene_groups(items: list[dict]) -> dict[str, str]:
    """Cluster visually/subject-identical assets (e.g., 大门1.mp4 and 大门2.mp4) into shared scene groups.

    Each item should contain ``path`` (unique key) and optionally ``name``, ``description``, ``sceneType``.
    Returns a mapping ``{path: group_id}`` where clustered items share the same ``group_id``.
    """
    valid = [item for item in items if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"]]
    n = len(valid)
    if n == 0:
        return {}
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    stems: list[str] = []
    scenes: list[str] = []
    grams_list: list[set[str]] = []
    signage_flags: list[bool] = []
    for item in valid:
        path = item["path"]
        name = str(item.get("name") or Path(path).name)
        desc = str(item.get("description") or "")
        st = item.get("sceneType")
        if not isinstance(st, str) or st not in VALID_SCENE_TYPES:
            st = classify_media_semantics(desc, name)["sceneType"]
        stems.append(_meaningful_filename_stem(name))
        scenes.append(st)
        grams_list.append(_desc_bigrams(desc))
        signage_flags.append(bool(_SIGNAGE_EXTERIOR_RE.search(f"{name} {desc}")) and st == "exterior")

    for i in range(n):
        for j in range(i + 1, n):
            # 1. Explicit numbered sequence of the same named subject (e.g., 大门1 / 大门2, 卧室A / 卧室B).
            if stems[i] and stems[i] == stems[j] and (scenes[i] == scenes[j] or "other" in (scenes[i], scenes[j])):
                union(i, j)
                continue
            # 2. Both are entrance/signage exterior shots of the same institution gate/wall.
            if signage_flags[i] and signage_flags[j]:
                union(i, j)
                continue
            # 3. Same sceneType with high visual-description bigram overlap.
            if scenes[i] == scenes[j] and scenes[i] != "other":
                gi, gj = grams_list[i], grams_list[j]
                if len(gi) >= 4 and len(gj) >= 4:
                    inter = len(gi & gj)
                    union_len = len(gi | gj)
                    if union_len > 0 and (inter / union_len) >= 0.48:
                        union(i, j)

    roots_to_members: dict[int, list[int]] = {}
    for idx in range(n):
        roots_to_members.setdefault(find(idx), []).append(idx)

    result: dict[str, str] = {}
    cluster_seq = 1
    for root in sorted(roots_to_members):
        members = roots_to_members[root]
        if len(members) >= 2:
            gid = f"G{cluster_seq}"
            cluster_seq += 1
            for idx in members:
                result[valid[idx]["path"]] = gid
        else:
            idx = members[0]
            result[valid[idx]["path"]] = f"S:{valid[idx]['path']}"
    return result


def classify_media_semantics(
    description: str,
    name: str = "",
    *,
    scene_type: str | None = None,
    generic_safe: bool | None = None,
) -> dict:
    """Classify a media item's scene type and whether it is safe as neutral context B-roll."""
    text = f"{description or ''} {name or ''}".strip()
    inferred_scene = "other"
    for stype, pat in _SCENE_PATTERNS:
        if pat.search(text):
            inferred_scene = stype
            break
    final_scene = scene_type if isinstance(scene_type, str) and scene_type in VALID_SCENE_TYPES else inferred_scene
    hard_unsafe = bool(_UNSAFE_GENERIC_RE.search(text)) or final_scene in ("bathroom", "detail")
    if hard_unsafe:
        final_safe = False
    elif isinstance(generic_safe, bool):
        final_safe = generic_safe
    else:
        final_safe = final_scene in GENERIC_SAFE_SCENE_TYPES
    return {"sceneType": final_scene, "genericSafe": final_safe}


_SPECIFIC_PLACE_LABEL_RE = re.compile(
    r"广场|花园|庭院|公园|步道|露台|屋顶|阳台|室外|户外|"
    r"餐厅|食堂|厨房|用餐区|就餐区|"
    r"居室|房间|卧室|单人间|双人间|套房|样板间|客厅|"
    r"活动室|活动区|书画室|棋牌室|影音室|阅览室|图书室|健身房|多功能厅|娱乐室|手工室|休闲区|茶吧|"
    r"康复室|康复中心|康复训练室|训练室|理疗室|医务室|诊室|护理站|护士站|评估室|体检室|多感官室|"
    r"大厅|大堂|前厅|走廊|浴室|卫生间|洗手间"
)

CHAPTER_HOOK_LABEL = "实地探访"
CHAPTER_CTA_LABEL = ""
CHAPTER_BODY_WHITELIST: tuple[str, ...] = (
    "院区概览",
    "交通区位",
    "医养配套",
    "照护服务",
    "居住环境",
    "膳食服务",
    "院内生活",
)
CHAPTER_BODY_FALLBACK = "院区介绍"
CHAPTER_BODY_ALLOWED = frozenset((*CHAPTER_BODY_WHITELIST, CHAPTER_BODY_FALLBACK))

_OFF_DOMAIN_LABEL_RE = re.compile(
    r"入学|升学|开学|招生|学费|校区|校园|教务|班级|年级|学生|小学|中学|高中|大学|幼儿园|学校|考学|补习|培训班"
)

_BODY_CHAPTER_TOPIC_RULES: tuple[tuple[str, re.Pattern], ...] = (
    (
        "交通区位",
        re.compile(
            r"地址|坐落|位于|位置|区位|交通|地铁|轻轨|公交|车站|出口|步行|车程|开车|自驾|探望方便|探视方便|紧邻|毗邻|附近|周边|路线"
        ),
    ),
    (
        "医养配套",
        re.compile(
            r"医疗|医养|医务室|医院|康复|理疗|诊室|科室|医保|定点|护理院|护士站|护理站|慢病|体检|急救|绿通|绿色通道|中医|用药|服药|医生|医师|巡诊|临终关怀|安宁疗护"
        ),
    ),
    (
        "照护服务",
        re.compile(
            r"照护|护理|失能|半失能|自理|失智|认知|介护|日托|短托|长托|长期托管|全周期|24小时|一对一|陪护|评估|分级|生活照料|护理团队|护工|专业团队|托管"
        ),
    ),
    (
        "居住环境",
        re.compile(
            r"居住|居室|房间|房型|卧室|单间|单人间|标间|双人间|多人间|夫妻间|套房|样板间|适老|适老化|无障碍|扶手|呼叫器|采光|通风|空调|新风|床位|装修|环境清新|居住空间"
        ),
    ),
    (
        "膳食服务",
        re.compile(
            r"膳食|餐饮|餐厅|食堂|厨房|营养餐|营养师|三餐|早中晚|点心|加餐|菜品|软食|流食|低糖|低盐|饮食|用餐|就餐|饭菜|配餐"
        ),
    ),
    (
        "院内生活",
        re.compile(
            r"活动|社工|文娱|娱乐|书画|棋牌|影音|电影|阅览|图书|钢琴|唱歌|合唱|手工|健身|广场|庭院|空中花园|花园|步道|散步|社交|精神需求|老有所乐|老有所学|兴趣课|生日会|节日|党员活动|多功能厅|茶吧|休闲"
        ),
    ),
    (
        "院区概览",
        re.compile(
            r"五星|四星|星级|始建|开业|占地|建筑面积|规模|简介|品牌|连锁|认证|ISO|理念|运营|定位|综合|养老机构|养老家园|老年公寓|福利中心|总床位|概况|概览"
        ),
    ),
)


def is_specific_place_label(label: str) -> bool:
    text = str(label or "").strip()
    return bool(text and _SPECIFIC_PLACE_LABEL_RE.search(text))


def is_off_domain_chapter_label(label: str) -> bool:
    text = str(label or "").strip()
    return bool(text and _OFF_DOMAIN_LABEL_RE.search(text))


def _score_body_topic(text: str) -> tuple[str | None, int]:
    src = str(text or "").strip()
    if not src:
        return None, 0
    best_label: str | None = None
    best_score = 0
    for topic_label, pat in _BODY_CHAPTER_TOPIC_RULES:
        hits = {m.group(0) for m in pat.finditer(src)}
        score = len(hits)
        if score > best_score:
            best_score = score
            best_label = topic_label
    return best_label, best_score


def infer_body_chapter_label(sentence_text: str, raw_label: str = "") -> str:
    """Resolve a body-section chapter label strictly into CHAPTER_BODY_WHITELIST or CHAPTER_BODY_FALLBACK.

    1. Keep ``raw_label`` directly if it is already in ``CHAPTER_BODY_WHITELIST``.
    2. Otherwise deterministically classify ``sentence_text`` into one of the 7 whitelist topics.
    3. If ``sentence_text`` gives no keyword hit and ``raw_label`` is not off-domain, try mapping ``raw_label``.
    4. Always fall back to ``CHAPTER_BODY_FALLBACK`` ("院区介绍") so labels are never empty or hallucinated.
    """
    cleaned = re.sub(r"[\r\n\s]+", "", str(raw_label or ""))
    if cleaned in CHAPTER_BODY_WHITELIST:
        return cleaned
    topic, score = _score_body_topic(sentence_text)
    if topic and score > 0:
        return topic
    if cleaned and not is_off_domain_chapter_label(cleaned):
        raw_topic, raw_score = _score_body_topic(cleaned)
        if raw_topic and raw_score > 0:
            return raw_topic
    return CHAPTER_BODY_FALLBACK


def normalize_chapter_label(
    label: str,
    *,
    kind: str = "fact",
    index: int = 1,
    total: int = 3,
    sentence_text: str = "",
) -> str:
    """Enforce Scheme-B chapter badge policy:
    - Opening hook (kind=='hook' or index==0): fixed '实地探访'
    - Closing CTA (kind=='cta'): hidden ''
    - Body sentences: strictly from the 7-item whitelist with deterministic fallback '院区介绍'
    """
    k = str(kind or "").strip().lower()
    if k == "cta":
        return CHAPTER_CTA_LABEL
    if k == "hook" or index == 0:
        return CHAPTER_HOOK_LABEL
    return infer_body_chapter_label(sentence_text, label)


def safe_context_label(label: str, sentence_text: str = "") -> str:
    """Downgrade a specific physical-place or invalid chapter label to a safe whitelist topic label."""
    text = str(label or "").strip()
    if not text:
        return CHAPTER_BODY_FALLBACK
    if text in CHAPTER_BODY_ALLOWED and not is_specific_place_label(text):
        return text
    return infer_body_chapter_label(sentence_text, text)


_COVERAGE_BUCKETS: tuple[tuple[str, str, re.Pattern], ...] = (
    ("garden", "户外花园/庭院", re.compile(r"花园|庭院|户外|广场|草坪|步道|露台|屋顶花园|绿化")),
    ("dining", "营养餐厅/膳食", re.compile(r"餐厅|食堂|膳食|营养餐|三餐|就餐|用餐")),
    ("room", "居室/居住空间", re.compile(r"居室|房间|单人间|双人间|套房|卧室|床位|适老化房")),
    ("activity", "文娱/活动空间", re.compile(r"活动室|书画|棋牌|影音|阅览|手工|健身|多功能厅|社工活动")),
    ("medical", "康复/医务配套", re.compile(r"康复|理疗|医务室|护士站|护理站|体检|评估室|中医理疗")),
    ("lobby", "公区/接待大厅", re.compile(r"大厅|大堂|前厅|公区|公共区域|接待|公共休闲")),
)


def compute_coverage_gaps(texts: list[str], media_entries: list[dict]) -> list[dict]:
    """Compare institution text mentions against visual media sceneTypes to surface non-blocking material gaps."""
    corpus = "\n".join(str(t or "") for t in texts if t)
    if not corpus.strip() or not media_entries:
        return []
    covered_scenes = set()
    for item in media_entries:
        if not isinstance(item, dict):
            continue
        sem = classify_media_semantics(
            item.get("description", ""),
            item.get("name", ""),
            scene_type=item.get("sceneType"),
            generic_safe=item.get("genericSafe"),
        )
        covered_scenes.add(sem["sceneType"])
    gaps = []
    for scene_type, label, pat in _COVERAGE_BUCKETS:
        if pat.search(corpus) and scene_type not in covered_scenes:
            # 'lounge' or 'exterior' can partially cover 'lobby'
            if scene_type == "lobby" and covered_scenes & {"lounge", "exterior", "corridor"}:
                continue
            gaps.append({
                "sceneType": scene_type,
                "label": label,
                "hint": f"文档提及「{label}」，但实拍素材暂未覆盖；建议补充 1–2 段实拍，若暂缺将自动使用院区环境空镜安全呈现。",
            })
    return gaps
