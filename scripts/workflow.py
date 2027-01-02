"""Project-scoped orchestration. All media and timings are job data, not skill constants."""
from pathlib import Path
import copy,hashlib,json,math,os,re,shutil,subprocess,sys,uuid,zipfile
from narration_timing import MINUTE_TARGET, frame_duration, minute_tempo, within_target

SKILL=Path(__file__).resolve().parent.parent
ENGINE=SKILL/'modules/digital-human'
import project_config as pc
def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def write(p,value):
    p=Path(p);p.parent.mkdir(parents=True,exist_ok=True)
    tmp=p.with_name(p.name+'.'+uuid.uuid4().hex[:8]+'.tmp');tmp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n', encoding='utf-8');tmp.replace(p)
_SHA_CACHE = {}
_PROBE_CACHE = {}


def _stat_cache_key(p):
    rp = Path(p).resolve()
    st = rp.stat()
    return (str(rp), st.st_mtime_ns, st.st_size)


def sha(p):
    try:
        key = _stat_cache_key(p)
        cached = _SHA_CACHE.get(key)
        if cached is not None:
            return cached
    except OSError:
        key = None
    h = hashlib.sha256()
    with Path(p).open('rb') as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    value = h.hexdigest()
    if key is not None:
        if len(_SHA_CACHE) > 2048:
            _SHA_CACHE.clear()
        _SHA_CACHE[key] = value
    return value


def digest(value):return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
def project_root():return pc.root()
def run(args,cwd=None,check=True,binary=False,env=None,preexec_fn=None):
    kwargs = {'cwd': cwd, 'capture_output': True, 'text': not binary, 'encoding': None if binary else "utf-8", 'env': env}
    if preexec_fn is not None and os.name == 'posix':
        kwargs['preexec_fn'] = preexec_fn
    result=subprocess.run(list(map(str,args)),**kwargs)
    if check and result.returncode:raise RuntimeError(str(result.stderr)[-3500:]+'\n'+str(result.stdout)[-1500:])
    return result
def probe(path):
    try:
        key = _stat_cache_key(path)
        cached = _PROBE_CACHE.get(key)
        if cached is not None:
            return copy.deepcopy(cached)
    except OSError:
        key = None
    data = json.loads(run(['ffprobe','-v','error','-show_format','-show_streams','-of','json',path]).stdout)
    if key is not None:
        if len(_PROBE_CACHE) > 2048:
            _PROBE_CACHE.clear()
        _PROBE_CACHE[key] = copy.deepcopy(data)
    return data
def decoded_duration(path):
    return len(run(['ffmpeg','-v','error','-i',path,'-vn','-ac','1','-ar','24000','-f','s16le','-'],binary=True).stdout)/48000
def pcm_sha(path):return hashlib.sha256(run(['ffmpeg','-v','error','-i',path,'-vn','-ac','1','-ar','24000','-f','s16le','-'],binary=True).stdout).hexdigest()
def settings(job):
    cfg=pc.resolved(job)
    if cfg['video']!={'width':1080,'height':1920,'fps':30}:raise ValueError('This approved template is 1080x1920 at 30fps; another format requires adapting its composition first')
    ident=cfg.get('template',{}).get('id','fullscreen-orange')
    import style_registry as sr
    if not sr.video_exists(ident) and not cfg.get('template',{}).get('_frozenEntry'):raise ValueError(f'未知视频样式：{ident}；请在风格库中选择内置或本地扩展的视频样式。')
    for role,font in cfg.get('template',{}).get('overrides',{}).get('fonts',{}).items():
        if font.get('file') and not Path(font['file']).is_file():raise ValueError('Template font is missing; fix the project font reference before production: '+role)
    a=cfg['avatar']
    min_y,max_y=0,1920
    if a['width']<=0 or a['height']<=0 or a['x']<0 or a['x']+a['width']>1080 or a['bottom']>max_y or a['bottom']-a['height']<min_y:raise ValueError('Presenter must stay inside the real-footage region above captions')
    return cfg
def hyperframes_cli(job):
    cfg=settings(job);entry=cfg.get('render',{}).get('cli_path')
    if not entry:return ['npx','--yes','hyperframes@'+cfg['render']['cli_version']]
    entry=Path(entry).resolve()
    if not entry.is_file():raise ValueError('Configured HyperFrames CLI entry is missing')
    package=next((p/'package.json' for p in entry.parents if (p/'package.json').is_file() and read(p/'package.json').get('name')=='hyperframes'),None)
    if not package or read(package)['version']!=cfg['render']['cli_version']:raise ValueError('Configured HyperFrames CLI does not match the pinned version')
    return ['node',str(entry)]
def hyperframes(job,args,cwd=None,check=True):
    env = pc.render_env(job)
    if os.environ.get('MONTAGE_WORKBENCH_DELIVERY') and args[0] in ('check','snapshot','render'):
        cache = pc.directory()/'cache/proxy'/settings(job)['render']['cli_version']
        cache.mkdir(exist_ok=True,parents=True)
        local = job/'.transcode-cache'
        if not local.exists() and not local.is_symlink():
            try:
                local.symlink_to(cache,target_is_directory=True)
            except OSError:
                pass  # Windows permissions and volumes without symlinks use a video-local cache.
        env.setdefault('HYPERFRAMES_PROXY_CACHE_MAX_BYTES', str(512 * 1024**2))
    return run([*hyperframes_cli(job),*args],cwd=cwd or job,check=check,env=env)
def state(job,**fields):
    old=read(job/'state.json') if (job/'state.json').exists() else {}
    old.update(fields);write(job/'state.json',old);return old
def copy_asset(src,dst):
    src=Path(src).resolve();dst=Path(dst);dst.parent.mkdir(parents=True,exist_ok=True)
    if dst.exists():
        if sha(src)!=sha(dst):raise RuntimeError('Asset changed; use a new output directory: '+str(dst))
    elif src!=dst:
        shutil.copyfile(src,dst)
        if os.name!='nt':dst.chmod(0o644)
    return dst
def extract_text(path):
    path=Path(path);ext=path.suffix.lower()
    if ext in ('.txt','.md'):
        for enc in ('utf-8-sig','gb18030'):
            try:return path.read_text(encoding=enc)
            except UnicodeDecodeError:pass
        raise ValueError('Cannot decode '+str(path))
    if ext=='.docx':
        import xml.etree.ElementTree as ET
        with zipfile.ZipFile(path) as z:tree=ET.fromstring(z.read('word/document.xml'))
        ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        return '\n'.join(''.join(p.itertext()) for p in tree.findall('.//w:p',ns))
    if ext=='.pdf':
        if not shutil.which('pdftotext'):raise RuntimeError('PDF text extraction needs pdftotext; use the PDF skill to extract it.')
        text=run(['pdftotext','-layout',path,'-']).stdout
        if not text.strip():raise RuntimeError('Scanned PDF needs OCR before it can be a fact source: '+str(path))
        return text
    raise ValueError('Unsupported fact document: '+str(path))
def inventory(source,job):
    source=Path(source).resolve();job.mkdir(parents=True,exist_ok=True)
    if not source.is_dir():raise ValueError('Input must be one institution directory')
    if job==source or source in job.parents:raise ValueError('Output must be outside the input material directory')
    if (job/'inventory.json').exists() and Path(read(job/'inventory.json')['source'])!=source:raise ValueError('This job belongs to another input')
    from shared_cache import SharedCache
    cache=SharedCache(project_root());rows=[];blocked=[];hits=0
    def analyze(p):
        ext=p.suffix.lower()
        if ext in ('.txt','.md','.docx','.pdf'):return {'kind':'text','text':extract_text(p)}
        from media_normalize import probe_media_details
        m=probe(p)
        details=probe_media_details(p,m)
        return details
    analyzer_version='inventory-v3-'+sha(Path(__file__))
    for p in sorted(source.rglob('*')):
        if not p.is_file() or any(x.startswith('.') for x in p.relative_to(source).parts):continue
        if re.search(r'access.?key|secret|credential|凭据|密钥',p.name,re.I):continue
        if p.suffix.lower() not in ('.txt','.md','.docx','.pdf','.mp4','.mov','.m4v','.mkv','.avi','.webm','.jpg','.jpeg','.png','.webp','.heic','.heif'):continue
        try:details,hit,content_hash=cache.material(p,analyze,analyzer_version)
        except RuntimeError as e:blocked.append(str(e));continue
        rows.append({'path':str(p.relative_to(source)),'sha256':content_hash,'bytes':p.stat().st_size,**details});hits+=int(hit)
    write(job/'inventory.json',{'source':str(source),'files':rows,'blockedDocuments':blocked})
    (job/'source-text.txt').write_text('\n\n'.join('【'+r['path']+'】\n'+r['text'] for r in rows if r['kind']=='text'), encoding='utf-8')
    state(job,phase='inventoried',input=str(source),next='Read source-text and inspect media; author plan.json using references/plan-schema.md')
    return {'files':len(rows),'textDocuments':sum(r['kind']=='text' for r in rows),'blockedDocuments':blocked,'cacheHits':hits}

def integer_zh(n):
    chars='零一二三四五六七八九';n=int(n)
    if n==0:return chars[0]
    if n>=100000:return ''.join(chars[int(c)] for c in str(n))
    out='';zero=False
    for unit,name in ((10000,'万'),(1000,'千'),(100,'百'),(10,'十'),(1,'')):
        digit,n=divmod(n,unit)
        if digit:
            if zero:out+='零';zero=False
            out+=chars[digit]+name
        elif out and n:zero=True
    return out[1:] if out.startswith('一十') else out
_PAREN_RE=re.compile(r'（[^（）]*）|\([^()]*\)')
def strip_parenthetical(text):
    prev=None;out=str(text or '')
    while prev!=out:
        prev=out;out=_PAREN_RE.sub('',out)
    return out.translate(str.maketrans('','','（）()'))

def clean(text):
    from opencc import OpenCC
    return spoken_characters(OpenCC('t2s').convert(text))

def spoken_characters(text):
    text=strip_parenthetical(text).replace('〇','零')
    digits='零一二三四五六七八九'
    text=re.sub(r'\d{4}(?=年)',lambda m:''.join(digits[int(c)] for c in m[0]),text)
    text=re.sub(r'\d+\.\d+',lambda m:integer_zh(m[0].split('.')[0])+'点'+''.join(digits[int(c)] for c in m[0].split('.')[1]),text)
    text=re.sub(r'\d+',lambda m:integer_zh(m[0]),text)
    return ''.join(c.lower() for c in text if '\u3400'<=c<='\u9fff' or c.isascii() and c.isalpha())
def phonemes(text):
    from pypinyin import lazy_pinyin
    return lazy_pinyin(clean(text))
def word_letters(word,next_word=''):
    if re.search(r'\d{4}\s*$',word) and next_word.lstrip(' ,，、').startswith('年'):
        return clean(word+'年')[:-1]
    return clean(word)
def _validate_plan_typography(plan, cfg):
    """Pre-TTS validation of font availability and non-blocking normalization of chapter labels."""
    for i, s in enumerate(plan['sentences']):
        if 'label' not in s or s['label'] is None:
            continue
        if not isinstance(s['label'], str):
            s['label'] = str(s['label'])
        s['label'] = re.sub(r'[\r\n]+', ' ', s['label']).strip()
    import style_registry as sr
    template_id = cfg.get('template', {}).get('id', sr.DEFAULT_VIDEO_ID)
    if template_id == sr.DEFAULT_VIDEO_ID:
        body_override = cfg.get('typography', {}).get('body_font')
        if body_override and not Path(body_override).is_file():
            raise ValueError('Configured body font missing')

def validate_plan(job):
    plan=read(job/'plan.json');inv=read(job/'inventory.json');files={r['path']:r for r in inv['files']};facts={}
    inst=plan['institution']
    if not all(inst.get(k) for k in ('name','displayName','headline')):raise ValueError('Institution name, displayName and headline are required')
    for fact in plan['facts']:
        source=files.get(fact['source'])
        if not source or source['kind']!='text' or not fact['quote'].strip() or fact['quote'] not in source['text']:raise ValueError('Fact quotation is not in the input document: '+fact['id'])
        if fact['id'] in facts:raise ValueError('Duplicate fact id')
        facts[fact['id']]=fact
    if not plan['sentences']:raise ValueError('Narration cannot be empty')
    closing=settings(job).get('closing_hook',{})
    if closing.get('enabled') and plan['sentences'][-1].get('kind')!='cta':
        raise ValueError('结尾需要独立 kind=cta 的引导句及真实视频镜头；本次明确不需要时设置 closing_hook.enabled=false')
    if closing.get('enabled'):
        import people
        selection=people.closing_hook(plan,settings(job));last=plan['sentences'][-1]
        previous=plan.get('closingHookSelection',{})
        if previous.get('text')==selection['text'] and previous.get('person_id')==selection['person_id'] and not plan.get('settings',{}).get('closing_hook',{}).get('hook_id'):
            selection=previous
        if last.get('text')!=selection['text']:
            last['text']=selection['text'];last.pop('captions',None)
        plan['closingHookSelection']=selection
    cfg=settings(job)
    if cfg.get('cover',{}).get('enabled'):
        from cover import validate_content
        validate_content(plan,cfg,inv)
    if cfg.get('delivery',{}).get('enabled'):
        from delivery import validate_publication
        validate_publication(plan.get('publication',{}))
    for i,s in enumerate(plan['sentences']):
        if not clean(s['text']):raise ValueError('Empty sentence')
        kind=s.get('kind','fact')
        if kind not in ('fact','hook','cta'):raise ValueError('Sentence kind must be fact, hook or cta')
        if kind=='cta' and i!=len(plan['sentences'])-1:raise ValueError('CTA must be the final sentence')
        if kind=='fact' and not s.get('factIds'):raise ValueError('Every factual sentence needs source references')
        if any(x not in facts for x in s.get('factIds',[])):raise ValueError('Unknown fact reference')
        if not s.get('shots'):raise ValueError('Every sentence needs shots')
        for shot in s['shots']:
            row=files.get(shot['path'])
            if not row or row['kind'] not in ('image','video'):raise ValueError('Shot is not an input visual: '+shot['path'])
            if i==0 and row['kind']!='video':raise ValueError('Opening shots must be real video')
            if kind=='cta' and row['kind']!='video':raise ValueError('Closing hook must continue real moving footage')
            if shot.get('sourceStart',0)<0 or shot.get('weight',1)<=0:raise ValueError('Invalid shot start or weight')
        if 'subtitleText' in s and s['subtitleText'] is not None:
            if not isinstance(s['subtitleText'],str) or not clean(s['subtitleText']):raise ValueError('Subtitle text cannot be empty')
            dialect_code=str(cfg.get('voice',{}).get('dialect') or '').strip().lower()
            if dialect_code:
                is_locked_cta=i==len(plan['sentences'])-1 and kind=='cta' and bool(plan.get('closingHookSelection'))
                if is_locked_cta:
                    n_spk=len(clean(s['text']));n_sub=len(clean(s['subtitleText']))
                    if n_spk>=10 and n_sub<n_spk*0.72:
                        raise ValueError(f'sentences[{i}].subtitleText 不合格：标准普通话字幕字数（{n_sub} 字）明显少于原口播（{n_spk} 字），存在漏句导致字幕断档风险；请补全整句普通话字幕。')
                else:
                    from voice_dialects import mandarin_subtitle_issue
                    sub_err=mandarin_subtitle_issue(s['subtitleText'],s['text'],dialect_code)
                    if sub_err:raise ValueError(f'sentences[{i}].subtitleText 不合格：{sub_err}')
        expected_caption_clean=clean(s['subtitleText']) if s.get('subtitleText') else clean(s['text'])
        if s.get('captions') and ''.join(clean(c['text']) for c in s['captions'])!=expected_caption_clean:raise ValueError('Captions must cover the complete original sentence')
        for c in s.get('captions',[]):
            if clean(''.join(c['lines']))!=clean(c['text']) or not 1<=len(c['lines'])<=2:raise ValueError('Caption lines must preserve wording and use 1–2 lines')
    _validate_plan_typography(plan,cfg)
    # Quotations prove provenance, not the truth of an arbitrary paraphrase; SKILL.md requires semantic source review.
    (job/'narration.txt').write_text('\n'.join(strip_parenthetical(s['text']) for s in plan['sentences'])+'\n', encoding='utf-8')
    write(job/'plan.json',plan)
    from content_review import audit
    audit(job)
    return plan,files

def engine_env(job):return pc.engine_env(job)
def engine(job,args,service='speech'):
    runtime=read(job/'runtime.json') if (job/'runtime.json').exists() else {}
    script=runtime.get('adapters',{}).get(service,str(ENGINE/'scripts/generate.py'))
    from runtime_env import python_command
    cmd=python_command(script,*args,project_root=project_root())
    return run(cmd,env=engine_env(job),check=False)
def setup(job,install=False):
    job.mkdir(parents=True,exist_ok=True);settings(job);pc.freeze(job)
    cfg=settings(job);template=SKILL/'assets/render-project'
    if (job/'orange-font-match.json').is_file():
        matches=read(job/'orange-font-match.json');matches[0].update(file=cfg['typography'].get('body_font') or str(SKILL/'assets/LXGWWenKai-Regular.ttf'),index=cfg['typography'].get('collection_index'))
        write(job/'orange-font-match.json',matches)
    for name in ('package.json','package-lock.json','hyperframes.json'):copy_asset(template/name,job/name)
    (job/'assets/fonts').mkdir(parents=True,exist_ok=True);(job/'assets/reference').mkdir(exist_ok=True)
    copy_asset(SKILL/'assets/gsap.min.js',job/'assets/gsap.min.js')
    if os.environ.get('MONTAGE_WORKBENCH_DELIVERY'):
        from shared_cache import SharedCache
        cache=SharedCache(project_root())
        cache.share_immutable(SKILL/'assets/NotoSansSC-Black.otf',job/'assets/fonts/NotoSansSC-Black.otf',job,namespace='assets')
        if cfg['typography'].get('reference_asset'):
            cache.share_immutable(cfg['typography']['reference_asset'],job/'assets/reference/orange-ui-target.png',job,namespace='assets')
    else:
        copy_asset(SKILL/'assets/NotoSansSC-Black.otf',job/'assets/fonts/NotoSansSC-Black.otf')
        if cfg['typography'].get('reference_asset'):copy_asset(cfg['typography']['reference_asset'],job/'assets/reference/orange-ui-target.png')
    e=read(ENGINE/'config.json');e['tts'].update({k:cfg['voice'][k] for k in ('speaker','resource_id','model','speech_rate')})
    if cfg['avatar'].get('portrait'):e['image']=str(Path(cfg['avatar']['portrait']).resolve())
    else:e['image']=''
    if cfg['voice'].get('custom_speaker_id'):e['tts']['custom_speaker_id']=cfg['voice']['custom_speaker_id']
    connection=cfg.get('service',{})
    e['storage']=pc.storage_settings(connection.get('storage',{}))
    e['tts'].update({k:v for k,v in connection.get('tts',{}).items() if k in ('endpoint','resource_id','model','sample_rate','bit_rate')})
    if cfg['voice'].get('provider')=='minimax':
        e['tts'].update(provider='minimax', model=cfg['voice']['minimax_model'], sample_rate=32000)
    elif cfg['voice'].get('provider')=='aliyun':
        e['tts'].update(provider='aliyun', model=cfg['voice']['aliyun_model'],
                        workspace=cfg['voice']['aliyun_workspace'], sample_rate=24000)
    elif cfg['voice'].get('volcengine_model')=='doubao-seed-tts-3.0':
        from volcengine_voice import MODEL_3_0, V3_TTS_ENDPOINT_TEMPLATE
        e['tts'].update(provider='volcengine', volcengine_model=MODEL_3_0, model=MODEL_3_0,
                        resource_id=MODEL_3_0, endpoint=V3_TTS_ENDPOINT_TEMPLATE,
                        sample_rate=24000, bit_rate=160000)
    if cfg['voice'].get('dialect'):
        e['tts']['dialect']=cfg['voice']['dialect']
    e['avatar'].update(connection.get('avatar',{}))
    if cfg['avatar'].get('prompt'):e['avatar']['prompt']=cfg['avatar']['prompt']
    if cfg['voice'].get('pronunciation_dict'):
        from pronunciation import merge_pronunciation_dicts
        e['tts']['pronunciation_dict']=merge_pronunciation_dicts(e['tts'].get('pronunciation_dict'),cfg['voice'].get('pronunciation_dict'))
    write(job/'avatar-engine.json',e)
    write(job/'meta.json',{'id':job.name,'name':job.name})
    if install:
        from shared_cache import install_dependencies
        install_dependencies(project_root(),job,template,run)
    return {'project':str(job),'dependenciesInstalled':install}

def institution_asr_hint(plan):
    name=plan.get('institution',{}).get('name','')
    return '机构专名：'+name.translate(str.maketrans('','','（）()')) if name else ''


class SpeechAlignmentError(RuntimeError):
    pass


_NON_NUMERIC_YI_RE = re.compile(
    r'(?<![0-9零一二两三四五六七八九十百千万亿])一(?:下|起|样|直|般|定|些|边|齐|阵|啲|点|个|间|位|条|句|站|旁|侧|角|块|会|会儿|旦|经|向|贯|致|律|并|同|概|味|心|手|口|眼|步|声|把|片|套|份|种|类|项|处|家)'
)

_NON_NUMERIC_SHIFEN_RE = re.compile(
    r'(?<![0-9零一二两三四五六七八九十百千万亿])十分(?![0-9零一二两三四五六七八九十百千万亿钟])'
)

# Mutually disjoint 0-9 / unit phoneme sets covering Mandarin homophones (e.g. '五'->'物' wu)
# and systematic dialect shifts (e.g. Changsha/Chongqing '二十四'->'饿死四' e-si-si, '六'->lu/lou, '百'->bo/bei).
_DIALECT_NUMERAL_PHONEMES = {
    '零': frozenset({'ling', 'lin', 'ning', 'nin'}),
    '一': frozenset({'yi', 'yao'}),
    '二': frozenset({'er', 'e', 'liang', 'lian', 'nian'}),
    '两': frozenset({'liang', 'lian', 'nian', 'er', 'e'}),
    '三': frozenset({'san', 'shan', 'sang'}),
    '四': frozenset({'si', 'sei'}),
    '五': frozenset({'wu', 'ngu', 'ng'}),
    '六': frozenset({'liu', 'lu', 'lou'}),
    '七': frozenset({'qi', 'ci'}),
    '八': frozenset({'ba'}),
    '九': frozenset({'jiu', 'gou'}),
    '十': frozenset({'shi', 'si', 'se'}),
    '百': frozenset({'bai', 'bo', 'bei', 'be'}),
    '千': frozenset({'qian', 'qin'}),
    '万': frozenset({'wan', 'man'}),
    '亿': frozenset({'yi'}),
    '点': frozenset({'dian'}),
}
_NUMERAL_CHARS = frozenset(_DIALECT_NUMERAL_PHONEMES.keys())


def _strip_thousand_commas(text):
    s = str(text or '')
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r'(?<=\d),(?=\d{3}(?!\d))', '', s)
    return s


def _extract_numeral_tokens(raw_text):
    """Extract normalized numeral tokens while ignoring colloquial non-quantitative '一X' idioms."""
    raw = _strip_thousand_commas(strip_parenthetical(raw_text or '')).replace('〇', '零')
    arabic_re = re.compile(r'\d{4}(?=年)|\d+\.\d+|\d+')
    # 1) Explicit Arabic numbers converted to spoken Chinese numerals.
    arabic_spoken = []
    for m in arabic_re.finditer(raw):
        tok = m.group(0)
        if re.fullmatch(r'\d{4}', tok) and raw[m.end():m.end() + 1] == '年':
            spoken = spoken_characters(tok + '年')[:-1]
        else:
            spoken = spoken_characters(tok)
        if spoken:
            arabic_spoken.append(spoken.replace('两', '二'))
    # 2) Expand Arabic digits into spoken Chinese first so '1个' and '一个' normalize identically.
    def _expand_arabic(m):
        tok = m.group(0)
        if re.fullmatch(r'\d{4}', tok) and raw[m.end():m.end() + 1] == '年':
            return spoken_characters(tok + '年')[:-1]
        return spoken_characters(tok)
    expanded = arabic_re.sub(_expand_arabic, raw)
    # Collect unmasked stream for explicit Arabic verification.
    raw_all_nums = []
    for m in re.finditer(r'[零一二两三四五六七八九十百千万亿点]+', expanded):
        piece = m.group(0).replace('两', '二').strip('点')
        if piece:
            raw_all_nums.append(piece)
    # 3) Mask colloquial non-quantitative '一X' and '十分' (meaning 'very') for strict numeral stream comparison.
    masked = _NON_NUMERIC_YI_RE.sub(' ', expanded)
    masked = _NON_NUMERIC_SHIFEN_RE.sub(' ', masked)
    tokens = []
    for m in re.finditer(r'[零一二两三四五六七八九十百千万亿点]+', masked):
        piece = m.group(0).replace('两', '二').strip('点')
        if not piece:
            continue
        tokens.append(piece)
    return arabic_spoken, tokens, raw_all_nums


def _expected_numeral_spans(raw_text):
    """Locate quantitative numeral tokens and their exact [start, end) character ranges in clean(raw_text)."""
    from opencc import OpenCC
    s = strip_parenthetical(OpenCC('t2s').convert(raw_text or '')).replace('〇', '零')
    digits = '零一二三四五六七八九'
    flags = [False] * len(s)

    def _apply(pattern, repl_fn):
        nonlocal s, flags
        out_chars, out_flags = [], []
        pos = 0
        for m in re.finditer(pattern, s):
            out_chars.append(s[pos:m.start()])
            out_flags.extend(flags[pos:m.start()])
            rep = repl_fn(m)
            out_chars.append(rep)
            out_flags.extend([True] * len(rep))
            pos = m.end()
        out_chars.append(s[pos:])
        out_flags.extend(flags[pos:])
        s = ''.join(out_chars)
        flags = out_flags

    _apply(r'\d{4}(?=年)', lambda m: ''.join(digits[int(c)] for c in m[0]))
    _apply(r'\d+\.\d+', lambda m: integer_zh(m[0].split('.')[0]) + '点' + ''.join(digits[int(c)] for c in m[0].split('.')[1]))
    _apply(r'\d+', lambda m: integer_zh(m[0]))

    masked = [False] * len(s)
    for pat in (_NON_NUMERIC_YI_RE, _NON_NUMERIC_SHIFEN_RE):
        for m in pat.finditer(s):
            if not any(flags[m.start():m.end()]):
                for idx in range(m.start(), m.end()):
                    masked[idx] = True

    clean_pos = []
    cur = 0
    for ch in s:
        if '\u3400' <= ch <= '\u9fff' or (ch.isascii() and ch.isalpha()):
            clean_pos.append(cur)
            cur += 1
        else:
            clean_pos.append(None)

    spans = []
    i, n = 0, len(s)
    while i < n:
        if s[i] in _NUMERAL_CHARS and not masked[i]:
            b_start = i
            while i < n and s[i] in _NUMERAL_CHARS and not masked[i]:
                i += 1
            b_end = i
            while b_start < b_end and s[b_start] == '点':
                b_start += 1
            while b_end > b_start and s[b_end - 1] == '点':
                b_end -= 1
            if b_start < b_end:
                c_start = clean_pos[b_start]
                c_end = clean_pos[b_end - 1] + 1
                raw_piece = s[b_start:b_end]
                spans.append((c_start, c_end, raw_piece, raw_piece.replace('两', '二')))
        else:
            i += 1
    return spans


def _slice_matches_numeral(raw_piece, act_sub_keys):
    if len(act_sub_keys) != len(raw_piece):
        return False
    for ch, ph in zip(raw_piece, act_sub_keys):
        allowed = _DIALECT_NUMERAL_PHONEMES.get(ch)
        if not allowed or ph not in allowed:
            return False
    return True


def _verify_dialect_numeral_span(c_start, c_end, raw_piece, norm_piece, act_clean, act_keys, opcodes):
    """Verify one expected numeral span at its aligned position in recognized speech."""
    exp_len = c_end - c_start
    left_ins, right_ins = [], []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == 'insert':
            ins_txt = act_clean[j1:j2]
            if i1 == c_start and any(ch in _NUMERAL_CHARS and ch != '点' for ch in ins_txt):
                left_ins.extend(range(j1, j2))
            elif i1 == c_end and any(ch in _NUMERAL_CHARS and ch != '点' for ch in ins_txt):
                right_ins.extend(range(j1, j2))

    single_unequal = None
    act_indices = []
    has_delete = False
    left_expanded_end = None
    right_expanded_start = None
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == 'insert':
            continue
        if tag == 'replace' and (j2 - j1) > (i2 - i1):
            if i2 == c_start:
                left_expanded_end = j2
            if i1 == c_end:
                right_expanded_start = j1
        ov1, ov2 = max(c_start, i1), min(c_end, i2)
        if ov2 <= ov1:
            continue
        if tag == 'delete':
            has_delete = True
            continue
        ne, na = i2 - i1, j2 - j1
        if tag == 'equal' or ne == na:
            s_j = j1 + (ov1 - i1)
            e_j = j1 + (ov2 - i1)
            act_indices.extend(range(s_j, e_j))
        else:
            left_pad = ov1 - i1
            right_pad = i2 - ov2
            s_j = min(j2, j1 + left_pad)
            e_j = max(s_j, j2 - right_pad)
            act_indices.extend(range(s_j, e_j))
            if i1 <= c_start and c_end <= i2 and (left_pad > 0 or right_pad > 0):
                single_unequal = (j1, j2, s_j)

    if not left_ins and left_expanded_end is not None and left_expanded_end > 0:
        prev_ch = act_clean[left_expanded_end - 1]
        if prev_ch in _NUMERAL_CHARS and prev_ch != '点':
            left_ins.append(left_expanded_end - 1)
    if not right_ins and right_expanded_start is not None and right_expanded_start < len(act_clean):
        next_ch = act_clean[right_expanded_start]
        if next_ch in _NUMERAL_CHARS and next_ch != '点':
            right_ins.append(right_expanded_start)

    full_idx = left_ins + act_indices + right_ins
    matched = (not has_delete) and _slice_matches_numeral(raw_piece, [act_keys[j] for j in full_idx])
    if not matched and not left_ins and not right_ins and not has_delete and single_unequal is not None:
        j1, j2, base_s = single_unequal
        for delta in (-1, 1):
            cand_s = base_s + delta
            cand_e = cand_s + exp_len
            if j1 <= cand_s and cand_e <= j2:
                left_adj_num = cand_s > j1 and act_clean[cand_s - 1] in _NUMERAL_CHARS and act_clean[cand_s - 1] != '点'
                right_adj_num = cand_e < j2 and act_clean[cand_e] in _NUMERAL_CHARS and act_clean[cand_e] != '点'
                if not left_adj_num and not right_adj_num and _slice_matches_numeral(raw_piece, act_keys[cand_s:cand_e]):
                    full_idx = list(range(cand_s, cand_e))
                    matched = True
                    break

    slice_str = ''.join(act_clean[j] for j in full_idx)
    slice_phs = [act_keys[j] for j in full_idx]
    if matched:
        return True, norm_piece, {
            'expected': norm_piece,
            'recognizedSlice': slice_str,
            'phonemes': slice_phs,
            'passed': True,
        }
    num_sub = ''.join(ch for ch in slice_str if ch in _NUMERAL_CHARS).replace('两', '二').strip('点')
    bad_tok = num_sub if num_sub and num_sub != norm_piece else (slice_str or '∅')
    return False, bad_tok, {
        'expected': norm_piece,
        'recognizedSlice': slice_str,
        'phonemes': slice_phs,
        'passed': False,
    }


def _dialect_sentence_spans(raw_text):
    lines = [line.strip() for line in re.split(r'[\r\n]+', raw_text or '') if clean(line)]
    if len(lines) <= 1:
        lines = [part.strip() for part in re.split(r'(?<=[。！？!?])', raw_text or '') if clean(part)]
    spans = []
    cursor = 0
    for line in lines:
        n = len(clean(line))
        if n > 0:
            spans.append((cursor, cursor + n, line))
            cursor += n
    return spans


def evaluate_dialect_alignment(text, recognized, dialect):
    """Low-interrupt dialect alignment gate: hard-block only severe skips/truncation/off-script; soft-warn on numeral or accent ASR uncertainty."""
    import difflib
    from alignment import _per_char_phonemes

    exp_clean = clean(text)
    act_clean = clean(recognized)
    len_exp = len(exp_clean)
    len_act = len(act_clean)
    if not len_exp or not len_act:
        return False, {'passed': False, 'reason': 'empty_text_or_recognition', 'warnings': [], 'hasReviewWarnings': False}

    # 1) Phoneme skeleton alignment (no Cantonese-Mandarin synonym dictionary required).
    exp_keys = _per_char_phonemes(exp_clean, phonemes)
    act_keys = _per_char_phonemes(act_clean, phonemes)
    sm = difflib.SequenceMatcher(None, exp_keys, act_keys, autojunk=False)
    similarity = sm.ratio()
    hard_min_similarity = 0.35 if dialect == 'yue' else 0.45
    soft_min_similarity = 0.55 if dialect == 'yue' else 0.70
    hard_similarity_ok = similarity >= hard_min_similarity
    soft_similarity_ok = similarity >= soft_min_similarity
    opcodes = sm.get_opcodes()

    # 2) Position-anchored dialect numeral check (soft review warning on mismatch so dialect ASR quirks never stall production).
    num_spans = _expected_numeral_spans(text)
    exp_nums = []
    act_nums = []
    numeral_details = []
    numerals_ok = True
    for c_start, c_end, raw_piece, norm_piece in num_spans:
        exp_nums.append(norm_piece)
        ok_span, act_tok, detail = _verify_dialect_numeral_span(
            c_start, c_end, raw_piece, norm_piece, act_clean, act_keys, opcodes
        )
        act_nums.append(act_tok)
        numeral_details.append(detail)
        if not ok_span:
            numerals_ok = False
    arabic_ok = numerals_ok

    # 3) Overall character length coverage ratio (hard gate against missing or duplicated chunks).
    length_ratio = len_act / len_exp
    if len_exp < 20:
        len_tol = max(4, round(len_exp * 0.25))
        length_ok = abs(len_act - len_exp) <= len_tol
    else:
        length_ok = 0.80 <= length_ratio <= 1.20

    # 4) Anti-skip / anti-truncation: max dropped span & per-sentence coverage.
    max_drop_allowed = 8 if dialect == 'yue' else 6
    max_drop_observed = 0
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == 'delete':
            max_drop_observed = max(max_drop_observed, i2 - i1)
        elif tag == 'replace':
            net_drop = (i2 - i1) - (j2 - j1)
            if net_drop > 0:
                max_drop_observed = max(max_drop_observed, net_drop)
    drop_ok = max_drop_observed <= max_drop_allowed

    # Per-sentence coverage mapped through opcodes (catches any skipped/truncated sentence).
    spans = _dialect_sentence_spans(text)
    sentence_reports = []
    sentences_ok = True
    for s_start, s_end, s_text in spans:
        s_len = s_end - s_start
        mapped_act = 0.0
        matched_eq = 0
        for tag, i1, i2, j1, j2 in opcodes:
            if tag == 'insert':
                continue
            ov_start = max(s_start, i1)
            ov_end = min(s_end, i2)
            if ov_end <= ov_start:
                continue
            ov = ov_end - ov_start
            if tag == 'equal':
                mapped_act += ov
                matched_eq += ov
            elif tag == 'replace' and i2 > i1:
                mapped_act += (j2 - j1) * (ov / (i2 - i1))
        if s_len >= 6:
            min_expected = max(3, int(s_len * 0.50))
            ok_sent = mapped_act >= min_expected
        elif s_len >= 4:
            min_expected = max(2, int(s_len * 0.50))
            ok_sent = mapped_act >= min_expected
        else:
            min_expected = max(1, s_len - 1)
            ok_sent = mapped_act >= min_expected
        if not ok_sent:
            sentences_ok = False
        sentence_reports.append({
            'expectedLen': s_len,
            'mappedActualLen': round(mapped_act, 2),
            'matchedPhonemes': matched_eq,
            'passed': ok_sent,
            'text': s_text[:40],
        })

    # Hard pass requires only structural integrity (no skipped sentences, no severe truncation, no off-script audio).
    passed = bool(length_ok and hard_similarity_ok and drop_ok and sentences_ok)
    reasons = []
    if not length_ok:
        reasons.append(f'length_ratio_out_of_range({length_ratio:.3f})')
    if not hard_similarity_ok:
        reasons.append(f'phoneme_similarity_severely_low({similarity:.3f}<{hard_min_similarity})')
    if not drop_ok:
        reasons.append(f'dropped_span_too_long({max_drop_observed}>{max_drop_allowed})')
    if not sentences_ok:
        reasons.append('sentence_coverage_failed')

    warnings = []
    if not numerals_ok:
        bad_items = [
            f'原文「{d["expected"]}」识别为「{d["recognizedSlice"] or "空"}」'
            for d in numeral_details if not d.get('passed')
        ]
        summary = '、'.join(bad_items[:4]) + (' 等' if len(bad_items) > 4 else '')
        warnings.append(
            f'方言配音数字听写存在疑似差异（{summary}），已按少打断模式自动放行，请在预览成片时重点听审核对。'
        )
    if hard_similarity_ok and not soft_similarity_ok:
        warnings.append(
            f'方言口音较重导致语音识别相似度偏低（{round(similarity * 100)}%），未检测到漏句已自动放行，请在预览成片时抽听确认。'
        )

    report = {
        'dialect': dialect,
        'mode': 'dialect-low-interrupt',
        'passed': passed,
        'reasons': reasons,
        'warnings': warnings,
        'hasReviewWarnings': bool(warnings),
        'expectedLength': len_exp,
        'actualLength': len_act,
        'lengthRatio': round(length_ratio, 4),
        'phonemeSimilarity': round(similarity, 4),
        'minPhonemeSimilarity': hard_min_similarity,
        'softMinPhonemeSimilarity': soft_min_similarity,
        'expectedNumerals': exp_nums,
        'actualNumerals': act_nums,
        'numeralDetails': numeral_details,
        'numeralsPassed': bool(numerals_ok and arabic_ok),
        'maxDroppedSpan': max_drop_observed,
        'maxDroppedAllowed': max_drop_allowed,
        'sentencesPassed': sentences_ok,
        'sentences': sentence_reports,
    }
    return passed, report


from alignment import (
    fuzzy_phonetic_skeleton as _fuzzy_phonetic_skeleton,
    fuzzy_syllable_match as _fuzzy_syllable_match,
    is_real_numeric_context as _is_real_numeric_context,
)


def _is_fuzzy_phonetic_diff(diff_item, normalized_text):
    if diff_item.get('op') != 'replace':
        return False, []
    exp_list = diff_item.get('expected') or []
    act_list = diff_item.get('recognized') or []
    if not exp_list or len(exp_list) != len(act_list):
        return False, []
    rng = diff_item.get('expectedRange') or [0, 0]
    start, end = int(rng[0]), int(rng[1])
    if start < 0 or end > len(normalized_text) or (end - start) != len(exp_list):
        return False, []
    numeral_flags = []
    for offset, (ep, ap) in enumerate(zip(exp_list, act_list)):
        idx = start + offset
        ch = normalized_text[idx]
        matched, is_num_fuzzy = _fuzzy_syllable_match(ch, ep, ap)
        if not matched:
            return False, []
        if is_num_fuzzy and _is_real_numeric_context(normalized_text, idx):
            numeral_flags.append({'index': idx, 'expectedChar': ch, 'expectedSyllable': ep, 'recognizedSyllable': ap})
    return True, numeral_flags


def _split_hard_and_fuzzy_diffs(diff_list, normalized_text, expected_len):
    if not diff_list:
        return [], []
    # Support mixed Chinese + English text where len(normalized_text) may differ from len(phonemes(text)).
    aligned_len_ok = (len(normalized_text) == expected_len)
    hard, fuzzy = [], []
    fuzzy_chars = 0
    for d in diff_list:
        if aligned_len_ok:
            ok, numeral_flags = _is_fuzzy_phonetic_diff(d, normalized_text)
        else:
            exp_list = d.get('expected') or []
            act_list = d.get('recognized') or []
            ok = (
                d.get('op') == 'replace'
                and bool(exp_list)
                and len(exp_list) == len(act_list)
                and all(_fuzzy_syllable_match('', ep, ap)[0] for ep, ap in zip(exp_list, act_list))
            )
            numeral_flags = []
        if ok:
            item = {**d, 'numeralFuzzy': numeral_flags} if numeral_flags else d
            fuzzy.append(item)
            fuzzy_chars += len(d.get('expected') or [])
        else:
            hard.append(d)
    return hard, fuzzy


def evaluate_mandarin_alignment(text, recognized, hard_diff, fuzzy_tolerated):
    """Low-interrupt Mandarin speech QA: hard-block only empty/truncated/skipped/off-script accidents;
    tolerate minor ASR glitches, homophones, front/back nasals and mixed English with soft review warnings."""
    import difflib
    from alignment import _per_char_phonemes

    exp_clean = clean(text)
    act_clean = clean(recognized)
    len_exp = len(exp_clean)
    len_act = len(act_clean)
    if not len_exp or not len_act:
        return False, {
            'mode': 'mandarin-low-interrupt',
            'passed': False,
            'reasons': ['empty_text_or_recognition'],
            'warnings': [],
            'expectedLength': len_exp,
            'actualLength': len_act,
        }

    exp_keys = _per_char_phonemes(exp_clean, phonemes)
    act_keys = _per_char_phonemes(act_clean, phonemes)
    exp_skel = [_fuzzy_phonetic_skeleton(k) for k in exp_keys]
    act_skel = [_fuzzy_phonetic_skeleton(k) for k in act_keys]
    sm = difflib.SequenceMatcher(None, exp_skel, act_skel, autojunk=False)
    similarity = sm.ratio()
    opcodes = sm.get_opcodes()

    # 1) Overall length coverage (catches truncated or duplicated TTS output)
    length_ratio = len_act / len_exp
    if len_exp < 20:
        len_tol = max(4, round(len_exp * 0.25))
        length_ok = abs(len_act - len_exp) <= len_tol
    else:
        length_ok = 0.80 <= length_ratio <= 1.20

    # 2) Anti-skip / anti-truncation: continuous dropped span (>=8 chars blocked) & per-sentence coverage
    max_drop_allowed = 7
    max_drop_observed = 0
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == 'delete':
            max_drop_observed = max(max_drop_observed, i2 - i1)
        elif tag == 'replace':
            net_drop = (i2 - i1) - (j2 - j1)
            if net_drop > 0:
                max_drop_observed = max(max_drop_observed, net_drop)
    drop_ok = max_drop_observed <= max_drop_allowed

    spans = _dialect_sentence_spans(text)
    sentences_ok = True
    sentence_reports = []
    for s_start, s_end, s_text in spans:
        s_len = s_end - s_start
        mapped_act = 0.0
        for tag, i1, i2, j1, j2 in opcodes:
            if tag == 'insert':
                continue
            ov_start = max(s_start, i1)
            ov_end = min(s_end, i2)
            if ov_end <= ov_start:
                continue
            ov = ov_end - ov_start
            if tag == 'equal':
                mapped_act += ov
            elif tag == 'replace' and i2 > i1:
                mapped_act += (j2 - j1) * (ov / (i2 - i1))
        if s_len >= 8:
            min_expected = max(4, int(s_len * 0.50))
            sent_ok = mapped_act >= min_expected
        else:
            sent_ok = True
        if not sent_ok:
            sentences_ok = False
        sentence_reports.append({
            'text': s_text[:36],
            'expectedChars': s_len,
            'mappedChars': round(mapped_act, 1),
            'passed': sent_ok,
        })

    # 3) Anti-off-script / garbled audio floor
    min_similarity = 0.70 if len_exp >= 12 else 0.55
    similarity_ok = similarity >= min_similarity

    reasons = []
    if not length_ok:
        reasons.append(f'length_ratio_out_of_range({length_ratio:.2f})')
    if not drop_ok:
        reasons.append(f'dropped_span_too_long({max_drop_observed}>{max_drop_allowed})')
    if not sentences_ok:
        reasons.append('sentence_coverage_failed')
    if not similarity_ok:
        reasons.append(f'phoneme_similarity_too_low({similarity:.2f}<{min_similarity:.2f})')

    passed = not reasons
    warnings = []
    if passed and hard_diff:
        warnings.append(
            f'语音听写有 {len(hard_diff)} 处局部差异（整体完整度 {round(similarity * 100)}%），未检测到漏句或截断，已按兜底策略自动放行。'
        )
    return passed, {
        'mode': 'mandarin-low-interrupt',
        'passed': passed,
        'reasons': reasons,
        'warnings': warnings,
        'expectedLength': len_exp,
        'actualLength': len_act,
        'lengthRatio': round(length_ratio, 4),
        'phonemeSimilarity': round(similarity, 4),
        'minPhonemeSimilarity': min_similarity,
        'maxDroppedSpan': max_drop_observed,
        'maxDroppedAllowed': max_drop_allowed,
        'sentencesPassed': sentences_ok,
        'sentences': sentence_reports,
        'softToleratedCount': len(hard_diff),
        'fuzzyToleratedCount': len(fuzzy_tolerated),
    }


_WHISPER_MODEL_CACHE = {}
_FUNASR_MODEL_CACHE = {}
_NUMERAL_HINT_RE = re.compile(r'[0-9０-９零一二两三四五六七八九十百千万亿点]+')
_CRITICAL_FACT_NUMERAL_RE = re.compile(
    r'(?:[0-9０-９]+(?:\.[0-9０-９]+)?|[零一二两三四五六七八九十百千万亿]+)\s*'
    r'(?:张床|床位|张|间|层|楼|米|公里|千米|分钟|小时|元|块|万|千|号线|路|岁|年|㎡|平|平米|平方|人|位|家|所|甲|级|天|次|%)?'
)
_CRITICAL_CONTEXT_RE = re.compile(r'床位|张床|价格|收费|费用|月费|元|公里|米|分钟|小时|号线|地铁|公交|楼层|三甲|医院|面积|平方|㎡|护工|医护|24小时')


def _select_asr_backend(cfg, device, dialect):
    """Select local ASR engine: Whisper MPS on macOS, optional FunASR Paraformer on Linux CPU."""
    raw = str(os.environ.get('MONTAGE_ASR_BACKEND') or (cfg or {}).get('alignment', {}).get('backend') or 'auto').strip().lower()
    if raw == 'whisper':
        return 'whisper'
    if raw == 'funasr':
        return 'funasr'
    if raw == 'auto' and device == 'cpu' and not dialect:
        try:
            import importlib.util
            if importlib.util.find_spec('funasr') is not None:
                return 'funasr'
        except Exception:
            pass
    return 'whisper'


def _transcribe_funasr_segments(audio, cfg):
    """Transcribe Chinese audio with FunASR Paraformer + word/char timestamps; raises if unavailable."""
    from funasr import AutoModel
    from opencc import OpenCC

    model_name = str((cfg or {}).get('alignment', {}).get('funasr_model') or 'paraformer-zh')
    model = _FUNASR_MODEL_CACHE.get(model_name)
    if model is None:
        model = AutoModel(model=model_name, disable_update=True)
        _FUNASR_MODEL_CACHE[model_name] = model
    res = model.generate(input=str(audio), return_raw_text=True, is_final=True)
    if not res or not isinstance(res, list) or not isinstance(res[0], dict):
        raise RuntimeError('FunASR returned empty result')
    item = res[0]
    cc = OpenCC('t2s')
    raw_text = cc.convert(str(item.get('text') or '').replace(' ', ''))
    stamps = item.get('timestamp') or []
    chars = [c for c in raw_text if not c.isspace()]
    if not chars or not stamps:
        raise RuntimeError('FunASR output missing text or timestamps')
    words = []
    n = min(len(chars), len(stamps))
    for i in range(n):
        ts = stamps[i]
        if isinstance(ts, (list, tuple)) and len(ts) >= 2:
            st = round(float(ts[0]) / 1000.0, 4)
            ed = round(max(st + 0.01, float(ts[1]) / 1000.0), 4)
            words.append({'word': chars[i], 'start': st, 'end': ed, 'probability': 0.95})
    if not words:
        raise RuntimeError('FunASR yielded zero word timestamps')
    return [{'start': words[0]['start'], 'end': words[-1]['end'], 'text': raw_text, 'words': words}]


_CRITICAL_FACT_NUMERAL_RE = re.compile(
    r'(?:\d{4}(?=年)|\d+\.\d+|\d+)'
    r'|[零一二两三四五六七八九十百千万亿点]+(?=(?:张床|张|床位|床|元|块|万|千|百|米|公里|千米|号线|路|层|楼|栋|号|年|月|日|天|小时|分钟|平米|平方米|平方|亩|人|位|家|间|室|甲|级|折|岁))'
)


def extract_critical_numeral_sentences(text):
    """Return list of (sentence_text, expected_numerals) for sentences with genuine quantitative/factual numbers."""
    found = []
    for sent in [s.strip() for s in re.split(r'(?<=[。！？!?；;])', str(text or '')) if s.strip()]:
        raw = strip_parenthetical(sent).replace('〇', '零')
        matches = list(_CRITICAL_FACT_NUMERAL_RE.finditer(raw))
        if not matches:
            continue
        has_ctx = bool(_CRITICAL_CONTEXT_RE.search(sent)) or bool(re.search(r'[0-9０-９]', sent))
        if not has_ctx:
            continue
        merged = []
        for m in matches:
            tok = m.group(0)
            if re.fullmatch(r'\d{4}', tok) and raw[m.end():m.end() + 1] == '年':
                spoken = spoken_characters(tok + '年')[:-1]
            elif re.search(r'\d', tok):
                spoken = spoken_characters(tok)
            else:
                spoken = tok
            spoken = spoken.replace('两', '二').strip('点')
            if spoken and spoken not in merged:
                merged.append(spoken)
        if merged:
            found.append((sent, merged))
    return found


def _get_cached_whisper_model(cfg):
    from faster_whisper import WhisperModel
    cache_dir = Path.home() / cfg['alignment']['local_cache']
    model_path = str(cache_dir) if cache_dir.exists() else cfg['alignment']['model']
    threads = int(cfg['alignment']['threads'])
    use_shared_asr = isinstance(WhisperModel, type) and getattr(WhisperModel, '__module__', '').startswith('faster_whisper')
    device, compute_type = _select_whisper_device() if use_shared_asr else ('cpu', 'int8')
    model_key = (id(WhisperModel), model_path, device, compute_type, threads)
    model = _WHISPER_MODEL_CACHE.get(model_key)
    if model is None:
        def _load(dev, ct):
            kwargs = {'device': dev, 'compute_type': ct}
            if dev == 'cpu':
                kwargs['cpu_threads'] = threads
            try:
                return WhisperModel(model_path, local_files_only=True, **kwargs)
            except Exception:
                return WhisperModel(model_path, **kwargs)
        try:
            model = _load(device, compute_type)
        except Exception:
            if device != 'cpu':
                device, compute_type = 'cpu', 'int8'
                model = _load(device, compute_type)
            else:
                raise
        _WHISPER_MODEL_CACHE[(id(WhisperModel), model_path, device, compute_type, threads)] = model
    return model


def _transcribe_snippet_for_numeral_check(clip_path, sent, cfg):
    """Fast independent targeted ASR transcription on a 3-6s clip without leaking expected numerals into prompt."""
    from opencc import OpenCC
    cc = OpenCC('t2s')
    model = _get_cached_whisper_model(cfg)
    parts, _ = model.transcribe(
        str(clip_path),
        language='zh',
        beam_size=5,
        word_timestamps=False,
        vad_filter=False,
        condition_on_previous_text=False,
        initial_prompt=None,
    )
    return ''.join(cc.convert(s.text) for s in parts)


def _numeral_token_matches_recognized(exp_tok, rec_text, *, dialect=''):
    """Check whether expected spoken numeral token appears in recognized snippet (with dialect phonetic tolerance)."""
    rec_text = _strip_thousand_commas(rec_text)
    arabic_act, act_tokens, act_raw = _extract_numeral_tokens(rec_text)
    all_act = list(dict.fromkeys([*arabic_act, *act_tokens, *act_raw]))
    if exp_tok in all_act:
        return True
    # Substring match handles adjacent unit words merged with numerals (e.g. '三百张' vs '三百').
    joined_act = ' '.join(all_act)
    if exp_tok in joined_act:
        return True
    rec_clean = clean(rec_text)
    if exp_tok in rec_clean:
        return True
    if dialect:
        # Dialect phonetic tolerance: verify each numeral character matches an allowed dialect homophone in order.
        rec_ph = []
        for ch in rec_clean:
            ph = phonemes(ch)
            rec_ph.append(ph[0] if ph else ch)
        pos = 0
        matched_all = True
        for ch in exp_tok:
            allowed = _DIALECT_NUMERAL_PHONEMES.get(ch)
            if not allowed:
                continue
            found_idx = -1
            for j in range(pos, len(rec_ph)):
                if rec_ph[j] in allowed or rec_clean[j] == ch:
                    found_idx = j
                    break
            if found_idx < 0:
                matched_all = False
                break
            pos = found_idx + 1
        if matched_all and exp_tok:
            return True
    return False


def _locate_numeral_subspan_in_clean_sentence(s_clean, exp_nums):
    """Find minimal [start_idx, end_idx) inside s_clean covering all expected numeral tokens (with small context)."""
    norm_clean = s_clean.replace('两', '二')
    lo = None
    hi = None
    for tok in exp_nums:
        if not tok:
            continue
        idx = norm_clean.find(tok.replace('两', '二'))
        if idx >= 0:
            lo = idx if lo is None else min(lo, idx)
            hi = (idx + len(tok)) if hi is None else max(hi, idx + len(tok))
    if lo is None or hi is None:
        return 0, len(s_clean)
    return max(0, lo - 4), min(len(s_clean), hi + 4)


def verify_critical_numeral_snippets(audio, text, segments, cfg, out, *, only_sentences=None):
    """Crop focused 3-6s audio slices centered on critical numerals and verify spoken digits via targeted local ASR."""
    if os.environ.get('MONTAGE_SKIP_NUMERAL_SENTINEL') == '1':
        return True, []
    critical = extract_critical_numeral_sentences(text)
    if only_sentences is not None:
        wanted = set(only_sentences)
        critical = [(s, nums) for s, nums in critical if s in wanted]
    if not critical:
        return True, []
    from alignment import character_map
    try:
        chars = character_map({'segments': segments}, text, clean, phonemes)
    except Exception:
        return False, [{'reason': 'character_map_failed_before_numeral_sentinel'}]

    dialect = str((cfg or {}).get('voice', {}).get('dialect') or '').strip().lower()
    full_clean = clean(text)
    audio_dur = decoded_duration(audio)
    issues = []
    snippet_dir = Path(out) / 'numeral-sentinel'
    snippet_dir.mkdir(parents=True, exist_ok=True)
    for idx, (sent, exp_nums) in enumerate(critical):
        s_clean = clean(sent)
        pos = full_clean.find(s_clean)
        if pos < 0 or pos + len(s_clean) > len(chars):
            continue
        sub_lo, sub_hi = _locate_numeral_subspan_in_clean_sentence(s_clean, exp_nums)
        abs_lo = pos + sub_lo
        abs_hi = max(abs_lo + 1, pos + sub_hi)
        t0 = max(0.0, float(chars[abs_lo]['start']) - 0.55)
        t1 = min(audio_dur, float(chars[min(len(chars) - 1, abs_hi - 1)]['end']) + 0.65)
        span_dur = t1 - t0
        if span_dur < 0.35:
            continue
        # Never truncate before the numeral span ends; cap only runaway pathological spans at 18s.
        clip_dur = min(18.0, span_dur)
        # Place -ss after -i for sample-accurate MP3 seeking (prevents 1-2s bitrate-estimate drift).
        clip_path = snippet_dir / f'num-{idx:02d}.wav'
        run(['ffmpeg', '-y', '-v', 'error', '-i', str(audio), '-ss', f'{t0:.3f}', '-t', f'{clip_dur:.3f}',
             '-vn', '-ar', '16000', '-ac', '1', str(clip_path)])
        try:
            prompt_hint = s_clean[sub_lo:sub_hi][:40] or sent[:40]
            recognized = _transcribe_snippet_for_numeral_check(clip_path, prompt_hint, cfg)
            _, act_tokens, act_raw = _extract_numeral_tokens(recognized)
            missing = [n for n in exp_nums if not _numeral_token_matches_recognized(n, recognized, dialect=dialect)]
            if missing:
                issues.append({
                    'sentence': sent,
                    'expectedNumerals': exp_nums,
                    'recognized': recognized,
                    'recognizedNumerals': list(dict.fromkeys([*act_tokens, *act_raw])),
                    'missing': missing,
                    'window': [round(t0, 2), round(t0 + clip_dur, 2)],
                })
        except Exception as exc:
            # Infrastructure/model unavailability on sentinel should let caller fall back cleanly rather than false-blocking.
            issues.append({'sentence': sent, 'expectedNumerals': exp_nums, 'error': str(exc)[:200], 'infraError': True})
    return len(issues) == 0, issues


def align_from_native_timestamps(audio, text, native_words, out, cfg):
    """Build alignment-check.json directly from TTS provider native word timestamps + 3-5s numeral sentinel."""
    if not isinstance(native_words, list) or not native_words:
        return None
    words = []
    for w in native_words:
        if not isinstance(w, dict):
            continue
        tok = str(w.get('word') or w.get('text') or '').strip()
        if not tok:
            continue
        st = float(w.get('start', 0.0))
        ed = max(st + 0.01, float(w.get('end', st + 0.05)))
        words.append({'word': tok, 'start': round(st, 4), 'end': round(ed, 4), 'probability': 1.0})
    if not words:
        return None
    recognized = ''.join(w['word'] for w in words)
    exp_clean = clean(text)
    act_clean = clean(recognized)
    if not exp_clean or abs(len(act_clean) - len(exp_clean)) > max(3, int(len(exp_clean) * 0.08)):
        return None
    segments = [{'start': words[0]['start'], 'end': words[-1]['end'], 'text': recognized, 'words': words}]
    from alignment import character_map
    try:
        character_map({'segments': segments}, text, clean, phonemes)
    except Exception:
        return None
    num_ok, num_issues = verify_critical_numeral_snippets(audio, text, segments, cfg, out)
    if not num_ok:
        # If the sentinel hit an infrastructure error (e.g. no Whisper model / ffmpeg failure), fall back to standard align_audio.
        if any(it.get('infraError') or it.get('reason') for it in num_issues):
            return None
        # Confirmed critical factual numeral mismatch: persist evidence and raise SpeechAlignmentError (triggers 1 auto-revise, then blocks).
        failed_result = {
            'sha256': sha(audio),
            'textSha256': digest(text),
            'dialect': str((cfg or {}).get('voice', {}).get('dialect') or '').strip().lower(),
            'alignmentMode': 'native-tts-timestamps',
            'expected': text,
            'recognized': recognized,
            'differences': [],
            'passed': False,
            'criticalNumeralIssues': num_issues,
            'numeralSentinel': {'passed': False, 'checkedSentences': len(extract_critical_numeral_sentences(text)), 'issues': num_issues},
            'numericMapping': {'passed': False, 'method': 'native TTS word timestamps + 3-5s critical numeral sentinel'},
            'method': 'TTS provider native word timestamps verified by targeted local ASR numeral sentinel',
            'humanListeningPerformed': False,
            'segments': segments,
        }
        write(Path(out) / 'alignment-check.json', failed_result)
        raise SpeechAlignmentError('Speech content or numeric timing needs review; see ' + str(Path(out) / 'alignment-check.json'))
    result = {
        'sha256': sha(audio),
        'textSha256': digest(text),
        'dialect': str((cfg or {}).get('voice', {}).get('dialect') or '').strip().lower(),
        'alignmentMode': 'native-tts-timestamps',
        'expected': text,
        'recognized': recognized,
        'differences': [],
        'passed': True,
        'numeralSentinel': {'passed': True, 'checkedSentences': len(extract_critical_numeral_sentences(text)), 'issues': num_issues},
        'numericMapping': {'passed': True, 'method': 'native TTS word timestamps + 3-5s critical numeral sentinel'},
        'method': 'TTS provider native word timestamps verified by targeted local ASR numeral sentinel',
        'humanListeningPerformed': False,
        'segments': segments,
    }
    write(Path(out) / 'alignment-check.json', result)
    return result


def _select_whisper_device():
    override = os.environ.get('MONTAGE_WHISPER_DEVICE', '').strip().lower()
    if override:
        ct = os.environ.get('MONTAGE_WHISPER_COMPUTE_TYPE', '').strip().lower()
        if not ct:
            ct = 'float16' if override in ('mps', 'cuda') else 'int8'
        return override, ct
    if sys.platform == 'darwin':
        try:
            import ctranslate2
            if 'float16' in ctranslate2.get_supported_compute_types('mps'):
                return 'mps', 'float16'
        except Exception:
            pass
    return 'cpu', 'int8'


def _scale_alignment_timestamps(raw_alignment, scaled_audio, raw_audio, rate, text):
    """Linearly scale raw-audio word/segment timestamps to match an atempo-adjusted audio file."""
    import copy
    raw_dur = decoded_duration(raw_audio)
    scaled_dur = decoded_duration(scaled_audio)
    scale = (scaled_dur / raw_dur) if raw_dur > 1e-6 else (1.0 / float(rate))
    result = copy.deepcopy(raw_alignment)
    result['sha256'] = sha(scaled_audio)
    result['scaledFromRaw'] = {
        'rawSha256': sha(raw_audio),
        'rate': float(rate),
        'scale': round(scale, 8),
        'rawDuration': round(raw_dur, 4),
        'scaledDuration': round(scaled_dur, 4),
    }
    prev_t = 0.0
    for seg in result.get('segments') or []:
        s_start = max(prev_t, min(scaled_dur, round(float(seg.get('start', 0.0)) * scale, 4)))
        s_end = max(s_start, min(scaled_dur, round(float(seg.get('end', s_start)) * scale, 4)))
        seg['start'] = s_start
        seg['end'] = s_end
        w_prev = s_start
        for w in seg.get('words') or []:
            w_start = max(w_prev, min(scaled_dur, round(float(w.get('start', w_prev)) * scale, 4)))
            w_end = max(w_start, min(scaled_dur, round(float(w.get('end', w_start)) * scale, 4)))
            w['start'] = w_start
            w['end'] = w_end
            w_prev = w_end
        prev_t = s_start
    from alignment import character_map
    character_map(result, text, clean, phonemes)
    return result


def merge_initial_asr_hint(prompt, retry_prompt):
    """Merge non-numeric institution proper-name hint into the first ASR pass to avoid cold retries."""
    base = str(prompt or '').strip()
    extra = str(retry_prompt or '').strip()
    if not extra:
        return base
    # Strip any numeral tokens from proper-name hint so numeric alignment remains strictly independent.
    safe_extra = _NUMERAL_HINT_RE.sub('', extra).strip()
    if not safe_extra or safe_extra in base:
        return base
    return (base + '；' + safe_extra) if base else safe_extra


_merge_initial_asr_hint = merge_initial_asr_hint


def align_audio(audio,text,out,cfg,prompt='',*,retry_prompt=''):
    from faster_whisper import WhisperModel
    import difflib
    from opencc import OpenCC
    from shared_cache import SharedCache, key_for
    dialect=str((cfg or {}).get('voice',{}).get('dialect') or '').strip().lower()
    audio_sha=sha(audio)
    text_sha=digest(text)
    cached=out/'alignment-check.json'
    if cached.exists():
        d=read(cached)
        if d.get('sha256')==audio_sha and d.get('textSha256')==text_sha and d.get('passed') and str(d.get('dialect') or '')==dialect:return d
    cache_dir=Path.home()/cfg['alignment']['local_cache']
    model_path=str(cache_dir) if cache_dir.exists() else cfg['alignment']['model']
    threads=int(cfg['alignment']['threads'])
    use_shared_asr=isinstance(WhisperModel, type) and getattr(WhisperModel, '__module__', '').startswith('faster_whisper')
    device, compute_type = _select_whisper_device() if use_shared_asr else ('cpu', 'int8')
    model_key=(id(WhisperModel), model_path, device, compute_type, threads)
    model=_WHISPER_MODEL_CACHE.get(model_key)
    def _get_model():
        nonlocal model, device, compute_type
        if model is None:
            def _load(dev, ct):
                kwargs = {'device': dev, 'compute_type': ct}
                if dev == 'cpu':
                    kwargs['cpu_threads'] = threads
                try:
                    return WhisperModel(model_path, local_files_only=True, **kwargs)
                except Exception:
                    return WhisperModel(model_path, **kwargs)
            try:
                model = _load(device, compute_type)
            except Exception:
                if device != 'cpu':
                    device, compute_type = 'cpu', 'int8'
                    model = _load(device, compute_type)
                else:
                    raise
            _WHISPER_MODEL_CACHE[(id(WhisperModel), model_path, device, compute_type, threads)] = model
        return model
    cc=OpenCC('t2s');expected=phonemes(text)
    shared_asr=SharedCache(project_root()) if use_shared_asr else None
    asr_backend=_select_asr_backend(cfg, device, dialect) if use_shared_asr else 'whisper'
    model_id=('funasr:' + str(cfg['alignment'].get('funasr_model') or 'paraformer-zh')) if asr_backend=='funasr' else str(cfg['alignment'].get('model') or model_path)
    def recognize(hint, hotwords=None):
        asr_key=key_for({'audioSha256':audio_sha,'dialect':dialect,'backend':asr_backend,'model':model_id,'device':device,'compute':compute_type,'beam':5,'prompt':hint or '','hotwords':hotwords or ''})
        def _produce():
            if asr_backend == 'funasr' and not hotwords:
                try:
                    return {'segments': _transcribe_funasr_segments(audio, cfg)}
                except Exception:
                    pass
            opts={'hotwords': hotwords} if hotwords else {}
            parts,_=_get_model().transcribe(str(audio),language='zh',beam_size=5,word_timestamps=True,vad_filter=False,initial_prompt=hint or None,**opts)
            seg_rows=[{'start':s.start,'end':s.end,'text':cc.convert(s.text),'words':[{'word':cc.convert(w.word),'start':w.start,'end':w.end,'probability':w.probability} for w in s.words or []]} for s in parts]
            return {'segments':seg_rows}
        if shared_asr is not None:
            try:
                payload,_=shared_asr.memo('asr',asr_key,_produce)
                rows=payload['segments']
            except Exception:
                rows=_produce()['segments']
        else:
            rows=_produce()['segments']
        recognized=''.join(r['text'] for r in rows);actual=phonemes(recognized)
        differences=[{'op':tag,'expected':expected[x:y],'recognized':actual[u:v],'expectedRange':[x,y]} for tag,x,y,u,v in difflib.SequenceMatcher(None,expected,actual,autojunk=False).get_opcodes() if tag!='equal']
        return rows,recognized,differences
    rows,recognized,diff=recognize(prompt)
    first_diff=None
    dialect_ok=False
    dialect_report=None
    if dialect:
        dialect_ok,dialect_report=evaluate_dialect_alignment(text,recognized,dialect)
        if (not dialect_ok or dialect_report.get('warnings')) and retry_prompt and retry_prompt!=prompt:
            r_rows,r_rec,r_diff=recognize(retry_prompt)
            r_ok,r_rep=evaluate_dialect_alignment(text,r_rec,dialect)
            # Keep the retry transcript if it turns a fail into a pass, or reduces warnings without failing.
            if (not dialect_ok and r_ok) or (dialect_ok and r_ok and len(r_rep.get('warnings',[])) < len(dialect_report.get('warnings',[]))) or (not dialect_ok and not r_ok):
                first_diff=diff
                rows,recognized,diff=r_rows,r_rec,r_diff
                dialect_ok,dialect_report=r_ok,r_rep
        passed=bool(expected) and dialect_ok
        method=f'local faster-whisper medium dialect ({dialect}) low-interrupt alignment (hard anti-skip gate, soft review warnings)'
        result={'sha256':audio_sha,'textSha256':text_sha,'dialect':dialect,'alignmentMode':'dialect','expected':text,'recognized':recognized,'differences':diff,'dialectCheck':dialect_report,'passed':passed,'method':method,'humanListeningPerformed':False,'segments':rows}
        if dialect_report and dialect_report.get('warnings'):
            result['reviewWarnings']=list(dialect_report['warnings'])
        if first_diff is not None:result['properNameRetry']={'firstDifferences':first_diff,'prompt':retry_prompt}
        if passed:
            from alignment import character_map
            try:
                character_map(result,text,clean,phonemes);result['numericMapping']={'passed':True,'method':'dialect anchor mapping with strict numeral group intervals'}
            except ValueError as error:
                result['numericMapping']={'passed':False,'error':str(error)};result['passed']=False
        # P1-6: Never silently deliver confirmed critical factual numeral errors in dialect mode.
        if result['passed'] and dialect_report and not dialect_report.get('numeralsPassed'):
            failed_exp_nums = {
                str(d.get('expected') or '').strip()
                for d in (dialect_report.get('numeralDetails') or [])
                if not d.get('passed')
            }
            critical_sents = extract_critical_numeral_sentences(text)
            suspect_sents = [
                sent for sent, exp_nums in critical_sents
                if any(n in failed_exp_nums for n in exp_nums)
            ]
            if suspect_sents and use_shared_asr:
                num_ok, num_issues = verify_critical_numeral_snippets(
                    audio, text, rows, cfg, out, only_sentences=suspect_sents
                )
                result['numeralSentinel'] = {
                    'passed': num_ok,
                    'checkedSentences': len(suspect_sents),
                    'issues': num_issues,
                }
                if not num_ok and not any(it.get('infraError') or it.get('reason') for it in num_issues):
                    result['passed'] = False
                    result['criticalNumeralIssues'] = num_issues
                    result.setdefault('reviewWarnings', []).append(
                        '关键事实数字（床位/价格/距离/线路号/医疗）经局部二次复核仍确认存在错读，已阻断自动发布，请人工抽听确认。'
                    )
        write(cached,result)
        if not result['passed']:raise SpeechAlignmentError('Speech content or numeric timing needs review; see '+str(cached))
        return result

    normalized=clean(text)
    def _rank(d_list):
        h_d, _ = _split_hard_and_fuzzy_diffs(d_list, normalized, len(expected))
        return (len(h_d), len(d_list))

    if diff and retry_prompt and retry_prompt!=prompt:
        r_rows,r_rec,r_diff=recognize(retry_prompt)
        if _rank(r_diff) <= _rank(diff):
            first_diff=diff
            rows,recognized,diff=r_rows,r_rec,r_diff
        else:
            first_diff=r_diff
    keyword_retry=None
    if (diff and len(diff)<=4 and len(normalized)==len(expected)
            and all(d['op']=='replace' and 1<=len(d['expected'])==len(d['recognized'])<=2 for d in diff)):
        # Recheck neighboring words on the same audio. Require an exact full
        # transcript and measured numeric timings after this bounded retry.
        hints=[]
        numerals=re.compile(r'[零一二两三四五六七八九十百千万亿点]')
        for d in diff:
            start,end=d['expectedRange']
            disputed=normalized[start:end]
            if not numerals.search(disputed):
                left=numerals.split(normalized[max(0,start-2):start])[-1]
                right=numerals.split(normalized[end:end+2])[0]
                hints.append(left+disputed+right)
        if hints:
            hotwords='，'.join(dict.fromkeys(hints))
            keyword_retry={'priorDifferences':diff,'hotwords':hotwords}
            k_rows,k_rec,k_diff=recognize('',hotwords)
            if _rank(k_diff) <= _rank(diff):
                rows,recognized,diff=k_rows,k_rec,k_diff
    hard_diff, fuzzy_tolerated = _split_hard_and_fuzzy_diffs(diff, normalized, len(expected))
    mandarin_ok, mandarin_report = evaluate_mandarin_alignment(text, recognized, hard_diff, fuzzy_tolerated)
    effective_passed = bool(expected) and (not hard_diff or mandarin_ok)
    alignment_mode = 'mandarin-low-interrupt' if (effective_passed and hard_diff) else 'mandarin'
    result={
        'sha256':sha(audio),
        'textSha256':digest(text),
        'alignmentMode':alignment_mode,
        'expected':text,
        'recognized':recognized,
        'differences':[] if effective_passed else hard_diff,
        'passed':effective_passed,
        'mandarinCheck':mandarin_report,
        'method':'local faster-whisper medium low-interrupt word alignment with simplified Chinese and numeral normalization',
        'humanListeningPerformed':False,
        'segments':rows,
    }
    if hard_diff and effective_passed:
        result['softToleratedDifferences']=hard_diff
    if mandarin_report.get('warnings'):
        result.setdefault('reviewWarnings',[]).extend(mandarin_report['warnings'])
    if fuzzy_tolerated:
        result['fuzzyPhoneticTolerated']=fuzzy_tolerated
        result['fuzzyNasalTolerated']=fuzzy_tolerated
        numeral_notices=[]
        rec_clean=clean(recognized)
        for item in fuzzy_tolerated:
            for nf in item.get('numeralFuzzy') or []:
                idx=nf['index']
                rec_ch=rec_clean[idx] if 0<=idx<len(rec_clean) else nf['recognizedSyllable']
                numeral_notices.append(f"原文「{nf['expectedChar']}」识别为「{rec_ch}」")
        if numeral_notices:
            result.setdefault('reviewWarnings',[]).append(
                f"配音数字存在边鼻音/前后鼻音听写差异（{'；'.join(numeral_notices[:4])}），已自动放行，请在预览成片时顺耳核对。"
            )
    if first_diff is not None:result['properNameRetry']={'firstDifferences':first_diff,'prompt':retry_prompt}
    if keyword_retry is not None:result['keywordRetry']=keyword_retry
    if effective_passed:
        from alignment import character_map
        try:
            character_map(result,text,clean,phonemes)
            method_note = 'elastic anchor mapping (low-interrupt)' if alignment_mode=='mandarin-low-interrupt' else 'joined numeric tokens with measured group intervals'
            result['numericMapping']={'passed':True,'method':method_note}
        except ValueError as error:
            result['numericMapping']={'passed':False,'error':str(error)};result['passed']=False
    write(cached,result)
    if not result['passed']:raise SpeechAlignmentError('Speech content or numeric timing needs review; see '+str(cached))
    return result
def fit_voice_duration(audio, out, cfg, target):
    if target is None:
        return audio, {}
    lead, fps = cfg['voice']['start'], cfg['video']['fps']
    original = decoded_duration(audio)
    duration = frame_duration(original, lead, fps)
    if within_target(duration, target):
        return audio, {}
    rate = minute_tempo(original, lead, fps) if target == MINUTE_TARGET else None
    if rate is None or rate <= 1:
        if os.environ.get('MONTAGE_ALLOW_DURATION_OVERRUN') == '1':
            return audio, {}
        return audio, {'durationAdjustmentRequired':duration}

    sped = out/'narration-tempo.mp3'
    temp = out/'narration-tempo.tmp.mp3'
    run(['ffmpeg','-y','-v','error','-i',audio,'-vn','-af',f'atempo={rate:.10f}',
         '-c:a','libmp3lame','-q:a','2',temp])
    fitted = frame_duration(decoded_duration(temp), lead, fps)
    if not within_target(fitted, target):
        temp.unlink()
        if os.environ.get('MONTAGE_ALLOW_DURATION_OVERRUN') == '1':
            return audio, {}
        return audio, {'durationAdjustmentRequired':duration}
    temp.replace(sped)
    return sped, {'tempoAdjustment':{'rate':rate,'beforeSeconds':duration,'afterSeconds':fitted,
                                     'sourceSha256':sha(audio)}}


PREBAKED_OPENING_TARGET_GAP_SECONDS = 0.14
PREBAKED_OPENING_MAX_TAIL_SILENCE = 0.15
# Backwards-compatible alias kept for tests/diagnostics.
PREBAKED_OPENING_PAUSE_SECONDS = PREBAKED_OPENING_TARGET_GAP_SECONDS


def _prebaked_opening_timing(opening_align, opening_dur):
    """Compute (effective_opening_dur, extra_pause_seconds, speech_end) so opening->body breath is ~0.14s.

    Trims excessive trailing silence (>0.15s) after the last spoken word/segment without altering
    spoken [0, speech_end] audio, and avoids double-pausing when TTS already has natural tail silence.
    """
    speech_end = 0.0
    for seg in (opening_align or {}).get('segments') or []:
        if not isinstance(seg, dict):
            continue
        words = seg.get('words')
        if isinstance(words, list) and words:
            for w in words:
                if isinstance(w, dict) and isinstance(w.get('end'), (int, float)):
                    speech_end = max(speech_end, float(w['end']))
        elif isinstance(seg.get('end'), (int, float)):
            speech_end = max(speech_end, float(seg['end']))
    speech_end = max(0.0, min(float(opening_dur), speech_end))
    if speech_end <= 0.2:
        return round(float(opening_dur), 4), PREBAKED_OPENING_TARGET_GAP_SECONDS, round(speech_end, 4)
    tail_silence = max(0.0, float(opening_dur) - speech_end)
    if tail_silence > PREBAKED_OPENING_MAX_TAIL_SILENCE:
        effective_dur = round(min(float(opening_dur), speech_end + PREBAKED_OPENING_TARGET_GAP_SECONDS), 4)
        extra_pause = 0.0
    else:
        effective_dur = round(float(opening_dur), 4)
        extra_pause = round(max(0.0, PREBAKED_OPENING_TARGET_GAP_SECONDS - tail_silence), 4)
    return effective_dur, extra_pause, round(speech_end, 4)


def _resolve_prebaked_opening(job, plan, cfg):
    """Return (asset_dir, manifest) when plan binds a verified prebaked opening asset matching sentence 0."""
    if cfg.get('avatar', {}).get('mode') == 'off':
        return None
    sentences = plan.get('sentences') or []
    if len(sentences) < 2:
        return None
    pre = cfg.get('prebaked_opening') or (plan.get('settings') or {}).get('prebaked_opening')
    if not isinstance(pre, dict) or not pre.get('assetDir') or not pre.get('fingerprint'):
        return None
    asset_dir = Path(str(pre['assetDir'])).expanduser()
    if not asset_dir.is_absolute():
        asset_dir = pc.directory() / asset_dir
    if not (asset_dir / 'manifest.json').is_file():
        return None
    try:
        manifest = read(asset_dir / 'manifest.json')
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get('fingerprint') != pre['fingerprint']:
        return None
    files = manifest.get('files') or {}
    for req_key in ('voice', 'driver', 'alignment', 'rawVideo', 'outlinedVideo'):
        entry = files.get(req_key)
        if not isinstance(entry, dict) or not entry.get('name') or not entry.get('sha256'):
            return None
        target = asset_dir / str(entry['name'])
        if not target.is_file() or sha(target) != entry['sha256']:
            return None
    expected_s0 = clean(strip_parenthetical(sentences[0].get('text', '')))
    manifest_s0 = clean(strip_parenthetical(manifest.get('spokenText', '')))
    if not expected_s0 or expected_s0 != manifest_s0:
        return None
    return asset_dir.resolve(), manifest


def _mean_volume_db(audio_path):
    res = run(
        ['ffmpeg', '-hide_banner', '-i', str(audio_path), '-af', 'volumedetect', '-f', 'null', '-'],
        check=False,
    )
    m = re.search(r'mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB', (res.stderr or '') + '\n' + (res.stdout or ''))
    return float(m.group(1)) if m else None


def _shift_alignment_segments(segments, offset):
    shifted = []
    for seg in segments or []:
        if not isinstance(seg, dict):
            continue
        new_seg = copy.deepcopy(seg)
        if isinstance(new_seg.get('start'), (int, float)):
            new_seg['start'] = round(float(new_seg['start']) + offset, 4)
        if isinstance(new_seg.get('end'), (int, float)):
            new_seg['end'] = round(float(new_seg['end']) + offset, 4)
        if isinstance(new_seg.get('words'), list):
            for w in new_seg['words']:
                if isinstance(w, dict):
                    if isinstance(w.get('start'), (int, float)):
                        w['start'] = round(float(w['start']) + offset, 4)
                    if isinstance(w.get('end'), (int, float)):
                        w['end'] = round(float(w['end']) + offset, 4)
        shifted.append(new_seg)
    return shifted


def _fit_body_duration(body_audio, out, cfg, target, fixed_prefix_seconds):
    """Apply atempo ONLY to body+cta so prebaked opening audio stays 1.0x bit-identical."""
    if target is None:
        return body_audio, {}
    lead, fps = cfg['voice']['start'], cfg['video']['fps']
    body_dur = decoded_duration(body_audio)
    total_original = fixed_prefix_seconds + body_dur
    duration = frame_duration(total_original, lead, fps)
    if within_target(duration, target):
        return body_audio, {}
    if target != MINUTE_TARGET or duration < 55:
        if os.environ.get('MONTAGE_ALLOW_DURATION_OVERRUN') == '1':
            return body_audio, {}
        return body_audio, {'durationAdjustmentRequired': duration}
    # Target upper bound is 70s (leave 0.12s safety margin); compute tempo solely for body segment.
    allowed_body = (70.0 - lead - 0.12) - fixed_prefix_seconds
    if allowed_body <= 5.0:
        if os.environ.get('MONTAGE_ALLOW_DURATION_OVERRUN') == '1':
            return body_audio, {}
        return body_audio, {'durationAdjustmentRequired': duration}
    rate = body_dur / allowed_body
    if rate <= 1.0 or rate > 1.25:
        if os.environ.get('MONTAGE_ALLOW_DURATION_OVERRUN') == '1':
            return body_audio, {}
        return body_audio, {'durationAdjustmentRequired': duration}
    sped = out / 'body-tempo.wav'
    temp = out / 'body-tempo.tmp.wav'
    run(['ffmpeg', '-y', '-v', 'error', '-i', str(body_audio), '-vn', '-af', f'atempo={rate:.10f}',
         '-ar', '48000', '-ac', '1', '-c:a', 'pcm_s16le', str(temp)])
    fitted = frame_duration(fixed_prefix_seconds + decoded_duration(temp), lead, fps)
    if not within_target(fitted, target):
        temp.unlink(missing_ok=True)
        if os.environ.get('MONTAGE_ALLOW_DURATION_OVERRUN') == '1':
            return body_audio, {}
        return body_audio, {'durationAdjustmentRequired': duration}
    temp.replace(sped)
    return sped, {
        'tempoAdjustment': {
            'rate': rate,
            'beforeSeconds': duration,
            'afterSeconds': fitted,
            'sourceSha256': sha(body_audio),
            'bodyOnly': True,
        }
    }


def _stitch_prebaked_opening_audio(opening_voice, body_audio, output_mp3, pause_seconds=0.0, *, opening_trim_seconds=None):
    """Match body loudness to opening voice and stitch trimmed opening + optional pause + body into narration.mp3."""
    open_db = _mean_volume_db(opening_voice)
    body_db = _mean_volume_db(body_audio)
    gain_db = 0.0
    if open_db is not None and body_db is not None:
        gain_db = max(-6.0, min(6.0, open_db - body_db))
    open_filter = 'aresample=48000,aformat=channel_layouts=mono'
    if opening_trim_seconds is not None and float(opening_trim_seconds) > 0.2:
        trim_end = float(opening_trim_seconds)
        fade_start = max(0.0, trim_end - 0.02)
        open_filter = f'atrim=end={trim_end:.4f},asetpts=PTS-STARTPTS,afade=t=out:st={fade_start:.4f}:d=0.02,{open_filter}'
    body_filter = f'volume={gain_db:.2f}dB,aresample=48000,aformat=channel_layouts=mono' if abs(gain_db) >= 0.25 else 'aresample=48000,aformat=channel_layouts=mono'
    pause_val = max(0.0, float(pause_seconds or 0.0))
    if pause_val > 0.002:
        filter_complex = (
            f'[0:a]{open_filter}[a0];'
            f'anullsrc=r=48000:cl=mono:d={pause_val:.4f}[sil];'
            f'[1:a]{body_filter}[a1];'
            f'[a0][sil][a1]concat=n=3:v=0:a=1[out]'
        )
    else:
        filter_complex = (
            f'[0:a]{open_filter}[a0];'
            f'[1:a]{body_filter}[a1];'
            f'[a0][a1]concat=n=2:v=0:a=1[out]'
        )
    tmp = output_mp3.with_name(output_mp3.name + '.tmp.mp3')
    run([
        'ffmpeg', '-y', '-v', 'error',
        '-i', str(opening_voice),
        '-i', str(body_audio),
        '-filter_complex', filter_complex,
        '-map', '[out]',
        '-c:a', 'libmp3lame', '-q:a', '2',
        str(tmp),
    ])
    tmp.replace(output_mp3)
    return output_mp3, round(gain_db, 2)


def _voice_cache_context(job, reuse=None):
    plan,_=validate_plan(job);setup(job);cfg=settings(job)
    from preflight import require_preflight
    from content_review import require_review
    require_preflight(job);require_review(job)
    if not cfg['voice'].get('speaker'):raise ValueError('请先选择已就绪的数字人，或为该人物完成音色复刻。')
    text=(job/'narration.txt').read_text(encoding='utf-8').strip();out=job/'runs/voice'
    target=os.environ.get('MONTAGE_TARGET_DURATION_SECONDS')
    target=int(target) if target and not reuse else None
    prebaked = _resolve_prebaked_opening(job, plan, cfg) if not reuse else None
    cache_inputs={'text':text,'tts':read(job/'avatar-engine.json')['tts'],'connection':cfg.get('person',{}).get('connection'),'project':str(project_root())}
    if target == MINUTE_TARGET:
        cache_inputs['durationPolicy']={'target':target,'minimum':55,'lead':cfg['voice']['start'],'fps':cfg['video']['fps']}
    if prebaked is not None:
        _, manifest = prebaked
        cache_inputs['prebakedOpening'] = {
            'fingerprint': manifest['fingerprint'],
            'voiceSha256': manifest['files']['voice']['sha256'],
            'gapPolicy': 'v2-trimmed-tail',
            'targetGap': PREBAKED_OPENING_TARGET_GAP_SECONDS,
            'maxTailSilence': PREBAKED_OPENING_MAX_TAIL_SILENCE,
        }
    key=digest(cache_inputs)
    cache=project_root()/'作品/.montage-cache/voice'/f'{key}.json'
    return plan, cfg, text, out, target, key, cache


def _try_restore_voice_cache(job, text, out, key, cache, reuse=None):
    if (job/'voice.json').exists():
        existing=read(job/'voice.json')
        if existing.get('cacheKey')!=key:raise RuntimeError('Voice text/settings changed; use a new job version')
        if Path(existing['audio']).exists() and sha(existing['audio'])==existing['sha256']:
            check=read(existing['alignment'])
            if check.get('passed') and check.get('sha256')==existing['sha256'] and check.get('textSha256')==digest(text):return existing
    from shared_cache import SharedCache
    shared=SharedCache(project_root())
    if not reuse and not out.exists():
        # Restored files belong to this job; later acceptance can safely delete them.
        restored=shared.restore_files('voice',key,{'audio':out/'narration.mp3','alignment':out/'alignment-check.json'},owner=job)
        if restored is not None:
            audio=out/'narration.mp3';checked=read(out/'alignment-check.json')
            if checked.get('passed') and checked.get('sha256')==sha(audio) and checked.get('textSha256')==digest(text):
                result={'audio':str(audio),'sha256':sha(audio),'duration':decoded_duration(audio),'alignment':str(out/'alignment-check.json'),'textSha256':digest(text),'cacheKey':key,'reusedVerifiedVoice':True}
                if restored.get('tempoAdjustment'):result['tempoAdjustment']=restored['tempoAdjustment']
                if restored.get('prebakedOpening'):result['prebakedOpening']=restored['prebakedOpening']
                if checked.get('reviewWarnings'):result['reviewWarnings']=checked['reviewWarnings']
                write(job/'voice.json',result);state(job,phase='voice_ready',next='build');return result
            raise RuntimeError('Cached voice alignment does not match its audio/text; refuse regeneration until reviewed')
    cached=read(cache) if cache.exists() else None
    if not reuse and not out.exists() and cached and Path(cached['audio']).is_file() and sha(cached['audio'])==cached['sha256'] and Path(cached.get('alignment','')).is_file():
        checked=read(cached['alignment'])
        if checked.get('passed') and checked.get('sha256')==cached['sha256'] and checked.get('textSha256')==digest(text):
            out.mkdir(parents=True);audio=copy_asset(cached['audio'],out/'narration.mp3');copy_asset(cached['alignment'],out/'alignment-check.json')
            result={'audio':str(audio),'sha256':sha(audio),'duration':decoded_duration(audio),'alignment':str(out/'alignment-check.json'),'textSha256':digest(text),'cacheKey':key,'reusedVerifiedVoice':True}
            if cached.get('tempoAdjustment'):result['tempoAdjustment']=cached['tempoAdjustment']
            if cached.get('prebakedOpening'):result['prebakedOpening']=cached['prebakedOpening']
            if checked.get('reviewWarnings'):result['reviewWarnings']=checked['reviewWarnings']
            write(job/'voice.json',result);state(job,phase='voice_ready',next='build');return result
    return None


def voice_tts(job, reuse=None):
    """Network-only TTS synthesis phase (safe to run outside heavy_slot)."""
    plan, cfg, text, out, _, key, cache = _voice_cache_context(job, reuse=reuse)
    restored = _try_restore_voice_cache(job, text, out, key, cache, reuse=reuse)
    if restored is not None:
        return {'cached': True, 'voice': restored}
    prebaked = _resolve_prebaked_opening(job, plan, cfg) if not reuse else None
    if prebaked is not None:
        out.mkdir(parents=True, exist_ok=True)
        body_text = '\n'.join(strip_parenthetical(s['text']) for s in plan['sentences'][1:]).strip()
        body_txt_path = out / 'body-narration.txt'
        body_txt_path.write_text(body_text + '\n', encoding='utf-8')
        body_run = out / 'body-run'
        if not body_run.exists():
            r = engine(job, ['generate', '--text-file', body_txt_path, '--out', body_run, '--audio-only', '--skip-local-asr'])
        else:
            s = read(body_run / 'run.json')
            if s['text'] != body_text or s['config']['tts'] != read(job / 'avatar-engine.json')['tts']:
                raise RuntimeError('Narration/config changed; use a new job version')
            r = engine(job, ['resume', body_run, '--audio-only', '--skip-local-asr'])
        if r.returncode not in (0, 3):
            raise RuntimeError(r.stdout[-2200:] + r.stderr[-1000:])
        s = read(body_run / 'run.json')
        return {'cached': False, 'ttsReady': True, 'prebakedOpening': True, 'raw': str(s['tts']['file']), 'out': str(out)}
    if not out.exists():
        args=['generate','--text-file',job/'narration.txt','--out',out,'--audio-only','--skip-local-asr']
        if reuse:args+=['--reuse-audio',Path(reuse).resolve()]
        r=engine(job,args)
    else:
        s=read(out/'run.json')
        if s['text']!=text or s['config']['tts']!=read(job/'avatar-engine.json')['tts']:raise RuntimeError('Narration/config changed; use a new job version')
        r=engine(job,['resume',out,'--audio-only','--skip-local-asr'])
    if r.returncode not in (0,3):raise RuntimeError(r.stdout[-2200:]+r.stderr[-1000:])
    s=read(out/'run.json')
    return {'cached': False, 'ttsReady': True, 'raw': str(s['tts']['file']), 'out': str(out)}


def _voice_align_with_prebaked_opening(job, plan, cfg, full_text, out, target, key, cache, asset_dir, manifest):
    """Align body+cta, apply atempo to body+cta only, stitch with 1.0x prebaked opening, merge timestamps."""
    body_run = out / 'body-run'
    if not (body_run / 'run.json').is_file():
        tts_res = voice_tts(job)
        if tts_res.get('cached'):
            return tts_res['voice']
    body_text = '\n'.join(strip_parenthetical(s['text']) for s in plan['sentences'][1:]).strip()
    opening_voice = asset_dir / manifest['files']['voice']['name']
    opening_align = read(asset_dir / manifest['files']['alignment']['name'])
    opening_dur = decoded_duration(opening_voice)
    effective_open_dur, pause_sec, opening_speech_end = _prebaked_opening_timing(opening_align, opening_dur)
    opening_trim = effective_open_dur if effective_open_dur < opening_dur - 0.01 else None
    body_offset = effective_open_dur + pause_sec

    s = read(body_run / 'run.json')
    body_raw = Path(s['tts']['file'])
    body_audio, timing = _fit_body_duration(body_raw, out, cfg, target, body_offset)
    if 'durationAdjustmentRequired' in timing:
        return timing

    inst_hint = institution_asr_hint(plan)
    initial_asr_prompt = merge_initial_asr_hint(plan.get('asrPrompt', ''), inst_hint)

    def _align_body_single_pass(cur_raw, cur_audio, cur_timing):
        native_words = (s.get('tts') or {}).get('wordTimestamps')
        if native_words and os.environ.get('MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS') != '1':
            if cur_audio == cur_raw:
                nat = align_from_native_timestamps(cur_raw, body_text, native_words, body_run, cfg)
                if nat is not None:
                    return nat, body_run / 'alignment-check.json'
            else:
                orig_chk = body_run / 'original-check'
                orig_chk.mkdir(exist_ok=True)
                nat_raw = align_from_native_timestamps(cur_raw, body_text, native_words, orig_chk, cfg)
                if nat_raw is not None:
                    rate = (cur_timing.get('tempoAdjustment') or {}).get('rate') or 1.0
                    scaled = _scale_alignment_timestamps(nat_raw, cur_audio, cur_raw, rate, body_text)
                    write(body_run / 'alignment-check.json', scaled)
                    return scaled, orig_chk / 'alignment-check.json'
        if cur_audio == cur_raw:
            aln = align_audio(cur_raw, body_text, body_run, cfg, initial_asr_prompt, retry_prompt=inst_hint)
            return aln, body_run / 'alignment-check.json'
        orig_chk = body_run / 'original-check'
        orig_chk.mkdir(exist_ok=True)
        raw_aln = align_audio(cur_raw, body_text, orig_chk, cfg, initial_asr_prompt, retry_prompt=inst_hint)
        rate = (cur_timing.get('tempoAdjustment') or {}).get('rate') or 1.0
        scaled = _scale_alignment_timestamps(raw_aln, cur_audio, cur_raw, rate, body_text)
        write(body_run / 'alignment-check.json', scaled)
        return scaled, orig_chk / 'alignment-check.json'

    try:
        body_aln, body_evidence = _align_body_single_pass(body_raw, body_audio, timing)
    except SpeechAlignmentError:
        failed_path = (body_run / 'original-check' / 'alignment-check.json') if (body_audio != body_raw and (body_run / 'original-check' / 'alignment-check.json').is_file()) else (body_run / 'alignment-check.json')
        failed_check = read(failed_path)
        if (not os.environ.get('MONTAGE_WORKBENCH_DELIVERY') or s.get('task_id') or s.get('revisions', 0)
                or (not failed_check.get('differences') and not failed_check.get('criticalNumeralIssues'))):
            raise
        write(body_run / 'alignment-check-before-retry.json', failed_check)
        r = engine(job, ['revise', body_run, '--skip-local-asr'])
        if r.returncode not in (0, 3):
            raise RuntimeError(r.stdout[-2200:] + r.stderr[-1000:])
        s = read(body_run / 'run.json')
        body_raw = Path(s['tts']['file'])
        body_audio, timing = _fit_body_duration(body_raw, out, cfg, target, body_offset)
        if 'durationAdjustmentRequired' in timing:
            return timing
        body_aln, body_evidence = _align_body_single_pass(body_raw, body_audio, timing)

    if s.get('qa_status') not in ('passed', 'reviewed'):
        r = engine(job, ['review', body_run, '--note', 'Body+CTA aligned via local medium Whisper with prebaked opening.', '--evidence', body_evidence])
        if r.returncode:
            raise RuntimeError(r.stdout)
        r = engine(job, ['resume', body_run, '--audio-only', '--skip-local-asr'])
        if r.returncode:
            raise RuntimeError(r.stdout)

    stitched_mp3, gain_db = _stitch_prebaked_opening_audio(
        opening_voice,
        body_audio,
        out / 'narration.mp3',
        pause_seconds=pause_sec,
        opening_trim_seconds=opening_trim,
    )
    merged_segments = list(copy.deepcopy(opening_align.get('segments') or [])) + _shift_alignment_segments(body_aln.get('segments') or [], body_offset)
    merged_warnings = list(opening_align.get('reviewWarnings') or []) + list(body_aln.get('reviewWarnings') or [])
    merged_alignment = {
        'sha256': sha(stitched_mp3),
        'textSha256': digest(full_text),
        'alignmentMode': body_aln.get('alignmentMode') or 'mandarin',
        'expected': full_text,
        'recognized': (str(opening_align.get('recognized') or '') + ' ' + str(body_aln.get('recognized') or '')).strip(),
        'differences': [],
        'passed': True,
        'method': 'prebaked opening alignment stitched with body alignment (1.0x bit-identical opening)',
        'humanListeningPerformed': False,
        'prebakedOpening': {
            'fingerprint': manifest['fingerprint'],
            'openingDurationSeconds': round(opening_dur, 4),
            'effectiveOpeningDurationSeconds': effective_open_dur,
            'openingSpeechEndSeconds': opening_speech_end,
            'pauseSeconds': pause_sec,
            'bodyLoudnessMatchDb': gain_db,
        },
        'segments': merged_segments,
    }
    if merged_warnings:
        merged_alignment['reviewWarnings'] = merged_warnings
    from alignment import character_map
    character_map(merged_alignment, full_text, clean, phonemes)
    merged_alignment['numericMapping'] = {'passed': True, 'method': 'stitched prebaked opening + body character map'}
    write(out / 'alignment-check.json', merged_alignment)

    prebaked_meta = {
        'fingerprint': manifest['fingerprint'],
        'assetDir': str(asset_dir),
        'openingDuration': round(opening_dur, 4),
        'effectiveOpeningDuration': effective_open_dur,
        'openingSpeechEnd': opening_speech_end,
        'videoDuration': float(manifest.get('durationSeconds') or opening_dur),
        'pauseSeconds': pause_sec,
        'bodyLoudnessMatchDb': gain_db,
    }
    voice_record = {
        'audio': str(stitched_mp3),
        'sha256': sha(stitched_mp3),
        'duration': decoded_duration(stitched_mp3),
        'alignment': str(out / 'alignment-check.json'),
        'textSha256': digest(full_text),
        'cacheKey': key,
        'prebakedOpening': prebaked_meta,
        **timing,
    }
    if merged_warnings:
        voice_record['reviewWarnings'] = merged_warnings
    write(job / 'voice.json', voice_record)
    from shared_cache import SharedCache
    shared = SharedCache(project_root())
    write(cache, {'audio': str(stitched_mp3), 'sha256': sha(stitched_mp3), 'alignment': str(out / 'alignment-check.json'), 'prebakedOpening': prebaked_meta, **timing})
    shared.store_files('voice', key, {'audio': stitched_mp3, 'alignment': out / 'alignment-check.json'}, {'textSha256': digest(full_text), 'prebakedOpening': prebaked_meta, **timing}, owner=job)
    state(job, phase='voice_ready', next='build')
    return read(job / 'voice.json')


def voice_align(job, reuse=None):
    """Local Whisper alignment + single-pass atempo scaling + engine review (runs inside heavy_slot)."""
    plan, cfg, text, out, target, key, cache = _voice_cache_context(job, reuse=reuse)
    restored = _try_restore_voice_cache(job, text, out, key, cache, reuse=reuse)
    if restored is not None:
        return restored
    prebaked = _resolve_prebaked_opening(job, plan, cfg) if not reuse else None
    if prebaked is not None:
        asset_dir, manifest = prebaked
        return _voice_align_with_prebaked_opening(job, plan, cfg, text, out, target, key, cache, asset_dir, manifest)
    if not (out/'run.json').is_file():
        tts_res = voice_tts(job, reuse=reuse)
        if tts_res.get('cached'):
            return tts_res['voice']
    from shared_cache import SharedCache
    shared=SharedCache(project_root())
    s=read(out/'run.json');raw=Path(s['tts']['file'])
    audio,timing=fit_voice_duration(raw,out,cfg,target)
    if 'durationAdjustmentRequired' in timing:return timing
    inst_hint=institution_asr_hint(plan)
    initial_asr_prompt=merge_initial_asr_hint(plan.get('asrPrompt',''), inst_hint)

    def _align_single_pass(cur_raw, cur_audio, cur_timing):
        native_words = (s.get('tts') or {}).get('wordTimestamps')
        if native_words and os.environ.get('MONTAGE_DISABLE_NATIVE_TTS_TIMESTAMPS') != '1':
            if cur_audio == cur_raw:
                nat = align_from_native_timestamps(cur_raw, text, native_words, out, cfg)
                if nat is not None:
                    return nat, out / 'alignment-check.json'
            else:
                original_check = out / 'original-check'
                original_check.mkdir(exist_ok=True)
                nat_raw = align_from_native_timestamps(cur_raw, text, native_words, original_check, cfg)
                if nat_raw is not None:
                    rate = (cur_timing.get('tempoAdjustment') or {}).get('rate') or 1.0
                    scaled_aln = _scale_alignment_timestamps(nat_raw, cur_audio, cur_raw, rate, text)
                    write(out / 'alignment-check.json', scaled_aln)
                    return scaled_aln, original_check / 'alignment-check.json'
        if cur_audio == cur_raw:
            aln = align_audio(cur_raw, text, out, cfg, initial_asr_prompt, retry_prompt=inst_hint)
            return aln, out/'alignment-check.json'
        # Align raw audio ONCE, then linearly scale timestamps by actual atempo ratio to eliminate second Whisper pass.
        original_check = out/'original-check'
        original_check.mkdir(exist_ok=True)
        raw_aln = align_audio(cur_raw, text, original_check, cfg, initial_asr_prompt, retry_prompt=inst_hint)
        rate = (cur_timing.get('tempoAdjustment') or {}).get('rate') or 1.0
        scaled_aln = _scale_alignment_timestamps(raw_aln, cur_audio, cur_raw, rate, text)
        write(out/'alignment-check.json', scaled_aln)
        return scaled_aln, original_check/'alignment-check.json'

    try:
        alignment, evidence = _align_single_pass(raw, audio, timing)
    except SpeechAlignmentError:
        # Re-synthesize once only for a confirmed transcript mismatch. Preserve
        # the original audio and QA; keep the approved wording and all gates.
        failed_path = (out/'original-check'/'alignment-check.json') if (audio != raw and (out/'original-check'/'alignment-check.json').is_file()) else (out/'alignment-check.json')
        failed_check = read(failed_path)
        if (not os.environ.get('MONTAGE_WORKBENCH_DELIVERY') or reuse or s.get('task_id')
                or s.get('revisions', 0) or s.get('tts', {}).get('reused_audio')
                or (not failed_check.get('differences') and not failed_check.get('criticalNumeralIssues'))):
            raise
        write(out/'alignment-check-before-retry.json', failed_check)
        r=engine(job,['revise',out,'--skip-local-asr'])
        if r.returncode not in (0,3):raise RuntimeError(r.stdout[-2200:]+r.stderr[-1000:])
        s=read(out/'run.json');raw=Path(s['tts']['file'])
        audio,timing=fit_voice_duration(raw,out,cfg,target)
        if 'durationAdjustmentRequired' in timing:return timing
        alignment, evidence = _align_single_pass(raw, audio, timing)
    if s.get('qa_status') not in ('passed','reviewed'):
        r=engine(job,['review',out,'--note','Independent medium model phoneme and word check passed; no human listening claimed.','--evidence',evidence])
        if r.returncode:raise RuntimeError(r.stdout)
        r=engine(job,['resume',out,'--audio-only','--skip-local-asr'])
        if r.returncode:raise RuntimeError(r.stdout)
    voice_record={'audio':str(audio),'sha256':sha(audio),'duration':decoded_duration(audio),'alignment':str(out/'alignment-check.json'),'textSha256':digest(text),'cacheKey':key,**timing}
    if alignment.get('reviewWarnings'):voice_record['reviewWarnings']=alignment['reviewWarnings']
    write(job/'voice.json',voice_record)
    if not reuse:
        write(cache,{'audio':str(audio),'sha256':sha(audio),'alignment':str(out/'alignment-check.json'),**timing})
        shared.store_files('voice',key,{'audio':audio,'alignment':out/'alignment-check.json'},{'textSha256':digest(text),**timing},owner=job)
    state(job,phase='voice_ready',next='build')
    return read(job/'voice.json')


def voice(job,reuse=None):
    tts_res = voice_tts(job, reuse=reuse)
    if tts_res.get('cached'):
        return tts_res['voice']
    return voice_align(job, reuse=reuse)
