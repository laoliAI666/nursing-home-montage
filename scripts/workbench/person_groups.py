"""Digital human grouping storage and CRUD helpers (many-to-many, stored in project.json)."""
from __future__ import annotations

import re
import time
import uuid
from typing import Any

MAX_GROUP_NAME_LEN = 24
MAX_GROUPS = 200


def _clean_group_name(value: Any) -> str:
    return re.sub(r'[\r\n\t]+', ' ', str(value or '')).strip()


def _raw_groups(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    settings = cfg.get('settings') if isinstance(cfg, dict) else None
    raw = (settings or {}).get('person_groups') if isinstance(settings, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        gid = str(item.get('id') or '').strip()
        name = _clean_group_name(item.get('name'))
        if not gid or not name or gid in seen_ids:
            continue
        seen_ids.add(gid)
        out.append({
            'id': gid,
            'name': name[:MAX_GROUP_NAME_LEN],
            'createdAt': float(item.get('createdAt') or 0.0),
        })
    return out


def person_group_ids(cfg: dict[str, Any], person: dict[str, Any]) -> list[str]:
    """Return deduplicated, valid group IDs assigned to ``person``."""
    valid_ids = {g['id'] for g in _raw_groups(cfg)}
    raw = person.get('group_ids') if isinstance(person, dict) else None
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in raw:
        gid = str(item or '').strip()
        if gid and gid in valid_ids and gid not in seen:
            seen.add(gid)
            result.append(gid)
    return result


def load_person_groups(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Return public list of person groups with live member counts."""
    groups = _raw_groups(cfg)
    counts = {g['id']: 0 for g in groups}
    people = cfg.get('people') if isinstance(cfg, dict) else None
    if isinstance(people, dict):
        for person in people.values():
            if not isinstance(person, dict):
                continue
            for gid in person_group_ids(cfg, person):
                counts[gid] = counts.get(gid, 0) + 1
    return [
        {
            'id': g['id'],
            'name': g['name'],
            'count': counts.get(g['id'], 0),
            'createdAt': g['createdAt'],
        }
        for g in groups
    ]


def _find_duplicate(groups: list[dict[str, Any]], name: str, *, exclude_id: str = '') -> dict[str, Any] | None:
    key = name.casefold()
    for g in groups:
        if exclude_id and g['id'] == exclude_id:
            continue
        if g['name'].casefold() == key:
            return g
    return None


def _write_groups(cfg: dict[str, Any], groups: list[dict[str, Any]]) -> None:
    settings = cfg.setdefault('settings', {})
    settings['person_groups'] = [
        {'id': g['id'], 'name': g['name'], 'createdAt': g.get('createdAt') or 0.0}
        for g in groups
    ]


def create_person_group(cfg: dict[str, Any], name: Any) -> dict[str, Any]:
    cleaned = _clean_group_name(name)
    if not cleaned:
        raise ValueError('请输入分组名称。')
    if len(cleaned) > MAX_GROUP_NAME_LEN:
        raise ValueError(f'分组名称最多 {MAX_GROUP_NAME_LEN} 个字。')
    groups = _raw_groups(cfg)
    if len(groups) >= MAX_GROUPS:
        raise ValueError(f'最多支持创建 {MAX_GROUPS} 个分组。')
    dup = _find_duplicate(groups, cleaned)
    if dup is not None:
        raise ValueError(f'已有同名分组「{dup["name"]}」，不允许重复创建。')
    entry = {
        'id': 'pg-' + uuid.uuid4().hex[:12],
        'name': cleaned,
        'createdAt': round(time.time(), 3),
    }
    groups.append(entry)
    _write_groups(cfg, groups)
    return {**entry, 'count': 0}


def rename_person_group(cfg: dict[str, Any], group_id: Any, name: Any) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    cleaned = _clean_group_name(name)
    if not gid:
        raise ValueError('缺少分组 ID。')
    if not cleaned:
        raise ValueError('请输入分组名称。')
    if len(cleaned) > MAX_GROUP_NAME_LEN:
        raise ValueError(f'分组名称最多 {MAX_GROUP_NAME_LEN} 个字。')
    groups = _raw_groups(cfg)
    target = next((g for g in groups if g['id'] == gid), None)
    if target is None:
        raise ValueError('目标分组不存在。')
    dup = _find_duplicate(groups, cleaned, exclude_id=gid)
    if dup is not None:
        raise ValueError(f'已有同名分组「{dup["name"]}」，请换一个名称。')
    target['name'] = cleaned
    _write_groups(cfg, groups)
    return next(g for g in load_person_groups(cfg) if g['id'] == gid)


def delete_person_group(cfg: dict[str, Any], group_id: Any) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    if not gid:
        raise ValueError('缺少分组 ID。')
    groups = _raw_groups(cfg)
    target = next((g for g in groups if g['id'] == gid), None)
    if target is None:
        raise ValueError('目标分组不存在。')
    remaining = [g for g in groups if g['id'] != gid]
    _write_groups(cfg, remaining)
    people = cfg.get('people') if isinstance(cfg, dict) else None
    if isinstance(people, dict):
        for person in people.values():
            if not isinstance(person, dict):
                continue
            cur = person.get('group_ids')
            if isinstance(cur, list) and gid in cur:
                cleaned_ids = [x for x in cur if str(x or '').strip() != gid]
                if cleaned_ids:
                    person['group_ids'] = cleaned_ids
                else:
                    person.pop('group_ids', None)
    return target


def assign_people_to_group(
    cfg: dict[str, Any],
    group_id: Any,
    people_ids: Any,
    *,
    mode: str = 'add',
) -> dict[str, Any]:
    gid = str(group_id or '').strip()
    if not gid:
        raise ValueError('请选择目标分组。')
    groups = _raw_groups(cfg)
    target = next((g for g in groups if g['id'] == gid), None)
    if target is None:
        raise ValueError('目标分组不存在。')
    if mode not in ('add', 'remove'):
        raise ValueError('不支持的分组操作模式。')
    if not isinstance(people_ids, list) or not people_ids:
        raise ValueError('请先勾选至少一位数字人。')
    people = cfg.get('people') if isinstance(cfg, dict) else None
    if not isinstance(people, dict):
        raise ValueError('数字人列表为空。')

    valid_ids = {g['id'] for g in groups}
    updated = 0
    matched = 0
    seen_pids: set[str] = set()
    for raw_pid in people_ids:
        pid = str(raw_pid or '').strip()
        if not pid or pid in seen_pids or pid not in people:
            continue
        seen_pids.add(pid)
        matched += 1
        person = people[pid]
        cur = [x for x in (person.get('group_ids') or []) if str(x or '').strip() in valid_ids]
        deduped = list(dict.fromkeys(str(x).strip() for x in cur))
        if mode == 'add':
            if gid not in deduped:
                deduped.append(gid)
                updated += 1
            person['group_ids'] = deduped
        else:
            if gid in deduped:
                deduped = [x for x in deduped if x != gid]
                updated += 1
            if deduped:
                person['group_ids'] = deduped
            else:
                person.pop('group_ids', None)
    if matched == 0:
        raise ValueError('所选数字人不存在。')
    return {
        'group': next(g for g in load_person_groups(cfg) if g['id'] == gid),
        'matched': matched,
        'updated': updated,
        'mode': mode,
    }


def set_person_groups(cfg: dict[str, Any], person: dict[str, Any], group_ids: Any) -> list[str]:
    """Set the full list of group IDs for a single person (many-to-many)."""
    valid_ids = {g['id'] for g in _raw_groups(cfg)}
    if not isinstance(group_ids, list):
        person.pop('group_ids', None)
        return []
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in group_ids:
        gid = str(item or '').strip()
        if gid and gid in valid_ids and gid not in seen:
            seen.add(gid)
            cleaned.append(gid)
    if cleaned:
        person['group_ids'] = cleaned
    else:
        person.pop('group_ids', None)
    return cleaned
