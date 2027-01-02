'use strict';
// One shared interaction and visual system for every form and audio preview.
paths.search='<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>';
paths['chevron-down']='<path d="m6 9 6 6 6-6"/>';
paths.pause='<path d="M9 5v14M15 5v14"/>';
paths.spinner='<path d="M21 12a9 9 0 1 1-6.219-8.56"/>';
paths.volume='<path d="m11 5-6 4H2v6h3l6 4zM15 8a6 6 0 0 1 0 8M18 5a10 10 0 0 1 0 14"/>';
paths.muted='<path d="m11 5-6 4H2v6h3l6 4zM16 9l5 6M21 9l-5 6"/>';
const styledSelects=new WeakMap(),styledAudio=new WeakMap(),styledDisclosures=new WeakSet();let activeSelect=null,controlFrame;
const nativeSelectValue=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value');
const nativeSelectIndex=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'selectedIndex');
function closeSelect(focus=false){if(!activeSelect)return;const open=activeSelect;activeSelect=null;open.popup.remove();open.button.setAttribute('aria-expanded','false');open.button.removeAttribute('aria-activedescendant');if(focus&&open.button.isConnected)open.button.focus();}
function selectLabel(select){return select.getAttribute('aria-label')||[...(select.labels||[])].map(x=>x.textContent.trim()).join(' ')||select.getAttribute('title')||'选择选项';}
function syncSelect(select,ui){const option=select.selectedOptions[0];const text=option?.textContent||'请选择';if(ui.value.textContent!==text)ui.value.textContent=text;if(ui.button.disabled!==select.disabled)ui.button.disabled=select.disabled;const label=selectLabel(select);if(ui.button.getAttribute('aria-label')!==label)ui.button.setAttribute('aria-label',label);ui.button.setAttribute('aria-required',String(select.required));ui.wrap.classList.toggle('is-disabled',select.disabled);ui.wrap.classList.toggle('is-compact',select.hasAttribute('data-compact'));ui.wrap.hidden=select.hidden;}
function enhanceSelect(select){
  if(select.multiple||select.size>1||select.hasAttribute('data-native-select'))return;
  if(styledSelects.has(select)){syncSelect(select,styledSelects.get(select));return;}
  const wrap=document.createElement('div');wrap.className='field-select'+(select.hasAttribute('data-compact')?' is-compact':'');select.before(wrap);wrap.append(select);select.classList.add('field-select-source');select.tabIndex=-1;select.setAttribute('aria-hidden','true');
  const button=document.createElement('button');button.type='button';button.className='select-trigger';button.setAttribute('role','combobox');button.setAttribute('aria-haspopup','listbox');button.setAttribute('aria-expanded','false');button.innerHTML='<span class="select-value"></span>'+icon('chevron-down');wrap.append(button);
  const ui={wrap,button,value:button.querySelector('.select-value')};styledSelects.set(select,ui);syncSelect(select,ui);
  if(nativeSelectValue?.set&&nativeSelectValue?.get){try{Object.defineProperty(select,'value',{configurable:true,get(){return nativeSelectValue.get.call(this);},set(v){nativeSelectValue.set.call(this,v);syncSelect(this,ui);}});}catch{}}
  if(nativeSelectIndex?.set&&nativeSelectIndex?.get){try{Object.defineProperty(select,'selectedIndex',{configurable:true,get(){return nativeSelectIndex.get.call(this);},set(v){nativeSelectIndex.set.call(this,v);syncSelect(this,ui);}});}catch{}}
  [...(select.labels||[])].forEach(label=>label.addEventListener('click',e=>{if(button.isConnected){e.preventDefault();button.focus();}}));
  const pick=index=>{const option=select.options[index];if(!option||option.disabled)return;select.selectedIndex=index;button.removeAttribute('aria-invalid');syncSelect(select,ui);select.dispatchEvent(new Event('input',{bubbles:true}));select.dispatchEvent(new Event('change',{bubbles:true}));closeSelect(true);};
  const open=()=>{
    if(select.disabled)return;if(activeSelect?.select===select){closeSelect(true);return;}closeSelect();
    const popup=document.createElement('div');popup.className='select-popover';const id='options-'+(select.id||crypto.randomUUID());popup.id=id;button.setAttribute('aria-controls',id);button.setAttribute('aria-expanded','true');
    const searchable=select.options.length>6&&select.dataset.search!=='false';popup.innerHTML=(searchable?'<label class="select-search">'+icon('search')+'<input type="search" aria-label="搜索选项" placeholder="搜索选项" autocomplete="off"></label>':'')+'<div class="select-options" role="listbox" aria-label="'+E(selectLabel(select))+'"></div>';
    const list=popup.querySelector('.select-options');let filtered=[],current=select.selectedIndex;
    const paint=query=>{const q=String(query||'').trim().toLowerCase();filtered=[...select.options].map((o,i)=>({o,i})).filter(({o})=>!q||o.textContent.toLowerCase().includes(q));if(!filtered.some(x=>x.i===current&&!x.o.disabled))current=filtered.find(x=>!x.o.disabled)?.i??-1;list.innerHTML=filtered.length?filtered.map(({o,i})=>`<button type="button" role="option" id="${id}-${i}" data-option="${i}" aria-selected="${select.selectedIndex===i}" aria-disabled="${o.disabled}" class="select-option ${i===current?'is-active':''}" tabindex="-1"><span>${E(o.textContent)}</span>${i===select.selectedIndex?icon('check'):''}</button>`).join(''):'<p class="select-no-match">没有匹配的选项</p>';button.setAttribute('aria-activedescendant',id+'-'+current);};
    const position=()=>{const r=button.getBoundingClientRect(),bottomNav=innerWidth<=760?80:0,bottomSpace=innerHeight-r.bottom-12-bottomNav;popup.style.width=Math.min(Math.max(r.width,200),innerWidth-24)+'px';popup.style.left=Math.max(12,Math.min(r.left,innerWidth-popup.offsetWidth-12))+'px';if(bottomSpace<160&&r.top>bottomSpace){popup.style.top='auto';popup.style.bottom=(innerHeight-r.top+7)+'px';popup.style.maxHeight=Math.max(130,Math.min(350,r.top-18))+'px';}else{popup.style.bottom='auto';popup.style.top=(r.bottom+7)+'px';popup.style.maxHeight=Math.max(130,Math.min(350,bottomSpace))+'px';}};
    activeSelect={select,button,popup,position};(select.closest('dialog[open]')||document.body).append(popup);paint('');position();
    const key=e=>{if(e.key==='Escape'){e.preventDefault();e.stopPropagation();closeSelect(true);return;}if(e.key==='Tab'){closeSelect(true);return;}if(['ArrowDown','ArrowUp','Home','End'].includes(e.key)){e.preventDefault();const enabled=filtered.filter(x=>!x.o.disabled),at=enabled.findIndex(x=>x.i===current);current=(e.key==='Home'?enabled[0]:e.key==='End'?enabled.at(-1):enabled[(at+(e.key==='ArrowDown'?1:-1)+enabled.length)%enabled.length])?.i??-1;paint(popup.querySelector('input')?.value||'');document.getElementById(id+'-'+current)?.scrollIntoView({block:'nearest'});}else if(e.key==='Enter'||e.key===' '&&e.target===button){e.preventDefault();pick(current);}};
    popup.addEventListener('keydown',key);activeSelect.key=key;
    list.addEventListener('click',e=>{const option=e.target.closest('[data-option]');if(option)pick(Number(option.dataset.option));});
    if(searchable){const search=popup.querySelector('input');search.addEventListener('input',()=>{paint(search.value);position();});if(innerWidth>760)search.focus();}
  };
  button.addEventListener('click',open);button.addEventListener('keydown',e=>{if(activeSelect?.select===select){activeSelect.key(e);return;}if(['ArrowDown','ArrowUp','Enter',' '].includes(e.key)){e.preventDefault();open();}});
  select.addEventListener('invalid',e=>{e.preventDefault();button.setAttribute('aria-invalid','true');button.focus();notify('请'+selectLabel(select),true);});
  select.addEventListener('change',()=>syncSelect(select,ui));
}
document.addEventListener('pointerdown',e=>{if(activeSelect&&!activeSelect.popup.contains(e.target)&&!activeSelect.button.contains(e.target))closeSelect();});
document.addEventListener('scroll',e=>{if(activeSelect&&!activeSelect.popup.contains(e.target))closeSelect();},true);
window.addEventListener('resize',()=>closeSelect());
function enhanceAudio(audio){
  const existing=styledAudio.get(audio);
  if(existing){existing.syncShell();return;}
  const getLabel=()=>audio.getAttribute('aria-label')||'音频';
  const player=document.createElement('div');player.className='audio-player';audio.before(player);player.append(audio);audio.controls=false;audio.classList.add('audio-source');
  player.insertAdjacentHTML('beforeend',`<button type="button" class="audio-play" aria-label="播放 ${E(getLabel())}">${icon('play')}</button><div class="audio-position"><input type="range" min="0" max="100" value="0" step="0.1" aria-label="${E(getLabel())}播放进度" disabled><span class="audio-time">0:00 / ${audio.dataset.duration?musicDuration(Number(audio.dataset.duration)):'—'}</span></div><button type="button" class="audio-mute" aria-label="静音" aria-pressed="false">${icon('volume')}</button>`);
  const play=player.querySelector('.audio-play'),mute=player.querySelector('.audio-mute'),seek=player.querySelector('input'),time=player.querySelector('.audio-time');
  let lastSrc=audio.getAttribute('src')||'',loadError=false,playPending=false,buffering=false,playSeq=0;
  let lastIcon='play',lastPlayLabel='',lastSeekLabel='',lastTimeText='',lastPlayedPct='',lastLoading=false;
  const sync=()=>{
    const label=getLabel();
    const hasSrc=Boolean(audio.getAttribute('src')||audio.currentSrc);
    if(player.hidden!==audio.hidden)player.hidden=audio.hidden;
    const nextPlayDisabled=!hasSrc||loadError;
    if(play.disabled!==nextPlayDisabled)play.disabled=nextPlayDisabled;
    const loading=Boolean((playPending||buffering)&&!loadError&&hasSrc);
    const nextIcon=loading?'spinner':(audio.paused?'play':'pause');
    if(nextIcon!==lastIcon){
      lastIcon=nextIcon;
      play.innerHTML=icon(nextIcon);
    }
    if(loading!==lastLoading){
      lastLoading=loading;
      play.classList.toggle('is-loading',loading);
      if(loading)play.setAttribute('aria-busy','true');
      else play.removeAttribute('aria-busy');
    }
    const nextPlayLabel=(loading?'加载中，点击取消 ':(audio.paused?'播放 ':'暂停 '))+label;
    if(nextPlayLabel!==lastPlayLabel){
      lastPlayLabel=nextPlayLabel;
      play.setAttribute('aria-label',nextPlayLabel);
    }
    const nextSeekLabel=label+'播放进度';
    if(nextSeekLabel!==lastSeekLabel){
      lastSeekLabel=nextSeekLabel;
      seek.setAttribute('aria-label',nextSeekLabel);
    }
    if(loadError){
      if(!seek.disabled)seek.disabled=true;
      if(lastTimeText!=='文件不可用'){lastTimeText='文件不可用';time.textContent='文件不可用';}
      return;
    }
    const duration=Number.isFinite(audio.duration)?audio.duration:Number(audio.dataset.duration)||0;
    const nextSeekDisabled=!hasSrc||!audio.readyState;
    if(seek.disabled!==nextSeekDisabled)seek.disabled=nextSeekDisabled;
    const nextMax=String(duration||100);
    if(seek.max!==nextMax)seek.max=nextMax;
    const nextVal=String(audio.currentTime);
    if(seek.value!==nextVal)seek.value=nextVal;
    const nextTimeText=musicDuration(audio.currentTime)+' / '+(duration?musicDuration(duration):'—');
    if(nextTimeText!==lastTimeText){
      lastTimeText=nextTimeText;
      time.textContent=nextTimeText;
    }
    const nextPlayedPct=(duration?audio.currentTime/duration*100:0)+'%';
    if(nextPlayedPct!==lastPlayedPct){
      lastPlayedPct=nextPlayedPct;
      seek.style.setProperty('--played',nextPlayedPct);
    }
  };
  const syncShell=()=>{
    const nextSrc=audio.getAttribute('src')||'';
    if(nextSrc!==lastSrc){
      lastSrc=nextSrc;
      loadError=false;
      playPending=false;
      buffering=false;
      playSeq+=1;
    }
    sync();
  };
  play.onclick=async()=>{
    if(!audio.getAttribute('src')&&!audio.currentSrc)return;
    if(!audio.paused||playPending){
      playSeq+=1;
      playPending=false;
      buffering=false;
      audio.pause();
      sync();
      return;
    }
    const seq=++playSeq;
    loadError=false;
    playPending=true;
    sync();
    try{
      if(audio.error)audio.load();
      await audio.play();
      if(seq===playSeq){
        playPending=false;
        buffering=false;
      }
    }catch(err){
      if(seq!==playSeq)return;
      playPending=false;
      buffering=false;
      if(err?.name!=='AbortError'){
        notify('这段音频暂时无法播放，请检查文件或重新上传。',true);
      }
    }
    sync();
  };
  seek.oninput=()=>{audio.currentTime=Number(seek.value);sync();};
  mute.onclick=()=>{audio.muted=!audio.muted;mute.setAttribute('aria-pressed',String(audio.muted));mute.setAttribute('aria-label',audio.muted?'取消静音':'静音');mute.innerHTML=icon(audio.muted?'muted':'volume');};
  ['loadstart','emptied','play','playing','waiting','stalled','pause','timeupdate','loadedmetadata','canplay','ended','durationchange'].forEach(event=>audio.addEventListener(event,()=>{
    if(event==='loadstart'||event==='loadedmetadata'||event==='canplay'||event==='emptied')loadError=false;
    if(event==='waiting'||event==='stalled'){if(!audio.paused&&audio.readyState<3)buffering=true;}
    if(event==='playing'||event==='canplay'||event==='pause'||event==='ended'||event==='emptied'){
      buffering=false;
      if(event==='playing'||event==='pause'||event==='ended'||event==='emptied')playPending=false;
    }
    sync();
  }));
  audio.addEventListener('error',()=>{
    playPending=false;
    buffering=false;
    if(!audio.getAttribute('src')&&!audio.currentSrc){loadError=false;sync();return;}
    loadError=true;
    sync();
  });
  styledAudio.set(audio,{player,syncShell});
  syncShell();
}
function refreshControls(){document.querySelectorAll('summary').forEach(summary=>{if(styledDisclosures.has(summary))return;summary.insertAdjacentHTML('beforeend','<span class="disclosure-chevron">'+icon('chevron-down')+'</span>');styledDisclosures.add(summary);});document.querySelectorAll('select').forEach(enhanceSelect);document.querySelectorAll('audio').forEach(enhanceAudio);if(activeSelect&&!activeSelect.select.isConnected)closeSelect();}
const controlObserver=new MutationObserver(()=>{cancelAnimationFrame(controlFrame);controlFrame=requestAnimationFrame(refreshControls);});
controlObserver.observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['disabled','selected','aria-label','hidden','src']});
document.addEventListener('input',e=>{if(e.target.tagName==='SELECT'&&styledSelects.has(e.target))syncSelect(e.target,styledSelects.get(e.target));});
refreshControls();

// Unified brand modal dialogs replacing browser-native confirm() / prompt()
function openBrandModal({ title, message = '', bodyHtml = '', confirmLabel = '确认', cancelLabel = '取消', danger = false, showCancel = true, onOpen = null }) {
  return new Promise(resolve => {
    const dialog = document.createElement('dialog');
    dialog.className = 'ui-confirm-dialog';
    dialog.innerHTML = `
      <div class="ui-confirm-inner">
        <div class="ui-confirm-head">
          <h2>${E(title || '请确认')}</h2>
          <button type="button" class="ui-confirm-close" data-ui-cancel aria-label="关闭">${icon('close')}</button>
        </div>
        <div class="ui-confirm-body">
          ${message ? `<p class="ui-confirm-msg">${E(message)}</p>` : ''}
          ${bodyHtml}
        </div>
        <div class="ui-confirm-foot">
          ${showCancel ? `<button type="button" class="secondary" data-ui-cancel>${E(cancelLabel)}</button>` : ''}
          <button type="button" class="${danger ? 'danger-button' : 'primary'}" data-ui-ok>${E(confirmLabel)}</button>
        </div>
      </div>`;
    let settled = false;
    const finish = val => {
      if (settled) return;
      settled = true;
      if (dialog.open) dialog.close();
      dialog.remove();
      resolve(val);
    };
    dialog.addEventListener('cancel', e => { e.preventDefault(); finish(null); });
    dialog.addEventListener('click', e => { if (e.target === dialog) finish(null); });
    dialog.querySelectorAll('[data-ui-cancel]').forEach(btn => btn.addEventListener('click', () => finish(null)));
    const okBtn = dialog.querySelector('[data-ui-ok]');
    okBtn.onclick = () => finish(true);
    document.body.appendChild(dialog);
    dialog.showModal();
    if (typeof onOpen === 'function') onOpen(dialog, finish, okBtn);
    else okBtn.focus();
  });
}

window.uiConfirm = async function uiConfirm(opts) {
  const res = await openBrandModal(typeof opts === 'string' ? { title: '请确认操作', message: opts } : opts);
  return res === true;
};

window.uiPrompt = function uiPrompt({ title = '请输入', message = '', label = '', placeholder = '', defaultValue = '', confirmLabel = '确认', cancelLabel = '取消' } = {}) {
  return new Promise(resolve => {
    openBrandModal({
      title,
      message,
      confirmLabel,
      cancelLabel,
      bodyHtml: `
        <div class="form-group" style="margin:12px 0 0">
          ${label ? `<label class="field-label" for="ui-prompt-input">${E(label)}</label>` : ''}
          <input id="ui-prompt-input" class="input" type="text" value="${E(defaultValue)}" placeholder="${E(placeholder)}">
        </div>`,
      onOpen(dialog, finish, okBtn) {
        const input = dialog.querySelector('#ui-prompt-input');
        okBtn.onclick = e => { e.stopImmediatePropagation(); finish(input ? input.value : ''); };
        input?.addEventListener('keydown', e => {
          if (e.key === 'Enter') { e.preventDefault(); finish(input.value); }
        });
        input?.focus();
        input?.select();
      },
    }).then(val => resolve(val === true ? '' : val));
  });
};

window.uiCopyDialog = function uiCopyDialog({ title = '复制信息', message = '', text = '' } = {}) {
  return openBrandModal({
    title,
    message,
    confirmLabel: '复制内容',
    cancelLabel: '关闭',
    bodyHtml: `<textarea id="ui-copy-textarea" class="input ui-copy-area" rows="6" readonly>${E(text)}</textarea>`,
    onOpen(dialog, finish, okBtn) {
      const area = dialog.querySelector('#ui-copy-textarea');
      okBtn.onclick = async e => {
        e.stopImmediatePropagation();
        try {
          if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text);
          } else {
            area?.focus();
            area?.select();
            document.execCommand('copy');
          }
          notify('已复制到剪贴板');
          finish(true);
        } catch {
          area?.focus();
          area?.select();
          notify('请手动按 Ctrl/Cmd + C 复制选中内容');
        }
      };
      area?.focus();
      area?.select();
    },
  });
};
