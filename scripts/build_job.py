import os
from pathlib import Path
import hashlib,json,math,re
from workflow import *
from workflow import _resolve_prebaked_opening
from alignment import character_map,join_caption_lines,safe_boundary
from caption_layout import Typography,auto_caption_lines

CARE_TERMS=(
    '老年公寓','书画室','阅读室','棋牌室','医务室','独立医务室','生活照护','失智照护',
    '康复护理','健康监测','就医通道','绿色就医通道','绿色通道','三甲医院','忆路同行',
    '乐享365','自理生活区','生活照护区','失智照护楼层','分级照料','分区管理',
    '认可疗法','多感官记忆刺激','多感官刺激','多感官','记忆刺激','怀旧老物件','老物件展区',
    '旗舰项目','轨道交通','无障碍通道','防滑步道','安全扶手','空中花园','户外广场',
    '康养旅居','短期托养','日间照料','专业医护','照护团队','膳食定制','定制餐食',
    '文娱场地','多功能活动室','低盐低脂','营养均衡','24小时','实地','了解','家属',
    '长辈','养老院','参观','预约','留言','评论区','餐食','定制','专属','服务','照护',
    '设施','环境','空间','团队','安排','活动','休闲','广场','高龄','失能','失智','分区','方案',
)
_INSTITUTION_GENERIC_SUFFIXES=(
    '长者照护之家','老年公寓','养老公寓','长者公寓','养护中心','颐养中心','康养中心',
    '养老中心','照护之家','养老社区','养老机构','护理院','养护院','敬老院','养老院',
)


def extract_institution_terms(inst):
    """Extract full names, parenthetical parts, and stripped brand prefixes for caption protection."""
    terms=[]
    seen=set()
    def add(val):
        val=str(val or '').strip()
        if len(val)>=2 and val not in seen:
            seen.add(val)
            terms.append(val)
    if not isinstance(inst,dict):
        return ()
    for field in ('displayName','name'):
        raw=str(inst.get(field) or '').strip()
        if not raw:
            continue
        for variant in (raw, strip_parenthetical(raw).strip()):
            if not variant:
                continue
            add(variant)
            for part in re.split(r'[·•（）()\s]+', variant):
                part=part.strip()
                if not part:
                    continue
                add(part)
                for suf in _INSTITUTION_GENERIC_SUFFIXES:
                    if part.endswith(suf) and len(part)-len(suf)>=2:
                        add(part[:-len(suf)])
    return tuple(terms)
FOCUS_TERMS=(
    '失智照护楼层','自理生活区','生活照护区','绿色就医通道','忆路同行','乐享365',
    '失智照护','生活照护','低盐低脂','营养均衡','三甲医院','绿色通道','医务室',
    '24小时','9号线','10号线','棋牌室','书画室','阅读室','多功能活动室',
    '户外休闲广场','空中花园','日间照料','短期托养','康养旅居','定制膳食',
    '专属管家','健康管理','预约参观','评论区','留言',
)

def _pick_focus(lines, typography, institution_terms=()):
    joined=''.join(lines)
    candidates=[*FOCUS_TERMS,*institution_terms]
    for term in sorted(dict.fromkeys(t for t in candidates if t and len(t)>=2),key=len,reverse=True):
        if term in joined:
            for row,line in enumerate(lines):
                if term in line and typography.fits(line,term,row,style_row=0):
                    return term
    return ''

def _opening_avatar_window(text, first, last, chars, duration, fps, max_seconds=10.0, *, min_seconds=0.0):
    """End opening digital human after the 1st complete sentence, within [min_seconds, max_seconds]."""
    text = strip_parenthetical(text)
    cut = last
    avatar_text = text
    sent = re.search(r'[。！？!?]', text)
    if sent:
        n = len(clean(text[:sent.end()]))
        if 0 < n < (last - first):
            cut = first + n
            avatar_text = text[:sent.end()].strip()
    def end_for(idx):
        if idx >= len(chars):
            return duration
        return min(math.ceil((chars[idx - 1]['end'] + .16) * fps) / fps, chars[idx]['start'] - .02)
    end = end_for(cut)
    eff_min = min(min_seconds, max_seconds) if (min_seconds and max_seconds) else (min_seconds or 0.0)
    if eff_min > 0 and end < eff_min and cut < last:
        sent_ends = [m.end() for m in re.finditer(r'[。！？!?]', text)]
        if not sent_ends or sent_ends[-1] < len(text):
            sent_ends.append(len(text))
        chosen = None
        overshot = False
        for pos in sent_ends:
            n = len(clean(text[:pos]))
            if not (cut - first) < n <= (last - first):
                continue
            cand_end = end_for(first + n)
            if max_seconds and cand_end > max_seconds:
                overshot = True
                break
            chosen = (first + n, cand_end, text[:pos].strip())
            if cand_end >= eff_min:
                break
        if chosen is not None and chosen[1] >= eff_min:
            cut, end, avatar_text = chosen
        elif overshot:
            clause_pick = None
            for m in re.finditer(r'[，,；;。！？!?]', text):
                n = len(clean(text[:m.end()]))
                if not (cut - first) < n <= (last - first):
                    continue
                cand_end = end_for(first + n)
                if max_seconds and cand_end > max_seconds:
                    break
                if cand_end >= eff_min:
                    clause_pick = (first + n, cand_end, text[:m.end()].strip())
                    if cand_end >= min(max_seconds or cand_end, 5.0):
                        break
            if clause_pick is not None:
                cut, end, avatar_text = clause_pick
            elif chosen is not None:
                cut, end, avatar_text = chosen
        elif chosen is not None:
            cut, end, avatar_text = chosen
    if max_seconds and end > max_seconds:
        # Prefer the latest clause boundary within max_seconds (at least 3s).
        best_cut, best_end, best_text = None, None, None
        for m in re.finditer(r'[，,；;。！？!?]', text):
            n = len(clean(text[:m.end()]))
            if not 0 < n <= (last - first):
                continue
            cand_end = end_for(first + n)
            if 3.0 <= cand_end <= max_seconds:
                best_cut, best_end, best_text = first + n, cand_end, text[:m.end()].strip()
        if best_cut is not None:
            cut, end, avatar_text = best_cut, best_end, best_text
        else:
            end = math.floor(max_seconds * fps) / fps
    return cut, end, avatar_text


def _resolve_opening_avatar_window(sentences, ranges, chars, duration, fps, max_seconds=10.0, min_seconds=4.2):
    """Extend opening presenter across adjacent opening sentences when sentence 0 is shorter than min_seconds."""
    first, last = ranges[0]
    cut, end, avatar_text = _opening_avatar_window(
        sentences[0]['text'], first, last, chars, duration, fps, max_seconds, min_seconds=min_seconds
    )
    eff_min = min(min_seconds, max_seconds) if (min_seconds and max_seconds) else (min_seconds or 0.0)
    if eff_min <= 0 or end >= eff_min or len(sentences) <= 1:
        return cut, end, avatar_text
    combined = strip_parenthetical(sentences[0]['text']).strip()
    for idx in range(1, len(sentences)):
        piece = strip_parenthetical(sentences[idx]['text']).strip()
        if not piece:
            continue
        sep = '' if (not combined or re.search(r'[，,；;：:。！？!?]$', combined)) else '，'
        combined = combined + sep + piece
        cand_last = ranges[idx][1]
        cut, end, avatar_text = _opening_avatar_window(
            combined, first, cand_last, chars, duration, fps, max_seconds, min_seconds=min_seconds
        )
        if end >= eff_min:
            break
        full_end = duration if cand_last >= len(chars) else chars[cand_last - 1]['end']
        if max_seconds and full_end >= max_seconds:
            break
    return cut, end, avatar_text

def find_font(cfg):
    override=cfg['typography'].get('body_font')
    if override:
        if not Path(override).is_file():raise ValueError('Configured body font missing')
        return Path(override)
    return SKILL/'assets/LXGWWenKai-Regular.ttf'
def _append_caption_notices(job, notices):
    items = [str(n).strip()[:900] for n in (notices or []) if str(n or '').strip()]
    if not items:
        return
    path = Path(job) / 'review-notices.json'
    records = read(path) if path.is_file() else {}
    existing = list((records.get('captions') or {}).get('findings') or [])
    merged = list(dict.fromkeys([*existing, *items]))[:80]
    records['captions'] = {'findings': merged}
    write(path, records)


def _fallback_sentence_cues(s, parts, typography, display_chars, sent_start, sent_end, offset, duration, *, focus_terms=()):
    """Proportional per-sentence fallback when automatic caption splitting hits a rare canonical edge case."""
    valid_parts = [c for c in (parts or []) if c.get('lines') and any(str(l).strip() for l in c['lines'])]
    if not valid_parts:
        raw = strip_parenthetical(s.get('subtitleText') or s['text']).strip() or str(s.get('text') or '').strip()
        lines = []
        pos = 0
        while pos < len(raw):
            end = pos + 1
            while end < len(raw) and typography.fits(raw[pos:end + 1].strip(), row=0, style_row=0):
                end += 1
            seg = raw[pos:end].strip().strip('、，,;；') or raw[pos:end].strip() or raw[pos:end]
            if seg:
                lines.append(seg)
            pos = end
        lines = lines or [raw or ' ']
        valid_parts = [
            {
                'text': join_caption_lines(lines[i:i + 2]),
                'lines': lines[i:i + 2],
                'focus': _pick_focus(lines[i:i + 2], typography, focus_terms),
                'accentSecondLine': False,
            }
            for i in range(0, len(lines), 2)
        ]
    n_chars = len(display_chars)
    if n_chars and sent_start < sent_end <= n_chars:
        t0 = float(display_chars[sent_start]['start'])
        t1 = max(t0 + 0.05, float(display_chars[sent_end - 1]['end']))
    else:
        t0 = 0.0
        t1 = max(0.05, float(duration))
    weights = [max(1, len(str(c.get('text') or '').strip())) for c in valid_parts]
    total_w = sum(weights) or 1
    span = max(0, sent_end - sent_start)
    out = []
    acc_w = 0
    for idx_c, (c, w) in enumerate(zip(valid_parts, weights)):
        frac0 = acc_w / total_w
        acc_w += w
        frac1 = acc_w / total_w
        st_t = round(t0 + (t1 - t0) * frac0 + offset, 4)
        sp_end = round(t0 + (t1 - t0) * frac1 + offset, 4)
        r0 = sent_start + round(span * frac0)
        r1 = sent_end if idx_c + 1 == len(valid_parts) else sent_start + round(span * frac1)
        out.append({
            **c,
            'text': join_caption_lines(c['lines']),
            'focus': c.get('focus', ''),
            'start': st_t,
            'speechEnd': max(st_t, sp_end),
            'canonicalRange': [r0, max(r0, r1)],
        })
    return out


def caption_parts(s, typography, protected, characters, cursor, *, focus_terms=()):
    if s.get('captions'):return s['captions']
    result=[]
    display_text=strip_parenthetical(s.get('subtitleText') or s['text'])
    clauses=re.split(r'[，,；;：:。！？!?]',display_text)
    merged=[]
    for clause in clauses:
        clause=clause.strip()
        if not len(clean(clause)):continue
        if merged and (len(clean(clause))<=4 or len(clean(merged[-1]))<=4):
            merged[-1]=merged[-1]+'，'+clause
        else:
            merged.append(clause)
    for clause in merged:
        count=len(clean(clause))
        for lines in auto_caption_lines(clause,typography,protected,clean,characters,cursor):
            result.append({'text':join_caption_lines(lines),'lines':lines,'focus':_pick_focus(lines,typography,focus_terms),'accentSecondLine':False})
        cursor+=count
    return result


def fit_shot_windows(shots, files, count, fps, *, fallback_pool=None, group_of=None):
    """Allocate measured narration frames within the reviewed source footage."""
    if count<len(shots):raise ValueError('Too many shots for this sentence')
    weights=[shot.get('weight',1) for shot in shots]
    total=sum(weights)
    starts=[];limits=[];lengths=[];previous=0
    for i,shot in enumerate(shots):
        end=round(count*sum(weights[:i+1])/total) if i+1<len(shots) else count
        end=min(count-(len(shots)-i-1),max(previous+1,end))
        row=files[shot['path']];start=shot.get('sourceStart',0);cap=count
        if row['kind']=='video':
            if (row['duration']+.001)*fps<1:raise ValueError('Source video has no complete frame: '+shot['path'])
            start=min(start,max(0,row['duration']+.001-1/fps))
            cap=math.floor((row['duration']-start+.001)*fps+1e-9)
        starts.append(start);limits.append(cap);lengths.append(min(end-previous,cap));previous=end
    remaining=count-sum(lengths)
    # Keep the chosen start points whenever other shots can fill the gap.
    for i in sorted(range(len(shots)),key=lambda i:limits[i]-lengths[i],reverse=True):
        extra=min(remaining,limits[i]-lengths[i]);lengths[i]+=extra;remaining-=extra
    for i,shot in enumerate(shots):
        if not remaining:break
        row=files[shot['path']]
        if row['kind']!='video':continue
        extra=min(remaining,math.floor((row['duration']+.001)*fps+1e-9)-lengths[i])
        if extra:
            lengths[i]+=extra;remaining-=extra
            starts[i]=min(starts[i],max(0,row['duration']-lengths[i]/fps))
    fitted=[[shot,start,length] for shot,start,length in zip(shots,starts,lengths)]
    if remaining and fallback_pool:
        # Fill shortfall from distinct scene groups first, then distinct paths, before ever replaying a clip.
        used_groups={group_of(item[0]['path']) for item in fitted} if group_of else set()
        used_groups.discard(None)
        used_paths_local={item[0]['path'] for item in fitted}
        for strict_group in (True, False):
            if not remaining:
                break
            for alt in fallback_pool:
                if not remaining:break
                alt_path=alt['path']
                if alt_path in used_paths_local:continue
                if fitted and alt_path==fitted[-1][0]['path']:continue
                alt_group=group_of(alt_path) if group_of else None
                if strict_group and alt_group and alt_group in used_groups:
                    continue
                if not strict_group and alt_group and fitted and group_of and alt_group==group_of(fitted[-1][0]['path']):
                    continue
                row=files[alt_path]
                cap=remaining if row['kind']!='video' else math.floor((row['duration']+.001)*fps+1e-9)
                if cap<fps and cap<remaining:continue
                extra=min(remaining,cap)
                if extra>0:
                    fitted.append([alt,0,extra]);remaining-=extra
                    used_paths_local.add(alt_path)
                    if alt_group:
                        used_groups.add(alt_group)
    if remaining:
        # Replay a reviewed moving shot from this sentence only when no alternate footage exists.
        index=max(range(len(shots)),key=lengths.__getitem__)
        if lengths[index]<fps:raise ValueError('分镜缺少足够的实拍时长')
        while remaining:
            extra=min(remaining,lengths[index]);remaining-=extra
            fitted.append([shots[index],0,extra])
    # Prevent jarring sub-second flash cuts on appended fallback/replay tails.
    if len(fitted)>len(shots) and fitted[-1][2]<fps:
        need=fps-fitted[-1][2]
        donor=max(range(len(fitted)-1),key=lambda idx:fitted[idx][2])
        can_give=max(0,fitted[donor][2]-fps)
        transfer=min(need,can_give)
        if transfer>0:
            fitted[donor][2]-=transfer
            fitted[-1][2]+=transfer
            row=files[fitted[-1][0]['path']]
            if row['kind']=='video':
                max_len=math.floor((row['duration']+.001)*fps+1e-9)
                if fitted[-1][2]>max_len:
                    excess=fitted[-1][2]-max_len
                    fitted[-1][2]=max_len
                    fitted[donor][2]+=excess
    return [(s,st,ln) for s,st,ln in fitted]


def build(job):
    plan,files=validate_plan(job);setup(job);cfg=settings(job)
    v=read(job/'voice.json');source=Path(v['audio']);text=(job/'narration.txt').read_text(encoding='utf-8').strip()
    if sha(source)!=v['sha256'] or digest(text)!=v['textSha256']:raise RuntimeError('Stale voice; regenerate/realign before building')
    aligned=read(v['alignment'])
    if not aligned['passed'] or aligned['sha256']!=sha(source) or aligned['textSha256']!=digest(text):raise RuntimeError('Stale or failed word alignment')
    chars=character_map(aligned,text,clean,phonemes)
    canonical=clean(text)
    if phonemes(''.join(c['c'] for c in chars))!=phonemes(canonical) or len(chars)!=len(canonical):raise RuntimeError('Cannot map source words one-to-one; resolve the alignment discrepancy first')
    offset=cfg['voice']['start'];fps=cfg['video']['fps'];duration=v['duration'];total=math.ceil((duration+offset)*fps)/fps
    ranges=[];cursor=0
    for s in plan['sentences']:
        n=len(clean(s['text']));ranges.append((cursor,cursor+n));cursor+=n
    assert cursor==len(chars)
    boundaries=[0]+[round(((chars[a-1]['end']+chars[a]['start'])/2+offset)*fps)/fps for a,b in ranges[1:]]+[total]
    voice_dir=job/'assets/voice';voice_dir.mkdir(exist_ok=True)
    raw=copy_asset(source,voice_dir/'narration.mp3')
    raw_sha = sha(raw)
    master_wav = voice_dir / 'narration-master.wav'
    master_meta_path = voice_dir / 'narration-master.meta.json'
    target_lufs = float(cfg['voice']['target_lufs'])
    gain = None
    if master_wav.is_file() and master_meta_path.is_file():
        try:
            mm = read(master_meta_path)
            if mm.get('rawSha256') == raw_sha and float(mm.get('targetLufs')) == target_lufs and isinstance(mm.get('gainDb'), (int, float)):
                gain = float(mm['gainDb'])
        except Exception:
            gain = None
    if gain is None:
        levels=run(['ffmpeg','-hide_banner','-i',raw,'-af','aformat=channel_layouts=stereo,loudnorm=I=-17:TP=-1.5:LRA=11:print_format=json','-f','null','-']).stderr
        levels=json.loads(levels[levels.rfind('{'):levels.rfind('}')+1]);gain=target_lufs-float(levels['input_i'])
        run(['ffmpeg','-y','-v','error','-i',raw,'-af',f'volume={gain:.4f}dB,alimiter=limit=0.7943:attack=3:release=40:level=false','-ar','48000','-ac','2','-c:a','pcm_s16le',master_wav])
        write(master_meta_path, {'rawSha256': raw_sha, 'targetLufs': target_lufs, 'gainDb': gain})
    import project_config as pc
    import style_registry as sr
    template_id=cfg.get('template',{}).get('id',sr.DEFAULT_VIDEO_ID)
    if template_id==sr.DEFAULT_VIDEO_ID:
        font=find_font(cfg)
        cap=pc.merge(read(SKILL/'assets/templates/fullscreen-orange.json'),cfg['template'].get('overrides',{}))['caption']
        typography=Typography(font,cfg['typography']['collection_index'],cap)
        avatar_x=cfg['avatar']['x']
    else:
        video_entry=sr.get_video(template_id)
        font=SKILL/'assets/NotoSansSC-Black.otf'
        cap=sr.style_caption_spec(video_entry)
        typography=Typography(font,None,cap)
        avatar_side=(video_entry.get('videoSpec') or {}).get('avatarSide','left')
        avatar_x=(1080-cfg['avatar']['width']-cfg['avatar']['x']) if avatar_side=='right' else cfg['avatar']['x']
    inst=plan['institution']
    inst_parts=extract_institution_terms(inst)
    protected={*CARE_TERMS,*inst_parts}
    brand_focus=tuple(p for p in inst_parts if len(p)>=2 and p not in _INSTITUTION_GENERIC_SUFFIXES)
    caption_notices = []
    has_custom_subtitles=any(
        isinstance(s.get('subtitleText'),str) and s['subtitleText'].strip() and clean(s['subtitleText'])!=clean(s['text'])
        for s in plan['sentences']
    )
    if has_custom_subtitles:
        from alignment import map_display_characters
        display_chars=[];display_ranges=[];group_offset=0
        for s,(first,last) in zip(plan['sentences'],ranges):
            sent_spoken=chars[first:last]
            sub_raw=strip_parenthetical(s.get('subtitleText') or s['text']).strip()
            sub_clean=clean(sub_raw)
            if sub_clean==clean(s['text']):
                piece=[{**c,'numberGroup':(c['numberGroup']+group_offset) if c.get('numberGroup') is not None else None} for c in sent_spoken]
            else:
                piece=map_display_characters(
                    sent_spoken,sub_clean,sub_raw,clean,phonemes,
                    group_offset=group_offset,raw_spoken_text=s['text'],
                    allow_short_fallback=True,warnings=caption_notices,
                )
            max_ng=max((c['numberGroup'] for c in piece if c.get('numberGroup') is not None),default=group_offset-1)
            group_offset=max(group_offset,max_ng+1)
            d_start = len(display_chars)
            display_chars.extend(piece)
            display_ranges.append((d_start, len(display_chars)))
        display_canonical=''.join(c['c'] for c in display_chars)
    else:
        display_chars=chars
        display_ranges=ranges
        display_canonical=canonical
    from caption_layout import _interpolated_char_times
    cues=[];cursor=0
    for si,(s,(sent_a,sent_b)) in enumerate(zip(plan['sentences'],display_ranges)):
        parts=caption_parts(s,typography,protected,display_chars,sent_a,focus_terms=brand_focus)
        sent_cues=[];local_cursor=sent_a;matched=True
        for c in parts:
            n=len(clean(c['text']))
            if n<=0 or clean(c['text'])!=display_canonical[local_cursor:local_cursor+n]:
                matched=False
                break
            if safe_boundary(display_chars,local_cursor) and safe_boundary(display_chars,local_cursor+n):
                st_t=round(display_chars[local_cursor]['start']+offset,4)
                sp_end=round(display_chars[local_cursor+n-1]['end']+offset,4)
            else:
                raw_s,raw_e=_interpolated_char_times(display_chars,local_cursor,local_cursor+n,0.0,duration)
                st_t=round(raw_s+offset,4)
                sp_end=round(raw_e+offset,4)
            sent_cues.append({**c,'focus':c.get('focus',''),'start':st_t,'speechEnd':sp_end,'canonicalRange':[local_cursor,local_cursor+n]})
            local_cursor+=n
        if matched and local_cursor==sent_b:
            cues.extend(sent_cues)
        elif s.get('captions'):
            raise ValueError('Caption draft dropped/changed words; edit the plan')
        else:
            # Never abort a paid video job on an automatic caption splitting edge case;
            # fall back strictly within this sentence's exact audio window and add a review notice.
            cues.extend(_fallback_sentence_cues(s,parts,typography,display_chars,sent_a,sent_b,offset,duration,focus_terms=brand_focus))
            caption_notices.append(f'第 {si + 1} 句字幕遇到特殊数字或符号切分边界，已按本句音频时段自动降级对齐，建议成片复核。')
        cursor=sent_b
    _append_caption_notices(job, caption_notices)
    # Enforce monotonic non-overlapping timings; gracefully clamp ultra-short cards instead of aborting.
    for i,c in enumerate(cues):
        if i>0 and c['start']<cues[i-1]['start']+0.05:
            c['start']=round(min(total-0.04*(len(cues)-i),cues[i-1]['start']+0.05),4)
    s0_display_end = len(clean(strip_parenthetical(plan['sentences'][0].get('subtitleText') or plan['sentences'][0]['text']))) if plan.get('sentences') else 0
    for i,c in enumerate(cues):
        next_start=cues[i+1]['start'] if i+1<len(cues) else total
        if i+1<len(cues):
            is_opening_last_cue = bool(v.get('prebakedOpening') and s0_display_end and c.get('canonicalRange') and c['canonicalRange'][1] == s0_display_end)
            hold_allowance = 0.50 if is_opening_last_cue else 0.20
            end_t=min(c['speechEnd']+hold_allowance,next_start-.025)
            if end_t<=c['start']+0.03:
                end_t=max(c['start']+0.03,next_start-.005)
            c['end']=round(min(next_start,end_t),6)
        else:
            c['end']=total
        c['duration']=round(max(0.01,c['end']-c['start']),6)
    write(job/'captions.json',cues)
    write(job/'caption-source.json',cues)
    write(job/'caption-characters.json',{'sourceAudioSha256':v['sha256'],'characters':[{**c,'start':c['start']+offset,'end':c['end']+offset} for c in display_chars]})
    def stamp(t):
        ms=round(t*1000);h,ms=divmod(ms,3600000);m,ms=divmod(ms,60000);s,ms=divmod(ms,1000);return f'{h:02}:{m:02}:{s:02},{ms:03}'
    (job/'subtitles.srt').write_text('\n\n'.join(str(i+1)+'\n'+stamp(c['start'])+' --> '+stamp(c['end'])+'\n'+'\n'.join(c['lines']) for i,c in enumerate(cues))+'\n', encoding='utf-8')
    source_root=Path(read(job/'inventory.json')['source']);shots=[];ledger=[]
    media_review = read(job/'independent-media-review.json') if (job/'independent-media-review.json').is_file() else {}
    from media_normalize import (
        classify_media_semantics,
        compute_scene_groups,
        ensure_compatible_media,
        infer_body_chapter_label,
        infer_sentence_scene_types,
        is_off_domain_chapter_label,
        is_specific_place_label,
        normalize_chapter_label,
        safe_context_label,
    )
    sem_by_path = {}
    group_inputs = []
    for r in files.values():
        if r['kind'] not in ('video', 'image'):
            continue
        rev = media_review.get(r['sha256'], {}) if isinstance(media_review, dict) else {}
        desc = rev.get('description', '')
        sem = classify_media_semantics(
            desc,
            r['path'],
            scene_type=rev.get('sceneType'),
            generic_safe=rev.get('genericSafe') if isinstance(rev.get('genericSafe'), bool) else None,
        )
        sem_by_path[r['path']] = {**sem, 'lowRes': bool(r.get('lowRes') or rev.get('lowRes'))}
        group_inputs.append({'path': r['path'], 'name': Path(r['path']).name, 'description': desc, 'sceneType': sem['sceneType']})
    scene_groups = compute_scene_groups(group_inputs)
    used_paths={}
    for s in plan['sentences']:
        for sh in s['shots']:
            used_paths[sh['path']]=used_paths.get(sh['path'],0)+1
    visual_files=[r for r in files.values() if r['kind'] in ('video','image')]
    sentence_shot_spans = {}
    norm_cache_dir = pc.directory() / 'cache' / 'normalized-media'
    prev_shot_group = None
    for si,sentence in enumerate(plan['sentences']):
        selected=sentence['shots'];start_frame=round(boundaries[si]*fps);last_frame=round(boundaries[si+1]*fps);count=last_frame-start_frame
        running=start_frame
        moving_only=(si==0 or sentence.get('kind')=='cta')
        next_first=(plan['sentences'][si+1]['shots'][0]['path']
                    if si+1<len(plan['sentences']) and plan['sentences'][si+1].get('shots') else None)
        avoid={sh['path'] for sh in selected}|({next_first} if next_first else set())
        next_first_group = scene_groups.get(next_first) if next_first else None
        avoid_groups = (
            {scene_groups.get(sh['path']) for sh in selected if sh['path'] in scene_groups}
            | ({prev_shot_group} if prev_shot_group else set())
            | ({next_first_group} if next_first_group else set())
        )
        avoid_groups.discard(None)
        direct_scenes = {
            sem_by_path.get(sh['path'], {}).get('sceneType')
            for sh in selected
            if sh.get('match') == 'direct' and sem_by_path.get(sh['path'], {}).get('sceneType') not in (None, 'other')
        }
        sentence_scenes = infer_sentence_scene_types(sentence.get('text', ''))
        pool_rows=[r for r in visual_files if (not moving_only or r['kind']=='video') and r['path'] not in avoid]
        def _pool_rank(r):
            info = sem_by_path.get(r['path'], {})
            st = info.get('sceneType')
            gid = scene_groups.get(r['path'])
            same_group = 1 if (gid and gid in avoid_groups) else 0
            if direct_scenes and st in direct_scenes:
                scene_rank = 0
            elif sentence_scenes and st in sentence_scenes:
                scene_rank = 1 + sentence_scenes.index(st)
            else:
                scene_rank = 10
            topic_fit = scene_rank < 10
            safe_generic = 0 if (topic_fit or info.get('genericSafe')) else 1
            low_res = 1 if info.get('lowRes') else 0
            return (
                same_group,
                0 if topic_fit else 1,
                scene_rank,
                safe_generic,
                low_res,
                used_paths.get(r['path'], 0),
                0 if r['kind'] == 'video' else 1,
                -float(r.get('duration', 0)),
            )
        pool_rows.sort(key=_pool_rank)
        fallback_pool=[
            {
                'path': r['path'],
                'sourceStart': 0,
                'weight': 1,
                'match': 'context',
                'isFallback': True,
                'description': '同机构环境背景补镜',
            }
            for r in pool_rows
        ]
        spans = []
        fitted_windows = fit_shot_windows(
            selected, files, count, fps, fallback_pool=fallback_pool, group_of=scene_groups.get
        )
        for s,src_start,length in fitted_windows:
            used_paths[s['path']]=used_paths.get(s['path'],0)+1
            st=running/fps;running+=length;end=running/fps
            row=files[s['path']];orig=(source_root/s['path']).resolve()
            if sha(orig)!=row['sha256']:raise RuntimeError('Input changed since inventory: '+s['path'])
            working_src = orig
            normalized = False
            rot = int(row.get('rotation') or 0)
            is_heif = orig.suffix.lower() in ('.heic', '.heif')
            need_rot_norm = False
            if row['kind'] == 'video' and rot % 360 != 0:
                if os.environ.get('MONTAGE_FORCE_ROTATED_NORMALIZE') == '1':
                    need_rot_norm = True
                else:
                    render_mode = str(os.environ.get('MONTAGE_RENDER_ENGINE') or '').strip().lower()
                    cfg_engine = str((cfg.get('render') or {}).get('engine') or '').strip().lower()
                    if render_mode == 'hyperframes' or cfg_engine == 'hyperframes':
                        need_rot_norm = True
                    else:
                        tmpl_cfg = cfg.get('template') or {}
                        tmpl_id = tmpl_cfg.get('id')
                        if tmpl_id:
                            try:
                                import style_registry as sr
                                entry = sr.get_video(tmpl_id) if sr.video_exists(tmpl_id) else tmpl_cfg.get('_frozenEntry')
                                if isinstance(entry, dict):
                                    vspec = entry.get('videoSpec') or {}
                                    if entry.get('animated') or vspec.get('animated') or entry.get('renderEngine') == 'hyperframes':
                                        need_rot_norm = True
                            except Exception:
                                pass
            if is_heif or need_rot_norm:
                working_src, normalized = ensure_compatible_media(
                    orig,
                    row['sha256'],
                    norm_cache_dir,
                    rotation=rot,
                    expected_w=int(row.get('width') or 0),
                    expected_h=int(row.get('height') or 0),
                )
            ext=working_src.suffix.lower();dest=job/'assets/footage'/(row['sha256'][:12]+('-norm' if normalized else '')+ext)
            if not dest.is_file() and os.environ.get('MONTAGE_WORKBENCH_DELIVERY'):
                tasks = project_root()/'.montage/workbench/tasks'
                if working_src.is_relative_to(tasks) and source_root.is_relative_to(tasks):
                    from publish_assets import link_or_copy
                    link_or_copy(working_src,dest)
                else:
                    from shared_cache import SharedCache
                    SharedCache(project_root()).share_immutable(working_src,dest,job,namespace='assets')
            else:
                copy_asset(working_src,dest)
            is_fb = bool(s.get('isFallback'))
            match_kind = s.get('match') or ('context' if is_fb else None)
            shot={'id':f'shot-{len(shots):02}','asset':str(dest.relative_to(job)),'start':st,'end':end,'duration':end-st,'sourceStart':src_start,'positionY':s.get('positionY',50),'description':s['description'],'sentenceIndex':si}
            if match_kind:
                shot['match'] = match_kind
            if is_fb:
                shot['isFallback'] = True
            shots.append(shot)
            spans.append((st, end - st, match_kind, is_fb))
            ledger.append({'file':shot['asset'],'source':str(orig),'sha256':row['sha256'],'kind':row['kind'],'modified':normalized})
        if fitted_windows:
            prev_shot_group = scene_groups.get(fitted_windows[-1][0]['path'])
        sentence_shot_spans[si] = spans
    write(job/'shot-list.json',shots);write(job/'asset-sources.json',ledger)
    from content_review import shot_audit
    shot_audit(job)
    (job/'source-description.txt').write_text(json.dumps(plan['institution'],ensure_ascii=False)+'\n'+(job/'source-text.txt').read_text(encoding='utf-8'), encoding='utf-8')
    inst=plan['institution'];reference=cfg['typography'].get('reference_identity')==inst and bool(cfg['typography'].get('reference_asset'))
    write(job/'institution.json',{**inst,'headerMode':'reference' if reference else 'dynamic'})
    match=[{'family':'Project body font' if cfg['typography'].get('body_font') else 'LXGW WenKai','file':str(font),'index':cfg['typography']['collection_index'],'stroke':1,'angle':0,'tracking':4}]
    write(job/'orange-font-match.json',match)
    # Fresh subsets must include the new institution and narration, not the previous project's glyph set.
    for f in ('OrangeRounded.woff2','OrangeLabel.woff2'):(job/'assets/fonts'/f).unlink(missing_ok=True)
    chapters=[]
    guard_labels = bool(os.environ.get('MONTAGE_WORKBENCH_DELIVERY')) or any(
        isinstance(sh, dict) and ('match' in sh or 'isFallback' in sh)
        for s in plan['sentences'] for sh in (s.get('shots') or [])
    )
    def _push_chapter(st, du, lb):
        if not lb or du <= 0.05:
            return
        if chapters and chapters[-1][2] == lb and abs((chapters[-1][0] + chapters[-1][1]) - st) < 0.08:
            chapters[-1][1] += du
        else:
            chapters.append([st, du, lb])
    total_sentences = len(plan['sentences'])
    for i,s in enumerate(plan['sentences']):
        st,du,lb=boundaries[i],boundaries[i+1]-boundaries[i],str(s.get('label') or '').strip()
        if not guard_labels:
            if not lb:
                continue
            if is_off_domain_chapter_label(lb):
                lb = infer_body_chapter_label(s.get('text', ''), lb)
            if chapters and chapters[-1][2]==lb:chapters[-1][1]+=du
            else:chapters.append([st,du,lb])
            continue
        kind = str(s.get('kind') or ('hook' if i == 0 else 'fact')).strip().lower()
        normalized_lb = normalize_chapter_label(
            lb,
            kind=kind,
            index=i,
            total=total_sentences,
            sentence_text=s.get('text', ''),
        )
        if not normalized_lb:
            continue
        _push_chapter(st, du, normalized_lb)
    timeline={'duration':total,'voiceStart':offset,'voiceDuration':duration,'audio':'assets/voice/narration-master.wav','audioSha256':sha(voice_dir/'narration-master.wav'),'rawAudio':'assets/voice/narration.mp3','rawAudioSha256':sha(raw),'constantGainDB':gain,'speaker':cfg['voice']['speaker'],'speechRate':cfg['voice']['speech_rate'],'outroStart':total,'outroDuration':0,'holdLastCaption':True,'chapters':chapters}
    write(job/'natural-timeline.json',timeline)
    if cfg['music'].get('enabled') and cfg['music'].get('resource'):
        music_path=cfg['music']['resource'];music_path=Path(music_path) if Path(music_path).is_absolute() else project_root()/music_path
        if not music_path.exists():raise RuntimeError('Configured music resource missing; select a local licensed track in settings.music.resource')
        music_duration=float(probe(music_path)['format']['duration'])
        loop=[]
        if music_duration<total:
            if music_duration<=0 or not os.environ.get('MONTAGE_WORKBENCH_DELIVERY'):
                raise RuntimeError('Music is shorter than narration; choose a longer local track')
            loop=['-stream_loop','-1']
        (job/'assets/music').mkdir(exist_ok=True)
        bed_wav = job / 'assets/music/bed.wav'
        bed_meta_path = job / 'assets/music/bed.meta.json'
        bed_sig = {'musicSha256': sha(music_path), 'total': round(float(total), 4), 'gainDb': float(cfg['music']['static_gain_db'])}
        bed_cached = False
        if bed_wav.is_file() and bed_meta_path.is_file():
            try:
                if read(bed_meta_path) == bed_sig:
                    bed_cached = True
            except Exception:
                bed_cached = False
        if not bed_cached:
            run(['ffmpeg','-y','-v','error',*loop,'-i',music_path,'-t',total,'-af',f"volume={cfg['music']['static_gain_db']}dB",'-ar','48000','-ac','2','-c:a','pcm_s16le',bed_wav])
            write(bed_meta_path, bed_sig)
        bgm={'enabled':True,'audio':'assets/music/bed.wav','duration':total,'data-fx-chain':{'version':1,'nodes':[{'type':'gain','id':'outro-lift','params':{'gain':0}}]},'data-fx-carve':{'enabled':True,'sources':['female-narration'],'strength':cfg['music']['carve_strength']},'data-automation':{'version':1,'lanes':[{'target':'volume','points':[{'t':0,'v':0},{'t':cfg['music']['fade_in'],'v':1},{'t':max(cfg['music']['fade_in'],total-cfg['music']['fade_out']),'v':1},{'t':total,'v':0}]},{'target':'fx.outro-lift.gain','points':[{'t':0,'v':cfg['music']['speech_gain_db']},{'t':total,'v':cfg['music']['speech_gain_db']}]}]}}
    else:bgm={'enabled':False}
    write(job/'bgm-timeline.json',bgm)
    mode=cfg['avatar']['mode'];indices=[]
    if mode not in ('off','opening','closing','both'):raise ValueError('avatar.mode must be off/opening/closing/both')
    if mode in ('opening','both'):indices.append(0)
    if mode in ('closing','both') and len(ranges)-1 not in indices:indices.append(len(ranges)-1)
    avatars=[]
    max_opening=cfg['avatar'].get('max_opening_seconds',10.0)
    min_opening=cfg['avatar'].get('min_opening_seconds',4.2)
    prebaked_pair = _resolve_prebaked_opening(job, plan, cfg) if v.get('prebakedOpening') else None
    for si in indices:
        first,last=ranges[si];prev_end=chars[first-1]['end'] if first else 0
        start=0 if si==0 else max(prev_end+.02,chars[first]['start']-cfg['avatar']['sentence_padding'])
        use_prebaked = bool(si == 0 and prebaked_pair is not None)
        if use_prebaked:
            pre_dir, pre_manifest = prebaked_pair
            pre_open_dur = float(v['prebakedOpening'].get('effectiveOpeningDuration') or v['prebakedOpening'].get('openingDuration') or pre_manifest.get('voiceDurationSeconds') or pre_manifest.get('durationSeconds'))
            pre_vid_dur = float(pre_manifest.get('durationSeconds') or pre_open_dur)
            next_start = chars[ranges[1][0]]['start'] if len(ranges) > 1 and ranges[1][0] < len(chars) else duration
            end = min(duration, pre_vid_dur, math.ceil(pre_open_dur * fps) / fps)
            if next_start > 0.2:
                end = min(end, math.floor((next_start - 0.02) * fps) / fps)
            avatar_text = strip_parenthetical(plan['sentences'][0]['text']).strip()
            last_char_end = chars[min(last, len(chars)) - 1]['end']
        elif si==0:
            cut,end,avatar_text=_resolve_opening_avatar_window(
                plan['sentences'],ranges,chars,duration,fps,max_opening,min_opening
            )
            last_char_end=chars[min(cut,len(chars))-1]['end']
        else:
            end=duration if si==len(ranges)-1 else min(math.ceil((chars[last-1]['end']+.16)*fps)/fps,chars[last]['start']-.02)
            avatar_text=plan['sentences'][si]['text']
            last_char_end=chars[last-1]['end']
        start=math.floor(start*fps)/fps;ident='opening' if si==0 else 'closing';out=job/'assets'/('avatar-'+ident);out.mkdir(exist_ok=True)
        if use_prebaked:
            pre_dir, pre_manifest = prebaked_pair
            pre_files = pre_manifest['files']
            copy_asset(pre_dir / pre_files['driver']['name'], out / 'driver.wav')
            src_folder = out / 'prebaked-source'
            src_folder.mkdir(exist_ok=True)
            copied_raw = copy_asset(pre_dir / pre_files['rawVideo']['name'], src_folder / 'source.mp4')
            prov_align_entry = pre_files.get('providerAlignment') or pre_files.get('alignment')
            copied_align = copy_asset(pre_dir / prov_align_entry['name'], src_folder / 'alignment.json')
            review_frames = []
            for fk in sorted(k for k in pre_files if k.startswith('frame-')):
                cf = copy_asset(pre_dir / pre_files[fk]['name'], src_folder / pre_files[fk]['name'])
                review_frames.append(str(cf))
            e = read(job / 'avatar-engine.json')
            portrait = Path(e['image'])
            avatar_key = digest({'pcm': pcm_sha(out / 'driver.wav'), 'portrait': sha(portrait), 'avatar': e['avatar'], 'resource': e['avatar']['req_key'], 'connection': cfg.get('person', {}).get('connection'), 'project': str(project_root())})
            raw_sha = sha(copied_raw)
            write(out / 'generation-source.json', {
                'cacheKey': avatar_key,
                'video': str(copied_raw),
                'videoSha256': raw_sha,
                'taskId': pre_manifest.get('taskId') or '',
                'run': str(src_folder),
                'alignment': str(copied_align),
                'driverPcmSha256': pcm_sha(out / 'driver.wav'),
                'visualReviewFrames': review_frames,
                'visualReviewPending': False,
                'reusedVerifiedGeneration': True,
                'prebaked': True,
                'prebakedFingerprint': pre_manifest['fingerprint'],
            })
            outlined_target = copy_asset(pre_dir / pre_files['outlinedVideo']['name'], out / 'avatar-outlined.webm')
            cutout_key = digest({'video': raw_sha, 'outlineScript': sha(SKILL / 'scripts/outline_presenter.py'), 'matte': 'u2net_human_seg', 'size': [320, 440]})
            write(out / 'cutout-source.json', {
                'cacheKey': cutout_key,
                'file': str(outlined_target),
                'sha256': sha(outlined_target),
                'cropMode': pre_manifest.get('cropMode', 'default'),
                'stability': pre_manifest.get('stability') or {},
                'prebaked': True,
            })
            if pre_manifest.get('stability'):
                write(out / 'outline-verification.json', {
                    'cropMode': pre_manifest.get('cropMode', 'default'),
                    'stability': pre_manifest.get('stability'),
                    'prebaked': True,
                })
        else:
            run(['ffmpeg','-y','-v','error','-ss',start,'-i',raw,'-t',end-start,'-vn','-ar','24000','-ac','1','-c:a','pcm_s16le',out/'driver.wav'])
        is_last=si==len(ranges)-1 and si!=0;display_end=total if is_last else offset+end
        avatars.append({'id':ident,'video':str((out/'avatar-outlined.webm').relative_to(job)),'audio':str((out/'driver.wav').relative_to(job)),'start':offset+start,'duration':display_end-offset-start,'x':avatar_x,'y':cfg['avatar']['bottom']-cfg['avatar']['height'],'width':cfg['avatar']['width'],'height':cfg['avatar']['height'],'fadeIn':cfg['avatar']['fade_in'],'fadeOut':0 if is_last else min(cfg['avatar']['fade_out'],max(.04,end-last_char_end)),'text':avatar_text,'sourceNarrationStart':start,**({'prebaked':True} if use_prebaked else {})})
    write(job/'avatars.json',avatars)
    write(job/'build-inputs.json',{'planSha256':sha(job/'plan.json'),'voiceSha256':v['sha256'],'sourceHashes':{p:r['sha256'] for p,r in files.items()},'noPostTtsTimeStretch':True})
    state(job,phase='timed',next='avatars',duration=total)
    compose(job)
    return {'duration':total,'shots':len(shots),'captions':len(read(job/'captions.json')),'avatarWindows':[[a['start'],a['start']+a['duration']] for a in avatars]}

def compose(job):
    settings(job)
    from compose_fullscreen import compose as compose_fullscreen
    compose_fullscreen(job)
    from cover import attach
    attach(job)
