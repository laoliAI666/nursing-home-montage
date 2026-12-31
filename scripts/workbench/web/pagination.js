'use strict';
// SQLite-backed backend pagination + digital-human filtering for Tasks (#tasks), Works (#works) and Publish (#publish).

const pagerState = {
  tasks: { page: 1, pageSize: 20, status: 'all', institutionId: '', personId: '', q: '', data: null, seq: 0 },
  works: {
    page: 1,
    pageSize: 20,
    publishStatus: 'all',
    institutionId: '',
    personId: '',
    q: '',
    viewMode: (typeof localStorage !== 'undefined' && localStorage.getItem('montage_works_view') === 'list') ? 'list' : 'grid',
    data: null,
    seq: 0,
  },
  publish: { page: 1, pageSize: 15, status: 'all', platform: '', personId: '', q: '', data: null, seq: 0 },
};

const PAGE_SIZE_OPTIONS = {
  tasks: [20, 50, 100],
  works: [20, 40, 60, 100],
  publish: [15, 30, 50, 100],
};

let searchDebounceTimers = {};

function debounceRun(key, fn, delay = 220) {
  clearTimeout(searchDebounceTimers[key]);
  searchDebounceTimers[key] = setTimeout(fn, delay);
}

function personFilterOptions(selectedId = '') {
  const people = state?.config?.people || [];
  return `<option value="">全部数字人</option>${people.map(p =>
    `<option value="${E(p.id)}" ${selectedId === p.id ? 'selected' : ''}>${E(p.name)}</option>`
  ).join('')}`;
}

function buildPageNumbers(page, totalPages) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, i) => i + 1);
  const pages = [1];
  const left = Math.max(2, page - 1);
  const right = Math.min(totalPages - 1, page + 1);
  if (left > 2) pages.push('…');
  for (let i = left; i <= right; i++) pages.push(i);
  if (right < totalPages - 1) pages.push('…');
  pages.push(totalPages);
  return pages;
}

function paginationBarHtml(kind, data) {
  if (!data) return '';
  const { total = 0, page = 1, pageSize = 20, totalPages = 1 } = data;
  if (total === 0) return '';
  const unit = kind === 'publish' ? '批' : '条';
  const matchHint = kind === 'publish' && data.filtered && data.matchedItems != null
    ? `（命中 <strong>${data.matchedItems}</strong> 条子项）`
    : '';
  const sizes = PAGE_SIZE_OPTIONS[kind] || [20, 50, 100];
  const nums = buildPageNumbers(page, totalPages);
  return `<nav class="pagination-bar" aria-label="分页导航" data-pager-kind="${kind}">
    <span class="pagination-meta">共 <strong>${total}</strong> ${unit}${matchHint} · 第 <strong>${page}</strong> / ${totalPages} 页</span>
    <div class="pagination-controls">
      <button type="button" class="secondary pagination-btn" data-pager-go="${kind}" data-page="${page - 1}" ${page <= 1 ? 'disabled' : ''}>上一页</button>
      ${nums.map(n => n === '…'
        ? '<span class="pagination-ellipsis" aria-hidden="true">…</span>'
        : `<button type="button" class="pagination-num ${n === page ? 'is-current' : ''}" data-pager-go="${kind}" data-page="${n}" ${n === page ? 'aria-current="page"' : ''}>${n}</button>`
      ).join('')}
      <button type="button" class="secondary pagination-btn" data-pager-go="${kind}" data-page="${page + 1}" ${page >= totalPages ? 'disabled' : ''}>下一页</button>
    </div>
    <label class="pagination-size">
      <span>每页</span>
      <select class="input" data-compact data-search="false" data-pager-size="${kind}" aria-label="每页显示条数">
        ${sizes.map(s => `<option value="${s}" ${Number(pageSize) === s ? 'selected' : ''}>${s} ${unit}</option>`).join('')}
      </select>
    </label>
  </nav>`;
}

function syncNavCountsFromStore() {
  const c = state?.counts;
  if (!c) return;
  const taskEl = $('#task-count');
  if (taskEl && c.activeTasks != null) taskEl.textContent = String(c.activeTasks);
  const worksEl = $('#works-count');
  if (worksEl && c.totalWorks != null) {
    const refs = (state?.institutions || []).filter(x => x.reference).length;
    worksEl.textContent = String(Number(c.totalWorks) + refs);
  }
  const pubEl = $('#publish-count');
  if (pubEl && c.activePublish != null) pubEl.textContent = String(c.activePublish);
}

// =========================================================================
// 1. Tasks Page (#tasks) — Paginated via GET /api/tasks + Global Dashboard
// =========================================================================
let tasksDashboardSignature = '';

function machineBarLevel(pct, warnAt, critAt, forceCrit = false) {
  if (forceCrit) return 'is-critical';
  if (pct == null || !Number.isFinite(Number(pct))) return '';
  const v = Number(pct);
  if (v >= critAt) return 'is-critical';
  if (v >= warnAt) return 'is-warn';
  return 'is-normal';
}

function renderMachineLoadStrip(machine) {
  if (!machine || typeof machine !== 'object') return '';
  const cpu = machine.cpu || {};
  const mem = machine.memory || {};
  const disk = machine.disk || {};
  const level = machine.level || 'normal';
  const statusText = machine.statusText || '运行平稳';

  const cpuPct = cpu.percent != null ? Math.max(0, Math.min(100, Number(cpu.percent))) : null;
  const cpuVal = cpuPct != null ? `${Math.round(cpuPct)}%` : '—';
  const cpuMeta = cpu.cores ? `${cpu.cores} 核` : '';
  const cpuCls = machineBarLevel(cpuPct, 75, 90);

  const memPct = mem.percent != null ? Math.max(0, Math.min(100, Number(mem.percent))) : null;
  const memVal = memPct != null ? `${Math.round(memPct)}%` : '—';
  const memMeta = (mem.usedGb != null && mem.totalGb != null) ? `${mem.usedGb} / ${mem.totalGb} GB` : '';
  const memCls = machineBarLevel(memPct, 80, 90);

  const diskPct = disk.usedPercent != null ? Math.max(0, Math.min(100, Number(disk.usedPercent))) : null;
  const diskVal = disk.freeGb != null ? `剩 ${Number(disk.freeGb).toFixed(1)} GB` : '—';
  const diskMeta = diskPct != null ? `已用 ${Math.round(diskPct)}%` : '';
  const diskCls = machineBarLevel(diskPct, 85, 95, Boolean(disk.lowDisk));

  const itemHtml = (label, value, meta, pct, cls, extraTitle = '') => `
    <div class="machine-metric ${cls}"${extraTitle ? ` title="${E(extraTitle)}"` : ''}>
      <div class="machine-metric-top">
        <span class="machine-metric-label">${E(label)}</span>
        <strong class="machine-metric-value">${E(value)}</strong>
        ${meta ? `<span class="machine-metric-meta">${E(meta)}</span>` : ''}
      </div>
      <div class="machine-metric-bar" aria-hidden="true"><span style="transform:scaleX(${pct != null ? (pct / 100).toFixed(3) : 0})"></span></div>
    </div>`;

  return `<div class="machine-load-strip is-${E(level)}" role="region" aria-label="机器负载">
    <div class="machine-load-head">
      <span class="machine-load-dot" aria-hidden="true"></span>
      <span class="machine-load-title">机器负载</span>
      <span class="machine-load-state">${E(statusText)}</span>
    </div>
    <div class="machine-load-metrics">
      ${itemHtml('CPU', cpuVal, cpuMeta, cpuPct, cpuCls)}
      ${itemHtml('内存', memVal, memMeta, memPct, memCls)}
      ${itemHtml('磁盘', diskVal, diskMeta, diskPct, diskCls, disk.warning || '')}
    </div>
  </div>`;
}

function tasksGlobalDashboardHtml(dash) {
  if (!dash || typeof dash !== 'object') {
    return `<div class="production-live-heading">
      <div>
        <h2>制作总览</h2>
        <div class="production-state"><p class="production-message">正在读取全局制作进度与机器状态…</p></div>
      </div>
    </div>`;
  }
  const percent = Math.max(0, Math.min(100, Number(dash.activeProgressPercent) || 0));
  const runningTasks = Number(dash.runningTasks) || 0;
  const planningTasks = Number(dash.planningTasks) || 0;
  const queuedTasks = Number(dash.queuedTasks) || 0;
  const attentionTasks = Number(dash.attentionTasks) || 0;
  const activeTasks = Number(dash.activeTasks) || 0;
  const runningVideos = Number(dash.runningVideos) || 0;
  const queuedVideos = Number(dash.queuedVideos) || 0;
  const attentionVideos = Number(dash.attentionVideos) || 0;
  const activeCompletedVideos = Number(dash.activeCompletedVideos) || 0;
  const activeTotalVideos = Number(dash.activeTotalVideos) || 0;
  const activeCompletionRate = Number(dash.activeCompletionRate) || 0;

  let runningSub = '当前无制作中任务';
  if (runningTasks > 0) {
    const parts = [];
    if (runningVideos > 0) parts.push(`${runningVideos} 条视频制作中`);
    if (planningTasks > 0) parts.push(`${planningTasks} 个策划中`);
    runningSub = parts.length ? parts.join(' · ') : '任务执行中';
  }
  const queuedSub = queuedTasks > 0
    ? `共 ${queuedVideos} 条视频排队中`
    : '当前无排队任务';
  const completedValueHtml = activeTasks > 0
    ? `<strong>${activeCompletedVideos}</strong><small>/ ${activeTotalVideos} 条</small>`
    : `<strong>0</strong><small>条</small>`;
  const completedSub = activeTasks > 0
    ? `在途共 ${activeTasks} 个任务 · 完成率 ${activeCompletionRate}%`
    : '当前无在途批次';
  const attentionSub = attentionTasks > 0
    ? `共 ${attentionVideos} 条视频需处理`
    : '运行正常';

  const etaSec = Number(dash.etaSeconds);
  const etaLiveAttr = (dash.hasActive && Number.isFinite(etaSec) && etaSec > 0)
    ? ` data-batch-eta-base="${Math.round(etaSec)}" data-batch-eta-at="${(Date.now() / 1000).toFixed(2)}"`
    : '';
  const stateIcon = runningTasks > 0
    ? '<svg class="live-spinner" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a9 9 0 1 1-9 9"/></svg>'
    : icon(attentionTasks > 0 ? 'alert' : queuedTasks > 0 ? 'clapper' : 'check');

  return `<div class="production-live-heading">
      <div>
        <h2>制作总览</h2>
        <div class="production-state">${stateIcon}<p class="production-message" role="status">${E(dash.statusLine || '')}</p></div>
      </div>
      <div class="production-live-tools">
        <div class="production-percent"><strong>${percent}<small>%</small></strong><span>${activeTasks > 0 ? '在途进度' : '产线空闲'}</span></div>
        <button type="button" class="text-button" data-action="refresh-tasks-dashboard">刷新状态</button>
      </div>
    </div>
    <div class="production-progress${activeTasks === 0 ? ' is-idle' : ''}" role="progressbar" aria-label="全局在途制作进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span style="transform:scaleX(${percent / 100})"></span></div>
    <div class="task-kpi-grid tasks-global-kpi-grid" role="region" aria-label="全局制作指标">
      <button type="button" class="task-kpi-card is-interactive${runningTasks > 0 ? ' is-active' : ''}" data-action="tasks-filter-paged" data-filter="active">
        <span class="task-kpi-label">正在制作</span>
        <div class="task-kpi-value"><strong>${runningTasks}</strong><small>个</small></div>
        <span class="task-kpi-sub">${E(runningSub)}</span>
      </button>
      <button type="button" class="task-kpi-card is-interactive" data-action="tasks-filter-paged" data-filter="active">
        <span class="task-kpi-label">排队等待</span>
        <div class="task-kpi-value"><strong>${queuedTasks}</strong><small>个</small></div>
        <span class="task-kpi-sub">${E(queuedSub)}</span>
      </button>
      <div class="task-kpi-card${activeCompletedVideos > 0 ? ' is-done' : ''}">
        <span class="task-kpi-label">在途已完成</span>
        <div class="task-kpi-value">${completedValueHtml}</div>
        <span class="task-kpi-sub">${E(completedSub)}</span>
      </div>
      <button type="button" class="task-kpi-card is-interactive${attentionTasks > 0 ? ' is-warn' : ''}" data-action="tasks-filter-paged" data-filter="pending">
        <span class="task-kpi-label">异常待处理</span>
        <div class="task-kpi-value"><strong>${attentionTasks}</strong><small>个</small></div>
        <span class="task-kpi-sub">${E(attentionSub)}</span>
      </button>
      <div class="task-kpi-card">
        <span class="task-kpi-label">预计全部完成</span>
        <div class="task-kpi-value"><strong class="is-time"${etaLiveAttr}>${E(dash.etaText || '当前空闲')}</strong></div>
        <span class="task-kpi-sub">${E(dash.etaSub || '')}</span>
      </div>
    </div>
    ${renderMachineLoadStrip(dash.machine || state?.machine)}`;
}

function paintTasksGlobalDashboard(dash, force = false) {
  const host = $('#tasks-global-dashboard');
  if (!host) return;
  const target = dash || pagerState.tasks.data?.dashboard || state?.taskDashboard || null;
  const sig = target ? JSON.stringify([
    target.statusLine, target.activeProgressPercent, target.activeTasks,
    target.runningTasks, target.planningTasks, target.queuedTasks, target.attentionTasks,
    target.runningVideos, target.queuedVideos, target.attentionVideos,
    target.activeTotalVideos, target.activeCompletedVideos, target.activeCompletionRate,
    target.etaSeconds, target.etaText, target.etaSub,
    target.machine?.level, target.machine?.statusText,
    target.machine?.cpu?.percent, target.machine?.memory?.percent, target.machine?.memory?.usedGb,
    target.machine?.disk?.freeGb, target.machine?.disk?.usedPercent, target.machine?.disk?.lowDisk,
  ]) : 'loading';
  if (!force && host.dataset.dashSig === sig) return;
  host.dataset.dashSig = sig;
  tasksDashboardSignature = sig;
  host.innerHTML = tasksGlobalDashboardHtml(target);
}

async function loadTasksPage(resetPage = false) {
  const st = pagerState.tasks;
  if (resetPage) st.page = 1;
  const seq = ++st.seq;
  const qs = new URLSearchParams({
    page: String(st.page),
    pageSize: String(st.pageSize),
    status: st.status || 'all',
    institutionId: st.institutionId || '',
    personId: st.personId || '',
    q: st.q || '',
  });
  try {
    const data = await api('/api/tasks?' + qs.toString());
    if (seq !== st.seq) return;
    st.data = data;
    st.page = data.page;
    if (data.dashboard) {
      state.taskDashboard = data.dashboard;
      if (data.dashboard.machine) state.machine = data.dashboard.machine;
    }
    // Keep fetched tasks accessible for quick acceptance lookups
    for (const item of data.items || []) {
      const idx = (state.tasks || []).findIndex(x => x.id === item.id);
      if (idx === -1) state.tasks.push(item);
      else state.tasks[idx] = { ...state.tasks[idx], ...item };
    }
    if (route === 'tasks') {
      paintTasksGlobalDashboard(data.dashboard);
      paintTasksPaginated();
    }
  } catch (err) {
    if (route === 'tasks' && $('#tasks-body')) {
      $('#tasks-body').innerHTML = `<p class="inline-error">${E(err.message)}</p>`;
    }
  }
}

function paintTasksPaginated() {
  const host = $('#tasks-body');
  if (!host) return;
  host.innerHTML = tasksBody();
  if (typeof enhanceManagement === 'function') enhanceManagement();
}

tasksBody = function () {
  const st = pagerState.tasks;
  const data = st.data;
  if (!data) return '<p class="subtle">正在加载制作任务…</p>';
  const hasFilter = st.status !== 'all' || st.institutionId || st.personId || st.q;
  return data.items.length
    ? `${taskRows(data.items)}${paginationBarHtml('tasks', data)}`
    : hasFilter
      ? emptyState('没有符合条件的任务', '换一个机构、数字人、状态或关键词再试。')
      : taskRows([]);
};

renderTasks = function () {
  const st = pagerState.tasks;
  const pathInstitution = location.hash.split('/')[1];
  if (pathInstitution && findInstitution(pathInstitution)) {
    st.institutionId = pathInstitution;
    st.page = 1;
  }
  taskFilter = st.status;
  taskInstitution = st.institutionId;
  taskQuery = st.q;

  const initialDash = st.data?.dashboard || state?.taskDashboard || null;
  main.innerHTML = `${heading('制作任务', '进度、重试与交付，都在这里接着处理。', `<a class="primary" href="#create">${icon('plus')} 新建制作</a>`)}
    <section id="tasks-global-dashboard" class="production-live panel tasks-global-dashboard" aria-label="制作总览"></section>
    <div class="filter-tabs task-tabs" role="group" aria-label="按任务状态筛选">${[['all', '全部任务'], ['active', '进行中'], ['pending', '待开始 / 已中断'], ['completed', '已完成'], ['cancelled', '已停止']].map(([id, name]) =>
      `<button type="button" data-action="tasks-filter-paged" data-filter="${id}" class="${st.status === id ? 'active' : ''}" aria-pressed="${st.status === id}">${name}</button>`
    ).join('')}</div>
    <div class="page-tools paged-tools">
      <label class="search-field"><input type="search" id="task-search" aria-label="搜索任务、机构或人物" placeholder="搜索任务、机构或人物" value="${E(st.q)}"></label>
      <div class="paged-filters">
        <select class="institution-filter" id="task-institution" aria-label="按机构筛选任务"><option value="">全部机构</option>${(state.institutions || []).map(x => `<option value="${x.id}" ${st.institutionId === x.id ? 'selected' : ''}>${E(x.name)}</option>`).join('')}</select>
        <select class="institution-filter" id="task-person" aria-label="按数字人筛选任务">${personFilterOptions(st.personId)}</select>
      </div>
    </div>
    <div id="tasks-body">${st.data ? '' : '<p class="subtle">正在加载制作任务…</p>'}</div>`;

  paintTasksGlobalDashboard(initialDash, true);
  if (st.data) paintTasksPaginated();
  loadTasksPage(false);

  $('#task-search').oninput = e => {
    st.q = e.target.value;
    debounceRun('tasks-q', () => loadTasksPage(true));
  };
  $('#task-institution').onchange = e => {
    st.institutionId = e.target.value;
    loadTasksPage(true);
  };
  $('#task-person').onchange = e => {
    st.personId = e.target.value;
    loadTasksPage(true);
  };
};

// Ensure opening a task detail from page 2+ always loads full task JSON from /api/tasks/<id>
const renderTaskBeforePaged = renderTask;
let fetchingTaskDetailId = '';
renderTask = function () {
  const existing = (state.tasks || []).find(x => x.id === selectedTask);
  if (existing) {
    renderTaskBeforePaged();
    // If task came from trimmed list summary, hydrate full events & calibrated ETA in background
    if (selectedTask && fetchingTaskDetailId !== selectedTask) {
      const targetId = selectedTask;
      fetchingTaskDetailId = targetId;
      api('/api/tasks/' + targetId).then(full => {
        if (fetchingTaskDetailId === targetId) fetchingTaskDetailId = '';
        const idx = (state.tasks || []).findIndex(x => x.id === targetId);
        const prevEventsLen = idx >= 0 ? (state.tasks[idx].events || []).length : 0;
        const prevEtaSig = idx >= 0 ? JSON.stringify(state.tasks[idx].eta || null) : '';
        if (idx >= 0) state.tasks[idx] = full;
        else state.tasks.push(full);
        if (route === 'task' && selectedTask === targetId) {
          if ((full.events || []).length !== prevEventsLen) {
            renderTaskBeforePaged();
          } else if (JSON.stringify(full.eta || null) !== prevEtaSig && typeof renderLiveProgress === 'function') {
            renderLiveProgress();
          }
        }
      }).catch(() => {
        if (fetchingTaskDetailId === targetId) fetchingTaskDetailId = '';
      });
    }
    return;
  }
  if (!selectedTask) {
    renderTaskBeforePaged();
    return;
  }
  const targetId = selectedTask;
  main.innerHTML = '<div class="initial-state"><p>正在读取这条制作任务的完整记录…</p></div>';
  api('/api/tasks/' + targetId).then(full => {
    const idx = (state.tasks || []).findIndex(x => x.id === targetId);
    if (idx >= 0) state.tasks[idx] = full;
    else state.tasks.push(full);
    if (route === 'task' && selectedTask === targetId) renderTaskBeforePaged();
  }).catch(() => {
    if (route === 'task' && selectedTask === targetId) renderTaskBeforePaged();
  });
};

// =========================================================================
// 2. Works Library (#works) — Paginated via GET /api/works + Cross-page select
// =========================================================================
function renderPagedWorkCard(item) {
  const selected = publishSelection.has(item.key);
  const canPublish = !item.deletionPending;
  const topBar = canPublish
    ? `<div class="work-publish-top">
        <label class="work-publish-checkbox"><input type="checkbox" data-publish-select-paged="${E(item.key)}" ${selected ? 'checked' : ''}><span>勾选</span></label>
        <button type="button" class="text-button" data-action="quick-publish-paged" data-publish-key="${E(item.key)}">${icon('send')} 发布</button>
      </div>`
    : `<div class="work-publish-top"><span class="publish-chip">删除中</span></div>`;

  const badges = renderProductPublishBadges(item.pubInfo, true);
  const fakeTask = { id: item.taskId };
  const fakeProd = { index: item.index, title: item.title, deletionPending: item.deletionPending };
  const inlineTrigger = workPlayerTriggerAttrs(item, 'play-work-inline');
  const modalTrigger = workPlayerTriggerAttrs(item, 'play-work');

  const coverDisplay = item.coverThumb || item.cover;
  const artwork = item.deletionPending
    ? `<div class="work-art">${icon('video')}</div>`
    : `<div class="work-art"><button type="button" class="work-art-trigger" ${inlineTrigger} aria-label="播放${E(item.title)}">${coverDisplay ? `<img src="${E(coverDisplay)}" alt="${E(item.title)}封面" loading="lazy">` : icon('video')}<span class="play-button">${icon('play')}</span></button></div>`;
  const actions = item.deletionPending
    ? ''
    : `${editActions(item.taskId, item.index)}<a href="${E(item.package)}" class="primary" download>${icon('download')} 下载发布包</a>`;

  return `<article class="work-card ${selected ? 'is-publish-selected' : ''}" data-work-key="${E(item.key)}">
    ${topBar}
    ${artwork}
    <h2>${item.deletionPending ? E(item.title) : `<button type="button" class="work-title-trigger" ${modalTrigger} title="点击查看发布文案与大屏播放">${E(item.title)}</button>`}</h2>
    <p>${E(item.institutionName)} · ${E(item.personName)} · ${item.deletionPending ? '删除待完成' : dateText(item.updated)}</p>
    ${badges}
    <div class="work-card-actions">${actions}${deleteProductButton(fakeTask, fakeProd)}</div>
  </article>`;
}

function renderWorkSpecCell(duration, videoSizeBytes, deletionPending = false) {
  if (deletionPending) return '<span class="work-list-empty">—</span>';
  const durText = typeof formatVideoDuration === 'function' ? formatVideoDuration(duration) : '';
  const sizeText = typeof formatVideoSizeMb === 'function' ? formatVideoSizeMb(videoSizeBytes) : '';
  if (!durText && !sizeText) return '<span class="work-list-empty">—</span>';
  const parts = [];
  if (durText) parts.push(`<span class="work-list-spec-duration">${E(durText)}</span>`);
  if (sizeText) parts.push(`<span class="work-list-spec-size">${E(sizeText)}</span>`);
  return parts.join('');
}

function worksListHeaderHtml(pageItems) {
  const publishable = (pageItems || []).filter(x => !x.deletionPending);
  const allChecked = publishable.length > 0 && publishable.every(x => publishSelection.has(x.key));
  return `<div class="works-list-head" role="row">
    <div class="work-list-select"><input type="checkbox" data-works-select-all-head aria-label="全选本页成品" ${allChecked ? 'checked' : ''} ${publishable.length ? '' : 'disabled'}></div>
    <div class="work-list-col-title">标题</div>
    <div class="work-list-col-spec">时长 / 大小</div>
    <div class="work-list-col-time">时间</div>
    <div class="work-list-col-status">发布状态</div>
    <div class="work-list-col-platforms">发布平台</div>
    <div class="work-list-col-actions">操作</div>
  </div>`;
}

function renderPagedWorkRow(item) {
  const selected = publishSelection.has(item.key);
  const canPublish = !item.deletionPending && (!window.hasPerm || window.hasPerm('publish.create'));
  const canUpdate = !item.deletionPending && (!window.hasPerm || window.hasPerm('works.update'));
  const canDelete = !window.hasPerm || window.hasPerm('works.delete');
  const modalTrigger = workPlayerTriggerAttrs(item, 'play-work');
  const statusHtml = item.deletionPending
    ? '<span class="publish-chip is-failed">删除待完成</span>'
    : renderProductPublishStatusChip(item.pubInfo);
  const platformsHtml = item.deletionPending
    ? '<span class="work-list-empty">—</span>'
    : renderProductPublishPlatformChips(item.pubInfo);
  const metaText = `${item.institutionName || ''} · ${item.personName || ''}`.replace(/^\s*·\s*|\s*·\s*$/g, '');

  const platformsEmpty = platformsHtml.includes('work-list-empty');
  return `<div class="work-list-row ${selected ? 'is-publish-selected' : ''}" role="row" data-work-key="${E(item.key)}">
    <div class="work-list-select">
      ${!item.deletionPending ? `<input type="checkbox" data-publish-select-paged="${E(item.key)}" aria-label="勾选 ${E(item.title)}" ${selected ? 'checked' : ''}>` : ''}
    </div>
    <div class="work-list-title-cell">
      ${item.deletionPending
        ? `<div class="work-list-thumb">${icon('video')}</div>`
        : `<button type="button" class="work-list-thumb" ${modalTrigger} aria-label="播放${E(item.title)}">${(item.coverThumb || item.cover) ? `<img src="${E(item.coverThumb || item.cover)}" alt="${E(item.title)}封面" loading="lazy">` : icon('video')}<span class="work-list-play">${icon('play')}</span></button>`}
      <div class="work-list-title-text">
        <h3 title="${E(item.title)}">${item.deletionPending ? `<span class="work-list-title-plain">${E(item.title)}</span>` : `<button type="button" class="work-title-trigger" ${modalTrigger} title="${E(item.title)}">${E(item.title)}</button>`}</h3>
        <p class="work-list-meta" title="${E(metaText)}">${E(metaText)}</p>
      </div>
    </div>
    <div class="work-list-meta-strip">
      <div class="work-list-spec" data-label="时长 / 大小">${renderWorkSpecCell(item.duration, item.videoSizeBytes, item.deletionPending)}</div>
      <div class="work-list-time" data-label="时间">${item.deletionPending ? '删除中' : dateText(item.updated)}</div>
      <div class="work-list-status" data-label="发布状态">${statusHtml}</div>
    </div>
    <div class="work-list-platforms ${platformsEmpty ? 'is-empty' : ''}" data-label="发布平台">${platformsHtml}</div>
    <div class="work-list-actions" data-label="操作">
      ${canPublish ? `<button type="button" class="secondary work-act-btn" data-action="quick-publish-paged" data-publish-key="${E(item.key)}" title="发布这条成品">发布</button>` : ''}
      ${canUpdate ? `<a class="secondary work-act-btn" data-action="edit-cover" href="#video/${E(item.taskId)}/${Number(item.index)}/cover" title="修改封面">修改</a>` : ''}
      ${!item.deletionPending ? `<a href="${E(item.package)}" class="primary work-act-btn" download title="下载发布包">下载</a>` : ''}
      ${canDelete ? `<button type="button" class="danger-button work-act-btn work-delete" data-action="delete-product" data-id="${E(item.taskId)}" data-index="${Number(item.index)}" data-title="${E(item.title)}" title="${item.deletionPending ? '重试删除' : '删除成品'}">${item.deletionPending ? '重试' : '删除'}</button>` : ''}
    </div>
  </div>`;
}

function renderReferenceRow(x) {
  const canUpdate = !window.hasPerm || window.hasPerm('works.update');
  const modalTrigger = workPlayerTriggerAttrs({
    taskId: 'reference',
    index: 0,
    version: 'original',
    title: '已认可的项目样片',
    institutionName: x.name,
    personName: '税嘉',
    video: '/media/reference/video',
    videoPreview: '/media/reference/preview',
    cover: state.reference.cover,
    coverThumb: state.reference.cover,
    package: '',
  }, 'play-work');
  const metaText = `${x.name} · 已认可样片受保护`;
  return `<div class="work-list-row" role="row">
    <div class="work-list-select"></div>
    <div class="work-list-title-cell">
      <button type="button" class="work-list-thumb" ${modalTrigger} aria-label="播放${E(x.name)}已认可样片"><img src="${E(state.reference.cover)}" alt="样片封面" loading="lazy"><span class="work-list-play">${icon('play')}</span></button>
      <div class="work-list-title-text">
        <h3 title="已认可的项目样片"><button type="button" class="work-title-trigger" ${modalTrigger} title="已认可的项目样片">已认可的项目样片</button></h3>
        <p class="work-list-meta" title="${E(metaText)}">${E(metaText)}</p>
      </div>
    </div>
    <div class="work-list-meta-strip">
      <div class="work-list-spec" data-label="时长 / 大小">${renderWorkSpecCell(state.reference?.duration, state.reference?.videoSizeBytes, false)}</div>
      <div class="work-list-time" data-label="时间">—</div>
      <div class="work-list-status" data-label="发布状态">${badge('历史交付', 'neutral')}</div>
    </div>
    <div class="work-list-platforms is-empty" data-label="发布平台"><span class="work-list-empty">—</span></div>
    <div class="work-list-actions" data-label="操作">
      ${canUpdate ? `<a class="secondary work-act-btn" data-action="edit-cover" href="#video/reference/0/cover" title="修改封面">修改</a>` : ''}
      <a href="/media/reference/video?download=1" class="primary work-act-btn" download title="下载视频">下载</a>
    </div>
  </div>`;
}

function worksPagedToolbarHtml(pageItems) {
  const publishable = (pageItems || []).filter(x => !x.deletionPending);
  const allChecked = publishable.length > 0 && publishable.every(x => publishSelection.has(x.key));
  const selectedCount = publishSelection.size;
  const viewMode = pagerState.works.viewMode || 'grid';
  const canDelete = !window.hasPerm || window.hasPerm('works.delete');
  return `<div class="works-publish-bar">
    <label class="works-publish-check-all"><input type="checkbox" id="works-select-page-publish" ${allChecked ? 'checked' : ''} ${publishable.length ? '' : 'disabled'}><span>全选本页（${publishable.length}）</span></label>
    <div class="works-bar-subselect">
      <button type="button" class="text-button" data-action="select-unpublished-page-works" ${publishable.length ? '' : 'disabled'}>只选未发布</button>
      ${selectedCount ? '<button type="button" class="text-button" data-action="clear-publish-selection">清空已选</button>' : ''}
      <span class="publish-bar-count">已选 <strong>${selectedCount}</strong> 条</span>
    </div>
    <div class="works-view-switch" role="group" aria-label="切换成品库展示方式">
      <button type="button" data-action="works-view-mode" data-view="grid" class="${viewMode === 'grid' ? 'active' : ''}" aria-pressed="${viewMode === 'grid'}">${icon('grid')} 平铺</button>
      <button type="button" data-action="works-view-mode" data-view="list" class="${viewMode === 'list' ? 'active' : ''}" aria-pressed="${viewMode === 'list'}">${icon('text')} 列表</button>
    </div>
    <div class="works-bar-actions">
      ${canDelete ? `<button type="button" class="danger-button" data-action="delete-selected-works" ${selectedCount ? '' : 'disabled'}>删除</button>` : ''}
      <button type="button" class="secondary" data-action="download-selected-works" ${selectedCount ? '' : 'disabled'}>${icon('download')} 下载</button>
      <button type="button" class="primary" data-action="open-publish-selected" ${selectedCount ? '' : 'disabled'}>${icon('send')} 一键发布</button>
    </div>
    <a class="secondary works-bar-publish-link" href="#publish">查看发布任务</a>
  </div>`;
}

async function downloadSelectedWorks(opener) {
  const items = [...publishSelection.values()].filter(x => x && x.taskId && !x.deletionPending);
  if (!items.length) {
    notify('请先勾选要下载的成品', true);
    return;
  }
  await busy(opener, async () => {
    try {
      const res = await api('/api/products/batch-download', {
        items: items.map(x => ({
          taskId: x.taskId,
          index: Number(x.index),
          version: x.version || '',
        })),
      });
      const link = document.createElement('a');
      link.href = res.downloadUrl;
      if (res.filename) link.download = res.filename;
      link.style.display = 'none';
      document.body.appendChild(link);
      link.click();
      setTimeout(() => link.remove(), 1000);
      notify(res.count === 1 ? '已开始下载发布包' : `已开始打包下载 ${res.count} 条视频发布包`);
    } catch (err) {
      notify(err.message, true);
    }
  });
}

function openBatchDeleteWorks(opener) {
  const items = [...publishSelection.values()].filter(x => x && x.taskId && !x.deletionPending);
  if (!items.length) {
    notify('请先勾选要删除的成品', true);
    return;
  }
  const shown = items.slice(0, 10);
  const dialog = managementDialog(`永久删除 ${items.length} 条成品`, opener);
  const body = dialog.querySelector('.management-dialog-content');
  body.innerHTML = `<p class="acceptance-note">以下成品的成片、封面、发布文案和发布包都将永久删除，无法恢复。已提交的平台发布记录不受影响。</p>
    <ul class="management-preview">${shown.map(x => `<li><strong>${E(x.title || '未命名成品')}</strong><p class="subtle">${E([x.institutionName, x.personName].filter(Boolean).join(' · '))}</p></li>`).join('')}${items.length > shown.length ? `<li class="subtle">… 另有 ${items.length - shown.length} 条</li>` : ''}</ul>
    <p class="inline-error" role="alert"></p>
    <div class="acceptance-actions"><button type="button" class="secondary" data-close>取消</button><button type="button" class="danger-button" data-confirm>永久删除 ${items.length} 条</button></div>`;
  const cancel = body.querySelector('[data-close]'), confirm = body.querySelector('[data-confirm]'), alertSlot = body.querySelector('[role=alert]');
  dialog.addEventListener('cancel', event => {
    if (confirm.disabled) event.preventDefault();
  });
  cancel.onclick = () => dialog.close();
  cancel.focus();
  confirm.onclick = () =>
    busy(confirm, async () => {
      alertSlot.textContent = '';
      cancel.disabled = true;
      let result;
      try {
        result = await api('/api/products/batch-delete', {
          confirm: true,
          items: items.map(x => ({ taskId: x.taskId, index: Number(x.index) })),
        });
      } catch (err) {
        alertSlot.textContent = err.message;
        cancel.disabled = false;
        return;
      }
      const deleted = new Set((result.deleted || []).map(x => `${x.taskId}:${x.index}`));
      for (const [key, x] of [...publishSelection.entries()]) {
        if (deleted.has(`${x.taskId}:${x.index}`)) publishSelection.delete(key);
      }
      try {
        await refresh(false, true);
        institutionCache.clear();
      } catch {}
      if (route === 'works') loadWorksPage(false);
      const failed = result.failed || [];
      if (!failed.length) {
        dialog.close();
        notify(`已永久删除 ${deleted.size} 条成品`);
        return;
      }
      const titleOf = f => items.find(x => x.taskId === f.taskId && Number(x.index) === f.index)?.title || `任务 ${f.taskId} 第 ${f.index + 1} 条`;
      body.innerHTML = `<p class="acceptance-note">已删除 ${deleted.size} 条，${failed.length} 条未能删除（仍保留勾选，可处理后重试）：</p>
        <ul class="management-preview">${failed.map(f => `<li><strong>${E(titleOf(f))}</strong><p class="inline-error">${E(f.error)}</p></li>`).join('')}</ul>
        <div class="acceptance-actions"><button type="button" class="secondary" data-close>知道了</button></div>`;
      body.querySelector('[data-close]').onclick = () => dialog.close();
      body.querySelector('[data-close]').focus();
    });
}

async function loadWorksPage(resetPage = false) {
  const st = pagerState.works;
  if (resetPage) st.page = 1;
  const seq = ++st.seq;
  const qs = new URLSearchParams({
    page: String(st.page),
    pageSize: String(st.pageSize),
    publishStatus: st.publishStatus || 'all',
    institutionId: st.institutionId || '',
    personId: st.personId || '',
    q: st.q || '',
  });
  try {
    const data = await api('/api/works?' + qs.toString());
    if (seq !== st.seq) return;
    st.data = data;
    st.page = data.page;
    if (route === 'works') paintWorksPaginated();
  } catch (err) {
    if (route === 'works' && $('#works-content')) {
      $('#works-content').innerHTML = `<p class="inline-error">${E(err.message)}</p>`;
    }
  }
}

function paintWorksPaginated() {
  const host = $('#works-content');
  if (!host) return;
  host.innerHTML = worksContent();
}

worksContent = function () {
  const st = pagerState.works;
  const data = st.data;
  if (!data) return '<p class="subtle">正在加载成品库…</p>';
  const items = data.items || [];
  const showRefs = st.page === 1 && st.publishStatus === 'all' && !st.personId && !st.q;
  const refs = showRefs
    ? (state.institutions || []).filter(x => x.reference && (!st.institutionId || x.id === st.institutionId))
    : [];
  if (!items.length && !refs.length) {
    const hasFilter = st.publishStatus !== 'all' || st.institutionId || st.personId || st.q;
    return `${worksPagedToolbarHtml([])}${emptyState(
      '没有符合条件的成品',
      hasFilter ? '换一个发布状态、机构、数字人或关键词试试。' : '完成的作品会按机构自动归档。尚在制作的内容请到制作任务中查看。',
      hasFilter ? '' : `<a class="primary" href="#create">${icon('plus')} 新建制作</a>`
    )}`;
  }
  const isList = (st.viewMode || 'grid') === 'list';
  const bodyHtml = isList
    ? `<div class="works-list-table" role="table" aria-label="成品列表">${worksListHeaderHtml(items)}<div class="works-list" role="rowgroup">${items.map(renderPagedWorkRow).join('')}${refs.map(renderReferenceRow).join('')}</div></div>`
    : `<div class="works-grid">${items.map(renderPagedWorkCard).join('')}${refs.map(referenceCard).join('')}</div>`;
  return `${worksPagedToolbarHtml(items)}${bodyHtml}${paginationBarHtml('works', data)}`;
};

renderWorks = function () {
  const st = pagerState.works;
  workPublishFilter = st.publishStatus;
  workInstitution = st.institutionId;

  main.innerHTML = `${heading('成品库', '视频完成即自动归档入库；平铺点封面原地播放，列表点标题弹窗播放，支持修改封面与一键分发。', `<a class="secondary" href="#publish">${icon('send')} 发布任务</a>`)}
    <div class="filter-tabs" role="group" aria-label="按发布状态筛选成品">
      ${[['all', '全部成品'], ['unpublished', '待发布'], ['publishing', '发布中'], ['published', '已发布']].map(([id, label]) =>
        `<button type="button" data-action="works-publish-filter-paged" data-filter="${id}" class="${st.publishStatus === id ? 'active' : ''}" aria-pressed="${st.publishStatus === id}">${label}</button>`
      ).join('')}
    </div>
    <div class="page-tools paged-tools">
      <label class="search-field"><input type="search" id="work-search" aria-label="搜索成品标题、机构或数字人" placeholder="搜索成品标题、机构或数字人" value="${E(st.q)}"></label>
      <div class="paged-filters">
        <select class="institution-filter" id="work-institution" aria-label="按机构筛选成品">
          <option value="">全部机构</option>
          ${(state.institutions || []).map(x => `<option value="${x.id}" ${st.institutionId === x.id ? 'selected' : ''}>${E(x.name)}</option>`).join('')}
        </select>
        <select class="institution-filter" id="work-person" aria-label="按数字人筛选成品">${personFilterOptions(st.personId)}</select>
      </div>
    </div>
    <div id="works-content">${st.data ? '' : '<p class="subtle">正在加载成品库…</p>'}</div>`;

  if (st.data) paintWorksPaginated();
  loadWorksPage(false);

  $('#work-search').oninput = e => {
    st.q = e.target.value;
    debounceRun('works-q', () => loadWorksPage(true));
  };
  $('#work-institution').onchange = e => {
    st.institutionId = e.target.value;
    loadWorksPage(true);
  };
  $('#work-person').onchange = e => {
    st.personId = e.target.value;
    loadWorksPage(true);
  };
};

// =========================================================================
// 3. Publish Tasks Page (#publish) — Paginated via GET /api/publish/batches
// =========================================================================
async function loadPublishBatchesPage(resetPage = false) {
  const st = pagerState.publish;
  if (resetPage) st.page = 1;
  const seq = ++st.seq;
  const qs = new URLSearchParams({
    page: String(st.page),
    pageSize: String(st.pageSize),
    status: st.status || 'all',
    platform: st.platform || '',
    personId: st.personId || '',
    q: st.q || '',
  });
  try {
    const data = await api('/api/publish/batches?' + qs.toString());
    if (seq !== st.seq) return;
    st.data = data;
    st.page = data.page;
    if (route === 'publish') paintPublishBatchesPaginated();
  } catch (err) {
    if (route === 'publish' && $('#publish-batches-container')) {
      $('#publish-batches-container').innerHTML = `<p class="inline-error">${E(err.message)}</p>`;
    }
  }
}

function paintPublishBatchesPaginated() {
  const host = $('#publish-batches-container');
  if (!host) return;
  const st = pagerState.publish;
  const data = st.data;
  if (!data) {
    host.innerHTML = '<p class="subtle">正在加载发布记录…</p>';
    return;
  }
  const summary = data.summary || { activeItems: 0, publishedItems: 0, failedItems: 0, totalBatches: 0 };
  const sActive = $('#pub-stat-active');
  const sPub = $('#pub-stat-published');
  const sFail = $('#pub-stat-failed');
  if (sActive) sActive.textContent = String(summary.activeItems || 0);
  if (sPub) sPub.textContent = String(summary.publishedItems || 0);
  if (sFail) sFail.textContent = String(summary.failedItems || 0);

  const batches = data.items || [];
  const hasFilter = Boolean(data.filtered || st.status !== 'all' || st.platform || st.personId || (st.q || '').trim());
  if (!batches.length) {
    host.innerHTML = emptyState(
      hasFilter ? '当前筛选下没有发布任务' : '还没有发布任务',
      hasFilter ? '切换上方筛选条件或关键词查看全部发布记录。' : '前往成品库勾选视频成品，点击「一键发布」即可开始分发。',
      hasFilter ? '' : `<a class="primary" href="#works">${icon('send')} 去成品库勾选发布</a>`
    );
    return;
  }

  host.innerHTML = `<div class="publish-batch-list">${batches.map(b => {
    const s = b.summary || { total: 0, published: 0, failed: 0, needsVerification: 0, active: 0, status: 'queued' };
    const statusLabel = PUBLISH_STATUS_TEXT[s.status] || s.status;
    const chLabel = b.channel === 'cloud' ? '云发布' : '本机客户端';
    const visLabel = b.visibility === 'public' ? '公开发布' : '私密发布';
    const canDelete = s.active === 0;
    const matchedCount = b.matchedCount != null ? Number(b.matchedCount) : (b.items || []).length;
    const matchedText = hasFilter ? `<strong>筛选命中 ${matchedCount} / ${s.total} 条</strong> · ` : '';
    return `<section class="publish-batch-card">
      <div class="publish-batch-head">
        <div class="publish-batch-title">
          <strong>发布批次 · ${dateText(b.created)}</strong>
          <span class="publish-chip ${publishChipClass(s.status)}">${E(statusLabel)}</span>
          <span class="publish-chip">${chLabel}</span>
          <span class="publish-chip">${visLabel}</span>
        </div>
        <div class="publish-batch-meta">
          <span>${matchedText}已发布 ${s.published} / ${s.total}${s.needsVerification ? ` · 待核实 ${s.needsVerification}` : ''}${s.failed ? ` · 失败 ${s.failed}` : ''}${s.active ? ` · 进行中 ${s.active}` : ''}</span>
          ${canDelete ? `<button type="button" class="text-button" data-action="publish-delete-batch" data-batch="${E(b.id)}">删除记录</button>` : ''}
        </div>
      </div>
      <div class="publish-item-list">${(b.items || []).map(i => publishItemRowHtml(b, i)).join('')}</div>
    </section>`;
  }).join('')}</div>${paginationBarHtml('publish', data)}`;
}

renderPublishPage = function () {
  const st = pagerState.publish;
  const pub = getPublishState();
  const sum = st.data?.summary || pub.summary || { activeItems: pub.activeCount || 0, publishedItems: 0, failedItems: 0 };
  const onlineAccounts = pub.accounts?.summary?.online || 0;
  const totalAccounts = pub.accounts?.summary?.total || 0;

  main.innerHTML = `${heading(
    '发布任务',
    '跟踪每条成品在小红书、抖音、视频号、快手的上传、校验与平台确认进度。',
    `<div style="display:flex;gap:10px;flex-wrap:wrap"><button type="button" class="secondary" data-action="publish-sync-page">${icon('retry')} 同步账号</button><a class="primary" href="#works">${icon('send')} 勾选成品发布</a></div>`
  )}
  ${!pub.settings?.apiKeyConfigured ? `<div class="inline-note" style="margin-bottom:18px">尚未配置蚁小二 API Key 与 ClientID。<a class="text-button" href="#settings">前往设置 →</a></div>` : ''}
  <div class="publish-summary-grid">
    <div class="publish-stat-card is-active"><span>进行中子项</span><strong id="pub-stat-active">${sum.activeItems || 0}</strong></div>
    <div class="publish-stat-card is-done"><span>已发布成功</span><strong id="pub-stat-published">${sum.publishedItems || 0}</strong></div>
    <div class="publish-stat-card is-fail"><span>发布失败</span><strong id="pub-stat-failed">${sum.failedItems || 0}</strong></div>
    <div class="publish-stat-card"><span>蚁小二在线账号</span><strong>${onlineAccounts} / ${totalAccounts}</strong></div>
  </div>
  <div class="filter-tabs" role="group" aria-label="按状态筛选发布任务">
    ${[['all', '全部批次'], ['active', '进行中'], ['published', '已发布'], ['failed', '含失败项']].map(([id, label]) =>
      `<button type="button" data-action="publish-filter-paged" data-filter="${id}" class="${st.status === id ? 'active' : ''}" aria-pressed="${st.status === id}">${label}</button>`
    ).join('')}
  </div>
  <div class="page-tools paged-tools">
    <label class="search-field"><input type="search" id="publish-search" aria-label="搜索标题、账号或数字人" placeholder="搜索标题、账号、机构或数字人" value="${E(st.q)}"></label>
    <div class="paged-filters">
      <select class="institution-filter" id="publish-platform-filter" aria-label="按平台筛选发布任务">
        <option value="">全部平台</option>
        ${PUBLISH_PLATFORMS.map(p => `<option value="${p.key}" ${st.platform === p.key ? 'selected' : ''}>${p.label}</option>`).join('')}
      </select>
      <select class="institution-filter" id="publish-person-filter" aria-label="按数字人筛选发布任务">${personFilterOptions(st.personId)}</select>
    </div>
  </div>
  <div id="publish-batches-container">${st.data ? '' : '<p class="subtle">正在加载发布记录…</p>'}</div>`;

  if (st.data) paintPublishBatchesPaginated();
  loadPublishBatchesPage(false);

  $('#publish-search').oninput = e => {
    st.q = e.target.value;
    debounceRun('publish-q', () => loadPublishBatchesPage(true));
  };
  $('#publish-platform-filter').onchange = e => {
    st.platform = e.target.value;
    loadPublishBatchesPage(true);
  };
  $('#publish-person-filter').onchange = e => {
    st.personId = e.target.value;
    loadPublishBatchesPage(true);
  };
};

// =========================================================================
// 4. Hook chrome counters, live refresh & delegated pagination events
// =========================================================================
const updateChromeBeforePaged = updateChrome;
updateChrome = function () {
  updateChromeBeforePaged();
  syncNavCountsFromStore();
};

const refreshBeforePaged = refresh;
refresh = async function (paint = true, force = false) {
  const prevSig = JSON.stringify([state?.counts, state?.tasks?.map(t => [t.id, t.status, t.progress, t.updated]), state?.publish?.summary, state?.publish?.activeCount]);
  const out = await refreshBeforePaged(paint, force);
  syncNavCountsFromStore();
  const nextSig = JSON.stringify([state?.counts, state?.tasks?.map(t => [t.id, t.status, t.progress, t.updated]), state?.publish?.summary, state?.publish?.activeCount]);
  if (paint) {
    if (route === 'tasks' && state?.taskDashboard) {
      paintTasksGlobalDashboard(state.taskDashboard);
    }
    if (prevSig !== nextSig) {
      if (route === 'tasks') loadTasksPage(false);
      else if (route === 'works') loadWorksPage(false);
      else if (route === 'publish') loadPublishBatchesPage(false);
    }
  }
  return out;
};

document.addEventListener('change', e => {
  const sizeSel = e.target.closest('select[data-pager-size]');
  if (sizeSel) {
    const kind = sizeSel.dataset.pagerSize;
    pagerState[kind].pageSize = Number(sizeSel.value) || pagerState[kind].pageSize;
    if (kind === 'tasks') loadTasksPage(true);
    else if (kind === 'works') loadWorksPage(true);
    else if (kind === 'publish') loadPublishBatchesPage(true);
    return;
  }

  const cb = e.target.closest('input[data-publish-select-paged]');
  if (cb) {
    const key = cb.dataset.publishSelectPaged;
    const items = pagerState.works.data?.items || [];
    const item = items.find(x => x.key === key && !x.deletionPending);
    if (cb.checked && item) publishSelection.set(key, item);
    else publishSelection.delete(key);
    cb.closest('.work-card,.work-list-row')?.classList.toggle('is-publish-selected', cb.checked);
    const bar = main.querySelector('.works-publish-bar');
    if (bar) bar.outerHTML = worksPagedToolbarHtml(items);
    const headCb = main.querySelector('input[data-works-select-all-head]');
    if (headCb) {
      const publishable = items.filter(x => !x.deletionPending);
      headCb.checked = publishable.length > 0 && publishable.every(x => publishSelection.has(x.key));
    }
    return;
  }

  if (e.target.id === 'works-select-page-publish' || e.target.matches('input[data-works-select-all-head]')) {
    const items = (pagerState.works.data?.items || []).filter(x => !x.deletionPending);
    if (e.target.checked) items.forEach(x => publishSelection.set(x.key, x));
    else items.forEach(x => publishSelection.delete(x.key));
    paintWorksPaginated();
  }
});

document.addEventListener('click', e => {
  const goBtn = e.target.closest('[data-pager-go]');
  if (goBtn && !goBtn.disabled) {
    const kind = goBtn.dataset.pagerGo;
    const nextPage = Math.max(1, Number(goBtn.dataset.page || 1));
    if (pagerState[kind].page !== nextPage) {
      pagerState[kind].page = nextPage;
      if (kind === 'tasks') loadTasksPage(false);
      else if (kind === 'works') loadWorksPage(false);
      else if (kind === 'publish') loadPublishBatchesPage(false);
      window.scrollTo({ top: 0, behavior: 'smooth' });
    }
    return;
  }

  const btn = e.target.closest('[data-action]');
  if (!btn) return;
  const action = btn.dataset.action;

  if (action === 'refresh-tasks-dashboard') {
    loadTasksPage(false).then(() => notify('已刷新全局制作状态与机器负载'));
    return;
  }
  if (action === 'tasks-filter-paged') {
    const nextStatus = btn.dataset.filter || 'all';
    pagerState.tasks.status = nextStatus;
    pagerState.tasks.page = 1;
    taskFilter = nextStatus;
    const host = $('#tasks-body');
    if (host) {
      main.querySelectorAll('[data-action="tasks-filter-paged"]').forEach(b => {
        const active = (b.dataset.filter || 'all') === nextStatus;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', String(active));
      });
      host.innerHTML = '<p class="subtle">正在筛选制作任务…</p>';
      loadTasksPage(true);
    } else {
      renderTasks();
    }
    return;
  }
  if (action === 'works-publish-filter-paged') {
    const nextStatus = btn.dataset.filter || 'all';
    pagerState.works.publishStatus = nextStatus;
    pagerState.works.page = 1;
    workPublishFilter = nextStatus;
    const host = $('#works-content');
    if (host) {
      main.querySelectorAll('[data-action="works-publish-filter-paged"]').forEach(b => {
        const active = (b.dataset.filter || 'all') === nextStatus;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', String(active));
      });
      host.innerHTML = '<p class="subtle">正在筛选成品…</p>';
      loadWorksPage(true);
    } else {
      renderWorks();
    }
    return;
  }
  if (action === 'works-view-mode') {
    const mode = btn.dataset.view === 'list' ? 'list' : 'grid';
    if (pagerState.works.viewMode !== mode) {
      window.stopAllInlinePlayers?.();
      pagerState.works.viewMode = mode;
      try { localStorage.setItem('montage_works_view', mode); } catch {}
      paintWorksPaginated();
    }
    return;
  }
  if (action === 'publish-filter-paged') {
    const nextStatus = btn.dataset.filter || 'all';
    pagerState.publish.status = nextStatus;
    pagerState.publish.page = 1;
    const host = $('#publish-batches-container');
    if (host) {
      main.querySelectorAll('[data-action="publish-filter-paged"]').forEach(b => {
        const active = (b.dataset.filter || 'all') === nextStatus;
        b.classList.toggle('active', active);
        b.setAttribute('aria-pressed', String(active));
      });
      host.innerHTML = '<p class="subtle">正在筛选发布记录…</p>';
      loadPublishBatchesPage(true);
    } else {
      renderPublishPage();
    }
    return;
  }
  if (action === 'select-unpublished-page-works') {
    const items = (pagerState.works.data?.items || []).filter(
      x => !x.deletionPending && (!x.pubInfo || ['unpublished', 'failed'].includes(x.pubInfo.overall))
    );
    items.forEach(x => publishSelection.set(x.key, x));
    paintWorksPaginated();
    return;
  }
  if (action === 'download-selected-works') {
    downloadSelectedWorks(btn);
    return;
  }
  if (action === 'delete-selected-works') {
    openBatchDeleteWorks(btn);
    return;
  }
  if (action === 'clear-publish-selection') {
    publishSelection.clear();
    paintWorksPaginated();
    return;
  }
  if (action === 'quick-publish-paged') {
    const key = btn.dataset.publishKey;
    const item = (pagerState.works.data?.items || []).find(x => x.key === key && !x.deletionPending);
    if (!item) {
      notify('该成品暂不可发布', true);
      return;
    }
    openPublishDialog([item], btn);
  }
});
