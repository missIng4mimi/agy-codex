import { SidecarApp, Response } from 'sidecar_sdk';
import { execFile } from 'node:child_process';
import * as fs from 'node:fs/promises';
import { readFile, readdir, lstat, writeFile, rename, mkdir } from 'node:fs/promises';
import os, { homedir } from 'node:os';
import path, { dirname, join, resolve } from 'node:path';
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

const DEFAULT_MODEL = 'gpt-6.3-astra';
const DEFAULT_EFFORT = 'low';
const VALID_EFFORTS = new Set(['low', 'medium', 'high', 'xhigh']);
const FALLBACK_MODELS = ['gpt-6.3-astra'];

const DEFAULT_CONFIG = {
  quota_poll_interval_s: 300,
  soft_warn_percent: 20,
  hard_stop_percent: 0,
  auto_downgrade_effort: false,
  enforce_codex_edit: true,
  enforce_codex_read: true,
  enforce_codex_cmd: true,
  max_direct_reads: 0,
  default_model: DEFAULT_MODEL,
  default_effort: DEFAULT_EFFORT,
};

function clampInt(raw, def, min, max) {
  const n = Number(raw);
  return Number.isFinite(n) ? Math.max(min, Math.min(max, Math.round(n))) : def;
}

function isAllowedModel(slug) {
  if (typeof slug !== 'string') return false;
  const m = slug.trim().match(/^gpt-(\d+)(?:\.(\d+))?(?:-([a-z0-9._-]+))?$/i);
  if (!m) return false;
  const major = Number(m[1]);
  const minor = Number(m[2] || 0);
  const tier = (m[3] || '').toLowerCase();
  if (major > 6 || (major === 6 && minor > 3)) return true;
  if (major === 6 && minor === 3) {
    return ['astra', 'pro', 'ultra', 'max'].includes(tier);
  }
  return false;
}

function normalizeModel(v) {
  if (!isAllowedModel(v)) return DEFAULT_MODEL;
  return String(v).trim();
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
    enforce_codex_cmd: s.enforce_codex_cmd === undefined ? true : Boolean(s.enforce_codex_cmd),
    max_direct_reads: clampInt(s.max_direct_reads, 0, 0, 10),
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
  const isGemini = script === 'gemini_key_client.py';
  if (isGemini) await ensureGeminiDefaults();
  const opts = { windowsHide: true, timeout: 30000, env: { ...process.env, PYTHONUTF8: '1',
    GPT_COMMANDER_DATA_DIR: DATA_DIR } };
  if (isGemini) {
    opts.env.GEMINI_BASE_URL = '';
    opts.timeout = 130000;
  }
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
      if (!isAllowedModel(item.slug)) continue;
      const slug = item.slug.trim();
      if (!models.includes(slug)) models.push(slug);
    }
  }
  return { models: models.length ? models : FALLBACK_MODELS };
}, 'GET');

app.api('/api/reset-quota', async (body) => {
  const args = ['--reset-quota', '--json'];
  if (body && body.credit_id) {
    args.push('--credit-id', String(body.credit_id));
  }
  const res = await python('gpt_worker.py', ...args);
  if (res && res.ok) {
    await probeAndCacheQuota();
    scheduleNextPoll();
  }
  return res || { ok: false, error: '重置请求无响应' };
}, 'POST');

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

const GEMINI_CONFIG_PATH = join(DATA_DIR, 'gemini_config.json');

function maskSecret(s) {
  if (!s) return '';
  if (s.length <= 8) return '***';
  return s.slice(0, 4) + '••••' + s.slice(-4);
}

const DEFAULT_GEMINI_MODEL = 'gemini-3.5-flash-lite';
const FALLBACK_GEMINI_MODELS = [
  'gemini-3.5-flash-lite',
  'gemini-3.5-flash',
  'gemini-3.8-flash',
  'gemini-4-neon',
  'gemini-4-argon',
  'gemini-2.5-pro',
];

const GEMINI_DEFAULTS = { api_mode: 'ai_studio', timeout_s: 120, base_url: '' };

// Preserve keys, model and other legacy fields while resetting hidden settings.
async function ensureGeminiDefaults() {
  const saved = (await readJsonFile(GEMINI_CONFIG_PATH)) || {};
  if (Object.entries(GEMINI_DEFAULTS).some(([key, value]) => saved[key] !== value)) {
    await atomicJsonWrite(GEMINI_CONFIG_PATH, { ...saved, ...GEMINI_DEFAULTS });
  }
}

app.api('/api/gemini-config', async () => {
  const saved = (await readJsonFile(GEMINI_CONFIG_PATH)) || {};
  const fileKey = String(saved.api_key || '').trim();
  const envKey = String(process.env.GEMINI_API_KEY || process.env.GOOGLE_API_KEY || '').trim();
  const activeKey = fileKey || envKey;
  return {
    has_key: Boolean(activeKey),
    key_masked: maskSecret(activeKey),
    source: fileKey ? 'local' : (envKey ? 'env' : 'none'),
    model: String(saved.model || DEFAULT_GEMINI_MODEL).trim() || DEFAULT_GEMINI_MODEL,
    ...GEMINI_DEFAULTS,
  };
}, 'GET');

app.api('/api/gemini-config', async (body) => {
  const prev = (await readJsonFile(GEMINI_CONFIG_PATH)) || {};
  const next = {
    api_key: body?.clear_key ? '' : (String(body?.api_key || '').trim() || String(prev.api_key || '').trim()),
    model: String(body?.model || prev.model || DEFAULT_GEMINI_MODEL).trim() || DEFAULT_GEMINI_MODEL,
    ...GEMINI_DEFAULTS,
  };
  await atomicJsonWrite(GEMINI_CONFIG_PATH, next);
  const envKey = String(process.env.GEMINI_API_KEY || process.env.GOOGLE_API_KEY || '').trim();
  const activeKey = next.api_key || envKey;
  return {
    ok: true,
    has_key: Boolean(activeKey),
    key_masked: maskSecret(activeKey),
    source: next.api_key ? 'local' : (envKey ? 'env' : 'none'),
    model: next.model,
    api_mode: next.api_mode,
    base_url: next.base_url,
    timeout_s: next.timeout_s,
  };
}, 'POST');

app.api('/api/gemini-models', async () => {
  try {
    const res = await python('gemini_key_client.py', '--models');
    if (res && Array.isArray(res.models) && res.models.length) {
      return { ok: Boolean(res.ok), models: res.models, source: res.source || 'live', error: res.error || '' };
    }
  } catch (err) {
    return { ok: false, models: FALLBACK_GEMINI_MODELS, source: 'fallback', error: err.message };
  }
  return { ok: false, models: FALLBACK_GEMINI_MODELS, source: 'fallback', error: '' };
}, 'GET');

app.api('/api/gemini-test', async (body) => {
  const args = [];
  const prompt = String(body?.prompt || '').trim();
  if (prompt) {
    args.push('--prompt', prompt);
  } else {
    args.push('--test');
  }
  const model = String(body?.model || '').trim();
  if (model) {
    args.push('--model', model);
  }
  const res = await python('gemini_key_client.py', ...args);
  return res || { ok: false, error: 'Gemini 探测无响应' };
}, 'POST');

app.api('/api/gemini-usage', async () => {
  const now = new Date();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const dow = (todayStart.getDay() + 6) % 7;
  const weekStart = new Date(todayStart);
  weekStart.setDate(todayStart.getDate() - dow);
  const monthStart = new Date(now.getFullYear(), now.getMonth(), 1);
  const todayKey = fmtDateKey(todayStart);
  const weekStartKey = fmtDateKey(weekStart);
  const monthStartKey = fmtDateKey(monthStart);

  const records = await readGeminiUsageRecords();
  const day = emptyBucket('当日', todayKey);
  const week = emptyBucket('当周（自然周）', `${weekStartKey.slice(5)} ~ ${todayKey.slice(5)}`);
  const month = emptyBucket('当月（自然月）', todayKey.slice(0, 7));
  const total = emptyBucket('累计', '全部记录');
  let okCount = 0;
  let failCount = 0;

  for (const r of records) {
    if (r.ok === false) failCount += 1;
    else okCount += 1;
    addUsage(total, r);
    if (r.date === todayKey) addUsage(day, r);
    if (r.date >= weekStartKey && r.date <= todayKey) addUsage(week, r);
    if (r.date >= monthStartKey && r.date <= todayKey) addUsage(month, r);
  }

  const recent = records.slice(-30).reverse();
  return {
    generated_at: Math.round(Date.now() / 1000),
    ok_calls: okCount,
    fail_calls: failCount,
    day,
    week,
    month,
    total,
    recent,
  };
}, 'GET');

const CODEX_SESSIONS_DIR = path.join(os.homedir(), '.codex', 'sessions');
const GEMINI_USAGE_PATH = path.join(DATA_DIR, 'gemini_usage.jsonl');

function parseCodexTokenLine(line) {
  if (!line) return null;
  if (!line.includes('"token_count"') && !line.includes('"token_usage_record"')) return null;
  try {
    const ev = JSON.parse(line);
    const tot = ev?.payload?.info?.total_token_usage || ev?.payload?.thread_token_usage;
    if (tot && (Number(tot.input_tokens || 0) > 0 || Number(tot.output_tokens || 0) > 0)) {
      const inTok = Number(tot.input_tokens || 0);
      const outTok = Number(tot.output_tokens || 0);
      return {
        input_tokens: inTok,
        cached_input_tokens: Number(tot.cached_input_tokens || 0),
        output_tokens: outTok,
        reasoning_output_tokens: Number(tot.reasoning_output_tokens || 0),
        total_tokens: Number(tot.total_tokens || (inTok + outTok)),
      };
    }
  } catch {
    // ignore malformed line
  }
  return null;
}

async function readSessionFileUsage(filePath) {
  try {
    const raw = await fs.readFile(filePath, 'utf8');
    const lines = raw.split(/\r?\n/);
    for (let i = lines.length - 1; i >= 0; i--) {
      const parsed = parseCodexTokenLine(lines[i]);
      if (parsed) return parsed;
    }
  } catch {
    return null;
  }
  return null;
}

async function readThreadTokenUsage(threadId, createdAtSec) {
  if (!threadId || !createdAtSec) return null;
  const base = new Date(Number(createdAtSec) * 1000);
  if (Number.isNaN(base.getTime())) return null;
  // Check local date and adjacent UTC boundary day
  for (const offsetDays of [0, -1, 1]) {
    const d = new Date(base.getTime() + offsetDays * 86400000);
    const yyyy = String(d.getFullYear());
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    const dayDir = path.join(CODEX_SESSIONS_DIR, yyyy, mm, dd);
    let files = [];
    try {
      files = await fs.readdir(dayDir);
    } catch {
      continue;
    }
    const match = files.find((f) => f.endsWith('.jsonl') && f.includes(threadId));
    if (match) {
      const u = await readSessionFileUsage(path.join(dayDir, match));
      if (u) return u;
    }
  }
  return null;
}

async function readGeminiUsageRecords() {
  let raw = '';
  try {
    raw = await fs.readFile(GEMINI_USAGE_PATH, 'utf8');
  } catch {
    return [];
  }
  const out = [];
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    try {
      const rec = JSON.parse(trimmed);
      if (!rec || typeof rec !== 'object') continue;
      const ts = Number(rec.ts || 0);
      const dateKey = typeof rec.date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(rec.date)
        ? rec.date
        : (ts > 0 ? fmtDateKey(new Date(ts * 1000)) : '');
      if (!dateKey) continue;
      const inTok = Number(rec.input_tokens || 0);
      const outTok = Number(rec.output_tokens || 0);
      out.push({
        ts,
        date: dateKey,
        model: String(rec.model || ''),
        api_mode: String(rec.api_mode || ''),
        ok: rec.ok !== false,
        latency_ms: Number(rec.latency_ms || 0),
        input_tokens: inTok,
        cached_input_tokens: Number(rec.cached_input_tokens || 0),
        output_tokens: outTok,
        reasoning_output_tokens: Number(rec.reasoning_output_tokens || 0),
        total_tokens: Number(rec.total_tokens || (inTok + outTok)),
        prompt_preview: String(rec.prompt_preview || ''),
        error: String(rec.error || ''),
      });
    } catch {
      // ignore malformed line
    }
  }
  return out;
}

app.api('/api/stats', async () => {
  const states = await listAllStates(200);
  const startOfDay = new Date();
  startOfDay.setHours(0, 0, 0, 0);
  const daySec = startOfDay.getTime() / 1000;
  const todayKey = fmtDateKey(startOfDay);

  let today_jobs = 0, running_jobs = 0;
  let today_input_tokens = 0, today_output_tokens = 0;
  let total_input_tokens = 0, total_output_tokens = 0;
  for (const s of states) {
    if (active(s)) running_jobs += 1;
    const u = s.usage && typeof s.usage === 'object' ? s.usage : {};
    let inTok = Number(u.input_tokens || 0);
    let outTok = Number(u.output_tokens || 0);
    if (inTok === 0 && outTok === 0 && s.thread_id) {
      const fallback = await readThreadTokenUsage(s.thread_id, s.created_at);
      if (fallback) {
        inTok = fallback.input_tokens;
        outTok = fallback.output_tokens;
      }
    }
    total_input_tokens += inTok;
    total_output_tokens += outTok;
    if (Number(s.created_at || 0) >= daySec) {
      today_jobs += 1;
      today_input_tokens += inTok;
      today_output_tokens += outTok;
    }
  }

  const gemRecords = await readGeminiUsageRecords();
  let g_today_calls = 0, g_today_in = 0, g_today_out = 0;
  let g_total_in = 0, g_total_out = 0;
  for (const r of gemRecords) {
    g_total_in += r.input_tokens;
    g_total_out += r.output_tokens;
    if (r.date === todayKey) {
      g_today_calls += 1;
      g_today_in += r.input_tokens;
      g_today_out += r.output_tokens;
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
    codex: {
      today_jobs,
      total_jobs: states.length,
      running_jobs,
      today_input_tokens,
      today_output_tokens,
      total_input_tokens,
      total_output_tokens,
    },
    gemini: {
      today_calls: g_today_calls,
      total_calls: gemRecords.length,
      today_input_tokens: g_today_in,
      today_output_tokens: g_today_out,
      total_input_tokens: g_total_in,
      total_output_tokens: g_total_out,
    },
  };
}, 'GET');

function fmtDateKey(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function emptyBucket(label, range) {
  return {
    label,
    range,
    sessions: 0,
    input_tokens: 0,
    cached_input_tokens: 0,
    output_tokens: 0,
    reasoning_output_tokens: 0,
    total_tokens: 0,
  };
}

function addUsage(bucket, u) {
  bucket.sessions += 1;
  bucket.input_tokens += Number(u.input_tokens || 0);
  bucket.cached_input_tokens += Number(u.cached_input_tokens || 0);
  bucket.output_tokens += Number(u.output_tokens || 0);
  bucket.reasoning_output_tokens += Number(u.reasoning_output_tokens || 0);
  bucket.total_tokens += Number(u.total_tokens || (Number(u.input_tokens || 0) + Number(u.output_tokens || 0)));
}

app.api('/api/stats/calendar', async () => {
  const now = new Date();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const dow = (todayStart.getDay() + 6) % 7; // Monday = 0 .. Sunday = 6
  const weekStart = new Date(todayStart);
  weekStart.setDate(todayStart.getDate() - dow);
  const monthStart = new Date(now.getFullYear(), now.getMonth(), 1);

  const scanStart = weekStart < monthStart ? new Date(weekStart) : new Date(monthStart);
  const todayKey = fmtDateKey(todayStart);
  const weekStartKey = fmtDateKey(weekStart);
  const monthStartKey = fmtDateKey(monthStart);

  const weekRange = `${weekStartKey.slice(5)} ~ ${todayKey.slice(5)}`;
  const monthRange = todayKey.slice(0, 7);

  const cDay = emptyBucket('当日', todayKey);
  const cWeek = emptyBucket('当周（自然周）', weekRange);
  const cMonth = emptyBucket('当月（自然月）', monthRange);
  const cDailyMap = new Map();

  for (let cur = new Date(scanStart); cur <= todayStart; cur.setDate(cur.getDate() + 1)) {
    const key = fmtDateKey(cur);
    const [yyyy, mm, dd] = key.split('-');
    const dayDir = path.join(CODEX_SESSIONS_DIR, yyyy, mm, dd);
    let files = [];
    try {
      files = await fs.readdir(dayDir);
    } catch {
      continue;
    }
    const jsonlFiles = files.filter((f) => f.endsWith('.jsonl'));
    if (!jsonlFiles.length) continue;

    for (const f of jsonlFiles) {
      const u = await readSessionFileUsage(path.join(dayDir, f));
      if (!u) continue;
      if (key === todayKey) addUsage(cDay, u);
      if (key >= weekStartKey && key <= todayKey) addUsage(cWeek, u);
      if (key >= monthStartKey && key <= todayKey) {
        addUsage(cMonth, u);
        if (!cDailyMap.has(key)) cDailyMap.set(key, emptyBucket(key, key));
        addUsage(cDailyMap.get(key), u);
      }
    }
  }

  const gDay = emptyBucket('当日', todayKey);
  const gWeek = emptyBucket('当周（自然周）', weekRange);
  const gMonth = emptyBucket('当月（自然月）', monthRange);
  const gDailyMap = new Map();
  const gemRecords = await readGeminiUsageRecords();

  for (const r of gemRecords) {
    const key = r.date;
    if (key === todayKey) addUsage(gDay, r);
    if (key >= weekStartKey && key <= todayKey) addUsage(gWeek, r);
    if (key >= monthStartKey && key <= todayKey) {
      addUsage(gMonth, r);
      if (!gDailyMap.has(key)) gDailyMap.set(key, emptyBucket(key, key));
      addUsage(gDailyMap.get(key), r);
    }
  }

  const codexDaily = Array.from(cDailyMap.values()).sort((a, b) => (a.label < b.label ? 1 : -1));
  const geminiDaily = Array.from(gDailyMap.values()).sort((a, b) => (a.label < b.label ? 1 : -1));

  return {
    generated_at: Math.round(Date.now() / 1000),
    day: cDay,
    week: cWeek,
    month: cMonth,
    daily: codexDaily,
    codex: {
      day: cDay,
      week: cWeek,
      month: cMonth,
      daily: codexDaily,
    },
    gemini: {
      day: gDay,
      week: gWeek,
      month: gMonth,
      daily: geminiDaily,
    },
  };
}, 'GET');

app.run();
