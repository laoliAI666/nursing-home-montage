"""Locked-size glyph measurement and lossless caption reflow for full-frame templates."""
import copy, math, re
from functools import lru_cache
from pathlib import Path
from fontTools.ttLib import TTFont
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.transformPen import TransformPen
from alignment import join_caption_lines


_GLYPH_FALLBACKS = {
    '—': '-', '–': '-', '―': '-', '•': '·', '…': '.',
    '「': '（', '」': '）', '『': '（', '』': '）',
    '“': '"', '”': '"', '‘': "'", '’': "'",
    '\u200b': '', '\ufeff': '', '\xa0': ' ',
}


_READONLY_TTFONT_CACHE = {}


def _load_readonly_ttfont(font, index):
    p = Path(font).resolve()
    try:
        st = p.stat()
        key = (str(p), st.st_mtime_ns, st.st_size, index)
    except OSError:
        key = None
    if key is not None and key in _READONLY_TTFONT_CACHE:
        return _READONLY_TTFONT_CACHE[key]
    tf = TTFont(str(p), fontNumber=index) if index is not None else TTFont(str(p))
    entry = (tf, tf.getGlyphSet(), tf.getBestCmap() or {}, tf['head'].unitsPerEm)
    if key is not None:
        if len(_READONLY_TTFONT_CACHE) > 24:
            _READONLY_TTFONT_CACHE.clear()
        _READONLY_TTFONT_CACHE[key] = entry
    return entry


class Typography:
    def __init__(self, font, index, spec):
        self.font, self.gs, self.cm, self.units = _load_readonly_ttfont(font, index)
        self.spec = spec

    def bounds(self,text,focus='',row=0,*,style_row=None):
        spec=self.spec;pen=BoundsPen(self.gs);advance=0
        start=text.find(focus) if focus else -1
        has_fallback_glyph=False
        for i,c in enumerate(text):
            size=spec['font_size']*(spec['focus_ratio'] if start>=0 and start<=i<start+len(focus) else 1)
            ch=c
            if ord(ch) not in self.cm:
                mapped=_GLYPH_FALLBACKS.get(ch)
                if mapped == '':
                    continue
                if mapped and len(mapped)==1 and ord(mapped) in self.cm:
                    ch=mapped
            if ord(ch) not in self.cm:
                has_fallback_glyph=True
                advance+=size*(0.58 if ord(c)<128 else 1.0)+spec['tracking']
                continue
            scale=size/self.units;k=math.tan(math.radians(spec['angle']));glyph=self.cm[ord(ch)]
            self.gs[glyph].draw(TransformPen(pen,(scale,0,k*scale,-scale,advance,0)))
            advance+=self.font['hmtx'][glyph][0]*scale+spec['tracking']
        b=pen.bounds or (0,-spec['font_size'],advance,0)
        if has_fallback_glyph and advance>b[2]:
            b=(b[0],min(b[1],-spec['font_size']),advance,b[3])
        sx,sy=spec['scales'][row if style_row is None else style_row];cw,ch=spec.get('measurement_canvas',[1080,1920])
        # Reference SVG coordinates include canvas conversion. Judge the final pixel ratio.
        if sx<=0 or sy<=0 or abs((sx*1080/cw)/(sy*1920/ch)-1)>.05:
            raise ValueError('字幕必须保持字形比例，不能使用明显横纵不等的缩放。')
        tx=cw/2-sx*(b[0]+b[2])/2;y=spec['baselines'][row]
        margin=max(6,spec['stroke']/2+1)
        rect=[(tx+sx*b[0]-margin)*1080/cw,(y+sy*b[1]-7)*1920/ch,(tx+sx*b[2]+margin)*1080/cw,(y+sy*b[3]+10)*1920/ch]
        return b,tx,rect

    def fits(self,text,focus='',row=0,*,style_row=None):
        r=self.bounds(text,focus if focus in text else '',row,style_row=style_row)[2]
        return r[2]-r[0]<=self.spec['max_width']+1e-6


def boundaries(text,focus,protected=()):
    blocked=set()
    spans=[m.span() for m in re.finditer(r'[0-9零〇一二两三四五六七八九十百千万亿点]+(?:\.[0-9]+)?(?:平方米|养老床位|张床位|小时|分钟|号线|平方|公里|床位|秒|天|年|月|家|岁|万|元|米|㎡|%|％)?',text)]
    for term in protected:
        spans.extend(m.span() for m in re.finditer(re.escape(term),text))
    if focus:
        start=text.find(focus)
        if start>=0:spans.append((start,start+len(focus)))
    for start,end in spans:blocked.update(range(start+1,end))
    return [i for i in range(1,len(text)+1) if i not in blocked]


RIGHT_ATTACH_CHARS = '的得地把和与在及跟向从也并且或还可将由为给让被对按以多专每各近约超仅只共'
LEFT_ATTACH_CHARS = '的得地了着过呢吗啊里中上下等'
RIGHT_ATTACH_TERMS = (
    '专属', '独立', '专业', '各类', '各种', '多个', '多家', '多种',
    '不同', '以及', '并且', '而且', '或者', '还有', '不仅', '还能', '可以',
    '能够', '配有', '设有', '采用', '结合', '主打', '针对', '适合', '覆盖',
    '涵盖', '包括', '紧邻', '位于', '拥有', '提供', '专门', '特别', '主要',
)
RIGHT_ATTACH_POS = frozenset(('c', 'p', 'b', 'd', 'uj', 'ud', 'uv', 'uz_none'))


def _token_spans(text, intact=()):
    """Segment text with jieba.posseg while locking intact atomic terms."""
    import jieba.posseg as pseg

    raw_tokens = []
    pos = 0
    for item in pseg.cut(text):
        word = item.word
        end = pos + len(word)
        raw_tokens.append((word, item.flag, pos, end))
        pos = end

    protected_spans = []
    for term in intact:
        if not term:
            continue
        for m in re.finditer(re.escape(term), text):
            protected_spans.append(m.span())

    # Remove interior indices of protected atomic spans so jieba single-char splits
    # inside unknown brand names (e.g. 椿萱|茂) never look like valid word edges.
    protected_interior = set()
    for start, end in protected_spans:
        protected_interior.update(range(start + 1, end))

    word_edges = {0, len(text)}
    multi_word_starts = set()
    tokens_ending_at = {}
    for word, flag, start, end in raw_tokens:
        if start not in protected_interior:
            word_edges.add(start)
        if end not in protected_interior:
            word_edges.add(end)
        if end - start >= 2 and start not in protected_interior:
            multi_word_starts.add(start)
        if end not in protected_interior:
            tokens_ending_at[end] = (word, flag, start)

    for start, end in protected_spans:
        word_edges.add(start)
        word_edges.add(end)
        if end - start >= 2:
            multi_word_starts.add(start)
        tokens_ending_at[end] = (text[start:end], 'nt', start)

    return word_edges, multi_word_starts, tokens_ending_at


def _is_dangling_cut(text, i, multi_word_starts, tokens_ending_at, protected_spans=()):
    """Return True if breaking at index i leaves a right-attaching modifier/particle
    at line/card tail or a left-attaching particle stranded at line/card head."""
    if not 0 < i < len(text):
        return False
    if text[i - 1] in RIGHT_ATTACH_CHARS:
        tok = tokens_ending_at.get(i)
        # Allow if the character is the end of a multi-char protected noun (e.g. 养老院 / 乐享365)
        if not (tok and tok[1] == 'nt' and len(tok[0]) >= 2):
            return True
    tok = tokens_ending_at.get(i)
    if tok:
        word, flag, _start = tok
        if word in RIGHT_ATTACH_TERMS:
            return True
        if flag in RIGHT_ATTACH_POS and word not in ('了', '着', '过'):
            return True
        if flag == 'm' and len(word) == 1 and word in '多每各双全数':
            return True
    if text[i] in LEFT_ATTACH_CHARS and i not in multi_word_starts:
        return True
    return False


def auto_caption_lines(text, typography, protected, clean, characters, offset):
    """Fit readable caption groups while keeping their spoken time boundaries."""
    from alignment import safe_boundary

    @lru_cache(maxsize=None)
    def fits(start, end, row):
        return typography.fits(text[start:end].strip(), row=row, style_row=0)

    parentheses = re.findall(r'（[^（）]+）|\([^()]+\)', text)
    intact = [term for term in (*protected, *parentheses) if term in text and typography.fits(term, style_row=0)]
    protected_edges = set(boundaries(text, '', intact))
    strict_cuts = [0, *boundaries(text, '')]
    strict_cuts = [i for i in strict_cuts if i in (0, len(text)) or (text[i] not in '）)、' and text[i - 1] not in '（(')]
    all_cuts = list(range(len(text) + 1))
    all_cuts = [i for i in all_cuts if i in (0, len(text)) or (text[i] not in '）)、' and text[i - 1] not in '（(')]
    # Protect interior of context-sensitive numerals (\d{4}年, \d+\.\d+, \d+) even on relaxed DP tiers
    # so clean(text[:i]) never drops decimals or flips 4-digit years (e.g. 2013年 -> 二千零一十三).
    atomic_num_interior = set()
    for m in re.finditer(r'\d{4}年|\d+\.\d+|\d+', text):
        atomic_num_interior.update(range(m.start() + 1, m.end()))
    safe_all_cuts = [i for i in all_cuts if i in (0, len(text)) or i not in atomic_num_interior]
    word_edges, multi_word_starts, tokens_ending_at = _token_spans(text, intact)
    aligned = {}
    prev_aligned = offset
    for i in range(len(text) + 1):
        val = offset + len(clean(text[:i]))
        if i in atomic_num_interior and val < prev_aligned:
            val = prev_aligned
        aligned[i] = val
        prev_aligned = max(prev_aligned, val)
    num_edges = set(boundaries(text, ''))

    def is_hanging(i):
        return _is_dangling_cut(text, i, multi_word_starts, tokens_ending_at)

    def pause_gap(i):
        """Return inter-character spoken silence (seconds) right after cut index i."""
        if not 0 < i < len(text):
            return 0.0
        idx = aligned[i]
        if 0 < idx < len(characters):
            return max(0.0, float(characters[idx]['start']) - float(characters[idx - 1]['end']))
        return 0.0

    def _solve(cand_cuts, *, require_safe_boundary=True, min_dur=0.2):
        def line_ends(start, row):
            for end in cand_cuts:
                if end <= start or aligned[end] == aligned[start]:
                    continue
                if not fits(start, end, row):
                    break
                yield end

        def cue_duration(start, end):
            a, b = aligned[start], aligned[end]
            if b <= a or a >= len(characters) or b > len(characters):
                return 0.0
            if require_safe_boundary and not safe_boundary(characters, b):
                return 0.0
            stop = characters[b - 1]['end'] + .2
            if b < len(characters):
                stop = min(stop, characters[b]['start'] - .025)
            return max(0.0, stop - characters[a]['start'])

        # Work backwards (Knuth-Plass-style DP):
        # 1) Avoid splitting protected atomic terms / numerals+units when possible (soft preference on relaxed tiers)
        # 2) Prefer whole word boundaries
        # 3) Avoid dangling modifiers/conjunctions/particles (card-end penalty 2x > intra-card 1x)
        # 4) Avoid sub-0.55s unreadable flashes
        # 5) Avoid 1-char orphans or ultra-short 2-char solo cards
        # 6) Minimize screen count, prefer breaking cards on natural ASR pauses (>=140ms), then balance lines.
        best = {len(text): ((0, 0, 0, 0, 0, 0, 0, 0, 0, 0), [])}
        for start in reversed(cand_cuts[:-1]):
            options = []
            for split in line_ends(start, 0):
                for end in (split, *line_ends(split, 1)):
                    if end not in best:
                        continue
                    dur = cue_duration(start, end)
                    if min_dur > 0 and dur <= min_dur:
                        continue
                    next_cost, after = best[end]
                    breaks = (end,) if end == split else (split, end)
                    lengths = [aligned[b] - aligned[a] for a, b in zip((start, *breaks), breaks)]
                    imbalance = abs(lengths[0] - lengths[1]) if len(lengths) == 2 else 0
                    card_end_hang = 2 if (end < len(text) and is_hanging(end)) else 0
                    inner_hang = 1 if (end != split and is_hanging(split)) else 0
                    non_pause_card_break = 0 if (end == len(text) or pause_gap(end) >= 0.14) else 1
                    cost = (
                        sum(i not in protected_edges for i in breaks),
                        sum(i not in num_edges for i in breaks),
                        sum(i not in word_edges for i in breaks),
                        card_end_hang + inner_hang,
                        int(dur < .55),
                        sum(n == 1 for n in lengths) + int(end == split and lengths[0] == 2),
                        1,
                        non_pause_card_break,
                        len(breaks),
                        imbalance,
                    )
                    lines = [text[a:b].strip().strip('、，,;；') or text[a:b].strip() for a, b in zip((start, *breaks), breaks)]
                    options.append((tuple(a + b for a, b in zip(cost, next_cost)), [lines, *after]))
            if options:
                best[start] = min(options, key=lambda item: item[0])
        return best[0][1] if 0 in best else None

    # Tier 1: optimal whole-word + intact-number layout
    result = _solve(strict_cuts, require_safe_boundary=True, min_dur=0.2)
    if result is not None:
        return result
    # Tier 2: allow breaking inside oversized protected terms while keeping atomic numerals/years/decimals intact
    for cand in (safe_all_cuts, all_cuts):
        result = _solve(cand, require_safe_boundary=True, min_dur=0.2)
        if result is not None:
            return result
    # Tier 3: also relax numeral-group timing boundary & brief-card threshold
    for cand in (safe_all_cuts, all_cuts):
        result = _solve(cand, require_safe_boundary=False, min_dur=0.0)
        if result is not None:
            return result
    # Tier 4: guaranteed greedy width-fit fallback (never emits empty-clean cards or aborts production)
    cards = []
    pos = 0
    n_text = len(text)
    while pos < n_text:
        pair = []
        for row in (0, 1):
            if pos >= n_text:
                break
            end = pos + 1
            while end < n_text and fits(pos, end + 1, row):
                end += 1
            while end > pos + 1 and end < n_text and end in atomic_num_interior and clean(text[pos:end - 1]):
                end -= 1
            if not clean(text[pos:end]):
                while end < n_text and not clean(text[pos:end]):
                    end += 1
            seg = text[pos:end].strip().strip('、，,;；') or text[pos:end].strip() or text[pos:end]
            if not clean(seg):
                if pair:
                    pair[-1] = pair[-1] + seg
                elif cards and cards[-1]:
                    cards[-1][-1] = cards[-1][-1] + seg
                else:
                    pair.append(seg)
            else:
                pair.append(seg)
            pos = end
        if pair:
            cards.append(pair)
    return cards or [[text]]


def wrap(text, focus, typography, *, protected=()):
    """Prefer existing semantic cues; find a two-line split without shrinking the font."""
    if typography.fits(text, focus):
        return [text]
    use_semantic = bool(protected)
    if use_semantic:
        intact = [term for term in protected if term and term in text and typography.fits(term, focus, 0)]
        word_edges, multi_word_starts, tokens_ending_at = _token_spans(text, intact)
        protected_edges = set(boundaries(text, focus, intact))
    choices = []
    for i in boundaries(text, focus):
        if i == len(text):
            continue
        a, b = text[:i], text[i:]
        if typography.fits(a, focus, 0) and typography.fits(b, focus, 1):
            if use_semantic:
                cost = (
                    int(i not in protected_edges),
                    int(i not in word_edges),
                    int(_is_dangling_cut(text, i, multi_word_starts, tokens_ending_at)),
                    abs(len(a) - len(b)),
                )
            else:
                cost = abs(len(a) - len(b))
            choices.append((cost, i))
    if not choices:
        return None
    i = min(choices)[1]
    return [text[:i], text[i:]]


def _smart_chunk_line(line, focus, typography, protected=()):
    """Split an oversized line at semantic boundaries, falling back to char-level fit instead of aborting."""
    intact = [term for term in protected if term and term in line and typography.fits(term, focus)]
    word_edges, multi_word_starts, tokens_ending_at = _token_spans(line, intact)
    protected_edges = set(boundaries(line, focus, intact))
    num_edges = set(boundaries(line, focus))
    n = len(line)

    def _solve(cuts):
        best = {n: ((0, 0, 0, 0, 0, 0), [])}
        for start in reversed(cuts[:-1]):
            options = []
            for end in cuts:
                if end <= start:
                    continue
                seg = line[start:end]
                if not typography.fits(seg, focus):
                    break
                if end not in best:
                    continue
                nc, after = best[end]
                cost = (
                    int(end < n and end not in protected_edges),
                    int(end < n and end not in num_edges),
                    int(end < n and end not in word_edges),
                    int(end < n and _is_dangling_cut(line, end, multi_word_starts, tokens_ending_at)),
                    int(end - start == 1),
                    1,
                )
                options.append((tuple(a + b for a, b in zip(cost, nc)), [seg, *after]))
            if options:
                best[start] = min(options, key=lambda item: item[0])
        return best[0][1] if 0 in best else None

    for cand_cuts in ([0, *boundaries(line, focus)], list(range(n + 1))):
        solved = _solve(cand_cuts)
        if solved:
            return solved
    # Guaranteed greedy char fallback (never aborts)
    remaining = line
    chunks = []
    while remaining:
        size = max((m for m in range(1, len(remaining) + 1) if typography.fits(remaining[:m], focus)), default=1)
        chunks.append(remaining[:size])
        remaining = remaining[size:]
    return chunks


def _interpolated_char_times(character_times, start_idx, end_idx, cue_start, cue_end):
    """Return monotonic (start, speech_end) for slice [start_idx, end_idx), interpolating inside shared numberGroups."""
    n = len(character_times)
    if not character_times or start_idx >= n or end_idx <= start_idx:
        return cue_start, cue_end
    a_item = character_times[start_idx]
    b_item = character_times[min(end_idx - 1, n - 1)]
    s_time = float(a_item['start'])
    e_time = float(b_item['end'])
    # If start_idx splits inside a shared numberGroup, interpolate proportionally across that group.
    ng = a_item.get('numberGroup')
    if ng is not None and start_idx > 0 and character_times[start_idx - 1].get('numberGroup') == ng:
        g_start = start_idx
        while g_start > 0 and character_times[g_start - 1].get('numberGroup') == ng:
            g_start -= 1
        g_end = start_idx
        while g_end < n and character_times[g_end].get('numberGroup') == ng:
            g_end += 1
        g_t0 = float(character_times[g_start]['start'])
        g_t1 = max(g_t0, float(character_times[g_end - 1]['end']))
        s_time = g_t0 + (g_t1 - g_t0) * (start_idx - g_start) / max(1, g_end - g_start)
    ng_end = b_item.get('numberGroup')
    if ng_end is not None and end_idx < n and character_times[end_idx].get('numberGroup') == ng_end:
        g_start = end_idx - 1
        while g_start > 0 and character_times[g_start - 1].get('numberGroup') == ng_end:
            g_start -= 1
        g_end = end_idx
        while g_end < n and character_times[g_end].get('numberGroup') == ng_end:
            g_end += 1
        g_t0 = float(character_times[g_start]['start'])
        g_t1 = max(g_t0, float(character_times[g_end - 1]['end']))
        e_time = g_t0 + (g_t1 - g_t0) * (end_idx - g_start) / max(1, g_end - g_start)
    return max(cue_start, min(cue_end, s_time)), max(cue_start, min(cue_end, max(s_time, e_time)))


def reflow(cues, typography, clean, character_times=None, *, protected=(), resilient=False, warnings=None):
    """No wording or cue timing changes unless an overlong cue must be split (resilient fallback, never aborts on width)."""
    output = []
    changes = []
    for cue_idx, cue in enumerate(cues):
        original = copy.deepcopy(cue)
        cue = copy.deepcopy(cue)
        if not cue.get('lines'):
            fallback_line = str(cue.get('text') or '').strip() or ' '
            cue['lines'] = [fallback_line]
            if isinstance(warnings, list):
                warnings.append(f'第 {cue_idx + 1} 张字幕卡缺少分行内容，已自动回退按原文展示。')
        text = join_caption_lines(cue['lines'])
        focus = cue.get('focus', '')
        if clean(text) != clean(cue['text']):
            if resilient:
                cue['text'] = text
                if isinstance(warnings, list):
                    warnings.append(f'第 {cue_idx + 1} 张字幕卡分行文本与原串存在细微字符差异，已按分行原文继续排版，建议复核。')
            else:
                raise ValueError('Caption lines change the spoken wording')
        accent_row2 = cue.get('accentSecondLine', True)
        if 1 <= len(cue['lines']) <= 2 and all(
            typography.fits(t, focus, j, style_row=j if accent_row2 else 0)
            for j, t in enumerate(cue['lines'])
        ):
            output.append(cue)
            continue
        # Preserve author-supplied semantic line boundaries when a 2-line wrap fits.
        expanded = []
        for line in cue['lines']:
            wrapped = wrap(line, focus, typography, protected=protected)
            if wrapped:
                expanded.extend(wrapped)
            else:
                expanded.extend(_smart_chunk_line(line, focus, typography, protected=protected))
        lines = expanded if len(expanded) <= 2 else None
        if lines:
            cue['lines'] = lines
            output.append(cue)
        else:
            card_lines_list = [expanded[i:i + 2] for i in range(0, len(expanded), 2)]
            total_clean = sum(len(clean(join_caption_lines(cl))) for cl in card_lines_list) or 1
            has_timing = bool(character_times and cue.get('canonicalRange'))
            cursor = cue['canonicalRange'][0] if has_timing else 0
            cue_start = float(cue['start'])
            raw_end = float(cue['end'])
            next_cue_start = float(cues[cue_idx + 1]['start']) if cue_idx + 1 < len(cues) else None
            cue_end = max(cue_start + 0.04 * len(card_lines_list), raw_end)
            if next_cue_start is not None:
                # Never extend a split cue past the next cue's start (prevents self-inflicted overlap crashes).
                cue_end = min(cue_end, next_cue_start)
            if cue_end <= cue_start:
                cue_end = max(raw_end, cue_start + 0.01)
                if next_cue_start is not None and next_cue_start > cue_start:
                    cue_end = min(cue_end, next_cue_start)
            pieces = []
            seen_clean = 0
            for idx_card, card_lines in enumerate(card_lines_list):
                joined_card = join_caption_lines(card_lines)
                count = len(clean(joined_card))
                p = copy.deepcopy(cue)
                p.update(text=joined_card, lines=card_lines)
                if has_timing:
                    p['canonicalRange'] = [cursor, cursor + count]
                    st_t, sp_end = _interpolated_char_times(character_times, cursor, cursor + count, cue_start, cue_end)
                    p['start'] = cue_start if not pieces else st_t
                    p['speechEnd'] = sp_end
                    cursor += count
                else:
                    p['start'] = cue_start + (cue_end - cue_start) * seen_clean / total_clean
                    seen_clean += max(1, count)
                    p['speechEnd'] = cue_start + (cue_end - cue_start) * seen_clean / total_clean
                pieces.append(p)
            if has_timing and cursor != cue['canonicalRange'][1]:
                if resilient:
                    # Fallback to proportional timing across the cue's own window instead of aborting compose.
                    c_lo, c_hi = int(cue['canonicalRange'][0]), int(cue['canonicalRange'][1])
                    c_span = max(0, c_hi - c_lo)
                    weights = [max(1, len(p['text'])) for p in pieces]
                    total_w = sum(weights) or 1
                    acc_w = 0
                    for idx_p, (p, w) in enumerate(zip(pieces, weights)):
                        frac0 = acc_w / total_w
                        acc_w += w
                        frac1 = acc_w / total_w
                        p['start'] = cue_start + (cue_end - cue_start) * frac0
                        p['speechEnd'] = cue_start + (cue_end - cue_start) * frac1
                        p['canonicalRange'] = [
                            c_lo + round(c_span * frac0),
                            c_hi if idx_p + 1 == len(pieces) else c_lo + round(c_span * frac1),
                        ]
                    if isinstance(warnings, list):
                        warnings.append(f'第 {cue_idx + 1} 张超长字幕卡拆分时遇到特殊数字/符号边界，已按本卡时段等比例安全重排，建议复核。')
                else:
                    raise ValueError('Caption reflow lost canonical characters')
            # Enforce strictly monotonic, non-overlapping timings within [cue_start, cue_end]
            span = max(0.0, cue_end - cue_start)
            min_slice = min(0.05, max(0.001, span / max(1, len(pieces) * 2)))
            for i, p in enumerate(pieces):
                if i == 0:
                    p['start'] = cue_start
                else:
                    hi_bound = cue_end - min_slice * (len(pieces) - i)
                    lo_bound = pieces[i - 1]['start'] + min_slice
                    if lo_bound > hi_bound:
                        p['start'] = cue_start + span * i / len(pieces)
                    else:
                        p['start'] = max(lo_bound, min(p['start'], hi_bound))
            for i, p in enumerate(pieces):
                p['end'] = pieces[i + 1]['start'] if i + 1 < len(pieces) else cue_end
                p['speechEnd'] = max(p['start'], min(p['end'], float(p.get('speechEnd', p['end']))))
                p['duration'] = round(max(0.001, p['end'] - p['start']), 6)
            output.extend(pieces)
        changes.append({'before': original, 'after': [copy.deepcopy(p) for p in output if p['start'] >= original['start'] and p['start'] < original['end']]})
    # Clamp any residual boundary overlap instead of failing the whole video.
    for idx_out in range(len(output) - 1):
        a, b = output[idx_out], output[idx_out + 1]
        if a['end'] > b['start'] + 1e-6:
            a['end'] = round(float(b['start']), 6)
            a['speechEnd'] = round(min(float(a.get('speechEnd', a['end'])), a['end']), 6)
            a['duration'] = round(max(0.001, a['end'] - float(a['start'])), 6)
    if ''.join(clean(c['text']) for c in output) != ''.join(clean(c['text']) for c in cues):
        if resilient:
            if isinstance(warnings, list):
                warnings.append('字幕重排后存在细微字符边界差异，已按安全降级结果继续生成，建议成片复核。')
        else:
            raise ValueError('Caption reflow changed the spoken content')
    for a, b in zip(output, output[1:]):
        if a['end'] > b['start'] + 1e-6:
            if resilient:
                a['end'] = round(float(b['start']), 6)
                a['duration'] = round(max(0.001, a['end'] - float(a['start'])), 6)
            else:
                raise ValueError('Caption reflow produced overlapping cues')
    return output, changes
