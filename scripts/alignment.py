"""One numeral-aware mapping shared by speech QA, build and caption reflow."""
import difflib
import re


def _per_char_phonemes(text, phonemes):
    keys = []
    for ch in text:
        ph = phonemes(ch)
        keys.append(ph[0] if ph else ch)
    return keys


def _arabic_numeral_spans(raw_text, clean):
    """Return list of (start_idx, end_idx) character ranges in clean(raw_text) originating from Arabic digits."""
    # Remove parenthetical notes first so index aligns with clean(raw_text).
    text = str(raw_text or '')
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r'（[^（）]*）|\([^()]*\)', '', text)
    spans = []
    cursor = 0
    pos = 0
    pattern = re.compile(r'\d{4}(?=年)|\d+\.\d+|\d+')
    for m in pattern.finditer(text):
        prefix = text[pos:m.start()]
        cursor += len(clean(prefix))
        token = m.group(0)
        if re.fullmatch(r'\d{4}', token) and text[m.end():m.end() + 1] == '年':
            spoken = clean(token + '年')[:-1]
        else:
            spoken = clean(token)
        if spoken:
            spans.append((cursor, cursor + len(spoken)))
            cursor += len(spoken)
        pos = m.end()
    return spans


def _map_dialect_characters(raw_chars, expected, raw_text, clean, phonemes):
    if not raw_chars or not expected:
        raise ValueError('词级映射与原稿不一致；查看 alignment-check.json 的 numericMapping，不删除数字或重配音绕过。')
    actual = ''.join(c['c'] for c in raw_chars)
    exp_keys = _per_char_phonemes(expected, phonemes)
    act_keys = _per_char_phonemes(actual, phonemes)
    opcodes = difflib.SequenceMatcher(None, exp_keys, act_keys, autojunk=False).get_opcodes()
    mapped = []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == 'insert':
            continue
        ne = i2 - i1
        na = j2 - j1
        if tag == 'equal' or (tag == 'replace' and ne == na):
            for k in range(ne):
                src = raw_chars[j1 + k]
                mapped.append({
                    'c': expected[i1 + k],
                    'start': src['start'],
                    'end': src['end'],
                    'numberGroup': src['numberGroup'],
                })
        elif tag == 'replace':
            t0 = raw_chars[j1]['start']
            t1 = max(t0, raw_chars[j2 - 1]['end'])
            groups = {raw_chars[j]['numberGroup'] for j in range(j1, j2)}
            shared_ng = next(iter(groups)) if len(groups) == 1 and None not in groups else None
            for k in range(ne):
                if shared_ng is not None:
                    a, b = t0, t1
                else:
                    a = t0 + (t1 - t0) * k / ne
                    b = t0 + (t1 - t0) * (k + 1) / ne
                mapped.append({'c': expected[i1 + k], 'start': a, 'end': b, 'numberGroup': shared_ng})
        elif tag == 'delete':
            t_prev = raw_chars[j1 - 1]['end'] if j1 > 0 else raw_chars[0]['start']
            t_next = raw_chars[j1]['start'] if j1 < len(raw_chars) else raw_chars[-1]['end']
            if t_next > t_prev:
                for k in range(ne):
                    a = t_prev + (t_next - t_prev) * k / ne
                    b = t_prev + (t_next - t_prev) * (k + 1) / ne
                    mapped.append({'c': expected[i1 + k], 'start': a, 'end': b, 'numberGroup': None})
            elif mapped and mapped[-1]['numberGroup'] is None and mapped[-1]['end'] > mapped[-1]['start']:
                t0, t1 = mapped[-1]['start'], mapped[-1]['end']
                total_n = 1 + ne
                mapped[-1]['end'] = t0 + (t1 - t0) / total_n
                for k in range(ne):
                    a = t0 + (t1 - t0) * (k + 1) / total_n
                    b = t0 + (t1 - t0) * (k + 2) / total_n
                    mapped.append({'c': expected[i1 + k], 'start': a, 'end': b, 'numberGroup': None})
            else:
                for k in range(ne):
                    mapped.append({'c': expected[i1 + k], 'start': t_prev, 'end': t_prev, 'numberGroup': None})
    if len(mapped) != len(expected):
        raise ValueError('词级映射与原稿不一致；查看 alignment-check.json 的 numericMapping，不删除数字或重配音绕过。')
    # Ensure Arabic numeral spans never split across subtitle boundaries even if ASR spelled them in Chinese.
    next_group = max((c['numberGroup'] for c in mapped if c['numberGroup'] is not None), default=-1) + 1
    for a_idx, b_idx in _arabic_numeral_spans(raw_text, clean):
        if not (0 <= a_idx < b_idx <= len(mapped)):
            continue
        existing = {mapped[idx]['numberGroup'] for idx in range(a_idx, b_idx)}
        if len(existing) == 1 and None not in existing:
            continue
        span_start = mapped[a_idx]['start']
        span_end = max(span_start, mapped[b_idx - 1]['end'])
        gid = next_group
        next_group += 1
        for idx in range(a_idx, b_idx):
            mapped[idx]['start'] = span_start
            mapped[idx]['end'] = span_end
            mapped[idx]['numberGroup'] = gid
    return mapped


def _split_clean_clauses(raw_text, clean):
    text = str(raw_text or '')
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r'（[^（）]*）|\([^()]*\)', '', text)
    clauses = []
    for part in re.split(r'[，,；;：:。！？!?]+', text):
        cleaned = clean(part)
        if cleaned:
            clauses.append((part.strip(), cleaned))
    return clauses


def _clamp_span_bounds(mapped, span_start, span_end):
    if not mapped:
        return
    g0 = mapped[0].get('numberGroup')
    if g0 is None:
        mapped[0]['start'] = min(mapped[0]['start'], span_start)
        mapped[0]['end'] = max(mapped[0]['start'], mapped[0]['end'])
    else:
        s0 = min(mapped[0]['start'], span_start)
        for item in mapped:
            if item.get('numberGroup') != g0:
                break
            item['start'] = s0
    gn = mapped[-1].get('numberGroup')
    if gn is None:
        mapped[-1]['end'] = max(mapped[-1]['end'], span_end)
        mapped[-1]['start'] = min(mapped[-1]['start'], mapped[-1]['end'])
    else:
        en = max(mapped[-1]['end'], span_end)
        for item in reversed(mapped):
            if item.get('numberGroup') != gn:
                break
            item['end'] = en


def map_display_characters(spoken_chars, expected_clean, raw_display_text, clean, phonemes, *, group_offset=0, raw_spoken_text=None, allow_short_fallback=False, warnings=None):
    """Map spoken character timings to a parallel standard-Mandarin display subtitle sentence."""
    if not expected_clean:
        if allow_short_fallback:
            if isinstance(warnings, list):
                warnings.append('普通话字幕为空，已自动回退使用原口播字幕，建议成片复核。')
            return [{**c, 'numberGroup': (c['numberGroup'] + group_offset) if c.get('numberGroup') is not None else None} for c in spoken_chars]
        raise ValueError('标准普通话字幕不能为空。')
    short_subtitle = len(spoken_chars) >= 10 and len(expected_clean) < len(spoken_chars) * 0.72
    if short_subtitle and not allow_short_fallback:
        raise ValueError(
            f'标准普通话字幕字数（{len(expected_clean)} 字）明显少于原口播（{len(spoken_chars)} 字），'
            '存在漏句导致字幕断档风险；请补全 subtitleText 后重新构建。'
        )
    if short_subtitle and isinstance(warnings, list):
        warnings.append(
            f'标准普通话字幕字数（{len(expected_clean)} 字）明显少于原口播（{len(spoken_chars)} 字），'
            '已按整句时间区间安全降级对齐，建议成片复核该句字幕。'
        )
    mapped = None
    if raw_spoken_text and not short_subtitle:
        spk_clauses = _split_clean_clauses(raw_spoken_text, clean)
        sub_clauses = _split_clean_clauses(raw_display_text, clean)
        if (
            len(spk_clauses) >= 2
            and len(spk_clauses) == len(sub_clauses)
            and sum(len(c[1]) for c in spk_clauses) == len(spoken_chars)
            and sum(len(c[1]) for c in sub_clauses) == len(expected_clean)
        ):
            pieces = []
            s_cur = 0
            local_offset = 0
            for (_, s_cl), (d_raw, d_cl) in zip(spk_clauses, sub_clauses):
                s_slice = spoken_chars[s_cur:s_cur + len(s_cl)]
                s_cur += len(s_cl)
                part = _map_dialect_characters(s_slice, d_cl, d_raw, clean, phonemes)
                _clamp_span_bounds(part, s_slice[0]['start'], s_slice[-1]['end'])
                if local_offset:
                    for item in part:
                        if item.get('numberGroup') is not None:
                            item['numberGroup'] = item['numberGroup'] + local_offset
                max_g = max((item['numberGroup'] for item in part if item.get('numberGroup') is not None), default=local_offset - 1)
                local_offset = max(local_offset, max_g + 1)
                pieces.extend(part)
            if len(pieces) == len(expected_clean):
                mapped = pieces
    if mapped is None:
        mapped = _map_dialect_characters(spoken_chars, expected_clean, raw_display_text, clean, phonemes)
    _clamp_span_bounds(mapped, spoken_chars[0]['start'], spoken_chars[-1]['end'])
    if group_offset:
        for item in mapped:
            if item.get('numberGroup') is not None:
                item['numberGroup'] = item['numberGroup'] + group_offset
    return mapped


NUMERAL_CHARS = frozenset('零〇一二两三四五六七八九十百千万亿点0123456789')
NUMERAL_SYLLABLES = frozenset((
    'ling', 'yi', 'er', 'liang', 'san', 'si', 'wu', 'liu', 'qi', 'ba', 'jiu',
    'shi', 'bai', 'qian', 'wan', 'dian',
))
_MEASURE_FOLLOWERS = frozenset('百千万亿个位家张间条座层排栋米岁年月天日分秒点元块折号排')
_MEASURE_PREFIX_WORDS = ('公里', '小时', '分钟', '平方', '平米', '号线', '张床', '间房', '个人', '万元')


def fuzzy_phonetic_skeleton(syllable, *, allow_retroflex=True, allow_ln=True, allow_nasal=True):
    """Normalize Mandarin retroflex (zh/z, ch/c, sh/s), l/n initials, and front/back nasals."""
    s = str(syllable or '').lower()
    if allow_retroflex:
        for prefix, repl in (('zh', 'z'), ('ch', 'c'), ('sh', 's')):
            if s.startswith(prefix):
                s = repl + s[2:]
                break
    if allow_ln and s.startswith('n') and len(s) > 1:
        s = 'l' + s[1:]
    if allow_nasal:
        for suffix in ('ing', 'eng', 'ang'):
            if s.endswith(suffix):
                return s[:-1]
    return s


# Backward-compatible alias for internal callers.
_fuzzy_phonetic_skeleton = fuzzy_phonetic_skeleton


def fuzzy_syllable_match(expected_char, expected_syl, actual_syl):
    """Return (matched, is_numeral_fuzzy).

    - Non-numeral characters tolerate retroflex (zh/ch/sh<->z/c/s), l/n initial confusion,
      and front/back nasals (in/ing, en/eng, an/ang).
    - Numeral characters STRICTLY forbid numeral-to-numeral collisions and retroflex confusion
      (e.g. 十 shi <-> 四 si is always rejected), while allowing l/n or non-colliding nasal
      ASR transcriptions into non-numeral homophones (e.g. 两->娘, 六->牛, 零->宁) and flagging
      them so real numeric contexts receive a listening notice.
    """
    ep = str(expected_syl or '').lower()
    ap = str(actual_syl or '').lower()
    if ep == ap:
        return True, False
    if expected_char in NUMERAL_CHARS:
        if ap in NUMERAL_SYLLABLES:
            return False, False
        ok = (
            fuzzy_phonetic_skeleton(ep, allow_retroflex=False, allow_ln=True, allow_nasal=True)
            == fuzzy_phonetic_skeleton(ap, allow_retroflex=False, allow_ln=True, allow_nasal=True)
        )
        return ok, ok
    ok = fuzzy_phonetic_skeleton(ep) == fuzzy_phonetic_skeleton(ap)
    return ok, False


def is_real_numeric_context(normalized_text, idx):
    """Distinguish true numeric quantities (6公里, 2019年, 两百张) from place/noun uses of 两 (两江新区)."""
    if not (0 <= idx < len(normalized_text)):
        return False
    ch = normalized_text[idx]
    if ch not in NUMERAL_CHARS:
        return False
    if ch != '两':
        return True
    prev_ch = normalized_text[idx - 1] if idx > 0 else ''
    next_ch = normalized_text[idx + 1] if idx + 1 < len(normalized_text) else ''
    if prev_ch in NUMERAL_CHARS or next_ch in NUMERAL_CHARS:
        return True
    if next_ch in _MEASURE_FOLLOWERS:
        return True
    tail = normalized_text[idx + 1:idx + 3]
    return any(tail.startswith(w) for w in _MEASURE_PREFIX_WORDS)


def _fuzzy_phonetic_equal(actual, expected, phonemes):
    if len(actual) != len(expected):
        return False
    act_ph = _per_char_phonemes(actual, phonemes)
    exp_ph = _per_char_phonemes(expected, phonemes)
    if len(act_ph) != len(exp_ph) or len(exp_ph) != len(expected):
        return False
    for ch, ap, ep in zip(expected, act_ph, exp_ph):
        matched, _ = fuzzy_syllable_match(ch, ep, ap)
        if not matched:
            return False
    return True


def character_map(data, text, clean, phonemes):
    words=[w for row in data['segments'] for w in row.get('words',[])]
    groups=[];i=0
    while i<len(words):
        word=words[i];raw=word['word'];end=word['end'];j=i+1
        numeric=bool(re.search(r'\d',raw))
        if numeric:
            while j<len(words) and re.search(r'[\d.]\s*$',raw) and re.match(r'\s*[\d.]',words[j]['word']) and words[j]['start']-end<.35:
                raw=raw.strip()+words[j]['word'].strip();end=words[j]['end'];j+=1
        following=words[j]['word'] if j<len(words) else ''
        letters=clean(raw+'年')[:-1] if re.search(r'\d{4}\s*$',raw) and following.lstrip(' ,，、').startswith('年') else clean(raw)
        groups.append((letters,float(word['start']),float(end),numeric));i=j
    chars=[]
    for group,(letters,start,end,numeric) in enumerate(groups):
        for k,c in enumerate(letters):
            # Numerals retain their measured group interval, never invented intra-number timing.
            a,b=(start,end) if numeric else (start+(end-start)*k/len(letters),start+(end-start)*(k+1)/len(letters))
            chars.append({'c':c,'start':a,'end':b,'numberGroup':group if numeric else None})
    actual=''.join(c['c'] for c in chars);expected=clean(text)
    if len(actual)==len(expected) and phonemes(actual)==phonemes(expected):
        for idx, ch in enumerate(expected):
            chars[idx]['c'] = ch
        return chars
    if _fuzzy_phonetic_equal(actual, expected, phonemes):
        for idx, ch in enumerate(expected):
            chars[idx]['c'] = ch
        return chars
    if data.get('alignmentMode') in ('dialect', 'mandarin-low-interrupt') or data.get('dialect') or data.get('passed'):
        return _map_dialect_characters(chars, expected, text, clean, phonemes)
    raise ValueError('词级映射与原稿不一致；查看 alignment-check.json 的 numericMapping，不删除数字或重配音绕过。')


def safe_boundary(chars, index):
    return index<=0 or index>=len(chars) or chars[index].get('numberGroup') is None or chars[index].get('numberGroup')!=chars[index-1].get('numberGroup')


def join_caption_lines(lines):
    """Join caption lines without fusing adjacent decimal digits (ASCII or full-width) after stripped line breaks."""
    parts = [str(line) for line in lines if str(line)]
    if not parts:
        return ''
    out = parts[0]
    for nxt in parts[1:]:
        if out[-1].isdecimal() and nxt[0].isdecimal():
            out += ' ' + nxt
        else:
            out += nxt
    return out
