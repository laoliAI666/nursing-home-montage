// Warm headless Chromium overlay & cover rasterizer using the locked HyperFrames 0.9.44 browser.
// Supports both one-shot CLI execution and persistent newline-delimited JSON-RPC daemon mode.
import { createInterface } from 'node:readline';
import { copyFile, link, readFile, writeFile, mkdir } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import path from 'node:path';
import { acquireLockedBrowser } from './browser_runtime.mjs';

function elemHash(parts) {
  const h = createHash('sha256');
  for (const p of parts) {
    h.update(String(p || ''));
    h.update('\0');
  }
  return h.digest('hex').slice(0, 24);
}

async function reuseOrCopy(src, dst) {
  try {
    await link(src, dst);
    return;
  } catch {
    await copyFile(src, dst);
  }
}

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const key = a.slice(2);
      const next = argv[i + 1];
      if (!next || next.startsWith('--')) {
        opts[key] = true;
      } else {
        opts[key] = next;
        i++;
      }
    }
  }
  return opts;
}

function extractInlineStyles(indexHtml) {
  const styles = [];
  const re = /<style\b[^>]*>([\s\S]*?)<\/style>/gi;
  let m;
  while ((m = re.exec(indexHtml)) !== null) {
    styles.push(m[1]);
  }
  return styles.join('\n');
}

function extractTemplateSvg(compHtml) {
  const src = String(compHtml || '');
  const openRe = /<svg\b[^>]*>/i;
  const openMatch = openRe.exec(src);
  if (!openMatch) return '';
  const start = openMatch.index;
  const tagRe = /<\/?svg\b[^>]*>/gi;
  tagRe.lastIndex = start;
  let depth = 0;
  let m;
  while ((m = tagRe.exec(src)) !== null) {
    const tag = m[0];
    if (/^<\/svg\b/i.test(tag)) {
      depth--;
      if (depth === 0) {
        return src.slice(start, m.index + tag.length);
      }
    } else if (!/\/>\s*$/.test(tag)) {
      depth++;
    } else if (depth === 0) {
      return src.slice(start, m.index + tag.length);
    }
  }
  const fallbackEnd = src.toLowerCase().lastIndexOf('</svg>');
  return fallbackEnd >= start ? src.slice(start, fallbackEnd + 6) : '';
}

function clampEvenBox(box, maxW = 1080, maxH = 1920, pad = 24) {
  if (!box || box.width <= 0 || box.height <= 0) return null;
  let x0 = Math.max(0, Math.floor(box.x - pad));
  let y0 = Math.max(0, Math.floor(box.y - pad));
  let x1 = Math.min(maxW, Math.ceil(box.x + box.width + pad));
  let y1 = Math.min(maxH, Math.ceil(box.y + box.height + pad));
  x0 = x0 & ~1;
  y0 = y0 & ~1;
  let w = x1 - x0;
  let h = y1 - y0;
  if (w % 2) w = Math.min(maxW - x0, w + 1);
  if (h % 2) h = Math.min(maxH - y0, h + 1);
  w = Math.max(2, w & ~1);
  h = Math.max(2, h & ~1);
  if (x0 + w > maxW) x0 = Math.max(0, maxW - w);
  if (y0 + h > maxH) y0 = Math.max(0, maxH - h);
  return { x: x0, y: y0, width: w, height: h };
}

async function rasterizeOverlays(browser, { job, outDir }) {
  const jobDir = path.resolve(job);
  const out = path.resolve(outDir);
  await mkdir(out, { recursive: true });

  const indexHtml = await readFile(path.join(jobDir, 'index.html'), 'utf8');
  const uiPath = path.join(jobDir, 'compositions', 'orange-ui.html');
  const capPath = path.join(jobDir, 'compositions', 'orange-captions.html');
  const uiHtml = existsSync(uiPath) ? await readFile(uiPath, 'utf8') : '';
  const capHtml = existsSync(capPath) ? await readFile(capPath, 'utf8') : '';

  const fontStyles = extractInlineStyles(indexHtml);
  const uiSvg = extractTemplateSvg(uiHtml);
  const capSvg = extractTemplateSvg(capHtml);

  const stageHtml = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<style>
*{box-sizing:border-box}
html,body{margin:0;padding:0;width:1080px;height:1920px;overflow:hidden;background:transparent!important}
#stage{position:relative;width:1080px;height:1920px;overflow:hidden;background:transparent}
.layer{position:absolute;inset:0;width:1080px;height:1920px;pointer-events:none}
.overlay{position:absolute;inset:0;width:100%;height:100%}
${fontStyles}
</style>
</head>
<body>
<div id="stage">
  <div id="layer-ui" class="layer">${uiSvg}</div>
  <div id="layer-captions" class="layer">${capSvg}</div>
</div>
</body>
</html>`;

  const page = await browser.newPage();
  try {
    await page.setViewport({ width: 1080, height: 1920, deviceScaleFactor: 1 });
    await page.setContent(stageHtml, { waitUntil: 'load' });
    await page.evaluate(async () => {
      if (document.fonts && document.fonts.ready) {
        await document.fonts.ready;
      }
      await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
    });

    // Measure header text overflow and collect clip metadata + bounding boxes in one pass.
    const metrics = await page.evaluate(() => {
      const uiRoot = document.getElementById('layer-ui');
      const capRoot = document.getElementById('layer-captions');
      const overflowFindings = [];
      if (uiRoot) {
        for (const textEl of uiRoot.querySelectorAll('text')) {
          const fam = (textEl.getAttribute('font-family') || '').trim();
          if (fam !== 'TitleFace' && fam !== 'BrandFace') continue;
          const rect = textEl.getBoundingClientRect();
          if (rect.width <= 0) continue;
          if (rect.left < 0 || rect.right > 1080) {
            overflowFindings.push({
              severity: 'error',
              code: 'text_box_overflow',
              sourceFile: 'compositions/orange-ui.html',
              text: textEl.textContent || '',
              message: `Header text "${textEl.textContent || ''}" overflows horizontal canvas bounds`,
              rect: { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom },
              containerRect: { left: 0, right: 1080, top: 0, bottom: 1920 },
            });
          }
        }
      }

      const unionRect = (els) => {
        let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
        for (const el of els) {
          const r = el.getBoundingClientRect();
          if (r.width <= 0 || r.height <= 0) continue;
          if (r.left < minX) minX = r.left;
          if (r.top < minY) minY = r.top;
          if (r.right > maxX) maxX = r.right;
          if (r.bottom > maxY) maxY = r.bottom;
        }
        if (!Number.isFinite(minX)) return null;
        return { x: minX, y: minY, width: maxX - minX, height: maxY - minY };
      };

      const chapters = [];
      const chapterEls = uiRoot ? Array.from(uiRoot.querySelectorAll('g.clip[id^="chapter-"]')) : [];
      for (const el of chapterEls) {
        chapters.push({
          id: el.id,
          start: Number(el.getAttribute('data-start') || 0),
          duration: Number(el.getAttribute('data-duration') || 0),
          markup: el.innerHTML || '',
        });
      }
      const chapterBox = unionRect(chapterEls);

      // Hide chapters temporarily to measure static header + scrims bbox.
      for (const el of chapterEls) el.style.display = 'none';
      const uiSvgEl = uiRoot ? uiRoot.querySelector('svg') : null;
      const staticUiEls = uiSvgEl
        ? Array.from(uiSvgEl.children).filter(
            (el) => el.tagName.toLowerCase() !== 'defs' && !el.classList.contains('clip')
          )
        : [];
      const headerMarkup = uiSvgEl
        ? Array.from(uiSvgEl.children)
            .filter((el) => !el.classList.contains('clip'))
            .map((el) => el.outerHTML || '')
            .join('')
        : '';
      const headerBox = unionRect(staticUiEls);
      for (const el of chapterEls) el.style.display = '';

      const captions = [];
      const captionEls = capRoot ? Array.from(capRoot.querySelectorAll('g.clip[id^="caption-"]')) : [];
      for (const el of captionEls) {
        captions.push({
          id: el.id,
          start: Number(el.getAttribute('data-start') || 0),
          duration: Number(el.getAttribute('data-duration') || 0),
          markup: el.innerHTML || '',
        });
      }
      const captionBox = unionRect(captionEls);

      return { overflowFindings, headerBox, headerMarkup, chapterBox, captionBox, chapters, captions };
    });

    // Helper: toggle visibility for crisp clipped screenshots with per-element incremental reuse.
    const elementsDir = path.join(jobDir, '.native-cache', 'elements');
    await mkdir(elementsDir, { recursive: true });
    const headerClip = clampEvenBox(metrics.headerBox, 1080, 1920, 28);
    const chapterClip = clampEvenBox(metrics.chapterBox, 1080, 1920, 24);
    const captionClip = clampEvenBox(metrics.captionBox, 1080, 1920, 36);
    const styleKey = elemHash([fontStyles]);

    const manifest = {
      width: 1080,
      height: 1920,
      overflowFindings: metrics.overflowFindings,
      header: null,
      chapterBox: chapterClip,
      chapters: [],
      captionBox: captionClip,
      captions: [],
    };
    let reusedCount = 0;
    let renderedCount = 0;

    // 1) Rasterize static header + scrims (hide captions & chapter clips).
    if (headerClip) {
      const hdrKey = elemHash(['hdr', styleKey, JSON.stringify(headerClip), metrics.headerMarkup]);
      const cachedHdr = path.join(elementsDir, `hdr-${hdrKey}.png`);
      const hdrFile = path.join(out, 'header.png');
      if (existsSync(cachedHdr)) {
        await reuseOrCopy(cachedHdr, hdrFile);
        reusedCount++;
      } else {
        await page.evaluate(() => {
          const cap = document.getElementById('layer-captions');
          if (cap) cap.style.display = 'none';
          const ui = document.getElementById('layer-ui');
          if (ui) {
            ui.style.display = '';
            for (const el of ui.querySelectorAll('g.clip')) el.style.display = 'none';
          }
        });
        await page.screenshot({ path: hdrFile, clip: headerClip, omitBackground: true });
        await copyFile(hdrFile, cachedHdr).catch(() => {});
        renderedCount++;
      }
      manifest.header = { file: 'header.png', ...headerClip };
    }

    // 2) Rasterize each chapter clip inside shared chapterClip box (skip unchanged cached chapters).
    if (chapterClip && metrics.chapters.length > 0) {
      let preparedChapterLayer = false;
      for (const ch of metrics.chapters) {
        const chKey = elemHash(['ch', styleKey, JSON.stringify(chapterClip), ch.markup]);
        const cachedCh = path.join(elementsDir, `ch-${chKey}.png`);
        const fname = `${ch.id}.png`;
        const dst = path.join(out, fname);
        if (existsSync(cachedCh)) {
          await reuseOrCopy(cachedCh, dst);
          reusedCount++;
        } else {
          if (!preparedChapterLayer) {
            await page.evaluate(() => {
              const cap = document.getElementById('layer-captions');
              if (cap) cap.style.display = 'none';
              const ui = document.getElementById('layer-ui');
              if (ui) ui.style.display = '';
              const svg = ui ? ui.querySelector('svg') : null;
              if (svg) {
                for (const child of svg.children) {
                  if (child.tagName.toLowerCase() !== 'defs') {
                    child.style.display = 'none';
                  }
                }
              }
            });
            preparedChapterLayer = true;
          }
          await page.evaluate((targetId) => {
            const ui = document.getElementById('layer-ui');
            for (const el of ui.querySelectorAll('g.clip[id^="chapter-"]')) {
              el.style.display = el.id === targetId ? '' : 'none';
            }
          }, ch.id);
          await page.screenshot({ path: dst, clip: chapterClip, omitBackground: true });
          await copyFile(dst, cachedCh).catch(() => {});
          renderedCount++;
        }
        manifest.chapters.push({ id: ch.id, start: ch.start, duration: ch.duration, file: fname });
      }
    }

    // 3) Rasterize each caption clip inside shared captionClip box (skip unchanged cached captions).
    if (captionClip && metrics.captions.length > 0) {
      let preparedCaptionLayer = false;
      for (const cap of metrics.captions) {
        const capKey = elemHash(['cap', styleKey, JSON.stringify(captionClip), cap.markup]);
        const cachedCap = path.join(elementsDir, `cap-${capKey}.png`);
        const fname = `${cap.id}.png`;
        const dst = path.join(out, fname);
        if (existsSync(cachedCap)) {
          await reuseOrCopy(cachedCap, dst);
          reusedCount++;
        } else {
          if (!preparedCaptionLayer) {
            await page.evaluate(() => {
              const ui = document.getElementById('layer-ui');
              if (ui) ui.style.display = 'none';
              const capEl = document.getElementById('layer-captions');
              if (capEl) {
                capEl.style.display = '';
                for (const el of capEl.querySelectorAll('g.clip[id^="caption-"]')) {
                  el.style.display = 'none';
                }
              }
            });
            preparedCaptionLayer = true;
          }
          await page.evaluate((targetId) => {
            const root = document.getElementById('layer-captions');
            for (const el of root.querySelectorAll('g.clip[id^="caption-"]')) {
              el.style.display = el.id === targetId ? '' : 'none';
            }
          }, cap.id);
          await page.screenshot({ path: dst, clip: captionClip, omitBackground: true });
          await copyFile(dst, cachedCap).catch(() => {});
          renderedCount++;
        }
        manifest.captions.push({ id: cap.id, start: cap.start, duration: cap.duration, file: fname });
      }
    }

    const manifestPath = path.join(out, 'manifest.json');
    await writeFile(manifestPath, JSON.stringify(manifest, null, 2), 'utf8');
    return { ok: true, manifest: manifestPath, header: Boolean(manifest.header), chapters: manifest.chapters.length, captions: manifest.captions.length, reusedElements: reusedCount, renderedElements: renderedCount, overflowCount: manifest.overflowFindings.length };
  } finally {
    await page.close().catch(() => {});
  }
}

async function renderCover(browser, { htmlPath, pngPath, reportPath }) {
  const page = await browser.newPage();
  try {
    await page.setViewport({ width: 1400, height: 1000, deviceScaleFactor: 1 });
    page.on('console', (message) => {
      const t = message.text();
      if (t.startsWith('OTS parsing error')) process.stderr.write(t.slice(0, 500) + '\n');
    });
    await page.goto(pathToFileURL(path.resolve(htmlPath)).href, { waitUntil: 'load' });
    await page.waitForFunction(
      () => window.coverApp?.ready === true || document.querySelector('#status')?.classList.contains('error'),
      { timeout: 30000 }
    );
    if (!(await page.evaluate(() => window.coverApp?.ready === true))) {
      throw new Error(await page.$eval('#status', (e) => e.textContent));
    }
    const report = await page.evaluate(() => window.coverApp.report());
    await writeFile(reportPath, JSON.stringify(report, null, 2));
    if (report.errors.length) throw new Error(report.errors.join('; '));
    const png = await page.evaluate(() => window.coverApp.png());
    await writeFile(pngPath, Buffer.from(png.split(',')[1], 'base64'));
    return { ok: true, png: pngPath, layout: reportPath };
  } finally {
    await page.close().catch(() => {});
  }
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const pkgPath = opts.pkg;
  if (!pkgPath) throw new Error('Missing --pkg <hyperframes/package.json>');

  if (opts.daemon) {
    let lease = await acquireLockedBrowser(pkgPath, 1080, 1920);
    let jobsHandled = 0;
    const ensureFreshBrowser = async () => {
      if (jobsHandled >= 20 || !lease?.browser?.isConnected?.()) {
        try { await lease.close(); } catch {}
        lease = await acquireLockedBrowser(pkgPath, 1080, 1920);
        jobsHandled = 0;
      }
    };
    const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
    process.stdout.write(JSON.stringify({ ready: true }) + '\n');
    for await (const line of rl) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      let req;
      try {
        req = JSON.parse(trimmed);
      } catch (err) {
        process.stdout.write(JSON.stringify({ ok: false, error: 'Invalid JSON: ' + err.message }) + '\n');
        continue;
      }
      if (req.cmd === 'quit') {
        process.stdout.write(JSON.stringify({ ok: true, quit: true }) + '\n');
        break;
      }
      try {
        await ensureFreshBrowser();
        let res;
        if (req.cmd === 'rasterize') {
          res = await rasterizeOverlays(lease.browser, req);
        } else if (req.cmd === 'cover') {
          res = await renderCover(lease.browser, req);
        } else {
          throw new Error('Unknown command: ' + String(req.cmd));
        }
        jobsHandled++;
        process.stdout.write(JSON.stringify(res) + '\n');
      } catch (err) {
        process.stdout.write(JSON.stringify({ ok: false, error: err?.message || String(err) }) + '\n');
      }
    }
    try { await lease.close(); } catch {}
    return;
  }

  const lease = await acquireLockedBrowser(pkgPath, 1080, 1920);
  try {
    if (opts.mode === 'cover') {
      const res = await renderCover(lease.browser, {
        htmlPath: opts.html,
        pngPath: opts.png,
        reportPath: opts.report,
      });
      process.stdout.write(JSON.stringify(res) + '\n');
    } else {
      const res = await rasterizeOverlays(lease.browser, {
        job: opts.job,
        outDir: opts.out,
      });
      process.stdout.write(JSON.stringify(res) + '\n');
    }
  } finally {
    await lease.close();
  }
}

main().catch((err) => {
  process.stderr.write((err?.stack || err?.message || String(err)) + '\n');
  process.exit(1);
});
