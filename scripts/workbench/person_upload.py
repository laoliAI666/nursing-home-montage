"""Receive the two original assets for a new workbench person."""
from email import policy
from email.parser import BytesParser
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile
import uuid

from voice_training import AUDIO_FORMATS, MAX_AUDIO_BYTES, voice_draft_tokens


IMAGE_FORMATS = {'.jpg': 'jpeg_pipe', '.jpeg': 'jpeg_pipe', '.png': 'png_pipe', '.webp': 'webp_pipe'}
MAX_IMAGE_BYTES = 20_000_000
MAX_UPLOAD_BYTES = MAX_IMAGE_BYTES + MAX_AUDIO_BYTES + 65_536
TEXT_FIELDS = {'name', 'social_media_name', 'speaker', 'custom_speaker_id', 'person_voice_provider', 'person_aliyun_model', 'person_volcengine_model', 'voice_drafts', 'voice_dialect', 'speech_rate', 'default', 'music_track_id', 'closing_hook', 'closing_hook_id', 'opening_avatar_enabled', 'opening_hook_id', 'opening_hook_text', 'xiaohongshu_account_id', 'douyin_account_id', 'channels_account_id', 'kuaishou_account_id', 'xiaohongshu_binding', 'douyin_binding', 'channels_binding', 'kuaishou_binding', 'platform_bindings', 'cover_template_id', 'video_style_id'}
UPDATE_TEXT_FIELDS = TEXT_FIELDS | {'id', 'voice_slot', 'voice_overwrite'}


def read_form(content_type, body, *, allow_update=False):
    message = BytesParser(policy=policy.default).parsebytes(
        b'Content-Type: ' + content_type.encode('ascii') + b'\r\n\r\n' + body)
    if message.get_content_type() != 'multipart/form-data' or not message.is_multipart() or message.defects:
        raise ValueError('无法读取上传表单，请重新选择文件。')
    allowed_text = UPDATE_TEXT_FIELDS if allow_update else TEXT_FIELDS
    parts = {}
    for part in message.iter_parts():
        field = part.get_param('name', header='content-disposition')
        if (field not in allowed_text | {'photo', 'recording'} or field in parts or part.is_multipart()
                or part.defects or part.get_content_disposition() != 'form-data' or part.get('Content-Transfer-Encoding')):
            raise ValueError('人物资料上传格式不正确。')
        data = part.get_payload(decode=True) or b''
        if field in allowed_text:
            limit = 2048 if field in ('closing_hook', 'opening_hook_text', 'voice_drafts') else 1024
            if part.get_filename() or len(data) > limit:
                raise ValueError('人物资料字段格式不正确。')
            parts[field] = data.decode('utf-8')
        else:
            raw_name = part.get_filename() or ''
            parts[field] = (Path(raw_name).suffix.lower(), data, raw_name)
    photo_part = parts.pop('photo', ('', b'', ''))
    audio_part = parts.pop('recording', ('', b'', ''))
    photo_suffix, photo = photo_part[0], photo_part[1]
    audio_suffix, recording, audio_name = audio_part[0], audio_part[1], audio_part[2]
    is_update = allow_update and bool(str(parts.get('id') or '').strip())
    if is_update:
        if not recording:
            raise ValueError('请先选择要更换的新录音文件。')
        if audio_suffix not in AUDIO_FORMATS or len(recording) > MAX_AUDIO_BYTES:
            raise ValueError('请选择不超过 10 MB 的 WAV、MP3、M4A、AAC、FLAC 或 OGG 录音。')
        raw_default = str(parts.get('default') or '').strip().lower()
        parts['default'] = raw_default in ('on', 'true', '1', 'yes')
        if 'opening_avatar_enabled' in parts:
            raw_flag = str(parts['opening_avatar_enabled'] or '').strip().lower()
            parts['opening_avatar_enabled'] = raw_flag in ('on', 'true', '1', 'yes')
        return parts, None, (audio_suffix, recording, audio_name)
    if not photo or not recording:
        raise ValueError('请同时上传一张人物图片和一段录音。')
    if photo_suffix not in IMAGE_FORMATS or len(photo) > MAX_IMAGE_BYTES:
        raise ValueError('请选择不超过 20 MB 的 JPG、PNG 或 WebP 图片。')
    if audio_suffix not in AUDIO_FORMATS or len(recording) > MAX_AUDIO_BYTES:
        raise ValueError('请选择不超过 10 MB 的 WAV、MP3、M4A、AAC、FLAC 或 OGG 录音。')
    parts['default'] = parts.get('default') == 'on'
    if 'opening_avatar_enabled' in parts:
        raw_flag = str(parts['opening_avatar_enabled'] or '').strip().lower()
        parts['opening_avatar_enabled'] = raw_flag in ('on', 'true', '1', 'yes')
    return parts, (photo_suffix, photo), (audio_suffix, recording)


def _ensure_group_readable_media(path: Path, *, is_dir: bool = False):
    """Ensure media directories/files stay traversable/readable by same-group reverse proxies (e.g. Nginx www-data)."""
    if os.name == 'nt':
        return
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return
    required = (stat.S_IRGRP | stat.S_IXGRP) if is_dir else stat.S_IRGRP
    if (mode & required) != required:
        try:
            os.chmod(path, mode | required)
        except OSError:
            pass


def _normalize_portrait(photo_suffix, photo_data, staging, run, *, stem='portrait', source_stem='source-image'):
    if photo_suffix not in IMAGE_FORMATS or not 0 < len(photo_data) <= MAX_IMAGE_BYTES:
        raise ValueError('请选择不超过 20 MB 的 JPG、PNG 或 WebP 图片。')
    image = staging / (source_stem + photo_suffix)
    image.write_bytes(photo_data)
    portrait = staging / (stem + '.png')
    result = run(['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                  '-f', IMAGE_FORMATS[photo_suffix], '-max_pixels', '40000000', '-i', image,
                  '-vf', r'scale=min(1600\,iw):min(1600\,ih):force_original_aspect_ratio=decrease',
                  '-frames:v', '1', portrait], capture_output=True, timeout=30)
    if result.returncode or not portrait.is_file():
        raise ValueError('无法读取这张人物图片，请重新选择。')
    if portrait.stat().st_size >= 4_700_000:
        raise ValueError('处理后的人物图片过大，请换一张背景更简单的图片。')
    portrait_version = hashlib.sha256(portrait.read_bytes()).hexdigest()[:12]
    return portrait, image, portrait_version


def _person_has_active_tasks(app, ident):
    try:
        tasks = app.tasks() if hasattr(app, 'tasks') else []
        queue_items = app.queue.data().get('items', []) if hasattr(app, 'queue') and app.queue else []
    except Exception:
        return True
    active_ids = {
        x['taskId'] for x in queue_items
        if x.get('status') in ('queued', 'assigned', 'running', 'stopping', 'needs_input') or not x.get('settled')
    }
    active_ids.update(
        t['id'] for t in tasks
        if t.get('status') in ('queued', 'running', 'stopping', 'needs_input')
    )
    for t in tasks:
        if t.get('id') not in active_ids:
            continue
        if t.get('person') == ident or any(s.get('person') == ident for s in (t.get('videoSpecs') or [])):
            return True
    return False


def create_person(app, values, photo, recording, run, *, actor_id=None):
    if not values.get('name', '').strip():
        raise ValueError('请填写人物名称。')
    ident = 'p-' + uuid.uuid4().hex[:12]
    folder = app.voice_training.folder(ident)
    folder.parent.mkdir(parents=True, exist_ok=True)
    photo_suffix, photo_data = photo
    audio_suffix, audio_data = recording
    fingerprint = hashlib.sha256(hashlib.sha256(photo_data).digest() + hashlib.sha256(audio_data).digest()).hexdigest()
    with tempfile.TemporaryDirectory(prefix='.person-upload-', dir=folder.parent) as directory:
        staging = Path(directory)
        audio = staging / ('source-audio' + audio_suffix)
        audio.write_bytes(audio_data)
        portrait, image, portrait_version = _normalize_portrait(photo_suffix, photo_data, staging, run)
        sample = staging / 'sample.wav'
        app.voice_training.normalize_sample(audio, sample)
        root = app.pc.directory().resolve()
        files = {key: str((folder / path.name).relative_to(root)) for key, path in (
            ('portrait', portrait), ('sample', sample), ('portrait_source', image), ('sample_source', audio))}
        with app.transaction():
            cfg = app.pc.load()
            retry = next((p for p in cfg['people'].values() if p.get('source_hash') == fingerprint
                          and p.get('name') == values['name'].strip()[:60]
                          and (not values.get('social_media_name', '').strip()
                               or p.get('social_media_name') == values['social_media_name'].strip())), None)
            if retry and actor_id is None:
                return retry['id']
            cfg['connections'].setdefault('main', {'provider': 'volcengine'})
            person = {'id': ident, 'connection': 'main', 'speaker': None, 'status': 'needs_voice',
                      'source_hash': fingerprint, 'portrait_version': portrait_version, **files}
            binding = None
            if actor_id is not None:
                if retry:
                    saved = {profile.get('revision') for profile in retry.get('voice_profiles', {}).values()}
                    tokens = voice_draft_tokens(values)
                    if tokens and all(token in saved and app.voice_training.draft_for_user(token, actor_id)['person'] is None
                                      for token in tokens):
                        return retry['id']
                values, binding, _ = app.voice_training.prepare_save(cfg, person, values, actor_id, creating=True)
            app.apply_person_fields(cfg, person, values, binding=binding)
            cfg['people'][ident] = person
            # TemporaryDirectory uses 0o700 on POSIX; grant group rx/r before publishing
            # so Nginx X-Accel-Redirect (running in the service group) can serve media.
            _ensure_group_readable_media(staging, is_dir=True)
            for media_path in (portrait, sample, image, audio):
                _ensure_group_readable_media(media_path)
            staging.rename(folder)
            try:
                app.pc.write(root / 'project.json', cfg)
            except Exception:
                shutil.rmtree(folder)
                raise
    return ident


def replace_person_portrait(app, ident, filename, photo_data, run):
    clean_name = str(filename or '').strip()
    if not clean_name or Path(clean_name).name != clean_name or '\\' in clean_name or '\x00' in clean_name:
        raise ValueError('图片文件名格式不正确，请重新选择。')
    photo_suffix = Path(clean_name).suffix.lower()
    if photo_suffix not in IMAGE_FORMATS or not 0 < len(photo_data) <= MAX_IMAGE_BYTES:
        raise ValueError('请选择不超过 20 MB 的 JPG、PNG 或 WebP 图片。')
    cfg = app.pc.load()
    if ident not in cfg.get('people', {}):
        raise ValueError('人物不存在')
    folder = app.voice_training.folder(ident)
    folder.mkdir(parents=True, exist_ok=True)
    _ensure_group_readable_media(folder, is_dir=True)
    token = uuid.uuid4().hex[:12]
    root = app.pc.directory().resolve()
    old_refs = []
    dest_portrait = folder / f'portrait-{token}.png'
    dest_source = folder / f'source-image-{token}{photo_suffix}'
    with tempfile.TemporaryDirectory(prefix='.portrait-replace-', dir=folder.parent) as directory:
        staging = Path(directory)
        portrait, image, portrait_version = _normalize_portrait(
            photo_suffix, photo_data, staging, run,
            stem=f'portrait-{token}', source_stem=f'source-image-{token}')
        with app.transaction():
            cfg = app.pc.load()
            if ident not in cfg.get('people', {}):
                raise ValueError('人物不存在')
            person = cfg['people'][ident]
            old_refs = [person.get('portrait'), person.get('portrait_source'), person.get('cover_portrait')]
            shutil.move(str(portrait), str(dest_portrait))
            shutil.move(str(image), str(dest_source))
            _ensure_group_readable_media(dest_portrait)
            _ensure_group_readable_media(dest_source)
            try:
                person['portrait'] = str(dest_portrait.resolve().relative_to(root))
                person['portrait_source'] = str(dest_source.resolve().relative_to(root))
                person['portrait_version'] = portrait_version
                person.pop('cover_portrait', None)
                app.pc.write(root / 'project.json', cfg)
            except Exception:
                dest_portrait.unlink(missing_ok=True)
                dest_source.unlink(missing_ok=True)
                raise
            person_name = person.get('name') or ident
            other_referenced = set()
            for other_id, other in cfg.get('people', {}).items():
                if other_id == ident:
                    continue
                for key in ('portrait', 'portrait_source', 'cover_portrait'):
                    ref_path = app.pc.asset_path(other.get(key))
                    if ref_path:
                        try:
                            other_referenced.add(ref_path.resolve())
                        except OSError:
                            pass
    if not _person_has_active_tasks(app, ident):
        folder_resolved = folder.resolve()
        keep = {dest_portrait.resolve(), dest_source.resolve()} | other_referenced
        for raw_ref in old_refs:
            old_path = app.pc.asset_path(raw_ref)
            if not old_path:
                continue
            try:
                resolved = old_path.resolve()
                if resolved in keep or not resolved.is_relative_to(folder_resolved):
                    continue
                if resolved.is_file():
                    resolved.unlink(missing_ok=True)
                    (resolved.parent / f'{resolved.stem}-thumb.jpg').unlink(missing_ok=True)
            except OSError:
                pass
    return {'id': ident, 'name': person_name, 'portraitVersion': portrait_version}
