// ---------------------------------------------------------------------------
// Workflows — saved, reusable workflows. Design the agents yourself (visual
// builder: connect agent → agent, give each its own prompt, tools/MCPs, model
// and execution policy) or let the planner design them from an objective.
// Run, schedule, duplicate, import/export JSON; the orchestrator reuses them.
// Depends on app.js helpers: api, escapeHtml, formatDate, setMessage, navigate.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(v ?? '');
  const ROLES = ['coordinator', 'researcher', 'analyst', 'validator', 'reporter', 'specialist', 'worker'];
  const PRESETS = [['*/5 * * * *', 'Every 5 minutes'], ['0 * * * *', 'Hourly'], ['0 9 * * *', 'Daily 09:00'], ['0 9 * * 1-5', 'Weekdays 09:00'], ['0 9 * * 1', 'Mondays 09:00']];
  const NODE = 92;
  const state = { list: [], tools: [], view: 'list', wf: null, sel: null, link: null, busy: false };

  const keyOf = name => String(name || 'agent').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 40) || 'agent';
  const chip = s => `<span class="status-chip s-${esc(String(s || 'idle').replace(/[^a-z_]/gi, ''))}">${esc(String(s || 'idle').replace(/_/g, ' '))}</span>`;
  const ini = name => { const w = String(name || '?').split(/\s+/).filter(Boolean); return (w.length > 1 ? w[0][0] + w[1][0] : (w[0] || '?').slice(0, 2)).toUpperCase(); };

  async function refresh() {
    if (state.busy || state.view !== 'list') return;
    state.busy = true;
    try { state.list = await api('/api/v1/workflows'); renderList(); }
    catch (error) { byId('wfRoot').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
    finally { state.busy = false; }
  }

  // ------------------------------------------------------------------ list
  function renderList() {
    const root = byId('wfRoot');
    root.innerHTML = `
      <div class="wf-head"><div><h3>Saved workflows</h3><p class="muted small">Design once, run any time, schedule it, or ask the orchestrator: “run the <i>name</i> workflow”.</p></div>
        <div class="row-actions"><button class="button ghost" type="button" data-wf-quick>Quick plan from a sentence</button><button class="button primary" type="button" data-wf-new><svg><use href="#i-plus"/></svg>New workflow</button></div></div>
      <div class="wf-grid">${state.list.map(w => `
        <article class="wf-card">
          <header><span class="wf-mode ${w.mode}">${w.mode === 'designed' ? 'Designed agents' : 'Agents decide'}</span>${w.last_task ? chip(w.last_task.status) : '<span class="muted small">never run</span>'}</header>
          <h4>${esc(w.name)}</h4>
          <p class="muted small wf-desc">${esc(w.description || w.objective || '')}</p>
          <div class="wf-meta"><span>♙ ${w.mode === 'designed' ? `${w.agent_count} agents` : 'planned at run'}</span><span>⚙ ${w.tools.length} tools</span><span>↻ ${w.run_count} runs</span></div>
          <div class="wf-sched">${w.schedule_enabled ? `⏱ <code>${esc(w.cron_expression)}</code> · next ${esc(w.next_run_at ? formatDate(w.next_run_at) : 'after approval')}` : '<span class="muted">Not scheduled</span>'}</div>
          <footer>
            <button class="small-button success" data-run="${w.id}">▶ Run</button>
            <button class="small-button" data-edit="${w.id}">Edit</button>
            <button class="small-button" data-sched="${w.id}">${w.schedule_enabled ? 'Schedule ✓' : 'Schedule'}</button>
            <button class="small-button" data-dup="${w.id}" title="Duplicate">⎘</button>
            ${w.last_task ? `<button class="small-button" data-open="${w.last_task.id}" title="Open last run in Lineage">↗</button>` : ''}
            <button class="small-button danger" data-del="${w.id}" title="Delete">✕</button>
          </footer>
          <div class="wf-sched-form" id="sched-${w.id}" hidden>
            <select data-preset>${PRESETS.map(([c, l]) => `<option value="${c}" ${c === w.cron_expression ? 'selected' : ''}>${l}</option>`).join('')}<option value="">Custom…</option></select>
            <input data-cron value="${esc(w.cron_expression || '*/5 * * * *')}" placeholder="cron: m h dom mon dow"><input data-tz value="${esc(w.timezone)}" placeholder="Timezone">
            <div class="row-end"><p class="form-message" data-msg></p>${w.schedule_enabled ? `<button class="small-button danger" data-unsched="${w.id}">Turn off</button>` : ''}<button class="small-button primary" data-dosched="${w.id}">Save schedule</button></div>
          </div>
        </article>`).join('')}
        <button class="wf-card wf-new" type="button" data-wf-new><span class="wf-plus">＋</span><strong>New workflow</strong><span class="muted small">Connect agents yourself or let them decide</span></button>
      </div>`;
    root.querySelectorAll('[data-wf-new]').forEach(b => b.addEventListener('click', () => openBuilder(null)));
    root.querySelector('[data-wf-quick]').addEventListener('click', () => { byId('taskMessage').textContent = ''; byId('taskDialog').showModal(); byId('prompt').focus(); });
    root.querySelectorAll('[data-edit]').forEach(b => b.addEventListener('click', async () => openBuilder(await api(`/api/v1/workflows/${b.dataset.edit}`))));
    root.querySelectorAll('[data-run]').forEach(b => b.addEventListener('click', () => runWorkflow(b.dataset.run, b)));
    root.querySelectorAll('[data-open]').forEach(b => b.addEventListener('click', () => { window.AgentoodleLineage?.selectJob(b.dataset.open); navigate('lineage'); }));
    root.querySelectorAll('[data-dup]').forEach(b => b.addEventListener('click', async () => { await api(`/api/v1/workflows/${b.dataset.dup}/duplicate`, { method: 'POST' }); refresh(); }));
    root.querySelectorAll('[data-del]').forEach(b => b.addEventListener('click', async () => {
      if (!confirm('Delete this saved workflow? Past runs stay in Executions; its schedule is turned off.')) return;
      await api(`/api/v1/workflows/${b.dataset.del}`, { method: 'DELETE' }); refresh();
    }));
    root.querySelectorAll('[data-sched]').forEach(b => b.addEventListener('click', () => { const f = byId(`sched-${b.dataset.sched}`); f.hidden = !f.hidden; }));
    root.querySelectorAll('.wf-sched-form').forEach(form => {
      form.querySelector('[data-preset]').addEventListener('change', e => { if (e.target.value) form.querySelector('[data-cron]').value = e.target.value; });
      const send = async (id, enabled) => {
        const msg = form.querySelector('[data-msg]');
        msg.textContent = enabled ? 'Scheduling…' : '';
        try {
          const r = await api(`/api/v1/workflows/${id}/schedule`, { method: 'POST', body: JSON.stringify({ enabled, cron_expression: form.querySelector('[data-cron]').value, timezone: form.querySelector('[data-tz]').value }) });
          if (enabled && r.status === 'awaiting_approval') { alert('Schedule created. Check Approvals to activate it.'); navigate('approvals'); }
          refresh();
        } catch (error) { msg.textContent = error.message; msg.className = 'form-message error'; }
      };
      form.querySelector('[data-dosched]').addEventListener('click', e => send(e.target.dataset.dosched, true));
      form.querySelector('[data-unsched]')?.addEventListener('click', e => send(e.target.dataset.unsched, false));
    });
  }

  async function runWorkflow(id, button) {
    if (button) button.disabled = true;
    try {
      const r = await api(`/api/v1/workflows/${id}/run`, { method: 'POST' });
      if (r.status === 'awaiting_approval') { alert('The run is waiting for tool approvals (tools you approved on earlier runs were re-approved automatically).'); navigate('permissions'); }
      else if (r.status === 'needs_configuration') alert('This workflow needs a tool or integration that is not configured — see the job in Executions.');
      else { window.AgentoodleLineage?.selectJob(r.task_id); navigate('lineage'); }
    } catch (error) { alert(error.message); }
    finally { if (button) button.disabled = false; state.view === 'list' && refresh(); }
  }

  // ------------------------------------------------------------------ builder
  function blank() {
    return { id: null, name: '', description: '', mode: 'designed', objective: '', timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', auto_approve_known_tools: true,
      definition: { summary: '', agents: [{ key: 'leader', name: 'Job Leader', role: 'coordinator', description: 'Combine the team results into the final deliverable.', system_prompt: 'You are the Job Leader. Coordinate the team and write the final answer from their hand-offs. Never invent results.', requested_tools: [], depends_on: [] }] },
      layout: { leader: { x: 80, y: 200 } } };
  }

  async function openBuilder(wf) {
    if (!state.tools.length) { try { state.tools = await api('/api/v1/tools'); } catch { state.tools = []; } }
    state.wf = JSON.parse(JSON.stringify(wf || blank()));
    if (!state.wf.definition?.agents) state.wf.definition = blank().definition;
    state.wf.layout = state.wf.layout || {};
    autoLayout(false);
    state.sel = state.wf.definition.agents[0]?.key || null;
    state.view = 'builder';
    renderBuilder();
  }

  const agents = () => state.wf.definition.agents;
  const agent = key => agents().find(a => a.key === key);
  const leader = () => agents().find(a => !a.parent_key) || agents()[0];

  function autoLayout(force) {
    const L = state.wf.layout;
    const lead = leader();
    const rest = agents().filter(a => a !== lead);
    if (lead && (force || !L[lead.key])) L[lead.key] = { x: 60, y: 220 };
    rest.forEach((a, i) => { if (force || !L[a.key]) L[a.key] = { x: 300 + (i % 4) * 190, y: 60 + Math.floor(i / 4) * 170 }; });
  }

  function edges() {
    const out = [];
    agents().forEach(a => {
      (a.depends_on || []).forEach(d => { if (agent(d)) out.push({ from: d, to: a.key, kind: a.parent_key === undefined && false ? '' : 'dep' }); });
      (a.optional_dependencies || []).forEach(d => { if (agent(d)) out.push({ from: d, to: a.key, kind: 'optional' }); });
      if (a.condition?.node && agent(a.condition.node) && !(a.depends_on || []).includes(a.condition.node)) out.push({ from: a.condition.node, to: a.key, kind: 'condition' });
    });
    const lead = leader();
    agents().forEach(a => { if (a.parent_key && a.parent_key === lead?.key && !(lead.depends_on || []).includes(a.key)) out.push({ from: a.key, to: a.parent_key, kind: 'report' }); });
    return out;
  }

  function renderBuilder() {
    const wf = state.wf;
    const root = byId('wfRoot');
    root.innerHTML = `
      <div class="wfb-top">
        <button class="small-button" type="button" data-back>← Workflows</button>
        <input id="wfName" class="wfb-name" placeholder="Workflow name (e.g. Daily data-engineer job scan)" value="${esc(wf.name)}">
        <div class="seg wfb-mode"><button type="button" data-mode="designed" class="${wf.mode === 'designed' ? 'active' : ''}">Design agents</button><button type="button" data-mode="auto" class="${wf.mode === 'auto' ? 'active' : ''}">Let agents decide</button></div>
        <div class="row-actions">
          <label class="small-button wfb-file">Import JSON<input type="file" id="wfImport" accept=".json,application/json" hidden></label>
          <button class="small-button" type="button" data-export>Export</button>
          <button class="button secondary" type="button" data-save>Save</button>
          <button class="button primary" type="button" data-saverun>Save &amp; run ▶</button>
        </div>
      </div>
      <div class="wfb-meta">
        <input id="wfDesc" placeholder="Short description (shown on the card and to the orchestrator)" value="${esc(wf.description)}">
        <input id="wfTz" placeholder="Timezone" value="${esc(wf.timezone)}" title="Timezone used for schedules">
        <label class="check-row" title="Tools a person approved for an agent of this workflow on an earlier run are approved again automatically (audited)"><input id="wfAuto" type="checkbox" ${wf.auto_approve_known_tools ? 'checked' : ''}> Re-approve tools approved on earlier runs</label>
      </div>
      <p id="wfMsg" class="form-message"></p>
      ${wf.mode === 'auto' ? autoHtml() : designHtml()}`;
    root.querySelector('[data-back]').addEventListener('click', () => { state.view = 'list'; refresh(); });
    root.querySelectorAll('[data-mode]').forEach(b => b.addEventListener('click', () => { collectMeta(); state.wf.mode = b.dataset.mode; renderBuilder(); }));
    root.querySelector('[data-save]').addEventListener('click', () => save(false));
    root.querySelector('[data-saverun]').addEventListener('click', () => save(true));
    root.querySelector('[data-export]').addEventListener('click', exportJson);
    byId('wfImport').addEventListener('change', importJson);
    if (wf.mode === 'auto') return;
    drawCanvas();
    renderEditor();
    byId('wfAdd').addEventListener('click', addAgent);
    byId('wfArrange').addEventListener('click', () => { autoLayout(true); drawCanvas(); });
  }

  function autoHtml() {
    return `<div class="wfb-auto card">
      <h3>Objective</h3>
      <p class="muted small">At every run the local planner designs the team for this objective: a Job Leader, assistants and sub-assistants, each with only the tools and MCP servers the task needs. Tools are granted with each run; risky actions (sending, deleting, desktop control, commands) wait for you in Approvals.</p>
      <textarea id="wfObjective" rows="7" placeholder="Search the web for new data-engineer jobs in India posted today, extract title, company, link and a one-line description, and update the job board.">${esc(state.wf.objective)}</textarea>
    </div>`;
  }

  function designHtml() {
    return `<div class="wfb">
      <div class="wfb-canvas-wrap">
        <div class="wfb-tools"><button class="small-button primary" type="button" id="wfAdd">＋ Agent</button><button class="small-button" type="button" id="wfArrange">Auto-arrange</button>
          <span class="muted small">Drag an agent to move it · drag from its <b>●</b> handle onto another agent to connect (the target waits for it) · click a line to remove it</span></div>
        <div class="wfb-canvas" id="wfCanvas"></div>
      </div>
      <aside class="wfb-editor" id="wfEditor"></aside>
    </div>`;
  }

  function center(key) { const p = state.wf.layout[key] || { x: 0, y: 0 }; return [p.x + NODE / 2, p.y + NODE / 2]; }

  function drawCanvas() {
    const canvas = byId('wfCanvas');
    if (!canvas) return;
    const L = state.wf.layout;
    const W = Math.max(900, ...Object.values(L).map(p => p.x + 200)), H = Math.max(520, ...Object.values(L).map(p => p.y + 170));
    const lead = leader();
    const lines = edges().map((e, i) => {
      const [x1, y1] = center(e.from), [x2, y2] = center(e.to);
      const dx = x2 - x1, dy = y2 - y1, d = Math.hypot(dx, dy) || 1, r = NODE / 2 + 4;
      const sx = x1 + dx / d * r, sy = y1 + dy / d * r, tx = x2 - dx / d * (r + 6), ty = y2 - dy / d * (r + 6);
      const bend = e.kind === 'report' ? 0 : 26;
      const mx = (sx + tx) / 2 - dy / d * bend, my = (sy + ty) / 2 + dx / d * bend;
      return `<path class="wfb-edge k-${e.kind}" data-edge="${i}" d="M ${sx} ${sy} Q ${mx} ${my} ${tx} ${ty}" marker-end="url(#wfArrow${e.kind === 'report' ? 'R' : ''})"/>`;
    }).join('');
    canvas.innerHTML = `<div class="wfb-stage" style="width:${W}px;height:${H}px">
      <svg class="wfb-svg" width="${W}" height="${H}"><defs>
        <marker id="wfArrow" markerWidth="10" markerHeight="10" refX="8" refY="4" orient="auto"><path d="M0,0 L0,8 L9,4 z" fill="#a78bfa"/></marker>
        <marker id="wfArrowR" markerWidth="10" markerHeight="10" refX="8" refY="4" orient="auto"><path d="M0,0 L0,8 L9,4 z" fill="#64748b"/></marker></defs>
        ${lines}<path id="wfLinkPreview" class="wfb-edge preview" d=""/></svg>
      ${agents().map(a => {
        const p = L[a.key];
        return `<div class="wfb-node ${a.key === state.sel ? 'sel' : ''} ${a === lead ? 'lead' : ''}" data-key="${esc(a.key)}" style="left:${p.x}px;top:${p.y}px">
          <div class="wfb-orb"><span>${esc(ini(a.name))}</span>${a === lead ? '<i class="wfb-crown">★</i>' : ''}${(a.requested_tools || []).length ? `<i class="wfb-badge">⚙${a.requested_tools.length}</i>` : ''}<b class="wfb-handle" title="Drag to connect">●</b></div>
          <strong>${esc(a.name)}</strong><small>${esc(a === lead ? 'Job Leader' : a.role || 'specialist')}${a.condition ? ' · if…' : ''}</small></div>`;
      }).join('')}</div>`;
    canvas.querySelectorAll('[data-edge]').forEach(el => el.addEventListener('click', () => removeEdge(edges()[Number(el.dataset.edge)])));
    canvas.querySelectorAll('.wfb-node').forEach(bindNode);
  }

  function bindNode(el) {
    const key = el.dataset.key;
    const stage = el.parentElement;
    el.addEventListener('pointerdown', event => {
      const handle = event.target.closest('.wfb-handle');
      const rect = stage.getBoundingClientRect();
      const start = { x: event.clientX, y: event.clientY, p: { ...state.wf.layout[key] } };
      let moved = false;
      el.setPointerCapture(event.pointerId);
      const move = e => {
        if (handle) {
          const [x1, y1] = center(key);
          byId('wfLinkPreview').setAttribute('d', `M ${x1} ${y1} L ${e.clientX - rect.left} ${e.clientY - rect.top}`);
          return;
        }
        const dx = e.clientX - start.x, dy = e.clientY - start.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) moved = true;
        state.wf.layout[key] = { x: Math.max(0, start.p.x + dx), y: Math.max(0, start.p.y + dy) };
        el.style.left = `${state.wf.layout[key].x}px`; el.style.top = `${state.wf.layout[key].y}px`;
      };
      const up = e => {
        el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up);
        if (handle) {
          byId('wfLinkPreview')?.setAttribute('d', '');
          const target = document.elementsFromPoint(e.clientX, e.clientY).map(n => n.closest?.('.wfb-node')).find(n => n && n.dataset.key !== key);
          if (target) connect(key, target.dataset.key);
          return;
        }
        if (moved) drawCanvas(); else select(key);
      };
      el.addEventListener('pointermove', move); el.addEventListener('pointerup', up);
    });
  }

  function reaches(from, to) { // does `to` (transitively) wait for `from`?  used to refuse cycles
    const seen = new Set();
    const walk = k => { if (k === from) return true; if (seen.has(k)) return false; seen.add(k); const a = agent(k); return [...(a?.depends_on || []), ...(a?.optional_dependencies || []), ...(a?.condition?.node ? [a.condition.node] : []), ...agents().filter(c => c.parent_key === k).map(c => c.key)].some(walk); };
    return walk(to);
  }

  function connect(from, to) {
    const target = agent(to);
    if (!target || from === to) return;
    if (reaches(to, from)) { setMessage('wfMsg', `That would create a loop: ${agent(from).name} already waits for ${target.name}.`, 'error'); return; }
    target.depends_on = Array.from(new Set([...(target.depends_on || []), from]));
    target.optional_dependencies = (target.optional_dependencies || []).filter(k => k !== from);
    setMessage('wfMsg', `${target.name} now waits for ${agent(from).name}.`, 'good');
    state.sel = to; drawCanvas(); renderEditor();
  }

  function removeEdge(e) {
    if (!e) return;
    const a = agent(e.to);
    if (e.kind === 'report') { setMessage('wfMsg', 'Assistants always report to their parent; change “Reports to” to move one.', 'error'); return; }
    if (e.kind === 'condition') a.condition = null;
    a.depends_on = (a.depends_on || []).filter(k => k !== e.from);
    a.optional_dependencies = (a.optional_dependencies || []).filter(k => k !== e.from);
    a.required_outputs = (a.required_outputs || []).filter(k => k !== e.from);
    drawCanvas(); renderEditor();
  }

  function select(key) { state.sel = key; drawCanvas(); renderEditor(); }

  function addAgent() {
    const lead = leader();
    let n = agents().length, key;
    do { key = `agent_${n++}`; } while (agent(key));
    agents().push({ key, name: `Agent ${n - 1}`, role: 'specialist', parent_key: lead?.key, description: '', system_prompt: 'You are a specialist agent. Complete only your assigned subtask and report verifiable results.', requested_tools: [], depends_on: [] });
    const others = agents().length - 2;
    state.wf.layout[key] = { x: 300 + (others % 4) * 190, y: 60 + Math.floor(others / 4) * 170 };
    select(key);
  }

  function renderEditor() {
    const box = byId('wfEditor');
    const a = agent(state.sel);
    if (!box) return;
    if (!a) { box.innerHTML = '<p class="muted">Select an agent.</p>'; return; }
    const lead = leader();
    const isLead = a === lead;
    const others = agents().filter(o => o.key !== a.key);
    const q = (state.toolQuery || '').toLowerCase();
    const groups = {};
    state.tools.filter(t => !['work_memory_search', 'work_memory_record', 'tool_create'].includes(t.name))
      .filter(t => !q || `${t.name} ${t.description}`.toLowerCase().includes(q) || (a.requested_tools || []).includes(t.name))
      .forEach(t => { (groups[t.provider || 'built-in'] = groups[t.provider || 'built-in'] || []).push(t); });
    box.innerHTML = `
      <p class="ins-eyebrow">${isLead ? 'Job Leader' : 'Agent'}</p>
      <label class="field">Name<input data-f="name" value="${esc(a.name)}"></label>
      <div class="form-grid">
        <label class="field">Role<select data-f="role">${ROLES.map(r => `<option ${r === a.role ? 'selected' : ''}>${r}</option>`).join('')}</select></label>
        <label class="field">Reports to<select data-f="parent_key" ${isLead ? 'disabled' : ''}>${isLead ? '<option>— (Job Leader)</option>' : others.filter(o => !reaches(a.key, o.key) || o.key === a.parent_key).map(o => `<option value="${esc(o.key)}" ${o.key === a.parent_key ? 'selected' : ''}>${esc(o.name)}</option>`).join('')}</select></label>
      </div>
      <label class="field">Task (what this agent must do)<textarea data-f="description" rows="3">${esc(a.description)}</textarea></label>
      <label class="field">System prompt<textarea data-f="system_prompt" rows="4">${esc(a.system_prompt)}</textarea></label>
      <details class="wfb-sec" open><summary>Tools &amp; MCP servers <span class="muted">(${(a.requested_tools || []).length} selected)</span></summary>
        <input class="wfb-toolq" placeholder="Filter tools…" value="${esc(state.toolQuery || '')}" data-toolq>
        <div class="wfb-toollist">${Object.entries(groups).map(([g, list]) => `<div class="wfb-tg"><b>${esc(g)}</b>${list.map(t => `
          <label title="${esc(t.description)}"><input type="checkbox" data-tool="${esc(t.name)}" ${(a.requested_tools || []).includes(t.name) ? 'checked' : ''}> <code>${esc(t.name.replace(/^mcp__/, '').replace(/__/g, ' · '))}</code></label>`).join('')}</div>`).join('') || '<p class="muted small">No tools match.</p>'}</div>
        <p class="muted small">Every agent also gets shared work memory. Tool access is approved by you on the first run.</p>
      </details>
      <details class="wfb-sec" ${(a.depends_on || []).length || a.condition ? 'open' : ''}><summary>Dependencies &amp; conditions</summary>
        <div class="wfb-deps">${others.map(o => {
          const st = (a.depends_on || []).includes(o.key) ? 'hard' : (a.optional_dependencies || []).includes(o.key) ? 'optional' : '';
          const blocked = !st && reaches(a.key, o.key);
          return `<label class="${blocked ? 'muted' : ''}">${esc(o.name)}<select data-dep="${esc(o.key)}" ${blocked ? 'disabled title="would create a loop"' : ''}><option value="">—</option><option value="hard" ${st === 'hard' ? 'selected' : ''}>waits for</option><option value="optional" ${st === 'optional' ? 'selected' : ''}>optional input</option></select>
            ${st === 'hard' ? `<span class="check-row"><input type="checkbox" data-req="${esc(o.key)}" ${(a.required_outputs || []).includes(o.key) ? 'checked' : ''}> needs its data</span>` : ''}</label>`;
        }).join('')}</div>
        <label class="field">When a dependency fails<select data-f="dependency_mode">
          <option value="">Default (${isLead ? 'use partial results' : 'all must succeed'})</option>
          <option value="all_success" ${a.dependency_mode === 'all_success' ? 'selected' : ''}>All must succeed, otherwise blocked</option>
          <option value="any_success" ${a.dependency_mode === 'any_success' ? 'selected' : ''}>Any one success is enough</option>
          <option value="all_complete" ${a.dependency_mode === 'all_complete' ? 'selected' : ''}>Run with partial results</option></select></label>
        <div class="wfb-cond"><span>Run only if</span>
          <select data-c="node"><option value="">— always run —</option>${others.map(o => `<option value="${esc(o.key)}" ${a.condition?.node === o.key ? 'selected' : ''}>${esc(o.name)}</option>`).join('')}</select>
          <select data-c="op">${['contains', 'not_contains', 'equals', 'matches', 'succeeded', 'failed'].map(op => `<option ${a.condition?.op === op ? 'selected' : ''}>${op}</option>`).join('')}</select>
          <input data-c="value" placeholder="value" value="${esc(a.condition?.value || '')}"></div>
      </details>
      <details class="wfb-sec"><summary>Model &amp; reliability</summary>
        <div class="form-grid">
          <label class="field">Model <small class="muted">(blank = default)</small><input data-f="model_name" value="${esc(a.model_name || '')}" placeholder="qwen2.5:3b"></label>
          <label class="field">Fallback model<input data-f="fallback_model" value="${esc(a.fallback_model || '')}" placeholder="optional"></label>
          <label class="field">Attempts<input type="number" min="1" max="5" data-f="max_attempts" value="${esc(a.max_attempts || '')}" placeholder="2"></label>
          <label class="field">Timeout (s)<input type="number" min="10" max="7200" data-f="timeout_seconds" value="${esc(a.timeout_seconds || '')}" placeholder="900"></label>
        </div>
        <label class="check-row"><input type="checkbox" data-f="critical" ${a.critical || (isLead && a.critical !== false) ? 'checked' : ''}> Critical: the job fails if this agent fails</label>
      </details>
      ${isLead ? '' : '<button class="small-button danger" type="button" data-remove>Remove agent</button>'}`;
    const update = (redraw = true) => { if (redraw) drawCanvas(); };
    box.querySelectorAll('[data-f]').forEach(input => input.addEventListener('change', () => {
      const f = input.dataset.f;
      let v = input.type === 'checkbox' ? input.checked : input.value;
      if (['max_attempts', 'timeout_seconds'].includes(f)) v = v ? Number(v) : null;
      if (f === 'name' && !isLead && !a._renamed && a.key.startsWith('agent_')) {
        const nk = keyOf(v);
        if (nk && !agent(nk)) renameKey(a, nk);
      }
      a[f] = v === '' ? null : v;
      update(); if (f === 'parent_key') renderEditor();
    }));
    box.querySelector('[data-toolq]').addEventListener('input', e => { state.toolQuery = e.target.value; const pos = e.target.selectionStart; renderEditor(); const n = box.querySelector('[data-toolq]'); n.focus(); n.setSelectionRange(pos, pos); });
    box.querySelectorAll('[data-tool]').forEach(cb => cb.addEventListener('change', () => {
      const set = new Set(a.requested_tools || []);
      cb.checked ? set.add(cb.dataset.tool) : set.delete(cb.dataset.tool);
      a.requested_tools = Array.from(set); update();
      box.querySelector('.wfb-sec summary .muted').textContent = `(${a.requested_tools.length} selected)`;
    }));
    box.querySelectorAll('[data-dep]').forEach(sel => sel.addEventListener('change', () => {
      const k = sel.dataset.dep;
      a.depends_on = (a.depends_on || []).filter(x => x !== k);
      a.optional_dependencies = (a.optional_dependencies || []).filter(x => x !== k);
      a.required_outputs = (a.required_outputs || []).filter(x => x !== k);
      if (sel.value === 'hard') a.depends_on.push(k);
      if (sel.value === 'optional') a.optional_dependencies.push(k);
      update(); renderEditor();
    }));
    box.querySelectorAll('[data-req]').forEach(cb => cb.addEventListener('change', () => {
      const set = new Set(a.required_outputs || []); cb.checked ? set.add(cb.dataset.req) : set.delete(cb.dataset.req); a.required_outputs = Array.from(set);
    }));
    box.querySelectorAll('[data-c]').forEach(input => input.addEventListener('change', () => {
      const node = box.querySelector('[data-c="node"]').value;
      a.condition = node ? { node, op: box.querySelector('[data-c="op"]').value, value: box.querySelector('[data-c="value"]').value } : null;
      update();
    }));
    box.querySelector('[data-remove]')?.addEventListener('click', () => {
      const k = a.key;
      state.wf.definition.agents = agents().filter(o => o.key !== k);
      agents().forEach(o => {
        o.depends_on = (o.depends_on || []).filter(x => x !== k);
        o.optional_dependencies = (o.optional_dependencies || []).filter(x => x !== k);
        o.required_outputs = (o.required_outputs || []).filter(x => x !== k);
        if (o.condition?.node === k) o.condition = null;
        if (o.parent_key === k) o.parent_key = leader().key;
      });
      delete state.wf.layout[k];
      state.sel = leader().key; drawCanvas(); renderEditor();
    });
  }

  function renameKey(a, nk) {
    const old = a.key;
    agents().forEach(o => {
      o.depends_on = (o.depends_on || []).map(x => x === old ? nk : x);
      o.optional_dependencies = (o.optional_dependencies || []).map(x => x === old ? nk : x);
      o.required_outputs = (o.required_outputs || []).map(x => x === old ? nk : x);
      if (o.parent_key === old) o.parent_key = nk;
      if (o.condition?.node === old) o.condition.node = nk;
    });
    state.wf.layout[nk] = state.wf.layout[old]; delete state.wf.layout[old];
    a.key = nk; a._renamed = true; state.sel = nk;
  }

  function collectMeta() {
    const wf = state.wf;
    wf.name = byId('wfName')?.value.trim() ?? wf.name;
    wf.description = byId('wfDesc')?.value.trim() ?? wf.description;
    wf.timezone = byId('wfTz')?.value.trim() || wf.timezone;
    wf.auto_approve_known_tools = byId('wfAuto')?.checked ?? wf.auto_approve_known_tools;
    if (byId('wfObjective')) wf.objective = byId('wfObjective').value.trim();
  }

  function payload() {
    collectMeta();
    const wf = state.wf;
    const clean = agents().map(a => Object.fromEntries(Object.entries(a).filter(([k, v]) => !k.startsWith('_') && v !== null && v !== '' && !(Array.isArray(v) && !v.length))));
    clean.forEach(a => { if (!a.parent_key && a !== clean.find(x => !x.parent_key)) a.parent_key = leader().key; });
    return { name: wf.name, description: wf.description, mode: wf.mode, objective: wf.objective || wf.description, timezone: wf.timezone,
      auto_approve_known_tools: wf.auto_approve_known_tools, layout: wf.layout,
      definition: { summary: wf.name, agents: clean } };
  }

  async function save(andRun) {
    const body = payload();
    if (!body.name) { setMessage('wfMsg', 'Give the workflow a name.', 'error'); byId('wfName').focus(); return; }
    setMessage('wfMsg', 'Validating…');
    try {
      const saved = await api(state.wf.id ? `/api/v1/workflows/${state.wf.id}` : '/api/v1/workflows', { method: state.wf.id ? 'PUT' : 'POST', body: JSON.stringify(body) });
      state.wf.id = saved.id;
      setMessage('wfMsg', `Saved “${saved.name}”.`, 'good');
      if (andRun) { state.view = 'list'; await runWorkflow(saved.id); }
    } catch (error) { setMessage('wfMsg', error.message, 'error'); }
  }

  function exportJson() {
    const body = payload();
    const blob = new Blob([JSON.stringify({ ...body.definition, description: body.description, mode: body.mode, objective: body.objective }, null, 2)], { type: 'application/json' });
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = `${keyOf(body.name || 'workflow')}.json`; a.click();
  }

  async function importJson(event) {
    const file = event.target.files[0];
    if (!file) return;
    try {
      const def = JSON.parse(await file.text());
      if (!Array.isArray(def.agents) || !def.agents.length) throw new Error('The file needs an "agents" list');
      collectMeta();
      state.wf.mode = 'designed';
      state.wf.definition = { summary: def.summary || '', agents: def.agents.map(a => ({ ...a, key: keyOf(a.key || a.name) })) };
      const norm = k => keyOf(k);
      agents().forEach(a => { a.parent_key = a.parent_key ? norm(a.parent_key) : undefined; a.depends_on = (a.depends_on || []).map(norm); a.optional_dependencies = (a.optional_dependencies || []).map(norm); a.required_outputs = (a.required_outputs || []).map(norm); if (a.condition?.node) a.condition.node = norm(a.condition.node); });
      if (!state.wf.name) state.wf.name = def.summary || file.name.replace(/\.json$/, '');
      state.wf.layout = {}; autoLayout(true); state.sel = leader().key;
      renderBuilder();
      setMessage('wfMsg', `Imported ${agents().length} agents from ${file.name}. Review and save.`, 'good');
    } catch (error) { setMessage('wfMsg', `Import failed: ${error.message}`, 'error'); }
  }

  byId('newWorkflowBtn').addEventListener('click', event => { event.stopImmediatePropagation(); navigate('workflows'); openBuilder(null); }, true);
  window.AgentoodleWorkflows = { refresh: () => { if (state.view === 'list') return refresh(); return Promise.resolve(); }, openBuilder, showList: () => { state.view = 'list'; return refresh(); } };
  if (!byId('workflowsSection').hidden) refresh();
})();
