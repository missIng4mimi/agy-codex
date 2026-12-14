import { SidecarApp, Response } from 'sidecar_sdk';
import { execFile } from 'node:child_process';
import { readFile, readdir, lstat } from 'node:fs/promises';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const app = new SidecarApp();
const here = dirname(fileURLToPath(import.meta.url));
const scripts = join(here, '../../scripts');
const DATA_DIR = resolve(process.env.GPT_COMMANDER_DATA_DIR || process.env.PLUGIN_DATA ||
  join(homedir(), '.gemini', 'antigravity', 'plugin_data', 'gpt-commander'));
const jobs = join(DATA_DIR, 'jobs');
const run = promisify(execFile);
const valid = id => typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id);
const active = s => ['running', 'pending'].includes(s.status);
const file = (path, contentType) => async () => new Response(await readFile(join(here, path), 'utf8'),
  { contentType, headers: { 'Cache-Control': 'no-store' } });

async function python(script, ...args) {
  const opts = { windowsHide: true, timeout: 30000, env: { ...process.env, PYTHONUTF8: '1',
    GPT_COMMANDER_DATA_DIR: DATA_DIR } };
  try {
    const { stdout } = await run('python', [join(scripts, script), ...args], opts);
    return JSON.parse(stdout);
  } catch (err) {
    // The quota command also returns valid JSON when the subscription is exhausted.
    if (err.stdout) return JSON.parse(err.stdout);
    throw err;
  }
}

function alive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try { process.kill(pid, 0); return true; }
  catch (err) { return err.code === 'EPERM'; }
}

async function stateFor(id) {
  if (!valid(id)) return null;
  const dir = join(jobs, id);
  if (!(await lstat(jobs)).isDirectory() || !(await lstat(dir)).isDirectory()) return null;
  const raw = await optional(join(dir, 'state.json'));
  if (!raw) return null;
  const s = JSON.parse(raw);
  if (s.job_id !== id) return null;
  if (active(s)) {
    const now = Date.now() / 1000;
    if (s.started_at) {
      s.elapsed_s = Math.max(0, now - s.started_at);
      s.idle_s = Math.max(0, now - (s.last_activity_at || s.started_at));
    }
    s.worker_alive = alive(s.worker_pid);
    const age = now - (s.started_at || s.created_at);
    if (!s.worker_alive && age > (s.worker_pid ? 3 : 15)) {
      return python('gpt_job_store.py', 'status', id);
    }
  }
  return s;
}

async function optional(path) {
  try {
    if (!(await lstat(path)).isFile()) return '';
    return await readFile(path, 'utf8');
  }
  catch (err) { if (err.code === 'ENOENT') return ''; throw err; }
}

app.page('/', file('index.html', 'text/html; charset=utf-8'));
app.api('/logo.svg', file('../../assets/logo.svg', 'image/svg+xml'), 'GET');
app.api('/api/jobs', async () => {
  let ids;
  try { ids = await readdir(jobs); }
  catch (err) { if (err.code === 'ENOENT') return []; throw err; }
  const states = await Promise.all(ids.map(id => stateFor(id).catch(err => {
    if (err.code !== 'ENOENT') console.error(id, err.message);
    return null;
  })));
  return states.filter(Boolean).sort((a, b) => Number(active(b)) - Number(active(a)) ||
    (b.finished_at || b.created_at) - (a.finished_at || a.created_at)).slice(0, 40);
}, 'GET');

app.api('/api/job', async ({ id }) => {
  const state = await stateFor(id).catch(err => {
    if (err.code !== 'ENOENT') throw err;
    return null;
  });
  if (!state) return { error: 'Invalid job ID' };
  const [raw, output, prompt] = await Promise.all(['events.jsonl', 'output.md', 'prompt.md']
    .map(name => optional(join(jobs, id, name))));
  const events = [];
  for (const line of raw.split('\n')) {
    try { if (line.trim()) events.push(JSON.parse(line)); }
    catch { /* A concurrent append can leave an incomplete final line. */ }
  }
  return { state, events, output, prompt, output_file: state.response_file };
}, 'GET');

app.api('/api/cancel', async ({ job_id }) => {
  if (!valid(job_id) || !(await stateFor(job_id).catch(() => null))) return { error: 'Invalid job ID' };
  // One implementation owns cancel.flag, taskkill /F /T /PID and atomic terminal writes.
  return await python('gpt_job_store.py', 'cancel', job_id) || { error: 'Unknown job ID' };
}, 'POST');

let quota, expires = 0;
app.api('/api/quota', ({ force }) => {
  if (force === '1' || Date.now() >= expires) {
    expires = Date.now() + 30000;
    quota = python('gpt_quota.py', '--json').catch(err => ({ ok: false, error: err.message }));
  }
  return quota;
}, 'GET');

app.run();
