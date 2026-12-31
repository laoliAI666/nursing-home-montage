'use strict';

// Official Baidu Netdisk (百度网盘开放平台) OAuth settings, directory picker,
// one-step new institution import & live background download progress banner.

(function () {
  const ACTIVE_STATUSES = new Set(['queued', 'scanning', 'downloading', 'importing']);
  const dismissedJobs = new Map(); // institutionId -> jobSignature
  const seenActiveJobs = new Set();
  let baiduPollTimer = null;

  function bpState() {
    return (state && state.baiduPan) || { configured: false, authorized: false };
  }

  function bpImports() {
    return Array.isArray(state && state.baiduPanImports) ? state.baiduPanImports : [];
  }

  function bpFormatBytes(n) {
    const num = Number(n) || 0;
    if (num >= 1024 ** 3) return (num / 1024 ** 3).toFixed(2) + ' GB';
    if (num >= 1024 ** 2) return (num / 1024 ** 2).toFixed(1) + ' MB';
    if (num >= 1024) return Math.round(num / 1024) + ' KB';
    return num + ' B';
  }

  function bpFormatSpeed(bps) {
    const num = Number(bps) || 0;
    if (num <= 0) return '';
    return bpFormatBytes(num) + '/s';
  }

  function bpJobSig(job) {
    if (!job) return '';
    return [job.id, job.status, job.completedAt || 0, job.error || ''].join(':');
  }

  function bpLatestForInstitution(instId) {
    const jobs = bpImports().filter(j => j.institutionId === instId);
    if (!jobs.length) return null;
    const active = jobs.find(j => ACTIVE_STATUSES.has(j.status));
    if (active) return active;
    const latest = jobs[0];
    if (!latest) return null;
    // Show recently finished/failed jobs until dismissed (within 6 hours)
    if (dismissedJobs.get(instId) === bpJobSig(latest)) return null;
    const age = (Date.now() / 1000) - (latest.completedAt || latest.updatedAt || 0);
    if (age > 6 * 3600) return null;
    return latest;
  }

  function bpSpinner() {
    return typeof prepSpinnerSvg === 'function'
      ? prepSpinnerSvg()
      : '<span class="bp-spin" aria-hidden="true">⟳</span>';
  }

  function bpKindLabel(item) {
    if (item.isDir) return item.isArchive ? '已导入归档' : '文件夹';
    if (item.kind === 'video') return '视频';
    if (item.kind === 'image') return '照片';
    if (item.kind === 'text') return '文档';
    return '暂不支持';
  }

  // =========================================================================
  // 1. Settings Page Card — Baidu Netdisk OAuth Binding
  // =========================================================================

  function baiduPanSettingsCardHtml() {
    const bp = bpState();
    const statusBadge = bp.authorized
      ? (bp.isSvip ? badge('已绑定 · SVIP 极速', '') : badge(`已绑定 · ${bp.vipLabel || '非 SVIP'}`, 'warn'))
      : (bp.configured ? badge('待授权绑定', 'warn') : badge('未配置', 'neutral'));

    const statusBar = bp.authorized ? `
      <div class="baidu-pan-status-bar">
        <div class="baidu-pan-status-main">
          <div class="baidu-pan-status-row">
            ${statusBadge}
            <strong>${E(bp.accountName || '已授权账号')}</strong>
            ${bp.isSvip ? '' : '<span class="subtle">非 SVIP 账号通过官方接口下载会限速，建议绑定 1 个团队 SVIP 账号</span>'}
          </div>
          <div class="baidu-pan-status-row">
            <span class="subtle">运营转存目录：</span>
            <span class="baidu-pan-path-pill" id="bp-display-path">${E(bp.displayPath || '')}</span>
            <button type="button" class="text-button" id="bp-copy-path">复制路径</button>
          </div>
        </div>
        <div class="baidu-pan-actions" style="margin-top:0">
          <button type="button" class="secondary" id="bp-test-btn">${icon('retry')} 检测连通性</button>
          <button type="button" class="secondary" id="bp-disconnect-btn">解除绑定</button>
        </div>
      </div>` : `
      <div class="baidu-pan-status-bar">
        <div class="baidu-pan-status-main">
          <div class="baidu-pan-status-row">${statusBadge}<strong>绑定 1 个团队百度网盘账号，即可在机构建档和补素材时后台直拉</strong></div>
          <span class="subtle">走百度网盘官方开放平台通道（无需下载到本地再上传；受官方沙盒限制，运营需把分享链接转存到「我的应用数据/&lt;应用目录&gt;」）。</span>
        </div>
      </div>`;

    return `
      <section class="panel baidu-pan-card" id="baidu-pan-settings-section">
        <div class="settings-section-heading">
          <span>${icon('folder')}</span>
          <div>
            <h2>百度网盘导入通道</h2>
            <p>打通百度网盘开放平台后，运营转存机构资料到应用目录，工作台后台高速拉取并自动触发素材整理。</p>
          </div>
        </div>
        ${statusBar}
        <div class="baidu-pan-steps">
          <div class="baidu-pan-step">
            <div class="baidu-pan-step-head"><span class="baidu-pan-step-num">1</span><strong>填写开放平台应用凭据</strong></div>
            <div class="baidu-pan-grid">
              <div class="form-group" style="margin-bottom:0">
                <label class="field-label" for="bp-app-dir">应用目录名（与开放平台应用名一致）</label>
                <input class="input" id="bp-app-dir" type="text" value="${E(bp.appDir || '')}" placeholder="例如：数智CLP" autocomplete="off">
              </div>
              <div class="form-group" style="margin-bottom:0">
                <label class="field-label" for="bp-app-key">AppKey</label>
                <input class="input" id="bp-app-key" type="text" value="" placeholder="${bp.appKeyConfigured ? '已保存（' + E(bp.appKeyMasked) + '），留空保持不变' : '粘贴开放平台 AppKey'}" autocomplete="off">
              </div>
              <div class="form-group" style="margin-bottom:0">
                <label class="field-label" for="bp-secret-key">SecretKey</label>
                <input class="input" id="bp-secret-key" type="password" value="" placeholder="${bp.secretKeyConfigured ? '已保存，留空保持不变' : '粘贴开放平台 SecretKey'}" autocomplete="new-password">
              </div>
            </div>
            <div class="switch-row" style="margin-top:10px">
              <label for="bp-default-archive">导入成功后默认将所选网盘目录移入「_已导入」归档</label>
              <input class="switch" type="checkbox" id="bp-default-archive" ${bp.defaultArchiveAfterImport !== false ? 'checked' : ''}>
            </div>
            <div class="baidu-pan-actions">
              <button type="button" class="secondary" id="bp-save-config-btn">${icon('save')} 保存应用配置</button>
              <span class="form-help" style="margin:0">凭据保存在本地加密受限文件（secrets.json），不进入代码仓库。</span>
            </div>
          </div>

          <div class="baidu-pan-step">
            <div class="baidu-pan-step-head"><span class="baidu-pan-step-num">2</span><strong>${bp.authorized ? '重新授权或更换绑定账号' : '授权绑定百度网盘账号'}</strong></div>
            <p class="form-help" style="margin:0">点击下方按钮登录团队百度网盘（推荐 SVIP）并同意授权，页面会显示一串授权码，复制粘贴到输入框即可完成绑定。</p>
            <div class="baidu-pan-code-row">
              <a class="secondary" id="bp-open-auth-link" href="${E(bp.authorizeUrl || '#')}" target="_blank" rel="noreferrer" ${bp.configured ? '' : 'aria-disabled="true" style="pointer-events:none;opacity:.5"'}>打开百度授权页 ${icon('arrow-up-right')}</a>
              <input class="input" id="bp-auth-code" type="text" placeholder="粘贴百度页面显示的授权码（code）" autocomplete="off" ${bp.configured ? '' : 'disabled'}>
              <button type="button" class="primary" id="bp-authorize-btn" ${bp.configured ? '' : 'disabled'}>完成授权绑定</button>
            </div>
          </div>
        </div>
        <div id="bp-settings-feedback" style="margin-top:10px"></div>
      </section>
    `;
  }

  function bindBaiduPanSettingsCard() {
    const section = $('#baidu-pan-settings-section');
    if (!section) return;
    const feedback = $('#bp-settings-feedback');

    const copyBtn = $('#bp-copy-path');
    if (copyBtn) {
      copyBtn.onclick = async () => {
        const text = bpState().displayPath || '';
        if (!text) return;
        try {
          await navigator.clipboard.writeText(text);
          notify('已复制转存目录路径：' + text);
        } catch {
          notify('请手动复制：' + text);
        }
      };
    }

    const saveBtn = $('#bp-save-config-btn');
    if (saveBtn) {
      saveBtn.onclick = () => busy(saveBtn, async () => {
        feedback.innerHTML = '';
        try {
          const payload = {
            appDir: ($('#bp-app-dir')?.value || '').trim(),
            appKey: ($('#bp-app-key')?.value || '').trim(),
            secretKey: ($('#bp-secret-key')?.value || '').trim(),
            defaultArchiveAfterImport: Boolean($('#bp-default-archive')?.checked),
          };
          await api('/api/settings/baidu-pan/config', payload);
          await refresh(false);
          if (route === 'settings') renderSettings();
          notify('百度网盘应用配置已保存，请继续完成第 2 步授权绑定');
        } catch (err) {
          feedback.innerHTML = `<p class="inline-error">${E(err.message)}</p>`;
          notify(err.message, true);
        }
      });
    }

    const authBtn = $('#bp-authorize-btn');
    if (authBtn) {
      authBtn.onclick = () => busy(authBtn, async () => {
        feedback.innerHTML = '';
        try {
          const code = ($('#bp-auth-code')?.value || '').trim();
          const res = await api('/api/settings/baidu-pan/authorize', { code });
          await refresh(false);
          if (route === 'settings') renderSettings();
          const s = res.settings || {};
          const note = res.dirNote ? `（${res.dirNote}）` : '';
          notify(`已成功绑定百度网盘账号「${s.accountName || '已授权'}」· ${s.vipLabel || ''}${note}`);
        } catch (err) {
          feedback.innerHTML = `<p class="inline-error">${E(err.message)}</p>`;
          notify(err.message, true);
        }
      });
    }

    const testBtn = $('#bp-test-btn');
    if (testBtn) {
      testBtn.onclick = () => busy(testBtn, async () => {
        feedback.innerHTML = '';
        try {
          const res = await api('/api/settings/baidu-pan/test', { ensureDir: true });
          await refresh(false);
          if (route === 'settings') renderSettings();
          const s = res.settings || {};
          const msg = `连接正常：${s.accountName || '已授权'} · ${s.vipLabel || ''}${res.dirNote ? ' · ' + res.dirNote : ''}`;
          notify(msg);
          const fb = $('#bp-settings-feedback');
          if (fb) fb.innerHTML = `<p class="saved-mark">${E(msg)}</p>`;
        } catch (err) {
          feedback.innerHTML = `<p class="inline-error">${E(err.message)}</p>`;
          notify(err.message, true);
        }
      });
    }

    const discBtn = $('#bp-disconnect-btn');
    if (discBtn) {
      discBtn.onclick = async () => {
        const ok = await window.uiConfirm({
          title: '解除百度网盘绑定',
          message: '确定解除当前百度网盘账号绑定吗？已导入到机构资料库的素材不受影响。',
          confirmLabel: '确认解除',
          danger: true,
        });
        if (!ok) return;
        await busy(discBtn, async () => {
          try {
            await api('/api/settings/baidu-pan/disconnect', {});
            await refresh(false);
            if (route === 'settings') renderSettings();
            notify('已解除百度网盘绑定');
          } catch (err) {
            feedback.innerHTML = `<p class="inline-error">${E(err.message)}</p>`;
            notify(err.message, true);
          }
        });
      };
    }
  }

  const settingsBeforeBaiduPan = renderSettings;
  renderSettings = function () {
    settingsBeforeBaiduPan();
    const anchor = $('#publish-settings-section') || $('#cover-header')?.closest('section.panel');
    if (anchor && !$('#baidu-pan-settings-section')) {
      anchor.insertAdjacentHTML('beforebegin', baiduPanSettingsCardHtml());
      bindBaiduPanSettingsCard();
    }
  };

  // =========================================================================
  // 2. Directory Picker Modal
  // =========================================================================

  function openBaiduPanPicker({ title, confirmLabel, initialPaths = [], initialArchive = null, onConfirm }) {
    const bp = bpState();
    if (!bp.authorized) {
      notify('尚未绑定百度网盘，请先在「设置 → 百度网盘导入通道」完成授权', true);
      return;
    }

    const existing = $('#baidu-pan-picker-dialog');
    if (existing) existing.remove();

    const dialog = document.createElement('dialog');
    dialog.id = 'baidu-pan-picker-dialog';
    dialog.className = 'baidu-pan-dialog';
    dialog.innerHTML = `
      <div class="baidu-pan-dialog-inner">
        <div class="baidu-pan-dialog-head">
          <div>
            <h2>${E(title || '选择百度网盘机构资料')}</h2>
            <p>请先在百度网盘把机构资料转存到 <strong>${E(bp.displayPath || '')}</strong> 下，然后在此勾选文件夹或文件。</p>
          </div>
          <button type="button" class="text-button" data-bp-close aria-label="关闭">关闭</button>
        </div>
        <div class="baidu-pan-dialog-toolbar">
          <div class="baidu-pan-crumbs" id="bp-picker-crumbs"></div>
          <div class="baidu-pan-dialog-tools-right">
            <input type="search" id="bp-picker-filter" placeholder="筛选当前目录…" aria-label="筛选当前目录">
            <button type="button" class="secondary" id="bp-picker-refresh">${icon('retry')} 刷新</button>
          </div>
        </div>
        <div class="baidu-pan-list-wrap" id="bp-picker-list">
          <div class="baidu-pan-empty">正在读取百度网盘目录…</div>
        </div>
        <div class="baidu-pan-dialog-foot">
          <div class="baidu-pan-foot-left">
            <span id="bp-picker-summary">尚未选择目录或文件</span>
            <label>
              <input type="checkbox" id="bp-picker-archive" ${(initialArchive ?? bp.defaultArchiveAfterImport !== false) ? 'checked' : ''}>
              导入成功后自动把所选网盘目录移入「_已导入」
            </label>
          </div>
          <div class="baidu-pan-foot-actions">
            <button type="button" class="secondary" data-bp-close>取消</button>
            <button type="button" class="primary" id="bp-picker-confirm" disabled>${E(confirmLabel || '确定选择')}</button>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(dialog);

    let currentPath = bp.rootPath || '';
    let currentData = null;
    let filterText = '';
    const selected = new Map(); // path -> { path, name, isDir }
    for (const p of initialPaths) {
      const clean = String(p || '').trim();
      if (clean) {
        selected.set(clean, { path: clean, name: clean.split('/').filter(Boolean).pop() || clean, isDir: true });
      }
    }

    const closeDialog = () => {
      dialog.close();
      dialog.remove();
    };

    dialog.querySelectorAll('[data-bp-close]').forEach(btn => {
      btn.onclick = closeDialog;
    });
    dialog.addEventListener('cancel', e => {
      e.preventDefault();
      closeDialog();
    });

    function updateSummary() {
      const summary = $('#bp-picker-summary');
      const confirmBtn = $('#bp-picker-confirm');
      const count = selected.size;
      if (!count) {
        summary.textContent = '请勾选 1 个或多个机构文件夹 / 素材文件';
        confirmBtn.disabled = true;
      } else {
        const names = [...selected.values()].map(x => x.name);
        const preview = names.length <= 2 ? names.join('、') : `${names.slice(0, 2).join('、')} 等 ${names.length} 项`;
        summary.textContent = `已选 ${count} 项：${preview}`;
        confirmBtn.disabled = false;
      }
    }

    function paintList() {
      const listEl = $('#bp-picker-list');
      const crumbsEl = $('#bp-picker-crumbs');
      if (!currentData) return;

      crumbsEl.innerHTML = (currentData.breadcrumbs || []).map((c, idx, arr) => {
        const isLast = idx === arr.length - 1;
        return `${idx > 0 ? '<span class="sep">/</span>' : ''}<button type="button" data-bp-crumb="${E(c.path)}" ${isLast ? 'aria-current="location"' : ''}>${E(c.label)}</button>`;
      }).join('');

      crumbsEl.querySelectorAll('[data-bp-crumb]').forEach(btn => {
        btn.onclick = () => {
          const target = btn.dataset.bpCrumb;
          if (target && target !== currentPath) loadDir(target);
        };
      });

      const tokens = filterText.trim().toLowerCase().split(/\s+/).filter(Boolean);
      const items = (currentData.items || []).filter(item => {
        if (!tokens.length) return true;
        const name = (item.name || '').toLowerCase();
        return tokens.every(tok => name.includes(tok));
      });

      if (currentData.dirMissing) {
        listEl.innerHTML = `<div class="baidu-pan-empty"><strong>应用目录尚未创建或为空</strong>请在百度网盘 App / 网页端将机构资料转存到「${E(bp.displayPath || '')}」，然后点击右上角「刷新」。</div>`;
        return;
      }
      if (!items.length) {
        listEl.innerHTML = `<div class="baidu-pan-empty"><strong>${tokens.length ? '没有匹配的文件或文件夹' : '当前目录是空的'}</strong>${tokens.length ? '试试更短的关键词。' : '可以把机构分享链接转存到这里，然后点击「刷新」。'}</div>`;
        return;
      }

      listEl.innerHTML = items.map(item => {
        const checked = selected.has(item.path);
        const disabled = !item.isDir && !item.supported;
        const kindTag = item.isArchive
          ? '<span class="baidu-pan-kind-tag is-archive">已导入归档</span>'
          : disabled
            ? `<span class="baidu-pan-kind-tag is-unsupported" title="${E(item.skipReason || '')}">跳过</span>`
            : `<span class="baidu-pan-kind-tag">${E(bpKindLabel(item))}</span>`;
        const sizeText = item.isDir ? '' : `<span>${bpFormatBytes(item.size)}</span>`;
        return `
          <div class="baidu-pan-item ${checked ? 'is-selected' : ''} ${disabled ? 'is-disabled' : ''}" data-bp-row="${E(item.path)}">
            <input type="checkbox" class="baidu-pan-item-check" data-bp-check="${E(item.path)}" ${checked ? 'checked' : ''} ${disabled ? 'disabled' : ''}>
            <div class="baidu-pan-item-name">
              <span>${item.isDir ? icon('folder') : icon(item.kind === 'video' ? 'video' : item.kind === 'image' ? 'image' : 'text')}</span>
              ${item.isDir
                ? `<button type="button" class="baidu-pan-dir-btn" data-bp-open="${E(item.path)}" title="进入文件夹：${E(item.name)}">${E(item.name)}</button>`
                : `<span class="baidu-pan-file-name" title="${E(item.name)}">${E(item.name)}</span>`}
            </div>
            <div class="baidu-pan-item-meta">
              ${kindTag}
              ${sizeText}
            </div>
          </div>
        `;
      }).join('');

      listEl.querySelectorAll('[data-bp-open]').forEach(btn => {
        btn.onclick = () => loadDir(btn.dataset.bpOpen);
      });
      listEl.querySelectorAll('[data-bp-check]').forEach(cb => {
        cb.onchange = () => {
          const p = cb.dataset.bpCheck;
          const item = (currentData.items || []).find(x => x.path === p);
          if (!item) return;
          if (cb.checked) {
            selected.set(p, { path: p, name: item.name, isDir: item.isDir });
          } else {
            selected.delete(p);
          }
          cb.closest('.baidu-pan-item')?.classList.toggle('is-selected', cb.checked);
          updateSummary();
        };
      });
    }

    async function loadDir(path) {
      const changed = path !== currentPath;
      currentPath = path;
      if (changed && filterText) {
        filterText = '';
        const filterEl = $('#bp-picker-filter');
        if (filterEl) filterEl.value = '';
      }
      const listEl = $('#bp-picker-list');
      listEl.innerHTML = '<div class="baidu-pan-empty">正在读取百度网盘目录…</div>';
      try {
        currentData = await api('/api/baidu-pan/list?path=' + encodeURIComponent(path || ''));
        paintList();
      } catch (err) {
        listEl.innerHTML = `<div class="baidu-pan-empty"><strong>读取百度网盘目录失败</strong>${E(err.message)}</div>`;
      }
    }

    $('#bp-picker-filter').oninput = e => {
      filterText = e.target.value || '';
      paintList();
    };
    $('#bp-picker-refresh').onclick = () => loadDir(currentPath);
    $('#bp-picker-confirm').onclick = async () => {
      const btn = $('#bp-picker-confirm');
      const items = [...selected.values()];
      const archiveAfterImport = Boolean($('#bp-picker-archive')?.checked);
      await busy(btn, async () => {
        const shouldClose = await onConfirm({
          paths: items.map(x => x.path),
          items,
          archiveAfterImport,
        });
        if (shouldClose !== false) closeDialog();
      });
    };

    updateSummary();
    dialog.showModal();
    loadDir(currentPath);
  }

  // =========================================================================
  // 3. New Institution Page — One-step Baidu Pan directory selection
  // =========================================================================

  function baiduPanNewInstitutionBlock() {
    const bp = bpState();
    const sel = newInstitution.baiduPan;
    const hasSel = Boolean(sel && Array.isArray(sel.paths) && sel.paths.length);

    if (!bp.authorized) {
      return `
        <div class="import-source-item baidu-pan-source-wrap">
          <button type="button" class="source-select import-source-card baidu-pan-source-select is-disabled" data-action="new-institution-baidu-pan" disabled>
            <span class="source-icon">${icon('cloud')}</span>
            <span class="source-content">
              <span class="source-title-row">
                <strong>从百度网盘选择机构目录</strong>
                <span class="badge neutral">未绑定</span>
              </span>
              <small>请联系管理员先在「设置 → 百度网盘导入通道」完成一次官方授权</small>
            </span>
            ${icon('settings')}
          </button>
        </div>
      `;
    }

    const label = hasSel
      ? (sel.names.length === 1 ? `已选百度网盘：${sel.names[0]}` : `已选百度网盘：${sel.names.slice(0, 2).join('、')}`)
      : '从百度网盘选择机构目录';
    const badgeHtml = hasSel
      ? `<span class="badge">已选 ${sel.paths.length} 项</span>`
      : '<span class="badge">推荐</span>';
    const sub = hasSel
      ? `建档后自动由服务器后台拉取（${bp.isSvip ? 'SVIP 极速通道' : '官方接口'}）并启动素材整理 · 点击可修改`
      : `直接从「${bp.displayPath || '我的应用数据'}」后台拉取，无需下载到本地再上传`;

    return `
      <div class="import-source-item baidu-pan-source-wrap">
        <button type="button" class="source-select import-source-card baidu-pan-source-select ${hasSel ? 'is-selected' : ''}" data-action="new-institution-baidu-pan">
          <span class="source-icon">${icon('cloud')}</span>
          <span class="source-content">
            <span class="source-title-row">
              <strong>${E(label)}</strong>
              ${badgeHtml}
            </span>
            <small>${E(sub)}</small>
          </span>
          ${icon(hasSel ? 'check' : 'plus')}
        </button>
        ${hasSel ? `
          <div class="import-source-meta baidu-pan-selected-meta">
            <label>
              <input type="checkbox" id="bp-new-archive" ${sel.archiveAfterImport !== false ? 'checked' : ''}>
              导入完成后移入网盘「_已导入」
            </label>
            <button type="button" class="text-button" data-action="clear-new-institution-baidu-pan">清除网盘选择</button>
          </div>
        ` : ''}
      </div>
    `;
  }

  function combinedImportSummaryHtml() {
    const hasLocal = Boolean(newInstitution.folder) && !(importing && uploadTarget === 'institution-new');
    const bpPaths = newInstitution.baiduPan?.paths;
    const hasBaidu = Boolean(Array.isArray(bpPaths) && bpPaths.length);
    if (!hasLocal || !hasBaidu) return '';
    const localCount = newInstitution.localMeta?.count;
    const localPart = localCount ? `本地素材（${localCount} 个文件）` : '本地文件夹';
    return `<p class="import-sources-summary">${icon('check')}<span>已同时选择百度网盘（${bpPaths.length} 项）与${localPart}，建档后将自动合并入库，同名内容不会重复。</span></p>`;
  }

  const renderInstitutionNewBeforeBaiduPan = renderInstitutionNew;
  renderInstitutionNew = function () {
    renderInstitutionNewBeforeBaiduPan();
    const form = $('#new-institution-form');
    if (!form) return;
    const sourcesStack = form.querySelector('#new-institution-sources');
    if (sourcesStack && !sourcesStack.querySelector('.baidu-pan-source-wrap')) {
      sourcesStack.insertAdjacentHTML('afterbegin', baiduPanNewInstitutionBlock());
    }
    const sourcesGroup = form.querySelector('#new-institution-sources-group');
    if (sourcesGroup && !sourcesGroup.querySelector('.import-sources-summary')) {
      const summary = combinedImportSummaryHtml();
      if (summary) sourcesGroup.insertAdjacentHTML('beforeend', summary);
    }

    const archCheck = $('#bp-new-archive');
    if (archCheck && newInstitution.baiduPan) {
      archCheck.onchange = () => {
        newInstitution.baiduPan.archiveAfterImport = archCheck.checked;
      };
    }

    // Rebind submit to support Baidu Pan + local folder combined or standalone creation
    form.onsubmit = async e => {
      e.preventDefault();
      $('#new-institution-error').textContent = '';
      if (importing) {
        $('#new-institution-error').textContent = '本地素材正在上传中，请等待上传完成后再建立档案';
        return;
      }
      await busy(form.querySelector('[type=submit]'), async () => {
        try {
          if (typeof syncNewInstitutionForm === 'function') syncNewInstitutionForm();
          const formData = Object.fromEntries(new FormData(form));
          const payload = {
            name: formData.name ?? newInstitution.name ?? '',
            address: formData.address ?? newInstitution.address ?? '',
            description: formData.description ?? newInstitution.description ?? '',
          };
          const hasLocal = Boolean(newInstitution.folder);
          if (hasLocal) payload.folder = newInstitution.folder;
          const hasBaidu = Boolean(newInstitution.baiduPan && Array.isArray(newInstitution.baiduPan.paths) && newInstitution.baiduPan.paths.length);
          if (hasBaidu) {
            payload.baiduPan = {
              paths: newInstitution.baiduPan.paths,
              archiveAfterImport: newInstitution.baiduPan.archiveAfterImport !== false,
            };
          }
          const result = await api('/api/library', payload);
          institutionCache.set(result.id, result);
          newInstitution = {};
          await refresh(false);
          if (result.baiduPanImport) {
            seenActiveJobs.add(result.baiduPanImport.id);
            ensureBaiduPanPolling();
            setRoute('institution/' + result.id);
            notify(hasLocal
              ? '机构档案已建立，本地素材已入库，正在后台从百度网盘拉取其余素材'
              : '机构档案已建立，正在后台从百度网盘拉取素材');
          } else {
            setRoute('institution/' + result.id);
            notify(hasLocal ? '机构档案已建立，本地素材已入库' : '机构档案已建立，可以继续补充资料');
          }
        } catch (err) {
          $('#new-institution-error').textContent = err.message;
        }
      });
    };
  };

  // =========================================================================
  // 4. Institution Detail — Import Button & Live Progress Banner
  // =========================================================================

  function baiduPanBannerHtml(instId) {
    const job = bpLatestForInstitution(instId);
    if (!job) return '';

    const isActive = ACTIVE_STATUSES.has(job.status);
    let badgeHtml = badge('网盘导入', 'neutral');
    let headline = '百度网盘素材拉取';
    let detail = job.phaseText || '';
    let extra = '';
    let actions = '';

    if (isActive) {
      badgeHtml = badge(job.status === 'scanning' ? '扫描中' : job.status === 'importing' ? '入库中' : `拉取中 ${job.percent || 0}%`, 'warn');
      headline = job.totalFiles > 0
        ? `正在从百度网盘拉取素材（${job.downloadedFiles || 0}/${job.totalFiles}）`
        : '正在连接百度网盘并扫描目录…';
      const parts = [];
      if (job.totalBytes > 0) parts.push(`${bpFormatBytes(job.downloadedBytes)} / ${bpFormatBytes(job.totalBytes)}`);
      const spd = bpFormatSpeed(job.speedBps);
      if (spd) parts.push(spd);
      if (job.currentFile) parts.push(`当前：${job.currentFile}`);
      if (job.skippedDuplicate > 0) parts.push(`已跳过 ${job.skippedDuplicate} 个未变化文件`);
      detail = parts.join(' · ') || job.phaseText || '正在准备下载…';
      extra = `<div class="baidu-pan-banner-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${job.percent || 0}"><span style="width:${Math.max(4, job.percent || 0)}%"></span></div>`;
      if (!job.isSvip && job.status === 'downloading') {
        extra += '<p class="baidu-pan-banner-warn">当前绑定账号非 SVIP，官方下载通道可能限速，支持后台挂机拉取，可先切换处理其他工作。</p>';
      }
      if (job.status !== 'importing') {
        actions = `<button type="button" class="secondary" data-action="cancel-baidu-pan-import" data-job-id="${E(job.id)}">取消导入</button>`;
      }
    } else if (job.status === 'completed') {
      badgeHtml = badge('网盘导入完成', '');
      headline = job.phaseText || '百度网盘素材导入完成';
      const parts = [];
      if (job.skippedUnsupported > 0) parts.push(`已跳过 ${job.skippedUnsupported} 个非素材文件`);
      if (job.completedAt) parts.push('完成于 ' + dateText(job.completedAt));
      detail = parts.join(' · ') || '新增素材已自动进入后台整理队列。';
      if (Array.isArray(job.warnings) && job.warnings.length) {
        extra = job.warnings.map(w => `<p class="baidu-pan-banner-warn">${E(w)}</p>`).join('');
      }
      actions = `<button type="button" class="text-button" data-action="dismiss-baidu-pan-banner" data-institution="${E(instId)}" data-sig="${E(bpJobSig(job))}">关闭提示</button>`;
    } else if (job.status === 'cancelled') {
      badgeHtml = badge('已取消', 'neutral');
      headline = '百度网盘导入已取消';
      detail = '临时文件已清理，可随时重新选择目录导入。';
      actions = `<button type="button" class="text-button" data-action="dismiss-baidu-pan-banner" data-institution="${E(instId)}" data-sig="${E(bpJobSig(job))}">关闭提示</button>`;
    } else {
      badgeHtml = badge('网盘导入失败', 'error');
      headline = '百度网盘素材拉取未完成';
      detail = job.phaseText || '';
      extra = job.error ? `<p class="baidu-pan-banner-error">${E(job.error)}</p>` : '';
      actions = `<button type="button" class="text-button" data-action="dismiss-baidu-pan-banner" data-institution="${E(instId)}" data-sig="${E(bpJobSig(job))}">关闭提示</button>`;
    }

    return `
      <section class="baidu-pan-banner is-${E(job.status)}" id="baidu-pan-banner-${E(instId)}" aria-label="百度网盘导入进度">
        <div class="baidu-pan-banner-main">
          <div class="baidu-pan-banner-head">${isActive ? bpSpinner() : ''}${badgeHtml}<strong>${E(headline)}</strong></div>
          <p class="baidu-pan-banner-detail">${E(detail)}</p>
          ${extra}
        </div>
        <div class="baidu-pan-banner-actions">${actions}</div>
      </section>
    `;
  }

  const materialSectionBeforeBaiduPan = materialSection;
  materialSection = function (x) {
    let html = materialSectionBeforeBaiduPan(x);
    const bp = bpState();
    const btnTitle = bp.authorized
      ? `从「${bp.displayPath}」后台拉取素材`
      : '请先在设置页绑定百度网盘账号';
    const bpCls = bp.authorized ? 'primary' : 'secondary';
    const bpBtn = `<button class="${bpCls}" data-action="add-baidu-pan" data-id="${E(x.id)}" title="${E(btnTitle)}" ${bp.authorized ? '' : 'disabled'}>${icon('cloud')} 百度网盘导入</button>`;
    if (bp.authorized) {
      html = html.replace(
        `<button class="primary" data-action="add-files" data-id="${x.id}">${icon('plus')} 添加素材</button>`,
        bpBtn + `<button class="secondary" data-action="add-files" data-id="${x.id}">${icon('upload')} 本地添加素材</button>`
      );
    } else {
      html = html.replace(
        '<button class="primary" data-action="add-files"',
        bpBtn + '<button class="primary" data-action="add-files"'
      );
    }
    const banner = baiduPanBannerHtml(x.id);
    if (banner) {
      if (html.includes('<section class="prep-banner')) {
        html = html.replace('<section class="prep-banner', banner + '<section class="prep-banner');
      } else {
        html = html.replace('<div class="file-filter">', banner + '<div class="file-filter">');
      }
    }
    return html;
  };

  // Library cards chip when an institution is actively downloading from Baidu Pan
  const libraryCardsBeforeBaiduPan = libraryCards;
  libraryCards = function () {
    const html = libraryCardsBeforeBaiduPan();
    const items = state.institutions.filter(x => (x.name + ' ' + x.address).toLowerCase().includes(libraryQuery.toLowerCase()));
    if (!items.length) return html;
    const activeMap = new Map();
    for (const j of bpImports()) {
      if (ACTIVE_STATUSES.has(j.status) && !activeMap.has(j.institutionId)) {
        activeMap.set(j.institutionId, j);
      }
    }
    if (!activeMap.size) return html;
    const wrap = document.createElement('div');
    wrap.innerHTML = html;
    const cards = wrap.querySelectorAll('.institution-card');
    cards.forEach((card, idx) => {
      const inst = items[idx];
      const job = inst && activeMap.get(inst.id);
      if (!job) return;
      const counts = card.querySelector('.material-counts');
      if (counts) {
        const text = job.totalFiles > 0 ? `网盘拉取中 ${job.percent || 0}%` : '网盘扫描中…';
        counts.insertAdjacentHTML('afterend', `<div class="institution-prep-chip is-running">${bpSpinner()}<span>${E(text)}</span></div>`);
      }
    });
    return wrap.innerHTML;
  };

  // =========================================================================
  // 5. Polling & Live UI Sync
  // =========================================================================

  function ensureBaiduPanPolling() {
    const hasActive = bpImports().some(j => ACTIVE_STATUSES.has(j.status));
    if (hasActive && !baiduPollTimer) {
      baiduPollTimer = setInterval(() => {
        if (!document.hidden) refresh(true);
      }, 1500);
    } else if (!hasActive && baiduPollTimer) {
      clearInterval(baiduPollTimer);
      baiduPollTimer = null;
    }
  }

  async function syncBaiduPanState(prevImports) {
    const current = bpImports();
    const prevMap = new Map((prevImports || []).map(j => [j.id, j]));
    let completedCurrentInstitution = false;

    for (const job of current) {
      if (ACTIVE_STATUSES.has(job.status)) {
        seenActiveJobs.add(job.id);
      } else if (seenActiveJobs.has(job.id)) {
        seenActiveJobs.delete(job.id);
        institutionCache.delete(job.institutionId);
        if (job.status === 'completed') {
          notify(`「${job.institutionName || '机构'}」${job.phaseText || '百度网盘素材导入完成'}`);
          if (route === 'institution' && institutionId === job.institutionId) {
            completedCurrentInstitution = true;
          }
        } else if (job.status === 'failed') {
          notify(`「${job.institutionName || '机构'}」网盘导入失败：${job.error || '未知错误'}`, true);
        }
      }
    }

    ensureBaiduPanPolling();

    const changed = JSON.stringify(prevImports || []) !== JSON.stringify(current);
    if (!changed && !completedCurrentInstitution) return;

    if (route === 'library' && $('#library-cards')) {
      $('#library-cards').innerHTML = libraryCards();
    } else if (route === 'institution' && institutionId) {
      if (completedCurrentInstitution) {
        try {
          const fresh = await getInstitution(institutionId, true);
          if (route === 'institution' && institutionId === fresh.id) {
            paintInstitution(fresh, location.hash.split('/')[2] || 'materials');
          }
        } catch {}
      } else {
        const cached = institutionCache.get(institutionId);
        const tab = location.hash.split('/')[2] || 'materials';
        if (cached && tab === 'materials') {
          paintInstitution(cached, 'materials');
        }
      }
    }
  }

  const refreshBeforeBaiduPan = refresh;
  refresh = async function (paint = true, force = false) {
    const prevImports = bpImports();
    await refreshBeforeBaiduPan(paint, force);
    if (paint) {
      await syncBaiduPanState(prevImports);
    } else {
      ensureBaiduPanPolling();
    }
  };

  // =========================================================================
  // 6. Global Action Click Handlers
  // =========================================================================

  document.addEventListener('click', async e => {
    const btn = e.target.closest('[data-action]');
    if (!btn) return;
    const action = btn.dataset.action;

    if (action === 'new-institution-baidu-pan') {
      if (typeof syncNewInstitutionForm === 'function') syncNewInstitutionForm();
      openBaiduPanPicker({
        title: '选择百度网盘机构资料目录',
        confirmLabel: '确认选择',
        initialPaths: newInstitution.baiduPan?.paths || [],
        initialArchive: newInstitution.baiduPan?.archiveAfterImport,
        onConfirm: ({ paths, items, archiveAfterImport }) => {
          newInstitution.baiduPan = {
            paths,
            names: items.map(x => x.name),
            archiveAfterImport,
          };
          // Auto-fill institution name from first selected folder if user hasn't typed one yet
          const nameInput = $('#new-institution-name');
          const currentName = (nameInput ? nameInput.value : newInstitution.name || '').trim();
          if (!currentName && items[0]?.name) {
            newInstitution.name = items[0].name.replace(/\.[^.]+$/, '');
          }
          renderInstitutionNew();
          notify(`已选择 ${paths.length} 项网盘资料，点击「建立机构档案」即可建档并后台拉取`);
        },
      });
      return;
    }

    if (action === 'clear-new-institution-baidu-pan') {
      if (typeof syncNewInstitutionForm === 'function') syncNewInstitutionForm();
      delete newInstitution.baiduPan;
      renderInstitutionNew();
      return;
    }

    if (action === 'add-baidu-pan') {
      const targetInstId = btn.dataset.id || institutionId;
      if (!targetInstId) return;
      openBaiduPanPicker({
        title: '从百度网盘补充机构素材',
        confirmLabel: '开始后台拉取导入',
        onConfirm: async ({ paths, archiveAfterImport }) => {
          try {
            const job = await api(`/api/library/${targetInstId}/import/baidu-pan`, {
              paths,
              archiveAfterImport,
            });
            seenActiveJobs.add(job.id);
            dismissedJobs.delete(targetInstId);
            await refresh(true);
            notify('已启动后台拉取，下载完成后将自动整理素材');
          } catch (err) {
            notify(err.message, true);
            return false;
          }
        },
      });
      return;
    }

    if (action === 'cancel-baidu-pan-import') {
      const jobId = btn.dataset.jobId;
      if (!jobId) return;
      await busy(btn, async () => {
        try {
          await api(`/api/baidu-pan/imports/${jobId}/cancel`, {});
          await refresh(true);
          notify('正在取消百度网盘导入…');
        } catch (err) {
          notify(err.message, true);
        }
      });
      return;
    }

    if (action === 'dismiss-baidu-pan-banner') {
      const iid = btn.dataset.institution;
      const sig = btn.dataset.sig;
      if (iid && sig) {
        dismissedJobs.set(iid, sig);
        const banner = $(`#baidu-pan-banner-${iid}`);
        if (banner) banner.remove();
      }
    }
  });
})();
