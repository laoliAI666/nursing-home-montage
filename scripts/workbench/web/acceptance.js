'use strict';
// Catalog management, live production progress panel, credential reveal & product deletion.
// Manual task acceptance has been removed: completed videos immediately become final deliverables
// and their intermediate engineering files are purged automatically.

Object.assign(statusLabels, { queued: '排队中', completed: '已完成', partial: '部分完成' });

function storageText(bytes) {
  return bytes >= 1024 ** 3
    ? (bytes / 1024 ** 3).toFixed(2) + ' GB'
    : bytes >= 1024 ** 2
      ? (bytes / 1024 ** 2).toFixed(1) + ' MB'
      : Math.max(0, Math.round(bytes / 1024)) + ' KB';
}
function cleanupSpinner() {
  return '<svg class="cleanup-spinner" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/></svg>';
}
// No-op stub so any legacy template reference renders cleanly with no acceptance button.
function acceptanceButton() {
  return '';
}

const taskCurrentBeforeAcceptance = taskCurrent;
taskCurrent = function (t) {
  if (!['completed', 'partial'].includes(t.status)) return taskCurrentBeforeAcceptance(t);
  const removed = Object.values(t.productDeletions || {}).includes('deleted') && !t.results.some(r => r.video || r.deletionPending);
  const released = Number(t.releasedBytes || 0);
  const title = removed ? '这批成品已删除' : t.status === 'partial' ? '本批已结束，完成的成品已入库' : '制作完成，成品已自动入库';
  const message = removed
    ? '制作记录仍可查看。'
    : '视频、封面和发布文案已自动归档至成品库，可直接弹窗播放、下载或发布。' +
      (released > 0 ? '已自动清理中间文件释放 ' + storageText(released) + ' 空间。' : '');
  return `<div class="current-step"><span>${icon('check')}</span><div><h2>${title}</h2><p>${message}</p></div></div>`;
};

const taskBeforeAcceptance = renderTask;
renderTask = function () {
  taskBeforeAcceptance();
};

// Shared catalog management and honest production feedback.
let managementState = { entries: [] }, managementEndpoint = '', managementAvailable = false;
const managementKey = x => [x.kind, x.parent || '', x.id].join('/');
async function manageRequest(action, data) {
  const bases = managementEndpoint ? [managementEndpoint] : [''];
  let last;
  for (const base of bases) {
    try {
      const r = await fetch(base + '/api/manage/' + action, {
        credentials: 'include',
        signal: AbortSignal.timeout(4000),
        method: data === undefined ? 'GET' : 'POST',
        headers: data === undefined ? {} : { 'Content-Type': 'application/json' },
        body: data === undefined ? undefined : JSON.stringify(data),
      });
      const v = await r.json();
      if (!r.ok) {
        const err = new Error(v.error || '管理服务暂不可用');
        err.status = r.status;
        err.code = v.code || '';
        throw err;
      }
      managementEndpoint = base;
      managementAvailable = true;
      return v;
    } catch (e) {
      last = e;
    }
  }
  throw last;
}
const apiBeforeManagement = api;
api = async function (path, data, options) {
  const value = await apiBeforeManagement(path, data, options);
  if (data === undefined && path === '/api/state') {
    try {
      managementState = await manageRequest('state');
    } catch {
      managementAvailable = false;
    }
    for (const item of value.queue.items) {
      const activity = managementState.activity?.[item.id];
      if (activity && item.status === 'running' && activity.phase >= item.phase) {
        Object.assign(item, { phase: activity.phase, activityMessage: activity.message, activityUpdated: activity.updated, source: activity.source });
      }
    }
    for (const task of value.tasks) {
      if (!task.queueItems?.length) continue;
      task.queueItems = task.queueItems.map(x => value.queue.items.find(q => q.id === x.id) || x);
      if (task.planning) task.planning = value.queue.items.find(q => q.id === task.planning.id) || task.planning;
      task.progress = batchProgress(task);
      const active = task.queueItems.find(x => x.status === 'running');
      if (active?.source) {
        task.phase = active.phase;
        task.updated = Math.max(task.updated, active.activityUpdated || 0);
      }
    }
    if (value.queue.items.some(x => x.status === 'running' && !x.settled) && value.config.agent.state !== 'connected') {
      value.config.agent.uncertain = true;
    }
    document.documentElement.dataset.lastSync = String(Date.now());
  }
  return value;
};
let managementSelection = new Map(), managementRoute = '', liveSignature = '';
const liveVisibilityObserver = new IntersectionObserver(entries => entries.forEach(e => e.target.classList.toggle('live-offscreen', !e.isIntersecting)));
document.addEventListener('visibilitychange', () => document.documentElement.classList.toggle('workbench-hidden', document.hidden));
function managementObjects() {
  const objects = [];
  const add = (el, kind, id, parent = '', name = '') => {
    if (id) objects.push({ el, kind, id: String(id), parent, name });
  };
  main.querySelectorAll('.task-table .task-row').forEach(el => add(el, 'task', el.querySelector('.task-title')?.hash.split('/')[1], '', el.querySelector('.task-title')?.textContent));
  main.querySelectorAll('.institution-card').forEach(el => add(el, 'institution', el.querySelector('.institution-photo')?.hash.split('/')[1], '', el.querySelector('h2')?.textContent));
  main.querySelectorAll('.person-card').forEach(el => add(el, 'person', el.querySelector('[data-action="edit-person"]')?.dataset.id, '', el.querySelector('h2')?.textContent));
  main.querySelectorAll('.music-row').forEach(el => add(el, 'music', el.querySelector('[data-action="rename-music-track"]')?.dataset.id, '', el.querySelector('h2')?.textContent));
  main.querySelectorAll('.asset-card').forEach(el => {
    const p = el.querySelector('.asset-photo')?.hash.split('/');
    if (p) add(el, 'asset', p[2], p[1], el.querySelector('.asset-name')?.textContent);
  });
  return objects;
}
function deleteControl(item) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'text-button manage-delete';
  b.textContent = '删除';
  b.setAttribute('aria-label', '删除' + item.name);
  b.onclick = () => openDelete([item], b);
  return b;
}
function enhanceManagement() {
  if (!state) return;
  if (managementRoute !== location.hash) {
    managementSelection.clear();
    managementRoute = location.hash;
  }
  const items = managementObjects().filter(item => !window.canDeleteKind || window.canDeleteKind(item.kind));
  for (const item of items) {
    if (item.el.querySelector('.manage-selection')) continue;
    const label = document.createElement('label');
    label.className = 'manage-selection';
    const c = document.createElement('input');
    c.type = 'checkbox';
    c.setAttribute('aria-label', '选择' + item.name);
    c.checked = managementSelection.has(managementKey(item));
    c.onchange = () => {
      if (c.checked) managementSelection.set(managementKey(item), item);
      else managementSelection.delete(managementKey(item));
      updateSelectionBar();
    };
    label.append(c);
    const text = document.createElement('span');
    text.textContent = '选择';
    label.append(text);
    if (item.kind === 'task') {
      item.el.querySelector('.task-info').prepend(label);
      item.el.querySelector('.task-row-actions').append(deleteControl(item));
    } else {
      const bar = document.createElement('div');
      bar.className = 'manage-item-bar';
      bar.append(label, deleteControl(item));
      item.el.prepend(bar);
    }
  }
  let toolbar = main.querySelector('.management-toolbar');
  if (!toolbar && items.length && main.querySelector('.page-heading,.detail-top')) {
    toolbar = document.createElement('div');
    toolbar.className = 'management-toolbar';
    toolbar.innerHTML = '<label class="manage-selection"><input type="checkbox" aria-label="全选当前列表"><span>全选当前列表</span></label><span class="management-count">已选 0 项</span><button type="button" class="danger-button" data-manage-bulk disabled>删除所选</button>';
    (main.querySelector('#tasks-global-dashboard') || main.querySelector('#project-overview-area') || main.querySelector('.page-heading,.detail-top')).after(toolbar);
    toolbar.querySelector('input').onchange = e => {
      managementSelection.clear();
      for (const x of managementObjects().filter(i => !window.canDeleteKind || window.canDeleteKind(i.kind))) {
        const selected = e.target.checked;
        x.el.querySelector('.manage-selection input').checked = selected;
        if (selected) managementSelection.set(managementKey(x), x);
      }
      updateSelectionBar();
    };
    toolbar.querySelector('[data-manage-bulk]').onclick = e => openDelete([...managementSelection.values()], e.currentTarget);
  }
  if (toolbar && !items.length) {
    toolbar.remove();
    toolbar = null;
  }
  if (toolbar && route === 'task' && !items.length) {
    toolbar.classList.add('management-toolbar-compact');
    const target = main.querySelector('.detail-top>div:last-child');
    if (target && toolbar.parentElement !== target) target.append(toolbar);
  }
  if (toolbar) {
    toolbar.querySelector('label').hidden = !items.length;
    toolbar.querySelector('.management-count').hidden = !items.length;
    toolbar.querySelector('[data-manage-bulk]').hidden = !items.length;
    updateSelectionBar();
  }
  if (route === 'task' && (!window.canDeleteKind || window.canDeleteKind('task')) && !main.querySelector('.detail-top .manage-delete')) {
    const t = state.tasks.find(x => x.id === selectedTask);
    if (t) main.querySelector('.detail-top>div:last-child')?.append(deleteControl({ kind: 'task', id: t.id, parent: '', name: t.title }));
  }
  if (route === 'institution' && (!window.canDeleteKind || window.canDeleteKind('institution')) && !main.querySelector('.page-heading .manage-delete')) {
    const id = location.hash.split('/')[1];
    const inst = state.institutions.find(x => x.id === id);
    if (inst) main.querySelector('.page-heading')?.append(deleteControl({ kind: 'institution', id, parent: '', name: inst.name }));
  }
  main.querySelectorAll('.work-card').forEach(card => {
    if (card.querySelector('[data-task-id="reference"]') && !card.querySelector('.manage-reference-note')) {
      const note = document.createElement('p');
      note.className = 'subtle manage-reference-note';
      note.textContent = '已认可样片受保护';
      card.append(note);
    }
  });
  renderLiveProgress();
  paintTaskDeletions();
}
function updateSelectionBar() {
  const bar = main.querySelector('.management-toolbar');
  if (!bar) return;
  const n = managementSelection.size, items = managementObjects();
  const count = bar.querySelector('.management-count'), text = '已选 ' + n + ' 项';
  if (count.textContent !== text) count.textContent = text;
  bar.querySelector('[data-manage-bulk]').disabled = !n;
  const all = bar.querySelector('input');
  all.checked = !!items.length && items.every(x => managementSelection.has(managementKey(x)));
  all.indeterminate = n > 0 && !all.checked;
}
function managementDialog(title, opener) {
  const d = document.createElement('dialog');
  d.className = 'acceptance-dialog management-dialog';
  d.setAttribute('aria-label', title);
  d.innerHTML = '<div class="acceptance-dialog-body"><h2>' + E(title) + '</h2><div class="management-dialog-content">正在读取…</div></div>';
  document.body.append(d);
  d.addEventListener('close', () => {
    d.remove();
    opener?.focus();
  });
  d.showModal();
  return d;
}
async function openDelete(items, opener) {
  if (!items.length) return;
  const d = managementDialog('确认删除 ' + items.length + ' 项内容', opener), body = d.querySelector('.management-dialog-content');
  try {
    const first = items[0];
    if (items.some(x => x.kind !== first.kind || x.parent !== first.parent)) throw new Error('请在同一列表中选择要删除的内容');
    const preview = await manageRequest('preview', { kind: first.kind, parent: first.parent, ids: items.map(x => x.id) });
    body.innerHTML =
      '<p class="acceptance-note">' +
      E(preview.notice) +
      '</p><ul class="management-preview">' +
      preview.items.map(x => '<li><strong>' + E(x.name) + '</strong>' + (x.blocked ? '<p class="inline-error">' + E(x.blocked) + '</p>' : '') + '</li>').join('') +
      '</ul><p class="inline-error" role="alert"></p><div class="acceptance-actions"><button class="secondary" data-close>取消</button><button class="danger-button" data-confirm ' +
      (preview.canDelete ? '' : 'disabled') +
      '>删除并清理</button></div>';
    body.querySelector('[data-close]').onclick = () => d.close();
    body.querySelector('[data-close]').focus();
    body.querySelector('[data-confirm]').onclick = async e => {
      await busy(e.currentTarget, async () => {
        try {
          managementState = await manageRequest('delete', { token: preview.token });
          managementSelection.clear();
          institutionCache.clear();
          await refresh(false);
          d.close();
          if (route === 'task' && !state.tasks.some(t => t.id === selectedTask)) setRoute('tasks');
          else if (route === 'institution' && !findInstitution(location.hash.split('/')[1])) setRoute('library');
          else render();
          notify(first.kind === 'task' ? '已提交后台清理，成品会保留在成品库' : '已删除所选资料');
        } catch (err) {
          body.querySelector('[role=alert]').textContent = err.message;
        }
      });
    };
  } catch (err) {
    body.innerHTML = '<p class="inline-error">' + E(err.message) + '</p><button class="secondary">关闭</button>';
    body.querySelector('button').onclick = () => d.close();
  }
}
let diagnosticOpen = false;
function timeSince(value) {
  if (!value) return '尚无记录';
  const seconds = Math.max(0, Math.floor(Date.now() / 1000 - value));
  return seconds < 60 ? seconds + ' 秒前' : Math.floor(seconds / 60) + ' 分钟前';
}
function productionDiagnosticHtml(current) {
  const d = managementState.diagnostics?.[current?.id] || {}, pending = ['awaiting_coordinator', 'awaiting_agent'].includes(d.recoveryState) || current?.recoveryRequested;
  return `<details class="production-diagnostics" ${diagnosticOpen ? 'open' : ''}><summary>状态诊断与进度说明</summary><dl><div><dt>Agent 最近回传</dt><dd data-age-at="${d.reportedAt || ''}">${timeSince(d.reportedAt)}</dd></div><div><dt>本地工程最近更新</dt><dd data-age-at="${d.lastArtifactAt || current?.activityUpdated || ''}">${timeSince(d.lastArtifactAt || current?.activityUpdated)}</dd></div><div><dt>进度依据</dt><dd>${E(current?.source || 'Agent 阶段回传')}</dd></div><div><dt>执行状态</dt><dd>${current && !current.settled ? '当前执行锁仍被持有，尚未收到制作结束确认' : '当前没有未回收的执行者'}</dd></div></dl>${pending ? `<p class="production-recovery-note">${E(d.recoveryMessage || '上次核查请求仍待 Agent 处理，不代表当前制作已暂停。')}</p>` : d.recoveryResult ? '<p class="subtle">' + E(d.recoveryResult) + '</p>' : ''}<p class="production-help">进度按已确认阶段估算，不代表剩余时间。页面可连接、Agent 已回传和本地产物有更新是不同信号；仅凭旧心跳不能判定断连。</p>${current && !current.settled ? `<details class="production-advanced"><summary>异常执行处理</summary><p>请求主 Agent 核查执行者。主对话等待子任务期间，核查可能暂未领取；不会自行终止、重做或释放当前执行锁。</p><button class="secondary" data-action="queue-recover" data-id="${current.id}" ${pending ? 'disabled' : ''}>${pending ? '核查请求待处理' : '请求 Agent 核查执行者'}</button></details>` : ''}</details>`;
}
function computeBatchDashboard(t) {
  const rows = t.queueItems || [];
  const total = rows.length || Number(t.count) || 0;
  const completedRows = rows.filter(x => x.status === 'completed');
  const completed = rows.length ? completedRows.length : Number(t.completedCount || 0);
  const runningRows = rows.filter(x => ['assigned', 'running', 'stopping'].includes(x.status) || (!x.settled && !['completed', 'cancelled'].includes(x.status)));
  const queuedCount = rows.filter(x => x.status === 'queued').length;
  const failedCount = rows.filter(x => ['failed', 'interrupted', 'needs_input', 'timed_out', 'billing_hold'].includes(x.status)).length;
  const cancelledCount = rows.filter(x => x.status === 'cancelled' && x.settled).length;
  const pending = Math.max(0, total - completed - cancelledCount);
  const isTerminal = ['completed', 'partial', 'cancelled', 'timed_out'].includes(t.status) || (rows.length > 0 && pending === 0);
  const isActive = ['running', 'stopping'].includes(t.status) || runningRows.length > 0 || (t.planning && ['assigned', 'running', 'stopping'].includes(t.planning.status));
  const isPaused = !isActive && !isTerminal && failedCount > 0;
  const nowSec = Date.now() / 1000;

  // Batch start & elapsed time (wall-clock from start)
  const startedAt = Number(t.batchStartedAt || 0) || null;
  const finishedAt = Number(t.batchFinishedAt || 0) || null;
  let batchElapsed = 0;
  let batchLiveStart = 0;
  if (startedAt) {
    if (isTerminal && finishedAt && finishedAt >= startedAt) {
      batchElapsed = finishedAt - startedAt;
    } else if (isActive) {
      batchElapsed = Math.max(0, nowSec - startedAt);
      batchLiveStart = startedAt;
    } else if (t.updated && Number(t.updated) >= startedAt) {
      batchElapsed = Number(t.updated) - startedAt;
    }
  }

  // Average build duration across completed videos
  const completedDurs = completedRows
    .map(x => batchItemTiming(x, (t.results || []).find(item => item.index === x.index)).currentElapsed)
    .filter(sec => Number.isFinite(sec) && sec > 0);
  let avgPerVideo = completedDurs.length
    ? completedDurs.reduce((a, b) => a + b, 0) / completedDurs.length
    : 0;
  if (avgPerVideo <= 0 && completed > 0 && batchElapsed > 0) {
    avgPerVideo = batchElapsed / completed;
  }

  // Remaining ETA estimation: prefer server history-calibrated, step-aware ETA
  // so first videos have an immediate estimate and subsequent videos aren't skewed by slot waits.
  let etaText = '—';
  let etaSub = '';
  let etaLiveBase = 0;
  let etaLiveAt = 0;
  const serverEta = t.eta && typeof t.eta === 'object' ? t.eta : null;
  if (isTerminal || pending === 0) {
    etaText = completed === total && total > 0 ? '已完成' : '已结束';
    etaSub = avgPerVideo > 0 ? `均条 ${formatElapsedDuration(avgPerVideo)}` : (total > 0 ? '全部处理完毕' : '');
  } else if (isPaused) {
    etaText = '已暂停';
    etaSub = `${failedCount} 条需处理`;
  } else if (serverEta && serverEta.state === 'running' && Number(serverEta.etaSeconds) > 0) {
    const etaSec = Math.max(15, Math.round(Number(serverEta.etaSeconds)));
    etaText = '约 ' + formatElapsedDuration(etaSec);
    etaSub = serverEta.sub || (serverEta.avgVideoSeconds ? `历史均条 ${formatElapsedDuration(serverEta.avgVideoSeconds)}` : '');
    etaLiveBase = etaSec;
    etaLiveAt = nowSec;
  } else if (serverEta && serverEta.state === 'queued') {
    etaText = serverEta.text || '待开始';
    etaSub = serverEta.sub || '排队中';
  } else if (!startedAt && !isActive) {
    etaText = '待开始';
    etaSub = '排队中';
  } else if (isActive) {
    const histBase = state.taskDashboard?.baseline;
    const baseVideo = Number(histBase?.avgVideoSeconds) || avgPerVideo || 420;
    const subVideo = Number(histBase?.subsequentVideoSeconds) || baseVideo;
    const paceSec = Number(histBase?.parallelPaceSeconds) || Math.round(baseVideo * 0.7);
    const phaseFloors = [0.02, 0.07, 0.28, 0.62, 0.85, 0.96, 1.0];
    const runningRems = runningRows.map(x => {
      const msg = String(x.message || '');
      const unitBase = (Number(x.index) || 0) > 0 ? subVideo : baseVideo;
      let prog = phaseFloors[Math.max(0, Math.min(6, Number(x.phase) || 0))] ?? 0.1;
      if (msg.includes('等待数字人并发槽位')) prog = 0.18;
      else if (msg.includes('avatars')) prog = 0.34;
      else if (msg.includes('cutouts')) prog = 0.60;
      else if (msg.includes('render')) prog = 0.84;
      return Math.max(15, unitBase * (1 - prog));
    });
    const waitingCount = Math.max(0, pending - runningRows.length);
    const activeTail = runningRems.length ? Math.max(...runningRems) : baseVideo;
    const earliestFree = runningRems.length ? Math.min(...runningRems) : 0;
    const totalLeft = waitingCount > 0 ? Math.max(activeTail, earliestFree + waitingCount * paceSec) : activeTail;
    const etaSec = Math.max(15, Math.round(totalLeft));
    etaText = '约 ' + formatElapsedDuration(etaSec);
    etaSub = histBase?.videoSampleCount
      ? `近 ${histBase.videoSampleCount} 条均条 ${formatElapsedDuration(baseVideo)}`
      : `参考均条 ${formatElapsedDuration(baseVideo)}`;
    etaLiveBase = etaSec;
    etaLiveAt = nowSec;
  } else {
    etaText = '估算中';
    etaSub = '等待历史基线';
  }

  const uniquePeople = new Set(rows.map(x => x.personName).filter(Boolean));
  const totalSub = uniquePeople.size > 1
    ? `${uniquePeople.size} 位数字人`
    : (t.personName || (total ? '单人出镜' : ''));
  const completionRate = total > 0 ? Math.round((completed / total) * 100) : 0;
  const completedSub = total > 0 ? `完成率 ${completionRate}%` : '';
  const pendingParts = [];
  if (runningRows.length) pendingParts.push(`${runningRows.length} 制作中`);
  if (queuedCount) pendingParts.push(`${queuedCount} 排队`);
  if (failedCount) pendingParts.push(`${failedCount} 异常`);
  if (cancelledCount) pendingParts.push(`${cancelledCount} 已取消`);
  const pendingSub = pendingParts.length ? pendingParts.join(' · ') : (pending === 0 ? '无剩余任务' : '等待执行');

  const elapsedText = startedAt
    ? formatElapsedDuration(batchElapsed)
    : (t.status === 'draft' ? '未开始' : '等待开始');
  const startFmt = startedAt ? formatBatchTimestamp(startedAt) : null;
  const elapsedSub = isTerminal && startFmt
    ? `始于 ${startFmt.text}`
    : (startFmt ? `始于 ${startFmt.text}` : '尚未开始');

  return {
    total, completed, pending, runningCount: runningRows.length, queuedCount, failedCount, cancelledCount,
    isTerminal, isActive, isPaused,
    totalSub, completedSub, pendingSub,
    elapsedText, elapsedSub, batchLiveStart,
    etaText, etaSub, etaLiveBase, etaLiveAt,
  };
}
function renderLiveProgress() {
  if (route !== 'task') {
    liveSignature = '';
    delete main.dataset.productionUnified;
    return;
  }
  const t = state.tasks.find(x => x.id === selectedTask);
  if (!t) return;
  const rows = t.queueItems || [], planning = t.planning, current = (planning?.id === t.activeItemId ? planning : null) || rows.find(x => x.id === t.activeItemId) || rows.find(x => !x.settled || ['assigned', 'running', 'stopping'].includes(x.status)) || rows.find(x => x.position === 1) || rows.find(x => x.status === 'queued') || rows.find(x => x.position) || rows.find(x => !['completed', 'cancelled'].includes(x.status));
  const running = t.status === 'running' || ['assigned', 'running', 'stopping'].includes(current?.status), queued = t.status === 'queued' || current?.status === 'queued', percent = Math.max(0, Math.min(100, Number(t.progress) || 0)), d = managementState.diagnostics?.[current?.id];
  const key = JSON.stringify([t.id, t.status, percent, t.phase, t.message, t.batchStartedAt, t.batchFinishedAt, t.eta, rows, planning, t.results, d, diagnosticOpen, state.config.agent, state.queue?.headId]);
  let panel = main.querySelector('#live-production');
  if (panel && liveSignature === key) return;
  liveSignature = key;
  main.dataset.productionUnified = 'true';
  const stageArea = $('#task-stages');
  const controlsEl = $('#task-controls');
  const existingBatch = main.querySelector('.batch-items');
  stageArea?.remove();
  controlsEl?.remove();
  existingBatch?.remove();
  if (!panel) {
    panel = document.createElement('section');
    panel.id = 'live-production';
    panel.className = 'production-live panel';
    panel.setAttribute('aria-label', '本批制作');
    const anchor = main.querySelector('.task-institution-context') || main.querySelector('.detail-top');
    anchor?.after(panel);
    liveVisibilityObserver.disconnect();
    liveVisibilityObserver.observe(panel);
  }
  const dash = computeBatchDashboard(t);
  let statusLine = '';
  if (dash.isTerminal && dash.completed === dash.total && dash.total > 0) {
    statusLine = `全部 ${dash.total} 条视频已完成，成品已自动入库`;
  } else if (dash.runningCount > 1) {
    statusLine = `${dash.runningCount} 条视频并行制作中 · 已完成 ${dash.completed}/${dash.total} 条`;
  } else if (current && current.kind === 'planning' && running) {
    statusLine = '正在整理本批素材与策划分镜';
  } else if (current && running) {
    statusLine = `正在制作第 ${current.index + 1} 条（${current.personName || '数字人'}）· ${queueDisplayMessage(current)}`;
  } else if (dash.failedCount > 0) {
    statusLine = `${dash.failedCount} 条制作异常，可在下方列表重试`;
  } else if (queued) {
    statusLine = '已加入队列，等待按顺序开始制作';
  } else {
    statusLine = current ? queueDisplayMessage(current) : (t.message || '');
  }
  const showDiagnostics = Boolean(
    diagnosticOpen
    || current?.recoveryRequested
    || (current && !current.settled && !running)
  );
  const elapsedAttr = dash.batchLiveStart > 0 ? ` data-batch-elapsed-start="${dash.batchLiveStart.toFixed(2)}"` : '';
  const etaAttr = dash.etaLiveBase > 0 ? ` data-batch-eta-base="${dash.etaLiveBase}" data-batch-eta-at="${dash.etaLiveAt.toFixed(2)}"` : '';
  const kpiHtml = `<div class="task-kpi-grid" role="region" aria-label="本批制作大盘">
    <div class="task-kpi-card">
      <span class="task-kpi-label">视频总数</span>
      <div class="task-kpi-value"><strong>${dash.total}</strong><small>条</small></div>
      <span class="task-kpi-sub">${E(dash.totalSub)}</span>
    </div>
    <div class="task-kpi-card is-done">
      <span class="task-kpi-label">已完成</span>
      <div class="task-kpi-value"><strong>${dash.completed}</strong><small>条</small></div>
      <span class="task-kpi-sub">${E(dash.completedSub)}</span>
    </div>
    <div class="task-kpi-card${dash.failedCount > 0 ? ' is-warn' : dash.runningCount > 0 ? ' is-active' : ''}">
      <span class="task-kpi-label">待完成</span>
      <div class="task-kpi-value"><strong>${dash.pending}</strong><small>条</small></div>
      <span class="task-kpi-sub">${E(dash.pendingSub)}</span>
    </div>
    <div class="task-kpi-card">
      <span class="task-kpi-label">${dash.isTerminal ? '总耗时' : '已执行时长'}</span>
      <div class="task-kpi-value"><strong class="is-time"${elapsedAttr}>${E(dash.elapsedText)}</strong></div>
      <span class="task-kpi-sub">${E(dash.elapsedSub)}</span>
    </div>
    <div class="task-kpi-card">
      <span class="task-kpi-label">预计剩余</span>
      <div class="task-kpi-value"><strong class="is-time"${etaAttr}>${E(dash.etaText)}</strong></div>
      <span class="task-kpi-sub">${E(dash.etaSub)}</span>
    </div>
  </div>`;

  panel.innerHTML = `<div class="production-live-heading">
      <div>
        <h2>本批制作</h2>
        <div class="production-state">${running ? '<svg class="live-spinner" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a9 9 0 1 1-9 9"/></svg>' : icon(dash.failedCount > 0 ? 'alert' : queued ? 'clapper' : 'check')}<p class="production-message" role="status">${E(statusLine)}</p></div>
      </div>
      <div class="production-live-tools">
        <div class="production-percent"><strong>${percent}<small>%</small></strong><span>总进度</span></div>
        <button class="text-button" data-action="inspect-progress">刷新状态</button>
      </div>
    </div>
    <div class="production-progress" role="progressbar" aria-label="本批制作进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span style="transform:scaleX(${percent / 100})"></span></div>
    ${kpiHtml}
    <div class="production-controls-slot"></div>
    ${connectionHelp(current)}
    <div class="production-stage-slot"></div>
    <div class="production-video-slot"></div>
    ${showDiagnostics ? productionDiagnosticHtml(current) : ''}`;

  const controlsSlot = panel.querySelector('.production-controls-slot');
  if (controlsEl) {
    controlsEl.innerHTML = taskControls(t);
    if (controlsEl.innerHTML.trim()) {
      controlsSlot.append(controlsEl);
    }
  }
  if (stageArea) {
    stageArea.hidden = false;
    panel.querySelector('.production-stage-slot').append(stageArea);
    stageArea.dataset.livePhase = t.phase + ':' + t.status;
    stageArea.innerHTML = stages(t.phase, running || queued);
  }
  if (t.queueItems?.length) {
    const scratch = document.createElement('div');
    scratch.innerHTML = batchItems(t);
    const freshBatch = scratch.firstElementChild;
    if (freshBatch) {
      freshBatch.classList.remove('panel');
      panel.querySelector('.production-video-slot').append(freshBatch);
    }
  } else if (existingBatch) {
    panel.querySelector('.production-video-slot').append(existingBatch);
    existingBatch.classList.remove('panel');
  }
  const details = panel.querySelector('.production-diagnostics');
  if (details) {
    details.addEventListener('toggle', () => {
      diagnosticOpen = details.open;
    });
  }
  updateLiveClock();
}
document.addEventListener('click', async e => {
  const button = e.target.closest('[data-action="inspect-progress"]');
  if (!button) return;
  await busy(button, async () => {
    try {
      await refresh(false);
      if (route === 'task') {
        liveSignature = '';
        renderLiveProgress();
        notify('状态已刷新');
      } else if (route === 'tasks') {
        diagnosticOpen = true;
        renderTasks();
        notify('已读取当前记录，未向制作 Agent 发送操作');
      }
    } catch (err) {
      notify(err.message, true);
    }
  });
});
function updateLiveClock() {
  const nowSec = Date.now() / 1000;
  main.querySelectorAll('[data-age-at]').forEach(el => {
    const value = timeSince(Number(el.dataset.ageAt));
    if (el.textContent !== value) el.textContent = value;
  });
  main.querySelectorAll('[data-batch-elapsed-start]').forEach(el => {
    const start = Number(el.dataset.batchElapsedStart);
    if (!Number.isFinite(start) || start <= 0) return;
    const value = formatElapsedDuration(Math.max(0, nowSec - start));
    if (el.textContent !== value) el.textContent = value;
  });
  main.querySelectorAll('[data-batch-eta-base]').forEach(el => {
    const base = Number(el.dataset.batchEtaBase);
    const at = Number(el.dataset.batchEtaAt);
    if (!Number.isFinite(base) || !Number.isFinite(at)) return;
    const rem = Math.max(15, Math.round(base - Math.max(0, nowSec - at)));
    const value = '约 ' + formatElapsedDuration(rem);
    if (el.textContent !== value) el.textContent = value;
  });
  main.querySelectorAll('[data-live-elapsed-since]').forEach(el => {
    const base = Number(el.dataset.liveElapsedBase) || 0;
    const since = Number(el.dataset.liveElapsedSince);
    if (!Number.isFinite(since) || since <= 0) return;
    const value = formatElapsedDuration(base + Math.max(0, nowSec - since));
    if (el.textContent !== value) el.textContent = value;
  });
  const age = main.querySelector('.live-age'), sync = main.querySelector('.live-sync');
  if (age) {
    const seconds = Math.max(0, Math.floor(nowSec - Number(age.dataset.updated)));
    const value = '状态更新于 ' + (seconds < 60 ? seconds + ' 秒前' : Math.floor(seconds / 60) + ' 分钟前') + (seconds > 180 && main.querySelector('.live-spinner') ? ' · 等待新的阶段回传' : '');
    if (age.textContent !== value) age.textContent = value;
  }
  if (sync) {
    const last = Number(document.documentElement.dataset.lastSync) || 0, value = Date.now() - last < 12000 ? '页面同步正常' : '页面连接待恢复';
    if (sync.textContent !== value) sync.textContent = value;
  }
}
const refreshBeforeLive = refresh;
let refreshChain = Promise.resolve();
refresh=function(paint=true,force=false){const next=refreshChain.then(()=>refreshBeforeLive(paint,force)).then(()=>{if(paint)enhanceManagement();});refreshChain=next.catch(()=>{});return next;};
new MutationObserver(() => enhanceManagement()).observe(main, { childList: true, subtree: true });
setInterval(() => {
  if (!document.hidden) updateLiveClock();
}, 1000);

// Saved credentials are fetched only on an explicit reveal click.
const revealedCredentials = new Map();
function setCredentialButton(button, label, show) {
  button.setAttribute('aria-pressed', String(show));
  button.setAttribute('aria-label', (show ? '隐藏' : '显示') + label);
}
function hideStoredCredential(button) {
  const record = revealedCredentials.get(button);
  if (!record) return;
  clearTimeout(record.timer);
  record.display.value = '';
  record.display.remove();
  record.input.hidden = false;
  setCredentialButton(button, record.label, false);
  revealedCredentials.delete(button);
}
function hideAllStoredCredentials() {
  for (const button of revealedCredentials.keys()) hideStoredCredential(button);
}
function credentialRequest(input) {
  const payload = { field: input.name };
  if (input.name === 'model_key') {
    payload.provider = input.form.elements.model_provider.value;
    if (payload.provider === 'custom') payload.baseUrl = input.form.elements.model_base_url.value;
  }
  return payload;
}
async function toggleCredentialVisibility(button) {
  if (revealedCredentials.has(button)) {
    hideStoredCredential(button);
    return;
  }
  const input = button.parentElement.querySelector('input[name]');
  if (!input) return;
  const label = input.closest('.form-group')?.querySelector('label')?.textContent || input.name;
  if (input.value) {
    const show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    setCredentialButton(button, label, show);
    return;
  }
  if (!input.closest('.form-group').querySelector('.saved-mark')) {
    notify('请先填写这项凭据');
    return;
  }
  if (window.currentUser && !window.currentUser.isSuperAdmin) {
    notify('仅超级管理员可查看已保存的 API 密钥明文。', true);
    return;
  }
  const payload = credentialRequest(input);
  await busy(button, async () => {
    try {
      if (window.promptSuperAdminReauth && Date.now() > (window._reauthVerifiedUntil || 0) && !(window.currentUser?.reauthRemainingSeconds > 5)) {
        const verified = await window.promptSuperAdminReauth(button);
        if (!verified) return;
      }
      let result;
      try {
        result = await manageRequest('credential', payload);
      } catch (err) {
        if (err.code === 'reauth_required' && window.promptSuperAdminReauth) {
          window._reauthVerifiedUntil = 0;
          const verified = await window.promptSuperAdminReauth(button);
          if (!verified) return;
          result = await manageRequest('credential', payload);
        } else {
          throw err;
        }
      }
      if (!input.isConnected || route !== 'settings' || document.hidden || input.value || JSON.stringify(payload) !== JSON.stringify(credentialRequest(input))) return;
      const display = document.createElement('input');
      display.className = 'input credential-readonly';
      display.type = 'text';
      display.readOnly = true;
      display.autocomplete = 'off';
      display.spellcheck = false;
      display.setAttribute('aria-label', '已保存的' + label + '（只读）');
      display.value = result.value;
      input.hidden = true;
      input.after(display);
      setCredentialButton(button, label, true);
      revealedCredentials.set(button, { input, display, label, timer: setTimeout(() => hideStoredCredential(button), 30000) });
    } catch (err) {
      notify(err.message, true);
    }
  });
}
window.addEventListener('hashchange', hideAllStoredCredentials);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) hideAllStoredCredentials();
});
const settingsBeforeCredentialReveal = renderSettings;
renderSettings = function () {
  hideAllStoredCredentials();
  return settingsBeforeCredentialReveal();
};

function archivedCards(institution = '') {
  return (state.archives || [])
    .filter(t => !institution || t.institutionId === institution)
    .flatMap(t =>
      t.results.map(r => {
        const meta = {
          taskId: t.id,
          index: r.index,
          version: r.version,
          title: r.title,
          institutionName: t.institutionName || '未关联机构',
          personName: r.personName || t.personName || '',
          video: r.video,
          videoPreview: r.videoPreview || '',
          cover: r.cover,
          coverThumb: r.coverThumb || '',
          package: r.package,
        };
        const inlineTrigger = workPlayerTriggerAttrs(meta, 'play-work-inline');
        const modalTrigger = workPlayerTriggerAttrs(meta, 'play-work');
        const coverDisplay = r.coverThumb || r.cover;
        return `<article class="work-card"><div class="work-art"><button type="button" class="work-art-trigger" ${inlineTrigger} aria-label="播放${E(r.title)}"><img src="${E(coverDisplay)}" alt="${E(r.title)}封面" loading="lazy"><span class="play-button">${icon('play')}</span></button></div><h2><button type="button" class="work-title-trigger" ${modalTrigger}>${E(r.title)}</button></h2><p>${E(t.institutionName || '未关联机构')} · ${E(r.personName || t.personName || '')}</p><div class="work-card-actions">${editActions(t.id, r.index)}<a href="${E(r.package)}" class="primary" download>${icon('download')} 下载发布包</a>${deleteProductButton(t, r)}</div></article>`;
      })
    )
    .join('');
}

function deleteProductButton(task, product) {
  if (window.hasPerm && !window.hasPerm('works.delete')) return '';
  return `<button type="button" class="danger-button work-delete" data-action="delete-product" data-id="${task.id}" data-index="${product.index}" data-title="${E(product.title)}">${product.deletionPending ? '重试删除' : '删除成品'}</button>`;
}

document.addEventListener('click', e => {
  const button = e.target.closest('[data-action="delete-product"]');
  if (!button) return;
  const { id, index, title } = button.dataset;
  const dialog = managementDialog('永久删除成品', button);
  const body = dialog.querySelector('.management-dialog-content');
  body.innerHTML = `<p><strong>${E(title)}</strong></p><p class="acceptance-note">这条视频的成片、封面、发布文案和发布包都将永久删除，无法恢复。</p><p class="inline-error" role="alert"></p><div class="acceptance-actions"><button type="button" class="secondary" data-close>取消</button><button type="button" class="danger-button" data-confirm>永久删除</button></div>`;
  const cancel = body.querySelector('[data-close]'), confirm = body.querySelector('[data-confirm]');
  dialog.addEventListener('cancel', event => {
    if (confirm.disabled) event.preventDefault();
  });
  cancel.onclick = () => dialog.close();
  cancel.focus();
  confirm.onclick = () =>
    busy(confirm, async () => {
      body.querySelector('[role=alert]').textContent = '';
      cancel.disabled = true;
      try {
        await api(`/api/products/${id}/${index}/delete`, { confirm: true });
      } catch (err) {
        body.querySelector('[role=alert]').textContent = err.message;
        cancel.disabled = false;
        return;
      }
      dialog.close();
      try {
        await refresh(false, true);
        institutionCache.clear();
        render();
      } catch {
        notify('成品已删除，列表将自动更新');
        return;
      }
      notify('成品已永久删除');
    });
});

function paintTaskDeletions() {
  if (route === 'task' && !state.tasks.some(t => t.id === selectedTask)) {
    setRoute('tasks');
    return;
  }
  const rows = managementState.deletions || [];
  let panel = main.querySelector('#task-deletion-status');
  const shown = route === 'tasks' ? rows : route === 'task' ? rows.filter(r => r.taskId === selectedTask) : [];
  if (!shown.length) {
    panel?.remove();
    return;
  }
  if (!panel) {
    panel = document.createElement('section');
    panel.id = 'task-deletion-status';
    panel.className = 'panel deletion-status';
    panel.setAttribute('aria-label', '任务数据清理');
    main.querySelector('.page-heading,.detail-top')?.after(panel);
  }
  const key = JSON.stringify(shown);
  if (panel.dataset.state !== key) {
    panel.dataset.state = key;
    panel.innerHTML = shown
      .map(
        row =>
          `<div class="acceptance-entry" role="status"><strong>${row.status === 'failed' ? '清理尚未完成' : cleanupSpinner() + '正在清理任务数据'} · ${E(row.title)}</strong><p class="${row.status === 'failed' ? 'inline-error' : 'form-help'}">${E(row.error || '所有成品都会保留。清理完成后，任务会从列表移除，作品仍可在成品库查看。')}</p>${row.status === 'failed' ? `<button class="secondary" data-action="retry-task-deletion" data-id="${row.taskId}">重试清理</button>` : ''}</div>`
      )
      .join('');
  }
  main.querySelectorAll('.task-row').forEach(el => {
    const id = el.querySelector('.task-title')?.hash.split('/')[1], row = rows.find(r => r.taskId === id), button = el.querySelector('.manage-delete');
    if (row && button && row.status !== 'failed') {
      button.disabled = true;
      if (button.textContent !== '清理中') button.textContent = '清理中';
    }
  });
}
document.addEventListener('click', e => {
  const b = e.target.closest('[data-action="retry-task-deletion"]');
  if (!b) return;
  busy(b, async () => {
    try {
      managementState = await manageRequest('retry-delete', { id: b.dataset.id });
      await refresh(false);
      render();
      notify('已重新提交后台清理，成品保留');
    } catch (err) {
      notify(err.message, true);
    }
  });
});

window.bootWorkbench = init;
