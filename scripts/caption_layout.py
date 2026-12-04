"""Locked-size glyph measurement and lossless caption reflow for full-frame templates."""
import copy, math, re
from functools import lru_cache
from pathlib import Path
from fontTools.ttLib import TTFont
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.transformPen import TransformPen


class Typography:
    def __init__(self, font, index, spec):
        self.font=TTFont(font,fontNumber=index) if index is not None else TTFont(font)
        self.gs=self.font.getGlyphSet();self.cm=self.font.getBestCmap();self.units=self.font['head'].unitsPerEm
        self.spec=spec

    def bounds(self,text,focus='',row=0,*,style_row=None):
        spec=self.spec;pen=BoundsPen(self.gs);advance=0
        start=text.find(focus) if focus else -1
        for i,c in enumerate(text):
            if ord(c) not in self.cm:raise ValueError('Caption font lacks glyph: '+c)
            size=spec['font_size']*(spec['focus_ratio'] if start>=0 and start<=i<start+len(focus) else 1)
            scale=size/self.units;k=math.tan(math.radians(spec['angle']));glyph=self.cm[ord(c)]
            self.gs[glyph].draw(TransformPen(pen,(scale,0,k*scale,-scale,advance,0)))
            advance+=self.font['hmtx'][glyph][0]*scale+spec['tracking']
        b=pen.bounds or (0,-spec['font_size'],advance,0)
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
    cuts = [0, *boundaries(text, '')]
    cuts = [i for i in cuts if i in (0, len(text)) or (text[i] not in '）)、' and text[i - 1] not in '（(')]
    word_edges, multi_word_starts, tokens_ending_at = _token_spans(text, intact)
    aligned = {i: offset + len(clean(text[:i])) for i in cuts}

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

    def line_ends(start, row):
        for end in cuts:
            if end <= start or aligned[end] == aligned[start]:
                continue
            if not fits(start, end, row):
                break
            yield end

    def cue_duration(start, end):
        a, b = aligned[start], aligned[end]
        if not safe_boundary(characters, b):
            return 0.0
        stop = characters[b - 1]['end'] + .2
        if b < len(characters):
            stop = min(stop, characters[b]['start'] - .025)
        return stop - characters[a]['start']

    # Work backwards (Knuth-Plass-style DP):
    # 1) Never split protected atomic terms (brand names, numbers+units, domain terms)
    # 2) Avoid dangling modifiers/conjunctions/particles (card-end penalty 2x > intra-card 1x)
    # 3) Avoid sub-0.55s unreadable flashes
    # 4) Prefer whole word boundaries
    # 5) Avoid 1-char orphans or ultra-short 2-char solo cards
    # 6) Minimize screen count, prefer breaking cards on natural ASR pauses (>=140ms), then balance lines.
    best = {len(text): ((0, 0, 0, 0, 0, 0, 0, 0, 0), [])}
    for start in reversed(cuts[:-1]):
        options = []
        for split in line_ends(start, 0):
            for end in (split, *line_ends(split, 1)):
                dur = cue_duration(start, end)
                if end not in best or dur <= .2:
                    continue
                next_cost, after = best[end]
                breaks = (end,) if end == split else (split, end)
                lengths = [aligned[b] - aligned[a] for a, b in zip((start, *breaks), breaks)]
                imbalance = abs(lengths[0] - lengths[1]) if len(lengths) == 2 else 0
                card_end_hang = 2 if (end < len(text) and is_hanging(end)) else 0
                inner_hang = 1 if (end != split and is_hanging(split)) else 0
                # Reward breaking a card at a real spoken pause (>= 140ms) by avoiding a non-pause penalty.
                non_pause_card_break = 0 if (end == len(text) or pause_gap(end) >= 0.14) else 1
                cost = (
                    sum(i not in protected_edges for i in breaks),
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
    if 0 not in best:
        raise ValueError('字幕无法在安全宽度和口播时间内排完，请按完整词组调整字幕计划。')
    return best[0][1]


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
    """Split an oversized line at semantic boundaries instead of raw greedy character fill."""
    intact = [term for term in protected if term and term in line and typography.fits(term, focus)]
    word_edges, multi_word_starts, tokens_ending_at = _token_spans(line, intact)
    protected_edges = set(boundaries(line, focus, intact))
    cuts = [0, *boundaries(line, focus)]
    n = len(line)
    best = {n: ((0, 0, 0, 0, 0), [])}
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
                int(end < n and end not in word_edges),
                int(end < n and _is_dangling_cut(line, end, multi_word_starts, tokens_ending_at)),
                int(end - start == 1),
                1,
            )
            options.append((tuple(a + b for a, b in zip(cost, nc)), [seg, *after]))
        if options:
            best[start] = min(options, key=lambda item: item[0])
    if 0 in best:
        return best[0][1]
    remaining = line
    chunks = []
    while remaining:
        size = max((m for m in boundaries(remaining, focus) if typography.fits(remaining[:m], focus)), default=0)
        if not size:
            raise ValueError('An unbreakable highlighted phrase or number exceeds the caption width; revise the caption plan')
        chunks.append(remaining[:size])
        remaining = remaining[size:]
    return chunks


def reflow(cues, typography, clean, character_times=None, *, protected=()):
    """No wording or cue timing changes unless an overlong cue must be split."""
    output = []
    changes = []
    for cue in cues:
        original = copy.deepcopy(cue)
        cue = copy.deepcopy(cue)
        text = ''.join(cue['lines'])
        focus = cue.get('focus', '')
        if clean(text) != clean(cue['text']):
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
            elif protected:
                expanded.extend(_smart_chunk_line(line, focus, typography, protected=protected))
            else:
                remaining = line
                while remaining:
                    size = max((n for n in boundaries(remaining, focus) if typography.fits(remaining[:n], focus)), default=0)
                    if not size:
                        raise ValueError('An unbreakable highlighted phrase or number exceeds the caption width; revise the caption plan')
                    expanded.append(remaining[:size])
                    remaining = remaining[size:]
        lines = expanded if len(expanded) <= 2 else None
        if lines:
            cue['lines'] = lines
            output.append(cue)
        else:
            if not character_times or not cue.get('canonicalRange'):
                raise ValueError('Overlong caption needs verified character timing; supply caption-characters.json or verified voice alignment')
            cursor = cue['canonicalRange'][0]
            card_lines_list = [expanded[i:i + 2] for i in range(0, len(expanded), 2)]
            pieces = []
            for card_lines in card_lines_list:
                count = len(clean(''.join(card_lines)))
                p = copy.deepcopy(cue)
                p.update(text=''.join(card_lines), lines=card_lines, canonicalRange=[cursor, cursor + count])
                from alignment import safe_boundary
                if not safe_boundary(character_times, cursor) or not safe_boundary(character_times, cursor + count):
                    raise ValueError('字幕拆分切入数字时间组，请调整语义分组，不能猜测数字内部时间。')
                p['start'] = cue['start'] if not pieces else character_times[cursor]['start']
                p['speechEnd'] = character_times[cursor + count - 1]['end']
                pieces.append(p)
                cursor += count
            if cursor != cue['canonicalRange'][1]:
                raise ValueError('Caption reflow lost canonical characters')
            for i, p in enumerate(pieces):
                p['end'] = pieces[i + 1]['start'] if i + 1 < len(pieces) else cue['end']
                p['duration'] = round(p['end'] - p['start'], 6)
                if p['duration'] <= .2:
                    raise ValueError('Reflowed caption is too brief; revise the semantic cue grouping')
            output.extend(pieces)
        changes.append({'before': original, 'after': [copy.deepcopy(p) for p in output if p['start'] >= original['start'] and p['start'] < original['end']]})
    if ''.join(clean(c['text']) for c in output) != ''.join(clean(c['text']) for c in cues):
        raise ValueError('Caption reflow changed the spoken content')
    for a, b in zip(output, output[1:]):
        if a['end'] > b['start'] + 1e-6:
            raise ValueError('Caption reflow produced overlapping cues')
    return output, changes
