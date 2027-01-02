"""Structured editing and vision calls. The model cannot execute local tools."""
from collections import Counter
from copy import deepcopy
import math
from pathlib import Path
import re
import subprocess

from model_api import ModelResponseError, image_part
from duration import initial_budget, script_units
from narration_timing import MINUTE_TARGET
from narration_prompts import (
    COMPACT_OUTLINE, COMPLETE_NARRATION_POLICY, CORE_FACT_MAX, NARRATION_REPAIR_SYSTEM, NARRATION_SYSTEM,
    OUTLINE_RULES, edit_lengths, outline_omission_limit, partition_facts, user_prompt,
)
from workflow import spoken_characters, strip_parenthetical


NARRATOR_CONTEXT = (
    '任务中已选的人物是已配置的数字人解说角色。仅用机构资料和实拍做介绍，'
    '无需补充解说人的现实身份、机构关系、到访日期、实际行程或授权信息。'
    '未提供的非必需信息直接略过，只有缺少完成用户必需要求的资料才提问。'
)


NARRATION_OUTLINE = (
    '先照着共同提纲写口播，综合稿每条都要实际讲全共同要点。'
    'show 是可以展开的重点，只展开确认能直接呈现的细节或具体例子。'
    'brief 是重要但缺少直接画面的内容，一句话带过，相关院内场景只作背景。'
    '展柜不能当作照护方案的实拍，缺少画面时省去该方案的工具、操作和效果细节。'
    '区位可紧随院名简短交代。地铁线路、地址等补充细节按各条切入取舍，'
    '对家属探望有用时可在一句内说具体，不套用同一句。'
    '同批各条通过开头、叙述顺序、句式和少量例子区分。'
)


NARRATION_SOURCE_RULES = (
    '以机构文字原文为唯一事实依据，口播中出现的每一个空间、设施、物件、服务和细节必须且只能在文字原文中找到出处，严禁根据视频或图片画面补写原文未提及的物件或细节。'
    '保留正式名称和原文的适用范围，一处配置只描述这一处。'
    '直接向观众介绍，省去资料出处、宣传套话和未经核实的效果或承诺。'
)


def narration_material(context, facts):
    return {
        'institutionName': context['institutionName'],
        'requirements': context['requirements'],
        'original': context['sources'],
        'coreFacts': [
            {'text': row['text'], 'treatment': row['treatment'], 'visibleDetail': row['visibleDetail']}
            for row in facts
        ],
    }


def narration_length_instruction(budget):
    lower, upper = budget['minUnits'], budget['maxUnits']
    target = (lower + upper) // 2
    return (
        f'全文含开头、正文和结尾，必须在 {lower}–{upper} 个可读字之间，目标 {target} 字。'
        '标点和空格不计，数字按实际读法计。'
    )


class NeedsInput(ValueError):
    pass


class EditorialFeedback(ValueError):
    """The facts, requirements and visuals passed; the remaining issue is stylistic."""


class PlanError(ValueError):
    def __init__(self, message, candidate=None):
        super().__init__(message)
        self.candidate = candidate


def chunks(items, count):
    for start in range(0, len(items), count):
        yield items[start:start + count]


def source_evidence(sources):
    evidence = {}
    for source, text in sources.items():
        paragraphs = (part for part in re.split(r'\n[ \t\r]*\n', text) if part.strip())
        for number, paragraph in enumerate(paragraphs, 1):
            for quote in re.findall(r'[^。！？\r\n]+[。！？]*', paragraph):
                if quote.strip():
                    evidence[f'e{len(evidence) + 1}'] = {
                        'source': source, 'quote': quote.strip(), 'paragraph': number,
                    }
    return evidence


def frame(path, second=None, *, timeout=45):
    src = Path(path)
    if src.suffix.lower() in ('.heic', '.heif'):
        try:
            import hashlib
            from media_normalize import ensure_compatible_media
            import project_config as pc
            sha_hex = hashlib.sha256(src.read_bytes()).hexdigest()
            src, _ = ensure_compatible_media(src, sha_hex, pc.directory() / 'cache' / 'normalized-media')
        except Exception:
            pass
    seek = ['-ss', str(second)] if second is not None else []
    result = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', *seek, '-protocol_whitelist', 'file,pipe',
                             '-i', str(src), '-frames:v', '1',
                             '-vf', 'scale=768:768:force_original_aspect_ratio=decrease',
                             '-f', 'image2pipe', '-c:v', 'mjpeg', '-threads', '1', '-q:v', '4', 'pipe:1'],
                            capture_output=True, timeout=timeout)
    if result.returncode or not result.stdout.startswith(b'\xff\xd8'):
        raise ValueError('无法读取媒体检查帧，请确认本地素材可正常播放。')
    return result.stdout


class Editor:
    def __init__(self, skill, client, read, write, checkpoint):
        self.skill, self.client = skill, client
        self.read, self.write, self.checkpoint = read, write, checkpoint
        self.time_budget = lambda maximum: maximum

    def read_frame(self, path, second=None):
        return frame(path, second, timeout=self.time_budget(45))

    def rules(self, *names):
        return '\n\n'.join((self.skill / 'references' / (name + '.md')).read_text(encoding='utf-8')
                           for name in names)

    def ask(self, instruction, data, visuals=(), max_tokens=2400):
        self.checkpoint()
        images = []
        for label, data_bytes in visuals:
            images.extend([{'type': 'text', 'text': label}, image_part(data_bytes)])
        result = self.client.ask(instruction, data, images, max_tokens)
        self.checkpoint()
        return result

    def media(self, folder, inventory):
        root = Path(inventory['source']).resolve()
        visual = [x for x in inventory['files'] if x['kind'] in ('image', 'video')]
        cache = folder / 'independent-media-review.json'
        stored = self.read(cache, {})
        candidates = {f'M{i}': row for i, row in enumerate(visual, 1)}
        frames = {}

        def observe(ids):
            visuals = []
            for ident in ids:
                row = candidates[ident]
                if ident not in frames:
                    p = (root / row['path']).resolve()
                    if not p.is_relative_to(root):
                        raise ValueError('素材路径越出了所在机构目录。')
                    times = (.2 * row['duration'], .65 * row['duration']) if row['kind'] == 'video' else (None,)
                    frames[ident] = [(f'{ident} 图 {index}', self.read_frame(p, time)) for index, time in enumerate(times, 1)]
                visuals.extend(frames[ident])
            try:
                response = self.ask(
                    '按素材短编号观察实图。每个编号返回一条可见内容，视频对照两个时点描述可见运动；'
                    '同时标注 sceneType（exterior/lobby/corridor/lounge/room/dining/garden/activity/medical/bathroom/detail/other）'
                    '和 genericSafe（true 表示适合做通用院区背景空镜，卫生间/门牌/展柜/局部特写填 false）。'
                    '不凭图片推断护理水平或身份。JSON {"media":[{"id":"M1","description":"可见细节","motion":true,"sceneType":"lobby","genericSafe":true}]}。',
                    {'media': {i: candidates[i]['kind'] for i in ids}}, visuals)
            except ModelResponseError:
                return
            items = response.get('media')
            if not isinstance(items,list):return
            from media_normalize import classify_media_semantics
            observed = set()
            for item in items:
                if not isinstance(item,dict):continue
                ident,note = item.get('id'),item.get('description')
                if not isinstance(ident,str) or ident not in ids or ident in observed or not isinstance(note,str) or not note.strip():continue
                row = candidates[ident]
                sem = classify_media_semantics(
                    note.strip(),
                    row.get('path', ''),
                    scene_type=item.get('sceneType'),
                    generic_safe=item.get('genericSafe') if isinstance(item.get('genericSafe'), bool) else None,
                )
                stored[row['sha256']] = {
                    'description': note.strip()[:700],
                    'motion': row['kind'] == 'video' and item.get('motion') is True,
                    'sceneType': sem['sceneType'],
                    'genericSafe': sem['genericSafe'],
                    'lowRes': bool(row.get('lowRes')),
                }
                observed.add(ident)
            if observed:self.write(cache,stored)

        for group in chunks(list(candidates),4):
            missing = [i for i in group if candidates[i]['sha256'] not in stored]
            if missing:observe(missing)
            for ident in missing:
                if candidates[ident]['sha256'] not in stored:observe([ident])
        from media_normalize import classify_media_semantics, compute_scene_groups
        result = []
        for x in visual:
            if x['sha256'] not in stored:
                continue
            st_row = dict(stored[x['sha256']])
            if 'sceneType' not in st_row or 'genericSafe' not in st_row:
                sem = classify_media_semantics(st_row.get('description', ''), x.get('path', ''))
                st_row.setdefault('sceneType', sem['sceneType'])
                st_row.setdefault('genericSafe', sem['genericSafe'])
            merged = {k: x[k] for k in ('path', 'kind', 'duration', 'width', 'height')} | st_row
            merged['lowRes'] = bool(x.get('lowRes') or st_row.get('lowRes'))
            result.append(merged)
        groups = compute_scene_groups(result)
        group_counts = Counter(groups.values())
        for item in result:
            gid = groups.get(item['path'])
            if gid and group_counts.get(gid, 0) >= 2:
                item['sceneGroup'] = gid
        # Prioritize HD assets before low-resolution (<720p) assets while preserving relative order
        result.sort(key=lambda item: (1 if item.get('lowRes') else 0))
        if result and not any(x['kind'] == 'video' and x['motion'] for x in result):
            videos = [x for x in result if x['kind'] == 'video']
            fallback_pool = videos if videos else result
            for item in fallback_pool:
                item['motion'] = True
        return result

    def context(self, task, folder, answer, *, observe=True):
        inventory = self.read(folder / 'inventory.json')
        sources = {x['path']: x['text'] for x in inventory['files'] if x['kind'] == 'text'}
        target = task.get('targetDurationSeconds')
        return {
            'sources': sources, **({'media': self.media(folder, inventory)} if observe else {}),
            'institutionName': task.get('institutionName') or '',
            'requirements': task.get('requirements', ''), 'answer': answer,
            'durationBudget': initial_budget(target) if target is not None else {},
        }

    def batch_outline(self, context, evidence):
        data = {k: v for k, v in context.items() if k not in ('sources', 'media')}
        minute = context.get('durationBudget', {}).get('targetSeconds') == MINUTE_TARGET
        compact = minute and not context.get('requirements')
        observed = {f'M{i}': {k: shot[k] for k in ('path', 'kind', 'description')}
                    for i, shot in enumerate(context['media'], 1)}
        schema = ('只基于已提供原文和素材完成，不要向用户提问。'
                  '返回 JSON {"facts":[{"text":"一个共同要点","evidenceId":"e1",'
                  '"treatment":"show","mediaIds":["M1"],"visibleDetail":"从观察记录照抄的字句"}]}。')
        constraints = (
            '共同提纲涵盖照护、居住和院内生活。原文明确区分照护分区时，先把分区和本院的特色照护纳入共同提纲。'
            '逐项写成一个简短要点，综合稿每条都要讲全。'
            'show 只写画面直接呈现且原文支持的细节，列出对应素材编号，并从其中一份 description 原样复制一段 visibleDetail。'
            'text 必须由 evidenceId 对应的原句支持。文字只说适老化设施时，具体扶手等实拍例子只写在 visibleDetail。'
            '画面只支持一部分时，show 必须删去没拍到的并列内容。比如步道镜头可讲院内步道，不能带出未确认的空中花园。'
            '缺少直接画面但重要的事实标 brief，只用一句交代，少列细节。背景素材可以留空。'
            '服务方案、分区安排、服务时长和就医保障通常只在文字中有依据。'
            '普通展柜和相框不能确定是怀旧展区或记忆工具箱，普通房间不能确定属于某个照护分区，'
            '康复器械不能证明有医务室或绿色就医通道。'
            '地点只引出机构，不列为展开点。开业年份、规模、交通和数字清单通常不作为共同重点，由逐条按切入取舍。'
            '有辨识度的照护方案属于可简述的核心；没有方案画面时，只录名称和照护类型，省去工具、方法和效果。'
            '从 evidence 选择实际原文编号，不自造原文。durationBudget.sections.body 是每条正文的可读字数。'
            '先用两到三个短段分配正文容量，合并照护分区和特色照护等能同段交代的要点。'
            '优先保留用户必讲和实拍能说明的事实，把次要例子留在 supportingEvidence，避免共同提纲越来越长。'
        )
        data.update(evidence=evidence, observedMedia=observed)
        if compact:
            constraints += (
                '此批每篇至少 3 项、最多 5 项，每项只写一件事。共同事实要写成约 20 字的编辑提示，'
                '保留三类照护分区、机构特色照护、居室和公共生活中最有依据的内容。'
                '一句话里列两种以上设备、服务方法或设施性质的，一律改为有直接依据的一个例子。')
        feedback = ''
        for _ in range(3):
            result = self.ask(
                NARRATOR_CONTEXT + '先看 observedMedia 实际拍到了什么，再结合 evidence 选取三到六个共同要点。'
                + constraints + '资料不足时说明具体缺项。' + schema,
                {**data, 'feedback': feedback})
            try:
                self.validate_outline(result, evidence, observed)
                checked = self.ask(
                    '逐项核对 candidateFacts 对应的原文和实拍。若标为 show，审核素材观察文字是否真的能看到该要点，'
                    '可只保留有画面的部分；必须交代但镜头不直接支持的事实改为 brief；'
                    '次要、臃肿、重复或缺乏依据的条目删除。通常保留一篇能覆盖的三到六项共同核心，用户明确要求的要点照常保留。'
                    + constraints + '输出修正后的完整列表。' + schema,
                    {**data, 'candidateFacts': result['facts']})
                facts = self.validate_outline(checked, evidence, observed)
                if compact and len(facts) > 5:
                    raise PlanError('一分钟正文最多放 5 个共同事实。请合并最相关的项或删去次要项。')
                return facts
            except PlanError as exc:
                feedback = str(exc)
        question(result)
        raise ValueError('共同事实提炼未通过原文及对应素材校验。' + feedback)

    def complete_outline(self, context, evidence):
        body_units = context['durationBudget'].get('sections', {}).get('body')
        # Reserve <=45% of body budget for the 3-4 core facts so optional facts have room to breathe.
        core_units = max(65, round(body_units * 0.45)) if body_units else 85
        data = {
            'institutionName': context['institutionName'], 'original': context['sources'],
            'requirements': context['requirements'], 'answer': context['answer'],
            'durationBudget': context['durationBudget'], 'coreUnits': core_units, 'outlineUnits': core_units,
            'evidence': evidence,
        }
        feedback = ''
        for _ in range(3):
            candidate = self.ask(OUTLINE_RULES, {**data, 'feedback': feedback})
            question(candidate)
            try:
                facts = self.validate_complete_outline(candidate, evidence, requirements=context.get('requirements', ''))
                core_facts, optional_facts = partition_facts(facts)
                core_length = script_units({'sentences': core_facts})
                if core_units and core_length > core_units:
                    core_source_rows = [
                        row for row, parsed in zip(candidate['facts'], facts)
                        if parsed.get('priority') != 'optional'
                    ]
                    compacted_core = self.compact_outline(
                        core_source_rows, history=evidence, limit=core_units,
                        requirements=context['requirements'],
                    )
                    for row in compacted_core:
                        row['priority'] = 'core'
                    merged = [*compacted_core, *optional_facts]
                    return [{**row, 'id': f'f{i}'} for i, row in enumerate(merged, 1)]
                return facts
            except PlanError as exc:
                feedback = str(exc)
        raise PlanError('全文必讲提纲未通过原文核对。' + feedback)

    def compact_outline(self, candidates, *, history, limit, requirements):
        evidence = {row['evidenceId']: history[row['evidenceId']] for row in candidates}
        enriched = [{**row, 'source': history[row['evidenceId']]['source'],
                     'paragraph': history[row['evidenceId']]['paragraph']} for row in candidates]
        data = {'候选要点': enriched, '用户要求': requirements,
                'targetUnits': round(limit * 0.82), 'maxUnits': limit}
        feedback = ''
        best = None
        last_valid = None
        for _ in range(3):
            compact = self.ask(COMPACT_OUTLINE, {**data, 'feedback': feedback})
            try:
                facts = self.validate_complete_outline(compact, evidence, requirements=requirements, enforce_tier=False)
                for row in facts:
                    row['priority'] = 'core'
                last_valid = facts
                length = script_units({'sentences': facts})
                if best is None or length < best[0]:
                    best = (length, facts)
                if length > limit:
                    longest = sorted(
                        ((script_units({'sentences': [row]}), row['topic']) for row in facts),
                        reverse=True,
                    )[:3]
                    detail = '、'.join(f'{topic}({n}字)' for n, topic in longest)
                    raise PlanError(
                        f'核心必讲短语实数 {length} 字，超过预算 {limit} 字；请把最长的 {detail} 改写成极简关键词组。'
                    )
                return facts
            except PlanError as exc:
                feedback = str(exc)
        if best is not None:
            return best[1]
        if last_valid is not None:
            return last_valid
        raise PlanError(feedback)

    @staticmethod
    def validate_complete_outline(result, evidence, *, requirements='', enforce_tier=True):
        facts = result.get('facts')
        if not isinstance(facts, list) or not facts:
            raise PlanError('请返回至少一项有原文依据的必讲要点。')
        output = []
        for index, row in enumerate(facts, 1):
            if not isinstance(row, dict):
                raise PlanError(f'第 {index} 项需要主题、实际关键信息和原文编号。')
            topic, text, key = (row.get(name) for name in ('topic', 'text', 'evidenceId'))
            if not all(isinstance(value, str) and value.strip() for value in (topic, text, key)) or key not in evidence:
                raise PlanError(f'第 {index} 项需要主题、实际关键信息和有效原文编号。')
            raw_priority = str(row.get('priority') or '').strip().lower()
            priority = 'optional' if raw_priority == 'optional' else 'core'
            output.append({'id': f'f{index}', 'topic': topic.strip(), 'text': text.strip(),
                           'priority': priority, **evidence[key]})
        if enforce_tier and len(output) > CORE_FACT_MAX:
            core_indices = [i for i, row in enumerate(output) if row['priority'] != 'optional']
            if not core_indices:
                for row in output[:CORE_FACT_MAX]:
                    row['priority'] = 'core'
            elif len(core_indices) > CORE_FACT_MAX:
                req_text = str(requirements or '').strip()
                def _keep_rank(idx):
                    row = output[idx]
                    req_hit = 0
                    if req_text:
                        for token in re.findall(r'[\u4e00-\u9fff]{2,}', row['topic'] + ' ' + row['text']):
                            if token in req_text:
                                req_hit = 1
                                break
                    return (-req_hit, idx)
                keep = set(sorted(core_indices, key=_keep_rank)[:CORE_FACT_MAX])
                for idx in core_indices:
                    if idx not in keep:
                        output[idx]['priority'] = 'optional'
        return output

    @staticmethod
    def validate_outline(result, evidence, observed):
        facts = result.get('facts')
        if not isinstance(facts, list) or not 1 <= len(facts) <= 24:
            raise PlanError('请在 facts 中列出实际可核对的共同事实。')
        output = []
        for i, fact in enumerate(facts, 1):
            if not isinstance(fact, dict):
                raise PlanError(f'第 {i} 项必须填写事实、原文编号和素材关系。')
            text, key = fact.get('text'), fact.get('evidenceId')
            if not isinstance(text, str) or not text.strip() or not isinstance(key, str) or key not in evidence:
                raise PlanError(f'第 {i} 项必须包含非空的事实内容和 evidence 中实际存在的 evidenceId。')
            treatment, media_ids = fact.get('treatment'), fact.get('mediaIds')
            if (treatment not in ('show', 'brief') or not isinstance(media_ids, list)
                    or any(not isinstance(ident, str) or ident not in observed for ident in media_ids)
                    or (treatment == 'show' and not media_ids)):
                raise PlanError(f'第 {i} 项需要标注 show 或 brief，并使用 observedMedia 的编号。'
                                'show 至少要有一个直接相关的素材；缺少画面的重要事实用 brief，可留空素材。')
            detail = ''
            if treatment == 'show':
                detail = fact.get('visibleDetail')
                if not isinstance(detail, str) or not detail.strip() or not any(
                    detail.strip() in observed[ident]['description'] for ident in media_ids
                ):
                    raise PlanError(f'第 {i} 项的 visibleDetail 需要从该项选定素材的观察描述中原样摘录。')
                detail = detail.strip()
            paths = list(dict.fromkeys(observed[ident]['path'] for ident in media_ids))
            output.append({'id': f'f{i}', 'text': text.strip(), **evidence[key],
                           'treatment': treatment, 'mediaPaths': paths, 'visibleDetail': detail})
        return output

    def rebind_fact_references(self, sentences, references, candidate, *, editable=False, omit_unsupported=False):
        affected = {str(i):s for i,s in enumerate(sentences,1)
                    if any(ident not in references for ident in s.get('factIds',[]))
                    or (s.get('kind','fact')=='fact' and not s.get('factIds'))}
        if not affected:return
        response = self.ask(
            '只修复这些句子的事实引用。逐句选择能直接支持其中全部事实及限定词的原文编号。'
            '只能使用 evidence 中现有的编号，正文核心要点优先使用对应的 f 编号。'
            '允许修改文案时，如果原文只能支持句中的部分内容，在 rewrites 中给出简短的修订句，'
            '保留能证实的内容和原有主题。references 填修订句对应的编号。不能验证时填空数组。'
            '返回 {"references":{"句号":["原文编号"]},"rewrites":{"句号":"修订句"}}，使用输入的数字键。',
            {'sentences':{i:s['text'] for i,s in affected.items()},'evidence':references,'mayRewrite':editable},max_tokens=3000)
        bindings = response.get('references')
        rewrites = response.get('rewrites', {})
        if not isinstance(bindings,dict) or bindings.keys()!=affected.keys():
            raise PlanError('请按现有原文逐句纠正不存在的 factIds。',candidate)
        if not isinstance(rewrites,dict) or rewrites.keys()-affected.keys() or (rewrites and not editable):
            raise PlanError('请只修改指定句子的引用，保留不能改动的文案。',candidate)
        if any(not isinstance(value,str) or not value.strip() for value in rewrites.values()):
            raise PlanError('请用有出处的完整句子修复缺少引用的文案。',candidate)
        discarded=[]
        for i,s in affected.items():
            values=bindings[i]
            if not isinstance(values,list) or not values or any(not isinstance(v,str) or v not in references for v in values):
                if (omit_unsupported and 1<int(i)<len(sentences) and s.get('kind','fact')=='fact'
                        and not any(ident in references for ident in s.get('factIds',[]))):
                    discarded.append(int(i)-1)
                    continue
                raise PlanError(f'第 {i} 句仍缺少可核验的原文引用，请重新选择原文或改写。',candidate)
        for i,s in affected.items():
            if int(i)-1 in discarded:
                continue
            s['factIds']=list(dict.fromkeys(bindings[i]))
            if i in rewrites:
                s['text']=rewrites[i].strip()
        for index in sorted(discarded,reverse=True):
            del sentences[index]

    def fit_institution_labels(self, institution, context, candidate):
        locked_name = re.sub(r'[\r\n]+', '', str((context or {}).get('institutionName') or '')).strip()
        if locked_name:
            institution['name'] = locked_name
            institution['displayName'] = locked_name
        invalid = []
        if not locked_name and not self.short_brand_label(institution.get('displayName')):
            invalid.append('displayName')
        if not self.short_label(institution.get('headline')):
            invalid.append('headline')
        if not invalid:
            return
        labels = self.ask(
            '只修正片中标题条的字段：headline 为 1 至 12 个字符的简短实地探访主题；'
            'displayName 为完整准确的真实机构名称（1 至 24 个字符，保留括号内院区或地名，禁止缩写删地名）。'
            '保留原意和原文限定，禁止新增事实。按 labels 给出的键返回 JSON，值是字符串。',
            {'institutionName': institution.get('name', ''), 'labels': {key: institution.get(key) for key in invalid},
             'requirements': context['requirements']}, max_tokens=256)
        for key in invalid:
            label = labels.get(key)
            if key == 'headline':
                if self.short_label(label):
                    institution[key] = label.strip()
                else:
                    institution[key] = '养老机构实地探访'
            elif self.short_brand_label(label):
                institution[key] = label.strip()
            elif self.short_brand_label(institution.get('name')):
                institution[key] = str(institution['name']).strip()
            else:
                raise PlanError('请给出准确完整的机构名称作为 displayName（不超过 24 字）。', candidate)

    @staticmethod
    def short_label(value):
        return isinstance(value, str) and bool(value.strip()) and len(value) <= 12 and not any(c in value for c in '\r\n')

    @staticmethod
    def short_brand_label(value):
        return isinstance(value, str) and bool(value.strip()) and len(value.strip()) <= 24 and not any(c in value for c in '\r\n')

    def complete_common_facts(self, sentences, facts, missing, media, length):
        needed = {row['id']: row for row in facts if row['id'] in missing}
        response = self.ask(
            '只补齐 missing 中没有在口播覆盖的共同要点，保留其他句子。'
            '已有句子说清这个要点时，可填现有句号并保持该句原字，仅补原文编号。'
            '优先用现有句子承载事实。需要补新句时，sentence 填 null，text 写最短的口语表达，'
            '保留原文的数值、适用条件和范围，不加其他细节。path 从素材清单选一个直接画面或相关院内背景。'
            '各条合计须符合 durationBudget。空间不足时，把补句写短，后续会就地压缩其他正文。'
            '返回 JSON {"edits":{"共同事实编号":{"sentence":null,"text":"口播句","path":"素材路径"}}}。'
            '句号从 1 开始，首句及结尾不得修改。',
            {'missing': needed, 'durationBudget':length, 'spokenUnits':script_units({'sentences':sentences}),
             'sentences': {str(i): row['text'] for i, row in enumerate(sentences, 1)},
             'media': {path: info['description'] for path, info in media.items()}},
            max_tokens=2400)
        edits = response.get('edits')
        edits = edits if isinstance(edits, dict) else {}
        background = next(row['shots'][0] for row in sentences if row.get('shots'))
        additions = []
        for ident, fact in needed.items():
            edit = edits.get(ident)
            edit = edit if isinstance(edit, dict) else {}
            index = edit.get('sentence')
            text = edit.get('text')
            text = text.strip() if isinstance(text, str) else ''
            if type(index) is int and 1 < index < len(sentences) and (
                not text or text == sentences[index - 1]['text']
            ):
                row = sentences[index - 1]
                row['factIds'] = list(dict.fromkeys([*row.get('factIds', []), ident]))
                continue
            path = edit.get('path')
            if not isinstance(path, str) or path not in media:
                path = next((p for p in fact.get('mediaPaths', []) if p in media), None)
            shot = ({'path': path, 'sourceStart': 0, 'weight': 1,
                     'description': media[path]['description']} if path else dict(background))
            additions.append({'text': (text or fact['text']).rstrip('。！？') + '。',
                              'kind': 'fact', 'factIds': [ident], 'shots': [shot]})
        # A real CTA stays last; other flows append to the end.
        insertion = len(sentences) - (sentences[-1].get('kind') == 'cta')
        sentences[insertion:insertion] = additions

    _SHOT_REF_KEYS = ('path', 'source', 'mediaId', 'media_id', 'asset', 'id', 'clip')
    _MEDIA_ID_EXACT_RE = re.compile(r'^[\[\(\s]*(?:mediaById\.)?[mM]0*([1-9]\d*)[\]\)\s]*$')
    _MEDIA_ID_PREFIX_RE = re.compile(r'^[mM]0*([1-9]\d*)(?:\s*[-:：/（(].*)?$')

    @classmethod
    def resolve_media_ref(cls, raw, media_by_id=None, valid_paths=None):
        """Normalize a model-emitted media reference (M-id, prefixed M-id, path, or unique basename)."""
        if not isinstance(raw, str):
            return None
        text = raw.strip()
        if not text:
            return None
        media_map = media_by_id or {}
        if text in media_map:
            return media_map[text]['path']
        valid = valid_paths if valid_paths is not None else {row['path'] for row in media_map.values()}
        if text in valid:
            return text
        if valid:
            name = text.replace('\\', '/').rsplit('/', 1)[-1]
            matches = [p for p in valid if p.rsplit('/', 1)[-1] == name]
            if len(matches) == 1:
                return matches[0]
        if media_map:
            m = cls._MEDIA_ID_EXACT_RE.match(text) or cls._MEDIA_ID_PREFIX_RE.match(text)
            if m:
                key = f'M{int(m.group(1))}'
                if key in media_map:
                    return media_map[key]['path']
        return None

    @classmethod
    def normalize_sentence_shots(cls, shots, media_by_id=None, valid_paths=None):
        """Coerce minor model formatting drift in shot lists while reporting (normalized_shots, total, invalid)."""
        if not isinstance(shots, list):
            return [], 0, 0
        normalized = []
        invalid = 0
        for item in shots:
            if isinstance(item, str):
                resolved = cls.resolve_media_ref(item, media_by_id, valid_paths)
                if resolved:
                    normalized.append({'path': resolved, 'sourceStart': 0, 'weight': 1, 'match': 'context', 'description': ''})
                else:
                    invalid += 1
                    normalized.append({'path': item.strip(), 'sourceStart': 0, 'weight': 1, 'match': 'context', 'description': ''})
                continue
            if not isinstance(item, dict):
                invalid += 1
                normalized.append({})
                continue
            shot = dict(item)
            resolved = None
            for key in cls._SHOT_REF_KEYS:
                cand = shot.get(key)
                if isinstance(cand, str) and cand.strip():
                    resolved = cls.resolve_media_ref(cand, media_by_id, valid_paths)
                    if resolved:
                        break
            if resolved:
                shot['path'] = resolved
            else:
                invalid += 1
            normalized.append(shot)
        return normalized, len(normalized), invalid

    @staticmethod
    def _build_media_semantics(selected):
        from media_normalize import classify_media_semantics, compute_scene_groups
        sem_by_path = {}
        group_inputs = []
        for path, row in selected.items():
            sem = classify_media_semantics(
                row.get('description', ''),
                path,
                scene_type=row.get('sceneType'),
                generic_safe=row.get('genericSafe') if isinstance(row.get('genericSafe'), bool) else None,
            )
            sem_by_path[path] = {**sem, 'lowRes': bool(row.get('lowRes'))}
            group_inputs.append({'path': path, 'name': Path(path).name, 'description': row.get('description', ''), 'sceneType': sem['sceneType']})
        scene_groups = compute_scene_groups(group_inputs)
        return sem_by_path, scene_groups

    @staticmethod
    def repair_shots(
        sentence,
        selected,
        fact_media,
        *,
        moving=False,
        avoid_paths=(),
        used_counts=None,
        sem_by_path=None,
        scene_groups=None,
        sentence_scenes=None,
        is_opening=False,
    ):
        from media_normalize import infer_sentence_scene_types
        available = {path: row for path, row in selected.items() if not moving or row['motion']}
        if not available and moving:
            videos = {path: row for path, row in selected.items() if row.get('kind') == 'video'}
            available = videos or dict(selected)
        if not available:
            raise PlanError('当前工程缺少可用实拍素材。')
        if sem_by_path is None or scene_groups is None:
            sem_by_path, scene_groups = Editor._build_media_semantics(selected)
        if sentence_scenes is None:
            sentence_scenes = infer_sentence_scene_types(sentence.get('text', ''))
        counts = used_counts if used_counts is not None else Counter()
        avoid = set(avoid_paths)
        preferred = {path for ident in sentence.get('factIds', []) if isinstance(ident, str)
                     for path in fact_media.get(ident, []) if path in available}
        entrances = {path for path, row in available.items()
                     if any(word in row.get('description', '') for word in ('门头', '门牌', '入口', '外立面'))}
        specific_room = ('浴室', '淋浴', '卫生间', '洗手间', '马桶', '洗手台', '浴椅', '扶手', '拉绳', '卧室', '床铺', '衣柜')
        room_topics = ('居室', '卧室', '房间', '房型', '住', '卫浴', '浴室', '卫生间', '淋浴', '适老', '扶手', '床')
        allow_specific = any(word in sentence.get('text', '') for word in room_topics)
        shots = sentence['shots'] or [{}]
        repaired = []
        used_in_sentence = set()

        def pick_replacement():
            prev = repaired[-1]['path'] if repaired else None
            avoid_now = avoid | ({prev} if prev else set())
            avoid_groups = {scene_groups.get(p) for p in avoid_now if scene_groups.get(p)}
            opening_first = is_opening and not repaired

            def _rank(p):
                row = available[p]
                info = sem_by_path.get(p, {})
                st = info.get('sceneType')
                gid = scene_groups.get(p)
                same_prev = 1 if p in avoid_now else 0
                same_group = 1 if (gid and gid in avoid_groups) else 0
                in_sent = 1 if p in used_in_sentence else 0
                in_pref = 0 if p in preferred else 1
                if sentence_scenes and st in sentence_scenes:
                    topic_fit = 0
                    scene_rank = sentence_scenes.index(st)
                else:
                    topic_fit = 1
                    scene_rank = 10
                opening_bonus = 0 if (opening_first and p in entrances) else 1
                over_soft_cap = 1 if counts.get(p, 0) >= 2 else 0
                is_spec = any(w in row.get('description', '') for w in specific_room)
                safe_rank = 0 if (topic_fit == 0 or info.get('genericSafe') or (allow_specific and is_spec) or (not is_spec and st not in ('bathroom', 'detail'))) else 1
                low_res = 1 if info.get('lowRes') else 0
                return (
                    same_prev,
                    same_group,
                    in_sent,
                    in_pref,
                    opening_bonus,
                    over_soft_cap,
                    topic_fit,
                    scene_rank,
                    safe_rank,
                    counts.get(p, 0),
                    low_res,
                    0 if row.get('kind') == 'video' else 1,
                    -float(row.get('duration', 0)),
                )

            return min(available.keys(), key=_rank)

        for shot in shots:
            path = shot.get('path') if isinstance(shot, dict) else None
            if isinstance(path, str):
                path = path.strip()
                if path not in available:
                    name = path.replace('\\', '/').rsplit('/', 1)[-1]
                    matches = [key for key in available if key.rsplit('/', 1)[-1] == name]
                    if len(matches) == 1:
                        path = matches[0]
            if not isinstance(path, str) or path not in available:
                chosen_path = pick_replacement()
                chosen = available[chosen_path]
                counts[chosen_path] += 1
                used_in_sentence.add(chosen_path)
                repaired.append({'path': chosen_path, 'sourceStart': 0, 'weight': 1, 'match': 'context',
                                 'description': '仅作同机构环境背景。' + chosen['description']})
                continue
            source_start = shot.get('sourceStart', 0)
            try:
                start = float(source_start)
            except (ValueError, TypeError, OverflowError):
                start = 0
            if available[path]['kind'] != 'video' or not 0 <= start < available[path]['duration']:
                start = 0
            weight = shot.get('weight', 1)
            if type(weight) not in (int, float) or not math.isfinite(weight) or weight <= 0:
                weight = 1
            used_in_sentence.add(path)
            repaired.append({**shot, 'path': path, 'sourceStart': start, 'weight': weight})
        sentence['shots'] = repaired

    @staticmethod
    def ensure_shot_variety_and_coverage(sentences, selected, fact_media):
        """Eliminate consecutive duplicate/same-scene-group clips and ensure enough footage duration per sentence."""
        if len(selected) < 2:
            return

        from media_normalize import classify_media_semantics, compute_scene_groups, infer_sentence_scene_types

        specific_room = ('浴室', '淋浴', '卫生间', '洗手间', '马桶', '洗手台', '浴椅', '扶手', '拉绳', '卧室', '床铺', '衣柜')
        room_topics = ('居室', '卧室', '房间', '房型', '住', '卫浴', '浴室', '卫生间', '淋浴', '适老', '扶手', '床')

        sem_by_path = {}
        group_inputs = []
        for path, row in selected.items():
            sem = classify_media_semantics(
                row.get('description', ''),
                path,
                scene_type=row.get('sceneType'),
                generic_safe=row.get('genericSafe') if isinstance(row.get('genericSafe'), bool) else None,
            )
            sem_by_path[path] = {**sem, 'lowRes': bool(row.get('lowRes'))}
            group_inputs.append({'path': path, 'name': Path(path).name, 'description': row.get('description', ''), 'sceneType': sem['sceneType']})
        scene_groups = compute_scene_groups(group_inputs)

        def group_of(path):
            return scene_groups.get(path) if path else None

        def capacity(shot):
            row = selected[shot['path']]
            if row['kind'] == 'video':
                return max(0.0, float(row.get('duration', 0)) - float(shot.get('sourceStart', 0)))
            return 4.5

        def is_specific_room(row):
            desc = row.get('description', '')
            return any(word in desc for word in specific_room)

        def pick(candidates, used, avoid, preferred=(), *, allow_specific=True, avoid_groups=(), sentence_scenes=()):
            avoid_g = {g for g in avoid_groups if g}
            first = [p for p in preferred if p in candidates and p not in avoid and group_of(p) not in avoid_g]
            rest = [p for p in candidates if p not in avoid and p not in first]
            if not allow_specific:
                neutral = [
                    p for p in rest
                    if (not is_specific_room(candidates[p]))
                    or (sentence_scenes and sem_by_path.get(p, {}).get('sceneType') in sentence_scenes)
                ]
                if neutral:
                    rest = neutral

            def _rank(p):
                info = sem_by_path.get(p, {})
                st = info.get('sceneType')
                same_group = 1 if (avoid_g and group_of(p) in avoid_g) else 0
                if sentence_scenes and st in sentence_scenes:
                    topic_fit = 0
                    scene_rank = sentence_scenes.index(st)
                else:
                    topic_fit = 1
                    scene_rank = 10
                safe_rank = 0 if (topic_fit == 0 or info.get('genericSafe') or not is_specific_room(candidates[p])) else 1
                low_res = 1 if info.get('lowRes') else 0
                return (
                    same_group,
                    topic_fit,
                    scene_rank,
                    safe_rank,
                    low_res,
                    0 if candidates[p]['kind'] == 'video' else 1,
                    used.get(p, 0),
                    -float(candidates[p].get('duration', 0)),
                )

            rest.sort(key=_rank)
            pool = first + rest
            return pool[0] if pool else None

        def make_shot(path, available, preferred, weight=1):
            row = available[path]
            direct = path in preferred
            desc = row['description'] if direct else '仅作同机构环境背景。' + row['description']
            return {'path': path, 'sourceStart': 0, 'weight': weight,
                    'match': 'direct' if direct else 'context', 'description': desc}

        used = Counter(shot['path'] for s in sentences for shot in s['shots'])
        prev_path = None
        for i, sentence in enumerate(sentences):
            moving = i == 0 or sentence.get('kind') == 'cta'
            available = {p: row for p, row in selected.items() if not moving or row['motion']}
            if not available and moving:
                videos = {p: row for p, row in selected.items() if row.get('kind') == 'video'}
                available = videos or dict(selected)
            preferred = [p for ident in sentence.get('factIds', []) if isinstance(ident, str)
                         for p in fact_media.get(ident, []) if p in available]
            allow_specific = any(word in sentence.get('text', '') for word in room_topics)
            sentence_scenes = infer_sentence_scene_types(sentence.get('text', ''))
            next_first = (sentences[i + 1]['shots'][0]['path']
                          if i + 1 < len(sentences) and sentences[i + 1].get('shots') else None)

            # 1. Remove consecutive same-asset or same-scene-group repeats (across boundary and within sentence).
            shots = sentence['shots']
            for j, shot in enumerate(shots):
                prev = prev_path if j == 0 else shots[j - 1]['path']
                same_asset = shot['path'] == prev
                same_group = bool(prev and group_of(shot['path']) and group_of(shot['path']) == group_of(prev))
                if not (same_asset or same_group):
                    continue
                after = shots[j + 1]['path'] if j + 1 < len(shots) else next_first
                avoid = {prev, shot['path']} | ({after} if after else set())
                avoid_g = {group_of(prev), group_of(shot['path']), group_of(after)}
                alt = (
                    pick(available, used, avoid, preferred, allow_specific=allow_specific,
                         avoid_groups=avoid_g, sentence_scenes=sentence_scenes)
                    or pick(available, used, {prev}, preferred, allow_specific=allow_specific,
                            avoid_groups={group_of(prev)}, sentence_scenes=sentence_scenes)
                )
                if alt and group_of(alt) != group_of(prev):
                    used[shot['path']] = max(0, used[shot['path']] - 1)
                    used[alt] += 1
                    shots[j] = make_shot(alt, available, preferred, shot.get('weight', 1))

            # 2. Ensure duration coverage AND brisk multi-shot pacing (~2.0s fast-cut opening).
            est = max(2.2, len(spoken_characters(sentence['text'])) / 3.2)
            max_shot_sec = 2.0 if i == 0 else 4.0
            max_shots = 8 if i == 0 else 5
            min_shots = min(max_shots, max(3 if i == 0 and est >= 4.5 else 1, math.ceil(est / max_shot_sec)))
            added = False
            while (sum(capacity(s) for s in shots) < est or len(shots) < min_shots) and len(shots) < max_shots:
                current_paths = {s['path'] for s in shots}
                current_groups = {group_of(s['path']) for s in shots}
                last = shots[-1]['path']
                avoid = current_paths | ({prev_path} if prev_path else set()) | ({next_first} if next_first else set())
                avoid_g = current_groups | {group_of(prev_path), group_of(next_first)}
                alt = pick(available, used, avoid, preferred, allow_specific=allow_specific,
                           avoid_groups=avoid_g, sentence_scenes=sentence_scenes)
                if alt is None or group_of(alt) in avoid_g:
                    cand = pick(available, used, {last} | ({next_first} if next_first else set()),
                                preferred, allow_specific=allow_specific,
                                avoid_groups={group_of(last), group_of(next_first)}, sentence_scenes=sentence_scenes)
                    if cand is not None:
                        alt = cand
                if alt is None:
                    alt = pick(available, used, {last}, preferred, allow_specific=allow_specific,
                               avoid_groups={group_of(last)}, sentence_scenes=sentence_scenes)
                if alt is None:
                    break
                used[alt] += 1
                shots.append(make_shot(alt, available, preferred, 1))
                added = True
            if added:
                for sh in shots:
                    sh['weight'] = 1

            prev_path = shots[-1]['path']

        # 3. Global repetition cap & intra-sentence anti-pingpong guard.
        total_shots = sum(len(s['shots']) for s in sentences)
        pool_size = len(selected)
        max_per_asset = max(3, math.ceil(total_shots / max(1, pool_size)) + 1)
        used = Counter(sh['path'] for s in sentences for sh in s['shots'])
        seen_so_far = Counter()
        prev_path = None
        for i, sentence in enumerate(sentences):
            moving = i == 0 or sentence.get('kind') == 'cta'
            available = {p: row for p, row in selected.items() if not moving or row['motion']}
            if not available and moving:
                videos = {p: row for p, row in selected.items() if row.get('kind') == 'video'}
                available = videos or dict(selected)
            preferred = [p for ident in sentence.get('factIds', []) if isinstance(ident, str)
                         for p in fact_media.get(ident, []) if p in available]
            allow_specific = any(word in sentence.get('text', '') for word in room_topics)
            sentence_scenes = infer_sentence_scene_types(sentence.get('text', ''))
            next_first = (sentences[i + 1]['shots'][0]['path']
                          if i + 1 < len(sentences) and sentences[i + 1].get('shots') else None)
            shots = sentence['shots']
            seen_in_sent = set()
            for j, shot in enumerate(shots):
                cur = shot['path']
                over_global_cap = seen_so_far[cur] >= max_per_asset
                intra_dup = (
                    cur in seen_in_sent
                    and len(available) >= 4
                    and (shot.get('match') != 'direct' or used[cur] > max_per_asset)
                )
                if over_global_cap or intra_dup:
                    prev = prev_path if j == 0 else shots[j - 1]['path']
                    after = shots[j + 1]['path'] if j + 1 < len(shots) else next_first
                    avoid = seen_in_sent | {cur} | ({prev} if prev else set()) | ({after} if after else set())
                    avoid_g = {group_of(prev), group_of(after)}
                    # Only consider strictly less-used, safe/topic-fit candidates within the global cap.
                    eligible = {
                        p: row for p, row in available.items()
                        if p not in avoid
                        and used.get(p, 0) < max_per_asset
                        and used.get(p, 0) + 1 < used.get(cur, 0) + (0 if over_global_cap else 1)
                        and (
                            (sentence_scenes and sem_by_path.get(p, {}).get('sceneType') in sentence_scenes)
                            or sem_by_path.get(p, {}).get('genericSafe')
                            or (allow_specific and is_specific_room(row))
                            or (not is_specific_room(row) and sem_by_path.get(p, {}).get('sceneType') not in ('bathroom', 'detail'))
                        )
                    }
                    alt = pick(
                        eligible, used, avoid, preferred,
                        allow_specific=allow_specific,
                        avoid_groups=avoid_g,
                        sentence_scenes=sentence_scenes,
                    )
                    if alt and group_of(alt) not in avoid_g:
                        used[cur] = max(0, used[cur] - 1)
                        used[alt] += 1
                        shots[j] = make_shot(alt, available, preferred, shot.get('weight', 1))
                        cur = alt
                seen_so_far[cur] += 1
                seen_in_sent.add(cur)
            if shots:
                prev_path = shots[-1]['path']

    def rebuild_narration(self, reference_plan, context, facts, evidence, previous, index, preference, *, dialect=None):
        dialect_note = ''
        if dialect:
            from voice_dialects import narration_dialect_guidance
            dialect_note = narration_dialect_guidance(dialect)
        result = self.ask(
            '上一轮完整策划缺少口播结构，本轮只重写口播并选择真实镜头。'
            + NARRATION_OUTLINE +
            (dialect_note + '\n' if dialect_note else '') +
            '完整口播受 durationBudget 限制。用 sections 分配开头、正文和咨询结尾，事例每段最多一个。'
            '使用实际 facts 和 evidence 的编号，每个共同事实一定写进正文并在对应句标明 f 编号。'
            'preference 是本条要求。开头和结尾选观察到运动的视频，各句也可填写一个相关背景的 path。'
            '写成与 previous 切入和叙述顺序有区别的完整版本。'
            '返回 JSON {"openingAngle":"切入","structure":"顺序","coverAngle":"主题","title":"本条标题",'
            '"sentences":[{"text":"口播句","kind":"hook|fact|cta","factIds":["f1"],"path":"素材路径"}]}。',
            {'institutionName': context['institutionName'], 'facts': facts, 'evidence': evidence,
             'media': context['media'], 'previous': previous, 'index': index + 1, 'preference': preference,
             'durationBudget':context.get('durationBudget', {}),
             **({'voiceDialect': dialect} if dialect else {})},
            max_tokens=4500)
        if not isinstance(result.get('sentences'), list) or not result['sentences']:
            raise PlanError('模型的独立口播补稿没有返回句子，请重新生成。')
        plan = deepcopy(reference_plan)
        sentences = []
        for item in result['sentences']:
            if not isinstance(item, dict):
                raise PlanError('独立口播补稿中的句子需要文字和事实引用。')
            sentence = {key: item[key] for key in ('text', 'kind', 'factIds') if key in item}
            sentence['shots'] = [{'path': item.get('path'), 'sourceStart': 0, 'weight': 1}]
            sentences.append(sentence)
        plan['sentences'] = sentences
        title = result.get('title')
        if isinstance(title, str) and title.strip() and not any(char.isdigit() for char in title):
            plan['publication']['title'] = title.strip()
        return {**result, 'plan': plan}

    def draft_narration(
        self,
        context,
        facts,
        preference,
        budget,
        index,
        feedback='',
        *,
        variation=None,
        remember=None,
        closing_hook=None,
        opening_hook=None,
        opening_has_institution=True,
        opening_verbatim=False,
        person_name=None,
        rules=None,
        dialect=None,
    ):
        dialect_note = ''
        adapt_hook = False
        if dialect:
            from voice_dialects import adapts_closing_hook_for_dialect, narration_dialect_guidance
            dialect_note = narration_dialect_guidance(dialect)
            adapt_hook = bool((closing_hook or opening_hook) and adapts_closing_hook_for_dialect(dialect))
        if variation is not None:
            from text_styles import build_narration_system_prompt
            if isinstance(rules, dict):
                system_prompt = build_narration_system_prompt(
                    rules,
                    dialect=dialect,
                    bound_opening=opening_hook,
                    opening_has_institution=opening_has_institution,
                    opening_verbatim=opening_verbatim,
                )
            else:
                system_prompt = NARRATION_SYSTEM + ('\n\n' + dialect_note if dialect_note else '')
            user = user_prompt(
                context,
                facts,
                budget,
                variation,
                preference,
                feedback,
                closing_hook=closing_hook,
                opening_hook=opening_hook,
                opening_has_institution=opening_has_institution,
                opening_verbatim=opening_verbatim,
                person_name=person_name,
                rules=rules,
                dialect=dialect,
            )
            if remember:
                remember(system_prompt, user)
            result = self.ask(system_prompt, user, max_tokens=2500)
            return self.narration_paragraphs(result)
        # A rotation changes the entry point while every script keeps the same facts.
        ordered = facts[index % len(facts):] + facts[:index % len(facts)]
        cta_rule = (
            f'结尾最后一段须以该数字人绑定的固定片尾钩子为蓝本，严格保留人物称呼、数字、引流关键词与原意，并转为地道广东话（粤语）口语（禁括号）：「{closing_hook}」。'
            if adapt_hook else
            f'结尾最后一段必须原样使用该数字人绑定的固定片尾钩子（一字不改）：「{closing_hook}」。'
            if closing_hook else '结尾留一句留言咨询参观。'
        )
        payload = {**narration_material(context, ordered), 'preference': preference, 'feedback': feedback}
        if closing_hook:
            payload['boundClosingHook'] = closing_hook
        if dialect_note:
            payload['voiceDialect'] = dialect
            payload['dialectGuidance'] = dialect_note
        result = self.ask(
            '用客观自然的带看口吻，给长辈和家属写一篇养老机构探访口播。'
            + (dialect_note + ' ' if dialect_note else '')
            + '开头尽早交代是哪家机构，可从一个具体特点切入。正文讲全 coreFacts，相关要点可合段。'
            '用户明确要求专题时按专题写。' + cta_rule
            + NARRATION_SOURCE_RULES + narration_length_instruction(budget) +
            '篇幅偏短时，从原文和实拍里补充能把要点讲清楚的细节。通读去掉套话和重复。'
            '输出 {"paragraphs":["开头","正文段","结尾"]}，正文可有多段，每段只填实际要念的话。',
            payload,
            max_tokens=2500)
        return self.narration_paragraphs(result)

    @staticmethod
    def narration_paragraphs(result):
        raw = result.get('paragraphs')
        if not isinstance(raw, list):
            raise PlanError('口播需要以独立开头、正文和结尾段落返回。')
        parts = [part.strip() for part in raw if isinstance(part, str) and part.strip()]
        if len(parts) < 3 and len(parts) >= 1:
            expanded = [seg.strip() for item in parts for seg in re.split(r'\n+', item) if seg.strip()]
            if 3 <= len(expanded) <= 12:
                parts = expanded
        if not 3 <= len(parts) <= 12:
            raise PlanError('口播需要以独立开头、正文和结尾段落返回。')
        return parts

    def revise_narration(
        self,
        parts,
        targets,
        issues,
        context,
        facts,
        budget,
        preference='',
        *,
        variation=None,
        remember=None,
        closing_hook=None,
        opening_hook=None,
        opening_has_institution=True,
        opening_verbatim=False,
        person_name=None,
        rules=None,
        dialect=None,
    ):
        dialect_note = ''
        adapt_hook = False
        if dialect:
            from voice_dialects import adapts_closing_hook_for_dialect, narration_dialect_guidance
            dialect_note = narration_dialect_guidance(dialect)
            adapt_hook = bool((closing_hook or opening_hook) and adapts_closing_hook_for_dialect(dialect))
        if variation is not None:
            from text_styles import build_narration_repair_prompt, extract_rules
            if isinstance(rules, dict):
                repair_prompt = build_narration_repair_prompt(
                    rules,
                    dialect=dialect,
                    bound_opening=opening_hook,
                    opening_has_institution=opening_has_institution,
                    opening_verbatim=opening_verbatim,
                )
            else:
                repair_prompt = NARRATION_REPAIR_SYSTEM + ('\n' + dialect_note if dialect_note else '')
            style_rules, _ = extract_rules(rules) if isinstance(rules, dict) else (None, None)
            sizes = [script_units({'sentences': [{'text': text}]}) for text in parts]
            user = user_prompt(
                context,
                facts,
                budget,
                variation,
                preference,
                '',
                closing_hook=closing_hook,
                opening_hook=opening_hook,
                opening_has_institution=opening_has_institution,
                opening_verbatim=opening_verbatim,
                person_name=person_name,
                rules=rules,
                dialect=dialect,
            )
            protected = ['用户明确要求的内容，原文中的正式名称、适用对象和服务条件；严禁编造或补充原文未提及的任何设施或物品。']
            if dialect_note:
                protected.append('全程保持地道广东话（粤语）口语写法，不要改回普通话书面语。')
            req_open_name = True if not style_rules else bool(style_rules['opening'].get('requireInstitutionInOpening', True))
            mention_once = True if not style_rules else bool(style_rules['opening'].get('institutionMentionOnce', True))
            if opening_hook:
                if adapt_hook and not opening_verbatim:
                    protected.append(f'第 1 段基于固定开头钩子「{opening_hook}」，须严格保留人物称呼{"、机构口播名" if opening_has_institution else ""}与原意，并转为地道广东话（粤语）口语（禁括号）。')
                else:
                    protected.append(f'第 1 段为固定开头钩子，必须原样保留：{opening_hook}')
                if not opening_has_institution and 1 in targets and req_open_name and (name := user.get('机构口播名') or user.get('机构名称') or context.get('institutionName')):
                    spoken_name = strip_parenthetical(name).strip() or name
                    once_note = '，全文只说一次。' if mention_once else '。'
                    protected.append(f'因第 1 段为通用片头钩子，第 2 段（正文开头）须直接自然说出机构口播名「{spoken_name}」（严禁带括号，也不要把括号内的地名插在机构名中间）{once_note}')
            elif 0 in targets and req_open_name and (name := user.get('机构口播名') or user.get('机构名称') or context.get('institutionName')):
                spoken_name = strip_parenthetical(name).strip() or name
                once_note = '，全文只说一次。' if mention_once else '。'
                protected.append(f'第 1 段须直接说出机构口播名「{spoken_name}」（严禁带括号，也不要把括号内的地名插在机构名中间）{once_note}')
            first_sent_limit = 34 if not style_rules else int(style_rules['opening'].get('firstSentenceMaxChars', 34))
            soft_hi = max(18, min(first_sent_limit - 8, 26))
            if 0 in targets and not opening_hook:
                move_hint = '若第 1 段字数偏紧，可将原开头的区位、数字、照护对象清单或细节顺移到第 2 段承接，' if 1 in targets else ''
                protected.append(
                    f'第 1 段只写 1 句短句（目标 18–{soft_hi} 字，硬上限 {first_sent_limit} 字；逗号不断句，最多 1 个逗号），'
                    f'自带完整前提，严禁无前提以“先看/再看/接着看……”起头；{move_hint}优先保证自然顺口。'
                )
            if closing_hook:
                if adapt_hook:
                    protected.append(f'最后一段基于数字人固定片尾钩子「{closing_hook}」，须严格保留人物称呼、数字、引流关键词与原意，并转为地道广东话（粤语）口语（禁括号）。')
                else:
                    protected.append(f'最后一段为数字人绑定的固定片尾钩子，必须原样保留：{closing_hook}')
            elif len(parts) - 1 in targets:
                protected.append(f'最后一段只保留一个咨询动作：{user["咨询引导"]}')
            user['返修信息'] = {
                '上一稿': parts, '问题': issues, '只改段落': [i + 1 for i in targets],
                '必须保留': protected,
                '替换段落字数': edit_lengths(sizes, targets, budget, first_sentence_limit=first_sent_limit if (0 in targets and not opening_hook) else None),
            }
            if remember:
                remember(repair_prompt, user)
            result = self.ask(repair_prompt, user, max_tokens=2600)
        else:
            result = self.ask(
                '用客观自然的带看口吻局部修订养老机构探访口播。'
                + (dialect_note + ' ' if dialect_note else '')
                + '只改 targets 中编号的段落，优先解决 issues。以下字数按替回后的全文计算。'
                + narration_length_instruction(budget) + NARRATION_SOURCE_RULES +
                '保留本条必讲事实、开头的机构语境和最后一个咨询动作。增加字数时补有依据的细节，'
                '减少时先压重复或次要细节。相似问题按原意重组句式与衔接。'
                '返回 {"edits":[{"index":2,"text":"修订后的段落"}]}，index 从 1 起，每个指定编号返回一次。',
                {**narration_material(context, facts), 'preference': preference,
                 'paragraphs': parts, 'targets': [i + 1 for i in targets], 'issues': issues,
                 **({'voiceDialect': dialect, 'dialectGuidance': dialect_note} if dialect_note else {})},
                max_tokens=2600)
        edits = result.get('edits')
        if not isinstance(edits, list) or any(not isinstance(edit, dict) for edit in edits):
            raise PlanError('返修需返回指定段落。')
        replacements = {}
        for edit in edits:
            idx = edit.get('index')
            if isinstance(idx, str) and idx.strip().isdigit():
                idx = int(idx.strip())
            if type(idx) is not int or (idx - 1) in replacements:
                raise PlanError('返修需逐一修改指定段落并保留有效正文。')
            replacements[idx - 1] = edit.get('text')
        if (not replacements or not set(replacements).issubset(targets)
                or any(not isinstance(text, str) or not text.strip() for text in replacements.values())):
            raise PlanError('返修需逐一修改指定段落并保留有效正文。')
        return [replacements.get(i, part).strip() for i, part in enumerate(parts)]

    def polish_narration(
        self,
        parts,
        context,
        budget,
        *,
        lock_first=False,
        lock_last=False,
        rules=None,
        dialect=None,
    ):
        """Lightweight single-pass 'say it like a human' (去 AI 味/消重复) polish strictly on text sources."""
        if not isinstance(parts, list) or len(parts) < 3:
            return list(parts or [])
        editable = [
            i for i in range(len(parts))
            if not (lock_first and i == 0) and not (lock_last and i == len(parts) - 1)
        ]
        # Only polish body paragraphs by default (keep CTA stable unless unlocked & non-trivial)
        editable = [i for i in editable if 0 < i < len(parts) - 1]
        if not editable:
            return list(parts)
        banned_words = []
        if isinstance(rules, dict):
            from text_styles import extract_rules
            _, banned = extract_rules(rules)
            if banned.get('enabled'):
                banned_words = list(banned.get('words') or [])
        dialect_note = ''
        if dialect:
            from voice_dialects import narration_dialect_guidance
            dialect_note = narration_dialect_guidance(dialect)
        prompt = (
            '对以下养老机构口播正文做一次轻量“说人话、去 AI 味与消重复”精修（只改需要改的段落，已经自然顺口的段落原样跳过不要硬改）。\n'
            '【重点排查并修正 4 类问题】\n'
            '1）生造词、晦涩别扭的动补搭配或书面翻译腔（如“安排得开”“温柔托底”“保驾护航”“品质栖居”“赋能”），改成中老年人和子女平时聊天一听就懂的大白话（如“都有专门的场地/房间很全”“平时看病很方便”）；\n'
            '2）从原文照搬的宣传口号或空泛升华（如“打开养老的6种幸福方式”“暖到心坎”“退休不是退场”），洗成平实具体的事实说明；\n'
            '3）同一句内重复高频词（如一句里说两次“日常健康”）或相邻两句/跨句重复说同一件事（如重复念空调新风），删去冗余重复；\n'
            '4）对照机构原文全文，如果发现口播里混入了任何原文没写过的物件或细节，立即删去。\n'
            '【绝对底线】\n'
            '- 只可修改 editableIndexes 指定的正文段落；第 1 段和最后一段严禁改动；\n'
            '- 必须原样保留所有数字、时间、机构专名、适用对象与服务条件，绝不新增任何原文没有的事实、设施或承诺；\n'
            '- 修改后每段字数与原段基本持平，全稿总字数须保持在 budget 允许范围内；严禁出现中英文括号'
            + (f'及禁词（{"、".join(banned_words)}）' if banned_words else '') + '。\n'
            + (dialect_note + '\n' if dialect_note else '')
            + '如果所有正文段落都已经自然顺口、没有上述问题，直接返回 {"edits":[]}。\n'
            '返回 JSON {"edits":[{"index":2,"text":"润色后的完整段落"}]}（index 从 1 起，只返回有实质改进的段落）。'
        )
        payload = {
            'paragraphs': [{'index': i + 1, 'text': p, 'editable': i in editable} for i, p in enumerate(parts)],
            'editableIndexes': [i + 1 for i in editable],
            'budget': {'minUnits': budget['minUnits'], 'maxUnits': budget['maxUnits']},
            'sources': context.get('sources', {}),
        }
        try:
            res = self.ask(prompt, payload, max_tokens=2200)
        except Exception:
            return list(parts)
        edits = res.get('edits') if isinstance(res, dict) else None
        if not isinstance(edits, list) or not edits:
            return list(parts)
        updated = list(parts)
        editable_set = set(editable)
        for item in edits:
            if not isinstance(item, dict):
                continue
            idx = item.get('index')
            if isinstance(idx, str) and idx.strip().isdigit():
                idx = int(idx.strip())
            text = item.get('text')
            if type(idx) is not int or (idx - 1) not in editable_set or not isinstance(text, str) or not text.strip():
                continue
            orig_nums = sorted(re.findall(r'\d+(?:\.\d+)?', parts[idx - 1]))
            new_nums = sorted(re.findall(r'\d+(?:\.\d+)?', text.strip()))
            # Safety guardrail: never allow polish to silently drop or alter numeric facts.
            if orig_nums != new_nums:
                continue
            updated[idx - 1] = text.strip()
        return updated

    def plan(self, task, index, context, facts, previous, feedback='', *, evidence=None, candidate=None,
             reference_plan=None, spoken=None, opening_hook=None, opening_subtitle=None, prebaked_opening=None,
             allow_shot_fallback=False):
        prefs = (task.get('videoPreferences') or [''] * task['count'])[index]
        person = (task.get('videoSpecs') or [{'person': task['person']}] * task['count'])[index]['person']
        revised = task.get('revisedNarration', '')
        respect_hook = True
        if isinstance(task.get('narrationRules'), dict):
            from text_styles import extract_rules
            respect_hook = bool(extract_rules(task['narrationRules'])[0]['ending'].get('respectPersonHook', True))
        bound_hook = str((task.get('personClosingHooks') or {}).get(person) or '').strip() if (not revised and respect_hook) else ''
        bound_opening = str(opening_hook or '').strip() if not revised else ''
        bound_dialect = str((task.get('personVoiceDialects') or {}).get(person) or '').strip() if not revised else ''
        dialect_note = ''
        adapt_hook = False
        adapt_opening = False
        if bound_dialect:
            from voice_dialects import adapts_closing_hook_for_dialect, narration_dialect_guidance
            dialect_note = narration_dialect_guidance(bound_dialect)
            adapt_hook = bool(bound_hook and adapts_closing_hook_for_dialect(bound_dialect))
            adapt_opening = bool(bound_opening and adapts_closing_hook_for_dialect(bound_dialect))
        evidence = evidence or {}
        target = task.get('targetDurationSeconds')
        length = initial_budget(target) if target is not None else {}
        compact = ('一分钟默认稿以机构文字原文共同事实为主，严禁看视频画面编造原文未提及的物件或细节。'
                   '先写 6 至 7 个口播小节，总计以 205 个可读字为起稿目标，留下润色和补句余量。'
                   '每个正文小节只说一个主题，长度约 25–32 字，片尾只留一个咨询动作。'
                   '额外的就医安排、数字清单、工具、疗法与效果等细节，只有用户指定或已列为共同事实才写入。'
                   '所有设施与服务均严格沿用文字原文的范围和条件。'
                   if target == MINUTE_TARGET and not (revised or prefs or task.get('requirements')) else '')
        if spoken is not None and task.get('narrationPolicy') == COMPLETE_NARRATION_POLICY:
            result = self.bind_narration(spoken, context, facts, evidence, prefs, feedback, candidate,
                                         task.get('publicationOverride', {}), dialect=bound_dialect)
        elif spoken is not None:
            result = self.ask(
                '为已经写好的 paragraphs 配真实镜头、事实编号、封面和发布文案。'
                'paragraphs 的每个段落对应 plan.sentences 的一项，顺序和数量一致。'
                '段落中的文字已经锁定，由工作台填入；这里只交段落 label、factIds 和 shots。'
                '首尾使用有运动的实拍视频。原文描述的分区或方案允许配院内环境。'
                '配景必须在 shots 填 match 为 context，并在 description 说明仅作背景。'
                '原文编号 f 必须对应原文所支持的段落。局部设施观察只说明该镜头拍到的一处配置。'
                '若用户明确指定专题，可在 topicAuthorization 填对应要求原话。'
                '封面和发布文案只使用已确认事实。按 {"plan":{"institution":{},"sentences":[],"cover":{},'
                '"publication":{}},"openingAngle":"","structure":"","coverAngle":"","topicAuthorization":""} 输出。\n'
                + self.rules('plan-schema', 'covers'),
                {**context,'paragraphs':spoken,'facts':facts,'supportingEvidence':evidence,'preference':prefs,
                 'feedback':feedback,'candidate':candidate,'publicationOverride':task.get('publicationOverride',{})},
                max_tokens=6500)
        else:
            result = self.ask(
            NARRATOR_CONTEXT + '以 durationBudget 为本次长度目标，优先合并相关重点，舍弃次要例子。'
            '它明确给出字数范围，优先于技能中默认的一分钟建议。若未给 durationBudget 则沿用默认。'
            '按 sections 的容量写开头、正文和结尾，各部分加起来不能超过 maxUnits。结尾预留约一短句。'
            '你负责写一条中文养老机构探访视频。按下列技能规则先写整篇口语稿并做语言润色，再分句选镜和定封面。'
            '仅使用真实素材，选片基于提供的实看结果。开头和结尾选有运动的源视频；在短片剩余时长足够的区间取镜，'
            '预计每秒 3.5 至 4 个汉字，给足分镜，sourceStart 使用秒数。不要指定资源路径、任何运行设置或关闭审核。'
            '有原文依据的院名按自然口语念。'
            '无需生成 captions。工作台使用配音时间和字宽排字幕。'
            '各事实写进实际口播后，在对应句的 factIds 数组中逐项标明传入的编号，如 ["f1","f2"]。'
            '综合稿的 sentences 必须覆盖 facts 中全部 f 编号。额外细节可用 supportingEvidence 中支持该句的 e 编号，'
            '这些细节无需全部写入。句子有多个事实时可标多个编号。封面标签或 publication 写了数字时也提供 factIds。'
            + NARRATION_OUTLINE + compact +
            'show 优先配该项 mediaPaths，依据 visibleDetail 核对能够直接展示的具体内容。'
            '收到 feedback 时逐项修正。candidate 是待修订的上一个草稿，保留其中已符合要求的内容。'
            '用对应原文编号支持每个事实句，不用无关编号凑数。'
            '仅在用户偏好明确指定专题时返回 topicAuthorization 原话。'
            '若 revisedNarration 非空，逐字保留用户文案及标点，可重新断句但不删改文字。不够信息时填 question。'
            '输出一个 JSON 对象。顶层结构为 {"plan":{},"openingAngle":"本条如何开场","structure":"本条展开顺序",'
            '"coverAngle":"本条封面主题","topicAuthorization":""}。三项角度均填写具体内容，只基于已提供资料完成，不要向用户提问。'
            'plan 必须同时包含 institution、sentences、cover 和 publication。'
            'asrPrompt 可给出本稿实际出现的少见专名，供配音识别复核使用，不能换掉任何口播用词。'
            'institution.displayName 必须原样保留完整机构名称（含括号内院区/地名，禁止缩删地名）；institution.headline 最多 12 字（标点计入）。'
            '章节角标 label 固定规范：第 1 句（开头钩子）填 "实地探访"；最后 1 句（片尾咨询引导）填 ""（不显示角标）；'
            '中间正文小节必须且只能从 ["院区概览","交通区位","医养配套","照护服务","居住环境","膳食服务","院内生活"] 中按句意选择，均不贴合时填兜底词 "院区介绍"，严禁自造其他词或跨行业词。'
            '封面放在 plan.cover，包含 main_title 和三个 labels；发布文案放在 plan.publication，'
            '包含 title、description（提及机构时使用完整正式机构名，保留括号内院区/地名）和五个不同的中文社媒 topics（如“养老院探访”“适老化设计”，严禁填写 f1/e1/M1 等内部编号）。两个字段都按同一条完整口播撰写。'
            + (
                f'结尾最后一句（kind=cta）须以该数字人绑定的固定片尾钩子为蓝本，严格保留人物称呼、数字、引流关键词与原意，并转为地道广东话（粤语）口语（禁括号）：「{bound_hook}」。\n'
                if adapt_hook else
                f'结尾最后一句（kind=cta）必须原样使用该数字人绑定的固定片尾钩子：「{bound_hook}」。\n'
                if bound_hook else '\n'
            )
            + (dialect_note + '\n' if dialect_note else '')
            + self.rules('plan-schema', 'narration', 'narration-polish', 'covers') + '\n' + compact,
            {**context, 'facts': facts, 'supportingEvidence': evidence, 'person': person, 'index': index + 1, 'total': task['count'],
             'preference': prefs, 'previousAngles': previous, 'feedback': feedback, 'candidate': candidate,
             'durationBudget': length, **({'boundClosingHook': bound_hook} if bound_hook else {}),
             **({'voiceDialect': bound_dialect, 'dialectGuidance': dialect_note} if dialect_note else {}),
             'revisedNarration': revised, 'publicationOverride': task.get('publicationOverride', {})},
                max_tokens=12000)
        raw = result.get('plan')
        if spoken is None and reference_plan and not revised and not prefs and not task.get('requirements') and (
            not isinstance(raw, dict) or not isinstance(raw.get('sentences'), list)
            or not 1 <= len(raw['sentences']) <= 100
        ):
            result = self.rebuild_narration(reference_plan, context, facts, evidence, previous, index, prefs, dialect=bound_dialect)
            raw = result['plan']
        if not isinstance(raw, dict):
            question(result)
            raise PlanError('模型必须在顶层 plan 字段返回完整的单条制作计划。')
        if not isinstance(raw.get('institution'), dict):
            raise PlanError('plan.institution 必须填写为对象。')
        plan = {key: raw[key] for key in ('institution', 'sentences', 'asrPrompt', 'cover', 'publication') if key in raw}
        references = {x['id']: {k: x[k] for k in ('id', 'source', 'quote')} for x in facts}
        references.update({ident: {'id': ident, **quote} for ident, quote in evidence.items()})
        plan.update(version=1, person=person, facts=list(references.values()))
        track = (task.get('videoMusicTracks') or {}).get(person) or task.get('musicTrack')
        plan['settings'] = {'music': {'enabled': task['music']}}
        if task['music'] and track:
            plan['settings']['music']['resource'] = track['resource']
        if bound_hook and not adapt_hook:
            plan['settings']['closing_hook'] = {'text': bound_hook}
        av_flags = task.get('personOpeningAvatarEnabled') or {}
        opening_avatar_on = av_flags.get(person, True)
        if not opening_avatar_on:
            plan['settings']['avatar'] = {'mode': 'off'}
        elif isinstance(prebaked_opening, dict) and prebaked_opening.get('fingerprint') and not revised:
            plan['settings']['prebaked_opening'] = dict(prebaked_opening)
        visual_style = (task.get('personVisualStyles') or {}).get(person) or {}
        if visual_style.get('coverTemplateId'):
            plan['settings'].setdefault('cover', {})['template'] = visual_style['coverTemplateId']
        if visual_style.get('videoStyleId'):
            plan['settings'].setdefault('template', {})['id'] = visual_style['videoStyleId']
        if context['institutionName']:
            full_inst_name = re.sub(r'[\r\n]+', '', str(context['institutionName'])).strip()
            plan['institution']['name'] = full_inst_name
            plan['institution']['displayName'] = full_inst_name
        self.fit_institution_labels(plan['institution'], context, result)
        selected = {x['path']: x for x in context['media']}
        fact_media = {fact['id']: fact.get('mediaPaths', []) for fact in facts}
        related = {fact['id']: [key for key, row in evidence.items()
                                if row['source'] == fact['source'] and row.get('paragraph') == fact.get('paragraph')]
                   for fact in facts} if spoken is not None and task.get('narrationPolicy') == COMPLETE_NARRATION_POLICY else {}
        sentences = plan.get('sentences', [])
        if not isinstance(sentences, list) or not 1 <= len(sentences) <= 100:
            raise PlanError('plan.sentences 必须是包含口播句子和分镜的数组。')
        if spoken is not None:
            if len(sentences) != len(spoken) or any(not isinstance(row, dict) for row in sentences):
                raise PlanError(f'分镜须按锁定的 {len(spoken)} 个段落逐一返回。')
            for i, (row, text) in enumerate(zip(sentences, spoken)):
                row.update(text=text,kind='hook' if i == 0 else 'cta' if i == len(spoken) - 1 else 'fact')
        from media_normalize import normalize_chapter_label
        total_sentences = len(sentences)
        media_by_id = {f'M{idx + 1}': shot for idx, shot in enumerate(context.get('media', []))}
        valid_paths = set(selected.keys())
        total_model_shots = 0
        invalid_model_shots = 0
        all_invalid_sentences = []
        for i, sentence in enumerate(sentences):
            if not isinstance(sentence, dict) or not isinstance(sentence.get('text'), str) or not isinstance(sentence.get('shots'), list):
                raise PlanError(f'第 {i + 1} 句须包含口播 text 和 shots 数组。')
            norm_shots, s_total, s_invalid = self.normalize_sentence_shots(sentence['shots'], media_by_id, valid_paths)
            sentence['shots'] = norm_shots
            if s_total == 0:
                total_model_shots += 1
                invalid_model_shots += 1
                all_invalid_sentences.append(i + 1)
            else:
                total_model_shots += s_total
                invalid_model_shots += s_invalid
                if s_invalid == s_total:
                    all_invalid_sentences.append(i + 1)
        if not allow_shot_fallback and len(selected) >= 2 and total_model_shots > 0 and (
            invalid_model_shots == total_model_shots
            or (total_model_shots >= 4 and invalid_model_shots * 2 >= total_model_shots)
            or len(all_invalid_sentences) >= 2
        ):
            sent_label = '、'.join(str(n) for n in all_invalid_sentences[:6]) if all_invalid_sentences else '多'
            if spoken is not None and task.get('narrationPolicy') == COMPLETE_NARRATION_POLICY:
                raise PlanError(
                    f'分镜素材编号大面积未命中（{invalid_model_shots}/{total_model_shots} 个无效，涉及第 {sent_label} 句）。'
                    '请严格将 mediaById 中的 M 开头编号（如 "M1"）填入每个 shot 的 "path" 字段，不要写成 source/mediaId 或自造编号。',
                    result,
                )
            raise PlanError(
                f'分镜素材路径大面积未命中（{invalid_model_shots}/{total_model_shots} 个无效，涉及第 {sent_label} 句）。'
                '请严格从已提供的素材清单选择真实存在的 path。',
                result,
            )
        sem_by_path, scene_groups = self._build_media_semantics(selected)
        shared_used_counts = Counter(
            sh['path']
            for s in sentences
            for sh in s.get('shots', [])
            if isinstance(sh, dict) and isinstance(sh.get('path'), str) and sh['path'] in selected
        )
        for i, sentence in enumerate(sentences):
            # Layout uses the measured speech and glyph geometry in the render engine.
            sentence.pop('captions', None)
            raw_label = re.sub(r'[\r\n]+', '', str(sentence.get('label') or '')).strip()
            sent_kind = str(sentence.get('kind') or ('hook' if i == 0 else 'fact')).strip().lower()
            sentence['label'] = normalize_chapter_label(
                raw_label,
                kind=sent_kind,
                index=i,
                total=total_sentences,
                sentence_text=sentence.get('text', ''),
            )
            if bound_hook and i == len(sentences) - 1 and sentence.get('kind') == 'cta':
                if adapt_hook:
                    adapted_cta = sentence['text'].strip() or bound_hook
                    sentence['text'] = adapted_cta
                    plan['settings']['closing_hook'] = {'text': adapted_cta}
                else:
                    sentence['text'] = bound_hook
            elif not revised and sentence.get('kind') == 'cta' and not (prefs or task.get('requirements')):
                # These interchangeable CTA forms avoid a known rhotic ASR boundary.
                sentence['text'] = sentence['text'].replace('在这儿', '在这里').replace('来这儿', '来这里')
            ids = sentence.get('factIds', [])
            if not isinstance(ids, list) or any(not isinstance(f, str) for f in ids):
                raise PlanError(f'第 {i + 1} 句的 factIds 必须是编号字符串数组，如 ["f1","f2"]。', result)
            if related:
                sentence['factIds'] = list(dict.fromkeys([*ids, *(key for fact in ids for key in related.get(fact, []))]))
            prev_paths = (sentences[i - 1]['shots'][-1]['path'],) if i > 0 and sentences[i - 1].get('shots') else ()
            self.repair_shots(
                sentence,
                selected,
                fact_media,
                moving=i == 0 or sentence.get('kind') == 'cta',
                avoid_paths=prev_paths,
                used_counts=shared_used_counts,
                sem_by_path=sem_by_path,
                scene_groups=scene_groups,
                is_opening=i == 0,
            )
        self.ensure_shot_variety_and_coverage(sentences, selected, fact_media)
        if bound_dialect:
            from voice_dialects import uses_mandarin_subtitles_for_dialect
            if uses_mandarin_subtitles_for_dialect(bound_dialect):
                effective_open_sub = str(opening_subtitle or (bound_opening if adapt_opening else '') or '').strip()
                self.populate_mandarin_subtitles(
                    plan,
                    bound_dialect,
                    bound_hook=bound_hook if adapt_hook else '',
                    bound_opening=effective_open_sub,
                )
        if revised:
            text = ''.join(s['text'] for s in sentences)
            if ''.join(revised.split()) != ''.join(text.split()):
                raise PlanError('修订稿必须保留用户原话。')
        for k, value in task.get('publicationOverride', {}).items():
            if k in ('title', 'description') and value:
                if not isinstance(plan.get('publication'), dict):
                    raise PlanError('plan.publication 必须填写为对象，以保留用户的发布文案。')
                plan['publication'][k] = value
        self.repair_publication_topics(plan, context, facts)
        core_facts, _ = partition_facts(facts)
        all_outline_ids = {fact['id'] for fact in facts}
        core_ids = {fact['id'] for fact in core_facts}
        cited_ids = {ident for sentence in sentences for ident in sentence.get('factIds', [])}
        omit_unsupported = spoken is None and not (revised or task.get('requirements') or prefs) and (
            task['count'] == 1 or core_ids.issubset(cited_ids)
        )
        self.rebind_fact_references(sentences,references,result,editable=not revised and spoken is None,omit_unsupported=omit_unsupported)
        authorization = result.get('topicAuthorization') or ''
        if authorization and (not isinstance(authorization, str) or authorization not in task.get('requirements', '') + '\n' + prefs):
            if spoken is None or task.get('narrationPolicy') != COMPLETE_NARRATION_POLICY:
                raise PlanError('专题需能引用用户明确提出的要求。')
            # The model cannot turn a comprehensive locked script into a topic by inventing authorization.
            authorization = ''
        angles = {k: result.get(k) for k in ('openingAngle', 'structure', 'coverAngle')}
        missing_angles = [k for k, v in angles.items() if not isinstance(v, str) or not v.strip()]
        if missing_angles:
            raise PlanError('请补齐顶层策划角度字段 ' + '、'.join(missing_angles) + '。', result)
        expected = core_ids
        used = {ident: None for sentence in sentences for ident in sentence.get('factIds', [])}
        if spoken is None and expected - used.keys() and not (authorization or revised):
            self.complete_common_facts(sentences, core_facts, expected - used.keys(), selected, length)
            used = {ident: None for sentence in sentences for ident in sentence.get('factIds', [])}
        unknown = sorted(set(used) - references.keys())
        missing = sorted(expected - set(used)) if not authorization else []
        omission_limit = outline_omission_limit(task.get('narrationPolicy'), len(core_facts), task.get('narrationRules')) if spoken is not None else 0
        issues = []
        if len(missing) > omission_limit:
            issues.append('口播缺少核心必讲事实 ' + '、'.join(missing) + '，请在对应句写清事实并标注编号')
        if unknown:
            issues.append('factIds 使用了未提供的编号 ' + '、'.join(unknown))
        if issues:
            raise PlanError('。'.join(issues) + '。', result)
        if missing:
            angles['omittedCoreFacts'] = missing
        return plan, {**angles, 'factCoverage': [f for f in used if f in all_outline_ids], 'mode': 'topic' if authorization else 'comprehensive',
                      'topicAuthorization': authorization}

    def repair_publication_topics(self, plan, context, facts):
        """Ensure plan.publication.topics has 5 unique, real social-media hashtags (never f1/e1/M1 IDs)."""
        pub = plan.get('publication')
        if not isinstance(pub, dict):
            return
        from delivery import is_invalid_topic

        def _valid_topics(raw):
            if not isinstance(raw, list):
                return []
            out = []
            for t in raw:
                if not isinstance(t, str):
                    continue
                cleaned = t.strip().lstrip('#')
                if cleaned and not is_invalid_topic(cleaned) and cleaned not in out:
                    out.append(cleaned)
            return out

        current = _valid_topics(pub.get('topics'))
        if len(current) == 5 and isinstance(pub.get('topics'), list) and len(pub['topics']) == 5:
            pub['topics'] = current
            return
        # Ask the model once for 5 real Chinese social-media hashtags before falling back deterministically.
        try:
            resp = self.ask(
                '为这条养老机构探访短视频生成恰好 5 个互不重复、不含空格的中文社媒话题标签（不带 # 号）。'
                '例如“养老院探访”“适老化设计”“老年公寓”“医养结合”“品质养老”。'
                '严禁使用 f1/f2/e1/M1 等内部事实或素材编号，严禁编造原文未提及的功效或承诺。'
                '返回 JSON {"topics":["话题1","话题2","话题3","话题4","话题5"]}。',
                {
                    'institution': strip_parenthetical(context.get('institutionName') or '').strip(),
                    'title': pub.get('title', ''),
                    'description': pub.get('description', ''),
                    'factTopics': [f.get('topic', '') for f in facts if isinstance(f, dict) and f.get('topic')],
                },
                max_tokens=400,
            )
            repaired = _valid_topics(resp.get('topics') if isinstance(resp, dict) else None)
            if len(repaired) >= 5:
                pub['topics'] = repaired[:5]
                return
            for t in repaired:
                if t not in current:
                    current.append(t)
        except Exception:
            pass
        # Deterministic fallback so internal IDs can never leak into final deliverables.
        candidates = []
        inst = strip_parenthetical(context.get('institutionName') or '').strip()
        if inst and len(inst) <= 14:
            candidates.append(re.sub(r'\s+', '', inst))
        for f in facts:
            if isinstance(f, dict) and isinstance(f.get('topic'), str):
                t = re.sub(r'[\s#，,。、/]+', '', f['topic'])
                if 2 <= len(t) <= 10:
                    candidates.append(t)
        candidates.extend(['养老院探访', '老年公寓', '养老生活', '适老化设计', '养老选择', '医养结合', '长辈养老'])
        for c in candidates:
            if len(current) >= 5:
                break
            if not is_invalid_topic(c) and c not in current:
                current.append(c)
        pub['topics'] = current[:5]

    def populate_mandarin_subtitles(self, plan, dialect, *, bound_hook='', bound_opening=''):
        """Ensure Cantonese-spoken plans carry verified standard-Mandarin display subtitles (TVB mode)."""
        from voice_dialects import mandarin_subtitle_issue, uses_mandarin_subtitles_for_dialect
        if not uses_mandarin_subtitles_for_dialect(dialect):
            return
        sentences = plan.get('sentences') or []
        if not sentences:
            return
        locked_first = False
        if bound_opening and sentences:
            clean_open = strip_parenthetical(bound_opening).strip()
            n_spk = len(re.sub(r'[^\u4e00-\u9fff0-9a-zA-Z]', '', strip_parenthetical(sentences[0].get('text', ''))))
            n_open = len(re.sub(r'[^\u4e00-\u9fff0-9a-zA-Z]', '', clean_open))
            if clean_open and (n_spk < 10 or n_open >= n_spk * 0.72):
                sentences[0]['subtitleText'] = clean_open
                locked_first = True
        locked_last = False
        # Bound Mandarin closing hook stays verbatim as the CTA subtitle only when the final
        # sentence is a standalone CTA hook; if the model merged body content + hook into one
        # sentence, do NOT truncate its subtitleText with the short hook alone.
        if bound_hook and sentences[-1].get('kind') == 'cta':
            clean_hook = strip_parenthetical(bound_hook).strip()
            n_spk = len(re.sub(r'[^\u4e00-\u9fff0-9a-zA-Z]', '', strip_parenthetical(sentences[-1].get('text', ''))))
            n_hook = len(re.sub(r'[^\u4e00-\u9fff0-9a-zA-Z]', '', clean_hook))
            if clean_hook and (n_spk < 10 or n_hook >= n_spk * 0.78):
                sentences[-1]['subtitleText'] = clean_hook
                locked_last = True
        for s in sentences:
            if isinstance(s.get('subtitleText'), str):
                s['subtitleText'] = strip_parenthetical(s['subtitleText']).strip()
        pending = [
            i for i, s in enumerate(sentences)
            if not (locked_first and i == 0)
            and not (locked_last and i == len(sentences) - 1)
            and mandarin_subtitle_issue(s.get('subtitleText'), s.get('text'), dialect)
        ]
        if not pending:
            return
        feedback = ''
        last_error = ''
        for _ in range(2):
            items = [
                {
                    'index': i + 1,
                    'spoken': sentences[i]['text'],
                    'clauses': [c.strip() for c in re.split(r'(?<=[，,；;：:。！？!?])', sentences[i]['text']) if c.strip()],
                }
                for i in pending
            ]
            try:
                resp = self.ask(
                    '将以下广东话（粤语）口播逐句、逐分句转为对应的标准普通话字幕，方便听不懂粤语的观众阅读。'
                    '严格逐句、逐逗号分句 1 对 1 完整对应：对照 clauses 里的每一个分句依次译出，保留原句顺序、全部机构正式名称、地名、服务专名与所有数字（一字不漏，绝不缩写后半句、绝不增删事实，禁止加括号）。'
                    '转换后的普通话字幕字数须与原粤语口播字数基本一致（偏差不超过 20%）。'
                    '仅将粤语口语词自然转为等义标准普通话（如：睇/睇下→看/看看、佢/佢哋→它/他们、你哋→你们、喺→在、嘅→的、系/唔系→是/不是、同/同埋→和、呢度/呢间→这里/这家、冇→没有、畀→给、咗→了、啲→些、仲/仲有→还/还有、亦→也、唔使→不用、倾下偈→聊聊天、落楼行下→下楼走走）。'
                    '返回 JSON {"subtitles":[{"index":1,"text":"标准普通话字幕"}]}，每个指定 index 返回一次。',
                    {'sentences': items, 'feedback': feedback},
                    max_tokens=2500,
                )
            except Exception as exc:
                last_error = str(exc)
                break
            rows = resp.get('subtitles') if isinstance(resp, dict) else None
            if not isinstance(rows, list):
                last_error = '模型未按格式返回 subtitles 数组'
                break
            by_idx = {r['index'] - 1: str(r.get('text') or '').strip() for r in rows if isinstance(r, dict) and type(r.get('index')) is int}
            still_bad = []
            notes = []
            for i in pending:
                cand = strip_parenthetical(by_idx.get(i, '')).strip()
                err = mandarin_subtitle_issue(cand, sentences[i]['text'], dialect)
                if not err:
                    sentences[i]['subtitleText'] = cand
                else:
                    still_bad.append(i)
                    notes.append(f'第 {i + 1} 句：{err}')
            if not still_bad:
                return
            pending = still_bad
            feedback = '；'.join(notes)
            last_error = feedback
        from voice_dialects import deterministic_mandarin_subtitle
        unresolved = []
        for i in pending:
            fallback_sub = deterministic_mandarin_subtitle(sentences[i]['text'])
            err = mandarin_subtitle_issue(fallback_sub, sentences[i]['text'], dialect)
            if not err:
                sentences[i]['subtitleText'] = fallback_sub
            else:
                unresolved.append(f'第 {i + 1} 句：{err}')
        if unresolved:
            raise PlanError('标准普通话字幕未通过完整性核验：' + '；'.join(unresolved))

    def bind_narration(self, spoken, context, facts, evidence, preference, feedback, candidate, publication, *, dialect=''):
        segments = {str(i + 1): text for i, text in enumerate(spoken)}
        estimated_seconds = {str(i + 1): round(max(2.2, len(spoken_characters(text)) / 3.4), 1)
                             for i, text in enumerate(spoken)}
        media = {f'M{i + 1}': shot for i, shot in enumerate(context.get('media', []))}
        from voice_dialects import uses_mandarin_subtitles_for_dialect
        need_mandarin_subs = bool(dialect and uses_mandarin_subtitles_for_dialect(dialect))
        sub_rule = (
            '【港剧模式：粤语配音 + 标准普通话字幕】本条音频为广东话（粤语）口播，每个 segments 条目须额外提供 subtitleText 字段：'
            '将该小节粤语口播按每一个分句 1 对 1 完整转为等义标准普通话字幕（如 睇下→看看、佢哋→他们、你哋→你们、喺→在、嘅→的、系→是、同/同埋→和、呢度/呢间→这里/这家、冇→没有、畀→给、咗→了、啲→些、仲→还、亦→也、倾下偈→聊聊天、落楼行下→下楼走走），'
            '长句含多个逗号/分号分句时必须逐分句完整写出，严禁只翻前半句或把后半句缩写成“等场地/等服务”，字数须与原粤语口播基本一致，严格保留全部机构名、地名、服务专名和数字，禁止括号或增删事实；plan.cover.main_title 和 plan.publication 也使用标准普通话。'
            if need_mandarin_subs else ''
        )
        result = self.ask(
            '给已经定稿的口播小节选镜头、绑定原文、编写封面和发布文案。spokenSegments 的每个编号恰好返回一次，'
            '用 segments 对象相同的数字键，禁止合并、拆分或改写台词。每条记录含 label、factIds、shots'
            + ('、subtitleText' if need_mandarin_subs else '') + '；'
            '【角标固定白名单规则】第 1 小节（开头钩子）label 固定填 "实地探访"；最后 1 小节（片尾咨询引导）label 固定填 ""（不显示角标）；'
            '中间所有正文小节的 label 必须且只能从固定安全主题白名单 ["院区概览","交通区位","医养配套","照护服务","居住环境","膳食服务","院内生活"] 中按该小节口播内容选择，若均不贴合则填兜底词 "院区介绍"；'
            '严禁自造白名单之外的词、具体物理房间名或跨行业词/错别字（如“入学说明”）！'
            '选镜时优先匹配与台词主题一致的实拍画面（例如提到户外广场、花园、步道、散步时优先选 sceneType 为 garden 的户外庭院/广场/步道视频，即使 lowRes 为 true 也优于拿大门招牌墙硬撑）；无直拍素材作 context 背景时优先选 lowRes 为 false 且 genericSafe 为 true 的院区环境/大堂/走廊/公区空镜，严禁拿卫生间、特写或无关科室镜头垫背景。'
            + sub_rule +
            'factIds 根据实际台词匹配，核心事实优先用 f 编号，其他可用 e 编号。每个事实小节需有来源。'
            '首尾只选有运动的真实视频。画面直接呈现台词事实时在 match 填 direct，否则填 context 并在 description 说明仅作背景。'
            'shots 的 path 填 mediaById 里的 M 开头编号，另填原片起始秒 sourceStart、相对时长 weight 和 description。'
            '【剪辑防重与时长硬约束】对照 segmentEstimatedSeconds 和各视频的 duration：每小节所选镜头的可用时长合计必须不少于该小节的预估秒数；'
            '第 1 小节（开头）配约 2 秒一个的快切运动实拍混剪（例如 6–8 秒开头配 3–4 个不同运动视频，吸引观众停留）；正文单镜头不超过 4 秒，长句配 2–4 个不同素材，避免单段视频长时间停留、循环播放或短闪切；'
            '相邻两个小节的首尾以及同一小节内部，禁止连续使用同一段素材（同一 M 编号）或同一 sceneGroup（拍同一面大门/同一机位的不同视频），优先轮换本机构其他相关实拍。'
            'plan.institution 填 name、displayName、headline：name 和 displayName 必须原样保留完整机构名称（含括号内院区/地名，禁止缩删地名），headline 最多 12 字。'
            'plan.cover 填不带分行标记（严禁使用 / 或换行符）的 main_title 字符串和恰好三个 labels，每项含 text、source 和视频提帧秒 time。'
            '每枚封面标签 text 严格控制在 2 至 5 个汉字内（如“院区环境”“居住空间”“活动空间”），超过 5 个汉字会放不下。'
            '封面 source 填能直接支持标签的 M 开头素材编号，不使用 f 或 e 开头的事实编号。'
            '按锁定稿实际开场确定封面标题，综合带看稿（特别是通用带看开场时）封面主标题和发布标题必须使用综合探访口径（如“带你实地看看这家养老院”），严禁用某个细分小点（如“看看文娱安排”）重新限定整条主题。'
            'plan.publication 填 title、description（提及机构时使用完整正式机构名，保留括号内院区/地名）、五个不同的中文社媒 topics（如“养老院探访”“适老化设计”，严禁把 f1/f2/e1/M1 等内部编号放进 topics），数字用 factIds 引用原文。'
            '三项策划角度填具体语义。综合稿的 topicAuthorization 必须为空字符串；用户明确要求专题时才填对应原话。'
            '返回 {"segments":{"1":{"label":"小节",' + ('"subtitleText":"标准普通话字幕",' if need_mandarin_subs else '') + '"factIds":["f1"],"shots":[]}},'
            '"plan":{"institution":{},"cover":{},"publication":{}},"openingAngle":"","structure":"","coverAngle":"",'
            '"topicAuthorization":""}。\n' + self.rules('covers'),
            {**{key: value for key, value in context.items() if key != 'media'},
             'mediaById': media, 'spokenSegments': segments, 'segmentEstimatedSeconds': estimated_seconds,
             'facts': facts, 'supportingEvidence': evidence,
             'preference': preference, 'feedback': feedback, 'candidate': candidate,
             'publicationOverride': publication}, max_tokens=6500)
        bindings = result.get('segments')
        plan = result.get('plan')
        if (not isinstance(plan, dict) or not isinstance(bindings, dict) or bindings.keys() != segments.keys()
                or any(not isinstance(value, dict) for value in bindings.values())):
            question(result)
            raise PlanError('请按 spokenSegments 的所有数字键逐一返回分镜对象，一条也不能缺。', result)
        plan['sentences'] = [bindings[key] for key in segments]
        valid_paths = {row['path'] for row in media.values()}
        for sentence in plan['sentences']:
            shots = sentence.get('shots')
            if isinstance(shots, list):
                norm_shots, _, _ = self.normalize_sentence_shots(shots, media, valid_paths)
                for shot in norm_shots:
                    if isinstance(shot, dict) and shot.get('match') not in ('direct', 'context'):
                        shot['match'] = 'context'
                        shot['description'] = '仅作同机构环境背景。' + str(shot.get('description') or '')
                sentence['shots'] = norm_shots
        if media:
            self.bind_cover_media(plan, media, result)
        return result

    def bind_cover_media(self, plan, media, candidate):
        cover = plan.get('cover')
        if not isinstance(cover, dict):
            raise PlanError('封面需要主标题和三个素材标签。', candidate)
        title = cover.get('main_title')
        if isinstance(title, str):
            cover['main_title'] = re.sub(r'(?<=[\u4e00-\u9fff])\s*/\s*(?=[\u4e00-\u9fff])', '', title).strip()
        elif isinstance(title, dict) and isinstance(title.get('text'), str):
            # Keep the model's title text and let the existing layout place the lines.
            title['text'] = re.sub(r'(?<=[\u4e00-\u9fff])\s*/\s*(?=[\u4e00-\u9fff])', '', title['text']).strip()
            title.pop('lines', None)
            words = title.get('highlights')
            if isinstance(words, list):
                title['highlights'] = [word for word in words if isinstance(word, str) and word and word in title['text']]
        paths = {row['path'] for row in media.values()}

        def resolve(labels):
            if (not isinstance(labels, list) or len(labels) != 3
                    or any(not isinstance(row, dict) or not isinstance(row.get('source'), str)
                           or not isinstance(row.get('text'), str) or not row['text'].strip()
                           or sum(.55 if ord(c) < 128 else 1.0 for c in row['text'].strip()) > 5.5
                           for row in labels)):
                return None
            resolved = [{**row, 'text': row['text'].strip(), 'source': media.get(row['source'], {}).get('path', row['source'])}
                        for row in labels]
            return resolved if all(row['source'] in paths for row in resolved) else None

        labels = resolve(cover.get('labels'))
        if labels is None:
            result = self.ask(
                '仅重选或精简封面的三张实拍图和短标签。对照 mediaById 的观察描述，每个标签只描述图片能直接看到的空间或物件，'
                '每枚标签严格控制在 2 至 5 个汉字内（如“院区环境”“居室空间”“用餐环境”），不得超过 5 个汉字。'
                '可换掉原先无直接画面可用的标签。source 只填 M 开头的素材编号，视频用有依据的提帧秒，缺省用 0。'
                '返回 {"labels":[{"text":"短标签","source":"M1","time":0}]}，恰好三项。',
                {'mainTitle': cover.get('main_title'), 'previousLabels': cover.get('labels'),
                 'mediaById': media}, max_tokens=1200)
            labels = resolve(result.get('labels'))
        if labels is None:
            raise PlanError('封面标签必须各自绑定本机构素材。', candidate)
        cover['labels'] = labels

    def shorten_narration(self, plan, budget, outline, preference, *, may_drop_optional=False):
        rows = plan['sentences']
        counts = [script_units({'sentences':[row]}) for row in rows]
        total = sum(counts)
        eligible = [i for i in range(1, len(rows) - 1) if rows[i].get('kind', 'fact') == 'fact']
        removed = set()
        if may_drop_optional:
            must_say = {row['id'] for row in outline}
            references = [must_say.intersection(row.get('factIds', [])) for row in rows]
            uses = Counter(key for keys in references for key in keys)
            for i in sorted(eligible, key=lambda i: (len(references[i]), -counts[i])):
                if total <= budget['maxUnits']:
                    break
                if len(eligible) - len(removed) > 1 and all(uses[key] > 1 for key in references[i]):
                    removed.add(i)
                    uses.subtract(references[i])
                    total -= counts[i]
            if removed:
                plan['sentences'] = rows = [row for i, row in enumerate(rows) if i not in removed]
                if total <= budget['maxUnits']:
                    return True
                counts = [count for i, count in enumerate(counts) if i not in removed]
                eligible = [i for i in range(1, len(rows) - 1) if rows[i].get('kind', 'fact') == 'fact']
        excess = total - budget['maxUnits'] + 8
        selected, capacity = [], 0
        for i in sorted(eligible, key=counts.__getitem__, reverse=True):
            selected.append(i)
            capacity += counts[i]
            if capacity >= excess * 2.5:
                break
        if not selected or capacity <= excess:
            return bool(removed)
        limit = capacity - excess
        evidence = {row['id']:row['quote'] for row in plan['facts']}
        core = {row['id']:row['text'] for row in outline}
        response = self.ask(
            '只压缩列出的正文句，全部加起来至多 maxUnits 个读出的字。'
            '删掉导语、重复总结、并列例子和口号套话，每句保留对应的必讲事实与原文限定。'
            '【纯文本铁律】只能使用 facts 原文里的事实，严禁编造或添加原文未提及的物件或细节。'
            '只返回 {"sentences":[{"index":2,"text":"改写句"}]}，每个给定编号恰好出现一次。',
            {'maxUnits':limit, 'preference':preference, 'lines':[
                {'index':i + 1, 'text':rows[i]['text'], 'goal':max(1, round(counts[i] * limit / capacity)),
                 'facts':[{'quote':evidence[key], 'mustSay':core.get(key)} for key in rows[i].get('factIds', [])]}
                for i in sorted(selected)]},
            max_tokens=3000)
        edits = response.get('sentences')
        if not isinstance(edits, list) or any(not isinstance(edit, dict) for edit in edits):
            return bool(removed)
        updates = {edit['index'] - 1:edit.get('text') for edit in edits if type(edit.get('index')) is int}
        if len(updates) != len(edits) or set(updates) != set(selected) or any(
                not isinstance(text, str) or not text.strip() for text in updates.values()):
            return bool(removed)
        for i, text in updates.items():
            rows[i]['text'] = text.strip()
            rows[i].pop('captions', None)
        return True

    def repair_review_sentences(self, plan, context, outline, feedback, preference):
        rows = plan['sentences']
        indexes = sorted({int(i) for i in re.findall(r'sentences\[(\d+)\]', feedback)
                          if int(i) < len(rows)})
        if not indexes:
            return False
        facts = {row['id']:row['quote'] for row in plan['facts']}
        core = {row['id']:row['text'] for row in outline}
        media = {row['path']:row for row in context.get('media', [])}
        result = self.ask(
            '按复核意见只修改列出的句子。保留所有 mustSay。删去没有机构文字原文支撑的细节（包括仅凭视频画面写出来的物件、扶手、床具、牌匾等），'
            '保留原文的服务范围、限定和程度，用自然大白话表达，避免篇内重复。'
            '每句控制在原长度内。'
            '返回 {"sentences":[{"index":0,"text":"改写后的句子"}]}，只用给定的下标。'
            '没有 mustSay 的正文若属可选细节且没有原文依据，可返回 text 为空字符串，随后删除该句。',
            {'feedback':feedback, 'preference':preference, 'requirements':context.get('requirements', ''),
             'sources': context.get('sources', {}),
             'lines':[{'index':i,'text':rows[i]['text'],'kind':rows[i].get('kind','fact'),
                       'facts':[{'quote':facts[k], 'mustSay':core.get(k)}
                           for k in rows[i].get('factIds', []) if k in facts]} for i in indexes]},
            max_tokens=3000)
        edits = result.get('sentences')
        if not isinstance(edits, list) or any(not isinstance(edit, dict) for edit in edits):
            return False
        updates = {edit['index']:edit for edit in edits if type(edit.get('index')) is int}
        if set(updates) != set(indexes) or len(edits) != len(indexes) or any(
                not isinstance(edit.get('text'), str) for edit in updates.values()):
            return False
        removed = []
        for i, edit in updates.items():
            row = rows[i]
            replacement = edit['text'].strip()
            if not replacement:
                if (0 < i < len(rows) - 1 and row.get('kind','fact') == 'fact'
                        and not (context.get('requirements') or preference or set(row.get('factIds', [])) & core.keys())):
                    removed.append(i)
                continue
            row['text'] = replacement
            row.pop('captions', None)
            path = edit.get('path')
            if isinstance(path, str) and path in media and 0 < i < len(rows) - 1 and row.get('kind','fact') == 'fact':
                row['shots'] = [{'path':path,'sourceStart':0,'weight':1,'description':media[path]['description']}]
        for i in sorted(removed, reverse=True):
            del rows[i]
        return True

    def repair_numeric_references(self, plan, audit):
        numeric_error = ' 的数字需要可核对的 factIds 原文引用。'
        failing = {error.removesuffix(numeric_error) for error in audit.get('structuralErrors', [])
                   if error.endswith(numeric_error)}
        rows = {row['location']: row['text'] for row in audit.get('sourceMatrix', [])
                if row['location'] in failing}
        if not rows:
            return False
        refs = {row['id']: row['quote'] for row in plan['facts']}
        response = self.ask(
            '只补下面这些字段的数字引用。选择能支持该数字及其实际含义、对象、单位和限定范围的原文编号。'
            '保留文案原字。没有合适原文就返回空数组，交回上一步改稿。返回 JSON'
            ' {"references":{"字段名":["原文编号"]}}。',
            {'fields': rows, 'evidence': refs})
        bindings = response.get('references')
        if not isinstance(bindings, dict) or bindings.keys() != rows.keys() or any(
            not isinstance(ids, list) or not ids or any(not isinstance(ident, str) or ident not in refs
                                                         for ident in ids)
            for ids in bindings.values()
        ):
            return False
        for location, ids in bindings.items():
            if location.startswith('sentences['):
                field = plan['sentences'][int(location.removeprefix('sentences[').removesuffix(']'))]
            elif location.startswith('cover.labels['):
                field = plan['cover']['labels'][int(location.removeprefix('cover.labels[').removesuffix(']'))]
            else:
                field = plan['publication']
            field['factIds'] = list(dict.fromkeys([*field.get('factIds', []), *ids]))
        return True

    def content_review(self, job, answer):
        plan = self.read(job / 'plan.json')
        context = self.context({'requirements': ''}, job, answer)
        return self.review_plan(context, plan, self.read(job / 'content-audit.json', {}))

    def review_plan(self, context, plan, audit, *, outline=()):
        omission_limit = context.get('outlineOmissionsAllowed', 0)
        coverage_rule = (
            f'对照实际口播逐项检查提纲，最多允许漏讲 {omission_limit} 个普通要点。'
            '用户明确指定的内容、事实错误、原文限定、封面承诺和明显文画错配必须修正。'
            '在 note 记录允许漏讲的主题。可用 omittedFacts 返回未讲到的已知提纲编号。'
            if omission_limit else
            '如有共同提纲，核对每条都在实际口播讲全。事实、原文限定、共同要点、用户要求、封面承诺和文画明显错配必须修正。'
        )
        response = self.ask(
            NARRATOR_CONTEXT + '核对每句口播与机构文字原文（sources / facts），核对语义及所有限定词。仅用已有实看素材描述核对文画关系及封面三槽。'
            '【纯文本事实铁律（严禁看视频写口播）】口播中的每一个实体名称、房间设施、物件、活动室牌匾名和服务细节，必须且只能来自机构文字原文（sources）；'
            '严禁把仅出现在视频/图片画面描述里、但机构文字原文未提及的内容写进口播（例如文字原文只写了“理疗健康室”，绝不允许凭画面加写“摆着按摩床”；文字原文未提及扶手、展板、墙面标语、特定活动室牌匾名等，口播绝不允许提及）。'
            '纯画面封面三图标签允许用对应实拍画面作依据，但口播台词 100% 只认文字原文！'
            '原文支持的重要服务可用一句简述，并明确是环境背景，勿把普通展柜或康复空间说成该服务的现场。'
            '打回时在审核说明中用 audit 的 sentences[下标] 精确指明需要修改的句子。'
            '环境背景已在分镜备注标注，且口播未把镜头中的场所说成事实现场时，可直接通过，不要求口播念出处或画面说明。'
            '若必讲提纲或原文中的服务、交通、周边医疗、活动室名称在本机构实拍素材中本就无直拍镜头，只要分镜已标 match=context 作院内环境背景且口播未宣称“镜头/画面可见该现场”，不得以“缺少直拍画面/文画关系弱”将 hardChecksPassed 判为 false，有优化建议只写入 styleIssues。'
            '【六条硬红线】只要出现以下六类问题之一，必须将 hardChecksPassed 设为 false 硬打回并精确指出 sentences[下标]：'
            '1）编造文字原文不存在的事实、数字、机构名、明显事实错误，或把仅出现在视频/图片画面识别里但文字原文未提及的物件/牌匾/设施（如按摩床、扶手、展板等）写进口播；'
            '2）医疗治愈/疗效/改善认知/延缓衰退等夸大或未经核实的效果承诺；'
            '3）口播把仅作环境背景的画面硬说成对应房间或服务正在发生的实拍现场；'
            '4）漏掉用户明确指定的要求或主题；'
            '5）篇内相邻句或跨句重复念同一核心事实或近乎相同的句子（如连续两句重复“中央空调和新风系统、居室通透明亮”）；'
            '6）顶部机构展示名（institution.displayName）与资料库正式机构名不一致或删漏括号内院区/地名，或章节角标（sentences[i].label）出现错别字/跨行业违和词（如“入学说明”）/片尾误挂角标。'
            '若首句（kind=hook）来自工作台固定开头钩子模板库，或末句（kind=cta）来自数字人绑定的固定片尾钩子（含广东话口语转换版），其中的出镜人称呼、探访系列口径及互动引导属于既定模板设定，不得判为事实错误或硬打回。'
            '轻微的口语化缩略（例如把“10分钟即可抵达就医”简说成“10分钟可达”、口语省去“最大程度”等修饰语）、服务清单长短、段落节奏或背景镜头贴合度优化，均属于风格建议，必须将 hardChecksPassed 设为 true，仅写入 styleIssues，不得硬打回。'
            '审核口语质量、覆盖范围、结尾咨询、封面及发布文案。'
            + coverage_rule + '缺少对应画面的重要文字内容一句带过并配院内环境背景。'
            '成片时长由工作台按实际语音单独核验；不要凭稿件猜实测秒数。'
            '区分原文支持的可用设施与当前画面里正在发生的动作。只说可以使用原文提及的设施时，不要求画面有人使用。'
            '需要修正时，开头先列必须修正的具体下标和原因，已通过的观察省略。'
            '只有这些均通过，才可将措辞、段落节奏或目标时长单独记为风格问题。'
            'JSON {"ok":true,"hardChecksPassed":true,"note":"具体到口播、事实和素材的审核观察",'
            '"styleIssues":[]}。有任何必须修正的问题，hardChecksPassed 填 false；'
            '只有风格问题时 ok 填 false、hardChecksPassed 填 true、styleIssues 填具体修改建议。\n'
            + self.rules('content-review'),
            {**context, 'plan': plan, 'audit': audit, 'outline': outline})
        reported = response.get('omittedFacts')
        if omission_limit and isinstance(reported, list):
            known = {fact['id'] for fact in outline}
            omitted = {ident for ident in reported if isinstance(ident, str) and ident in known}
            if len(omitted) > omission_limit:
                raise PlanError('口播缺少共同事实 ' + '、'.join(sorted(omitted)) + '，超过本条允许漏讲的数量。')
        issues = response.get('styleIssues')
        if (response.get('ok') is False and response.get('hardChecksPassed') is True
                and isinstance(issues, list) and issues and all(isinstance(issue, str) and issue.strip() for issue in issues)
                and isinstance(response.get('note'), str) and response['note'].strip()):
            raise EditorialFeedback(response['note'][:600] + '。' + '；'.join(issues)[:400])
        if response.get('ok') is True and response.get('hardChecksPassed') is False:
            raise PlanError('复核发现必须修正的问题：' + str(response.get('note', ''))[:850])
        return approved(response)

    def review_frames(self, job, paths, instructions, context=None, *, findings=None, blocking=None):
        job = job.resolve()
        known = sorted(set(Path(p).resolve() for p in paths))
        if not known or any(not p.is_relative_to(job) or not p.is_file() for p in known):
            raise ValueError('当前工程缺少可验证的检查帧。')
        notes = []
        times = {}
        for index, path in enumerate(known, 1):
            match = re.search(r'-([0-9.]+)s$', path.stem)
            if match:
                times[f'F{index}'] = float(match[1])

        _HARD_NOTE_RE = re.compile(
            r'黑屏|全黑|裂图|破图|空白画面|错人|换人|脸部严重变形|严重裁切|严重遮挡|'
            r'角标.*错|标签.*错|室内.*户外|户外.*室内|场景.*不符|指鹿为马|图文严重不符|'
            r'入学|错别字|机构名.*缺|院名.*缺|压扁|误挂角标'
        )
        _BENIGN_WARNING_RE = re.compile(r'无明显|未见明显|无异常|无硬缺陷|无错配|无冲突|清晰可读|合规|正常过渡')
        _ACTIONABLE_WARNING_RE = re.compile(r'建议|提醒|注意|偏弱|略|模糊|裁切|遮挡|突兀|重叠|闪切|不符|错位|异常|变形')

        def inspect(visuals, local_findings, local_blocking):
            ids = [ident for ident, _ in visuals]
            sec_map = {ident: times[ident] for ident in ids if ident in times}
            result = self.ask(
                instructions
                + '查看每张图，区分硬缺陷（blocking）与一般提醒（warnings）：\n'
                + '1) 仅当出现【硬缺陷】时才记入 blocking 并将 ok 设为 false：黑屏/破图（black_frame/broken_image）、'
                + '错挂具体场所角标或角标出现错别字/非养老跨行业违和词（如养老院出现“入学说明”、片尾留言引导句误挂角标，category="wrong_scene_label"）、'
                + '顶部机构名称缺失院区/地名或被严重压扁溢出（category="text_defect"）、'
                + '数字人错人或严重畸变（wrong_person）、字幕/标题被严重裁切或遮挡导致不可读（severe_occlusion）。\n'
                + '2) 【不得误杀】合法背景垫镜（口播讲服务/区位/医疗/费用，画面放院区大堂/走廊/公区通用空镜，角标为抽象主题词如“医养配套/交通区位/院内生活”或无角标）完全合规，'
                + '单帧自然眨眼或同场景静态过渡也不算硬缺陷。\n'
                + '3) 【warnings 降噪】warnings 仅填写确实需要人工留意的轻微瑕疵或优化建议；完全正常、合规无异常的帧不要写入 warnings，留空数组 [] 即可。\n'
                + '返回 JSON {"ok":true,"seen":["F1"],"blocking":[],"warnings":[],"note":"具体可见观察"}。',
                {'frames': ids, 'seconds': sec_map, 'context': context},
                visuals,
            )
            seen = result.get('seen')
            if not isinstance(seen, list) or any(not isinstance(x, str) for x in seen) or set(seen) != set(ids):
                return None
            note = str(result.get('note') or '').strip()
            raw_blocking = result.get('blocking') if isinstance(result.get('blocking'), list) else []
            raw_warnings = result.get('warnings') if isinstance(result.get('warnings'), list) else []
            parsed_blocking = []
            for item in raw_blocking:
                if isinstance(item, dict) and str(item.get('reason') or '').strip():
                    fid = str(item.get('frame') or '').strip()
                    tval = item.get('time')
                    if not isinstance(tval, (int, float)) and fid in sec_map:
                        tval = sec_map[fid]
                    parsed_blocking.append({
                        'frame': fid,
                        'time': float(tval) if isinstance(tval, (int, float)) else None,
                        'category': str(item.get('category') or 'other').strip()[:40],
                        'reason': str(item.get('reason') or '').strip()[:300],
                    })
                elif isinstance(item, str) and item.strip():
                    parsed_blocking.append({'frame': '', 'time': None, 'category': 'other', 'reason': item.strip()[:300]})
            # Backward-compatibility if model returned ok=False without structured blocking array
            if not parsed_blocking and result.get('ok') is False and note:
                if _HARD_NOTE_RE.search(note):
                    parsed_blocking.append({'frame': ids[0] if len(ids) == 1 else '', 'time': sec_map.get(ids[0]) if len(ids) == 1 else None, 'category': 'other', 'reason': note[:300]})
                else:
                    raw_warnings.append(note[:400])
            if blocking is not None and parsed_blocking:
                local_blocking.extend(parsed_blocking)
            if findings is not None:
                for b in parsed_blocking:
                    prefix = f"{b['frame']}（{b['time']:.1f}s）" if b.get('frame') and b.get('time') is not None else (b.get('frame') or '')
                    local_findings.append(f"【待核查硬缺陷】{prefix + '：' if prefix else ''}{b['reason']}")
                for w in raw_warnings:
                    if isinstance(w, str) and w.strip():
                        w_clean = w.strip()[:500]
                        if _BENIGN_WARNING_RE.search(w_clean) and not _ACTIONABLE_WARNING_RE.search(w_clean):
                            continue
                        local_findings.append(w_clean)
                if result.get('ok') is False and not parsed_blocking and not raw_warnings and note:
                    local_findings.append(note[:600])
                if parsed_blocking or result.get('ok') is False:
                    return note[:600] or '已完成检查并记录提醒'
            return approved(result)

        def inspect_group(group):
            group_notes = []
            group_findings = []
            group_blocking = []
            visuals = [(f'F{index}', self.read_frame(path)) for index, path in group]
            note = inspect(visuals, group_findings, group_blocking)
            if note is not None:
                group_notes.append(note)
                return group_notes, group_findings, group_blocking
            for visual, (_, path) in zip(visuals, group):
                note = inspect([visual], group_findings, group_blocking)
                if note is None:
                    raise ValueError(f'视觉复核回传缺少帧确认：{path.relative_to(job)}。')
                group_notes.append(note)
            return group_notes, group_findings, group_blocking

        groups = list(chunks(list(enumerate(known, 1)), 6))
        if len(groups) > 1:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(8, len(groups))) as pool:
                ordered_results = list(pool.map(inspect_group, groups))
        else:
            ordered_results = [inspect_group(g) for g in groups]

        for group_notes, group_findings, group_blocking in ordered_results:
            notes.extend(group_notes)
            if findings is not None:
                findings.extend(group_findings)
            if blocking is not None:
                blocking.extend(group_blocking)
        return [str(p) for p in known], '\n'.join(notes)


def question(result):
    text = result.get('question')
    if isinstance(text, str) and text.strip():
        raise PlanError('不要向用户提问，请直接基于已提供的核验原文和素材完成。' + text[:400])


def approved(response):
    note = response.get('note')
    if not isinstance(note, str) or not note.strip():
        raise ValueError('模型未返回具体审核结论。')
    if response.get('ok') is not True:
        raise PlanError('审核未通过，请按问题修正：' + note[:900])
    return note[:600]
