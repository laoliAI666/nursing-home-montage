"""Text-only writing inputs for the workbench's one-minute narration workflow."""
from random import Random


COMPLETE_NARRATION_POLICY = 2
DEFAULT_CTA = '邀请有意了解参观的家属留言。'
CORE_FACT_MAX = 4


def partition_facts(facts):
    """Split outline facts into (core_facts, optional_facts); legacy facts without priority stay core."""
    if not isinstance(facts, list):
        return [], []
    if not any(isinstance(row, dict) and row.get('priority') in ('core', 'optional') for row in facts):
        return list(facts), []
    core = [row for row in facts if isinstance(row, dict) and row.get('priority') != 'optional']
    optional = [row for row in facts if isinstance(row, dict) and row.get('priority') == 'optional']
    if not core and optional:
        return optional[:CORE_FACT_MAX], optional[CORE_FACT_MAX:]
    return core, optional


def draft_budget_window(budget, *, rules=None):
    """Slightly relax pre-TTS drafting bounds so LLMs avoid futile micro-oscillation before measured voice pace."""
    lower = int(budget['minUnits'])
    upper = int(budget['maxUnits'])
    custom = False
    if isinstance(rules, dict):
        from text_styles import extract_rules
        style_rules, _ = extract_rules(rules)
        custom = (style_rules.get('body') or {}).get('wordCountMode') == 'custom'
    pad_low = 5 if custom else 8
    pad_high = 10 if custom else 18
    return {
        **budget,
        'minUnits': max(min(lower, 60), lower - pad_low),
        'maxUnits': upper + pad_high,
    }


def outline_omission_limit(policy, fact_count, rules=None):
    if policy != COMPLETE_NARRATION_POLICY:
        return 0
    limit = 2
    if isinstance(rules, dict):
        from text_styles import extract_rules
        style_rules, _ = extract_rules(rules)
        limit = style_rules['body']['omissionLimit']
    return min(limit, max(0, fact_count - 1))


OUTLINE_RULES = (
    '根据机构原文全文，提炼一分钟养老机构探访口播的要点池，并严格分为「核心必讲（core）」与「可选补充（optional）」两层。'
    '【核心必讲 priority="core"】只精选 3 至 4 项最不可替代的硬核信息：优先保留明确的用户要求、机构定位/区位交通、核心照护特色、医护支持等原文实际存在的重点；'
    '全部 core 项的 text 合计务必精简控制在 coreUnits 个可读字内，避免长清单。'
    '【可选补充 priority="optional"】把其余有原文依据的亮点（如居住空间细节、文娱场地、膳食定制、周边配套、短期托养/康养旅居等）整理为可选要点，供单条口播按剩余字数和展开重点自由挑选。'
    '把不同服务方式合在同一项，把同类空间或设施概括为一项。评价、疗效、开业年份、规模数字、完整门牌、服务流程留作原文核对，除非用户明确要求。'
    '每项 text 只写一句或半句简明关键信息。一个要点只能引用一条原句，出处不同时可以拆项。只基于已提供原文完成，不要向用户提问。'
    '返回 {"facts":[{"topic":"主题","text":"关键信息","priority":"core","evidenceId":"e1"}]}（priority 只能是 "core" 或 "optional"，core 严格控制在 3–4 项）。'
)

COMPACT_OUTLINE = (
    '把候选的核心必讲要点压缩为一分钟口播的极简关键词索引，text 只写极简短语，不写完整句。'
    '保留家属理解机构和服务最核心的 3 至 4 项事实（用户明确点名要求的事实必须保留）；'
    '区位留地名与关键交通，特色服务留名称和适用人群，多种核心服务用顿号并列，空间不用列出所有房间。'
    '删掉开业时间、规模数字、地址门牌、就医时效、宣传、疗效、流程和多个并列例子。'
    '相关内容可合并，每项只引用一条候选的 evidenceId。所有 text 合计以 targetUnits 为目标，必须在 maxUnits 内。'
    '返回 {"facts":[{"topic":"短主题","text":"必须说出的关键词组","priority":"core","evidenceId":"e1"}]}。'
)

NARRATION_SYSTEM = (
    '为长辈和家属写一条养老机构介绍口播，以机构原文为唯一事实依据，让初次听到这家机构的人也能听懂。\n\n'
    '【开头要求】第 1 段只写 1 句（即数字人出场句，18–30 字，硬上限 34 字），按「本条变化参数」切入，自然引出看院背景或机构亮点；'
    '具体照护对象清单等要点放第 2 段承接。观众是初次刷到视频，开头必须自带完整前提，严禁无前提直接用“先看 XX/再看 XX/接着看……”起头。'
    '须在第 1 段直接说出输入中的「机构口播名」（原样使用，不要加括号，也不要把地名插进机构口播名中间），且全文只说一次，正文和结尾不重复报院名。\n\n'
    '【正文与结尾】优先按自然口语覆盖「核心必讲要点」（开头已讲过的内容正文不要重复）；再结合剩余字数预算和「本条变化参数.展开重点」，'
    '从「可选要点池」中自由挑选 1–3 项展开有原文依据的具体亮点，写到目标字数即停，严禁为塞满可选要点而超字数。'
    '同类空间或服务挑 2–3 个代表项讲顺口，避免一口气报长清单。结尾用一句话完成「咨询引导」；若为固定片尾钩子，按「咨询引导」要求保留并计入全稿字数。\n\n'
    '【硬性规则】\n'
    '- 严禁使用任何中英文括号；机构名直接使用输入提供的「机构口播名」，需交代地名时用正常语句自然说出。\n'
    '- 用日常大白话讲清具体安排，保留正式名称、适用对象与服务条件，省去宣传评价和未经核实的效果承诺。\n'
    '- 全稿含开头、正文和结尾须落在「字数要求」区间内（标点与空格不计，数字按实际读法计）。\n\n'
    '输出格式：{"paragraphs":["开头","正文段","结尾"]}（正文可分多段，每项只写实际要念的话）。'
)

NARRATION_REPAIR_SYSTEM = (
    '局部修订一条养老机构口播：只改「只改段落」指定的段落，其他段落原样保留；优先解决「返修信息.问题」并落实「必须保留」。\n\n'
    '【开头修订】若改第 1 段，只写 1 句（18–30 字，硬上限 34 字），自带完整前提，严禁无前提用“先看/再看/接着看……”起头；'
    '若第 1 段字数偏紧，可将原开头里的照护对象清单或细节顺移到第 2 段承接；第 1 段直接说出输入中的「机构口播名」，正文与结尾不重复院名。\n\n'
    '【字数与删改策略】替回原稿后须落在「替换段落字数」允许区间内（不得超出合计最多）。'
    '不要按比例平均缩水各段：已简练的短段可原样保留或微调，优先大刀阔斧压缩字数多、并列举例多或套话多的正文长段（可舍弃「可选要点池」中的次要内容，保留「核心必讲要点」）；偏短时从「可选要点池」补充有原文依据的具体细节。'
    '保留适用对象、服务条件与本条切入方式，正文不重复开头已讲过的事实。\n\n'
    '【硬性规则】严禁出现任何中英文括号；直接面向家属介绍，不写核验口吻；结尾按「咨询引导」与「必须保留」执行。\n\n'
    '输出格式：{"edits":[{"index":2,"text":"修订段落"}]}（段号从 1 起，每个指定段号返回一次）。'
)


def variations(facts, task_id, count, rules=None):
    """Use distinct opening topics first, with stable combinations on retry."""
    topics = list(dict.fromkeys(row['topic'] for row in facts))
    styles = ('家属提问', '从具体安排讲起', '直接介绍')
    if isinstance(rules, dict):
        from text_styles import extract_rules
        style_rules, _ = extract_rules(rules)
        configured = tuple(style_rules['opening'].get('openingStyles') or ())
        if configured:
            styles = configured
    rng = Random(task_id)
    rng.shuffle(topics)
    options = {}
    for topic in topics:
        options[topic] = [
            {'开场切入点': topic, '开场写法': style, '展开重点': focus}
            for style in styles
            for focus in topics
        ]
        rng.shuffle(options[topic])
    ordered = [choice for round_choices in zip(*(options[topic] for topic in topics))
               for choice in round_choices]
    return [ordered[i % len(ordered)] for i in range(count)]


def user_prompt(context, facts, budget, variation, preference, feedback, *, closing_hook=None, rules=None, dialect=None):
    from workflow import strip_parenthetical
    lower, upper = budget['minUnits'], budget['maxUnits']
    # Bias target slightly downward to counter LLM's natural 10-15% over-generation tendency.
    target_units = max(lower + 4, (lower + upper) // 2 - 14)
    default_cta = DEFAULT_CTA
    if isinstance(rules, dict):
        from text_styles import extract_rules
        style_rules, _ = extract_rules(rules)
        default_cta = style_rules['ending'].get('defaultCta') or DEFAULT_CTA
    adapt_hook = False
    if closing_hook and dialect:
        from voice_dialects import adapts_closing_hook_for_dialect
        adapt_hook = adapts_closing_hook_for_dialect(dialect)
    cta_guide = (
        f'固定片尾钩子（须转为地道广东话粤语口语，严格保留人物称呼、数字、引流关键词与原意，禁止括号）：{closing_hook}'
        if closing_hook and adapt_hook else
        f'固定片尾钩子（最后一段必须原样使用，一字不改）：{closing_hook}'
        if closing_hook else default_cta
    )
    raw_name = str(context.get('institutionName') or '').strip()
    spoken_name = strip_parenthetical(raw_name).strip() or raw_name
    core_facts, optional_facts = partition_facts(facts)
    fmt_fact = lambda fact: {
        '主题': fact['topic'],
        '关键信息': fact['text'],
        '对应原文': {'文件': fact['source'], '段落': fact['paragraph']},
    }
    value = {
        '机构口播名': spoken_name,
        '字数要求': {'目标': target_units, '最少': lower, '最多': upper},
        '核心必讲要点': [fmt_fact(fact) for fact in core_facts],
        '本条变化参数': variation,
        '咨询引导': cta_guide,
        '机构原文全文': context['sources'],
    }
    if optional_facts:
        value['可选要点池'] = [fmt_fact(fact) for fact in optional_facts]
    if dialect:
        from voice_dialects import narration_dialect_guidance
        dialect_note = narration_dialect_guidance(dialect)
        if dialect_note:
            value['口播语言要求'] = dialect_note
    answer = context.get('answer') or {}
    if any((context.get('requirements'), preference, answer.get('reply'), feedback)):
        value['补充要求'] = {'任务': context.get('requirements', ''), '本条': preference,
                           '答复': answer.get('reply'), '上次提示': feedback}
    return value


def edit_lengths(sizes, targets, budget):
    """Give total replacement budget and current per-paragraph counts; let the LLM allocate edits by density."""
    lower, upper = budget['minUnits'], budget['maxUnits']
    fixed = sum(size for index, size in enumerate(sizes) if index not in targets)
    current = sum(sizes[index] for index in targets)
    minimum = max(len(targets), lower - fixed)
    maximum = max(minimum, upper - fixed)
    wanted = min(max((lower + upper) // 2 - fixed, minimum), maximum)
    delta = wanted - current
    if delta < 0:
        action = f'需共删减约 {abs(delta)} 字（优先压缩正文长段，短段可保留或微调）'
    elif delta > 0:
        action = f'需共补充约 {delta} 字（结合原文补充有依据的细节）'
    else:
        action = '当前总字数合适，改完后保持在允许区间内即可'
    rows = [{'段号': index + 1, '现有字数': sizes[index]} for index in targets]
    return {
        '当前合计': current,
        '合计目标': wanted,
        '合计最少': minimum,
        '合计最多': maximum,
        '调整方向': action,
        '各段现有字数': rows,
    }
