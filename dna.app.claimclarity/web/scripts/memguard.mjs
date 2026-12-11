#!/usr/bin/env node
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export function availableGiB(meminfo) {
  const m = /^MemAvailable:\s+(\d+)\s*kB/m.exec(meminfo);
  return m ? Number(m[1]) / 1048576 : null;
}

export function readAvailableGiB(read = () => fs.readFileSync('/proc/meminfo', 'utf8')) {
  try { return availableGiB(read()); } catch { return null; }
}

export function pidAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try { process.kill(pid, 0); return true; } catch (e) { return e?.code === 'EPERM'; }
}

export function tryAcquire({ dir, slots, info, isAlive = pidAlive, fsx = fs }) {
  fsx.mkdirSync(dir, { recursive: true, mode: 0o777 });
  const holders = [];
  for (let i = 0; i < slots; i++) {
    const file = path.join(dir, `slot-${i}.json`);
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        fsx.writeFileSync(file, JSON.stringify(info), { flag: 'wx' });
        return { slot: i, file, release: () => { try { const cur = JSON.parse(fsx.readFileSync(file, 'utf8')); if (cur.pid === info.pid && cur.at === info.at) fsx.unlinkSync(file); } catch { } } };
      } catch (e) {
        if (e?.code !== 'EEXIST') throw e;
        let cur = null;
        try { cur = JSON.parse(fsx.readFileSync(file, 'utf8')); } catch { }
        if (cur && isAlive(cur.pid)) { holders.push(cur); break; }
        try { fsx.unlinkSync(file); } catch { }
      }
    }
  }
  return { holders };
}

export function parseArgs(argv, env = process.env) {
  const sep = argv.indexOf('--');
  const flags = sep >= 0 ? argv.slice(0, sep) : [];
  const cmd = sep >= 0 ? argv.slice(sep + 1) : argv.filter((a) => !a.startsWith('--'));
  const get = (k, d) => { const f = flags.find((a) => a.startsWith(`--${k}=`)); return f ? f.slice(k.length + 3) : d; };
  return {
    minGiB: Number(get('min-gb', env.CLAIMCLARITY_GUARD_MIN_GB ?? 3)),
    slots: Math.max(1, Number(get('slots', env.CLAIMCLARITY_GUARD_SLOTS ?? 2))),
    timeoutS: Number(get('timeout', env.CLAIMCLARITY_GUARD_TIMEOUT ?? 1800)),
    label: get('label', env.CLAIMCLARITY_GUARD_LABEL ?? path.basename(path.resolve(process.cwd(), '..'))),
    dir: env.CLAIMCLARITY_GUARD_DIR ?? '/tmp/claimclarity_heavy',
    cmd,
  };
}

export async function waitForTurn(o, { now = Date.now, sleep = (ms) => new Promise((r) => setTimeout(r, ms)), avail = readAvailableGiB, log = (s) => process.stderr.write(s + '\n'), acquire = tryAcquire } = {}) {
  const t0 = now();
  let lastMsg = '';
  for (;;) {
    const a = avail();
    if (a === null || a >= o.minGiB) {
      const got = acquire({ dir: o.dir, slots: o.slots, info: { pid: process.pid, label: o.label, cmd: o.cmd.join(' ').slice(0, 160), at: new Date(now()).toISOString() } });
      if (got.release) {
        const b = avail();
        if (b === null || b >= o.minGiB) return got;
        got.release();
      } else {
        const msg = `[memguard] waiting: ${o.slots} heavy job slot(s) busy: ${got.holders.map((h) => `${h.label} pid ${h.pid}`).join(', ')}`;
        if (msg !== lastMsg) log((lastMsg = msg));
      }
    } else {
      const msg = `[memguard] waiting: ${a.toFixed(1)} GB available < ${o.minGiB} GB`;
      if (msg !== lastMsg) log((lastMsg = msg));
    }
    if (now() - t0 > o.timeoutS * 1000) throw Object.assign(new Error(`[memguard] gave up after ${o.timeoutS}s: ${lastMsg}`), { code: 75 });
    await sleep(5000);
  }
}

async function main() {
  const o = parseArgs(process.argv.slice(2));
  if (!o.cmd.length) { process.stderr.write('usage: memguard.mjs [--min-gb=3] [--slots=2] [--timeout=1800] [--label=x] -- <command...>\n'); process.exit(64); }
  let got = null;
  if (process.env.CLAIMCLARITY_GUARD_OFF !== '1' && process.env.CLAIMCLARITY_GUARD_HELD !== '1') {
    try { got = await waitForTurn(o); } catch (e) { process.stderr.write(e.message + '\n'); process.exit(e.code ?? 75); }
  }
  const child = spawn(o.cmd[0], o.cmd.slice(1), { stdio: 'inherit', shell: false, env: { ...process.env, CLAIMCLARITY_GUARD_HELD: got ? '1' : (process.env.CLAIMCLARITY_GUARD_HELD ?? '') } });
  const fwd = (sig) => () => child.kill(sig);
  process.on('SIGINT', fwd('SIGINT'));
  process.on('SIGTERM', fwd('SIGTERM'));
  child.on('exit', (code, signal) => { got?.release?.(); process.exit(code ?? (signal ? 128 + 15 : 1)); });
  child.on('error', (e) => { got?.release?.(); process.stderr.write(`[memguard] ${e.message}\n`); process.exit(127); });
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main();
