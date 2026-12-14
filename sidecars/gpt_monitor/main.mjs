import { SidecarApp, Response } from 'sidecar_sdk';
import { execFile } from 'node:child_process';
import { readFile, readdir, lstat, writeFile, rename, mkdir } from 'node:fs/promises';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const app = new SidecarApp();
const here = dirname(fileURLToPath(import.meta.url));
const scripts = join(here, '../../scripts');
const DATA_DIR = resolve(process.env.GPT_COMMANDER_DATA_DIR || process.env.PLUGIN_DATA ||
  join(homedir(), '.gemini', 'antigravity', 'plugin_data', 'agy-codex'));
const jobs = join(DATA_DIR, 'jobs');
const CONFIG_PATH = join(DATA_DIR, 'usage_config.json');
const CACHE_PATH = join(DATA_DIR, 'quota_cache.json');
const run = promisify(execFile);
const valid = id => typeof id === 'string' && /^[a-zA-Z0-9_-]+$/.test(id);
const active = s => ['running', 'pending'].includes(s.status);
const file = (path, contentType) => async () => new Response(await readFile(join(here, path), 'utf8'),
  { contentType, headers: { 'Cache-Control': 'no-store' } });

const DEFAULT_MODEL = 'gpt-6-astra';
const DEFAULT_EFFORT = 'low';
const VALID_EFFORTS = new Set(['low', 'medium', 'high', 'xhigh']);
const FALLBACK_MODELS = ['gpt-6-astra', 'gpt-reserve', 'gpt-5.6-sol', 'gpt-5.6-terra'];

const DEFAULT_CONFIG = {
  quota_poll_interval_s: 300,
  soft_warn_percent: 20,
  hard_stop_percent: 0,
  auto_downgrade_effort: false,
  enforce_codex_edit: true,
  enforce_codex_read: true,
  max_direct_reads: 2,
  default_model: DEFAULT_MODEL,
  default_effort: DEFAULT_EFFORT,
};

function clampInt(raw, def, min, max) {
  const n = Number(raw);
  return Number.isFinite(n) ? Math.max(min, Math.min(max, Math.round(n))) : def;
}

function normalizeModel(raw) {
  if (typeof raw === 'string') {
    const val = raw.trim();
    if (val && val.toLowerCase() !== 'default') return val;
  }
  return DEFAULT_MODEL;
}

function normalizeEffort(raw) {
  if (typeof raw === 'string') {
    const val = raw.trim().toLowerCase();
    if (VALID_EFFORTS.has(val)) return val;
  }
  return DEFAULT_EFFORT;
}

function normalizeConfig(raw) {
  const s = raw && typeof raw === 'object' ? raw : {};
  return {
    quota_poll_interval_s: clampInt(s.quota_poll_interval_s, 300, 60, 3600),
    soft_warn_percent: clampInt(s.soft_warn_percent, 20, 0, 80),
    hard_stop_percent: clampInt(s.hard_stop_percent, 0, 0, 50),
    auto_downgrade_effort: Boolean(s.auto_downgrade_effort),
    enforce_codex_edit: s.enforce_codex_edit === undefined ? true : Boolean(s.enforce_codex_edit),
    enforce_codex_read: s.enforce_codex_read === undefined ? true : Boolean(s.enforce_codex_read),
    max_direct_reads: clampInt(s.max_direct_reads, 2, 0, 10),
    default_model: normalizeModel(s.default_model),
    default_effort: normalizeEffort(s.default_effort),
  };
}

async function atomicJsonWrite(path, data) {
  await mkdir(dirname(path), { recursive: true });
  const tmp = `${path}.${process.pid}.${Date.now()}.tmp`;
  await writeFile(tmp, JSON.stringify(data, null, 2), 'utf8');
  await rename(tmp, path);
}

async function readJsonFile(path) {
  try {
    const txt = await readFile(path, 'utf8');
    return JSON.parse(txt);
  } catch {
    return null;
  }
}

async function loadUsageConfig() {
  const raw = await readJsonFile(CONFIG_PATH);
  return normalizeConfig(raw);
}

async function python(script, ...args) {
  const opts = { windowsHide: true, timeout: 30000, env: { ...process.env, PYTHONUTF8: '1',
    GPT_COMMANDER_DATA_DIR: DATA_DIR } };
  try {
    const { stdout } = await run('python', [join(scripts, script), ...args], opts);
    return JSON.parse(stdout);
  } catch (err) {
    if (err.stdout) return JSON.parse(err.stdout);
    throw err;
  }
}

function alive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try { process.kill(pid, 0); return true; }
  catch (err) { return err.code === 'EPERM'; }
}

async function optional(path) {
  try {
    if (!(await lstat(path)).isFile()) return '';
    return await readFile(path, 'utf8');
  }
  catch (err) { if (err.code === 'ENOENT') return ''; throw err; }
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

async function listAllStates(limit = 200) {
  let ids;
  try { ids = await readdir(jobs); }
  catch (err) { if (err.code === 'ENOENT') return []; throw err; }
  const states = await Promise.all(ids.map(id => stateFor(id).catch(() => null)));
  return states.filter(Boolean)
    .sort((a, b) => Number(active(b)) - Number(active(a)) ||
      (b.finished_at || b.created_at) - (a.finished_at || a.created_at))
    .slice(0, limit);
}

// --- Disk-backed Quota Cache & Background Scheduler ---
let quotaInFlight = null;
let pollTimer = null;

async function probeAndCacheQuota() {
  if (quotaInFlight) return quotaInFlight;
  quotaInFlight = (async () => {
    const cfg = await loadUsageConfig();
    const interval = cfg.quota_poll_interval_s;
    const prev = (await readJsonFile(CACHE_PATH)) || {};
    let q;
    try {
      q = await python('gpt_quota.py', '--json');
    } catch (err) {
      q = { ok: false, error: err.message };
    }
    const now = Date.now() / 1000;
    const history = Array.isArray(prev.history) ? [...prev.history] : [];
    const wins = Array.isArray(q.windows) ? q.windows : [];
    const w5 = wins.find(w => w?.window_minutes === 300);
    const w7 = wins.find(w => w?.window_minutes === 10080);
    if (q.ok && (w5 || w7)) {
      history.push({
        ts: Math.round(now * 10) / 10,
        rem_5h: w5 ? w5.remaining_percent : null,
        rem_7d: w7 ? w7.remaining_percent : null,
      });
    }
    const entry = {
      quota: q.ok ? q : (prev.quota || q),
      fetched_at: q.ok ? Math.round(now * 10) / 10 : (prev.fetched_at || Math.round(now * 10) / 10),
      next_poll_at: Math.round((now + interval) * 10) / 10,
      poll_interval_s: interval,
      last_error: q.ok ? '' : (q.error || '探测失败'),
      history: history.slice(-48),
    };
    await atomicJsonWrite(CACHE_PATH, entry);
    return { ...entry.quota, ...entry, cached: false };
  })().finally(() => {
    quotaInFlight = null;
  });
  return quotaInFlight;
}

async function scheduleNextPoll() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
  const cfg = await loadUsageConfig();
  const cache = await readJsonFile(CACHE_PATH);
  const now = Date.now() / 1000;
  let delayMs = cfg.quota_poll_interval_s * 1000;
  if (!cache || !cache.quota) {
    delayMs = 500;
  } else if (typeof cache.next_poll_at === 'number') {
    delayMs = Math.max(1000, Math.round((cache.next_poll_at - now) * 1000));
  }
  pollTimer = setTimeout(async () => {
    try { await probeAndCacheQuota(); } catch {}
    scheduleNextPoll();
  }, delayMs);
  if (typeof pollTimer.unref === 'function') pollTimer.unref();
}

scheduleNextPoll();

app.page('/', file('index.html', 'text/html; charset=utf-8'));
app.api('/logo.svg', file('../../assets/logo.svg', 'image/svg+xml'), 'GET');

app.api('/api/jobs', async () => {
  return await listAllStates(40);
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
    catch { /* incomplete trailing line during concurrent append */ }
  }
  return { state, events: events.slice(-300), output, prompt, output_file: state.response_file };
}, 'GET');

app.api('/api/cancel', async ({ job_id }) => {
  if (!valid(job_id) || !(await stateFor(job_id).catch(() => null))) return { error: 'Invalid job ID' };
  return await python('gpt_job_store.py', 'cancel', job_id) || { error: 'Unknown job ID' };
}, 'POST');

app.api('/api/quota', async ({ force }) => {
  if (force === '1') {
    const fresh = await probeAndCacheQuota();
    scheduleNextPoll();
    return fresh;
  }
  const cache = await readJsonFile(CACHE_PATH);
  if (cache && cache.quota) {
    const cfg = await loadUsageConfig();
    return {
      ...cache.quota,
      fetched_at: cache.fetched_at,
      next_poll_at: cache.next_poll_at,
      poll_interval_s: cfg.quota_poll_interval_s,
      last_error: cache.last_error || '',
      history: cache.history || [],
      cached: true,
    };
  }
  const initial = await probeAndCacheQuota();
  scheduleNextPoll();
  return initial;
}, 'GET');

app.api('/api/models', async () => {
  const cache = await readJsonFile(join(homedir(), '.codex', 'models_cache.json'));
  const items = Array.isArray(cache) ? cache : (Array.isArray(cache?.models) ? cache.models : []);
  const models = [];
  for (const item of items) {
    if (item && typeof item === 'object') {
      const slug = item.slug || item.id;
      if (typeof slug === 'string' && slug && !models.includes(slug)) models.push(slug);
    }
  }
  return { models: models.length ? models : FALLBACK_MODELS };
}, 'GET');

app.api('/api/settings', async () => {
  return await loadUsageConfig();
}, 'GET');

app.api('/api/settings', async (body) => {
  const cfg = normalizeConfig(body);
  await atomicJsonWrite(CONFIG_PATH, cfg);
  const cache = await readJsonFile(CACHE_PATH);
  if (cache && cache.fetched_at) {
    cache.poll_interval_s = cfg.quota_poll_interval_s;
    cache.next_poll_at = Math.round((cache.fetched_at + cfg.quota_poll_interval_s) * 10) / 10;
    await atomicJsonWrite(CACHE_PATH, cache);
  }
  await scheduleNextPoll();
  return cfg;
}, 'POST');

app.api('/api/stats', async () => {
  const states = await listAllStates(200);
  const startOfDay = new Date();
  startOfDay.setHours(0, 0, 0, 0);
  const daySec = startOfDay.getTime() / 1000;
  let today_jobs = 0, running_jobs = 0;
  let today_input_tokens = 0, today_output_tokens = 0;
  let total_input_tokens = 0, total_output_tokens = 0;
  for (const s of states) {
    if (active(s)) running_jobs += 1;
    const u = s.usage && typeof s.usage === 'object' ? s.usage : {};
    const inTok = Number(u.input_tokens || 0);
    const outTok = Number(u.output_tokens || 0);
    total_input_tokens += inTok;
    total_output_tokens += outTok;
    if (Number(s.created_at || 0) >= daySec) {
      today_jobs += 1;
      today_input_tokens += inTok;
      today_output_tokens += outTok;
    }
  }
  return {
    today_jobs,
    total_jobs: states.length,
    running_jobs,
    today_input_tokens,
    today_output_tokens,
    total_input_tokens,
    total_output_tokens,
  };
}, 'GET');

app.run();
