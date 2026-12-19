// Compute panel: shows which compute profile (LLM, vision model, reconstruction worker) the
// helpers and agents will use, checks each endpoint through the dev server, and switches
// profiles. Endpoints and secrets stay in compute.config.json and environment variables;
// the browser only sees addresses and health. See docs/neo-mac-pro.md.

interface EndpointView { baseUrl: string; model?: string; configured: boolean; hasSecret: boolean; enabled?: boolean }
interface Health { state: 'ok' | 'warn' | 'down' | 'unconfigured' | 'unused'; detail?: string; ms?: number }
interface Status {
  name: string; label: string; description: string; fileExists: boolean;
  profiles: { id: string; label: string }[];
  endpoints: Record<'llm' | 'vision' | 'worker', EndpointView | null>;
  health: Record<'llm' | 'vision' | 'worker', Health>;
}

const ROWS: [keyof Status['endpoints'], string][] = [['llm', 'Model loop'], ['vision', 'Vision check'], ['worker', 'Reconstruction']];
const STATE_TEXT: Record<Health['state'], string> = { ok: 'Ready', warn: 'Check model', down: 'Unreachable', unconfigured: 'Not set up', unused: 'Local' };

function el<K extends keyof HTMLElementTagNameMap>(tag: K, attrs: Record<string, string> = {}, text?: string) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (text !== undefined) node.textContent = text;
  return node;
}

export function mountComputePanel(host: HTMLElement) {
  host.replaceChildren();
  const heading = el('h2', {}, 'Compute');
  const note = el('span', { class: 'section-note' });
  heading.append(note);
  host.append(heading);
  if (!import.meta.env.DEV) {
    host.append(el('p', { class: 'help' }, 'Compute endpoints are managed with npm run dev or npm run compute -- status.'));
    return;
  }
  const select = el('select', { id: 'compute-profile', 'aria-label': 'Compute profile' }) as HTMLSelectElement;
  const list = el('ul', { class: 'compute-list' });
  const recheck = el('button', { type: 'button', class: 'compute-check' }, 'Check again');
  const help = el('p', { class: 'help compute-help' });
  host.append(select, list, recheck, help);

  let busy = false;
  async function refresh() {
    if (busy) return;
    busy = true;
    note.textContent = 'checking…';
    recheck.disabled = true;
    try {
      const res = await fetch('/__compute/status', { cache: 'no-store' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      render(await res.json() as Status);
    } catch (error) {
      note.textContent = '';
      list.replaceChildren(el('li', { class: 'compute-row' }, `Compute status unavailable (${String(error)})`));
    } finally {
      busy = false;
      recheck.disabled = false;
    }
  }

  function render(s: Status) {
    note.textContent = s.label;
    select.replaceChildren(...s.profiles.map((p) => {
      const option = el('option', { value: p.id }, p.label) as HTMLOptionElement;
      option.selected = p.id === s.name;
      return option;
    }));
    list.replaceChildren(...ROWS.map(([kind, label]) => {
      const h = s.health[kind];
      const ep = s.endpoints[kind];
      const row = el('li', { class: 'compute-row', 'data-state': h.state });
      const dot = el('span', { class: 'compute-dot', 'aria-hidden': 'true' });
      const name = el('span', { class: 'compute-name' }, label);
      const state = el('span', { class: 'compute-state' }, STATE_TEXT[h.state]);
      const detail = el('small', { class: 'compute-detail' },
        ep ? `${ep.baseUrl}${ep.model ? ` · ${ep.model}` : ''}${h.detail ? ` — ${h.detail}` : ''}` : (h.detail ?? ''));
      row.title = detail.textContent ?? '';
      row.append(dot, name, state, detail);
      return row;
    }));
    help.textContent = s.fileExists
      ? 'Edit compute.config.json to change hosts and models. Keys stay in environment variables.'
      : 'Copy compute.config.example.json to compute.config.json and fill in the host to use neo-Mac-pro.';
  }

  select.addEventListener('change', async () => {
    select.disabled = true;
    try {
      const res = await fetch('/__compute/profile', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: select.value }) });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error ?? `HTTP ${res.status}`);
    } catch (error) {
      help.textContent = `Could not switch profile: ${String(error)}`;
    } finally {
      select.disabled = false;
      void refresh();
    }
  });
  recheck.addEventListener('click', () => void refresh());
  void refresh();
}
