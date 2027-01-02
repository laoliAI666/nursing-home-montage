"""Dialect catalog, per-model support matrix, provider parameters, and script guidance."""
import re

DEFAULT_LABEL = '普通话（默认）'

DIALECTS = (
    {'id': 'yue', 'label': '广东话（粤语）', 'shortLabel': '广东话'},
    {'id': 'changsha', 'label': '长沙话（湖南话）', 'shortLabel': '长沙话'},
    {'id': 'chongqing', 'label': '重庆话', 'shortLabel': '重庆话'},
    {'id': 'shaanxi', 'label': '陕西话', 'shortLabel': '陕西话'},
)

DIALECT_IDS = tuple(item['id'] for item in DIALECTS)
DIALECT_MAP = {item['id']: item for item in DIALECTS}

ALIYUN_MODEL_SUPPORT = {
    'qwen-audio-3.1-tts-plus': ('yue', 'changsha', 'chongqing', 'shaanxi'),
    'cosyvoice-v3.5-flash': ('yue', 'changsha', 'shaanxi'),
}

MINIMAX_MODEL_SUPPORT = {
    'speech-2.8-hd': ('yue',),
    'speech-2.8-turbo': ('yue',),
}

VOLCENGINE_MODEL_SUPPORT = {
    'doubao-seed-tts-3.0': ('yue', 'changsha', 'chongqing', 'shaanxi'),
    'seed-tts-2.0': (),
}

VOLCENGINE_LANGUAGE_CODES = {
    'doubao-seed-tts-3.0': {
        'yue': 'yue',
        'changsha': 'zh-CN-x-changsha',
        'chongqing': 'zh-CN-x-sichuan',
        'shaanxi': 'zh-CN-x-shaanxi',
    },
}

VOLCENGINE_DIALECT_INSTRUCTIONS = {
    'doubao-seed-tts-3.0': {
        'yue': '请用地道的广东话自然朗读。',
        'changsha': '请用地道的长沙话自然朗读。',
        'chongqing': '请用地道的四川话自然朗读。',
        'shaanxi': '请用地道的陕西话自然朗读。',
    },
}

ALIYUN_LANGUAGE_HINTS = {
    'qwen-audio-3.1-tts-plus': {
        'yue': ('zh-yue',),
        'changsha': ('zh-hn',),
        'chongqing': ('zh-cq',),
        'shaanxi': ('zh-sx',),
    },
}

ALIYUN_INSTRUCTIONS = {
    'cosyvoice-v3.5-flash': {
        'yue': '请用广东话表达。',
        'changsha': '请用湖南话表达。',
        'shaanxi': '请用陕西话表达。',
    },
}

MINIMAX_LANGUAGE_BOOST = {
    'yue': 'Chinese,Yue',
}

MODEL_HINTS = {
    'aliyun:qwen-audio-3.1-tts-plus': '当前模型支持全部 4 种方言（广东话、长沙话、重庆话、陕西话），保存后可用于试听与配音；选广东话时 AI 写口播稿也会自动按粤语口语习惯生成。',
    'aliyun:cosyvoice-v3.5-flash': '当前模型支持广东话、长沙话（按湖南话合成）、陕西话；暂不支持重庆话（已置灰）；选广东话时 AI 写口播稿也会自动按粤语口语习惯生成。',
    'minimax': 'MiniMax 当前仅原生支持广东话（粤语）；长沙话、重庆话、陕西话暂不支持（已置灰）；选广东话时 AI 写口播稿也会自动按粤语口语习惯生成。',
    'volcengine:doubao-seed-tts-3.0': '当前模型支持全部 4 种方言（广东话、长沙话、重庆话按四川话合成、陕西话），保存后可用于试听与配音；选广东话时 AI 写口播稿也会自动按粤语口语习惯生成。',
    'volcengine:seed-tts-2.0': '豆包 2.0 复刻暂不支持通过参数切换方言（以上 4 种已置灰）；如需方言请切换至「豆包语音合成 3.0」或阿里百炼，或直接上传方言录音复刻。',
    'volcengine': '豆包 2.0 复刻暂不支持通过参数切换方言（以上 4 种已置灰）；如需方言请切换至「豆包语音合成 3.0」或阿里百炼，或直接上传方言录音复刻。',
}

CANTONESE_NARRATION_GUIDANCE = (
    '【广东话口播写法】本条数字人绑定了广东话（粤语）配音，请全程严格按地道广东话（粤语）口语习惯撰写口播台词，不要写普通话书面语直译：'
    '优先使用地道粤语口语词（如：系/唔系、同/同埋、呢度/呢间、畀、嘅、睇/睇下、讲/讲话、今日、喺、冇、咗、啲），'
    '避免“我是/和你/这段/给你/我的/很/没有/在”等普通话书面表达；'
    '机构正式名称、地名、数字、医疗及照护专名保持准确原文，不得生造或改写专名，也不要加任何括号或注音；'
    '若绑定了固定片尾钩子，最后一段也须在严格保留人物称呼、数字、引流关键词与原意的前提下，自然改写为地道广东话（粤语）口语'
    '（例如将“我是/带你看完/想要/在评论区/的”转为“我系/带你睇完/想/喺评论区/嘅”），不要生硬保留普通话书面语；'
    '粤语口语语气词较多容易拉长篇幅：开头第 1 句控制在 26 字以内（最多 1 个逗号），正文按「字数要求.分段预算」自然写足篇幅且不超上限。'
)

_MANDARIN_HOOK_MARKERS = re.compile(
    r'我是|我们|这里|这儿|这家|这个|这段|给你|和你|我的|没有|看完|看看|想要|怎么|什么|为什么|哪里|在评论区|评论区里|喜欢的话|的(?=[，。！？!?,.\s]|$)'
)

_CANTONESE_SUBTITLE_MARKERS = re.compile(
    r'佢哋|佢|你哋|我哋|喺|嘅|睇下|睇|冇|畀|咗|啲乜|啲|唔系|唔使|唔|呢度|呢间|呢个|同埋|仲有|点样|点解|倾下偈|倾偈'
)


def _strip_parens(text):
    out = str(text or '')
    prev = None
    while prev != out:
        prev = out
        out = re.sub(r'（[^（）]*）|\([^()]*\)', '', out)
    return out


def _net_char_count(text):
    return len(re.findall(r'[\u3400-\u9fffA-Za-z0-9]', _strip_parens(text)))


_DETERMINISTIC_YUE_TO_ZH = (
    ('你哋嘅', '你们的'),
    ('佢哋嘅', '他们的'),
    ('我哋嘅', '我们的'),
    ('包啲乜', '包含什么'),
    ('啲乜', '些什么'),
    ('落楼行下', '下楼走走'),
    ('倾下偈', '聊聊天'),
    ('倾偈', '聊天'),
    ('就得喇', '就可以了'),
    ('就得啦', '就可以了'),
    ('就得', '就行'),
    ('你哋', '你们'),
    ('佢哋', '他们'),
    ('我哋', '我们'),
    ('唔系', '不是'),
    ('唔使', '不用'),
    ('唔同', '不同'),
    ('呢间', '这家'),
    ('呢度', '这里'),
    ('呢个', '这个'),
    ('呢啲', '这些'),
    ('嗰啲', '那些'),
    ('同埋', '和'),
    ('仲有', '还有'),
    ('睇下', '看看'),
    ('睇完', '看完'),
    ('讲下', '说说'),
    ('行下', '走走'),
    ('分咗', '分了'),
    ('摆啲', '摆些'),
    ('点样', '怎么'),
    ('点解', '为什么'),
    ('边度', '哪里'),
    ('今日', '今天'),
    ('嘅', '的'),
    ('喺', '在'),
    ('冇', '没有'),
    ('畀', '给'),
    ('咗', '了'),
    ('啲', '些'),
    ('睇', '看'),
    ('佢', '它'),
    ('唔', '不'),
)


def deterministic_mandarin_subtitle(spoken_text):
    """Clause-preserving 1-to-1 Cantonese -> Mandarin fallback that never drops clauses or numbers."""
    out = _strip_parens(spoken_text).strip()
    for src, dst in _DETERMINISTIC_YUE_TO_ZH:
        out = out.replace(src, dst)
    out = re.sub(r'(?<![体联关直派嫡世])系(?![统列数])', '是', out)
    out = re.sub(r'(?<![共陪合协连随赞认不相反大一胡死])同(?![行学事伴胞意志步期时样等仁龄居情类款门窗桌床屋层区院])', '和', out)
    return out


def uses_mandarin_subtitles_for_dialect(dialect):
    """Return True when spoken TTS uses dialect vernacular while on-screen subtitles stay standard Mandarin."""
    return normalize_dialect(dialect) == 'yue'


def _numeral_present_in_subtitle(num_str, sub, spoken_context=''):
    """Return True if a spoken numeric token appears in subtitle either verbatim or as Chinese numerals."""
    if num_str in sub:
        return True
    from workflow import spoken_characters
    sub_norm = spoken_characters(sub).replace('两', '二')
    candidates = [spoken_characters(num_str).replace('两', '二')]
    if re.fullmatch(r'\d{4}', num_str) and f'{num_str}年' in spoken_context:
        candidates.append(spoken_characters(num_str + '年')[:-1].replace('两', '二'))
    return any(cand and cand in sub_norm for cand in candidates)


def mandarin_subtitle_issue(subtitle_text, spoken_text, dialect):
    """Validate standard Mandarin display subtitle against the spoken dialect sentence."""
    if not uses_mandarin_subtitles_for_dialect(dialect):
        return ''
    sub = str(subtitle_text or '').strip()
    spoken = str(spoken_text or '').strip()
    if not sub:
        return '标准普通话字幕不能为空。'
    if re.search(r'[（()）]', sub):
        return '标准普通话字幕禁止包含括号。'
    expected_nums = re.findall(r'\d+(?:\.\d+)?', spoken)
    missing_nums = [num for num in dict.fromkeys(expected_nums) if not _numeral_present_in_subtitle(num, sub, spoken)]
    if missing_nums:
        return f'标准普通话字幕遗漏了原口播中的数字（{"、".join(missing_nums)}）。'
    found = _CANTONESE_SUBTITLE_MARKERS.findall(sub)
    if found:
        return f'标准普通话字幕仍残留粤语口语词（{"、".join(dict.fromkeys(found))}），请转为标准普通话。'
    n_spk = _net_char_count(spoken)
    n_sub = _net_char_count(sub)
    if n_spk >= 8:
        ratio = n_sub / n_spk
        min_ratio = 0.78 if n_spk >= 14 else 0.72
        max_ratio = 1.32 if n_spk >= 14 else 1.40
        if ratio < min_ratio:
            return (
                f'标准普通话字幕字数过少（仅 {n_sub} 字，原粤语口播 {n_spk} 字），存在漏翻后半句或删减分句问题；'
                '请按原句所有分句逐一 1 对 1 完整转为标准普通话，严禁缩写或省略后半句。'
            )
        if ratio > max_ratio:
            return (
                f'标准普通话字幕字数过多（{n_sub} 字，原粤语口播 {n_spk} 字），存在额外扩写；'
                '请仅做 1 对 1 等义转换，不要补充原句没有的内容。'
            )
    spk_clauses = [c for c in re.split(r'[，,；;：:。！？!?]+', _strip_parens(spoken)) if _net_char_count(c) >= 4]
    sub_clauses = [c for c in re.split(r'[，,；;：:。！？!?]+', _strip_parens(sub)) if _net_char_count(c) >= 4]
    if len(spk_clauses) >= 2 and len(sub_clauses) < len(spk_clauses) and n_sub < n_spk * 0.90:
        return (
            f'标准普通话字幕分句数不足（仅 {len(sub_clauses)} 个分句，原粤语口播有 {len(spk_clauses)} 个分句），'
            '请按原句逗号/分号逐分句完整写出普通话字幕，不得合并或漏掉后半句。'
        )
    return ''


def vision_review_dialect_guidance(dialect):
    """Return extra vision-review instructions so dialect terms or Mandarin-subtitle pairing are not misflagged."""
    code = normalize_dialect(dialect)
    if not code:
        return ''
    if code == 'yue':
        return (
            '【方言说明】本条为广东话（粤语）配音视频，画面字幕默认采用标准普通话原稿以便全国观众阅读；'
            '若封面或画面个别位置出现常见粤语口语词（如「睇/睇下/佢哋/喺/嘅/同/冇/畀/呢度」），属于正常方言表达，'
            '切勿将其误判为错别字、乱码或语言混用错误。请重点核查文字是否裁切、遮挡、黑屏、错人或明显事实错误。'
        )
    label = dialect_label(code, short=True)
    return (
        f'【方言说明】本条为{label}配音视频，字幕采用标准中文以便观众阅读，若画面个别用语含合规方言表达属于正常设计，'
        '请重点核查文字是否裁切、遮挡、黑屏或错人。'
    )


def normalize_dialect(value):
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ValueError('配音方言参数格式不正确。')
    cleaned = value.strip().lower()
    if not cleaned:
        return ''
    if cleaned not in DIALECT_MAP:
        raise ValueError(f'暂不支持该配音方言：{value.strip()}。目前仅支持广东话、长沙话、重庆话、陕西话或普通话。')
    return cleaned


def dialect_label(value, *, short=False):
    code = normalize_dialect(value)
    if not code:
        return '普通话' if short else DEFAULT_LABEL
    item = DIALECT_MAP[code]
    return item['shortLabel'] if short else item['label']


def supported_dialects(provider, model=None):
    prov = (provider or 'volcengine').strip().lower()
    if prov == 'aliyun':
        return ALIYUN_MODEL_SUPPORT.get(model or '', ())
    if prov == 'minimax':
        if model:
            return MINIMAX_MODEL_SUPPORT.get(model, ())
        return ('yue',)
    if prov == 'volcengine':
        if model:
            return VOLCENGINE_MODEL_SUPPORT.get(model, ())
        return ()
    return ()


def validate_dialect(value, provider, model=None):
    code = normalize_dialect(value)
    if not code:
        return ''
    allowed = supported_dialects(provider, model)
    if code not in allowed:
        label = DIALECT_MAP[code]['label']
        raise ValueError(f'当前所选语音模型不支持「{label}」，请改选支持的方言或恢复普通话。')
    return code


def aliyun_language_hints(dialect, model):
    code = validate_dialect(dialect, 'aliyun', model)
    if not code:
        return None
    hints = ALIYUN_LANGUAGE_HINTS.get(model, {}).get(code)
    return list(hints) if hints else None


def aliyun_instruction(dialect, model):
    code = validate_dialect(dialect, 'aliyun', model)
    if not code:
        return None
    return ALIYUN_INSTRUCTIONS.get(model, {}).get(code)


def aliyun_synthesis_params(dialect, model):
    code = validate_dialect(dialect, 'aliyun', model)
    if not code:
        return {}
    hints = aliyun_language_hints(code, model)
    if hints:
        return {'language_hints': hints}
    instruction = aliyun_instruction(code, model)
    if instruction:
        return {'instruction': instruction}
    return {}


def minimax_language_boost(dialect, model=None):
    code = validate_dialect(dialect, 'minimax', model)
    if not code:
        return None
    return MINIMAX_LANGUAGE_BOOST[code]


def volcengine_language_code(dialect, model):
    code = validate_dialect(dialect, 'volcengine', model)
    if not code:
        return 'zh'
    return VOLCENGINE_LANGUAGE_CODES.get(model, {}).get(code, 'zh')


def volcengine_dialect_instruction(dialect, model):
    code = validate_dialect(dialect, 'volcengine', model)
    if not code:
        return None
    return VOLCENGINE_DIALECT_INSTRUCTIONS.get(model, {}).get(code)


def preview_text(name, dialect=None):
    speaker_name = (name or '你的数字人')[:12]
    code = normalize_dialect(dialect)
    if code == 'yue':
        return f'大家好，我系{speaker_name}。好高兴同你见面。今日用呢段话，畀你听下我把声同讲话嘅节奏。'
    return f'大家好，我是{speaker_name}。很高兴和你见面。今天用这段话，给你听听我的声音和说话的节奏。'


def narration_dialect_guidance(dialect):
    code = normalize_dialect(dialect)
    if code == 'yue':
        return CANTONESE_NARRATION_GUIDANCE
    return ''


def adapts_closing_hook_for_dialect(dialect):
    """Return True when a person's bound closing hook should be adapted into dialect speech."""
    return normalize_dialect(dialect) == 'yue'


def cantonese_hook_adaptation_issue(actual_text, bound_hook, dialect):
    """Guardrail for Cantonese closing-hook adaptation: preserve numerals and avoid verbatim Mandarin copy."""
    if not bound_hook or not adapts_closing_hook_for_dialect(dialect):
        return ''
    actual = str(actual_text or '').strip()
    source = str(bound_hook or '').strip()
    if not actual:
        return '最后一段片尾钩子不能为空，请按绑定片尾钩子转为地道广东话（粤语）口语。'
    expected_nums = re.findall(r'\d+', source)
    missing_nums = [num for num in dict.fromkeys(expected_nums) if num not in actual]
    if missing_nums:
        return (
            f'最后一段片尾钩子遗漏了原钩子中的数字（{"、".join(missing_nums)}），'
            '请保留全部原数字、人物称呼与引流关键词，并保持地道广东话（粤语）口语。'
        )
    if re.sub(r'\s+', '', actual) == re.sub(r'\s+', '', source) and _MANDARIN_HOOK_MARKERS.search(source):
        return (
            '最后一段片尾钩子仍直接照抄了普通话原文，未转为地道广东话（粤语）口语。'
            '请在严格保留人物称呼、数字、引流关键词与原意的前提下，将最后一段自然改写为粤语口语'
            '（如将“我是/看完/想要/在/的”转为“我系/睇完/想/喺/嘅”）。'
        )
    return ''


def cantonese_opening_adaptation_issue(actual_text, bound_opening, dialect):
    """Guardrail for Cantonese opening-hook adaptation: preserve numerals and avoid verbatim Mandarin copy."""
    if not bound_opening or not adapts_closing_hook_for_dialect(dialect):
        return ''
    actual = str(actual_text or '').strip()
    source = str(bound_opening or '').strip()
    if not actual:
        return '第 1 段开头钩子不能为空，请按固定开头钩子转为地道广东话（粤语）口语。'
    if re.sub(r'\s+', '', actual) == re.sub(r'\s+', '', source) and _MANDARIN_HOOK_MARKERS.search(source):
        return (
            '第 1 段开头钩子仍直接照抄了普通话原文，未转为地道广东话（粤语）口语。'
            '请在严格保留人物称呼、机构口播名与原意的前提下，将第 1 段自然改写为粤语口语'
            '（如将“今天/看看/怎么/哪家/的”转为“今日/睇下/点样/边间/嘅”）。'
        )
    return ''


def public_catalog():
    return {
        'defaultLabel': DEFAULT_LABEL,
        'options': [dict(item) for item in DIALECTS],
        'support': {
            'aliyun': {k: list(v) for k, v in ALIYUN_MODEL_SUPPORT.items()},
            'minimax': {k: list(v) for k, v in MINIMAX_MODEL_SUPPORT.items()},
            'volcengine': {k: list(v) for k, v in VOLCENGINE_MODEL_SUPPORT.items()},
        },
        'hints': dict(MODEL_HINTS),
    }
