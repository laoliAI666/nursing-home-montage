"""Institution-owned, versioned local materials. Task inputs are immutable snapshots."""
from pathlib import Path
import hashlib
import re
import shutil
import time
import uuid


def fingerprint(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class Library:
    def __init__(self, app, read, write):
        self.app, self.read, self.write = app, read, write
        self.root = app.data / "library"
        app.ensure_dir(self.root)

    def path(self, ident):
        if not re.fullmatch(r"[a-f0-9]{12}", ident):
            raise ValueError("机构不存在")
        return self.root / ident / "institution.json"

    def get(self, ident):
        value = self.read(self.path(ident))
        if not value:
            raise ValueError("机构不存在")
        return value

    def records(self):
        return sorted((self.read(p) for p in self.root.glob("*/institution.json")), key=lambda x: x["updated"], reverse=True)

    def asset(self, ident, aid):
        value = self.get(ident)
        asset = next((a for a in value["assets"] if a["id"] == aid), None)
        if not asset:
            raise ValueError("素材不存在")
        return asset, self.path(ident).parent / "assets" / asset["stored"]

    def public(self, value, detail=False):
        current = [a for a in value["assets"] if a["current"]]
        enabled = [a for a in current if a["enabled"]]
        ident = value["id"]
        tasks = [t for t in self.app.tasks() if t.get("institutionId") == ident]
        from product_archive import product_deletion
        from institution_cover import resolve_institution_cover
        completed_count = 0
        for task in tasks:
            rows = self.app.queue.for_task(task['id'])
            indices = [row['index'] for row in rows if row['status'] == 'completed'] if rows else (
                range(task['count']) if task['status'] == 'completed' else ())
            completed_count += sum(not product_deletion(task, index) for index in indices)
        prep = getattr(self.app, "material_prep", None)
        prep_data = prep._load(ident) if prep else None
        cover, cover_time, cover_focus_y = resolve_institution_cover(value, prep_data)
        thumb_url = None
        if cover:
            thumb_params = []
            if cover.get("kind") == "video" and cover_time is not None:
                thumb_params.append(f"t={cover_time:.2f}")
            c_ver = str(cover.get("sha256") or "")[:12]
            if c_ver:
                thumb_params.append(f"v={c_ver}")
            thumb_url = f"/media/library/{ident}/{cover['id']}/thumb" + (f"?{'&'.join(thumb_params)}" if thumb_params else "")
        result = {k: value.get(k) for k in ("id", "name", "address", "description", "created", "updated", "revision", "reference", "coverAsset", "createdByName", "updatedByName")}
        result.update(counts={k: sum(a["kind"] == k for a in enabled) for k in ("video", "image", "text")},
                      fileCount=len(current), enabledCount=len(enabled), taskCount=len(tasks),
                      completedCount=completed_count,
                      thumbnail=thumb_url,
                      thumbnailFocusY=cover_focus_y)
        if prep:
            result["materialPrep"] = prep.summary(value, prep_data)
        result['completedCount']+=sum(len(a['results']) for a in self.app.archive.public() if a.get('institutionId')==ident and not any(t['id']==a['id'] for t in tasks))
        if detail:
            def _asset_view(a):
                v_tag = str(a.get("sha256") or "")[:12]
                vq = f"?v={v_tag}" if v_tag else ""
                return {k: v for k, v in a.items() if k != "stored"} | {
                    "url": f"/media/library/{ident}/{a['id']}/file",
                    "previewUrl": f"/media/library/{ident}/{a['id']}/preview{vq}" if a["kind"] in ("video", "image") else None,
                    "thumbnail": f"/media/library/{ident}/{a['id']}/thumb{vq}" if a["kind"] != "text" else None,
                    "textUrl": f"/api/library/{ident}/text/{a['id']}" if a["kind"] == "text" else None,
                    **({"analysis": prep.asset_view(ident, a, prep_data)} if prep else {}),
                }
            result["assets"] = [_asset_view(a) for a in current]
            result["history"] = value.get("history", [])[-30:]
            result["sources"] = value.get("sources", [])
            result["tasks"] = [self.app.public_task(t) for t in tasks]
        return result

    def save(self, values, ident=None, *, actor=None):
        with self.app.transaction():
            creating = ident is None
            value = self.get(ident) if ident else {"id": uuid.uuid4().hex[:12], "created": time.time(), "revision": 0, "assets": [], "history": [], "sources": []}
            if actor is not None:
                if creating:
                    value["createdBy"] = actor.user_id
                    value["createdByName"] = actor.display_name
                value["updatedBy"] = actor.user_id
                value["updatedByName"] = actor.display_name
            name = str(values.get("name", value.get("name", ""))).strip()[:120]
            if not name:
                raise ValueError("请填写养老院名称")
            if creating and any(x["name"] == name and x.get("address", "") == str(values.get("address", "")).strip() for x in self.records()):
                raise ValueError("这家机构已经建档，请到资料库打开它并补充资料")
            if values.get("folder") and not self.app.scan(values["folder"])["files"]:
                raise ValueError("文件夹中没有可用的视频、照片或介绍文档")
            change = creating or any(str(values.get(k, value.get(k, ""))).strip() != value.get(k, "") for k in ("name", "address", "description"))
            for key, limit in (("name", 120), ("address", 500), ("description", 40000)):
                value[key] = str(values.get(key, value.get(key, ""))).strip()[:limit]
            if values.get("coverAsset"):
                asset = next((a for a in value["assets"] if a["id"] == values["coverAsset"] and a["current"] and a["kind"] in ("image", "video")), None)
                if not asset:
                    raise ValueError("请选择当前版本的照片或视频作为封面")
                change = change or value.get("coverAsset") != asset["id"]
                value["coverAsset"] = asset["id"]
            if change:
                self.commit(value, "建立机构资料" if creating else "更新机构名称、位置或介绍")
            if values.get("folder"):
                return self.add_source(value["id"], values["folder"])
            return self.public(value, True)

    def commit(self, value, message):
        value["revision"] += 1
        value["updated"] = time.time()
        value["history"].append({"time": value["updated"], "revision": value["revision"], "message": message})
        self.write(self.path(value["id"]), value)
        if hasattr(self.app, "store"):
            self.app.store.sync_institution(value["id"])

    def _unique_asset_name(self, value, rel_name):
        used = {str(a.get("name") or "").lower() for a in value.get("assets", []) if a.get("current")}
        if rel_name.lower() not in used:
            return rel_name
        rel = Path(rel_name)
        stem, suffix, parent = rel.stem, rel.suffix, rel.parent
        idx = 2
        while True:
            candidate_name = f"{stem} ({idx}){suffix}"
            candidate = (parent / candidate_name).as_posix() if str(parent) != "." else candidate_name
            if candidate.lower() not in used:
                return candidate
            idx += 1

    def add_source(self, ident, folder, record_source=True):
        source = self.app.scan(folder)
        if not source["files"]:
            raise ValueError("文件夹中没有可用的视频、照片或介绍文档")
        staged_root = (self.app.data / "uploads").resolve()
        source_path = Path(source["folder"]).resolve()
        staged = source_path.is_relative_to(staged_root)
        with self.app.transaction():
            value = self.get(ident)
            source_versions = None if staged else value.setdefault("sourceVersions", {}).setdefault(source["folder"], {})
            assets_dir = self.path(ident).parent / "assets"
            assets_dir.mkdir(exist_ok=True)
            added = changed = skipped = 0
            for row in source["files"]:
                path = Path(source["folder"]) / row["name"]
                sha = fingerprint(path)
                if not staged and source_versions.get(row["name"]) == sha:
                    skipped += 1
                    continue
                old = None
                if not staged:
                    old = next(
                        (a for a in value["assets"]
                         if a["current"] and a.get("sourceFolder") == source["folder"] and a.get("sourceRelName") == row["name"]),
                        None,
                    )
                    if old is None and row["name"] in source_versions:
                        old = next((a for a in value["assets"] if a["current"] and a["name"] == row["name"]), None)
                if old is not None:
                    source_versions[row["name"]] = sha
                    if old["sha256"] == sha:
                        skipped += 1
                        continue
                    aid = uuid.uuid4().hex[:12]
                    stored = aid + path.suffix.lower()
                    shutil.copy2(path, assets_dir / stored)
                    old["current"] = False
                    changed += 1
                    entry = {
                        "id": aid,
                        "name": old["name"],
                        "kind": row["kind"],
                        "bytes": row["bytes"],
                        "sha256": sha,
                        "stored": stored,
                        "current": True,
                        "enabled": True,
                        "version": old["version"] + 1,
                        "added": time.time(),
                        "sourceFolder": source["folder"],
                        "sourceRelName": row["name"],
                    }
                    if old.get("originalName"):
                        entry["originalName"] = old["originalName"]
                    value["assets"].append(entry)
                    continue
                dup = next(
                    (a for a in value["assets"]
                     if a["current"] and a["sha256"] == sha and (
                         a["name"] == row["name"]
                         or a.get("originalName") == row["name"]
                         or a.get("sourceRelName") == row["name"]
                     )),
                    None,
                )
                if dup is not None:
                    if not staged:
                        source_versions[row["name"]] = sha
                    skipped += 1
                    continue
                if not staged:
                    source_versions[row["name"]] = sha
                aid = uuid.uuid4().hex[:12]
                stored = aid + path.suffix.lower()
                shutil.copy2(path, assets_dir / stored)
                asset_name = self._unique_asset_name(value, row["name"])
                added += 1
                entry = {
                    "id": aid,
                    "name": asset_name,
                    "kind": row["kind"],
                    "bytes": row["bytes"],
                    "sha256": sha,
                    "stored": stored,
                    "current": True,
                    "enabled": True,
                    "version": 1,
                    "added": time.time(),
                }
                if asset_name != row["name"]:
                    entry["originalName"] = row["name"]
                if not staged:
                    entry["sourceFolder"] = source["folder"]
                    entry["sourceRelName"] = row["name"]
                value["assets"].append(entry)
            if record_source and not staged and source["folder"] not in value["sources"]:
                value["sources"].append(source["folder"])
            if added or changed:
                self.commit(value, f"新增 {added} 个素材，更新 {changed} 个文件版本")
            else:
                self.write(self.path(ident), value)
        if staged:
            self._cleanup_staged_upload(source_path, staged_root)
        prep = getattr(self.app, "material_prep", None)
        if prep and (added or changed or prep.needs_incremental(self.get(ident))):
            prep.start(ident, mode="incremental", auto=True)
        result = self.public(self.get(ident), True)
        result["importResult"] = {"added": added, "updated": changed, "unchanged": skipped}
        return result

    def _cleanup_staged_upload(self, source_path: Path, staged_root: Path):
        """Remove the staged upload group directory after files have been safely copied into library."""
        try:
            rel = source_path.relative_to(staged_root)
            # Uploads live under uploads/<owner>/<group>[/<subfolder>]; clean the <group> dir.
            if len(rel.parts) >= 2:
                group_dir = staged_root / rel.parts[0] / rel.parts[1]
            elif len(rel.parts) == 1:
                group_dir = staged_root / rel.parts[0]
            else:
                return
            if group_dir.is_dir() and group_dir != staged_root:
                shutil.rmtree(group_dir, ignore_errors=True)
            parent = group_dir.parent
            if parent != staged_root and parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except (ValueError, OSError):
            pass

    def sync(self, ident):
        value = self.get(ident)
        missing, changed = [], 0
        for folder in list(value.get("sources", [])):
            if not Path(folder).is_dir():
                missing.append(folder)
                continue
            result = self.add_source(ident, folder)
            changed += result["importResult"]["added"] + result["importResult"]["updated"]
        result = self.public(self.get(ident), True)
        result["syncResult"] = {"changed": changed, "missing": missing}
        return result

    def enable(self, ident, aid, enabled):
        changed_to_enabled = False
        with self.app.transaction():
            value = self.get(ident)
            asset = next((a for a in value["assets"] if a["id"] == aid and a["current"]), None)
            if not asset:
                raise ValueError("素材不存在或已被新版本替代")
            if asset["enabled"] != enabled:
                asset["enabled"] = enabled
                changed_to_enabled = bool(enabled)
                self.commit(value, ("纳入新制作：" if enabled else "暂不用于新制作：") + asset["name"])
        prep = getattr(self.app, "material_prep", None)
        if changed_to_enabled and prep and prep.needs_incremental(self.get(ident)):
            prep.start(ident, mode="incremental", auto=True)
        return self.public(self.get(ident), True)

    def snapshot(self, ident, task_id):
        with self.app.transaction():
            value = self.get(ident)
            selected = [a for a in value["assets"] if a["current"] and a["enabled"]]
            counts = {k: sum(a["kind"] == k for a in selected) for k in ("video", "image", "text")}
            if not counts["video"]:
                raise ValueError("这家机构还没有可用的实拍视频，请先补充素材")
            if not counts["text"] and not value["description"]:
                raise ValueError("请先补充这家机构的介绍文字或上传介绍文档")
            destination = self.app.task_path(task_id).parent / "source"
            destination.mkdir(parents=True, exist_ok=True)
            manifest = []
            used_dests = set()
            for a in selected:
                src = self.path(ident).parent / "assets" / a["stored"]
                if not src.is_file() or fingerprint(src) != a["sha256"]:
                    raise ValueError("素材文件缺失或被修改，请重新导入：" + a["name"])
                snap_name = a["name"]
                if snap_name.lower() in used_dests:
                    rel = Path(snap_name)
                    candidate = f"{rel.stem}_{a['id'][:6]}{rel.suffix}"
                    snap_name = (rel.parent / candidate).as_posix() if str(rel.parent) != "." else candidate
                used_dests.add(snap_name.lower())
                dest = destination / snap_name
                dest.parent.mkdir(parents=True, exist_ok=True)
                from publish_assets import link_or_copy
                link_or_copy(src, dest)
                manifest.append({"id": a["id"], "name": snap_name, "sha256": a["sha256"], "version": a["version"]})
            introduction = "机构名称：" + value["name"] + ("\n机构位置：" + value["address"] if value["address"] else "") + ("\n用户确认的机构介绍：\n" + value["description"] if value["description"] else "")
            (destination / ("000_机构资料_" + ident + ".txt")).write_text(introduction, encoding="utf-8")
            return {"institutionId": ident, "institutionName": value["name"], "institutionRevision": value["revision"], "source": str(destination), "materialSnapshot": manifest, "counts": {**counts, "text": counts["text"] + 1}}

    def bootstrap(self):
        marker = self.app.data / "library-migration.json"
        if marker.exists():
            return
        selected = self.read(self.app.data / "selected-source.json", {}).get("folder")
        ident = None
        if selected and Path(selected).is_dir() and not self.records():
            result = self.save({"name": Path(selected).name, "folder": selected})
            ident = result["id"]
            baseline = self.read(self.app.project / "项目状态.json", {})
            value = self.get(ident)
            if value["name"] in baseline.get("project", "") and self.app.reference()["available"]:
                value["reference"] = True
                self.write(self.path(ident), value)
            for task in self.app.tasks():
                if Path(task["source"]).resolve() == Path(selected).resolve() and not task.get("institutionId"):
                    self.app.update(task["id"], institutionId=ident, institutionName=value["name"], institutionRevision=None)
        self.write(marker, {"version": 1, "institution": ident, "at": time.time()})
