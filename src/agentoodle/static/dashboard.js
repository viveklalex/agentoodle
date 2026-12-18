/* Overview dashboard: greeting, key numbers, live activity, job flow, throughput, resources, my agents.
   Reads the same /api/v1/ops/live snapshot the rest of the UI uses (no new backend).
   Customisable: hide/show and reorder cards (drag the ⋮⋮ handle), saved per browser. */
(() => {
  const KEY = 'agentoodle.dashboard.v1';
  const CARDS = { stats: 'Key numbers', flow: 'Job flow', activity: 'Live activity', throughput: 'Job throughput',
                  outcomes: 'Outcomes', resources: 'Resource usage', agents: 'My agents' };
  let layout = Object.assign({ order: Object.keys(CARDS), hidden: [] }, JSON.parse(localStorage.getItem(KEY) || '{}'));
  layout.order = [...new Set([...layout.order.filter(k => CARDS[k]), ...Object.keys(CARDS)])];
  const save = () => localStorage.setItem(KEY, JSON.stringify(layout));
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ago = t => { const s = Math.max(0, (Date.now() - new Date(t)) / 1000); return s < 60 ? `${s | 0}s ago` : s < 3600 ? `${s / 60 | 0}m ago` : s < 86400 ? `${s / 3600 | 0}h ago` : `${s / 86400 | 0}d ago`; };
  let editing = false, data = null, timer = null;

  async function load() {
    const key = document.getElementById('apiKey')?.value;
    const r = await fetch('/api/v1/ops/live', { headers: key ? { 'X-API-Key': key } : {} });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  }
  function spark(values, w = 300, h = 70) {
    if (!values.length) return '';
    const max = Math.max(1, ...values), step = w / Math.max(1, values.length - 1);
    const pts = values.map((v, i) => `${(i * step).toFixed(1)},${(h - 6 - (v / max) * (h - 14)).toFixed(1)}`);
    return `<svg class="db-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><defs><linearGradient id="dbg" x1="0" x2="0" y1="0" y2="1">
      <stop offset="0" stop-color="var(--accent)" stop-opacity=".28"/><stop offset="1" stop-color="var(--accent)" stop-opacity="0"/></linearGradient></defs>
      <path d="M0,${h} L${pts.join(' L')} L${w},${h}Z" fill="url(#dbg)" stroke="none"/><polyline points="${pts.join(' ')}" fill="none" stroke="var(--accent)" stroke-width="2"/></svg>`;
  }
  function donut(pct) {
    const r = 42, c = 2 * Math.PI * r, on = c * Math.max(0, Math.min(100, pct)) / 100;
    return `<svg viewBox="0 0 110 110" class="db-donut"><circle cx="55" cy="55" r="${r}" stroke="var(--accent-soft)" stroke-width="12" fill="none"/>
      <circle cx="55" cy="55" r="${r}" stroke="var(--accent)" stroke-width="12" fill="none" stroke-linecap="round" stroke-dasharray="${on} ${c}" transform="rotate(-90 55 55)"/>
      <text x="55" y="58" text-anchor="middle" class="db-donut-v">${pct.toFixed(1)}%</text><text x="55" y="74" text-anchor="middle" class="db-donut-l">success</text></svg>`;
  }
  const card = (k, inner, cls = '') => `<section class="db-card ${cls}" data-card="${k}" ${layout.hidden.includes(k) ? 'hidden' : ''} draggable="${editing}">
      ${editing ? `<div class="db-edit"><span class="db-handle" title="Drag to move">⋮⋮</span><b>${CARDS[k]}</b><button type="button" data-hide="${k}">Hide</button></div>` : ''}${inner}</section>`;

  function render() {
    const root = document.getElementById('dbRoot');
    if (!root || !data) return;
    const m = data.metrics || {}, tasks = data.tasks || [], agents = (data.agents || []).filter(a => a.status !== 'deleted');
    const sys = (data.health || {}).system || {};
    const days = [...Array(7)].map((_, i) => { const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - 6 + i); return d; });
    const perDay = days.map(d => tasks.filter(t => { const c = new Date(t.created_at); return c >= d && c < new Date(+d + 864e5); }).length);
    const byStatus = s => tasks.filter(t => t.status === s).length;
    const running = tasks.filter(t => ['running', 'queued', 'retrying', 'awaiting_approval'].includes(t.status));
    const latest = running[0] || tasks[0];
    const greet = window.AgentoodleAppearance?.greeting() || 'Welcome';
    const parts = {
      stats: card('stats', `<div class="db-stats">
        ${[['Active agents', m.active_agents, `${m.total_agents ?? 0} registered`, '#i-bot'],
           ['Running jobs', (m.running_tasks ?? 0) + (m.queued_tasks ?? 0), `${m.queued_tasks ?? 0} queued`, '#i-play'],
           ['Success rate', `${(m.success_rate ?? 0).toFixed?.(1) ?? m.success_rate}%`, 'finished jobs', '#i-spark'],
           ['Avg. latency', `${(m.avg_latency_seconds ?? 0).toFixed?.(1) ?? '—'} s`, 'per job', '#i-pulse']]
          .map(([l, v, sub, ic]) => `<div class="db-stat"><span class="db-ic"><svg><use href="${ic}"/></svg></span><div><small>${l}</small><b>${esc(v ?? '—')}</b><em>${esc(sub)}</em></div></div>`).join('')}
        </div>`, 'wide'),
      flow: card('flow', `<header><div><h3>Job flow</h3><p>${latest ? esc(latest.prompt).slice(0, 90) : 'No jobs yet'}</p></div>
          ${latest ? `<span class="db-pill ${esc(latest.status)}">${esc(latest.status)}</span>` : ''}</header>
        <div class="db-flow">${latest ? `<div class="db-node">Your request</div><div class="db-edges">${(data.selected_task_agents || []).slice(0, 4).map(a =>
          `<div class="db-node sm"><span>${esc(a.name)}</span><i class="db-state ${esc(a.state)}"></i></div>`).join('') || '<div class="db-node sm">Orchestrator</div>'}</div><div class="db-node out">Result</div>` : ''}</div>
        <a class="db-link" href="#/jobs">Open jobs →</a>`, 'big'),
      activity: card('activity', `<header><div><h3>Live activity</h3><p>What agents are doing now</p></div><a class="db-link" href="#/overseer-live">View all →</a></header>
        <ul class="db-feed">${(data.events || []).slice(0, 6).map(e => `<li><i class="db-dot ${esc(e.level)}"></i><div><b>${esc((e.event_type || '').replace(/[._]/g, ' '))}</b><span>${esc(e.message).slice(0, 90)}</span></div><time>${ago(e.created_at)}</time></li>`).join('') || '<li class="muted">Quiet right now.</li>'}</ul>`),
      throughput: card('throughput', `<header><div><h3>Job throughput</h3><p>Last 7 days</p></div><b class="db-big">${perDay.reduce((a, b) => a + b, 0)}</b></header>${spark(perDay)}
        <div class="db-days">${days.map(d => `<span>${d.toLocaleDateString(undefined, { weekday: 'short' })}</span>`).join('')}</div>`),
      outcomes: card('outcomes', `<header><div><h3>Outcomes</h3><p>Recent jobs</p></div></header><div class="db-out">${donut(+m.success_rate || 0)}
        <ul>${[['completed', 'Succeeded'], ['failed', 'Failed'], ['cancelled', 'Cancelled']].map(([s, l]) => `<li><i class="db-dot ${s}"></i>${l}<b>${byStatus(s)}</b></li>`).join('')}</ul></div>`),
      resources: card('resources', `<header><div><h3>Resource usage</h3><p>This computer</p></div></header><div class="db-res">
        ${[['CPU', sys.cpu_percent], ['Memory', sys.memory_percent], ['Disk', sys.disk_percent]].map(([l, v]) => `<div><span>${l}</span><div class="db-bar"><i style="width:${Math.min(100, +v || 0)}%"></i></div><b>${v == null ? '—' : (+v).toFixed(0) + '%'}</b></div>`).join('')}
        <p class="muted">Model: ${esc((data.health || {}).ollama_model || '—')}</p></div>`),
      agents: card('agents', `<header><div><h3>My agents</h3><p>${agents.length} agents</p></div><a class="button primary small" href="#/agents">Manage</a></header>
        <div class="db-agents">${agents.filter(a => a.lifecycle_type === 'permanent' || a.is_system).concat(agents).filter((a, i, all) => all.indexOf(a) === i).slice(0, 8).map(a =>
          `<a class="db-agent" href="#/agents"><span class="db-ic"><svg><use href="#i-bot"/></svg></span><div><b>${esc(a.name)}</b><em class="db-st ${esc(a.status)}">● ${esc(a.status)}</em><small>${esc(a.role || '')}</small></div></a>`).join('')}</div>`, 'wide'),
    };
    root.innerHTML = `<div class="db-hero"><div><p class="db-date">${new Date().toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })}</p>
        <h2>${esc(greet)} 👋</h2><p>Your agent workspace — ask, run and improve agents with your data, tools and knowledge.</p></div>
        <div class="db-hero-actions"><a class="button primary" href="#/home">Ask the orchestrator</a>
        <button type="button" class="button secondary" id="dbEdit">${editing ? 'Done' : 'Customize'}</button></div></div>
      ${editing && layout.hidden.length ? `<p class="db-hiddenlist">Hidden: ${layout.hidden.map(k => `<button type="button" data-show="${k}">+ ${CARDS[k]}</button>`).join(' ')} <button type="button" id="dbReset">Reset layout</button></p>` : ''}
      <div class="db-grid ${editing ? 'editing' : ''}">${layout.order.map(k => parts[k] || '').join('')}</div>`;
    root.querySelector('#dbEdit').onclick = () => { editing = !editing; render(); };
    root.querySelectorAll('[data-hide]').forEach(b => b.onclick = () => { layout.hidden.push(b.dataset.hide); save(); render(); });
    root.querySelectorAll('[data-show]').forEach(b => b.onclick = () => { layout.hidden = layout.hidden.filter(x => x !== b.dataset.show); save(); render(); });
    root.querySelector('#dbReset')?.addEventListener('click', () => { layout = { order: Object.keys(CARDS), hidden: [] }; save(); render(); });
    if (editing) {
      let drag = null;
      root.querySelectorAll('.db-card').forEach(c => {
        c.addEventListener('dragstart', () => { drag = c.dataset.card; c.classList.add('dragging'); });
        c.addEventListener('dragend', () => c.classList.remove('dragging'));
        c.addEventListener('dragover', e => e.preventDefault());
        c.addEventListener('drop', e => { e.preventDefault(); const to = c.dataset.card; if (!drag || drag === to) return;
          const o = layout.order.filter(k => k !== drag); o.splice(o.indexOf(to), 0, drag); layout.order = o; save(); render(); });
      });
    }
  }
  async function refresh() {
    try { data = await load(); render(); }
    catch (e) { const r = document.getElementById('dbRoot'); if (r && !data) r.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  function onRoute() {
    const on = /^#\/(dashboard)?$/.test(location.hash) || location.hash === '';
    clearInterval(timer);
    if (on) { refresh(); timer = setInterval(() => { if (!editing) refresh(); }, 10000); }
  }
  window.addEventListener('hashchange', onRoute);
  document.addEventListener('agentoodle:appearance', () => render());
  window.AgentoodleDashboard = { refresh };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', onRoute); else onRoute();
})();
