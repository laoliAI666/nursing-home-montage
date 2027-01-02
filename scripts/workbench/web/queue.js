'use strict';
Object.assign(statusLabels,{assigned:'正在派发',partial:'部分完成',billing_hold:'等待 MiniMax 充值'});
const inFlight=['queued','running','stopping'];
function durationHelp(value) {
  return Number(value) === 60
    ? '55–70 秒按原速。少于 55 秒补稿，超出 70 秒最多加速至 1.15 倍，仍超时则改稿。'
    : '每条成片允许前后 5 秒。';
}
function creationSetup(selected) {
  const config = state.config;
  if (config.agent.mode !== 'local') return null;
  if (!config.agent.canDispatch) {
    return {route:'settings/create-model', detail:'请先填写制作模型的 API Key。', action:'配置模型'};
  }
  const people = selected.map(({id}) => config.people.find(person => person.id === id));
  if (!config.people.some(person => person.ready) ||
      people.some(person => !person?.ready)) {
    return {route:'people/create', detail:'请为出镜数字人补齐照片和音色。', action:'配置数字人'};
  }
  const missingVoice = people.find(person => !voiceConfigured(config, boundVoicePlatform(person)));
  if (missingVoice) {
    const platform = voicePlatforms[boundVoicePlatform(missingVoice)];
    return {route:'settings/create-speech', detail:`请补齐 ${missingVoice.name} 使用的 ${platform} 语音配置。`, action:'配置语音服务'};
  }
  if (!config.connection.ak || !config.connection.sk) {
    return {route:'settings/create-video', detail:'请填写数字人视频服务的 AK 和 SK。', action:'配置数字人服务'};
  }
  return null;
}
const peopleBeforeCreationSetup = renderPeople;
renderPeople = function() {
  peopleBeforeCreationSetup();
  if (location.hash === '#people/create') {
    main.insertAdjacentHTML('afterbegin', `<a class="back-link" href="#create">${icon('arrow-right')} 返回新建制作</a>`);
  }
};
const baseCreateQueue=renderCreate;
renderCreate=function(){
  baseCreateQueue();const f=$('#create-form');if(!f)return;
  const people=state.config.people,oldPicker=$('.person-picker'),oldCount=$('#count-input');
  const fallback=createDraft.person||state.config.defaultPerson||people[0]?.id;
  const selections=Array.isArray(createDraft.people)?createDraft.people:(fallback?[{id:fallback,count:Number(createDraft.count)||1}]:[]);
  delete createDraft.videoPreferences;
  delete createDraft.videoPreferenceMap;
  let slots=[];
  const PAGE_SIZE = 20;
  const pgApi = window.personGroupsApi;
  const selectedMap = new Map();
  for (const s of selections) {
    if (s && s.id && people.some(p => p.id === s.id)) {
      selectedMap.set(s.id, Math.max(1, Math.min(20, Number(s.count) || 1)));
    }
  }
  const countMemory = new Map(selectedMap);
  let searchQuery = '';
  let currentPage = 1;

  const peopleGroup=oldPicker.closest('.form-group');
  peopleGroup.classList.add('batch-people-group');
  const labelRow=peopleGroup.querySelector('.label-row');
  const manageLink=labelRow?.querySelector('a.text-button');
  if(labelRow){
    labelRow.innerHTML=`<div class="batch-people-header-left"><span class="field-label">出镜数字人与每人数量</span><span class="batch-selected-pill" id="batch-selected-pill">已选 0 / ${people.length}</span></div><div class="batch-people-header-right"><div class="pg-search-wrap"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg><input type="text" id="batch-people-search" class="pg-search-input" placeholder="搜索数字人"> <button type="button" class="pg-search-clear" id="batch-people-search-clear" hidden aria-label="清空搜索">✕</button></div><button type="button" id="batch-people-toggle" class="pg-btn is-sm">全选</button><button type="button" id="batch-people-clear" class="pg-btn is-sm">清空</button>${manageLink ? manageLink.outerHTML : ''}</div>`;
  }
  const toggleAllBtn = peopleGroup.querySelector('#batch-people-toggle');
  const clearAllBtn = peopleGroup.querySelector('#batch-people-clear');
  const searchInput = peopleGroup.querySelector('#batch-people-search');
  const searchClearBtn = peopleGroup.querySelector('#batch-people-search-clear');
  const selectedPill = peopleGroup.querySelector('#batch-selected-pill');

  oldPicker.outerHTML=`<div id="batch-group-strip" class="batch-group-strip" hidden><div class="batch-group-strip-label">按分组选择</div><div class="batch-group-strip-pills" id="batch-group-strip-pills"></div></div><fieldset class="batch-people" id="batch-people-fieldset"><legend class="sr-only">选择出镜数字人与每人制作数量</legend></fieldset><div class="batch-people-footer" id="batch-people-footer"><span id="batch-people-page-info"></span><div class="pg-pager" id="batch-people-pager"></div></div>`;

  const groupStripEl = peopleGroup.querySelector('#batch-group-strip');
  const groupStripPills = peopleGroup.querySelector('#batch-group-strip-pills');
  const fieldsetEl = peopleGroup.querySelector('#batch-people-fieldset');
  const pageInfoEl = peopleGroup.querySelector('#batch-people-page-info');
  const pagerEl = peopleGroup.querySelector('#batch-people-pager');

  const duration = oldCount.closest('.form-group');
  if (state.config.agent.mode === 'local') {
    duration.innerHTML = `<label class="field-label" for="target-duration">每条目标时长（秒）</label>
      <input class="input" id="target-duration" name="targetDurationSeconds" type="number" min="10" max="290" step="1"
        value="${E(createDraft.targetDurationSeconds ?? 60)}" aria-describedby="duration-help" required>
      <p class="form-help" id="duration-help">${durationHelp(createDraft.targetDurationSeconds ?? 60)}</p>`;
  $('#target-duration').addEventListener('input', e => {
    $('#duration-help').textContent = durationHelp(e.target.value);
  });
  } else {
    duration.hidden = true;
    duration.closest('.form-row').classList.add('batch-title-row');
  }
  const chosen=()=>people.filter(p=>selectedMap.has(p.id)).map(p=>({id:p.id,count:selectedMap.get(p.id)||1}));
  window.getBatchSelectedPersonIds=()=>chosen().map(x=>x.id);
  const submit = f.querySelector('[type=submit]');
  $('#create-error').insertAdjacentHTML('beforebegin', '<p class="queue-connection" id="create-setup" role="status" hidden></p>');
  const paintSubmission = () => {
    const setup = creationSetup(chosen()), note = $('#create-setup');
    note.hidden = !setup;
    note.textContent = setup ? setup.detail + ' 当前草稿会保留。' : '';
    submit.formNoValidate = Boolean(setup);
    submit.innerHTML = setup ? E(setup.action) + icon('arrow-right') : icon('plus') + ` 提交 ${slots.length} 条，加入队尾 ` + icon('arrow-right');
  };

  function personRowHtml(p) {
    const checked = selectedMap.has(p.id);
    const cnt = selectedMap.get(p.id) || countMemory.get(p.id) || 1;
    const tags=[];
    if(p.cover_template_id){const cv=state.styles?.covers?.find(x=>x.id===p.cover_template_id);if(cv)tags.push('封面：'+cv.name);}
    if(p.video_style_id){const vd=state.styles?.videos?.find(x=>x.id===p.video_style_id);if(vd)tags.push('视频：'+vd.name);}
    if(p.music_track_id){const tr=(state.music?.tracks||[]).find(t=>!t.archived&&t.id===p.music_track_id);tags.push(tr?'配乐：'+tr.name:'配乐待重选');}
    if(p.opening_avatar_enabled===false)tags.push('无开场数字人');
    else if(p.openingAsset?.status==='ready')tags.push('开场视频就绪');
    else if(p.opening_hook_text)tags.push('已绑片头');
    if(p.closing_hook)tags.push('已绑片尾');
    const platformCount=[p.xiaohongshu_account_id||p.platform_bindings?.xiaohongshu?.accountId,p.douyin_account_id||p.platform_bindings?.douyin?.accountId,p.channels_account_id||p.platform_bindings?.channels?.accountId,p.kuaishou_account_id||p.platform_bindings?.kuaishou?.accountId].filter(Boolean).length;
    if(platformCount)tags.push(platformCount+' 个平台账号');
    const subtitle=tags.length?tags.join(' · '):(p.ready?'已就绪 · 默认视觉风格':'待配置音色');
    const gids = pgApi ? pgApi.groupIdsOf(p) : [];
    const gObjs = gids.map(id => pgApi.byId(id)).filter(Boolean);
    const gBadges = gObjs.slice(0, 2).map(g => `<span class="pg-tag">${E(g.name)}</span>`).join('')
      + (gObjs.length > 2 ? `<span class="pg-tag is-muted">+${gObjs.length - 2}</span>` : '');
    return `<div class="batch-person ${checked?'is-selected':''}"><label class="batch-person-choice"><input type="checkbox" data-queue-person="${E(p.id)}" aria-label="选择${E(p.name)}" ${checked?'checked':''}>${p.hasPortrait?`<img data-person-portrait="${E(p.id)}" src="${E(personPortraitUrl(p))}" alt="">`:icon('person')}<span><span class="batch-person-name-row"><strong>${E(p.name)}</strong>${gBadges}</span><small>${E(subtitle)}</small></span></label><div class="batch-person-count"><label class="sr-only" for="quantity-${E(p.id)}">${E(p.name)}制作数量</label><select data-search="false" id="quantity-${E(p.id)}" data-queue-count="${E(p.id)}" ${checked?'':'disabled'}>${Array.from({length:20},(_,i)=>i+1).map(n=>`<option value="${n}" ${n===cnt?'selected':''}>${n} 条</option>`).join('')}</select></div></div>`;
  }

  function renderGroupStrip() {
    const groups = pgApi ? pgApi.list() : [];
    if (!groups.length) {
      groupStripEl.hidden = true;
      return;
    }
    groupStripEl.hidden = false;
    groupStripPills.innerHTML = groups.map(g => {
      const members = pgApi.membersOf(g.id);
      const total = members.length;
      const hit = members.filter(p => selectedMap.has(p.id)).length;
      const isFull = total > 0 && hit === total;
      const isPartial = hit > 0 && hit < total;
      const cls = isFull ? 'is-active' : (isPartial ? 'is-partial' : '');
      const mark = isFull ? '☑' : (isPartial ? '⊟' : '☐');
      const ratio = total ? `${hit}/${total}` : '0';
      return `<button type="button" class="pg-pill ${cls}" data-batch-group="${E(g.id)}" ${total === 0 ? 'disabled' : ''}><span>${mark}</span><span>${E(g.name)}</span><span class="pg-pill-count">(${ratio})</span></button>`;
    }).join('');
    groupStripPills.querySelectorAll('[data-batch-group]').forEach(btn => {
      btn.onclick = () => {
        const gid = btn.dataset.batchGroup;
        const members = pgApi.membersOf(gid);
        if (!members.length) return;
        const allIn = members.every(p => selectedMap.has(p.id));
        if (allIn) {
          members.forEach(p => selectedMap.delete(p.id));
        } else {
          members.forEach(p => {
            if (!selectedMap.has(p.id)) selectedMap.set(p.id, countMemory.get(p.id) || 1);
          });
          currentPage = 1;
        }
        paint();
        saveDraft();
      };
    });
  }

  function renderPeopleListPage() {
    const matched = people.filter(p => pgApi ? pgApi.matchesSearch(p, searchQuery) : (!searchQuery.trim() || (p.name || '').toLowerCase().includes(searchQuery.trim().toLowerCase())));
    // Selected people ALWAYS sorted first, unselected after (stable original order inside each partition)
    const sorted = [
      ...matched.filter(p => selectedMap.has(p.id)),
      ...matched.filter(p => !selectedMap.has(p.id)),
    ];
    const total = sorted.length;
    const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    if (currentPage > totalPages) currentPage = totalPages;
    const startIdx = (currentPage - 1) * PAGE_SIZE;
    const pageItems = sorted.slice(startIdx, startIdx + PAGE_SIZE);

    fieldsetEl.innerHTML = `<legend class="sr-only">选择出镜数字人与每人制作数量</legend>`
      + (pageItems.length
        ? pageItems.map(personRowHtml).join('')
        : `<div class="batch-people-empty">${searchQuery.trim() ? `无匹配「${E(searchQuery.trim())}」的数字人` : '暂无数字人'}</div>`);

    if (typeof refreshControls === 'function') refreshControls();

    pageInfoEl.textContent = total
      ? `第 ${startIdx + 1}–${startIdx + pageItems.length} 位 / 共 ${total} 位（每页 ${PAGE_SIZE} 位）`
      : '共 0 位';
    pagerEl.innerHTML = pgApi ? pgApi.buildPagerHtml(currentPage, totalPages) : '';
    pagerEl.querySelectorAll('[data-pg-page]').forEach(btn => {
      btn.onclick = () => {
        const next = Number(btn.dataset.pgPage);
        if (next >= 1 && next <= totalPages && next !== currentPage) {
          currentPage = next;
          renderPeopleListPage();
        }
      };
    });
  }

  const paint=()=>{
    const selected=chosen();
    slots=[];
    for(const p of selected){const person=people.find(x=>x.id===p.id);for(let i=0;i<p.count;i++)slots.push({key:p.id+':'+i,name:person.name,number:i+1});}
    if(selectedPill) selectedPill.textContent=`已选 ${selected.length} / ${people.length}`;
    if(toggleAllBtn){
      const allSelected=people.length>0&&people.every(p=>selectedMap.has(p.id));
      toggleAllBtn.textContent=allSelected?'取消全选':'全选';
      toggleAllBtn.setAttribute('aria-pressed',String(allSelected));
    }
    if(clearAllBtn) clearAllBtn.disabled=selected.length===0;
    renderGroupStrip();
    renderPeopleListPage();
    let preview=$('#batch-order-preview');if(!preview){duration.closest('.form-row').insertAdjacentHTML('afterend','<div id="batch-order-preview" class="batch-order-preview"></div>');preview=$('#batch-order-preview');}
    preview.innerHTML=`<strong>本批次 ${slots.length} 条</strong><p>${selected.map(x=>E(people.find(p=>p.id===x.id).name)+' '+x.count+' 条').join(' → ')||'先选择出镜人物'}</p><small>按上方顺序追加到队尾，同一时刻只制作一条。</small>`;
    paintSubmission();window.refreshBatchMusicPreview?.();createDraft.people=selected;createDraft.person=selected[0]?.id;createDraft.count=slots.length;
  };
  if(toggleAllBtn){toggleAllBtn.onclick=()=>{const allSelected=people.length>0&&people.every(p=>selectedMap.has(p.id));if(allSelected){selectedMap.clear();}else{people.forEach(p=>{if(!selectedMap.has(p.id))selectedMap.set(p.id,countMemory.get(p.id)||1);});currentPage=1;}paint();saveDraft();};}
  if(clearAllBtn){clearAllBtn.onclick=()=>{selectedMap.clear();currentPage=1;paint();saveDraft();};}
  if(searchInput){
    searchInput.addEventListener('keydown', e => { if (e.key === 'Enter') e.preventDefault(); });
    searchInput.addEventListener('input', ()=>{
      searchQuery = searchInput.value;
      if(searchClearBtn) searchClearBtn.hidden = !searchQuery;
      currentPage = 1;
      renderPeopleListPage();
    });
  }
  if(searchClearBtn){
    searchClearBtn.onclick = ()=>{
      searchQuery = '';
      if(searchInput) searchInput.value = '';
      searchClearBtn.hidden = true;
      currentPage = 1;
      renderPeopleListPage();
      searchInput?.focus();
    };
  }
  fieldsetEl.addEventListener('change', e => {
    const t = e.target;
    if (t.matches('[data-queue-person]')) {
      const pid = t.dataset.queuePerson;
      if (t.checked) {
        selectedMap.set(pid, countMemory.get(pid) || 1);
      } else {
        selectedMap.delete(pid);
      }
      paint();
      saveDraft();
    } else if (t.matches('[data-queue-count]')) {
      const pid = t.dataset.queueCount;
      const val = Math.max(1, Math.min(20, Number(t.value) || 1));
      countMemory.set(pid, val);
      if (selectedMap.has(pid)) selectedMap.set(pid, val);
      paint();
      saveDraft();
    }
  });
  paint();const oldInput=f.oninput;
  f.oninput=e=>{if(e.target.matches('#batch-people-search,[data-queue-person],[data-queue-count]'))return;oldInput?.(e);createDraft.people=chosen();createDraft.person=createDraft.people[0]?.id;createDraft.count=slots.length;saveDraft();};
  const note=f.querySelector('.inline-note');
  if(note&&state.config.agent.mode==='local')note.remove();
  else if(note&&hasServices()&&hasPerson())note.textContent=state.config.agent.mode==='local'?'提交后由本机工作台按顺序制作。':'提交后由 Agent 按顺序接单。';
  f.onsubmit = async event => {
    event.preventDefault();
    $('#create-error').textContent = '';
    await busy(submit, async () => {
      try {
        const people = chosen();
        const values = {...Object.fromEntries(new FormData(f)), people, person:people[0]?.id,
                        count:slots.length, music:f.elements.music.checked};
        clearTimeout(draftTimer);
        draftTimer = undefined;
        delete createDraft.videoPreferences;
        delete createDraft.videoPreferenceMap;
        Object.assign(createDraft, values);
        if (values.institutionId) createDraft.titleInstitutionId = values.institutionId;
        else delete createDraft.titleInstitutionId;
        await api('/api/draft', {...values, titleInstitutionId: values.institutionId || ''});
        await refresh(false);
        const setup = creationSetup(people);
        if (setup) {
          setRoute(setup.route);
          return;
        }
        if (!people.length) throw new Error('请选择至少一位出镜数字人');
        if (!f.reportValidity()) return;
        const task = await api('/api/tasks', {...values, start:true});
        delete createDraft.title;
        delete createDraft.titleInstitutionId;
        await api('/api/draft', createDraft).catch(() => {});
        await refresh(false);
        setRoute('task/' + task.id);
      } catch (error) {
        $('#create-error').textContent = error.message;
        paintSubmission();
      }
    });
  };
};
function queueButton(row,options={}){
  if(row.stopReason==='timeout'&&!row.settled)return '<span class="subtle">超时，等待执行者退出</span>';
  if(['completed','cancelled'].includes(row.status)&&row.settled)return '';
  const cleaned = Boolean(row.intermediatesCleaned || state.tasks?.find(t=>t.id===row.taskId)?.intermediatesCleaned);
  if(row.status==='timed_out'&&row.settled){
    if(cleaned)return '<button class="secondary" disabled title="本批共享中间材料已清理，请新建批次制作">中间材料已清理 · 请新建批次</button>';
    return `<button class="secondary" data-action="queue-retry" data-id="${row.id}">重试当前条</button>`;
  }
  const atHead=row.id===state.queue.headId;
  const inspect=options.inspect!==false&&!row.settled&&atHead?`<button class="text-button" data-action="inspect-progress" data-id="${row.id}">查看状态诊断</button>`:'';
  const planning = row.kind === 'planning';
  const cancel = planning
    ? `<button class="text-button" data-action="cancel-task" data-id="${row.taskId}">取消本批</button>`
    : `<button class="text-button" data-action="queue-cancel" data-id="${row.id}">${row.settled?'取消此条':'请求停止'}</button>`;
  if(['completed','stopping','cancelled','timed_out'].includes(row.status)){
    const cancelling=['stopping','cancelled'].includes(row.status);
    const pending=row.recoveryRequested;
    const confirm=atHead&&row.kind==='video'&&!row.settled?`<button class="text-button" data-action="queue-recover" data-id="${row.id}" ${pending?'disabled':''}>${pending?'已请求，等待 Agent 确认':'请求确认结束'}</button>`:'';
    return (cancelling?'<button class="text-button" disabled aria-label="取消已提交，等待执行者退出确认">取消中</button>':'<span class="subtle">制作完成，等待执行者退出</span>')+confirm+inspect;
  }
  if(row.status==='billing_hold'){
    if(cleaned)return '<button class="secondary" disabled title="本批共享中间材料已清理，请新建批次制作">中间材料已清理 · 请新建批次</button>'+cancel;
    return `<button class="secondary" data-action="queue-retry" data-id="${row.id}" ${row.settled?'':'disabled'}>充值后继续</button>`+cancel;
  }
  if(['failed','interrupted','needs_input'].includes(row.status)){
    if(cleaned)return '<button class="secondary" disabled title="本批共享中间材料已清理，请新建批次制作">中间材料已清理 · 请新建批次</button>'+cancel+inspect;
    const hasAvatarRecovery = Array.isArray(row.avatarRecovery) && row.avatarRecovery.length > 0 && row.settled;
    const recoverBtn = hasAvatarRecovery
      ? `<button class="primary" data-action="avatar-recover-open" data-id="${row.id}" data-avatar-id="${E(row.avatarRecovery[0].avatarId || 'opening')}">恢复数字人提交</button>`
      : '';
    return recoverBtn + `<button class="secondary" data-action="queue-retry" data-id="${row.id}" ${!row.settled?'disabled':''}>${!row.settled?'等待当前制作结束':planning?'重试策划':'重试当前条'}</button>`+cancel+inspect;
  }
  return row.status==='queued'&&!planning?`<button class="text-button" data-action="queue-cancel" data-id="${row.id}">取消排队</button>`:cancel+inspect;
}
function queueStatusLabel(row){
  if(row.stopReason==='timeout'&&!row.settled)return '超时，正在停止';
  if(!row.settled&&['cancelled','stopping'].includes(row.status))return '取消中';
  if(!row.settled&&row.status==='completed')return '待结束确认';
  if (row.kind === 'planning') {
    return {queued:'待策划', assigned:'正在准备', running:'策划中', failed:'策划中断', completed:'策划完成'}[row.status] || statusLabels[row.status] || row.status;
  }
  return statusLabels[row.status]||row.status;
}
function queueDisplayMessage(row) {
  if(row.status==='cancelled')return row.settled?'已取消，执行者已结束；已有文件保留':'取消已提交，等待执行者退出确认；已有文件保留';
  if(row.status==='stopping')return '取消已提交，正在等待停止检查点与执行者退出确认';
  if(row.status==='queued'&&row.id===state.queue?.headId&&['video','planning'].includes(row.kind)&&!(state.config.agent.canDispatch??(state.config.agent.state==='connected')))return state.config.agent.mode==='local'?'等待配置制作模型。':'等待 '+(state.config.agent.label||'Codex')+' 重新连接接单；任务已保存，顺序不变';
  if (row.kind === 'video' && row.status === 'queued' &&
      state.queue?.items?.some(x => x.kind === 'planning' && x.taskId === row.taskId &&
        !(x.status === 'completed' && x.settled))) return '等待本批策划完成';
  if(row.activityMessage)return row.activityMessage;
  if(row.message!=='正在检查当前制作状态；确认结束前不会开始下一条')return row.message||'';
  const task=state.tasks.find(t=>t.id===row.taskId),prefix='第 '+(row.index+1)+' 条 · ';
  const report=task?.events?.slice().reverse().find(e=>e.message.startsWith(prefix));
  return report?report.message.slice(report.message.indexOf('：')+1):'当前执行位仍由这条视频占用，最新状态见诊断记录';
}
function batchProgress(task){
  const rows=task.queueItems||[];
  if(!rows.length)return Number(task.progress)||0;
  const planning=task.planning,credit=planning?(planning.status==='completed'?2:Math.min(2,Math.max(0,planning.phase||0))):0;
  return Math.floor(rows.reduce((sum,row)=>sum+Math.max(credit,row.phase||0),0)/rows.length/6*100);
}
function connectionHelp(row){
  if(!row||row.status!=='queued'||!['video','planning'].includes(row.kind)||(state.config.agent.canDispatch??(state.config.agent.state==='connected')))return '';
  if(state.config.agent.mode==='local')return `<p class="queue-connection">任务会在配置完成后按原顺序运行。<a class="text-button" href="#settings">配置模型 ${icon('arrow-right')}</a></p>`;
  return `<p class="queue-connection">等待 ${E(state.config.agent.label||'Codex')} 接单。<button class="text-button" data-action="check-agent">请求恢复连接</button><a class="text-button" href="#settings">连接方式 ${icon('arrow-right')}</a></p>`;
}
function queueItemTitle(row) {
  return row.kind === 'planning' ? '整批素材整理与统一策划' : row.kind === 'cover' ? '更新视频首帧' : E(row.personName) + ' · 本批第 ' + (row.index + 1) + ' 条';
}
function queueItemLink(row) {
  return row.kind === 'cover' ? '#video/' + row.taskId + '/' + row.index + '/cover' : '#task/' + row.taskId;
}
const overviewMetrics = [
  ['working', '制作中'], ['all', '总任务'], ['queued', '排队中'], ['attention', '需处理'], ['completed', '已完成']
];
const overviewIssueStatuses = ['failed', 'interrupted', 'needs_input', 'billing_hold', 'timed_out'];

function overviewGroups() {
  const groups = {all:state.tasks, working:[], queued:[], attention:[], completed:[]};
  for (const task of state.tasks) {
    const status = task.status;
    if (['running','assigned','stopping'].includes(status)) groups.working.push(task);
    else if (status === 'queued') groups.queued.push(task);
    else if (overviewIssueStatuses.includes(status)) groups.attention.push(task);
    else if (['completed','partial'].includes(status)) groups.completed.push(task);
  }
  return groups;
}

function overviewWaitingRows() {
  return (state.queue?.items || []).filter(row=>row.status==='queued').sort((a,b)=>a.sequence-b.sequence);
}

function overviewNotice(title, message, action, urgent=false) {
  return `<div class="overview-notice ${urgent?'is-urgent':''}">${icon('help')}<div><strong>${E(title)}</strong><p>${E(message)}</p></div>${action}</div>`;
}

function overviewAlerts(queue, head, groups) {
  const billing = queue.items.filter(row=>row.kind==='video'&&row.status==='billing_hold');
  const alerts = [];
  if (queue.paused && head) {
    const title = head.kind==='planning' ? '批次策划中断' : '队首制作中断';
    const message = queueDisplayMessage(head).split('\n',1)[0].trim();
    const summary = message.length > 100 ? message.slice(0,100)+'…' : message;
    alerts.push(overviewNotice(title,summary,
      `<a class="text-button" href="${queueItemLink(head)}">查看并处理 ${icon('arrow-right')}</a>`,['failed','needs_input'].includes(head.status)));
  }
  if (billing.length) {
    alerts.push(overviewNotice(`MiniMax 余额不足 · ${billing.length} 条视频等待充值`,
      '充值后可从配音阶段继续。', '<button class="text-button" data-action="overview-open" data-metric="billing">查看待充值</button>'));
  }
  const shownTask = queue.paused ? head?.taskId : null;
  if (groups.attention.some(task=>task.id!==shownTask && task.status!=='billing_hold')) {
    alerts.push(overviewNotice('还有批次需要处理','查看中断或超时的批次。',
      '<button class="text-button" data-action="overview-open" data-metric="attention">查看待处理</button>'));
  }
  return alerts.join('');
}

function overviewActivity(head) {
  const title = head.kind==='cover' ? '当前封面修改' : head.kind==='planning' ? '当前批次策划' : '当前制作';
  const phases = state.config.phases || [];
  const step = Math.min(Math.max(0, Number(head.phase) || 0), Math.max(0, phases.length-1));
  const stage = head.kind==='video' && ['running','assigned'].includes(head.status) && phases[step]
    ? `<div class="overview-stage"><span>${E(phases[step])} · 第 ${step+1} / ${phases.length} 阶段</span><progress aria-label="已完成阶段" value="${step}" max="${phases.length}"></progress></div>` : '';
  const task = state.tasks.find(t=>t.id===head.taskId);
  return `<section class="overview-status"><div class="overview-status-heading"><h3>${title}</h3>${badge(queueStatusLabel(head),statusClass(head.status))}</div>
    <div class="overview-status-row"><div><strong>${E(task?.title || head.title)}</strong><p>${queueItemTitle(head)}${stage?'':` · ${E(queueDisplayMessage(head))}`}</p></div>
      ${stage}<a class="secondary" href="${queueItemLink(head)}">制作详情</a>
    </div></section>`;
}

function overviewResults() {
  const products = new Map();
  for (const task of state.archives || []) {
    for (const r of task.results) products.set(`${task.id}/${r.index}`,{
      taskId:task.id, index:r.index, version:r.version||'original', title:r.title,
      institutionName:task.institutionName||'', personName:r.personName||task.personName||'',
      video:r.video, videoPreview:r.videoPreview||'', cover:r.cover, coverThumb:r.coverThumb||'', package:r.package, time:task.updated
    });
  }
  for (const task of state.tasks) {
    for (const r of task.results.filter(result=>result.video)) products.set(`${task.id}/${r.index}`,{
      taskId:task.id, index:r.index, version:r.currentVersion||'original', title:r.title,
      institutionName:task.institutionName||'', personName:r.personName||task.personName||'',
      video:r.video, videoPreview:r.videoPreview||'', cover:r.cover, coverThumb:r.coverThumb||'', package:r.package, time:task.updated
    });
  }
  return [...products.values()].sort((a,b)=>b.time-a.time).slice(0,2);
}

function overviewNext(queue, head, groups, hasAlerts) {
  if (head && queue.busy) return overviewActivity(head);
  if (groups.working.length) {
    const task = groups.working[0];
    return `<section class="overview-status"><h3>当前制作</h3><div class="overview-status-row"><div><strong>${E(task.title)}</strong><p>${E(task.message)}</p></div><a class="secondary" href="#task/${task.id}">制作详情</a></div></section>`;
  }
  const next = overviewWaitingRows()[0];
  const nextTask = next ? state.tasks.find(t=>t.id===next.taskId) : groups.queued[0];
  if (next || nextTask) {
    const message = queue.paused ? '等待队首恢复' : next ? queueDisplayMessage(next) : nextTask.message;
    return `<section class="overview-status"><h3>接下来</h3><div class="overview-status-row">
      <div><strong>${E(nextTask?.title || next.title)}</strong><p>${E(message || '按提交顺序等待开始')}</p></div>
      <a class="secondary" href="${next?queueItemLink(next):`#task/${nextTask.id}`}">查看进度</a>
    </div>${head?.id===next?.id?connectionHelp(next):''}</section>`;
  }
  if (hasAlerts) return '';
  const recent = overviewResults();
  return `<section class="overview-status"><h3>当前没有待处理任务</h3>${recent.length?
    `<div class="overview-recent"><span>最近完成</span>${recent.map(r=>`<button type="button" class="text-button" ${workPlayerTriggerAttrs(r)}>${E(r.title)} ${icon('play')}</button>`).join('')}</div>`:''}</section>`;
}

function projectOverview() {
  const groups = overviewGroups();
  const queue = state.queue || {items:[]};
  const head = queue.items.find(row=>row.id===queue.headId);
  const alerts = overviewAlerts(queue,head,groups);
  return `<section class="project-overview" aria-labelledby="project-overview-title"><h2 id="project-overview-title">项目总览</h2>
    <div class="overview-metrics" aria-label="批次统计">${overviewMetrics.map(([key,label])=>
      `<button type="button" class="overview-metric" data-action="overview-open" data-metric="${key}" aria-haspopup="dialog">
        <span>${label}</span><span class="overview-reading"><strong>${groups[key].length}</strong><small>批</small></span>${icon('arrow-up-right')}
      </button>`).join('')}</div>
    ${alerts}${overviewNext(queue,head,groups,Boolean(alerts))}
  </section>`;
}

function overviewDetail(metric, groups) {
  const waiting = overviewWaitingRows();
  const waitingOrder = new Map();
  for (const row of waiting.filter(row=>row.kind!=='cover')) {
    if (!waitingOrder.has(row.taskId)) waitingOrder.set(row.taskId,waitingOrder.size);
  }
  const billingRows = (state.queue?.items || []).filter(row=>row.kind==='video'&&row.status==='billing_hold');
  const tasks = metric==='billing' ? groups.all.filter(task=>billingRows.some(row=>row.taskId===task.id))
    : metric==='queued' ? [...groups.queued].sort((a,b)=>(waitingOrder.get(a.id)??waiting.length)-(waitingOrder.get(b.id)??waiting.length))
    : groups[metric];
  const taskIds = new Set(tasks.map(task=>task.id));
  const extra = metric==='queued' ? waiting.filter(row=>!taskIds.has(row.taskId) || row.kind==='cover') : [];
  const rows = tasks.map(task=>{
    const count = (metric==='billing'?billingRows:waiting).filter(row=>row.taskId===task.id&&row.kind==='video').length;
    const note = metric==='billing' ? ` · ${count} 条视频待充值`
      : metric==='queued' && count ? ` · ${count} 条视频排队` : '';
    return `<li><div><strong>${E(task.title)}</strong><p>${E(statusLabels[task.status] || task.status)}${note}</p></div><a class="secondary" href="#task/${task.id}">查看任务</a></li>`;
  }).join('');
  const extraRows = extra.map(row=>`<li><div><strong>${E(state.tasks.find(task=>task.id===row.taskId)?.title || row.title)}</strong>
    <p>${queueItemTitle(row)}${row.position?` · 队列第 ${row.position} 位`:''}</p></div><a class="secondary" href="${queueItemLink(row)}">查看进度</a></li>`).join('');
  return (rows ? `<ul class="overview-detail-list">${rows}</ul>` : '<p class="subtle">当前没有符合此状态的批次。</p>') +
    (extraRows ? `<h3>同批后续与封面修改</h3><ul class="overview-detail-list">${extraRows}</ul>` : '');
}

function paintProjectOverview() {
  const slot = $('#project-overview-area');
  if (!slot) return;
  const html = projectOverview();
  if (slot.overviewHtml === html) return;
  const focused = slot.contains(document.activeElement) && document.activeElement.dataset.metric;
  slot.innerHTML = html;
  slot.overviewHtml = html;
  if (focused) slot.querySelector(`[data-metric="${focused}"]`)?.focus({preventScroll:true});
}

const tasksBeforeQueue=renderTasks;
renderTasks=function(){
  tasksBeforeQueue();
  main.querySelector('.page-heading').insertAdjacentHTML('afterend','<div id="project-overview-area"></div>');
  paintProjectOverview();
};
document.addEventListener('click',e=>{
  const button=e.target.closest('[data-action="overview-open"]');
  if (!button) return;
  const metric=button.dataset.metric;
  const groups=overviewGroups();
  const label=metric==='billing'?'待充值':overviewMetrics.find(([key])=>key===metric)[1]+` · ${groups[metric].length} 批`;
  const dialog=managementDialog(label,button);
  const body=dialog.querySelector('.management-dialog-content');
  body.innerHTML=`<div class="overview-detail-scroll" tabindex="0" role="region" aria-label="批次明细">${overviewDetail(metric,groups)}</div>
    <div class="acceptance-actions"><button type="button" class="secondary" data-close-overview>关闭</button></div>`;
  body.querySelector('[data-close-overview]').onclick=()=>dialog.close();
  body.addEventListener('click',event=>{if(event.target.closest('a[href^="#"]'))dialog.close();});
  body.querySelector('.overview-detail-scroll').focus();
});
const taskControlsBeforeQueue=taskControls;
function taskAnswerRow(t) {
  if(t.planning&&t.planning.id===t.activeItemId)return t.planning;
  return t.queueItems?.find(x=>x.id===t.activeItemId);
}
function taskAnswerNotice(t) {
  const row=taskAnswerRow(t);
  if(t.status==='needs_input'&&row?.answerPending)
    return '<p class="inline-note" role="status">答复已保存。当前执行者结束后，会按原序号继续。</p>';
  if(t.status!=='queued'||!row?.answerSaved)return '';
  const agent=state.config.agent;
  if(agent.mode==='local')return `<p class="inline-note" role="status">答复已保存。${agent.canDispatch?'本机工作台会按原序号继续。':'<a href="#settings">配置模型</a>后会按原序号继续。'}</p>`;
  if(agent.canDispatch??(agent.state==='connected'))
    return '<p class="inline-note" role="status">答复已保存，等待 Agent 领取原任务。</p>';
  const label=E(agent.label||'Agent');
  return `<div class="inline-note"><p role="status">答复已保存，任务仍在原队首。等待 ${label} 重新接单。</p><p>把连接指令发到原对话，Agent 接单后会读取已保存的答复。</p><button type="button" class="secondary" data-action="copy-agent">复制连接指令</button></div>`;
}
taskControls=function(t){
  if(t.queueItems?.length){
    if(inFlight.includes(t.status))return `<button class="danger-button" data-action="cancel-task" data-id="${t.id}">取消本批剩余制作</button><p class="form-help">当前条需等确认停止；本批尚未开始的条目直接取消，已有成品保留。</p>`;
    if(['failed','interrupted','needs_input','timed_out'].includes(t.status)&&t.intermediatesCleaned)return `<p class="form-help">本批共享中间材料已清理，无法继续重试，请 <a href="#create">新建批次</a> 制作。</p>`;
    if(['failed','interrupted','needs_input'].includes(t.status))return `<button class="primary" data-action="start-task" data-id="${t.id}">继续队首这一条</button>`;
    return '';
  }
  if(t.status==='draft')return `<button class="primary" data-action="start-task" data-id="${t.id}">提交到队尾 ${icon('arrow-right')}</button>`;
  return taskControlsBeforeQueue(t);
};
function batchCoverItems(t) {
  return (state.queue?.items||[]).filter(x=>x.kind==='cover'&&x.taskId===t.id);
}
function batchCoverOperations(t) {
  const rows=batchCoverItems(t);if(!rows.length)return '';
  const pending=rows.filter(x=>x.position).length;
  return `<div class="batch-cover-operations"><div class="section-heading"><h3>成品修改</h3><span>${pending?pending+' 项待处理':'修改记录'}</span></div><p class="form-help">封面首帧更新也按提交顺序执行，不计入上方的视频条数。</p>${rows.map(x=>`<div class="batch-item batch-cover-item" data-cover-operation="${x.id}"><span class="queue-number">${icon('image')}</span><strong class="queue-item-title">第 ${x.index+1} 条视频 · 更新封面首帧</strong><div class="batch-item-tools">${badge(queueStatusLabel(x),statusClass(x.status))}<div class="queue-actions"><a class="text-button" href="${queueItemLink(x)}">查看封面修改</a>${queueButton(x,{inspect:false})}</div></div><p class="queue-item-description">${x.position?'当前队列第 '+x.position+' 位 · ':''}${E(queueDisplayMessage(x))}</p></div>`).join('')}</div>`;
}
function formatElapsedDuration(sec) {
  const n = Math.max(0, Math.round(Number(sec) || 0));
  if (n < 60) return n + ' 秒';
  const h = Math.floor(n / 3600);
  const m = Math.floor((n % 3600) / 60);
  const s = n % 60;
  if (h > 0) return m > 0 ? `${h} 小时 ${String(m).padStart(2, '0')} 分` : `${h} 小时`;
  return s > 0 ? `${m} 分 ${String(s).padStart(2, '0')} 秒` : `${m} 分`;
}
function formatBatchTimestamp(ts) {
  const v = Number(ts);
  if (!Number.isFinite(v) || v <= 0) return { text: '—', full: '' };
  const d = new Date(v * 1000);
  if (Number.isNaN(d.getTime())) return { text: '—', full: '' };
  const now = new Date();
  const pad = n => String(n).padStart(2, '0');
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const full = `${d.getFullYear()}/${pad(d.getMonth() + 1)}/${pad(d.getDate())} ${hm}:${pad(d.getSeconds())}`;
  const sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  if (sameDay) return { text: hm, full };
  const sameYear = d.getFullYear() === now.getFullYear();
  return { text: sameYear ? `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}` : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`, full };
}
function dialectDisplayLabel(code) {
  const c = String(code || '').trim();
  if (!c || c === 'mandarin') return '';
  const catalog = state?.config?.dialects || [];
  const found = catalog.find(d => d.id === c);
  if (found?.label) return found.label;
  const fallback = { cantonese: '粤语', cantonese_hk: '粤语（港剧模式）', changsha: '长沙话', chongqing: '重庆话', shaanxi: '陕西话' };
  return fallback[c] || c;
}
function batchItemTiming(x, r) {
  const isRunning = ['assigned', 'running', 'stopping'].includes(x.status) || (!x.settled && !['completed', 'cancelled'].includes(x.status));
  const nowSec = Date.now() / 1000;
  let elapsed = Number(x.elapsedSeconds);
  if (!Number.isFinite(elapsed) || elapsed <= 0) elapsed = 0;
  let liveSince = 0;
  if (isRunning) {
    const anchor = Number(x.lastActiveAt || x.started || 0);
    if (anchor > 0) {
      liveSince = anchor;
      if (elapsed <= 0 && x.started) {
        elapsed = 0;
        liveSince = Number(x.started);
      }
    }
  } else if (elapsed <= 0 && x.started) {
    const endTs = Number(x.finished || r?.finalizedAt || (x.status === 'completed' ? x.updated : 0) || 0);
    if (endTs >= Number(x.started)) elapsed = endTs - Number(x.started);
  }
  const currentElapsed = isRunning && liveSince > 0 ? elapsed + Math.max(0, nowSec - liveSince) : elapsed;
  const finishedAt = x.status === 'completed'
    ? (Number(x.finished || r?.finalizedAt || x.updated || 0) || null)
    : (['failed', 'cancelled', 'timed_out'].includes(x.status) && x.settled ? (Number(x.finished || x.updated || 0) || null) : null);
  return { isRunning, baseElapsed: elapsed, liveSince, currentElapsed, finishedAt };
}
function batchPlanningHtml(t){
  const p=t.planning;
  if(!p||!['failed','interrupted','needs_input','timed_out','billing_hold'].includes(p.status))return '';
  return `<div class="batch-planning-alert" role="alert"><div class="batch-planning-alert-main"><strong>整批准备中断</strong><span>${E(queueDisplayMessage(p))}</span></div><div class="queue-actions">${queueButton(p,{inspect:false})}</div></div>`;
}
function batchItems(t) {
  const rows = t.queueItems || [];
  const completedCount = rows.filter(x => x.status === 'completed').length;
  const phases = state?.config?.phases || ['素材整理', '文案与分镜', '配音与数字人', '画面与封面', '渲染与检查', '打包交付'];
  const completedDurations = rows
    .filter(x => x.status === 'completed')
    .map(x => batchItemTiming(x, (t.results || []).find(item => item.index === x.index)).currentElapsed)
    .filter(sec => Number.isFinite(sec) && sec > 0);
  const avgBuildSec = completedDurations.length
    ? completedDurations.reduce((a, b) => a + b, 0) / completedDurations.length
    : 0;
  const headingSummary = `${completedCount}/${t.count || rows.length} 条已完成${avgBuildSec > 0 ? ' · 均条耗时 ' + formatElapsedDuration(avgBuildSec) : ''}`;
  const itemsHtml = rows.map(x => {
    const r = (t.results || []).find(item => item.index === x.index);
    const hasVideo = Boolean(r?.video);
    const spec = (t.videoSpecs || [])[x.index] || {};
    const personId = r?.personId || x.person || spec.person || t.person || '';
    const personName = r?.personName || x.personName || spec.personName || t.personName || '数字人';
    const visualStyle = r?.videoStyleName
      || t.personVisualStyles?.[personId]?.videoStyleName
      || t.personVisualStyles?.[personId]?.coverName
      || '';
    const dialectLabel = dialectDisplayLabel(r?.dialect || t.personVoiceDialects?.[personId] || '');
    const titleText = (r?.title && (hasVideo || r.title !== t.title))
      ? r.title
      : `${personName} · 第 ${x.index + 1} 条视频`;
    const timing = batchItemTiming(x, r);
    const stageIdx = Math.max(0, Math.min(phases.length - 1, Number(x.phase || 0)));
    const stageLabel = timing.isRunning ? phases[stageIdx] : '';
    const videoDurText = r?.duration ? formatVideoDuration(r.duration) : '';
    const elapsedAttr = timing.isRunning && timing.liveSince > 0
      ? ` data-live-elapsed-base="${timing.baseElapsed.toFixed(2)}" data-live-elapsed-since="${timing.liveSince.toFixed(2)}"`
      : '';
    const elapsedText = timing.currentElapsed > 0
      ? formatElapsedDuration(timing.currentElapsed)
      : (timing.isRunning ? '0 秒' : '—');
    const finishFmt = timing.finishedAt ? formatBatchTimestamp(timing.finishedAt) : null;
    const finishText = finishFmt ? finishFmt.text : (timing.isRunning ? '制作中' : '—');
    const finishTitle = finishFmt?.full ? ` title="${E(finishFmt.full)}"` : '';
    const playerMeta = hasVideo ? {
      taskId: t.id,
      index: x.index,
      version: r.currentVersion || 'original',
      title: r.title || titleText,
      institutionName: t.institutionName || '',
      personName,
      video: r.video,
      videoPreview: r.videoPreview || '',
      cover: r.cover,
      coverThumb: r.coverThumb || '',
      package: r.package,
    } : null;
    const thumbSrc = r?.coverThumb || r?.cover;
    const thumbHtml = hasVideo && thumbSrc
      ? `<button type="button" class="batch-video-thumb" ${workPlayerTriggerAttrs(playerMeta)} aria-label="播放 ${E(titleText)}"><img src="${E(thumbSrc)}" alt="" loading="lazy"><span class="batch-thumb-play">${icon('play')}</span></button>`
      : `<div class="batch-video-thumb is-placeholder" aria-hidden="true">${icon('clapper')}</div>`;
    const titleEl = hasVideo
      ? `<button type="button" class="batch-video-title-btn" ${workPlayerTriggerAttrs(playerMeta)}>${E(titleText)}</button>`
      : `<strong class="batch-video-title-text">${E(titleText)}</strong>`;
    const metaParts = [personName, visualStyle, dialectLabel].filter(Boolean);
    const reviewCount = Array.isArray(r?.reviewNotices) ? r.reviewNotices.length : 0;
    const showNote = x.status !== 'completed' && x.status !== 'queued';
    const noteText = showNote ? queueDisplayMessage(x) : '';
    const noteClass = ['failed', 'interrupted', 'timed_out', 'billing_hold'].includes(x.status) ? ' is-error' : '';
    const playBtn = hasVideo
      ? `<button type="button" class="secondary batch-action-btn" ${workPlayerTriggerAttrs(playerMeta)}>${icon('play')} 播放</button>`
      : '';
    const downloadBtn = hasVideo && r.package
      ? `<a class="secondary batch-action-btn" href="${E(r.package)}" download>${icon('download')} 发布包</a>`
      : '';
    const extraAction = hasVideo ? (!x.settled ? queueButton(x, { inspect: false }) : '') : queueButton(x, { inspect: false });
    return `<div class="batch-video-row${timing.isRunning ? ' is-active' : ''}${['failed', 'interrupted', 'timed_out', 'billing_hold'].includes(x.status) ? ' is-issue' : ''}">
      <div class="batch-col-index" aria-label="本批第 ${x.index + 1} 条">${x.index + 1}</div>
      <div class="batch-col-video">
        ${thumbHtml}
        <div class="batch-video-info">
          <div class="batch-video-title-line">${titleEl}${reviewCount ? `<span class="batch-review-chip" title="含 ${reviewCount} 条视觉/口播复核提醒">复核提醒 ${reviewCount}</span>` : ''}</div>
          <div class="batch-video-attrs">${metaParts.map(p => `<span>${E(p)}</span>`).join('')}</div>
          ${noteText ? `<p class="batch-video-note${noteClass}">${E(noteText)}</p>` : ''}
        </div>
      </div>
      <div class="batch-col-status" data-col-label="状态">
        ${badge(queueStatusLabel(x), statusClass(x.status))}
        ${stageLabel ? `<small class="batch-stage-hint">${E(stageLabel)}</small>` : ''}
      </div>
      <div class="batch-col-duration" data-col-label="成片时长">${E(videoDurText || '—')}</div>
      <div class="batch-col-elapsed" data-col-label="制作耗时"><span${elapsedAttr}>${E(elapsedText)}</span></div>
      <div class="batch-col-finished" data-col-label="完成时间"${finishTitle}>${E(finishText)}</div>
      <div class="batch-col-actions">${playBtn}${downloadBtn}${extraAction}</div>
    </div>`;
  }).join('');
  return `<section class="batch-items panel" aria-label="本批视频">
    ${batchPlanningHtml(t)}
    <div class="section-heading"><h2>本批视频</h2><span>${E(headingSummary)}</span></div>
    <div class="batch-video-table" role="region" aria-label="本批视频明细">
      <div class="batch-video-head" aria-hidden="true">
        <span>#</span>
        <span>视频与属性</span>
        <span>状态</span>
        <span>成片时长</span>
        <span>制作耗时</span>
        <span>完成时间</span>
        <span class="batch-col-actions-head">操作</span>
      </div>
      <div class="batch-video-body">${itemsHtml}</div>
    </div>
  </section>`;
}
// Display batch order rather than historical global job IDs; retain the stored audit event.
const eventLogBeforeQueue = eventLog;
eventLog = function(t) {
  return eventLogBeforeQueue({...t, events:t.events.map(e=>({...e, message:e.message.replace(/^本批 (\d+) 条已进入队尾，序号 \d+[–-]\d+$/, '本批 $1 条已进入队尾，将按提交顺序制作')}))});
};
const taskCurrentBeforeQueue=taskCurrent;
taskCurrent=function(t){if(t.queueItems?.length&&['queued','partial','cancelled','timed_out'].includes(t.status)){const label=t.status==='queued'?'已排队，等待按顺序开始':t.status==='partial'?'本批已结束，完成的作品已保留':'本次制作已停止';return `<div class="current-step"><span>${icon(t.status==='partial'?'check':'clapper')}</span><div><h2>${label}</h2><p>${E(t.message)}</p></div></div>`;}return taskCurrentBeforeQueue(t);};
const taskBeforeQueue=renderTask;
renderTask=function(){taskBeforeQueue();const t=state.tasks.find(x=>x.id===selectedTask);if(!t?.queueItems?.length)return;const stageArea=$('#task-stages');if(stageArea){if(t.status==='queued'&&t.queueItems.every(x=>!x.phase))stageArea.innerHTML=stages(-1,false);stageArea.insertAdjacentHTML('afterend',batchItems(t));}};
const refreshBeforeQueue=refresh;
refresh=async function(paint=true,force=false){
  const oldQueue=state?.queue, oldAgent=state?.config.agent;
  const previous=state?.tasks.find(x=>x.id===selectedTask);
  await refreshBeforeQueue(paint,force);
  if(!paint)return;
  const queueChanged=JSON.stringify(oldQueue)!==JSON.stringify(state.queue);
  const agentChanged=oldAgent?.canDispatch!==state.config.agent.canDispatch;
  if(route==='tasks')paintProjectOverview();
  if(route!=='task')return;
  const t=state.tasks.find(x=>x.id===selectedTask);
  if(!t?.queueItems?.length)return;
  const row=taskAnswerRow(t), oldRow=previous&&taskAnswerRow(previous);
  if(previous?.status===t.status&&$('#task-controls')&&
     ((t.status==='queued'&&row?.answerSaved&&agentChanged)||
      (t.status==='needs_input'&&row?.answerPending&&!oldRow?.answerPending))){
    $('#task-controls').innerHTML=taskControls(t);
  }
  if(queueChanged&&$('.batch-items')){
    const scratch=document.createElement('div');
    scratch.innerHTML=batchItems(t);
    $('.batch-items').replaceWith(scratch.firstElementChild);
  }
};
document.addEventListener('click',async e=>{const b=e.target.closest('[data-action]');if(!b||!b.dataset.action.startsWith('queue-'))return;const action=b.dataset.action.slice(6);await busy(b,async()=>{try{await api('/api/queue/items/'+b.dataset.id+'/'+action,{});await refresh(false);if(route==='tasks')renderTasks();else if(route==='task')renderTask();notify(action==='cancel'?'已请求取消，现有成品与云端任务 ID 保留':action==='recover'?'已请求检查当前状态，请保持 Agent 连接；确认前不会开始下一条':'按原序号继续，不改变队列顺序');}catch(err){notify(err.message,true);}});});
document.addEventListener('click',e=>{
  const btn=e.target.closest('[data-action="avatar-recover-open"]');
  if(!btn)return;
  const itemId=btn.dataset.id, avatarId=btn.dataset.avatarId||'opening';
  const dialog=managementDialog('数字人提交状态不明（防重复扣费恢复）',btn);
  const body=dialog.querySelector('.management-dialog-content');
  body.innerHTML=`
    <p class="form-help">上次向火山引擎提交数字人任务时网络中断，系统已自动锁住重试防止重复扣费。请先在火山控制台核实本次提交结果，再选择一种恢复方式：</p>
    <form id="avatar-recover-form" class="auth-form" style="margin-top:12px">
      <div class="form-group">
        <label class="field-label" for="recover-task-id">方式一：平台已建单 — 填入云端 Task ID 续查（不重提、不扣费）</label>
        <input id="recover-task-id" name="taskId" class="input" placeholder="例如 7456123456789012345">
      </div>
      <div class="acceptance-actions" style="justify-content:flex-start;margin-bottom:16px">
        <button type="button" class="primary" data-recover-mode="attach_task_id">绑定 Task ID 并续查</button>
      </div>
      <hr style="border:0;border-top:1px solid var(--border);margin:12px 0">
      <div class="form-group">
        <span class="field-label">方式二：平台未建单 — 归档异常记录并重新提交</span>
        <label style="display:flex;gap:8px;align-items:flex-start;margin-top:6px">
          <input type="checkbox" id="recover-no-charge">
          <span>我已在火山引擎控制台核实无对应扣费任务，确认归档旧记录并重新提交</span>
        </label>
      </div>
      <p class="inline-error" id="avatar-recover-error" role="alert"></p>
      <div class="acceptance-actions">
        <button type="button" class="danger-button" data-recover-mode="archive_resubmit">确认未扣费并归档重提</button>
        <button type="button" class="secondary" data-close-recover>取消</button>
      </div>
    </form>`;
  body.querySelector('[data-close-recover]').onclick=()=>dialog.close();
  body.querySelectorAll('[data-recover-mode]').forEach(actionBtn=>{
    actionBtn.onclick=async()=>{
      const mode=actionBtn.dataset.recoverMode;
      const errEl=body.querySelector('#avatar-recover-error');
      errEl.textContent='';
      const payload={mode, avatarId};
      if(mode==='attach_task_id'){
        payload.taskId=(body.querySelector('#recover-task-id').value||'').trim();
        if(!payload.taskId){errEl.textContent='请先填写火山控制台查询到的 Task ID。';return;}
      }else{
        payload.confirmedNoCharge=Boolean(body.querySelector('#recover-no-charge').checked);
        if(!payload.confirmedNoCharge){errEl.textContent='请先勾选确认火山控制台无对应扣费任务。';return;}
      }
      await busy(actionBtn,async()=>{
        try{
          await api(`/api/queue/items/${itemId}/avatar-recover`,payload);
          dialog.close();
          await refresh(false);
          if(route==='task')renderTask(); else if(route==='tasks')renderTasks();
          notify(mode==='attach_task_id'?'已绑定云端 Task ID，队列将自动续查':'已归档旧记录并重新排队提交');
        }catch(err){errEl.textContent=err.message;}
      });
    };
  });
});
const chromeBeforeQueue=updateChrome;
updateChrome=function(){chromeBeforeQueue();$('#works-count').textContent=state.tasks.filter(t=>!(state.archives||[]).some(a=>a.id===t.id)).reduce((n,t)=>n+t.results.filter(r=>r.video).length,0)+(state.archives||[]).reduce((n,t)=>n+t.results.length,0)+state.institutions.filter(x=>x.reference).length;};
// acceptance.js starts the app after all lifecycle screens register.
