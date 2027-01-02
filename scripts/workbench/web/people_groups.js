'use strict';
(function () {
  const MODAL_GROUPS_PAGE_SIZE = 8;

  const pgState = {
    activeFilter: 'all', // 'all' | 'ungrouped' | groupId
    query: '',
    batchMode: false,
    batchSelected: new Set(),
    lastCreatedGroupId: '',
  };

  function personGroupsList() {
    return Array.isArray(state?.config?.personGroups) ? state.config.personGroups : [];
  }

  function personGroupById(gid) {
    return personGroupsList().find(g => g.id === gid) || null;
  }

  function personGroupIdsOf(person) {
    if (!person || !Array.isArray(person.groupIds)) return [];
    const valid = new Set(personGroupsList().map(g => g.id));
    return person.groupIds.filter(id => valid.has(id));
  }

  function membersOfGroup(gid) {
    const people = state?.config?.people || [];
    return people.filter(p => personGroupIdsOf(p).includes(gid));
  }

  function ungroupedPeopleList() {
    const people = state?.config?.people || [];
    return people.filter(p => personGroupIdsOf(p).length === 0);
  }

  function matchesPersonSearch(person, rawQuery) {
    const q = String(rawQuery || '').trim().toLowerCase();
    if (!q) return true;
    const hay = [
      person.name || '',
      person.social_media_name || '',
      person.voice_dialect ? (typeof dialectLabel === 'function' ? dialectLabel(person.voice_dialect, true) : person.voice_dialect) : '',
    ].join(' ').toLowerCase();
    return hay.includes(q);
  }

  function buildCompactPagerHtml(currentPage, totalPages) {
    if (totalPages <= 1) return '';
    const parts = [];
    parts.push(`<button type="button" class="pg-pager-btn" data-pg-page="${currentPage - 1}" ${currentPage <= 1 ? 'disabled' : ''}>上一页</button>`);
    for (let i = 1; i <= totalPages; i++) {
      parts.push(`<button type="button" class="pg-pager-btn ${i === currentPage ? 'is-active' : ''}" data-pg-page="${i}">${i}</button>`);
    }
    parts.push(`<button type="button" class="pg-pager-btn" data-pg-page="${currentPage + 1}" ${currentPage >= totalPages ? 'disabled' : ''}>下一页</button>`);
    return parts.join('');
  }

  function findDuplicateGroup(rawName, excludeId) {
    const key = String(rawName || '').trim().toLowerCase();
    if (!key) return null;
    return personGroupsList().find(g => g.name.toLowerCase() === key && (!excludeId || g.id !== excludeId)) || null;
  }

  function openGroupModal(mode, targetGroupId) {
    const isRename = mode === 'rename';
    const currentGroup = isRename ? personGroupById(targetGroupId) : null;
    if (isRename && !currentGroup) return;

    let modalPage = 1;
    const dlg = document.createElement('dialog');
    dlg.className = 'pg-dialog';
    const close = () => {
      if (dlg.open) dlg.close();
      dlg.remove();
    };

    dlg.innerHTML = `
      <div class="pg-dialog-head">
        <h2>${isRename ? '重命名分组' : '新建分组'}</h2>
        <button type="button" class="pg-dialog-close" data-pg-close aria-label="关闭">${icon('close')}</button>
      </div>
      <form class="pg-dialog-form" novalidate>
        <div class="pg-dialog-body">
          <div class="pg-field">
            <label for="pg-modal-name">分组名称</label>
            <input id="pg-modal-name" class="input" type="text" maxlength="24" autocomplete="off" placeholder="输入分组名称" value="${E(currentGroup ? currentGroup.name : '')}">
            <p class="pg-field-error" id="pg-modal-error" role="alert"></p>
          </div>
          <div class="pg-existing-box">
            <div class="pg-existing-head">
              <span><strong>已有分组</strong>（<span id="pg-existing-count">0</span>）</span>
              <span id="pg-existing-page-label"></span>
            </div>
            <div class="pg-existing-grid" id="pg-existing-grid"></div>
            <div class="pg-pager" id="pg-existing-pager" style="justify-content:flex-end"></div>
          </div>
        </div>
        <div class="pg-dialog-foot">
          <button type="button" class="secondary" data-pg-close>取消</button>
          <button type="submit" class="primary" id="pg-modal-submit">${isRename ? '保存' : '确定创建'}</button>
        </div>
      </form>
    `;

    const inputEl = dlg.querySelector('#pg-modal-name');
    const errEl = dlg.querySelector('#pg-modal-error');
    const submitBtn = dlg.querySelector('#pg-modal-submit');
    const countEl = dlg.querySelector('#pg-existing-count');
    const pageLabelEl = dlg.querySelector('#pg-existing-page-label');
    const gridEl = dlg.querySelector('#pg-existing-grid');
    const pagerEl = dlg.querySelector('#pg-existing-pager');

    function validate(showEmptyError) {
      const raw = inputEl.value;
      const trimmed = raw.trim();
      const dup = findDuplicateGroup(trimmed, isRename ? currentGroup.id : '');
      let msg = '';
      if (!trimmed) {
        msg = showEmptyError ? '请输入分组名称。' : '';
      } else if (trimmed.length > 24) {
        msg = '分组名称最多 24 个字。';
      } else if (dup) {
        msg = `已有同名分组「${dup.name}」，不允许重复创建。`;
      }
      errEl.textContent = msg;
      inputEl.classList.toggle('is-error', Boolean(msg));
      submitBtn.disabled = !trimmed || trimmed.length > 24 || Boolean(dup);
      return { trimmed, dup, valid: Boolean(trimmed && trimmed.length <= 24 && !dup) };
    }

    function renderExisting(dup) {
      const list = personGroupsList();
      countEl.textContent = String(list.length);
      const totalPages = Math.max(1, Math.ceil(list.length / MODAL_GROUPS_PAGE_SIZE));
      if (dup) {
        const dupIdx = list.findIndex(g => g.id === dup.id);
        if (dupIdx >= 0) modalPage = Math.floor(dupIdx / MODAL_GROUPS_PAGE_SIZE) + 1;
      }
      if (modalPage > totalPages) modalPage = totalPages;
      pageLabelEl.textContent = totalPages > 1 ? `第 ${modalPage} / ${totalPages} 页` : '';

      if (!list.length) {
        gridEl.innerHTML = '<div class="pg-existing-empty">暂无分组</div>';
        pagerEl.innerHTML = '';
        return;
      }
      const start = (modalPage - 1) * MODAL_GROUPS_PAGE_SIZE;
      const slice = list.slice(start, start + MODAL_GROUPS_PAGE_SIZE);
      gridEl.innerHTML = slice.map(g => {
        const isDup = dup && dup.id === g.id;
        const isCur = isRename && g.id === currentGroup.id;
        const rightText = isDup ? '重名' : (isCur ? '当前' : `${membersOfGroup(g.id).length}人`);
        return `<div class="pg-existing-item ${isDup ? 'is-dup' : ''}"><span>${E(g.name)}</span><span>${E(rightText)}</span></div>`;
      }).join('');

      pagerEl.innerHTML = buildCompactPagerHtml(modalPage, totalPages);
      pagerEl.querySelectorAll('[data-pg-page]').forEach(btn => {
        btn.onclick = () => {
          const next = Number(btn.dataset.pgPage);
          if (next >= 1 && next <= totalPages && next !== modalPage) {
            modalPage = next;
            renderExisting(findDuplicateGroup(inputEl.value, isRename ? currentGroup.id : ''));
          }
        };
      });
    }

    const sync = (showEmpty) => {
      const res = validate(showEmpty);
      renderExisting(res.dup);
      return res;
    };

    inputEl.addEventListener('input', () => sync(false));
    dlg.querySelectorAll('[data-pg-close]').forEach(b => { b.onclick = close; });
    dlg.addEventListener('click', e => { if (e.target === dlg) close(); });

    dlg.querySelector('form').addEventListener('submit', async e => {
      e.preventDefault();
      const res = sync(true);
      if (!res.valid) {
        inputEl.focus();
        return;
      }
      await busy(submitBtn, async () => {
        try {
          const payload = isRename
            ? { action: 'rename', id: currentGroup.id, name: res.trimmed }
            : { action: 'create', name: res.trimmed };
          const out = await api('/api/people/groups', payload);
          if (out?.config) state.config = out.config;
          if (!isRename && out?.group?.id) {
            // Keep user's current filter unchanged; remember newly created group for batch dropdown default.
            pgState.lastCreatedGroupId = out.group.id;
          }
          close();
          notify(isRename ? `已重命名为「${res.trimmed}」` : `已新建分组「${res.trimmed}」`);
          renderPeople();
        } catch (err) {
          errEl.textContent = err.message || '保存失败';
          inputEl.classList.add('is-error');
        }
      });
    });

    document.body.appendChild(dlg);
    dlg.showModal();
    sync(false);
    inputEl.focus();
    if (isRename) inputEl.select();
  }

  function openDeleteGroupModal(groupId) {
    const group = personGroupById(groupId);
    if (!group) return;
    const count = membersOfGroup(group.id).length;
    const dlg = document.createElement('dialog');
    dlg.className = 'pg-dialog is-compact';
    const close = () => {
      if (dlg.open) dlg.close();
      dlg.remove();
    };
    dlg.innerHTML = `
      <div class="pg-dialog-head">
        <h2>删除分组</h2>
        <button type="button" class="pg-dialog-close" data-pg-close aria-label="关闭">${icon('close')}</button>
      </div>
      <div class="pg-dialog-body">
        <p style="margin:0;font-size:14px;line-height:1.7">确认删除分组「<strong>${E(group.name)}</strong>」（当前 ${count} 位数字人）？仅删除分组，不会删除数字人。</p>
        <p class="pg-field-error" id="pg-del-error" role="alert"></p>
      </div>
      <div class="pg-dialog-foot">
        <button type="button" class="secondary" data-pg-close>取消</button>
        <button type="button" class="secondary pg-btn is-danger" id="pg-del-confirm" style="min-height:38px;padding:0 18px;font-size:13px">确认删除</button>
      </div>
    `;
    dlg.querySelectorAll('[data-pg-close]').forEach(b => { b.onclick = close; });
    dlg.addEventListener('click', e => { if (e.target === dlg) close(); });
    const confirmBtn = dlg.querySelector('#pg-del-confirm');
    const errEl = dlg.querySelector('#pg-del-error');
    confirmBtn.onclick = async () => {
      await busy(confirmBtn, async () => {
        try {
          const out = await api('/api/people/groups', { action: 'delete', id: group.id });
          if (out?.config) state.config = out.config;
          if (pgState.activeFilter === group.id) pgState.activeFilter = 'all';
          if (pgState.lastCreatedGroupId === group.id) pgState.lastCreatedGroupId = '';
          close();
          notify(`已删除分组「${group.name}」`);
          renderPeople();
        } catch (err) {
          errEl.textContent = err.message || '删除失败';
        }
      });
    };
    document.body.appendChild(dlg);
    dlg.showModal();
  }

  function toggleBatchPerson(pid) {
    if (!pid) return;
    if (pgState.batchSelected.has(pid)) pgState.batchSelected.delete(pid);
    else pgState.batchSelected.add(pid);
    paintPeopleGroupToolbar();
    applyPeopleGridFilterAndBadges();
  }

  function exitBatchMode() {
    pgState.batchMode = false;
    pgState.batchSelected.clear();
    main.classList.remove('pg-batch-active');
    // Restore card checkboxes back to unchecked (acceptance.js delete state is untouched & clean)
    main.querySelectorAll('.people-grid .person-card .manage-selection input[type="checkbox"]').forEach(cb => {
      cb.checked = false;
    });
    main.querySelectorAll('.people-grid .pg-fallback-bar').forEach(el => el.remove());
  }

  function ensureGridBatchDelegation(grid) {
    if (!grid || grid.dataset.pgBatchBound === '1') return;
    grid.dataset.pgBatchBound = '1';
    // Capture click inside .people-grid while in batchMode so BOTH clicking the existing
    // top-left "选择" checkbox AND clicking anywhere on the card drive ONE unified selection state.
    grid.addEventListener('click', e => {
      if (!pgState.batchMode) return;
      const card = e.target.closest('.person-card');
      if (!card || card.hidden) return;
      const pid = card.dataset.personId || card.querySelector('[data-action="edit-person"]')?.dataset?.id || '';
      if (!pid) return;
      e.stopImmediatePropagation();
      if (e.target.matches('input[type="checkbox"]')) {
        // Browser already toggled e.target.checked before dispatching click; do NOT call preventDefault()
        // or the browser will roll back e.target.checked after dispatch finishes.
        if (e.target.checked) pgState.batchSelected.add(pid);
        else pgState.batchSelected.delete(pid);
        paintPeopleGroupToolbar();
        applyPeopleGridFilterAndBadges();
        return;
      }
      e.preventDefault();
      toggleBatchPerson(pid);
    }, true);
    grid.addEventListener('change', e => {
      if (!pgState.batchMode) return;
      const card = e.target.closest('.person-card');
      if (!card) return;
      const pid = card.dataset.personId || card.querySelector('[data-action="edit-person"]')?.dataset?.id || '';
      if (!pid) return;
      e.stopImmediatePropagation();
      if (e.target.matches('input[type="checkbox"]')) {
        e.target.checked = pgState.batchSelected.has(pid);
      }
    }, true);
  }

  function applyPeopleGridFilterAndBadges() {
    const grid = main.querySelector('.people-grid');
    if (!grid) return;
    ensureGridBatchDelegation(grid);

    const people = state?.config?.people || [];
    const byId = new Map(people.map(p => [p.id, p]));
    const groups = personGroupsList();
    if (!groups.length && pgState.batchMode) {
      exitBatchMode();
    }
    main.classList.toggle('pg-batch-active', pgState.batchMode);
    if (pgState.activeFilter !== 'all' && pgState.activeFilter !== 'ungrouped' && !personGroupById(pgState.activeFilter)) {
      pgState.activeFilter = 'all';
    }

    let visibleCount = 0;
    const cards = [...grid.querySelectorAll('.person-card')];
    cards.forEach(card => {
      const editBtn = card.querySelector('[data-action="edit-person"]');
      const pid = editBtn?.dataset?.id || card.dataset.personId || '';
      if (!pid) return;
      card.dataset.personId = pid;
      const person = byId.get(pid);
      if (!person) return;

      const gids = personGroupIdsOf(person);
      let passGroup = true;
      if (pgState.activeFilter === 'ungrouped') passGroup = gids.length === 0;
      else if (pgState.activeFilter !== 'all') passGroup = gids.includes(pgState.activeFilter);
      const passSearch = matchesPersonSearch(person, pgState.query);
      const show = passGroup && passSearch;
      card.hidden = !show;
      if (show) visibleCount++;

      // Render group badges inside .person-card-content right before styles line
      const content = card.querySelector('.person-card-content');
      if (content) {
        let tagsWrap = content.querySelector('.person-card-groups');
        if (!tagsWrap) {
          tagsWrap = document.createElement('div');
          tagsWrap.className = 'person-card-groups';
          const stylesEl = content.querySelector('.person-card-styles');
          if (stylesEl) content.insertBefore(tagsWrap, stylesEl);
          else content.appendChild(tagsWrap);
        }
        const matchedGroups = gids.map(id => groups.find(g => g.id === id)).filter(Boolean);
        tagsWrap.innerHTML = matchedGroups.length
          ? matchedGroups.map(g => `<span class="pg-tag">${E(g.name)}</span>`).join('')
          : '<span class="pg-tag is-muted">未分组</span>';
      }

      // Unified single-checkbox selection in batchMode: reuse existing .manage-item-bar checkbox
      const checked = pgState.batchSelected.has(pid);
      card.classList.toggle('pg-selectable', pgState.batchMode);
      card.classList.toggle('pg-batch-checked', pgState.batchMode && checked);
      const existingCb = card.querySelector('.manage-item-bar .manage-selection input[type="checkbox"]');
      let fallbackBar = card.querySelector('.pg-fallback-bar');
      if (pgState.batchMode) {
        if (existingCb) {
          if (fallbackBar) fallbackBar.remove();
          existingCb.checked = checked;
        } else {
          if (!fallbackBar) {
            fallbackBar = document.createElement('div');
            fallbackBar.className = 'pg-fallback-bar';
            fallbackBar.innerHTML = `<label class="manage-selection"><input type="checkbox" aria-label="选择${E(person.name)}"><span>选择</span></label>`;
            card.prepend(fallbackBar);
          }
          const fcb = fallbackBar.querySelector('input[type="checkbox"]');
          if (fcb) fcb.checked = checked;
        }
      } else if (fallbackBar) {
        fallbackBar.remove();
      }
    });

    const addBtn = grid.querySelector('.add-person');
    if (addBtn) {
      addBtn.hidden = pgState.batchMode || pgState.activeFilter !== 'all' || Boolean(pgState.query.trim());
    }

    let emptyEl = grid.querySelector('.pg-empty');
    if (visibleCount === 0) {
      if (!emptyEl) {
        emptyEl = document.createElement('div');
        emptyEl.className = 'pg-empty';
        grid.appendChild(emptyEl);
      }
      emptyEl.textContent = pgState.query.trim()
        ? `无匹配「${pgState.query.trim()}」的数字人`
        : '该分组暂无数字人';
    } else if (emptyEl) {
      emptyEl.remove();
    }
  }

  function paintPeopleGroupToolbar() {
    let bar = main.querySelector('#pg-people-toolbar');
    const grid = main.querySelector('.people-grid');
    if (!grid) return;
    if (!bar) {
      bar = document.createElement('section');
      bar.id = 'pg-people-toolbar';
      bar.className = 'pg-toolbar';
      grid.parentNode.insertBefore(bar, grid);
    }

    const groups = personGroupsList();
    const hasGroups = groups.length > 0;
    const people = state?.config?.people || [];
    if (!hasGroups && pgState.batchMode) {
      exitBatchMode();
    }
    if (pgState.activeFilter !== 'all' && pgState.activeFilter !== 'ungrouped' && !personGroupById(pgState.activeFilter)) {
      pgState.activeFilter = 'all';
    }
    const isCustom = pgState.activeFilter !== 'all' && pgState.activeFilter !== 'ungrouped';
    const activeGroup = isCustom ? personGroupById(pgState.activeFilter) : null;

    // Preserve search input focus if currently focused
    const wasSearchFocused = document.activeElement?.id === 'pg-people-search';
    const selStart = wasSearchFocused ? document.activeElement.selectionStart : null;

    const pillItems = [
      { id: 'all', name: '全部', count: people.length },
      ...groups.map(g => ({ id: g.id, name: g.name, count: membersOfGroup(g.id).length })),
      { id: 'ungrouped', name: '未分组', count: ungroupedPeopleList().length },
    ];

    const prevTarget = bar.querySelector('#pg-batch-target')?.value || '';
    const preferredTarget = isCustom
      ? pgState.activeFilter
      : (prevTarget && personGroupById(prevTarget)
        ? prevTarget
        : (pgState.lastCreatedGroupId && personGroupById(pgState.lastCreatedGroupId)
          ? pgState.lastCreatedGroupId
          : (groups[0]?.id || '')));

    bar.innerHTML = `
      <div class="pg-toolbar-top">
        <div class="pg-pills" role="tablist" aria-label="数字人分组">
          ${pillItems.map(it => `<button type="button" class="pg-pill ${pgState.activeFilter === it.id ? 'is-active' : ''}" data-pg-filter="${E(it.id)}"><span>${E(it.name)}</span><span class="pg-pill-count">${it.count}</span></button>`).join('')}
        </div>
        <div class="pg-toolbar-controls">
          <div class="pg-search-wrap">
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>
            <input id="pg-people-search" class="pg-search-input" type="text" placeholder="搜索数字人" value="${E(pgState.query)}">
            <button type="button" class="pg-search-clear" id="pg-people-search-clear" ${pgState.query ? '' : 'hidden'} aria-label="清空搜索">✕</button>
          </div>
          <button type="button" class="pg-btn ${pgState.batchMode ? 'is-active' : ''}" id="pg-toggle-batch" ${hasGroups ? '' : 'disabled title="请先新建分组"'}>${pgState.batchMode ? '退出批量' : '批量分组'}</button>
          <button type="button" class="pg-btn is-primary" id="pg-open-create">+ 新建分组</button>
        </div>
      </div>
      ${activeGroup ? `
        <div class="pg-group-meta-bar">
          <span class="pg-group-meta-title">${E(activeGroup.name)}（${membersOfGroup(activeGroup.id).length} 位）</span>
          <div class="pg-group-meta-actions">
            <button type="button" class="pg-btn is-sm" id="pg-open-rename">重命名</button>
            <button type="button" class="pg-btn is-sm is-danger" id="pg-open-delete">删除分组</button>
          </div>
        </div>
      ` : ''}
      <div class="pg-batch-bar" id="pg-batch-bar" ${pgState.batchMode ? '' : 'hidden'}>
        <div class="pg-batch-left">
          <span class="pg-batch-count">已选 <strong>${pgState.batchSelected.size}</strong> 位</span>
          <button type="button" class="pg-batch-link" id="pg-batch-all">全选当前</button>
          <button type="button" class="pg-batch-link" id="pg-batch-none">清空</button>
        </div>
        <span class="pg-batch-divider" aria-hidden="true"></span>
        <div class="pg-batch-right">
          <span class="pg-batch-select-label">目标分组</span>
          <div class="pg-batch-select-wrap">
            <select class="pg-batch-select" id="pg-batch-target" data-compact data-search="false" aria-label="目标分组">
              ${groups.map(g => `<option value="${E(g.id)}" ${g.id === preferredTarget ? 'selected' : ''}>${E(g.name)}</option>`).join('')}
            </select>
          </div>
          <button type="button" class="pg-btn is-sm is-primary" id="pg-batch-add" ${pgState.batchSelected.size ? '' : 'disabled'}>加入分组</button>
          <button type="button" class="pg-btn is-sm is-danger" id="pg-batch-remove" ${activeGroup ? '' : 'hidden'} ${pgState.batchSelected.size ? '' : 'disabled'}>移出当前组</button>
          <button type="button" class="pg-btn is-sm" id="pg-batch-done">完成</button>
        </div>
      </div>
    `;
    if (pgState.batchMode && typeof refreshControls === 'function') {
      refreshControls();
    }

    // Bind filter pills
    bar.querySelectorAll('[data-pg-filter]').forEach(btn => {
      btn.onclick = () => {
        pgState.activeFilter = btn.dataset.pgFilter;
        paintPeopleGroupToolbar();
        applyPeopleGridFilterAndBadges();
      };
    });

    // Bind search
    const searchEl = bar.querySelector('#pg-people-search');
    const clearEl = bar.querySelector('#pg-people-search-clear');
    if (searchEl) {
      searchEl.oninput = () => {
        pgState.query = searchEl.value;
        if (clearEl) clearEl.hidden = !pgState.query;
        applyPeopleGridFilterAndBadges();
      };
      if (wasSearchFocused) {
        searchEl.focus();
        if (selStart != null) searchEl.setSelectionRange(selStart, selStart);
      }
    }
    if (clearEl) {
      clearEl.onclick = () => {
        pgState.query = '';
        if (searchEl) searchEl.value = '';
        clearEl.hidden = true;
        applyPeopleGridFilterAndBadges();
        searchEl?.focus();
      };
    }

    // Bind group CRUD modals
    const createBtn = bar.querySelector('#pg-open-create');
    if (createBtn) createBtn.onclick = () => openGroupModal('create', '');
    const renameBtn = bar.querySelector('#pg-open-rename');
    if (renameBtn && activeGroup) renameBtn.onclick = () => openGroupModal('rename', activeGroup.id);
    const deleteBtn = bar.querySelector('#pg-open-delete');
    if (deleteBtn && activeGroup) deleteBtn.onclick = () => openDeleteGroupModal(activeGroup.id);

    // Bind batch controls
    const toggleBatchBtn = bar.querySelector('#pg-toggle-batch');
    if (toggleBatchBtn) {
      toggleBatchBtn.onclick = () => {
        if (!personGroupsList().length) return;
        if (pgState.batchMode) {
          exitBatchMode();
        } else {
          pgState.batchMode = true;
          pgState.batchSelected.clear();
          main.classList.add('pg-batch-active');
        }
        paintPeopleGroupToolbar();
        applyPeopleGridFilterAndBadges();
      };
    }
    const batchDoneBtn = bar.querySelector('#pg-batch-done');
    if (batchDoneBtn) {
      batchDoneBtn.onclick = () => {
        exitBatchMode();
        paintPeopleGroupToolbar();
        applyPeopleGridFilterAndBadges();
      };
    }
    const batchAllBtn = bar.querySelector('#pg-batch-all');
    if (batchAllBtn) {
      batchAllBtn.onclick = () => {
        main.querySelectorAll('.people-grid .person-card:not([hidden])').forEach(card => {
          if (card.dataset.personId) pgState.batchSelected.add(card.dataset.personId);
        });
        paintPeopleGroupToolbar();
        applyPeopleGridFilterAndBadges();
      };
    }
    const batchNoneBtn = bar.querySelector('#pg-batch-none');
    if (batchNoneBtn) {
      batchNoneBtn.onclick = () => {
        pgState.batchSelected.clear();
        paintPeopleGroupToolbar();
        applyPeopleGridFilterAndBadges();
      };
    }

    async function submitBatch(mode, groupId, triggerBtn) {
      if (!pgState.batchSelected.size) {
        notify('请先勾选至少一位数字人');
        return;
      }
      if (!groupId) {
        notify('请先新建分组');
        return;
      }
      const peopleIds = [...pgState.batchSelected];
      await busy(triggerBtn, async () => {
        try {
          const out = await api('/api/people/groups', { action: 'assign', id: groupId, peopleIds, mode });
          if (out?.config) state.config = out.config;
          const gName = out?.group?.name || personGroupById(groupId)?.name || '';
          pgState.batchSelected.clear();
          notify(mode === 'add' ? `已将 ${peopleIds.length} 位数字人加入「${gName}」` : `已将 ${peopleIds.length} 位数字人移出「${gName}」`);
          paintPeopleGroupToolbar();
          applyPeopleGridFilterAndBadges();
        } catch (err) {
          notify(err.message || '分组更新失败');
        }
      });
    }

    const batchAddBtn = bar.querySelector('#pg-batch-add');
    if (batchAddBtn) {
      batchAddBtn.onclick = () => {
        const gid = bar.querySelector('#pg-batch-target')?.value || '';
        submitBatch('add', gid, batchAddBtn);
      };
    }
    const batchRemoveBtn = bar.querySelector('#pg-batch-remove');
    if (batchRemoveBtn && activeGroup) {
      batchRemoveBtn.onclick = () => submitBatch('remove', activeGroup.id, batchRemoveBtn);
    }
  }

  window.addEventListener('hashchange', () => {
    const nextRoute = (location.hash.slice(1) || 'library').split('/')[0];
    if (nextRoute !== 'people' && (pgState.batchMode || main.classList.contains('pg-batch-active'))) {
      exitBatchMode();
    }
  });

  // Wrap renderPeople to attach group toolbar & card badges cleanly without cluttering app.js
  if (typeof renderPeople === 'function') {
    const baseRenderPeople = renderPeople;
    renderPeople = function () {
      baseRenderPeople();
      // Keep page heading crisp without instructional copy clutter
      const headSub = main.querySelector('.page-heading p');
      if (headSub) headSub.hidden = true;
      paintPeopleGroupToolbar();
      applyPeopleGridFilterAndBadges();
      // Sync once more after acceptance.js enhanceManagement() injects .manage-item-bar
      requestAnimationFrame(() => {
        if (route === 'people') applyPeopleGridFilterAndBadges();
      });
    };
  }

  // Export shared helpers for queue.js (Create Task page)
  window.personGroupsApi = {
    list: personGroupsList,
    byId: personGroupById,
    groupIdsOf: personGroupIdsOf,
    membersOf: membersOfGroup,
    matchesSearch: matchesPersonSearch,
    buildPagerHtml: buildCompactPagerHtml,
  };
})();
