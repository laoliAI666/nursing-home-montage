'use strict';
// Per-video preferences on create form + modal video player for Works / Institution / Task lists.
// Re-editing (cover editing / single revision) has been removed; finished videos are immutable deliverables.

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
    '<details class="per-video-preferences" id="per-video-preferences"><summary>为每条视频补充偏好 <span>可选</span></summary><p class="form-help">单条要求优先于整批偏好；未填写的部分仍按整批偏好制作。</p><div id="video-preference-fields"></div></details>'
  );
  const paint = () => {
    $('#video-preference-fields').innerHTML = Array.from({ length: Number(count.value) }, (_, i) =>
      `<div class="form-group"><label class="field-label" for="video-pref-${i}">第 ${i + 1} 条视频的偏好</label><textarea id="video-pref-${i}" data-video-preference="${i}" rows="2" placeholder="留空沿用整批偏好。例如：这一条着重展示花园散步，封面突出户外生活，口播从子女关心的问题切入。">${E(createDraft.videoPreferences?.[i] || '')}</textarea></div>`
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

// No-op stub so any legacy call sites remain safe while showing zero re-edit actions.
function editActions() {
  return '';
}

const taskBeforeVideo = renderTask;
renderTask = function () {
  taskBeforeVideo();
  const t = state.tasks.find(x => x.id === selectedTask);
  if (!t) return;
  const brief = main.querySelector('.task-brief');
  if (brief) {
    brief.insertAdjacentHTML(
      'beforeend',
      `<h3>逐条偏好</h3>${(t.videoPreferences || []).map((text, i) => `<p>第 ${i + 1} 条：${E(text || '沿用整批偏好与默认规范')}</p>`).join('')}`
    );
  }
};

// Redirect deprecated #video/* edit hashes cleanly back to #works
const renderBeforeVideo = render;
render = function () {
  if (location.hash.split('/')[0] === '#video') {
    history.replaceState(null, '', '#works');
    notify('成品再次编辑功能已移除，如需新版本请新建制作任务');
  }
  delete main.dataset.surface;
  renderBeforeVideo();
};

// ---------------------------------------------------------------------------
// Unified Modal Video Player — plays in-place without leaving the list page
// ---------------------------------------------------------------------------
function formatVideoDuration(sec) {
  const n = Number(sec);
  if (!Number.isFinite(n) || n <= 0) return '';
  const m = Math.floor(n / 60);
  const s = Math.round(n % 60);
  return m > 0 ? `${m} 分 ${String(s).padStart(2, '0')} 秒` : `${s} 秒`;
}

function workPlayerTriggerAttrs(meta) {
  return [
    'data-action="play-work"',
    `data-task-id="${E(meta.taskId || '')}"`,
    `data-index="${E(String(meta.index ?? 0))}"`,
    `data-version="${E(meta.version || 'original')}"`,
    `data-title="${E(meta.title || '')}"`,
    `data-institution="${E(meta.institutionName || '')}"`,
    `data-person="${E(meta.personName || '')}"`,
    `data-video="${E(meta.video || '')}"`,
    `data-cover="${E(meta.cover || '')}"`,
    `data-package="${E(meta.package || '')}"`,
    `data-key="${E(meta.key || '')}"`,
  ].join(' ');
}
window.workPlayerTriggerAttrs = workPlayerTriggerAttrs;

function openWorkPlayerModal(meta, opener) {
  const existing = document.querySelector('dialog.work-player-dialog');
  if (existing) existing.close();

  const taskId = String(meta.taskId || '');
  const index = Number(meta.index || 0);
  const version = String(meta.version || 'original');
  const isRef = taskId === 'reference';
  const title = meta.title || (isRef ? '已认可的项目样片' : '成品视频');
  const videoSrc = meta.video || (isRef ? '/media/reference/video' : '');
  const coverSrc = meta.cover || (isRef ? '/media/reference/cover' : '');
  const pkgSrc = meta.package || '';
  const videoDownload = videoSrc ? `${videoSrc}${videoSrc.includes('?') ? '&' : '?'}download=1` : '';
  const canPublish = !isRef && (!window.hasAnyPerm || window.hasAnyPerm('publish.create_private', 'publish.create_public'));

  const dialog = document.createElement('dialog');
  dialog.className = 'work-player-dialog';
  dialog.setAttribute('aria-label', title);
  dialog.innerHTML = `
    <div class="work-player-shell">
      <div class="work-player-stage">
        <video class="work-player-video" controls autoplay playsinline preload="metadata"
          ${coverSrc ? `poster="${E(coverSrc)}"` : ''}
          ${videoSrc ? `src="${E(videoSrc)}"` : ''}></video>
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
          ${pkgSrc ? `<a class="secondary" id="work-player-pkg" href="${E(pkgSrc)}" download>${icon('download')} 下载发布包</a>` : ''}
          ${videoDownload ? `<a class="secondary" id="work-player-dl-video" href="${E(videoDownload)}" download>${icon('download')} 下载视频</a>` : ''}
          ${coverSrc && !isRef ? `<a class="secondary" id="work-player-dl-cover" href="${E(coverSrc)}" download>下载封面</a>` : ''}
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

  // Hydrate full detail (copy text, duration, review notices, exact media URLs)
  if (taskId) {
    const detailUrl = `/api/products/${encodeURIComponent(taskId)}/${index}/detail` +
      (version && !isRef ? `?version=${encodeURIComponent(version)}` : '');
    api(detailUrl).then(detail => {
      if (!dialog.isConnected) return;
      if (detail.title) dialog.querySelector('#work-player-title').textContent = detail.title;
      const metaParts = [detail.institutionName, detail.personName, formatVideoDuration(detail.duration)].filter(Boolean);
      dialog.querySelector('#work-player-meta').textContent = metaParts.join(' · ');
      if (!videoSrc && detail.video && videoEl) {
        videoEl.src = detail.video;
        if (detail.cover) videoEl.poster = detail.cover;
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
      cover: trigger.dataset.cover || '',
      package: trigger.dataset.package || '',
      key: trigger.dataset.key || '',
    },
    trigger
  );
});
