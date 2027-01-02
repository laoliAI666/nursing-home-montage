'use strict';
// Mobile navigation (4 primary tabs + "More" bottom sheet) & responsive chrome sync.
(function () {
  if (typeof paths === 'object' && paths) {
    paths.more = '<circle cx="5" cy="12" r="1.8" fill="currentColor" stroke="none"/><circle cx="12" cy="12" r="1.8" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.8" fill="currentColor" stroke="none"/>';
  }

  const SHORT_LABELS = {
    library: '资料库',
    tasks: '任务',
    works: '成品',
    publish: '发布',
    people: '数字人',
    styles: '风格库',
    settings: '设置',
    admin: '账号',
  };

  const MAX_DIRECT_TABS = 5;
  const PRIMARY_SLOT_COUNT = 4;
  const mobileMq = window.matchMedia('(max-width: 760px)');

  let sheetBackdrop = null;
  let sheetPanel = null;
  let moreTrigger = null;
  let syncing = false;
  let rafId = 0;

  function ensureShortLabels() {
    const nav = document.querySelector('.sidebar nav');
    if (!nav) return;
    nav.querySelectorAll('a[data-nav]').forEach(link => {
      if (!link.querySelector('.nav-short-label')) {
        const key = link.dataset.nav || '';
        const fullText = (link.querySelector('span:nth-of-type(2)')?.textContent || link.getAttribute('aria-label') || '').trim();
        const shortEl = document.createElement('span');
        shortEl.className = 'nav-short-label';
        shortEl.setAttribute('aria-hidden', 'true');
        shortEl.textContent = SHORT_LABELS[key] || fullText.slice(0, 4);
        link.appendChild(shortEl);
      }
      const countEl = link.querySelector('.nav-count');
      if (countEl) {
        const num = Number((countEl.textContent || '').trim());
        const isZero = !Number.isFinite(num) || num <= 0;
        if (countEl.dataset.zero !== String(isZero)) {
          countEl.dataset.zero = String(isZero);
        }
      }
    });
  }

  function ensureMoreTrigger(nav) {
    if (moreTrigger && moreTrigger.isConnected) return moreTrigger;
    moreTrigger = nav.querySelector('#mobile-more-trigger');
    if (!moreTrigger) {
      moreTrigger = document.createElement('button');
      moreTrigger.type = 'button';
      moreTrigger.id = 'mobile-more-trigger';
      moreTrigger.className = 'mobile-more-trigger';
      moreTrigger.setAttribute('aria-haspopup', 'dialog');
      moreTrigger.setAttribute('aria-expanded', 'false');
      moreTrigger.setAttribute('aria-label', '更多功能');
      moreTrigger.innerHTML = `<span class="mobile-more-icon">${typeof icon === 'function' ? icon('more') : '•••'}</span><span class="nav-short-label" aria-hidden="true">更多</span><span class="mobile-more-dot" hidden></span>`;
      moreTrigger.addEventListener('click', () => {
        if (isSheetOpen()) closeSheet();
        else openSheet();
      });
      nav.appendChild(moreTrigger);
    }
    return moreTrigger;
  }

  function ensureSheet() {
    if (sheetBackdrop && sheetPanel) return;
    sheetBackdrop = document.createElement('div');
    sheetBackdrop.id = 'mobile-more-backdrop';
    sheetBackdrop.className = 'mobile-more-backdrop';
    sheetBackdrop.hidden = true;
    sheetBackdrop.addEventListener('click', closeSheet);

    sheetPanel = document.createElement('section');
    sheetPanel.id = 'mobile-more-sheet';
    sheetPanel.className = 'mobile-more-sheet';
    sheetPanel.setAttribute('role', 'dialog');
    sheetPanel.setAttribute('aria-modal', 'true');
    sheetPanel.setAttribute('aria-label', '更多功能');
    sheetPanel.hidden = true;

    document.body.appendChild(sheetBackdrop);
    document.body.appendChild(sheetPanel);
  }

  function isSheetOpen() {
    return Boolean(sheetPanel && !sheetPanel.hidden);
  }

  function getOverflowLinks() {
    const nav = document.querySelector('.sidebar nav');
    if (!nav) return [];
    const visible = [...nav.querySelectorAll('a[data-nav]')].filter(a => !a.hidden);
    if (visible.length <= MAX_DIRECT_TABS) return [];
    return visible.slice(PRIMARY_SLOT_COUNT);
  }

  function renderSheetContent() {
    ensureSheet();
    const overflow = getOverflowLinks();
    const versionText = ($('#skill-version')?.textContent || '').trim();
    const modeText = window.deployMode === 'server' ? '云端团队协作模式' : '本地工作台模式';
    const itemsHtml = overflow.map(link => {
      const key = link.dataset.nav || '';
      const href = link.getAttribute('href') || ('#' + key);
      const label = (link.getAttribute('aria-label') || link.querySelector('span:nth-of-type(2)')?.textContent || key).trim();
      const isCurrent = link.getAttribute('aria-current') === 'page';
      const iconSpan = link.querySelector('[data-icon]');
      const iconHtml = iconSpan ? iconSpan.innerHTML : (typeof icon === 'function' ? icon('grid') : '');
      const hasDot = Boolean(link.querySelector('.nav-dot:not([hidden])'));
      const countEl = link.querySelector('.nav-count');
      const countNum = countEl ? Number((countEl.textContent || '').trim()) : 0;
      const countHtml = countNum > 0 ? `<span class="mobile-sheet-count">${countNum}</span>` : '';
      return `
        <a class="mobile-sheet-item ${isCurrent ? 'is-active' : ''}" href="${E(href)}" data-sheet-nav="${E(key)}" ${isCurrent ? 'aria-current="page"' : ''}>
          <span class="mobile-sheet-icon">${iconHtml}${hasDot ? '<i class="mobile-sheet-dot"></i>' : ''}</span>
          <span class="mobile-sheet-label">${E(label)}</span>
          ${countHtml}
        </a>
      `;
    }).join('');

    const canCheckUpdate = Boolean(window.currentUser && (window.currentUser.isSuperAdmin || window.currentUser.role === 'super_admin'));
    sheetPanel.innerHTML = `
      <div class="mobile-sheet-handle" aria-hidden="true"><span></span></div>
      <div class="mobile-sheet-head">
        <h2>更多功能</h2>
        <button type="button" class="mobile-sheet-close" data-sheet-close aria-label="关闭菜单">${typeof icon === 'function' ? icon('close') : '×'}</button>
      </div>
      <div class="mobile-sheet-grid">${itemsHtml}</div>
      <div class="mobile-sheet-foot">
        ${canCheckUpdate ? `<button type="button" class="mobile-sheet-help" data-upd-action="check-now" data-open-on-update="1" data-sheet-check-update>${typeof icon === 'function' ? icon('refresh') : ''}<span>检查更新</span></button>` : '<span></span>'}
        <span class="mobile-sheet-meta">${versionText && versionText !== '…' ? E(versionText) : ''}</span>
      </div>
    `;

    sheetPanel.querySelector('[data-sheet-close]')?.addEventListener('click', closeSheet);
    sheetPanel.querySelectorAll('[data-sheet-nav]').forEach(el => {
      el.addEventListener('click', () => closeSheet());
    });
    sheetPanel.querySelector('[data-sheet-check-update]')?.addEventListener('click', () => {
      closeSheet();
    });
  }

  function openSheet() {
    renderSheetContent();
    sheetBackdrop.hidden = false;
    sheetPanel.hidden = false;
    requestAnimationFrame(() => {
      sheetBackdrop.classList.add('is-open');
      sheetPanel.classList.add('is-open');
    });
    if (moreTrigger) moreTrigger.setAttribute('aria-expanded', 'true');
  }

  function closeSheet() {
    if (!sheetPanel || !sheetBackdrop) return;
    sheetBackdrop.classList.remove('is-open');
    sheetPanel.classList.remove('is-open');
    sheetBackdrop.hidden = true;
    sheetPanel.hidden = true;
    if (moreTrigger) moreTrigger.setAttribute('aria-expanded', 'false');
  }

  function syncMobileNav() {
    if (syncing) return;
    syncing = true;
    try {
      const nav = document.querySelector('.sidebar nav');
      if (!nav) return;
      ensureShortLabels();
      const allLinks = [...nav.querySelectorAll('a[data-nav]')];
      const visible = allLinks.filter(a => !a.hidden);
      const hasOverflow = visible.length > MAX_DIRECT_TABS;
      const overflowSet = new Set(hasOverflow ? visible.slice(PRIMARY_SLOT_COUNT) : []);

      allLinks.forEach(a => {
        const shouldHide = overflowSet.has(a);
        if (a.classList.contains('mobile-nav-overflow') !== shouldHide) {
          a.classList.toggle('mobile-nav-overflow', shouldHide);
        }
      });

      const trigger = ensureMoreTrigger(nav);
      trigger.hidden = !hasOverflow;

      if (hasOverflow) {
        const activeInOverflow = [...overflowSet].some(a => a.getAttribute('aria-current') === 'page');
        if (activeInOverflow) trigger.setAttribute('aria-current', 'page');
        else trigger.removeAttribute('aria-current');

        const dotInOverflow = [...overflowSet].some(a => Boolean(a.querySelector('.nav-dot:not([hidden])')));
        const dotEl = trigger.querySelector('.mobile-more-dot');
        if (dotEl) dotEl.hidden = !dotInOverflow;
      } else if (isSheetOpen()) {
        closeSheet();
      }

      if (isSheetOpen()) renderSheetContent();
    } finally {
      syncing = false;
    }
  }

  function scheduleSync() {
    cancelAnimationFrame(rafId);
    rafId = requestAnimationFrame(syncMobileNav);
  }

  // Observe nav changes (permissions, counts, active page, setup dot)
  const navEl = document.querySelector('.sidebar nav');
  if (navEl) {
    const obs = new MutationObserver(() => {
      if (!syncing) scheduleSync();
    });
    obs.observe(navEl, {
      childList: true,
      subtree: true,
      characterData: true,
      attributes: true,
      attributeFilter: ['hidden', 'aria-current'],
    });
  }

  window.addEventListener('hashchange', () => {
    closeSheet();
    scheduleSync();
  });

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && isSheetOpen()) closeSheet();
  });

  mobileMq.addEventListener?.('change', e => {
    if (!e.matches) closeSheet();
    scheduleSync();
  });

  // Also sync after updateChrome runs
  if (typeof updateChrome === 'function') {
    const prevUpdateChrome = updateChrome;
    updateChrome = function mobileAwareUpdateChrome() {
      prevUpdateChrome();
      scheduleSync();
    };
  }

  scheduleSync();
})();
