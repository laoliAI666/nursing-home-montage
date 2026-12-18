"""One immutable editorial handoff per batch, before any video is dispatched."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import time

from narration_prompts import draft_budget_window, outline_omission_limit, partition_facts


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def file_digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


class BatchPlanning:
    def __init__(self, app, read, write):
        self.app, self.read, self.write = app, read, write

    def folder(self, task):
        return Path(task['job']) / 'batch-planning'

    def inputs(self, task):
        # Snapshots are immutable, but verify their actual bytes before accepting a plan.
        source = Path(task['source'])
        files = []
        for path in sorted(source.rglob('*')):
            if not path.is_file() or any(x.startswith('.') for x in path.relative_to(source).parts): continue
            if re.search(r'access.?key|secret|credential|凭据|密钥', path.name, re.I): continue
            files.append([str(path.relative_to(source)), file_digest(path)])
        settings = {'targetDurationSeconds': task['targetDurationSeconds']} if 'targetDurationSeconds' in task else {}
        if task.get('narrationPolicy'):
            settings.update(narrationPolicy=task['narrationPolicy'],narrationBudgets=task['narrationBudgets'])
        if task.get('narrationRules'):
            settings['narrationRules'] = task['narrationRules']
        return {**settings, 'source': str(source), 'files': files, 'facts': task.get('facts', ''),
                'requirements': task.get('requirements', ''), 'videoPreferences': task.get('videoPreferences', []),
                'people': task.get('videoSpecs') or [{'person':task['person']}] * task['count'],
                'music': task.get('musicTrack', {}),
                **({'videoMusicTracks': task['videoMusicTracks']} if task.get('videoMusicTracks') else {}),
                **({'personClosingHooks': task['personClosingHooks']} if task.get('personClosingHooks') else {}),
                **({'personSpokenNames': task['personSpokenNames']} if task.get('personSpokenNames') else {}),
                **({'personVoiceDialects': task['personVoiceDialects']} if task.get('personVoiceDialects') else {}),
                **({'personVisualStyles': task['personVisualStyles']} if task.get('personVisualStyles') else {}),
                'count': task['count']}

    def initialize(self, task):
        folder = self.folder(task)
        self.app.ensure_dir(folder / 'plans')
        value = self.inputs(task)
        path = folder / 'inputs.json'
        prior = self.read(path, {})
        fingerprint = digest(value)
        if prior and prior.get('fingerprint') != fingerprint:
            raise ValueError('批次固定输入发生变化，请新建批次；不覆盖已批准计划')
        if not prior: self.write(path, {'fingerprint': fingerprint, 'inputs': value})
        return folder, fingerprint

    def append_facts(self,task,folder):
        text=task.get('facts','').strip()
        if not text:return None
        name='用户补充事实_'+task['id']+'.txt'
        (folder/name).write_text(text,encoding='utf-8')
        inventory=self.read(folder/'inventory.json');row={'path':name,'kind':'text','text':text,'sha256':hashlib.sha256(text.encode()).hexdigest(),'bytes':len(text.encode()),'userProvided':True}
        inventory['files']=[x for x in inventory['files'] if x['path']!=name]+[row]
        self.write(folder/'inventory.json',inventory)
        (folder/'source-text.txt').write_text('\n\n'.join('【'+x['path']+'】\n'+x['text'] for x in inventory['files'] if x['kind']=='text'),encoding='utf-8')
        return name

    def draft(self, task):
        folder, fingerprint = self.initialize(task)
        draft = self.read(folder / 'draft.json', {})
        if draft.get('inputFingerprint') != fingerprint: raise ValueError('策划草稿未绑定本批输入')
        facts = draft.get('coreFacts', [])
        if not isinstance(facts, list) or not facts: raise ValueError('缺少整批共同事实表')
        ids = []
        sources={x['path']:x.get('text','') for x in self.read(folder/'inventory.json',{}).get('files',[]) if x.get('kind')=='text'}
        for fact in facts:
            if not isinstance(fact, dict) or not fact.get('id') or not fact.get('text') or not fact.get('evidence'):
                raise ValueError('每项共同事实必须提供编号、内容和来源依据')
            evidence=fact['evidence']
            if not isinstance(evidence,dict) or not evidence.get('quote') or evidence['quote'] not in sources.get(evidence.get('source'), ''):raise ValueError('共同事实须引用共享索引中的实际原文')
            ids.append(fact['id'])
        if len(set(ids)) != len(ids): raise ValueError('共同事实编号重复')
        all_ids = set(ids)
        core_facts, _ = partition_facts(facts)
        expected = {fact['id'] for fact in core_facts}
        omission_limit = outline_omission_limit(task.get('narrationPolicy'), len(expected), task.get('narrationRules'))
        review = draft.get('review', {})
        if not all(isinstance(review.get(k), str) and review[k].strip() for k in ('facts', 'differences', 'preferences')):
            raise ValueError('策划子 Agent 须记录事实、差异和偏好的具体复核说明')
        items = draft.get('items')
        if not isinstance(items, list) or len(items) != task['count']: raise ValueError('策划数量与批次不一致')
        scripts, angles, parsed = set(), set(), []
        specs = task.get('videoSpecs') or [{'person':task['person']}] * task['count']
        for i, row in enumerate(items):
            if row.get('index') != i or row.get('person') != specs[i]['person']: raise ValueError('策划顺序或人物与提交不符')
            relative = Path(row.get('plan', ''))
            if relative.is_absolute() or '..' in relative.parts or relative.parent != Path('plans') or relative.suffix != '.json':
                raise ValueError('逐条计划必须位于 batch-planning/plans')
            plan_path = folder / relative
            if plan_path.is_symlink() or not plan_path.is_file(): raise ValueError('逐条计划缺失或不可用')
            plan = self.read(plan_path)
            if plan.get('person') != row['person']: raise ValueError('计划人物与批次身份不一致')
            text = '\n'.join(s.get('text', '') for s in plan.get('sentences', []))
            if not text.strip() or digest(text) in scripts: raise ValueError('口播为空或整篇完全重复')
            self.check_narration(task, i, plan, [item['plan'] for item in parsed],
                                 allow_soft_budget=bool(row.get('bestEffort')))
            scripts.add(digest(text))
            direction = tuple(str(row.get(k, '')).strip() for k in ('openingAngle', 'structure', 'coverAngle'))
            if not all(direction) or (not task.get('narrationPolicy') and direction in angles):
                raise ValueError('请填写各条的切入、结构与封面策划')
            angles.add(direction)
            covered = set(row.get('factCoverage', []))
            if row.get('mode', 'comprehensive') != 'topic':
                if not covered.issubset(all_ids) or len(expected - covered) > omission_limit:
                    raise ValueError('综合介绍须覆盖要求的核心必讲事实，并逐项记录覆盖关系')
            else:
                quote = row.get('topicAuthorization', '')
                user_text = task.get('requirements', '') + '\n' + (task.get('videoPreferences') or [''] * task['count'])[i]
                if not quote or quote not in user_text: raise ValueError('专题制作须引用用户的明确要求')
            used={f for sentence in plan.get('sentences',[]) for f in sentence.get('factIds',[])}
            if not covered.issubset(used):raise ValueError('共同事实覆盖关系未在本条口播的 factIds 中体现')
            parsed.append({'index': i, 'path': str(plan_path), 'sha256': file_digest(plan_path), 'plan': plan})
        return draft, parsed, fingerprint

    def narration_budget(self, task, index):
        from duration import initial_budget
        return (task.get('narrationBudgets') or [initial_budget(task['targetDurationSeconds'])] * task['count'])[index]

    def check_narration(self, task, index, plan, previous=(), *, budget=None, allow_soft_budget=False):
        if not task.get('narrationPolicy') or task.get('revisedNarration'):
            return
        from duration import budget_issue, script_units
        from narration_editor import SIMILARITY_LIMIT, narration_issues, paragraphs, similarity_issue
        rules = task.get('narrationRules')
        sim_limit = SIMILARITY_LIMIT
        respect_hook = True
        use_opening_lib = False
        if isinstance(rules, dict):
            from text_styles import extract_opening_hooks, extract_rules
            style_rules, _ = extract_rules(rules)
            sim_limit = style_rules['body']['similarityLimit']
            respect_hook = bool(style_rules['ending'].get('respectPersonHook', True))
            oh = extract_opening_hooks(rules)
            use_opening_lib = bool(
                style_rules['opening'].get('useOpeningHookLibrary', True)
                and oh.get('enabled')
                and oh.get('templates')
            )
        person_id = (task.get('videoSpecs') or [{'person': task.get('person')}])[min(index, max(0, len(task.get('videoSpecs') or [1]) - 1))].get('person')
        has_bound_hook = bool(respect_hook and (task.get('personClosingHooks') or {}).get(person_id))
        has_person_opening = bool((task.get('personOpeningHooks') or {}).get(person_id))
        lines = [row.get('text','') for row in plan.get('sentences', [])]
        if budget is not None:
            effective_budget = dict(budget)
        else:
            effective_budget = draft_budget_window(self.narration_budget(task, index), rules=rules)
        if allow_soft_budget:
            effective_budget['minUnits'] = max(60, effective_budget['minUnits'] - 30)
            effective_budget['maxUnits'] = effective_budget['maxUnits'] + 30
        size = budget_issue(script_units(plan), effective_budget)
        issues = list(narration_issues(
            lines,
            rules=rules,
            skip_banned_last=has_bound_hook,
            institution=task.get('institutionName', ''),
            skip_first=(use_opening_lib or has_person_opening),
            skip_last=has_bound_hook,
        ).values())
        if size or issues:
            raise ValueError(f'第 {index+1} 条口播未通过。' + ' '.join(x for x in [size,*issues] if x))
        if not allow_soft_budget:
            for old in previous:
                match = similarity_issue(paragraphs(plan),paragraphs(old),task.get('institutionName',''),limit=sim_limit)
                if match:
                    raise ValueError(f'第 {index+1} 条正文与本批已有稿相似度达到 {match[0]:.1f}%，请局部重写。')

    def ready_path(self, folder, index):
        return Path(folder) / 'ready' / f'{int(index) + 1:04d}.json'

    def release_item(self, task, folder, index, plan_path, input_fingerprint):
        """Issue an immutable streaming-release receipt for a single validated item while batch planning continues."""
        from workspace import video_job
        folder = Path(folder)
        plan_path = Path(plan_path)
        job = video_job(task, index)
        if not plan_path.is_file() or not (job / 'plan.json').is_file():
            return None
        plan_data = self.read(plan_path)
        job_plan = self.read(job / 'plan.json')
        if digest(plan_data) != digest(job_plan):
            return None
        receipt = {
            'inputFingerprint': input_fingerprint,
            'index': int(index),
            'path': str(plan_path),
            'sha256': file_digest(plan_path),
            'planFingerprint': digest(plan_data),
            'releasedAt': time.time(),
        }
        target = self.ready_path(folder, index)
        self.app.ensure_dir(target.parent)
        self.write(target, receipt)
        return receipt

    def is_item_released(self, task, index):
        folder = self.folder(task)
        target = self.ready_path(folder, index)
        if not target.is_file():
            return False
        receipt = self.read(target, {}) or {}
        if receipt.get('index') != int(index) or not receipt.get('inputFingerprint'):
            return False
        from workspace import video_job
        job = video_job(task, index)
        return (job / 'plan.json').is_file() and (job / 'inventory.json').is_file()

    def validate_item(self, task, folder, index, plan, validate):
        from workspace import video_job
        job = video_job(task,index)
        self.app.ensure_dir(job)
        if (job / 'runtime.json').is_file():
            existing = self.read(job / 'plan.json', {})
            if isinstance(existing, dict) and digest(existing) == digest(plan):
                return existing
            raise ValueError('已有视频已进入执行，不允许重写整批策划')
        self.write(job / 'plan.json', plan)
        for name in ('inventory.json', 'source-text.txt'):
            shutil.copy2(folder / name, job / name)
        validate(job)
        # Validation can normalize Chinese text and resolve closing hooks.
        return self.read(job / 'plan.json')

    def check(self, task, validate):
        draft, parsed, fingerprint = self.draft(task)
        folder = self.folder(task)
        if not (folder / 'inventory.json').is_file(): raise ValueError('请先完成共享素材索引')
        receipts = []
        for item in parsed:
            from workspace import video_job
            job = video_job(task, item['index'])
            ready_file = self.ready_path(folder, item['index'])
            if (job / 'runtime.json').is_file() and ready_file.is_file():
                ready_doc = self.read(ready_file, {}) or {}
                if (ready_doc.get('inputFingerprint') == fingerprint
                        and ready_doc.get('sha256') == file_digest(item['path'])):
                    receipts.append({
                        'index': item['index'],
                        'path': item['path'],
                        'sha256': ready_doc['sha256'],
                        'planFingerprint': ready_doc['planFingerprint'],
                    })
                    continue
            normalized = self.validate_item(task, folder, item['index'], item['plan'], validate)
            self.write(Path(item['path']), normalized)
            receipts.append({'index':item['index'], 'path':item['path'], 'sha256':file_digest(item['path']),'planFingerprint':digest(normalized)})
        # Recheck after normalization, including duplicated complete scripts.
        self.draft(task)
        value = {'inputFingerprint':fingerprint, 'draftSha256':file_digest(folder / 'draft.json'),
                 'plans':receipts, 'review':draft['review'], 'checkedAt':time.time()}
        self.write(folder / 'approved.json', value)
        return {'approved':True, 'items':len(receipts), 'path':str(folder / 'approved.json')}

    def _is_archived_index(self, task, index: int) -> bool:
        from product_archive import product_deletion
        if index in (task.get('cleanedIndices') or []):
            return True
        if product_deletion(task, index):
            return True
        archive = getattr(self.app, 'archive', None)
        if archive is not None:
            manifest = self.read(archive.root / task['id'] / 'manifest.json', {}) or {}
            if any(int(p.get('index', -1)) == index and p.get('version') == 'original'
                   for p in (manifest.get('products') or [])):
                return True
        return False

    def verify(self, task, target_index=None):
        folder = self.folder(task)
        if not folder.is_dir():
            raise ValueError('整批策划尚未通过或固定输入已变化')
        expected_fp = digest(self.inputs(task))
        inputs_doc = self.read(folder / 'inputs.json', {}) or {}
        if inputs_doc and inputs_doc.get('fingerprint') != expected_fp:
            raise ValueError('整批策划尚未通过或固定输入已变化')
        value = self.read(folder / 'approved.json', {}) or {}
        if not value and target_index is not None:
            # Streaming release verification: allow a single already-validated item to start while batch planning finishes remaining items.
            ready_doc = self.read(self.ready_path(folder, target_index), {}) or {}
            if not ready_doc or ready_doc.get('inputFingerprint') != expected_fp:
                raise ValueError('整批策划尚未通过或固定输入已变化')
            expected = folder / 'plans' / Path(ready_doc.get('path', '')).name
            if not expected.is_file() or Path(ready_doc['path']).resolve() != expected.resolve() or ready_doc.get('sha256') != file_digest(expected):
                raise ValueError('逐条计划在复核后发生变化')
            from workspace import video_job
            job = video_job(task, int(target_index))
            original = ready_doc.get('planFingerprint', digest(self.read(expected)))
            plan_data = self.read(job / 'plan.json')
            if not isinstance(plan_data, dict):
                raise ValueError('视频工程与批准计划不一致')
            current = digest(plan_data)
            revision = self.read(job / 'duration-revision.json', {})
            if current != original and not (revision.get('originalPlanFingerprint') == original and revision.get('revisedPlanFingerprint') == current):
                raise ValueError('视频工程与批准计划不一致')
            return {'approved': True, 'streaming': True, 'index': int(target_index)}
        if value.get('inputFingerprint') != expected_fp:
            raise ValueError('整批策划尚未通过或固定输入已变化')
        draft_path = folder / 'draft.json'
        if not draft_path.is_file() or value.get('draftSha256') != file_digest(draft_path):
            raise ValueError('策划草稿在复核后发生变化')
        if len(value.get('plans', [])) != task['count']:
            raise ValueError('逐条策划核验记录不完整')
        target = int(target_index) if target_index is not None else None
        for row in value['plans']:
            expected = folder / 'plans' / Path(row['path']).name
            if not expected.is_file() or Path(row['path']).resolve() != expected.resolve() or row['sha256'] != file_digest(expected):
                raise ValueError('逐条计划在复核后发生变化')
            row_index = int(row['index'])
            if target is not None and row_index != target:
                continue
            if target is None and self._is_archived_index(task, row_index):
                continue
            from workspace import video_job
            job = video_job(task, row_index)
            original = row.get('planFingerprint', digest(self.read(expected)))
            plan_data = self.read(job / 'plan.json')
            if not isinstance(plan_data, dict):
                raise ValueError('视频工程与批准计划不一致')
            current = digest(plan_data)
            revision = self.read(job / 'duration-revision.json', {})
            accepted_revision = (task.get('targetDurationSeconds') is not None
                                 and revision.get('target') == task['targetDurationSeconds']
                                 and revision.get('approvedPlan') == original
                                 and revision.get('replacement') == current)
            if current != original and not accepted_revision:
                raise ValueError('视频工程与批准计划不一致')
        return value

    def prompt(self, task, folder):
        work = self.folder(task)
        refs = self.app.skill / 'references'
        return f'''你是本批唯一的策划子 Agent，不制作视频、不调用付费生成、不派生 Agent。
先读 {self.app.skill/'SKILL.md'}、{refs/'narration.md'}、{refs/'plan-schema.md'} 和 {refs/'batch-planning.md'}。
请求：{folder/'request.json'}；固定输入与指纹：{work/'inputs.json'}。
用本条文件通道请求 prepare-planning 建立共享素材索引，读取 {work/'inventory.json'} 与 source-text.txt，实际检查媒体。
统一提炼共同事实与各条差异；默认每篇完整介绍共同核心，只有用户明确要求专题时按专题制作。
在 {work/'plans'} 写各条正常格式的完整计划，在 {work/'draft.json'} 写整批事实表、差异矩阵及具体复核说明。
调用 planning-check，修正返回的问题；批准后 report completed 并结束。规划与核验不等于用户验收。
详细草稿、材料和正文留文件，主 Agent 只收计划路径、指纹和短摘要。'''
