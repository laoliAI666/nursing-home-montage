"""Keep deliverables independently; remove only the selected task's owned data."""
from pathlib import Path
import hashlib
import os
import re
import shutil
import struct
import threading
import time
import uuid
import zipfile

MAX_BATCH_DELETE = 200
MAX_BATCH_DOWNLOAD = 100


def safe_package_name(title, fallback='养老院探访'):
    safe = re.sub(r'[^\w\-\u3400-\u9fff（）()]', '_', str(title or fallback))[:70].strip('_')
    return safe or fallback


def write_batch_packages_zip(stream, entries):
    """Stream one or more publish packages into a single ZIP without re-compressing media."""
    if not entries:
        raise ValueError('请先勾选要下载的成品')
    single = len(entries) == 1
    width = max(2, len(str(len(entries))))
    with zipfile.ZipFile(stream, 'w', zipfile.ZIP_STORED, allowZip64=True) as archive:
        for pos, entry in enumerate(entries, start=1):
            safe = safe_package_name(entry.get('title'))
            prefix = '' if single else f'{pos:0{width}d}_{safe}/'
            video = entry.get('video')
            cover = entry.get('cover')
            copy_path = entry.get('copy_path')
            copy_text = entry.get('copy_text')
            package_zip = entry.get('package_zip')
            if video and Path(video).is_file():
                archive.write(Path(video), f'{prefix}{safe}.mp4')
                if cover and Path(cover).is_file():
                    from media_variants import cover_arcname, ensure_cover_3x4
                    publish_cover = ensure_cover_3x4(Path(cover))
                    archive.write(publish_cover, f'{prefix}{cover_arcname(safe, publish_cover)}')
                if copy_path and Path(copy_path).is_file():
                    archive.write(Path(copy_path), f'{prefix}{safe}_发布文案.txt')
                elif copy_text is not None:
                    archive.writestr(f'{prefix}{safe}_发布文案.txt', str(copy_text).encode('utf-8'))
            elif package_zip and Path(package_zip).is_file():
                with zipfile.ZipFile(Path(package_zip), 'r') as src:
                    for info in src.infolist():
                        if info.is_dir():
                            continue
                        parts = [p for p in Path(info.filename).parts if p not in ('', '.', '..') and not p.startswith('/')]
                        if not parts:
                            continue
                        member = '/'.join(parts)
                        with src.open(info, 'r') as r, archive.open(f'{prefix}{member}', 'w') as w:
                            shutil.copyfileobj(r, w, 256 * 1024)
            else:
                raise ValueError(f'成品「{entry.get("title") or safe}」文件缺失，无法打包下载')


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def safe_file_size(path) -> int | None:
    if not path:
        return None
    p = Path(path)
    try:
        if p.is_symlink() or not p.is_file():
            return None
        size = p.stat().st_size
        return int(size) if size > 0 else None
    except OSError:
        return None


def mp4_duration_seconds(path) -> float | None:
    """Fast zero-subprocess MP4 duration probe from the moov/mvhd box."""
    if not path:
        return None
    p = Path(path)
    try:
        if p.is_symlink() or not p.is_file():
            return None
        file_size = p.stat().st_size
        if file_size < 16:
            return None
        with p.open('rb') as f:
            pos = 0
            moov_range = None
            for _ in range(128):
                if pos + 8 > file_size:
                    break
                f.seek(pos)
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                box_size, box_type = struct.unpack('>I4s', hdr)
                header_len = 8
                if box_size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    box_size = struct.unpack('>Q', ext)[0]
                    header_len = 16
                elif box_size == 0:
                    box_size = file_size - pos
                if box_size < header_len or pos + box_size > file_size:
                    break
                if box_type == b'moov':
                    moov_range = (pos + header_len, pos + box_size)
                    break
                pos += box_size
            if moov_range is None:
                return None
            cur, end = moov_range
            for _ in range(256):
                if cur + 8 > end:
                    break
                f.seek(cur)
                hdr = f.read(8)
                if len(hdr) < 8:
                    break
                box_size, box_type = struct.unpack('>I4s', hdr)
                header_len = 8
                if box_size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        break
                    box_size = struct.unpack('>Q', ext)[0]
                    header_len = 16
                elif box_size == 0:
                    box_size = end - cur
                if box_size < header_len or cur + box_size > end:
                    break
                if box_type == b'mvhd':
                    payload_len = min(box_size - header_len, 64)
                    if payload_len < 20:
                        return None
                    data = f.read(payload_len)
                    if len(data) < 20:
                        return None
                    ver = data[0]
                    if ver == 0 and len(data) >= 20:
                        timescale, duration = struct.unpack('>II', data[12:20])
                    elif ver == 1 and len(data) >= 32:
                        timescale, duration = struct.unpack('>IQ', data[20:32])
                    else:
                        return None
                    if timescale > 0 and duration > 0:
                        return round(duration / timescale, 2)
                    return None
                cur += box_size
    except OSError:
        return None
    return None


def product_deletion(task, index):
    return task.get('productDeletions', {}).get(str(index))


class ProductArchive:
    def __init__(self,app,read,write):
        self.app,self.read,self.write=app,read,write
        self.root=app.data/'products'
        self.requests=app.data/'task-deletions'
        self.lock=threading.Lock()
        self.worker=None
        if any(p.is_symlink() or p.resolve()!=p.absolute() for p in (self.root,self.requests)):raise ValueError('成品和清理请求目录不能是链接')

    def request_path(self,ident):
        self.app.task_path(ident)  # Validate without accessing task contents.
        return self.requests/(ident+'.json')

    def ensure_available(self,ident):
        if self.request_path(ident).exists():raise ValueError('任务正在删除清理或等待重试，请先完成清理；成品将保留在成品库')

    def pending(self):
        return [self.read(p,{}) for p in self.requests.glob('*.json')]

    def records(self):
        return [self.read(p) for p in self.root.glob('*/manifest.json')]

    def _resolve_video_path(self, item: dict, index: int, version: str) -> Path | None:
        if item.get('workspace'):
            try:
                from workspace import delivery_folder
                df = delivery_folder(item, int(index), str(version))
                if df is not None:
                    cand = df / 'final.mp4'
                    if cand.is_file() and not cand.is_symlink():
                        return cand
            except Exception:
                pass
        ident = item.get('id')
        if ident:
            cand = self.root / str(ident) / str(int(index)) / str(version) / 'final.mp4'
            if cand.is_file() and not cand.is_symlink():
                return cand
        return None

    def video_size_bytes(self, item: dict, index: int, version: str) -> int | None:
        return safe_file_size(self._resolve_video_path(item, index, version))

    def video_duration_seconds(self, item: dict, index: int, version: str) -> float | None:
        return mp4_duration_seconds(self._resolve_video_path(item, index, version))

    def public(self):
        result=[]
        for item in self.records():
            task={k:item.get(k) for k in ('id','title','institutionId','institutionName','personName','created','updated')}
            task['results']=[]
            versions=[]
            for p in item['products']:
                row={k:p[k] for k in ('index','version','label','title')}
                if p.get('personId'):
                    row['personId'] = p['personId']
                if p.get('personName'):
                    row['personName'] = p['personName']
                duration = p.get('duration')
                video_size = p.get('videoSizeBytes')
                if duration is None or video_size is None:
                    vpath = self._resolve_video_path(item, p['index'], p['version'])
                    if video_size is None:
                        video_size = safe_file_size(vpath)
                    if duration is None and vpath is not None:
                        duration = mp4_duration_seconds(vpath)
                if duration is not None:
                    row['duration'] = duration
                if video_size is not None:
                    row['videoSizeBytes'] = int(video_size)
                if p.get('reviewNotices'):
                    row['reviewNotices'] = p['reviewNotices']
                if p.get('needsManualCheck'):
                    row['needsManualCheck'] = True
                if p.get('visualReviewStatus'):
                    row['visualReviewStatus'] = p['visualReviewStatus']
                if p.get('revision'):
                    row['revision'] = p['revision']
                hashes = p.get('sha256') or {}
                bust = int(p.get('coverUpdatedAt') or item.get('updated') or 0)
                v_tag = (hashes.get('final.mp4') or '')[:12] or (str(bust) if bust else '')
                c_tag = (hashes.get('cover.jpg') or hashes.get('cover.png') or '')[:12] or (str(bust) if bust else '')
                vq = f"?v={v_tag}" if v_tag else ""
                cq = f"?v={c_tag}" if c_tag else ""
                row['video'] = f"/media/archive/{item['id']}/{p['index']}/{p['version']}/video{vq}"
                row['videoPreview'] = f"/media/archive/{item['id']}/{p['index']}/{p['version']}/preview{vq}"
                row['cover'] = f"/media/archive/{item['id']}/{p['index']}/{p['version']}/cover{cq}"
                row['coverThumb'] = f"/media/archive/{item['id']}/{p['index']}/{p['version']}/cover-thumb{cq}"
                row['package'] = f"/media/archive/{item['id']}/{p['index']}/{p['version']}/package"
                versions.append(row)
            for index in sorted({p['index'] for p in versions}):
                options=[p for p in versions if p['index']==index]
                current=item.get('currentVersions',{}).get(str(index),'original')
                selected=next((p for p in options if p['version']==current),options[-1])
                task['results'].append({**selected,'versions':options})
            if task['results']:result.append(task)
        return sorted(result,key=lambda x:x['updated'],reverse=True)

    def product(self, ident, index, version):
        self.app.task_path(ident)
        item=self.read(self.root/ident/'manifest.json',{})
        product=next((p for p in item.get('products',[]) if p['index']==int(index) and p['version']==version),None)
        if product is None:
            raise ValueError('归档成品不存在')
        return item, product

    def workspace_media(self, ident, index, version):
        item, product = self.product(ident,index,version)
        if not item.get('workspace'):
            return None
        from media_variants import find_cover_file
        from workspace import delivery_folder, owned_batch
        owned_batch(self.app, item)
        folder = delivery_folder(item,product['index'],product['version'])
        if folder.resolve() != folder.absolute() or not (folder/'final.mp4').is_file() or (folder/'final.mp4').is_symlink() or not (folder/'发布文案.txt').is_file() or (folder/'发布文案.txt').is_symlink() or find_cover_file(folder) is None:
            raise ValueError('工作区的归档成品缺失')
        return folder, product['title']

    def media(self,ident,index,version,kind):
        from media_variants import ensure_cover_thumb, find_cover_file, get_ready_video_preview, schedule_video_preview
        item, product = self.product(ident,index,version)
        workspace = self.workspace_media(ident,index,version) if item.get('workspace') else None
        if workspace:
            folder = workspace[0]
            if kind == 'video':return folder/'final.mp4'
            if kind == 'preview':
                ready = get_ready_video_preview(folder/'final.mp4')
                if ready is not None:
                    return ready
                schedule_video_preview(folder/'final.mp4')
                return folder/'final.mp4'
            if kind == 'cover':
                cover = find_cover_file(folder)
                if cover is None:raise ValueError('归档封面缺失')
                return cover
            if kind == 'cover-thumb':
                cover = find_cover_file(folder)
                if cover is None:raise ValueError('归档封面缺失')
                return ensure_cover_thumb(cover)
            raise ValueError('请通过下载入口生成发布包')
        if not product or kind not in ('video','preview','cover','cover-thumb','package'):
            raise ValueError('归档成品不存在')
        prod_dir = self.root/ident/str(product['index'])/product['version']
        if prod_dir.is_symlink() or not prod_dir.resolve().is_relative_to(self.root.resolve()):
            raise ValueError('成品路径无效')
        if kind == 'video':
            path = prod_dir/'final.mp4'
        elif kind == 'preview':
            video_path = prod_dir/'final.mp4'
            ready = get_ready_video_preview(video_path)
            if ready is not None:
                path = ready
            else:
                schedule_video_preview(video_path)
                path = video_path
        elif kind == 'cover':
            path = find_cover_file(prod_dir) or (prod_dir/'cover.png')
        elif kind == 'cover-thumb':
            cover = find_cover_file(prod_dir)
            if cover is None:
                raise ValueError('归档封面缺失')
            path = ensure_cover_thumb(cover)
        else:
            path = prod_dir/'发布包.zip'
        if path.is_symlink() or not path.resolve().is_relative_to(self.root.resolve()):raise ValueError('成品路径无效')
        return path

    def blocked(self,task,*,deleting_product=False):
        if not deleting_product and 'pending' in task.get('productDeletions', {}).values():
            return '请先在成品库完成这条视频的删除'
        for row in self.app.queue.data()['items']:
            if row['taskId']==task['id'] and (row['status'] in ('queued','assigned','running','stopping','needs_input') or not row.get('settled')):
                return '仍在排队、制作或等待结束确认，请先结束该任务'
        if task['status'] in ('queued','running','stopping','needs_input'):
            return '任务尚未结束，请先结束该任务'
        return ''

    def _dir_size_bytes(self, root: Path) -> int:
        if not root.exists():
            return 0
        if root.is_symlink() or root.is_file():
            try:
                return root.lstat().st_size
            except OSError:
                return 0
        total = 0
        for folder, _, names in os.walk(root, followlinks=False):
            for name in names:
                try:
                    total += (Path(folder) / name).lstat().st_size
                except OSError:
                    pass
        return total

    def _is_protected_path(self, path: Path) -> bool:
        baseline = self.read(self.app.project / '项目状态.json', {}) or {}
        protected = [
            Path(p).resolve()
            for p in (
                baseline.get('activeEditableProject'),
                (baseline.get('latestApprovedDelivery') or {}).get('path'),
            )
            if p
        ]
        resolved = path.resolve()
        return any(p == resolved or p in resolved.parents or resolved in p.parents for p in protected)

    def finalize_video(self, ident: str, index: int) -> dict:
        """Archive a completed video into its final product deliverable and immediately purge its intermediate job dir."""
        from workspace import delivery_folder, owned_batch, video_job
        from pipeline import review_notices

        index = int(index)
        # Phase 1: fast read under lock to validate eligibility and snapshot task metadata.
        with self.app.transaction():
            task = self.read(self.app.task_path(ident), {})
            if not task:
                return {'finalized': False, 'reason': 'task_missing'}
            if product_deletion(task, index):
                return {'finalized': False, 'reason': 'deleted'}
            job = video_job(task, index)
            manifest_path = self.root / ident / 'manifest.json'
            manifest = self.read(manifest_path, {}) or {}
            existing = next(
                (p for p in manifest.get('products', []) if p.get('index') == index and p.get('version') == 'original'),
                None,
            )
            if not job.is_dir():
                return {'finalized': bool(existing), 'alreadyCleaned': True, 'releasedBytes': 0}
            has_final = (job / 'final.mp4').is_file()
            if not has_final and not existing:
                return {'finalized': False, 'reason': 'no_final_video'}
            task_snapshot = dict(task)

        # Phase 2: perform heavy file copies, packaging, and SHA-256 hashing outside the transaction lock.
        prepared = None
        if has_final:
            self.app.verify_job(job)
            plan = self.read(job / 'plan.json', {}) or {}
            publication = plan.get('publication', {}) or {}
            verify_doc = self.read(job / 'verification.json', {}) or {}
            notices = review_notices(job, self.read)
            from media_variants import ensure_cover_thumb, find_cover_file, save_delivery_cover, schedule_video_preview
            target = delivery_folder(task_snapshot, index, 'original')
            if target is not None:
                owned_batch(self.app, task_snapshot)
                from publish_assets import workspace_product
                workspace_product(job, target, {'title': task_snapshot['title'], **publication}, verify_doc['sha256'])
                saved_cover = find_cover_file(target) or (target / 'cover.png')
                hashes = {name: sha(target / name) for name in ('final.mp4', saved_cover.name, '发布文案.txt')}
                verify_root = target
            else:
                from publish_assets import publication_text
                target = self.root / ident / str(index) / 'original'
                target.mkdir(parents=True, exist_ok=True)
                saved_cover = save_delivery_cover(find_cover_file(job) or (job / 'cover.png'), target)
                video_hash = self.copy_product(job / 'final.mp4', target / 'final.mp4')
                package = self.app.edits.package(job, target / 'final.mp4', saved_cover, plan, job / 'delivery/发布包.zip')
                hashes = {
                    'final.mp4': video_hash,
                    saved_cover.name: sha(saved_cover),
                    '发布包.zip': self.copy_product(package, target / '发布包.zip'),
                }
                copy_file = target / '发布文案.txt'
                copy_file.write_text(publication_text(publication), encoding='utf-8')
                hashes['发布文案.txt'] = sha(copy_file)
                verify_root = target

            for name, digest_val in hashes.items():
                fp = verify_root / name
                if fp.is_symlink() or not fp.is_file() or sha(fp) != digest_val:
                    raise ValueError(f'成品归档校验失败（{name}），暂保留中间工程')

            # Generate lightweight web thumbnail (~40-100 KB) now & 540p preview MP4 in background.
            try:
                ensure_cover_thumb(saved_cover)
                schedule_video_preview(verify_root / 'final.mp4')
            except Exception:
                pass

            # Preserve lightweight cover-input.json (~1-3 MB) so cover editing still works after purging 工程/
            cover_input_data = self.read(job / 'cover-input.json')
            if not cover_input_data and (job / 'cover-editor.html').is_file():
                html_text = (job / 'cover-editor.html').read_text(encoding='utf-8')
                m = re.search(r'<script\b[^>]*id=[\"\']cover-data[\"\'][^>]*>(.*?)</script>', html_text, re.S)
                if m:
                    try:
                        import json as _json
                        cover_input_data = _json.loads(m.group(1))
                    except ValueError:
                        cover_input_data = None
            # Capture lightweight planning/production metrics and minimal audit trace before purging intermediates.
            video_metrics = self._collect_video_metrics(task_snapshot, index, job, verify_doc)
            audit_trace = self._collect_audit_trace(task_snapshot, index, job, verify_doc, notices)
            prepared = {
                'publication': publication,
                'verify_doc': verify_doc,
                'notices': notices,
                'hashes': hashes,
                'video_size_bytes': safe_file_size(verify_root / 'final.mp4'),
                'fallback_duration': mp4_duration_seconds(verify_root / 'final.mp4') if verify_doc.get('duration') is None else None,
                'cover_input_data': cover_input_data if isinstance(cover_input_data, dict) else None,
                'video_metrics': video_metrics,
                'audit_trace': audit_trace,
            }

        # Phase 3: commit manifest/task metadata and purge intermediate job directory under lock.
        with self.app.transaction():
            task = self.read(self.app.task_path(ident), {})
            if not task:
                return {'finalized': False, 'reason': 'task_missing'}
            if product_deletion(task, index):
                return {'finalized': False, 'reason': 'deleted'}
            manifest = self.read(manifest_path, {}) or {}
            if prepared is not None:
                cover_input_dst = self.root / ident / str(index) / 'cover-input.json'
                if prepared['cover_input_data'] is not None:
                    self.write(cover_input_dst, prepared['cover_input_data'])
                audit_trace_dst = self.root / ident / str(index) / 'audit-trace.json'
                if prepared.get('audit_trace'):
                    self.write(audit_trace_dst, prepared['audit_trace'])
                publication = prepared['publication']
                if publication:
                    self.write(self.root / ident / str(index) / 'publication.json', publication)

                vp = task.get('videoSpecs') or task.get('videoPeople') or []
                p_info = vp[index] if 0 <= index < len(vp) and isinstance(vp[index], dict) else {}
                p_id = p_info.get('person') or task.get('person') or ''
                p_name = p_info.get('personName') or task.get('personName') or ''
                vr = (prepared['verify_doc'].get('visualReview') or {}) if isinstance(prepared['verify_doc'], dict) else {}
                entry = {
                    'index': index,
                    'version': 'original',
                    'revision': 1,
                    'label': '成品',
                    'title': publication.get('title') or task['title'],
                    'personId': p_id,
                    'personName': p_name,
                    'duration': prepared['verify_doc'].get('duration') if prepared['verify_doc'].get('duration') is not None else prepared.get('fallback_duration'),
                    'videoSizeBytes': prepared.get('video_size_bytes'),
                    'reviewNotices': prepared['notices'],
                    'visualReviewStatus': vr.get('status') or 'passed',
                    'needsManualCheck': bool(vr.get('needsManualCheck')),
                    'hasCoverInput': cover_input_dst.is_file(),
                    'hasAuditTrace': audit_trace_dst.is_file(),
                    'sha256': prepared['hashes'],
                    'finalizedAt': time.time(),
                }
                products_map = {(p['index'], p['version']): p for p in manifest.get('products', [])}
                products_map[(index, 'original')] = entry
                current_versions = dict(manifest.get('currentVersions') or {})
                current_versions[str(index)] = 'original'
                new_manifest = {k: task.get(k) for k in ('id', 'title', 'institutionId', 'institutionName', 'personName', 'created')}
                new_manifest.update(
                    updated=time.time(),
                    products=sorted(products_map.values(), key=lambda x: (x['index'], x['version'])),
                    currentVersions=current_versions,
                )
                if task.get('workspace'):
                    new_manifest.update(workspace=task['workspace'], job=task['job'])
                self.write(manifest_path, new_manifest)

            # Safely delete this video's intermediate job dir & per-item worker artifacts
            released = 0
            if job.is_dir() and not self._is_protected_path(job):
                # Only remove if no other active task references this job path
                try:
                    self.check_references(task, [job])
                except ValueError:
                    pass
                else:
                    released += self._dir_size_bytes(job)
                    self.remove_tree(job)
                    from shared_cache import SharedCache
                    released += SharedCache(self.app.project).release_owners([job])

            for row in self.app.queue.data()['items']:
                if row['taskId'] == ident and row.get('kind') == 'video' and row.get('index') == index and row.get('settled'):
                    for bucket in ('queue-workers', 'pipeline-runs'):
                        d = self.app.data / bucket / row['id']
                        if d.is_dir() and not d.is_symlink():
                            released += self._dir_size_bytes(d)
                            self.remove_tree(d)

            # Re-verify archived final.mp4 still exists after deleting job dir (guard hardlink integrity)
            manifest_now = self.read(manifest_path, {}) or {}
            if manifest_now.get('workspace'):
                df = delivery_folder(task, index, 'original')
                if df is not None and not (df / 'final.mp4').is_file():
                    raise ValueError('清理中间文件后检测到成品缺失')

            cleaned = sorted({*task.get('cleanedIndices', []), index})
            total_released = int(task.get('releasedBytes') or 0) + released
            self.app.update(ident, cleanedIndices=cleaned, releasedBytes=total_released)
            if hasattr(self.app, 'store'):
                self.app.store.sync_archive(ident)
                self.app.store.sync_task(ident)
            if prepared is not None and prepared.get('video_metrics'):
                from metrics_store import append_metric
                append_metric(self.app.data, {**prepared['video_metrics'], 'releasedBytes': released})
            return {'finalized': True, 'releasedBytes': released}

    def _collect_video_metrics(self, task: dict, index: int, job: Path, verify_doc: dict) -> dict:
        try:
            from metrics_store import summarize_draft_log
            ident = task.get('id', '')
            plan_dir = Path(task['job']) / 'batch-planning' if task.get('job') else None
            draft_name = f'narration-draft-{index + 1:04d}.json'
            draft_log = None
            for cand in ([plan_dir / draft_name] if plan_dir else []) + [job / draft_name]:
                if cand.is_file():
                    draft_log = self.read(cand, None)
                    if isinstance(draft_log, dict):
                        break
            draft_summary = (
                draft_log.get('metrics')
                if isinstance(draft_log, dict) and isinstance(draft_log.get('metrics'), dict)
                else summarize_draft_log(draft_log)
            )
            plan_metrics = (
                self.read(plan_dir / 'planning-metrics.json', {})
                if plan_dir and (plan_dir / 'planning-metrics.json').is_file()
                else {}
            )
            dur_rev = self.read(job / 'duration-revision.json', {}) if (job / 'duration-revision.json').is_file() else {}
            vp = task.get('videoSpecs') or task.get('videoPeople') or []
            p_info = vp[index] if 0 <= index < len(vp) and isinstance(vp[index], dict) else {}
            p_id = p_info.get('person') or task.get('person') or ''
            p_name = p_info.get('personName') or task.get('personName') or ''
            dialect = (task.get('personVoiceDialects') or {}).get(p_id) or 'mandarin'
            style_id = ((task.get('narrationRules') or {}).get('styleId')
                        if isinstance(task.get('narrationRules'), dict) else '') or ''
            queue_elapsed = None
            planning_elapsed = plan_metrics.get('planningSeconds')
            for row in self.app.queue.data().get('items', []):
                if row.get('taskId') != ident:
                    continue
                st = row.get('started')
                ed = (row.get('attempts') or [{}])[-1].get('ended') or row.get('updated')
                if row.get('kind') == 'video' and row.get('index') == index and st and ed:
                    queue_elapsed = round(max(0.0, float(ed) - float(st)), 2)
                elif row.get('kind') == 'planning' and planning_elapsed is None and st and ed:
                    planning_elapsed = round(max(0.0, float(ed) - float(st)), 2)
            record = {
                'event': 'video_finalized',
                'taskId': ident,
                'videoIndex': index,
                'personId': p_id,
                'personName': p_name,
                'dialect': dialect,
                'styleId': style_id,
                'videoDurationSeconds': verify_doc.get('duration'),
                'videoBuildSeconds': queue_elapsed,
                'planningSeconds': planning_elapsed,
                'durationRevisionAttempts': int(dur_rev.get('attempt') or 0) if isinstance(dur_rev, dict) else 0,
                **draft_summary,
            }
            if isinstance(dur_rev, dict) and dur_rev.get('secondsBefore') is not None:
                record['durationRevisionSecondsBefore'] = dur_rev.get('secondsBefore')
            return record
        except Exception:
            return {}

    def _collect_audit_trace(self, task: dict, index: int, job: Path, verify_doc: dict, notices: list) -> dict:
        """Build a compact provenance & audit manifest persisted alongside the archived product before purging 工程/."""
        try:
            build_inputs = self.read(job / 'build-inputs.json', {}) if (job / 'build-inputs.json').is_file() else {}
            runtime = self.read(job / 'runtime.json', {}) if (job / 'runtime.json').is_file() else {}
            voice = self.read(job / 'voice.json', {}) if (job / 'voice.json').is_file() else {}
            shots_raw = self.read(job / 'shot-list.json', []) if (job / 'shot-list.json').is_file() else []
            tempo_info = voice.get('tempoAdjustment') if isinstance(voice.get('tempoAdjustment'), dict) else {}
            tempo_rate = tempo_info.get('rate')
            if tempo_rate is None and isinstance(voice.get('tempoRate'), (int, float)):
                tempo_rate = voice['tempoRate']
            shots_compact = [
                {
                    'id': sh.get('id'),
                    'start': round(float(sh.get('start', 0)), 3),
                    'end': round(float(sh.get('end', 0)), 3),
                    'asset': sh.get('asset'),
                    'match': sh.get('match'),
                    'isFallback': bool(sh.get('isFallback')),
                    'sentenceIndex': sh.get('sentenceIndex'),
                }
                for sh in (shots_raw if isinstance(shots_raw, list) else [])[:120]
                if isinstance(sh, dict)
            ]
            rt_settings = runtime.get('settings') or {}
            return {
                'schemaVersion': 1,
                'taskId': task.get('id'),
                'index': int(index),
                'revision': 1,
                'recordedAt': time.time(),
                'institutionId': task.get('institutionId') or '',
                'institutionRevision': task.get('institutionRevision'),
                'engineVersion': runtime.get('engineVersion') or runtime.get('version') or '',
                'templateId': (rt_settings.get('template') or {}).get('id') or verify_doc.get('template') or '',
                'coverTemplateId': (rt_settings.get('cover') or {}).get('template') or '',
                'fingerprints': {
                    'planSha256': build_inputs.get('planSha256') or '',
                    'voiceSha256': build_inputs.get('voiceSha256') or '',
                    'sourceCount': len(build_inputs.get('sourceHashes') or {}),
                    'videoSha256': verify_doc.get('sha256') or '',
                    'coverSha256': (verify_doc.get('cover') or {}).get('pngSha256') or '',
                },
                'tempoRate': float(tempo_rate) if isinstance(tempo_rate, (int, float)) else 1.0,
                'verification': {
                    'duration': verify_doc.get('duration'),
                    'width': verify_doc.get('width'),
                    'height': verify_doc.get('height'),
                    'fps': verify_doc.get('fps'),
                    'audio': verify_doc.get('audio'),
                    'centralFootageBlackEvents': verify_doc.get('centralFootageBlackEvents') or [],
                    'backgroundFootageBlackEvents': verify_doc.get('backgroundFootageBlackEvents') or [],
                    'visualReview': verify_doc.get('visualReview') or {},
                },
                'reviewNotices': list(notices or []),
                'shots': shots_compact,
            }
        except Exception:
            return {}

    def reconcile_pending_archives(self) -> dict:
        """Retry any completed video rows whose archival previously failed or was interrupted."""
        reconciled = 0
        failed = 0
        try:
            items = list(self.app.queue.data().get('items', []))
        except Exception:
            return {'reconciled': 0, 'failed': 0}
        candidates = []
        for row in items:
            if row.get('kind') != 'video' or row.get('status') != 'completed' or not row.get('settled'):
                continue
            astate = row.get('archiveState')
            if astate == 'archived':
                continue
            tid, idx = row.get('taskId'), row.get('index')
            if not tid or idx is None:
                continue
            # Also skip if manifest already records this product and job dir is already cleaned
            manifest = self.read(self.root / tid / 'manifest.json', {}) or {}
            has_prod = any(p.get('index') == idx for p in manifest.get('products', []))
            if has_prod and astate is None:
                continue
            candidates.append((tid, idx, row.get('id')))
        for tid, idx, rid in candidates:
            try:
                self.app.queue._finalize_after_tx(tid, idx, row_id=rid)
                reconciled += 1
            except Exception:
                failed += 1
        return {'reconciled': reconciled, 'failed': failed}

    def cleanup_batch_intermediates(self, ident: str, *, force: bool = False) -> dict:
        """Remove batch-level temporary directories (batch-planning, task source snapshot) once all rows reach non-retryable terminal states."""
        from workspace import owned_batch, video_job

        NON_RETRYABLE_TERMINAL = ('completed', 'cancelled')
        pending_finalize = []
        with self.app.transaction():
            task = self.read(self.app.task_path(ident), {})
            if not task or task.get('intermediatesCleaned'):
                return {'cleaned': False, 'alreadyCleaned': True}
            rows = [r for r in self.app.queue.data()['items'] if r['taskId'] == ident]
            if not force:
                if rows:
                    if any((not r.get('settled')) or r.get('status') not in NON_RETRYABLE_TERMINAL for r in rows):
                        return {'cleaned': False, 'reason': 'retryable_or_active_rows'}
                elif task.get('status') not in NON_RETRYABLE_TERMINAL:
                    return {'cleaned': False, 'reason': 'retryable_or_active_rows'}
            for r in rows:
                if r.get('kind') == 'video' and r.get('status') == 'completed':
                    if video_job(task, r['index']).is_dir():
                        pending_finalize.append(r['index'])

        # Ensure every completed video row has been finalized outside the cleanup lock first
        for idx in pending_finalize:
            self.finalize_video(ident, idx)

        with self.app.transaction():
            task = self.read(self.app.task_path(ident), {})
            if not task or task.get('intermediatesCleaned'):
                return {'cleaned': False, 'alreadyCleaned': True}
            rows = [r for r in self.app.queue.data()['items'] if r['taskId'] == ident]
            if not force:
                if rows:
                    if any((not r.get('settled')) or r.get('status') not in NON_RETRYABLE_TERMINAL for r in rows):
                        return {'cleaned': False, 'reason': 'retryable_or_active_rows'}
                elif task.get('status') not in NON_RETRYABLE_TERMINAL:
                    return {'cleaned': False, 'reason': 'retryable_or_active_rows'}

            released = 0
            candidates = []
            if task.get('workspace'):
                try:
                    batch_root = owned_batch(self.app, task, allow_missing=True)
                    candidates.append(batch_root / 'batch-planning')
                except ValueError:
                    pass
            source_dir = self.app.task_path(ident).parent / 'source'
            if source_dir.is_dir():
                candidates.append(source_dir)
            for r in rows:
                if r.get('kind') == 'planning':
                    for bucket in ('queue-workers', 'pipeline-runs'):
                        candidates.append(self.app.data / bucket / r['id'])

            for folder in candidates:
                if not folder.is_dir() or folder.is_symlink() or self._is_protected_path(folder):
                    continue
                try:
                    self.check_references(task, [folder])
                except ValueError:
                    continue
                released += self._dir_size_bytes(folder)
                self.remove_tree(folder)

            # Release batch-root SharedCache ownership once batch is non-retryable terminal (or forced)
            if force or task.get('status') in ('completed', 'partial', 'cancelled'):
                from shared_cache import SharedCache
                released += SharedCache(self.app.project).release_owners([Path(task['job'])])
                total_released = int(task.get('releasedBytes') or 0) + released
                self.app.update(ident, intermediatesCleaned=True, releasedBytes=total_released)
                if hasattr(self.app, 'store'):
                    self.app.store.sync_task(ident)
            return {'cleaned': True, 'releasedBytes': released}

    def _has_active_publish_for_version(self, ident: str, index: int, version: str) -> bool:
        pub = getattr(self.app, 'publish', None)
        if not pub:
            return False
        try:
            from publish_service import ACTIVE_ITEM_STATUSES
            for batch in pub.batches():
                for item in batch.get('items') or []:
                    if (item.get('taskId') == ident and int(item.get('index', -1)) == int(index)
                            and (item.get('version') or 'original') == version
                            and item.get('status') in ACTIVE_ITEM_STATUSES):
                        return True
        except Exception:
            return False
        return False

    def update_cover_in_place(self, ident: str, index: int, new_video: Path, new_cover: Path, new_cover_input: dict | None = None, new_plan: dict | None = None) -> dict:
        """Atomically stage new cover deliverables into a fresh revision directory, switch manifest.currentVersions,
        and remove the superseded directory once no active publish job references it."""
        from workspace import delivery_folder, owned_batch, video_job
        index = int(index)
        now_ts = time.time()

        def _replace_file(src: Path, dst: Path):
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(f'.{dst.name}.{uuid.uuid4().hex[:8]}.tmp')
            try:
                shutil.copy2(src, tmp)
                os.replace(tmp, dst)
            finally:
                tmp.unlink(missing_ok=True)

        # Phase 1: snapshot metadata under lock and pick a new version directory name.
        with self.app.transaction():
            manifest_path = self.root / ident / 'manifest.json'
            manifest = self.read(manifest_path, {}) or {}
            task = self.read(self.app.task_path(ident), {}) or {}
            products = manifest.get('products') or []
            cur_ver = (manifest.get('currentVersions') or {}).get(str(index))
            prod = (
                next((p for p in products if int(p.get('index', -1)) == index and p.get('version') == cur_ver), None)
                if cur_ver else None
            ) or next((p for p in products if int(p.get('index', -1)) == index), None)
            use_manifest = prod is not None
            if use_manifest:
                old_ver = prod.get('version') or 'original'
                new_ver = uuid.uuid4().hex[:12]
                ws_mode = bool(manifest.get('workspace'))
                if ws_mode:
                    owned_batch(self.app, manifest)
                    old_dir = delivery_folder(manifest, index, old_ver)
                    new_dir = delivery_folder(manifest, index, new_ver)
                else:
                    old_dir = self.root / ident / str(index) / old_ver
                    new_dir = self.root / ident / str(index) / new_ver
                if old_dir is None or not old_dir.is_dir():
                    old_dir = self.root / ident / str(index) / old_ver
                if new_dir is None:
                    new_dir = self.root / ident / str(index) / new_ver
            elif not task:
                raise ValueError('成品不存在，无法更新封面')

        # Phase 2: stage full new revision directory & verify hashes BEFORE flipping pointer.
        from media_variants import clear_video_preview_skip_marker, ensure_cover_thumb, save_delivery_cover, schedule_video_preview
        staged_hashes = None
        staged_cover_name = 'cover.png'
        staged_video_size = None
        if use_manifest:
            new_dir.mkdir(parents=True, exist_ok=True)
            try:
                _replace_file(new_video, new_dir / 'final.mp4')
                staged_video_size = safe_file_size(new_dir / 'final.mp4')
                saved_cover = save_delivery_cover(new_cover, new_dir)
                staged_cover_name = saved_cover.name
                old_copy = old_dir / '发布文案.txt'
                if old_copy.is_file():
                    _replace_file(old_copy, new_dir / '发布文案.txt')
                else:
                    from publish_assets import publication_text
                    pub_doc = self.read(self.root / ident / str(index) / 'publication.json', {}) or {}
                    (new_dir / '发布文案.txt').write_text(publication_text(pub_doc), encoding='utf-8')
                if not ws_mode:
                    plan_for_pkg = new_plan or {'publication': self.read(self.root / ident / str(index) / 'publication.json', {})}
                    self.app.edits.package(new_dir, new_dir / 'final.mp4', saved_cover, plan_for_pkg, new_dir / '发布包.zip')
                staged_hashes = {
                    'final.mp4': sha(new_dir / 'final.mp4'),
                    saved_cover.name: sha(saved_cover),
                    '发布文案.txt': sha(new_dir / '发布文案.txt'),
                }
                if (new_dir / '发布包.zip').is_file():
                    staged_hashes['发布包.zip'] = sha(new_dir / '发布包.zip')
                if staged_hashes['final.mp4'] != sha(new_video) or not saved_cover.is_file() or saved_cover.stat().st_size == 0:
                    raise ValueError('新封面成品哈希校验不一致，已保留旧版本')
                try:
                    ensure_cover_thumb(saved_cover)
                    schedule_video_preview(new_dir / 'final.mp4')
                except Exception:
                    pass
            except Exception:
                self.remove_tree(new_dir)
                raise

        # Phase 3: atomically commit version pointer & clean superseded directory if safe.
        cleanup_old_dir = None
        with self.app.transaction():
            manifest = self.read(manifest_path, {}) or {}
            task = self.read(self.app.task_path(ident), {}) or {}
            if use_manifest:
                products = manifest.get('products') or []
                old_prod = next((p for p in products if int(p.get('index', -1)) == index and p.get('version') == old_ver), None)
                if old_prod is None:
                    old_prod = next((p for p in products if int(p.get('index', -1)) == index), None)
                if old_prod is None:
                    self.remove_tree(new_dir)
                    raise ValueError('成品已被删除，无法完成封面切换')
                if isinstance(new_cover_input, dict):
                    self.write(self.root / ident / str(index) / 'cover-input.json', new_cover_input)
                new_rev = int(old_prod.get('revision') or 1) + 1
                new_entry = {
                    **old_prod,
                    'version': new_ver,
                    'revision': new_rev,
                    'sha256': staged_hashes,
                    **({'videoSizeBytes': staged_video_size} if staged_video_size is not None else {}),
                    'coverUpdatedAt': now_ts,
                    'hasCoverInput': (self.root / ident / str(index) / 'cover-input.json').is_file(),
                }
                keep_old = self._has_active_publish_for_version(ident, index, old_ver)
                updated_products = [
                    p for p in products
                    if not (int(p.get('index', -1)) == index and (p.get('version') == new_ver or (not keep_old and p.get('version') == old_ver)))
                ]
                updated_products.append(new_entry)
                manifest['products'] = sorted(updated_products, key=lambda x: (x['index'], x['version']))
                manifest.setdefault('currentVersions', {})[str(index)] = new_ver
                manifest['updated'] = now_ts
                self.write(manifest_path, manifest)

                trace_path = self.root / ident / str(index) / 'audit-trace.json'
                if trace_path.is_file():
                    trace = self.read(trace_path, {}) or {}
                    trace['revision'] = new_rev
                    trace['coverUpdatedAt'] = now_ts
                    trace.setdefault('fingerprints', {}).update({
                        'videoSha256': staged_hashes['final.mp4'],
                        'coverSha256': staged_hashes[staged_cover_name],
                    })
                    self.write(trace_path, trace)

                if not keep_old and old_dir != new_dir and old_dir.is_dir() and not self._is_protected_path(old_dir):
                    # In workspace mode, old_ver == 'original' is the parent '交付产物' folder that holds '封面版本_<new_ver>';
                    # only unlink its root files rather than rmtree-ing the parent directory!
                    cleanup_old_dir = (old_dir, old_ver == 'original' and bool(manifest.get('workspace')))
            else:
                job = video_job(task, index)
                df = delivery_folder(task, index, 'original')
                if df is not None and df.is_dir():
                    _replace_file(new_video, df / 'final.mp4')
                    saved_df_cover = save_delivery_cover(new_cover, df)
                    (df / 'preview.mp4').unlink(missing_ok=True)
                    clear_video_preview_skip_marker(df / 'preview.mp4')
                    (df / 'cover-thumb.jpg').unlink(missing_ok=True)
                    try:
                        ensure_cover_thumb(saved_df_cover)
                        schedule_video_preview(df / 'final.mp4')
                    except Exception:
                        pass
                if job.is_dir():
                    _replace_file(new_video, job / 'final.mp4')
                    _replace_file(new_cover, job / 'cover.png')
                    if isinstance(new_cover_input, dict):
                        self.write(job / 'cover-input.json', new_cover_input)
                    vpath = job / 'verification.json'
                    if vpath.is_file():
                        vdoc = self.read(vpath, {}) or {}
                        vdoc['sha256'] = sha(job / 'final.mp4')
                        self.write(vpath, vdoc)
                    spath = job / 'state.json'
                    if spath.is_file():
                        sdoc = self.read(spath, {}) or {}
                        sdoc['sha256'] = sha(job / 'final.mp4')
                        self.write(spath, sdoc)
                    dpath = job / 'delivery.json'
                    if dpath.is_file():
                        ddoc = self.read(dpath, {}) or {}
                        ddoc['videoSha256'] = sha(job / 'final.mp4')
                        self.write(dpath, ddoc)
                if isinstance(new_cover_input, dict):
                    self.write(self.root / ident / str(index) / 'cover-input.json', new_cover_input)
                self.app.update(ident, updated=now_ts)

            if hasattr(self.app, 'store'):
                self.app.store.sync_archive(ident)
                if task:
                    self.app.store.sync_task(ident)

        if cleanup_old_dir is not None:
            old_path, files_only = cleanup_old_dir
            try:
                if files_only:
                    for fname in ('final.mp4', 'preview.mp4', 'cover.png', 'cover.jpg', 'cover-thumb.jpg', '发布文案.txt', '发布包.zip', '发布包.json'):
                        (old_path / fname).unlink(missing_ok=True)
                else:
                    self.remove_tree(old_path)
            except Exception:
                pass
        return {'updatedAt': now_ts, **({'version': new_ver} if use_manifest else {})}

    def product_detail(self, ident: str, index: int, version: str | None = None) -> dict:
        """Read-only metadata + copy text for modal video playback (supports archive, legacy task, and reference)."""
        index = int(index)
        if ident == 'reference':
            ref = self.app.reference()
            if not ref.get('available'):
                raise ValueError('已认可样片不可用')
            inst = next((x for x in self.app.library.records() if x.get('reference')), {})
            return {
                'taskId': 'reference',
                'index': 0,
                'version': 'original',
                'source': 'reference',
                'title': ref.get('title') or '已认可的项目样片',
                'institutionId': inst.get('id') or '',
                'institutionName': inst.get('name') or '项目样片',
                'personName': '税嘉',
                'duration': ref.get('duration'),
                'videoSizeBytes': ref.get('videoSizeBytes'),
                'video': '/media/reference/video',
                'videoPreview': '/media/reference/preview',
                'cover': '/media/reference/cover',
                'coverThumb': '/media/reference/cover',
                'package': '',
                'copyText': '真实已认可的历史交付样片（受保护，仅作参考）。',
                'reviewNotices': [],
                'canPublish': False,
                'canDelete': False,
            }

        self.app.task_path(ident)
        manifest = self.read(self.root / ident / 'manifest.json', {}) or {}
        task = self.read(self.app.task_path(ident), {}) or {}
        products = manifest.get('products') or []
        prod = None
        if products:
            ver = version or (manifest.get('currentVersions') or {}).get(str(index), 'original')
            prod = next((p for p in products if p.get('index') == index and p.get('version') == ver), None)
            if prod is None:
                prod = next((p for p in products if p.get('index') == index), None)
        if prod is not None:
            ver = prod['version']
            from workspace import delivery_folder
            folder = delivery_folder(manifest, index, ver) if manifest.get('workspace') else None
            if folder is None or not folder.is_dir():
                folder = self.root / ident / str(index) / ver
            copy_path = folder / '发布文案.txt'
            copy_text = copy_path.read_text(encoding='utf-8') if copy_path.is_file() else ''
            pub_info = None
            if hasattr(self.app, 'store'):
                pub_map = self.app.store.publish_overview_for_state(1).get('productStatuses') or {}
                pub_info = pub_map.get(f'{ident}:{index}:{ver}') or next(
                    (v for k, v in pub_map.items() if k.startswith(f'{ident}:{index}:')), None
                )
            hashes = prod.get('sha256') or {}
            bust = int(prod.get('coverUpdatedAt') or manifest.get('updated') or 0)
            v_tag = (hashes.get('final.mp4') or '')[:12] or (str(bust) if bust else '')
            c_tag = (hashes.get('cover.jpg') or hashes.get('cover.png') or '')[:12] or (str(bust) if bust else '')
            vq = f'?v={v_tag}' if v_tag else ''
            cq = f'?v={c_tag}' if c_tag else ''
            v_size = prod.get('videoSizeBytes')
            if v_size is None:
                v_size = safe_file_size(folder / 'final.mp4')
            v_dur = prod.get('duration')
            if v_dur is None:
                v_dur = mp4_duration_seconds(folder / 'final.mp4')
            return {
                'key': f'{ident}:{index}:{ver}',
                'taskId': ident,
                'index': index,
                'version': ver,
                'revision': prod.get('revision') or 1,
                'source': 'archive',
                'title': prod.get('title') or manifest.get('title') or task.get('title') or '成品视频',
                'institutionId': manifest.get('institutionId') or task.get('institutionId') or '',
                'institutionName': manifest.get('institutionName') or task.get('institutionName') or '未关联机构',
                'personId': prod.get('personId') or '',
                'personName': prod.get('personName') or manifest.get('personName') or task.get('personName') or '',
                'duration': v_dur,
                'videoSizeBytes': v_size,
                'video': f'/media/archive/{ident}/{index}/{ver}/video{vq}',
                'videoPreview': f'/media/archive/{ident}/{index}/{ver}/preview{vq}',
                'cover': f'/media/archive/{ident}/{index}/{ver}/cover{cq}',
                'coverThumb': f'/media/archive/{ident}/{index}/{ver}/cover-thumb{cq}',
                'package': f'/media/archive/{ident}/{index}/{ver}/package',
                'copyText': copy_text,
                'reviewNotices': prod.get('reviewNotices') or [],
                'visualReviewStatus': prod.get('visualReviewStatus') or 'passed',
                'needsManualCheck': bool(prod.get('needsManualCheck')),
                'pubInfo': pub_info,
                'updated': manifest.get('updated') or task.get('updated') or 0,
                'canPublish': True,
                'canDelete': True,
            }

        if not task:
            raise ValueError('成品不存在')
        from workspace import delivery_folder, video_job
        job = video_job(task, index)
        ver = version or self.read(self.app.edits.root / ident / str(index) / 'current.json', {}).get('version', 'original')
        df = delivery_folder(task, index, ver)
        copy_text = ''
        for candidate in (df / '发布文案.txt' if df else None, job / '发布文案.txt'):
            if candidate and candidate.is_file():
                copy_text = candidate.read_text(encoding='utf-8')
                break
        if not copy_text:
            pub = (self.read(job / 'plan.json', {}) or {}).get('publication') or {}
            if pub:
                from publish_assets import publication_text
                copy_text = publication_text(pub)
        from pipeline import review_notices
        verify_doc = self.read(job / 'verification.json', {}) or {}
        spec = (task.get('videoSpecs') or [{} for _ in range(task.get('count', 1))])[index] if index < task.get('count', 1) else {}
        title = (self.read(job / 'plan.json', {}) or {}).get('publication', {}).get('title') or task.get('title') or '成品视频'
        pub_info = None
        if hasattr(self.app, 'store'):
            pub_map = self.app.store.publish_overview_for_state(1).get('productStatuses') or {}
            pub_info = pub_map.get(f'{ident}:{index}:{ver}') or next(
                (v for k, v in pub_map.items() if k.startswith(f'{ident}:{index}:')), None
            )
        task_video_path = None
        for cand in (
            df / 'final.mp4' if df else None,
            (self.app.edits.root / ident / str(index) / 'versions' / ver / 'final.mp4') if ver != 'original' else None,
            job / 'final.mp4',
        ):
            if cand and cand.is_file() and not cand.is_symlink():
                task_video_path = cand
                break
        task_v_dur = verify_doc.get('duration')
        if task_v_dur is None and task_video_path is not None:
            task_v_dur = mp4_duration_seconds(task_video_path)
        task_v_size = safe_file_size(task_video_path)
        return {
            'key': f'{ident}:{index}:{ver}',
            'taskId': ident,
            'index': index,
            'version': ver,
            'source': 'task',
            'title': title,
            'institutionId': task.get('institutionId') or '',
            'institutionName': task.get('institutionName') or '未关联机构',
            'personId': spec.get('person') or task.get('person') or '',
            'personName': spec.get('personName') or task.get('personName') or '',
            'duration': task_v_dur,
            'videoSizeBytes': task_v_size,
            'video': f'/media/video/{ident}/{index}/video?version={ver}',
            'videoPreview': f'/media/video/{ident}/{index}/preview?version={ver}',
            'cover': f'/media/video/{ident}/{index}/cover?version={ver}',
            'coverThumb': f'/media/video/{ident}/{index}/cover-thumb?version={ver}',
            'package': f'/media/video/{ident}/{index}/package?version={ver}',
            'copyText': copy_text,
            'reviewNotices': review_notices(job, self.read) if job.is_dir() else [],
            'pubInfo': pub_info,
            'updated': task.get('updated') or 0,
            'canPublish': True,
            'canDelete': True,
        }

    def delete_product(self, ident, index):
        from workspace import delivery_folder, owned_batch, video_job

        with self.app.transaction():
            self.ensure_available(ident)
            task = self.read(self.app.task_path(ident), {})
            manifest_path = self.root / ident / 'manifest.json'
            archive_folder = manifest_path.parent / str(index)
            if any(p.resolve() != p.absolute() for p in (manifest_path, archive_folder)):
                raise ValueError('归档成品路径无效')
            manifest = self.read(manifest_path, {})
            versions = [p for p in manifest.get('products', []) if p['index'] == index]
            if task:
                if not 0 <= index < task['count']:
                    raise ValueError('成品不存在')
                status = product_deletion(task, index)
                if status == 'deleted' and not versions:
                    return
                reason = self.blocked(task, deleting_product=True)
                if reason:
                    raise ValueError(reason)
                rows = self.app.queue.for_task(ident)
                ready = task['status'] == 'completed' or any(
                    row['index'] == index and row['status'] == 'completed' for row in rows)
                job = video_job(task, index)
                if not versions and not status and not (ready and (job / 'final.mp4').is_file()):
                    raise ValueError('成品不存在')
                owned_batch(self.app, task)
                from job_queue import TERMINAL
                if any(other.get('revisionOf') == {'taskId': ident, 'index': index}
                       and other['status'] not in TERMINAL | {'partial'} for other in self.app.tasks()):
                    raise ValueError('这条视频还有关联的单条重做，请先结束重做任务')
            elif not versions:
                return

            files = []
            trees = [archive_folder]
            if task:
                trees.extend((self.app.edits.root / ident / str(index), job / 'delivery'))
                files.extend(job / name for name in ('final.mp4', 'preview.mp4', 'renders/final.mp4', 'cover.png', 'cover.jpg', 'cover-thumb.jpg',
                                                     '发布文案.txt', 'delivery.json'))
            for record in (task, manifest):
                if not record.get('workspace'):
                    continue
                owned_batch(self.app, record)
                folder = delivery_folder(record, index)
                # A workbench output folder may also contain files added by the user.
                editions = [p for p in folder.glob('封面版本_*')
                            if re.fullmatch(r'封面版本_[a-f0-9]{12}', p.name)]
                for output in (folder, *editions):
                    if output.resolve() != output.absolute() or (output.exists() and not output.is_dir()):
                        raise ValueError('工作区的交付目录无效')
                    files.extend(output / name for name in ('final.mp4', 'preview.mp4', 'cover.png', 'cover.jpg', 'cover-thumb.jpg', '发布文案.txt', '发布包.zip', '发布包.json'))

            baseline = self.read(self.app.project / '项目状态.json', {})
            protected = [Path(p).resolve() for p in (
                baseline.get('activeEditableProject'), (baseline.get('latestApprovedDelivery') or {}).get('path')) if p]
            for path in (*trees, *files):
                if path.resolve() != path.absolute():
                    raise ValueError('成品路径不能经过链接')
                if any(p == path or p in path.parents or path in p.parents for p in protected):
                    raise ValueError('已认可的样片或活动工程受保护')
            if any(path.exists() and not path.is_file() for path in files):
                raise ValueError('成品文件路径无效')
            if any(path.exists() and not path.is_dir() for path in trees):
                raise ValueError('成品目录路径无效')

            if task:
                deletions = {**task.get('productDeletions', {}), str(index): 'pending'}
                self.app.update(ident, productDeletions=deletions)
            for path in dict.fromkeys(files):
                path.unlink(missing_ok=True)
            for path in trees:
                self.remove_tree(path)
            if versions:
                manifest['products'] = [p for p in manifest['products'] if p['index'] != index]
                manifest.get('currentVersions', {}).pop(str(index), None)
                if manifest['products']:
                    self.write(manifest_path, manifest)
                else:
                    manifest_path.unlink()
            if task:
                self.app.update(ident, productDeletions={**deletions, str(index): 'deleted'})
            if hasattr(self.app, 'store'):
                self.app.store.sync_archive(ident)

    def resolve_package_entry(self, ident: str, index: int, version: str | None = None) -> dict:
        """Resolve a single product's deliverable files for single or batch ZIP download."""
        if not re.fullmatch(r'[a-f0-9]{12}', str(ident or '')) or isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError('所选成品参数无效')
        ver = str(version or '').strip()
        if ver and ver != 'original' and not re.fullmatch(r'[a-f0-9]{12}', ver):
            raise ValueError('所选成品版本无效')

        from publish_assets import publication_text

        manifest_path = self.root / ident / 'manifest.json'
        if manifest_path.is_file():
            manifest = self.read(manifest_path, {}) or {}
            ver_key = ver or (manifest.get('currentVersions') or {}).get(str(index), 'original')
            product = next(
                (p for p in manifest.get('products', []) if p.get('index') == index and p.get('version') == ver_key),
                None,
            )
            if product is None and not ver:
                candidates = [p for p in manifest.get('products', []) if p.get('index') == index]
                product = candidates[-1] if candidates else None
            if product is not None:
                title = str(product.get('title') or manifest.get('title') or '养老院探访')
                if manifest.get('workspace'):
                    from media_variants import find_cover_file
                    folder, ws_title = self.workspace_media(ident, index, product['version'])
                    return {
                        'taskId': ident,
                        'index': index,
                        'version': product['version'],
                        'title': str(ws_title or title),
                        'video': folder / 'final.mp4',
                        'cover': find_cover_file(folder),
                        'copy_path': folder / '发布文案.txt',
                        'copy_text': None,
                        'package_zip': None,
                    }
                prod_dir = self.root / ident / str(product['index']) / product['version']
                if prod_dir.is_symlink() or not prod_dir.resolve().is_relative_to(self.root.resolve()):
                    raise ValueError('成品路径无效')
                from media_variants import find_cover_file
                video = prod_dir / 'final.mp4'
                cover = find_cover_file(prod_dir) or (prod_dir / 'cover.png')
                copy_path = prod_dir / '发布文案.txt'
                pkg = prod_dir / '发布包.zip'
                for p in (video, cover, copy_path, pkg):
                    if p.is_symlink():
                        raise ValueError('成品路径无效')
                if video.is_file():
                    copy_text = None
                    if not copy_path.is_file():
                        copy_path = None
                        pub_doc = self.read(self.root / ident / str(index) / 'publication.json', {}) or {}
                        if pub_doc:
                            copy_text = publication_text(pub_doc)
                        else:
                            copy_text = publication_text({'title': title})
                    return {
                        'taskId': ident,
                        'index': index,
                        'version': product['version'],
                        'title': title,
                        'video': video,
                        'cover': cover if cover.is_file() else None,
                        'copy_path': copy_path,
                        'copy_text': copy_text,
                        'package_zip': None,
                    }
                if pkg.is_file():
                    return {
                        'taskId': ident,
                        'index': index,
                        'version': product['version'],
                        'title': title,
                        'video': None,
                        'cover': None,
                        'copy_path': None,
                        'copy_text': None,
                        'package_zip': pkg,
                    }
                raise ValueError(f'成品「{title}」的文件缺失，请刷新后重试')

        # Fallback: completed task product not yet migrated into archive manifest
        task = self.app.task(ident)
        if not 0 <= index < int(task.get('count') or 0) or product_deletion(task, index):
            raise ValueError('所选成品不存在或已删除，请刷新成品库后重试')
        ws = self.app.edits.workspace_media(ident, index, ver or None)
        if ws is not None:
            from media_variants import find_cover_file
            folder, ws_title = ws
            return {
                'taskId': ident,
                'index': index,
                'version': ver or 'original',
                'title': str(ws_title or task.get('title') or '养老院探访'),
                'video': folder / 'final.mp4',
                'cover': find_cover_file(folder),
                'copy_path': folder / '发布文案.txt',
                'copy_text': None,
                'package_zip': None,
            }
        _, job, video, _, edition = self.app.edits.current(ident, index, ver or None)
        root = Path(edition['job']) if edition['id'] != 'original' else job
        if not Path(video).is_file():
            raise ValueError('所选成品视频文件缺失，请刷新后重试')
        cover = self.app.edits.media(ident, index, 'cover', edition['id'])
        plan = self.read(root / 'plan.json', {}) or {}
        pub = plan.get('publication') or {}
        title = str(pub.get('title') or task.get('title') or '养老院探访')
        return {
            'taskId': ident,
            'index': index,
            'version': edition['id'],
            'title': title,
            'video': Path(video),
            'cover': Path(cover) if cover and Path(cover).is_file() else None,
            'copy_path': None,
            'copy_text': publication_text({**pub, 'title': title}),
            'package_zip': None,
        }

    def resolve_batch_download_items(self, items) -> list[dict]:
        """Validate and resolve a batch of selected products for ZIP download."""
        if not isinstance(items, list) or not items:
            raise ValueError('请先勾选要下载的成品')
        if len(items) > MAX_BATCH_DOWNLOAD:
            raise ValueError(f'单次最多下载 {MAX_BATCH_DOWNLOAD} 条成品，请分批操作')
        targets = []
        seen = set()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError('所选成品参数无效')
            ident = str(item.get('taskId') or '')
            index = item.get('index')
            ver = str(item.get('version') or '').strip()
            if not re.fullmatch(r'[a-f0-9]{12}', ident) or isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ValueError('所选成品参数无效')
            if ver and ver != 'original' and not re.fullmatch(r'[a-f0-9]{12}', ver):
                raise ValueError('所选成品版本无效')
            key = (ident, index, ver)
            if key not in seen:
                seen.add(key)
                targets.append(key)
        return [self.resolve_package_entry(ident, index, ver or None) for ident, index, ver in targets]

    def delete_products(self, items):
        """Delete many products one by one; a failing item never blocks the rest."""
        if not isinstance(items, list) or not items:
            raise ValueError('请先勾选要删除的成品')
        if len(items) > MAX_BATCH_DELETE:
            raise ValueError(f'单次最多删除 {MAX_BATCH_DELETE} 条成品，请分批操作')
        targets = []
        for item in items:
            ident = str((item or {}).get('taskId') or '') if isinstance(item, dict) else ''
            index = item.get('index') if isinstance(item, dict) else None
            if not re.fullmatch(r'[a-f0-9]{12}', ident) or isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ValueError('所选成品参数无效')
            if (ident, index) not in targets:
                targets.append((ident, index))
        deleted, failed = [], []
        for ident, index in targets:
            try:
                self.delete_product(ident, index)
                deleted.append({'taskId': ident, 'index': index})
            except (ValueError, OSError) as exc:
                failed.append({'taskId': ident, 'index': index, 'error': str(exc) or '删除失败'})
        return {'deleted': deleted, 'failed': failed}

    def roots(self,task):
        ident=task['id'];self.app.task_path(ident)
        from workspace import owned_batch, video_job
        expected = owned_batch(self.app,task,allow_missing=True)
        roots=[self.app.edits.root/ident,self.app.task_path(ident).parent]
        if task.get('workspace'):
            roots += [expected/'batch-planning'] + [video_job(task,i) for i in range(task['count'])]
        else:
            roots.append(expected)
        if any(not re.fullmatch(r'[a-f0-9]{12}',row['id']) for row in self.app.queue.data()['items'] if row['taskId']==ident):raise ValueError('任务队列记录无效')
        roots += [self.app.data/name/row['id'] for row in self.app.queue.data()['items'] if row['taskId']==ident for name in ('queue-workers','pipeline-runs')]
        baseline=self.read(self.app.project/'项目状态.json',{})
        protected=[baseline.get('activeEditableProject'),baseline.get('latestApprovedDelivery',{}).get('path')]
        for root in roots:
            if root.is_symlink() or root.resolve()!=root.absolute():raise ValueError('清理目录不能是链接')
            if any(p and (root==Path(p).resolve() or root in Path(p).resolve().parents) for p in protected):raise ValueError('已认可或活动工程不能删除')
        return roots

    def check_references(self,task,roots):
        from workspace import video_job
        def threatened(value):
            if isinstance(value,dict):return any(threatened(v) for v in value.values())
            if isinstance(value,list):return any(threatened(v) for v in value)
            if not isinstance(value,str) or not Path(value).is_absolute():return False
            p=Path(value).resolve()
            return any(p==r or r in p.parents for r in roots)
        for other in self.app.tasks():
            if other['id']==task['id']:continue
            if threatened({k:other.get(k) for k in ('source','baseJob','basePlan')}):raise ValueError('其他任务仍引用这个工程，请先处理关联任务')
            root=Path(other['job'])
            other_jobs = {root, *(video_job(other,index) for index in range(other['count']))}
            for other_job in other_jobs:
                for name in ('inventory.json','runtime.json','plan.json','asset-sources.json'):
                    if threatened(self.read(other_job/name,{})):raise ValueError('其他任务仍引用这个工程的资产')
            for folder,dirs,names in os.walk(root,followlinks=False):
                for name in dirs+names:
                    p=Path(folder)/name
                    if p.is_symlink() and threatened(str(p.resolve())):raise ValueError('其他任务仍链接这个工程的资产')
                dirs[:]=[d for d in dirs if d not in ('node_modules','.hyperframes','.transcode-cache')]

    def submit(self,items):
        with self.app.transaction():
            tasks=[self.read(self.app.task_path(item['id']),{}) or self.read(self.request_path(item['id']),{}).get('task') for item in items]
            if any(not task for task in tasks):raise ValueError('任务不存在')
            # Validate every selection before creating any durable deletion request.
            for task in tasks:
                reason=self.blocked(task)
                if reason:raise ValueError(reason)
                roots=self.roots(task);self.check_references(task,roots)
            for task in tasks:
                path=self.request_path(task['id']);old=self.read(path,{})
                if old.get('status') in ('queued','running'):continue
                self.write(path,{'taskId':task['id'],'title':task['title'],'task':task,'status':'queued','created':time.time(),'ownerPid':None,'ownerThread':None})
        self.tick()

    def tick(self):
        with self.lock:
            if self.worker and self.worker.is_alive():return
            for request in self.pending():
                if request.get('status') not in ('queued','running'):continue
                with self.app.transaction():
                    path=self.request_path(request['taskId']);current=self.read(path,{})
                    if current.get('status') not in ('queued','running'):continue
                    owner=current.get('ownerPid')
                    if owner==os.getpid() and any(t.ident==current.get('ownerThread') and t.is_alive() for t in threading.enumerate()):continue
                    if owner and owner!=os.getpid():
                        try:os.kill(owner,0)
                        except ProcessLookupError:pass
                        except OSError:continue
                        else:continue
                    current.update(status='running',ownerPid=os.getpid(),ownerThread=threading.get_ident());self.write(path,current)
                self.worker=threading.Thread(target=self._worker,args=(current,),daemon=True)
                self.worker.start();return

    def _worker(self,request):
        try:
            with self.app.transaction():
                request.update(ownerThread=threading.get_ident());self.write(self.request_path(request['taskId']),request)
                self.remove_task(request)
        except Exception as exc:
            with self.app.transaction():
                request.update(status='failed',ownerPid=None,ownerThread=None,error=self.app.redact(str(exc))[:600]);self.write(self.request_path(request['taskId']),request)

    def copy_product(self,source,target):
        if source.is_symlink():raise ValueError('成品不能是外部链接')
        fingerprint=sha(source)
        if target.exists():
            if target.is_symlink() or sha(target)!=fingerprint:raise ValueError('归档成品与原文件不一致，未清理任务')
            return fingerprint
        target.parent.mkdir(parents=True,exist_ok=True)
        tmp=target.with_name('.'+target.name+'.'+uuid.uuid4().hex)
        try:
            try:os.link(source,tmp)
            except OSError:shutil.copy2(source,tmp)
            if sha(tmp)!=fingerprint:raise ValueError('成品归档校验失败')
            os.replace(tmp,target)
        finally:tmp.unlink(missing_ok=True)
        return fingerprint

    def preserve(self,task):
        ident=task['id'];path=self.root/ident/'manifest.json'
        manifest=self.read(path,{})
        products={(p['index'],p['version']):p for p in manifest.get('products',[])}
        from workspace import delivery_folder, video_job
        jobs=[(i,'original','原始交付',video_job(task,i)) for i in range(task['count'])]
        for file in (self.app.edits.root/ident).glob('*/versions/*/edition.json'):
            edition=self.read(file,{})
            if edition.get('status')=='completed':jobs.append((int(file.parents[2].name),file.parent.name,edition.get('label','封面修改版'),file.parent))
        for index,version,label,job in jobs:
            key=(index,version)
            if product_deletion(task,index):continue
            if not (job/'final.mp4').exists():continue
            if not re.fullmatch(r'original|[a-f0-9]{12}',version):raise ValueError('成品版本无效')
            if key in products:
                if sha(job/'final.mp4')!=products[key]['sha256']['final.mp4']:raise ValueError('原成品在清理期间变化')
                continue
            if version=='original':self.app.verify_job(job)
            else:
                report=self.read(job/'verification.json',{})
                if not report.get('fullDecode') or report.get('sha256')!=sha(job/'final.mp4'):raise ValueError('封面成品尚未核验')
            plan=self.read(job/'plan.json',{})
            publication=plan.get('publication',{})
            from media_variants import ensure_cover_thumb, find_cover_file, save_delivery_cover, schedule_video_preview
            target=delivery_folder(task,index,version)
            if target is not None:
                from publish_assets import workspace_product
                digest = self.read(job/'verification.json',{})['sha256']
                workspace_product(job,target,{'title':task['title'], **publication},digest)
                saved_cover = find_cover_file(target) or (target/'cover.png')
                hashes = {name:sha(target/name) for name in ('final.mp4',saved_cover.name,'发布文案.txt')}
            else:
                from publish_assets import publication_text
                target=self.root/ident/str(index)/version
                target.mkdir(parents=True, exist_ok=True)
                saved_cover = save_delivery_cover(find_cover_file(job) or (job/'cover.png'), target)
                video_hash = self.copy_product(job/'final.mp4', target/'final.mp4')
                package=self.app.edits.package(job,target/'final.mp4',saved_cover,plan,job/'delivery/发布包.zip')
                hashes={'final.mp4':video_hash,saved_cover.name:sha(saved_cover),'发布包.zip':self.copy_product(package,target/'发布包.zip')}
                (target/'发布文案.txt').write_text(publication_text(publication),encoding='utf-8')
            try:
                ensure_cover_thumb(saved_cover)
                schedule_video_preview(target/'final.mp4')
            except Exception:
                pass
            # Keep lightweight cover-input.json if available so cover editing stays usable
            cover_dst = self.root / ident / str(index) / 'cover-input.json'
            if not cover_dst.is_file():
                c_data = self.read(job / 'cover-input.json')
                if not c_data and (job / 'cover-editor.html').is_file():
                    m = re.search(r'<script\b[^>]*id=[\"\']cover-data[\"\'][^>]*>(.*?)</script>', (job / 'cover-editor.html').read_text(encoding='utf-8'), re.S)
                    if m:
                        try:
                            import json as _json
                            c_data = _json.loads(m.group(1))
                        except ValueError:
                            c_data = None
                if isinstance(c_data, dict):
                    self.write(cover_dst, c_data)
            vp = task.get('videoSpecs') or task.get('videoPeople') or []
            p_info = vp[index] if 0 <= index < len(vp) and isinstance(vp[index], dict) else {}
            p_id = p_info.get('person') or task.get('person') or ''
            p_name = p_info.get('personName') or task.get('personName') or ''
            v_report = self.read(job/'verification.json', {}) or {}
            v_dur = v_report.get('duration')
            if v_dur is None:
                v_dur = mp4_duration_seconds(target/'final.mp4')
            v_size = safe_file_size(target/'final.mp4')
            products[key]={
                'index':index,
                'version':version,
                'label':label,
                'title':publication.get('title') or task['title'],
                'personId':p_id,
                'personName':p_name,
                **({'duration': v_dur} if v_dur is not None else {}),
                **({'videoSizeBytes': v_size} if v_size is not None else {}),
                'sha256':hashes,
            }
        for p in products.values():
            for name,fingerprint in p['sha256'].items():
                folder=delivery_folder(task,p['index'],p['version']) or self.root/ident/str(p['index'])/p['version']
                target=folder/name
                if target.is_symlink() or sha(target)!=fingerprint:raise ValueError('归档成品校验失败，未清理任务')
        current_versions=manifest.get('currentVersions',{})
        for index in range(task['count']):
            current_versions[str(index)]=self.read(self.app.edits.root/ident/str(index)/'current.json',{}).get('version',current_versions.get(str(index),'original'))
        manifest={k:task.get(k) for k in ('id','title','institutionId','institutionName','personName','created')}
        manifest.update(updated=time.time(),products=list(products.values()),currentVersions=current_versions)
        if task.get('workspace'):
            manifest.update(workspace=task['workspace'], job=task['job'])
        if products:self.write(path,manifest)
        if hasattr(self.app, 'store'):
            self.app.store.sync_archive(ident)

    def remove_tree(self,root):
        if not root.exists():return
        if root.is_symlink() or root.resolve()!=root.absolute():raise ValueError('清理目录已变化')
        for folder,dirs,names in os.walk(root,topdown=False,followlinks=False):
            for name in names:(Path(folder)/name).unlink()
            for name in dirs:
                p=Path(folder)/name
                if p.is_symlink():p.unlink()
                else:p.rmdir()
        root.rmdir()

    def remove_task(self,request):
        task=self.read(self.app.task_path(request['taskId']),{}) or request['task']
        reason=self.blocked(task)
        if reason:raise ValueError(reason)
        roots=self.roots(task);self.check_references(task,roots)
        self.preserve(task)  # All versions are hash checked before deleting any task file.
        # Keep the task request until all other owned directories have been removed.
        task_root=self.app.task_path(task['id']).parent
        for root in roots:
            if root!=task_root:self.remove_tree(root)
        from shared_cache import SharedCache
        from workspace import video_job
        owners=[Path(task['job'])]+[video_job(task,i) for i in range(task['count'])]
        SharedCache(self.app.project).release_owners(owners)
        data=self.app.queue.data()
        for row in data['items']:
            if row['taskId']==task['id']:
                for p in self.app.queue.inbox.glob(row['id']+'-*'):
                    if p.is_file():p.unlink()
        data['items']=[x for x in data['items'] if x['taskId']!=task['id']];self.app.queue.save(data)
        self.remove_tree(task_root)
        for preview in (self.app.data/'delete-previews').glob('*.json'):
            value=self.read(preview,{})
            if value.get('values',{}).get('kind')=='task' and task['id'] in value['values'].get('ids',[]):preview.unlink(missing_ok=True)
        self.request_path(task['id']).unlink(missing_ok=True)
        if hasattr(self.app, 'store'):
            self.app.store.sync_task(task['id'])
            self.app.store.sync_archive(task['id'])
