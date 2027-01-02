"""Persistent user data lives outside the replaceable skill installation."""
import copy,hashlib,json,os,re,shutil,subprocess,sys,uuid
from pathlib import Path
from file_transfer import storage_settings

SKILL=Path(__file__).resolve().parent.parent
SCHEMA=1
_BAK_PROTECTED_NAMES=frozenset({'project.json'})
def _backup_path(path):return Path(path).with_name(Path(path).name+'.bak')
def _fsync_dir(directory):
    try:
        dfd=os.open(directory,os.O_RDONLY)
        try:os.fsync(dfd)
        finally:os.close(dfd)
    except OSError:pass
def read(path):
    path=Path(path)
    try:return json.loads(path.read_text(encoding='utf-8'))
    except (FileNotFoundError,json.JSONDecodeError):
        if path.name in _BAK_PROTECTED_NAMES:
            bak=_backup_path(path)
            if bak.is_file():
                try:return json.loads(bak.read_text(encoding='utf-8'))
                except (OSError,json.JSONDecodeError):pass
        raise
def write(path,value,private=False):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    mode=0o600 if private else 0o644
    if path.name in _BAK_PROTECTED_NAMES and path.is_file():
        try:
            existing=path.read_bytes()
            if existing.strip():
                json.loads(existing.decode('utf-8'))
                bak=_backup_path(path)
                bak_tmp=path.with_name(bak.name+'.'+uuid.uuid4().hex+'.tmp')
                bfd=os.open(bak_tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,mode)
                try:
                    with os.fdopen(bfd,'wb') as bf:
                        bf.write(existing);bf.flush();os.fsync(bf.fileno())
                    if private:os.chmod(bak_tmp,0o600)
                    bak_tmp.replace(bak)
                finally:
                    bak_tmp.unlink(missing_ok=True)
        except (OSError,UnicodeDecodeError,json.JSONDecodeError):pass
    # Open private files with restrictive permissions from the first byte.
    tmp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,mode)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(value,f,ensure_ascii=False,indent=2);f.write('\n')
            f.flush();os.fsync(f.fileno())
        if private:os.chmod(tmp,0o600)
        tmp.replace(path)
        _fsync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)
def root(start=None):
    if os.environ.get('MONTAGE_PROJECT_ROOT'):return Path(os.environ['MONTAGE_PROJECT_ROOT']).resolve()
    current=Path(start or Path.cwd()).resolve()
    for p in (current,*current.parents):
        if (p/'.montage/project.json').is_file():return p
    for p in SKILL.parents:
        if p.name=='.agents':return p.parent
    return current
def directory():return root()/'.montage'
def init():
    d=directory();p=d/'project.json'
    if not p.exists():write(p,{'schema_version':SCHEMA,'project_id':uuid.uuid4().hex,'default_person':None,'connections':{},'settings':{},'people':{},'output_dir':'作品'})
    config=load()
    (d/'.gitignore').write_text('*\n!.gitignore\n', encoding='utf-8')
    return {'project':str(root()),'config':str(p),'initialized':True,'people':len(config['people'])}
def load():
    p=directory()/'project.json'
    if not p.exists() and not _backup_path(p).exists():raise ValueError('项目尚未初始化：先运行 project.py init，再只补齐 doctor 列出的缺项。')
    cfg=read(p)
    if cfg.get('schema_version',0)>SCHEMA:raise ValueError('此项目配置来自更新版本，请先更新skill；不会重置配置。')
    if cfg.get('schema_version')!=SCHEMA:
        raise ValueError('未知配置格式，保留原文件；请提供版本迁移器，不能用默认值覆盖。')
    return cfg
def merge(base,override):
    out=copy.deepcopy(base)
    for k,v in override.items():out[k]=merge(out[k],v) if isinstance(v,dict) and isinstance(out.get(k),dict) else copy.deepcopy(v)
    return out
def save_patch(patch):
    if set(patch)-{'settings','connections','default_person','output_dir'}:raise ValueError('只能修改项目设置、连接或默认人物；人物使用 people 命令。')
    cfg=merge(load(),patch);write(directory()/'project.json',cfg);return {'saved':True}
def asset_path(value):
    if not value:return None
    if str(value).startswith('skill:'):
        p=(SKILL/str(value)[len('skill:'):]).resolve()
        if not p.is_relative_to(SKILL.resolve()):raise ValueError('skill: 资源必须位于 skill 目录内。')
        return p
    p=Path(value).expanduser();return p if p.is_absolute() else directory()/p
def secret(ref):
    if not ref:return ''
    if isinstance(ref,str):return os.environ.get(ref,'')
    value=os.environ.get(ref.get('env',''),'')
    if value:return value
    if ref.get('local'):
        p=directory()/'secrets.json'
        return read(p).get(ref['local'],'') if p.exists() else ''
    if ref.get('keychain') and sys.platform=='darwin':
        result=subprocess.run(['/usr/bin/security','find-generic-password','-a','VOLCANO_TTS_API_KEY','-s','com.openai.codex.volcano-tts','-w'],capture_output=True,text=True)
        if result.returncode==0:return result.stdout.strip()
    return ''
def connection_keys(connection):
    api=secret(connection.get('speech_key'));ak=secret(connection.get('access_key'));sk=secret(connection.get('secret_key'))
    legacy=connection.get('access_keys',{}).get('file')
    if not (ak and sk) and legacy:
        p=asset_path(legacy)
        if p.is_file():
            values={}
            for line in p.read_text(encoding='utf-8-sig').splitlines():
                m=re.match(r'^\s*[-*]?\s*(AccessKeyID|SecretAccessKey)\s*[:：=]\s*(.*?)\s*$',line,re.I)
                if m:values[m[1].lower()]=m[2].strip().strip('`"\'')
            ak=values.get('accesskeyid','');sk=values.get('secretaccesskey','')
    return api,ak,sk


def _clamp_avatar_concurrency(value, default=1):
    try:
        return max(1, min(12, int(value)))
    except (TypeError, ValueError):
        return default


def avatar_account_pool(connection=None):
    """Return normalized Volcengine avatar credential pool entries for a connection.

    Entry 0 is always the primary connection ('main') for backward compatibility,
    followed by optional extra accounts stored under connection['avatar_accounts'].
    """
    conn = connection if connection is not None else load().get('connections', {}).get('main', {})
    _, primary_ak, primary_sk = connection_keys(conn)
    primary_concurrency = _clamp_avatar_concurrency(conn.get('avatar_concurrency'), 1)
    primary_enabled = bool(conn.get('avatar_enabled', True))
    accounts = [{
        'id': 'main',
        'label': str(conn.get('avatar_label') or '主账号').strip() or '主账号',
        'ak': primary_ak,
        'sk': primary_sk,
        'concurrency': primary_concurrency,
        'enabled': primary_enabled,
        'is_primary': True,
        'configured': bool(primary_ak and primary_sk),
    }]
    seen = {'main'}
    for idx, item in enumerate(conn.get('avatar_accounts') or [], 1):
        if not isinstance(item, dict):
            continue
        aid = str(item.get('id') or '').strip()
        if not aid or aid in seen or not re.fullmatch(r'[A-Za-z0-9_-]{1,48}', aid):
            continue
        seen.add(aid)
        ak = secret(item.get('access_key'))
        sk = secret(item.get('secret_key'))
        accounts.append({
            'id': aid,
            'label': str(item.get('label') or f'账号 {idx + 1}').strip()[:40] or f'账号 {idx + 1}',
            'ak': ak,
            'sk': sk,
            'concurrency': _clamp_avatar_concurrency(item.get('concurrency'), 1),
            'enabled': bool(item.get('enabled', True)),
            'is_primary': False,
            'configured': bool(ak and sk),
        })
    return accounts


def resolve_avatar_credentials(connection=None, account_id=None):
    """Resolve (account_id, ak, sk) for the requested avatar pool account."""
    accounts = avatar_account_pool(connection)
    wanted = str(account_id or '').strip()
    if wanted:
        for item in accounts:
            if item['id'] == wanted and item['ak'] and item['sk']:
                return item['id'], item['ak'], item['sk']
    for item in accounts:
        if item['enabled'] and item['ak'] and item['sk']:
            return item['id'], item['ak'], item['sk']
    primary = accounts[0]
    return primary['id'], primary['ak'], primary['sk']


def avatar_pool_concurrency(cfg=None):
    """Return total enabled configured concurrency slots across the avatar pool."""
    try:
        data = cfg if cfg is not None else load()
        conn = (data.get('connections') or {}).get('main') or {}
        accounts = avatar_account_pool(conn)
        usable = [a for a in accounts if a.get('enabled') and a.get('configured')]
        if not usable:
            usable = [a for a in accounts if a.get('enabled')]
        return max(1, min(24, sum(max(1, int(a.get('concurrency') or 1)) for a in usable)))
    except Exception:
        return 1


def all_connection_secrets(cfg=None):
    """Return all secret values across connections, avatar pools, and OSS storage for redaction."""
    values = []
    data = cfg if cfg is not None else load()
    for conn in (data.get('connections') or {}).values():
        if not isinstance(conn, dict):
            continue
        for v in connection_keys(conn):
            if v:
                values.append(v)
        for acc in avatar_account_pool(conn):
            if acc.get('ak'):
                values.append(acc['ak'])
            if acc.get('sk'):
                values.append(acc['sk'])
        storage = conn.get('storage') or {}
        for ref_key in ('oss_access_key', 'oss_secret_key'):
            v = secret(storage.get(ref_key))
            if v:
                values.append(v)
    return values


def store_avatar_pool(name, *, primary_concurrency=None, primary_enabled=None, primary_label=None, accounts=None):
    """Save Volcengine avatar pool concurrency and extra AK/SK accounts safely."""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', name):
        raise ValueError('连接名称使用字母、数字、横线或下划线。')
    cfg = load()
    conn = cfg['connections'].get(name, {'provider': 'volcengine'})
    secrets_path = directory() / 'secrets.json'
    secrets_map = read(secrets_path) if secrets_path.exists() else {}
    if primary_concurrency is not None:
        conn['avatar_concurrency'] = _clamp_avatar_concurrency(primary_concurrency, 1)
    if primary_enabled is not None:
        conn['avatar_enabled'] = bool(primary_enabled)
    if primary_label is not None:
        conn['avatar_label'] = str(primary_label).strip()[:40] or '主账号'
    if accounts is not None:
        if not isinstance(accounts, list):
            raise ValueError('数字人账号池格式不正确。')
        existing_by_id = {
            str(item.get('id')): item
            for item in (conn.get('avatar_accounts') or [])
            if isinstance(item, dict) and item.get('id')
        }
        next_accounts = []
        seen = {'main'}
        for idx, raw in enumerate(accounts):
            if not isinstance(raw, dict):
                continue
            aid = str(raw.get('id') or '').strip()
            if not aid:
                aid = f"acct-{uuid.uuid4().hex[:8]}"
            if aid == 'main':
                if raw.get('concurrency') is not None:
                    conn['avatar_concurrency'] = _clamp_avatar_concurrency(raw.get('concurrency'), 1)
                if raw.get('enabled') is not None:
                    conn['avatar_enabled'] = bool(raw.get('enabled'))
                if raw.get('label') is not None:
                    conn['avatar_label'] = str(raw.get('label')).strip()[:40] or '主账号'
                continue
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,48}', aid):
                raise ValueError(f'账号 ID 格式不正确：{aid}')
            if aid in seen:
                continue
            seen.add(aid)
            prev = existing_by_id.get(aid) or {}
            ak_val = str(raw.get('ak') or '').strip()
            sk_val = str(raw.get('sk') or '').strip()
            if any(c in ak_val for c in '\r\n') or any(c in sk_val for c in '\r\n'):
                raise ValueError('火山 AccessKey 格式不正确。')
            ak_slot = f'{name}.avatar.{aid}.ak'
            sk_slot = f'{name}.avatar.{aid}.sk'
            ak_ref = prev.get('access_key')
            sk_ref = prev.get('secret_key')
            if ak_val:
                secrets_map[ak_slot] = ak_val
                ak_ref = {'local': ak_slot}
            if sk_val:
                secrets_map[sk_slot] = sk_val
                sk_ref = {'local': sk_slot}
            entry = {
                'id': aid,
                'label': str(raw.get('label') or prev.get('label') or f'备用账号 {len(next_accounts) + 1}').strip()[:40] or f'备用账号 {len(next_accounts) + 1}',
                'concurrency': _clamp_avatar_concurrency(raw.get('concurrency'), prev.get('concurrency', 1)),
                'enabled': bool(raw.get('enabled', prev.get('enabled', True))),
            }
            if ak_ref:
                entry['access_key'] = ak_ref
            if sk_ref:
                entry['secret_key'] = sk_ref
            next_accounts.append(entry)
        removed_ids = set(existing_by_id) - {a['id'] for a in next_accounts}
        for rid in removed_ids:
            secrets_map.pop(f'{name}.avatar.{rid}.ak', None)
            secrets_map.pop(f'{name}.avatar.{rid}.sk', None)
        conn['avatar_accounts'] = next_accounts
    write(secrets_path, secrets_map, private=True)
    cfg['connections'][name] = conn
    write(directory() / 'project.json', cfg)
    return {'saved': True, 'connection': name, 'totalConcurrency': avatar_pool_concurrency(cfg)}
def host_resources():
    """Return host CPU count and total physical memory in GiB (best effort, cross-platform)."""
    cpus = max(1, int(os.cpu_count() or 2))
    mem_gb = None
    try:
        if sys.platform.startswith('linux') and Path('/proc/meminfo').is_file():
            for line in Path('/proc/meminfo').read_text(encoding='utf-8', errors='ignore').splitlines():
                if line.startswith('MemTotal:'):
                    parts = line.split()
                    if len(parts) >= 2:
                        mem_gb = round(int(parts[1]) / (1024 * 1024), 2)
                    break
        elif sys.platform == 'darwin':
            res = subprocess.run(['sysctl', '-n', 'hw.memsize'], capture_output=True, text=True, timeout=2)
            if res.returncode == 0 and res.stdout.strip().isdigit():
                mem_gb = round(int(res.stdout.strip()) / (1024 ** 3), 2)
    except Exception:
        mem_gb = None
    return {'cpuCount': cpus, 'memoryGb': mem_gb}


def adaptive_render_workers(configured, resources=None):
    base = max(1, int(configured or 4))
    if str(os.environ.get('MONTAGE_LOCK_RENDER_WORKERS') or '').strip() == '1':
        return base
    res = resources or host_resources()
    cpus = max(1, int(res.get('cpuCount') or 2))
    mem_gb = res.get('memoryGb')
    cap = min(base, max(1, cpus))
    if mem_gb is not None:
        if mem_gb < 6.0:
            cap = min(cap, 1)
        elif mem_gb < 12.0:
            cap = min(cap, 2)
    return max(1, cap)


def adaptive_alignment_threads(configured, resources=None):
    base = max(1, int(configured or 6))
    res = resources or host_resources()
    cpus = max(1, int(res.get('cpuCount') or 2))
    return max(1, min(base, max(2, cpus)))


def store_connection(name,values):
    if not re.fullmatch(r'[A-Za-z0-9_-]+',name):raise ValueError('连接名称使用字母、数字、横线或下划线。')
    cfg=load();conn=cfg['connections'].get(name,{'provider':'volcengine'})
    secrets=read(directory()/'secrets.json') if (directory()/'secrets.json').exists() else {}
    for key,field in (('api_key','speech_key'),('ak','access_key'),('sk','secret_key')):
        if values.get(key):
            slot=name+'.'+key;secrets[slot]=values[key].strip();conn[field]={'local':slot}
    storage=copy.deepcopy(conn.get('storage',{}))
    if values.get('storage_provider'):storage['provider']=values['storage_provider'].strip()
    for k in ('bucket','region','endpoint','prefix'):
        if values.get(k):storage[k]=values[k].strip()
    if values.get('url_expires_seconds') not in (None, ''):
        storage['url_expires_seconds']=int(values['url_expires_seconds'])
    if 'tmpfile_risk_confirmed' in values:
        if values['tmpfile_risk_confirmed']:
            storage['tmpfile_risk_confirmed']=True
        else:
            storage.pop('tmpfile_risk_confirmed', None)
    for key,slot_suffix,field in (('oss_ak','oss_ak','oss_access_key'),('oss_sk','oss_sk','oss_secret_key')):
        if values.get(key):
            slot=name+'.'+slot_suffix;secrets[slot]=values[key].strip();storage[field]={'local':slot}
    conn['storage']=storage_settings(storage)
    write(directory()/'secrets.json',secrets,private=True)
    cfg['connections'][name]=conn;write(directory()/'project.json',cfg)
    return {'saved':True,'connection':name}
def person(identifier=None,ready=False):
    cfg=load();identifier=identifier or cfg.get('default_person')
    matches=[p for p in cfg['people'].values() if identifier in (p['id'],p['name'])]
    if len(matches)!=1:raise ValueError('请指定唯一的数字人名称或ID；可先查看人物清单。')
    p=copy.deepcopy(matches[0])
    if ready and not (p.get('speaker') and asset_path(p.get('portrait')).is_file()):raise ValueError('数字人尚未就绪：'+p['name'])
    return p
def resolved(job):
    frozen=job/'runtime.json'
    if frozen.exists():return read(frozen)['settings']
    cfg=load();plan=read(job/'plan.json') if (job/'plan.json').exists() else {}
    out=merge(read(SKILL/'preset.json'),cfg.get('settings',{}))
    # Old project defaults migrate for new jobs; frozen runtimes return above unchanged.
    if out.get('template',{}).get('id') in ('legacy-orange','orange','green'):out['template']={'id':'fullscreen-orange','overrides':{}}
    identifier=plan.get('person') or cfg.get('default_person')
    p=person(identifier) if identifier else None
    if p:
        out['voice']['speaker']=p.get('speaker');out['voice']['speech_rate']=p.get('speech_rate',out['voice']['speech_rate'])
        out['voice']['custom_speaker_id']=p.get('custom_speaker_id')
        if p.get('voice_provider')=='minimax':
            out['voice']['provider']='minimax'
            out['voice']['minimax_model']=cfg.get('settings',{}).get('minimax_model','speech-2.8-hd')
        elif p.get('voice_provider')=='aliyun':
            from aliyun_voice import model_id, workspace_id
            out['voice'].update(provider='aliyun', aliyun_model=model_id(p.get('aliyun_model')),
                                aliyun_workspace=workspace_id(p.get('aliyun_workspace') or
                                    cfg['connections'].get('aliyun',{}).get('workspace')))
        else:
            from volcengine_voice import MODEL_3_0, V3_TTS_ENDPOINT_TEMPLATE, person_model
            volc_model=person_model(p, cfg)
            out['voice']['volcengine_model']=volc_model
            if volc_model==MODEL_3_0:
                out['voice'].update(provider='volcengine', model=MODEL_3_0, resource_id=MODEL_3_0,
                                    endpoint=V3_TTS_ENDPOINT_TEMPLATE)
        if p.get('voice_dialect'):
            from voice_dialects import validate_dialect
            eff_provider=p.get('voice_provider') or 'volcengine'
            eff_model=(out['voice'].get('aliyun_model') if eff_provider=='aliyun'
                       else out['voice'].get('minimax_model') if eff_provider=='minimax'
                       else out['voice'].get('volcengine_model'))
            out['voice']['dialect']=validate_dialect(p.get('voice_dialect'), eff_provider, eff_model)
        out['avatar']['portrait']=str(asset_path(p.get('portrait')))
        if p.get('music_resource'):
            out.setdefault('music',{})['resource']=p['music_resource']
        if p.get('cover_template_id'):
            out.setdefault('cover',{})['template']=p['cover_template_id']
        if p.get('video_style_id'):
            out.setdefault('template',{})['id']=p['video_style_id']
        out['person']={'id':p['id'],'name':p['name'],'spokenName':p.get('spoken_name',p['name']),'connection':p['connection'],
            'socialMediaName':p.get('social_media_name'),'coverPortrait':str(asset_path(p['cover_portrait'])) if p.get('cover_portrait') else None,
            'coverTemplateId':p.get('cover_template_id'),'videoStyleId':p.get('video_style_id'),
            'closingHooks':copy.deepcopy(p.get('closing_hooks',{}))}
    out=merge(out,plan.get('settings',{}))
    from pronunciation import resolve_pronunciation_dict
    plan_voice_pron=((plan.get('settings') or {}).get('voice') or {}).get('pronunciation_dict')
    eff_pron=resolve_pronunciation_dict(cfg, p, extra=plan_voice_pron, skill_dir=SKILL)
    if eff_pron.get('tone'):
        out.setdefault('voice',{})['pronunciation_dict']=eff_pron
    for role,font in out.get('template',{}).get('overrides',{}).get('fonts',{}).items():
        if font.get('file'):font['file']=str(asset_path(font['file']))
    conn=cfg['connections'].get(out.get('person',{}).get('connection'),{})
    out['service']={k:copy.deepcopy(conn[k]) for k in ('provider','storage','tts','avatar') if k in conn}
    deploy_mode=os.environ.get('MONTAGE_WORKBENCH_MODE','local')
    out['service']['storage']=storage_settings(conn.get('storage'),deploy_mode=deploy_mode)
    # Cross-platform migration resilience: stale macOS absolute paths fall back cleanly on Linux/new hosts.
    render_cfg=out.setdefault('render',{})
    if render_cfg.get('cli_path') and not Path(str(render_cfg['cli_path'])).expanduser().is_file():
        render_cfg.pop('cli_path',None)
    res=host_resources()
    if not plan.get('settings',{}).get('render',{}).get('workers'):
        render_cfg['workers']=adaptive_render_workers(render_cfg.get('workers',4),res)
    align_cfg=out.setdefault('alignment',{})
    if not plan.get('settings',{}).get('alignment',{}).get('threads'):
        align_cfg['threads']=adaptive_alignment_threads(align_cfg.get('threads',6),res)
    for section,key in (('avatar','portrait'),('music','resource'),('typography','body_font'),('typography','reference_asset'),('cover','image'),('cover','font')):
        if section not in out:continue
        if out[section].get(key):out[section][key]=str(asset_path(out[section][key]))
    typo=out.get('typography',{})
    if typo.get('body_font') and not Path(typo['body_font']).is_file():
        typo['body_font']=str((SKILL/'assets/LXGWWenKai-Regular.ttf').resolve())
        typo['collection_index']=None
    if typo.get('reference_asset') and not Path(typo['reference_asset']).is_file():
        typo['reference_asset']=None
    if not str(out.get('cover',{}).get('header_text') or '').strip():
        out.setdefault('cover',{})['header_text']='养老院探访'
    return out
def runtime_files(base=SKILL, include_workbench=True):
    """Only production resources belong in a resumable task engine."""
    roots=['SKILL.md','README.md','preset.json','VERSION','release.json','LICENSE','THIRD_PARTY_NOTICES.md','agents','assets','modules','scripts','references']
    result=[]
    for name in roots:
        source=base/name
        for p in ([source] if source.is_file() else source.rglob('*') if source.is_dir() else []):
            rel=p.relative_to(base)
            if not p.is_file() or any(x in ('.git','__pycache__','.DS_Store') for x in rel.parts) or p.suffix=='.pyc':continue
            if not include_workbench and (rel.parts[:2]==('scripts','workbench') or rel.as_posix()=='scripts/workbench.py'):continue
            if rel.parts[0]=='scripts' and (p.name.startswith('test_') or p.name in ('install.py','regression.py')):continue
            result.append(p)
    return sorted(result)

def freeze(job):
    job=Path(job);bound=job/'runtime.json'
    if bound.exists():return read(bound)
    cfg=resolved(job);person_asset=cfg['avatar'].get('portrait')
    workbench = bool(os.environ.get('MONTAGE_WORKBENCH_DELIVERY'))
    if workbench:
        from shared_cache import SharedCache
        cache = SharedCache(root())
        def freeze_asset(source, target):
            cache.share_immutable(source,target,job,namespace='assets')
    else:
        freeze_asset = shutil.copy2
    if cfg.get('music',{}).get('enabled'):
        resource=cfg['music'].get('resource')
        if not resource or not Path(resource).is_file():raise ValueError('默认或指定配乐不存在，请恢复 skill 音乐资源或明确关闭配乐。')
        source=Path(resource);dest=job/'assets/music'/('source'+source.suffix.lower())
        dest.parent.mkdir(parents=True,exist_ok=True)
        if source.resolve()!=dest.resolve():freeze_asset(source,dest)
        cfg['music']['resource']=str(dest.resolve())
    if person_asset:
        dest=job/'assets/person'/Path(person_asset).name;dest.parent.mkdir(parents=True,exist_ok=True)
        if Path(person_asset).resolve()!=dest.resolve():freeze_asset(person_asset,dest)
        cfg['avatar']['portrait']=str(dest.resolve())
    cover_asset=cfg.get('person',{}).get('coverPortrait')
    if cover_asset:
        dest=job/'assets/person/cover-portrait.png';dest.parent.mkdir(parents=True,exist_ok=True)
        if Path(cover_asset).resolve()!=dest.resolve():freeze_asset(cover_asset,dest)
        cfg['person']['coverPortrait']=str(dest.resolve())
    if cfg.get('cover',{}).get('image'):
        source=Path(cfg['cover']['image']);dest=job/'assets/cover-input'/source.name;dest.parent.mkdir(parents=True,exist_ok=True)
        if source.resolve()!=dest.resolve():freeze_asset(source,dest)
        cfg['cover']['image']=str(dest.resolve())
    font_refs=[(cfg.get('typography',{}),'body_font','caption'),(cfg.get('cover',{}),'font','cover')]
    font_refs.extend((value,'file','template-'+role) for role,value in cfg.get('template',{}).get('overrides',{}).get('fonts',{}).items())
    for container,key,role in font_refs:
        if not container.get(key):continue
        source=Path(container[key]);dest=job/'assets/fonts'/('source-'+role+source.suffix)
        if not source.is_file():raise ValueError('配置字体缺失：'+str(source))
        dest.parent.mkdir(parents=True,exist_ok=True)
        if source.resolve()!=dest.resolve():
            from shared_cache import SharedCache
            SharedCache(root()).share_immutable(source,dest,owner=job)
        container[key]=str(dest.resolve())
    plan=read(job/'plan.json') if (job/'plan.json').exists() else {}
    if plan.get('closingHookSelection'):cfg['closingHookSelection']=copy.deepcopy(plan['closingHookSelection'])
    import style_registry as sr
    for sec, key, getter, kind in (('cover','template',sr.get_cover,'covers'),('template','id',sr.get_video,'videos')):
        sid=cfg.get(sec,{}).get(key)
        if sid:
            entry=getter(sid)
            if not entry.get('builtin'):
                src=sr.style_source_file(entry)
                if src and src.is_file():
                    dest=job/'assets/styles'/kind/src.name;dest.parent.mkdir(parents=True,exist_ok=True)
                    if src.resolve()!=dest.resolve():shutil.copy2(src,dest)
                cfg.setdefault(sec,{})['_frozenEntry']=sr.public_entry(entry)
    files=runtime_files(include_workbench=False)
    manifest={str(p.relative_to(SKILL)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}
    ident=hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest()[:20]
    engine=directory()/'engines'/ident
    if not engine.exists():
        from shared_cache import file_lock
        with file_lock(engine.with_suffix('.lock')):
            if not engine.exists():
                staging=engine.with_name(f'.{ident}.{uuid.uuid4().hex[:8]}.tmp')
                try:
                    staging.mkdir(parents=True)
                    for p in files:
                        relative = p.relative_to(SKILL)
                        dest=staging/relative
                        if workbench and relative.parts[0]=='assets':
                            cache.share_immutable(p,dest,engine,namespace='assets')
                        else:
                            dest.parent.mkdir(parents=True,exist_ok=True)
                            shutil.copy2(p,dest)
                    staging.replace(engine)
                finally:
                    if staging.exists():
                        shutil.rmtree(staging, ignore_errors=True)
    # A pluggable engine implements generate/resume/review and the bundled run.json contract.
    connection=load()['connections'].get(cfg.get('person',{}).get('connection'),{})
    adapters={}
    for kind,path in connection.get('adapters',{}).items():
        if kind not in ('speech','avatar'):raise ValueError('未知服务适配器类型')
        source=asset_path(path);target=job/'assets/adapters'/kind
        if not (source/'generate.py').is_file():raise ValueError('适配器缺少generate.py')
        shutil.copytree(source,target);adapters[kind]=str((target/'generate.py').resolve())
    data={'schema_version':1,'version':(SKILL/'VERSION').read_text(encoding='utf-8').strip(),'engine':str(engine),'project':str(root()),'settings':cfg,'adapters':adapters,'manifest':manifest}
    write(bound,data);return data
def engine_env(job, *, avatar_account_id=None):
    cfg=resolved(job);name=cfg.get('person',{}).get('connection');conn=load()['connections'].get(name,{})
    api,primary_ak,primary_sk=connection_keys(conn);env=os.environ.copy()
    requested_avatar_account=str(avatar_account_id or env.get('MONTAGE_AVATAR_ACCOUNT_ID') or '').strip()
    resolved_avatar_account,ak,sk=resolve_avatar_credentials(conn, requested_avatar_account or None)
    if cfg.get('voice',{}).get('provider')=='minimax':
        env['MINIMAX_TTS_API_KEY']=secret(load()['connections'].get('minimax',{}).get('speech_key'))
    if cfg.get('voice',{}).get('provider')=='aliyun':
        env['DASHSCOPE_API_KEY']=connection_keys(load()['connections'].get('aliyun',{}))[0]
    storage_cfg=conn.get('storage') or {}
    oss_ak=secret(storage_cfg.get('oss_access_key')) or os.environ.get('OSS_ACCESS_KEY_ID','')
    oss_sk=secret(storage_cfg.get('oss_secret_key')) or os.environ.get('OSS_ACCESS_KEY_SECRET','')
    # Explicit values prevent inherited keys from accidentally selecting another account.
    # TOS transfer always stays pinned to primary account credentials so secondary avatar
    # accounts can submit via pre-signed URLs without duplicating TOS buckets.
    env.update(
        MONTAGE_PROJECT_ROOT=str(root()),
        MONTAGE_AVATAR_CONFIG=str(job/'avatar-engine.json'),
        MONTAGE_AVATAR_ACCOUNT_ID=resolved_avatar_account,
        VOLCANO_TTS_API_KEY=api,
        VOLC_ACCESSKEY=ak,
        VOLC_SECRETKEY=sk,
        TOS_ACCESS_KEY_ID=primary_ak or ak,
        TOS_SECRET_ACCESS_KEY=primary_sk or sk,
        OSS_ACCESS_KEY_ID=oss_ak,
        OSS_ACCESS_KEY_SECRET=oss_sk,
        MONTAGE_MANAGED_CREDENTIALS='1',
    )
    return env
def render_env(job):
    env=os.environ.copy();mode=resolved(job).get('render',{}).get('browser_sandbox','inherit')
    if mode not in ('inherit','required','disabled'):raise ValueError('browser_sandbox 只接受 inherit/required/disabled。')
    if mode!='inherit':env['HYPERFRAMES_CHROME_SANDBOX']='1' if mode=='required' else '0'
    return env
def _whisper_cache_ready(cfg):
    align=merge(read(SKILL/'preset.json'),cfg.get('settings',{})).get('alignment',{})
    local_cache=align.get('local_cache')
    if local_cache and (Path.home()/local_cache).is_dir() and any((Path.home()/local_cache).iterdir()):
        return True
    hf_hub=Path(os.environ.get('HF_HOME', Path.home()/'.cache/huggingface'))/'hub'
    if hf_hub.is_dir():
        for p in hf_hub.glob('models--Systran--faster-whisper-*'):
            if p.is_dir() and any(p.rglob('model.bin')):
                return True
    return False
def _probe_chromium(cfg):
    render_cfg=merge(read(SKILL/'preset.json'),cfg.get('settings',{})).get('render',{})
    cli_path=render_cfg.get('cli_path')
    if cli_path and Path(str(cli_path)).is_file():
        cmd=['node',str(cli_path),'doctor']
    else:
        cmd=['npx','--yes','hyperframes@'+str(render_cfg.get('cli_version','0.9.44')),'doctor']
    try:
        r=subprocess.run(cmd,capture_output=True,text=True,timeout=45)
        return {'ok':r.returncode==0,'detail':(r.stdout or r.stderr)[-500:].strip()}
    except Exception as exc:
        return {'ok':False,'detail':str(exc)}
def doctor(check_browser=False):
    cfg=load();tools={k:bool(shutil.which(k)) for k in ('ffmpeg','ffprobe','node','npm','uv')};connections={}
    deploy_mode=os.environ.get('MONTAGE_WORKBENCH_MODE','local')
    for name,c in cfg['connections'].items():
        api,ak,sk=connection_keys(c)
        try:
            s=storage_settings(c.get('storage'),deploy_mode=deploy_mode)
            if s['provider']=='tmpfile':
                storage_ok=(deploy_mode!='server') or bool(s.get('tmpfile_risk_confirmed'))
            elif s['provider']=='oss':
                oss_ak=secret(c.get('storage',{}).get('oss_access_key')) or os.environ.get('OSS_ACCESS_KEY_ID','')
                oss_sk=secret(c.get('storage',{}).get('oss_secret_key')) or os.environ.get('OSS_ACCESS_KEY_SECRET','')
                storage_ok=bool(all(s.get(k) for k in ('bucket','region','endpoint')) and oss_ak and oss_sk)
            else:
                storage_ok=all(s.get(k) for k in ('bucket','region','endpoint'))
        except ValueError:storage_ok=False
        connections[name]={'speech_key':bool(api),'access_keys':bool(ak and sk),'storage':storage_ok}
    people=[]
    for p in cfg['people'].values():
        people.append({'id':p['id'],'name':p['name'],'portrait':bool(p.get('portrait') and asset_path(p['portrait']).is_file()),'voice':bool(p.get('speaker')),'connection':p['connection'],'status':p.get('status'),
            'socialMediaName':bool(p.get('social_media_name')),'personalHooks':len(p.get('closing_hooks',{}).get('library',{}))})
    effective_settings=merge(read(SKILL/'preset.json'),cfg.get('settings',{}))
    need_cover=effective_settings.get('cover',{}).get('enabled',False)
    usable=[p for p in people if p['portrait'] and p['voice'] and (not need_cover or p['socialMediaName']) and p['connection'] in connections and all(connections[p['connection']].values())]
    res=host_resources()
    usage=shutil.disk_usage(root())
    free_gb=round(usage.free/(1024**3),2)
    stale_paths=[]
    raw_settings=cfg.get('settings',{})
    for label,raw_path in (
        ('render.cli_path', raw_settings.get('render',{}).get('cli_path')),
        ('typography.body_font', raw_settings.get('typography',{}).get('body_font')),
        ('typography.reference_asset', raw_settings.get('typography',{}).get('reference_asset')),
        ('connections.main.access_keys.file', cfg.get('connections',{}).get('main',{}).get('access_keys',{}).get('file')),
    ):
        if raw_path and not str(raw_path).startswith('skill:'):
            resolved_p=asset_path(raw_path)
            if resolved_p and not resolved_p.is_file():
                stale_paths.append({'field':label,'path':str(raw_path)})
    warnings=[]
    if res.get('memoryGb') is not None and res['memoryGb'] < 12.0:
        warnings.append(f"当前宿主机内存 {res['memoryGb']} GB（生产推荐 8 核 16 GB；若使用 4 核 8 GB 请配置至少 4 GB swap，系统已自动将 render.workers 限流至 {adaptive_render_workers(effective_settings.get('render',{}).get('workers',4),res)}）")
    if free_gb < 10.0:
        warnings.append(f'项目所在磁盘剩余空间仅 {free_gb} GB（低于 10 GB 安全水位）')
    if not _whisper_cache_ready(cfg):
        warnings.append('尚未检测到本地 faster-whisper 模型缓存，国内云主机首跑建议设置 HF_ENDPOINT=https://hf-mirror.com 并预先下载模型')
    if stale_paths:
        warnings.append(f"project.json 中存在 {len(stale_paths)} 处本机不存在的路径引用（新任务将自动回退至内置默认值）")
    fonts_ready=(SKILL/'assets/LXGWWenKai-Regular.ttf').is_file() and (SKILL/'assets/NotoSansSC-Black.otf').is_file()
    env_info={
        **res,
        'recommendedWorkers':adaptive_render_workers(effective_settings.get('render',{}).get('workers',4),res),
        'recommendedAlignmentThreads':adaptive_alignment_threads(effective_settings.get('alignment',{}).get('threads',6),res),
        'diskFreeGb':free_gb,
        'lowDisk':free_gb < 10.0,
        'whisperCacheReady':_whisper_cache_ready(cfg),
        'fontsReady':fonts_ready,
        'browserSandbox':effective_settings.get('render',{}).get('browser_sandbox','inherit'),
        'stalePaths':stale_paths,
        'warnings':warnings,
    }
    if check_browser:
        env_info['chromium']=_probe_chromium(cfg)
    return {'project':str(root()),'tools':tools,'connections':connections,'people':people,'defaultPerson':cfg.get('default_person'),'environment':env_info,'ready':all(tools.values()) and fonts_ready and bool(usable),'remoteAuthVerified':False}
