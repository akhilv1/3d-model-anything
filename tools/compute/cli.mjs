#!/usr/bin/env node
// npm run compute -- <command>
//   status            show the active profile and check each endpoint
//   profiles          list profiles
//   use <profile>     make a profile active (writes compute.config.json)
//   env               print `export` lines that point an OpenAI-compatible agent at the profile's LLM
//   chat "<prompt>"   one-shot request to the profile's LLM (smoke test)
//   --profile <name>  use a profile for this command only
import { agentEnv, checkCompute, publicView, resolveCompute, setActiveProfile } from './config.mjs';

const args = process.argv.slice(2);
const flag = args.indexOf('--profile');
const profile = flag >= 0 ? args.splice(flag, 2)[1] : undefined;
const [command = 'status', ...rest] = args;
const icon = { ok: '●', warn: '◐', down: '✕', unconfigured: '○', unused: '·' };

try {
  if (command === 'profiles') {
    const r = resolveCompute({ profile });
    for (const p of r.profiles) console.log(`${p.id === r.name ? '*' : ' '} ${p.id.padEnd(26)} ${p.label}`);
  } else if (command === 'use') {
    if (!rest[0]) throw new Error('usage: npm run compute -- use <profile>');
    console.log(`Active profile: ${rest[0]} (saved to ${setActiveProfile(rest[0])})`);
  } else if (command === 'env') {
    console.log(agentEnv(resolveCompute({ profile })).join('\n'));
  } else if (command === 'chat') {
    const r = resolveCompute({ profile });
    const llm = r.endpoints.llm;
    if (!llm?.configured) throw new Error(`Profile "${r.name}" has no configured LLM endpoint`);
    const res = await fetch(`${llm.baseUrl}/chat/completions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(llm.secret ? { Authorization: `Bearer ${llm.secret}` } : {}) },
      body: JSON.stringify({ model: llm.model, messages: [{ role: 'user', content: rest.join(' ') || 'Reply with the single word: ready' }],
        // OpenAI's newer models take max_completion_tokens; vLLM/llama.cpp take max_tokens
        ...(new URL(llm.baseUrl).hostname === 'api.openai.com' ? { max_completion_tokens: 400 } : { max_tokens: 200 }) }),
      signal: AbortSignal.timeout(120000),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${JSON.stringify(body).slice(0, 300)}`);
    console.log(body.choices?.[0]?.message?.content ?? JSON.stringify(body));
  } else if (command === 'status') {
    const r = resolveCompute({ profile });
    const view = publicView(r);
    console.log(`Profile: ${r.name} — ${r.label}${r.fileExists ? '' : ' (from compute.config.example.json; copy it to compute.config.json to edit)'}`);
    const health = await checkCompute(r);
    for (const [kind, h] of Object.entries(health)) {
      const ep = view.endpoints[kind];
      const where = ep ? `${ep.baseUrl}${ep.model ? ` (${ep.model})` : ''}` : '';
      console.log(`${icon[h.state] ?? '?'} ${kind.padEnd(7)} ${h.state.padEnd(13)} ${where}${h.detail ? `\n            ${h.detail}` : ''}`);
    }
    if (Object.values(health).some((h) => h.state === 'down')) process.exitCode = 1;
  } else {
    throw new Error(`Unknown command "${command}". Commands: status, profiles, use, env, chat`);
  }
} catch (error) {
  console.error(error.message ?? error);
  process.exit(2);
}
