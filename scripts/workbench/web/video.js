'use strict';
// Per-video preferences on create form + cover-only editor (#video/:id/:index/cover)
// + inline 9:16 player (grid view) & modal video player (list view / task detail).

labels.video = '修改封面';
let videoPage = null, coverApp = null, coverInput = null, coverDraftTimer;
const videoUrl = (id, index, action = '') => `/api/videos/${id}/${index}${action ? '/' + action : ''}`;
const videoMedia = (id, index, kind, version) => `/media/video/${id}/${index}/${kind}?version=${encodeURIComponent(version || 'original')}`;

const creationBeforeVideo = renderCreate;
renderCreate = function () {
  creationBeforeVideo();
  const f = $('#create-form');
  if (!f) return;
  const count = $('#count-input');
  if (!count) return;
  const group = count.closest('.form-row');
  group.insertAdjacentHTML(
    'afterend',
    '<details class="per-video-preferences" id="per-video-preferences"><summary>为每条视频补充偏好 <span>可选</span></summary><p class="form-help">可为每条视频单独指定内容重点；留空则按机构资料与所选口播写法自动制作。</p><div id="video-preference-fields"></div></details>'
  );
  const paint = () => {
    $('#video-preference-fields').innerHTML = Array.from({ length: Number(count.value) }, (_, i) =>
      `<div class="form-group"><label class="field-label" for="video-pref-${i}">第 ${i + 1} 条视频的偏好</label><textarea id="video-pref-${i}" data-video-preference="${i}" rows="2" placeholder="留空按机构资料与所选口播写法自动制作。例如：这一条着重展示花园散步，封面突出户外生活，口播从子女关心的问题切入。">${E(createDraft.videoPreferences?.[i] || '')}</textarea></div>`
    ).join('');
  };
  paint();
  if ((createDraft.videoPreferences || []).some(Boolean)) $('#per-video-preferences').open = true;
  const previous = f.oninput;
  f.oninput = e => {
    const preferences = [...f.querySelectorAll('[data-video-preference]')].map(x => x.value);
    previous(e);
    createDraft.videoPreferences = preferences;
    saveDraft();
  };
  count.onchange = () => {
    paint();
    if (Number(count.value) > 1) $('#per-video-preferences').open = true;
  };
};

// Cover-only edit button (single revision & multi-version restore remain removed).
function editActions(id, index) {
  if (window.hasPerm && !window.hasPerm('works.update')) return '';
  return `<a class="secondary" data-action="edit-cover" href="#video/${E(id)}/${Number(index)}/cover">${icon('image')} 修改封面</a>`;
}
window.editActions = editActions;

const taskBeforeVideo = renderTask;
renderTask = function () {
  taskBeforeVideo();
  const t = state.tasks.find(x => x.id === selectedTask);
  if (!t) return;
  const brief = main.querySelector('.task-brief');
  if (brief) {
    brief.insertAdjacentHTML(
      'beforeend',
      `<h3>逐条偏好</h3>${(t.videoPreferences || []).map((text, i) => `<p>第 ${i + 1} 条：${E(text || '按机构资料与默认规范制作')}</p>`).join('')}`
    );
  }
};

const renderBeforeVideo = render;
render = function () {
  if (location.hash.split('/')[0] !== '#video') {
    delete main.dataset.surface;
    videoPage = null;
    coverApp = null;
    renderBeforeVideo();
    return;
  }
  route = 'video';
  main.dataset.surface = 'video-edit';
  updateChrome();
  renderVideoEditor();
};

function operationHtml(op) {
  if (!op?.status) return '';
  const title =
    op.status === 'queued'
      ? '已加入队尾，按提交顺序更新'
      : op.status === 'running'
        ? '首帧正在更新'
        : op.status === 'stopping'
          ? '正在停止'
          : op.status === 'cancelled'
            ? '已取消首帧更新'
            : op.status === 'completed'
              ? '封面已更新'
              : '这次更新未完成';
  return `<div class="cover-operation ${op.status === 'failed' ? 'inline-error' : op.status === 'completed' ? 'operation-done' : 'inline-note'}" role="status"><strong>${title}</strong><p>${E(op.message)}${['queued', 'running', 'stopping'].includes(op.status) ? ' 编辑区暂时锁定，结束后可继续修改。' : ''}</p>${op.status === 'completed' ? '<a class="text-button" href="#works">返回成品库查看 ' + icon('arrow-right') + '</a>' : ''}</div>`;
}

async function renderVideoEditor() {
  const [, id, num] = location.hash.split('/'), index = Number(num || 0), key = location.hash;
  main.innerHTML = '<div class="initial-state"><p>正在读取这条成品的封面编辑资料…</p></div>';
  try {
    const detail = await api(videoUrl(id, index));
    if (location.hash !== key) return;
    videoPage = { id, index, section: 'cover', detail, key };
    coverApp = null;
    coverInput = null;
    main.innerHTML = `<a class="back-link" href="#works">${icon('arrow-right')} 返回成品库</a>${heading(E(detail.title), '调整封面样式、文字或同机构实地图，确认后直接更新成品视频首帧与发布包。', `<a class="secondary" href="${videoMedia(id, index, 'package', detail.currentVersion)}" download>${icon('download')} 下载发布包</a>`)}<div class="video-context"><span>${E(detail.institutionName || '未关联机构')}</span><span>${E(detail.personName || '')}</span></div><div id="video-editor-content"></div>`;
    await renderCoverEdit(detail);
  } catch (err) {
    if (location.hash === key) {
      main.innerHTML = emptyState('暂时无法编辑这条封面', E(err.message), '<a class="secondary" href="#works">返回成品库</a>');
    }
  }
}

async function renderCoverEdit(detail) {
  const page = videoPage, el = $('#video-editor-content');
  el.innerHTML = `<div class="cover-editor-layout"><section class="cover-live-preview"><div class="cover-canvas-wrap"><canvas id="workbench-cover" width="1080" height="1920" aria-label="正在编辑的封面预览"></canvas></div><p>1080 × 1920 · 实时预览</p></section><section class="panel cover-editor-controls"><h2>这次的封面，你来定。</h2><p class="subtle">调整文字、样式或同机构实地图。确认后自动覆盖视频首帧并同步更新成品库与发布包；视频时长与音轨保持不变。</p><div id="cover-form-content"><p>正在加载字体和原始图片…</p></div></section></div>`;
  try {
    const data = await api(videoUrl(page.id, page.index, 'cover'));
    if (videoPage !== page) return;
    const payload = data.payload, originalPhotos = data.payload.photos.map(p => ({ ...p })), draft = data.draft?.baseVersion === data.baseVersion ? data.draft : {};
    coverInput = { ...data, photos: draft.photos || ['', '', ''] };
    const instId = detail.institutionId || state.tasks.find(t => t.id === page.id)?.institutionId;
    const institution = findInstitution(instId) || state.institutions.find(x => x.reference && page.id === 'reference');
    const assets = institution ? (await api('/api/library/' + institution.id)).assets.filter(a => ['image', 'video'].includes(a.kind)) : [];
    if (videoPage !== page) return;
    coverInput.photos = coverInput.photos.map(id => (id && assets.some(a => a.id === id)) ? id : '');
    const coverStyles = state.styles?.covers || [];
    const initialTemplate = draft.template || payload.template || 'teal-adaptive';
    const initial = { header_text: draft.header_text ?? payload.header_text ?? '养老院探访', title: draft.title ?? payload.title, highlights: draft.highlights ?? payload.highlights, labels: draft.labels ?? payload.labels, template: initialTemplate };
    const styleSelectHtml = coverStyles.length
      ? `<div class="form-group"><label class="field-label" for="cover-template-select">封面样式</label><select id="cover-template-select">${coverStyles.map(s => `<option value="${E(s.id)}" ${s.id === initialTemplate ? 'selected' : ''}>${E((s.num ? s.num + ' · ' : '') + s.name + '（' + s.category + '）')}</option>`).join('')}</select></div>`
      : '';
    $('#cover-form-content').innerHTML = `<div class="bound-identity">${icon('person')}<span>${E(payload.identity.person_name)} · ${E(payload.identity.social_media_name)}<small>${E(payload.institution_name)}</small></span></div><form id="cover-edit-form">${styleSelectHtml}<div class="form-group"><label class="field-label" for="cover-header-text">顶部头标</label><input class="input" id="cover-header-text" value="${E(initial.header_text)}" maxlength="40" placeholder="例如：养老院探访"></div><div class="form-group"><label class="field-label" for="cover-title">封面主标题</label><textarea id="cover-title" rows="2" maxlength="100" placeholder="写一句自然的话，可按语义分成两行。">${E(initial.title)}</textarea></div><div class="form-group"><label class="field-label" for="cover-highlights">高亮词<span class="optional">可选</span></label><input class="input" id="cover-highlights" value="${E(initial.highlights.join('、'))}" placeholder="填写标题里的词，多个用顿号分隔"></div><div class="cover-tags">${initial.labels.map((x, i) => `<div class="form-group"><label class="field-label" for="cover-label-${i}">标签${['一', '二', '三'][i]}</label><input class="input" id="cover-label-${i}" value="${E(x)}" maxlength="30"></div>`).join('')}</div><details class="cover-photo-settings"><summary>调整三张实地图</summary><p class="form-help">仅显示这家机构的照片和视频。选视频时使用实拍画面。</p>${[0, 1, 2].map(i => `<div class="form-group"><label class="field-label" for="cover-photo-${i}">图片${['一', '二', '三'][i]}</label><select id="cover-photo-${i}"><option value="">保留当前图片</option>${assets.map(a => `<option value="${a.id}" ${coverInput.photos[i] === a.id ? 'selected' : ''}>${E(a.name)}</option>`).join('')}</select></div>`).join('')}</details><p id="cover-layout-status" class="form-help" role="status">正在检查排版…</p><p class="form-help">人物、署名和机构全称沿用本条身份。顶部头标修改仅作用于当前视频。</p><div id="cover-operation">${operationHtml(detail.operation)}</div><div id="cover-submit-error" class="inline-error" role="alert"></div><div class="cover-submit-actions"><button class="secondary" type="button" id="export-cover" disabled>${icon('download')} 导出 PNG</button><button class="primary" type="submit" id="apply-cover" disabled>${icon('check')} 确认并更新视频首帧</button></div><p id="cover-save-status" class="submit-hint">封面草稿自动保存；确认后直接更新当前成品封面与首帧。</p></form>`;
    const { mountCover } = await import('/assets/covers/engine/cover_engine.mjs');
    if (videoPage !== page) return;
    let report, photoPending = coverInput.photos.some(Boolean), applyPending = ['queued', 'running', 'stopping'].includes(detail.operation?.status);
    const validate = r => {
      if (videoPage !== page || !$('#cover-layout-status')) return;
      report = r;
      const op = videoPage?.detail.operation;
      $('#cover-layout-status').textContent = r.errors.length ? r.errors.join('；') : '排版通过 · 标题清晰、标签同字号，完整院名保留';
      $('#cover-layout-status').classList.toggle('inline-error', !!r.errors.length);
      $('#export-cover').disabled = !!r.errors.length || photoPending;
      $('#apply-cover').disabled = !!r.errors.length || photoPending || applyPending || ['queued', 'running', 'stopping'].includes(op?.status);
      $('#cover-edit-form').querySelectorAll('textarea,input,select').forEach(el => {
        el.disabled = photoPending || applyPending || ['queued', 'running', 'stopping'].includes(op?.status);
      });
    };
    const fields = () => ({
      header_text: $('#cover-header-text').value,
      title: $('#cover-title').value,
      highlights: $('#cover-highlights').value.split(/[,，、]/).map(x => x.trim()).filter(Boolean),
      labels: [0, 1, 2].map(i => $('#cover-label-' + i).value),
      photos: [...coverInput.photos],
      template: $('#cover-template-select')?.value || initialTemplate,
      baseVersion: data.baseVersion,
    });
    const mountCurrentTemplate = async (tplId, curValues) => {
      const chosenStyle = coverStyles.find(s => s.id === tplId);
      const nextPayload = { ...payload, template: tplId, header_text: curValues.header_text, title: curValues.title, highlights: curValues.highlights, labels: curValues.labels, photos: payload.photos.map(p => ({ ...p })) };
      if (chosenStyle && tplId !== 'teal-adaptive') {
        nextPayload.styleSpec = chosenStyle.coverSpec;
        nextPayload.styleName = chosenStyle.name;
      } else {
        delete nextPayload.styleSpec;
        delete nextPayload.styleName;
      }
      const mounted = await mountCover($('#workbench-cover'), nextPayload, validate);
      if (videoPage !== page) return;
      coverApp = mounted;
      for (let i = 0; i < 3; i++) {
        if (coverInput.photos[i]) {
          const a = assets.find(x => x.id === coverInput.photos[i]);
          if (a) await coverApp.replacePhoto(i, a.thumbnail || a.url);
        }
      }
    };
    await mountCurrentTemplate(initialTemplate, initial);
    if (videoPage !== page) return;
    photoPending = false;
    validate(report);
    const f = $('#cover-edit-form');
    const persistDraft = values => {
      clearTimeout(coverDraftTimer);
      $('#cover-save-status').textContent = '正在保存封面草稿…';
      coverDraftTimer = setTimeout(async () => {
        try {
          await api(videoUrl(page.id, page.index, 'cover-draft'), values);
          if (videoPage === page) $('#cover-save-status').textContent = '封面草稿已保存 · 确认后更新视频首帧';
        } catch (err) {
          if (videoPage === page) $('#cover-save-status').textContent = '草稿保存失败：' + err.message;
        }
      }, 500);
    };
    f.oninput = e => {
      if (e?.target?.id === 'cover-template-select') return;
      const values = fields();
      coverApp.set({ header: values.header_text, header_text: values.header_text, title: values.title, highlights: values.highlights.join('、'), tags: values.labels });
      persistDraft(values);
    };
    $('#cover-template-select')?.addEventListener('change', async e => {
      const tplId = e.target.value;
      photoPending = true;
      validate(report);
      try {
        const values = fields();
        await mountCurrentTemplate(tplId, values);
        photoPending = false;
        validate(report);
        persistDraft(values);
      } catch (err) {
        photoPending = false;
        $('#cover-submit-error').textContent = err.message;
        validate(report);
      }
    });
    for (let i = 0; i < 3; i++) {
      $('#cover-photo-' + i).onchange = async e => {
        const selected = e.target.value, previous = coverInput.photos[i];
        photoPending = true;
        validate(report);
        try {
          const a = assets.find(x => x.id === selected);
          await coverApp.replacePhoto(i, a ? (a.thumbnail || a.url) : originalPhotos[i].data);
          if (!selected) {
            payload.photos[i] = { ...originalPhotos[i] };
            coverApp.set({});
          }
          coverInput.photos[i] = selected;
          photoPending = false;
          validate(report);
          f.oninput();
        } catch (err) {
          photoPending = false;
          e.target.value = previous;
          $('#cover-submit-error').textContent = err.message;
          validate(report);
        }
      };
    }
    $('#export-cover').onclick = async () => {
      await busy($('#export-cover'), async () => {
        try {
          const out = await api(videoUrl(page.id, page.index, 'export'), { png: coverApp.png() });
          const a = document.createElement('a');
          a.href = out.url;
          a.download = '封面.png';
          a.textContent = '下载封面 PNG';
          $('#cover-save-status').replaceChildren(a);
          a.click();
        } catch (err) {
          $('#cover-submit-error').textContent = err.message;
        }
      });
    };
    f.onsubmit = async e => {
      e.preventDefault();
      $('#cover-submit-error').textContent = '';
      await busy($('#apply-cover'), async () => {
        try {
          clearTimeout(coverDraftTimer);
          const values = fields();
          applyPending = true;
          validate(report);
          await api(videoUrl(page.id, page.index, 'cover-draft'), values);
          page.detail.operation = await api(videoUrl(page.id, page.index, 'apply'), { ...values, png: coverApp.png() });
          $('#cover-operation').innerHTML = operationHtml(page.detail.operation);
          validate(report);
          await refresh(false);
          notify('已提交更新视频首帧，完成后成品库将自动刷新');
        } catch (err) {
          applyPending = false;
          $('#cover-submit-error').textContent = err.message;
        }
      });
      validate(report);
    };
  } catch (err) {
    if (videoPage === page) {
      $('#cover-form-content').innerHTML = `<div class="inline-error">${E(err.message)}</div><a class="secondary" href="#works">返回成品库</a>`;
    }
  }
}

setInterval(async () => {
  const page = videoPage;
  if (!page || document.hidden) return;
  try {
    if (['queued', 'running', 'stopping'].includes(page.detail.operation?.status)) {
      const op = await api(videoUrl(page.id, page.index, 'operation'));
      if (videoPage !== page) return;
      page.detail.operation = op;
      if ($('#cover-operation')) $('#cover-operation').innerHTML = operationHtml(op);
      if (!['queued', 'running', 'stopping'].includes(op.status)) {
        await refresh(false, true);
        if (op.status === 'completed') notify('封面已更新到视频首帧与发布包');
        await renderVideoEditor();
      }
    }
  } catch {}
}, 2500);

// ---------------------------------------------------------------------------
// Inline 9:16 Video Playback (Grid View) & Modal Player (List View / Detail)
// ---------------------------------------------------------------------------
function formatVideoDuration(sec) {
  const n = Number(sec);
  if (!Number.isFinite(n) || n <= 0) return '';
  const m = Math.floor(n / 60);
  const s = Math.round(n % 60);
  return m > 0 ? `${m} 分 ${String(s).padStart(2, '0')} 秒` : `${s} 秒`;
}

function workPlayerTriggerAttrs(meta, action = 'play-work') {
  return [
    `data-action="${E(action)}"`,
    `data-task-id="${E(meta.taskId || '')}"`,
    `data-index="${E(String(meta.index ?? 0))}"`,
    `data-version="${E(meta.version || 'original')}"`,
    `data-title="${E(meta.title || '')}"`,
    `data-institution="${E(meta.institutionName || '')}"`,
    `data-person="${E(meta.personName || '')}"`,
    `data-video="${E(meta.video || '')}"`,
    `data-video-preview="${E(meta.videoPreview || '')}"`,
    `data-cover="${E(meta.cover || '')}"`,
    `data-cover-thumb="${E(meta.coverThumb || '')}"`,
    `data-package="${E(meta.package || '')}"`,
    `data-key="${E(meta.key || '')}"`,
  ].join(' ');
}
window.workPlayerTriggerAttrs = workPlayerTriggerAttrs;

function stopInlinePlayer(container) {
  if (!container) return;
  const video = container.querySelector('video.work-inline-video');
  if (video) {
    try {
      video.pause();
      video.removeAttribute('src');
      video.load();
    } catch {}
  }
  const saved = container.dataset.coverHtml;
  if (saved) {
    container.innerHTML = saved;
    delete container.dataset.coverHtml;
  }
  container.classList.remove('is-playing');
}

function stopAllInlinePlayers(exceptContainer = null) {
  document.querySelectorAll('.work-art.is-playing').forEach(el => {
    if (el !== exceptContainer) stopInlinePlayer(el);
  });
}
window.stopAllInlinePlayers = stopAllInlinePlayers;

function startInlinePlayer(container, meta) {
  if (!container) return;
  stopAllInlinePlayers(container);
  if (container.classList.contains('is-playing')) return;
  const videoSrc = meta.videoPreview || meta.video || (meta.taskId === 'reference' ? '/media/reference/preview' : '');
  const posterSrc = meta.coverThumb || meta.cover || '';
  if (!videoSrc) return;
  container.dataset.coverHtml = container.innerHTML;
  container.classList.add('is-playing');
  container.innerHTML = `
    <video class="work-inline-video" controls autoplay playsinline preload="metadata"
      ${posterSrc ? `poster="${E(posterSrc)}"` : ''}
      src="${E(videoSrc)}"></video>
    <button type="button" class="work-inline-close" data-action="stop-work-inline" aria-label="关闭播放并返回封面">×</button>
  `;
}

function openWorkPlayerModal(meta, opener) {
  stopAllInlinePlayers();
  const existing = document.querySelector('dialog.work-player-dialog');
  if (existing) existing.close();

  const taskId = String(meta.taskId || '');
  const index = Number(meta.index || 0);
  const version = String(meta.version || 'original');
  const isRef = taskId === 'reference';
  const title = meta.title || (isRef ? '已认可的项目样片' : '成品视频');
  const fullVideoSrc = meta.video || (isRef ? '/media/reference/video' : '');
  const playVideoSrc = meta.videoPreview || fullVideoSrc || (isRef ? '/media/reference/preview' : '');
  const fullCoverSrc = meta.cover || (isRef ? '/media/reference/cover' : '');
  const posterCoverSrc = meta.coverThumb || fullCoverSrc;
  const pkgSrc = meta.package || '';
  const videoDownload = fullVideoSrc ? `${fullVideoSrc}${fullVideoSrc.includes('?') ? '&' : '?'}download=1` : '';
  const coverDownload = fullCoverSrc ? `${fullCoverSrc}${fullCoverSrc.includes('?') ? '&' : '?'}download=1` : '';
  const canPublish = !isRef && (!window.hasAnyPerm || window.hasAnyPerm('publish.create_private', 'publish.create_public'));
  const canEditCover = !window.hasPerm || window.hasPerm('works.update');

  const dialog = document.createElement('dialog');
  dialog.className = 'work-player-dialog';
  dialog.setAttribute('aria-label', title);
  dialog.innerHTML = `
    <div class="work-player-shell">
      <div class="work-player-stage">
        <video class="work-player-video" controls autoplay playsinline preload="metadata"
          ${posterCoverSrc ? `poster="${E(posterCoverSrc)}"` : ''}
          ${playVideoSrc ? `src="${E(playVideoSrc)}"` : ''}></video>
      </div>
      <aside class="work-player-sidebar">
        <div class="work-player-head">
          <div class="work-player-title-wrap">
            <h2 id="work-player-title">${E(title)}</h2>
            <p class="work-player-meta" id="work-player-meta">${E([meta.institutionName, meta.personName].filter(Boolean).join(' · ') || (isRef ? '项目样片' : ''))}</p>
          </div>
          <button type="button" class="work-player-close" data-player-close aria-label="关闭播放器">×</button>
        </div>
        <div id="work-player-badges"></div>
        <div class="work-player-copy-box">
          <div class="work-player-copy-head">
            <strong>发布文案</strong>
            <button type="button" class="text-button" id="work-player-copy-btn" hidden>复制文案</button>
          </div>
          <pre class="work-player-copy-text" id="work-player-copy">正在读取发布文案…</pre>
        </div>
        <div id="work-player-notices"></div>
        <div class="work-player-actions" id="work-player-actions">
          ${canPublish ? `<button type="button" class="primary" id="work-player-publish-btn">${icon('send')} 一键发布</button>` : ''}
          ${canEditCover && taskId ? `<a class="secondary" id="work-player-edit-cover" href="#video/${E(taskId)}/${index}/cover">${icon('image')} 修改封面</a>` : ''}
          ${pkgSrc ? `<a class="secondary" id="work-player-pkg" href="${E(pkgSrc)}" download>${icon('download')} 下载发布包</a>` : ''}
          ${videoDownload ? `<a class="secondary" id="work-player-dl-video" href="${E(videoDownload)}" download>${icon('download')} 下载视频</a>` : ''}
          ${coverDownload && !isRef ? `<a class="secondary" id="work-player-dl-cover" href="${E(coverDownload)}" download>下载封面</a>` : ''}
        </div>
      </aside>
    </div>
  `;

  document.body.append(dialog);
  const videoEl = dialog.querySelector('video');
  const closePlayer = () => {
    if (dialog.open) dialog.close();
  };

  dialog.querySelector('[data-player-close]').onclick = closePlayer;
  dialog.querySelector('#work-player-edit-cover')?.addEventListener('click', () => closePlayer());
  dialog.addEventListener('click', ev => {
    if (ev.target === dialog) closePlayer();
  });
  dialog.addEventListener('close', () => {
    if (videoEl) {
      try {
        videoEl.pause();
        videoEl.removeAttribute('src');
        videoEl.load();
      } catch {}
    }
    dialog.remove();
    if (opener && opener.isConnected) opener.focus({ preventScroll: true });
  });

  dialog.showModal();

  if (taskId) {
    const detailUrl = `/api/products/${encodeURIComponent(taskId)}/${index}/detail` +
      (version && !isRef ? `?version=${encodeURIComponent(version)}` : '');
    api(detailUrl).then(detail => {
      if (!dialog.isConnected) return;
      if (detail.title) dialog.querySelector('#work-player-title').textContent = detail.title;
      const metaParts = [detail.institutionName, detail.personName, formatVideoDuration(detail.duration)].filter(Boolean);
      dialog.querySelector('#work-player-meta').textContent = metaParts.join(' · ');
      if (!playVideoSrc && (detail.videoPreview || detail.video) && videoEl) {
        videoEl.src = detail.videoPreview || detail.video;
        if (detail.coverThumb || detail.cover) videoEl.poster = detail.coverThumb || detail.cover;
      }
      const copyEl = dialog.querySelector('#work-player-copy');
      const copyBtn = dialog.querySelector('#work-player-copy-btn');
      const copyText = String(detail.copyText || '').trim();
      copyEl.textContent = copyText || '暂无发布文案。';
      if (copyText && copyBtn) {
        copyBtn.hidden = false;
        copyBtn.onclick = async () => {
          try {
            await navigator.clipboard.writeText(copyText);
            notify('发布文案已复制');
          } catch {
            notify('复制失败，请手动选中复制', true);
          }
        };
      }
      if (!isRef && typeof renderProductPublishBadges === 'function') {
        dialog.querySelector('#work-player-badges').innerHTML = renderProductPublishBadges(detail.pubInfo, true);
      }
      if (detail.reviewNotices?.length && typeof previewReviewNotices === 'function') {
        dialog.querySelector('#work-player-notices').innerHTML = previewReviewNotices({ reviewNotices: detail.reviewNotices });
      }
      const pubBtn = dialog.querySelector('#work-player-publish-btn');
      if (pubBtn && typeof openPublishDialog === 'function') {
        pubBtn.onclick = () => {
          const item = {
            key: detail.key || `${detail.taskId}:${detail.index}:${detail.version || 'original'}`,
            taskId: detail.taskId,
            index: detail.index,
            version: detail.version || 'original',
            title: detail.title,
          };
          closePlayer();
          openPublishDialog([item], opener);
        };
      }
    }).catch(() => {
      if (dialog.isConnected) {
        const copyEl = dialog.querySelector('#work-player-copy');
        if (copyEl) copyEl.textContent = '未能读取发布文案。';
      }
    });
  }
}
window.openWorkPlayerModal = openWorkPlayerModal;

document.addEventListener('click', e => {
  const stopBtn = e.target.closest('[data-action="stop-work-inline"]');
  if (stopBtn) {
    e.preventDefault();
    e.stopPropagation();
    stopInlinePlayer(stopBtn.closest('.work-art'));
    return;
  }

  const inlineTrigger = e.target.closest('[data-action="play-work-inline"]');
  if (inlineTrigger) {
    e.preventDefault();
    const art = inlineTrigger.closest('.work-art') || inlineTrigger.closest('.work-card')?.querySelector('.work-art');
    startInlinePlayer(art, {
      taskId: inlineTrigger.dataset.taskId,
      index: Number(inlineTrigger.dataset.index || 0),
      version: inlineTrigger.dataset.version || 'original',
      video: inlineTrigger.dataset.video || '',
      videoPreview: inlineTrigger.dataset.videoPreview || '',
      cover: inlineTrigger.dataset.cover || '',
      coverThumb: inlineTrigger.dataset.coverThumb || '',
    });
    return;
  }

  const trigger = e.target.closest('[data-action="play-work"]');
  if (!trigger) return;
  e.preventDefault();
  openWorkPlayerModal(
    {
      taskId: trigger.dataset.taskId,
      index: Number(trigger.dataset.index || 0),
      version: trigger.dataset.version || 'original',
      title: trigger.dataset.title || '',
      institutionName: trigger.dataset.institution || '',
      personName: trigger.dataset.person || '',
      video: trigger.dataset.video || '',
      videoPreview: trigger.dataset.videoPreview || '',
      cover: trigger.dataset.cover || '',
      coverThumb: trigger.dataset.coverThumb || '',
      package: trigger.dataset.package || '',
      key: trigger.dataset.key || '',
    },
    trigger
  );
});

window.addEventListener('hashchange', () => stopAllInlinePlayers());
