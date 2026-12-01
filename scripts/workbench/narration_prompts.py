"""Text-only writing inputs for the workbench's one-minute narration workflow."""
from random import Random


COMPLETE_NARRATION_POLICY = 2
DEFAULT_CTA = '邀请有意了解参观的家属留言。'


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
    '根据机构原文全文，梳理每条综合介绍都要讲到的核心事实。逐段核对家属了解机构、照护或居住服务时有用的信息。'
    '优先保留明确的用户要求、机构定位与探望交通、照护方式和特色、居住和活动、日常生活服务、医护和就医等原文实际存在的核心主题。'
    '逐段审视全文，保留各类核心服务。把不同服务方式合在同一项，把同类空间或设施概括为一项。'
    '评价、疗效、开业年份、规模数字、完整门牌、周边资源清单、服务流程和设施举例保留在原文供写稿核对，'
    '除非用户明确要求或它就是本机构核心服务的唯一说明。区位保留地名和关键交通事实，特色服务保留名称和适用对象。'
    '每项 text 只写一句或半句实际必须说出的关键信息。把原文细节留给单条稿件选用。'
    '全部 text 合计控制在 outlineUnits 个可读字内。篇幅紧时压缩各项措辞和可选细节，保留各类核心服务。'
    '一个要点只能引用一条原句，出处不同时可以拆项。只基于已提供原文完成，不要向用户提问。'
    '返回 {"facts":[{"topic":"主题","text":"必须讲到的关键信息","evidenceId":"e1"}]}。'
)

COMPACT_OUTLINE = (
    '从候选事实制作一分钟养老机构介绍的必讲清单。你在编一个简短的关键词索引，text 只写极简短语，不写完整句。'
    '保留家属理解机构和服务的核心信息。候选中有机构所在地、探望交通时，分别留一个最短事实；'
    '机构定位的宣传描述也要省掉。有不同照护和生活服务时，保留不同服务形式和必要正式名称。'
    '有居住与活动时概括空间用途，原文既有室内也有室外活动时，两类都覆盖，各留最多一个例子。'
    '有特色服务时保留名称和适用人群，具体方法留作单篇例子。医护安排保留院内支持、就医方式等能区分的服务。'
    '删掉开业时间、规模数字、地址门牌、就医时效、宣传、疗效、流程和多个并列例子。'
    '用户明确点名要求的事实照常保留。相关内容可拆可合，每项只引用一条候选的 evidenceId。'
    '空间不用列出所有房间。多种核心服务用顿号并列，不添加宣传或效果。所有 text 合计以 targetUnits 为目标，必须在 maxUnits 内。'
    '返回 {"facts":[{"topic":"短主题","text":"必须说出的关键词组","evidenceId":"e1"}]}。'
)

NARRATION_SYSTEM = (
    '为长辈和家属写一条养老机构介绍口播，以机构原文为唯一事实依据，让第一次听到这家机构的人也能听懂。\n\n'
    '【开头要求】第 1 段只写 1 句（即数字人出场句，18–30 字，硬上限 34 字），按「本条变化参数」切入，自然引出看院背景或机构名称与核心亮点；'
    '具体照护对象清单等要点放第 2 段承接。观众是第一次刷到视频，开头必须自带完整前提，严禁无前提直接用“先看 XX/再看 XX/接着看……”起头。'
    '完整机构名称须在第 1 段自然说出且全文只说一次，正文和结尾不重复报院名。\n\n'
    '【正文与结尾】按自然口语覆盖「必讲要点」，开头已讲过的内容正文不要原样重复；同类空间或服务挑 2–3 个代表项讲顺口，避免一口气报长清单；'
    '结合「展开重点」把 1–2 个有原文依据的亮点讲具体。结尾用一句话完成「咨询引导」；若为固定片尾钩子，按「咨询引导」要求保留并计入全稿字数。\n\n'
    '【硬性规则】\n'
    '- 严禁使用任何中英文括号；若机构名或原文带括号说明（例如「某养老院（XX分院）」），口播直接省略括号及括号内文字（只念「某养老院」），需交代地名时用正常语句自然说出。\n'
    '- 用日常大白话讲清具体安排，保留正式名称、适用对象与服务条件，省去宣传评价和未经核实的效果承诺。\n'
    '- 全稿含开头、正文和结尾须落在「字数要求」区间内（标点与空格不计，数字按实际读法计）。\n\n'
    '输出格式：{"paragraphs":["开头","正文段","结尾"]}（正文可分多段，每项只写实际要念的话）。'
)

NARRATION_REPAIR_SYSTEM = (
    '局部修订一条养老机构口播：只改「只改段落」指定的段落，其他段落原样保留；优先解决「返修信息.问题」并落实「必须保留」。\n\n'
    '【开头修订】若改第 1 段，只写 1 句（18–30 字，硬上限 34 字），自带完整前提，严禁无前提用“先看/再看/接着看……”起头；'
    '若第 1 段字数偏紧，可将原开头里的照护对象清单或细节顺移到第 2 段承接；第 1 段自然说出机构口播名（省略括号及括号内文字），正文与结尾不重复院名。\n\n'
    '【字数与删改策略】替回原稿后须落在「替换段落字数」允许区间内（不得超出合计最多）。'
    '不要按比例平均缩水各段：已简练的短段可原样保留或微调，优先大刀阔斧压缩字数多、并列举例多或套话多的正文长段；偏短时补充有原文依据的具体细节。'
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
    lower, upper = budget['minUnits'], budget['maxUnits']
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
    value = {
        '机构名称': context['institutionName'],
        '字数要求': {'目标': (lower + upper) // 2, '最少': lower, '最多': upper},
        '必讲要点': [{'主题': fact['topic'], '必须讲到的关键信息': fact['text'],
                     '对应原文': {'文件': fact['source'], '段落': fact['paragraph']}} for fact in facts],
        '本条变化参数': variation,
        '咨询引导': cta_guide,
        '机构原文全文': context['sources'],
    }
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
