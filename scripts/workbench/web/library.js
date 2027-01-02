'use strict';
Object.assign(labels, {library:'机构资料库', institution:'机构资料', 'institution-new':'新增机构', asset:'素材预览', tasks:'制作任务', create:'新建制作', works:'成品库', people:'数字人', settings:'设置'});
const institutionCache = new Map();
let institutionId, libraryQuery = '', assetQuery = '', assetKind = 'all', taskQuery = '', taskFilter = 'all', taskInstitution = '', workInstitution = '';
let newInstitution = {}, importing = null, refreshing = null;
const dateText = t => t ? new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(t*1000) : '—';
const bytesText = n => n >= 1024**2 ? (n/1024**2).toFixed(1)+' MB' : Math.max(1,Math.round(n/1024))+' KB';
const findInstitution = id => state.institutions.find(x=>x.id===id);
function emptyState(title,text,action='') {return `<div class="work-empty">${icon('folder')}<h2>${title}</h2><p>${text}</p>${action}</div>`;}
function libraryCounts(item) {return `<span>${icon('video')}${item.counts.video} 段视频</span><span>${icon('image')}${item.counts.image} 张照片</span><span>${icon('text')}${item.counts.text} 份文档</span>`;}
function mediaPicture(src,alt,cls='',focusY=null) {const pos=(focusY!==null&&focusY!==undefined&&Number.isFinite(Number(focusY))&&Number(focusY)!==50)?` style="object-position:50% ${Math.max(0,Math.min(100,Math.round(Number(focusY))))}%"`:'';return src ? `<img class="${cls}" src="${E(src)}" alt="${E(alt)}" loading="lazy" decoding="async"${pos}>` : `<span class="image-fallback">${icon('folder')}<span>等待添加实拍素材</span></span>`;}
function importStatus() {return importing ? `<div class="import-status" role="status">${icon('folder')}<div><strong>正在保存素材 ${importing.index} / ${importing.total}</strong><p>${E(importing.name)} · 请保持当前页面打开</p></div></div>` : '';}
function libraryCards() {
  const tokens=libraryQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const items=state.institutions.filter(x=>{if(!tokens.length)return true;const hay=((x.name||'')+' '+(x.address||'')).toLowerCase();return tokens.every(tok=>hay.includes(tok));});
  if(!items.length)return emptyState(tokens.length?'没有找到这家机构':'先为一家养老院，建立资料档案。',tokens.length?'试试更短的名称或地址。':'机构介绍、实拍视频和照片集中保存。以后补充资料、开始制作，都从这里出发。',tokens.length?'':`<a href="#institution-new" class="primary">${icon('plus')} 新增机构</a>`);
  return `<div class="library-grid">${items.map(x=>`<article class="institution-card"><a class="institution-photo" href="#institution/${x.id}" aria-label="打开${E(x.name)}的资料">${mediaPicture(x.thumbnail,x.name+'的实拍素材','',x.thumbnailFocusY)}${x.counts.video?`<span class="photo-caption">${icon('video')} ${x.counts.video} 段实拍</span>`:''}</a><div class="institution-card-body"><h2><a href="#institution/${x.id}">${E(x.name)}</a></h2><p class="institution-address">${E(x.address||'位置待补充')}</p><div class="material-counts">${libraryCounts(x)}</div><div class="institution-card-footer"><span>更新于 ${dateText(x.updated)}</span><a href="#institution/${x.id}/results" class="text-button">${x.completedCount+(x.reference?1:0)} 条成品 ${icon('chevron-right')}</a></div><div class="institution-actions"><a class="secondary" href="#institution/${x.id}">管理资料</a><a class="primary" href="#create/${x.id}">${icon('plus')} 为这家制作</a></div></div></article>`).join('')}</div>`;
}
function renderLibrary() {
  const storageHint = (window.deployMode || state?.config?.deployMode) === 'server' ? '团队云端共享资料库' : '资料保存在本地';
  main.innerHTML=`${heading('机构资料库','把每家养老院的资料积累下来，下一条视频从这里开始。',`<a href="#institution-new" class="primary">${icon('plus')} 新增机构</a>`)}<div class="page-tools"><label class="search-field">${icon('folder')}<input id="library-search" type="search" aria-label="搜索机构名称或位置" placeholder="搜索机构名称或位置" value="${E(libraryQuery)}"></label><span class="subtle">${state.institutions.length} 家机构 · ${storageHint}</span></div>${importStatus()}<div id="library-cards">${libraryCards()}</div>`;
  $('#library-search').oninput=e=>{libraryQuery=e.target.value;$('#library-cards').innerHTML=libraryCards();};
}
async function getInstitution(id,force=false) {
  if(!force&&institutionCache.has(id)&&institutionCache.get(id).revision===findInstitution(id)?.revision)return institutionCache.get(id);
  const value=await api('/api/library/'+id);institutionCache.set(id,value);return value;
}
function renderInstitution() {
  const parts=location.hash.slice(1).split('/');institutionId=parts[1];
  const cached=institutionCache.get(institutionId);
  if(cached&&cached.revision===findInstitution(institutionId)?.revision){paintInstitution(cached,parts[2]||'materials');return;}
  main.innerHTML='<div class="initial-state"><div class="skeleton-line"></div><div class="skeleton-block"></div><p>正在读取机构资料…</p></div>';
  const requested=institutionId;
  getInstitution(requested).then(x=>{if(route==='institution'&&institutionId===requested)paintInstitution(x,location.hash.split('/')[2]||'materials');}).catch(err=>{if(route==='institution')main.innerHTML=emptyState('没有读到机构资料',E(err.message),'<a href="#library" class="secondary">返回资料库</a>');});
}
function paintInstitution(x,tabName) {
  const active=['materials','profile','results','history'].includes(tabName)?tabName:'materials';
  main.innerHTML=`<a class="back-link" href="#library">${icon('arrow-right')} 返回机构资料库</a><div class="institution-header"><div class="institution-avatar">${mediaPicture(x.thumbnail,'机构实拍','',x.thumbnailFocusY)}</div><div class="institution-title"><h1>${E(x.name)}</h1><p>${E(x.address||'可以在机构介绍中补充位置')}</p><div class="institution-meta">资料第 ${x.revision} 版<span>·</span>更新于 ${dateText(x.updated)}</div></div><a class="primary" href="#create/${x.id}">${icon('plus')} 为这家机构制作</a></div><nav class="content-tabs" aria-label="机构资料分类">${[['materials','素材文件',x.fileCount],['profile','机构介绍',''],['results','关联成品',x.completedCount+(x.reference?1:0)],['history','更新记录','']].map(([id,name,n])=>`<a href="#institution/${x.id}/${id}" ${active===id?'aria-current="page"':''}>${name}${n!==''?`<span>${n}</span>`:''}</a>`).join('')}</nav>${importStatus()}<div id="institution-content">${active==='materials'?materialSection(x):active==='profile'?profileSection(x):active==='results'?institutionResults(x):historySection(x)}</div>`;
  if(active==='materials')bindMaterialFilters(x);
  if(active==='profile')bindProfile(x);
}
function materialSection(x) {
  return `<div class="materials-toolbar"><div><h2>可用于新制作的资料</h2><p>${x.enabledCount} 个已选素材。取消勾选后只影响新任务，原文件和已有作品保留。</p></div><div class="toolbar-actions"><button class="secondary" data-action="sync-materials" data-id="${x.id}">${icon('retry')} 同步原文件夹</button><button class="primary" data-action="add-files" data-id="${x.id}">${icon('plus')} 添加素材</button><button class="secondary" data-action="add-folder" data-id="${x.id}">${icon('folder')} 添加文件夹</button></div></div><div class="file-filter"><div class="filter-tabs" role="group" aria-label="筛选素材类型">${[['all','全部'],['video','视频'],['image','照片'],['text','文档']].map(([kind,label])=>`<button data-action="asset-filter" data-kind="${kind}" class="${assetKind===kind?'active':''}" aria-pressed="${assetKind===kind}">${label}</button>`).join('')}</div><label class="search-field compact-search"><input id="asset-search" type="search" aria-label="搜索素材文件名" placeholder="搜索文件名" value="${E(assetQuery)}"></label></div><div id="material-files">${assetCards(x)}</div><p class="form-help material-footnote">支持视频、照片、TXT、Word 和 PDF。同名文件内容有变化时会保留新版本，重复导入不会增加相同文件。</p>`;
}
function assetCards(x) {
  const tokens=assetQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const assets=x.assets.filter(a=>(assetKind==='all'||a.kind===assetKind)&&(!tokens.length||tokens.every(tok=>(a.name||'').toLowerCase().includes(tok))));
  if(!assets.length)return emptyState(x.assets.length?'没有符合条件的素材':'这里还没有素材',x.assets.length?'换个文件名或素材类型再试。':'添加这家机构的实拍视频、照片和介绍文档。',x.assets.length?'':`<button class="primary" data-action="add-files" data-id="${x.id}">${icon('plus')} 添加素材</button>`);
  return `<div class="asset-grid">${assets.map(a=>`<article class="asset-card ${a.enabled?'':'excluded'}"><a class="asset-photo" href="#asset/${x.id}/${a.id}" aria-label="预览${E(a.name)}">${a.kind==='text'?`<span class="document-thumbnail">${icon('text')}<strong>${E(a.name.split('.').pop().toUpperCase())}</strong><span>机构介绍文档</span></span>`:mediaPicture(a.thumbnail,a.name)}${a.kind==='video'?`<span class="asset-play">${icon('play')}</span>`:''}</a><div class="asset-card-body"><a class="asset-name" title="${E(a.name)}" href="#asset/${x.id}/${a.id}">${E(a.name)}</a><p>${bytesText(a.bytes)}<span>·</span>${a.version>1?'第 '+a.version+' 版':'原始版本'}</p><label class="asset-choice"><input type="checkbox" data-asset-id="${a.id}" data-institution-id="${x.id}" ${a.enabled?'checked':''}>${a.enabled?'用于新制作':'暂不用于新制作'}</label>${a.kind!=='text'?`<button class="asset-cover-button" data-action="set-institution-cover" data-institution="${x.id}" data-id="${a.id}">${x.coverAsset===a.id?'当前机构封面':'设为机构封面'}</button>`:''}</div></article>`).join('')}</div>`;
}
function bindMaterialFilters(x) {const search=$('#asset-search');if(search)search.oninput=e=>{assetQuery=e.target.value;$('#material-files').innerHTML=assetCards(institutionCache.get(x.id));};}
function profileSection(x) {return `<div class="profile-layout"><form class="panel" id="institution-profile"><h2>机构介绍</h2><p class="subtle">保存后供之后的新任务使用，已开始的任务保留原资料。</p><div class="form-group"><label class="field-label" for="institution-name">养老院名称</label><input class="input" id="institution-name" name="name" required maxlength="120" value="${E(x.name)}"></div><div class="form-group"><label class="field-label" for="institution-address">机构位置<span class="optional">可选</span></label><input class="input" id="institution-address" name="address" value="${E(x.address)}" placeholder="所在城市、区县或详细地址"></div><div class="imported-documents">${x.assets.filter(a=>a.kind==='text').length?'<h3>已导入的介绍文档</h3>':''}${x.assets.filter(a=>a.kind==='text').map(a=>`<div><a href="#asset/${x.id}/${a.id}">${icon('text')}${E(a.name)}</a><button class="text-button" type="button" data-action="use-document" data-id="${a.id}" data-institution="${x.id}">插入下方介绍</button></div>`).join('')}</div><div class="form-group"><label class="field-label" for="institution-description">真实机构介绍<span class="optional">可与上传文档搭配使用</span></label><textarea name="description" id="institution-description" rows="11" placeholder="填写服务、设施、居住环境、餐饮和活动等已确认的信息。">${E(x.description)}</textarea><p class="form-help">这里的介绍会与已选文档一起用于制作。文档过期时，可在素材文件中取消“用于新制作”。</p></div><div id="profile-error" class="inline-error" role="alert"></div><button class="primary" type="submit">${icon('save')} 保存机构资料</button></form><aside class="profile-aside"><h3>资料会越积越完整</h3><p>每次探访后补一组照片，发现介绍过期时更新文字。新任务始终从最新资料开始。</p><h3>已有作品有据可查</h3><p>任务会记录使用的资料版本和素材清单。这里的更新不会悄悄改变已有成片。</p></aside></div>`;}
function bindProfile(x) {const f=$('#institution-profile');f.onsubmit=async e=>{e.preventDefault();await busy(f.querySelector('button[type=submit]'),async()=>{try{const result=await api('/api/library/'+x.id,Object.fromEntries(new FormData(f)));institutionCache.set(x.id,result);await refresh(false);paintInstitution(result,'profile');notify('机构资料已保存，新任务将使用这次更新');}catch(err){$('#profile-error').textContent=err.message;}});};}
function historySection(x) {return `<section class="panel history-panel"><h2>资料更新记录</h2><p class="subtle">保留每次资料变化，制作任务记录它使用的版本。</p><ol class="history-list">${[...x.history].reverse().map(h=>`<li><span class="history-dot"></span><div><strong>${E(h.message)}</strong><p>资料第 ${h.revision} 版 · ${dateText(h.time)}</p></div></li>`).join('')}</ol></section>`;}
function referenceCard(x) {
  const meta = {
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
  };
  const inlineTrigger = workPlayerTriggerAttrs(meta, 'play-work-inline');
  const modalTrigger = workPlayerTriggerAttrs(meta, 'play-work');
  return `<article class="work-card"><div class="work-art"><button type="button" class="work-art-trigger" ${inlineTrigger} aria-label="播放${E(x.name)}已认可样片"><img src="${E(state.reference.cover)}" alt="已认可样片的实际画面" loading="lazy"><span class="play-button">${icon('play')}</span></button></div><div class="work-card-heading"><h2><button type="button" class="work-title-trigger" ${modalTrigger}>已认可的项目样片</button></h2>${badge('历史交付','neutral')}</div><p>${E(x.name)} · ${state.reference.duration||''} 秒</p><div class="work-card-actions">${editActions('reference',0)}<a href="/media/reference/video?download=1" class="primary" download>${icon('download')} 下载视频</a></div></article>`;
}
function productCardVisible(result) {return Boolean(result.video || result.deletionPending);}
function completedCards(tasks) {
  return tasks.flatMap(t=>t.results.filter(productCardVisible).map(r=>{
    const meta = {
      taskId: t.id,
      index: r.index,
      version: r.currentVersion || 'original',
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
    const artwork = r.deletionPending ? `<div class="work-art">${icon('video')}</div>` : `<div class="work-art"><button type="button" class="work-art-trigger" ${inlineTrigger} aria-label="播放${E(r.title)}">${coverDisplay?`<img src="${E(coverDisplay)}" alt="${E(r.title)}封面" loading="lazy">`:icon('video')}<span class="play-button">${icon('play')}</span></button></div>`;
    const actions = r.deletionPending ? '' : `${editActions(t.id,r.index)}<a href="${E(r.package)}" class="primary" download>${icon('download')} 下载发布包</a>`;
    return `<article class="work-card">${artwork}<h2>${r.deletionPending ? E(r.title) : `<button type="button" class="work-title-trigger" ${modalTrigger}>${E(r.title)}</button>`}</h2><p>${E(t.institutionName||'未关联机构')} · ${E(r.personName||t.personName)} · ${r.deletionPending?'删除待完成':dateText(t.updated)}</p><div class="work-card-actions">${actions}${deleteProductButton(t,r)}</div></article>`;
  })).join('');
}
function institutionResults(x) {const complete=x.tasks.filter(t=>!(state.archives||[]).some(a=>a.id===t.id)&&t.results.some(productCardVisible)),archives=archivedCards(x.id);return `<div class="section-heading results-heading"><div><h2>这家机构的成品</h2><p class="subtle">每次新交付，都会自动归到这里。</p></div><a href="#create/${x.id}" class="primary">${icon('plus')} 再制作一条</a></div>${complete.length||x.reference||archives?`<div class="works-grid">${completedCards(complete)}${x.reference?referenceCard(x):''}${archives}</div>`:emptyState('这家机构的第一条成片，等待开始。','创建制作任务后，可以在任务管理查看进度；完成的作品会自动显示在这里。',`<a href="#create/${x.id}" class="primary">开始制作 ${icon('arrow-right')}</a>`)}${x.tasks.some(t=>!['completed','awaiting_acceptance','accepted'].includes(t.status))?`<div class="section-heading"><h2>尚未完成的制作</h2><a class="text-button" href="#tasks/${x.id}">管理任务 ${icon('arrow-right')}</a></div>${taskRows(x.tasks.filter(t=>!['completed','awaiting_acceptance','accepted'].includes(t.status)))}`:''}`;}
function syncNewInstitutionForm() {
  const f = $('#new-institution-form');
  if (!f) return;
  newInstitution = { ...newInstitution, ...Object.fromEntries(new FormData(f)) };
}
function localNewInstitutionBlock() {
  const isServer = (window.deployMode || state?.config?.deployMode) === 'server';
  const isUploading = Boolean(importing && uploadTarget === 'institution-new');
  const hasFolder = Boolean(newInstitution.folder) && !isUploading;
  const action = isServer ? 'upload-institution-folder' : 'new-institution-folder';
  const iconName = isServer ? 'upload' : 'folder';
  const meta = newInstitution.localMeta || {};

  if (isUploading) {
    const pct = Math.max(4, Math.round((importing.index / Math.max(1, importing.total)) * 100));
    return `
      <div class="import-source-item local-source-wrap">
        <button type="button" class="source-select import-source-card is-busy" data-action="${action}" disabled>
          <span class="source-icon">${icon(iconName)}</span>
          <span class="source-content">
            <span class="source-title-row">
              <strong>正在上传本地素材</strong>
              <span class="badge warn">${importing.index} / ${importing.total}</span>
            </span>
            <small>正在保存：${E(importing.name)} · 请保持当前页面打开</small>
            <span class="import-source-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><span style="width:${pct}%"></span></span>
          </span>
        </button>
      </div>
    `;
  }

  const displayName = meta.name || (newInstitution.folder ? newInstitution.folder.split('/').filter(Boolean).pop() : '');
  const titleText = hasFolder
    ? `已选本地文件夹：${displayName || '本地素材'}`
    : '从本地电脑导入文件夹';
  const badgeHtml = hasFolder
    ? `<span class="badge">${meta.count ? `已上传 ${meta.count} 个文件` : '已选择'}</span>`
    : '';
  const subText = hasFolder
    ? (meta.mode === 'upload'
      ? `共 ${meta.count || 0} 个素材${meta.bytes ? '（' + bytesText(meta.bytes) + '）' : ''}，建档后自动归档入库 · 点击可重新上传`
      : '建档后自动导入并建立同步关联 · 点击可更换文件夹')
    : (isServer
      ? '选择电脑中的机构文件夹上传，支持视频、照片与介绍文档'
      : '选择本机机构素材文件夹，视频、照片和介绍文档会保存到这家机构名下');
  const metaDesc = meta.mode === 'upload'
    ? `已暂存 ${meta.count || 0} 个本地素材文件，提交建档后自动归档`
    : `已关联路径：${meta.path || newInstitution.folder}`;

  return `
    <div class="import-source-item local-source-wrap">
      <button type="button" class="source-select import-source-card ${hasFolder ? 'is-selected' : ''}" data-action="${action}">
        <span class="source-icon">${icon(iconName)}</span>
        <span class="source-content">
          <span class="source-title-row">
            <strong>${E(titleText)}</strong>
            ${badgeHtml}
          </span>
          <small>${E(subText)}</small>
        </span>
        ${icon(hasFolder ? 'check' : 'plus')}
      </button>
      ${hasFolder ? `
        <div class="import-source-meta">
          <span class="import-source-meta-text" title="${E(metaDesc)}">${E(metaDesc)}</span>
          <button type="button" class="text-button" data-action="clear-new-institution-folder">清除本地选择</button>
        </div>
      ` : ''}
    </div>
  `;
}
function renderInstitutionNew() {
  main.innerHTML=`<a class="back-link" href="#library">${icon('arrow-right')} 返回机构资料库</a>${heading('新增机构','先建立档案，再逐步添加介绍和实拍素材。')}<div class="profile-layout"><form id="new-institution-form" class="panel"><div class="form-group"><label class="field-label" for="new-institution-name">养老院名称</label><input id="new-institution-name" class="input" name="name" value="${E(newInstitution.name)}" placeholder="填写完整机构名称" required maxlength="120"></div><div class="form-group"><label class="field-label" for="new-institution-address">机构位置<span class="optional">可选</span></label><input id="new-institution-address" class="input" name="address" value="${E(newInstitution.address)}" placeholder="例如：重庆 · 渝北区"></div><div class="form-group" id="new-institution-sources-group"><label class="field-label">实拍素材与介绍文档<span class="optional">可选 · 支持同时从网盘与本地导入，也可建档后再补</span></label><div class="import-sources-stack" id="new-institution-sources">${localNewInstitutionBlock()}</div></div><div class="form-group"><label class="field-label" for="new-description">机构介绍<span class="optional">可选</span></label><textarea id="new-description" name="description" placeholder="填写已确认的机构信息，也可以稍后补充。">${E(newInstitution.description)}</textarea></div><div class="inline-error" id="new-institution-error" role="alert"></div><div class="form-actions"><a class="secondary" href="#library">取消</a><button type="submit" class="primary">${icon('save')} 建立机构档案</button></div></form><aside class="profile-aside"><h3>按机构积累，不用每次重来</h3><p>以后补拍的视频、照片，以及新的介绍文档，都加到同一份机构档案里。</p><h3>同名文件，保留更新版本</h3><p>重复导入会检查文件内容。内容有变化会新增版本，历史任务仍可追溯。</p></aside></div>`;
  const f=$('#new-institution-form');f.oninput=()=>{syncNewInstitutionForm();};
  f.onsubmit=async e=>{e.preventDefault();$('#new-institution-error').textContent='';if(importing){$('#new-institution-error').textContent='本地素材正在上传中，请等待上传完成后再建立档案';return;}await busy(f.querySelector('[type=submit]'),async()=>{try{syncNewInstitutionForm();const payload={name:newInstitution.name||'',address:newInstitution.address||'',description:newInstitution.description||''};if(newInstitution.folder)payload.folder=newInstitution.folder;const hasLocal=Boolean(payload.folder);const result=await api('/api/library',payload);institutionCache.set(result.id,result);newInstitution={};await refresh(false);setRoute('institution/'+result.id);notify(hasLocal?'机构档案已建立，本地素材已入库':'机构档案已建立，可以继续补充资料');}catch(err){$('#new-institution-error').textContent=err.message;}});};
}
function renderCreate() {
  const c=state.config, fromHash=location.hash.split('/')[1];
  if(fromHash&&findInstitution(fromHash))createDraft.institutionId=fromHash;
  if(!createDraft.institutionId&&state.institutions.length===1)createDraft.institutionId=state.institutions[0].id;
  const inst=findInstitution(createDraft.institutionId),person=c.people.find(p=>p.id===createDraft.person)||c.people.find(p=>p.isDefault)||c.people[0];
  if(person)createDraft.person=person.id;
  if(!inst){
    createDraft.title='';
    delete createDraft.titleInstitutionId;
  }else if(!String(createDraft.title||'').trim()||createDraft.titleInstitutionId!==inst.id){
    createDraft.title=inst.name;
    createDraft.titleInstitutionId=inst.id;
  }
  if(!state.institutions.length){main.innerHTML=`${heading('新建制作','从一家机构的真实资料开始。')}${emptyState('先建立机构资料，再开始制作。','在资料库添加养老院和实拍素材。之后可以重复制作，每次都能找到对应成品。','<a class="primary" href="#institution-new">'+icon('plus')+' 新增机构</a>')}`;return;}
  delete createDraft.requirements;
  delete createDraft.videoPreferences;
  delete createDraft.videoPreferenceMap;
  const active=state.tasks.some(t=>['running','queued','stopping'].includes(t.status));
  main.innerHTML=`${heading('新建制作','选好机构和出镜人物，填写本批视频的制作要求。',`<a class="text-button" href="#tasks">查看制作任务 ${icon('arrow-right')}</a>`)}<div class="create-grid"><section class="panel create-panel"><form id="create-form"><div class="form-group"><div class="label-row"><label for="institution-select">选择养老院</label><a class="text-button" href="#library">管理机构资料 ${icon('chevron-right')}</a></div><select name="institutionId" id="institution-select" required><option value="">请选择一家养老院</option>${state.institutions.map(x=>`<option value="${x.id}" ${inst?.id===x.id?'selected':''}>${E(x.name)}</option>`).join('')}</select><div id="selected-institution">${selectedInstitutionPanel(inst)}</div></div><div class="form-group"><div class="label-row"><label for="person-select">出镜数字人</label><a class="text-button" href="#people">管理数字人 ${icon('chevron-right')}</a></div><div class="person-picker"><span id="selected-person-portrait">${person?.hasPortrait?`<img class="person-thumb" id="selected-portrait" data-person-portrait="${E(person.id)}" src="${E(personPortraitUrl(person))}" alt="${E(person.name)}">`:icon('person')}</span><select name="person" id="person-select" ${c.people.length?'':'disabled'}>${c.people.length?c.people.map(p=>`<option value="${E(p.id)}" ${p.id===person?.id?'selected':''}>${E(p.name)}</option>`).join(''):'<option value="">先添加数字人</option>'}</select><span id="selected-person-status">${person?.ready?badge('已就绪'):badge('待配置','warn')}</span></div></div><div class="form-row"><div class="form-group"><label class="field-label" for="title-input">任务名称<span class="optional">可选</span></label><input class="input" id="title-input" name="title" value="${E(createDraft.title)}" placeholder="默认使用所选机构名称"></div><div class="form-group"><label class="field-label" for="count-input">制作数量</label><select name="count" id="count-input">${[1,2,3,5,10].map(n=>`<option value="${n}" ${Number(createDraft.count||1)===n?'selected':''}>${n} 条${n>1?' · 不同讲法':''}</option>`).join('')}</select></div></div><div class="switch-row"><label for="music-check">${icon('music')} 添加轻柔背景音乐</label><input class="switch" type="checkbox" id="music-check" name="music" ${(createDraft.music??c.preferences.music)?'checked':''}></div>${!hasServices()||!hasPerson()?'<p class="inline-note">服务或人物资料还未配置完整。<a class="text-button" href="#onboarding">查看准备步骤</a></p>':''}${c.agent.state!=='connected'?'<p class="inline-note">Agent 暂未连接，可以先保存任务。<a class="text-button" href="#settings">连接 Agent</a></p>':active?'<p class="inline-note">已有任务正在执行，这次制作会先保存为待开始。</p>':''}<div id="create-error" class="inline-error error-slot" role="alert"></div><button class="primary wide" type="submit">${icon('spark')}${c.agent.state==='connected'&&!active?'开始制作':'保存制作任务'} ${icon('arrow-right')}</button><p class="submit-hint">制作要求自动保存 · 本次将固定使用所选机构当前的资料</p></form></section>${previewPanel()}</div>`;
  const f=$('#create-form');
  const syncInstitutionTitle=(nextId)=>{
    const nextInst=findInstitution(nextId);
    if(f.elements.title)f.elements.title.value=nextInst?nextInst.name:'';
    createDraft.institutionId=nextInst?nextInst.id:'';
    createDraft.title=nextInst?nextInst.name:'';
    if(nextInst)createDraft.titleInstitutionId=nextInst.id;
    else delete createDraft.titleInstitutionId;
  };
  f.oninput=e=>{
    if(e?.target===f.elements.institutionId){
      syncInstitutionTitle(f.elements.institutionId.value);
    }
    const instId=f.elements.institutionId.value||'';
    createDraft={...createDraft,...Object.fromEntries(new FormData(f)),music:f.elements.music.checked};
    if(instId)createDraft.titleInstitutionId=instId;
    else delete createDraft.titleInstitutionId;
    saveDraft();
  };
  f.elements.institutionId.onchange=()=>{
    const nextId=f.elements.institutionId.value;
    history.replaceState(null,'',nextId?'#create/'+nextId:'#create');
    $('#selected-institution').innerHTML=selectedInstitutionPanel(findInstitution(nextId));
    syncInstitutionTitle(nextId);
    saveDraft();
  };
  f.elements.person.onchange=()=>{const p=c.people.find(p=>p.id===f.elements.person.value);$('#selected-person-portrait').innerHTML=p?.hasPortrait?`<img class="person-thumb" id="selected-portrait" data-person-portrait="${E(p.id)}" src="${E(personPortraitUrl(p))}" alt="${E(p.name)}">`:icon('person');$('#selected-person-status').innerHTML=p?.ready?badge('已就绪'):badge('待配置','warn');};
  f.onsubmit=async e=>{e.preventDefault();$('#create-error').textContent='';await busy(f.querySelector('[type=submit]'),async()=>{let task;try{const values={...Object.fromEntries(new FormData(f)),music:f.elements.music.checked};await api('/api/draft',{...values,titleInstitutionId:values.institutionId||''});task=await api('/api/tasks',values);delete createDraft.title;delete createDraft.titleInstitutionId;await api('/api/draft',createDraft).catch(()=>{});if(state.config.agent.state==='connected'&&!active){try{await api('/api/tasks/'+task.id+'/start',{});}catch(err){notify('任务已保存：'+err.message,true);}}await refresh(false);institutionCache.delete(task.institutionId);setRoute('task/'+task.id);}catch(err){$('#create-error').textContent=err.message;}});};
}
function selectedInstitutionPanel(x) {return x?`<div class="selected-institution"><div class="selected-institution-photo">${mediaPicture(x.thumbnail,'所选机构素材','',x.thumbnailFocusY)}</div><div><div class="material-counts">${libraryCounts(x)}</div><p>资料第 ${x.revision} 版 · 更新于 ${dateText(x.updated)}</p><a class="text-button" href="#institution/${x.id}">查看这家机构的资料 ${icon('arrow-up-right')}</a></div></div>`:'<p class="form-help">从资料库选择，机构介绍和实拍素材会一起用于这次制作。</p>';}
function taskMatches(t) {const group=taskFilter==='all'||(taskFilter==='active'?['running','queued','stopping'].includes(t.status):taskFilter==='pending'?['draft','interrupted','failed','needs_input'].includes(t.status):taskFilter==='completed'?['completed','partial','awaiting_acceptance','accepted'].includes(t.status):taskFilter==='cancelled'?['cancelled','timed_out'].includes(t.status):t.status===taskFilter);return group&&(!taskInstitution||t.institutionId===taskInstitution)&&(t.title+' '+(t.institutionName||'')+' '+t.personName).toLowerCase().includes(taskQuery.toLowerCase());}
function taskRows(tasks) {return tasks.length?`<div class="task-table"><div class="task-table-head"><span>任务 / 所属机构</span><span>状态</span><span>制作进度</span><span>更新时间</span><span>操作</span></div>${tasks.map(t=>{const badgeLabel=statusLabels[t.status]||t.status;const badgeCls=statusClass(t.status);const actionLabel=['completed','partial'].includes(t.status)?'查看成品':t.status==='draft'?'开始任务':'查看进度';return `<div class="task-row"><div class="task-info"><a class="task-title" href="#task/${t.id}">${E(t.title)}</a><p>${E(t.institutionName||'未关联机构')} · ${E(t.personName)} · ${t.count} 条</p></div><div class="task-status">${badge(badgeLabel,badgeCls)}</div><div class="task-progress"><span>${t.queueItems?.length?(t.completedCount||0)+' / '+t.count+' 条完成':['completed'].includes(t.status)?'全部阶段完成':Math.min(t.phase,6)+' / 6 阶段完成'}</span><div class="progress-track"><span style="width:${t.progress}%"></span></div></div><time class="task-date">${dateText(t.updated)}</time><div class="task-row-actions"><a class="text-button" href="#task/${t.id}">${actionLabel} ${icon('chevron-right')}</a></div></div>`;}).join('')}</div>`:emptyState('这里还没有制作任务','在新建制作中选择机构，填写要求。进度、复核提醒和结果都能在这里找到。','<a class="primary" href="#create">'+icon('plus')+' 新建制作</a>');}
function tasksBody() {const items=state.tasks.filter(taskMatches);return items.length?taskRows(items):state.tasks.length?emptyState('没有符合条件的任务','换一个机构、状态或关键词再试。'):taskRows([]);}
function renderTasks() {
  const pathInstitution=location.hash.split('/')[1];if(pathInstitution&&findInstitution(pathInstitution))taskInstitution=pathInstitution;
  main.innerHTML=`${heading('制作任务','进度、重试与交付，都在这里接着处理。',`<a class="primary" href="#create">${icon('plus')} 新建制作</a>`)}<div class="filter-tabs task-tabs" role="group" aria-label="按任务状态筛选">${[['all','全部任务'],['active','进行中'],['pending','待开始 / 已中断'],['completed','已完成'],['cancelled','已停止']].map(([id,name])=>`<button data-action="tasks-filter" data-filter="${id}" class="${taskFilter===id?'active':''}" aria-pressed="${taskFilter===id}">${name}</button>`).join('')}</div><div class="page-tools"><label class="search-field"><input type="search" id="task-search" aria-label="搜索任务、机构或人物" placeholder="搜索任务、机构或人物" value="${E(taskQuery)}"></label><select class="institution-filter" id="task-institution" aria-label="按机构筛选任务"><option value="">全部机构</option>${state.institutions.map(x=>`<option value="${x.id}" ${taskInstitution===x.id?'selected':''}>${E(x.name)}</option>`).join('')}</select></div><div id="tasks-body">${tasksBody()}</div>`;
  $('#task-search').oninput=e=>{taskQuery=e.target.value;$('#tasks-body').innerHTML=tasksBody();};$('#task-institution').onchange=e=>{taskInstitution=e.target.value;$('#tasks-body').innerHTML=tasksBody();};
}
function worksContent() {const tasks=state.tasks.filter(t=>!(state.archives||[]).some(a=>a.id===t.id)&&t.results.some(productCardVisible)&&(!workInstitution||t.institutionId===workInstitution));const refs=state.institutions.filter(x=>x.reference&&(!workInstitution||x.id===workInstitution));const archives=archivedCards(workInstitution);return tasks.length||refs.length||archives?`<div class="works-grid">${completedCards(tasks)}${refs.map(referenceCard).join('')}${archives}</div>`:emptyState('还没有这家机构的成品','完成的作品会按机构自动归档。尚在制作的内容请到制作任务中查看。','<a class="primary" href="#create">'+icon('plus')+' 新建制作</a>');}
function renderWorks() {main.innerHTML=`${heading('成品库','每条视频，都能找到它来自哪家养老院。',`<a class="secondary" href="#tasks">查看制作任务 ${icon('arrow-right')}</a>`)}<div class="page-tools"><span class="subtle">已完成的制作与历史交付</span><select class="institution-filter" id="work-institution" aria-label="按机构筛选成品"><option value="">全部机构</option>${state.institutions.map(x=>`<option value="${x.id}" ${workInstitution===x.id?'selected':''}>${E(x.name)}</option>`).join('')}</select></div><div id="works-content">${worksContent()}</div>`;$('#work-institution').onchange=e=>{workInstitution=e.target.value;$('#works-content').innerHTML=worksContent();};}
const originalTaskRender=renderTask;
renderTask=function(){originalTaskRender();const t=state.tasks.find(t=>t.id===selectedTask);if(!t)return;const back=$('.back-link');if(back){back.href='#tasks';back.innerHTML=icon('arrow-right')+' 返回制作任务';}if(t.institutionId){const topEl=$('.detail-top');const instExists=!!findInstitution(t.institutionId);const instBadge=instExists?`<a href="#institution/${E(t.institutionId)}">${icon('folder')}${E(t.institutionName)}</a>`:`<span>${icon('folder')}${E(t.institutionName||'原机构')}（资料已删）</span>`;topEl.insertAdjacentHTML('afterend',`<div class="task-institution-context">${instBadge}<span>${t.institutionRevision?'使用资料第 '+t.institutionRevision+' 版':t.kind==='revision'?'沿用原工程资料':'历史任务 · 资料版本未记录'}${t.materialSnapshot?.length?' · '+t.materialSnapshot.length+' 个素材':' · 资料已固定到本次任务'}</span></div>`);}};
const originalPreviewRender=renderPreview;
renderPreview=function(){originalPreviewRender();const id=location.hash.split('/')[2];if(location.hash.startsWith('#preview/reference/')&&findInstitution(id)){const back=$('.back-link');if(back){back.href='#institution/'+id+'/results';back.innerHTML=icon('arrow-right')+' 返回机构成品';}}};
async function renderAsset() {const parts=location.hash.slice(1).split('/'),iid=parts[1],aid=parts[2];main.innerHTML='<p class="subtle">正在读取素材…</p>';try{const inst=await getInstitution(iid),a=inst.assets.find(a=>a.id===aid);if(!a)throw new Error('这个素材版本已更新，请返回机构资料查看当前版本');if(route!=='asset')return;main.innerHTML=`<a class="back-link" href="#institution/${iid}">${icon('arrow-right')} 返回机构素材</a>${heading(E(a.name),E(inst.name)+' · '+bytesText(a.bytes)+' · 第 '+a.version+' 版',`<a class="secondary" href="${E(a.url)}" target="_blank" rel="noreferrer">打开原文件 ${icon('arrow-up-right')}</a>`)}${a.kind==='video'?`<div class="asset-view"><video src="${E(a.previewUrl||a.url)}" ${a.thumbnail?`poster="${E(a.thumbnail)}"`:''} controls playsinline preload="metadata"></video></div>`:a.kind==='image'?`<div class="asset-view"><img src="${E(a.previewUrl||a.url)}" alt="${E(a.name)}" decoding="async"></div>`:`<article class="panel document-preview"><h2>文档内容</h2><div id="document-text" class="document-text">正在读取文字…</div></article>`}`;if(a.kind==='text'){try{const r=await api(a.textUrl);if($('#document-text'))$('#document-text').textContent=r.text||'这份文档没有可读取的文字。可以打开原文件查看。';}catch(err){if($('#document-text'))$('#document-text').textContent='暂时无法提取文字：'+err.message+'。请使用“打开原文件”查看。';}}}catch(err){main.innerHTML=emptyState('素材暂时无法打开',E(err.message),`<a class="secondary" href="#institution/${E(iid)}">返回机构资料</a>`);}}
function render() {if(!state)return;const parts=(location.hash.slice(1)||'library').split('/');route=parts[0];selectedTask=parts[1];if(!labels[route])route='library';updateChrome();const count=$('#task-count');if(count)count.textContent=state.tasks.filter(t=>!['completed','partial','accepted','cancelled','timed_out'].includes(t.status)).length;const handlers={library:renderLibrary,institution:renderInstitution,'institution-new':renderInstitutionNew,asset:renderAsset,tasks:renderTasks,create:renderCreate,works:renderWorks,people:renderPeople,settings:renderSettings,onboarding:renderOnboarding,task:renderTask,preview:renderPreview};handlers[route]();}
async function refresh(paint=true,force=false) {
  if(refreshing){
    if(!force)return;
    await refreshing.catch(()=>{});
    return refresh(paint,true);
  }
  const old=state;
  refreshing=api('/api/state');
  try{state=await refreshing;}finally{refreshing=null;}
  if(!paint)return;if(!old){render();return;}updateChrome();if($('#task-count'))$('#task-count').textContent=state.tasks.filter(t=>!['completed','partial','accepted','cancelled','timed_out'].includes(t.status)).length;for(const x of state.institutions){if(institutionCache.get(x.id)?.revision!==x.revision&&!(route==='institution'&&institutionId===x.id))institutionCache.delete(x.id);}const taskChange=JSON.stringify(old.tasks)!==JSON.stringify(state.tasks),libraryChange=JSON.stringify(old.institutions)!==JSON.stringify(state.institutions),archiveChange=JSON.stringify(old.archives)!==JSON.stringify(state.archives);if(taskChange)for(const [id,cached] of institutionCache){cached.tasks=state.tasks.filter(t=>t.institutionId===id);cached.completedCount=findInstitution(id)?.completedCount||0;}if(route==='library'&&libraryChange)$('#library-cards').innerHTML=libraryCards();if(route==='tasks'&&taskChange)$('#tasks-body').innerHTML=tasksBody();if(route==='works'&&(taskChange||libraryChange||archiveChange))$('#works-content').innerHTML=worksContent();if(route==='people')paintVoiceUpdates(old.config.people);if(route==='settings'&&$('#agent-config-status')&&JSON.stringify(old.config.agent)!==JSON.stringify(state.config.agent))$('#agent-config-status').innerHTML=agentStatusBlock();if(route==='task'){const t=state.tasks.find(t=>t.id===selectedTask),prev=old.tasks.find(t=>t.id===selectedTask);if(!t)return;if(t.status!==prev?.status||JSON.stringify(t.results)!==JSON.stringify(prev?.results)){renderTask();return;}if(t.cleanupStatus!==prev?.cleanupStatus||t.canRetryCleanup!==prev?.canRetryCleanup){const controls=$("#task-controls");if(controls)controls.innerHTML=taskControls(t);}if(t.updated!==prev?.updated){const cur=$('#task-current');if(cur)cur.innerHTML=taskCurrent(t);const st=$('#task-stages');if(st)st.innerHTML=stages(t.phase,['running','queued'].includes(t.status));const log=$('#event-log');if(log)refreshEventLog(log,t);}}if(route==='institution'&&(taskChange||archiveChange)&&location.hash.endsWith('/results')){const x=await getInstitution(institutionId,true);paintInstitution(x,'results');}}
async function updateInstitution(result,tab='materials') {institutionCache.set(result.id,result);await refresh(false);if(route==='institution'&&institutionId===result.id)paintInstitution(result,tab);}
async function chooseInstitutionFolder(button,isNew=false) {await busy(button,async()=>{if(isNew)syncNewInstitutionForm();const r=await api('/api/pick-folder',{});if(r.cancelled)return;if(isNew){const folderName=r.folder.split('/').filter(Boolean).pop()||r.folder;newInstitution.folder=r.folder;newInstitution.localMeta={name:folderName,path:r.folder,mode:'local'};if(!(newInstitution.name||'').trim())newInstitution.name=folderName;renderInstitutionNew();}else{const result=await api('/api/library/'+institutionId+'/import',{folder:r.folder});await updateInstitution(result);notify(importResultText(result));}});}
function importResultText(result) {const r=result.importResult;const base=r?`${r.added} 个新素材，${r.updated} 个更新，${r.unchanged} 个未变化`: '素材已更新';return result.materialPrep?.status==='running'?`${base}；已开始后台整理素材`:base;}

importFolder=async function(files){const target=uploadTarget,filtered=[...files].filter(f=>/\.(mp4|mov|m4v|mkv|avi|webm|jpg|jpeg|png|webp|heic|heif|txt|md|docx|pdf)$/i.test(f.name)&&!(f.webkitRelativePath||f.name).split('/').some(p=>p.startsWith('.')));if(!filtered.length){notify('请选择视频、照片或介绍文档',true);return;}if(importing){notify('上一批素材仍在保存，请稍后再添加',true);return;}if(target==='institution-new')syncNewInstitutionForm();const group=crypto.randomUUID().replaceAll('-','').slice(0,12);let folder,totalBytes=0;try{for(let i=0;i<filtered.length;i++){const f=filtered[i];totalBytes+=Number(f.size||0);importing={index:i+1,total:filtered.length,name:f.name};if(route==='institution')paintInstitution(institutionCache.get(institutionId),'materials');else if(route==='institution-new')renderInstitutionNew();const response=await fetch('/api/upload?group='+group+'&name='+encodeURIComponent(f.webkitRelativePath||f.name),{method:'POST',headers:{'Content-Type':'application/octet-stream'},body:f});const r=await response.json();if(!response.ok)throw new Error(r.error);folder=r.folder;}importing=null;if(target==='institution-new'){const rootName=(filtered[0].webkitRelativePath||files[0]?.webkitRelativePath||'').split('/')[0]||'本地素材';newInstitution.folder=folder;newInstitution.localMeta={name:rootName,count:filtered.length,bytes:totalBytes,mode:'upload'};if(!(newInstitution.name||'').trim())newInstitution.name=rootName;if(route==='institution-new')renderInstitutionNew();notify(`已上传 ${filtered.length} 个本地素材，确认信息后点击「建立机构档案」即可入库`);}else{const id=target.split(':')[1],result=await api('/api/library/'+id+'/import',{folder});await updateInstitution(result);notify(importResultText(result));}}catch(err){importing=null;notify('导入未完成：'+err.message,true);if(route==='institution')paintInstitution(institutionCache.get(institutionId),'materials');else if(route==='institution-new')renderInstitutionNew();}finally{$('#folder-upload').value='';$('#files-upload').value='';}};
$('#files-upload').addEventListener('change',e=>importFolder(e.target.files));
document.addEventListener('change',async e=>{const input=e.target.closest('[data-asset-id]');if(!input)return;input.disabled=true;try{const result=await api('/api/library/'+input.dataset.institutionId+'/asset',{id:input.dataset.assetId,enabled:input.checked});await updateInstitution(result);notify(input.checked?'已纳入之后的新制作':'已暂时排除，原文件与已有任务保留');}catch(err){input.checked=!input.checked;input.disabled=false;notify(err.message,true);}});
document.addEventListener('click',async e=>{const b=e.target.closest('[data-action]');if(!b)return;try{if(b.dataset.action==='use-document')await busy(b,async()=>{const inst=await getInstitution(b.dataset.institution),a=inst.assets.find(x=>x.id===b.dataset.id),r=await api(a.textUrl),f=$('#institution-description');if(f){f.value=(f.value.trim()?f.value.trim()+'\n\n':'')+r.text;f.focus();notify('文档内容已填入，可编辑后点击保存');}});if(b.dataset.action==='set-institution-cover')await busy(b,async()=>{const r=await api('/api/library/'+b.dataset.institution,{coverAsset:b.dataset.id});await updateInstitution(r);notify('机构展示封面已更新');});if(b.dataset.action==='new-institution-folder')await chooseInstitutionFolder(b,true);if(b.dataset.action==='upload-institution-folder'){if(importing){notify('上一批素材仍在保存，请稍后再添加',true);return;}syncNewInstitutionForm();uploadTarget='institution-new';$('#folder-upload').click();}if(b.dataset.action==='clear-new-institution-folder'){syncNewInstitutionForm();delete newInstitution.folder;delete newInstitution.localMeta;renderInstitutionNew();}if(b.dataset.action==='add-folder')await chooseInstitutionFolder(b);if(b.dataset.action==='add-files'){if(importing)return;uploadTarget='institution-add:'+b.dataset.id;$('#files-upload').click();}if(b.dataset.action==='sync-materials')await busy(b,async()=>{const result=await api('/api/library/'+b.dataset.id+'/sync',{});await updateInstitution(result);notify(result.syncResult.missing.length?'已同步可用来源；部分原文件夹已移走，库中素材保留':result.syncResult.changed?'已同步 '+result.syncResult.changed+' 个新增或更新文件':'资料已经是最新，没有重复导入');});if(b.dataset.action==='asset-filter'){assetKind=b.dataset.kind;paintInstitution(institutionCache.get(institutionId),'materials');}if(b.dataset.action==='tasks-filter'){taskFilter=b.dataset.filter;renderTasks();}}catch(err){notify(err.message,true);}});
document.addEventListener('error',e=>{if(e.target.tagName==='IMG'&&e.target.closest('.institution-photo,.asset-photo,.institution-avatar,.selected-institution-photo')){e.target.style.display='none';e.target.parentElement.classList.add('thumbnail-unavailable');}},true);
// video.js starts the app after all workbench screens register.
