/* Overview dashboard (UI only; reads the same /api/v1/ops/live snapshot as the rest of the UI).
   Personal and customisable, saved in this browser:
   - several named views (tabs), each with its own cards;
   - every card has an edit menu: title, description, size (S/M/L/full), refresh interval, show/hide details,
     duplicate, remove; drag the ⋮⋮ handle to move; "Add card" brings back any kind;
   - Pinned: favourite agents (☆ on an agent), pinned jobs (pin from the Job flow card) and custom shortcuts. */
(() => {
  const KEY = 'agentoodle.dashboard.v3';
  const KINDS = { stats: 'Key numbers', throughput: 'Agent activity', running: 'Running now', quick: 'Quick actions',
                  agents: 'My agents', recent: 'Recent runs', flow: 'Job flow', activity: 'Live activity', pinned: 'Pinned & shortcuts',
                  outcomes: 'Outcomes', resources: 'Resource usage' };
  const SIZE = { stats: 'full', throughput: 'm', running: 'm', quick: 'm', agents: 'l', recent: 'm', flow: 'l', activity: 'm',
                 pinned: 'l', outcomes: 'm', resources: 'm' };
  const fresh = () => ({ cards: Object.keys(KINDS).map(k => ({ id: k, kind: k })) });
  const old = JSON.parse(localStorage.getItem('agentoodle.dashboard.v1') || 'null');
  let st = JSON.parse(localStorage.getItem(KEY) || 'null') || {
    views: { Main: old ? { cards: old.order.filter(k => KINDS[k] && !old.hidden.includes(k)).map(k => ({ id: k, kind: k })) } : fresh() },
    current: 'Main', favAgents: [], pinnedJobs: [], shortcuts: [{ label: 'Jobs', href: '#/jobs' }, { label: 'Ask', href: '#/home' }],
  };
  if (!st.views[st.current]) st.current = Object.keys(st.views)[0];
  const save = () => localStorage.setItem(KEY, JSON.stringify(st));
  const view = () => st.views[st.current];
  const esc = v => named(v).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const ago = t => { const s = Math.max(0, (Date.now() - new Date(t)) / 1000); return s < 60 ? `${s | 0}s ago` : s < 3600 ? `${s / 60 | 0}m ago` : s < 86400 ? `${s / 3600 | 0}h ago` : `${s / 86400 | 0}d ago`; };
  let editing = false, data = null, timer = null, menuFor = null;
  let needs = null, needsAt = 0;

  async function loadNeeds() {
    if (Date.now() - needsAt < 15000) return needs;
    needsAt = Date.now();
    const key = document.getElementById('apiKey')?.value;
    const hdr = key ? { 'X-API-Key': key } : {};
    const get = p => fetch(p, { headers: hdr }).then(r => (r.ok ? r.json() : null)).catch(() => null);
    const [threads, act, appr] = await Promise.all([
      get('/api/v1/overseer/chat/threads'),
      get('/api/v1/activities'),
      get('/api/v1/approvals?status=pending'),
    ]);
    const recentMsgs = Array.isArray(threads)
      ? threads.reduce((s, t) => s + (typeof t.unread_recent === 'number' ? t.unread_recent : (t.unread || 0)), 0)
      : 0;
    const triage = Array.isArray(act?.needs_you) ? act.needs_you.length : 0;
    const approvals = Array.isArray(appr) ? appr.length : Array.isArray(appr?.items) ? appr.items.length : 0;
    const jobsQueued = ((data?.tasks) || []).filter(t => ['queued', 'awaiting_approval', 'needs_configuration'].includes(t.status)).length;
    needs = { recentMsgs, triage, approvals, jobsQueued };
    const slot = document.getElementById('dbNeedsStrip');
    if (slot) slot.innerHTML = needsHtml();
    return needs;
  }

  function needsHtml() {
    if (!needs) return '';
    const pills = [
      needs.recentMsgs ? ['#/together?tab=messages', 'Together', `${needs.recentMsgs} recent (7d)`] : null,
      needs.triage ? ['#/activity', 'Autonomous', `${needs.triage} to triage`] : null,
      needs.approvals ? ['#/approvals', 'Access', `${needs.approvals} approval${needs.approvals === 1 ? '' : 's'}`] : null,
      needs.jobsQueued ? ['#/jobs', 'Jobs', `${needs.jobsQueued} queued/waiting`] : null,
    ].filter(Boolean);
    if (!pills.length) return '';
    return `<div class="db-needs" role="region" aria-label="Needs your attention">
      <span class="db-needs-label">Needs you</span>
      ${pills.map(([href, title, meta]) => `<a class="db-need-pill" href="${href}"><strong>${esc(title)}</strong><span>${esc(meta)}</span></a>`).join('')}
    </div>`;
  }

  async function load() {
    const key = document.getElementById('apiKey')?.value;
    const r = await fetch(`/api/v1/ops/live?tz=${encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || '')}`, { headers: key ? { 'X-API-Key': key } : {} });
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
  function bars(values, w = 300, h = 70) {
    const max = Math.max(1, ...values), bw = w / values.length;
    return `<svg class="db-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">${values.map((v, i) =>
      `<rect x="${i * bw + 4}" y="${h - (v / max) * (h - 8)}" width="${bw - 8}" height="${(v / max) * (h - 8)}" rx="4" fill="var(--accent)" stroke="none" opacity=".75"/>`).join('')}</svg>`;
  }
  const active = t => ['queued', 'planning', 'running', 'retrying', 'awaiting_approval', 'cancel_requested'].includes(t.status);
  const rate = v => v == null ? '—' : `${(+v).toFixed(1)}%`;
  const took = v => { const s = v == null || v < 60 ? v : Math.round(v); return s == null ? '—' : s < 60 ? `${(+s).toFixed(1)} s` : s < 3600 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`; };
  function donut(share) {
    const pct = +share || 0;
    const r = 42, c = 2 * Math.PI * r, on = c * Math.max(0, Math.min(100, pct)) / 100;
    return `<svg viewBox="0 0 110 110" class="db-donut"><circle cx="55" cy="55" r="${r}" stroke="var(--accent-soft)" stroke-width="12" fill="none"/>
      <circle cx="55" cy="55" r="${r}" stroke="var(--accent)" stroke-width="12" fill="none" stroke-linecap="round" stroke-dasharray="${on} ${c}" transform="rotate(-90 55 55)"/>
      <text x="55" y="58" text-anchor="middle" class="db-donut-v">${rate(share)}</text><text x="55" y="74" text-anchor="middle" class="db-donut-l">success</text></svg>`;
  }

  // ---------------------------------------------------------------- card bodies
  function body(c) {
    const m = data.metrics || {}, tasks = data.tasks || [], agents = (data.agents || []).filter(a => a.status !== 'deleted');
    const sys = (data.health || {}).system || {}, detail = c.details !== false;
    switch (c.kind) {
      case 'stats': {
        const cur = m.jobs_24h ?? 0, prev = m.jobs_previous_24h ?? 0, done = m.outcomes_7d?.completed || 0, failed = m.outcomes_7d?.failed || 0;
        const trend = prev ? Math.round((cur - prev) / prev * 100) : null;
        const up = v => v == null ? '' : `<i class="db-trend ${v >= 0 ? 'up' : 'down'}">${v >= 0 ? '↑' : '↓'} ${Math.abs(v)}%</i>`;
        return `<div class="db-stats">${[
        ['Agents ready', m.active_agents, `${m.agents_working_now ?? 0} working now · ${m.total_agents ?? 0} in all`, '#i-bot', ''],
        ['Jobs (24h)', cur, `${m.active_tasks ?? 0} not finished yet${m.waiting_for_you ? ` · ${m.waiting_for_you} waiting for you` : ''}`, '#i-play', up(trend)],
        ['Success rate (7 days)', rate(m.success_rate), `${done} of ${done + failed} jobs ran to their end${m.result_grades_7d ? ` · results graded ${m.result_grades_7d.average}/100 (${m.result_grades_7d.jobs} read again)` : ''}${m.your_word_7d ? ` · you called ${m.your_word_7d.right} of ${m.your_word_7d.rated} right` : ''}`, '#i-spark', ''],
        ['Typical job time (7 days)', took(m.typical_job_seconds), `half are faster · one model answer ${took(m.avg_latency_seconds)}`, '#i-pulse', '']]
        .filter((_, i) => !(c.metrics || []).length || c.metrics.includes(i))
        .map(([l, v, sub, ic, tr]) => `<div class="db-stat"><span class="db-ic"><svg><use href="${ic}"/></svg></span><div><b>${esc(v ?? '—')} ${tr}</b><small>${l}</small>${detail ? `<em>${esc(sub)}</em>` : ''}</div></div>`).join('')}</div>`;
      }
      case 'running': {
        const run = tasks.filter(active).slice(0, 4);
        return `<ul class="db-run">${run.map(t => `<li><span class="db-ic sm"><svg><use href="#i-play"/></svg></span><div><b>${esc(t.prompt).slice(0, 60)}</b><small>${t.waiting_for_you ? '<a href="#/approvals">waiting for your answer</a>' : esc(t.status.replace(/_/g, ' '))} · started ${ago(t.started_at || t.created_at)}</small></div></li>`).join('') || '<li class="db-empty">Nothing running. <a href="#/home">Ask Agentoodle</a> to start a job.</li>'}</ul>
          <a class="db-link" href="#/jobs">View all →</a>`;
      }
      case 'quick': return `<div class="db-quick">${[['#/home', 'Ask or start a job', '#i-send'], ['#/agents', 'Create agent', '#i-bot'], ['#/workflows', 'Build workflow', '#i-flow'],
          ['#/knowledge', 'Upload knowledge', '#i-db'], ['#/profile', 'Edit your profile', '#i-brain'], ['#/approvals', 'Review access', '#i-shield']]
          .map(([h, l, ic]) => `<a href="${h}"><svg><use href="${ic}"/></svg>${l}</a>`).join('')}</div>`;
      case 'recent': return `<ul class="db-recent">${tasks.filter(t => !active(t)).slice(0, 6).map(t =>
          `<li><i class="db-dot ${esc(t.status)}"></i><span>${esc(t.prompt).slice(0, 52)} <em>— ${esc(t.status)}</em></span><time>${ago(t.finished_at || t.created_at)}</time></li>`).join('') || '<li class="db-empty">No finished jobs yet.</li>'}</ul>`;
      case 'pinned': {
        const fav = agents.filter(a => st.favAgents.includes(a.id));
        const jobs = st.pinnedJobs.map(id => tasks.find(t => t.id === id) || { id, prompt: 'Pinned job', status: '…' });
        return `<div class="db-pins">
          <div><h4>Favourite agents</h4>${fav.map(a => `<a class="db-chip" href="#/agents">★ ${esc(a.name)}</a>`).join('') || '<p class="muted">Star an agent in “My agents”.</p>'}</div>
          <div><h4>Pinned jobs</h4>${jobs.map(t => `<span class="db-chip"><a href="#/executions" data-open-task="${esc(t.id)}">${esc(t.prompt).slice(0, 48)}</a> <i class="db-dot ${esc(t.status)}"></i><button type="button" data-unpin="${esc(t.id)}" title="Unpin">×</button></span>`).join('') || '<p class="muted">Pin a job from “Job flow”.</p>'}</div>
          <div><h4>Shortcuts</h4>${st.shortcuts.map((s, i) => `<span class="db-chip"><a href="${esc(s.href)}">${esc(s.label)}</a>${editing ? `<button type="button" data-delshort="${i}">×</button>` : ''}</span>`).join('')}
            <button type="button" class="db-chip add" data-addshort>+ Shortcut</button></div></div>`;
      }
      case 'flow': {
        const t = data.selected_task;
        if (!t) return '<p class="muted">No jobs yet.</p>';
        return `<p class="db-sub">${esc(t.prompt).slice(0, 110)} <span class="db-pill ${esc(t.status)}">${esc(t.status)}</span>
          <button type="button" class="db-mini" data-pin="${esc(t.id)}">${st.pinnedJobs.includes(t.id) ? '★ Pinned' : '☆ Pin'}</button></p>
          <div class="db-flow"><div class="db-node">Your request</div><div class="db-edges">${(data.selected_task_agents || []).slice(0, 5).map(a =>
            `<div class="db-node sm"><span>${esc(a.name)}</span><i class="db-state ${esc(a.state)}"></i></div>`).join('') || '<div class="db-node sm">Agentoodle</div>'}</div><div class="db-node out">Result</div></div>
          <a class="db-link" href="#/jobs">Open jobs →</a>`;
      }
      case 'activity': return `<ul class="db-feed">${(data.events || []).slice(detail ? -7 : -4).reverse().map(e => `<li><i class="db-dot ${esc(e.level)}"></i><div><b>${esc((e.event_type || '').replace(/[._]/g, ' '))}</b>${detail ? `<span>${esc(e.message).slice(0, 90)}</span>` : ''}</div><time>${ago(e.created_at)}</time></li>`).join('') || '<li class="muted">Quiet right now.</li>'}</ul>
        <a class="db-link" href="#/overseer-live">View all →</a>`;
      case 'throughput': {
        const days = m.jobs_per_day || [], per = days.map(d => d.jobs);
        return `<b class="db-big">${m.jobs_7d ?? 0}</b> <small class="muted">jobs, last 7 days</small>${(c.chart || 'line') === 'bar' ? bars(per) : spark(per)}
          <div class="db-days">${days.map(d => `<span title="${esc(d.day)}">${new Date(`${d.day}T12:00`).toLocaleDateString(undefined, { weekday: 'short' })}<br><b>${d.jobs}</b></span>`).join('')}</div>`;
      }
      case 'outcomes': {
        const word = { completed: 'Succeeded', failed: 'Failed', cancelled: 'Cancelled' }, all = { completed: 0, failed: 0, cancelled: 0, ...m.outcomes_7d };
        return `<div class="db-out">${donut(m.success_rate)}<ul>${Object.entries(all).map(([s, n]) => `<li><i class="db-dot ${esc(s)}"></i>${esc(word[s] || (s[0].toUpperCase() + s.slice(1)).replace(/_/g, ' '))}<b>${n}</b></li>`).join('')}</ul></div>
          ${detail ? '<p class="muted">Cancelled jobs count neither as success nor as failure.</p>' : ''}`;
      }
      case 'resources': return `<div class="db-res">${[['CPU', sys.cpu_percent, `${sys.cpu_count ?? '—'} cores`], ['Memory', sys.memory_percent, `${sys.memory_used_gb ?? '—'} of ${sys.memory_total_gb ?? '—'} GB`], ['Disk', sys.disk?.percent, `${sys.disk?.free_gb ?? '—'} GB free`]].map(([l, v, sub]) =>
        `<div title="${esc(sub)}"><span>${l}</span><div class="db-bar"><i style="width:${Math.min(100, +v || 0)}%"></i></div><b>${v == null ? '—' : (+v).toFixed(0) + '%'}</b></div>`).join('')}
        ${detail ? `<p class="muted">Memory: ${sys.memory_used_gb ?? '—'} of the ${sys.memory_total_gb ?? '—'} GB Docker may use · Disk: ${sys.disk?.free_gb ?? '—'} GB free</p><p class="muted">Model: ${esc((data.health || {}).ollama_model || '—')}</p>` : ''}</div>`;
      case 'agents': {
        const tabA = c.tab || 'all';
        const pool = tabA === 'fav' ? agents.filter(a => st.favAgents.includes(a.id)) : tabA === 'recent' ? [...agents].reverse() : agents;
        const list = pool.filter(a => st.favAgents.includes(a.id)).concat(agents.filter(a => a.lifecycle_type === 'permanent' || a.is_system), agents)
          .filter((a, i, all) => all.indexOf(a) === i).filter(a => pool.includes(a)).slice(0, detail ? 8 : 4);
        return `<div class="db-tabs">${[['all', 'All'], ['fav', 'Favourites'], ['recent', 'Recent']].map(([k, l]) => `<button type="button" data-atab="${k}" class="${tabA === k ? 'on' : ''}">${l}</button>`).join('')}</div>
          <div class="db-agents">${list.map(a => `<div class="db-agent"><span class="db-ic"><svg><use href="#i-bot"/></svg></span>
          <div><b>${esc(a.name)}</b><em class="db-st ${esc(a.status)}">● ${esc(a.status)}</em>${detail ? `<small>${esc(a.role || '')}</small>` : ''}</div>
          <button type="button" class="db-star" data-fav="${esc(a.id)}" title="Favourite">${st.favAgents.includes(a.id) ? '★' : '☆'}</button></div>`).join('')}</div>
          ${list.length ? '' : '<p class="db-empty">Star agents to see them here.</p>'}<a class="db-link" href="#/agents">Manage agents →</a>`;
      }
    }
    return '';
  }
  const DESC = { running: 'Jobs working right now', quick: 'Start something new', recent: 'Latest finished jobs', stats: '', pinned: 'Your favourites and shortcuts', flow: 'The latest job, step by step', activity: 'What agents are doing now',
                 throughput: 'Jobs started per day', outcomes: 'Jobs of the last 7 days', resources: 'Agentoodle on this computer', agents: 'Your agents' };

  function menu(c) {
    return `<div class="db-menu" role="menu">
      <label>Title <input data-set="title" value="${esc(c.title || KINDS[c.kind])}"></label>
      <label>Description <input data-set="desc" value="${esc(c.desc ?? DESC[c.kind])}"></label>
      <label>Size <select data-set="size">${['s', 'm', 'l', 'full'].map(v => `<option value="${v}" ${(c.size || SIZE[c.kind]) === v ? 'selected' : ''}>${{ s: 'Small', m: 'Medium', l: 'Large', full: 'Full width' }[v]}</option>`).join('')}</select></label>
      <label>Refresh <select data-set="refresh">${[0, 10, 30, 60, 300].map(v => `<option value="${v}" ${(+c.refresh || 0) === v ? 'selected' : ''}>${v ? `every ${v < 60 ? v + ' s' : v / 60 + ' min'}` : 'with the page'}</option>`).join('')}</select></label>
      ${c.kind === 'throughput' ? `<label>Chart <select data-set="chart">${['line', 'bar'].map(v => `<option ${(c.chart || 'line') === v ? 'selected' : ''}>${v}</option>`).join('')}</select></label>` : ''}
      ${c.kind === 'stats' ? `<label>Metrics <span>${['Agents', 'Jobs', 'Success', 'Job time'].map((l, i) => `<label class="db-inl"><input type="checkbox" data-metric="${i}" ${!(c.metrics || []).length || c.metrics.includes(i) ? 'checked' : ''}>${l}</label>`).join('')}</span></label>` : ''}
      <label class="db-inl"><input type="checkbox" data-set="details" ${c.details !== false ? 'checked' : ''}> Show details</label>
      <div class="db-menu-actions"><button type="button" data-dup>Duplicate</button><button type="button" data-del>Remove</button><button type="button" data-close>Close</button></div></div>`;
  }

  function render() {
    const root = document.getElementById('dbRoot');
    if (!root || !data) return;
    const greet = window.AgentoodleAppearance?.greeting() || 'Welcome';
    const cards = view().cards;
    const missing = Object.keys(KINDS);
    const th = window.AgentoodleAppearance?.theme() || 'afternoon';
    const m0 = data.metrics || {};
    root.innerHTML = `<div class="db-hero" data-scene="${th}">${window.AgentoodleAppearance?.scene(th, { w: 1400, h: 340, id: 'hero', orbX: .72, orbY: .5 }) || ''}
        <div class="db-hero-in"><div class="db-search"><svg><use href="#i-spark"/></svg><input id="dbSearch" placeholder="Search agents, jobs, pages, or ask anything…" autocomplete="off"><kbd>Ctrl K</kbd><ul id="dbSearchList" hidden></ul></div>
        <h2>${esc(greet)} <span class="wave">👋</span></h2><p>${m0.running_tasks ? `${m0.running_tasks} job${m0.running_tasks > 1 ? 's' : ''} running${m0.waiting_for_you ? `, ${m0.waiting_for_you} waiting for your answer` : ''} · ` : ''}Your agent workspace is ${m0.active_agents ? 'active' : 'ready'}${m0.success_rate == null ? '' : ` · ${rate(m0.success_rate)} of the last 7 days’ jobs succeeded`}.</p>
        <div class="db-hero-actions"><a class="button primary" href="#/home">Ask Agentoodle</a>
        <button type="button" class="button secondary" id="dbEdit">${editing ? 'Done' : 'Customize'}</button></div></div></div>
      <div id="dbNeedsStrip">${needsHtml()}</div>
      <div class="db-views">${Object.keys(st.views).map(n => `<button type="button" data-view="${esc(n)}" class="${n === st.current ? 'active' : ''}">${esc(n)}</button>`).join('')}
        ${editing ? `<button type="button" data-newview>+ View</button>${Object.keys(st.views).length > 1 ? '<button type="button" data-delview>Delete this view</button>' : ''}
          <button type="button" data-renview>Rename</button><select data-addcard><option value="">+ Add card…</option>${missing.map(k => `<option value="${k}">${KINDS[k]}</option>`).join('')}</select>
          <button type="button" data-resetview>Reset view</button>` : ''}</div>
      <div class="db-grid ${editing ? 'editing' : ''}">${cards.map(c => `<section class="db-card sz-${c.size || SIZE[c.kind]}" data-card="${esc(c.id)}" draggable="${editing}">
        <header><div>${c.kind === 'stats' && !c.title ? '' : `<h3>${esc(c.title || KINDS[c.kind])}</h3>`}${(c.desc ?? DESC[c.kind]) ? `<p>${esc(c.desc ?? DESC[c.kind])}</p>` : ''}</div>
          <span class="db-tools">${editing ? '<span class="db-handle" title="Drag to move">⋮⋮</span>' : ''}<button type="button" class="db-more" data-menu="${esc(c.id)}" aria-label="Edit card">⋯</button></span></header>
        ${menuFor === c.id ? menu(c) : ''}${body(c)}${editing ? '<span class="db-resize" title="Drag to resize"></span>' : ''}</section>`).join('') || '<p class="muted">This view is empty — Customize → Add card.</p>'}</div>`;
    wire(root);
    loadNeeds();
  }

  function wire(root) {
    const card = id => view().cards.find(c => c.id === id);
    const rerender = () => { save(); render(); };
    root.querySelector('#dbEdit').onclick = () => { editing = !editing; menuFor = null; render(); };
    root.querySelectorAll('[data-view]').forEach(b => b.onclick = () => { st.current = b.dataset.view; menuFor = null; rerender(); });
    root.querySelector('[data-newview]')?.addEventListener('click', async () => { const n = await AgentoodleUI.prompt('Name of the new view', '', { title: 'New view', confirmLabel: 'Create' }); if (n && !st.views[n]) { st.views[n] = { cards: [{ id: 'stats', kind: 'stats' }] }; st.current = n; rerender(); } });
    root.querySelector('[data-renview]')?.addEventListener('click', async () => { const n = await AgentoodleUI.prompt('Rename view', st.current, { title: 'Rename view', confirmLabel: 'Rename' }); if (n && !st.views[n]) { st.views[n] = view(); delete st.views[st.current]; st.current = n; rerender(); } });
    root.querySelector('[data-delview]')?.addEventListener('click', async () => { if (await AgentoodleUI.confirm(`Delete the view “${st.current}”?`, { title: 'Delete view', confirmLabel: 'Delete', danger: true })) { delete st.views[st.current]; st.current = Object.keys(st.views)[0]; rerender(); } });
    root.querySelector('[data-resetview]')?.addEventListener('click', () => { st.views[st.current] = fresh(); rerender(); });
    root.querySelector('[data-addcard]')?.addEventListener('change', e => { const k = e.target.value; if (k) { view().cards.push({ id: `${k}-${Date.now().toString(36)}`, kind: k }); rerender(); } });
    root.querySelectorAll('[data-menu]').forEach(b => b.onclick = () => { menuFor = menuFor === b.dataset.menu ? null : b.dataset.menu; render(); });
    root.querySelectorAll('.db-menu').forEach(mn => {
      const c = card(mn.closest('.db-card').dataset.card);
      mn.querySelectorAll('[data-set]').forEach(el => el.addEventListener('change', () => {
        c[el.dataset.set] = el.type === 'checkbox' ? el.checked : el.value; save(); render(); schedule(); }));
      mn.querySelectorAll('[data-metric]').forEach(el => el.addEventListener('change', () => {
        c.metrics = [...mn.querySelectorAll('[data-metric]')].filter(x => x.checked).map(x => +x.dataset.metric); save(); render(); }));
      mn.querySelector('[data-dup]').onclick = () => { const cards = view().cards; cards.splice(cards.indexOf(c) + 1, 0, { ...c, id: `${c.kind}-${Date.now().toString(36)}`, title: (c.title || KINDS[c.kind]) + ' (copy)' }); menuFor = null; rerender(); };
      mn.querySelector('[data-del]').onclick = () => { view().cards = view().cards.filter(x => x !== c); menuFor = null; rerender(); };
      mn.querySelector('[data-close]').onclick = () => { menuFor = null; render(); };
    });
    root.querySelectorAll('[data-atab]').forEach(b => b.onclick = () => { const c = card(b.closest('.db-card').dataset.card); c.tab = b.dataset.atab; rerender(); });
    searchWire(root);
    root.querySelectorAll('.db-resize').forEach(h => h.addEventListener('pointerdown', e => {
      e.preventDefault(); const el = h.closest('.db-card'), grid = el.parentElement.getBoundingClientRect(), c = card(el.dataset.card);
      h.setPointerCapture(e.pointerId); el.classList.add('resizing');
      const move = ev => { const frac = (ev.clientX - el.getBoundingClientRect().left) / grid.width;
        const size = frac > .8 ? 'full' : frac > .5 ? 'l' : frac > .28 ? 'm' : 's';
        if (size !== el.dataset.sz) { el.dataset.sz = size; el.className = el.className.replace(/sz-\w+/, 'sz-' + size); } };
      const up = () => { h.removeEventListener('pointermove', move); el.classList.remove('resizing'); if (el.dataset.sz) { c.size = el.dataset.sz; rerender(); } };
      h.addEventListener('pointermove', move); h.addEventListener('pointerup', up, { once: true });
    }));
    root.querySelectorAll('[data-fav]').forEach(b => b.onclick = () => { const id = b.dataset.fav; st.favAgents = st.favAgents.includes(id) ? st.favAgents.filter(x => x !== id) : [...st.favAgents, id]; rerender(); });
    root.querySelectorAll('[data-pin]').forEach(b => b.onclick = () => { const id = b.dataset.pin; st.pinnedJobs = st.pinnedJobs.includes(id) ? st.pinnedJobs.filter(x => x !== id) : [...st.pinnedJobs, id]; rerender(); });
    root.querySelectorAll('[data-unpin]').forEach(b => b.onclick = () => { st.pinnedJobs = st.pinnedJobs.filter(x => x !== b.dataset.unpin); rerender(); });
    root.querySelectorAll('[data-open-task]').forEach(a => a.addEventListener('click', () => setTimeout(() => window.AgentoodleExecutions?.open?.(a.dataset.openTask), 300)));
    root.querySelector('[data-addshort]')?.addEventListener('click', async () => {
      const label = await AgentoodleUI.prompt('Shortcut name', '', { title: 'Add shortcut', confirmLabel: 'Next' }); if (!label) return;
      const href = await AgentoodleUI.prompt('Where to? A page like #/jobs, #/knowledge, #/overseer — or a full URL', '#/jobs', { title: 'Shortcut destination', confirmLabel: 'Add' }); if (!href) return;
      st.shortcuts.push({ label, href }); rerender(); });
    root.querySelectorAll('[data-delshort]').forEach(b => b.onclick = () => { st.shortcuts.splice(+b.dataset.delshort, 1); rerender(); });
    if (editing) {
      let drag = null;
      root.querySelectorAll('.db-card').forEach(c => {
        c.addEventListener('dragstart', () => { drag = c.dataset.card; c.classList.add('dragging'); });
        c.addEventListener('dragend', () => c.classList.remove('dragging'));
        c.addEventListener('dragover', e => e.preventDefault());
        c.addEventListener('drop', e => { e.preventDefault(); const to = c.dataset.card; if (!drag || drag === to) return;
          const cards = view().cards, from = cards.findIndex(x => x.id === drag); const [mv] = cards.splice(from, 1);
          cards.splice(cards.findIndex(x => x.id === to), 0, mv); rerender(); });
      });
    }
  }

  // command search (Ctrl+K): pages, agents and jobs; Enter on free text asks Agentoodle
  const PAGES = [['Overview', 'dashboard'], ['Chat', 'home'], ['Agents', 'agents'], ['Memory', 'memory'], ['Lineage', 'lineage'], ['Jobs', 'jobs'],
    ['Workflows', 'workflows'], ['Scheduled', 'schedules'], ['Knowledge', 'knowledge'],
    ['AI Boards', 'boards'], ['Plugins & tools', 'tools'], ['Watch', 'overseer'], ['Live events', 'overseer-live'], ['Briefings', 'briefings'],
    ['Metrics', 'overview'], ['Models', 'models'], ['Profile', 'profile'], ['Access', 'approvals']];
  function searchWire(root) {
    const inp = root.querySelector('#dbSearch'), list = root.querySelector('#dbSearchList');
    if (!inp) return;
    let items = [], sel = 0;
    const draw = () => {
      const q = inp.value.trim().toLowerCase();
      if (!q) { list.hidden = true; return; }
      items = [...PAGES.filter(([l]) => l.toLowerCase().includes(q)).map(([l, r]) => ({ l, sub: 'Page', go: '#/' + r })),
        ...(data.agents || []).filter(a => a.name.toLowerCase().includes(q)).slice(0, 5).map(a => ({ l: a.name, sub: 'Agent · ' + (a.role || ''), go: '#/agents' })),
        ...(data.tasks || []).filter(t => (t.prompt || '').toLowerCase().includes(q)).slice(0, 4).map(t => ({ l: t.prompt.slice(0, 70), sub: 'Job · ' + t.status, go: '#/jobs?open=run:' + t.id })),
        { l: `Ask Agentoodle: “${inp.value.trim()}”`, sub: 'Chat', ask: inp.value.trim() }];
      sel = Math.min(sel, items.length - 1);
      list.innerHTML = items.map((it, i) => `<li class="${i === sel ? 'on' : ''}" data-i="${i}"><b>${esc(it.l)}</b><small>${esc(it.sub)}</small></li>`).join('');
      list.hidden = false;
      list.querySelectorAll('li').forEach(li => li.onmousedown = () => go(items[+li.dataset.i]));
    };
    const go = it => { if (!it) return; if (it.ask) { location.hash = '#/home'; setTimeout(() => { const t = document.getElementById('chatInput'); if (t) { t.value = it.ask; t.focus(); } }, 300); } else location.hash = it.go; };
    inp.addEventListener('input', () => { sel = 0; draw(); });
    inp.addEventListener('keydown', e => { if (e.key === 'ArrowDown') { sel = Math.min(sel + 1, items.length - 1); draw(); e.preventDefault(); }
      if (e.key === 'ArrowUp') { sel = Math.max(sel - 1, 0); draw(); e.preventDefault(); } if (e.key === 'Enter') go(items[sel]); if (e.key === 'Escape') { inp.value = ''; draw(); } });
    inp.addEventListener('blur', () => setTimeout(() => { list.hidden = true; }, 150));
  }
  addEventListener('keydown', e => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); if (!/^#\/(dashboard)?$/.test(location.hash)) location.hash = '#/dashboard'; setTimeout(() => document.getElementById('dbSearch')?.focus(), 120); } });

  async function refresh() {
    try { data = await load(); if (!menuFor && document.activeElement?.id !== 'dbSearch') render(); }
    catch (e) { const r = document.getElementById('dbRoot'); if (r && !data) r.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  function schedule() {   // the fastest refresh any visible card asks for (default 10 s)
    clearInterval(timer);
    if (!/^#\/(dashboard)?$/.test(location.hash) && location.hash !== '') return;
    const asks = view().cards.map(c => +c.refresh || 0).filter(Boolean);
    timer = setInterval(() => { if (!editing) refresh(); }, 1000 * (asks.length ? Math.min(...asks) : 10));
  }
  function onRoute() {
    const on = /^#\/(dashboard)?$/.test(location.hash) || location.hash === '';
    clearInterval(timer);
    if (on) { refresh(); schedule(); }
  }
  window.addEventListener('hashchange', onRoute);
  document.addEventListener('agentoodle:appearance', () => render());
  window.AgentoodleDashboard = { refresh };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', onRoute); else onRoute();
})();
