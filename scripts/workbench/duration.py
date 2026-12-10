"""Measure workbench duration before avatar generation and recheck an adjusted script."""
from copy import deepcopy
from pathlib import Path
import re
import shutil

from planning import digest, file_digest
from narration_timing import MINUTE_TARGET, TOLERANCE, duration_rule, frame_duration
from narration_prompts import outline_omission_limit

MAX_REVISIONS = 3


def parse_target(value):
    if isinstance(value, str) and re.fullmatch(r'[0-9]{1,3}', value):
        value = int(value)
    if type(value) is not int or not 10 <= value <= 290:
        raise ValueError('请填写 10 至 290 之间的目标秒数。')
    return value


def initial_budget(target, person=None, *, rules=None):
    # Initial estimate only. Once speech exists we use the same person's measured pace.
    lower, upper = (195, 245) if target == MINUTE_TARGET else (
        round((target - 4) * 3.8), round((target + 2) * 3.8))
    custom_bounds = False
    if isinstance(rules, dict):
        from text_styles import extract_rules
        style_rules, _ = extract_rules(rules)
        body = style_rules.get('body') or {}
        if body.get('wordCountMode') == 'custom':
            lo, hi = body.get('minChars'), body.get('maxChars')
            if isinstance(lo, int) and isinstance(hi, int) and 60 <= lo <= hi <= 700:
                lower, upper = lo, hi
                custom_bounds = True
    if not custom_bounds and target == MINUTE_TARGET and person:
        reference = person.get('narration_reference', {})
        if (reference.get('speaker') == person.get('speaker') and
                reference.get('speech_rate') == person.get('speech_rate') and
                (reference.get('voice_dialect') or '') == (person.get('voice_dialect') or '')):
            bounds = reference.get('draft_character_range', [])
            cps = reference.get('characters_per_second')
            if (isinstance(bounds, list) and len(bounds) == 2 and
                    all(type(value) is int and value > 0 for value in bounds) and bounds[0] <= bounds[1]):
                lower, upper = bounds
            elif isinstance(cps, (int, float)) and 1.5 <= cps <= 8.0:
                lower = max(140, round(58 * cps))
                upper = max(lower + 25, round(68 * cps))
    opening, closing = round(upper * .12), round(upper * .09)
    return {'targetSeconds': target, 'minUnits': lower, 'maxUnits': upper,
            'sections': {'hook': opening, 'body': upper - opening - closing, 'cta': closing}}


def budget_issue(units, budget, *, section='正文'):
    lower, upper = budget['minUnits'], budget['maxUnits']
    if units > upper:
        return f'程序实数 {units} 字，超出 {upper} 字上限。请压短{section}并保留共同要点。'
    if units < lower:
        return f'程序实数 {units} 字，低于 {lower} 字下限。请补充有依据的内容。'
    return ''


def measured_duration(job, read):
    duration = read(job/'voice.json')['duration']
    settings = read(job/'runtime.json')['settings']
    fps = settings['video']['fps']
    return frame_duration(duration, settings['voice']['start'], fps)


def script_units(plan):
    from workflow import spoken_characters
    return sum(len(spoken_characters(sentence['text'])) for sentence in plan['sentences'])


def revised_plan(plan, edits):
    if not isinstance(edits, list) or len(edits) < 2:
        raise ValueError('修改稿必须保留开场和咨询结尾。')
    edited = deepcopy(plan)
    rows = plan['sentences']
    new = []
    previous = 0
    for edit in edits:
        index = edit.get('index') if isinstance(edit, dict) else None
        text = edit.get('text') if isinstance(edit, dict) else None
        if type(index) is not int or not previous < index <= len(rows) or not isinstance(text, str) or not text.strip():
            raise ValueError('修改稿需按原顺序提供各句的小节编号及口播。')
        if not new and index != 1:
            raise ValueError('请保留第 1 个开场句。')
        sentence = deepcopy(rows[index - 1])
        new_text = text.strip()
        if sentence.get('text') != new_text:
            sentence.pop('subtitleText', None)
        sentence['text'] = new_text
        sentence.pop('captions', None)
        new.append(sentence)
        previous = index
    if previous != len(rows):
        raise ValueError('请保留最后一个咨询小节。')
    source_ids = lambda sentences: {ident for row in sentences for ident in row.get('factIds', [])}
    mandatory = {ident for ident in source_ids(rows) if re.fullmatch(r'f[0-9]+', ident)}
    if not mandatory.issubset(source_ids(new)):
        raise ValueError('修改稿须保留所有原提纲的共同核心。')
    edited['sentences'] = new
    return edited


class DurationRevision:
    def __init__(self, worker, task, answer):
        self.worker, self.task, self.answer = worker, task, answer
        self.job = worker.job
        self.read, self.write = worker.read, worker.write
        self.receipt = self.job/'duration-revision.json'

    def draft_folder(self, attempt):
        return self.job/'duration-revisions'/f'{attempt:02d}'

    def apply_pending(self):
        receipt = self.read(self.receipt, {})
        if not receipt or receipt.get('applied'):
            return
        job = self.job
        draft = self.draft_folder(receipt['attempt'])
        plan = self.read(draft/'plan.json')
        if digest(plan) != receipt.get('replacement'):
            raise ValueError('时长调整计划与复核记录不一致。')
        planfile = job/'plan.json'
        journal_path = job/'pipeline.json'
        journal = self.read(journal_path)
        current = digest(self.read(planfile))
        if ('build' in journal['steps'] or current not in (receipt['previous'], receipt['replacement'])
                or receipt['target'] != self.task.get('targetDurationSeconds')):
            raise ValueError('当前工程已变化，无法应用这次时长调整。')
        for path in (job/'voice.json', job/'runs/voice'):
            archived = draft/('previous-' + path.name)
            if not archived.exists() and path.exists():
                path.rename(archived)
        self.write(planfile, plan)
        for name in ('content-audit.json', 'content-review.json', 'review-notices.json'):
            path = draft/name
            if path.is_file():
                self.write(job/name, self.read(path))
        temporary = job/'narration.duration.tmp'
        temporary.write_bytes((draft/'narration.txt').read_bytes())
        temporary.replace(job/'narration.txt')
        journal['steps'] = [step for step in journal['steps'] if step != 'voice']
        journal['plan'] = file_digest(planfile)
        journal.pop('waiting', None)
        self.write(journal_path, journal)
        self.write(self.receipt, {**receipt, 'applied':True})

    def _sane_fallback_duration(self, seconds, target):
        if target == MINUTE_TARGET:
            return 35 <= seconds <= 90
        return abs(seconds - target) <= 25 and seconds >= 10

    def _accept_current_duration(self, seconds, target, attempt, reason):
        if not self._sane_fallback_duration(seconds, target):
            raise ValueError(f'配音实测 {seconds:.1f} 秒，与目标 {duration_rule(target)} 偏差过大。{reason}')
        notice = (
            f'配音实测 {seconds:.1f} 秒，略偏离 {duration_rule(target)} 目标；'
            f'自动调整后已按当前可用配音继续出片，验收时请留意整体节奏。'
        )
        self.worker.pipe.save_notices(self.job, 'duration', [notice])
        self.worker.app.event(self.task['id'], f"第 {self.worker.row['index'] + 1} 条：{notice}", 'warning')
        self.write(self.receipt, {
            'attempt': attempt,
            'target': target,
            'secondsBefore': seconds,
            'acceptedOutsideTarget': True,
            'reason': str(reason or '')[:400],
            'applied': True,
        })
        self.worker.progress(f'配音实测 {seconds:.1f} 秒，已记录时长提醒并继续制作')

    def revise(self, seconds, target):
        from auto_editor import EditorialFeedback
        from model_api import ModelConnectionError

        job, worker = self.job, self.worker
        prior = self.read(self.receipt, {})
        attempt = prior.get('attempt', 0) + 1
        if attempt > MAX_REVISIONS or self.task.get('revisedNarration'):
            reason = '已达到自动调稿上限' if attempt > MAX_REVISIONS else '本条为人工指定修改稿'
            self._accept_current_duration(seconds, target, attempt, reason)
            return

        worker.progress(f'配音实测 {seconds:.1f} 秒，正在调整口播至 {target} 秒左右（{attempt}/{MAX_REVISIONS}）')
        current = self.read(job/'plan.json')
        source = worker.app.planning.folder(self.task) if self.task.get('planningRequired') else job
        context = worker.editor.context(self.task, source, self.answer)
        outline = self.read(source/'independent-planning.json', {}).get('facts', [])
        refs = {row['id']:row['quote'] for row in current['facts']}
        draft = self.draft_folder(attempt)
        draft.mkdir(parents=True,exist_ok=True)
        for name in ('inventory.json', 'runtime.json'):
            shutil.copy2(job/name, draft/name)

        planned = script_units(current)
        settings = self.read(job/'runtime.json', {}).get('settings', {})
        bound_dialect = (settings.get('voice', {}).get('dialect')
                         or (self.task.get('personVoiceDialects') or {}).get(current.get('person', ''))
                         or '')
        dialect_note = ''
        if bound_dialect:
            from voice_dialects import narration_dialect_guidance
            dialect_note = narration_dialect_guidance(bound_dialect)
        lead = settings.get('voice', {}).get('start', 0)
        pace = planned / max(seconds - lead, .01)
        target_seconds = (62 if target == MINUTE_TARGET and seconds < 55 else target)
        estimated_units = round(pace * max(target_seconds - lead, 1))
        expanding = estimated_units > planned
        # The word estimate guides editing. The actual exported duration is
        # checked separately, so allow almost the full timing window here.
        slack = max(4, round(pace * (TOLERANCE - .5)))
        lower, upper = max(1, estimated_units - slack), estimated_units + slack
        original_rows = current['sentences']
        sizes = [script_units({'sentences': [row]}) for row in original_rows]
        all_indices = list(range(1, len(original_rows) + 1))
        if self.task.get('narrationPolicy') and len(all_indices) > 2:
            editable_indices = [i for i in all_indices if 1 < i < len(original_rows)]
        else:
            editable_indices = list(all_indices)
        editable_set = set(editable_indices)
        locked_units = sum(sizes[i - 1] for i in all_indices if i not in editable_set)
        body_current = max(1, planned - locked_units)
        body_target = max(10, estimated_units - locked_units)
        rows = {}
        for i, (row, size) in enumerate(zip(original_rows, sizes), 1):
            row_goal = size if i not in editable_set else max(6, round(size * body_target / body_current))
            rows[i] = {
                'index': i,
                'label': row.get('label', ''),
                'original': row['text'],
                'goal': row_goal,
                'sources': [{'id': key, 'quote': refs[key]} for key in row.get('factIds', []) if key in refs],
                'core': [fact['text'] for fact in outline if fact['id'] in row.get('factIds', [])],
            }
        edits_by_index = {i: {'index':i,'text':row['original']} for i,row in rows.items()}
        requested = list(editable_indices)
        feedback = ''
        preferences = self.task.get('videoPreferences') or [''] * self.task['count']
        custom_copy = self.task.get('requirements') or preferences[worker.row['index']] or self.task.get('publicationOverride')
        refresh_description = False
        use_short_headline = False
        available_sources = [
            {'id': fid, 'quote': quote[:160]}
            for fid, quote in list(refs.items())[:40]
            if isinstance(quote, str) and quote.strip()
        ]
        used_fact_ids = {fid for row in original_rows for fid in row.get('factIds', [])}
        unused_outline_facts = [
            {'id': fact.get('id', ''), 'topic': fact.get('topic', ''), 'text': fact.get('text', '')}
            for fact in outline
            if isinstance(fact, dict) and fact.get('text') and fact.get('id') not in used_fact_ids
        ]
        outline_notes = [
            {'id': fact.get('id', ''), 'topic': fact.get('topic', ''), 'text': fact.get('text', '')}
            for fact in outline[:20]
            if isinstance(fact, dict) and fact.get('text')
        ]

        def build_round_prompt(round_expanding, cur_total):
            if round_expanding:
                need_add = max(1, estimated_units - cur_total)
                prompt = (
                    f'本次是【配音偏短·补稿扩写】任务：当前全稿 {cur_total} 字偏短，总共只需补充约 {need_add} 字，'
                    f'使全稿严格落在 {lower}–{upper} 字之间（目标约 {estimated_units} 字）。'
                    '请按 lines 中每行的 goal 和 delta（需增减字数）补充，每行修改后的字数贴近 goal ± 3 字，'
                    '切勿把单行写成大段长文，也不要删短字数！'
                    '【纯文本事实铁律（严禁看图编词）】只能使用 sources、unusedFacts、outline 和 availableSources 里的机构文字原文，'
                    '严禁编造或提及任何文字原文中未出现的物品、家具、床具、扶手、展板、牌匾或画面细节；严禁使用任何中英文括号；不要出现“资料里说、根据介绍、画面里可以看到”等元描述。'
                    '【严禁篇内重复】扩写前务必对照 fullScript 全文：其他小节已经讲过的设施或事实（例如别的句子已经讲过空调新风、居室通透、床位数等），严禁在当前小节重复再讲一遍！'
                    '优先从 unusedFacts 和 availableSources 中挑选本稿尚未提及的新要点或展开细节补足篇幅。'
                    '【大白话要求】用中老年人和子女听得懂的日常大白话，杜绝生造词（如“安排得开”）和原文宣传口号（如“温柔托底”“保驾护航”）。'
                    '第 1 行交代机构与开场，最后一行只保留一个咨询动作。'
                    + (dialect_note + ' ' if dialect_note else '')
                    + '只输出请求的小节，每个 index 一次，格式 {"sentences":[{"index":2,"text":"贴近goal字数的自然口播。"}]}。'
                )
                adj = (
                    f'当前全稿 {cur_total} 字（偏短），只需补足约 {need_add} 字至 {estimated_units} 字左右（严格在 {lower}–{upper} 字之间），'
                    '优先补充本稿未讲过的文字原文要点，严禁与相邻句子重复，严禁编造原文未写的物件。'
                )
                return prompt, adj
            need_cut = max(1, cur_total - estimated_units)
            prompt = (
                f'本次是【压稿精简】任务：当前全稿 {cur_total} 字偏长，总共需压缩约 {need_cut} 字，'
                f'使全稿严格落在 {lower}–{upper} 字之间（目标约 {estimated_units} 字）。'
                '针对 lines 中每个小节，单独写一条更简洁的中文口播，严格控制在 goal 字数以内（例如 goal 为 24，就写约 22–24 个读出来的字）。'
                '去掉标题式开头、同义解释、冗长并列、广告升华套话和累赘形容词，保留每段原本的主要事实、原文限定、共同要点和指定要求。'
                '【纯文本事实铁律】只按机构文字原文表述服务和设施，严禁编造原文未提及的物件或细节，不使用中英文括号。'
                '【严禁篇内重复】对照 fullScript，删除与其他句子重复或句内重复的表述，用自然大白话讲清。'
                '第 1 行交代机构与开场，最后一行只保留一个咨询动作。'
                '向家属直接介绍机构，口播避免“资料里说、根据介绍、画面里可以看到”等后台核验口吻。'
                + (dialect_note + ' ' if dialect_note else '')
                + '只输出请求的小节，每个 index 一次，格式 {"sentences":[{"index":2,"text":"精简后的自然口播。"}]}。'
            )
            adj = (
                f'当前全稿 {cur_total} 字（偏长），需压缩约 {need_cut} 字至 {estimated_units} 字左右（严格在 {lower}–{upper} 字之间），'
                '每行严守 goal 字数以内。'
            )
            return prompt, adj

        prev_units = planned
        best_candidate = None  # (distance_to_target, plan)
        plan = None
        for round_idx in range(4):
            try:
                round_expanding = prev_units < estimated_units
                system_prompt, adjustment_text = build_round_prompt(round_expanding, prev_units)
                line_items = []
                for index in requested:
                    prev_text = edits_by_index[index]['text']
                    cur_len = script_units({'sentences': [{'text': prev_text}]})
                    line_items.append({
                        **rows[index],
                        'previous': prev_text,
                        'currentChars': cur_len,
                        'delta': rows[index]['goal'] - cur_len,
                    })
                full_script = [
                    {'index': i, 'text': edits_by_index[i]['text'], 'locked': i not in editable_set}
                    for i in all_indices
                ]
                payload = {
                    'mode': 'expand' if round_expanding else 'compress',
                    'actualSeconds': round(seconds, 2),
                    'targetSeconds': target,
                    'currentTotalUnits': prev_units,
                    'targetTotalUnits': estimated_units,
                    'minUnits': lower,
                    'maxUnits': upper,
                    'adjustment': adjustment_text,
                    'required': self.task.get('requirements', ''),
                    'preference': preferences[worker.row['index']],
                    'coverTitle': current['cover']['main_title'],
                    'feedback': feedback,
                    'fullScript': full_script,
                    **({'voiceDialect': bound_dialect, 'dialectGuidance': dialect_note} if dialect_note else {}),
                    **({'availableSources': available_sources, 'unusedFacts': unused_outline_facts, 'outline': outline_notes} if round_expanding else {}),
                    'lines': line_items,
                }
                proposal = worker.editor.ask(system_prompt, payload, max_tokens=3600)
                edits = proposal.get('sentences')
                if not isinstance(edits, list) or any(not isinstance(edit, dict) for edit in edits):
                    raise ValueError('每个指定小节都要返回新的 text。')
                updates = {edit['index']:edit for edit in edits if type(edit.get('index')) is int}
                if len(edits) != len(updates) or set(updates) != set(requested) or any(
                        not isinstance(edit.get('text'),str) or not edit['text'].strip() for edit in updates.values()):
                    raise ValueError('按指定序号逐项改写，保留每一行。')
                edits_by_index.update(updates)
                plan = revised_plan(current, list(edits_by_index.values()))
                from narration_editor import intra_script_repetition_issue
                rep_issues = intra_script_repetition_issue(
                    [row['text'] for row in plan['sentences']],
                    institution=self.task.get('institutionName') or current.get('institution', {}).get('name', ''),
                    skip_first=True,
                    skip_last=True,
                )
                if bound_dialect:
                    from voice_dialects import adapts_closing_hook_for_dialect, uses_mandarin_subtitles_for_dialect
                    if uses_mandarin_subtitles_for_dialect(bound_dialect):
                        bound_hook = worker.closing_hook_for(self.task, worker.row['index'])
                        bound_opening = (
                            worker.opening_hook_for(self.task, worker.row['index'], self.task.get('institutionName') or current.get('institution', {}).get('name', ''))
                            if hasattr(worker, 'opening_hook_for') else ''
                        )
                        worker.editor.populate_mandarin_subtitles(
                            plan, bound_dialect,
                            bound_hook=bound_hook if adapts_closing_hook_for_dialect(bound_dialect) else '',
                            bound_opening=bound_opening if adapts_closing_hook_for_dialect(bound_dialect) else '',
                        )
                counts = {i:script_units({'sentences':[row]}) for i,row in enumerate(plan['sentences'],1)}
                units = sum(counts.values())
                in_range = lower <= units <= upper
                if (not in_range or rep_issues) and round_idx < 3:
                    rep_note = (
                        '；同时发现篇内重复，请改写重复句：' + '；'.join(f'sentences[{idx}]：{msg}' for idx, msg in sorted(rep_issues.items()))
                        if rep_issues else ''
                    )
                    if not in_range:
                        direction = 1 if units > upper else -1
                        requested = [i for i in editable_indices if direction * (counts[i] - rows[i]['goal']) > 1]
                        if rep_issues:
                            for idx in sorted(rep_issues):
                                if (idx + 1) in editable_set and (idx + 1) not in requested:
                                    requested.append(idx + 1)
                        requested = requested or list(editable_indices)
                        if units < lower:
                            gap = max(1, estimated_units - units)
                            stall = (
                                f'注意：上一轮扩写没有把字数补上去（从 {prev_units} 字变成 {units} 字），严禁继续删字！'
                                if round_expanding and units <= prev_units + 5 else ''
                            )
                            feedback = (
                                f'{stall}全稿实数 {units} 字，仍低于 {lower} 字下限，请再补充约 {gap} 字有原文依据的具体细节，每行贴近 goal ± 3 字{rep_note}。'
                            )
                        else:
                            gap = max(1, units - estimated_units)
                            stall = (
                                f'注意：上一轮几乎没有压缩字数（从 {prev_units} 字变成 {units} 字），本次必须实质删减至少 {gap} 字！'
                                if (not round_expanding) and units >= prev_units - 5 else ''
                            )
                            feedback = (
                                f'{stall}全稿实数 {units} 字，超出 {upper} 字上限（多出 {units - upper} 字），请把指定各行大幅精简至 goal 字数以内{rep_note}！'
                            )
                    else:
                        requested = [idx + 1 for idx in sorted(rep_issues) if (idx + 1) in editable_set] or list(editable_indices)
                        feedback = '发现篇内重复，请立刻修改指定句子并换成原文未讲到的不同事实：' + '；'.join(
                            f'sentences[{idx}]：{msg}' for idx, msg in sorted(rep_issues.items())
                        )
                    prev_units = units
                    continue
                prev_units = units
                if not custom_copy:
                    refresh_description = refresh_description or any(word in feedback for word in ('publication', '发布描述', '发布文案'))
                    use_short_headline = use_short_headline or any(word in feedback for word in ('cover.main_title', '封面主'))
                    if refresh_description:
                        spoken = [row for row in plan['sentences'] if row.get('kind','fact') == 'fact']
                        if spoken:
                            plan['publication']['description'] = ''.join(row['text'] for row in spoken)
                            plan['publication']['factIds'] = list(dict.fromkeys(
                                ident for row in spoken for ident in row.get('factIds', [])))
                    if use_short_headline:
                        plan['cover']['main_title'] = {'text':plan['institution']['headline'],'highlights':[]}
                self.write(draft/'plan.json', plan)
                try:
                    omissions = outline_omission_limit(self.task.get('narrationPolicy'), len(outline), self.task.get('narrationRules'))
                    review_context = {**context, 'outlineOmissionsAllowed': omissions,
                                      'preference': preferences[worker.row['index']]} if omissions else context
                    worker.review_candidate(draft, review_context, outline)
                except EditorialFeedback as exc:
                    worker.invoke('review-content',job=draft,extra=['--note',str(exc)])
                    worker.pipe.save_notices(draft,'content',[str(exc)])
                plan = self.read(draft/'plan.json')
                final_units = script_units(plan)
                dist = abs(final_units - estimated_units)
                if best_candidate is None or dist < best_candidate[0]:
                    best_candidate = (dist, deepcopy(plan))
                if not lower <= final_units <= upper:
                    if round_idx < 3:
                        raise ValueError(f'归一化后全稿实数 {final_units} 字，需 {lower}–{upper} 字，请继续调整正文长度。')
                    # On final round, accept if it moved meaningfully closer to target.
                    if abs(final_units - estimated_units) >= abs(planned - estimated_units):
                        raise ValueError(f'全稿实数 {final_units} 字，未能向目标 {lower}–{upper} 字收敛。')
                if self.task.get('narrationPolicy'):
                    previous = []
                    if self.task.get('planningRequired'):
                        for item in worker.app.queue.for_task(self.task['id']):
                            path = Path(item['job'])/'plan.json'
                            if item['index'] != worker.row['index'] and path.is_file():
                                previous.append(self.read(path))
                    check_budget = {'targetSeconds': target, 'minUnits': min(lower, final_units), 'maxUnits': max(upper, final_units)} if round_idx == 3 else {'targetSeconds': target, 'minUnits': lower, 'maxUnits': upper}
                    worker.app.planning.check_narration(self.task, worker.row['index'], plan, previous, budget=check_budget)
                break
            except ModelConnectionError:
                raise
            except ValueError as exc:
                feedback = worker.app.redact(str(exc))[:1000]
                flagged = {int(index)+1 for index in re.findall(r'sentences\[(\d+)\]',feedback)}
                requested = [i for i in editable_indices if i in flagged] or list(editable_indices)
        else:
            if best_candidate is not None and best_candidate[0] < abs(planned - estimated_units):
                plan = best_candidate[1]
                self.write(draft/'plan.json', plan)
                self.worker.invoke('validate-plan', job=draft)
                plan = self.read(draft/'plan.json')
                if not (draft/'content-review.json').is_file():
                    self.worker.invoke('review-content', job=draft, extra=['--note', '自动调稿已择优采用最接近目标时长的合规稿件。'])
            else:
                self._accept_current_duration(seconds, target, attempt, feedback)
                return

        worker.checkpoint()
        previous = digest(current)
        self.write(self.receipt, {'attempt':attempt,'target':target,'secondsBefore':seconds,
                                  'approvedPlan':prior.get('approvedPlan', previous),'previous':previous,
                                  'replacement':digest(plan),'applied':False})
        self.apply_pending()
