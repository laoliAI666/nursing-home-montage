'use strict';
const $ = (s, r = document) => r.querySelector(s);
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const E = escapeHTML;
function personPortraitUrl(p, { full = false } = {}) {
  if (!p || !p.id) return '';
  const qs = [];
  if (!full) qs.push('size=thumb');
  if (p.portraitVersion) qs.push('v=' + encodeURIComponent(p.portraitVersion));
  return `/media/person/${encodeURIComponent(p.id)}${qs.length ? '?' + qs.join('&') : ''}`;
}
window.personPortraitUrl = personPortraitUrl;
const paths = {
  clapper:'<path d="M4 8h16v12H4zM4 8l-1-4 16-3 1 4M7 3l3 4M13 2l3 4"/>',
  grid:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  person:'<circle cx="12" cy="8" r="4"/><path d="M4.5 21v-2a7.5 7.5 0 0 1 15 0v2"/>',
  settings:'<path d="m9 3-1 3-3 1-2 3 2 2-1 3 2 3 3-1 3 1 3-1 3 1 2-3-1-3 2-2-2-3-3-1-1-3z"/><circle cx="12" cy="11" r="3"/>',
  folder:'<path d="M3 7V5a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>',
  plus:'<path d="M12 5v14M5 12h14"/>',
  'arrow-right':'<path d="M4 12h15m-6-6 6 6-6 6"/>',
  'arrow-up-right':'<path d="M6 18 18 6M6 6h12v12"/>',
  'chevron-right':'<path d="m9 5 7 7-7 7"/>',
  check:'<path d="m5 12 4 4L19 6"/>',
  help:'<circle cx="12" cy="12" r="9"/><path d="M9.2 9a3 3 0 0 1 5.8 1c0 2-3 2-3 4M12 17h.01"/>',
  video:'<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
  image:'<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8" cy="8" r="1.5"/><path d="m3 17 5-5 4 4 4-6 5 6"/>',
  text:'<path d="M6 3h8l4 4v14H6zM14 3v5h4M9 12h6M9 16h6"/>',
  shield:'<path d="M12 3 4 6v6c0 5 8 9 8 9s8-4 8-9V6z"/><path d="m8 12 3 3 5-6"/>',
  music:'<path d="M9 18V5l11-2v13M9 8l11-2"/><ellipse cx="6" cy="18" rx="3" ry="2"/><ellipse cx="17" cy="16" rx="3" ry="2"/>',
  play:'<path d="m8 5 11 7-11 7z"/>',
  download:'<path d="M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5"/>',
  upload:'<path d="M12 15V3m-5 5 5-5 5 5M4 16v5h16v-5"/>',
  cloud:'<path d="M17.5 19H9a5 5 0 0 1-.8-9.94A6 6 0 0 1 19.7 11a4 4 0 0 1-2.2 8z"/>',
  clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v6l4 2"/>',
  eye:'<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7-10-7-10-7z"/><circle cx="12" cy="12" r="3"/>',
  close:'<path d="m6 6 12 12M6 18 18 6"/>',
  spark:'<path d="m12 3 2.5 6.5L21 12l-6.5 2.5L12 21l-2.5-6.5L3 12l6.5-2.5z"/>',
  save:'<path d="M4 3h13l4 4v14H3V3h1M7 3v6h10V3M7 21v-8h10v8"/>',
  box:'<path d="m12 2 9 5-9 5-9-5zM3 7v10l9 5 9-5V7M12 12v10M7.5 4.5l9 5"/>',
  retry:'<path d="M3 11a9 9 0 1 1 2 7M3 4v7h7"/>',
  stop:'<rect x="5" y="5" width="14" height="14" rx="2"/>',
  mic:'<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3M8 21h8"/>',
  search:'<circle cx="11" cy="11" r="7"/><path d="m20 20-3.6-3.6"/>',
  'arrow-up':'<path d="M12 19V5m-6 6 6-6 6 6"/>',
  alert:'<circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16.5h.01"/>'
};
const icon = name => `<svg viewBox="0 0 24 24" aria-hidden="true">${paths[name] || paths.clapper}</svg>`;
window.icon = icon;
function hydrateIcons(root = document) { root.querySelectorAll('[data-icon]').forEach(el => { el.innerHTML = icon(el.dataset.icon); }); }
let state, route = 'create', selectedTask, editPerson, personEditorDialog = null, personEditorOpener = null, worksFilter = 'all', uploadTarget = 'source', scanResult, toastTimer;
let createDraft = {};
const DEFAULT_BRAND = { name: 'UP·数智', description: '实拍 · 成片', defaultName: 'UP·数智', defaultDescription: '实拍 · 成片', hasCustomIcon: false, iconUrl: '/brand-icon.svg', faviconUrl: '/favicon.svg' };
window.workbenchBrand = { ...DEFAULT_BRAND };
window.applyWorkbenchBrand = function applyWorkbenchBrand(raw) {
  const b = { ...DEFAULT_BRAND, ...(raw && typeof raw === 'object' ? raw : {}) };
  b.name = String(b.name || '').trim() || DEFAULT_BRAND.name;
  b.description = raw && typeof raw === 'object' && 'description' in raw && raw.description !== null && raw.description !== undefined
    ? String(raw.description).trim()
    : DEFAULT_BRAND.description;
  b.iconUrl = b.iconUrl || DEFAULT_BRAND.iconUrl;
  b.faviconUrl = b.faviconUrl || DEFAULT_BRAND.faviconUrl;
  window.workbenchBrand = b;
  document.title = `${b.name} · 视频工作台`;
  const fav = $('#app-favicon');
  if (fav) {
    fav.href = b.faviconUrl;
    if (b.hasCustomIcon) fav.removeAttribute('type');
    else fav.setAttribute('type', 'image/svg+xml');
  }
  const link = $('#sidebar-brand');
  if (link) link.setAttribute('aria-label', `${b.name} 首页`);
  const sym = $('#sidebar-brand-symbol');
  if (sym) sym.classList.toggle('is-custom', Boolean(b.hasCustomIcon));
  const img = $('#sidebar-brand-icon');
  if (img && img.getAttribute('src') !== b.iconUrl) img.setAttribute('src', b.iconUrl);
  const nameEl = $('#sidebar-brand-name');
  if (nameEl) nameEl.textContent = b.name;
  const descEl = $('#sidebar-brand-desc');
  if (descEl) descEl.textContent = b.description;
  return b;
};
const main = $('#main');
const labels = {create:'制作工作台', works:'我的作品', people:'我的数字人', settings:'服务设置', onboarding:'首次使用指南', task:'制作详情', preview:'成品预览'};
const statusLabels = {draft:'待开始', queued:'等待接手', running:'制作中', needs_input:'执行中断', failed:'执行中断', interrupted:'可继续', cancelled:'已停止', timed_out:'制作超时', stopping:'正在停止', completed:'已完成'};
function statusClass(status) { return status === 'completed' ? '' : ['billing_hold','interrupted','queued','draft','stopping'].includes(status) ? 'warn' : ['failed','needs_input','cancelled','timed_out'].includes(status) ? 'error' : 'neutral'; }
function badge(text, cls = '') { return `<span class="badge ${cls}">${E(text)}</span>`; }
function notify(message, error = false) { const el = $('#toast'); clearTimeout(toastTimer); el.textContent = message; el.classList.toggle('error', error); el.hidden = false; toastTimer = setTimeout(() => el.hidden = true, error ? 6500 : 3800); }
async function api(path, data, options = {}) {
  const response = await fetch(path, {method:data === undefined ? 'GET' : 'POST', headers:data === undefined ? {} : {'Content-Type':'application/json'}, body:data === undefined ? undefined : JSON.stringify(data), ...options});
  const result = await response.json();
  if (!response.ok) {
    const err = new Error(result.error || '操作没有完成，请重试');
    err.status = response.status;
    err.code = result.code || '';
    throw err;
  }
  return result;
}
let draftTimer, workbenchExited = false;
function saveDraft() {
  clearTimeout(draftTimer);
  draftTimer = setTimeout(() => {
    draftTimer = undefined;
    api('/api/draft', createDraft).catch(() => notify('草稿暂未保存，请检查本地服务', true));
  }, 400);
}
async function exitWorkbench() {
  if (draftTimer !== undefined) {
    clearTimeout(draftTimer);
    draftTimer = undefined;
    await api('/api/draft', createDraft);
  }
  await api('/api/shutdown', {});
  workbenchExited = true;
  $('.app-shell').hidden = true;
  $('.skip').hidden = true;
  const message = $('#workbench-exited');
  message.hidden = false;
  message.querySelector('h2').focus();
}
function setRoute(next) { location.hash = next; }
function updateChrome() {
  const c = state.config;
  if (c.brand) window.applyWorkbenchBrand(c.brand);
  const ver = 'v' + c.version;
  $('#skill-version').textContent = ver;
  const footerVer = $('#footer-version');
  if (footerVer) footerVer.textContent = ver;
  const isServer = (window.deployMode || c.deployMode) === 'server';
  const footerMode = $('#footer-mode-label');
  if (footerMode) footerMode.textContent = isServer ? '云端团队工作台' : '本地工作台';
  const sideDesc = $('#sidebar-mode-desc');
  if (sideDesc) sideDesc.innerHTML = isServer ? '资料、任务与成品<br>在团队空间统一管理。' : '素材、配置与作品<br>都留在本地项目中。';
  const archives = state.archives || [];
  const products = state.tasks.filter(t=>!archives.some(a=>a.id===t.id))
    .reduce((n,t)=>n+t.results.filter(r=>r.video).length, 0)
    + archives.reduce((n,t)=>n+t.results.length, 0);
  $('#works-count').textContent = String(products + (state.institutions || []).filter(x=>x.reference).length);
  $('#setup-dot').hidden = allConfigured();
  const a = c.agent;
  $('#agent-dot').className = 'status-dot' + (a.uncertain ? ' muted' : a.state === 'connected' ? '' : a.state === 'error' ? ' error' : ' muted');
  $('#agent-status').textContent = a.mode==='local' ? (a.canDispatch?'本地制作已就绪':'模型待配置') : a.uncertain ? '等待进度回传' : a.state === 'connected' ? a.label+' 已连接' : a.state === 'checking' ? '正在连接 Agent…' : a.state === 'error' ? 'Agent 待连接' : '连接 '+a.label;
  document.querySelectorAll('[data-nav]').forEach(a => { if (a.dataset.nav === (route==='task'?'tasks':['preview','video'].includes(route)?'works':['institution','asset','institution-new'].includes(route)?'library':route)) a.setAttribute('aria-current','page'); else a.removeAttribute('aria-current'); });
  $('#page-label').textContent = route==='settings'&&location.hash==='#settings/music'?'配乐管理':labels[route] || labels.create;
}
const voicePlatforms={volcengine:'火山语音',minimax:'MiniMax',aliyun:'阿里百炼'};
const volcengineModels={'doubao-seed-tts-3.0':'豆包语音合成 3.0（支持跨方言）','seed-tts-2.0':'豆包语音合成 2.0（仅原音语种）'};
const aliyunModels={'qwen-audio-3.1-tts-plus':'千问 Qwen-Audio 3.1 TTS Plus','cosyvoice-v3.5-flash':'CosyVoice 3.5 Flash'};
const fallbackDialectCatalog={
  defaultLabel:'普通话（默认）',
  options:[
    {id:'yue',label:'广东话（粤语）',shortLabel:'广东话'},
    {id:'changsha',label:'长沙话（湖南话）',shortLabel:'长沙话'},
    {id:'chongqing',label:'重庆话',shortLabel:'重庆话'},
    {id:'shaanxi',label:'陕西话',shortLabel:'陕西话'},
  ],
  support:{
    aliyun:{'qwen-audio-3.1-tts-plus':['yue','changsha','chongqing','shaanxi'],'cosyvoice-v3.5-flash':['yue','changsha','shaanxi']},
    minimax:{'speech-2.8-hd':['yue'],'speech-2.8-turbo':['yue']},
    volcengine:{'doubao-seed-tts-3.0':['yue','changsha','chongqing','shaanxi'],'seed-tts-2.0':[]},
  },
  hints:{
    'aliyun:qwen-audio-3.1-tts-plus':'当前模型支持全部 4 种方言（广东话、长沙话、重庆话、陕西话），保存后可用于试听与配音；选广东话时 AI 写口播稿也会自动按粤语口语习惯生成。',
    'aliyun:cosyvoice-v3.5-flash':'当前模型支持广东话、长沙话（按湖南话合成）、陕西话；暂不支持重庆话（已置灰）；选广东话时 AI 写口播稿也会自动按粤语口语习惯生成。',
    minimax:'MiniMax 当前仅原生支持广东话（粤语）；长沙话、重庆话、陕西话暂不支持（已置灰）；选广东话时 AI 写口播稿也会自动按粤语口语习惯生成。',
    'volcengine:doubao-seed-tts-3.0':'当前模型支持全部 4 种方言（广东话、长沙话、重庆话按四川话合成、陕西话），保存后可用于试听与配音；选广东话时 AI 写口播稿也会自动按粤语口语习惯生成。',
    'volcengine:seed-tts-2.0':'豆包 2.0 复刻暂不支持通过参数切换方言（以上 4 种已置灰）；如需方言请切换至「豆包语音合成 3.0」或阿里百炼，或直接上传方言录音复刻。',
    volcengine:'豆包 2.0 复刻暂不支持通过参数切换方言（以上 4 种已置灰）；如需方言请切换至「豆包语音合成 3.0」或阿里百炼，或直接上传方言录音复刻。',
  },
};
function dialectCatalog() {return state.config?.voice?.dialects||fallbackDialectCatalog;}
function supportedDialectsFor(provider, model) {
  const s=dialectCatalog().support||{};
  if(provider==='aliyun')return s.aliyun?.[model]||[];
  if(provider==='minimax'){
    const m=model||state.config?.voice?.minimaxModel||'speech-2.8-hd';
    return s.minimax?.[m]||['yue'];
  }
  if(provider==='volcengine'){
    if(Array.isArray(s.volcengine))return s.volcengine;
    const m=model||state.config?.voice?.volcengineModel||'doubao-seed-tts-3.0';
    return s.volcengine?.[m]||[];
  }
  return [];
}
function dialectLabel(code, short=false) {
  if(!code)return short?'普通话':(dialectCatalog().defaultLabel||'普通话（默认）');
  const item=(dialectCatalog().options||[]).find(x=>x.id===code);
  return item?(short?item.shortLabel:item.label):code;
}
function dialectHintFor(provider, model) {
  const hints=dialectCatalog().hints||{};
  if(provider==='aliyun')return hints[`aliyun:${model}`]||'';
  if(provider==='volcengine')return hints[`volcengine:${model}`]||hints.volcengine||'';
  return hints[provider]||'';
}
function dialectOptionsHtml(selected, provider, model) {
  const cat=dialectCatalog();
  const allowed=new Set(supportedDialectsFor(provider,model));
  const current=selected&&allowed.has(selected)?selected:'';
  const base=`<option value="" ${current===''?'selected':''}>${E(cat.defaultLabel||'普通话（默认）')}</option>`;
  const items=(cat.options||[]).map(item=>{
    const ok=allowed.has(item.id);
    const text=ok?item.label:`${item.label}（当前模型不支持）`;
    return `<option value="${E(item.id)}" ${current===item.id?'selected':''} ${ok?'':'disabled'}>${E(text)}</option>`;
  }).join('');
  return base+items;
}
function volcengineModelOptions(selected) {
  return Object.entries(volcengineModels).map(([id,label])=>`<option value="${id}" ${id===selected?'selected':''}>${label}</option>`).join('');
}
function aliyunModelOptions(selected) {
  return Object.entries(aliyunModels).map(([id,label])=>`<option value="${id}" ${id===selected?'selected':''}>${label}</option>`).join('');
}
function voicePlatformOptions(selected) {
  return Object.entries(voicePlatforms).map(([id,label])=>`<option value="${id}" ${id===selected?'selected':''}>${label}</option>`).join('');
}
function boundVoicePlatform(person) {return person.voice_provider||'volcengine';}
function voiceConfigured(config, provider) {
  if(provider==='aliyun')return config.voice.aliyunConfigured;
  return provider==='minimax'?config.voice.minimaxConfigured:config.connection.speech;
}
function hasServices() {
  const c=state.config;
  const people=c.people.filter(person=>person.ready);
  const hasVoice=people.length?people.some(person=>voiceConfigured(c,boundVoicePlatform(person))):voiceConfigured(c,c.voice.provider);
  return hasVoice&&c.connection.ak&&c.connection.sk;
}
function hasPerson() { return state.config.people.some(p => p.ready); }
function allConfigured() { return hasServices() && hasPerson() && state.config.agent.state === 'connected'; }
function heading(title, text, action = '') { return `<div class="page-heading"><div><h1>${title}</h1><p>${text}</p></div>${action}</div>`; }
function stages(phase = -1, running = false) {
  return `<section class="workflow ${running ? 'is-running' : ''}" aria-label="制作流程"><div class="workflow-heading"><h2>${running ? '每一步，都看得见' : '一条视频，这样完成'}</h2><p>${phase >= 0 ? '进度按实际制作阶段更新' : '由 Agent 按步骤完成'}</p></div><div class="stage-strip">${state.config.phases.map((name, i) => `<div class="stage ${i < phase ? 'done' : i === phase ? 'active' : ''}"><strong>${E(name)}</strong></div>`).join('')}</div></section>`;
}
function previewPanel(result, task) {
  const institution = state.institutions?.find(x=>x.id===(task?.institutionId||createDraft.institutionId));
  const reference = institution && !institution.reference ? {...state.reference,available:false} : state.reference;
  const cover = result?.cover || (reference.available ? reference.cover : null);
  const video = result?.video || (!task && reference.available ? reference.video : null);
  return `<aside class="panel preview-panel"><div class="panel-top"><h2>${result ? '本次制作预览' : reference.available ? '已认可的效果参考' : '制作预览'}</h2>${video ? `<button class="text-button" data-action="preview" ${task && result ? `data-id="${E(task.id)}" data-index="${result.index}"` : 'data-reference="true"'}>播放 ${icon('arrow-up-right')}</button>` : badge('9:16','neutral')}</div><div class="preview-frame">${cover ? `<img src="${E(cover)}" alt="${result ? '本次视频封面' : '已认可项目样片封面'}">` : `<div class="preview-empty"><h3>你的下一条<br>好视频，<br>从这里开始。</h3><p>实拍素材 · 数字人口播<br>封面、视频与发布文案，一起交付。</p></div>`}${video ? `<button class="play-button" aria-label="播放${result ? '本次成片' : '项目样片'}" data-action="preview" ${task && result ? `data-id="${E(task.id)}" data-index="${result.index}"` : 'data-reference="true"'}>${icon('play')}</button>` : ''}</div><div class="preview-meta"><span>1080 × 1920 · 竖版</span><span>${result ? '本次作品' : reference.available ? '已认可样片' : '等待本次成片'}</span></div><p class="preview-caption">${!result && !reference.available ? '本次封面和视频生成后，会显示在任务详情。<br>完成的作品自动归入这家机构。' : task && !result ? '这里展示该机构已认可样片。<br>本次封面生成后会自动更新。' : result ? '本次作品会在这里呈现。<br>完成后可预览视频、下载发布包。' : '一段真实的养老生活，一份清楚的介绍。<br>把素材交给 Agent，把故事带给更多人。'}</p><div class="deliverables"><span>${icon('video')}竖版视频</span><span>${icon('image')}独立封面</span><span>${icon('text')}发布文案</span></div></aside>`;
}
function taskRows(tasks) {
  if (!tasks.length) return `<div class="empty-row"><div class="empty-mark">${icon('clapper')}<div><strong>下一条好作品，从这里开始</strong><p>选好素材、写下要求，制作记录会保存在这里。</p></div></div><button class="text-button" data-action="focus-source">开始创作 ${icon('arrow-right')}</button></div>`;
  return `<div class="task-list">${tasks.map(t => `<div class="task-row"><div class="task-miniature">${t.results[0]?.cover ? `<img src="${E(t.results[0].cover)}" alt="">` : icon('clapper')}</div><div class="task-info"><strong>${E(t.title)}</strong><p>${E(t.personName)} · ${E(t.message)}</p></div>${badge(statusLabels[t.status],statusClass(t.status))}<div class="task-progress"><span>${['completed','awaiting_acceptance','accepted'].includes(t.status) ? '已完成全部阶段' : `${Math.min(t.phase,6)} / 6 阶段完成`}</span><div class="progress-track"><span style="width:${t.progress}%"></span></div></div><a class="text-button" href="#task/${t.id}">查看 ${icon('chevron-right')}</a></div>`).join('')}</div>`;
}
function renderCreate() {
  const c = state.config;
  const people = c.people;
  const person = people.find(p => p.id === createDraft.person) || people.find(p => p.isDefault) || people[0];
  if (person && !createDraft.person) createDraft.person = person.id;
  const source = createDraft.source || '';
  const folderName = source.split(/[\\/]/).filter(Boolean).pop();
  main.innerHTML = `${heading('让实拍素材，讲一个好故事。','从一份机构资料，到一条完整视频。交给你的 Agent。',`<div class="heading-note">${icon('shield')} 本地保存，随时继续</div>`)}${!allConfigured() ? `<div class="setup-banner">${icon('spark')}<div><h3>${!hasServices() || !hasPerson() ? '先用几分钟，准备好你的工作台' : '素材和人物已就绪，连接 Agent 即可制作'}</h3><p>${!hasServices() ? '填好服务 Key，配置一个数字人，以后每次直接开始。' : !hasPerson() ? '补齐人物照片与音色，让每条视频都有自己的主角。' : '沿用 Agent 的 Agent 与 skill，制作进度会同步到这里。'}</p></div><a class="secondary" href="${hasServices() && hasPerson() ? '#settings' : '#onboarding'}">${hasServices() && hasPerson() ? '连接 '+a.label : '开始准备'} ${icon('arrow-right')}</a></div>` : ''}<div class="create-grid"><section class="panel create-panel"><div class="panel-top"><h2>开始一条新视频</h2><span class="draft-label">${icon('save')} 制作草稿自动保留</span></div><form id="create-form"><div class="form-group"><div class="label-row"><label>机构素材</label><button type="button" class="text-button" data-action="import-source">导入文件夹 ${icon('arrow-up-right')}</button></div><button type="button" class="source-select" id="source-drop" data-action="pick-source"><span class="source-icon">${icon('folder')}</span><span class="source-content"><strong>${E(folderName || '选择本地素材文件夹')}</strong><small>${source ? '已选择 · 点击更换' : '实拍视频、照片，以及机构的文字介绍'}</small></span>${icon(source ? 'check' : 'plus')}</button>${source ? `<p class="source-path">${E(source)}</p>` : ''}<div id="source-info">${sourceInfo()}</div><details class="file-table"><summary>手动填写文件夹路径</summary><input class="input" name="source" value="${E(source)}" placeholder="粘贴本地文件夹路径"><button class="text-button" type="button" data-action="scan-source">读取这个文件夹 ${icon('arrow-right')}</button></details></div><div class="form-group"><div class="label-row"><label for="requirements">你想怎么介绍这家机构？<span class="optional">可选</span></label></div><textarea id="requirements" name="requirements" placeholder="比如：带家属看看这里的一天，突出餐饮、活动和居住环境，语气亲切自然。">${E(createDraft.requirements)}</textarea><p class="form-help">AI 会结合真实资料写文案、选镜头。你只需要说清楚想表达什么。</p></div><details class="form-group" ${createDraft.facts ? 'open' : ''}><summary class="field-label">补充机构介绍<span class="optional">素材里没有文字介绍时填写</span></summary><textarea name="facts" aria-label="机构事实介绍" style="margin-top:11px" placeholder="填写机构名称、位置、设施与服务等真实信息。">${E(createDraft.facts)}</textarea></details><div class="form-group"><div class="label-row"><label for="person-select">这次，谁来出镜？</label><a class="text-button" href="#people">管理数字人 ${icon('chevron-right')}</a></div><div class="person-picker">${person?.hasPortrait ? `<img class="person-thumb" id="selected-portrait" data-person-portrait="${E(person.id)}" src="${E(personPortraitUrl(person))}" alt="${E(person.name)}">` : `<span class="person-thumb" style="display:grid;place-items:center">${icon('person')}</span>`}<select name="person" id="person-select" ${!people.length ? 'disabled' : ''}>${people.length ? people.map(p => `<option value="${E(p.id)}" ${person?.id === p.id ? 'selected' : ''}>${E(p.name)}</option>`).join('') : '<option>先添加一个数字人</option>'}</select>${person?.ready ? badge('已就绪') : badge('待配置','warn')}</div></div><div class="form-row"><div class="form-group"><label class="field-label" for="title-input" style="margin-bottom:9px">给作品起个名字<span class="optional">可选</span></label><input class="input" id="title-input" name="title" value="${E(createDraft.title)}" placeholder="例如：养老院探访 · 日常生活"></div><div class="form-group"><label class="field-label" for="count-input" style="margin-bottom:9px">制作数量</label><select name="count" id="count-input">${[1,2,3,5,10].map(n => `<option value="${n}" ${Number(createDraft.count || 1) === n ? 'selected' : ''}>${n} 条${n > 1 ? ' · 同机构不同讲法' : ''}</option>`).join('')}</select></div></div><div class="switch-row"><label for="music-check">${icon('music')} 添加轻柔背景音乐</label><input class="switch" id="music-check" name="music" type="checkbox" ${(createDraft.music ?? c.preferences.music) ? 'checked' : ''}></div><div class="error-slot" id="create-error" role="alert"></div><button class="primary wide" type="submit">${icon('spark')} 开始制作 ${icon('arrow-right')}</button><p class="submit-hint">自动保存任务 · 页面可随时关闭，保持本地服务运行即可</p></form></section>${previewPanel()}</div>${stages()}<div class="section-heading"><h2>最近的制作</h2><a class="text-button" href="#works">全部作品 ${icon('arrow-right')}</a></div><div id="recent-tasks">${taskRows(state.tasks.slice(0,3))}</div>`;
  bindCreate();
}
function sourceInfo() { return scanResult && scanResult.folder === createDraft.source ? `<div class="source-files"><span>${icon('video')}${scanResult.counts.video} 段视频</span><span>${icon('image')}${scanResult.counts.image} 张照片</span><span>${icon('text')}${scanResult.counts.text} 份介绍</span></div><details class="file-table"><summary>查看 ${scanResult.files.length} 个素材文件</summary><ul>${scanResult.files.slice(0,100).map(f => `<li>${icon(f.kind === 'video' ? 'video' : f.kind === 'image' ? 'image' : 'text')}${E(f.name)}</li>`).join('')}</ul></details>` : ''; }
function bindCreate() {
  const f = $('#create-form');
  f.addEventListener('input', () => { const v = Object.fromEntries(new FormData(f)); createDraft = {...v, music:f.elements.music.checked}; saveDraft(); });
  f.addEventListener('submit', async e => {
    e.preventDefault();
    const button = f.querySelector('[type=submit]');
    const error = $('#create-error'); error.className = 'inline-error error-slot'; error.textContent = '';
    await busy(button, async () => {
      try {
        const t = await api('/api/tasks', {...createDraft, source: f.elements.source.value || createDraft.source, music:f.elements.music.checked, person:f.elements.person.value, count:Number(f.elements.count.value)});
        await refresh(false);
        if (state.config.agent.state === 'connected') {
          await api(`/api/tasks/${t.id}/start`, {}); await refresh(false); setRoute('task/' + t.id);
        } else { notify('制作要求已保存，连接 Agent 后即可开始'); setRoute('task/' + t.id); }
      } catch (err) { error.textContent = err.message; }
    });
  });
  $('#person-select').addEventListener('change', () => { const person = state.config.people.find(p => p.id === f.elements.person.value); const img = $('#selected-portrait'); if (img && person?.hasPortrait) {img.src = personPortraitUrl(person); img.dataset.personPortrait = person.id; img.alt = person.name;} });
}
function credentialStatus(saved) {
  return saved ? `<span class="saved-mark">${icon('check')} 已保存</span>` : badge('待填写','warn');
}
function credentialLink(url, label) {
  return `<a class="credential-link" href="${E(url)}" target="_blank" rel="noopener noreferrer">${E(label)} ${icon('arrow-up-right')}</a>`;
}
function modelKeyGuide(provider) {
  if(provider==='ark')return credentialLink('https://ark.volcengine.com/region:cn-beijing/apiKey?apikey=%7B%7D','获取火山方舟 API Key');
  if(provider==='deepseek')return credentialLink('https://platform.deepseek.com/api_keys','获取 DeepSeek API Key');
  return `到 Base URL 对应的服务商后台创建 Key。如果使用 OpenAI，${credentialLink('https://platform.openai.com/api-keys','打开 OpenAI API Keys')}。`;
}
function volcengineSpeechKeyUrl(project) {
  return 'https://console.volcengine.com/speech/new/setting/apikeys?projectName='+encodeURIComponent(project?.trim()||'default');
}
function credentialField(name, label, saved, placeholder, maxLength, guide='') {
  return `<div class="form-group">
    <div class="label-row"><label for="key-${name}">${label}</label>${credentialStatus(saved)}</div>
    <div class="input-wrap">
      <input id="key-${name}" class="input" name="${name}" type="password" autocomplete="new-password" spellcheck="false"
        ${maxLength?`maxlength="${maxLength}"`:''} placeholder="${saved ? '已配置 · 留空保留原值' : placeholder}">
      <button type="button" class="reveal" data-action="reveal" aria-label="显示${label}" aria-pressed="false">${icon('eye')}</button>
    </div>
    ${guide}
  </div>`;
}
function modelSettings() {
  const model = state.config.model;
  const provider = model.providers[model.provider];
  const custom = model.providers.custom;
  const isCustom = model.provider==='custom';
  return `<section class="panel">
    <div class="settings-section-heading"><span>${icon('spark')}</span><div><h2>制作模型</h2>
    <p>用于策划、选片和视觉复核。</p></div></div>
    <div class="form-row">
      <div class="form-group"><label class="field-label" for="model-provider">模型平台</label>
      <select id="model-provider" name="model_provider">${Object.entries(model.providers).map(([id,p])=>`<option value="${E(id)}" ${id===model.provider?'selected':''}>${E(p.label)}</option>`).join('')}</select></div>
      <div class="form-group"><label class="field-label" for="model-id">模型 ID</label>
      <input class="input" id="model-id" name="model_id" value="${E(provider.model)}" placeholder="输入服务提供的模型 ID" spellcheck="false" maxlength="160"></div>
    </div>
    <p class="form-help" id="model-preset-url" ${isCustom?'hidden':''}>官方地址 <code id="model-url">${E(provider.baseUrl)}</code></p>
    <div class="form-group" id="model-base-url-fields" ${isCustom?'':'hidden'}>
      <label class="field-label" for="model-base-url">Base URL</label>
      <input id="model-base-url" name="model_base_url" class="input" type="url" spellcheck="false" maxlength="1024"
        value="${E(custom?.baseUrl || '')}" placeholder="例如 https://api.example.com/v1" ${isCustom?'':'disabled'}>
      <p class="form-help">填服务商给的接口地址。工作台会自动补上 /chat/completions。</p>
    </div>
    ${credentialField('model_key','模型 API Key',provider.configured,'粘贴当前地址的推理 API Key',512,
      `<p class="form-help" id="model-key-guide">${modelKeyGuide(model.provider)}</p>`)}
    <details class="form-group" id="model-advanced" ${isCustom?'':'hidden'}>
      <summary class="field-label">高级选项</summary>
      <p class="form-help">鉴权方式为 Bearer API Key。如果服务不支持 JSON 模式，可以改用提示词。</p>
      <fieldset class="form-group">
        <legend class="field-label">JSON 输出方式</legend>
        <label><input type="radio" name="model_output_mode" value="json" ${custom?.outputMode==='prompt'?'':'checked'}> JSON 模式（默认）</label>
        <label><input type="radio" name="model_output_mode" value="prompt" ${custom?.outputMode==='prompt'?'checked':''}> 用提示词要求 JSON</label>
      </fieldset>
    </details>
    <div class="form-group">
      <label class="field-label" for="production-timeout">单条制作时限（分钟）</label>
      <input class="input" id="production-timeout" name="production_timeout" type="number" min="1" step="1" required value="${E(model.productionTimeoutMinutes)}">
      <p class="form-help">从接单开始计时，超时停止该条并保留已有文件。</p>
    </div>
    <p class="form-help">制作时会向所选平台发送必要的机构说明和审核抽帧。连接测试只发送一张合成色块图。</p>
    ${serviceTestControl('model','测试模型连接')}
  </section>`;
}
function serviceTestControl(kind,label,detail='') {
  return `<div class="form-group"><button type="button" class="secondary" data-test-service="${kind}">${label}</button>
    ${detail?`<p class="form-help">${detail}</p>`:''}<p class="form-help" role="status" id="test-${kind}-result"></p></div>`;
}
function speechTestOptions(config, provider) {
  const people=config.people.filter(person=>person.ready&&boundVoicePlatform(person)===provider);
  const selected=people.find(person=>person.isDefault)||people[0];
  return people.length?people.map(person=>`<option value="${E(person.id)}" ${person===selected?'selected':''}>${E(person.name)}</option>`).join('')
    : '<option value="">还没有绑定此平台音色的人物</option>';
}
function productionServiceSettings(config) {
  const conn = config.connection;
  const storageProvider = conn.storage.provider || (config.deployMode === 'server' ? 'tos' : 'tmpfile');
  const isTos = storageProvider === 'tos';
  const isOss = storageProvider === 'oss';
  const isPrivateBucket = isTos || isOss;
  const isServer = config.deployMode === 'server';
  const provider=config.voice.provider, fire=provider==='volcengine';
  const testOptions=speechTestOptions(config,provider);
  const canTest=config.people.some(person=>person.ready&&boundVoicePlatform(person)===provider);
  return `<section class="panel" aria-labelledby="production-services-title">
    <div class="settings-section-heading"><span>${icon('clapper')}</span><h2 id="production-services-title">制作服务</h2></div>
    <section class="settings-service" aria-labelledby="speech-settings-title">
      <div class="settings-service-heading">
        <h3 id="speech-settings-title">语音合成与复刻</h3>
      </div>
      <div class="form-group">
        <h4 class="field-label">音色复刻设置</h4>
        <div class="form-group"><label class="field-label" for="voice-provider">默认语音平台</label>
          <select name="voice_provider" id="voice-provider">${voicePlatformOptions(provider)}</select>
          <p class="form-help">新增数字人默认用这个平台，添加或编辑人物时也能单独选。</p>
        </div>
        <fieldset class="provider-fields" data-speech-provider="volcengine" ${fire?'':'hidden disabled'}>
        ${credentialField('api_key','火山语音 API Key',conn.speech,'填写火山语音 API Key',undefined,
          `<p class="form-help" id="fire-speech-key-guide">${credentialLink(volcengineSpeechKeyUrl(config.voice.project),'获取该项目的火山语音 API Key')}</p>`)}
        <div class="form-group">
          <label class="field-label" for="volcengine-model">默认火山语音模型</label>
          <select name="volcengine_model" id="volcengine-model">${volcengineModelOptions(config.voice.volcengineModel||'doubao-seed-tts-3.0')}</select>
          <p class="form-help">新复刻默认用这个模型，也可以在数字人页另选。使用 3.0 需在火山控制台开通「豆包语音合成模型 3.0」。</p>
        </div>
        <div class="form-group">
          <label class="field-label" for="voice-project">火山项目</label>
          <input class="input" name="voice_project" id="voice-project" value="${E(config.voice.project)}" placeholder="default">
          <p class="form-help">复刻时优先用空槽位。拉取列表需要先保存下方的火山 AK / SK。</p>
          <div class="person-voice-actions">
            <button class="secondary" type="button" data-action="view-voice-slots">拉取音色槽位</button>
            <a href="https://console.volcengine.com/speech/new/overview?projectName=${encodeURIComponent(config.voice.project)}" target="_blank" rel="noreferrer">到火山购买预付费音色</a>
          </div>
        </div>
        </fieldset>
        <fieldset class="provider-fields" data-speech-provider="minimax" ${provider==='minimax'?'':'hidden disabled'}>
        <div class="form-group">
          <div class="label-row"><label for="minimax-api-key">MiniMax API Key</label>${credentialStatus(config.voice.minimaxConfigured)}</div>
          <input class="input" id="minimax-api-key" name="minimax_api_key" type="password" autocomplete="new-password" maxlength="512"
            placeholder="${config.voice.minimaxConfigured?'已配置 · 留空保留原值':'填写 MiniMax 开放平台 API Key'}">
          <p class="form-help">${credentialLink('https://platform.minimax.cn/console/keys','获取 MiniMax 接口密钥')}</p>
        </div>
        <div class="form-group">
          <label class="field-label" for="minimax-model">MiniMax 合成模型</label>
          <select name="minimax_model" id="minimax-model">
            <option value="speech-2.8-hd" ${config.voice.minimaxModel==='speech-2.8-hd'?'selected':''}>2.8 HD · 音质优先</option>
            <option value="speech-2.8-turbo" ${config.voice.minimaxModel==='speech-2.8-turbo'?'selected':''}>2.8 Turbo · 速度优先</option>
          </select>
        </div>
        </fieldset>
        <fieldset class="provider-fields" data-speech-provider="aliyun" ${provider==='aliyun'?'':'hidden disabled'}>
          <div class="form-group">
            <div class="label-row"><label for="aliyun-api-key">百炼 API Key（北京）</label>${credentialStatus(config.voice.aliyunConfigured)}</div>
            <input class="input" id="aliyun-api-key" name="aliyun_api_key" type="password" autocomplete="new-password" maxlength="512"
              placeholder="${config.voice.aliyunConfigured?'已配置 · 留空保留原值':'填写阿里百炼北京区 API Key'}">
            <p class="form-help">${credentialLink('https://bailian.console.aliyun.com/cn-beijing/model/settings/api-key','获取百炼北京区 API Key')}</p>
          </div>
          <div class="form-group">
            <label class="field-label" for="aliyun-workspace">北京区业务空间 ID <span class="optional">使用百炼时必填</span></label>
            <input class="input" name="aliyun_workspace" id="aliyun-workspace" value="${E(config.voice.aliyunWorkspace)}" placeholder="例如 ws-xxxxxxxx" maxlength="63" required aria-describedby="aliyun-workspace-help">
            <p class="form-help" id="aliyun-workspace-help">${credentialLink('https://bailian.console.aliyun.com/cn-beijing','打开百炼北京区控制台')}。点击右上角的「默认业务空间」或当前空间名称，复制「业务空间ID」一行，直接粘贴到这里。</p>
          </div>
          <div class="form-group">
            <label class="field-label" for="aliyun-model">默认百炼语音模型</label>
            <select name="aliyun_model" id="aliyun-model">${aliyunModelOptions(config.voice.aliyunModel)}</select>
            <p class="form-help">新复刻默认用这个模型，也可以在数字人页另选。</p>
          </div>
        </fieldset>
      </div>
      <div class="form-group"><label class="field-label" for="test-person">测试音色</label>
        <select id="test-person" ${canTest?'':'disabled'}>${testOptions}</select>
        <p class="form-help" id="speech-test-note" ${canTest?'hidden':''}>先在「数字人」绑定此平台的音色，再回来测试。</p>
      </div>
      ${serviceTestControl('speech','测试语音连接','用所选音色合成四字短句，按语音平台规则计费。')}
    </section>
    <section class="settings-service" aria-labelledby="avatar-settings-title">
      <div class="settings-service-heading">
        <h3 id="avatar-settings-title">数字人视频 · 火山 OmniHuman 2.0</h3>
        <span class="badge ${conn.ak && conn.sk ? 'ok' : 'warn'}" id="avatar-pool-summary">总并发 ${Number(conn.totalAvatarConcurrency || 1)} 路</span>
      </div>
      <p class="form-help form-group">生成数字人视频时，配音可以来自任一语音平台，视频仍由火山生成。支持单账号提额或配置多组独立火山主账号并池并发。</p>
      <div class="form-row">${credentialField('ak','主账号 Access Key ID',conn.ak,'填写 Access Key ID')}${credentialField('sk','主账号 Secret Access Key',conn.sk,'填写 Secret Access Key')}</div>
      <div class="form-row">
        <div class="form-group"><label class="field-label" for="avatar-concurrency">主账号并发上限（路）</label>
          <input class="input" type="number" min="1" max="12" step="1" name="avatar_concurrency" id="avatar-concurrency" value="${Number(conn.avatarConcurrency || 1)}">
        </div>
        <div class="form-group" style="display:flex;align-items:flex-end;padding-bottom:4px">
          <p class="form-help" style="margin:0">${credentialLink('https://console.volcengine.com/iam/keymanage/','获取火山 Access Key ID 和 Secret Access Key')}</p>
        </div>
      </div>
      ${serviceTestControl('avatar','测试主账号连接','只验证任务查询权限。')}
      <div class="avatar-pool-panel" style="margin-top:14px;padding-top:12px;border-top:1px dashed var(--line)">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px">
          <strong style="font-size:13px">多账号并发池（可选）</strong>
          <button type="button" class="secondary" id="add-avatar-account-btn">+ 添加备用火山账号</button>
        </div>
        <p class="form-help" style="margin-top:0">多组独立火山主账号自动负载均衡与限流切号；中转存储统一复用下方 OSS 或主账号 TOS 预签名直链。</p>
        <div id="avatar-accounts-list" style="display:grid;gap:10px;margin-top:8px">
          ${(conn.avatarAccounts || []).filter(a => !a.isPrimary).map((acc, idx) => avatarAccountCardHtml(acc, idx)).join('')}
        </div>
      </div>
    </section>
    <section class="settings-service" aria-labelledby="storage-settings-title">
      <div class="settings-service-heading"><h3 id="storage-settings-title">数字人音频中转</h3></div>
      <div class="form-group"><label class="field-label" for="storage-provider">音频中转方式</label>
        <select id="storage-provider" name="storage_provider">
          <option value="tos" ${isTos?'selected':''}>火山引擎 TOS · 国内私有存储桶（推荐，30 分钟直链用完即删）</option>
          <option value="oss" ${isOss?'selected':''}>阿里云 OSS · 国内私有存储桶（推荐，30 分钟直链用完即删）</option>
          <option value="tmpfile" ${!isPrivateBucket?'selected':''}>tmpfile · 海外匿名公网图床（仅限本机临时试用）</option>
        </select>
        <div id="tmpfile-note" ${isPrivateBucket?'hidden':''}>
          <p class="form-help">tmpfile 会将克隆音色口播上传至海外匿名图床保留 7 天，持有直链者均可下载，且国内服务器访问易超时或 403。</p>
          ${isServer ? `<label class="checkbox-label" style="display:flex;gap:8px;align-items:flex-start;margin-top:8px"><input type="checkbox" name="tmpfile_risk_confirmed" id="tmpfile-risk-confirmed" ${conn.storage.tmpfile_risk_confirmed?'checked':''}><span>我已了解语音外泄与海外中转超时风险，仍确认在云端模式下临时使用 tmpfile</span></label>` : ''}
        </div>
      </div>
      <fieldset class="provider-fields" id="tos-fields" ${isPrivateBucket?'':'hidden disabled'}>
        <div class="form-group"><label class="field-label" for="bucket">存储桶名称</label>
          <input class="input" name="bucket" id="bucket" value="${E(conn.storage.bucket || '')}">
        </div>
        <div class="form-row">
          <div class="form-group"><label class="field-label" for="region">区域</label>
            <input class="input" name="region" id="region" placeholder="cn-beijing" value="${E(conn.storage.region || '')}"></div>
          <div class="form-group"><label class="field-label" for="endpoint">Endpoint</label>
            <input class="input" name="endpoint" id="endpoint" placeholder="${isOss?'oss-cn-beijing.aliyuncs.com':'tos-cn-beijing.volces.com'}" value="${E(conn.storage.endpoint || '')}"></div>
        </div>
        <div class="form-row" id="oss-cred-fields" ${isOss?'':'hidden'}>
          ${credentialField('oss_ak','阿里云 OSS AccessKey ID',Boolean(conn.storage.ossAk),'填写阿里云 OSS AccessKey ID')}
          ${credentialField('oss_sk','阿里云 OSS AccessKey Secret',Boolean(conn.storage.ossSk),'填写阿里云 OSS AccessKey Secret')}
        </div>
        <p class="form-help">预签名直链有效期自动封顶为 30 分钟，数字人任务结束后自动删除云端音频对象。</p>
        ${serviceTestControl('storage','测试对象存储','检查存储桶上传、30 分钟预签名读取与自动删除权限。')}
      </fieldset>
    </section>
  </section>`;
}
function avatarAccountCardHtml(acc = {}, idx = 0) {
  const id = acc.id || '';
  const label = acc.label || `备用账号 ${idx + 1}`;
  const conc = Number(acc.concurrency || 1);
  const enabled = acc.enabled !== false;
  const statusClass = acc.status === 'healthy' ? 'ok' : (acc.status === 'cooling' || acc.status === 'circuit_open' ? 'warn' : '');
  const statusText = acc.statusLabel || (acc.configured ? '已配置' : '待填写');
  return `<div class="avatar-pool-row" data-avatar-account-id="${E(id)}" style="padding:10px 12px;border:1px solid var(--line);border-radius:10px;background:var(--surface-soft,rgba(0,0,0,.02))">
    <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;flex-wrap:wrap">
      <div style="display:flex;align-items:center;gap:8px">
        <input class="input" data-pool-field="label" value="${E(label)}" placeholder="账号备注" style="width:150px;padding:6px 8px">
        <span class="badge ${statusClass}">${E(statusText)}${acc.inUse ? ` · 占用 ${acc.inUse}/${conc}` : ''}</span>
      </div>
      <div style="display:flex;align-items:center;gap:8px">
        <label style="display:inline-flex;align-items:center;gap:4px;font-size:12px">并发 <input class="input" type="number" min="1" max="12" step="1" data-pool-field="concurrency" value="${conc}" style="width:62px;padding:5px 6px"></label>
        <label style="display:inline-flex;align-items:center;gap:4px;font-size:12px"><input type="checkbox" data-pool-field="enabled" ${enabled ? 'checked' : ''}> 启用</label>
        <button type="button" class="text-button" data-action="remove-avatar-account" style="color:var(--danger,#b42318)">移除</button>
      </div>
    </div>
    <div class="form-row">
      <div class="form-group" style="margin-bottom:0"><label class="field-label">Access Key ID ${acc.ak ? '<span class="saved-mark">已保存</span>' : ''}</label><input class="input" type="password" autocomplete="off" data-pool-field="ak" placeholder="${acc.ak ? '已配置 · 留空保留原值' : '填写备用 Access Key ID'}"></div>
      <div class="form-group" style="margin-bottom:0"><label class="field-label">Secret Access Key ${acc.sk ? '<span class="saved-mark">已保存</span>' : ''}</label><input class="input" type="password" autocomplete="off" data-pool-field="sk" placeholder="${acc.sk ? '已配置 · 留空保留原值' : '填写备用 Secret Access Key'}"></div>
    </div>
  </div>`;
}
function collectAvatarAccounts(form) {
  return [...form.querySelectorAll('#avatar-accounts-list .avatar-pool-row')].map(row => ({
    id: row.dataset.avatarAccountId || '',
    label: row.querySelector('[data-pool-field="label"]')?.value?.trim() || '',
    concurrency: Number(row.querySelector('[data-pool-field="concurrency"]')?.value || 1),
    enabled: Boolean(row.querySelector('[data-pool-field="enabled"]')?.checked),
    ak: row.querySelector('[data-pool-field="ak"]')?.value?.trim() || '',
    sk: row.querySelector('[data-pool-field="sk"]')?.value?.trim() || '',
  }));
}
function modelFields(form) {
  return {provider:form.elements.model_provider.value,model:form.elements.model_id.value,
          baseUrl:form.elements.model_base_url.value,outputMode:form.elements.model_output_mode.value,
          apiKey:form.elements.model_key.value,
          productionTimeoutMinutes:form.elements.production_timeout.valueAsNumber};
}
function bindModelSettings(form) {
  const model = state.config.model;
  if (!model) return;
  form.insertAdjacentHTML('afterbegin',modelSettings());
  const testResult=$('#test-model-result');
  const modelKey=form.elements.model_key;
  const keyButton=modelKey.parentElement.querySelector('.reveal');
  const resetKeyReveal=()=>{
    hideStoredCredential(keyButton);
    modelKey.type='password';
    setCredentialButton(keyButton,'模型 API Key',false);
  };
  const setKeyHint=()=>{
    const fields=modelFields(form), selected=model.providers[fields.provider];
    const sameAddress=fields.provider!=='custom'||fields.baseUrl.trim().replace(/\/+$/,'').replace(/\/chat\/completions$/,'')===selected.baseUrl;
    const saved=selected.configured&&sameAddress;
    const status=modelKey.closest('.form-group').querySelector('.label-row > span');
    if(status.classList.contains('saved-mark')!==saved)status.outerHTML=credentialStatus(saved);
    modelKey.placeholder=saved?'已配置 · 留空保留原值':'粘贴当前地址的推理 API Key';
  };
  form.elements.model_provider.addEventListener('change',e=>{
    const p=model.providers[e.target.value], isCustom=e.target.value==='custom';
    resetKeyReveal();
    form.elements.model_id.value=p.model;
    modelKey.value='';
    $('#model-url').textContent=p.baseUrl;
    $('#model-preset-url').hidden=isCustom;
    $('#model-base-url-fields').hidden=!isCustom;
    $('#model-advanced').hidden=!isCustom;
    form.elements.model_base_url.disabled=!isCustom;
    $('#model-key-guide').innerHTML=modelKeyGuide(e.target.value);
    setKeyHint();
    testResult.textContent='';
  });
  form.addEventListener('input',e=>{
    if(!['model_base_url','model_id','model_key','model_output_mode'].includes(e.target.name))return;
    if(e.target.name==='model_base_url')resetKeyReveal();
    setKeyHint();
    testResult.textContent='';
  });
}
function toggleProviderFields(fields, visible) {
  fields.hidden=fields.disabled=!visible;
}
function bindServiceSettings(form) {
  bindModelSettings(form);
  form.elements.voice_project.addEventListener('input',event=>{
    $('#fire-speech-key-guide a').href=volcengineSpeechKeyUrl(event.target.value);
  });
  const provider=form.elements.voice_provider;
  const person=$('#test-person');
  const result=$('#test-speech-result');
  const speechButton=form.querySelector('[data-test-service="speech"]');
  const readyForTest=()=>{speechButton.disabled=!person.value||speechButton.hasAttribute('aria-busy');};
  provider.addEventListener('change',()=>{
    for(const fields of form.querySelectorAll('[data-speech-provider]')){
      const visible=fields.dataset.speechProvider===provider.value;
      if(!visible)fields.querySelectorAll('.reveal').forEach(button=>{
        hideStoredCredential(button);
        const input=button.parentElement.querySelector('input[name]');
        input.type='password';
        setCredentialButton(button,input.labels[0].textContent,false);
      });
      toggleProviderFields(fields,visible);
    }
    person.innerHTML=speechTestOptions(state.config,provider.value);
    person.disabled=!person.value;
    $('#speech-test-note').hidden=Boolean(person.value);
    result.textContent='';
    readyForTest();
  });
  person.addEventListener('change',()=>{result.textContent='';});
  readyForTest();
  form.elements.storage_provider.addEventListener('change',e=>{
    const val=e.target.value, isPriv=val==='tos'||val==='oss', isOss=val==='oss';
    toggleProviderFields($('#tos-fields'),isPriv);
    const ossRow=$('#oss-cred-fields');
    if(ossRow){ossRow.hidden=!isOss;ossRow.querySelectorAll('input').forEach(i=>i.disabled=!isOss);}
    if(form.elements.endpoint){
      form.elements.endpoint.placeholder=isOss?'oss-cn-beijing.aliyuncs.com':'tos-cn-beijing.volces.com';
    }
    $('#tmpfile-note').hidden=isPriv;
    $('#test-storage-result').textContent='';
  });
  const addPoolBtn = form.querySelector('#add-avatar-account-btn');
  const poolList = form.querySelector('#avatar-accounts-list');
  if (addPoolBtn && poolList) {
    addPoolBtn.addEventListener('click', () => {
      const idx = poolList.querySelectorAll('.avatar-pool-row').length;
      poolList.insertAdjacentHTML('beforeend', avatarAccountCardHtml({}, idx));
      form.dispatchEvent(new Event('input', {bubbles: true}));
    });
    poolList.addEventListener('click', e => {
      const rm = e.target.closest('[data-action="remove-avatar-account"]');
      if (rm) {
        rm.closest('.avatar-pool-row')?.remove();
        form.dispatchEvent(new Event('input', {bubbles: true}));
      }
    });
  }
  form.querySelectorAll('[data-test-service]').forEach(button=>button.addEventListener('click',()=>{
    const kind=button.dataset.testService,status=$('#test-'+kind+'-result');
    const speechFields={volcengine:['api_key'],minimax:['minimax_api_key','minimax_model'],
      aliyun:['aliyun_api_key','aliyun_workspace']};
    const fields=kind==='speech'?speechFields[provider.value]
      :kind==='storage'?['storage_provider','ak','sk','oss_ak','oss_sk','bucket','region','endpoint']:['ak','sk'];
    const request=()=>kind==='model'?modelFields(form):{kind,
      ...(kind==='speech'?{person:person.value,provider:provider.value}:{}),
      connection:Object.fromEntries(fields.filter(name=>form.elements[name]).map(name=>[name,form.elements[name].value]))};
    const payload=request();
    const isCurrent=()=>form.isConnected&&(kind!=='storage'||['tos','oss'].includes(form.elements.storage_provider.value))
      &&JSON.stringify(request())===JSON.stringify(payload);
    status.className='form-help';
    status.textContent='正在测试…';
    return busy(button,async()=>{
      try {
        const result=await api(kind==='model'?'/api/model/test':'/api/services/test',payload);
        if(isCurrent()){status.className='saved-mark';status.textContent=result.message;}
      } catch(err) {if(isCurrent()){status.className='inline-error';status.textContent=err.message;}}
    }).finally(()=>{if(kind==='speech'&&form.isConnected)readyForTest();});
  }));
}
function brandSettingsPanel(c) {
  const b = window.applyWorkbenchBrand(c?.brand || window.workbenchBrand);
  return `<section class="panel" id="brand-settings-panel"><div class="settings-section-heading"><span>${icon('image')}</span><div><h2>工作台外观</h2><p>自定义工作台名称、描述与图标，保存后同步更新侧边栏、登录页与浏览器标签页。</p></div></div>
    <div class="brand-settings-top">
      <div class="brand-preview-card" aria-label="工作台品牌预览">
        <span class="brand-preview-symbol${b.hasCustomIcon ? ' is-custom' : ''}" id="brand-preview-symbol" aria-hidden="true"><img id="brand-preview-icon" src="${E(b.iconUrl)}" alt=""></span>
        <div class="brand-preview-text"><strong id="brand-preview-name">${E(b.name)}</strong><small id="brand-preview-desc">${E(b.description)}</small></div>
      </div>
      <div class="brand-icon-controls">
        <div class="brand-icon-actions">
          <button type="button" class="secondary" data-brand-icon-action="upload">${icon('image')} 更换图标</button>
          <button type="button" class="text-button" data-brand-icon-action="reset"${b.hasCustomIcon ? '' : ' hidden'}>恢复默认图标</button>
        </div>
        <input type="file" id="brand-icon-upload" accept=".png,.jpg,.jpeg,.webp,.svg,.ico,image/png,image/jpeg,image/webp,image/svg+xml,image/x-icon" hidden>
        <p class="form-help">支持 PNG、SVG、JPG、WebP、ICO（≤ 2 MB），建议透明底图标；上传后立即生效。</p>
        <p class="inline-error error-slot" id="brand-icon-error" role="alert"></p>
      </div>
    </div>
    <div class="form-row">
      <div class="form-group"><label class="field-label" for="workbench-name">工作台名称</label><input class="input" id="workbench-name" name="workbenchName" maxlength="24" value="${E(b.name)}" placeholder="${E(b.defaultName || 'UP·数智')}"></div>
      <div class="form-group"><label class="field-label" for="workbench-description">工作台描述 <span class="optional">显示在名称下方，可留空</span></label><input class="input" id="workbench-description" name="workbenchDescription" maxlength="30" value="${E(b.description)}" placeholder="${E(b.defaultDescription || '实拍 · 成片')}"></div>
    </div>
  </section>`;
}
function bindBrandSettings(form) {
  if (!form) return;
  const nameInput = form.querySelector('#workbench-name');
  const descInput = form.querySelector('#workbench-description');
  const previewName = form.querySelector('#brand-preview-name');
  const previewDesc = form.querySelector('#brand-preview-desc');
  const syncPreview = () => {
    if (previewName) previewName.textContent = (nameInput?.value || '').trim() || DEFAULT_BRAND.name;
    if (previewDesc) previewDesc.textContent = (descInput?.value || '').trim();
  };
  nameInput?.addEventListener('input', syncPreview);
  descInput?.addEventListener('input', syncPreview);
  const uploadBtn = form.querySelector('[data-brand-icon-action="upload"]');
  const resetBtn = form.querySelector('[data-brand-icon-action="reset"]');
  const fileInput = form.querySelector('#brand-icon-upload');
  const errEl = form.querySelector('#brand-icon-error');
  const syncBrandIconUI = brand => {
    const sym = form.querySelector('#brand-preview-symbol');
    const img = form.querySelector('#brand-preview-icon');
    if (sym) sym.classList.toggle('is-custom', Boolean(brand.hasCustomIcon));
    if (img) img.setAttribute('src', brand.iconUrl);
    if (resetBtn) resetBtn.hidden = !brand.hasCustomIcon;
  };
  uploadBtn?.addEventListener('click', () => fileInput?.click());
  fileInput?.addEventListener('change', async e => {
    const file = e.target.files?.[0];
    if (!file) return;
    if (errEl) errEl.textContent = '';
    if (!file.size || file.size > 2 * 1024 * 1024) {
      if (errEl) errEl.textContent = '图标文件应大于 0 且不超过 2 MB。';
      e.target.value = '';
      return;
    }
    await busy(uploadBtn, async () => {
      try {
        const res = await fetch('/api/config/brand-icon?name=' + encodeURIComponent(file.name), {
          method: 'POST',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: file,
        });
        const out = await res.json();
        if (!res.ok) throw new Error(out.error || '图标上传失败');
        if (out.brand) {
          const applied = window.applyWorkbenchBrand(out.brand);
          if (state?.config) state.config.brand = applied;
          syncBrandIconUI(applied);
        }
        notify('工作台图标已更新');
      } catch (err) {
        if (errEl) errEl.textContent = err.message || '图标上传失败';
      } finally {
        e.target.value = '';
      }
    });
  });
  resetBtn?.addEventListener('click', async () => {
    if (errEl) errEl.textContent = '';
    await busy(resetBtn, async () => {
      try {
        const out = await api('/api/config/brand-icon/reset', {});
        if (out.brand) {
          const applied = window.applyWorkbenchBrand(out.brand);
          if (state?.config) state.config.brand = applied;
          syncBrandIconUI(applied);
        }
        notify('已恢复默认图标');
      } catch (err) {
        if (errEl) errEl.textContent = err.message || '恢复默认图标失败';
      }
    });
  });
}
let settingsNavCleanup = null;
function shortTocLabel(raw) {
  const t = String(raw || '').trim();
  if (!t) return '';
  if (t.startsWith('数字人视频')) return '数字人视频';
  if (t.startsWith('多平台分发')) return '多平台分发';
  if (t.startsWith('全站违禁词')) return '全站违禁词';
  if (t.includes('登录') && (t.includes('安全') || t.includes('会话'))) return '登录与会话';
  if (t.includes('在线升级') || t.includes('版本与更新') || t.includes('工作台更新')) return '版本与升级';
  if (t === '用 Codex 接手制作') return 'Codex 接手';
  if (t === '你的制作偏好') return '制作偏好';
  return t;
}
function settingsSectionStatus(el, rawTitle, c) {
  const t = String(rawTitle || '').trim();
  const conn = c?.connection || {};
  const voice = c?.voice || {};
  if (t === '制作模型') {
    const m = c?.model;
    const configured = Boolean(m?.providers?.[m.provider]?.configured);
    return configured ? { cls: 'ok', tip: '已配置' } : { cls: 'warn', tip: '待填写 API Key' };
  }
  if (el.getAttribute('aria-labelledby') === 'speech-settings-title' || t === '语音合成与复刻') {
    const p = voice.provider || 'volcengine';
    const ok = p === 'minimax' ? Boolean(voice.minimaxConfigured) : p === 'aliyun' ? Boolean(voice.aliyunConfigured && voice.aliyunWorkspace) : Boolean(conn.speech);
    return ok ? { cls: 'ok', tip: '已配置' } : { cls: 'warn', tip: '待配置语音服务' };
  }
  if (el.getAttribute('aria-labelledby') === 'avatar-settings-title' || t.startsWith('数字人视频')) {
    return (conn.ak && conn.sk) ? { cls: 'ok', tip: '已配置' } : { cls: 'warn', tip: '待填写火山 AK / SK' };
  }
  if (el.getAttribute('aria-labelledby') === 'storage-settings-title' || t.startsWith('数字人音频中转')) {
    const sp = conn.storage?.provider || (c?.deployMode === 'server' ? 'tos' : 'tmpfile');
    const ok = sp === 'tmpfile' ? (c?.deployMode !== 'server' || Boolean(conn.storage?.tmpfileRiskConfirmed)) : Boolean(conn.storage?.bucket && conn.storage?.region && conn.storage?.endpoint);
    return ok ? { cls: 'ok', tip: '已配置' } : { cls: 'warn', tip: '待完善存储配置' };
  }
  if (t.startsWith('多平台分发')) {
    const ok = Boolean(state?.publish?.settings?.configured || state?.config?.publish?.configured);
    return ok ? { cls: 'ok', tip: '已连接' } : null;
  }
  if (t.includes('在线升级') || t.includes('版本与更新') || t.includes('工作台更新')) {
    if (state?.update?.updateAvailable) return { cls: 'warn', tip: '有新版本可升级' };
    return null;
  }
  return null;
}
function collectSettingsTocItems(form, c) {
  const items = [];
  let seq = 0;
  const ensureId = el => {
    if (!el.id) el.id = 'settings-sec-' + (++seq);
    return el.id;
  };
  const extractText = el => {
    const fields = [...el.querySelectorAll('input,textarea,select')].map(i => (i.placeholder || '') + ' ' + (i.name || '')).join(' ');
    return ((el.textContent || '') + ' ' + fields).replace(/\s+/g, ' ').toLowerCase();
  };
  [...form.children].forEach(panel => {
    if (panel.tagName !== 'SECTION' || !panel.classList.contains('panel') || panel.hidden) return;
    const h2 = panel.querySelector('.settings-section-heading h2, :scope > h2');
    if (!h2) return;
    const rawTitle = h2.textContent.trim();
    if (!rawTitle) return;
    const id = ensureId(panel);
    panel.classList.add('settings-anchor-target');
    const subSections = [...panel.querySelectorAll(':scope > .settings-service')].filter(s => !s.hidden);
    const parentItem = {
      id,
      el: panel,
      rawTitle,
      label: shortTocLabel(rawTitle),
      sub: false,
      parentId: null,
      status: subSections.length ? null : settingsSectionStatus(panel, rawTitle, c),
      haystack: subSections.length ? (rawTitle + ' ' + shortTocLabel(rawTitle)).toLowerCase() : (rawTitle + ' ' + shortTocLabel(rawTitle) + ' ' + extractText(panel)).toLowerCase(),
    };
    items.push(parentItem);
    subSections.forEach(subEl => {
      const h3 = subEl.querySelector('.settings-service-heading h3, :scope > h3');
      if (!h3) return;
      const subRaw = h3.textContent.trim();
      if (!subRaw) return;
      const subId = ensureId(subEl);
      subEl.classList.add('settings-anchor-target');
      items.push({
        id: subId,
        el: subEl,
        rawTitle: subRaw,
        label: shortTocLabel(subRaw),
        sub: true,
        parentId: id,
        status: settingsSectionStatus(subEl, subRaw, c),
        haystack: (subRaw + ' ' + shortTocLabel(subRaw) + ' ' + extractText(subEl)).toLowerCase(),
      });
    });
  });
  return items;
}
function bindSettingsQuickNav(form) {
  if (typeof settingsNavCleanup === 'function') {
    settingsNavCleanup();
    settingsNavCleanup = null;
  }
  const tocList = $('#settings-toc-list');
  const filterInput = $('#settings-toc-filter');
  const dirtyHint = $('#settings-dirty-hint');
  const backTopBtn = $('#settings-back-top');
  if (!form || !tocList) return;

  let items = [];
  let activeId = '';
  let rafRebuild = 0;
  let rafScroll = 0;
  let flashTimer = 0;

  const isFormScrollable = () => form.scrollHeight - form.clientHeight > 16 && getComputedStyle(form).overflowY !== 'visible';

  const jumpTo = targetId => {
    const item = items.find(x => x.id === targetId);
    if (!item?.el) return;
    activeId = item.id;
    syncActiveUI();
    if (isFormScrollable()) {
      const formRect = form.getBoundingClientRect();
      const targetRect = item.el.getBoundingClientRect();
      const top = form.scrollTop + (targetRect.top - formRect.top) - 18;
      form.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
    } else {
      item.el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
    document.querySelectorAll('.settings-jump-flash').forEach(el => el.classList.remove('settings-jump-flash'));
    void item.el.offsetWidth;
    item.el.classList.add('settings-jump-flash');
    clearTimeout(flashTimer);
    flashTimer = setTimeout(() => item.el.classList.remove('settings-jump-flash'), 1400);
  };

  const syncActiveUI = () => {
    tocList.querySelectorAll('[data-toc-id]').forEach(btn => {
      const isAct = btn.dataset.tocId === activeId;
      btn.classList.toggle('active', isAct);
      if (isAct) {
        btn.setAttribute('aria-current', 'location');
        if (tocList.scrollWidth > tocList.clientWidth + 4) {
          const listRect = tocList.getBoundingClientRect();
          const btnRect = btn.getBoundingClientRect();
          const pad = 12;
          if (btnRect.left < listRect.left + pad) {
            tocList.scrollLeft += btnRect.left - listRect.left - pad;
          } else if (btnRect.right > listRect.right - pad) {
            tocList.scrollLeft += btnRect.right - listRect.right + pad;
          }
        }
      } else {
        btn.removeAttribute('aria-current');
      }
    });
  };

  const renderToc = () => {
    const q = (filterInput?.value || '').trim().toLowerCase();
    const tokens = q ? q.split(/\s+/).filter(Boolean) : [];
    const matchedIds = new Set();
    if (!tokens.length) {
      items.forEach(x => matchedIds.add(x.id));
    } else {
      items.forEach(x => {
        if (tokens.every(tok => x.haystack.includes(tok))) {
          matchedIds.add(x.id);
          if (x.parentId) matchedIds.add(x.parentId);
        }
      });
    }
    const visible = items.filter(x => matchedIds.has(x.id));
    if (!visible.length) {
      tocList.innerHTML = '<p class="settings-toc-empty">没有匹配的设置项</p>';
    } else {
      tocList.innerHTML = visible.map(x => `
        <button type="button" class="settings-toc-item${x.sub ? ' is-sub' : ''}${x.id === activeId ? ' active' : ''}" data-toc-id="${E(x.id)}" title="${E(x.rawTitle)}">
          <span class="settings-toc-label">${E(x.label)}</span>
          ${x.status ? `<span class="toc-dot ${x.status.cls}" title="${E(x.status.tip)}" aria-label="${E(x.status.tip)}"></span>` : ''}
        </button>`).join('');
    }
    syncActiveUI();
  };

  const updateScrollSpy = () => {
    if (!form.isConnected) {
      if (typeof settingsNavCleanup === 'function') { settingsNavCleanup(); settingsNavCleanup = null; }
      return;
    }
    const internal = isFormScrollable();
    if (backTopBtn) backTopBtn.hidden = internal ? form.scrollTop < 320 : window.scrollY < 320;
    if (!items.length) return;
    const threshold = internal ? form.getBoundingClientRect().top + 84 : 130;
    let current = items[0].id;
    for (const item of items) {
      const rect = item.el.getBoundingClientRect();
      if (rect.top <= threshold) current = item.id;
      else break;
    }
    if (internal) {
      if (form.scrollTop + form.clientHeight >= form.scrollHeight - 24) current = items[items.length - 1].id;
    } else if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 24) {
      current = items[items.length - 1].id;
    }
    if (current !== activeId) {
      activeId = current;
      syncActiveUI();
    }
  };

  const rebuild = () => {
    if (!form.isConnected) return;
    items = collectSettingsTocItems(form, state.config);
    if (!items.some(x => x.id === activeId)) activeId = items[0]?.id || '';
    renderToc();
    updateScrollSpy();
  };

  const scheduleRebuild = () => {
    cancelAnimationFrame(rafRebuild);
    rafRebuild = requestAnimationFrame(rebuild);
  };

  tocList.addEventListener('click', e => {
    const btn = e.target.closest('[data-toc-id]');
    if (btn) jumpTo(btn.dataset.tocId);
  });
  filterInput?.addEventListener('input', () => renderToc());
  filterInput?.addEventListener('keydown', e => {
    if (e.key === 'Enter') {
      e.preventDefault();
      const first = tocList.querySelector('[data-toc-id]');
      if (first) jumpTo(first.dataset.tocId);
    } else if (e.key === 'Escape' && filterInput.value) {
      filterInput.value = '';
      renderToc();
    }
  });
  backTopBtn?.addEventListener('click', () => {
    if (isFormScrollable()) form.scrollTo({ top: 0, behavior: 'smooth' });
    else window.scrollTo({ top: 0, behavior: 'smooth' });
  });

  const markDirty = e => {
    const t = e.target;
    if (!t || t.id === 'brand-icon-upload' || t.closest('#update-settings-panel, #settings-update-panel')) return;
    if (dirtyHint) dirtyHint.hidden = false;
  };
  form.addEventListener('input', markDirty);
  form.addEventListener('change', markDirty);

  const onScroll = () => {
    cancelAnimationFrame(rafScroll);
    rafScroll = requestAnimationFrame(updateScrollSpy);
  };
  form.addEventListener('scroll', onScroll, { passive: true });
  window.addEventListener('scroll', onScroll, { passive: true });

  const observer = new MutationObserver(scheduleRebuild);
  observer.observe(form, { childList: true });
  scheduleRebuild();

  settingsNavCleanup = () => {
    observer.disconnect();
    form.removeEventListener('scroll', onScroll);
    window.removeEventListener('scroll', onScroll);
    cancelAnimationFrame(rafRebuild);
    cancelAnimationFrame(rafScroll);
    clearTimeout(flashTimer);
  };
}
function renderSettings() {
  const c = state.config;
  const isServerSettings = (window.deployMode || c.deployMode) === 'server';
  main.innerHTML = `${heading('先准备好，以后就简单了。', isServerSettings ? '服务与数字人只需配置一次，配置保存在团队云端空间。' : '服务与数字人只需配置一次。设置保存在你的本地项目。')}<div class="settings-shell"><aside class="settings-shell-nav" aria-label="设置模块导航"><div class="settings-nav-top"><label class="settings-toc-search">${icon('search')}<input type="search" id="settings-toc-filter" placeholder="搜索设置项…" aria-label="快速筛选设置项" autocomplete="off"></label><div class="settings-toc-legend"><span><i class="toc-dot ok"></i>已配</span><span><i class="toc-dot warn"></i>待配</span></div></div><nav class="settings-toc-list" id="settings-toc-list" aria-label="设置目录"></nav>${c.deployMode === 'local' ? `<div class="settings-nav-foot"><button type="button" class="secondary settings-nav-exit" data-action="exit-workbench">退出工作台</button></div>` : ''}</aside><form class="settings-shell-form" id="settings-form">
    ${brandSettingsPanel(c)}
    ${productionServiceSettings(c)}
    <section class="panel"><div class="settings-section-heading"><span>${icon('folder')}</span><div><h2>工作区</h2><p>新批次的工程和成品都保存在这里。已有任务继续使用自己的目录。</p></div></div>
      <div class="form-group"><label class="field-label" for="workspace-directory">工作区目录</label>
      <input class="input" id="workspace-directory" name="workspace" value="${E(c.workspaceSetting || '')}" placeholder="${E(c.workspaceDefault || c.project)}">
      <p class="form-help">留空使用启动目录。成品保存在「批次 / 视频 / 交付产物」。</p></div>
    </section>
    ${c.agent.mode === 'desktop' ? `<section class="panel"><div class="settings-section-heading"><span>${icon('clapper')}</span><div><h2>用 Codex 接手制作</h2></div></div><div id="agent-config-status">${agentStatusBlock()}</div></section>` : ''}
    <section class="panel"><div class="settings-section-heading"><span>${icon('settings')}</span><div><h2>你的制作偏好</h2><p>这些设置将用于之后创建的新任务。</p></div></div><div class="form-group"><label class="field-label" for="cover-header" style="margin-bottom:10px">封面固定头标</label><input class="input" name="coverHeader" id="cover-header" value="${E(c.preferences.coverHeader || '养老院探访')}" maxlength="40" placeholder="例如：养老院探访"></div><div class="switch-row"><label for="default-music">${icon('music')} 默认添加背景音乐</label><input type="checkbox" class="switch" id="default-music" name="music" ${c.preferences.music ? 'checked' : ''}></div></section><div class="sticky-actions settings-shell-foot"><div class="settings-foot-status"><span class="badge warn settings-dirty-badge" id="settings-dirty-hint" hidden>有未保存的修改</span><span id="settings-error" class="inline-error error-slot" role="alert"></span></div><div class="settings-foot-actions"><button type="button" class="text-button settings-back-top" id="settings-back-top" aria-label="回到顶部" hidden>${icon('arrow-up')} <span class="settings-back-top-label">回到顶部</span></button><button class="secondary" type="submit" data-next="people"><span><span class="settings-next-prefix">下一步：</span>配置数字人</span> ${icon('arrow-right')}</button><button class="primary" type="submit">${icon('save')} ${isServerSettings ? '保存工作台设置' : '保存本地设置'}</button></div></div></form></div>`;
  bindBrandSettings($('#settings-form'));
  bindServiceSettings($('#settings-form'));
  bindSettingsQuickNav($('#settings-form'));
  const setupTarget = {'create-model':'#key-model_key', 'create-speech':'#voice-provider', 'create-video':'#key-ak'}[location.hash.split('/')[1]];
  if (setupTarget) {
    const form = $('#settings-form');
    form.querySelector('.sticky-actions [type=submit]:not([data-next])').dataset.next = 'create';
    form.querySelector('[data-next="create"]').textContent = '保存并返回新建制作';
    form.querySelector('[data-next="people"]').hidden = true;
    requestAnimationFrame(() => $(setupTarget)?.focus());
  }
  $('#settings-form').addEventListener('submit', async e => {
    e.preventDefault(); const next = e.submitter?.dataset.next; const form = e.target, data = Object.fromEntries(new FormData(form)); $('#settings-error').textContent = '';
    if (form.elements.tmpfile_risk_confirmed) data.tmpfile_risk_confirmed = form.elements.tmpfile_risk_confirmed.checked;
    if (form.querySelector('#avatar-accounts-list')) data.avatar_accounts = collectAvatarAccounts(form);
    await busy(e.submitter || form.querySelector('.sticky-actions .primary[type=submit]'), async () => {
      try { await api('/api/config', {workspace:data.workspace, connection:data, model:state.config.model?modelFields(form):undefined, publish:window.publishSettingsFields?window.publishSettingsFields(form):undefined, brand:{name:data.workbenchName, description:data.workbenchDescription}, preferences:{coverHeader:data.coverHeader, music:form.elements.music.checked}}); await refresh(false); if(next)setRoute(next); else renderSettings(); notify(isServerSettings ? '工作台设置已保存' : '设置已保存到本地项目'); }
      catch (err) { $('#settings-error').textContent = err.message; }
    });
  });
}
function agentStatusBlock() {
  const a = state.config.agent;
  return `<div class="agent-status-box"><span>${icon('clapper')}</span><div><strong>${a.uncertain ? '等待进度回传' : a.state === 'connected' ? a.label+' 已连接' : a.installed ? '已检测到 Agent' : '等待宿主连接'}</strong><p>${E(a.message)}</p></div><button type="button" class="secondary" data-action="check-agent">${icon('retry')}检查连接</button></div>${a.probe==='passed' ? '<p class="saved-mark">网页提交 → Agent 接收 → 回传进度，连接自检已通过。</p>' : ['pending','claimed'].includes(a.probe) ? '<p class="form-help">连接自检中，正在等待 Agent 回传…</p>' : ''}${a.state !== 'connected' ? `<div class="inline-note"><strong>只需在 Agent 发送一次这句话</strong><p style="margin:8px 0 12px">${E(a.instruction)}</p><button type="button" class="secondary" data-action="copy-agent">复制连接指令 ${icon('text')}</button> <p style="margin:10px 0 0">Agent 接上后，这里自动变为已连接。之后直接在网页点“开始制作”。</p></div>` : ''}`;
}
async function showVoiceSlots(opener, draft) {
  const dialog=managementDialog(draft?'选择复刻用的音色':'火山音色槽位',opener);
  const body=dialog.querySelector('.management-dialog-content');
  const close='<form method="dialog"><button class="secondary" type="submit">关闭</button></form>';
  try{
    const project=draft?undefined:$('#voice-project')?.value;
    const {slots}=await api('/api/voice-slots',{person:draft?.personId,project,draft:Boolean(draft)});
    const empty=slots.filter(slot=>slot.empty&&slot.selectable).length;
    const label=slot=>[slot.id,slot.status,slot.owner?`已绑定 ${slot.owner}`:'',slot.remaining==null?'':`还可复刻 ${slot.remaining} 次`].filter(Boolean).join(' · ');
    body.innerHTML=`<p class="form-help">共 ${slots.length} 个槽位，${empty} 个空槽位可用。</p>`;
    if(!draft){
      body.insertAdjacentHTML('beforeend',`<ul>${slots.map(slot=>`<li>${E(label(slot))}</li>`).join('')}</ul>${close}`);
      return;
    }
    body.insertAdjacentHTML('beforeend',`<label class="field-label" for="voice-slot-picker">音色槽位</label>
      <select id="voice-slot-picker" class="input"><option value="" ${empty?'':'disabled'} selected>${empty?'自动分配空槽位':'没有空槽位，请手动选择'}</option>
      ${slots.map(slot=>`<option value="${E(slot.id)}" ${slot.selectable?'':'disabled'}>${E(label(slot))}</option>`).join('')}</select>
      <p class="form-help" data-slot-warning hidden></p>
      <label data-slot-consent hidden><input type="checkbox"> 我确认覆盖原音色</label>
      <p class="inline-error" role="alert"></p>
      <div class="person-voice-actions"><button class="primary" type="button" data-submit-slot>复刻</button>${close}</div>`);
    const select=body.querySelector('select'), submit=body.querySelector('[data-submit-slot]');
    const warning=body.querySelector('[data-slot-warning]'), consent=body.querySelector('[data-slot-consent]');
    const checkbox=consent.querySelector('input');
    const current=()=>slots.find(slot=>slot.id===select.value);
    const update=()=>{
      const slot=current(), overwrites=Boolean(slot&&!slot.empty);
      warning.hidden=consent.hidden=!overwrites;
      warning.textContent=overwrites?'复刻会覆盖这个槽位原来的声音。':'';
      submit.disabled=overwrites?!checkbox.checked:!slot&&!empty;
    };
    select.addEventListener('change',()=>{checkbox.checked=false;update();});
    checkbox.addEventListener('change',update);
    submit.addEventListener('click',()=>busy(submit,async()=>{
      try{
        dialog.close();
        await draft.submit(select.value, checkbox.checked);
      }catch(error){body.querySelector('[role="alert"]').textContent=error.message;}
    }));
    update();
  }catch(error){body.innerHTML=`<p class="inline-error" role="alert">${E(error.message)}</p>${close}`;}
}

function personVoicePlatform(person) {
  return person.voice_provider||(person.speaker?'volcengine':state.config.voice.provider);
}
function personVolcengineModel(person) {
  if (person?.volcengine_model) return person.volcengine_model;
  if (person?.speaker && boundVoicePlatform(person) === 'volcengine') return 'seed-tts-2.0';
  return state.config?.voice?.volcengineModel || 'doubao-seed-tts-3.0';
}
const personVoiceDrafts = new WeakMap();
const activeVoiceStates = ['queued', 'checking', 'submitting', 'training'];
function personVoiceChoice(form) {
  const provider = form.elements.person_voice_provider.value;
  if (provider === 'aliyun') {
    const model = form.elements.person_aliyun_model.value;
    return {provider, model, key:'aliyun:' + model};
  }
  if (provider === 'volcengine') {
    const model = form.elements.person_volcengine_model.value;
    return {provider, model, key:model === 'doubao-seed-tts-3.0' ? 'volcengine:doubao-seed-tts-3.0' : 'volcengine'};
  }
  return {provider, model:'', key:provider};
}
function voiceMissingSampleNotice(options, targetLabel) {
  return options?.canGenerateFromBound
    ? '可上传单人录音，或从当前音色生成 ' + targetLabel + ' 的参考录音。'
    : '请先上传一段清晰的单人录音。';
}
function currentPersonVoice(form, key) {
  const draft = personVoiceDrafts.get(form);
  const person = state.config.people.find(item => item.id === form.elements.id?.value);
  return draft.results.get(key)?.voice || person?.voiceProfiles?.[key];
}
function personVoiceFile(form) {
  return form.elements.recording?.files[0] || form.querySelector('#person-voice-file')?.files[0];
}
function personSampleUrl(person, provider) {
  if (!person?.id) return '';
  const legacy = person.voiceTraining;
  const reference = provider === 'aliyun' ? legacy?.aliyunClone
    : provider === 'minimax' ? legacy?.minimaxSwitch
    : provider === 'volcengine' ? legacy?.volcengineClone : null;
  if (reference?.hasStagedSample) {
    const query = new URLSearchParams({provider});
    if (reference.sampleVersion) query.set('v', reference.sampleVersion);
    return `/media/person/${encodeURIComponent(person.id)}/sample?${query.toString()}`;
  }
  if (person.hasSample || legacy?.hasSample) {
    const ver = person.sampleVersion || legacy?.sampleVersion || '';
    return `/media/person/${encodeURIComponent(person.id)}/sample${ver ? '?v=' + encodeURIComponent(ver) : ''}`;
  }
  return '';
}
function revokePersonDraftSample(form) {
  const draft = form && personVoiceDrafts.get(form);
  if (draft?.sampleUrl) {
    URL.revokeObjectURL(draft.sampleUrl);
    draft.sampleUrl = '';
    draft.sampleFile = null;
  }
}
function canResumeSavedVoice(person, choice) {
  const voice = person?.voiceTraining;
  if (choice.provider === 'aliyun') {
    if (voice?.aliyunClone?.resuming && voice.aliyunClone.model === choice.model) return true;
    return Boolean(voice?.aliyunClone?.started && ['failed', 'paused'].includes(voice?.state)
      && (!voice.aliyunClone.model || voice.aliyunClone.model === choice.model));
  }
  if (choice.provider === 'volcengine') {
    if (voice?.volcengineClone?.resuming && (!voice.volcengineClone.model || voice.volcengineClone.model === choice.model)) return true;
    if (voice?.volcengineClone?.started && ['failed', 'paused'].includes(voice?.state)
      && (!voice.volcengineClone.model || voice.volcengineClone.model === choice.model)) return true;
    return voice?.canQuery && voice.attemptProvider === 'volcengine' && (!voice.attemptModel || voice.attemptModel === choice.model);
  }
  return voice?.canQuery && voice.attemptProvider === choice.provider;
}
function hasPendingNewRecording(form) {
  if (!form?.elements?.id?.value) return false;
  const draft = personVoiceDrafts.get(form);
  if (!draft) return false;
  const localFile = personVoiceFile(form);
  if (!localFile) return false;
  const choice = personVoiceChoice(form);
  return draft.clonedFiles?.get(choice.key) !== localFile;
}
function paintPersonVoice(form) {
  const draft = personVoiceDrafts.get(form);
  if (!draft) return;
  const person = state.config.people.find(item => item.id === form.elements.id?.value);
  const choice = personVoiceChoice(form);
  const {provider, key} = choice;
  const binding = currentPersonVoice(form, key);
  const status = draft.attempts.get(key);
  const legacy = person?.voiceTraining;
  const localFile = personVoiceFile(form);
  const pendingReclone = hasPendingNewRecording(form);
  const canResume = status?.resumable || (!localFile && canResumeSavedVoice(person, choice));
  const reference = provider === 'aliyun' ? legacy?.aliyunClone
    : provider === 'minimax' ? legacy?.minimaxSwitch
    : provider === 'volcengine' ? legacy?.volcengineClone : null;
  const hasSample = localFile || legacy?.hasSample || reference?.hasSample;
  const legacyActive = activeVoiceStates.includes(legacy?.state);
  const legacySwitchIssue = Boolean(legacy?.switching && ['failed', 'paused'].includes(legacy?.state) && !legacyActive);
  const working = Boolean(draft.active || legacyActive);
  const configured = provider === 'volcengine' && person
    ? person.volcengineCloneConfigured
    : voiceConfigured(state.config, provider);
  form.querySelector('[data-person-platform="' + provider + '"] [name="speaker"]').value =
    binding?.custom_speaker_id || binding?.speaker || '';
  const clone = form.querySelector('[data-action="start-voice-training"]');
  clone.disabled = Boolean(working || draft.saving || (!hasSample && !canResume) || !configured);
  if (working) clone.setAttribute('aria-busy', 'true');
  else clone.removeAttribute('aria-busy');
  clone.textContent = working ? '复刻中…' : '复刻';
  const upload = form.querySelector('[data-action="pick-voice-sample"]');
  if (upload) {
    upload.disabled = working || draft.saving;
    upload.textContent = hasSample ? '更换录音' : '上传录音';
  }
  const generate = form.querySelector('[data-action="generate-voice-sample"]');
  if (generate) {
    generate.dataset.provider = provider;
    generate.closest('[data-voice-reference]').hidden = Boolean(hasSample || !reference?.canGenerateFromBound);
    generate.textContent = '用当前' + (voicePlatforms[reference?.boundProvider] || '') + '音色生成参考录音';
  }
  const output = form.querySelector('#person-voice-status');
  const showError = !working && (['failed', 'paused'].includes(status?.state) || (!pendingReclone && legacySwitchIssue));
  output.className = showError ? 'inline-error' : 'form-help';
  output.textContent = draft.active
    ? (status?.id === draft.active.id ? status.message : '正在复刻' + voicePlatforms[draft.active.provider] + '音色…')
    : legacyActive ? legacy.message || '正在后台复刻新音色…'
    : pendingReclone
      ? (configured ? '已选新录音：点击底部「保存人物资料」后将在后台自动复刻音色，也可先点「复刻」立即测试。'
        : '请先到工作台设置配置' + voicePlatforms[provider] + '。')
    : status?.message || (legacySwitchIssue ? (legacy?.message || '上次后台复刻未完成，可点「复刻」重试或重新更换录音。') : '')
      || (canResume ? legacy?.message || '点击「复刻」继续处理上次的请求。' : '')
      || (!configured ? '请先到工作台设置配置' + voicePlatforms[provider] + '。'
      : !hasSample ? voiceMissingSampleNotice(reference, voicePlatforms[provider]) : '');
  if (localFile !== draft.sampleFile) {
    if (draft.sampleUrl) URL.revokeObjectURL(draft.sampleUrl);
    draft.sampleFile = localFile || null;
    draft.sampleUrl = localFile ? URL.createObjectURL(localFile) : '';
  }
  const sampleSrc = localFile ? draft.sampleUrl : personSampleUrl(person, provider);
  const player = form.querySelector('#person-clone-demo');
  if (player) {
    if (sampleSrc) {
      if (player.getAttribute('src') !== sampleSrc) {
        player.pause();
        player.src = sampleSrc;
        player.load();
      }
      player.hidden = false;
    } else {
      player.pause();
      if (player.hasAttribute('src')) {
        player.removeAttribute('src');
        player.load();
      }
      player.hidden = true;
    }
    if (typeof enhanceAudio === 'function') enhanceAudio(player);
  }
  const note = form.querySelector('#person-selected-recording');
  if (note) {
    if (localFile) {
      note.hidden = false;
      note.textContent = pendingReclone
        ? '已选新录音 · ' + localFile.name + '（点「保存人物资料」后将后台自动复刻）'
        : '新录音已复刻 · ' + localFile.name + '（点「保存人物资料」生效）';
    } else if (sampleSrc) {
      note.hidden = false;
      note.textContent = reference?.hasStagedSample
        ? (legacyActive ? '正在用这段新录音后台复刻…' : '当前待复刻的新录音')
        : '当前已保存的原录音';
    } else {
      note.hidden = true;
      note.textContent = '';
    }
  }
  const previewBtn = form.querySelector('#generate-voice-preview');
  const previewStaleNote = form.querySelector('#voice-preview-stale-note');
  if (previewBtn && previewStaleNote) {
    if (legacyActive) {
      previewBtn.disabled = true;
      previewStaleNote.className = 'form-help person-voice-stale-note';
      previewStaleNote.textContent = '新录音正在后台复刻中，复刻完成后即可试听新音色。';
      previewStaleNote.hidden = false;
    } else if (pendingReclone) {
      previewBtn.disabled = false;
      previewStaleNote.className = 'inline-error person-voice-stale-note';
      previewStaleNote.textContent = '提示：当前试听使用的是已保存的旧音色；如需试听新录音效果，请先点击底部「保存人物资料」等待后台复刻完成后再试听。';
      previewStaleNote.hidden = false;
    } else if (draft.results.size > 0) {
      previewBtn.disabled = false;
      previewStaleNote.className = 'inline-error person-voice-stale-note';
      previewStaleNote.textContent = '提示：新复刻的音色尚未保存，当前试听的仍是旧音色；请先点击底部「保存人物资料」后再试听新音色。';
      previewStaleNote.hidden = false;
    } else {
      previewBtn.disabled = false;
      previewStaleNote.textContent = '';
      previewStaleNote.hidden = true;
    }
  }
  const missing = !form.elements.name.value.trim() ||
    (form.elements.photo && (!form.elements.photo.files.length || !form.elements.recording.files.length));
  const blockedByPending = pendingReclone && !configured;
  form.querySelector('[type=submit]').disabled = Boolean((!binding && !pendingReclone) || blockedByPending || working || draft.saving || missing);
  form.querySelector('#person-save-help').textContent = working ? '音色复刻进行中，完成后可继续编辑。'
    : blockedByPending ? '请先到工作台设置配置' + voicePlatforms[provider] + '后再保存。'
    : pendingReclone ? '点击「保存人物资料」后将自动在后台用新录音复刻音色。'
    : !binding ? '请先完成当前平台的音色复刻。'
    : missing ? '请补齐人物名称、图片和录音。' : '';
}
function setPersonVoiceResult(form, result, requestFile = null) {
  const draft = personVoiceDrafts.get(form);
  draft.attempts.set(result.key, result);
  if (result.voice) {
    draft.results.set(result.key, result);
    if (requestFile) draft.clonedFiles.set(result.key, requestFile);
  }
  if (!activeVoiceStates.includes(result.state)) draft.active = null;
  paintPersonVoice(form);
}
async function trackPersonVoice(form, request) {
  const draft = personVoiceDrafts.get(form);
  if (draft.active) return;
  draft.active = request;
  draft.attempts.set(request.key, {...request, state:'queued', message:'正在提交录音…'});
  paintPersonVoice(form);
  const path = '/api/people/voice-drafts/' + request.id;
  let pending = true;
  while (form.isConnected && draft.active === request) {
    try {
      let result;
      if (pending) {
        try {
          result = request.resume
            ? await api(path, {})
            : await api('/api/people/voice-drafts?' + request.query, undefined, {
                method:'POST', headers:{'Content-Type':'application/octet-stream'}, body:request.file || null
              });
        } catch (error) {
          if (error.status && error.status < 500) throw error;
          try {
            result = await api(path);
          } catch (probe) {
            if (!request.resume && probe.status === 400) throw error;
            throw probe;
          }
        }
        pending = false;
      } else {
        result = await api(path);
      }
      if (!form.isConnected) return;
      setPersonVoiceResult(form, result, request.file || null);
    } catch (error) {
      if (!form.isConnected) return;
      if (error.status && error.status < 500 && error.status !== 429) {
        setPersonVoiceResult(form, {...request, state:'failed', message:error.message});
        return;
      }
      draft.attempts.set(request.key, {...request, state:'training', message:'连接暂时中断，正在重新查询复刻状态…'});
      paintPersonVoice(form);
    }
    if (draft.active === request) await new Promise(resolve => setTimeout(resolve, 1500));
  }
}
function confirmPersonVoice(button) {
  return new Promise(resolve => {
    const dialog = managementDialog('再次复刻音色', button);
    dialog.querySelector('.management-dialog-content').innerHTML =
      '<p>当前已有音色，确定要再次复刻吗？</p>' +
      '<form method="dialog" class="acceptance-actions"><button class="secondary" value="cancel" autofocus>取消</button>' +
      '<button class="primary" value="confirm">再次复刻</button></form>';
    dialog.querySelector('[value="cancel"]').focus();
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'confirm'), {once:true});
  });
}
async function startPersonVoice(button) {
  const form = button.form;
  const draft = personVoiceDrafts.get(form);
  if (draft.active) return;
  const target = personVoiceChoice(form);
  const personId = form.elements.id?.value;
  const person = state.config.people.find(item => item.id === personId);
  const existing = Boolean(currentPersonVoice(form, target.key));
  const last = draft.attempts.get(target.key);
  const pickedFile = personVoiceFile(form);
  if (last?.resumable && !pickedFile) return trackPersonVoice(form, {...target, id:last.id, resume:true});
  if (!pickedFile && canResumeSavedVoice(person, target)) {
    await busy(button, async () => {
      const result = await api('/api/people/' + encodeURIComponent(personId) + '/voice-training', {
        provider:target.provider, model:target.model, retrain:Boolean(person.voiceTraining.hasReplacement),
      });
      applyVoiceTrainingUpdate(personId, result);
      await refresh(true, true);
    });
    if (form.isConnected) paintPersonVoice(form);
    return;
  }
  if (existing && !await confirmPersonVoice(button)) return;
  if (!form.isConnected) return;
  const id = 'voice-' + Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
  const file = personVoiceFile(form);
  const submit = (slot = '', overwrite = false) => {
    const query = new URLSearchParams({id, provider:target.provider, model:target.model,
      name:file?.name || '', replace:String(existing), slot, overwrite:String(overwrite)});
    if (personId) query.set('person', personId);
    return trackPersonVoice(form, {...target, id, query, file});
  };
  if (target.provider === 'volcengine' && (person?.voiceCloneMode || state.config.connection.cloneMode) !== 'postpaid') {
    await showVoiceSlots(button, {personId, submit});
  } else {
    await submit();
  }
}
function personReadiness(person) {
  const status=person.voiceTraining?.state;
  const active=['queued','checking','submitting','training'].includes(status);
  const issue=person.voiceTraining?.needsPermission?'缺少复刻权限':status==='failed'?'复刻失败':status==='paused'?'复刻中断':'';
  return badge(active?'复刻进行中':issue||(person.ready?'已就绪':'待绑定音色'),person.ready&&!active&&!issue?'':'warn');
}
let voicePreviewUrl;
function voicePreviewBinding(person) {
  if(!person?.speaker)return null;
  const provider=boundVoicePlatform(person);
  const model=provider==='aliyun'?(person.aliyun_model??null):provider==='volcengine'?(person.volcengine_model??null):null;
  return [provider,person.speaker,person.custom_speaker_id??null,
    model,person.speech_rate??null,person.voice_dialect||''];
}
function voicePreviewPlatformText(person) {
  if(!person?.speaker)return '';
  const provider=boundVoicePlatform(person);
  const base=provider==='volcengine'&&person.volcengine_model==='doubao-seed-tts-3.0'
    ?'火山语音 3.0':(voicePlatforms[provider]||'');
  return person.voice_dialect?`${base} · ${dialectLabel(person.voice_dialect,true)}`:base;
}
function clearVoicePreview() {
  const player=$('#voice-preview-player');
  player?.querySelector('audio')?.pause();
  player?.replaceChildren();
  if(voicePreviewUrl)URL.revokeObjectURL(voicePreviewUrl);
  voicePreviewUrl=undefined;
}
function syncVoicePreview(person, previous) {
  const section=$('#voice-preview');
  if(!section)return;
  const binding=voicePreviewBinding(person);
  section.hidden=!binding;
  $('#voice-preview-platform').textContent=voicePreviewPlatformText(person);
  if(JSON.stringify(binding)!==JSON.stringify(voicePreviewBinding(previous))){
    clearVoicePreview();
    $('#voice-preview-status').textContent='';
  }
}
function bindVoicePreview(editing) {
  const button=$('#generate-voice-preview');
  if(!button)return;
  const status=$('#voice-preview-status'), player=$('#voice-preview-player'), text=$('#voice-preview-text');
  button.addEventListener('click',()=>busy(button,async()=>{
    const person=editing(), binding=voicePreviewBinding(person);
    if(!binding)return;
    const current=()=>button.isConnected&&JSON.stringify(voicePreviewBinding(editing()))===JSON.stringify(binding);
    clearVoicePreview();
    status.className='form-help';
    status.textContent='正在合成试听…';
    try{
      const response=await fetch(`/api/people/${encodeURIComponent(person.id)}/voice-preview`,{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:text.value,binding})
      });
      if(!response.ok)throw new Error((await response.json()).error||'试听合成失败。');
      const audio=await response.blob();
      if(!current())return;
      voicePreviewUrl=URL.createObjectURL(audio);
      const element=document.createElement('audio');
      element.controls=true;
      element.preload='metadata';
      element.setAttribute('aria-label','生成的音色试听');
      element.src=voicePreviewUrl;
      player.append(element);
      status.textContent='试听已生成，点击播放。';
    }catch(error){
      if(current()){
        status.className='inline-error';
        status.textContent=error.message;
      }
    }
  }));
}
function paintVoiceUpdates(previousPeople) {
  const previous = new Map(previousPeople.map(person => [person.id, person]));
  for (const person of state.config.people) {
    const prior = previous.get(person.id);
    const badgeSlot = $('[data-person-ready="' + CSS.escape(person.id) + '"]');
    if (badgeSlot) badgeSlot.innerHTML = personReadiness(person);
    const form = $('#person-form');
    if (person.id !== editPerson || !form) continue;
    syncVoicePreview(person, prior);
    paintPersonVoice(form);
  }
}
function applyVoiceTrainingUpdate(ident, result) {
  const person = state?.config?.people?.find(p => p.id === ident);
  if (person && result) {
    person.voiceTraining = result;
    const form = $('#person-form');
    if (editPerson === ident && form) paintPersonVoice(form);
  }
}
function formatTrackDuration(seconds) {
  const n = Math.round(seconds || 0), h = Math.floor(n / 3600), m = Math.floor(n / 60) % 60;
  return (h ? h + ':' : '') + String(m).padStart(h ? 2 : 1, '0') + ':' + String(n % 60).padStart(2, '0');
}
let openingPrebakePollTimer = null;
function personOpeningHooksList() {
  return Array.isArray(state.config?.personOpeningHooks) ? state.config.personOpeningHooks : [];
}
function personClosingHooksList() {
  return Array.isArray(state.config?.personClosingHooks) ? state.config.personClosingHooks : [];
}
function renderPersonHookText(template, personName = '') {
  const raw = String(template || '').replace(/[\r\n\s]+/g, ' ').trim();
  if (!raw) return '';
  const name = String(personName || '').replace(/（[^（）]*）|\([^()]*\)/g, '').trim();
  let out = raw;
  if (name) {
    out = out.replace(/\{\{人物\}\}|\{人物\}/g, name);
  } else {
    out = out.replace(/我是\{\{人物\}\}，|我是\{人物\}，/g, '')
      .replace(/今天\{\{人物\}\}先|今天\{人物\}先/g, '今天我先')
      .replace(/今天\{\{人物\}\}|今天\{人物\}/g, '今天我')
      .replace(/\{\{人物\}\}|\{人物\}/g, '我');
  }
  out = out.replace(/（[^（）]*）|\([^()]*\)/g, '').replace(/\s+/g, ' ').trim();
  if (out && !/[。！？!?]$/.test(out)) out += '。';
  return out;
}
function estimateOpeningCost(template, personName, person, speechRate) {
  const text = renderPersonHookText(template, personName);
  const chars = (text.match(/[\u3400-\u9fffA-Za-z0-9]/g) || []).length;
  const costPerSecond = Number(state.config?.openingAvatarCostPerSecond) || 0.5;
  if (!chars) return { text: '', chars: 0, seconds: 0, costPerSecond, costYuan: 0 };
  const ref = person?.narrationReference || null;
  let cps = (ref && typeof ref.characters_per_second === 'number' && ref.characters_per_second >= 2 && ref.characters_per_second <= 6.5)
    ? ref.characters_per_second : 4.0;
  const rateNum = Math.max(-50, Math.min(100, Number(speechRate ?? person?.speech_rate ?? 0) || 0));
  if (!ref || Number(ref.speech_rate ?? 0) !== rateNum) {
    const factor = Math.max(0.65, Math.min(1.5, 1 + rateNum / 100));
    cps = cps * factor;
  }
  const seconds = Math.max(4.0, Math.round((chars / Math.max(2.2, cps) + 0.35) * 10) / 10);
  const costYuan = Math.round(seconds * costPerSecond * 100) / 100;
  return { text, chars, seconds, costPerSecond, costYuan };
}
function openingStatusBadge(p) {
  const enabled = p?.opening_avatar_enabled !== false;
  if (!enabled) return '<span class="person-opening-pill is-off">无开场数字人</span>';
  const oa = p?.openingAsset || {};
  if (oa.status === 'ready') return '<span class="person-opening-pill is-ready">开场视频就绪</span>';
  if (oa.status === 'pending' || oa.status === 'rendering') return '<span class="person-opening-pill is-rendering">开场渲染中…</span>';
  if (oa.status === 'failed') return '<span class="person-opening-pill is-failed">开场渲染失败</span>';
  if (oa.status === 'no_hook') return '<span class="person-opening-pill is-global">跟随全局开头</span>';
  return '';
}
function scheduleOpeningPrebakePoll() {
  if (openingPrebakePollTimer) {
    clearTimeout(openingPrebakePollTimer);
    openingPrebakePollTimer = null;
  }
  const hasRendering = (state.config?.people || []).some(p => ['pending', 'rendering'].includes(p.openingAsset?.status));
  if (!hasRendering) return;
  openingPrebakePollTimer = setTimeout(async () => {
    openingPrebakePollTimer = null;
    try {
      await refresh(false, true);
      if (route === 'people') {
        document.querySelectorAll('[data-person-opening-badge]').forEach(el => {
          const p = (state.config?.people || []).find(x => x.id === el.dataset.personOpeningBadge);
          if (p) el.innerHTML = openingStatusBadge(p);
        });
      }
      if (editPerson && personEditorDialog?.isConnected) {
        const form = personEditorDialog.querySelector('#person-form');
        const p = (state.config?.people || []).find(x => x.id === editPerson);
        if (form && p && typeof form._refreshOpeningPreview === 'function') form._refreshOpeningPreview(p);
      }
    } catch (_) {}
    scheduleOpeningPrebakePoll();
  }, 4000);
}
function confirmOpeningRenderCost({ reason, hookText, seconds, costPerSecond, costYuan }) {
  return new Promise(resolve => {
    const dlg = document.createElement('dialog');
    dlg.className = 'style-dialog opening-cost-dialog';
    const done = ok => { dlg.close(); dlg.remove(); resolve(ok); };
    dlg.innerHTML = `
      <div class="style-dialog-head">
        <div>
          <h2>确认后台渲染开场数字人视频</h2>
          <p class="style-dialog-sub">${E(reason)}</p>
        </div>
        <button type="button" data-cost-cancel aria-label="取消">${icon('close')}</button>
      </div>
      <div class="opening-cost-body">
        <div class="opening-cost-summary">
          <div class="opening-cost-metric"><span>计费参考</span><strong>约 ${E(costPerSecond)} 元 / 秒</strong></div>
          <div class="opening-cost-metric"><span>当前钩子预计时长</span><strong>约 ${E(seconds.toFixed(1))} 秒</strong></div>
          <div class="opening-cost-metric is-accent"><span>本次预计花费</span><strong>约 ¥${E(costYuan.toFixed(2))} 元</strong></div>
        </div>
        <div class="opening-cost-quote">
          <small>将用于渲染的开场钩子：</small>
          <p>「${E(hookText)}」</p>
        </div>
        <p class="form-help">保存后将在后台自动完成语音合成、云端数字人生成与透明抠像并永久缓存；后续同钩子出片直接复用（0 秒、不重复扣费），关闭开场数字人后再重新开启也会直接复用已保存的视频。</p>
      </div>
      <div class="person-modal-foot">
        <div class="person-save-messages"></div>
        <div class="person-modal-foot-actions">
          <button type="button" class="secondary" data-cost-cancel>取消</button>
          <button type="button" class="primary" data-cost-confirm>${icon('spark')} 确认保存并开始渲染</button>
        </div>
      </div>`;
    dlg.querySelectorAll('[data-cost-cancel]').forEach(b => b.addEventListener('click', () => done(false)));
    dlg.querySelector('[data-cost-confirm]')?.addEventListener('click', () => done(true));
    dlg.addEventListener('cancel', e => { e.preventDefault(); done(false); });
    document.body.append(dlg);
    dlg.showModal();
  });
}
function openPersonHooksManagerModal(initialTab = 'opening') {
  let tab = initialTab === 'closing' ? 'closing' : 'opening';
  let openingDraft = personOpeningHooksList().map(x => ({ ...x }));
  let closingDraft = personClosingHooksList().map(x => ({ ...x }));
  const dlg = document.createElement('dialog');
  dlg.className = 'style-dialog ts-modal-dialog ts-opening-hooks-dialog';
  const close = () => { dlg.close(); dlg.remove(); };
  function paint() {
    const items = tab === 'opening' ? openingDraft : closingDraft;
    const isOpening = tab === 'opening';
    dlg.innerHTML = `
      <div class="style-dialog-head">
        <div>
          <h2>管理数字人片头 / 片尾钩子库</h2>
          <p class="style-dialog-sub">片头钩子用于跨养老院预渲染复用（默认 10 条，不含具体院名）；片尾钩子用于固定收口引导（默认 10 条，含「留言养老院」）。</p>
        </div>
        <button type="button" data-close aria-label="关闭">${icon('close')}</button>
      </div>
      <div class="ts-oh-body">
        <div class="filter-tabs" style="margin-bottom:12px">
          <button type="button" class="${isOpening ? 'active' : ''}" data-hook-tab="opening">片头钩子库（${openingDraft.length} 条）</button>
          <button type="button" class="${!isOpening ? 'active' : ''}" data-hook-tab="closing">片尾钩子库（${closingDraft.length} 条）</button>
        </div>
        <div class="ts-sec-card">
          <div class="ts-tag-input-row">
            <input class="input" id="phm-new-input" maxlength="120" placeholder="${isOpening ? '输入新片头钩子（可用 {人物} 占位，不要用 {养老院} 和括号）' : '输入新片尾钩子（建议包含「留言养老院」，可用 {人物} 占位，不要含括号）'}">
            <button type="button" class="secondary ts-btn-sm" id="phm-add-btn">添加钩子</button>
          </div>
        </div>
        <div class="ts-sec-card">
          <div class="ts-oh-list">
            ${items.map((row, idx) => `
              <div class="ts-oh-row">
                <span class="ts-oh-idx">${idx + 1}</span>
                <div class="ts-oh-fields">
                  <input class="input ts-oh-input" data-phm-edit="${idx}" maxlength="120" value="${E(row.text)}">
                  <small class="ts-oh-preview" data-phm-preview="${idx}">预览：${E(renderPersonHookText(row.text, '梅子'))}</small>
                </div>
                <button type="button" class="text-button ts-btn-danger" data-phm-rm="${idx}" ${items.length <= 1 ? 'disabled' : ''}>删除</button>
              </div>`).join('')}
          </div>
        </div>
      </div>
      <div class="ts-modal-foot">
        <div class="ts-modal-foot-left">
          <button type="button" class="secondary ts-btn-sm ts-btn-warn" id="phm-reset-btn">恢复默认 10 条</button>
          <span class="inline-error" id="phm-error" role="alert"></span>
        </div>
        <div class="ts-modal-foot-right">
          <button type="button" class="secondary" data-close>取消</button>
          <button type="button" class="primary" id="phm-save-btn">保存当前钩子库</button>
        </div>
      </div>`;
    dlg.querySelectorAll('[data-close]').forEach(b => { b.onclick = close; });
    dlg.querySelectorAll('[data-hook-tab]').forEach(b => {
      b.onclick = () => { tab = b.dataset.hookTab; paint(); };
    });
    const addItem = () => {
      const inp = dlg.querySelector('#phm-new-input');
      const val = (inp?.value || '').trim();
      const errEl = dlg.querySelector('#phm-error');
      if (errEl) errEl.textContent = '';
      if (!val) return;
      if (/[（()）]/.test(val)) { if (errEl) errEl.textContent = '钩子请不要包含括号'; return; }
      if (isOpening && /\{\{?养老院\}\}?/.test(val)) { if (errEl) errEl.textContent = '数字人片头钩子用于跨养老院复用，请不要使用 {养老院}'; return; }
      if (!items.some(x => x.text === val)) items.push({ id: '', text: val, builtin: false });
      paint();
    };
    dlg.querySelector('#phm-add-btn')?.addEventListener('click', addItem);
    dlg.querySelector('#phm-new-input')?.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); addItem(); } });
    dlg.querySelectorAll('[data-phm-edit]').forEach(inp => {
      inp.addEventListener('input', () => {
        const i = Number(inp.dataset.phmEdit);
        items[i].text = inp.value;
        const pv = dlg.querySelector(`[data-phm-preview="${i}"]`);
        if (pv) pv.textContent = '预览：' + renderPersonHookText(inp.value, '梅子');
      });
    });
    dlg.querySelectorAll('[data-phm-rm]').forEach(btn => {
      btn.addEventListener('click', () => {
        if (items.length <= 1) return;
        items.splice(Number(btn.dataset.phmRm), 1);
        paint();
      });
    });
    dlg.querySelector('#phm-reset-btn')?.addEventListener('click', async e => {
      const errEl = dlg.querySelector('#phm-error');
      if (errEl) errEl.textContent = '';
      await busy(e.currentTarget, async () => {
        try {
          const endpoint = isOpening ? '/api/people/opening-hooks' : '/api/people/closing-hooks';
          const res = await api(endpoint, { resetDefault: true });
          if (res.config) state.config = res.config;
          if (isOpening) openingDraft = personOpeningHooksList().map(x => ({ ...x }));
          else closingDraft = personClosingHooksList().map(x => ({ ...x }));
          paint();
          notify(`已恢复默认 10 条${isOpening ? '片头' : '片尾'}钩子`);
        } catch (err) {
          if (errEl) errEl.textContent = err.message;
        }
      });
    });
    dlg.querySelector('#phm-save-btn')?.addEventListener('click', async e => {
      const errEl = dlg.querySelector('#phm-error');
      if (errEl) errEl.textContent = '';
      const cleaned = items.map(x => ({ ...x, text: String(x.text || '').trim() })).filter(x => x.text);
      if (!cleaned.length) { if (errEl) errEl.textContent = '至少保留 1 条钩子模板'; return; }
      await busy(e.currentTarget, async () => {
        try {
          const endpoint = isOpening ? '/api/people/opening-hooks' : '/api/people/closing-hooks';
          const res = await api(endpoint, { items: cleaned });
          if (res.config) state.config = res.config;
          notify(`已保存${isOpening ? '片头' : '片尾'}钩子库（共 ${cleaned.length} 条）`);
          close();
        } catch (err) {
          if (errEl) errEl.textContent = err.message;
        }
      });
    });
  }
  document.body.append(dlg);
  dlg.showModal();
  dlg.addEventListener('click', e => { if (e.target === dlg) close(); });
  paint();
}
function renderPeople() {
  main.innerHTML = `${heading('每条视频，都有自己的主角。','照片、音色、配乐、视频风格、片头/片尾钩子与分发账号统一归档在人物资料中，选好人物即可制作。',`<div class="people-head-actions"><button class="secondary" data-action="manage-person-hooks">${icon('spark')} 管理片头/片尾钩子库</button><button class="secondary" data-action="add-person">${icon('plus')} 添加数字人</button></div>`)}<div class="people-grid">${state.config.people.map(p => {
    const covers = state.styles?.covers || [];
    const videos = state.styles?.videos || [];
    const defCover = covers.find(x => x.id === state.styles?.defaultCoverId) || covers[0];
    const cEntry = p.cover_template_id ? covers.find(x => x.id === p.cover_template_id) : null;
    const vEntry = p.video_style_id ? videos.find(x => x.id === p.video_style_id) : null;
    let styleLine;
    if (!p.cover_template_id && !p.video_style_id) {
      styleLine = defCover ? `视频风格：${defCover.name}（默认）` : '视频风格：跟随工作台默认';
    } else if (cEntry && (!p.video_style_id || cEntry.pairId === p.video_style_id)) {
      styleLine = `视频风格：${cEntry.name}`;
    } else if (vEntry && !p.cover_template_id) {
      styleLine = `视频风格：${vEntry.name}`;
    } else {
      const cName = cEntry?.name || p.cover_template_id || '默认';
      const vName = vEntry?.name || p.video_style_id || '默认';
      styleLine = `封面：${cName} · 视频：${vName}`;
    }
    const dialectPrefix = p.voice_dialect ? `方言：${dialectLabel(p.voice_dialect, true)} · ` : '';
    return `<article class="person-card"><div class="portrait-area">${p.hasPortrait ? `<img data-person-portrait="${E(p.id)}" src="${E(personPortraitUrl(p))}" alt="${E(p.name)}的数字人照片" loading="lazy" decoding="async">` : ''}${p.isDefault ? badge('默认出镜') : ''}</div><div class="person-card-content"><h2>${E(p.name)} <span data-person-ready="${E(p.id)}">${personReadiness(p)}</span></h2><div class="person-card-opening" data-person-opening-badge="${E(p.id)}">${openingStatusBadge(p)}</div><p class="person-card-styles">${E(dialectPrefix + styleLine)}</p><button class="secondary" data-action="edit-person" data-id="${E(p.id)}">编辑人物资料 ${icon('arrow-right')}</button></div></article>`;
  }).join('')}<button class="add-person" data-action="add-person">${icon('plus')}<strong>添加一位新数字人</strong><small>形象、声音、风格、配乐与平台账号<br>一次绑好，做片直接复用。</small></button></div>`;
  scheduleOpeningPrebakePoll();
  if (editPerson !== undefined && (!personEditorDialog || !personEditorDialog.isConnected)) {
    openPersonEditor(editPerson);
  }
}
function personPortraitEditor(p) {
  return `<div class="form-group person-portrait-editor">
    <label class="field-label">人物图片</label>
    <div class="person-portrait-row">
      <div class="person-portrait-preview" id="person-portrait-preview">
        ${p.hasPortrait ? `<img src="${E(personPortraitUrl(p))}" alt="${E(p.name)}的数字人照片" loading="lazy" decoding="async">` : icon('person')}
      </div>
      <div class="person-portrait-controls">
        <div class="person-portrait-actions">
          <button type="button" class="secondary" data-action="replace-person-portrait">${icon('image')} 更换人物图片</button>
        </div>
        <input type="file" id="person-portrait-replace" accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp" hidden>
        <p class="form-help">上传一张正面照片，选图后可裁切（默认 9:16，支持 3:4 / 自由比例）。支持 JPG、PNG 或 WebP，最多 20 MB；更换后立即生效，仅影响后续新生成的视频。</p>
        <p class="form-help person-portrait-status" id="person-portrait-status" role="status"></p>
        <p class="inline-error error-slot" id="person-portrait-error" role="alert"></p>
      </div>
    </div>
  </div>`;
}
function personUploadFields() {
  return `<div class="form-row person-upload-fields">
    <div class="form-group">
      <label class="field-label" for="person-photo">人物图片 <span class="optional">必填</span></label>
      <input type="file" id="person-photo" name="photo" accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp" aria-describedby="person-photo-help" hidden>
      <button type="button" class="source-select file-picker-card" id="person-photo-trigger" data-action="pick-new-person-photo">
        <span class="source-icon">${icon('image')}</span>
        <span class="source-content">
          <strong id="person-photo-trigger-title">选择正面人物照片</strong>
          <small id="person-photo-trigger-sub">选图后可裁切（默认 9:16），支持 JPG / PNG / WebP</small>
        </span>
        <span class="file-picker-indicator" id="person-photo-trigger-icon">${icon('plus')}</span>
      </button>
      <p id="person-photo-help" class="form-help">最多 20 MB，支持 9:16 / 3:4 / 自由比例裁切。</p>
      <div class="person-new-photo-preview" id="person-photo-crop-preview" hidden>
        <img id="person-photo-crop-img" src="" alt="已裁切的人物照片预览">
        <div class="person-new-photo-meta">
          <strong id="person-photo-crop-name"></strong>
          <button type="button" class="text-button" data-action="recrop-new-photo">重新裁切</button>
        </div>
      </div>
    </div>
    <div class="form-group">
      <label class="field-label" for="person-recording">人物音频 <span class="optional">必填</span></label>
      <input type="file" id="person-recording" name="recording" accept=".wav,.mp3,.m4a,.aac,.flac,.ogg" aria-describedby="person-recording-help" hidden>
      <button type="button" class="source-select file-picker-card" id="person-recording-trigger" data-action="pick-new-person-recording">
        <span class="source-icon">${icon('mic')}</span>
        <span class="source-content">
          <strong id="person-recording-trigger-title">选择单人声音样本</strong>
          <small id="person-recording-trigger-sub">支持 WAV / MP3 / M4A / FLAC，最多 10 MB</small>
        </span>
        <span class="file-picker-indicator" id="person-recording-trigger-icon">${icon('plus')}</span>
      </button>
      <p id="person-recording-help" class="form-help">建议 10–30 秒安静环境的清晰人声录音。</p>
    </div>
  </div>`;
}
function personMusicOptions(boundId) {
  const tracks = state.music?.tracks || [];
  const available = tracks.filter(t => !t.archived);
  const def = tracks.find(t => t.id === state.music?.defaultId);
  const missing = boundId && !available.some(t => t.id === boundId);
  return `<option value="">跟随工作台默认配乐${def ? '（' + E(def.name) + '）' : ''}</option>` +
    available.map(t => `<option value="${E(t.id)}" ${t.id === boundId ? 'selected' : ''}>${E(t.name)} · ${formatTrackDuration(t.duration)}</option>`).join('') +
    (missing ? `<option value="${E(boundId)}" selected>原绑定配乐已收起，请重新选择</option>` : '');
}
function renderPersonMusicPreview(trackId) {
  const tracks = state.music?.tracks || [];
  const available = tracks.filter(t => !t.archived);
  const def = tracks.find(t => t.id === state.music?.defaultId);
  if (trackId) {
    const t = available.find(x => x.id === trackId);
    if (!t) return '<p class="inline-error">原绑定配乐已收起或不可用，请在上方重新选择一首配乐，或改为跟随默认。</p>';
    return `<div class="batch-music-caption"><span>专属配乐：${E(t.name)}</span><span>${formatTrackDuration(t.duration)}</span></div><audio data-duration="${t.duration}" controls preload="none" aria-label="试听数字人专属配乐" src="${E(t.url)}"></audio>`;
  }
  return def
    ? `<div class="batch-music-caption"><span>当前跟随默认：${E(def.name)}</span><span>${formatTrackDuration(def.duration)}</span></div><audio data-duration="${def.duration}" controls preload="none" aria-label="试听默认配乐" src="${E(def.url)}"></audio>`
    : '<p class="form-help">暂未设置默认配乐，可直接上传一首绑定给该数字人。</p>';
}
function personEditor() {
  const p = state.config.people.find(person=>person.id===editPerson);
  const provider=p?personVoicePlatform(p):state.config.voice.provider;
  const boundMusicId = p?.music_track_id || '';
  const openingHooks = personOpeningHooksList();
  const closingHooks = personClosingHooksList();
  const openingAvatarEnabled = p ? (p.opening_avatar_enabled !== false) : true;
  let initOpeningId = p?.opening_hook_id || '';
  let initOpeningText = p?.opening_hook_text || '';
  let initClosingId = p?.closing_hook_id || '';
  let closingHook = p?.closing_hook || '';
  if (!p) {
    if (openingHooks.length) {
      const pickedOpen = openingHooks[Math.floor(Math.random() * openingHooks.length)];
      initOpeningId = pickedOpen.id;
      initOpeningText = pickedOpen.text;
    }
    if (closingHooks.length) {
      const pickedClose = closingHooks[Math.floor(Math.random() * closingHooks.length)];
      initClosingId = pickedClose.id;
      closingHook = pickedClose.text;
    }
  } else {
    if (!initOpeningId && initOpeningText) {
      const matchOpen = openingHooks.find(x => x.text === initOpeningText);
      if (matchOpen) initOpeningId = matchOpen.id;
    }
    if (!initClosingId && closingHook) {
      const matchClose = closingHooks.find(x => x.text === closingHook);
      if (matchClose) initClosingId = matchClose.id;
    }
  }
  const xhsId = p?.xiaohongshu_account_id ?? p?.platform_accounts?.xiaohongshu ?? '';
  const dyId = p?.douyin_account_id ?? p?.platform_accounts?.douyin ?? '';
  const channelsId = p?.channels_account_id ?? p?.platform_accounts?.channels ?? '';
  const kuaishouId = p?.kuaishou_account_id ?? p?.platform_accounts?.kuaishou ?? '';
  const modules = [
    ['profile', '个人信息'],
    ['voice', '声音与配音'],
    ['narration', '口播内容'],
    ['visual', '配乐与视觉'],
    ['platforms', '分发账号'],
  ];
  return `<div class="style-dialog-head">
      <div>
        <h2 id="person-dialog-title">${p?'编辑 '+E(p.name):'添加一个数字人'}</h2>
        <p class="style-dialog-sub">按模块管理数字人的形象、声音、口播、视觉与平台账号配置。</p>
      </div>
      <button type="button" data-action="close-editor" aria-label="关闭人物编辑">${icon('close')}</button>
    </div>
    <form id="person-form" class="person-modal-form">
      ${p?`<input type="hidden" name="id" value="${E(p.id)}">`:''}
      <div class="person-modal-body">
        <nav class="person-modal-nav" aria-label="人物资料模块">${modules.map(([id, label], idx) => `<button type="button" class="${idx===0?'active':''}" data-module-jump="${id}">${label}</button>`).join('')}</nav>
        <div class="person-modal-content">
          <div class="person-modules">
            <section class="person-module" id="person-module-profile" data-module="profile">
              <div class="person-module-head"><span class="person-module-icon">${icon('person')}</span><div><h3>个人信息与形象</h3><p>数字人基础称呼、出镜照片与默认身份。</p></div></div>
              <div class="form-group"><label class="field-label" for="person-name">人物名称</label><input class="input" id="person-name" name="name" value="${E(p?.name)}" placeholder="例如：小林" required></div>
              ${p ? personPortraitEditor(p) : personUploadFields()}
              <div class="switch-row"><label for="person-default">设为默认出镜人物</label><input class="switch" type="checkbox" name="default" id="person-default" ${p?.isDefault||!state.config.people.length?'checked':''}></div>
            </section>

            <section class="person-module" id="person-module-voice" data-module="voice">
              <div class="person-module-head"><span class="person-module-icon">${icon('mic')}</span><div><h3>声音与配音</h3><p>配置语音平台、音色复刻、音色试听与语速。</p></div></div>
              <div class="form-row">
                <div class="form-group"><label class="field-label" for="person-voice-provider">语音平台</label>
                  <select id="person-voice-provider" name="person_voice_provider">${voicePlatformOptions(provider)}</select>
                </div>
                <div class="form-group">
                  <label class="field-label" for="speech-rate">语速</label>
                  <input class="input" type="number" min="-50" max="100" id="speech-rate" name="speech_rate" value="${p?.speech_rate??0}">
                  <p class="form-help">0 为标准速度，负数稍慢，正数稍快。</p>
                </div>
              </div>
              <fieldset class="form-group provider-fields" data-person-platform="volcengine" ${provider==='volcengine'?'':'hidden disabled'}>
                <div class="form-group">
                  <label class="field-label" for="person-volcengine-model">火山语音模型</label>
                  <select id="person-volcengine-model" name="person_volcengine_model">${volcengineModelOptions(personVolcengineModel(p))}</select>
                </div>
                <label class="field-label" for="person-speaker">火山音色 ID</label>
                <input class="input" id="person-speaker" name="speaker" readonly placeholder="复刻成功后自动填入">
              </fieldset>
              <fieldset class="form-group provider-fields" data-person-platform="minimax" ${provider==='minimax'?'':'hidden disabled'}>
                <label class="field-label" for="person-minimax-speaker">MiniMax Voice ID</label>
                <input class="input" id="person-minimax-speaker" name="speaker" readonly placeholder="复刻成功后自动填入">
              </fieldset>
              <fieldset class="form-group provider-fields" data-person-platform="aliyun" ${provider==='aliyun'?'':'hidden disabled'}>
                <div class="form-group">
                  <label class="field-label" for="person-aliyun-model">百炼语音模型</label>
                  <select id="person-aliyun-model" name="person_aliyun_model">${aliyunModelOptions(p?.aliyun_model||state.config.voice.aliyunModel)}</select>
                </div>
                <label class="field-label" for="person-aliyun-speaker">百炼音色 ID</label>
                <input class="input" id="person-aliyun-speaker" name="speaker" readonly placeholder="复刻成功后自动填入">
              </fieldset>
              <div class="form-group">
                <label class="field-label" for="person-voice-dialect">配音方言<span class="optional">默认普通话</span></label>
                <select id="person-voice-dialect" name="voice_dialect" data-search="false">${dialectOptionsHtml(p?.voice_dialect||'', provider, provider==='aliyun'?(p?.aliyun_model||state.config.voice.aliyunModel):provider==='volcengine'?personVolcengineModel(p):'')}</select>
                <p id="person-dialect-help" class="form-help">${E(dialectHintFor(provider, provider==='aliyun'?(p?.aliyun_model||state.config.voice.aliyunModel):provider==='volcengine'?personVolcengineModel(p):''))}</p>
                <p id="person-dialect-reset-note" class="form-help" role="status" hidden></p>
              </div>
              <div id="person-voice-editor" class="form-group">
                <div class="person-voice-actions">
                  ${p?`<input type="file" id="person-voice-file" accept=".wav,.mp3,.m4a,.aac,.flac,.ogg" hidden>
                  <button type="button" class="secondary" data-action="pick-voice-sample">更换录音</button>
                  <span data-voice-reference hidden><button type="button" class="secondary" data-action="generate-voice-sample" data-id="${E(p.id)}">生成参考录音</button></span>`:''}
                  <button type="button" class="secondary" data-action="start-voice-training">复刻</button>
                </div>
                <p id="person-voice-status" class="form-help" role="status"></p>
                <audio id="person-clone-demo" controls preload="metadata" aria-label="试听原录音" hidden></audio>
                <p id="person-selected-recording" class="form-help" hidden></p>
              </div>
              ${p?`<details id="voice-preview" class="form-group" ${p.speaker?'':'hidden'}>
                <summary class="field-label">试听音色</summary>
                <p id="voice-preview-stale-note" class="form-help person-voice-stale-note" role="status" hidden></p>
                <label class="field-label" for="voice-preview-text">试听文案 <span class="optional">选填</span></label>
                <textarea id="voice-preview-text" maxlength="200" placeholder="留空会用人物名生成一段约 10 秒的自我介绍。"></textarea>
                <p class="form-help">使用当前绑定的 <span id="voice-preview-platform">${E(voicePreviewPlatformText(p))}</span> 音色，按平台规则计费。</p>
                <div class="person-voice-actions"><button type="button" class="secondary" id="generate-voice-preview">确认合成试听</button></div>
                <p id="voice-preview-status" class="form-help" role="status"></p>
                <div id="voice-preview-player"></div>
              </details>`:''}
            </section>

            <section class="person-module" id="person-module-narration" data-module="narration">
              <div class="person-module-head"><span class="person-module-icon">${icon('text')}</span><div><h3>口播内容</h3><p>集中管理该数字人的开场数字人开关、片头钩子（预渲染复用）与片尾钩子。</p></div></div>
              <div class="switch-row person-opening-switch-row">
                <label for="person-opening-avatar-enabled">
                  <strong>使用开场数字人</strong>
                  <small class="ts-sw-desc">默认开启；关闭后该数字人制作的视频开场不出现数字人（纯实拍 + 字幕），也不产生数字人渲染费用。关闭后再次开启将直接复用已保存的开场视频。</small>
                </label>
                <input class="switch" type="checkbox" id="person-opening-avatar-enabled" name="opening_avatar_enabled" ${openingAvatarEnabled ? 'checked' : ''}>
              </div>

              <div class="form-group person-hook-card" id="person-opening-hook-card">
                <div class="label-row">
                  <label class="field-label" for="person-opening-hook-select" style="margin:0">片头钩子（开场第一句话）<span class="optional">可取消，取消后走全局文本风格</span></label>
                  <div class="person-hook-actions">
                    <button type="button" class="text-button" id="btn-random-opening-hook">随机换一条</button>
                    <button type="button" class="text-button" id="btn-clear-opening-hook">取消选择</button>
                    <button type="button" class="text-button" id="btn-toggle-add-opening-hook">${icon('plus')} 新增片头钩子</button>
                  </div>
                </div>
                <select id="person-opening-hook-select" name="opening_hook_id">
                  <option value="">不使用片头钩子（跟随全局文本风格配置）</option>
                  ${openingHooks.map(h => `<option value="${E(h.id)}" ${h.id === initOpeningId ? 'selected' : ''}>${E(h.text)}</option>`).join('')}
                  ${(!initOpeningId && initOpeningText) ? `<option value="__custom__" selected>${E(initOpeningText)}（当前自定义）</option>` : ''}
                </select>
                <input type="hidden" id="person-opening-hook-text" name="opening_hook_text" value="${E(initOpeningText)}">
                <div class="person-hook-add-row" id="person-opening-hook-add-row" hidden>
                  <input class="input" id="person-opening-hook-new-input" maxlength="120" placeholder="输入新片头钩子（支持 {人物}，勿用 {养老院} 和括号）">
                  <button type="button" class="secondary ts-btn-sm" id="btn-save-new-opening-hook">添加并选用</button>
                </div>
                <p id="person-opening-hook-add-err" class="inline-error" role="alert"></p>
                <div id="person-opening-hook-preview" class="person-opening-preview-box"></div>
              </div>

              <div class="form-group person-hook-card" id="person-closing-hook-card">
                <div class="label-row">
                  <label class="field-label" for="person-closing-hook-select" style="margin:0">片尾钩子（口播最后一句话）<span class="optional">选填，可取消或微调</span></label>
                  <div class="person-hook-actions">
                    <button type="button" class="text-button" id="btn-random-closing-hook">随机换一条</button>
                    <button type="button" class="text-button" id="btn-clear-closing-hook">取消选择</button>
                    <button type="button" class="text-button" id="btn-toggle-add-closing-hook">${icon('plus')} 新增片尾钩子</button>
                  </div>
                </div>
                <select id="person-closing-hook-select" name="closing_hook_id">
                  <option value="">不使用固定片尾钩子（由 AI 按文本风格生成）</option>
                  ${closingHooks.map(h => `<option value="${E(h.id)}" ${h.id === initClosingId ? 'selected' : ''}>${E(h.text)}</option>`).join('')}
                </select>
                <div class="person-hook-add-row" id="person-closing-hook-add-row" hidden>
                  <input class="input" id="person-closing-hook-new-input" maxlength="120" placeholder="输入新片尾钩子（建议包含「留言养老院」，勿含括号）">
                  <button type="button" class="secondary ts-btn-sm" id="btn-save-new-closing-hook">添加并选用</button>
                </div>
                <p id="person-closing-hook-add-err" class="inline-error" role="alert"></p>
                <div class="label-row" style="margin-top:8px">
                  <label class="form-help" for="person-closing-hook" style="margin:0">当前片尾实际文案（可直接微调，清空即取消片尾钩子）</label>
                  <span id="person-hook-count" class="person-hook-count">${closingHook.length} / 120 字</span>
                </div>
                <textarea id="person-closing-hook" name="closing_hook" rows="3" maxlength="120" placeholder="例如：想了解这家养老院收费和房型的，评论区留言养老院，我发你详细资料。">${E(closingHook)}</textarea>
                <p class="form-help">支持 <code>{人物}</code> 自动替换为当前数字人称呼；留空则由 AI 按全局文本风格的咨询引导生成（请不要包含括号）。</p>
              </div>
            </section>

            <section class="person-module" id="person-module-visual" data-module="visual">
              <div class="person-module-head"><span class="person-module-icon">${icon('palette')}</span><div><h3>配乐与视觉风格</h3><p>为该数字人绑定专属背景音乐与视频风格（含配套封面与视频样式），制作时自动套用。</p></div></div>
              <div class="form-group">
                <div class="label-row">
                  <label class="field-label" for="person-music-track" style="margin:0">专属背景音乐（BGM）<span class="optional">选填</span></label>
                  <div class="person-music-actions">
                    <button type="button" class="text-button" data-action="upload-person-music">${icon('plus')} 上传新配乐</button>
                    <a class="text-button" href="#settings/music">管理配乐 ${icon('arrow-up-right')}</a>
                  </div>
                </div>
                <select id="person-music-track" name="music_track_id">${personMusicOptions(boundMusicId)}</select>
                <input type="file" id="person-music-upload" accept="audio/*,.mp3,.wav,.m4a,.aac,.flac,.ogg,.opus" hidden>
                <p id="person-music-upload-status" class="form-help" role="status"></p>
                <div id="person-music-preview" class="person-music-preview">${renderPersonMusicPreview(boundMusicId)}</div>
                <p class="form-help">绑定后，每次选这位数字人制作视频都会自动使用这首配乐；单次新建制作也可临时覆盖。</p>
              </div>
              <input type="hidden" name="cover_template_id" value="${E(p?.cover_template_id || '')}">
              <input type="hidden" name="video_style_id" value="${E(p?.video_style_id || '')}">
              <div id="person-style-bindings" class="person-style-bindings"></div>
            </section>

            <section class="person-module" id="person-module-platforms" data-module="platforms">
              <div class="person-module-head"><span class="person-module-icon">${icon('arrow-up-right')}</span><div><h3>多平台分发账号</h3><p>全部非必填，绑定后用于后续一键分发到对应平台账号。</p></div></div>
              <div class="platform-accounts-grid">
                <div class="form-group">
                  <label class="field-label" for="person-xhs-id">小红书账号 ID<span class="optional">选填</span></label>
                  <input class="input" id="person-xhs-id" name="xiaohongshu_account_id" maxlength="100" value="${E(xhsId)}" placeholder="填写小红书账号 ID">
                </div>
                <div class="form-group">
                  <label class="field-label" for="person-dy-id">抖音账号 ID<span class="optional">选填</span></label>
                  <input class="input" id="person-dy-id" name="douyin_account_id" maxlength="100" value="${E(dyId)}" placeholder="填写抖音账号 ID">
                </div>
                <div class="form-group">
                  <label class="field-label" for="person-channels-id">视频号账号 ID<span class="optional">选填</span></label>
                  <input class="input" id="person-channels-id" name="channels_account_id" maxlength="100" value="${E(channelsId)}" placeholder="填写视频号账号 ID">
                </div>
                <div class="form-group">
                  <label class="field-label" for="person-kuaishou-id">快手账号 ID<span class="optional">选填</span></label>
                  <input class="input" id="person-kuaishou-id" name="kuaishou_account_id" maxlength="100" value="${E(kuaishouId)}" placeholder="填写快手账号 ID">
                </div>
              </div>
            </section>
          </div>
        </div>
      </div>
      <div class="person-modal-foot">
        <div class="person-save-messages">
          <div id="person-error" class="inline-error error-slot" role="alert"></div>
          <p id="person-save-help" class="form-help" role="status"></p>
        </div>
        <div class="person-modal-foot-actions">
          <button type="button" class="secondary" data-action="close-editor">取消</button>
          <button class="primary" type="submit">${icon('save')} 保存人物资料</button>
        </div>
      </div>
    </form>`;
}
function closePersonEditor(restoreFocus = true) {
  editPerson = undefined;
  clearVoicePreview();
  if (typeof closeSelect === 'function') closeSelect();
  const dialog = personEditorDialog;
  const opener = personEditorOpener;
  personEditorDialog = null;
  personEditorOpener = null;
  if (dialog) {
    dialog.querySelectorAll('audio').forEach(a => a.pause());
    revokePersonDraftSample(dialog.querySelector('#person-form'));
    if (dialog.open) dialog.close();
    dialog.remove();
  }
  if (restoreFocus && opener?.isConnected) opener.focus();
}
function openPersonEditor(personId, opener = null) {
  editPerson = personId;
  if (opener) personEditorOpener = opener;
  clearVoicePreview();
  if (typeof closeSelect === 'function') closeSelect();
  if (personEditorDialog && personEditorDialog.isConnected) {
    personEditorDialog.querySelectorAll('audio').forEach(a => a.pause());
    revokePersonDraftSample(personEditorDialog.querySelector('#person-form'));
    personEditorDialog.innerHTML = personEditor();
    bindPerson();
    window.applyPagePermissions?.();
    const content = personEditorDialog.querySelector('.person-modal-content');
    if (content) content.scrollTop = 0;
    return;
  }
  const dialog = document.createElement('dialog');
  dialog.id = 'person-editor-dialog';
  dialog.className = 'style-dialog person-editor-dialog';
  dialog.setAttribute('aria-labelledby', 'person-dialog-title');
  dialog.innerHTML = personEditor();
  document.body.append(dialog);
  personEditorDialog = dialog;
  let backdropPointerDown = false;
  dialog.addEventListener('pointerdown', ev => { backdropPointerDown = (ev.target === dialog); });
  dialog.addEventListener('click', ev => {
    if (backdropPointerDown && ev.target === dialog) closePersonEditor(true);
    backdropPointerDown = false;
  });
  dialog.addEventListener('cancel', ev => {
    ev.preventDefault();
    if (document.querySelector('.select-popover')) {
      if (typeof closeSelect === 'function') closeSelect(true);
      return;
    }
    closePersonEditor(true);
  });
  dialog.showModal();
  bindPerson();
  window.applyPagePermissions?.();
}
function syncPersonVoice(form) {
  const provider=form.elements.person_voice_provider.value;
  for(const fields of form.querySelectorAll('[data-person-platform]')){
    toggleProviderFields(fields,fields.dataset.personPlatform===provider);
  }
  const activeModel=provider==='aliyun'?form.elements.person_aliyun_model.value
    :provider==='volcengine'?form.elements.person_volcengine_model.value:'';
  const dialectSelect=form.elements.voice_dialect;
  if(dialectSelect){
    const prevDialect=dialectSelect.value;
    dialectSelect.innerHTML=dialectOptionsHtml(prevDialect,provider,activeModel);
    const help=$('#person-dialect-help');
    if(help)help.textContent=dialectHintFor(provider,activeModel);
    const resetNote=$('#person-dialect-reset-note');
    if(resetNote){
      if(prevDialect&&!dialectSelect.value){
        resetNote.textContent=`所选模型不支持「${dialectLabel(prevDialect,true)}」，已自动切回普通话（默认）。`;
        resetNote.hidden=false;
      }else{
        resetNote.textContent='';
        resetNote.hidden=true;
      }
    }
    dialectSelect.dispatchEvent(new Event('input',{bubbles:true}));
  }
  paintPersonVoice(form);
}
function bindPerson() {
  const form = $('#person-form');
  if (!form) return;
  const draft = {results:new Map(), attempts:new Map(), clonedFiles:new Map(), active:null, saving:false, sampleFile:null, sampleUrl:''};
  personVoiceDrafts.set(form, draft);
  const dialogRoot = form.closest('.person-editor-dialog') || form;
  const scrollArea = dialogRoot.querySelector('.person-modal-content');
  const navButtons = [...dialogRoot.querySelectorAll('[data-module-jump]')];
  const setActiveNav = modId => {
    navButtons.forEach(b => b.classList.toggle('active', b.dataset.moduleJump === modId));
  };
  navButtons.forEach(btn => {
    btn.addEventListener('click', () => {
      const target = dialogRoot.querySelector('#person-module-' + btn.dataset.moduleJump);
      setActiveNav(btn.dataset.moduleJump);
      if (target && scrollArea) {
        const top = target.offsetTop - 16;
        scrollArea.scrollTo({top: Math.max(0, top), behavior: 'smooth'});
      } else {
        target?.scrollIntoView({behavior: 'smooth', block: 'start'});
      }
    });
  });
  if (scrollArea && navButtons.length) {
    const sections = [...dialogRoot.querySelectorAll('.person-module[data-module]')];
    scrollArea.addEventListener('scroll', () => {
      const marker = scrollArea.scrollTop + 48;
      let current = sections[0]?.dataset.module;
      for (const sec of sections) {
        if (sec.offsetTop <= marker) current = sec.dataset.module;
      }
      if (current) setActiveNav(current);
    }, {passive: true});
  }
  const editing=()=>state.config.people.find(person=>person.id===editPerson);
  bindVoicePreview(editing);
  form.elements.person_voice_provider.addEventListener('change',()=>syncPersonVoice(form));
  form.elements.person_volcengine_model.addEventListener('change',()=>syncPersonVoice(form));
  form.elements.person_aliyun_model.addEventListener('change',()=>syncPersonVoice(form));
  form.elements.voice_dialect?.addEventListener('change',()=>{
    const resetNote=$('#person-dialect-reset-note');
    if(resetNote){resetNote.textContent='';resetNote.hidden=true;}
  });
  form.elements.name.addEventListener('input',()=>paintPersonVoice(form));
  const syncFilePickerCard = (kind, file) => {
    const btn = form.querySelector(`#person-${kind}-trigger`);
    const titleEl = form.querySelector(`#person-${kind}-trigger-title`);
    const subEl = form.querySelector(`#person-${kind}-trigger-sub`);
    const iconEl = form.querySelector(`#person-${kind}-trigger-icon`);
    if (!btn || !titleEl || !subEl) return;
    const isPhoto = kind === 'photo';
    if (file) {
      btn.classList.add('is-selected');
      titleEl.textContent = file.name;
      const sizeText = file.size >= 1024 * 1024 ? (file.size / (1024 * 1024)).toFixed(1) + ' MB' : Math.max(1, Math.round(file.size / 1024)) + ' KB';
      subEl.textContent = `${isPhoto ? '已裁切就绪' : '已选择音频'}（${sizeText}）· 点击可更换`;
      if (iconEl) iconEl.innerHTML = icon('check');
    } else {
      btn.classList.remove('is-selected');
      titleEl.textContent = isPhoto ? '选择正面人物照片' : '选择单人声音样本';
      subEl.textContent = isPhoto ? '选图后可裁切（默认 9:16），支持 JPG / PNG / WebP' : '支持 WAV / MP3 / M4A / FLAC，最多 10 MB';
      if (iconEl) iconEl.innerHTML = icon('plus');
    }
  };
  form.querySelector('[data-action="pick-new-person-photo"]')?.addEventListener('click', () => form.elements.photo?.click());
  form.querySelector('[data-action="pick-new-person-recording"]')?.addEventListener('click', () => form.elements.recording?.click());
  form.elements.recording?.addEventListener('change', () => {
    syncFilePickerCard('recording', form.elements.recording?.files?.[0] || null);
    paintPersonVoice(form);
  });
  let rawNewPhotoFile = null;
  let croppedNewPhotoFile = null;
  let newPhotoPreviewUrl = '';
  const assignFileInput = (input, file) => {
    if (!input) return;
    if (!file) {
      input.value = '';
      return;
    }
    try {
      const dt = new DataTransfer();
      dt.items.add(file);
      input.files = dt.files;
    } catch (_) {}
  };
  const showNewPhotoPreview = file => {
    const wrap = form.querySelector('#person-photo-crop-preview');
    const img = form.querySelector('#person-photo-crop-img');
    const nameEl = form.querySelector('#person-photo-crop-name');
    if (newPhotoPreviewUrl) {
      URL.revokeObjectURL(newPhotoPreviewUrl);
      newPhotoPreviewUrl = '';
    }
    if (!wrap || !img || !file) {
      if (wrap) wrap.hidden = true;
      syncFilePickerCard('photo', null);
      return;
    }
    newPhotoPreviewUrl = URL.createObjectURL(file);
    img.src = newPhotoPreviewUrl;
    if (nameEl) nameEl.textContent = file.name;
    wrap.hidden = false;
    syncFilePickerCard('photo', file);
  };
  const runNewPhotoCrop = async (sourceFile, isInitialPick) => {
    const errorSlot = form.querySelector('#person-error');
    if (errorSlot) errorSlot.textContent = '';
    const ext = (sourceFile.name.match(/\.[^.]+$/)?.[0] || '').toLowerCase();
    if (!['.jpg', '.jpeg', '.png', '.webp'].includes(ext) || !sourceFile.size || sourceFile.size > 20 * 1024 * 1024) {
      if (errorSlot) errorSlot.textContent = '请选择不超过 20 MB 的 JPG、PNG 或 WebP 图片。';
      assignFileInput(form.elements.photo, croppedNewPhotoFile);
      paintPersonVoice(form);
      return;
    }
    try {
      const cropped = typeof window.openPortraitCropper === 'function'
        ? await window.openPortraitCropper(sourceFile, { defaultPreset: '9:16', confirmLabel: '确认裁切' })
        : sourceFile;
      if (!cropped) {
        if (isInitialPick) assignFileInput(form.elements.photo, croppedNewPhotoFile);
        paintPersonVoice(form);
        return;
      }
      rawNewPhotoFile = sourceFile;
      croppedNewPhotoFile = cropped;
      assignFileInput(form.elements.photo, cropped);
      showNewPhotoPreview(cropped);
      paintPersonVoice(form);
    } catch (err) {
      if (errorSlot) errorSlot.textContent = err.message || '无法读取这张人物图片，请重新选择。';
      if (isInitialPick) assignFileInput(form.elements.photo, croppedNewPhotoFile);
      paintPersonVoice(form);
    }
  };
  form.elements.photo?.addEventListener('change', async event => {
    const file = event.target.files?.[0];
    if (!file) {
      rawNewPhotoFile = null;
      croppedNewPhotoFile = null;
      showNewPhotoPreview(null);
      paintPersonVoice(form);
      return;
    }
    await runNewPhotoCrop(file, true);
  });
  form.querySelector('[data-action="recrop-new-photo"]')?.addEventListener('click', async () => {
    const src = rawNewPhotoFile || croppedNewPhotoFile;
    if (src) await runNewPhotoCrop(src, false);
  });
  dialogRoot.addEventListener('close', () => {
    form.querySelectorAll('audio').forEach(a => a.pause());
    revokePersonDraftSample(form);
    if (newPhotoPreviewUrl) {
      URL.revokeObjectURL(newPhotoPreviewUrl);
      newPhotoPreviewUrl = '';
    }
  }, { once: true });
  form.querySelector('#person-voice-file')?.addEventListener('change', () => {
    paintPersonVoice(form);
    if (typeof form._refreshOpeningPreview === 'function') form._refreshOpeningPreview();
  });
  const portraitBtn = form.querySelector('[data-action="replace-person-portrait"]');
  const portraitInput = form.querySelector('#person-portrait-replace');
  const portraitPreview = form.querySelector('#person-portrait-preview');
  const portraitStatus = form.querySelector('#person-portrait-status');
  const portraitError = form.querySelector('#person-portrait-error');
  if (portraitBtn && portraitInput) {
    portraitBtn.addEventListener('click', () => portraitInput.click());
    portraitInput.addEventListener('change', async event => {
      const file = event.target.files?.[0];
      if (!file) return;
      event.target.value = '';
      if (portraitError) portraitError.textContent = '';
      if (portraitStatus) portraitStatus.textContent = '';
      const current = editing();
      if (!current) return;
      if (current.opening_avatar_enabled !== false && current.opening_hook_text && current.speaker) {
        const est = estimateOpeningCost(current.opening_hook_text, current.name, current, current.speech_rate);
        const ok = await confirmOpeningRenderCost({
          reason: '更换人物图片后，系统将基于新图片在后台重新渲染该数字人的默认开场视频。',
          hookText: est.text,
          seconds: est.seconds,
          costPerSecond: est.costPerSecond,
          costYuan: est.costYuan,
        });
        if (!ok) return;
      }
      const ext = (file.name.match(/\.[^.]+$/)?.[0] || '').toLowerCase();
      if (!['.jpg', '.jpeg', '.png', '.webp'].includes(ext) || !file.size || file.size > 20 * 1024 * 1024) {
        if (portraitError) portraitError.textContent = '请选择不超过 20 MB 的 JPG、PNG 或 WebP 图片。';
        return;
      }
      let uploadFile = file;
      if (typeof window.openPortraitCropper === 'function') {
        try {
          const cropped = await window.openPortraitCropper(file, { defaultPreset: '9:16', confirmLabel: '确认裁切并上传' });
          if (!cropped) return;
          uploadFile = cropped;
        } catch (err) {
          if (portraitError) portraitError.textContent = err.message || '无法读取这张人物图片，请重新选择。';
          return;
        }
      }
      if (portraitStatus) portraitStatus.textContent = `正在上传并处理「${uploadFile.name}」…`;
      await busy(portraitBtn, async () => {
        try {
          const response = await fetch(`/api/people/${encodeURIComponent(current.id)}/portrait?name=${encodeURIComponent(uploadFile.name)}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/octet-stream' },
            body: uploadFile,
          });
          const out = await response.json();
          if (!response.ok) throw new Error(out.error || '人物图片更换失败');
          if (out.config) state.config = out.config;
          const updated = state.config.people.find(item => item.id === current.id) || { ...current, hasPortrait: true, portraitVersion: out.portraitVersion || '' };
          const nextUrl = personPortraitUrl(updated);
          if (portraitPreview) {
            portraitPreview.innerHTML = `<img src="${E(nextUrl)}" alt="${E(updated.name)}的数字人照片">`;
          }
          document.querySelectorAll(`[data-person-portrait="${CSS.escape(current.id)}"]`).forEach(img => {
            img.src = nextUrl;
          });
          if (route === 'people') {
            document.querySelectorAll('.person-card').forEach(card => {
              const editBtn = card.querySelector(`[data-action="edit-person"][data-id="${CSS.escape(current.id)}"]`);
              if (!editBtn) return;
              const area = card.querySelector('.portrait-area');
              if (area && !area.querySelector('img')) {
                area.insertAdjacentHTML('afterbegin', `<img data-person-portrait="${E(current.id)}" src="${E(nextUrl)}" alt="${E(updated.name)}的数字人照片">`);
              }
            });
          }
          if (portraitStatus) portraitStatus.textContent = '人物图片已更换，后续新生成的视频将使用新图片。';
          notify('人物图片已更换');
        } catch (err) {
          if (portraitStatus) portraitStatus.textContent = '';
          if (portraitError) portraitError.textContent = err.message || '人物图片更换失败';
          notify(err.message || '人物图片更换失败', true);
        }
      });
    });
  }
  paintPersonVoice(form);
  const musicSelect = $('#person-music-track');
  const musicPreview = $('#person-music-preview');
  const musicUploadBtn = form.querySelector('[data-action="upload-person-music"]');
  const musicUploadInput = $('#person-music-upload');
  const musicUploadStatusEl = $('#person-music-upload-status');
  if (musicSelect && musicPreview) {
    const syncMusicPreview = () => { musicPreview.innerHTML = renderPersonMusicPreview(musicSelect.value); };
    musicSelect.addEventListener('change', syncMusicPreview);
    if (musicUploadBtn && musicUploadInput) {
      musicUploadBtn.addEventListener('click', () => musicUploadInput.click());
      musicUploadInput.addEventListener('change', async event => {
        const file = event.target.files?.[0];
        if (!file) return;
        event.target.value = '';
        if (file.size > 256 * 1024 ** 2 || !file.size) {
          musicUploadStatusEl.textContent = '音乐文件应大于 0 且不超过 256MB。';
          return;
        }
        musicUploadBtn.disabled = true;
        musicUploadStatusEl.textContent = `正在上传并检查「${file.name}」…`;
        try {
          const response = await fetch('/api/music/upload?name=' + encodeURIComponent(file.name), {
            method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file,
          });
          const out = await response.json();
          if (!response.ok) throw new Error(out.error);
          state.music = out.library;
          musicSelect.innerHTML = personMusicOptions(out.trackId);
          musicSelect.value = out.trackId;
          musicSelect.dispatchEvent(new Event('change', {bubbles: true}));
          musicUploadStatusEl.textContent = out.duplicate ? '已选中配乐库中相同曲目，点击下方「保存人物资料」生效。' : '配乐已上传并选中，点击下方「保存人物资料」生效。';
          notify('配乐已就绪，请保存人物资料完成绑定');
        } catch (err) {
          musicUploadStatusEl.textContent = err.message;
          notify(err.message, true);
        } finally {
          musicUploadBtn.disabled = false;
        }
      });
    }
  }
  const openingAvatarToggle = $('#person-opening-avatar-enabled');
  const openingHookSelect = $('#person-opening-hook-select');
  const openingHookTextInput = $('#person-opening-hook-text');
  const openingHookPreview = $('#person-opening-hook-preview');
  const openingAddRow = $('#person-opening-hook-add-row');
  const openingNewInput = $('#person-opening-hook-new-input');
  const openingAddErr = $('#person-opening-hook-add-err');
  const closingHookSelect = $('#person-closing-hook-select');
  const closingAddRow = $('#person-closing-hook-add-row');
  const closingNewInput = $('#person-closing-hook-new-input');
  const closingAddErr = $('#person-closing-hook-add-err');
  const hookInput = $('#person-closing-hook');
  const hookCount = $('#person-hook-count');

  const evaluateOpeningRenderNeed = (overridePerson = null) => {
    const p = overridePerson || editing();
    const enabled = Boolean(openingAvatarToggle ? openingAvatarToggle.checked : true);
    const rawTemplate = String(openingHookTextInput?.value || '').trim();
    const personName = String(form.elements.name?.value || p?.name || '').trim();
    const speechRate = Number(form.elements.speech_rate?.value ?? p?.speech_rate ?? 0) || 0;
    const est = estimateOpeningCost(rawTemplate, personName, p, speechRate);
    if (!enabled) return { enabled: false, hasHook: Boolean(rawTemplate), willRender: false, willReuse: false, est, reason: '' };
    if (!rawTemplate) return { enabled: true, hasHook: false, willRender: false, willReuse: false, est, reason: '' };
    const provider = form.elements.person_voice_provider?.value || (p ? personVoicePlatform(p) : state.config.voice.provider);
    const activeSpeakerField = form.querySelector(`[data-person-platform="${provider}"] input[name="speaker"]`);
    const formSpeaker = String(activeSpeakerField?.value || '').trim();
    const pendingReclone = hasPendingNewRecording(form);
    const hasVoice = Boolean(formSpeaker || p?.speaker || draft.results.size > 0 || pendingReclone);
    if (!hasVoice) return { enabled: true, hasHook: true, hasVoice: false, willRender: false, willReuse: false, est, reason: '' };
    if (p) {
      const oa = p.openingAsset || {};
      const curDialect = String(form.elements.voice_dialect?.value || '').trim();
      const prevDialect = String(p.voice_dialect || '').trim();
      const curProvider = String(provider || 'volcengine');
      const prevProvider = String(p.voice_provider || 'volcengine');
      const curModel = curProvider === 'aliyun' ? String(form.elements.person_aliyun_model?.value || '') : curProvider === 'volcengine' ? String(form.elements.person_volcengine_model?.value || '') : '';
      const prevModel = prevProvider === 'aliyun' ? String(p.aliyun_model || state.config.voice.aliyunModel || '') : prevProvider === 'volcengine' ? String(personVolcengineModel(p) || '') : '';
      const sameVoice = (
        !pendingReclone
        && draft.results.size === 0
        && curProvider === prevProvider
        && curModel === prevModel
        && (!formSpeaker || formSpeaker === (p.speaker || ''))
        && curDialect === prevDialect
        && speechRate === Number(p.speech_rate ?? 0)
      );
      const sameHook = est.text === String(oa.hookText || '');
      if (sameVoice && sameHook && oa.cachedReady) {
        return { enabled: true, hasHook: true, hasVoice: true, willRender: false, willReuse: true, est, reason: '' };
      }
      if (sameVoice && sameHook && ['pending', 'rendering'].includes(oa.status)) {
        return { enabled: true, hasHook: true, hasVoice: true, willRender: false, willReuse: false, isRendering: true, est, reason: '' };
      }
      let reason = '已开启开场数字人，保存后将开始后台渲染默认开场视频。';
      if (pendingReclone) {
        reason = '更换了新录音，保存后将先在后台自动复刻音色，复刻完成后再自动重新渲染开场数字人视频。';
      } else if (p.opening_avatar_enabled === false) {
        reason = '已重新开启开场数字人（尚无匹配当前钩子的已保存视频），保存后将开始后台渲染。';
      } else if (rawTemplate !== String(p.opening_hook_text || '')) {
        reason = '更换了开场钩子，保存后将在后台重新渲染对应的开场数字人视频。';
      } else if (!sameVoice) {
        reason = '修改了音色、方言或语速，保存后将在后台重新渲染开场数字人视频以保证口型一致。';
      }
      return { enabled: true, hasHook: true, hasVoice: true, willRender: true, willReuse: false, est, reason };
    }
    return {
      enabled: true,
      hasHook: true,
      hasVoice: true,
      willRender: true,
      willReuse: false,
      est,
      reason: '首次创建数字人并开启了开场数字人，保存后将开始后台渲染默认开场视频。',
    };
  };

  const renderOpeningPreviewBox = (overridePerson = null) => {
    if (!openingHookPreview) return;
    const p = overridePerson || editing();
    const plan = evaluateOpeningRenderNeed(p);
    const oa = p?.openingAsset || {};
    if (!plan.hasHook) {
      openingHookPreview.innerHTML = `<p class="form-help" style="margin:0">${plan.enabled
        ? '当前未绑定专属片头钩子：制作时将使用「风格库 → 文本风格」中的全局开头配置，并按单条视频实时生成开场数字人。'
        : '当前已关闭开场数字人且未绑定片头钩子：开场文案将按全局文本风格生成，画面仅展示实拍与字幕。'}</p>`;
      return;
    }
    const previewLine = `<div class="person-opening-quote"><span>开场预览：</span><strong>「${E(plan.est.text)}」</strong><small>约 ${E(plan.est.seconds.toFixed(1))} 秒 · 按 ${E(plan.est.costPerSecond)} 元/秒预计约 ¥${E(plan.est.costYuan.toFixed(2))} 元</small></div>`;
    let statusHtml = '';
    if (!plan.enabled) {
      statusHtml = `<p class="form-help" style="margin:6px 0 0">已关闭开场数字人：开场将仅由声音播报该钩子并配实拍画面，不生成数字人画面、不产生数字人费用。${oa.cachedReady ? '（本地仍保留此前已生成的开场数字人视频，再次开启可直接复用。）' : ''}</p>`;
    } else if (plan.willReuse) {
      const previewUrl = `/media/person/${encodeURIComponent(p.id)}/opening-preview?v=${encodeURIComponent(oa.fingerprint || '')}`;
      statusHtml = `<div class="person-opening-ready-bar"><span class="person-opening-pill is-ready">已保存匹配开场视频</span><small>直接复用（0 秒出片、不重复计费）${oa.spokenText && oa.spokenText !== oa.subtitleText ? ` · 粤语口播：「${E(oa.spokenText)}」` : ''}</small><button type="button" class="text-button" data-action="retry-opening-render" data-force="1">重新渲染</button></div>${oa.hasPreview ? `<video class="person-opening-video" controls preload="metadata" src="${E(previewUrl)}"></video>` : ''}`;
    } else if (plan.isRendering) {
      statusHtml = `<div class="person-opening-ready-bar"><span class="person-opening-pill is-rendering">后台正在渲染开场数字人视频…</span><small>完成后自动显示预览，可直接关闭窗口继续其他操作。</small></div>`;
    } else if (p && oa.status === 'failed' && plan.est.text === String(oa.hookText || '')) {
      statusHtml = `<div class="person-opening-ready-bar"><span class="person-opening-pill is-failed">上次渲染失败</span><small>${E(oa.error || '请检查凭据或稍后重试')}</small><button type="button" class="secondary ts-btn-sm" data-action="retry-opening-render">重试渲染</button></div>`;
    } else if (!plan.hasVoice) {
      statusHtml = `<p class="form-help" style="margin:6px 0 0">请先完成音色复刻（或保存后补充音色），音色就绪后保存将自动在后台渲染开场数字人视频。</p>`;
    } else {
      statusHtml = `<p class="form-help" style="margin:6px 0 0">点击下方「保存人物资料」确认后，将在后台自动渲染该开场数字人视频（预计约 ¥${E(plan.est.costYuan.toFixed(2))} 元），后续所有视频直接 0 秒复用。</p>`;
    }
    openingHookPreview.innerHTML = previewLine + statusHtml;
    openingHookPreview.querySelector('[data-action="retry-opening-render"]')?.addEventListener('click', async ev => {
      const force = ev.currentTarget.dataset.force === '1';
      if (!p) return;
      const ok = await confirmOpeningRenderCost({
        reason: force ? '确认重新渲染该数字人的开场数字人视频（将覆盖当前缓存）。' : '重新触发该数字人的开场数字人视频渲染。',
        hookText: plan.est.text,
        seconds: plan.est.seconds,
        costPerSecond: plan.est.costPerSecond,
        costYuan: plan.est.costYuan,
      });
      if (!ok) return;
      await busy(ev.currentTarget, async () => {
        const res = await api(`/api/people/${encodeURIComponent(p.id)}/opening-render`, { force });
        if (res.config) state.config = res.config;
        const fresh = (state.config?.people || []).find(x => x.id === p.id);
        renderOpeningPreviewBox(fresh);
        scheduleOpeningPrebakePoll();
        notify('已开始在后台渲染开场数字人视频');
      });
    });
  };
  form._refreshOpeningPreview = renderOpeningPreviewBox;

  const rebuildOpeningSelect = (selectedId = '', customText = '') => {
    if (!openingHookSelect) return;
    const list = personOpeningHooksList();
    openingHookSelect.innerHTML = `<option value="">不使用片头钩子（跟随全局文本风格配置）</option>`
      + list.map(h => `<option value="${E(h.id)}" ${h.id === selectedId ? 'selected' : ''}>${E(h.text)}</option>`).join('')
      + (!selectedId && customText ? `<option value="__custom__" selected>${E(customText)}（当前自定义）</option>` : '');
    if (selectedId) openingHookSelect.value = selectedId;
    else if (customText) openingHookSelect.value = '__custom__';
    else openingHookSelect.value = '';
  };
  const rebuildClosingSelect = (selectedId = '') => {
    if (!closingHookSelect) return;
    const list = personClosingHooksList();
    closingHookSelect.innerHTML = `<option value="">不使用固定片尾钩子（由 AI 按文本风格生成）</option>`
      + list.map(h => `<option value="${E(h.id)}" ${h.id === selectedId ? 'selected' : ''}>${E(h.text)}</option>`).join('');
    closingHookSelect.value = selectedId || '';
  };

  openingAvatarToggle?.addEventListener('change', () => renderOpeningPreviewBox());
  openingHookSelect?.addEventListener('change', () => {
    const val = openingHookSelect.value;
    if (!val) {
      if (openingHookTextInput) openingHookTextInput.value = '';
    } else if (val !== '__custom__') {
      const found = personOpeningHooksList().find(x => x.id === val);
      if (openingHookTextInput) openingHookTextInput.value = found ? found.text : '';
    }
    renderOpeningPreviewBox();
  });
  form.querySelector('#btn-random-opening-hook')?.addEventListener('click', () => {
    const list = personOpeningHooksList();
    if (!list.length) return;
    const cur = openingHookSelect?.value;
    const pool = list.length > 1 ? list.filter(x => x.id !== cur) : list;
    const picked = pool[Math.floor(Math.random() * pool.length)];
    if (openingHookSelect) openingHookSelect.value = picked.id;
    if (openingHookTextInput) openingHookTextInput.value = picked.text;
    renderOpeningPreviewBox();
  });
  form.querySelector('#btn-clear-opening-hook')?.addEventListener('click', () => {
    if (openingHookSelect) openingHookSelect.value = '';
    if (openingHookTextInput) openingHookTextInput.value = '';
    renderOpeningPreviewBox();
  });
  form.querySelector('#btn-toggle-add-opening-hook')?.addEventListener('click', () => {
    if (!openingAddRow) return;
    openingAddRow.hidden = !openingAddRow.hidden;
    if (openingAddErr) openingAddErr.textContent = '';
    if (!openingAddRow.hidden) openingNewInput?.focus();
  });
  const saveNewOpeningHook = async () => {
    const val = (openingNewInput?.value || '').trim();
    if (openingAddErr) openingAddErr.textContent = '';
    if (!val) return;
    if (/[（()）]/.test(val)) { if (openingAddErr) openingAddErr.textContent = '片头钩子请不要包含括号'; return; }
    if (/\{\{?养老院\}\}?/.test(val)) { if (openingAddErr) openingAddErr.textContent = '数字人片头钩子用于跨养老院复用，请不要使用 {养老院}'; return; }
    const btn = form.querySelector('#btn-save-new-opening-hook');
    await busy(btn, async () => {
      try {
        const res = await api('/api/people/opening-hooks', { addText: val });
        if (res.config) state.config = res.config;
        const added = personOpeningHooksList().find(x => x.text === val) || personOpeningHooksList().slice(-1)[0];
        rebuildOpeningSelect(added?.id || '', added?.text || val);
        if (openingHookTextInput) openingHookTextInput.value = added?.text || val;
        if (openingNewInput) openingNewInput.value = '';
        if (openingAddRow) openingAddRow.hidden = true;
        renderOpeningPreviewBox();
        notify('已添加新片头钩子并选中');
      } catch (err) {
        if (openingAddErr) openingAddErr.textContent = err.message;
      }
    });
  };
  form.querySelector('#btn-save-new-opening-hook')?.addEventListener('click', saveNewOpeningHook);
  openingNewInput?.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); saveNewOpeningHook(); } });

  if (hookInput && hookCount) {
    const syncHookCount = () => {
      const val = hookInput.value.replace(/[\r\n]+/g, ' ').trim();
      hookCount.textContent = `${val.length} / 120 字`;
      if (/[（()）]/.test(val)) {
        hookInput.setCustomValidity('片尾钩子请不要包含括号，直接写实际要念出的最后一句话。');
      } else {
        hookInput.setCustomValidity('');
      }
      if (closingHookSelect) {
        const matched = personClosingHooksList().find(x => x.text === val);
        closingHookSelect.value = matched ? matched.id : '';
      }
    };
    hookInput.addEventListener('input', syncHookCount);
    closingHookSelect?.addEventListener('change', () => {
      const val = closingHookSelect.value;
      if (!val) {
        hookInput.value = '';
      } else {
        const found = personClosingHooksList().find(x => x.id === val);
        if (found) hookInput.value = found.text;
      }
      syncHookCount();
    });
    form.querySelector('#btn-random-closing-hook')?.addEventListener('click', () => {
      const list = personClosingHooksList();
      if (!list.length) return;
      const cur = closingHookSelect?.value;
      const pool = list.length > 1 ? list.filter(x => x.id !== cur) : list;
      const picked = pool[Math.floor(Math.random() * pool.length)];
      if (closingHookSelect) closingHookSelect.value = picked.id;
      hookInput.value = picked.text;
      syncHookCount();
    });
    form.querySelector('#btn-clear-closing-hook')?.addEventListener('click', () => {
      if (closingHookSelect) closingHookSelect.value = '';
      hookInput.value = '';
      syncHookCount();
    });
    form.querySelector('#btn-toggle-add-closing-hook')?.addEventListener('click', () => {
      if (!closingAddRow) return;
      closingAddRow.hidden = !closingAddRow.hidden;
      if (closingAddErr) closingAddErr.textContent = '';
      if (!closingAddRow.hidden) closingNewInput?.focus();
    });
    const saveNewClosingHook = async () => {
      const val = (closingNewInput?.value || '').trim();
      if (closingAddErr) closingAddErr.textContent = '';
      if (!val) return;
      if (/[（()）]/.test(val)) { if (closingAddErr) closingAddErr.textContent = '片尾钩子请不要包含括号'; return; }
      const btn = form.querySelector('#btn-save-new-closing-hook');
      await busy(btn, async () => {
        try {
          const res = await api('/api/people/closing-hooks', { addText: val });
          if (res.config) state.config = res.config;
          const added = personClosingHooksList().find(x => x.text === val) || personClosingHooksList().slice(-1)[0];
          rebuildClosingSelect(added?.id || '');
          hookInput.value = added?.text || val;
          if (closingNewInput) closingNewInput.value = '';
          if (closingAddRow) closingAddRow.hidden = true;
          syncHookCount();
          notify('已添加新片尾钩子并选中');
        } catch (err) {
          if (closingAddErr) closingAddErr.textContent = err.message;
        }
      });
    };
    form.querySelector('#btn-save-new-closing-hook')?.addEventListener('click', saveNewClosingHook);
    closingNewInput?.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); saveNewClosingHook(); } });
    syncHookCount();
  }
  ['name', 'speech_rate', 'voice_dialect', 'person_voice_provider', 'person_aliyun_model', 'person_volcengine_model'].forEach(fname => {
    form.elements[fname]?.addEventListener('input', () => renderOpeningPreviewBox());
    form.elements[fname]?.addEventListener('change', () => renderOpeningPreviewBox());
  });
  renderOpeningPreviewBox();
  window.mountPersonStyleSelectors?.(form);
  window.mountPersonPublishBindings?.(form, editing());
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('[type=submit]');
    if (button.disabled) return;
    const errorSlot = form.querySelector('#person-error');
    errorSlot.textContent = '';
    if (hookInput && /[（()）]/.test(hookInput.value)) {
      errorSlot.textContent = '片尾钩子请不要包含括号，直接写口播要念出的最后一句话。';
      hookInput.focus();
      return;
    }
    if (musicSelect && musicSelect.value && !(state.music?.tracks || []).some(t => !t.archived && t.id === musicSelect.value)) {
      errorSlot.textContent = '所选配乐已收起，请重新选择一首配乐，或改为跟随工作台默认配乐。';
      musicSelect.focus();
      return;
    }
    const pendingReclone = hasPendingNewRecording(form);
    const localRecloneFile = pendingReclone ? personVoiceFile(form) : null;
    let voiceSlotChoice = null;
    if (pendingReclone) {
      const target = personVoiceChoice(form);
      const person = editing();
      if (target.provider === 'volcengine' && (person?.voiceCloneMode || state.config.connection.cloneMode) !== 'postpaid') {
        voiceSlotChoice = await new Promise(resolve => {
          let settled = false;
          showVoiceSlots(button, {
            personId: person?.id,
            submit: async (slot, overwrite) => {
              settled = true;
              resolve({ slot, overwrite });
            },
          }).then(() => {
            const dlg = document.querySelector('dialog.management-dialog[open]');
            if (dlg) {
              dlg.addEventListener('close', () => { if (!settled) resolve(null); }, { once: true });
            } else if (!settled) {
              resolve(null);
            }
          });
        });
        if (!voiceSlotChoice) return;
      }
    }
    const renderPlan = evaluateOpeningRenderNeed();
    if (renderPlan.willRender) {
      const ok = await confirmOpeningRenderCost({
        reason: renderPlan.reason,
        hookText: renderPlan.est.text,
        seconds: renderPlan.est.seconds,
        costPerSecond: renderPlan.est.costPerSecond,
        costYuan: renderPlan.est.costYuan,
      });
      if (!ok) return;
    }
    try {
      await busy(button, async () => {
        const data = new FormData(form);
        data.set('voice_drafts', JSON.stringify([...draft.results.values()].map(result => result.id)));
        const openingEnabledVal = openingAvatarToggle ? openingAvatarToggle.checked : true;
        const openingHookIdVal = openingHookSelect && openingHookSelect.value !== '__custom__' ? openingHookSelect.value : '';
        const openingHookTextVal = openingHookTextInput ? openingHookTextInput.value : '';
        data.set('opening_avatar_enabled', openingEnabledVal ? 'true' : 'false');
        data.set('opening_hook_id', openingHookIdVal);
        data.set('opening_hook_text', openingHookTextVal);
        draft.saving = true;
        paintPersonVoice(form);
        let saveRes;
        if (data.has('id') && pendingReclone && localRecloneFile) {
          data.set('default', form.elements.default.checked ? 'on' : '');
          data.set('recording', localRecloneFile, localRecloneFile.name);
          if (voiceSlotChoice) {
            if (voiceSlotChoice.slot) data.set('voice_slot', voiceSlotChoice.slot);
            if (voiceSlotChoice.overwrite) data.set('voice_overwrite', 'true');
          }
          saveRes = await api('/api/people', undefined, { method: 'POST', body: data });
        } else if (data.has('id')) {
          saveRes = await api('/api/people', {
            ...Object.fromEntries(data),
            default: form.elements.default.checked,
            opening_avatar_enabled: openingEnabledVal,
            opening_hook_id: openingHookIdVal,
            opening_hook_text: openingHookTextVal,
          });
        } else {
          if (croppedNewPhotoFile) data.set('photo', croppedNewPhotoFile, croppedNewPhotoFile.name);
          saveRes = await api('/api/people', undefined, {method:'POST', body:data});
        }
        if (form.isConnected) closePersonEditor(true);
        await refresh(false, true);
        if (route === 'people') renderPeople();
        scheduleOpeningPrebakePoll();
        if (saveRes?.voiceRecloning) {
          notify(saveRes?.willPrebakeAfterClone
            ? '人物资料已保存，新录音正在后台复刻音色，完成后将自动渲染开场视频'
            : '人物资料已保存，新录音正在后台复刻音色');
        } else if (saveRes?.openingAsset?.enqueued) {
          notify('人物资料已保存，正在后台渲染默认开场视频');
        } else if (saveRes?.openingAsset?.reused) {
          notify('人物资料已保存，已直接复用此前缓存的开场数字人视频');
        } else {
          notify('人物资料已保存');
        }
      });
    } catch (error) {
      if (form.isConnected) errorSlot.textContent = error.message;
      else notify(error.message, true);
    } finally {
      draft.saving = false;
      if (form.isConnected) paintPersonVoice(form);
    }
  });
}
function renderWorks() {
  const filtered = state.tasks.filter(t => worksFilter === 'all' || (worksFilter === 'completed' ? ['completed','awaiting_acceptance','accepted'].includes(t.status) : !['completed','awaiting_acceptance','accepted'].includes(t.status)));
  main.innerHTML = `${heading('好故事，慢慢积累。','每一条制作记录和成品，都保存在你的本地工作空间。',`<a class="primary" href="#create">${icon('plus')} 新建制作</a>`)}<div class="filter-tabs" role="group" aria-label="筛选作品">${[['all','全部制作'],['completed','已完成'],['active','进行与待处理']].map(([id,label]) => `<button data-action="filter" data-filter="${id}" class="${worksFilter === id ? 'active' : ''}" aria-pressed="${worksFilter === id}">${label}</button>`).join('')}</div>${filtered.length ? taskRows(filtered) : `<div class="work-empty">${icon('clapper')}<h2>${worksFilter === 'completed' ? '第一条成片，值得期待。' : '还没有制作记录'}</h2><p>选择机构素材、写下想法，Agent 会逐步完成视频。</p><a href="#create" class="primary">开始制作 ${icon('arrow-right')}</a></div>`}${state.tasks.some(t => ['completed','awaiting_acceptance','accepted'].includes(t.status)) ? `<div class="section-heading"><h2>已完成作品</h2></div><div class="works-grid">${state.tasks.filter(t => ['completed','awaiting_acceptance','accepted'].includes(t.status)).flatMap(t => t.results.map(r => `<article class="work-card"><div class="work-art">${(r.coverThumb || r.cover) ? `<img src="${E(r.coverThumb || r.cover)}" alt="${E(r.title)}封面" loading="lazy">` : ''}<div class="work-overlay"><button class="play-button" data-action="preview" data-id="${t.id}" data-index="${r.index}" aria-label="播放${E(r.title)}">${icon('play')}</button></div></div><h2>${E(r.title)}</h2><p>${E(t.personName)} · ${new Date(t.created * 1000).toLocaleDateString('zh-CN')}</p><div class="work-actions"><a href="${E(r.package)}" class="primary" download>${icon('download')} 发布包</a><a href="#task/${t.id}" class="secondary">制作详情</a></div></article>`)).join('')}</div>` : ''}`;
}
function renderTask() {
  const t = state.tasks.find(t => t.id === selectedTask);
  if (!t) {main.innerHTML = '<div class="work-empty"><h2>没有找到这条制作记录</h2><a href="#works" class="secondary">返回作品</a></div>';return;}
  const running = ['queued','running','stopping'].includes(t.status);
  main.innerHTML = `<a href="#works" class="back-link">${icon('arrow-right')} 返回我的作品</a><div class="detail-top"><div><h1>${E(t.title)}</h1><p>${E(t.personName)} · ${t.count} 条视频 · ${new Date(t.created * 1000).toLocaleString('zh-CN')}</p></div><div>${badge(statusLabels[t.status],statusClass(t.status))} <button class="secondary" data-action="open-folder" data-id="${t.id}">${icon('folder')} 打开文件夹</button></div></div><div id="task-stages">${stages(t.phase,running)}</div><div id="task-controls" class="task-controls-bar">${taskControls(t)}</div>`;
}
function taskCurrent(t) {return `<div class="current-step"><span>${icon(['completed','awaiting_acceptance','accepted'].includes(t.status) ? 'check' : 'clapper')}</span><div><h2>${['completed','awaiting_acceptance','accepted'].includes(t.status) ? '制作完成，故事准备好了。' : t.status === 'draft' ? '要求已保存，准备开始。' : E(state.config.phases[Math.min(t.phase,5)])}</h2><p>${E(t.message)}</p></div></div>`;}
function taskControls(t) {
  if (t.status === 'stopping') return '<p class="inline-note">已请求停止，等待当前阶段结束。已有文件和云端任务 ID 会保留。</p>';
  if (['running','queued'].includes(t.status)) return `<button class="danger-button" data-action="cancel-task" data-id="${t.id}">${icon('stop')} 请求停止制作</button><p class="form-help">已提交的云端任务会保留，恢复时先查询已有结果。</p>`;
  if (!['completed','awaiting_acceptance','accepted'].includes(t.status)) {
    const local = state.config.agent.mode === 'local';
    return state.config.agent.state === 'connected' ? `<button class="primary" data-action="start-task" data-id="${t.id}">${icon(t.status === 'draft' ? 'spark' : 'retry')}${t.status === 'draft' ? '开始制作' : '从已有阶段继续'}</button>` : `<p class="inline-note">任务已保存在本地。${local ? '配置模型后即可继续。' : '连接 Codex 后即可继续。'}</p><a href="#settings" class="primary">${local ? '配置模型' : '连接 Codex'} ${icon('arrow-right')}</a>`;
  }
  return '';
}
function productionEventMessage(message) {
  const legacy = message.match(/^(.*?：)?voice 阶段暂停：[\s\S]*MiniMax 拒绝了请求（代码 1008）。/);
  return legacy ? (legacy[1] || '') + 'MiniMax 配音余额不足。充值后可继续配音。' : message;
}
function eventLog(t) {return t.events.length ? t.events.slice().reverse().map(e => `<div class="event ${E(e.kind)}"><time>${new Date(e.time * 1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'})}</time><p>${E(productionEventMessage(e.message))}</p></div>`).join('') : '<p class="subtle">开始后，素材整理、写稿和制作进度会出现在这里。</p>';}
function refreshEventLog(log, task) {
  const {scrollTop, scrollHeight} = log;
  log.innerHTML = eventLog(task);
  log.scrollTop = scrollTop <= 2 ? 0 : Math.max(0, scrollTop + log.scrollHeight - scrollHeight);
}
function renderOnboarding() {
  const local = state.config.agent.mode === 'local';
  const steps = [
    {done:hasServices() && (!local || state.config.agent.canDispatch), name:'配置制作服务',
      text:local ? '填写模型 API Key，再配置语音和数字人服务。' : '在设置中准备语音 API Key 和数字人 AK / SK。',
      link:'settings', button:'配置服务'},
    {done:hasPerson(), name:'添加你的数字人', text:'准备人物照片，填好社媒署名，绑定已有音色或提供声音样本。',
      link:'people', button:'配置数字人'},
    {done:state.tasks.length > 0, name:'选好素材，制作第一条视频',
      text:'先在机构资料库添加实拍与介绍，再选择人物、数量和口播写法。', link:'create', button:'开始制作'},
  ];
  main.innerHTML = `<div class="onboarding-intro"><h1>欢迎，先把工作台准备好。</h1><p>准备好制作服务、数字人和机构素材，就可以提交第一条视频。</p></div><div class="onboarding-list">${steps.map((s,i)=>`<div class="onboard-step"><span class="step-number">${s.done ? icon('check') : i+1}</span><div class="step-content"><h2>${s.name} ${s.done ? badge('已准备') : ''}</h2><p>${s.text}</p></div><a href="#${s.link}" class="secondary">${s.button} ${icon('arrow-right')}</a></div>`).join('')}</div><div class="onboarding-bottom"><a href="#create" class="primary">进入制作工作台 ${icon('arrow-right')}</a><p>可以先看看界面，准备过程中随时回来继续。</p></div>`;
}
function previewReviewNotices(result) {
  const notices = result?.reviewNotices || [];
  if (!notices.length) return '';
  const names = {content:'口播文案', duration:'时长提醒', voice:'配音核对', captions:'字幕排版', shots:'画面分镜', cover:'封面', provider:'数字人原片', layout:'排版', contrast:'对比度', final:'成片'};
  return `<details class="panel preview-review-notices"><summary>制作复核提醒（${notices.length}）</summary><ul>${notices.map(({stage,text})=>`<li><strong>${E(names[stage] || '画面')}</strong> ${E(text)}</li>`).join('')}</ul></details>`;
}
function renderPreview() {
  const hash = location.hash.slice(1).split('/');
  const task = state.tasks.find(t=>t.id===hash[1]);
  const result = task?.results.find(r=>r.index===Number(hash[2]||0));
  const reference = hash[1] === 'reference';
  const video = reference ? '/media/reference/preview' : (result?.videoPreview || result?.video);
  if (!video) {main.innerHTML = '<div class="work-empty"><h2>视频还没有完成</h2><a href="#works" class="secondary">返回我的作品</a></div>';return;}
  main.innerHTML = `<a class="back-link" href="${reference ? '#create' : '#task/'+E(task.id)}">${icon('arrow-right')} 返回${reference ? '制作工作台' : '制作详情'}</a>${heading(reference ? '已认可的项目样片' : E(result.title),reference ? '真实已交付作品 · 仅作效果参考' : '本次制作完成的成片',result?.package ? `<a class="primary" href="${E(result.package)}" download>${icon('download')} 下载发布包</a>` : '')}<div class="video-view"><video controls playsinline preload="metadata" poster="${E(reference ? state.reference.cover : (result.coverThumb || result.cover))}" src="${E(video)}"></video></div>`;
  main.querySelector('.video-view').insertAdjacentHTML('beforebegin', previewReviewNotices(result));
}
function render() {
  if(!state)return;
  const parts = (location.hash.slice(1) || 'create').split('/');route = parts[0];selectedTask = parts[1];
  if(!labels[route])route='create';
  updateChrome();
  ({create:renderCreate,settings:renderSettings,people:renderPeople,works:renderWorks,onboarding:renderOnboarding,task:renderTask,preview:renderPreview}[route])();
}
async function busy(button, fn) {if (button.disabled)return;button.disabled=true;button.setAttribute('aria-busy','true');try{await fn();}finally{if(button.isConnected){button.disabled=false;button.removeAttribute('aria-busy');}}}
async function scan(folder) {const result = await api('/api/scan',{folder});scanResult=result;createDraft.source=result.folder;saveDraft();renderCreate();notify(`已读取 ${result.counts.video} 段视频、${result.counts.image} 张照片和 ${result.counts.text} 份介绍`);}
async function pickFolder(button) {
  await busy(button, async () => {try {const r=await api('/api/pick-folder',{});if(!r.cancelled)await scan(r.folder);}catch(err){notify(err.message,true);}});
}
const allowedFile = /\.(mp4|mov|m4v|mkv|avi|webm|jpg|jpeg|png|webp|heic|heif|txt|md|docx|pdf|wav|mp3|m4a|aac|flac|ogg)$/i;
async function importFolder(files) {
  const filtered = [...files].filter(f=>allowedFile.test(f.name)&&!(f.webkitRelativePath||f.name).split('/').some(p=>p.startsWith('.')));
  if(!filtered.length){notify('没有可导入的视频、照片、文字或声音文件',true);return;}
  const group=crypto.randomUUID().replaceAll('-','').slice(0,12);
  let folder;
  try {
    for(let i=0;i<filtered.length;i++){
      const f=filtered[i];notify(`正在导入 ${i+1} / ${filtered.length}：${f.name}`);
      const response=await fetch(`/api/upload?group=${group}&name=${encodeURIComponent(f.webkitRelativePath||f.name)}`,{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f});
      const result=await response.json();if(!response.ok)throw new Error(result.error);folder=result.folder;
    }
    await scan(folder);
  }catch(err){notify('导入未完成：'+err.message,true);}
  $('#folder-upload').value='';
}
document.addEventListener('click', async e=>{
  const button=e.target.closest('[data-action]');if(!button)return;
  const action=button.dataset.action;
  try {
    if(action==='exit-workbench')await busy(button, exitWorkbench);
    if(action==='onboarding')setRoute('onboarding');
    if(action==='agent-settings')setRoute('settings');
    if(action==='focus-source'){if(route!=='create')setRoute('create');else $('#source-drop')?.focus();}
    if(action==='pick-source')await pickFolder(button);
    if(action==='scan-source')await busy(button,()=>scan($('#create-form').elements.source.value));
    if(action==='import-source'){uploadTarget='source';$('#folder-upload').click();}
    if(action==='reveal'){await toggleCredentialVisibility(button);}
    if(action==='check-agent'){await api('/api/check-agent',{});await refresh(false);if($('#agent-config-status'))$('#agent-config-status').innerHTML=agentStatusBlock();updateChrome();notify(state.config.agent.canDispatch?'接单通道已有回传':'恢复连接请求已保存。请在 Codex 中接入本地接单通道。');}
    if(action==='copy-agent'){await navigator.clipboard.writeText(state.config.agent.instruction);notify('已复制，在 Agent 中粘贴并发送即可');}
    if(action==='preview')setRoute('preview/'+(button.dataset.reference?'reference':button.dataset.id+'/'+button.dataset.index));
    if(action==='add-person'){openPersonEditor(null,button);}
    if(action==='manage-person-hooks'){openPersonHooksManagerModal('opening');}
    if(action==='edit-person'){openPersonEditor(button.dataset.id,button);}
    if(action==='close-editor'){closePersonEditor(true);}
    if(action==='pick-voice-sample')$('#person-voice-file')?.click();
    if(action==='generate-voice-sample')await busy(button,async()=>{
      const ident=button.dataset.id, provider=button.dataset.provider;
      const result=await api(`/api/people/${encodeURIComponent(ident)}/voice-sample-from-bound`,{provider});
      applyVoiceTrainingUpdate(ident,result);
      await refresh(true,true);
      notify('已用当前音色生成参考录音，现在可以直接点击「复刻」');
    });
    if(action==='view-voice-slots')await showVoiceSlots(button);
    if(action==='start-voice-training'&&!button.disabled)await startPersonVoice(button);
    if(action==='filter'){worksFilter=button.dataset.filter;renderWorks();}
    if(action==='start-task')await busy(button,async()=>{await api(`/api/tasks/${button.dataset.id}/start`,{});await refresh(false);renderTask();});
    if(action==='cancel-task')await busy(button,async()=>{await api(`/api/tasks/${button.dataset.id}/cancel`,{});await refresh(false);renderTask();notify('停止请求已提交，已有制作文件会保留');});
    if(action==='open-folder')await busy(button,async()=>{await api('/api/open-folder',{id:button.dataset.id});notify('已打开本地作品文件夹');});
  }catch(err){notify(err.message,true);}
});
$('#folder-upload').addEventListener('change',e=>importFolder(e.target.files));
window.addEventListener('hashchange',()=>{closePersonEditor(false);clearVoicePreview();render();window.scrollTo({top:0});});
async function refresh(paint=true) {
  const old=state;state=await api('/api/state');
  if(!paint)return;
  if(!old){render();return;}
  updateChrome();
  if(route==='create'){$('#recent-tasks').innerHTML=taskRows(state.tasks.slice(0,3));}
  if(route==='settings'&&$('#agent-config-status')&&JSON.stringify(old.config.agent)!==JSON.stringify(state.config.agent)){$('#agent-config-status').innerHTML=agentStatusBlock();}
  if(route==='works'&&JSON.stringify(old.tasks)!==JSON.stringify(state.tasks))renderWorks();
  if(route==='task'){
    const t=state.tasks.find(t=>t.id===selectedTask),prev=old.tasks.find(t=>t.id===selectedTask);
    if(!t)return;
    if(t.status!==prev?.status || JSON.stringify(t.results)!==JSON.stringify(prev?.results)){renderTask();return;}
    if(t.updated!==prev?.updated){const cur=$('#task-current');if(cur)cur.innerHTML=taskCurrent(t);const st=$('#task-stages');if(st)st.innerHTML=stages(t.phase,['running','queued'].includes(t.status));const log=$('#event-log');if(log)refreshEventLog(log,t);}
  }
}
async function init() {
  hydrateIcons();
  try {
    await refresh(false);
    createDraft=state.draft || {};
    if(!location.hash && !state.config.people.length && !state.config.onboarded)location.hash='onboarding';
    render();
    if(createDraft.source && route==='create') {try {scanResult=await api('/api/scan',{folder:createDraft.source});if($('#source-info'))$('#source-info').innerHTML=sourceInfo();}catch{}}
  }catch(err){main.innerHTML=`<div class="loading-error"><h2>暂时没有连上本地服务</h2><p>${E(err.message)}</p><button class="secondary" data-action="reload">重新连接</button></div>`;main.querySelector('button').onclick=()=>location.reload();}
  setInterval(async()=>{if(document.hidden || workbenchExited || !window.currentUser)return;try{await refresh();}catch{if(workbenchExited || !window.currentUser)return; $('#agent-status').textContent='本地服务连接中断';$('#agent-dot').className='status-dot error';}},3500);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden && !workbenchExited && window.currentUser)refresh().catch(()=>{});});
}
// The library extension starts the app after registering all screens.
