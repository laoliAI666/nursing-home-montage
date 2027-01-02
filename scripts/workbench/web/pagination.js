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
  publish: {
    page: 1,
    pageSize: 15,
    status: 'all',
    platform: '',
    personId: '',
    channel: '',
    q: '',
    sortBy: 'created',
    sortOrder: 'desc',
    selected: new Set(),
    data: null,
    seq: 0,
  },
  publishDetail: {
    batchId: '',
    mode: 'works',
    page: 1,
    pageSize: 10,
    status: 'all',
    platform: '',
    personId: '',
    q: '',
    sortBy: 'order',
    sortOrder: 'asc',
    selected: new Set(),
    data: null,
    seq: 0,
  },
};

const PAGE_SIZE_OPTIONS = {
  tasks: [20, 50, 100],
  works: [20, 40, 60, 100],
  publish: [15, 30, 50, 100],
  publishDetail: [10, 20, 50, 100],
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
  const unit = kind === 'publish'
    ? '批'
    : kind === 'publishDetail'
      ? (pagerState.publishDetail.mode === 'works' ? '条作品' : '条发布项')
      : '条';
  const sizeUnit = kind === 'publish' ? '批' : '条';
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
        ${sizes.map(s => `<option value="${s}" ${Number(pageSize) === s ? 'selected' : ''}>${s} ${sizeUnit}</option>`).join('')}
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

  const badges = renderProductPublishBadges(item.pubInfo, true, item.key);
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
    : renderProductPublishStatusChip(item.pubInfo, { stacked: true });
  const platformsHtml = item.deletionPending
    ? '<span class="work-list-empty">—</span>'
    : renderProductPublishPlatformChips(item.pubInfo, item.key);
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
      ${[['all', '全部成品'], ['unpublished', '待发布'], ['scheduled', '已定时'], ['publishing', '发布中'], ['published', '已发布']].map(([id, label]) =>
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
// 3. Publish Tasks Page (#publish & #publish/<batchId>) — Two-level Paginated & Sortable Tables
// =========================================================================
const PUBLISH_BATCH_STATUS_TEXT = {
  scheduled: '定时待发',
  cancelled: '已取消',
  queued: '排队中',
  running: '发布中',
  published: '全部已发布',
  partial: '部分已发布',
  paused: '风控已暂停',
  needs_verification: '含待核实',
  failed: '全部失败',
};

function formatPublishBatchRetryToast(res, scopeLabel = '失败发布项') {
  const parts = [];
  if (res.retried) parts.push(`已重试 ${res.retried} 条${scopeLabel}`);
  if (res.reconciledPublished) parts.push(`反查同步 ${res.reconciledPublished} 条已发布（拦截防发重）`);
  if (res.reconciledPolling) parts.push(`恢复跟踪 ${res.reconciledPolling} 条在途原单`);
  if (res.skippedRiskControl) parts.push(`跳过 ${res.skippedRiskControl} 条待验证风控项`);
  if (res.skippedNeedsVerification) parts.push(`跳过 ${res.skippedNeedsVerification} 条待核实项`);
  if ((res.skipped || []).length) parts.push(`跳过 ${res.skipped.length} 条校验异常项`);
  return parts.length ? parts.join(' · ') : `没有可安全重试的${scopeLabel}`;
}

function itemHasRefreshableTid(it) {
  return Boolean(it && it.status !== 'published' && (it.taskSetId || (Array.isArray(it.historyTaskSetIds) && it.historyTaskSetIds.length > 0)));
}

function pubSortHeaderHtml(label, field, currentSortBy, currentSortOrder, actionName) {
  const active = currentSortBy === field;
  const dirCls = active ? (currentSortOrder === 'asc' ? 'is-active is-asc' : 'is-active is-desc') : '';
  return `<button type="button" class="pub-th-sort ${dirCls}" data-action="${actionName}" data-sort-field="${field}" aria-label="按${E(label)}排序">
    <span>${E(label)}</span>
    <span class="pub-sort-arrows" aria-hidden="true"><span class="arr-asc">▲</span><span class="arr-desc">▼</span></span>
  </button>`;
}

function syncPublishToolbarSelect(selector, value) {
  const el = $(selector);
  if (el && el.value !== value) el.value = value;
}

function renderScheduledOfflineWarningHtml(summary) {
  const list = summary?.scheduledOfflineAccounts || [];
  if (!list.length) return '';
  const names = list.slice(0, 4).map(a => `${a.platformName || a.platform}「${a.accountName || a.accountId}」(${a.count} 条)`).join('、');
  const more = list.length > 4 ? ` 等 ${list.length} 个账号` : '';
  return `<div class="pub-circuit-banner pub-schedule-offline-warn" role="alert" style="margin:0 0 16px">
    <div class="pub-circuit-banner-text">
      <strong>定时发布账号离线预警</strong>
      <span>以下账号有尚未触发的定时任务，但当前登录已过期：${E(names)}${more}。请提前在蚁小二扫码续期并点「同步账号」，以免到点发布失败。</span>
    </div>
    <button type="button" class="secondary pub-btn-sm" data-action="publish-sync-page">${icon('retry')} 同步账号状态</button>
  </div>`;
}

function updatePublishBatchKpisAndTabs(data) {
  const st = pagerState.publish;
  const summary = data?.summary || {};
  const totalItems = Number(summary.totalItems || 0);
  const activeItems = Number(summary.activeItems || 0);
  const scheduledItems = Number(summary.scheduledItems || 0);
  const scheduledBatches = Number(summary.scheduledBatches || 0);
  const nextScheduledAt = summary.nextScheduledAt || null;
  const publishedItems = Number(summary.publishedItems || 0);
  const failedItems = Number(summary.failedItems || 0);
  const pausedItems = Number(summary.pausedItems || 0);
  const verifyItems = Number(summary.needsVerificationItems || 0);
  const totalBatches = Number(summary.totalBatches || 0);
  const activeBatches = Number(summary.activeBatches || 0);
  const successRate = totalItems > 0 ? Math.round((publishedItems / totalItems) * 100) : 0;

  const setText = (sel, val) => { const el = $(sel); if (el) el.textContent = val; };
  setText('#pub-stat-scheduled', String(scheduledItems));
  setText(
    '#pub-stat-scheduled-sub',
    scheduledItems > 0 && nextScheduledAt
      ? `最近触发 ${formatScheduleShort(nextScheduledAt)}（${scheduleCountdownText(nextScheduledAt)}）`
      : `分布在 ${scheduledBatches} 个定时批次`
  );
  setText('#pub-stat-active', String(activeItems));
  setText('#pub-stat-active-sub', `分布在 ${activeBatches} 个进行中批次 · 共 ${totalBatches} 批`);
  setText('#pub-stat-published', String(publishedItems));
  setText('#pub-stat-published-total', `/ ${totalItems}`);
  setText('#pub-stat-published-sub', `整体发布成功率 ${successRate}%`);
  setText('#pub-stat-issues', String(failedItems + pausedItems + verifyItems));
  setText('#pub-stat-issues-sub', `失败 ${failedItems} · 暂停 ${pausedItems} · 待核实 ${verifyItems}`);

  const warnSlot = $('#pub-scheduled-offline-slot');
  if (warnSlot) warnSlot.innerHTML = renderScheduledOfflineWarningHtml(summary);

  main.querySelectorAll('[data-action="publish-kpi-filter"]').forEach(card => {
    card.classList.toggle('is-selected', st.status === card.dataset.filter);
  });

  const tc = data?.tabCounts || {};
  main.querySelectorAll('[data-action="publish-filter-paged"]').forEach(b => {
    const f = b.dataset.filter || 'all';
    const active = st.status === f;
    b.classList.toggle('active', active);
    b.setAttribute('aria-pressed', String(active));
    const numEl = b.querySelector('.pub-tab-num');
    if (numEl && tc[f] != null) numEl.textContent = String(tc[f]);
  });
}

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
    sortBy: st.sortBy || 'created',
    sortOrder: st.sortOrder || 'desc',
    includeItems: '0',
  });
  if (st.channel === 'cloud' || st.channel === 'local') qs.set('channel', st.channel);
  else if (st.channel === 'public' || st.channel === 'private') qs.set('visibility', st.channel);
  try {
    const data = await api('/api/publish/batches?' + qs.toString());
    if (seq !== st.seq) return;
    st.data = data;
    st.page = data.page;
    // Drop selections that no longer exist on current data only when batch deleted (keep cross-page selections intact)
    if (route === 'publish' && !selectedPublishBatchId) paintPublishBatchesPaginated();
  } catch (err) {
    if (route === 'publish' && !selectedPublishBatchId && $('#publish-batches-container')) {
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
    host.innerHTML = '<p class="subtle">正在加载发布批次…</p>';
    return;
  }
  updatePublishBatchKpisAndTabs(data);
  syncPublishToolbarSelect('#publish-sort-select', `${st.sortBy}:${st.sortOrder}`);

  const batches = data.items || [];
  const hasFilter = Boolean(data.filtered || st.status !== 'all' || st.platform || st.personId || st.channel || (st.q || '').trim());
  const canUpdate = !window.hasPerm || window.hasPerm('publish.update');
  const canDelete = !window.hasPerm || window.hasPerm('publish.delete');

  // Bulk bar for selected batches
  const selectedIds = [...st.selected];
  const visibleMap = new Map(batches.map(b => [b.id, b]));
  let selFail = 0, selRef = 0, selDel = 0;
  selectedIds.forEach(id => {
    const b = visibleMap.get(id);
    if (!b) { selDel += 1; return; }
    selFail += Number(b.summary?.failed || 0);
    selRef += Number(b.refreshableCount || 0);
    if ((b.summary?.active || 0) === 0 && (b.summary?.scheduled || 0) === 0) selDel += 1;
  });
  const bulkBarHtml = selectedIds.length > 0
    ? `<div class="pub-bulk-bar">
        <span>已勾选 <strong>${selectedIds.length}</strong> 个发布批次</span>
        <div class="pub-bulk-actions">
          ${canUpdate && (selFail > 0 || selectedIds.some(id => !visibleMap.has(id))) ? `<button type="button" class="primary pub-btn-sm" data-action="publish-bulk-retry-batches">${icon('retry')} 批量重试失败${selFail ? ` (${selFail})` : ''}</button>` : ''}
          ${canUpdate && (selRef > 0 || selectedIds.some(id => !visibleMap.has(id))) ? `<button type="button" class="secondary pub-btn-sm" data-action="publish-bulk-refresh-batches">${icon('retry')} 批量刷新状态${selRef ? ` (${selRef})` : ''}</button>` : ''}
          ${canDelete && selDel > 0 ? `<button type="button" class="danger-button pub-btn-sm" data-action="publish-bulk-delete-batches">${icon('trash')} 删除已结束记录 (${selDel})</button>` : ''}
          <button type="button" class="text-button" data-action="publish-clear-batch-selection">取消选择</button>
        </div>
      </div>`
    : '';

  if (!batches.length) {
    host.innerHTML = bulkBarHtml + emptyState(
      hasFilter ? '当前筛选下没有发布批次' : '还没有发布任务',
      hasFilter ? '切换上方筛选条件或清空搜索关键词查看全部发布记录。' : '前往成品库勾选视频成品，点击「一键发布」即可开始分发。',
      hasFilter
        ? '<button type="button" class="secondary" data-action="publish-reset-batch-filters">清空筛选条件</button>'
        : `<a class="primary" href="#works">${icon('send')} 去成品库勾选发布</a>`
    );
    return;
  }

  const pageAllChecked = batches.length > 0 && batches.every(b => st.selected.has(b.id));

  const rowsHtml = batches.map(b => {
    const s = b.summary || { total: 0, published: 0, failed: 0, needsVerification: 0, active: 0, scheduled: 0, cancelled: 0, status: 'queued' };
    const isSel = st.selected.has(b.id);
    const totalC = Number(s.total || 0);
    const pubC = Number(s.published || 0);
    const actC = Number(s.active || 0);
    const schedC = Number(s.scheduled || 0);
    const cancelC = Number(s.cancelled || 0);
    const nextSched = s.nextScheduledAt || null;
    const failC = Number(s.failed || 0);
    const pausedC = Number(s.paused || 0);
    const verifyC = Number(s.needsVerification || 0);
    const workC = Number(b.workCount || 0);
    const pct = b.progressPercent != null ? Number(b.progressPercent) : (totalC ? Math.round((pubC / totalC) * 100) : 0);
    const okPct = totalC ? (pubC / totalC) * 100 : 0;
    const actPct = totalC ? (actC / totalC) * 100 : 0;
    const schedPct = totalC ? (schedC / totalC) * 100 : 0;
    const failPct = totalC ? ((failC + pausedC + verifyC) / totalC) * 100 : 0;

    const insts = b.institutions || [];
    const instSummary = insts.length > 1 ? `${insts[0]} 等 ${insts.length} 家机构` : (insts[0] || `发布批次 · ${dateText(b.created)}`);
    const firstTitle = b.firstTitle || '';
    const titleShort = firstTitle.length > 20 ? `${firstTitle.slice(0, 20)}…` : firstTitle;
    const workSummary = firstTitle
      ? (workC > 1 ? `《${titleShort}》等 ${workC} 条` : `《${titleShort}》`)
      : `${workC} 条作品`;
    const peopleText = (b.people || []).length ? ` · 出镜：${b.people.join('、')}` : '';
    const matchHint = hasFilter && b.matchedCount != null ? ` · 命中 ${b.matchedCount} 项` : '';
    const chTag = b.channel === 'cloud' ? '云发布' : '本机';
    const visTag = b.visibility === 'public' ? '公开' : '私密';
    const statusLabel = PUBLISH_BATCH_STATUS_TEXT[s.status] || PUBLISH_STATUS_TEXT[s.status] || s.status;

    const platChips = (b.platforms || []).map(pl => {
      const cls = pl.failed > 0
        ? 'is-failed'
        : pl.needsVerification > 0
          ? 'is-verify'
          : pl.active > 0
            ? 'is-active'
            : pl.scheduled > 0
              ? 'is-scheduled'
              : (pl.cancelled > 0 && pl.published === 0)
                ? 'is-cancelled'
                : 'is-published';
      const tip = `${pl.platformName}：已发布 ${pl.published}/${pl.total}${pl.scheduled ? `，定时待发 ${pl.scheduled}` : ''}${pl.failed ? `，失败 ${pl.failed}` : ''}${pl.needsVerification ? `，待核实 ${pl.needsVerification}` : ''}${pl.active ? `，进行中 ${pl.active}` : ''}`;
      return `<span class="publish-chip ${cls}" title="${E(tip)}">${E(pl.platformName)} ${pl.published}/${pl.total}</span>`;
    }).join('') || '<span class="subtle">—</span>';

    const subParts = [];
    if (schedC) subParts.push(`<span class="pub-txt-sched">定时待发 ${schedC}${nextSched ? `（${formatScheduleShort(nextSched)}）` : ''}</span>`);
    if (actC) subParts.push(`<span class="pub-txt-warn">进行中 ${actC}</span>`);
    if (failC) subParts.push(`<span class="pub-txt-danger">失败 ${failC}</span>`);
    if (pausedC) subParts.push(`<span class="pub-txt-warn">风控暂停 ${pausedC}</span>`);
    if (verifyC) subParts.push(`<span class="pub-txt-warn">待核实 ${verifyC}</span>`);
    if (cancelC && !schedC && !actC) subParts.push(`<span class="subtle">已取消 ${cancelC}</span>`);
    if (!subParts.length && totalC > 0 && pubC === totalC) subParts.push('<span class="pub-txt-success">全部平台已确认</span>');

    const creatorSub = b.createdByName ? ` · ${E(b.createdByName)}` : '';
    const refreshable = Number(b.refreshableCount || 0);

    return `<tr class="pub-main-row ${isSel ? 'is-selected' : ''}" data-batch-id="${E(b.id)}">
      <td class="pub-col-check"><input type="checkbox" class="pub-row-check" data-publish-batch-check="${E(b.id)}" ${isSel ? 'checked' : ''} aria-label="勾选批次 ${E(b.id.slice(0, 6))}"></td>
      <td data-label="发布批次">
        <div class="pub-batch-primary">
          <div class="pub-batch-title-row">
            <a class="pub-batch-link" href="#publish/${E(b.id)}" title="进入该批次查看所有作品">${E(instSummary)}</a>
            <span class="pub-id-code">#${E(b.id.slice(0, 6))}</span>
            <span class="publish-chip is-outline">${chTag}</span>
            <span class="publish-chip is-outline">${visTag}</span>
          </div>
          <div class="pub-cell-sub" title="${E(firstTitle)}">${E(workSummary + peopleText + matchHint)}</div>
        </div>
      </td>
      <td data-label="目标平台"><div class="pub-platform-chips">${platChips}</div></td>
      <td data-label="规模">
        <div class="pub-scale-cell">
          <strong>${workC} 条作品</strong>
          <span>共 ${totalC} 个平台项</span>
        </div>
      </td>
      <td data-label="批次状态">
        <span class="publish-chip ${publishChipClass(s.status)}">${actC > 0 ? cleanupSpinner() : ''}${E(statusLabel)}</span>
      </td>
      <td data-label="完成进度">
        <div class="pub-progress-cell">
          <div class="pub-progress-top">
            <strong>${pubC} / ${totalC}</strong>
            <span>${pct}%</span>
          </div>
          <div class="pub-progress-track" aria-hidden="true">
            <div class="pub-seg-ok" style="width:${okPct}%"></div>
            <div class="pub-seg-active" style="width:${actPct}%"></div>
            <div class="pub-seg-scheduled" style="width:${schedPct}%"></div>
            <div class="pub-seg-fail" style="width:${failPct}%"></div>
          </div>
          <div class="pub-progress-sub">${subParts.join(' · ')}</div>
        </div>
      </td>
      <td data-label="时间与发起人">
        <div class="pub-time-cell">
          <strong>${dateText(b.created)}</strong>
          <span>更新 ${dateText(b.updated)}${creatorSub}</span>
        </div>
      </td>
      <td class="pub-col-actions" data-label="操作">
        <div class="pub-row-actions">
          <a class="secondary pub-btn-sm" href="#publish/${E(b.id)}">作品明细</a>
          ${canUpdate && schedC > 0 ? `<button type="button" class="text-button pub-btn-danger-link" data-action="publish-cancel-batch-scheduled" data-batch="${E(b.id)}" title="取消该批次所有尚未触发的定时任务">取消定时</button>` : ''}
          ${canUpdate && failC > 0 ? `<button type="button" class="primary pub-btn-sm" data-action="publish-retry-batch" data-batch="${E(b.id)}" title="一键重试该批次所有可安全重试的失败项">重试失败</button>` : ''}
          ${canUpdate && refreshable > 0 && failC === 0 ? `<button type="button" class="secondary pub-btn-sm" data-action="publish-refresh-batch" data-batch="${E(b.id)}" title="刷新在途与待核实项的平台状态">刷新</button>` : ''}
          ${canDelete && actC === 0 && schedC === 0 ? `<button type="button" class="text-button pub-btn-danger-link" data-action="publish-delete-batch" data-batch="${E(b.id)}">删除</button>` : ''}
        </div>
      </td>
    </tr>`;
  }).join('');

  host.innerHTML = `${bulkBarHtml}<div class="pub-table-wrap">
    <table class="pub-table pub-batch-table" aria-label="发布批次列表">
      <colgroup>
        <col style="width:44px">
        <col style="width:25%">
        <col style="width:16%">
        <col style="width:96px">
        <col style="width:112px">
        <col>
        <col style="width:132px">
        <col style="width:214px">
      </colgroup>
      <thead>
        <tr>
          <th><input type="checkbox" class="pub-row-check" data-publish-batch-check-all ${pageAllChecked ? 'checked' : ''} aria-label="全选本页批次"></th>
          <th>发布批次与内容摘要</th>
          <th>目标平台</th>
          <th>${pubSortHeaderHtml('规模', 'works', st.sortBy, st.sortOrder, 'publish-batch-sort')}</th>
          <th>${pubSortHeaderHtml('状态', 'issues', st.sortBy, st.sortOrder, 'publish-batch-sort')}</th>
          <th>${pubSortHeaderHtml('完成进度', 'progress', st.sortBy, st.sortOrder, 'publish-batch-sort')}</th>
          <th>${pubSortHeaderHtml('创建 / 更新', 'created', st.sortBy, st.sortOrder, 'publish-batch-sort')}</th>
          <th>操作</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>
  </div>${paginationBarHtml('publish', data)}`;
}

function renderPublishBatchListPage() {
  const st = pagerState.publish;
  const pub = getPublishState();
  const sum = st.data?.summary || pub.summary || { activeItems: pub.activeCount || 0, publishedItems: 0, failedItems: 0, needsVerificationItems: 0, totalItems: 0, totalBatches: 0, activeBatches: 0 };
  const tc = st.data?.tabCounts || {};
  const onlineAccounts = pub.accounts?.summary?.online || 0;
  const totalAccounts = pub.accounts?.summary?.total || 0;
  const expiredAccounts = Math.max(0, totalAccounts - onlineAccounts);
  const syncedText = pub.accounts?.syncedAt ? `${dateText(pub.accounts.syncedAt)} 同步` : '尚未同步';
  const totalItems = Number(sum.totalItems || 0);
  const scheduledItems = Number(sum.scheduledItems || 0);
  const scheduledBatches = Number(sum.scheduledBatches || 0);
  const nextScheduledAt = sum.nextScheduledAt || null;
  const publishedItems = Number(sum.publishedItems || 0);
  const failedItems = Number(sum.failedItems || 0);
  const pausedItems = Number(sum.pausedItems || 0);
  const verifyItems = Number(sum.needsVerificationItems || 0);
  const successRate = totalItems > 0 ? Math.round((publishedItems / totalItems) * 100) : 0;

  main.innerHTML = `${heading(
    '发布任务',
    '按发布批次统一管理即时与定时分发进度；点击任意批次进入查看该批次下所有作品的发布明细、改期或取消定时。',
    `<div style="display:flex;gap:10px;flex-wrap:wrap"><button type="button" class="secondary" data-action="publish-sync-page">${icon('retry')} 同步账号</button><a class="primary" href="#works">${icon('send')} 勾选成品发布</a></div>`
  )}
  ${!pub.settings?.apiKeyConfigured ? `<div class="inline-note" style="margin-bottom:18px">尚未配置蚁小二 API Key 与 ClientID。<a class="text-button" href="#settings">前往设置 →</a></div>` : ''}
  <div id="pub-scheduled-offline-slot">${renderScheduledOfflineWarningHtml(sum)}</div>
  <div class="publish-summary-grid is-five-cols">
    <button type="button" class="publish-stat-card is-scheduled is-clickable ${st.status === 'scheduled' ? 'is-selected' : ''}" data-action="publish-kpi-filter" data-filter="scheduled">
      <span class="pub-kpi-top"><span>定时待发</span><span>点击筛选 →</span></span>
      <div class="pub-kpi-val"><strong id="pub-stat-scheduled">${scheduledItems}</strong><small>项</small></div>
      <span class="pub-kpi-sub" id="pub-stat-scheduled-sub">${scheduledItems > 0 && nextScheduledAt ? `最近触发 ${formatScheduleShort(nextScheduledAt)}（${scheduleCountdownText(nextScheduledAt)}）` : `分布在 ${scheduledBatches} 个定时批次`}</span>
    </button>
    <button type="button" class="publish-stat-card is-active is-clickable ${st.status === 'active' ? 'is-selected' : ''}" data-action="publish-kpi-filter" data-filter="active">
      <span class="pub-kpi-top"><span>进行中子项</span><span>点击筛选 →</span></span>
      <div class="pub-kpi-val"><strong id="pub-stat-active">${sum.activeItems || 0}</strong><small>项</small></div>
      <span class="pub-kpi-sub" id="pub-stat-active-sub">分布在 ${sum.activeBatches || 0} 个进行中批次 · 共 ${sum.totalBatches || 0} 批</span>
    </button>
    <button type="button" class="publish-stat-card is-done is-clickable ${st.status === 'published' ? 'is-selected' : ''}" data-action="publish-kpi-filter" data-filter="published">
      <span class="pub-kpi-top"><span>已发布成功</span><span>点击筛选 →</span></span>
      <div class="pub-kpi-val"><strong id="pub-stat-published">${publishedItems}</strong><small id="pub-stat-published-total">/ ${totalItems}</small></div>
      <span class="pub-kpi-sub" id="pub-stat-published-sub">整体发布成功率 ${successRate}%</span>
    </button>
    <button type="button" class="publish-stat-card is-fail is-clickable ${st.status === 'failed' ? 'is-selected' : ''}" data-action="publish-kpi-filter" data-filter="failed">
      <span class="pub-kpi-top"><span>异常待处理</span><span>点击筛选 →</span></span>
      <div class="pub-kpi-val"><strong id="pub-stat-issues">${failedItems + pausedItems + verifyItems}</strong><small>项</small></div>
      <span class="pub-kpi-sub" id="pub-stat-issues-sub">失败 ${failedItems} · 暂停 ${pausedItems} · 待核实 ${verifyItems}</span>
    </button>
    <div class="publish-stat-card">
      <span class="pub-kpi-top"><span>蚁小二在线账号</span><span>${E(syncedText)}</span></span>
      <div class="pub-kpi-val"><strong>${onlineAccounts}</strong><small>/ ${totalAccounts}</small></div>
      <span class="pub-kpi-sub">${expiredAccounts ? `4 个平台 · ${expiredAccounts} 个登录已过期` : '小红书 / 抖音 / 视频号 / 快手'}</span>
    </div>
  </div>
  <div class="filter-tabs" role="group" aria-label="按批次状态筛选发布任务">
    ${[
      ['all', '全部批次'],
      ['scheduled', '定时待发'],
      ['active', '进行中'],
      ['published', '全部已发布'],
      ['partial', '部分已发布'],
      ['failed', '含失败 / 待核实'],
    ].map(([id, label]) =>
      `<button type="button" data-action="publish-filter-paged" data-filter="${id}" class="${st.status === id ? 'active' : ''}" aria-pressed="${st.status === id}">${label}<span class="pub-tab-num">${tc[id] != null ? tc[id] : '…'}</span></button>`
    ).join('')}
  </div>
  <div class="page-tools paged-tools pub-toolbar">
    <label class="search-field">${icon('search')}<input type="search" id="publish-search" aria-label="搜索批次号、机构、作品标题、数字人或账号" placeholder="搜索批次号、机构、作品标题、数字人或账号" value="${E(st.q)}"></label>
    <div class="paged-filters pub-filters">
      <select class="institution-filter" id="publish-platform-filter" data-search="false" aria-label="按平台筛选发布任务">
        <option value="">全部平台</option>
        ${PUBLISH_PLATFORMS.map(p => `<option value="${p.key}" ${st.platform === p.key ? 'selected' : ''}>${p.label}</option>`).join('')}
      </select>
      <select class="institution-filter" id="publish-person-filter" aria-label="按数字人筛选发布任务">${personFilterOptions(st.personId)}</select>
      <select class="institution-filter" id="publish-channel-filter" data-search="false" aria-label="按发布方式筛选">
        <option value="">全部通道/可见性</option>
        <option value="cloud" ${st.channel === 'cloud' ? 'selected' : ''}>云发布</option>
        <option value="local" ${st.channel === 'local' ? 'selected' : ''}>本机客户端</option>
        <option value="public" ${st.channel === 'public' ? 'selected' : ''}>公开发布</option>
        <option value="private" ${st.channel === 'private' ? 'selected' : ''}>私密发布</option>
      </select>
      <select class="institution-filter pub-sort-select" id="publish-sort-select" data-search="false" aria-label="批次排序方式">
        <option value="created:desc" ${st.sortBy === 'created' && st.sortOrder === 'desc' ? 'selected' : ''}>按创建时间（最新在前）</option>
        <option value="created:asc" ${st.sortBy === 'created' && st.sortOrder === 'asc' ? 'selected' : ''}>按创建时间（最早在前）</option>
        <option value="updated:desc" ${st.sortBy === 'updated' && st.sortOrder === 'desc' ? 'selected' : ''}>按最近更新（最新在前）</option>
        <option value="updated:asc" ${st.sortBy === 'updated' && st.sortOrder === 'asc' ? 'selected' : ''}>按最近更新（最早在前）</option>
        <option value="issues:desc" ${st.sortBy === 'issues' && st.sortOrder === 'desc' ? 'selected' : ''}>按异常数（最多在前）</option>
        <option value="issues:asc" ${st.sortBy === 'issues' && st.sortOrder === 'asc' ? 'selected' : ''}>按异常数（最少在前）</option>
        <option value="progress:asc" ${st.sortBy === 'progress' && st.sortOrder === 'asc' ? 'selected' : ''}>按完成进度（低→高）</option>
        <option value="progress:desc" ${st.sortBy === 'progress' && st.sortOrder === 'desc' ? 'selected' : ''}>按完成进度（高→低）</option>
        <option value="works:desc" ${st.sortBy === 'works' && st.sortOrder === 'desc' ? 'selected' : ''}>按作品数量（多→少）</option>
        <option value="works:asc" ${st.sortBy === 'works' && st.sortOrder === 'asc' ? 'selected' : ''}>按作品数量（少→多）</option>
      </select>
    </div>
  </div>
  <div id="publish-batches-container">${st.data ? '' : '<p class="subtle">正在加载发布批次…</p>'}</div>`;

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
  $('#publish-channel-filter').onchange = e => {
    st.channel = e.target.value;
    loadPublishBatchesPage(true);
  };
  $('#publish-sort-select').onchange = e => {
    const [field, order] = (e.target.value || 'created:desc').split(':');
    st.sortBy = field || 'created';
    st.sortOrder = order === 'asc' ? 'asc' : 'desc';
    loadPublishBatchesPage(true);
  };
}

// ---- Level 2: Single Batch Detail (#publish/<batchId>) ----
let activePublishWorkModal = null;
let activeMsgPopover = null;
let msgPopoverShowTimer = null;
let msgPopoverHideTimer = null;

function hidePublishMsgPopover(immediate = false) {
  clearTimeout(msgPopoverShowTimer);
  clearTimeout(msgPopoverHideTimer);
  const remove = () => {
    if (activeMsgPopover) {
      activeMsgPopover.remove();
      activeMsgPopover = null;
    }
  };
  if (immediate) remove();
  else msgPopoverHideTimer = setTimeout(remove, 160);
}

function showPublishMsgPopover(anchor) {
  const fullMsg = anchor?.dataset?.fullMsg || '';
  if (!fullMsg || fullMsg === '—') return;
  clearTimeout(msgPopoverHideTimer);
  clearTimeout(msgPopoverShowTimer);
  msgPopoverShowTimer = setTimeout(() => {
    if (!anchor.isConnected) return;
    hidePublishMsgPopover(true);
    const title = anchor.dataset.msgTitle || '进度与异常详情';
    const tone = anchor.dataset.msgTone || '';
    const pop = document.createElement('div');
    pop.className = `pub-msg-popover ${tone}`;
    pop.setAttribute('role', 'tooltip');
    pop.innerHTML = `<div class="pub-msg-popover-head"><strong>${E(title)}</strong><span>点击行内文字查看详情</span></div><div class="pub-msg-popover-body">${E(fullMsg)}</div>`;
    pop.addEventListener('mouseenter', () => clearTimeout(msgPopoverHideTimer));
    pop.addEventListener('mouseleave', () => hidePublishMsgPopover(false));
    document.body.append(pop);
    activeMsgPopover = pop;

    const r = anchor.getBoundingClientRect();
    const pr = pop.getBoundingClientRect();
    const margin = 12;
    let left = Math.max(margin, Math.min(r.left, window.innerWidth - pr.width - margin));
    let top = r.bottom + 8;
    if (top + pr.height > window.innerHeight - margin && r.top - pr.height - 8 > margin) {
      top = r.top - pr.height - 8;
    }
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
    pop.classList.add('is-visible');
  }, 120);
}

document.addEventListener('mouseover', e => {
  const trigger = e.target.closest('.pub-msg-trigger');
  if (trigger) showPublishMsgPopover(trigger);
});
document.addEventListener('mouseout', e => {
  const trigger = e.target.closest('.pub-msg-trigger');
  if (trigger && (!e.relatedTarget || (!trigger.contains(e.relatedTarget) && !activeMsgPopover?.contains(e.relatedTarget)))) {
    hidePublishMsgPopover(false);
  }
});
document.addEventListener('scroll', () => hidePublishMsgPopover(true), true);
document.addEventListener('keydown', e => { if (e.key === 'Escape') hidePublishMsgPopover(true); });

function renderPublishWorkModalContent(batchId, work, highlightItemId, openLogsSet) {
  const canUpdate = !window.hasPerm || window.hasPerm('publish.update');
  const durText = typeof formatVideoDuration === 'function' ? formatVideoDuration(work.duration) : '';
  const metaSub = [work.institutionName || '未关联机构', work.personName, durText].filter(Boolean).join(' · ');

  const summaryBar = `<div class="pub-modal-work-summary">
    <div class="pub-modal-work-meta">
      <strong>#${Number(work.order || 0)} ${E(work.title || '')}</strong>
      <span>${E(metaSub)} · 已发布 ${work.published} / ${work.total}${work.scheduled ? ` · 定时待发 ${work.scheduled}` : ''}${work.failed ? ` · 失败 ${work.failed}` : ''}${work.needsVerification ? ` · 待核实 ${work.needsVerification}` : ''}</span>
    </div>
    <div class="pub-modal-work-actions">
      ${canUpdate && (work.scheduled > 0 || work.missed > 0) ? `<button type="button" class="secondary pub-btn-sm" data-action="publish-reschedule-work" data-batch="${E(batchId)}" data-product-key="${E(work.productKey)}" data-scheduled-at="${E(work.nextScheduledAt || '')}">${icon('clock')} 改期</button>` : ''}
      ${canUpdate && work.scheduled > 0 ? `<button type="button" class="primary pub-btn-sm" data-action="publish-trigger-work-scheduled" data-batch="${E(batchId)}" data-product-key="${E(work.productKey)}">立即发布</button><button type="button" class="danger-button pub-btn-sm" data-action="publish-cancel-work-scheduled" data-batch="${E(batchId)}" data-product-key="${E(work.productKey)}">取消定时</button>` : ''}
      ${canUpdate && work.failed > 0 ? `<button type="button" class="primary pub-btn-sm" data-action="publish-retry-work" data-batch="${E(batchId)}" data-product-key="${E(work.productKey)}">${icon('retry')} 重试失败 (${work.failed})</button>` : ''}
      ${canUpdate && work.refreshableCount > 0 ? `<button type="button" class="secondary pub-btn-sm" data-action="publish-refresh-work" data-batch="${E(batchId)}" data-product-key="${E(work.productKey)}">${icon('retry')} 刷新状态</button>` : ''}
    </div>
  </div>`;

  const cardsHtml = (work.items || []).map(it => {
    const isHi = Boolean(highlightItemId && it.id === highlightItemId);
    const visText = it.visibility === 'private' ? (it.platform === 'channels' ? '草稿/私密' : '私密') : '公开';
    const stepText = it.step || PUBLISH_STATUS_TEXT[it.status] || it.status;
    const active = PUBLISH_ACTIVE_STATUSES.includes(it.status);
    const scheduled = it.status === 'scheduled';
    const published = it.status === 'published';
    const failed = it.status === 'failed';
    const paused = it.status === 'paused';
    const needsVerify = it.status === 'needs_verification';
    const canReschedule = scheduled || (failed && !itemHasRefreshableTid(it));
    const msgCls = failed ? 'is-error' : (needsVerify || paused) ? 'is-verify' : '';
    const events = it.events || [];
    const logsOpen = openLogsSet.has(it.id);
    const errMetaHtml = (failed || paused || needsVerify) && it.errorLabel
      ? `<div class="pub-err-meta"><span class="pub-err-badge is-${E(it.errorCategory || 'other')}">${E(it.errorLabel)}</span>${it.errorActionHint ? `<span class="pub-err-hint">${E(it.errorActionHint)}</span>` : ''}</div>`
      : '';
    const timeMeta = scheduled && it.scheduledAt
      ? `预定 ${formatScheduleDateTime(it.scheduledAt)}（${scheduleCountdownText(it.scheduledAt)}）`
      : `${dateText(it.publishedAt || it.updated)} · ${it.publishedAt ? '已发布' : '最近更新'}`;

    const logsHtml = logsOpen
      ? `<div class="pub-modal-inline-logs">
          ${events.length
            ? `<ul class="pub-event-list">${[...events].reverse().map(ev =>
                `<li class="${E(ev.kind || 'info')}"><time>${dateText(ev.time)}</time><span>${E(ev.message)}</span></li>`
              ).join('')}</ul>`
            : '<p class="subtle" style="margin:0">暂无执行记录。</p>'}
        </div>`
      : '';

    return `<article class="pub-modal-plat-card ${isHi ? 'is-highlight' : ''}" data-modal-item-id="${E(it.id)}">
      <div class="pub-modal-plat-head">
        <div class="pub-sub-account">
          <strong>${E(it.platformName)} · ${E(it.accountName || it.accountId)}</strong>
          <small>${visText} · ${it.channel === 'cloud' ? '云发布' : '本机'}${it.attempts ? ` · 第 ${it.attempts} 次尝试` : ''}</small>
        </div>
        <div class="pub-modal-plat-status">
          <span class="publish-chip ${publishChipClass(it.status, it)}">${active ? cleanupSpinner() : ''}${E(stepText)}</span>
          <small class="subtle">${E(timeMeta)}</small>
        </div>
      </div>
      <div class="pub-modal-plat-msg ${msgCls}">
        <p>${E(it.message || '暂无状态说明')}</p>
        ${it.message ? `<button type="button" class="text-button pub-copy-msg-btn" data-action="publish-copy-text" data-copy-text="${E(it.message)}" data-copy-label="状态说明">${icon('copy')} 复制</button>` : ''}
      </div>
      ${errMetaHtml}
      <div class="pub-modal-plat-foot">
        <div>
          ${it.taskSetId ? `<button type="button" class="pub-taskset-tag" data-action="publish-copy-taskset" data-copy-text="${E(it.taskSetId)}" title="点击复制远端单号">${icon('copy')} 单号：${E(it.taskSetId)}</button>` : (scheduled && it.scheduledAt ? `<span class="subtle">${icon('clock')} 预定：${E(formatScheduleDateTime(it.scheduledAt))}</span>` : '<span class="subtle">暂无远端任务单号</span>')}
        </div>
        <div class="pub-row-actions">
          ${it.publishUrl ? `<a class="text-button" href="${E(it.publishUrl)}" target="_blank" rel="noopener">查看作品 ${icon('arrow-up-right')}</a>` : ''}
          ${canUpdate && canReschedule ? `<button type="button" class="secondary pub-btn-xs" data-action="publish-reschedule-item" data-batch="${E(batchId)}" data-item="${E(it.id)}" data-scheduled-at="${E(it.scheduledAt || '')}" data-item-title="${E(`${it.platformName} · ${it.title || ''}`)}">改期</button>` : ''}
          ${canUpdate && scheduled ? `<button type="button" class="primary pub-btn-xs" data-action="publish-trigger-item-now" data-batch="${E(batchId)}" data-item="${E(it.id)}">立即发布</button><button type="button" class="danger-button pub-btn-xs" data-action="publish-cancel-item" data-batch="${E(batchId)}" data-item="${E(it.id)}">取消定时</button>` : ''}
          ${canUpdate && itemHasRefreshableTid(it) ? `<button type="button" class="secondary pub-btn-xs" data-action="publish-refresh-item" data-batch="${E(batchId)}" data-item="${E(it.id)}">刷新状态</button>` : ''}
          ${canUpdate && (failed || paused) ? `<button type="button" class="primary pub-btn-xs" data-action="publish-retry-item" data-batch="${E(batchId)}" data-item="${E(it.id)}" data-err-cat="${E(it.errorCategory || '')}">${paused ? '单独重试' : (it.errorCategory === 'schedule_missed' ? '立即补发' : '重试')}</button>` : ''}
          ${canUpdate && needsVerify ? `<button type="button" class="secondary pub-btn-xs" data-action="publish-confirm-submitted" data-batch="${E(batchId)}" data-item="${E(it.id)}" data-task-set-id="${E(it.taskSetId || '')}">填单号 / 标已发</button><button type="button" class="danger-button pub-btn-xs" data-action="publish-force-retry" data-batch="${E(batchId)}" data-item="${E(it.id)}">强制重发</button>` : ''}
          <button type="button" class="text-button" data-action="publish-modal-toggle-log" data-item="${E(it.id)}">${icon('text')} ${logsOpen ? '收起日志' : `日志 (${events.length})`}</button>
        </div>
      </div>
      ${logsHtml}
    </article>`;
  }).join('');

  return `${summaryBar}<div class="pub-modal-plat-list">${cardsHtml}</div>`;
}

function openPublishWorkDetailModal(batchId, work, highlightItemId = '') {
  hidePublishMsgPopover(true);
  if (activePublishWorkModal?.dialog) {
    if (activePublishWorkModal.dialog.open) activePublishWorkModal.dialog.close();
    activePublishWorkModal.dialog.remove();
    activePublishWorkModal = null;
  }
  const openLogs = new Set();
  const d = document.createElement('dialog');
  d.className = 'ui-confirm-dialog pub-work-detail-dialog';
  d.innerHTML = `<div class="ui-confirm-inner">
    <div class="ui-confirm-head">
      <h2>作品平台分发详情（${(work.items || []).length} 个平台）</h2>
      <button type="button" class="ui-confirm-close" data-close aria-label="关闭">${icon('close')}</button>
    </div>
    <div class="ui-confirm-body" data-work-modal-body>${renderPublishWorkModalContent(batchId, work, highlightItemId, openLogs)}</div>
    <div class="ui-confirm-foot">
      <button type="button" class="secondary" data-close>关闭</button>
    </div>
  </div>`;
  document.body.append(d);
  activePublishWorkModal = { dialog: d, batchId, productKey: work.productKey, highlightItemId, openLogs };

  const close = () => {
    if (d.open) d.close();
    d.remove();
    if (activePublishWorkModal?.dialog === d) activePublishWorkModal = null;
  };
  d.addEventListener('click', ev => { if (ev.target === d) close(); });
  d.addEventListener('cancel', () => {
    if (activePublishWorkModal?.dialog === d) activePublishWorkModal = null;
    d.remove();
  });
  d.querySelectorAll('[data-close]').forEach(b => { b.onclick = close; });
  d.showModal();
  if (typeof window.applyPagePermissions === 'function') window.applyPagePermissions();
  if (highlightItemId) {
    const targetCard = d.querySelector(`[data-modal-item-id="${CSS.escape(highlightItemId)}"]`);
    targetCard?.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
}

function syncActivePublishWorkModal() {
  if (!activePublishWorkModal || !activePublishWorkModal.dialog?.isConnected) return;
  const dp = pagerState.publishDetail;
  if (dp.mode !== 'works' || dp.batchId !== activePublishWorkModal.batchId) return;
  const work = (dp.data?.items || []).find(w => w.productKey === activePublishWorkModal.productKey);
  if (!work) return;
  const body = activePublishWorkModal.dialog.querySelector('[data-work-modal-body]');
  if (body) {
    body.innerHTML = renderPublishWorkModalContent(
      activePublishWorkModal.batchId,
      work,
      activePublishWorkModal.highlightItemId,
      activePublishWorkModal.openLogs
    );
    if (typeof window.applyPagePermissions === 'function') window.applyPagePermissions();
  }
}

function openPublishEventLogModal(batchId, item) {
  hidePublishMsgPopover(true);
  const events = item?.events || [];
  const stepText = item.step || PUBLISH_STATUS_TEXT[item.status] || item.status;
  const msgCls = item.status === 'failed' ? 'is-error' : item.status === 'needs_verification' ? 'is-verify' : '';
  const listHtml = events.length
    ? `<ul class="pub-event-list">${[...events].reverse().map(ev =>
        `<li class="${E(ev.kind || 'info')}"><time>${dateText(ev.time)}</time><span>${E(ev.message)}</span></li>`
      ).join('')}</ul>`
    : '<p class="subtle">暂无执行记录。</p>';
  const d = document.createElement('dialog');
  d.className = 'ui-confirm-dialog pub-log-dialog';
  d.innerHTML = `<div class="ui-confirm-inner">
    <div class="ui-confirm-head">
      <h2>发布详情与日志 · ${E(item.platformName || item.platform)}（${E(item.accountName || item.accountId)}）</h2>
      <button type="button" class="ui-confirm-close" data-close aria-label="关闭">${icon('close')}</button>
    </div>
    <div class="ui-confirm-body">
      <div class="pub-log-meta-head">
        <span>作品：<strong>${E(item.title || '')}</strong></span>
        <span class="publish-chip ${publishChipClass(item.status, item)}">${E(stepText)}</span>
      </div>
      ${item.message ? `<div class="pub-modal-plat-msg ${msgCls}" style="margin-bottom:14px"><p>${E(item.message)}</p><button type="button" class="text-button pub-copy-msg-btn" data-action="publish-copy-text" data-copy-text="${E(item.message)}" data-copy-label="状态说明">${icon('copy')} 复制全文</button></div>` : ''}
      ${item.taskSetId ? `<p class="subtle" style="margin:0 0 12px">远端单号：<button type="button" class="pub-taskset-tag" data-action="publish-copy-taskset" data-copy-text="${E(item.taskSetId)}">${icon('copy')} ${E(item.taskSetId)}</button></p>` : ''}
      <div class="pub-log-section-title">执行时间线（${events.length} 条）</div>
      ${listHtml}
    </div>
    <div class="ui-confirm-foot">
      <button type="button" class="secondary" data-close>关闭</button>
    </div>
  </div>`;
  document.body.append(d);
  const close = () => { if (d.open) d.close(); d.remove(); };
  d.addEventListener('click', ev => { if (ev.target === d) close(); });
  d.querySelectorAll('[data-close]').forEach(b => { b.onclick = close; });
  d.showModal();
}

function openPublishSnapshotPreviewModal(work) {
  const d = document.createElement('dialog');
  d.className = 'ui-confirm-dialog pub-log-dialog';
  const coverSrc = work.coverThumb || work.cover || work.coverUrl || '';
  d.innerHTML = `<div class="ui-confirm-inner">
    <div class="ui-confirm-head">
      <h2>发布文案快照（原成品已清理）</h2>
      <button type="button" class="ui-confirm-close" data-close aria-label="关闭">${icon('close')}</button>
    </div>
    <div class="ui-confirm-body">
      <div class="pub-snapshot-grid">
        <div class="pub-snapshot-cover">${coverSrc ? `<img src="${E(coverSrc)}" alt="">` : icon('video')}</div>
        <div style="min-width:0">
          <h3 style="margin:0 0 6px;font-size:15px">${E(work.title || '')}</h3>
          <p class="subtle" style="margin:0 0 10px">${E([work.institutionName, work.personName].filter(Boolean).join(' · '))}</p>
          <pre class="pub-snapshot-copy">${E(work.description || '无文案记录')}</pre>
        </div>
      </div>
    </div>
    <div class="ui-confirm-foot">
      <button type="button" class="secondary" data-close>关闭</button>
    </div>
  </div>`;
  document.body.append(d);
  const close = () => { if (d.open) d.close(); d.remove(); };
  d.addEventListener('click', ev => { if (ev.target === d) close(); });
  d.querySelectorAll('[data-close]').forEach(b => { b.onclick = close; });
  d.showModal();
}

function publishDetailMediaAttrs(obj, batchId) {
  if (obj.video) {
    return workPlayerTriggerAttrs({
      taskId: obj.taskId,
      index: obj.index,
      version: obj.version || 'original',
      title: obj.title,
      institutionName: obj.institutionName,
      personName: obj.personName,
      video: obj.video,
      videoPreview: obj.videoPreview || '',
      cover: obj.cover || obj.coverUrl || '',
      coverThumb: obj.coverThumb || obj.coverUrl || '',
      package: obj.package || '',
      key: obj.productKey || makeProductKey(obj.taskId, obj.index, obj.version),
    }, 'play-work');
  }
  return `data-action="publish-preview-snapshot" data-batch="${E(batchId)}" data-product-key="${E(obj.productKey || '')}"`;
}

async function loadPublishBatchDetail(resetPage = false) {
  const dp = pagerState.publishDetail;
  if (!dp.batchId) return;
  if (resetPage) dp.page = 1;
  const seq = ++dp.seq;
  const qs = new URLSearchParams({
    mode: dp.mode || 'works',
    page: String(dp.page),
    pageSize: String(dp.pageSize),
    status: dp.status || 'all',
    platform: dp.platform || '',
    personId: dp.personId || '',
    q: dp.q || '',
    sortBy: dp.sortBy || 'order',
    sortOrder: dp.sortOrder || 'asc',
  });
  try {
    const data = await api(`/api/publish/batches/${encodeURIComponent(dp.batchId)}/items?` + qs.toString());
    if (seq !== dp.seq) return;
    dp.data = data;
    dp.page = data.page;
    if (route === 'publish' && selectedPublishBatchId === dp.batchId) {
      paintPublishBatchDetail();
      syncActivePublishWorkModal();
    }
  } catch (err) {
    if (route === 'publish' && selectedPublishBatchId === dp.batchId) {
      const host = $('#publish-detail-body');
      if (host) {
        host.innerHTML = emptyState(
          '无法读取该发布批次',
          err.message || '该批次可能已被删除。',
          '<a class="primary" href="#publish">返回发布批次列表</a>'
        );
      }
    }
  }
}

function paintPublishBatchDetailHeader(batch) {
  const host = $('#publish-detail-header');
  if (!host || !batch) return;
  const s = batch.summary || {};
  const totalC = Number(s.total || 0);
  const pubC = Number(s.published || 0);
  const actC = Number(s.active || 0);
  const schedC = Number(s.scheduled || 0);
  const nextSched = s.nextScheduledAt || null;
  const failC = Number(s.failed || 0);
  const pausedC = Number(s.paused || 0);
  const verifyC = Number(s.needsVerification || 0);
  const workC = Number(s.workCount || 0);
  const refreshable = Number(s.refreshableCount || 0);
  const okPct = totalC ? (pubC / totalC) * 100 : 0;
  const actPct = totalC ? (actC / totalC) * 100 : 0;
  const schedPct = totalC ? (schedC / totalC) * 100 : 0;
  const failPct = totalC ? ((failC + pausedC + verifyC) / totalC) * 100 : 0;
  const statusLabel = PUBLISH_BATCH_STATUS_TEXT[s.status] || PUBLISH_STATUS_TEXT[s.status] || s.status;
  const canUpdate = !window.hasPerm || window.hasPerm('publish.update');
  const canDelete = !window.hasPerm || window.hasPerm('publish.delete');
  const instText = (batch.institutions || []).length ? `涉及机构：${batch.institutions.join('、')}` : '';
  const breakers = batch.platformCircuitBreakers || {};
  const trippedBanners = Object.entries(breakers)
    .filter(([, info]) => info && info.tripped)
    .map(([pkey, info]) => {
      const pMeta = (batch.platforms || []).find(p => p.platform === pkey);
      const pLabel = pMeta?.platformName || PUBLISH_PLATFORMS.find(p => p.key === pkey)?.label || pkey;
      const pPaused = Number(pMeta?.paused ?? info.pausedCount ?? 0);
      return `<div class="pub-circuit-banner" role="alert">
        <div class="pub-circuit-banner-text">
          <strong>${E(pLabel)}风控熔断已触发${pPaused ? `（已暂停剩余 ${pPaused} 条）` : ''}</strong>
          <span>${E(info.reason || `${pLabel}连续多个账号触发风控验证，已暂停该平台剩余排队任务。请检查代理或完成创作者中心验证后再恢复。`)}</span>
        </div>
        ${canUpdate ? `<button type="button" class="primary pub-btn-sm" data-action="publish-resume-platform" data-batch="${E(batch.id)}" data-platform="${E(pkey)}">解除熔断并继续发布</button>` : ''}
      </div>`;
    }).join('');

  host.innerHTML = `<div class="pub-detail-top">
    <div class="pub-detail-title-wrap">
      <h1>
        <span>发布批次 #${E(batch.id.slice(0, 6))}</span>
        <span class="publish-chip ${publishChipClass(s.status)}">${actC > 0 ? cleanupSpinner() : ''}${E(statusLabel)}</span>
        <span class="publish-chip is-outline">${batch.channel === 'cloud' ? '云发布' : '本机客户端'}</span>
        <span class="publish-chip is-outline">${batch.visibility === 'public' ? '公开发布' : '私密发布'}</span>
        ${batch.aiDeclaration ? '<span class="publish-chip is-outline">含 AI 声明</span>' : ''}
      </h1>
      <div class="pub-detail-meta">
        <span>${icon('clock')} 创建于 ${dateText(batch.created)}</span>
        ${schedC > 0 && nextSched ? `<span class="pub-txt-sched">下次定时触发：${E(formatScheduleDateTime(nextSched))}（${E(scheduleCountdownText(nextSched))}）</span>` : ''}
        <span>最近更新 ${dateText(batch.updated)}</span>
        ${batch.createdByName ? `<span>${icon('person')} 发起人：${E(batch.createdByName)}</span>` : ''}
        ${instText ? `<span>${E(instText)}</span>` : ''}
      </div>
    </div>
    <div class="pub-detail-actions">
      ${canUpdate && schedC > 0 ? `<button type="button" class="danger-button" data-action="publish-cancel-batch-scheduled" data-batch="${E(batch.id)}">取消全部定时 (${schedC})</button>` : ''}
      ${canUpdate && failC > 0 ? `<button type="button" class="primary" data-action="publish-retry-batch" data-batch="${E(batch.id)}">${icon('retry')} 批量重试失败 (${failC})</button>` : ''}
      ${canUpdate && refreshable > 0 ? `<button type="button" class="secondary" data-action="publish-refresh-batch" data-batch="${E(batch.id)}">${icon('retry')} 同步蚁小二状态 (${refreshable})</button>` : ''}
      ${canDelete && actC === 0 && schedC === 0 ? `<button type="button" class="danger-button" data-action="publish-delete-batch" data-batch="${E(batch.id)}">${icon('trash')} 删除批次记录</button>` : ''}
    </div>
  </div>
  ${trippedBanners}
  <div class="pub-progress-track is-tall" aria-label="批次完成进度 ${s.progressPercent || 0}%">
    <div class="pub-seg-ok" style="width:${okPct}%"></div>
    <div class="pub-seg-active" style="width:${actPct}%"></div>
    <div class="pub-seg-scheduled" style="width:${schedPct}%"></div>
    <div class="pub-seg-fail" style="width:${failPct}%"></div>
  </div>
  <div class="pub-detail-metrics">
    <div class="pub-mini-stat"><span>包含作品</span><strong>${workC} 条</strong></div>
    <div class="pub-mini-stat is-scheduled"><span>定时待发</span><strong>${schedC}</strong></div>
    <div class="pub-mini-stat is-ok"><span>已发布成功</span><strong>${pubC}</strong></div>
    <div class="pub-mini-stat is-active"><span>进行中</span><strong>${actC}</strong></div>
    <div class="pub-mini-stat is-fail"><span>发布失败</span><strong>${failC}</strong></div>
    <div class="pub-mini-stat is-verify"><span>${pausedC ? '暂停 / 待核实' : '待核实'}</span><strong>${pausedC ? `${pausedC} / ${verifyC}` : verifyC}</strong></div>
  </div>`;
}

function syncPublishDetailFilterOptions(batch) {
  const dp = pagerState.publishDetail;
  const platSel = $('#publish-detail-platform');
  if (platSel && batch?.platforms) {
    const sig = batch.platforms.map(p => p.platform).join(',');
    if (platSel.dataset.optSig !== sig) {
      platSel.dataset.optSig = sig;
      platSel.innerHTML = `<option value="">全部平台</option>` + batch.platforms.map(p =>
        `<option value="${E(p.platform)}" ${dp.platform === p.platform ? 'selected' : ''}>${E(p.platformName)}</option>`
      ).join('');
      platSel.value = dp.platform || '';
    }
  }
  const personSel = $('#publish-detail-person');
  if (personSel && batch?.people) {
    const sig = batch.people.map(p => p.id).join(',');
    if (personSel.dataset.optSig !== sig) {
      personSel.dataset.optSig = sig;
      personSel.innerHTML = `<option value="">全部数字人</option>` + batch.people.filter(p => p.id).map(p =>
        `<option value="${E(p.id)}" ${dp.personId === p.id ? 'selected' : ''}>${E(p.name)}</option>`
      ).join('');
      personSel.value = dp.personId || '';
    }
  }
  const sortSel = $('#publish-detail-sort');
  if (sortSel) {
    const wantPlatOpt = dp.mode === 'items';
    const hasPlatAsc = Boolean(sortSel.querySelector('option[value="platform:asc"]'));
    const hasPlatDesc = Boolean(sortSel.querySelector('option[value="platform:desc"]'));
    if (wantPlatOpt && !hasPlatAsc) {
      sortSel.insertAdjacentHTML('beforeend', '<option value="platform:asc">按目标平台（正序）</option>');
    } else if (!wantPlatOpt && hasPlatAsc) {
      sortSel.querySelector('option[value="platform:asc"]').remove();
    }
    if (wantPlatOpt && !hasPlatDesc) {
      sortSel.insertAdjacentHTML('beforeend', '<option value="platform:desc">按目标平台（倒序）</option>');
    } else if (!wantPlatOpt && hasPlatDesc) {
      sortSel.querySelector('option[value="platform:desc"]').remove();
    }
    const targetVal = `${dp.sortBy}:${dp.sortOrder}`;
    if ([...sortSel.options].some(o => o.value === targetVal)) sortSel.value = targetVal;
  }
}

function paintPublishBatchDetail() {
  const host = $('#publish-detail-body');
  if (!host) return;
  const dp = pagerState.publishDetail;
  const data = dp.data;
  if (!data) {
    host.innerHTML = '<p class="subtle">正在加载该批次作品列表…</p>';
    return;
  }

  const batch = data.batch;
  paintPublishBatchDetailHeader(batch);
  syncPublishDetailFilterOptions(batch);

  const isWorksMode = dp.mode === 'works';
  const tc = data.tabCounts || {};
  main.querySelectorAll('[data-action="publish-detail-status"]').forEach(b => {
    const f = b.dataset.filter || 'all';
    const active = dp.status === f;
    b.classList.toggle('active', active);
    b.setAttribute('aria-pressed', String(active));
    if (f === 'all') {
      const lbl = b.querySelector('.pub-tab-label');
      if (lbl) lbl.textContent = isWorksMode ? '全部作品' : '全部子项';
    }
    const numEl = b.querySelector('.pub-tab-num');
    if (numEl && tc[f] != null) numEl.textContent = String(tc[f]);
  });
  main.querySelectorAll('[data-action="publish-detail-mode"]').forEach(b => {
    const active = b.dataset.mode === dp.mode;
    b.classList.toggle('active', active);
    b.setAttribute('aria-pressed', String(active));
  });

  const rows = data.items || [];
  const hasFilter = Boolean(dp.status !== 'all' || dp.platform || dp.personId || (dp.q || '').trim());
  const canUpdate = !window.hasPerm || window.hasPerm('publish.update');

  // Bulk bar for selected works or items
  const selectedKeys = [...dp.selected];
  const visibleByKey = new Map(rows.map(r => [isWorksMode ? r.productKey : r.id, r]));
  let selFail = 0, selRef = 0;
  selectedKeys.forEach(k => {
    const r = visibleByKey.get(k);
    if (!r) return;
    if (isWorksMode) {
      selFail += Number(r.failed || 0);
      selRef += Number(r.refreshableCount || 0);
    } else {
      if (r.status === 'failed') selFail += 1;
      if (r.taskSetId && r.status !== 'published') selRef += 1;
    }
  });
  const hasOffPageSel = selectedKeys.some(k => !visibleByKey.has(k));
  const bulkBarHtml = selectedKeys.length > 0
    ? `<div class="pub-bulk-bar">
        <span>已勾选 <strong>${selectedKeys.length}</strong> ${isWorksMode ? '条作品' : '条发布子项'}</span>
        <div class="pub-bulk-actions">
          ${canUpdate && (selFail > 0 || hasOffPageSel) ? `<button type="button" class="primary pub-btn-sm" data-action="publish-bulk-retry-detail">${icon('retry')} 重试选中失败${isWorksMode ? '平台' : '项'}${selFail ? ` (${selFail})` : ''}</button>` : ''}
          ${canUpdate && (selRef > 0 || hasOffPageSel) ? `<button type="button" class="secondary pub-btn-sm" data-action="publish-bulk-refresh-detail">${icon('retry')} 刷新选中状态${selRef ? ` (${selRef})` : ''}</button>` : ''}
          <button type="button" class="text-button" data-action="publish-clear-detail-selection">取消选择</button>
        </div>
      </div>`
    : '';

  if (!rows.length) {
    host.innerHTML = bulkBarHtml + emptyState(
      hasFilter ? '当前筛选下没有匹配内容' : '该批次暂无发布作品',
      hasFilter ? '尝试切换状态、平台、数字人或清空搜索关键词。' : '返回批次列表查看其他发布批次。',
      hasFilter ? '<button type="button" class="secondary" data-action="publish-reset-detail-filters">清空筛选条件</button>' : ''
    );
    return;
  }

  const renderPlatformItemActions = (it, smallCls = 'pub-btn-xs') => {
    const scheduled = it.status === 'scheduled';
    const published = it.status === 'published';
    const failed = it.status === 'failed';
    const paused = it.status === 'paused';
    const needsVerify = it.status === 'needs_verification';
    const canReschedule = scheduled || (failed && !itemHasRefreshableTid(it));
    const evCount = (it.events || []).length;
    return `<div class="pub-row-actions">
      ${it.publishUrl ? `<a class="text-button" href="${E(it.publishUrl)}" target="_blank" rel="noopener">查看作品 ${icon('arrow-up-right')}</a>` : ''}
      ${canUpdate && canReschedule ? `<button type="button" class="secondary ${smallCls}" data-action="publish-reschedule-item" data-batch="${E(batch.id)}" data-item="${E(it.id)}" data-scheduled-at="${E(it.scheduledAt || '')}" data-item-title="${E(`${it.platformName} · ${it.title || ''}`)}">改期</button>` : ''}
      ${canUpdate && scheduled ? `<button type="button" class="primary ${smallCls}" data-action="publish-trigger-item-now" data-batch="${E(batch.id)}" data-item="${E(it.id)}">立即发</button><button type="button" class="danger-button ${smallCls}" data-action="publish-cancel-item" data-batch="${E(batch.id)}" data-item="${E(it.id)}">取消</button>` : ''}
      ${canUpdate && itemHasRefreshableTid(it) ? `<button type="button" class="secondary ${smallCls}" data-action="publish-refresh-item" data-batch="${E(batch.id)}" data-item="${E(it.id)}">刷新状态</button>` : ''}
      ${canUpdate && (failed || paused) ? `<button type="button" class="primary ${smallCls}" data-action="publish-retry-item" data-batch="${E(batch.id)}" data-item="${E(it.id)}" data-err-cat="${E(it.errorCategory || '')}">${paused ? '单独重试' : (it.errorCategory === 'schedule_missed' ? '立即补发' : '重试')}</button>` : ''}
      ${canUpdate && needsVerify ? `<button type="button" class="secondary ${smallCls}" data-action="publish-confirm-submitted" data-batch="${E(batch.id)}" data-item="${E(it.id)}" data-task-set-id="${E(it.taskSetId || '')}">填单号 / 标已发</button><button type="button" class="danger-button ${smallCls}" data-action="publish-force-retry" data-batch="${E(batch.id)}" data-item="${E(it.id)}">强制重发</button>` : ''}
      <button type="button" class="text-button" data-action="publish-view-log" data-batch="${E(batch.id)}" data-item="${E(it.id)}">${icon('text')} 日志 (${evCount})</button>
    </div>`;
  };

  let tableHtml = '';
  if (isWorksMode) {
    const pageAllChecked = rows.length > 0 && rows.every(w => dp.selected.has(w.productKey));
    const bodyHtml = rows.map(w => {
      const isSel = dp.selected.has(w.productKey);
      const coverSrc = w.coverThumb || w.cover || w.coverUrl || '';
      const mediaAttrs = publishDetailMediaAttrs(w, batch.id);
      const durText = typeof formatVideoDuration === 'function' ? formatVideoDuration(w.duration) : '';
      const metaSub = [w.institutionName || '未关联机构', w.personName, durText].filter(Boolean).join(' · ');

      const platChips = (w.items || []).map(it => {
        const reviewing = typeof isPublishItemReviewing === 'function' && isPublishItemReviewing(it);
        const schedShort = it.scheduledAt ? formatScheduleShort(it.scheduledAt) : '';
        const sym = it.status === 'published'
          ? '✓'
          : it.status === 'scheduled'
            ? `定时${schedShort ? ' ' + schedShort : ''}`
            : it.status === 'cancelled'
              ? '已取消'
              : it.status === 'failed'
                ? (it.errorCategory === 'schedule_missed' ? '已错过' : '失败')
                : it.status === 'needs_verification'
                  ? '待核实'
                  : reviewing
                    ? '审核中'
                    : (PUBLISH_STATUS_TEXT[it.status] || it.step || it.status);
        const titleTip = `点击查看 ${it.platformName}（${it.accountName || it.accountId}）详情`;
        return `<button type="button" class="publish-chip is-clickable ${publishChipClass(it.status, it)}" data-action="publish-open-work-modal" data-product-key="${E(w.productKey)}" data-highlight-item="${E(it.id)}" title="${E(titleTip)}">${E(it.platformName)} ${E(sym)}</button>`;
      }).join('');

      const overallLabel = w.overall === 'published'
        ? '已发布'
        : w.overall === 'scheduled'
          ? '定时待发'
          : w.overall === 'cancelled'
            ? '已取消'
            : w.overall === 'running'
              ? '发布中'
              : w.overall === 'partial'
                ? '部分发布'
                : w.overall === 'paused'
                  ? '风控暂停'
                  : w.overall === 'needs_verification'
                    ? '待核实'
                    : '发布失败';
      const msgCls = w.highlightStatus === 'failed' ? 'is-error' : (w.highlightStatus === 'needs_verification' || w.highlightStatus === 'paused') ? 'is-verify' : '';
      const focusItem = (w.items || []).find(x => x.status === 'needs_verification')
        || (w.items || []).find(x => x.status === 'failed')
        || (w.items || []).find(x => x.status === 'paused')
        || (w.items || []).find(x => PUBLISH_ACTIVE_STATUSES.includes(x.status))
        || (w.items || []).find(x => x.status === 'scheduled')
        || (w.items || [])[0];
      const errBadge = w.highlightErrorLabel
        ? `<span class="pub-err-badge is-${E(w.highlightErrorCategory || 'other')}">${E(w.highlightErrorLabel)}</span> `
        : '';
      const msgTitle = focusItem
        ? `${focusItem.platformName} · ${focusItem.errorLabel || focusItem.step || PUBLISH_STATUS_TEXT[focusItem.status] || focusItem.status}`
        : '最新状态说明';
      const msgHtml = w.highlightMessage
        ? `<button type="button" class="pub-msg-trigger pub-msg-line ${msgCls}" data-action="publish-open-work-modal" data-product-key="${E(w.productKey)}" data-highlight-item="${E(focusItem?.id || '')}" data-full-msg="${E(w.highlightMessage)}" data-msg-title="${E(msgTitle)}" data-msg-tone="${E(msgCls)}">${errBadge}${E(w.highlightMessage)}</button>`
        : '<span class="subtle">—</span>';

      return `<tr class="pub-main-row ${isSel ? 'is-selected' : ''}">
        <td class="pub-col-check"><input type="checkbox" class="pub-row-check" data-publish-detail-check="${E(w.productKey)}" ${isSel ? 'checked' : ''} aria-label="勾选作品 ${E(w.title)}"></td>
        <td data-label="作品信息">
          <div class="pub-work-cell">
            <button type="button" class="pub-work-thumb" ${mediaAttrs} aria-label="播放预览 ${E(w.title)}">
              ${coverSrc ? `<img src="${E(coverSrc)}" alt="" loading="lazy" decoding="async">` : icon('video')}
              <span class="pub-work-play">${icon('play')}</span>
            </button>
            <div class="pub-work-text">
              <button type="button" class="pub-work-title-btn" ${mediaAttrs} title="${E(w.title)}">#${Number(w.order || 0)} ${E(w.title)}</button>
              <div class="pub-cell-sub" title="${E(metaSub)}">${E(metaSub)}</div>
            </div>
          </div>
        </td>
        <td data-label="平台分发状态"><div class="pub-platform-chips">${platChips}</div></td>
        <td data-label="发布状态">
          <span class="publish-chip ${publishChipClass(w.overall)}">${w.active > 0 ? cleanupSpinner() : ''}${E(overallLabel)} · ${w.published}/${w.total}</span>
        </td>
        <td data-label="最新进度 / 异常">${msgHtml}</td>
        <td data-label="最近更新">
          <div class="pub-time-cell">
            <strong>${w.scheduled > 0 && w.nextScheduledAt ? E(formatScheduleShort(w.nextScheduledAt)) : dateText(w.updated)}</strong>
            <span>${w.scheduled > 0 && w.nextScheduledAt ? E(`定时 · ${scheduleCountdownText(w.nextScheduledAt)}`) : `${w.total} 个平台`}</span>
          </div>
        </td>
        <td class="pub-col-actions" data-label="操作">
          <div class="pub-row-actions">
            ${canUpdate && (w.scheduled > 0 || w.missed > 0) ? `<button type="button" class="secondary pub-btn-sm" data-action="publish-reschedule-work" data-batch="${E(batch.id)}" data-product-key="${E(w.productKey)}" data-scheduled-at="${E(w.nextScheduledAt || '')}">改期</button>` : ''}
            ${canUpdate && w.scheduled > 0 ? `<button type="button" class="primary pub-btn-sm" data-action="publish-trigger-work-scheduled" data-batch="${E(batch.id)}" data-product-key="${E(w.productKey)}">立即发</button>` : ''}
            ${canUpdate && w.failed > 0 ? `<button type="button" class="primary pub-btn-sm" data-action="publish-retry-work" data-batch="${E(batch.id)}" data-product-key="${E(w.productKey)}">${w.missed > 0 && w.missed === w.failed ? '立即补发' : '重试失败'}</button>` : ''}
            ${canUpdate && w.refreshableCount > 0 && w.failed === 0 && w.scheduled === 0 ? `<button type="button" class="secondary pub-btn-sm" data-action="publish-refresh-work" data-batch="${E(batch.id)}" data-product-key="${E(w.productKey)}">刷新</button>` : ''}
            <button type="button" class="secondary pub-btn-sm" data-action="publish-open-work-modal" data-product-key="${E(w.productKey)}">明细 (${w.total})</button>
          </div>
        </td>
      </tr>`;
    }).join('');

    tableHtml = `<div class="pub-table-wrap">
      <table class="pub-table pub-works-table" aria-label="本批次作品列表">
        <colgroup>
          <col style="width:44px">
          <col style="width:27%">
          <col style="width:17%">
          <col style="width:120px">
          <col>
          <col style="width:108px">
          <col style="width:188px">
        </colgroup>
        <thead>
          <tr>
            <th><input type="checkbox" class="pub-row-check" data-publish-detail-check-all ${pageAllChecked ? 'checked' : ''} aria-label="全选本页作品"></th>
            <th>${pubSortHeaderHtml('作品信息', 'title', dp.sortBy, dp.sortOrder, 'publish-detail-sort')}</th>
            <th>平台分发状态（点击查看）</th>
            <th>${pubSortHeaderHtml('发布状态', 'status', dp.sortBy, dp.sortOrder, 'publish-detail-sort')}</th>
            <th>最新进度 / 异常摘要</th>
            <th>${pubSortHeaderHtml('最近更新', 'updated', dp.sortBy, dp.sortOrder, 'publish-detail-sort')}</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>${bodyHtml}</tbody>
      </table>
    </div>`;
  } else {
    const pageAllChecked = rows.length > 0 && rows.every(it => dp.selected.has(it.id));
    const bodyHtml = rows.map(it => {
      const isSel = dp.selected.has(it.id);
      const coverSrc = it.coverThumb || it.cover || it.coverUrl || '';
      const mediaAttrs = publishDetailMediaAttrs(it, batch.id);
      const visText = it.visibility === 'private' ? (it.platform === 'channels' ? '草稿/私密' : '私密') : '公开';
      const stepText = it.step || PUBLISH_STATUS_TEXT[it.status] || it.status;
      const active = PUBLISH_ACTIVE_STATUSES.includes(it.status);
      const itMsgCls = it.status === 'failed' ? 'is-error' : (it.status === 'needs_verification' || it.status === 'paused') ? 'is-verify' : '';
      const metaSub = [it.institutionName || '未关联机构', it.personName].filter(Boolean).join(' · ');
      const itErrBadge = it.errorLabel
        ? `<span class="pub-err-badge is-${E(it.errorCategory || 'other')}">${E(it.errorLabel)}</span> `
        : '';
      const msgTitle = `${it.platformName} · ${it.errorLabel || stepText}`;
      const itMsgHtml = it.message
        ? `<button type="button" class="pub-msg-trigger pub-msg-line ${itMsgCls}" data-action="publish-view-log" data-batch="${E(batch.id)}" data-item="${E(it.id)}" data-full-msg="${E(it.message)}" data-msg-title="${E(msgTitle)}" data-msg-tone="${E(itMsgCls)}">${itErrBadge}${E(it.message)}</button>`
        : '<span class="subtle">—</span>';

      return `<tr class="pub-main-row ${isSel ? 'is-selected' : ''}">
        <td class="pub-col-check"><input type="checkbox" class="pub-row-check" data-publish-detail-check="${E(it.id)}" ${isSel ? 'checked' : ''} aria-label="勾选 ${E(it.title)}"></td>
        <td data-label="作品信息">
          <div class="pub-work-cell">
            <button type="button" class="pub-work-thumb" ${mediaAttrs} aria-label="播放预览 ${E(it.title)}">
              ${coverSrc ? `<img src="${E(coverSrc)}" alt="" loading="lazy" decoding="async">` : icon('video')}
              <span class="pub-work-play">${icon('play')}</span>
            </button>
            <div class="pub-work-text">
              <button type="button" class="pub-work-title-btn" ${mediaAttrs} title="${E(it.title)}">#${Number(it.order || 0)} ${E(it.title)}</button>
              <div class="pub-cell-sub" title="${E(metaSub)}">${E(metaSub)}</div>
            </div>
          </div>
        </td>
        <td data-label="平台与账号">
          <div class="pub-sub-account">
            <strong>${E(it.platformName)} · ${E(it.accountName || it.accountId)}</strong>
            <small>${visText}${it.attempts ? ` · 第 ${it.attempts} 次尝试` : ''}</small>
          </div>
        </td>
        <td data-label="当前状态">
          <span class="publish-chip ${publishChipClass(it.status, it)}">${active ? cleanupSpinner() : ''}${E(stepText)}</span>
        </td>
        <td data-label="进度说明 / 单号">
          ${itMsgHtml}
          ${it.taskSetId ? `<button type="button" class="pub-taskset-tag" data-action="publish-copy-taskset" data-copy-text="${E(it.taskSetId)}" title="点击复制远端单号">${icon('copy')} ${E(it.taskSetId)}</button>` : ''}
        </td>
        <td data-label="更新时间">
          <div class="pub-time-cell">
            <strong>${it.status === 'scheduled' && it.scheduledAt ? E(formatScheduleShort(it.scheduledAt)) : dateText(it.publishedAt || it.updated)}</strong>
            <span>${it.status === 'scheduled' && it.scheduledAt ? E(`定时 · ${scheduleCountdownText(it.scheduledAt)}`) : (it.publishedAt ? '已发布' : '最近更新')}</span>
          </div>
        </td>
        <td class="pub-col-actions" data-label="操作">${renderPlatformItemActions(it)}</td>
      </tr>`;
    }).join('');

    tableHtml = `<div class="pub-table-wrap">
      <table class="pub-table pub-items-table" aria-label="本批次平台发布明细">
        <colgroup>
          <col style="width:44px">
          <col style="width:24%">
          <col style="width:15%">
          <col style="width:136px">
          <col>
          <col style="width:108px">
          <col style="width:228px">
        </colgroup>
        <thead>
          <tr>
            <th><input type="checkbox" class="pub-row-check" data-publish-detail-check-all ${pageAllChecked ? 'checked' : ''} aria-label="全选本页子项"></th>
            <th>${pubSortHeaderHtml('作品信息', 'title', dp.sortBy, dp.sortOrder, 'publish-detail-sort')}</th>
            <th>${pubSortHeaderHtml('平台与账号', 'platform', dp.sortBy, dp.sortOrder, 'publish-detail-sort')}</th>
            <th>${pubSortHeaderHtml('当前状态', 'status', dp.sortBy, dp.sortOrder, 'publish-detail-sort')}</th>
            <th>进度说明 / 任务单号</th>
            <th>${pubSortHeaderHtml('更新时间', 'updated', dp.sortBy, dp.sortOrder, 'publish-detail-sort')}</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>${bodyHtml}</tbody>
      </table>
    </div>`;
  }

  host.innerHTML = `${bulkBarHtml}${tableHtml}${paginationBarHtml('publishDetail', data)}`;
}

function renderPublishBatchDetailPage(batchId) {
  const dp = pagerState.publishDetail;
  if (dp.batchId !== batchId) {
    dp.batchId = batchId;
    dp.page = 1;
    dp.status = 'all';
    dp.platform = '';
    dp.personId = '';
    dp.q = '';
    dp.sortBy = 'order';
    dp.sortOrder = 'asc';
    dp.selected.clear();
    dp.data = null;
  }
  const isWorksMode = dp.mode === 'works';

  main.innerHTML = `
    <a class="pub-back-link" href="#publish">${icon('arrow-left')} 返回发布批次列表</a>
    <section class="pub-detail-panel" id="publish-detail-header" aria-label="批次概览">
      <p class="subtle" style="margin:0">正在加载发布批次 #${E(batchId.slice(0, 6))} 概览…</p>
    </section>
    <div class="pub-tabs-row">
      <div class="filter-tabs" role="group" aria-label="按状态筛选本批次作品">
        ${[
          ['all', isWorksMode ? '全部作品' : '全部子项'],
          ['scheduled', '定时待发'],
          ['active', '进行中'],
          ['published', '已发布'],
          ['failed', '发布失败'],
          ['needs_verification', '待核实'],
        ].map(([id, label]) =>
          `<button type="button" data-action="publish-detail-status" data-filter="${id}" class="${dp.status === id ? 'active' : ''}" aria-pressed="${dp.status === id}"><span class="pub-tab-label">${label}</span><span class="pub-tab-num">…</span></button>`
        ).join('')}
      </div>
      <div class="works-view-switch" role="group" aria-label="切换批次内查看方式">
        <button type="button" data-action="publish-detail-mode" data-mode="works" class="${isWorksMode ? 'active' : ''}" aria-pressed="${isWorksMode}">${icon('layers')} 按作品查看</button>
        <button type="button" data-action="publish-detail-mode" data-mode="items" class="${!isWorksMode ? 'active' : ''}" aria-pressed="${!isWorksMode}">${icon('list')} 按平台明细</button>
      </div>
    </div>
    <div class="page-tools paged-tools pub-toolbar">
      <label class="search-field">${icon('search')}<input type="search" id="publish-detail-search" aria-label="搜索作品标题、机构、数字人、账号或单号" placeholder="搜索作品标题、机构、数字人、账号或单号" value="${E(dp.q)}"></label>
      <div class="paged-filters pub-filters">
        <select class="institution-filter" id="publish-detail-platform" data-search="false" aria-label="按平台筛选"><option value="">全部平台</option></select>
        <select class="institution-filter" id="publish-detail-person" aria-label="按数字人筛选"><option value="">全部数字人</option></select>
        <select class="institution-filter pub-sort-select" id="publish-detail-sort" data-search="false" aria-label="排序方式">
          <option value="order:asc" ${dp.sortBy === 'order' && dp.sortOrder === 'asc' ? 'selected' : ''}>按批次提交顺序（1→N）</option>
          <option value="order:desc" ${dp.sortBy === 'order' && dp.sortOrder === 'desc' ? 'selected' : ''}>按批次提交倒序（N→1）</option>
          <option value="status:asc" ${dp.sortBy === 'status' && dp.sortOrder === 'asc' ? 'selected' : ''}>按状态（异常优先）</option>
          <option value="status:desc" ${dp.sortBy === 'status' && dp.sortOrder === 'desc' ? 'selected' : ''}>按状态（已发布优先）</option>
          <option value="updated:desc" ${dp.sortBy === 'updated' && dp.sortOrder === 'desc' ? 'selected' : ''}>按最近更新（最新在前）</option>
          <option value="updated:asc" ${dp.sortBy === 'updated' && dp.sortOrder === 'asc' ? 'selected' : ''}>按最近更新（最早在前）</option>
          <option value="title:asc" ${dp.sortBy === 'title' && dp.sortOrder === 'asc' ? 'selected' : ''}>按作品标题（A→Z）</option>
          <option value="title:desc" ${dp.sortBy === 'title' && dp.sortOrder === 'desc' ? 'selected' : ''}>按作品标题（Z→A）</option>
          ${!isWorksMode ? `<option value="platform:asc" ${dp.sortBy === 'platform' && dp.sortOrder === 'asc' ? 'selected' : ''}>按目标平台（正序）</option><option value="platform:desc" ${dp.sortBy === 'platform' && dp.sortOrder === 'desc' ? 'selected' : ''}>按目标平台（倒序）</option>` : ''}
        </select>
      </div>
    </div>
    <div id="publish-detail-body"><p class="subtle">正在加载该批次作品列表…</p></div>`;

  if (dp.data && dp.data.batch?.id === batchId) paintPublishBatchDetail();
  loadPublishBatchDetail(false);

  $('#publish-detail-search').oninput = e => {
    dp.q = e.target.value;
    debounceRun('publish-detail-q', () => loadPublishBatchDetail(true));
  };
  $('#publish-detail-platform').onchange = e => {
    dp.platform = e.target.value;
    loadPublishBatchDetail(true);
  };
  $('#publish-detail-person').onchange = e => {
    dp.personId = e.target.value;
    loadPublishBatchDetail(true);
  };
  $('#publish-detail-sort').onchange = e => {
    const [field, order] = (e.target.value || 'order:asc').split(':');
    dp.sortBy = field || 'order';
    dp.sortOrder = order === 'desc' ? 'desc' : 'asc';
    loadPublishBatchDetail(true);
  };
}

renderPublishPage = function () {
  if (selectedPublishBatchId) {
    renderPublishBatchDetailPage(selectedPublishBatchId);
  } else {
    renderPublishBatchListPage();
  }
};

window.reloadPublishView = async function reloadPublishView(resetPage = false) {
  if (route !== 'publish') return;
  if (selectedPublishBatchId) {
    await loadPublishBatchDetail(resetPage);
  } else {
    await loadPublishBatchesPage(resetPage);
  }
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
      else if (route === 'publish') window.reloadPublishView(false);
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
    else if (kind === 'publishDetail') loadPublishBatchDetail(true);
    return;
  }

  const batchCb = e.target.closest('input[data-publish-batch-check]');
  if (batchCb) {
    const bid = batchCb.dataset.publishBatchCheck;
    if (batchCb.checked) pagerState.publish.selected.add(bid);
    else pagerState.publish.selected.delete(bid);
    paintPublishBatchesPaginated();
    return;
  }
  if (e.target.matches('input[data-publish-batch-check-all]')) {
    const rows = pagerState.publish.data?.items || [];
    if (e.target.checked) rows.forEach(b => pagerState.publish.selected.add(b.id));
    else rows.forEach(b => pagerState.publish.selected.delete(b.id));
    paintPublishBatchesPaginated();
    return;
  }

  const detCb = e.target.closest('input[data-publish-detail-check]');
  if (detCb) {
    const key = detCb.dataset.publishDetailCheck;
    if (detCb.checked) pagerState.publishDetail.selected.add(key);
    else pagerState.publishDetail.selected.delete(key);
    paintPublishBatchDetail();
    return;
  }
  if (e.target.matches('input[data-publish-detail-check-all]')) {
    const dp = pagerState.publishDetail;
    const rows = dp.data?.items || [];
    const getKey = r => (dp.mode === 'works' ? r.productKey : r.id);
    if (e.target.checked) rows.forEach(r => dp.selected.add(getKey(r)));
    else rows.forEach(r => dp.selected.delete(getKey(r)));
    paintPublishBatchDetail();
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

document.addEventListener('click', async e => {
  const goBtn = e.target.closest('[data-pager-go]');
  if (goBtn && !goBtn.disabled) {
    const kind = goBtn.dataset.pagerGo;
    const nextPage = Math.max(1, Number(goBtn.dataset.page || 1));
    if (pagerState[kind].page !== nextPage) {
      pagerState[kind].page = nextPage;
      if (kind === 'tasks') loadTasksPage(false);
      else if (kind === 'works') loadWorksPage(false);
      else if (kind === 'publish') loadPublishBatchesPage(false);
      else if (kind === 'publishDetail') loadPublishBatchDetail(false);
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

  // ---- Publish Level 1 actions ----
  if (action === 'publish-filter-paged' || action === 'publish-kpi-filter') {
    const targetFilter = btn.dataset.filter || 'all';
    const nextStatus = (action === 'publish-kpi-filter' && pagerState.publish.status === targetFilter) ? 'all' : targetFilter;
    pagerState.publish.status = nextStatus;
    pagerState.publish.page = 1;
    const host = $('#publish-batches-container');
    if (host) {
      updatePublishBatchKpisAndTabs(pagerState.publish.data);
      host.innerHTML = '<p class="subtle">正在筛选发布批次…</p>';
      loadPublishBatchesPage(true);
    } else {
      renderPublishPage();
    }
    return;
  }
  if (action === 'publish-batch-sort') {
    const field = btn.dataset.sortField || 'created';
    const st = pagerState.publish;
    if (st.sortBy === field) st.sortOrder = st.sortOrder === 'desc' ? 'asc' : 'desc';
    else { st.sortBy = field; st.sortOrder = 'desc'; }
    loadPublishBatchesPage(true);
    return;
  }
  if (action === 'publish-reset-batch-filters') {
    Object.assign(pagerState.publish, { status: 'all', platform: '', personId: '', channel: '', q: '', page: 1 });
    renderPublishBatchListPage();
    return;
  }
  if (action === 'publish-clear-batch-selection') {
    pagerState.publish.selected.clear();
    paintPublishBatchesPaginated();
    return;
  }
  if (action === 'publish-retry-batch') {
    const bid = btn.dataset.batch || '';
    const ok = await window.uiConfirm({
      title: `批量重试批次 #${bid.slice(0, 6)} 失败项`,
      message: '重试前系统会自动反查蚁小二全部历史单号：若原单在蚁小二已发布成功会自动同步并跳过，避免重复发帖。如含平台风控失败项，请确认对应账号已在创作者中心过完验证。',
      confirmLabel: '确认批量重试',
    });
    if (!ok) return;
    await busy(btn, async () => {
      try {
        const res = await api(`/api/publish/batches/${bid}/retry-failed`, {});
        await refreshPublishAfterAction();
        notify(formatPublishBatchRetryToast(res, '失败发布项'));
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-resume-platform') {
    const bid = btn.dataset.batch || '';
    const plat = btn.dataset.platform || '';
    const ok = await window.uiConfirm({
      title: '确认解除风控熔断并继续发布？',
      message: '解除后该平台本批次剩余已暂停的排队项将重新进入发送队列。请确认已检查代理配置或完成创作者中心验证。',
      confirmLabel: '解除熔断并继续',
    });
    if (!ok) return;
    await busy(btn, async () => {
      try {
        const res = await api(`/api/publish/batches/${bid}/resume-platform`, { platform: plat });
        await refreshPublishAfterAction();
        notify(`已解除 ${res.platformName || plat} 熔断并恢复 ${res.resumed || 0} 条排队发布项`);
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-refresh-batch') {
    const bid = btn.dataset.batch || '';
    await busy(btn, async () => {
      try {
        const res = await api(`/api/publish/batches/${bid}/refresh`, {});
        await refreshPublishAfterAction();
        const syncNote = res.syncedPublished ? `（其中 ${res.syncedPublished} 条已自动同步为「已发布」）` : '';
        notify(`已同步 ${res.refreshed || 0} 条子项的蚁小二状态${syncNote}${(res.errors || []).length ? ` · ${res.errors.length} 条查询暂时失败` : ''}`);
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-bulk-retry-batches') {
    const batchIds = [...pagerState.publish.selected];
    if (!batchIds.length) return;
    const ok = await window.uiConfirm({
      title: `批量重试 ${batchIds.length} 个批次的失败项`,
      message: '重试前系统会自动反查蚁小二旧单防发重；若包含风控失败项，请确认已过创作者中心验证。',
      confirmLabel: '确认批量重试',
    });
    if (!ok) return;
    await busy(btn, async () => {
      try {
        const res = await api('/api/publish/batches/batch-retry-failed', { batchIds });
        pagerState.publish.selected.clear();
        await refreshPublishAfterAction();
        notify(formatPublishBatchRetryToast(res, '失败发布项'));
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-bulk-refresh-batches') {
    const batchIds = [...pagerState.publish.selected];
    if (!batchIds.length) return;
    await busy(btn, async () => {
      try {
        const res = await api('/api/publish/batches/batch-refresh', { batchIds });
        pagerState.publish.selected.clear();
        await refreshPublishAfterAction();
        const syncNote = res.syncedPublished ? `（其中 ${res.syncedPublished} 条同步为已发布）` : '';
        notify(`已批量同步 ${res.refreshed || 0} 条子项的蚁小二状态${syncNote}`);
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-bulk-delete-batches') {
    const batchIds = [...pagerState.publish.selected];
    if (!batchIds.length) return;
    const ok = await window.uiConfirm({
      title: `批量删除已结束发布批次`,
      message: `将清理勾选的 ${batchIds.length} 个批次中已结束的历史记录（进行中批次会自动跳过保护）。不会影响平台已发布视频与成品库文件。确认删除？`,
      confirmLabel: '确认删除',
      danger: true,
    });
    if (!ok) return;
    await busy(btn, async () => {
      try {
        const res = await api('/api/publish/batches/batch-delete', { batchIds });
        (res.deleted || []).forEach(id => pagerState.publish.selected.delete(id));
        await refreshPublishAfterAction();
        const skipMsg = (res.skipped || []).length ? `（跳过 ${res.skipped.length} 个进行中批次）` : '';
        notify(`已删除 ${(res.deleted || []).length} 条历史发布批次${skipMsg}`);
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }

  // ---- Publish Level 2 actions ----
  if (action === 'publish-detail-status') {
    pagerState.publishDetail.status = btn.dataset.filter || 'all';
    loadPublishBatchDetail(true);
    return;
  }
  if (action === 'publish-detail-mode') {
    const nextMode = btn.dataset.mode === 'items' ? 'items' : 'works';
    const dp = pagerState.publishDetail;
    if (dp.mode !== nextMode) {
      dp.mode = nextMode;
      dp.selected.clear();
      if (nextMode === 'works' && dp.sortBy === 'platform') {
        dp.sortBy = 'order';
        dp.sortOrder = 'asc';
      }
      loadPublishBatchDetail(true);
    }
    return;
  }
  if (action === 'publish-detail-sort') {
    const field = btn.dataset.sortField || 'order';
    const dp = pagerState.publishDetail;
    if (dp.sortBy === field) dp.sortOrder = dp.sortOrder === 'asc' ? 'desc' : 'asc';
    else { dp.sortBy = field; dp.sortOrder = field === 'updated' ? 'desc' : 'asc'; }
    loadPublishBatchDetail(true);
    return;
  }
  if (action === 'publish-reset-detail-filters') {
    Object.assign(pagerState.publishDetail, { status: 'all', platform: '', personId: '', q: '', page: 1 });
    renderPublishBatchDetailPage(pagerState.publishDetail.batchId);
    return;
  }
  if (action === 'publish-clear-detail-selection') {
    pagerState.publishDetail.selected.clear();
    paintPublishBatchDetail();
    return;
  }
  if (action === 'publish-open-work-modal') {
    const pk = btn.dataset.productKey || '';
    const hi = btn.dataset.highlightItem || '';
    const dp = pagerState.publishDetail;
    const work = (dp.data?.items || []).find(w => w.productKey === pk);
    if (work) openPublishWorkDetailModal(dp.batchId, work, hi);
    return;
  }
  if (action === 'publish-modal-toggle-log') {
    const iid = btn.dataset.item || '';
    if (activePublishWorkModal && iid) {
      if (activePublishWorkModal.openLogs.has(iid)) activePublishWorkModal.openLogs.delete(iid);
      else activePublishWorkModal.openLogs.add(iid);
      syncActivePublishWorkModal();
    }
    return;
  }
  if (action === 'publish-copy-text') {
    const text = btn.dataset.copyText || '';
    const lbl = btn.dataset.copyLabel || '内容';
    if (text) {
      if (navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
      notify(`已复制${lbl}`);
    }
    return;
  }
  if (action === 'publish-retry-work') {
    const bid = btn.dataset.batch || '';
    const pk = btn.dataset.productKey || '';
    const work = (pagerState.publishDetail.data?.items || []).find(w => w.productKey === pk);
    const hasRisk = (work?.items || []).some(x => x.status === 'failed' && x.errorCategory === 'risk_control');
    if (hasRisk) {
      const ok = await window.uiConfirm({
        title: '确认重试该作品失败平台？',
        message: '该作品包含触发平台风控验证的失败项。请确认已完成对应平台的创作者中心验证；重试前系统也会自动反查蚁小二旧单防止重复发帖。',
        confirmLabel: '确认重试',
      });
      if (!ok) return;
    }
    await busy(btn, async () => {
      try {
        const res = await api(`/api/publish/batches/${bid}/retry-failed`, { productKeys: [pk] });
        await refreshPublishAfterAction();
        notify(formatPublishBatchRetryToast(res, '失败平台'));
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-refresh-work') {
    const bid = btn.dataset.batch || '';
    const pk = btn.dataset.productKey || '';
    await busy(btn, async () => {
      try {
        const res = await api(`/api/publish/batches/${bid}/refresh`, { productKeys: [pk] });
        await refreshPublishAfterAction();
        const syncNote = res.syncedPublished ? `（其中 ${res.syncedPublished} 个已同步为已发布）` : '';
        notify(`已刷新该作品 ${res.refreshed || 0} 个平台的发布状态${syncNote}`);
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-bulk-retry-detail') {
    const dp = pagerState.publishDetail;
    const keys = [...dp.selected];
    if (!keys.length || !dp.batchId) return;
    const ok = await window.uiConfirm({
      title: `重试选中的失败项`,
      message: '重试前系统会自动反查蚁小二旧单防发重；若包含风控失败项，请确认已过创作者中心验证。',
      confirmLabel: '确认重试',
    });
    if (!ok) return;
    const payload = dp.mode === 'works' ? { productKeys: keys } : { itemIds: keys };
    await busy(btn, async () => {
      try {
        const res = await api(`/api/publish/batches/${dp.batchId}/retry-failed`, payload);
        dp.selected.clear();
        await refreshPublishAfterAction();
        notify(formatPublishBatchRetryToast(res, '选中失败项'));
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-bulk-refresh-detail') {
    const dp = pagerState.publishDetail;
    const keys = [...dp.selected];
    if (!keys.length || !dp.batchId) return;
    const payload = dp.mode === 'works' ? { productKeys: keys } : { itemIds: keys };
    await busy(btn, async () => {
      try {
        const res = await api(`/api/publish/batches/${dp.batchId}/refresh`, payload);
        dp.selected.clear();
        await refreshPublishAfterAction();
        notify(`已刷新选中的 ${res.refreshed || 0} 条子项状态`);
      } catch (err) {
        notify(err.message, true);
      }
    });
    return;
  }
  if (action === 'publish-view-log') {
    const bid = btn.dataset.batch || '';
    const iid = btn.dataset.item || '';
    const rows = pagerState.publishDetail.data?.items || [];
    let target = null;
    if (pagerState.publishDetail.mode === 'works') {
      for (const w of rows) {
        target = (w.items || []).find(x => x.id === iid);
        if (target) break;
      }
    } else {
      target = rows.find(x => x.id === iid);
    }
    if (target) openPublishEventLogModal(bid, target);
    return;
  }
  if (action === 'publish-preview-snapshot') {
    const pk = btn.dataset.productKey || '';
    const rows = pagerState.publishDetail.data?.items || [];
    const target = pagerState.publishDetail.mode === 'works'
      ? rows.find(w => w.productKey === pk)
      : rows.find(i => i.productKey === pk);
    if (target) openPublishSnapshotPreviewModal(target);
    return;
  }
  if (action === 'publish-copy-taskset') {
    const text = btn.dataset.copyText || '';
    if (text) {
      if (navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
      notify(`已复制单号：${text}`);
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
