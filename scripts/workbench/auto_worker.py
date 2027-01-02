"""Independent FIFO coordinator for the existing production pipeline."""
import os
import re
from pathlib import Path
import threading
import time
import uuid

from auto_editor import Editor, EditorialFeedback, NeedsInput, PlanError, approved, source_evidence
from model_api import MODEL_OUTPUT_GUARD, ModelClient, ModelResponseError
from pipeline import Pipeline, PreparationTimeout, StepTimeout, fingerprint
from planning import digest
from job_queue import BILLING_MESSAGE, is_minimax_balance_error
from duration import DurationRevision, budget_issue, initial_budget, script_units
from narration_timing import MINUTE_TARGET
from narration_editor import SIMILARITY_LIMIT, banned_word_warnings, narration_issues, paragraphs, similarity_issue
from narration_prompts import (
    COMPLETE_NARRATION_POLICY, draft_budget_window, outline_omission_limit, partition_facts, variations,
)
from metrics_store import append_metric, summarize_draft_log
from workflow import spoken_characters, strip_parenthetical


NON_RECOVERABLE_HINTS = (
    '不能自动重提', 'submission_unknown', '上次提交状态不明',
    'Speech content or numeric timing needs review', '词级映射与原稿不一致',
    'HTTP 400', 'HTTP 401', 'HTTP 403', 'HTTP 404', 'HTTP 422',
    '原冻结引擎缺失', '执行期间计划发生变化', '字体缺少', '配置字体缺失',
    'Audio peak too high', '成片实测', '被拒绝', '余额不足',
)
RECOVERABLE_HINTS = (
    'tmpfile 文件中转失败', 'TOS 音频上传失败', '数字人成片下载失败',
    '连接超时', '请求中断', '超时', 'timed out', 'Timeout', 'Connection',
    'RemoteDisconnected', 'IncompleteRead', 'BrokenPipe', 'SSL', 'EOF occurred',
    'HTTP 408', 'HTTP 429', 'HTTP 500', 'HTTP 502', 'HTTP 503', 'HTTP 504',
    '50429', '50430', '50500', '50501', 'Render failed', 'Target closed',
    'Protocol error', 'Navigation timeout', 'ECONNRESET', 'ETIMEDOUT',
    'Temporary failure',
)


def is_recoverable_stage_error(step, detail):
    if isinstance(detail, dict) and (detail.get('recoverable') or detail.get('timeout')):
        return True
    text = str((detail or {}).get('error') if isinstance(detail, dict) else detail or '')
    if is_minimax_balance_error(text):
        return False
    if any(marker in text for marker in NON_RECOVERABLE_HINTS):
        return False
    return any(marker in text for marker in RECOVERABLE_HINTS)


class StageError(ValueError):
    pass


class LocalCoordinator:
    def __init__(self, app, read, write):
        self.app, self.read, self.write = app, read, write
        self._lock = threading.Lock()
        self._tick_lock = threading.Lock()
        self.threads = {}

    @property
    def thread(self):
        with self._lock:
            for t in self.threads.values():
                if t.is_alive():
                    return t
        return None

    def _prune_dead_threads(self):
        with self._lock:
            dead = [k for k, t in self.threads.items() if not t.is_alive()]
            for k in dead:
                self.threads.pop(k, None)

    def _is_row_thread_alive(self, row_id):
        with self._lock:
            t = self.threads.get(row_id)
            return bool(t and t.is_alive())

    def tick(self):
        if self.app.workbench_host != 'local':
            return
        if not self._tick_lock.acquire(blocking=False):
            return
        try:
            self._tick_locked()
        finally:
            self._tick_lock.release()

    def _tick_locked(self):
        self._prune_dead_threads()
        self.app.queue.park_minimax_balance()
        # Recover any orphaned localExecution rows (either crashed thread or previous process).
        for row in self.app.queue.active_rows():
            owner = row.get('localExecution')
            if not owner or row.get('settled'):
                continue
            same_process = owner.get('pid') == os.getpid()
            owner_alive = (self._is_row_thread_alive(row['id']) if same_process
                           else process_alive(owner.get('pid')))
            if owner_alive or self.app.channel.has_active(row['id']):
                continue
            evidence = '独立工作台进程和本阶段子进程均已退出，按已有检查点恢复'
            try:
                self.app.queue.recover(row['id'], row['lease'], evidence, local=owner)
            except ValueError:
                pass
        if not self.app.models.public()['configured']:
            return
        if getattr(self.app, 'gc', None) and self.app.gc.disk().get('lowDisk'):
            return
        from job_queue import local_concurrency_limit
        limit = local_concurrency_limit()
        # Allow 1 planning thread concurrently with up to `limit` video threads for streaming release.
        max_threads = limit + 1
        for _ in range(max_threads):
            with self._lock:
                alive_count = sum(1 for t in self.threads.values() if t.is_alive())
            if alive_count >= max_threads:
                break
            owner = {'id': uuid.uuid4().hex, 'pid': os.getpid()}
            row = self.app.queue.claim_next(local=owner)
            if not row:
                break
            thread = threading.Thread(target=self.run, args=(row,), name=f"worker-{row['id']}", daemon=True)
            with self._lock:
                self.threads[row['id']] = thread
            thread.start()

    def run(self, row):
        queue = self.app.queue
        ident, lease = row['id'], row['lease']
        worker = Production(self.app, row, self.read, self.write)
        try:
            queue.accept(ident, lease, row['localExecution']['id'])
            worker.execute()
        except Exception as exc:
            worker.terminal('failed', self.app.redact(str(exc))[:1000])
        finally:
            try:
                queue.settle(ident, lease, local=row['localExecution'])
            finally:
                with self._lock:
                    self.threads.pop(ident, None)


def process_alive(pid):
    from proc_lock import pid_alive_safe
    return pid_alive_safe(pid)


MAX_EXECUTE_ITERATIONS = 160
MAX_SAME_STATE_STALLS = 6
MAX_CLOUD_PENDING_SECONDS = 2400


class Production:
    def __init__(self, app, row, read, write):
        self.app, self.row, self.read, self.write = app, row, read, write
        self.item, self.lease = row['id'], row['lease']
        self.job = Path(row['job'])
        self.pipe = Pipeline(app, read, write)
        self.editor = None

    def status(self):
        return self.app.queue.item(self.item)

    def checkpoint(self):
        self.app.queue.expire_head()
        row = self.status()
        if row['status'] == 'stopping':
            self.app.queue.report(self.item, self.lease, min(5, row['phase']), 'running', '已到停止检查点')
        self.pipe.row(self.item, self.lease)

    def time_budget(self, maximum):
        self.checkpoint()
        return max(.001, min(maximum, self.status().get('deadline', float('inf')) - time.time()))

    def terminal(self, status, note, question=None):
        row = self.status()
        if row['status'] not in ('running', 'stopping'):
            return
        try:
            self.app.queue.report(self.item, self.lease, min(5, row['phase']), status, note, question)
        except ValueError:
            if self.status()['status'] not in ('cancelled', 'timed_out'):
                raise

    def progress(self, message, *, phase=None):
        row = self.status()
        target_phase = max(row['phase'], phase) if phase is not None else row['phase']
        self.app.queue.report(self.item, self.lease, min(5, target_phase), 'running', message)

    def invoke(self, action, *, job=None, cli_args=None, extra=None):
        for attempt in range(2):
            self.checkpoint()
            try:
                code, result = self.pipe.invoke(self.row, self.lease, action, extra=extra, job=job, cli_args=cli_args)
                break
            except PreparationTimeout:
                if attempt or action != 'inventory':
                    raise
                self.progress('素材准备超时，正在从现有文件自动重试（1/1）')
        if code:
            raise StageError(str(result.get('error') or result))
        return result

    def inventory(self, task, folder):
        if not (folder / 'inventory.json').is_file():
            self.progress('正在整理机构素材')
            self.invoke('inventory', job=folder, cli_args=['inventory', task['source'], '--out', folder])
        if task.get('facts'):
            self.app.planning.append_facts(task, folder)
        prep = getattr(self.app, 'material_prep', None)
        if prep:
            prep.seed_media_cache(task, folder)

    def execute(self):
        client = self.app.models.client()
        if isinstance(client, ModelClient):
            client.time_budget = self.time_budget
            client.on_retry = self.progress
        self.editor = Editor(self.app.skill, client, self.read, self.write, self.checkpoint)
        self.editor.time_budget = self.time_budget
        task = self.app.task(self.row['taskId'])
        answer = {'question': self.row.get('answerQuestion'), 'reply': self.row.get('answer')}
        if self.row['kind'] == 'planning':
            self.plan_batch(task, answer)
            self.terminal('completed', '整批策划及逐条结构校验已通过')
            return
        self.prepare_video(task, answer)
        duration = DurationRevision(self, task, answer)
        duration.apply_pending()
        if task.get('narrationPolicy') and not self.read(duration.receipt,{}).get('applied'):
            soft_fallback = bool(self.read(self.job / 'review-notices.json', {}).get('content', {}).get('findings'))
            self.app.planning.check_narration(
                task, self.row['index'], self.read(self.job/'plan.json'),
                allow_soft_budget=soft_fallback,
            )
        step_retries = {}
        iterations = 0
        last_sig = None
        same_state_count = 0
        cloud_wait_started = None
        while True:
            iterations += 1
            if iterations > MAX_EXECUTE_ITERATIONS:
                raise ValueError(f'制作状态机超过最大步数上限（{MAX_EXECUTE_ITERATIONS} 步），已触发防死循环熔断，请检查断点日志后重试。')
            result = self.pipe.advance(self.item, self.lease)
            state = result['state']
            if state == 'completed':
                return
            journal_steps = tuple(self.read(self.job / 'pipeline.json', {}).get('steps', []))
            detail_obj = result.get('result') if isinstance(result.get('result'), dict) else {}
            remote_tid = str(detail_obj.get('taskId') or detail_obj.get('task_id') or detail_obj.get('remoteTaskId') or '')
            if state == 'pending':
                now_mono = time.monotonic()
                if cloud_wait_started is None:
                    cloud_wait_started = now_mono
                waited = now_mono - cloud_wait_started
                if waited > MAX_CLOUD_PENDING_SECONDS:
                    tid_hint = f'（远端任务号：{remote_tid}）' if remote_tid else ''
                    raise ValueError(f"{result.get('step') or '云端'} 等待超过 {int(MAX_CLOUD_PENDING_SECONDS // 60)} 分钟未完成{tid_hint}，已停止等待并保留断点。")
                if remote_tid:
                    # Normal cloud provider polling with valid remote task receipt does not count as a stall.
                    same_state_count = 0
                    last_sig = ('pending', result.get('step'), journal_steps, remote_tid)
                else:
                    sig = ('pending', result.get('step'), journal_steps, '')
                    same_state_count = (same_state_count + 1) if sig == last_sig else 1
                    last_sig = sig
                    if same_state_count > MAX_SAME_STATE_STALLS:
                        raise ValueError(f"{result.get('step') or '云端'} 连续 {same_state_count} 轮无进展且缺少远端回执，已熔断。")
            else:
                cloud_wait_started = None
                sig = (state, result.get('step'), result.get('gate'), journal_steps)
                if state != 'failed':
                    same_state_count = (same_state_count + 1) if sig == last_sig else 1
                    last_sig = sig
                    if same_state_count > MAX_SAME_STATE_STALLS:
                        raise ValueError(f"制作状态机在 {state}/{result.get('step') or result.get('gate') or '-'} 连续 {same_state_count} 轮无进展，已触发同态熔断。")
            if state == 'needs_review':
                self.review(result['gate'], answer)
            elif state == 'revise_duration':
                duration.revise(result['duration'], result['target'])
            elif state == 'failed':
                step = result['step']
                detail = result.get('result', {})
                if step == 'voice' and is_minimax_balance_error(detail.get('error')):
                    self.terminal('billing_hold', BILLING_MESSAGE)
                    return
                if is_recoverable_stage_error(step, detail) and step_retries.get(step, 0) < 2:
                    attempt = step_retries.get(step, 0) + 1
                    step_retries[step] = attempt
                    summary = self.app.redact(str(detail.get('error') or detail))[:200]
                    self.progress(f'{step} 阶段遇到临时故障，正在从检查点自动重试（{attempt}/2）')
                    self.app.event(self.row['taskId'],
                                   f"第 {self.row['index'] + 1} 条 {step} 阶段临时故障，自动重试（{attempt}/2）：{summary}",
                                   'warning')
                    time.sleep(min(5 * attempt, self.time_budget(15)))
                    continue
                raise ValueError(f"{step} 阶段暂停：" + str(detail.get('error') or detail))
            elif state not in ('checkpoint', 'pending'):
                raise ValueError('制作阶段返回了未知状态。')

    def plan_batch(self, task, answer):
        folder, input_fingerprint = self.app.planning.initialize(task)
        if (folder / 'approved.json').is_file():
            self.app.planning.verify(task)
            return
        # Warm heavy resident worker (ONNX + Whisper + overlay daemon) asynchronously during LLM planning window.
        try:
            self.pipe.prewarm_heavy_worker()
        except Exception:
            pass
        planning_started = time.time()
        self.inventory(task, folder)
        complete = task.get('narrationPolicy') == COMPLETE_NARRATION_POLICY
        if complete:
            answer = {'reply': answer.get('reply')}
        self.progress('正在整理机构原文' if complete else '正在观察这批实拍素材')
        context = self.editor.context(task, folder, answer, observe=not complete)
        cache_path = folder / 'independent-planning.json'
        evidence = source_evidence(context['sources'])
        identity = digest({'input': input_fingerprint, 'answer': answer.get('reply') if complete else answer,
                           'media': context.get('media', []),
                           'editorialVersion': 12 if complete else 8 if task.get('narrationPolicy') else 7})
        cache = self.read(cache_path, {})
        if cache.get('input') != identity:
            self.progress('正在逐段核对全文必讲要点' if complete else '正在结合实拍与原文确定共同提纲')
            outline = self.editor.complete_outline if complete else self.editor.batch_outline
            cache = {'input': identity, 'facts': outline(context, evidence), 'plans': []}
            self.write(cache_path, cache)
        facts = cache['facts']
        if complete and task['count'] > 1:
            self.progress(f'整批策划：正在并行起草 {task["count"]} 条口播初稿')
            from concurrent.futures import ThreadPoolExecutor

            def _draft_one(idx):
                self.checkpoint()
                self.draft_spoken_plan(task, idx, context, facts, evidence, None, (), folder, draft_only=True)

            with ThreadPoolExecutor(max_workers=min(6, task['count'])) as pool:
                futures = [pool.submit(_draft_one, idx) for idx in range(task['count'])]
                for fut in futures:
                    fut.result()
        elif complete:
            for index in range(task['count']):
                self.checkpoint()
                self.draft_spoken_plan(task, index, context, facts, evidence, None, (), folder, draft_only=True)
        items = []
        streaming_enabled = (
            getattr(self.app, 'workbench_host', '') == 'local'
            and os.environ.get('MONTAGE_DISABLE_STREAMING_PLAN') != '1'
        )
        for index in range(task['count']):
            self.checkpoint()
            path = folder / 'plans' / f'{index + 1:04d}.json'
            if index < len(cache['plans']):
                item = cache['plans'][index]
                if path.is_file() and item['sha256'] == fingerprint(path):
                    items.append(item['item'])
                    if streaming_enabled:
                        try:
                            self.app.planning.release_item(task, folder, index, path, input_fingerprint)
                            coord = getattr(self.app, 'coordinator', None)
                            if coord is not None:
                                coord.tick()
                        except Exception:
                            pass
                    continue
                cache['plans'] = cache['plans'][:index]
            self.progress(f'整批策划：正在编排第 {index + 1}/{task["count"]} 条')
            def validate(plan, review):
                return self.app.planning.validate_item(task, folder, index, plan, review)
            plan, angles = self.draft_with_feedback(task, index, context, facts, evidence, validate,
                                                    items, folder)
            self.write(path, plan)
            best_effort = bool(angles.pop('bestEffort', False)) if isinstance(angles, dict) else False
            item = {**angles, 'index': index, 'plan': str(path.relative_to(folder)), 'person': plan['person'],
                    **({'bestEffort': True} if best_effort else {})}
            cache['plans'].append({'sha256': fingerprint(path), 'item': item})
            self.write(cache_path, cache)
            items.append(item)
            if streaming_enabled:
                try:
                    self.app.planning.release_item(task, folder, index, path, input_fingerprint)
                    coord = getattr(self.app, 'coordinator', None)
                    if coord is not None:
                        coord.tick()
                except Exception:
                    pass
        core_facts, optional_facts = partition_facts(facts)
        omission_limit = outline_omission_limit(task.get('narrationPolicy'), len(core_facts), task.get('narrationRules'))
        coverage_rule = (f'综合稿允许每条漏讲最多 {omission_limit} 个普通核心必讲要点，其余可选要点池自由选用。'
                         '用户明确要求的内容必须保留，不能因为普通漏项在容差内或未选可选要点而拒绝。'
                         if omission_limit else '综合稿要求覆盖核心必讲要点，可选要点池按字数自由选用。')
        review = None
        review_feedback = ''
        for _ in range(2):
            review = self.editor.ask(
                '审核整批事实和明确的用户要求。' + coverage_rule + '专题需能引用用户授权。'
                '完全重复由程序检查。措辞、切入差异程度或顺序的优化意见写入 differences，不能据此拒绝整批。'
                '不要向用户提问。按 JSON {"ok":true,"note":"真实判断","facts":"事实范围","differences":"差异检查","preferences":"偏好检查"}。'
                '逐条真实性与文画还将在每条付费前另行核验。',
                {'facts': facts, 'items': items, 'requirements': task.get('requirements', ''),
                 'preferences': task.get('videoPreferences', []), 'feedback': review_feedback}, max_tokens=2500)
            try:
                approved(review)
                break
            except PlanError as exc:
                review_feedback = (
                    '整批各条均已通过逐条硬校验；若只是措辞、顺序或差异度建议，请将 ok 设为 true 并把建议写入 differences。'
                    + str(exc)[:300]
                )
        else:
            if not all(isinstance(review.get(k), str) and review[k].strip() for k in ('facts', 'differences', 'preferences')):
                approved(review)
            review['ok'] = True
            review['note'] = str(review.get('note') or '已记录整批复核建议并继续制作')[:600]
        draft = {'inputFingerprint': input_fingerprint, 'items': items, 'review': review,
                 'coreFacts': [{
                     'id': x['id'], 'text': x['text'],
                     **({'priority': x['priority']} if x.get('priority') in ('core', 'optional') else {}),
                     'evidence': {k: x[k] for k in ('source', 'quote')},
                 } for x in facts]}
        self.write(folder / 'draft.json', draft)
        self.write(folder / 'planning-metrics.json', {
            'planningSeconds': round(max(0.0, time.time() - planning_started), 2),
            'count': task['count'],
            'outlineCoreCount': len(core_facts),
            'outlineOptionalCount': len(optional_facts),
        })
        try:
            self.app.planning.check(task, lambda job: self.invoke('validate-plan', job=job))
        except Exception:
            # A fresh request may repair structurally invalid proposals.
            cache_path.unlink(missing_ok=True)
            raise

    def draft_with_feedback(self, task, index, context, facts, evidence, validate, items=(), folder=None):
        if task.get('narrationPolicy') and not task.get('revisedNarration'):
            return self.draft_spoken_plan(task, index, context, facts, evidence, validate, items, folder)

        previous_plans = [self.read(folder / item['plan']) for item in items]
        previous_scripts = {tuple(row['text'] for row in plan['sentences']) for plan in previous_plans}
        angle_keys = ('openingAngle', 'structure', 'coverAngle')
        previous_angles = {tuple(item[key] for key in angle_keys) for item in items}
        target = task.get('targetDurationSeconds')
        length = initial_budget(target) if target is not None and not task.get('revisedNarration') else None
        preferences = task.get('videoPreferences') or [''] * task['count']
        feedback, candidate, fallback = '', None, None
        for attempt in range(5):
            try:
                plan, angles = self.editor.plan(task, index, context, facts, items[-12:], feedback,
                                                evidence=evidence, candidate=candidate,
                                                reference_plan=previous_plans[-1] if items else None)
                candidate = {**angles, 'plan': {key: val for key, val in plan.items() if key != 'facts'}}
                if tuple(angles[key] for key in angle_keys) in previous_angles:
                    raise PlanError('这条与前序口播或切入完全重复。请保留所有核心事实，改换开场和顺序。')

                def prepare(job):
                    nonlocal candidate
                    current = self.read(job/'plan.json')
                    if length:
                        units = script_units(current)
                        if units > length['maxUnits'] and self.editor.shorten_narration(
                                current, length, facts, preferences[index],
                                may_drop_optional=target == MINUTE_TARGET and not (task.get('requirements') or preferences[index])):
                            self.write(job/'plan.json', current)
                            self.invoke('validate-plan', job=job)
                            current = self.read(job/'plan.json')
                        candidate = {**angles, 'plan': {key: val for key, val in current.items() if key != 'facts'}}
                        issue = budget_issue(script_units(current), length)
                        if issue:
                            raise PlanError(issue, candidate)
                    if tuple(row['text'] for row in current['sentences']) in previous_scripts:
                        raise PlanError('这条与前序口播重复，请在保留共同事实的前提下调整开场和叙述顺序。')

                def review(job):
                    nonlocal fallback
                    try:
                        try:
                            self.review_candidate(job, context, facts, prepare=prepare)
                        except PlanError as exc:
                            if not length:
                                raise
                            current = self.read(job/'plan.json')
                            if not self.editor.repair_review_sentences(current, context, facts,
                                                                       str(exc), preferences[index]):
                                raise
                            self.write(job/'plan.json', current)
                            self.review_candidate(job, context, facts, prepare=prepare)
                    except EditorialFeedback as exc:
                        checked = self.read(job/'plan.json')
                        if not length or not budget_issue(script_units(checked), length):
                            fallback = (checked, angles, self.app.redact(str(exc))[:1000])
                        raise
                return validate(plan, review), angles
            except (PlanError, StageError, ModelResponseError, EditorialFeedback, NeedsInput) as exc:
                if isinstance(exc, PlanError) and exc.candidate:
                    candidate = exc.candidate
                feedback = self.app.redact(str(exc))[:1000]
                if isinstance(exc, NeedsInput):
                    feedback = '略过材料未提及的次要细节，按已核验的原文完成。' + feedback
            if attempt < 4:
                self.progress(f'正在修正第 {index + 1}/{task["count"]} 条的文案与分镜（{attempt + 1}/4）')
        if fallback is None:
            raise ValueError(f'第 {index + 1} 条已尝试 5 稿，字数、事实或分镜仍未通过复核。{feedback}')
        plan, angles, note = fallback
        notice = '文案试写 5 轮后，采用最近一份通过事实和分镜核验的稿件。待验收建议：' + note
        def record_fallback(job):
            self.invoke('review-content', job=job, extra=['--note', notice])
            self.pipe.save_notices(job, 'content', [notice])
        validated = validate(plan, record_fallback)
        self.progress(f'第 {index + 1} 条已保留文案优化提醒，继续制作')
        return validated, angles

    def closing_hook_for(self, task, index):
        rules = task.get('narrationRules')
        if isinstance(rules, dict):
            from text_styles import extract_rules
            if not extract_rules(rules)[0]['ending'].get('respectPersonHook', True):
                return ''
        specs = task.get('videoSpecs') or [{'person': task['person']}] * task['count']
        person_id = specs[index]['person'] if 0 <= index < len(specs) else task.get('person')
        if not person_id:
            return ''
        hooks = task.get('personClosingHooks') or {}
        if person_id in hooks:
            return str(hooks[person_id] or '').strip()
        try:
            person = self.app.pc.load().get('people', {}).get(person_id) or {}
        except Exception:
            return ''
        ch = person.get('closing_hooks') or {}
        default_id = ch.get('default_id')
        item = (ch.get('library') or {}).get(default_id) if default_id else None
        return str(item.get('text') or '').strip() if isinstance(item, dict) else ''

    def person_spoken_name_for(self, task, index):
        specs = task.get('videoSpecs') or [{'person': task['person'], 'personName': task.get('personName', '')}] * task['count']
        spec = specs[index] if 0 <= index < len(specs) and isinstance(specs[index], dict) else {}
        person_id = spec.get('person') or task.get('person')
        names = task.get('personSpokenNames') or {}
        if person_id and person_id in names and str(names[person_id] or '').strip():
            return str(names[person_id]).strip()
        if str(spec.get('personName') or '').strip():
            return str(spec['personName']).strip()
        if person_id:
            try:
                person = self.app.pc.load().get('people', {}).get(person_id) or {}
                spoken = str(person.get('spoken_name') or person.get('name') or '').strip()
                if spoken:
                    return spoken
            except Exception:
                pass
        return ''

    def _person_id_for(self, task, index):
        specs = task.get('videoSpecs') or [{'person': task['person']}] * task['count']
        return specs[index]['person'] if 0 <= index < len(specs) else task.get('person')

    def opening_hook_context_for(self, task, index, institution_name=''):
        """Resolve opening hook with precedence: person's bound opening hook > global text-style opening hooks."""
        if task.get('revisedNarration'):
            return {'text': '', 'source': 'none', 'subtitleText': '', 'prebaked': None, 'verbatim': False}
        person_id = self._person_id_for(task, index)
        person_hooks = task.get('personOpeningHooks') or {}
        av_flags = task.get('personOpeningAvatarEnabled') or {}
        opening_avatar_on = av_flags.get(person_id, True) if person_id else True
        if person_id and person_id in person_hooks and str(person_hooks[person_id] or '').strip():
            raw_text = str(person_hooks[person_id]).strip()
            prebaked_info = (task.get('personOpeningAssets') or {}).get(person_id) if opening_avatar_on else None
            spoken_text = raw_text
            subtitle_text = raw_text
            verbatim = False
            prebaked_payload = None
            if isinstance(prebaked_info, dict) and prebaked_info.get('fingerprint'):
                from person_hooks import read_verified_opening_manifest
                adir = Path(str(prebaked_info.get('dir') or ''))
                manifest = read_verified_opening_manifest(adir, prebaked_info['fingerprint']) if adir else None
                if manifest is None and hasattr(self.app, 'opening_prebake'):
                    # For Cantonese with pending prebake, wait for prebaked spokenText so narration locks exact audio.
                    bound_dialect = self.voice_dialect_for(task, index)
                    from voice_dialects import adapts_closing_hook_for_dialect
                    if bound_dialect and adapts_closing_hook_for_dialect(bound_dialect):
                        try:
                            waited = self.app.opening_prebake.wait_until_ready(person_id, prebaked_info['fingerprint'], timeout=600)
                            if waited:
                                manifest = waited.get('manifest')
                                adir = Path(waited['dir'])
                        except Exception:
                            manifest = None
                if manifest is not None:
                    spoken_text = str(manifest.get('spokenText') or raw_text).strip()
                    subtitle_text = str(manifest.get('subtitleText') or raw_text).strip()
                    verbatim = True
                    prebaked_payload = {
                        'personId': person_id,
                        'fingerprint': prebaked_info['fingerprint'],
                        'assetDir': str(adir.resolve()),
                        'spokenText': spoken_text,
                        'subtitleText': subtitle_text,
                        'durationSeconds': manifest.get('durationSeconds'),
                    }
                else:
                    # Asset still rendering or will be awaited before voice step.
                    prebaked_payload = {
                        'personId': person_id,
                        'fingerprint': prebaked_info['fingerprint'],
                        'assetDir': str(adir),
                        'spokenText': str(prebaked_info.get('spokenText') or raw_text).strip(),
                        'subtitleText': str(prebaked_info.get('subtitleText') or raw_text).strip(),
                    }
                    if not (self.voice_dialect_for(task, index) and str(self.voice_dialect_for(task, index)).lower() == 'yue'):
                        verbatim = True
            return {
                'text': spoken_text,
                'source': 'person',
                'subtitleText': subtitle_text,
                'prebaked': prebaked_payload,
                'verbatim': verbatim,
            }

        rules = task.get('narrationRules')
        if not isinstance(rules, dict):
            return {'text': '', 'source': 'none', 'subtitleText': '', 'prebaked': None, 'verbatim': False}
        from text_styles import (
            extract_opening_hooks,
            extract_rules,
            render_opening_hook,
            select_opening_hook_template,
        )
        style_rules, _ = extract_rules(rules)
        if not style_rules['opening'].get('useOpeningHookLibrary', True):
            return {'text': '', 'source': 'none', 'subtitleText': '', 'prebaked': None, 'verbatim': False}
        opening_hooks = extract_opening_hooks(rules)
        if not opening_hooks.get('enabled') or not opening_hooks.get('templates'):
            return {'text': '', 'source': 'none', 'subtitleText': '', 'prebaked': None, 'verbatim': False}
        tpl = select_opening_hook_template(opening_hooks['templates'], str(task.get('id') or ''), index)
        if not tpl:
            return {'text': '', 'source': 'none', 'subtitleText': '', 'prebaked': None, 'verbatim': False}
        inst = str(institution_name or task.get('institutionName') or '').strip()
        person_name = self.person_spoken_name_for(task, index)
        rendered = render_opening_hook(tpl, inst, person_name)
        return {'text': rendered, 'source': 'global', 'subtitleText': rendered, 'prebaked': None, 'verbatim': False}

    def opening_hook_for(self, task, index, institution_name=''):
        return self.opening_hook_context_for(task, index, institution_name)['text']

    def voice_dialect_for(self, task, index):
        specs = task.get('videoSpecs') or [{'person': task['person']}] * task['count']
        person_id = specs[index]['person'] if 0 <= index < len(specs) else task.get('person')
        if not person_id:
            return ''
        dialects = task.get('personVoiceDialects') or {}
        if person_id in dialects:
            return str(dialects[person_id] or '').strip()
        try:
            person = self.app.pc.load().get('people', {}).get(person_id) or {}
        except Exception:
            return ''
        return str(person.get('voice_dialect') or '').strip()

    def draft_spoken_plan(self, task, index, context, facts, evidence, validate, items, folder, *, draft_only=False):
        draft_started = time.time()
        preference = (task.get('videoPreferences') or [''] * task['count'])[index]
        budget = self.app.planning.narration_budget(task, index)
        rules = task.get('narrationRules')
        draft_budget = draft_budget_window(budget, rules=rules)
        bound_hook = self.closing_hook_for(task, index)
        inst_name_ctx = context.get('institutionName') or task.get('institutionName') or ''
        opening_ctx = self.opening_hook_context_for(task, index, inst_name_ctx)
        bound_opening = opening_ctx['text']
        opening_subtitle = opening_ctx['subtitleText']
        opening_prebaked = opening_ctx['prebaked']
        opening_verbatim = bool(opening_ctx['verbatim'])
        person_spoken_name = self.person_spoken_name_for(task, index)
        bound_dialect = self.voice_dialect_for(task, index)
        from voice_dialects import (
            adapts_closing_hook_for_dialect,
            cantonese_hook_adaptation_issue,
            cantonese_opening_adaptation_issue,
        )
        adapt_hook = bool(bound_hook and adapts_closing_hook_for_dialect(bound_dialect))
        adapt_opening = bool(bound_opening and adapts_closing_hook_for_dialect(bound_dialect) and not opening_verbatim)
        inst_clean_name = spoken_characters(inst_name_ctx) if inst_name_ctx else ''
        opening_has_institution = True if not bound_opening else (
            bool(inst_clean_name and inst_clean_name in spoken_characters(bound_opening))
            if opening_ctx['source'] == 'person' else True
        )
        prior = [paragraphs(self.read(folder/item['plan'])) for item in items]
        receipt = (folder or self.job)/f'narration-draft-{index + 1:04d}.json'
        log = self.read(receipt, {'firstReturn':None,'repairs':0})
        complete = task.get('narrationPolicy') == COMPLETE_NARRATION_POLICY
        if complete and log.get('coreFacts') and log['coreFacts'] != facts:
            history = log.pop('previousOutlines', [])
            log = {'firstReturn': None, 'repairs': 0, 'previousOutlines': [*history, log]}
        log['coreFacts'] = facts
        feedback = ''
        style_rules = None
        if isinstance(rules, dict):
            from text_styles import extract_rules
            style_rules, _ = extract_rules(rules)
        variation = variations(facts, task['id'], task['count'], rules=rules)[index] if complete else None

        def record_metrics(event_name, *, extra=None):
            summary = summarize_draft_log(
                log,
                budget=budget,
                draft_budget=draft_budget,
                draft_seconds=time.time() - draft_started,
            )
            log['metrics'] = summary
            self.write(receipt, log)
            specs = task.get('videoSpecs') or []
            p_info = specs[index] if 0 <= index < len(specs) and isinstance(specs[index], dict) else {}
            payload = {
                'event': event_name,
                'taskId': task.get('id', ''),
                'videoIndex': index,
                'personId': p_info.get('person') or task.get('person') or '',
                'personName': p_info.get('personName') or task.get('personName') or '',
                'dialect': bound_dialect or 'mandarin',
                'styleId': (rules.get('styleId') if isinstance(rules, dict) else '') or '',
                **summary,
                **(extra or {}),
            }
            data_dir = getattr(self.app, 'data', None)
            if data_dir is not None:
                append_metric(data_dir, payload)

        def remember(system, user):
            log.setdefault('requests', []).append({
                'system': system + MODEL_OUTPUT_GUARD, 'user': user,
            })
            self.write(receipt, log)

        prompt_options = {'variation': variation, 'remember': remember} if complete else {}
        if isinstance(rules, dict):
            prompt_options['rules'] = rules
        if bound_hook:
            prompt_options['closing_hook'] = bound_hook
        if bound_opening:
            prompt_options['opening_hook'] = bound_opening
            prompt_options['opening_has_institution'] = opening_has_institution
            prompt_options['opening_verbatim'] = opening_verbatim
        if person_spoken_name:
            prompt_options['person_name'] = person_spoken_name
        if bound_dialect:
            prompt_options['dialect'] = bound_dialect
        if complete:
            log['variation'] = variation
            if bound_opening:
                log['openingHook'] = bound_opening

        def apply_bound_hook(parts):
            out = list(parts)
            if bound_opening and out:
                if adapt_opening:
                    if not str(out[0] or '').strip():
                        out[0] = bound_opening
                else:
                    out[0] = bound_opening
            if bound_hook and out:
                if adapt_hook:
                    if not str(out[-1] or '').strip():
                        out[-1] = bound_hook
                else:
                    out[-1] = bound_hook
            return out

        def paragraph_sizes(parts):
            return [script_units({'sentences': [{'text': text}]}) for text in parts]

        def record_attempt(stage, parts):
            sizes = paragraph_sizes(parts)
            attempt = {'stage': stage, 'units': sum(sizes), 'paragraphUnits': sizes}
            if complete:
                attempt.update(paragraphs=list(parts), issues=issues_for(parts)[0])
            log.setdefault('attempts', []).append(attempt)
            self.write(receipt, log)

        def issues_for(parts):
            lock_open = bool(bound_opening and not adapt_opening)
            lock_close = bool(bound_hook and not adapt_hook)
            style = narration_issues(
                parts,
                rules=rules,
                skip_banned_last=bool(bound_hook),
                institution=context.get('institutionName', ''),
                skip_first=lock_open,
                skip_last=lock_close,
            )
            notes = list(style.values())
            positions = set(style)
            forbid_body_cta = True if not style_rules else bool(style_rules['guard'].get('forbidBodyCta', True))
            req_open_name = True if not style_rules else bool(style_rules['opening'].get('requireInstitutionInOpening', True))
            mention_once = True if not style_rules else bool(style_rules['opening'].get('institutionMentionOnce', True))
            first_sent_limit = 34 if not style_rules else int(style_rules['opening'].get('firstSentenceMaxChars', 34))
            if bound_opening:
                first_sent_limit = max(first_sent_limit, len(spoken_characters(bound_opening)) + (6 if adapt_opening else 0))
            sim_limit = SIMILARITY_LIMIT if not style_rules else int(style_rules['body'].get('similarityLimit', SIMILARITY_LIMIT))
            if forbid_body_cta:
                cta_re = re.compile(r'欢迎留言|留言了解|评论区(?:扣|留)|预约参观|私信(?:我|了解)')
                for idx in range(1, len(parts) - 1):
                    if cta_re.search(parts[idx]):
                        notes.append(f'第 {idx + 1} 段正文不要包含结尾留言/咨询引导，咨询动作只留在最后一段。')
                        positions.add(idx)
            spoken_inst = strip_parenthetical(context['institutionName']).strip() or context['institutionName']
            name = spoken_characters(context['institutionName'])
            if complete and name:
                body_parts = parts[:-1] if bound_hook and len(parts) > 1 else parts
                mentions = [index for index, part in enumerate(body_parts) if name in spoken_characters(part)]
                if bound_opening and not opening_has_institution:
                    # Generic person opening hook does not contain institution name: body start (paragraph 2) MUST announce it.
                    if len(body_parts) > 1 and (not mentions or mentions[0] != 1):
                        notes.append(f'第 1 段为通用片头钩子（不含机构名），第 2 段（正文开头）须直接自然说出机构口播名「{spoken_inst}」（不要带括号，也不要把括号内的地名插在机构名中间）。')
                        positions.add(1)
                    if mention_once and sum(spoken_characters(part).count(name) for part in body_parts) > 1:
                        notes.append('机构名称只说一次，保留第 2 段的首次介绍。')
                        positions.update(idx for idx in mentions if idx != 1)
                        if len(mentions) == 1 and mentions[0] == 1:
                            positions.add(1)
                else:
                    if req_open_name and not lock_open and (not mentions or mentions[0] != 0):
                        notes.append(f'开头第 1 段须直接说出机构口播名「{spoken_inst}」（不要带括号，也不要把括号内的地名插在机构名中间）。')
                        positions.add(0)
                    if mention_once and sum(spoken_characters(part).count(name) for part in body_parts) > 1:
                        notes.append('机构名称只说一次，保留开头的介绍。')
                        positions.update(index for index in mentions[1:])
                        if not lock_open and len(mentions) == 1 and mentions[0] == 0:
                            positions.add(0)
            if complete and parts and not lock_open:
                first_sent = re.split(r'[。！？!?]', parts[0], maxsplit=1)[0]
                first_sent_chars = len(spoken_characters(first_sent))
                if first_sent_chars > first_sent_limit:
                    min_cut = first_sent_chars - first_sent_limit + 4
                    safe_target = max(18, min(first_sent_limit - 8, 26))
                    move_note = '，请把多余亮点或细节顺移到第 2 段承接' if len(parts) > 2 else ''
                    notes.append(
                        f'开头第 1 句程序实数 {first_sent_chars} 字，超出 {first_sent_limit} 字上限'
                        f'（至少删减 {min_cut} 字，压到 {safe_target} 字以内；注意逗号不断句，最多 1 个逗号{move_note}）。'
                    )
                    positions.add(0)
                    if len(parts) > 2:
                        positions.add(1)
            sizes = paragraph_sizes(parts)
            total = sum(sizes)
            section = '指定段落' if complete else '正文'
            if issue := budget_issue(total, draft_budget, section=section):
                goal = (budget['minUnits'] + budget['maxUnits']) // 2
                notes.append(f'{issue} 全稿目标约 {goal} 字，{section}合计约{"补" if goal > total else "删"} {abs(goal-total)} 字。')
                middle = range(1, len(parts) - 1)
                count = len(middle) if abs(goal-total) > 28 else 2
                if complete and abs(total - goal) <= 24:
                    if not lock_open and total > goal and sizes[0] > max(40, draft_budget['sections']['hook'] + 14):
                        positions.add(0)
                    else:
                        positions.add(max(middle, key=sizes.__getitem__))
                else:
                    positions.update(sorted(middle, key=sizes.__getitem__,reverse=total > goal)[:count])
                    if complete and total > goal:
                        # Compress middle body paragraphs first; only pull opening paragraph when clearly bloated.
                        if not lock_open and sizes[0] > max(40, draft_budget['sections']['hook'] + 14):
                            positions.add(0)
                        if not bound_hook and sizes[-1] > draft_budget['sections']['cta']:
                            positions.add(len(sizes) - 1)
            for previous in prior:
                match = similarity_issue(parts[:-1], previous, context['institutionName'], limit=sim_limit)
                if match:
                    similarity, repeated = match
                    positions.update(repeated or range(1 if lock_open else 0, len(parts) - 1))
                    sections = '、'.join(str(i + 1) for i in repeated)
                    notes.append(f'正文和本批已有稿的相似度为 {similarity:.1f}%，达到 {sim_limit}%。'
                                 f'重新组织第 {sections or "已指定"} 段的句式和衔接，保持事实和顺序。')
            if adapt_opening and parts:
                if open_issue := cantonese_opening_adaptation_issue(parts[0], bound_opening, bound_dialect):
                    notes.append(open_issue)
                    positions.add(0)
            if adapt_hook and parts:
                if hook_issue := cantonese_hook_adaptation_issue(parts[-1], bound_hook, bound_dialect):
                    notes.append(hook_issue)
                    positions.add(len(parts) - 1)
            if lock_open and len(parts) > 1:
                positions.discard(0)
            if lock_close and len(parts) > 1:
                positions.discard(len(parts) - 1)
            return notes, sorted(positions)

        def generate(stage):
            parts = apply_bound_hook(self.editor.draft_narration(context, facts, preference, budget, index, feedback, **prompt_options))
            if log['firstReturn'] is None:
                issues, _ = issues_for(parts)
                log['firstReturn'] = {'paragraphs': list(parts), 'issues': issues, 'passed': False}
            record_attempt(stage, parts)
            return parts

        ready = next((attempt.get('paragraphs') for attempt in reversed(log.get('attempts', []))
                      if attempt.get('paragraphs') and not issues_for(attempt['paragraphs'])[0]), None) if complete else None
        first = log['firstReturn']['paragraphs'] if complete and len(log.get('attempts', [])) == 1 else None
        best_parts = None  # (score_tuple, list(parts), list(notes))
        budget_goal = (budget['minUnits'] + budget['maxUnits']) // 2

        def consider_best(parts_candidate, notes_candidate):
            nonlocal best_parts
            if not parts_candidate:
                return
            style_hard = narration_issues(parts_candidate, rules=rules, skip_banned_last=bool(bound_hook))
            total_u = sum(paragraph_sizes(parts_candidate))
            in_wide_window = (budget['minUnits'] - 30) <= total_u <= (budget['maxUnits'] + 30)
            score = (
                len(style_hard),
                0 if in_wide_window else 1,
                abs(total_u - budget_goal),
                len(notes_candidate),
            )
            if best_parts is None or score < best_parts[0]:
                best_parts = (score, list(parts_candidate), list(notes_candidate))

        def build_spoken_segments(parts_candidate):
            if not complete:
                return list(parts_candidate), list(range(len(parts_candidate)))
            spoken_out = []
            s2p = []
            hook_lines = [line.strip() for line in re.split(r'(?<=[。！？])', parts_candidate[0]) if line.strip()]
            for line in hook_lines or [parts_candidate[0]]:
                spoken_out.append(line)
                s2p.append(0)
            for p_idx, paragraph in enumerate(parts_candidate[1:-1], 1):
                for line in re.split(r'(?<=[。！？；])', paragraph):
                    if line.strip():
                        spoken_out.append(line.strip())
                        s2p.append(p_idx)
            spoken_out.append(parts_candidate[-1])
            s2p.append(len(parts_candidate) - 1)
            return spoken_out, s2p

        if draft_only:
            self.progress(f'正在写并核对第 {index + 1}/{task["count"]} 条独立口播')
        for generation in range(2):
            if generation == 0 and (ready or first):
                parts = apply_bound_hook(ready or first)
            else:
                try:
                    parts = generate('first_draft' if generation == 0 else 'regeneration')
                except (PlanError, ModelResponseError) as exc:
                    feedback = str(exc)
                    continue
            repairs = 4 if generation == 0 or complete else 0
            prev_total = None
            for repair in range(repairs + 1):
                notes, targets = issues_for(parts)
                consider_best(parts, notes)
                cur_total = sum(paragraph_sizes(parts))
                if notes and prev_total is not None:
                    if cur_total > draft_budget['maxUnits'] and cur_total >= prev_total - 8:
                        need_cut = cur_total - draft_budget['maxUnits'] + 15
                        core_facts_only, _ = partition_facts(facts)
                        omission = outline_omission_limit(task.get('narrationPolicy'), len(core_facts_only), rules)
                        notes.append(
                            f'注意：你上一轮几乎没有压缩字数（仅从 {prev_total} 字降到 {cur_total} 字），本次必须实质删减至少 {need_cut} 字！'
                            '请直接删去宣传理念套话、修饰语、可选要点池中的次要细节与冗长并列清单（同类空间或服务只留 1–2 个代表项），'
                            + (f'允许省去最多 {omission} 个普通核心项，' if omission else '')
                            + '务必把修改后的段落严格压到「替换段落字数.合计最多」以内。'
                        )
                    elif cur_total < draft_budget['minUnits'] and cur_total <= prev_total + 8:
                        need_add = draft_budget['minUnits'] - cur_total + 12
                        notes.append(
                            f'注意：你上一轮几乎没有补充字数（仅从 {prev_total} 字变到 {cur_total} 字），本次必须实质补充至少 {need_add} 字有原文依据的具体服务或空间细节。'
                        )
                prev_total = cur_total
                if not notes and complete and not log.get('polished') and hasattr(self.editor, 'polish_narration'):
                    log['polished'] = True
                    polished = apply_bound_hook(self.editor.polish_narration(
                        parts,
                        context,
                        draft_budget,
                        lock_first=bool(bound_opening and not adapt_opening),
                        lock_last=bool(bound_hook and not adapt_hook),
                        rules=rules,
                        dialect=bound_dialect,
                    ))
                    if polished != parts and not issues_for(polished)[0]:
                        parts = polished
                        record_attempt('plain_speech_polish', parts)
                if not notes and draft_only:
                    log['textReadyUnits'] = sum(paragraph_sizes(parts))
                    record_metrics('narration_draft_ready', extra={'draftOnly': True})
                    return
                if not notes:
                    candidate = None
                    sentence_to_para = list(range(len(parts)))
                    for _ in range(3):
                        try:
                            if 'media' not in context:
                                self.progress('口播字数已通过，正在观察素材和配镜头')
                                context['media'] = self.editor.media(folder or self.job, self.read((folder or self.job)/'inventory.json'))
                            spoken, sentence_to_para = build_spoken_segments(parts)
                            plan, angles = self.editor.plan(task,index,context,facts,[],feedback,
                                                            evidence=evidence,candidate=candidate,spoken=spoken,
                                                            opening_hook=bound_opening,
                                                            opening_subtitle=opening_subtitle,
                                                            prebaked_opening=opening_prebaked)
                            candidate = {'plan':plan,**angles}

                            def review(job):
                                def verify_copy(prepared):
                                    sealed = [row['text'] for row in self.read(prepared/'plan.json')['sentences']]
                                    if sealed and sealed[-1] != parts[-1]:
                                        parts[-1] = sealed[-1]
                                    errors, _ = issues_for(parts)
                                    if errors:
                                        raise PlanError('。'.join(errors))
                                try:
                                    review_context = context
                                    core_facts_only, _ = partition_facts(facts)
                                    if complete:
                                        review_context = {**context, 'preference': preference,
                                                          'outlineOmissionsAllowed': outline_omission_limit(
                                                              task.get('narrationPolicy'), len(core_facts_only), rules),
                                                          **({'boundClosingHook': bound_hook} if bound_hook else {})}
                                    elif bound_hook:
                                        review_context = {**context, 'boundClosingHook': bound_hook}
                                    self.review_candidate(job,review_context,core_facts_only,prepare=verify_copy)
                                    warn_notes = banned_word_warnings(parts, rules, skip_last=bool(bound_hook))
                                    if warn_notes:
                                        self.pipe.save_notices(job, 'content', warn_notes)
                                except EditorialFeedback as exc:
                                    warn_notes = banned_word_warnings(parts, rules, skip_last=bool(bound_hook))
                                    self.invoke('review-content',job=job,extra=['--note',str(exc)])
                                    self.pipe.save_notices(job,'content',[str(exc), *warn_notes])

                            accepted = validate(plan,review)
                            log['firstReturn']['passed'] = not generation and not repair and not log['firstReturn']['issues']
                            log['submittedUnits'] = script_units(accepted)
                            record_metrics('narration_plan_ready', extra={'bestEffort': False})
                            return accepted, angles
                        except (PlanError, StageError, ModelResponseError, NeedsInput) as exc:
                            feedback = self.app.redact(str(exc))[:1100]
                            if complete:
                                log.setdefault('planningIssues', []).append(feedback)
                                self.write(receipt, log)
                            if isinstance(exc, PlanError) and exc.candidate:
                                candidate = exc.candidate
                            notes, targets = issues_for(parts)
                            if notes:
                                break
                    if not notes:
                        flagged = sorted({sentence_to_para[int(n)] for n in re.findall(r'sentences\[(\d+)\]',feedback)
                                          if int(n) < len(sentence_to_para)})
                        if flagged:
                            notes, targets = [feedback], flagged
                        elif complete and ('口播缺少共同事实' in feedback or '口播缺少核心必讲事实' in feedback):
                            missing = set(re.findall(r'\bf\d+\b', feedback))
                            details = '；'.join(row['text'] for row in facts if row['id'] in missing)
                            notes = [feedback, '务必实际念到：' + details + '。可替换开业年份、规模或可选次要介绍。']
                            targets = list(range(len(parts) - 1))
                feedback = '。'.join(notes) or feedback
                if repair == repairs or not targets:
                    break
                self.progress(f'第 {index + 1} 条正在定点返修口播（{repair + 1}/{repairs}）')
                try:
                    parts = apply_bound_hook(self.editor.revise_narration(parts, targets, notes, context, facts, draft_budget, preference,
                                                                          **prompt_options))
                except (PlanError, ModelResponseError) as exc:
                    feedback = str(exc)
                    break
                log['repairs'] += 1
                record_attempt('local_repair', parts)
        if draft_only:
            log['draftIssue'] = feedback
            record_metrics('narration_draft_ready', extra={'draftOnly': True, 'draftIssue': feedback[:200]})
            return
        # Best-effort fallback: if we have a draft free of hard style errors (no brackets/report tone),
        # proceed to storyboard + validation with a preview review notice instead of halting.
        if best_parts is not None and best_parts[0][0] == 0 and best_parts[0][1] == 0:
            fallback_parts = best_parts[1]
            fallback_notes = best_parts[2] or [feedback]
            notice = '口播经多轮自动返修后，已择优采用最接近目标的合规稿件继续制作。待复核提醒：' + '；'.join(fallback_notes)[:500]
            try:
                if 'media' not in context:
                    context['media'] = self.editor.media(folder or self.job, self.read((folder or self.job)/'inventory.json'))
                spoken, _ = build_spoken_segments(fallback_parts)
                plan, angles = self.editor.plan(task, index, context, facts, [], '', evidence=evidence, spoken=spoken,
                                                opening_hook=bound_opening,
                                                opening_subtitle=opening_subtitle,
                                                prebaked_opening=opening_prebaked,
                                                allow_shot_fallback=True)

                def review_best_effort(job):
                    self.invoke('validate-plan', job=job)
                    try:
                        review_context = context
                        core_facts_only, _ = partition_facts(facts)
                        if complete:
                            review_context = {**context, 'preference': preference,
                                              'outlineOmissionsAllowed': outline_omission_limit(
                                                  task.get('narrationPolicy'), len(core_facts_only), rules),
                                              **({'boundClosingHook': bound_hook} if bound_hook else {})}
                        elif bound_hook:
                            review_context = {**context, 'boundClosingHook': bound_hook}
                        self.review_candidate(job, review_context, core_facts_only)
                    except (EditorialFeedback, PlanError) as exc:
                        self.invoke('review-content', job=job, extra=['--note', notice + ' ' + str(exc)[:300]])
                    warn_notes = banned_word_warnings(fallback_parts, rules, skip_last=bool(bound_hook))
                    self.pipe.save_notices(job, 'content', [notice, *warn_notes])

                accepted = validate(plan, review_best_effort)
                if isinstance(angles, dict):
                    angles['bestEffort'] = True
                log['bestEffort'] = True
                log['submittedUnits'] = script_units(accepted)
                record_metrics('narration_plan_ready', extra={'bestEffort': True})
                self.progress(f'第 {index + 1} 条已择优保留合规口播并附预览提醒，继续制作')
                return accepted, angles
            except Exception as exc:
                feedback = f'{feedback}（兜底组装失败：{self.app.redact(str(exc))[:300]}）'
        raise ValueError(f'第 {index + 1} 条口播经多轮自动修正仍未通过校验：{feedback}')

    def review_candidate(self, job, context, outline=(), *, prepare=None):
        self.invoke('validate-plan', job=job)
        if prepare:
            prepare(job)
        plan = self.read(job / 'plan.json')
        audit = self.read(job / 'content-audit.json', {})
        if self.editor.repair_numeric_references(plan, audit):
            self.write(job / 'plan.json', plan)
            self.invoke('validate-plan', job=job)
            plan = self.read(job / 'plan.json')
            audit = self.read(job / 'content-audit.json', {})
        try:
            note = self.editor.review_plan(context, plan, audit, outline=outline)
        except NeedsInput as exc:
            raise PlanError(str(exc)) from exc
        self.invoke('review-content', job=job, extra=['--note', note])
        self.pipe.save_notices(job, 'content', [])

    def prepare_video(self, task, answer):
        plan_path = self.job / 'plan.json'
        if (self.job / 'runtime.json').is_file() or (plan_path.is_file() and task.get('planningRequired')):
            return
        marker = self.job / 'independent-plan.json'
        if plan_path.is_file():
            if not marker.exists():
                return  # An earlier approved or manually authored plan.
            plan_hash = fingerprint(plan_path)
            if plan_hash in (self.read(marker, {}).get('validated'), self.read(self.job / 'pipeline.json', {}).get('plan')):
                return
        is_revision = task.get('kind') == 'revision' and not task.get('revisionFromArchive')
        folder = self.app.data / 'queue-workers' / self.item / 'revision-input' if is_revision else self.job
        self.inventory(task, folder)
        complete = task.get('narrationPolicy') == COMPLETE_NARRATION_POLICY and not is_revision
        if complete:
            answer = {'reply': answer.get('reply')}
        self.progress('素材已就绪，正在整理机构原文并提炼要点' if complete else '素材已就绪，正在观察实拍素材', phase=1)
        context = self.editor.context(task, folder, answer, observe=not complete)
        evidence = source_evidence(context['sources'])
        if complete:
            outline_path = self.job / 'narration-outline.json'
            identity = digest(context)
            outline = self.read(outline_path, {})
            if outline.get('input') != identity:
                self.progress('正在逐段核对全文必讲要点', phase=1)
                outline = {'input': identity, 'facts': self.editor.complete_outline(context, evidence)}
                self.write(outline_path, outline)
            facts = outline['facts']
        else:
            self.progress('正在结合实拍与原文确定共同提纲', phase=1)
            facts = self.editor.batch_outline(context, evidence)
        if is_revision:
            self.progress('正在根据修改意见重写文案与分镜', phase=1)
            plan, _ = self.editor.plan(task, self.row['index'], context, facts, [], evidence=evidence)
            revised = folder.parent / 'revised-plan.json'
            self.write(revised, plan)
            self.invoke('revise', cli_args=['revise', task['baseJob'], '--out', self.job, '--plan', revised])
            self.app.planning.append_facts(task, self.job)
            self.invoke('validate-plan')
            return

        def validate(plan, review):
            self.write(marker, {'generated': True})
            self.write(plan_path, plan)
            review(self.job)
            return self.read(plan_path)
        self.progress('必讲要点已核对，正在撰写口播文案', phase=1)
        self.draft_with_feedback(task, self.row['index'], context, facts, evidence, validate)
        self.write(marker, {'validated': fingerprint(plan_path)})

    def _auto_repair_visual_blocking(self, gate_name, blocking_issues):
        """Attempt up to 1 deterministic visual repair (downgrade mismatched place labels / swap broken shots)
        and rewind downstream build-to-render steps so the video still finishes cleanly."""
        repair_path = self.job / 'visual-repair.json'
        state = self.read(repair_path, {})
        if int(state.get('attempts') or 0) >= 1:
            return False
        plan_path = self.job / 'plan.json'
        if not plan_path.is_file():
            return False
        plan = self.read(plan_path, {})
        sentences = plan.get('sentences') or []
        shots_list = self.read(self.job / 'shot-list.json', [])
        inv_files = self.read(self.job / 'inventory.json', {}).get('files') or []
        media_rev = self.read(self.job / 'independent-media-review.json', {})
        from media_normalize import (
            CHAPTER_BODY_ALLOWED,
            CHAPTER_HOOK_LABEL,
            classify_media_semantics,
            compute_scene_groups,
            infer_sentence_scene_types,
            is_off_domain_chapter_label,
            is_specific_place_label,
            normalize_chapter_label,
            safe_context_label,
        )

        # Find affected sentence indices from blocking timestamps or shot metadata.
        affected_indices = set()
        for issue in blocking_issues:
            t = issue.get('time')
            if isinstance(t, (int, float)) and shots_list:
                matched = next(
                    (sh for sh in shots_list if float(sh.get('start', 0)) - 0.15 <= t <= float(sh.get('end', 0)) + 0.15),
                    None,
                )
                if matched and isinstance(matched.get('sentenceIndex'), int):
                    affected_indices.add(matched['sentenceIndex'])
        has_label_issue = any(
            (b.get('category') == 'wrong_scene_label') or re.search(r'角标|标签|场景|户外|室内|不符', str(b.get('reason') or ''))
            for b in blocking_issues
        )
        has_media_issue = any(
            b.get('category') in ('black_frame', 'broken_image', 'severe_occlusion')
            or re.search(r'黑屏|破图|裂图|空白|变形', str(b.get('reason') or ''))
            for b in blocking_issues
        )
        if has_label_issue and not affected_indices:
            for idx, sent in enumerate(sentences):
                cur_lb = str(sent.get('label') or '').strip()
                kind = str(sent.get('kind') or ('hook' if idx == 0 else 'fact')).strip().lower()
                if (
                    is_specific_place_label(cur_lb)
                    or is_off_domain_chapter_label(cur_lb)
                    or (kind == 'cta' and cur_lb)
                    or (kind == 'hook' and cur_lb != CHAPTER_HOOK_LABEL)
                    or (kind == 'fact' and cur_lb not in CHAPTER_BODY_ALLOWED)
                ):
                    affected_indices.add(idx)
        if not affected_indices:
            return False

        # Build scene-grouped replacement pool with global usage counts and semantic types.
        visual_candidates = []
        for row in inv_files:
            if row.get('kind') not in ('video', 'image'):
                continue
            rev = media_rev.get(row.get('sha256', ''), {}) if isinstance(media_rev, dict) else {}
            desc = rev.get('description', '')
            sem = classify_media_semantics(
                desc,
                row.get('path', ''),
                scene_type=rev.get('sceneType'),
                generic_safe=rev.get('genericSafe') if isinstance(rev.get('genericSafe'), bool) else None,
            )
            visual_candidates.append({
                'path': row['path'],
                'name': Path(row['path']).name,
                'kind': row['kind'],
                'duration': float(row.get('duration') or 0),
                'description': desc,
                'sceneType': sem['sceneType'],
                'genericSafe': sem['genericSafe'],
                'lowRes': bool(row.get('lowRes') or rev.get('lowRes')),
            })
        scene_groups = compute_scene_groups(visual_candidates)
        used_counts = {}
        for sent in sentences:
            for sh in (sent.get('shots') or []):
                if isinstance(sh, dict) and isinstance(sh.get('path'), str):
                    used_counts[sh['path']] = used_counts.get(sh['path'], 0) + 1
        sentence_durations = {}
        for sh in (shots_list or []):
            si = sh.get('sentenceIndex')
            if isinstance(si, int):
                du = float(sh.get('duration') or (float(sh.get('end', 0)) - float(sh.get('start', 0))))
                if du > 0:
                    sentence_durations[si] = sentence_durations.get(si, 0.0) + du

        changed = False
        repaired_notes = []
        for idx in sorted(affected_indices):
            if not (0 <= idx < len(sentences)):
                continue
            sent = sentences[idx]
            cur_label = str(sent.get('label') or '').strip()
            if has_label_issue:
                sent_kind = str(sent.get('kind') or ('hook' if idx == 0 else 'fact')).strip().lower()
                new_label = normalize_chapter_label(
                    cur_label,
                    kind=sent_kind,
                    index=idx,
                    total=len(sentences),
                    sentence_text=sent.get('text', ''),
                )
                if new_label != cur_label:
                    sent['label'] = new_label
                    changed = True
                    repaired_notes.append(f'第 {idx + 1} 句角标「{cur_label}」调整为「{new_label or "无"}」')
            if (has_media_issue or has_label_issue) and 0 < idx < len(sentences) - 1 and visual_candidates:
                cur_paths = {sh.get('path') for sh in (sent.get('shots') or []) if isinstance(sh, dict)}
                prev_shots = sentences[idx - 1].get('shots') or []
                next_shots = sentences[idx + 1].get('shots') or []
                prev_group = scene_groups.get(prev_shots[-1].get('path')) if prev_shots and isinstance(prev_shots[-1], dict) else None
                next_group = scene_groups.get(next_shots[0].get('path')) if next_shots and isinstance(next_shots[0], dict) else None
                avoid_groups = {g for g in (prev_group, next_group) if g}
                sentence_scenes = infer_sentence_scene_types(sent.get('text', ''))
                target_sec = sentence_durations.get(idx) or max(2.5, len(re.findall(r'[\u4e00-\u9fffA-Za-z0-9]', str(sent.get('text', '')))) / 3.4)
                min_shots = max(1, min(4, int((target_sec + 3.99) // 4.0)))

                def _cand_rank(c):
                    st = c['sceneType']
                    gid = scene_groups.get(c['path'])
                    in_cur = 1 if c['path'] in cur_paths else 0
                    same_neighbor = 1 if (gid and gid in avoid_groups) else 0
                    if sentence_scenes and st in sentence_scenes:
                        topic_fit = 0
                        scene_rank = sentence_scenes.index(st)
                    else:
                        topic_fit = 1
                        scene_rank = 10
                    safe_ok = 0 if (topic_fit == 0 or c['genericSafe']) else 1
                    low_res = 1 if c['lowRes'] else 0
                    return (
                        in_cur,
                        same_neighbor,
                        topic_fit,
                        scene_rank,
                        safe_ok,
                        low_res,
                        used_counts.get(c['path'], 0),
                        0 if c['kind'] == 'video' else 1,
                        -c['duration'],
                    )

                ranked = sorted(visual_candidates, key=_cand_rank)
                picked = []
                picked_paths = set()
                picked_groups = set()
                covered = 0.0
                for allow_fallback_safe in (False, True):
                    for c in ranked:
                        if covered >= target_sec and len(picked) >= min_shots:
                            break
                        if len(picked) >= 4:
                            break
                        if c['path'] in cur_paths or c['path'] in picked_paths:
                            continue
                        topic_match = bool(sentence_scenes and c['sceneType'] in sentence_scenes)
                        if not allow_fallback_safe and not (topic_match or c['genericSafe']):
                            continue
                        if not has_media_issue and not (topic_match or c['genericSafe']):
                            continue
                        gid = scene_groups.get(c['path'])
                        if gid and gid in picked_groups:
                            continue
                        if not picked and gid and gid == prev_group:
                            continue
                        picked.append(c)
                        picked_paths.add(c['path'])
                        if gid:
                            picked_groups.add(gid)
                        covered += (c['duration'] if c['kind'] == 'video' and c['duration'] > 0 else 4.5)
                    if covered >= target_sec and len(picked) >= min_shots:
                        break
                if picked:
                    # Keep the tail shot's scene group distinct from next sentence's opening shot if possible.
                    if len(picked) > 1 and next_group and scene_groups.get(picked[-1]['path']) == next_group:
                        swap_idx = next((i for i in range(len(picked) - 1) if scene_groups.get(picked[i]['path']) != next_group), None)
                        if swap_idx is not None and (swap_idx > 0 or scene_groups.get(picked[-1]['path']) != prev_group):
                            picked[swap_idx], picked[-1] = picked[-1], picked[swap_idx]
                    sent['shots'] = [
                        {
                            'path': c['path'],
                            'sourceStart': 0,
                            'weight': 1,
                            'match': 'context',
                            'description': '视觉复核自动返修替换为院区主题/安全背景镜头',
                        }
                        for c in picked
                    ]
                    for c in picked:
                        used_counts[c['path']] = used_counts.get(c['path'], 0) + 1
                    changed = True
                    repaired_notes.append(f'第 {idx + 1} 句已自动替换 {len(picked)} 个不同场景背景镜头')

        if not changed:
            return False

        orig_plan_text = plan_path.read_text(encoding='utf-8')
        self.write(plan_path, plan)
        try:
            self.invoke('validate-plan')
        except Exception:
            plan_path.write_text(orig_plan_text, encoding='utf-8')
            return False

        # Rewind only build-onward steps in pipeline journal (audio/avatars/cutouts/cover/carve stay intact).
        journal_path = self.job / 'pipeline.json'
        journal = self.read(journal_path, {})
        keep_before = {
            'validate-plan', 'setup', 'content-review', 'preflight',
            'voice', 'avatars', 'provider-review', 'cutouts', 'cover', 'carve',
        }
        journal['steps'] = [s for s in journal.get('steps', []) if s in keep_before]
        journal['plan'] = fingerprint(plan_path)
        journal.pop('waiting', None)
        self.write(journal_path, journal)
        for stale in ('layout-review.json', 'verification.json', 'check.json', 'speculative-render.json'):
            (self.job / stale).unlink(missing_ok=True)
        self.write(repair_path, {
            'attempts': int(state.get('attempts') or 0) + 1,
            'gate': gate_name,
            'issues': blocking_issues,
            'actions': repaired_notes,
            'at': time.time(),
        })
        summary = '；'.join(repaired_notes)[:300]
        self.progress(f'视觉复核发现硬缺陷，已自动返修（1/1）并重渲染：{summary}')
        self.app.event(self.row['taskId'], f"第 {self.row['index'] + 1} 条视觉复核自动返修（1/1）：{summary}", 'warning')
        return True

    def review(self, gate, answer):
        name = gate.removesuffix('-review')
        self.progress('正在审核' + {'content': '文案和分镜', 'provider': '数字人原片',
                                     'layout': '封面和排版', 'final': '成片检查帧'}[name])
        if name == 'content':
            self.pipe.review(self.item, self.lease, name, self.editor.content_review(self.job, answer))
            return
        runtime_dialect = str(self.read(self.job / 'runtime.json', {}).get('settings', {}).get('voice', {}).get('dialect') or '').strip()
        if not runtime_dialect:
            try:
                runtime_dialect = self.voice_dialect_for(self.app.task(self.row['taskId']), self.row['index'])
            except Exception:
                runtime_dialect = ''
        dialect_vision_note = ''
        if runtime_dialect:
            from voice_dialects import vision_review_dialect_guidance
            dialect_vision_note = vision_review_dialect_guidance(runtime_dialect)
        if name == 'provider':
            frames = []
            for avatar in self.read(self.job / 'avatars.json'):
                source = self.read(self.job / 'assets' / ('avatar-' + avatar['id']) / 'generation-source.json')
                frames.extend(source['visualReviewFrames'])
            instructions = (
                '审核数字人原片抽帧的嘴部、脸、手、构图、水印和明显变形。'
                '单帧闭眼可以是说话时的自然眨眼，单凭这一帧不可判为异常。'
                '持续闭眼、动作是否僵硬和口型是否同步需要连续画面判断。'
                '仅根据静态帧中实际可见的显著缺陷判定失败。'
            )
        elif name == 'layout':
            layout_dir = self.job / 'qc-layout'
            frames = sorted([*layout_dir.glob('frame-*.jpg'), *layout_dir.glob('frame-*.png')])
            try:
                from production import resolve_vlm_review_mode, select_smart_review_frames
                cfg_settings = self.read(self.job / 'runtime.json', {}).get('settings', {})
                if resolve_vlm_review_mode(cfg_settings) == 'smart' and len(frames) > 14:
                    frames = [Path(p) for p in select_smart_review_frames(self.job, frames, limit=14)]
            except Exception:
                pass
            instructions = '查看实际封面、正文、字幕与分镜。检查文字是否裁切、遮挡、可读，画面与角标是否协调无明显错配。' + dialect_vision_note
        else:
            vdoc = self.read(self.job / 'verification.json')
            cov = vdoc.get('reviewCoverage') or {}
            if cov.get('mode') == 'smart' and cov.get('smartReviewFrames'):
                frames = list(cov['smartReviewFrames'])
            else:
                frames = list(vdoc['renderedReviewFrames'])
            instructions = '核查所有实际成片帧，包括封面首帧、正文次帧、切镜、角标与字幕。发现黑屏、破图、错人、错挂具体场所角标或严重裁切遮挡应记为 blocking。' + dialect_vision_note
        review_ctx = {**answer, 'voiceDialect': runtime_dialect} if (runtime_dialect and isinstance(answer, dict)) else answer
        spec_thread = None
        spec_state = {'fp': None, 'ok': False}
        if (
            name == 'layout'
            and not getattr(self.pipe, 'invoke_override', None)
            and hasattr(self.pipe, 'render_input_fingerprint')
            and os.environ.get('MONTAGE_DISABLE_SPECULATIVE_RENDER') != '1'
            and (self.job / 'index.html').is_file()
        ):
            spec_state['fp'] = self.pipe.render_input_fingerprint(self.job)

            def _run_speculative_render():
                try:
                    rc, _ = self.pipe.invoke(self.row, self.lease, 'render', job=self.job, lock_suffix='spec-render')
                    if rc == 0 and (self.job / 'renders/final.mp4').is_file():
                        spec_state['ok'] = True
                except Exception:
                    spec_state['ok'] = False

            spec_thread = threading.Thread(
                target=_run_speculative_render,
                name=f"spec-render-{self.row['id'][:8]}",
                daemon=True,
            )
            spec_thread.start()

        findings = []
        blocking = []
        last_exc = None
        evidence = note = None
        try:
            for attempt in range(3):
                findings.clear()
                blocking.clear()
                try:
                    evidence, note = self.editor.review_frames(self.job, frames, instructions, review_ctx, findings=findings, blocking=blocking)
                    last_exc = None
                    break
                except (OSError, ValueError, ModelResponseError) as exc:
                    last_exc = exc
                    self.checkpoint()
                    if attempt < 2:
                        wait_s = min(3 * (attempt + 1), self.time_budget(10))
                        self.progress(f'视觉复核服务临时不可用，正在重试（{attempt + 1}/2）')
                        time.sleep(wait_s)
        finally:
            if spec_thread is not None:
                spec_thread.join(timeout=300)

        def _finalize_speculative(*, adopt: bool) -> None:
            if spec_thread is None:
                return
            out_mp4 = self.job / 'renders/final.mp4'
            spec_marker = self.job / 'speculative-render.json'
            if adopt and spec_state.get('ok') and out_mp4.is_file() and spec_state.get('fp') == self.pipe.render_input_fingerprint(self.job):
                self.write(spec_marker, {
                    'inputFingerprint': spec_state['fp'],
                    'outputSha256': fingerprint(out_mp4),
                    'at': time.time(),
                })
            else:
                spec_marker.unlink(missing_ok=True)

        if last_exc is not None:
            _finalize_speculative(adopt=True)
            # Exhausted retries: fall back so the video still finishes, with explicit manual-check flagging (never silent pass).
            self.pipe.visual_advice(self.item, self.lease, name, findings,
                                    unavailable=self.app.redact(str(last_exc))[:600])
            return
        repaired_before = int(self.read(self.job / 'visual-repair.json', {}).get('attempts') or 0) > 0
        if blocking and name in ('layout', 'final') and not repaired_before:
            _finalize_speculative(adopt=False)
            if self._auto_repair_visual_blocking(name, blocking):
                return
            repaired_before = False
        _finalize_speculative(adopt=True)
        if blocking:
            summary = '；'.join(b.get('reason', '') for b in blocking[:3])[:300]
            self.app.event(
                self.row['taskId'],
                f"第 {self.row['index'] + 1} 条{name}视觉复核检测到待核查缺陷，已兜底产出并标记待人工复核：{summary}",
                'warning',
            )
        self.pipe.review(self.item, self.lease, name, note, evidence, findings=findings, blocking=blocking, repair_attempted=repaired_before)
