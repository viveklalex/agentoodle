// ---------------------------------------------------------------------------
// Lineage dashboard — figures, active jobs, agent graph, details, job flow, communication, throughput & latency.
// Everything drawn comes from /api/v1/lineage/dashboard (recorded events). The "Job Lineage" tab is lineage.js.
// Depends on app.js helpers: api, escapeHtml, navigate, formatDate, formatTime.
// ---------------------------------------------------------------------------
(() => {
  const $id = id => document.getElementById(id);
  const root = $id('lnDash');
  if (!root) return;
  const esc = v => escapeHtml(v);
  let W = 1000, H = 620, CX = 500, CY = 316;                 // grows with the number of clusters, so that none lies on another
  const LIVE = new Set(['running', 'queued', 'retrying', 'cancel_requested']);
  const LS = 'agentoodle.lineage.';
  const S = { job: null, hours: Number(localStorage.getItem(LS + 'hours') ?? 168), tab: 'graph', view: 'graph', layout: localStorage.getItem(LS + 'layout') || 'force',
    status: '', show: localStorage.getItem(LS + 'show') || 'active', find: '', picked: 'orchestrator', side: 'overview', allJobs: false, data: null, detail: null, pos: new Map(), sig: '', zoom: { x: 0, y: 0, k: 1 }, at: 0, busy: false };

  // ------------------------------------------------------------- small things
  const P = {   // 24x24 stroke icons
    layers: 'M12 3 3 8l9 5 9-5-9-5zM3 12.5l9 5 9-5M3 17l9 5 9-5', bot: 'M5 9h14v10H5zM12 5v4M9 13.5h.01M15 13.5h.01M2.5 13v3M21.5 13v3M9.5 16.5h5',
    stack: 'M4 7l8-4 8 4-8 4-8-4zM4 12l8 4 8-4M4 16.5l8 4 8-4', check: 'M4.5 12.5l5 5 10-11', cross: 'M6 6l12 12M18 6L6 18', clock: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7.5V12l3 2',
    swap: 'M4 8h15l-4-4M20 16H5l4 4', graph: 'M6 18a2.5 2.5 0 1 0 0-.01M18 18a2.5 2.5 0 1 0 0-.01M12 6a2.5 2.5 0 1 0 0-.01M10.8 8.2 7.2 15.8M13.2 8.2l3.6 7.6M8.5 18h7',
    tree: 'M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4M6 16v-4h12v4', list: 'M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01', flow: 'M3 5h6v5H3zM15 14h6v5h-6zM9 7.5h5a3 3 0 0 1 3 3V14',
    chat: 'M4 5h16v11H9l-5 4z', gantt: 'M4 5h9M8 10h10M6 15h7M12 20h8', history: 'M4 12a8 8 0 1 0 2.5-5.8M4 4v4h4M12 8v4.5l3 1.5', filter: 'M4 5h16l-6 8v6l-4-2v-4z', expand: 'M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7',
    search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20.5 20.5 16 16', arrow: 'M9 5l7 7-7 7', plus: 'M12 5v14M5 12h14', minus: 'M5 12h14', fit: 'M12 3 3 8l9 5 9-5-9-5zM3 13l9 5 9-5' };
  const icon = (n, c = '') => `<svg class="ld-i ${c}" viewBox="0 0 24 24" aria-hidden="true"><path d="${P[n]}"/></svg>`;
  const big = n => n == null ? '—' : n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 10000 ? `${(n / 1000).toFixed(1)}K` : n.toLocaleString('en');
  const secs = s => s == null ? '—' : s < 1 ? `${Math.round(s * 1000)}ms` : s < 90 ? `${s < 10 ? s.toFixed(1) : Math.round(s)}s` : s < 5400 ? `${Math.floor(s / 60)}m ${Math.round(s % 60)}s` : `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
  const code = id => `#${String(id).slice(0, 6).toUpperCase()}`;
  const WORD = { completed: 'Success', running: 'Running', queued: 'Queued', failed: 'Failed', cancelled: 'Stopped', cancel_requested: 'Stopping', awaiting_approval: 'Needs you', blocked: 'Paused',
    needs_you: 'Needs you', watching: 'Watching', scheduled: 'Scheduled', paused: 'Paused', ready: 'On demand', finished: 'Finished', stopped: 'Stopped', active: 'Working', busy: 'Waiting for you', idle: 'Done' };
  const TONE = { completed: 'good', running: 'good', active: 'good', failed: 'bad', blocked: 'bad', timed_out: 'bad', queued: 'warn', retrying: 'warn', busy: 'warn', awaiting_approval: 'warn', needs_you: 'warn', watching: 'good', scheduled: 'info', paused: 'warn' };
  const chip = s => `<span class="ld-chip t-${TONE[s] || 'quiet'}">${esc(WORD[s] || String(s || 'idle').replace(/_/g, ' '))}</span>`;
  const slot = g => { const x = S.data?.graph.roles.find(y => y.key === g); return x ? `var(--viz-s${(x.slot % 8) + 1})` : 'var(--accent)'; };
  const jobBy = key => S.data?.work.find(w => w.id === key);
  const nodeBy = id => id === 'orchestrator' ? S.data?.graph.center : id?.startsWith('job:') ? (w => w && { ...w, id, label: w.title, role: 'job', messages: 0, job: w.run, isJob: true })(jobBy(id.slice(4))) : S.data?.graph.nodes.find(n => n.id === id);
  const due = t => { const d = new Date(t), m = (d - Date.now()) / 60000, clock = d.toLocaleTimeString('en', { hour: '2-digit', minute: '2-digit', hour12: false }); if (m < 1) return 'any moment'; if (m < 60) return `in ${Math.round(m)} min`; const days = Math.round((new Date(d).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 864e5); return days === 0 ? `today ${clock}` : days === 1 ? `tomorrow ${clock}` : `${d.toLocaleDateString('en', { day: 'numeric', month: 'short' })} ${clock}`; };
  const when = w => w.state === 'scheduled' && w.next_run ? `Next: ${due(w.next_run)}` : w.state_text;
  const cut = (s, n) => s.length > n ? `${s.slice(0, n - 1).trimEnd()}…` : s;
  const matches = n => (!S.status || n.state === S.status) && (!S.find || `${n.label} ${n.role} ${n.job_title || ''}`.toLowerCase().includes(S.find));
  const period = () => S.data?.scope ? 'this job' : S.hours === 24 ? 'last 24 hours' : S.hours ? `last ${S.hours / 24} days` : 'all time';
  const empty = (a, b = '') => `<div class="ld-empty"><strong>${a}</strong>${b ? `<span>${b}</span>` : ''}</div>`;

  // ------------------------------------------------------------- shell
  const TABS = [['graph', 'Agent Graph', 'graph'], ['lineage', 'Job Lineage', 'tree'], ['flow', 'Task Flow', 'flow'], ['talk', 'Communication', 'chat'], ['gantt', 'Gantt', 'gantt'], ['runs', 'Run History', 'history']];
  root.innerHTML = `
    <div class="ld-kpis" id="ldKpis"></div>
    <div class="ld-bar"><nav class="ld-tabs" role="tablist">${TABS.map(([k, t, i]) => `<button type="button" role="tab" data-ld-tab="${k}">${icon(i)}${t}</button>`).join('')}</nav>
      <div class="ld-tools"><label class="ld-search">${icon('search')}<input id="ldFind" type="search" placeholder="Search agents, jobs, tasks..." aria-label="Search agents, jobs, tasks"></label>
        <div class="ld-pop-wrap"><button type="button" class="ld-square" id="ldFilter" aria-label="Filter" aria-expanded="false">${icon('filter')}</button>
          <div class="ld-pop" id="ldPop" hidden><label>Period<select id="ldHours"><option value="24">Last 24 hours</option><option value="168">Last 7 days</option><option value="720">Last 30 days</option><option value="0">All time</option></select></label>
            <label>Agents that are<select id="ldStatus"><option value="">Any state</option><option value="active">Working</option><option value="busy">Waiting for you</option><option value="watching">Watching</option><option value="scheduled">Scheduled</option><option value="queued">Queued</option><option value="failed">Failed</option></select></label>
            <label>Jobs in the graph<select id="ldShow"><option value="active">Active only</option><option value="all">Also paused and finished</option></select></label></div></div>
        <button type="button" class="ld-square" id="ldFull" aria-label="Full screen">${icon('expand')}</button></div></div>
    <div id="ldMain">
      <div class="ld-grid">
        <aside class="ld-card ld-jobs"><h3 id="ldJobsTitle">Jobs</h3><div id="ldJobs"></div><button type="button" class="ld-link" id="ldAllJobs"></button></aside>
        <section class="ld-card ld-graph"><div class="ld-graph-head"><div class="ld-seg" role="tablist">${[['graph', 'Graph', 'graph'], ['tree', 'Hierarchy', 'tree'], ['list', 'List', 'list']].map(([k, t, i]) => `<button type="button" data-ld-view="${k}">${icon(i)}${t}</button>`).join('')}</div>
            <select id="ldPick" aria-label="Job shown"></select></div>
          <div id="ldCanvas" class="ld-canvas"></div>
          <div class="ld-zoom" id="ldZoom"><button type="button" data-z="1.2" aria-label="Zoom in">${icon('plus')}</button><button type="button" data-z="0.833" aria-label="Zoom out">${icon('minus')}</button><button type="button" data-z="0" aria-label="Fit">${icon('fit')}</button></div></section>
        <aside class="ld-card ld-side" id="ldSide" aria-live="polite"></aside>
      </div>
      <div class="ld-legend"><b>Node:</b><span><i class="k-center"></i>Main agent</span><span><i class="k-active"></i>Working</span><span><i class="k-watch"></i>Watching</span><span><i class="k-sched"></i>Scheduled or queued</span><span><i class="k-busy"></i>Waiting for you</span><span><i class="k-failed"></i>Failed</span>
        <hr><b>Kind:</b><span id="ldKinds"></span>
        <hr><b>Edge:</b><span><u class="e-data"></u>Data</span><span><u class="e-control"></u>Control</span><span><u class="e-communication"></u>Communication</span>
        <label>Layout:<select id="ldLayout"><option value="force">Force</option><option value="radial">Radial</option><option value="grid">Grid</option></select></label></div>
      <div class="ld-foot"><section class="ld-card"><h3 id="ldFlowTitle">Job Flow</h3><div id="ldFlow" class="ld-flow"></div></section>
        <section class="ld-card"><h3>Agent Communication (Top 5)</h3><div id="ldTalk"></div></section>
        <section class="ld-card"><div class="ld-row"><h3>Throughput &amp; Latency</h3><div class="ld-keys"><span><i style="background:var(--viz-s7)"></i>Throughput (tasks/min)</span><span><i style="background:var(--viz-s1)"></i>Avg Latency (s)</span></div></div><div id="ldSeries" class="ld-series"></div></section></div>
    </div>
    <section class="ld-card ld-page" id="ldPage" hidden></section><div class="ld-tip" id="ldTip" hidden></div>`;
  const classic = $id('lnClassic');

  // ------------------------------------------------------------- figures and jobs
  function kpis() {
    const look = { jobs: ['layers', 's7'], agents: ['bot', 's1'], tasks: ['stack', 's4'], success: ['check', 's6'], failed: ['cross', 's8'], latency: ['clock', 's7'], communications: ['swap', 's1'] };
    $id('ldKpis').innerHTML = S.data.kpis.map(k => { const c = k.change, up = c && c.value > 0;
      return `<article class="ld-card ld-kpi" style="--c:var(--viz-${look[k.key][1]})" title="${esc(k.hint)}, ${S.hours ? `last ${S.hours >= 48 ? `${S.hours / 24} days` : `${S.hours} hours`}` : 'all time'}"><span class="ld-kpi-i">${icon(look[k.key][0])}</span><div><small>${esc(k.label)}</small><strong>${big(k.value)}${k.value == null ? '' : k.unit}</strong></div>
      ${c ? `<em class="${c.good == null ? '' : c.good ? 'good' : 'bad'}" title="Compared with the period before">${c.value ? (up ? '↑ +' : '↓ −') : ''}${Math.abs(c.value)}${c.unit}</em>` : k.note ? `<em class="note">${esc(k.note)}${S.hours ? ` in ${S.hours >= 48 ? `${S.hours / 24} days` : `${S.hours}h`}` : ' in all'}</em>` : ''}</article>`; }).join('');
  }
  function jobs() {
    const all = S.data.jobs, work = S.data.work, on = work.filter(w => w.active);
    $id('ldJobsTitle').textContent = `Active Jobs (${on.length})`;
    const hit = work.filter(w => !S.find || `${w.title} ${w.run ? code(w.run) : ''}`.toLowerCase().includes(S.find)), show = S.allJobs || S.find ? hit : hit.filter(w => w.active);
    $id('ldJobs').innerHTML = show.map(w => `<button type="button" class="ld-job ${S.job && S.job === w.run || S.picked === `job:${w.id}` ? 'on' : ''}" data-work="${esc(w.id)}" title="${esc(`${w.title}\n${when(w)}`)}"><i class="t-${TONE[w.state] || 'quiet'}"></i><span><b class="name">${esc(w.title)}</b>${chip(w.state)}<small class="when">${esc(when(w))}</small><small>${w.run ? `${code(w.run)} · ` : ''}${w.agents} agent${w.agents === 1 ? '' : 's'}${w.tasks ? ` · ${big(w.tasks)} tasks` : ''}</small></span>${icon('arrow')}</button>`).join('') || empty(S.find ? 'No job matches' : 'Nothing is active');
    $id('ldAllJobs').innerHTML = S.allJobs ? '← Active only' : `View All Jobs (${work.length}) →`;
    $id('ldAllJobs').hidden = work.length === on.length || Boolean(S.find);
    const pick = $id('ldPick'), had = document.activeElement === pick;
    if (!had) { pick.innerHTML = `<option value="">${S.show === 'all' ? 'All jobs' : 'Active jobs'}</option>` + all.slice(0, 60).map(j => `<option value="${esc(j.id)}">${code(j.id)} (${esc(WORD[j.status] || j.status)}) ${esc(j.title.slice(0, 40))}</option>`).join(''); pick.value = S.job || ''; }
  }

  // ------------------------------------------------------------- where the nodes go
  const words = s => { const said = WORD[s.state] || s.state, more = when(s); return more.toLowerCase().startsWith(said.toLowerCase()) ? more : `${said} · ${more}`; };
  const tagOf = s => { const byJob = S.data.graph.by === 'job', title = `${cut(s.label, 30)} (${s.count})`, sub = byJob ? cut(words(s), 40) : ''; return { title, sub, w: Math.max(36 + title.length * 6.9, 30 + sub.length * 5.6), h: byJob ? 40 : 28 }; };
  function place() {                                         // each cluster (a job, or a kind of agent inside one job) gets room for its agents, names and label; then they push each other apart
    const g = S.data.graph, pos = new Map(), n = g.groups.length, byJob = g.by === 'job', gap = 23, flat = .7;
    const mine = s => g.nodes.filter(x => byJob ? x.jobs[0] === s.key && x.jobs.length === 1 : x.group === s.key);
    const spots = g.groups.map(x => { const own = mine(x), m = own.length, t = tagOf(x), ring = m <= 8;
      const rr = ring ? (m <= 1 ? byJob ? 40 : 1 : 34 + 2.2 * m) : m > 30 ? Math.min(150, 10.5 * Math.sqrt(m) + 14) : 22 + 13 * Math.sqrt(m), ky = ring ? .92 : flat;
      return { ...x, own, ring, r: rr, ky, hx: Math.max(t.w / 2, rr + (m <= 8 && m > 1 ? 88 : 18)) + 5, top: rr * ky + (m <= 1 && byJob ? -4 : 18) + t.h + 6, bot: rr * ky + 24 }; });
    const need = spots.reduce((t, s) => t + 2 * s.hx * (s.top + s.bot), 170 * 170), k = Math.max(1, Math.sqrt(need / (.56 * 620000)));
    W = Math.round(1000 * k); H = Math.round(620 * k); CX = W / 2; CY = H / 2 + 6;
    const all = spots.reduce((t, s) => t + s.hx, 0) || 1; let turn = -Math.PI / 2 - Math.PI * (spots[0]?.hx || 0) / all;
    spots.forEach((s, i) => { const share = 2 * Math.PI * s.hx / all, a = turn + share / 2, out = n > 9 && i % 2 ? .7 : 1; turn += share;
      s.x = n === 1 ? CX : CX + Math.cos(a) * 390 * k * out; s.y = n === 1 ? CY - 175 : CY + Math.sin(a) * 235 * k * out; });
    const box = s => [s.x - s.hx, s.y - s.top, s.x + s.hx, s.y + s.bot], hub = [CX - 82, CY - 82, CX + 82, CY + 82];
    const part = (a, b) => { const ox = Math.min(a[2], b[2]) - Math.max(a[0], b[0]), oy = Math.min(a[3], b[3]) - Math.max(a[1], b[1]); if (ox <= 0 || oy <= 0) return null; return ox < oy * 1.3 ? [Math.sign(a[0] + a[2] - b[0] - b[2] || 1) * ox, 0] : [0, Math.sign(a[1] + a[3] - b[1] - b[3] || 1) * oy]; };
    for (let step = 0; step < 400; step++) for (let i = 0; i < n; i++) { const a = spots[i];
      for (let j = i + 1; j < n; j++) { const b = spots[j], d = part(box(a), box(b)); if (d) { a.x += d[0] * .3; a.y += d[1] * .3; b.x -= d[0] * .3; b.y -= d[1] * .3; } }
      const d = part(box(a), hub); if (d) { a.x += d[0] * .6; a.y += d[1] * .6; }
      a.x = Math.max(a.hx + 4, Math.min(W - a.hx - 4, a.x)); a.y = Math.max(a.top + 4, Math.min(H - a.bot - 4, a.y)); }
    spots.forEach(s => {
      const m = s.own.length;
      if (byJob) pos.set(`job:${s.key}`, { x: s.x, y: s.y });
      s.own.forEach((x, i) => {
        if (S.layout === 'grid') { const cols = Math.ceil(Math.sqrt(m * 1.7)), w = Math.min(gap + 3, 2 * s.r / cols); pos.set(x.id, { x: s.x + (i % cols - (cols - 1) / 2) * w, y: s.y + (byJob ? 20 : 0) + (Math.floor(i / cols) - (Math.ceil(m / cols) - 1) / 2) * w }); }
        else if (S.layout === 'radial' || s.ring) { const a = (m === 1 ? Math.PI / 2 : m === 2 ? 0 : -Math.PI / 2 + Math.PI / m) + i / m * 2 * Math.PI; pos.set(x.id, { x: s.x + Math.cos(a) * s.r, y: s.y + Math.sin(a) * s.r * s.ky, a: s.ring ? a : null }); }
        else { const t = Math.sqrt((i + 1.5) / (m + 1)), a = i * 2.39996; pos.set(x.id, { x: s.x + Math.cos(a) * s.r * t, y: s.y + Math.sin(a) * s.r * t * s.ky }); } }); });
    if (byJob) { const more = new Map();                       // an agent of several jobs stands between them
      g.nodes.filter(x => x.jobs.length > 1).forEach(x => { const at = x.jobs.map(k => pos.get(`job:${k}`)).filter(Boolean), key = x.jobs.join(), k = more.get(key) || 0; more.set(key, k + 1);
        let px = at.reduce((t, p) => t + p.x, 0) / at.length, py = at.reduce((t, p) => t + p.y, 0) / at.length; const dx = px - CX || 1, dy = py - CY || 1, d = Math.hypot(dx, dy); if (d < 100) { px = CX + dx / d * 100; py = CY + dy / d * 100; }
        pos.set(x.id, { x: px + (k % 5 - 2) * gap, y: py + Math.floor(k / 5) * gap }); }); }
    pos.set('orchestrator', { x: CX, y: CY });
    S.spots = spots; S.pos = pos;
  }

  // ------------------------------------------------------------- the graph
  function graph() {
    const box = $id('ldCanvas'), g = S.data.graph;
    $id('ldZoom').hidden = S.view !== 'graph';
    if (S.view === 'list') return list(box);
    if (S.view === 'tree') return tree(box);
    if (!g.nodes.length) { S.sig = ''; box.innerHTML = g.by === 'job' ? empty('Nothing is active now', 'Jobs that are paused or finished can be shown with the filter button.') : empty('No agent of this job is known'); return; }
    const sig = `${S.job}|${S.layout}|${g.nodes.map(n => n.id + (n.jobs || n.group)).join()}|${g.groups.map(x => x.key).join()}`, byJob = g.by === 'job';
    if (sig !== S.sig || !box.querySelector('svg')) { S.sig = sig; place(); }
    const pos = S.pos, most = Math.max(1, ...g.nodes.map(n => n.tasks + n.messages));
    const line = e => { const a = pos.get(e.from), b = pos.get(e.to); if (!a || !b) return '';
      const hub = e.from === 'orchestrator' || e.to === 'orchestrator', far = hub ? (e.from === 'orchestrator' ? b : a) : null;
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2, dx = b.x - a.x, dy = b.y - a.y, bend = hub ? .16 * (far.y > CY ? 1 : -1) * (far.x > CX ? 1 : -1) : .1;
      const target = nodeBy(e.to), other = e.to === 'orchestrator' ? nodeBy(e.from) : target;
      return `<path class="ld-e e-${e.kind} ${hub ? 'hub' : ''} ${target?.state === 'active' || target?.state === 'running' ? 'live' : ''} ${e.from.startsWith('job:') ? 'in' : ''}" data-a="${esc(e.from)}" data-b="${esc(e.to)}" style="stroke:${other?.isJob ? 'var(--viz-s7)' : slot(other?.group)};stroke-width:${(.8 + Math.min(1.8, Math.log2(1 + e.count) * .5)).toFixed(2)}" d="M${a.x.toFixed(1)} ${a.y.toFixed(1)}Q${(mx - dy * bend).toFixed(1)} ${(my + dx * bend).toFixed(1)} ${b.x.toFixed(1)} ${b.y.toFixed(1)}"/>`; };
    const crowd = new Map(S.spots.map(x => [x.key, x.own.length])), named = n => { const c = crowd.get(byJob ? n.jobs[0] : n.group) || 0; return c <= 8 || S.zoom.k >= (c <= 30 ? 1.5 : 2.4); };
    const side = (p, r) => { const c = p.a == null ? 0 : Math.cos(p.a), up = p.a != null && Math.sin(p.a) < -.8; return Math.abs(c) > .35 ? `x="${(Math.sign(c) * (r + 7)).toFixed(1)}" y="3.5" style="text-anchor:${c > 0 ? 'start' : 'end'}"` : `y="${(up ? -r - 7 : r + 14).toFixed(1)}"`; };
    const dot = n => { const p = pos.get(n.id); if (!p) return ''; const many = (crowd.get(byJob ? n.jobs[0] : n.group) || 0) > 30, r = (many ? 3.8 : 5.4) + 4 * Math.sqrt((n.tasks + n.messages) / most), shared = byJob && n.jobs.length > 1;
      return `<g class="ld-n s-${n.state} ${matches(n) ? '' : 'dim'} ${S.picked === n.id ? 'on' : ''} ${named(n) ? 'named' : ''}" data-n="${esc(n.id)}" tabindex="0" role="button" aria-label="${esc(`${n.label}, ${WORD[n.state] || n.state}`)}" transform="translate(${p.x.toFixed(1)} ${p.y.toFixed(1)})" style="--c:${slot(n.group)}"><circle class="hit" r="${many ? 9 : 13}"/><circle class="ring" r="${(r + 3.2).toFixed(1)}"/><circle class="dot" r="${r.toFixed(1)}"/><circle class="eye" r="${(r * .36).toFixed(1)}"/><text class="name" ${side(p, r)}>${esc(cut(n.label, 17))}${shared ? ` · in ${n.jobs.length} jobs` : ''}</text></g>`; };
    const core = s => byJob ? `<g class="ld-job-n j-${s.state} ${S.picked === `job:${s.key}` ? 'on' : ''}" data-n="${esc(`job:${s.key}`)}" tabindex="0" role="button" aria-label="${esc(`${s.label}, ${when(s)}`)}" transform="translate(${s.x.toFixed(1)} ${s.y.toFixed(1)})"><rect class="pulse" x="-15" y="-15" width="30" height="30" rx="10"/><rect class="box" x="-11" y="-11" width="22" height="22" rx="7"/><path d="${P[{ watching: 'search', scheduled: 'clock', queued: 'list', running: 'flow', needs_you: 'bot', finished: 'check', failed: 'cross' }[s.state] || 'stack']}" transform="translate(-7.2 -7.2) scale(.6)"/></g>` : '';
    const tag = s => { const t = tagOf(s), x = Math.max(t.w / 2 + 4, Math.min(W - t.w / 2 - 4, s.x)), y = s.y - s.top + t.h / 2;
      return `<g class="ld-tag ${byJob ? `j-${s.state}` : ''}" ${byJob ? `data-n="${esc(`job:${s.key}`)}"` : ''} transform="translate(${x.toFixed(1)} ${y.toFixed(1)})" style="--c:var(--viz-s${(s.slot % 8) + 1})"><rect x="${-t.w / 2}" y="${-t.h / 2}" width="${t.w}" height="${t.h}" rx="10"/><circle cx="${-t.w / 2 + 14}" cy="${byJob ? -7.5 : 0}" r="4.5"/><text x="${-t.w / 2 + 25}" y="${byJob ? -3 : 4.5}">${esc(t.title)}</text>${byJob ? `<text class="sub" x="${-t.w / 2 + 14}" y="12.5">${esc(t.sub)}</text>` : ''}</g>`; };
    const halo = S.spots.map(s => `<ellipse class="ld-halo" cx="${s.x.toFixed(1)}" cy="${s.y.toFixed(1)}" rx="${(s.r + 26).toFixed(1)}" ry="${(s.r * s.ky + 26).toFixed(1)}" style="fill:var(--viz-s${(s.slot % 8) + 1})"/>`).join('');
    $id('ldKinds').innerHTML = g.roles.map(x => `<span><i style="background:var(--viz-s${x.slot + 1})"></i>${esc(x.label)} ${x.count}</span>`).join('');
    const name = g.center.label.split(' '), half = name.length > 1 ? [name.slice(0, Math.floor(name.length / 2)).join(' '), name.slice(Math.floor(name.length / 2)).join(' ')] : [g.center.label];
    const badge = S.data.scope ? code(S.data.scope.job) : S.data.running ? `${S.data.running} running` : `${S.data.work.filter(w => w.active).length} active jobs`, bw = 20 + badge.length * 7;
    box.innerHTML = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="group" aria-label="Agents and how they are connected"><g id="ldStage" transform="translate(${S.zoom.x} ${S.zoom.y}) scale(${S.zoom.k})">${halo}<g>${g.edges.map(line).join('')}</g>${S.spots.map(core).join('')}${g.nodes.map(dot).join('')}
      <g class="ld-hub s-${g.center.state} ${S.picked === 'orchestrator' ? 'on' : ''}" data-n="orchestrator" tabindex="0" role="button" aria-label="${esc(g.center.label)}" transform="translate(${CX} ${CY})"><circle class="glow" r="68"/><circle class="core" r="56"/><path class="mark" transform="translate(-12 -44)" d="${P.layers}"/>${half.map((t, i) => `<text y="${half.length > 1 ? -2 + i * 16 : 6}">${esc(t)}</text>`).join('')}<rect x="${-bw / 2}" y="24" width="${bw}" height="18" rx="9"/><text class="b" y="37">${esc(badge)}</text></g>
      ${S.spots.map(tag).join('')}</g></svg>${g.left_out ? `<p class="ld-more-jobs">${big(g.left_out)} older jobs are in <b>View All Jobs</b> (capped at ${g.groups.length} clusters in SVG for smooth zoom/pan)</p>` : ''}`;
    glow();
  }
  function glow(id = null) {                                 // hovering or choosing a node lights its own lines
    const on = id || (S.picked !== 'orchestrator' ? S.picked : null);
    $id('ldCanvas').querySelector('svg')?.classList.toggle('focus', Boolean(on));
    $id('ldCanvas').querySelectorAll('.ld-e').forEach(e => e.classList.toggle('lit', Boolean(on) && (e.dataset.a === on || e.dataset.b === on)));
  }
  function list(box) {
    const rows = S.data.graph.nodes.filter(matches).sort((a, b) => b.tasks - a.tasks);
    box.innerHTML = rows.length ? `<div class="ld-scroll"><table class="ld-table"><thead><tr><th>Agent</th><th>Job</th><th>Kind</th><th>State</th><th class="n">Tasks</th><th class="n">Messages</th><th class="n">Avg latency</th><th>Last seen</th></tr></thead><tbody>${rows.map(n => `<tr data-n="${esc(n.id)}" tabindex="0" class="${S.picked === n.id ? 'on' : ''}"><td><i style="background:${slot(n.group)}"></i>${esc(n.label)}</td><td class="t">${esc((n.jobs || []).map(k => jobBy(k)?.title).filter(Boolean).join(', ') || n.job_title || '')}</td><td>${esc(n.role)}</td><td>${chip(n.state)}</td><td class="n">${n.tasks}</td><td class="n">${n.messages}</td><td class="n">${secs(n.latency)}</td><td>${n.last_seen ? esc(formatDate(n.last_seen)) : '—'}</td></tr>`).join('')}</tbody></table></div>` : empty('No agent matches');
  }
  function tree(box) {                                       // main agent → job → who hands work to whom
    const g = S.data.graph, by = new Map(g.nodes.map(n => [n.id, n])), kids = new Map(), child = new Set();
    g.edges.filter(e => e.from !== 'orchestrator' && !e.from.startsWith('job:') && e.kind !== 'communication').forEach(e => { if (child.has(e.to)) return; child.add(e.to); kids.set(e.from, [...(kids.get(e.from) || []), e.to]); });
    const row = (id, seen) => { const n = by.get(id); if (!n || seen.has(id)) return ''; const next = new Set(seen).add(id), sub = (kids.get(id) || []).map(k => row(k, next)).join('');
      return `<li><button type="button" data-n="${esc(id)}" class="${matches(n) ? '' : 'dim'} ${S.picked === id ? 'on' : ''}"><i style="background:${slot(n.group)}"></i>${esc(n.label)}<small>${esc(n.role)}${n.tasks ? ` · ${n.tasks} tasks` : ''}${n.jobs?.length > 1 ? ` · shared by ${n.jobs.length} jobs` : ''}</small>${chip(n.state)}</button>${sub ? `<ul>${sub}</ul>` : ''}</li>`; };
    const groups = g.by === 'job' ? g.groups.map(x => [x, g.nodes.filter(n => n.jobs.includes(x.key) && !g.edges.some(e => e.to === n.id && !e.from.startsWith('job:') && by.get(e.from)?.jobs.includes(x.key)))]) : [[null, g.nodes.filter(n => !child.has(n.id))]];
    box.innerHTML = g.nodes.length ? `<div class="ld-scroll"><ul class="ld-tree"><li><button type="button" data-n="orchestrator" class="${S.picked === 'orchestrator' ? 'on' : ''}">${icon('layers')}${esc(g.center.label)}<small>${g.by === 'job' ? `${groups.length} job${groups.length === 1 ? '' : 's'}` : esc(S.data.scope.title)}</small></button><ul>${groups.map(([x, own]) => x ? `<li><button type="button" class="ld-branch ${S.picked === `job:${x.key}` ? 'on' : ''}" data-n="${esc(`job:${x.key}`)}"><b>${esc(x.label)}</b><small>${esc(when(x))}</small>${chip(x.state)}</button><ul>${own.slice(0, 60).map(n => row(n.id, new Set())).join('')}${own.length > 60 ? `<li><small>and ${own.length - 60} more</small></li>` : ''}</ul></li>` : own.map(n => row(n.id, new Set())).join('')).join('')}</ul></li></ul></div>` : empty('Nothing is active now');
  }

  // ------------------------------------------------------------- the panel on the right
  function side() {
    const n = nodeBy(S.picked) || S.data.graph.center, hub = n.id === 'orchestrator', scope = S.data.scope, talk = S.data.communications.filter(c => c.from_id === n.id || c.to_id === n.id);
    const kv = (a, b) => `<div class="ld-kv"><span>${a}</span><b>${b}</b></div>`, minutes = S.data.series.points.reduce((t, p) => t + p.tasks, 0) / Math.max(1 / 60, S.data.series.slice_minutes * S.data.series.points.length);
    const flowStep = S.data.flow?.steps.find(s => s.agent_id === n.id);
    let body = '';
    if (n.isJob) {
      const own = S.data.graph.nodes.filter(x => x.jobs?.includes(n.id.slice(4))), shared = own.filter(x => x.jobs.length > 1).length;
      const html = `<header><span class="ld-kpi-i" style="--c:var(--viz-s7)">${icon('stack')}</span><div><strong>${esc(n.label)}</strong><small>${esc({ watcher: 'Watcher', line: 'Waiting line', schedule: 'Scheduled job', continuous: 'Continuous job', after: 'Follow-up job', manual: 'Job on demand', reminder: 'Reminder' }[n.kind] || 'Job')}</small></div>${chip(n.state)}</header>
        <div class="ld-side-body">${kv('State', esc(n.state_text))}${n.next_run ? kv('Next run', esc(due(n.next_run))) : ''}${n.last_run ? kv(n.kind === 'watcher' ? 'Last round' : 'Last run', esc(formatDate(n.last_run))) : ''}${kv('Agents', big(n.agents))}${shared ? kv('Shared with other jobs', big(shared)) : ''}${n.tasks ? kv('Tasks done', big(n.tasks)) : ''}<h4>Agents</h4><div class="ld-nears">${own.slice(0, 8).map(x => `<button type="button" class="ld-near" data-n="${esc(x.id)}"><span style="--c:${slot(x.group)}">${icon('bot')}</span><em>${esc(x.label)}</em>${chip(x.state)}</button>`).join('') || '<p class="ld-note">None drawn.</p>'}</div>${own.length > 8 ? `<p class="ld-note">and ${own.length - 8} more</p>` : ''}${n.run ? `<button type="button" class="ld-wide" data-job="${esc(n.run)}">Open its latest run</button>` : ''}</div>`;
      if ($id('ldSide').dataset.html !== html) { $id('ldSide').innerHTML = html; $id('ldSide').dataset.html = html; }
      return;
    }
    if (S.side === 'overview') {
      const jobId = scope?.job || n.job, near = talk.slice(0, 4).map(c => { const other = c.from_id === n.id ? c.to_id : c.from_id, o = nodeBy(other); return `<button type="button" class="ld-near" data-n="${esc(other)}"><span style="--c:${slot(o?.group)}">${icon(other === 'orchestrator' ? 'layers' : 'bot')}</span><em>${esc(o?.label || c.to)}</em>${icon('swap')}<b>${big(c.messages)}</b></button>`; }).join('');
      body = `${n.note ? `<p class="ld-note">${esc(n.note)}</p>` : ''}${jobId ? kv('Job ID', `<button type="button" class="ld-inline" data-job="${esc(jobId)}">${code(jobId)}</button>`) : hub ? kv('Active jobs', big(S.data.kpis[0].value)) : ''}${kv('Type', esc(hub ? 'Main agent' : n.role))}${kv('Connected agents', big(hub ? S.data.graph.nodes.length : new Set(talk.flatMap(c => [c.from_id, c.to_id])).size - (talk.length ? 1 : 0)))}
        ${kv(hub ? 'Tasks' : 'Tasks done', big(hub ? S.data.graph.nodes.reduce((t, x) => t + x.tasks, n.tasks) : n.tasks))}${hub ? kv('Throughput', `${minutes >= 10 ? Math.round(minutes) : minutes.toFixed(2)} tasks/min`) : kv('Failed tasks', n.failed_tasks)}${kv('Avg latency', secs(hub ? S.data.kpis.find(k => k.key === 'latency').value : n.latency))}
        ${kv('Status', `<i class="ld-dot t-${TONE[n.state] || 'quiet'}"></i>${hub ? scope ? esc(WORD[scope.status] || scope.status) : n.state === 'active' ? 'Running' : 'Watching, no job is running' : esc(WORD[n.state] || n.state)}${flowStep?.seconds ? ` (${secs(flowStep.seconds)})` : ''}`)}<h4>Top Connected Agents</h4><div class="ld-nears">${near || '<p class="ld-note">No messages recorded in this period.</p>'}</div>${hub || n.id.includes(':') ? '' : `<button type="button" class="ld-wide" data-trace="${esc(n.id)}">Open full trace</button>`}`;
    } else if (S.side === 'talk') body = talk.length ? talk.slice(0, 40).map(c => `<div class="ld-line"><b>${esc(c.from)} → ${esc(c.to)}</b><span>${Object.entries(c.kinds).map(([k, v]) => `${v} ${({ control: 'handed over', data: 'memories shared', communication: 'results passed on' })[k]}`).join(' · ')}</span></div>`).join('') : '<p class="ld-note">No messages recorded in this period.</p>';
    else { const d = S.detail?.id === n.id ? S.detail : null, rows = d?.[S.side];
      body = !rows ? '<p class="ld-note">Loading…</p>' : !rows.length ? '<p class="ld-note">Nothing recorded.</p>' : rows.map(r => S.side === 'tasks' ? `<div class="ld-line"><b><i class="ld-dot t-${r.ok ? 'good' : 'bad'}"></i>${esc(r.tool.split('__').slice(1).join(' · ') || r.tool)}</b><span>${esc(formatDate(r.at))}${r.note ? ` · ${esc(r.note)}` : ''}</span></div>` : `<div class="ld-line ${r.level === 'error' || r.level === 'warning' ? 'warn' : ''}"><b>${esc(r.type)}</b><span>${esc(formatDate(r.at))} · ${esc(r.message)}</span></div>`).join(''); }
    const html = `<header><span class="ld-kpi-i" style="--c:${hub ? 'var(--viz-s7)' : slot(n.group)}">${icon(hub ? 'layers' : 'bot')}</span><div><strong>${esc(n.label)}</strong><small>${hub ? 'Orchestration Agent' : `${esc(n.role[0].toUpperCase() + n.role.slice(1))} agent`}</small></div>${hub ? chip(scope ? scope.status : n.state === 'active' ? 'running' : 'watching') : chip(n.state)}</header>
      <nav class="ld-subtabs">${[['overview', 'Overview'], ['talk', 'Communication'], ['tasks', 'Tasks'], ['logs', 'Logs']].map(([k, t]) => `<button type="button" data-side="${k}" class="${S.side === k ? 'on' : ''}">${t}</button>`).join('')}</nav><div class="ld-side-body">${body}</div>`;
    if ($id('ldSide').dataset.html !== html) { $id('ldSide').innerHTML = html; $id('ldSide').dataset.html = html; }
  }
  async function detail() {
    if (!['tasks', 'logs'].includes(S.side)) return;
    const id = S.picked;
    try { const d = await api(`/api/v1/lineage/dashboard/agent/${encodeURIComponent(id)}${S.job ? `?job=${S.job}` : ''}`); if (S.picked === id) { S.detail = { id, ...d }; side(); } } catch { S.detail = { id, tasks: [], logs: [] }; side(); }
  }

  // ------------------------------------------------------------- the row below
  const stepIcon = s => s.state === 'failed' ? 'cross' : s.state === 'completed' ? 'check' : s.state === 'running' ? 'clock' : 'bot';
  function stages() { const by = new Map(); (S.data.flow?.steps || []).forEach(s => by.set(s.stage, [...(by.get(s.stage) || []), s])); return [...by.values()]; }
  function step(s) { return `<button type="button" class="ld-step t-${TONE[s.state] || 'quiet'} ${s.state === 'running' ? 'now' : ''}" data-n="${esc(s.agent_id)}" title="${esc(`${s.name}: ${s.state}, ${s.tools} tasks`)}"><span>${icon(stepIcon(s))}</span><b>${esc(s.name)}</b><small>(${s.seconds == null ? esc(s.state) : secs(s.seconds)})</small></button>`; }
  function flow() {
    const f = S.data.flow, live = f && LIVE.has(f.status);
    $id('ldFlowTitle').textContent = f ? `Job Flow – ${code(f.id)} (${live ? 'Live' : WORD[f.status] || f.status})` : 'Job Flow';
    $id('ldFlow').innerHTML = f ? stages().map(own => `<div class="ld-stage">${own.slice(0, 3).map(step).join('')}${own.length > 3 ? `<button type="button" class="ld-more" data-ld-tab="flow">+${own.length - 3} more</button>` : ''}</div>`).join('<i class="ld-arrow" aria-hidden="true"></i>') : empty('No job with several agents yet');
  }
  const talkTable = rows => `<table class="ld-table"><thead><tr><th>From</th><th>To</th><th class="n">Messages</th><th class="n">Avg latency</th></tr></thead><tbody>${rows.map(c => `<tr data-n="${esc(c.to_id)}" tabindex="0"><td><i style="background:${slot(c.from_group)}"></i>${esc(c.from)}</td><td><i style="background:${slot(c.to_group)}"></i>${esc(c.to)}</td><td class="n">${big(c.messages)}</td><td class="n">${secs(c.latency)}</td></tr>`).join('')}</tbody></table>`;
  function talk() { const rows = S.data.communications.slice(0, 5); $id('ldTalk').innerHTML = rows.length ? talkTable(rows) : empty('No messages between agents in this period'); }
  function series() {
    const p = S.data.series.points, box = $id('ldSeries'), w = 560, h = Math.max(200, Math.min(340, Math.round(w * box.clientHeight / (box.clientWidth || w)))), L = 42, R = 40, T = 12, B = 26;
    if (!p.some(x => x.tasks || x.latency != null)) { box.innerHTML = empty('Nothing measured in this period'); return; }
    const nice = m => { const e = 10 ** Math.floor(Math.log10(m || 1)); return [1, 2, 2.5, 5, 10].map(k => k * e).find(v => v >= m) || m; };
    const tm = nice(Math.max(...p.map(x => x.throughput), .01)), lm = nice(Math.max(...p.map(x => x.latency || 0), .5)), X = i => L + i * (w - L - R) / (p.length - 1), Y = (v, m) => T + (1 - v / m) * (h - T - B);
    const area = p.map((x, i) => `${X(i).toFixed(1)} ${Y(x.throughput, tm).toFixed(1)}`), short = v => v >= 1000 ? big(v) : +v.toPrecision(2);
    const parts = []; let run = []; p.forEach((x, i) => { if (x.latency == null) { if (run.length) parts.push(run); run = []; } else run.push([X(i), Y(x.latency, lm)]); }); if (run.length) parts.push(run);
    const span = new Date(p[p.length - 1].at) - new Date(p[0].at), day = span > 36 * 3600e3, tick = t => new Date(t).toLocaleString('en', day ? { day: 'numeric', month: 'short' } : { hour: '2-digit', minute: '2-digit', hour12: false });
    box.innerHTML = `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Tasks per minute and average answer time over the period"><defs><linearGradient id="ldFill" x1="0" x2="0" y1="0" y2="1"><stop stop-color="var(--viz-s7)" stop-opacity=".34"/><stop offset="1" stop-color="var(--viz-s7)" stop-opacity=".03"/></linearGradient></defs>
      ${[0, .25, .5, .75, 1].map(k => `<line class="grid" x1="${L}" x2="${w - R}" y1="${Y(k, 1)}" y2="${Y(k, 1)}"/><text x="${L - 6}" y="${Y(k, 1) + 3.5}" text-anchor="end">${short(tm * k)}</text><text x="${w - R + 6}" y="${Y(k, 1) + 3.5}">${(lm * k).toFixed(lm < 2 ? 2 : 1)}s</text>`).join('')}
      ${p.map((x, i) => i % 4 ? '' : `<text x="${X(i)}" y="${h - 7}" text-anchor="middle">${esc(tick(x.at))}</text>`).join('')}
      <path fill="url(#ldFill)" d="M${L} ${Y(0, 1)}L${area.join('L')}L${w - R} ${Y(0, 1)}Z"/><path class="ln t" d="M${area.join('L')}"/>${parts.map(r => `<path class="ln l" d="M${r.map(q => q.map(v => v.toFixed(1)).join(' ')).join('L')}"/>`).join('')}
      ${p.map((x, i) => `${x.tasks ? `<circle class="t" cx="${X(i)}" cy="${Y(x.throughput, tm)}" r="2.6"/>` : ''}${x.latency == null ? '' : `<circle class="l" cx="${X(i)}" cy="${Y(x.latency, lm)}" r="2.6"/>`}<rect class="hit" x="${X(i) - 11}" y="${T}" width="22" height="${h - T - B}" data-tip="${esc(`${formatDate(x.at)}\n${x.tasks} tasks (${short(x.throughput)} per minute)\n${x.latency == null ? 'no model answers' : `${x.latency}s average answer`}`)}"/>`).join('')}</svg>`;
  }

  // ------------------------------------------------------------- the other tabs
  function page() {
    const box = $id('ldPage'), f = S.data.flow;
    if (S.tab === 'flow') box.innerHTML = `<h3>Task Flow${f ? ` – ${code(f.id)} ${chip(f.status)}` : ''}</h3>${f ? `<p class="ld-note">${esc(f.title)}</p><div class="ld-flow wide">${stages().map(own => `<div class="ld-stage">${own.map(step).join('')}</div>`).join('<i class="ld-arrow" aria-hidden="true"></i>')}</div>` : empty('Choose a job')}`;
    if (S.tab === 'talk') { const rows = S.data.communications.filter(c => !S.find || `${c.from} ${c.to}`.toLowerCase().includes(S.find)); box.innerHTML = `<h3>Communication, ${esc(period())}</h3><p class="ld-note">Work handed over, memories shared and results passed on. Latency is the average answer time of the receiving agent.</p>${rows.length ? talkTable(rows) : empty('No messages between agents')}`; }
    if (S.tab === 'gantt') { const own = (f?.steps || []).filter(s => s.start);
      if (!own.length) box.innerHTML = `<h3>Gantt</h3>${empty('No agent of this job has started')}`;
      else { const a = Math.min(...own.map(s => +new Date(s.start))), z = Math.max(...own.map(s => +new Date(s.end || S.data.now)), a + 1000), at = t => (+new Date(t) - a) / (z - a) * 100;
        box.innerHTML = `<h3>Gantt – ${code(f.id)} ${chip(f.status)}</h3><p class="ld-note">${esc(f.title)}</p><div class="ld-gantt"><div class="head"><span></span><div>${[0, .25, .5, .75, 1].map(k => `<i style="left:${k * 100}%">${secs((z - a) / 1000 * k)}</i>`).join('')}</div></div>${own.map(s => `<div><button type="button" class="ld-inline" data-n="${esc(s.agent_id)}">${esc(s.name)}</button><div><b class="t-${TONE[s.state] || 'quiet'}" style="left:${at(s.start)}%;width:max(4px,${at(s.end || S.data.now) - at(s.start)}%)" data-tip="${esc(`${s.name}: ${s.state}\nstarted ${formatTime(s.start)}, took ${secs(s.seconds)}\n${s.tools} tasks${s.after.length ? `\nafter ${s.after.join(', ')}` : ''}`)}"><span>${secs(s.seconds)}</span></b></div></div>`).join('')}</div>`; } }
    if (S.tab === 'runs') { const one = S.data.jobs.find(j => j.id === S.job), rows = S.data.jobs.filter(j => (!S.find || `${j.title} ${code(j.id)}`.toLowerCase().includes(S.find)) && (!one?.schedule_id || j.schedule_id === one.schedule_id)).sort((a, b) => b.created_at.localeCompare(a.created_at));
      box.innerHTML = `<h3>Run History${one?.schedule_id ? ' of this scheduled job' : ''}</h3><table class="ld-table"><thead><tr><th>Run</th><th>Job</th><th>Result</th><th class="n">Agents</th><th class="n">Tasks</th><th class="n">Took</th><th>Started</th></tr></thead><tbody>${rows.map(j => `<tr data-job="${esc(j.id)}" tabindex="0"><td><b>${code(j.id)}</b></td><td class="t">${esc(j.title)}</td><td>${chip(j.status)}</td><td class="n">${j.agents}</td><td class="n">${j.tasks}</td><td class="n">${j.started_at && j.finished_at ? secs((new Date(j.finished_at) - new Date(j.started_at)) / 1000) : '—'}</td><td>${esc(formatDate(j.started_at || j.created_at))}</td></tr>`).join('')}</tbody></table>`; }
  }

  // ------------------------------------------------------------- drawing and loading
  function draw() {
    if (!S.data) return;
    root.querySelectorAll('[data-ld-tab][role="tab"]').forEach(b => { b.classList.toggle('on', b.dataset.ldTab === S.tab); b.setAttribute('aria-selected', String(b.dataset.ldTab === S.tab)); });
    root.querySelectorAll('[data-ld-view]').forEach(b => b.classList.toggle('on', b.dataset.ldView === S.view));
    $id('ldMain').hidden = S.tab !== 'graph'; classic.hidden = S.tab !== 'lineage'; $id('ldPage').hidden = S.tab === 'graph' || S.tab === 'lineage';
    $id('ldFilter').classList.toggle('on', Boolean(S.status) || S.show === 'all');
    kpis();
    if (S.tab === 'graph') { jobs(); graph(); side(); flow(); talk(); series(); } else if (S.tab !== 'lineage') page();
  }
  async function load(force) {
    if (S.busy) { S.again = S.again || force; return; }
    S.busy = true;
    try { S.data = await api(`/api/v1/lineage/dashboard?hours=${S.hours}&show=${S.show}${S.job ? `&job=${S.job}` : ''}`); S.at = Date.now(); if (!nodeBy(S.picked)) S.picked = 'orchestrator'; draw(); if (!S.detail) detail(); }
    catch (e) { if (S.job && /not found/i.test(e.message)) { S.job = null; S.again = true; } else if (!S.data) $id('ldKpis').innerHTML = empty('The dashboard could not be loaded', esc(e.message)); }
    finally { S.busy = false; if (S.again) { S.again = false; load(true); } }
  }
  const old = window.AgentoodleLineage;
  function choose(id, tab) {
    S.job = id && id !== 'all' ? id : null; S.picked = 'orchestrator'; S.detail = null; S.sig = ''; S.zoom = { x: 0, y: 0, k: 1 };
    if (tab) S.tab = tab;
    old?.selectJob(S.job || 'all'); load(true);
  }
  function pickNode(id) { if (id.includes(':') && !id.startsWith('job:') && S.side === 'tasks') S.side = 'logs'; S.picked = id; S.detail = null; if (S.tab !== 'graph') S.tab = 'graph'; draw(); detail(); }
  function zoom(k, x = W / 2, y = H / 2) { const z = S.zoom; if (!k) Object.assign(z, { x: 0, y: 0, k: 1 }); else { const n = Math.max(.5, Math.min(5, z.k * k)); z.x = x - (x - z.x) * n / z.k; z.y = y - (y - z.y) * n / z.k; z.k = n; } $id('ldStage')?.setAttribute('transform', `translate(${z.x} ${z.y}) scale(${z.k})`); if (S.view === 'graph') graph(); }

  // ------------------------------------------------------------- hands on it
  let moved = false;
  root.addEventListener('click', e => {
    const at = s => e.target.closest(s);
    if (!at('.ld-pop-wrap')) { $id('ldPop').hidden = true; $id('ldFilter').setAttribute('aria-expanded', 'false'); }
    if (moved) { moved = false; return; }
    let b;
    if ((b = at('[data-ld-tab]'))) { S.tab = b.dataset.ldTab; draw(); if (S.tab === 'lineage') old?.refresh(true); }
    else if ((b = at('[data-ld-view]'))) { S.view = b.dataset.ldView; draw(); }
    else if ((b = at('[data-side]'))) { S.side = b.dataset.side; side(); detail(); }
    else if ((b = at('[data-trace]'))) old?.openAgent(b.dataset.trace);
    else if ((b = at('[data-z]'))) zoom(Number(b.dataset.z));
    else if (at('#ldFilter')) { const p = $id('ldPop'); p.hidden = !p.hidden; $id('ldFilter').setAttribute('aria-expanded', String(!p.hidden)); }
    else if (at('#ldFull')) { if (document.fullscreenElement) document.exitFullscreen(); else root.requestFullscreen?.(); }
    else if (at('#ldAllJobs')) { S.allJobs = !S.allJobs; jobs(); }
    else if ((b = at('[data-work]'))) { const w = jobBy(b.dataset.work); if (S.job && S.job === w.run) choose(null, 'graph'); else if (!S.job && S.data.graph.groups.some(x => x.key === w.id)) pickNode(S.picked === `job:${w.id}` ? 'orchestrator' : `job:${w.id}`); else if (w.run) choose(w.run, 'graph'); else { S.job = null; S.picked = `job:${w.id}`; load(true); } }
    else if ((b = at('[data-job]'))) choose(b.dataset.job === S.job && b.classList.contains('ld-job') ? null : b.dataset.job, 'graph');
    else if ((b = at('[data-n]')) && b.dataset.n) pickNode(b.dataset.n);
  });
  root.addEventListener('keydown', e => { if (e.key === 'Enter' && e.target.matches('g[data-n],tr[data-n],tr[data-job]')) e.target.dispatchEvent(new MouseEvent('click', { bubbles: true })); });
  root.addEventListener('change', e => {
    if (e.target.id === 'ldPick') choose(e.target.value);
    if (e.target.id === 'ldHours') { S.hours = Number(e.target.value); localStorage.setItem(LS + 'hours', S.hours); S.sig = ''; load(true); }
    if (e.target.id === 'ldStatus') { S.status = e.target.value; draw(); }
    if (e.target.id === 'ldShow') { S.show = e.target.value; localStorage.setItem(LS + 'show', S.show); S.sig = ''; load(true); }
    if (e.target.id === 'ldLayout') { S.layout = e.target.value; localStorage.setItem(LS + 'layout', S.layout); draw(); }
  });
  $id('ldFind').addEventListener('input', e => { S.find = e.target.value.trim().toLowerCase(); draw(); });
  const tip = $id('ldTip');
  root.addEventListener('pointermove', e => {
    const t = e.target.closest('[data-tip]'), g = e.target.closest('g[data-n]');
    const text = t ? t.dataset.tip : g && g.dataset.n !== 'orchestrator' ? (n => n && `${n.label}\n${n.isJob ? when(n) : `${n.role}, ${WORD[n.state] || n.state}`}${n.note ? `\n${n.note}` : ''}\n${n.isJob ? `${n.agents} agent${n.agents === 1 ? '' : 's'}` : n.tasks || n.messages ? `${n.tasks} tasks, ${n.messages} messages, ${secs(n.latency)} average answer` : ''}`.trim())(nodeBy(g.dataset.n)) : '';
    tip.hidden = !text; if (text) { tip.textContent = text; const r = root.getBoundingClientRect(); tip.style.left = `${Math.min(e.clientX - r.left + 14, r.width - tip.offsetWidth - 8)}px`; tip.style.top = `${e.clientY - r.top + 14}px`; }
    if (!drag) glow(g && g.dataset.n !== 'orchestrator' ? g.dataset.n : null);
  });
  root.addEventListener('pointerleave', () => { tip.hidden = true; });
  let drag = null; const canvas = $id('ldCanvas');
  canvas.addEventListener('pointerdown', e => { if (S.view === 'graph' && e.button === 0) { drag = { x: e.clientX, y: e.clientY, zx: S.zoom.x, zy: S.zoom.y }; moved = false; } });
  window.addEventListener('pointermove', e => { if (!drag) return; const k = W / canvas.clientWidth, dx = e.clientX - drag.x, dy = e.clientY - drag.y; if (Math.hypot(dx, dy) > 4) moved = true; if (moved) { S.zoom.x = drag.zx + dx * k; S.zoom.y = drag.zy + dy * k; $id('ldStage')?.setAttribute('transform', `translate(${S.zoom.x} ${S.zoom.y}) scale(${S.zoom.k})`); } });
  window.addEventListener('pointerup', () => { drag = null; setTimeout(() => { moved = false; }, 0); });
  canvas.addEventListener('wheel', e => { if (S.view !== 'graph' || !(e.ctrlKey || e.metaKey)) return; e.preventDefault(); const r = canvas.getBoundingClientRect(); zoom(e.deltaY < 0 ? 1.12 : .89, (e.clientX - r.left) / r.width * W, (e.clientY - r.top) / r.height * H); }, { passive: false });
  $id('ldHours').value = String(S.hours); $id('ldLayout').value = S.layout; $id('ldShow').value = S.show;

  const seen = () => !document.hidden && !$id('lineageSection').hidden;
  setInterval(() => { if (seen() && Date.now() - S.at > (S.data?.running ? 3000 : 15000)) load(); }, 1500);
  window.AgentoodleLineage = { ...old, refresh: force => Promise.all([load(force), S.tab === 'lineage' ? old?.refresh(force) : null]), selectJob: id => choose(id, 'graph') };
  if (seen()) load(true);
})();
