// Pure-Node audio mixer reusing the locked HyperFrames 0.9.44 DSP chain (carve EQ, ducking, automation & true-peak guard).
import { readFile, readdir, mkdir, rm } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

const execFileAsync = promisify(execFile);

function parseArgs(argv) {
  const opts = {};
  for (let i = 0; i < argv.length; i += 2) {
    if (argv[i]?.startsWith('--')) opts[argv[i].slice(2)] = argv[i + 1];
  }
  return opts;
}

async function loadAudioRuntime(packageFile) {
  const pkg = JSON.parse(await readFile(packageFile, 'utf8'));
  if (pkg.name !== 'hyperframes' || pkg.version !== '0.9.44') {
    throw new Error('Requires the pinned HyperFrames 0.9.44 runtime');
  }
  const dist = path.join(path.dirname(packageFile), 'dist');
  for (const name of (await readdir(dist)).filter((n) => n.startsWith('src-') && n.endsWith('.js'))) {
    const file = path.join(dist, name);
    const text = await readFile(file, 'utf8');
    if (text.includes('processCompositionAudio') && text.includes('applyAudioFxChain')) {
      return await import(pathToFileURL(file).href);
    }
  }
  throw new Error('Pinned HyperFrames audio runtime exports missing');
}

async function measureTruePeak(audioPath) {
  const { stderr } = await execFileAsync(
    'ffmpeg',
    ['-hide_banner', '-i', audioPath, '-af', 'loudnorm=I=-17:TP=-1.5:LRA=11:print_format=json', '-f', 'null', '-'],
    { maxBuffer: 8 * 1024 * 1024 }
  );
  const end = stderr.lastIndexOf('}');
  const start = end !== -1 ? stderr.lastIndexOf('{', end) : -1;
  if (start === -1 || end === -1) return null;
  const data = JSON.parse(stderr.slice(start, end + 1));
  return Number(data.input_tp);
}

async function encodeAac(wavPath, outPath, duration) {
  await execFileAsync(
    'ffmpeg',
    [
      '-y', '-v', 'error', '-i', wavPath,
      '-t', String(duration),
      '-c:a', 'aac', '-b:a', '192k', '-ar', '48000', '-ac', '2',
      outPath,
    ],
    { maxBuffer: 8 * 1024 * 1024 }
  );
}

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  const jobDir = path.resolve(opts.job);
  const outPath = path.resolve(opts.out);
  const pkgPath = path.resolve(opts.pkg);
  const workDir = path.join(path.dirname(outPath), 'audio-work');
  const pcmPath = path.join(path.dirname(outPath), 'audio-source.wav');

  const timeline = JSON.parse(await readFile(path.join(jobDir, 'natural-timeline.json'), 'utf8'));
  const bgmPath = path.join(jobDir, 'bgm-timeline.json');
  const bgm = existsSync(bgmPath) ? JSON.parse(await readFile(bgmPath, 'utf8')) : { enabled: false };
  const totalDuration = Number(timeline.duration);

  const elements = [
    {
      id: 'female-narration',
      src: timeline.audio,
      start: Number(timeline.voiceStart || 0),
      end: Number(timeline.voiceStart || 0) + Number(timeline.voiceDuration || totalDuration),
      mediaStart: 0,
      volume: 1,
      playbackRate: 1,
      loop: false,
    },
  ];

  if (bgm.enabled && bgm.audio) {
    const bed = {
      id: 'music-bed',
      src: bgm.audio,
      start: 0,
      end: totalDuration,
      mediaStart: 0,
      volume: 1,
      playbackRate: 1,
      loop: false,
    };
    if (bgm['data-fx-chain']) bed.fxChain = JSON.stringify(bgm['data-fx-chain']);
    if (bgm['data-automation']) bed.automation = JSON.stringify(bgm['data-automation']);
    elements.push(bed);
  }

  await mkdir(workDir, { recursive: true });
  const runtime = await loadAudioRuntime(pkgPath);
  try {
    const res = await runtime.processCompositionAudio(
      elements,
      jobDir,
      workDir,
      outPath,
      totalDuration,
      undefined,
      { keepEncoderInputAt: pcmPath },
      jobDir
    );
    if (!res?.success || !existsSync(outPath)) {
      throw new Error('Audio mix failed: ' + JSON.stringify(res?.failures || res?.error || res || 'no output'));
    }

    // Delivery true-peak guard matching HyperFrames <= -1.0 dBTP contract.
    let tp = await measureTruePeak(outPath);
    if (tp !== null && tp > -1.05 && existsSync(pcmPath)) {
      let ceiling = -1.2;
      for (let pass = 0; pass < 3; pass++) {
        const limitedWav = path.join(workDir, `limited-${pass}.wav`);
        await runtime.applyAudioFxChain(
          pcmPath,
          { version: 1, nodes: [{ type: 'truepeak', id: 'delivery', params: { ceiling } }] },
          limitedWav,
          { trackId: 'delivery' }
        );
        await encodeAac(limitedWav, outPath, totalDuration);
        tp = await measureTruePeak(outPath);
        if (tp === null || tp <= -1.05) break;
        ceiling = Math.max(-3.5, ceiling - (tp + 1.15));
      }
    }

    process.stdout.write(JSON.stringify({ ok: true, audio: outPath, duration: totalDuration, truePeakDbtp: tp }) + '\n');
  } finally {
    await rm(workDir, { recursive: true, force: true }).catch(() => {});
    await rm(pcmPath, { force: true }).catch(() => {});
  }
}

main().catch((err) => {
  process.stderr.write((err?.stack || err?.message || String(err)) + '\n');
  process.exit(1);
});
