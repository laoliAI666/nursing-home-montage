'use strict';
(function () {
  const PRESETS = [
    { id: '9:16', label: '9:16 竖屏', ratio: 9 / 16 },
    { id: '3:4', label: '3:4 半身', ratio: 3 / 4 },
    { id: 'free', label: '自由比例', ratio: null },
  ];
  const DEFAULT_PRESET = '9:16';
  const MAX_EXPORT_EDGE = 1600;
  const MAX_PNG_BYTES = 4_200_000;
  const HANDLE_RADIUS = 14;
  const STAGE_PAD = 12;

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  function presetById(id) {
    return PRESETS.find(p => p.id === id) || PRESETS[0];
  }

  function initialCropForRatio(imgW, imgH, ratio) {
    if (!ratio) {
      return { x: 0, y: 0, w: imgW, h: imgH };
    }
    let w = imgW;
    let h = w / ratio;
    if (h > imgH) {
      h = imgH;
      w = h * ratio;
    }
    const x = (imgW - w) / 2;
    // Slight upper bias when vertical slack exists so faces/heads stay framed by default
    const y = (imgH - h) * 0.25;
    return { x, y, w, h };
  }

  function adaptCropToRatio(crop, imgW, imgH, ratio) {
    if (!ratio) return { ...crop };
    const cx = crop.x + crop.w / 2;
    const cy = crop.y + crop.h / 2;
    const area = Math.max(crop.w * crop.h, imgW * imgH * 0.25);
    let w = Math.sqrt(area * ratio);
    let h = w / ratio;
    if (w > imgW) {
      w = imgW;
      h = w / ratio;
    }
    if (h > imgH) {
      h = imgH;
      w = h * ratio;
    }
    const x = clamp(cx - w / 2, 0, Math.max(0, imgW - w));
    const y = clamp(cy - h / 2, 0, Math.max(0, imgH - h));
    return { x, y, w, h };
  }

  function loadImageFile(file) {
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => {
        URL.revokeObjectURL(url);
        if (!img.naturalWidth || !img.naturalHeight) {
          reject(new Error('无法读取这张图片，请重新选择。'));
          return;
        }
        resolve(img);
      };
      img.onerror = () => {
        URL.revokeObjectURL(url);
        reject(new Error('无法读取这张图片，请重新选择。'));
      };
      img.src = url;
    });
  }

  function canvasToBlob(canvas, type, quality) {
    return new Promise(resolve => canvas.toBlob(resolve, type, quality));
  }

  async function exportCroppedFile(img, crop, originalFile) {
    const sx = clamp(Math.round(crop.x), 0, Math.max(0, img.naturalWidth - 1));
    const sy = clamp(Math.round(crop.y), 0, Math.max(0, img.naturalHeight - 1));
    const sw = clamp(Math.round(crop.w), 1, img.naturalWidth - sx);
    const sh = clamp(Math.round(crop.h), 1, img.naturalHeight - sy);
    const scale = Math.min(1, MAX_EXPORT_EDGE / Math.max(sw, sh));
    const dw = Math.max(1, Math.round(sw * scale));
    const dh = Math.max(1, Math.round(sh * scale));

    const offscreen = document.createElement('canvas');
    offscreen.width = dw;
    offscreen.height = dh;
    const ctx = offscreen.getContext('2d');
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(img, sx, sy, sw, sh, 0, 0, dw, dh);

    const baseName = (originalFile?.name || 'portrait').replace(/\.[^.]+$/, '') || 'portrait';
    let blob = await canvasToBlob(offscreen, 'image/png');
    let ext = '.png';
    let mime = 'image/png';
    if (!blob || blob.size > MAX_PNG_BYTES) {
      const jpgCanvas = document.createElement('canvas');
      jpgCanvas.width = dw;
      jpgCanvas.height = dh;
      const jctx = jpgCanvas.getContext('2d');
      jctx.fillStyle = '#ffffff';
      jctx.fillRect(0, 0, dw, dh);
      jctx.drawImage(offscreen, 0, 0);
      blob = await canvasToBlob(jpgCanvas, 'image/jpeg', 0.94);
      ext = '.jpg';
      mime = 'image/jpeg';
    }
    if (!blob) throw new Error('裁切导出失败，请重试。');
    return new File([blob], `${baseName}-cropped${ext}`, { type: mime, lastModified: Date.now() });
  }

  function cursorForHandle(handle) {
    switch (handle) {
      case 'nw':
      case 'se':
        return 'nwse-resize';
      case 'ne':
      case 'sw':
        return 'nesw-resize';
      case 'n':
      case 's':
        return 'ns-resize';
      case 'w':
      case 'e':
        return 'ew-resize';
      case 'move':
        return 'move';
      default:
        return 'default';
    }
  }

  function hitTestHandle(px, py, rect) {
    const x1 = rect.x;
    const y1 = rect.y;
    const x2 = rect.x + rect.w;
    const y2 = rect.y + rect.h;
    const xm = (x1 + x2) / 2;
    const ym = (y1 + y2) / 2;
    const near = (ax, ay) => Math.hypot(px - ax, py - ay) <= HANDLE_RADIUS;

    if (near(x1, y1)) return 'nw';
    if (near(x2, y1)) return 'ne';
    if (near(x1, y2)) return 'sw';
    if (near(x2, y2)) return 'se';
    if (near(xm, y1)) return 'n';
    if (near(xm, y2)) return 's';
    if (near(x1, ym)) return 'w';
    if (near(x2, ym)) return 'e';
    if (px >= x1 && px <= x2 && py >= y1 && py <= y2) return 'move';
    return null;
  }

  function applyDrag(start, handle, dx, dy, imgW, imgH, ratio) {
    const minEdge = Math.min(64, imgW, imgH);
    if (handle === 'move') {
      return {
        x: clamp(start.x + dx, 0, Math.max(0, imgW - start.w)),
        y: clamp(start.y + dy, 0, Math.max(0, imgH - start.h)),
        w: start.w,
        h: start.h,
      };
    }

    if (!ratio) {
      let left = start.x;
      let top = start.y;
      let right = start.x + start.w;
      let bottom = start.y + start.h;
      if (handle.includes('w')) left = clamp(start.x + dx, 0, right - minEdge);
      if (handle.includes('e')) right = clamp(start.x + start.w + dx, left + minEdge, imgW);
      if (handle.includes('n')) top = clamp(start.y + dy, 0, bottom - minEdge);
      if (handle.includes('s')) bottom = clamp(start.y + start.h + dy, top + minEdge, imgH);
      return { x: left, y: top, w: right - left, h: bottom - top };
    }

    const minW = Math.min(imgW, Math.max(minEdge, minEdge * ratio));
    const minH = minW / ratio;

    // Corner handles: anchor opposite corner
    if (handle.length === 2) {
      const anchorX = handle.includes('w') ? start.x + start.w : start.x;
      const anchorY = handle.includes('n') ? start.y + start.h : start.y;
      const maxW = handle.includes('w') ? anchorX : imgW - anchorX;
      const maxH = handle.includes('n') ? anchorY : imgH - anchorY;
      const rawW = handle.includes('w') ? start.w - dx : start.w + dx;
      const rawH = handle.includes('n') ? start.h - dy : start.h + dy;
      const candW = Math.abs(dx) >= Math.abs(dy) * ratio ? rawW : rawH * ratio;
      const limitW = Math.min(maxW, maxH * ratio);
      const w = clamp(candW, Math.min(minW, limitW), limitW);
      const h = w / ratio;
      const x = handle.includes('w') ? anchorX - w : anchorX;
      const y = handle.includes('n') ? anchorY - h : anchorY;
      return { x, y, w, h };
    }

    // Edge handles in locked ratio: keep opposite edge and perpendicular center anchored
    if (handle === 'n' || handle === 's') {
      const anchorY = handle === 'n' ? start.y + start.h : start.y;
      const cx = start.x + start.w / 2;
      const maxHByY = handle === 'n' ? anchorY : imgH - anchorY;
      const maxWByX = Math.min(cx, imgW - cx) * 2;
      const limitH = Math.min(maxHByY, maxWByX / ratio);
      const rawH = handle === 'n' ? start.h - dy : start.h + dy;
      const h = clamp(rawH, Math.min(minH, limitH), limitH);
      const w = h * ratio;
      return {
        x: clamp(cx - w / 2, 0, Math.max(0, imgW - w)),
        y: handle === 'n' ? anchorY - h : anchorY,
        w,
        h,
      };
    }

    // 'w' or 'e'
    const anchorX = handle === 'w' ? start.x + start.w : start.x;
    const cy = start.y + start.h / 2;
    const maxWByX = handle === 'w' ? anchorX : imgW - anchorX;
    const maxHByY = Math.min(cy, imgH - cy) * 2;
    const limitW = Math.min(maxWByX, maxHByY * ratio);
    const rawW = handle === 'w' ? start.w - dx : start.w + dx;
    const w = clamp(rawW, Math.min(minW, limitW), limitW);
    const h = w / ratio;
    return {
      x: handle === 'w' ? anchorX - w : anchorX,
      y: clamp(cy - h / 2, 0, Math.max(0, imgH - h)),
      w,
      h,
    };
  }

  async function openPortraitCropper(file, options = {}) {
    if (!file) return null;
    const img = await loadImageFile(file);
    const imgW = img.naturalWidth;
    const imgH = img.naturalHeight;
    const confirmLabel = options.confirmLabel || '确认裁切';
    const initialPresetId = presetById(options.defaultPreset || DEFAULT_PRESET).id;

    return new Promise(resolve => {
      let settled = false;
      let activePreset = presetById(initialPresetId);
      let crop = initialCropForRatio(imgW, imgH, activePreset.ratio);
      let dragState = null;
      let cssW = 360;
      let cssH = 360;
      let scale = 1;

      const dialog = document.createElement('dialog');
      dialog.id = 'portrait-crop-dialog';
      dialog.className = 'style-dialog portrait-crop-dialog';
      dialog.setAttribute('aria-labelledby', 'portrait-crop-title');
      const closeIcon = typeof window.icon === 'function' ? window.icon('close') : '×';
      const checkIcon = typeof window.icon === 'function' ? window.icon('check') : '';
      const retryIcon = typeof window.icon === 'function' ? window.icon('retry') : '';

      dialog.innerHTML = `<div class="style-dialog-head">
          <div>
            <h2 id="portrait-crop-title">裁切人物图片</h2>
            <p class="style-dialog-sub">拖拽选框或四边角点调整构图，默认 9:16 竖屏，也可切至 3:4 或自由比例。</p>
          </div>
          <button type="button" data-crop-action="cancel" aria-label="关闭裁切弹窗">${closeIcon}</button>
        </div>
        <div class="portrait-crop-toolbar" role="toolbar" aria-label="裁切比例预设">
          <div class="portrait-crop-ratios" role="radiogroup" aria-label="裁切比例">
            ${PRESETS.map(p => `<button type="button" class="portrait-ratio-btn${p.id === activePreset.id ? ' active' : ''}" data-crop-ratio="${p.id}" role="radio" aria-checked="${p.id === activePreset.id ? 'true' : 'false'}">${p.label}</button>`).join('')}
          </div>
          <button type="button" class="text-button" data-crop-action="reset">${retryIcon} 重置选框</button>
        </div>
        <div class="portrait-crop-stage">
          <canvas id="portrait-crop-canvas" aria-label="人物图片裁切画布"></canvas>
        </div>
        <div class="portrait-crop-meta">
          <span id="portrait-crop-dims"></span>
          <span class="subtle">原图 ${imgW} × ${imgH} px</span>
        </div>
        <p class="inline-error error-slot portrait-crop-error" id="portrait-crop-error" role="alert"></p>
        <div class="portrait-crop-foot">
          <button type="button" class="text-button" data-crop-action="original">跳过裁切（用原图）</button>
          <div class="portrait-crop-foot-actions">
            <button type="button" class="secondary" data-crop-action="cancel">取消</button>
            <button type="button" class="primary" data-crop-action="confirm">${checkIcon} ${confirmLabel}</button>
          </div>
        </div>`;

      document.body.append(dialog);
      const canvas = dialog.querySelector('#portrait-crop-canvas');
      const stage = dialog.querySelector('.portrait-crop-stage');
      const dimsEl = dialog.querySelector('#portrait-crop-dims');
      const errorEl = dialog.querySelector('#portrait-crop-error');
      const confirmBtn = dialog.querySelector('[data-crop-action="confirm"]');
      const ratioBtns = [...dialog.querySelectorAll('[data-crop-ratio]')];

      function finish(result) {
        if (settled) return;
        settled = true;
        window.removeEventListener('resize', resizeAndRender);
        if (dialog.open) dialog.close();
        dialog.remove();
        resolve(result);
      }

      function updateDims() {
        const outW = Math.max(1, Math.round(crop.w));
        const outH = Math.max(1, Math.round(crop.h));
        const exportScale = Math.min(1, MAX_EXPORT_EDGE / Math.max(outW, outH));
        const finalW = Math.max(1, Math.round(outW * exportScale));
        const finalH = Math.max(1, Math.round(outH * exportScale));
        dimsEl.textContent = `裁切范围：${finalW} × ${finalH} px · ${activePreset.label}`;
      }

      function render() {
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const ctx = canvas.getContext('2d');
        ctx.save();
        ctx.scale(dpr, dpr);
        ctx.clearRect(0, 0, cssW + STAGE_PAD * 2, cssH + STAGE_PAD * 2);
        ctx.translate(STAGE_PAD, STAGE_PAD);

        // Draw full image
        ctx.drawImage(img, 0, 0, cssW, cssH);

        const rx = crop.x * scale;
        const ry = crop.y * scale;
        const rw = crop.w * scale;
        const rh = crop.h * scale;

        // Darken outside crop rect using evenodd clip
        ctx.fillStyle = 'rgba(11, 29, 25, 0.58)';
        ctx.beginPath();
        ctx.rect(0, 0, cssW, cssH);
        ctx.rect(rx, ry, rw, rh);
        ctx.fill('evenodd');

        // Rule-of-thirds grid inside crop
        ctx.strokeStyle = 'rgba(255, 255, 255, 0.42)';
        ctx.lineWidth = 1;
        ctx.beginPath();
        for (let i = 1; i <= 2; i++) {
          const gx = rx + (rw * i) / 3;
          const gy = ry + (rh * i) / 3;
          ctx.moveTo(gx, ry);
          ctx.lineTo(gx, ry + rh);
          ctx.moveTo(rx, gy);
          ctx.lineTo(rx + rw, gy);
        }
        ctx.stroke();

        // Outer border
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 2;
        ctx.strokeRect(rx + 1, ry + 1, Math.max(0, rw - 2), Math.max(0, rh - 2));

        // Corner L-brackets
        const arm = Math.min(18, rw * 0.25, rh * 0.25);
        ctx.strokeStyle = '#e7f1d4';
        ctx.lineWidth = 3.5;
        ctx.lineCap = 'square';
        const corners = [
          [rx, ry, 1, 1],
          [rx + rw, ry, -1, 1],
          [rx, ry + rh, 1, -1],
          [rx + rw, ry + rh, -1, -1],
        ];
        ctx.beginPath();
        for (const [cx, cy, sx, sy] of corners) {
          ctx.moveTo(cx + sx * arm, cy);
          ctx.lineTo(cx, cy);
          ctx.lineTo(cx, cy + sy * arm);
        }
        ctx.stroke();

        // Edge midpoint pills
        ctx.fillStyle = '#ffffff';
        const edges = [
          [rx + rw / 2 - 10, ry - 2, 20, 4],
          [rx + rw / 2 - 10, ry + rh - 2, 20, 4],
          [rx - 2, ry + rh / 2 - 10, 4, 20],
          [rx + rw - 2, ry + rh / 2 - 10, 4, 20],
        ];
        for (const [ex, ey, ew, eh] of edges) {
          ctx.fillRect(ex, ey, ew, eh);
        }

        ctx.restore();
        updateDims();
      }

      function resizeAndRender() {
        const availW = Math.max(240, Math.min(640, (stage.clientWidth || 560) - 24) - STAGE_PAD * 2);
        const availH = Math.max(220, Math.min(440, Math.round(window.innerHeight * 0.52)) - STAGE_PAD * 2);
        scale = Math.min(availW / imgW, availH / imgH);
        cssW = Math.max(120, Math.round(imgW * scale));
        cssH = Math.max(120, Math.round(imgH * scale));
        scale = cssW / imgW;
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const totalW = cssW + STAGE_PAD * 2;
        const totalH = cssH + STAGE_PAD * 2;
        canvas.style.width = totalW + 'px';
        canvas.style.height = totalH + 'px';
        canvas.width = Math.round(totalW * dpr);
        canvas.height = Math.round(totalH * dpr);
        render();
      }

      function pointInCanvas(event) {
        const box = canvas.getBoundingClientRect();
        return {
          x: event.clientX - box.left - STAGE_PAD,
          y: event.clientY - box.top - STAGE_PAD,
        };
      }

      function setPreset(id) {
        activePreset = presetById(id);
        ratioBtns.forEach(btn => {
          const on = btn.dataset.cropRatio === activePreset.id;
          btn.classList.toggle('active', on);
          btn.setAttribute('aria-checked', on ? 'true' : 'false');
        });
        crop = adaptCropToRatio(crop, imgW, imgH, activePreset.ratio);
        render();
      }

      ratioBtns.forEach(btn => {
        btn.addEventListener('click', () => setPreset(btn.dataset.cropRatio));
      });

      dialog.querySelector('[data-crop-action="reset"]').addEventListener('click', () => {
        crop = initialCropForRatio(imgW, imgH, activePreset.ratio);
        render();
      });

      dialog.querySelector('[data-crop-action="original"]').addEventListener('click', () => {
        finish(file);
      });

      dialog.querySelectorAll('[data-crop-action="cancel"]').forEach(btn => {
        btn.addEventListener('click', () => finish(null));
      });

      confirmBtn.addEventListener('click', async () => {
        errorEl.textContent = '';
        confirmBtn.disabled = true;
        confirmBtn.setAttribute('aria-busy', 'true');
        try {
          const cropped = await exportCroppedFile(img, crop, file);
          finish(cropped);
        } catch (err) {
          errorEl.textContent = err.message || '裁切失败，请重试。';
          confirmBtn.disabled = false;
          confirmBtn.removeAttribute('aria-busy');
        }
      });

      canvas.addEventListener('pointerdown', event => {
        const pt = pointInCanvas(event);
        const rect = { x: crop.x * scale, y: crop.y * scale, w: crop.w * scale, h: crop.h * scale };
        const handle = hitTestHandle(pt.x, pt.y, rect);
        if (!handle) return;
        event.preventDefault();
        canvas.setPointerCapture(event.pointerId);
        dragState = {
          pointerId: event.pointerId,
          handle,
          startPt: pt,
          startCrop: { ...crop },
        };
        canvas.style.cursor = cursorForHandle(handle);
      });

      canvas.addEventListener('pointermove', event => {
        const pt = pointInCanvas(event);
        if (dragState && dragState.pointerId === event.pointerId) {
          event.preventDefault();
          const dx = (pt.x - dragState.startPt.x) / scale;
          const dy = (pt.y - dragState.startPt.y) / scale;
          crop = applyDrag(dragState.startCrop, dragState.handle, dx, dy, imgW, imgH, activePreset.ratio);
          render();
          return;
        }
        const rect = { x: crop.x * scale, y: crop.y * scale, w: crop.w * scale, h: crop.h * scale };
        canvas.style.cursor = cursorForHandle(hitTestHandle(pt.x, pt.y, rect));
      });

      const endDrag = event => {
        if (!dragState || dragState.pointerId !== event.pointerId) return;
        try {
          canvas.releasePointerCapture(event.pointerId);
        } catch (_) {}
        dragState = null;
      };
      canvas.addEventListener('pointerup', endDrag);
      canvas.addEventListener('pointercancel', endDrag);

      dialog.addEventListener('cancel', event => {
        event.preventDefault();
        event.stopPropagation();
        finish(null);
      });
      dialog.addEventListener('click', event => {
        if (event.target === dialog) finish(null);
      });

      dialog.showModal();
      resizeAndRender();
      window.addEventListener('resize', resizeAndRender);
    });
  }

  window.openPortraitCropper = openPortraitCropper;
  window.PORTRAIT_CROP_PRESETS = PRESETS;
})();
