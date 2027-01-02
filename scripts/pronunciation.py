"""Unified 3-tier pronunciation dictionary (builtin < global < person) & Aliyun SSML compiler.

Canonical rule syntax matches Volcengine / MiniMax ``pronunciation_dict``:
    {"tone": ["华哥/(hua2)(ge1)", "重庆/(chong2)(qing4)"]}

Future workbench UI can persist global rules under ``settings.voice.pronunciation_dict``
and per-person rules under ``people.<id>.pronunciation_dict`` without any backend changes.
"""
import json
import re
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

SKILL_DIR = Path(__file__).resolve().parent.parent

_PAREN_SYLLABLE_RE = re.compile(r'\(([A-Za-züÜvV]+[1-5])\)')
_PLAIN_SYLLABLE_RE = re.compile(r'^[A-Za-züÜvV]+[1-5]$')
_PHONEME_BRACKET_RE = re.compile(r'\[[^\]]+\]')


def normalize_tone_rules(value):
    """Normalize dict/list pronunciation rule inputs into a deduplicated list of 'word/replacement' strings."""
    if not value:
        return []
    if isinstance(value, dict):
        raw_items = value.get('tone')
    elif isinstance(value, (list, tuple)):
        raw_items = value
    else:
        return []
    if not isinstance(raw_items, (list, tuple)):
        return []
    ordered = {}
    for item in raw_items:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if '/' not in cleaned:
            continue
        word, repl = cleaned.split('/', 1)
        word = word.strip()
        repl = repl.strip()
        if not word or not repl:
            continue
        ordered[word] = f'{word}/{repl}'
    return list(ordered.values())


def merge_pronunciation_dicts(*sources):
    """Merge pronunciation dicts from lowest to highest priority (later entries override earlier by word)."""
    merged = {}
    for src in sources:
        for entry in normalize_tone_rules(src):
            word = entry.split('/', 1)[0]
            merged[word] = entry
    return {'tone': list(merged.values())}


def default_pronunciation_dict(skill_dir=None):
    """Load tier-1 built-in pronunciation rules from modules/digital-human/config.json."""
    base = Path(skill_dir) if skill_dir else SKILL_DIR
    cfg_path = base / 'modules/digital-human/config.json'
    if not cfg_path.is_file():
        return {'tone': []}
    try:
        data = json.loads(cfg_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'tone': []}
    return merge_pronunciation_dicts((data.get('tts') or {}).get('pronunciation_dict'))


def resolve_pronunciation_dict(cfg=None, person=None, *, extra=None, skill_dir=None):
    """Resolve effective 3-tier pronunciation rules: builtin < global settings < person overrides (+ optional extra)."""
    settings = (cfg or {}).get('settings') or {}
    voice_cfg = settings.get('voice') or {}
    global_rules = voice_cfg.get('pronunciation_dict')
    person_rules = None
    if isinstance(person, dict):
        person_rules = person.get('pronunciation_dict') or person.get('pronunciation_rules')
    return merge_pronunciation_dicts(
        default_pronunciation_dict(skill_dir=skill_dir),
        global_rules,
        person_rules,
        extra,
    )


def parse_pinyin_rule(entry):
    """Parse '词/(pin1)(yin2)' or '词/pin1 yin2' into (word, [syllables]) when valid Chinese pinyin, else None."""
    if not isinstance(entry, str) or '/' not in entry:
        return None
    word, repl = entry.split('/', 1)
    word = word.strip()
    repl = repl.strip()
    if not word or not repl:
        return None
    # Format 1: "(hua2)(ge1)" (canonical Volcengine / MiniMax syntax)
    if '(' in repl and ')' in repl:
        stripped_rest = _PAREN_SYLLABLE_RE.sub('', repl).strip()
        if stripped_rest:
            return None
        syllables = [s.lower() for s in _PAREN_SYLLABLE_RE.findall(repl)]
    else:
        # Format 2: "hua2 ge1" (space-separated pinyin convenience syntax)
        parts = [p.strip().lower() for p in repl.split() if p.strip()]
        if not parts or not all(_PLAIN_SYLLABLE_RE.fullmatch(p) for p in parts):
            return None
        syllables = parts
    if len(syllables) != len(word):
        return None
    return word, syllables


def matched_rules_for_text(text, pronunciation_dict, *, dialect=None):
    """Return sorted rules from pronunciation_dict that actually apply to ``text``."""
    raw = str(text or '')
    if not raw:
        return []
    if str(dialect or '').strip().lower() == 'yue':
        return []
    rules = normalize_tone_rules(pronunciation_dict)
    matched = []
    for entry in rules:
        word = entry.split('/', 1)[0]
        if word and word in raw:
            matched.append(entry)
    return sorted(matched)


def build_aliyun_ssml(text, pronunciation_dict, *, dialect=None):
    """Compile plain text + pronunciation_dict into Aliyun SSML when at least one valid pinyin rule matches.

    Returns ``(output_text, enabled_ssml, spans)`` where ``spans`` lists each replaced
    ``{'word': str, 'ph': str}`` in left-to-right order. When no rule matches (or in
    Cantonese dialect where Mandarin pinyin tags must not be injected), returns
    ``(text, False, [])`` so plain text passes through untouched.
    """
    raw = str(text or '')
    if not raw or not pronunciation_dict:
        return raw, False, []
    if str(dialect or '').strip().lower() == 'yue':
        return raw, False, []

    parsed = {}
    for entry in normalize_tone_rules(pronunciation_dict):
        res = parse_pinyin_rule(entry)
        if res is None:
            continue
        word, syllables = res
        if word in raw:
            parsed[word] = ' '.join(syllables)
    if not parsed:
        return raw, False, []

    # Longest-match-first prevents shorter keys from splitting longer multi-character terms.
    pattern = re.compile('|'.join(re.escape(w) for w in sorted(parsed.keys(), key=len, reverse=True)))
    out_parts = ['<speak>']
    spans = []
    cursor = 0
    for m in pattern.finditer(raw):
        if m.start() > cursor:
            out_parts.append(xml_escape(raw[cursor:m.start()]))
        word = m.group(0)
        ph = parsed[word]
        ph_attr = xml_escape(ph, {'"': '&quot;'})
        out_parts.append(f'<phoneme alphabet="py" ph="{ph_attr}">{xml_escape(word)}</phoneme>')
        spans.append({'word': word, 'ph': ph})
        cursor = m.end()
    if cursor < len(raw):
        out_parts.append(xml_escape(raw[cursor:]))
    out_parts.append('</speak>')
    if not spans:
        return raw, False, []
    return ''.join(out_parts), True, spans


def restore_aliyun_ssml_word_timestamps(words, ssml_spans):
    """Restore Aliyun SSE phoneme tokens (e.g. '[h]', '[uá]', '[g][ē]') back to original Hanzi tokens.

    DashScope SSE returns bracketed phoneme tokens for ``<phoneme>``-wrapped words while keeping
    surrounding characters normal. Merging each contiguous bracketed run back into its matching
    span preserves native word-level timestamps with zero Whisper fallback overhead.
    """
    if not words or not ssml_spans:
        return words

    # Split tokens into normal items vs contiguous runs containing bracketed phoneme tokens.
    groups = []
    idx = 0
    n = len(words)
    while idx < n:
        tok = str((words[idx] or {}).get('word') or '')
        if _PHONEME_BRACKET_RE.search(tok):
            run_start = idx
            while idx < n and _PHONEME_BRACKET_RE.search(str((words[idx] or {}).get('word') or '')):
                idx += 1
            groups.append(('phoneme_run', words[run_start:idx]))
        else:
            groups.append(('normal', words[idx]))
            idx += 1

    phoneme_runs = [g for g in groups if g[0] == 'phoneme_run']
    if len(phoneme_runs) != len(ssml_spans):
        # Defensive fallback: if server tokenization deviates unexpectedly, let caller fall back cleanly.
        return None

    restored = []
    span_idx = 0
    for kind, payload in groups:
        if kind == 'normal':
            restored.append(dict(payload))
            continue
        run = payload
        span_word = ssml_spans[span_idx]['word']
        span_idx += 1

        first_tok = str(run[0].get('word') or '')
        last_tok = str(run[-1].get('word') or '')
        m_first = _PHONEME_BRACKET_RE.search(first_tok)
        prefix = first_tok[:m_first.start()] if m_first else ''
        last_matches = list(_PHONEME_BRACKET_RE.finditer(last_tok))
        suffix = last_tok[last_matches[-1].end():] if last_matches else ''

        run_start_t = float(run[0].get('start', 0.0))
        run_end_t = max(run_start_t + 0.01, float(run[-1].get('end', run_start_t + 0.05)))
        chars = list(span_word)
        dur = max(0.01 * len(chars), run_end_t - run_start_t)
        step = dur / len(chars)
        for ci, ch in enumerate(chars):
            piece = ch
            if ci == 0 and prefix:
                piece = prefix + piece
            if ci == len(chars) - 1 and suffix:
                piece = piece + suffix
            st = run_start_t + step * ci
            ed = run_end_t if ci == len(chars) - 1 else run_start_t + step * (ci + 1)
            restored.append({
                'word': piece,
                'start': round(st, 4),
                'end': round(max(st + 0.01, ed), 4),
            })
    return restored
