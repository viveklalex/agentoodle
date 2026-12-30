// ---------------------------------------------------------------------------
// Memory explorer — what every agent remembers, readable by people.
// Graph view: one lane per owner (each agent, plus the shared work graph); memories
// run left→right by time inside a lane, lines show how memories connect.
// Depends on app.js helpers: api, escapeHtml, navigate, formatDate.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = value => escapeHtml(value);
  const TYPE = {
    wem: { short: 'WEM', name: 'EvoMind WEM', cls: 'mt-ltm' },
    cdm: { short: 'CDM', name: 'EvoMind CDM', cls: 'mt-work' },
    work: { short: 'WORK', name: 'Work graph', cls: 'mt-wm' },
    app: { short: 'APP', name: 'App memory', cls: 'mt-stm' },
  };
  const REL = { consolidates: 'consolidated into', part_of: 'part of job', builds_on: 'builds on', derived_from: 'derived from', related_to: 'related to' };
  const state = { data: null, view: 'graph', selected: null, filters: {}, busy: false, last: 0, agents: [], jobs: [] };
  const typeOf = t => TYPE[t] || { short: String(t || '?').toUpperCase(), name: t, cls: 'mt-wm' };

  function params() {
    const p = new URLSearchParams({ limit: '200' });
    const f = state.filters;
    if (f.query) p.set('query', f.query);
    if (f.agent_id) p.set('agent_id', f.agent_id);
    if (f.task_id) p.set('task_id', f.task_id);
    if (f.memory_type) p.set('memory_type', f.memory_type);
    if (f.scope) p.set('scope', f.scope);
    return p.toString();
  }

  async function loadPickers() {
    const [agents, jobs] = await Promise.all([api('/api/v1/agents').catch(() => []), api('/api/v1/lineage/jobs?limit=200').catch(() => ({ jobs: [] }))]);
    state.agents = (Array.isArray(agents) ? agents : agents.agents || []).map(a => ({ id: a.id, name: a.name, role: a.role }));
    state.jobs = (jobs.jobs || []).map(j => ({ id: j.id, title: j.title }));
    const fill = (id, items, label, current) => {
      byId(id).innerHTML = `<option value="">${label}</option>` + items.map(i => `<option value="${esc(i.id)}" ${i.id === current ? 'selected' : ''}>${esc(i.name || i.title)}</option>`).join('');
    };
    fill('memAgent', state.agents, 'All agents', state.filters.agent_id);
    fill('memJob', state.jobs, 'All jobs', state.filters.task_id);
  }

  function syncControls() {
    const f = state.filters;
    byId('memSearch').value = f.query || '';
    byId('memAgent').value = f.agent_id || '';
    byId('memJob').value = f.task_id || '';
    byId('memType').value = f.memory_type || '';
    byId('memScope').value = f.scope || '';
  }

  async function refresh(force = false) {
    if (state.busy || (!force && Date.now() - state.last < 8000)) return;
    state.busy = true;
    try {
      if (!state.agents.length || force) await loadPickers();
      syncControls();
      state.data = await api(`/api/v1/memory/explorer?${params()}`);
      state.last = Date.now();
      if (state.selected && !state.data.nodes.some(n => n.id === state.selected)) state.selected = null;
      render();
    } catch (error) {
      byId('memGraph').innerHTML = `<p class="empty-note pad">Memory is unavailable: ${esc(error.message)}</p>`;
    } finally { state.busy = false; }
  }

  function render() {
    const d = state.data;
    const counts = d.counts || {};
    const evo = d.evomind || {};
    const owners = new Set(d.nodes.map(n => n.agent?.id || (n.namespace ? `ns:${n.namespace}` : 'shared')));
    const stat = (label, value, cls = '') => `<div class="mem-stat ${cls}"><b>${value}</b><span>${label}</span></div>`;
    byId('memoryStats').innerHTML = [
      stat('EvoMind active', evo.assertions_active ?? 0, 'mt-ltm'),
      stat('Entities', evo.entities ?? 0, 'mt-ltm'),
      stat('Edges', evo.edges ?? 0, 'mt-wm'),
      stat('CDM patches', evo.patches ?? 0, 'mt-work'),
      stat('Contradictions', evo.contradictions_open ?? 0, evo.contradictions_open ? 'mt-stm' : 'mt-wm'),
      stat('If-Then rules', evo.rules_active ?? 0, 'mt-work'),
      stat('Vector index', evo.pgvector_enabled ? 'pgvector' : 'json', evo.pgvector_enabled ? 'mt-work' : ''),
      stat('Assurance', evo.assurance?.verdict || 'ready', evo.assurance?.verdict === 'attention' ? 'mt-stm' : 'mt-work'),
    ].join('');
    renderAssurancePanel(evo);
    document.querySelectorAll('[data-mem-view]').forEach(b => b.classList.toggle('active', b.dataset.memView === state.view));
    byId('memGraph').hidden = state.view !== 'graph';
    byId('memList').hidden = state.view !== 'list';
    if (state.view === 'graph') renderGraph(); else renderList();
    renderInspector();
  }

  // ---- graph -------------------------------------------------------------
  function renderGraph() {
    const d = state.data;
    if (!d.nodes.length) { byId('memGraph').innerHTML = emptyHtml(); return; }
    const lanes = new Map();
    d.nodes.slice().sort((a, b) => new Date(a.created_at) - new Date(b.created_at)).forEach(n => {
      const key = n.agent?.id || (n.namespace ? `ns:${n.namespace}` : 'shared');
      if (!lanes.has(key)) lanes.set(key, { key, title: n.agent ? n.agent.name : n.namespace ? `✈ ${n.namespace}` : 'Shared work graph', sub: n.agent ? n.agent.role : n.namespace ? 'integration memory' : 'visible to every agent', nodes: [] });
      lanes.get(key).nodes.push(n);
    });
    const ordered = [...lanes.values()].sort((a, b) => (a.key === 'shared') - (b.key === 'shared') || b.nodes.length - a.nodes.length);
    const LANE_H = 92, LEFT = 200, STEP = 132, R = 15;
    const maxNodes = Math.max(...ordered.map(l => l.nodes.length));
    const width = LEFT + maxNodes * STEP + 60;
    const height = ordered.length * LANE_H + 20;
    const pos = new Map();
    ordered.forEach((lane, li) => lane.nodes.forEach((n, i) => pos.set(n.id, { x: LEFT + 40 + i * STEP, y: 10 + li * LANE_H + LANE_H / 2 })));
    const lanesSvg = ordered.map((lane, li) => `
      <g class="mem-lane"><rect x="0" y="${10 + li * LANE_H}" width="${width}" height="${LANE_H}" class="${li % 2 ? 'odd' : ''}"/>
        <text x="16" y="${10 + li * LANE_H + LANE_H / 2 - 4}" class="mem-lane-title">${esc(lane.title.slice(0, 24))}</text>
        <text x="16" y="${10 + li * LANE_H + LANE_H / 2 + 14}" class="mem-lane-sub">${esc(String(lane.sub || '').slice(0, 26))} · ${lane.nodes.length}</text></g>`).join('');
    const edgesSvg = d.edges.map(e => {
      const a = pos.get(e.from), b = pos.get(e.to);
      if (!a || !b) return '';
      const hot = state.selected && (e.from === state.selected || e.to === state.selected);
      const path = a.y === b.y
        ? `M ${a.x} ${a.y - R} C ${a.x} ${a.y - 48}, ${b.x} ${b.y - 48}, ${b.x} ${b.y - R}`
        : `M ${a.x} ${a.y} C ${a.x} ${(a.y + b.y) / 2}, ${b.x} ${(a.y + b.y) / 2}, ${b.x} ${b.y}`;
      return `<path class="mem-edge ${hot ? 'hot' : ''}" d="${path}"><title>${esc(REL[e.relationship] || e.relationship)}</title></path>`;
    }).join('');
    const nodesSvg = d.nodes.map(n => {
      const p = pos.get(n.id);
      const t = typeOf(n.memory_type);
      const sel = n.id === state.selected;
      const label = (n.label || '').replace(/^(Job|Result|Turn|Prompt):\s*/i, '');
      return `<g class="mem-node ${t.cls} ${sel ? 'sel' : ''}" data-mem="${esc(n.id)}" transform="translate(${p.x},${p.y})" tabindex="0" role="button" aria-label="${esc(n.label)}">
        <circle r="${n.kind === 'job' ? R + 4 : R}"/><text class="mem-node-type" y="4">${t.short}</text>
        <text class="mem-node-label" y="${R + 16}">${esc(label.slice(0, 18))}${label.length > 18 ? '…' : ''}</text>
        <title>${esc(n.label)} — ${esc(t.name)} · ${esc(n.visibility)}</title></g>`;
    }).join('');
    byId("memGraph").innerHTML = `<svg class="mem-svg" width="${width}" height="${height}" style="width:${width}px;height:${height}px" viewBox="0 0 ${width} ${height}">${lanesSvg}<g>${edgesSvg}</g><g>${nodesSvg}</g></svg>
      <p class="mem-hint">Each row is one agent's memory (bottom row: the shared work graph every agent can read). Left → right is time. Lines are connections — e.g. a turn consolidated into working memory, or a result that is part of a job.</p>`;
    byId('memGraph').querySelectorAll('[data-mem]').forEach(el => {
      el.addEventListener('click', () => select(el.dataset.mem));
      el.addEventListener('keydown', ev => { if (ev.key === 'Enter') select(el.dataset.mem); });
    });
  }

  // ---- list --------------------------------------------------------------
  function renderList() {
    const d = state.data;
    byId('memList').innerHTML = d.nodes.length ? d.nodes.map(n => {
      const t = typeOf(n.memory_type);
      return `<button type="button" class="mem-row ${n.id === state.selected ? 'sel' : ''}" data-mem="${esc(n.id)}">
        <b class="mt ${t.cls}">${t.short}</b>
        <span class="mem-row-main"><strong>${esc(n.label)}</strong><small>${esc(n.preview || '').slice(0, 160)}</small></span>
        <span class="mem-row-meta"><span>${n.agent ? `♙ ${esc(n.agent.name)}` : '◈ Shared'}</span><span>${n.job ? `Job: ${esc(n.job.prompt.slice(0, 40))}` : 'No job'}</span><span>${esc(formatDate(n.created_at))}</span></span>
      </button>`;
    }).join('') : emptyHtml();
    byId('memList').querySelectorAll('[data-mem]').forEach(el => el.addEventListener('click', () => select(el.dataset.mem)));
  }

  function emptyHtml() {
    const filtered = Object.values(state.filters).some(Boolean);
    return `<div class="lineage-empty"><strong>${filtered ? 'No memories match these filters' : 'No memories yet'}</strong><p>${filtered ? 'Clear the filters to see everything.' : 'Agents write memory as they work: each request, what they did, and results shared with other agents. Run a job from Chat and come back.'}</p></div>`;
  }

  // ---- inspector ---------------------------------------------------------
  function select(id) {
    state.selected = state.selected === id ? null : id;
    if (state.view === 'graph') renderGraph(); else renderList();
    renderInspector();
  }

  function renderInspector() {
    const panel = byId('memInspector');
    const n = state.data?.nodes.find(item => item.id === state.selected);
    if (!n) {
      panel.innerHTML = '<p class="ins-eyebrow">Memory inspector</p><h3>Select a memory</h3><p class="muted">Click a node in the graph or a row in the list to see its full content, the agent that owns it, the job it came from and what it connects to.</p>';
      return;
    }
    const t = typeOf(n.memory_type);
    const byIdNode = new Map(state.data.nodes.map(x => [x.id, x]));
    const links = state.data.edges.filter(e => e.from === n.id || e.to === n.id).map(e => {
      const other = byIdNode.get(e.from === n.id ? e.to : e.from);
      const dir = e.from === n.id ? (REL[e.relationship] || e.relationship) : `← ${REL[e.relationship] || e.relationship}`;
      return other ? `<li><a href="#" data-mem-go="${esc(other.id)}">${esc(other.label)}</a><small>${esc(dir)}</small></li>` : '';
    }).join('');
    const content = Object.entries(n.content || {}).filter(([, v]) => v !== null && v !== '' && !(Array.isArray(v) && !v.length));
    panel.innerHTML = `<p class="ins-eyebrow"><b class="mt ${t.cls}">${t.short}</b> ${esc(n.memory_type_label)}</p>
      <h3>${esc(n.label)}</h3>
      <div class="ins-grid">
        <div><span>Owner</span><b>${n.agent ? `<a href="#" data-mem-agent="${esc(n.agent.id)}">${esc(n.agent.name)}</a>` : 'Shared (no single owner)'}</b></div>
        <div><span>Visibility</span><b>${esc(n.visibility)}</b></div>
        <div><span>Kind</span><b>${esc(n.kind)}</b></div><div><span>Source</span><b>${esc(n.source || '—')}</b></div>
        <div><span>Created</span><b>${esc(formatDate(n.created_at))}</b></div><div><span>Expires</span><b>${n.expires_at ? esc(formatDate(n.expires_at)) : 'Never'}</b></div>
        <div><span>Confidence</span><b>${n.confidence != null ? `${Math.round(n.confidence * 100)}%` : '—'}</b></div><div><span>Memory id</span><b><code>${esc(n.id.slice(0, 8))}</code></b></div>
      </div>
      ${n.job ? `<div class="ins-kv"><span>From job</span><div>${esc(n.job.prompt)} ${chipHtml(n.job.status)}<br><button class="small-button" data-mem-job="${esc(n.job.id)}">Open job in Lineage</button></div></div>` : ''}
      ${n.preview ? `<p class="ins-section">What it says</p><div class="mem-preview">${esc(n.preview)}</div>` : ''}
      ${links ? `<p class="ins-section">Connections</p><ul class="mem-links">${links}</ul>` : ''}
      ${content.length ? `<details class="ins-details"><summary>All stored fields (${content.length})</summary><pre class="md-code"><code>${esc(JSON.stringify(Object.fromEntries(content), null, 2).slice(0, 6000))}</code></pre></details>` : ''}
      <div class="ins-actions"><button class="small-button" data-mem-expire="${esc(n.id)}">Expire now</button><button class="small-button danger" data-mem-delete="${esc(n.id)}">Delete</button></div>`;
    panel.querySelectorAll('[data-mem-go]').forEach(a => a.addEventListener('click', ev => { ev.preventDefault(); select(a.dataset.memGo); }));
    panel.querySelectorAll('[data-mem-agent]').forEach(a => a.addEventListener('click', ev => { ev.preventDefault(); window.openAgentTrace?.(a.dataset.memAgent); }));
    panel.querySelectorAll('[data-mem-job]').forEach(b => b.addEventListener('click', () => { window.AgentoodleLineage?.selectJob(b.dataset.memJob); navigate('lineage'); }));
    panel.querySelectorAll('[data-mem-expire]').forEach(b => b.addEventListener('click', async () => {
      try { await api(`/api/v1/memory/nodes/${b.dataset.memExpire}/expire`, { method: 'POST' }); state.selected = null; refresh(true); } catch (e) { alert(e.message); }
    }));
    panel.querySelectorAll('[data-mem-delete]').forEach(b => b.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm('Delete this memory and its connections? Agents will no longer recall it.', { title: 'Delete memory', confirmLabel: 'Delete', danger: true })) return;
      try { await api(`/api/v1/memory/nodes/${b.dataset.memDelete}`, { method: 'DELETE' }); state.selected = null; refresh(true); } catch (e) { alert(e.message); }
    }));
  }

  function renderAssurancePanel(evo) {
    const box = byId('memAssurance');
    if (!box) return;
    const latest = evo?.assurance;
    const m = latest?.metrics || {};
    const metricItems = Object.entries(m).map(([k, v]) => `<div class="mem-metric" style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:4px 8px;border-radius:6px;background:rgba(127,127,127,0.06)"><span>${esc(k.replace(/_/g, ' '))}</span><b style="font-variant-numeric:tabular-nums">${esc(typeof v === 'number' ? v.toFixed(3).replace(/\.?0+$/, '') : String(v))}</b></div>`).join('');
    box.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
      <div><strong>EvoMind Intelligence Assurance</strong> · <span class="muted">pgvector: <b>${evo?.pgvector_enabled ? 'native (pg16)' : 'fallback'}</b> · verdict: <b>${esc(latest?.verdict || 'not run yet')}</b> · outcomes: <b>${evo?.outcomes ?? 0}</b> · validated patches: <b>${evo?.patches_validated ?? 0}/${evo?.patches ?? 0}</b> · rules: <b>${evo?.rules_active ?? 0}/${evo?.rules_total ?? 0}</b> · open contradictions: <b>${evo?.contradictions_open ?? 0}</b></span></div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button id="memScanHabits" type="button" class="button small">Scan habits</button>
        <button id="memRunFlywheel" type="button" class="button small">Run Flywheel Cycle</button>
        <button id="memRunAssurance" type="button" class="button small">Run Assurance Check</button>
      </div>
    </div>${metricItems ? `<div style="display:grid;grid-template-columns:repeat(auto-fill,minmax(175px,1fr));gap:8px;margin-top:10px;font-size:12px">${metricItems}</div>` : ''}<div id="memHabits" style="margin-top:12px"></div>`;
    const loadHabits = async () => {
      const hbox = byId('memHabits');
      if (!hbox) return;
      try {
        const h = await api('/api/v1/evomind/habits');
        const routines = h.routines || [];
        const nudges = h.nudges || [];
        const auto = h.automated || [];
        const nudgeHtml = nudges.map(n => `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border-radius:8px;background:rgba(220,38,38,0.08);border:1px solid rgba(220,38,38,0.25);margin-top:6px;font-size:12.5px"><span><strong>Screen-time nudge:</strong> ${esc(n.message)}</span><button type="button" class="button small secondary" data-habit-dismiss="${esc(n.nudge_id)}">Dismiss</button></div>`).join('');
        const routineHtml = routines.map(r => `<div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:8px 10px;border-radius:8px;background:rgba(99,102,241,0.07);border:1px solid rgba(99,102,241,0.22);margin-top:6px;font-size:12.5px"><div style="min-width:0;flex:1"><strong>Automate this routine?</strong> ${esc(r.title)} <span class="muted">· ${esc(r.reason)} · cron <code>${esc(r.cron)}</code></span></div><div style="display:flex;gap:6px"><button type="button" class="button small primary" data-habit-auto="${esc(r.habit_id)}">Automate daily</button><button type="button" class="button small secondary" data-habit-dismiss="${esc(r.habit_id)}">Dismiss</button></div></div>`).join('');
        const autoHtml = auto.length ? `<div class="muted" style="margin-top:8px;font-size:12px">Automated routines: ${auto.map(a => `<b>${esc(a.name)}</b> (<code>${esc(a.cron)}</code>)`).join(', ')}</div>` : '';
        const awNote = h.activitywatch_titles_enabled ? 'ActivityWatch titles opted in' : 'Privacy mode: ActivityWatch titles masked (tasks + app minutes only)';
        hbox.innerHTML = `<div style="border-top:1px solid var(--border);padding-top:10px"><div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:12.5px"><strong>Habits &amp; Screen-Time Nudges</strong><span class="muted">${esc(awNote)} · threshold: <b>${esc(h.settings?.daily_nudge_minutes ?? 60)} min/day</b> · min <b>${esc(h.settings?.min_days ?? 3)} days</b></span></div>${nudgeHtml}${routineHtml}${!nudgeHtml && !routineHtml ? `<p class="muted" style="margin:6px 0 0;font-size:12px">No new repeating routines or overuse nudges right now.</p>` : ''}${autoHtml}</div>`;
        hbox.querySelectorAll('[data-habit-auto]').forEach(btn => btn.addEventListener('click', async () => {
          const item = routines.find(x => x.habit_id === btn.dataset.habitAuto);
          if (!item) return;
          if (window.AgentoodleUI && !await AgentoodleUI.confirm(`Create a daily scheduled briefing job?\n\n${item.suggested_name}\nSchedule: ${item.cron} (${item.timezone})`, { title: 'Automate this routine?', confirmLabel: 'Create schedule', danger: false })) return;
          btn.disabled = true;
          try {
            const out = await api('/api/v1/evomind/habits/automate', { method: 'POST', body: JSON.stringify({ habit_id: item.habit_id, name: item.suggested_name, prompt: item.suggested_prompt, cron: item.cron, timezone_name: item.timezone }) });
            if (out.ok) window.AgentoodleUI?.toast(`Scheduled: ${out.name} (${out.cron})`, 'success');
            await loadHabits();
          } catch (e) { alert(`Could not automate routine: ${e.message}`); btn.disabled = false; }
        }));
        hbox.querySelectorAll('[data-habit-dismiss]').forEach(btn => btn.addEventListener('click', async () => {
          btn.disabled = true;
          try { await api('/api/v1/evomind/habits/dismiss', { method: 'POST', body: JSON.stringify({ habit_id: btn.dataset.habitDismiss }) }); await loadHabits(); }
          catch (e) { alert(`Could not dismiss: ${e.message}`); btn.disabled = false; }
        }));
      } catch (e) {
        hbox.innerHTML = `<p class="muted" style="font-size:12px;margin:6px 0 0">Habits panel unavailable: ${esc(e.message)}</p>`;
      }
    };
    loadHabits();
    byId('memScanHabits')?.addEventListener('click', loadHabits);
    byId('memRunFlywheel')?.addEventListener('click', async () => {
      const btn = byId('memRunFlywheel');
      if (btn) { btn.disabled = true; btn.textContent = 'Compiling…'; }
      try {
        await api('/api/v1/evomind/flywheel/cycle', { method: 'POST' });
        await refresh(true);
      } catch (e) {
        alert(`Flywheel cycle failed: ${e.message}`);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Run Flywheel Cycle'; }
      }
    });
    byId('memRunAssurance')?.addEventListener('click', async () => {
      const btn = byId('memRunAssurance');
      if (btn) { btn.disabled = true; btn.textContent = 'Running…'; }
      try {
        await api('/api/v1/evomind/assurance/run', { method: 'POST' });
        await refresh(true);
      } catch (e) {
        alert(`Assurance check failed: ${e.message}`);
      } finally {
        if (btn) { btn.disabled = false; btn.textContent = 'Run Assurance Check'; }
      }
    });
  }

  function chipHtml(status) {
    return `<span class="status-chip s-${esc(String(status || '').replace(/[^a-z_]/gi, ''))}">${esc(String(status || '').replace(/_/g, ' '))}</span>`;
  }

  // ---- wiring ------------------------------------------------------------
  let searchTimer;
  byId('memSearch').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { state.filters.query = byId('memSearch').value.trim(); refresh(true); }, 300); });
  [['memAgent', 'agent_id'], ['memJob', 'task_id'], ['memType', 'memory_type'], ['memScope', 'scope']].forEach(([id, key]) => byId(id).addEventListener('change', () => { state.filters[key] = byId(id).value; refresh(true); }));
  byId('memClear').addEventListener('click', () => { state.filters = {}; state.selected = null; refresh(true); });
  document.querySelectorAll('[data-mem-view]').forEach(b => b.addEventListener('click', () => { state.view = b.dataset.memView; render(); }));

  window.AgentoodleMemory = {
    refresh,
    filter(filters) { state.filters = { ...filters }; state.selected = null; state.last = 0; refresh(true).catch(console.warn); },
  };
  setInterval(() => { if (!document.hidden && !byId('memorySection').hidden) refresh(false).catch(console.warn); }, 10000);
  if (!byId('memorySection').hidden) refresh(true).catch(console.warn);
})();
