"""Spoken-copy checks before a workbench plan can enter production."""
from collections import Counter
import re

from workflow import spoken_characters

SIMILARITY_LIMIT = 90
FIXED_TERMS = ('自理生活区', '生活照护区', '专属失智照护楼层', '失智照护楼层')
REPORT_LANGUAGE = re.compile(
    r'(?:按|据|根据|按照)(?:机构|院方|本院|养老院)?(?:资料|原文|介绍)'
    r'|(?:机构|院方|本院)?(?:资料|原文|介绍)(?:里|中)?(?:说|写|介绍|提到|显示|列|载明)'
    r'|(?:画面|实拍|镜头)(?:里|中|上)?(?:可见|(?:可以|能够|能)?(?:看见|看到))'
    r'|实拍(?:的|这一|这处|中|里|室内|户外|淋浴)|按(?:照)?(?:正式|实际)名称介绍'
)

def paragraphs(plan):
    return [row['text'] for row in plan['sentences'] if row.get('kind') != 'cta']


PAREN_PATTERN = re.compile(r'[（()）]')
ABRUPT_OPENING_PATTERN = re.compile(
    r'^\s*(?:先看|再看|接着看|下面看|接下来看|其次|另外|此外|同时)'
)


def _longest_common_substring(a: str, b: str) -> str:
    """Find longest contiguous common substring excluding separator '|'."""
    if not a or not b:
        return ''
    best = ''
    for seg_a in a.split('|'):
        if len(seg_a) <= len(best):
            continue
        for seg_b in b.split('|'):
            if len(seg_b) <= len(best):
                continue
            m, n = len(seg_a), len(seg_b)
            prev = [0] * (n + 1)
            for i in range(1, m + 1):
                cur = [0] * (n + 1)
                ca = seg_a[i - 1]
                for j in range(1, n + 1):
                    if ca == seg_b[j - 1]:
                        v = prev[j - 1] + 1
                        cur[j] = v
                        if v > len(best):
                            best = seg_a[i - v:i]
                prev = cur
    return best


def _mask_fixed_terms(text: str, institution: str = '') -> str:
    fixed = {spoken_characters(institution), *FIXED_TERMS}
    if institution:
        company = re.search(r'[（(]([^）)]+)[）)]', institution)
        if company:
            fixed.add(spoken_characters(company[1]))
            fixed.add(spoken_characters(re.sub(r'[（(][^）)]+[）)]', '', institution)))
    fixed.discard('')
    cleaned = spoken_characters(text)
    if not fixed:
        return cleaned
    pattern = re.compile('|'.join(map(re.escape, sorted(fixed, key=len, reverse=True))))
    return pattern.sub('|', cleaned)


def intra_script_repetition_issue(lines, institution='', *, skip_first=False, skip_last=False):
    """Detect duplicated phrases across sentences (especially adjacent) and clunky intra-sentence echoes."""
    issues = {}
    if not isinstance(lines, list) or not lines:
        return issues
    masked = [_mask_fixed_terms(str(line or ''), institution) for line in lines]
    total = len(lines)

    # 1. Cross-sentence duplication (adjacent >= 7 chars, non-adjacent >= 9 chars, or high 4-gram overlap)
    for j in range(1, total):
        if skip_last and j == total - 1:
            continue
        mj = masked[j]
        if len(mj.replace('|', '')) < 7:
            continue
        grams_j = Counter(
            seg[k:k + 4]
            for seg in mj.split('|')
            for k in range(len(seg) - 3)
        )
        for i in range(j):
            if skip_first and i == 0:
                continue
            mi = masked[i]
            if len(mi.replace('|', '')) < 7:
                continue
            lcs = _longest_common_substring(mi, mj)
            threshold = 7 if (j == i + 1) else 9
            if len(lcs) >= threshold:
                issues[j] = (
                    f'第 {j + 1} 段与第 {i + 1} 段连续重复了「{lcs}」，'
                    '请删去重复表述或改写为原文中尚未讲到的其他要点。'
                )
                break
            grams_i = Counter(
                seg[k:k + 4]
                for seg in mi.split('|')
                for k in range(len(seg) - 3)
            )
            min_grams = min(grams_i.total(), grams_j.total())
            overlap = (grams_i & grams_j).total()
            if min_grams >= 5 and overlap >= 4 and (overlap / min_grams) >= 0.45:
                issues[j] = (
                    f'第 {j + 1} 段与第 {i + 1} 段内容高度重复，'
                    '请合并或替换为原文中尚未讲到的具体信息，避免反复念同一件事。'
                )
                break

    # 2. Intra-sentence clunky repetition (same 4+ char phrase echoed across clauses in one sentence)
    for i, line in enumerate(lines):
        if i in issues:
            continue
        if (skip_first and i == 0) or (skip_last and i == total - 1):
            continue
        clauses = [c.strip() for c in re.split(r'[，,；;：:。！？!?]+', str(line or '')) if c.strip()]
        if len(clauses) < 2:
            continue
        masked_clauses = [_mask_fixed_terms(c, institution) for c in clauses]
        found = ''
        for a in range(len(masked_clauses)):
            for b in range(a + 1, len(masked_clauses)):
                lcs = _longest_common_substring(masked_clauses[a], masked_clauses[b])
                if len(lcs) >= 4:
                    found = lcs
                    break
            if found:
                break
        if found:
            issues[i] = (
                f'第 {i + 1} 段同一句内重复出现了「{found}」，'
                '请精简掉重复词，用自然顺口的大白话重写。'
            )
    return issues


def narration_issues(lines, *, rules=None, skip_banned_last=False, institution='', skip_first=False, skip_last=False):
    forbid_parens = True
    forbid_report = True
    banned = None
    if isinstance(rules, dict):
        from text_styles import extract_rules
        style_rules, banned = extract_rules(rules)
        forbid_parens = bool(style_rules['guard'].get('forbidParentheses', True))
        forbid_report = bool(style_rules['guard'].get('forbidReportTone', True))
    issues = {}
    for i, line in enumerate(lines):
        if forbid_parens and PAREN_PATTERN.search(line):
            issues[i] = f'第 {i + 1} 段包含括号。删掉括号及括号内的文字，括号里的内容不需要念出来。'
        elif forbid_report and (match := REPORT_LANGUAGE.search(line)):
            issues[i] = f'第 {i + 1} 段使用了核验口吻「{match.group()}」。改成直接向家属介绍。'
        if i == 0 and not skip_first and isinstance(line, str) and (abrupt := ABRUPT_OPENING_PATTERN.search(line)):
            msg = f'第 1 段开头不能在没有前提的情况下直接用「{abrupt.group().strip()}」起头。请先自然交代城市、适用对象或机构背景再切入，不要像说到一半才插进来。'
            issues[0] = (issues[0] + ' ' + msg) if 0 in issues else msg
    for idx, msg in intra_script_repetition_issue(
        lines,
        institution=institution,
        skip_first=skip_first,
        skip_last=(skip_last or skip_banned_last),
    ).items():
        issues[idx] = (issues[idx] + ' ' + msg) if idx in issues else msg
    if isinstance(banned, dict) and banned.get('enabled') and banned.get('action') == 'repair':
        from text_styles import find_banned_hits
        check_lines = lines[:-1] if skip_banned_last and len(lines) > 1 else lines
        for idx, words in find_banned_hits(check_lines, banned).items():
            if skip_first and idx == 0:
                continue
            msg = f'第 {idx + 1} 段命中全站禁词「{"、".join(words)}」，请删去或改用合规表述。'
            issues[idx] = (issues[idx] + ' ' + msg) if idx in issues else msg
    return issues


def banned_word_warnings(lines, rules=None, *, skip_last=False):
    if not isinstance(rules, dict):
        return []
    from text_styles import extract_rules, find_banned_hits
    _, banned = extract_rules(rules)
    if not banned.get('enabled') or banned.get('action') != 'warn':
        return []
    check_lines = lines[:-1] if skip_last and len(lines) > 1 else lines
    hits = find_banned_hits(check_lines, banned)
    return [
        f'全站公共禁词提醒：第 {idx + 1} 段包含「{"、".join(words)}」，验收前请确认是否需要改写。'
        for idx, words in sorted(hits.items())
    ]


def fragments(text, ignored):
    for line in re.split(r'[。！？!?]+', text):
        for segment in ignored.split(spoken_characters(line)):
            yield from (segment[i:i + 4] for i in range(len(segment) - 3))


def similarity_issue(lines, previous, institution, *, limit=SIMILARITY_LIMIT):
    fixed = {spoken_characters(institution), *FIXED_TERMS}
    text = '\n'.join([*lines, *previous])
    named = r'[“「]([\u3400-\u9fff]{2,16})[”」]'
    fixed.update(re.findall(r'(?:叫|名为|称为|方案|项目)[^。！？\n]{0,8}' + named, text))
    fixed.update(re.findall(named + r'(?:方案|项目|服务)', text))
    fixed.discard('')
    company = re.search(r'[（(]([^）)]+)[）)]', institution)
    if company:
        fixed.add(company[1])
        fixed.add(re.sub(r'[（(][^）)]+[）)]', '', institution))
    ignored = re.compile('|'.join(map(re.escape, sorted(fixed, key=len, reverse=True)))) if fixed else re.compile(r'(?!)')
    a = [Counter(fragments(line, ignored)) for line in lines]
    b = Counter(fragments('\n。'.join(previous), ignored))
    whole = Counter()
    for parts in a:
        whole.update(parts)
    overlap, size = (whole & b).total(), whole.total() + b.total()
    if size and 200 * overlap >= limit * size:
        matches = [i for i, parts in enumerate(a) if parts and (parts & b).total() * 5 >= parts.total() * 4]
        return 200 * overlap / size, matches
    return None
