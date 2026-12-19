// Compute endpoint profiles shared by the CLI (npm run compute) and the viewer's dev server.
// Resolution order (later wins): compute.config.example.json → compute.config.json →
// MA_COMPUTE_PROFILE → per-endpoint MA_* environment variables. Secrets are only ever read
// from the environment variables a profile names; they are never written to disk or sent
// to the browser. Mirrors .agents/skills/scan-to-threejs/scripts/compute_config.py.
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../..');
export const EXAMPLE_PATH = resolve(ROOT, 'compute.config.example.json');
export const configPath = (env = process.env) => resolve(ROOT, env.MA_COMPUTE_CONFIG || 'compute.config.json');

/** Text that still has to be replaced before an endpoint can be used. */
export const PLACEHOLDER = /NEO_MAC_PRO_HOST|SERVED_(?:VISION_)?MODEL_NAME|OPENAI_(?:VISION_)?MODEL_NAME/;
const KINDS = ['llm', 'vision', 'worker'];

function readJSON(path) {
  return JSON.parse(readFileSync(path, 'utf8'));
}

/** The raw profile file (user config if present, else the example). */
export function loadFile(env = process.env) {
  const path = configPath(env);
  if (existsSync(path)) return { path, exists: true, data: readJSON(path) };
  return { path, exists: false, data: readJSON(EXAMPLE_PATH) };
}

function overlay(kind, base, env) {
  const v = (name) => env[`MA_${kind.toUpperCase()}_${name}`];
  const url = kind === 'worker' ? env.MA_WORKER_URL : v('BASE_URL');
  const ep = base ? { ...base } : null;
  if (!url && !ep) return null;
  const out = ep ?? {};
  if (url) out.baseUrl = url;
  if (kind !== 'worker' && v('MODEL')) out.model = v('MODEL');
  if (kind === 'vision' && url) out.enabled = true;
  return out;
}

function secret(kind, ep, env) {
  if (!ep) return undefined;
  if (kind === 'worker') return env.MA_WORKER_TOKEN || (ep.tokenEnv ? env[ep.tokenEnv] : undefined);
  return env[`MA_${kind.toUpperCase()}_API_KEY`] || (ep.apiKeyEnv ? env[ep.apiKeyEnv] : undefined);
}

/**
 * Resolve the active profile. Returns endpoints with `secret` filled from the environment;
 * use `publicView` before showing it anywhere.
 */
export function resolveCompute({ env = process.env, profile } = {}) {
  const file = loadFile(env);
  const profiles = file.data.profiles ?? {};
  const name = profile || env.MA_COMPUTE_PROFILE || file.data.activeProfile || 'local';
  if (!profiles[name]) throw new Error(`Unknown compute profile "${name}". Known: ${Object.keys(profiles).join(', ')}`);
  const p = profiles[name];
  const endpoints = {};
  for (const kind of KINDS) {
    const ep = overlay(kind, p[kind], env);
    if (!ep) { endpoints[kind] = null; continue; }
    ep.baseUrl = String(ep.baseUrl ?? '').replace(/\/+$/, '');
    ep.configured = Boolean(ep.baseUrl) && !PLACEHOLDER.test(ep.baseUrl) && !(ep.model && PLACEHOLDER.test(ep.model));
    if (kind === 'vision' && ep.enabled === false) ep.configured = false;
    ep.secret = secret(kind, ep, env);
    endpoints[kind] = ep;
  }
  return { name, label: p.label ?? name, description: p.description ?? '', file: file.path, fileExists: file.exists,
    profiles: Object.entries(profiles).map(([id, v]) => ({ id, label: v.label ?? id })), endpoints };
}

/** Same data without secrets (safe for the browser and logs). */
export function publicView(resolved) {
  const endpoints = {};
  for (const [kind, ep] of Object.entries(resolved.endpoints)) {
    if (!ep) { endpoints[kind] = null; continue; }
    const { secret: s, ...rest } = ep;
    endpoints[kind] = { ...rest, hasSecret: Boolean(s) };
  }
  return { ...resolved, endpoints };
}

/** Persist the active profile. Creates compute.config.json from the example if needed. */
export function setActiveProfile(name, env = process.env) {
  const file = loadFile(env);
  if (!file.data.profiles?.[name]) throw new Error(`Unknown compute profile "${name}"`);
  file.data.activeProfile = name;
  writeFileSync(file.path, JSON.stringify(file.data, null, 2) + '\n');
  return file.path;
}

async function probe(url, headers, timeoutMs) {
  const started = performance.now();
  try {
    const res = await fetch(url, { headers, signal: AbortSignal.timeout(timeoutMs) });
    const ms = Math.round(performance.now() - started);
    let body = null;
    try { body = await res.json(); } catch { /* not JSON */ }
    return { ok: res.ok, status: res.status, ms, body };
  } catch (error) {
    return { ok: false, status: 0, ms: Math.round(performance.now() - started), error: String(error?.cause?.code || error?.name || error) };
  }
}

/** Health of each endpoint: OpenAI-compatible /models for LLM/vision, /v1/health for the worker. */
export async function checkCompute(resolved, { timeoutMs = 4000 } = {}) {
  const out = {};
  for (const [kind, ep] of Object.entries(resolved.endpoints)) {
    if (!ep) { out[kind] = { state: 'unused', detail: 'Not used by this profile' }; continue; }
    if (!ep.configured) { out[kind] = { state: 'unconfigured', detail: ep.enabled === false ? 'Disabled in the profile' : 'Host or model is still a placeholder' }; continue; }
    const headers = ep.secret ? { Authorization: `Bearer ${ep.secret}` } : {};
    if (kind === 'worker') {
      const r = await probe(`${ep.baseUrl}/v1/health`, headers, timeoutMs);
      out[kind] = r.ok
        ? { state: 'ok', ms: r.ms, detail: `${r.body?.tasks?.length ?? 0} tasks, GPU ${r.body?.gpu ?? 'default'}`, info: r.body }
        : { state: 'down', ms: r.ms, detail: r.error ?? `HTTP ${r.status}${r.status === 401 ? ' (check the worker token)' : ''}` };
      continue;
    }
    const r = await probe(`${ep.baseUrl}/models`, headers, timeoutMs);
    const models = Array.isArray(r.body?.data) ? r.body.data.map((m) => m.id) : [];
    if (!r.ok) out[kind] = { state: 'down', ms: r.ms, detail: r.error ?? `HTTP ${r.status}` };
    else if (ep.model && models.length && !models.includes(ep.model)) out[kind] = { state: 'warn', ms: r.ms, detail: `Server is up but does not list "${ep.model}" (serves: ${models.slice(0, 4).join(', ')})`, models };
    else out[kind] = { state: 'ok', ms: r.ms, detail: models.length ? `Serving ${models.slice(0, 3).join(', ')}` : 'Reachable', models };
  }
  return out;
}

/**
 * Shell `export` lines for agents that speak the OpenAI API (Codex CLI, OpenCode, Aider, …).
 * Keys are emitted as references to the variable that holds them, never as values.
 */
export function agentEnv(resolved) {
  const q = (v) => `'${String(v).replace(/'/g, `'\\''`)}'`;
  const lines = [`export MA_COMPUTE_PROFILE=${q(resolved.name)}`];
  const llm = resolved.endpoints.llm;
  if (llm?.configured) {
    lines.push(`export OPENAI_BASE_URL=${q(llm.baseUrl)}`, `export OPENAI_API_BASE=${q(llm.baseUrl)}`);
    if (llm.model) lines.push(`export OPENAI_MODEL=${q(llm.model)}`);
    const keyVar = llm.apiKeyEnv || 'MA_LLM_API_KEY';
    lines.push(`export OPENAI_API_KEY="\${${keyVar}:-not-needed}"`);
  }
  const worker = resolved.endpoints.worker;
  if (worker?.configured) lines.push(`export MA_WORKER_URL=${q(worker.baseUrl)}`);
  return lines;
}
