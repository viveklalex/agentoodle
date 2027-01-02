// ---------------------------------------------------------------------------
// Lineage — mission control for jobs.
//   Agentoodle → job (schedule) → its agent → helpers → their helpers
//   → MCP servers / built-in tools / shared work memory
// Rich agent cards over animated edges, a pinned inspector, live metrics and an
// activity console (this page replaces the old Live monitor).
// Depends on app.js helpers: api, escapeHtml, navigate, formatDate, formatTime.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(named(v));
  const FINAL = new Set(['completed', 'failed', 'cancelled']);
  const AGENT_TYPES = new Set(['leader', 'assistant', 'sub_assistant']);
  const SIZE = {
    orchestrator: [230, 92], job: [270, 116], leader: [176, 172], assistant: [164, 164],
    sub_assistant: [164, 164], server: [230, 96], memory: [230, 84],
  };
  const GAP_X = 56;
  const GAP_Y = 34;
  const KIND_LABEL = { leader: 'Agent', assistant: 'Helper', sub_assistant: 'Helper of a helper', orchestrator: 'Main agent', job: 'Job', server: 'MCP server', memory: 'Shared memory' };

  const state = {
    jobs: [], orchestrator: null, live: null, selected: 'all', graph: null, model: null, signature: '',
    view: { x: 0, y: 0, k: 1 }, drag: null, pinned: null, hover: null, busy: false, lastJobsLoad: 0,
    consoleFilter: 'all', timer: null,
  };

  // ------------------------------- helpers ---------------------------------
  const short = name => String(name || '').split('__').pop();
  const serverOf = name => { const n = String(name); if (n.startsWith('mcp__')) return n.split('__')[1]; if (n.startsWith('int__')) return n.slice(5, n.lastIndexOf('__')); if (n.startsWith('custom__')) return 'custom'; if (['web', 'web_search', 'web_fetch', 'web_crawl', 'web_collect', 'wikipedia_search'].includes(n)) return 'web-search'; return 'built-in'; };
  const serverKind = server => (server === 'built-in' ? 'Tool gateway' : server === 'web-search' ? 'Web search' : server === 'custom' ? 'Custom tools' : /^[a-z]+_\d{3}$/.test(server) ? 'Integration memory' : 'MCP server');
  const compact = n => (n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k` : String(n || 0));
  const chip = status => `<span class="status-chip s-${esc(String(status || 'idle').replace(/[^a-z_]/gi, ''))}">${esc(String(status || 'idle').replace(/_/g, ' '))}</span>`;
  const when = value => (value ? formatDate(value) : '—');
  function duration(start, end) {
    if (!start) return '—';
    const seconds = Math.max(0, ((end ? new Date(end) : new Date()) - new Date(start)) / 1000);
    return seconds < 90 ? `${Math.round(seconds)}s` : `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
  }
  function scheduleText(schedule) {
    if (!schedule) return '';
    const next = schedule.next_run_at && schedule.enabled !== false ? ` · next ${formatDate(schedule.next_run_at)}` : '';
    return `${schedule.description || schedule.cron}${schedule.timezone ? ` (${schedule.timezone})` : ''}${schedule.enabled === false ? ' · paused' : ''}${next}`;
  }

  // ------------------------------- data ------------------------------------
  async function loadJobs(force) {
    if (!force && Date.now() - state.lastJobsLoad < 4000) return;
    const [jobs, live] = await Promise.all([api('/api/v1/lineage/jobs?limit=200'), api('/api/v1/ops/live').catch(() => null)]);
    state.jobs = jobs.jobs || [];
    state.orchestrator = jobs.orchestrator;
    state.live = live;
    state.lastJobsLoad = Date.now();
    renderJobList();
  }

  function buildModel() {
    if (state.selected === 'all') {
      const nodes = [{ id: 'orchestrator', type: 'orchestrator', label: state.orchestrator?.name || 'Agentoodle', status: 'active', parent: null }];
      const edges = [];
      state.jobs.slice(0, 60).forEach(job => {
        nodes.push({ id: `job:${job.id}`, type: 'job', label: job.title, status: job.status, parent: 'orchestrator', job });
        edges.push({ from: 'orchestrator', to: `job:${job.id}`, kind: 'assigns', active: ['running', 'queued'].includes(job.status) });
      });
      return { nodes, edges, overview: true };
    }
    const graph = state.graph;
    if (!graph) return null;
    const nodes = [];
    const edges = [];
    graph.nodes.forEach(node => {
      if (node.type === 'tool') return;
      if (node.type === 'job') nodes.push({ ...node, job: graph.job });
      else nodes.push({ ...node });
    });
    graph.edges.filter(edge => edge.kind !== 'uses_tool').forEach(edge => edges.push(edge));
    // Resource column: one node per MCP server (and built-in tools), linked from every agent that uses it.
    const servers = new Map();
    graph.nodes.filter(node => AGENT_TYPES.has(node.type)).forEach(agent => {
      const tools = new Set([...(agent.tools_requested || []), ...(agent.tools_granted || []), ...(agent.tools_used || []).map(t => t.name)]);
      tools.forEach(name => {
        const server = serverOf(name);
        if (!servers.has(server)) servers.set(server, { id: `server:${server}`, type: 'server', label: server === 'built-in' ? 'Built-in tools' : server === 'custom' ? 'Custom tools' : server, server, tools: new Map(), agents: new Set(), status: 'idle' });
        const entry = servers.get(server);
        entry.agents.add(agent.label);
        const used = (agent.tools_used || []).find(t => t.name === name);
        const tool = entry.tools.get(name) || { name, calls: 0, failed: 0, running: false, agents: new Set() };
        tool.calls += used?.calls || 0;
        tool.failed += used?.failed || 0;
        tool.running = tool.running || Boolean(used?.running);
        tool.agents.add(agent.label);
        entry.tools.set(name, tool);
        if (tool.running) entry.status = 'running';
        else if (tool.calls && entry.status !== 'running') entry.status = 'used';
        const edgeId = `${agent.id}->server:${server}`;
        if (!edges.some(edge => edge.id === edgeId)) edges.push({ id: edgeId, from: agent.id, to: `server:${server}`, kind: 'uses_tool', active: false });
        if (used?.running) edges.find(edge => edge.id === edgeId).active = true;
      });
    });
    servers.forEach(server => nodes.push({ ...server, parent: null, resource: true }));
    const wroteMemory = graph.nodes.filter(node => AGENT_TYPES.has(node.type) && node.status === 'completed');
    nodes.push({ id: 'memory:shared', type: 'memory', label: 'Shared work memory', status: graph.totals?.shared_work_nodes ? 'used' : 'idle', resource: true, count: graph.totals?.shared_work_nodes || 0, writers: wroteMemory.map(n => n.label) });
    wroteMemory.forEach(agent => edges.push({ id: `${agent.id}->memory`, from: agent.id, to: 'memory:shared', kind: 'memory', active: false }));
    return { nodes, edges, overview: false };
  }

  // ------------------------------- layout ----------------------------------
  function layout(model) {
    const pos = new Map();
    const columnOf = node => {
      if (node.type === 'orchestrator') return 0;
      if (node.type === 'job') return 1;
      if (node.resource) return -1;
      return 1 + Math.min(node.depth || 1, 3);
    };
    const children = new Map();
    model.nodes.forEach(node => {
      if (!node.parent || node.resource) return;
      if (!children.has(node.parent)) children.set(node.parent, []);
      children.get(node.parent).push(node);
    });
    const maxCol = Math.max(1, ...model.nodes.filter(n => !n.resource).map(columnOf));
    const xOf = col => 24 + col * (270 + GAP_X);
    let cursor = 24;
    // Large teams (many leaf assistants under one parent) are packed into a grid instead of one tall column.
    const GRID_MIN = 6;
    let gridExtent = 0;
    const visit = node => {
      const [w, h] = SIZE[node.type] || SIZE.assistant;
      const kids = children.get(node.id) || [];
      const leafTeam = kids.length >= GRID_MIN && kids.every(kid => !(children.get(kid.id) || []).length);
      if (leafTeam) {
        const [kw, kh] = SIZE[kids[0].type] || SIZE.assistant;
        const cols = Math.min(kw < 200 ? 7 : 5, Math.ceil(Math.sqrt(kids.length * 1.4)));
        const STEP_X = kw + 48;
        gridExtent = Math.max(gridExtent, (cols - 1) * STEP_X + kw - 270);
        const top = cursor;
        kids.forEach((kid, i) => {
          pos.set(kid.id, { x: xOf(columnOf(kid)) + (i % cols) * STEP_X, y: top + Math.floor(i / cols) * (kh + GAP_Y), w: kw, h: kh });
        });
        const rows = Math.ceil(kids.length / cols);
        cursor = top + rows * (kh + GAP_Y) + GAP_Y;
        pos.set(node.id, { x: xOf(columnOf(node)), y: top + (rows * (kh + GAP_Y) - GAP_Y) / 2 - h / 2, w, h });
        return;
      }
      kids.forEach(visit);
      const placed = kids.map(kid => pos.get(kid.id)).filter(Boolean);
      let y;
      if (placed.length) y = (placed[0].y + placed[placed.length - 1].y + placed[placed.length - 1].h) / 2 - h / 2;
      else { y = cursor; cursor += h + GAP_Y; }
      pos.set(node.id, { x: xOf(columnOf(node)), y, w, h });
    };
    model.nodes.filter(node => !node.parent && !node.resource).forEach(visit);
    const resources = model.nodes.filter(node => node.resource);
    const resourceHeight = resources.reduce((sum, node) => sum + (SIZE[node.type] || SIZE.server)[1] + GAP_Y, 0);
    let ry = Math.max(24, (cursor - resourceHeight) / 2);
    resources.forEach(node => {
      const [w, h] = SIZE[node.type] || SIZE.server;
      pos.set(node.id, { x: xOf(maxCol + 1) + Math.max(0, gridExtent), y: ry, w, h });
      ry += h + GAP_Y;
    });
    const width = Math.max(...Array.from(pos.values()).map(p => p.x + p.w), 600) + 24;
    const height = Math.max(cursor, ry, 260) + 12;
    return { pos, width, height };
  }

  // ------------------------------- cards -----------------------------------
  function cardHtml(node) {
    if (node.type === 'orchestrator') {
      const m = state.live?.metrics || {};
      return `<div class="ln-top"><span class="ln-kind">Main agent</span>${chip('active')}</div>
        <strong class="ln-name">${esc(node.label)}</strong>
        <div class="ln-meta"><span title="Jobs">◈ ${state.jobs.length} jobs</span><span title="Agents">♙ ${m.total_agents ?? '—'} agents</span><span title="Running">▶ ${m.running_tasks ?? 0} running</span></div>`;
    }
    if (node.type === 'job') {
      const job = node.job || {};
      return `<div class="ln-top"><span class="ln-kind">Job</span>${chip(job.status || node.status)}</div>
        <strong class="ln-name" title="${esc(job.prompt || node.label)}">${esc(node.label)}</strong>
        <div class="ln-activity">${job.schedule ? `⏱ ${esc(scheduleText(job.schedule))}` : `Started ${esc(job.started_at ? formatTime(job.started_at) : 'not yet')} · ${esc(duration(job.started_at, job.finished_at))}`}</div>
        <div class="ln-meta"><span>♙ ${job.agent_count ?? '—'} agent${job.agent_count === 1 ? '' : 's'}</span>${job.leader ? `<span>★ ${esc(job.leader)}</span>` : ''}</div>`;
    }
    if (node.type === 'server') {
      const tools = Array.from(node.tools.values());
      const calls = tools.reduce((sum, tool) => sum + tool.calls, 0);
      return `<div class="ln-top"><span class="ln-kind">${serverKind(node.server)}</span>${chip(node.status)}</div>
        <strong class="ln-name">${esc(node.label)}</strong>
        <div class="ln-meta"><span>⚙ ${tools.length} tools</span><span>↻ ${calls} calls</span><span>♙ ${node.agents.size}</span></div>`;
    }
    if (node.type === 'memory') {
      return `<div class="ln-top"><span class="ln-kind">Knowledge graph</span>${chip(node.status)}</div>
        <strong class="ln-name">${esc(node.label)}</strong>
        <div class="ln-meta"><span>◈ ${node.count} nodes from this job</span></div>`;
    }
    const tools = new Set([...(node.tools_requested || []), ...(node.tools_granted || [])]);
    const calls = (node.tools_used || []).reduce((sum, tool) => sum + tool.calls, 0);
    const mem = Object.values(node.memory || {}).reduce((a, b) => a + b, 0);
    const servers = (node.mcp_servers || []).map(name => `<span class="ln-badge">${esc(name)}</span>`).join('');
    if (AGENT_TYPES.has(node.type)) {
      const words = String(node.label || '?').replace(/[^A-Za-z0-9 ]/g, ' ').split(/\s+/).filter(Boolean);
      const ini = (words.length > 1 ? words[0][0] + words[1][0] : (words[0] || '?').slice(0, 2)).toUpperCase();
      const why = ['waiting', 'awaiting_human', 'retrying', 'blocked', 'skipped', 'timed_out', 'cancelled', 'failed'].includes(node.status) && node.state_reason;
      return `<div class="lc-orb" title="${esc(why || node.activity || node.description || '')}">
          <span class="lc-ring"></span>${AgentoodleFace.known(node.agent_id, node.label) ? AgentoodleFace.html({ key: node.agent_id, name: node.label }) : `<span class="lc-ini">${esc(ini)}</span>`}
          ${node.type === 'leader' ? '<span class="lc-crown" title="Leads this job">★</span>' : ''}
          ${tools.size ? `<span class="lc-badge" title="${tools.size} tools · ${calls} calls">⚙${tools.size}</span>` : ''}
          ${node.tools_pending?.length ? `<span class="lc-badge warn" title="Awaiting tool approval">🛡</span>` : ''}
        </div>
        <strong class="ln-name lc-name" title="${esc(node.label)}">${esc(node.label)}</strong>
        <span class="lc-sub">${chip(node.status)}${node.tokens ? ` <small>⚡${compact(node.tokens)}</small>` : ''}</span>`;
    }
    return `<div class="ln-top"><span class="ln-kind">${esc(KIND_LABEL[node.type])} · ${esc(node.role || '')}</span>${chip(node.status)}</div>
      <strong class="ln-name">${esc(node.label)}</strong>
      <div class="ln-activity" title="${esc(node.state_reason || node.activity || '')}">${esc((['waiting', 'awaiting_human', 'retrying', 'blocked', 'skipped', 'timed_out', 'cancelled', 'failed'].includes(node.status) && node.state_reason) || node.activity || node.description || 'Waiting to start')}</div>
      <div class="ln-meta"><span title="Tools">⚙ ${tools.size}${calls ? ` · ${calls}×` : ''}</span><span title="Memory nodes">🧠 ${mem}</span><span title="Tokens">⚡ ${compact(node.tokens)}</span><span title="Lifecycle">↻ ${esc(node.lifecycle || '')}</span>${node.tools_pending?.length ? `<span class="warn">🛡 ${node.tools_pending.length}</span>` : ''}</div>
      ${servers ? `<div class="ln-badges">${servers}</div>` : ''}`;
  }

  function nodeClass(node) {
    const status = String(node.status || 'idle').replace(/[^a-z_]/gi, '');
    return `ln-node ${AGENT_TYPES.has(node.type) ? 'ln-circle' : ''} t-${node.type} s-${status} ${node.status === 'running' ? 'running' : ''} ${state.pinned === node.id ? 'pinned' : ''}`;
  }

  // Edges are routed through the empty gutters between columns and rows (never through a card),
  // with rounded corners; parallel sibling edges are offset so they do not sit on top of each other.
  const CIRCLE_R = 50;
  function anchor(p, side) {
    if (p.circle) {
      const cx = p.x + p.w / 2, cy = p.y + 6 + CIRCLE_R;
      return { right: [cx + CIRCLE_R, cy], left: [cx - CIRCLE_R, cy], top: [cx, p.y + 6], bottom: [cx, p.y + p.h] }[side];
    }
    return { right: [p.x + p.w, p.y + p.h / 2], left: [p.x, p.y + p.h / 2], top: [p.x + p.w / 2, p.y], bottom: [p.x + p.w / 2, p.y + p.h] }[side];
  }
  function rounded(points, r = 12) {
    const pts = points.filter((pt, i) => i === 0 || pt[0] !== points[i - 1][0] || pt[1] !== points[i - 1][1]);
    let d = `M ${pts[0][0]} ${pts[0][1]}`;
    for (let i = 1; i < pts.length - 1; i++) {
      const [x0, y0] = pts[i - 1], [x1, y1] = pts[i], [x2, y2] = pts[i + 1];
      const r1 = Math.min(r, Math.hypot(x1 - x0, y1 - y0) / 2), r2 = Math.min(r, Math.hypot(x2 - x1, y2 - y1) / 2);
      const ax = x1 - Math.sign(x1 - x0) * r1, ay = y1 - Math.sign(y1 - y0) * r1;
      const bx = x1 + Math.sign(x2 - x1) * r2, by = y1 + Math.sign(y2 - y1) * r2;
      d += ` L ${ax} ${ay} Q ${x1} ${y1} ${bx} ${by}`;
    }
    const last = pts[pts.length - 1];
    return `${d} L ${last[0]} ${last[1]}`;
  }
  function edgePath(edge, pos, lane = 0) {
    const a = pos.get(edge.from), b = pos.get(edge.to);
    if (!a || !b) return '';
    const off = (lane % 5) * 5 - 10;
    if (b.x >= a.x + a.w - 1) {
      const [x1, y1] = anchor(a, 'right'), [x2, y2] = anchor(b, 'left');
      const between = Array.from(pos.values()).some(p => p !== a && p !== b && p.x < b.x - 4 && p.x + p.w > a.x + a.w + 4);
      if (!between) {
        const xm = (a.x + a.w + b.x) / 2;
        return rounded([[x1, y1], [xm, y1], [xm, y2], [x2, y2]]);
      }
      const xS = a.x + a.w + 22, xT = b.x - 22;
      // Cross the region through a row gutter: next to the target for its team, next to the source for resources.
      const laneY = (b.resource ? a.y + a.h + GAP_Y / 2 : b.y - GAP_Y / 2) + (b.resource ? off * 0.4 : 0);
      return rounded([[x1, y1], [xS, y1], [xS, laneY], [xT, laneY], [xT, y2], [x2, y2]]);
    }
    // Sibling / backward dependency (hand-off, optional, condition): leave below, travel in gutters, enter from above.
    const [x1, y1] = anchor(a, 'bottom'), [x2, y2] = anchor(b, 'top');
    const laneA = a.y + a.h + GAP_Y / 2 + off * 0.5, laneB = b.y - GAP_Y / 2 - off * 0.5;
    const xG = b.x - 22 + off * 0.6;
    if (Math.abs(a.x - b.x) < 2 && b.y > a.y) return rounded([[x1, y1], [x1, laneA], [xG, laneA], [xG, laneB], [x2, laneB], [x2, y2]]);
    return rounded([[x1, y1], [x1, laneA], [xG, laneA], [xG, laneB], [x2, laneB], [x2, y2]]);
  }

  // ------------------------------- render ----------------------------------
  function render() {
    const canvas = byId('lineageCanvas');
    const model = buildModel();
    state.model = model;
    if (!model) { canvas.innerHTML = '<p class="empty-note pad">Loading job…</p>'; return; }
    if (model.overview && !state.jobs.length) {
      canvas.innerHTML = '<div class="lineage-empty"><strong>No jobs yet</strong><p>Ask for something in Chat. Each request becomes a job with a leader, assistants, tools and MCP servers — they appear here live.</p></div>';
      renderInspector();
      return;
    }
    const signature = `${state.selected}|${model.nodes.map(n => n.id).join(',')}|${model.edges.map(e => `${e.from}>${e.to}`).join(',')}`;
    const { pos, width, height } = layout(model);
    model.nodes.forEach(node => { const p = pos.get(node.id); if (p) { p.circle = AGENT_TYPES.has(node.type); p.resource = Boolean(node.resource); } });
    if (signature === state.signature && canvas.querySelector('.ln-stage')) {
      // Same structure: patch in place so hovering and clicking are never interrupted.
      model.nodes.forEach(node => {
        const el = canvas.querySelector(`[data-node="${CSS.escape(node.id)}"]`);
        if (!el) return;
        el.className = nodeClass(node);
        const html = cardHtml(node);
        if (el.dataset.html !== html) { el.innerHTML = html; el.dataset.html = html; }
      });
      model.edges.forEach(edge => {
        const el = canvas.querySelector(`[data-edge="${CSS.escape(`${edge.from}>${edge.to}`)}"]`);
        if (el) el.setAttribute('class', `ln-edge k-${edge.kind} ${edge.active ? 'active' : ''}`);
      });
      renderInspector();
      return;
    }
    state.signature = signature;
    const laneOf = {};
    const edges = model.edges.map(edge => {
      const key = ['handoff', 'optional', 'condition'].includes(edge.kind) ? edge.to : `${edge.kind}:${edge.from}`;
      const lane = laneOf[key] = (laneOf[key] ?? -1) + 1;
      return `<path data-edge="${esc(`${edge.from}>${edge.to}`)}" class="ln-edge k-${esc(edge.kind)} ${edge.active ? 'active' : ''}" d="${edgePath(edge, pos, lane)}" marker-end="url(#lnArrow)"/>`;
    }).join('');
    const group = model.overview ? '' : (() => {
      const members = model.nodes.filter(node => AGENT_TYPES.has(node.type)).map(node => pos.get(node.id)).filter(Boolean);
      if (!members.length) return '';
      const x = Math.min(...members.map(p => p.x)) - 14, y = Math.min(...members.map(p => p.y)) - 30;
      const x2 = Math.max(...members.map(p => p.x + p.w)) + 14, y2 = Math.max(...members.map(p => p.y + p.h)) + 14;
      return `<div class="ln-group" style="left:${x}px;top:${y}px;width:${x2 - x}px;height:${y2 - y}px"><span>Agent group · ${esc(state.graph?.job?.title || '')}</span></div>`;
    })();
    const cards = model.nodes.map(node => {
      const p = pos.get(node.id);
      if (!p) return '';
      const html = cardHtml(node);
      return `<div class="${nodeClass(node)}" data-node="${esc(node.id)}" tabindex="0" role="button" style="left:${p.x}px;top:${p.y}px;width:${p.w}px;min-height:${p.h}px" data-html="${esc(html)}">${html}</div>`;
    }).join('');
    canvas.innerHTML = `<div class="ln-stage" style="width:${width}px;height:${height}px;transform:translate(${state.view.x}px,${state.view.y}px) scale(${state.view.k})">
      <svg class="ln-edges" width="${width}" height="${height}" style="width:${width}px;height:${height}px" viewBox="0 0 ${width} ${height}" aria-hidden="true">
        <defs><marker id="lnArrow" markerWidth="9" markerHeight="9" refX="7" refY="3.5" orient="auto"><path d="M0,0 L0,7 L8,3.5 z" class="ln-arrow"/></marker></defs>${edges}</svg>
      ${group}${cards}</div>`;
    canvas.querySelectorAll('[data-node]').forEach(el => {
      el.addEventListener('mouseenter', () => { state.hover = el.dataset.node; if (!state.pinned) renderInspector(); });
      el.addEventListener('mouseleave', () => { state.hover = null; });
      el.addEventListener('click', () => activate(el.dataset.node));
      el.addEventListener('keydown', event => { if (event.key === 'Enter') activate(el.dataset.node); });
    });
    renderInspector();
    if (state.autoFit !== state.selected) { state.autoFit = state.selected; requestAnimationFrame(fit); }
  }

  function activate(id) {
    const node = state.model?.nodes.find(item => item.id === id);
    if (!node) return;
    if (node.type === 'job' && state.selected === 'all') { selectJob(node.job.id); return; }
    state.pinned = state.pinned === id ? null : id;
    if (state.pinned) state.insCollapsed = false;
    byId('lineageCanvas').querySelectorAll('[data-node]').forEach(el => el.classList.toggle('pinned', el.dataset.node === state.pinned));
    renderInspector();
  }

  // ------------------------------- inspector -------------------------------
  function toolRows(node) {
    const names = Array.from(new Set([...(node.tools_requested || []), ...(node.tools_granted || []), ...(node.tools_used || []).map(t => t.name)]));
    if (!names.length) return '<p class="muted">No tools requested — reasoning only (plus shared work memory).</p>';
    return `<table class="ins-table"><thead><tr><th>Tool</th><th>Provider</th><th>Access</th><th>Calls</th></tr></thead><tbody>${names.map(name => {
      const used = (node.tools_used || []).find(t => t.name === name);
      const access = (node.tools_granted || []).includes(name) ? chip('granted') : (node.tools_pending || []).includes(name) ? chip('pending') : chip('requested');
      return `<tr><td><code>${esc(short(name))}</code></td><td>${serverOf(name) === 'built-in' ? 'built-in' : `${serverKind(serverOf(name))} · ${esc(serverOf(name))}`}</td><td>${access}</td><td>${used ? `${used.calls}${used.failed ? ` <em class="bad">${used.failed}✕</em>` : ''}${used.running ? ' <em class="live">●</em>' : ''}` : '0'}</td></tr>`;
    }).join('')}</tbody></table>`;
  }

  function inspectorHtml(node) {
    if (!node) {
      if (state.selected === 'all') return `<p class="ins-eyebrow">Inspector</p><h3>All jobs</h3><p class="muted">Hover any card to inspect it; click to pin. Click a job to open its agent tree.</p>${platformSummary()}`;
      return `<p class="ins-eyebrow">Inspector</p><h3>${esc(state.graph?.job?.title || 'Job')}</h3><p class="muted">Hover an agent card to see everything about it; click to pin it here.</p>${jobSummary()}`;
    }
    if (node.type === 'orchestrator') return `<p class="ins-eyebrow">Main agent</p><h3>${esc(node.label)}</h3><p>The one you talk to. It does the work itself and makes helpers where they save time.</p>${platformSummary()}`;
    if (node.type === 'job') return `<p class="ins-eyebrow">Job</p><h3>${esc(node.label)}</h3>${jobSummary(node.job)}`;
    if (node.type === 'server') {
      const tools = Array.from(node.tools.values());
      return `<p class="ins-eyebrow">${serverKind(node.server)}</p><h3>${esc(node.label)}</h3>
        <div class="ins-kv"><span>Connected agents</span><div>${Array.from(node.agents).map(a => `<span class="ln-badge">${esc(a)}</span>`).join(' ')}</div></div>
        <table class="ins-table"><thead><tr><th>Tool</th><th>Agents</th><th>Calls</th></tr></thead><tbody>${tools.map(t => `<tr><td><code>${esc(short(t.name))}</code></td><td>${Array.from(t.agents).map(esc).join(', ')}</td><td>${t.calls}${t.failed ? ` <em class="bad">${t.failed}✕</em>` : ''}${t.running ? ' <em class="live">●</em>' : ''}</td></tr>`).join('')}</tbody></table>`;
    }
    if (node.type === 'memory') return `<p class="ins-eyebrow">Shared work memory</p><h3>Knowledge graph</h3><p>Every agent's result is written here as a graph node linked to this job, so other agents and future jobs can search and build on it.</p>
        <div class="ins-kv"><span>Nodes from this job</span><div>${node.count}</div></div><div class="ins-kv"><span>Written by</span><div>${node.writers.map(w => `<span class="ln-badge">${esc(w)}</span>`).join(' ') || '—'}</div></div>
        <button class="small-button" data-ins-memory="${esc(state.selected)}">Open in Memory</button>`;
    const mem = node.memory || {};
    const events = (node.recent_events || []).slice().reverse().map(e => `<li><time>${esc(formatTime(e.at))}</time><span>${esc(e.message)}</span></li>`).join('');
    return `<p class="ins-eyebrow">${esc(KIND_LABEL[node.type])}</p>
      <div class="ins-title">${AgentoodleFace.html({ key: node.agent_id, name: node.label }, 'small')}<h3>${esc(node.label)}</h3>${chip(node.status)}</div>
      <p class="ins-desc">${esc(node.description || '')}</p>
      <div class="ins-now"><span>Doing now</span><p>${esc(node.activity || 'Waiting to start')}</p>${node.activity_at ? `<small>${esc(when(node.activity_at))}</small>` : ''}</div>
      <div class="ins-grid">
        <div><span>Role</span><b>${esc(node.role || '—')}</b></div><div><span>Lifecycle</span><b>${esc(node.lifecycle || '—')}</b></div>
        <div><span>Work given by</span><b>${esc(node.type === 'leader' ? state.graph?.job?.given_by || '—' : node.parent_label || '—')}</b></div>${node.place ? `<div><span>Place</span><b data-who="${esc(node.agent_id || node.label)}">${esc(node.place)}</b></div>` : ''}<div><span>Checked by</span><b>${esc(node.type === 'leader' ? [...new Set((state.graph?.job?.checked || []).map(c => c.by))].join(', ') || 'nobody yet' : node.parent_label || '—')}</b></div><div><span>Sub-agents</span><b>${(node.children || []).length}</b></div>
        <div><span>Tokens</span><b>${compact(node.tokens)}</b></div><div><span>Model time</span><b>${((node.latency_ms || 0) / 1000).toFixed(1)}s</b></div>
        <div><span>Memory</span><b>STM ${mem.stm || 0} · WM ${mem.wm || 0} · LTM ${mem.ltm || 0}</b></div><div><span>MCP servers</span><b>${(node.mcp_servers || []).join(', ') || 'built-in only'}</b></div>
      </div>
      ${execBlock(node)}
      ${(node.children || []).length ? `<div class="ins-kv"><span>Delegates to</span><div>${node.children.map(c => `<span class="ln-badge">${esc(c)}</span>`).join(' ')}</div></div>` : ''}
      <p class="ins-section">Tools &amp; access</p>${toolRows(node)}
      ${events ? `<p class="ins-section">Recent activity</p><ul class="ins-events">${events}</ul>` : ''}
      ${node.output ? `<details class="ins-details"><summary>Latest output</summary><pre class="md-code"><code>${esc(node.output)}</code></pre></details>` : ''}
      <details class="ins-details"><summary>System prompt</summary><pre class="md-code"><code>${esc(node.system_prompt || '')}</code></pre></details>
      <div class="ins-actions"><button class="small-button" data-ins-trace="${esc(node.agent_id || node.id.replace('agent:', ''))}">Full agent trace</button>
        <button class="small-button" data-ins-agent-memory="${esc(node.agent_id || node.id.replace('agent:', ''))}">Agent memory</button></div>`;
  }

  // Agent Execution Manager: how this agent waits on others and why it is in its current state.
  function execBlock(node) {
    if (!node.depends_on && !node.state_reason) return '';
    const label = id => esc(state.model?.nodes.find(n => n.id === id)?.label || id);
    const mode = { all_success: 'all must succeed', any_success: 'any one must succeed', all_complete: 'runs with partial results' }[node.dependency_mode]
      || ((node.depends_on || []).length ? 'default' : '—');
    const cond = node.condition ? `${label(state.model?.nodes.find(n => n.key === node.condition.node)?.id || node.condition.node)} ${esc(node.condition.op || 'succeeded')} ${esc(node.condition.value || '')}` : '';
    return `<p class="ins-section">Execution</p><div class="ins-grid">
        <div><span>State</span><b>${esc(String(node.status || 'idle').replace(/_/g, ' '))}${node.attempt > 1 ? ` · attempt ${node.attempt}` : ''}</b></div>
        <div><span>Dependency rule</span><b>${esc(mode)}</b></div></div>
      ${node.state_reason ? `<div class="ins-now"><span>Why</span><p>${esc(node.state_reason)}</p></div>` : ''}
      ${(node.depends_on || []).length ? `<div class="ins-kv"><span>Waits for</span><div>${node.depends_on.map(id => `<span class="ln-badge">${label(id)}</span>`).join(' ')}</div></div>` : ''}
      ${(node.optional_dependencies || []).length ? `<div class="ins-kv"><span>Optional input</span><div>${node.optional_dependencies.map(id => `<span class="ln-badge">${label(id)}</span>`).join(' ')}</div></div>` : ''}
      ${cond ? `<div class="ins-kv"><span>Runs only if</span><div>${cond}</div></div>` : ''}`;
  }

  function platformSummary() {
    const m = state.live?.metrics || {};
    const health = state.live?.health || {};
    return `<div class="ins-grid">
      <div><span>Agents</span><b>${m.total_agents ?? '—'} (${m.active_agents ?? '—'} active)</b></div><div><span>Jobs running</span><b>${m.running_tasks ?? 0} · queued ${m.queued_tasks ?? 0}</b></div>
      <div><span>Success rate</span><b>${m.success_rate ?? '—'}%</b></div><div><span>Avg model latency</span><b>${m.avg_latency_seconds ?? '—'}s</b></div>
      <div><span>Tokens (24h)</span><b>${compact(Math.max(m.tokens_24h || 0, m.model_use_24h?.tokens || 0))}</b></div><div><span>Memory nodes</span><b>${m.memory_nodes ?? '—'}</b></div>
      <div><span>MCP servers</span><b>${m.mcp_online ?? 0}/${m.mcp_servers ?? 0} online · ${m.mcp_tools ?? 0} tools</b></div><div><span>Schedules</span><b>${m.enabled_schedules ?? 0} enabled</b></div>
      <div><span>Database</span><b>${esc(health.database || '—')}</b></div><div><span>Model</span><b>${esc(health.ollama_model || '—')}</b></div>
    </div>`;
  }

  function jobSummary(jobArg) {
    const job = jobArg || state.graph?.job || {};
    const t = state.graph?.totals || {};
    const s = job.schedule;
    return `<div class="ins-kv"><span>Request</span><div>${esc(job.prompt || '')}</div></div>
      <div class="ins-grid">
        <div><span>Status</span><b>${esc(job.status || '—')}</b></div><div><span>Duration</span><b>${esc(duration(job.started_at, job.finished_at))}</b></div>
        <div><span>Started</span><b>${esc(when(job.started_at))}</b></div><div><span>Finished</span><b>${esc(when(job.finished_at))}</b></div>
        ${state.selected !== 'all' ? `<div><span>Agents</span><b>${t.agents ?? job.agent_count ?? '—'} · ${t.running ?? 0} running</b></div><div><span>Tool calls</span><b>${t.tool_calls ?? 0}${t.tool_failures ? ` · ${t.tool_failures} failed` : ''}</b></div>
        <div><span>Tokens</span><b>${compact(t.tokens || 0)}</b></div><div><span>MCP servers</span><b>${(t.mcp_servers || []).join(', ') || 'none'}</b></div>` : `<div><span>Agents</span><b>${job.agent_count ?? '—'}</b></div><div><span>Leader</span><b>${esc(job.leader || '—')}</b></div>`}
      </div>
      ${s ? `<div class="ins-kv"><span>Schedule</span><div><b>${esc(s.description || s.cron)}</b><br><small>cron <code>${esc(s.cron || '')}</code> · ${esc(s.timezone || '')} · ${s.enabled === false ? 'paused' : 'enabled'}</small><br><small>Next run: ${esc(when(s.next_run_at))} · Last run: ${esc(when(s.last_run_at))}</small></div></div>` : '<div class="ins-kv"><span>Schedule</span><div class="muted">Runs once (not scheduled)</div></div>'}
      ${state.graph?.error ? `<div class="chat-error">${esc(state.graph.error)}</div>` : ''}
      ${job.status === 'completed' && state.graph?.result_preview && state.selected !== 'all' ? `<details class="ins-details" open><summary>Final output</summary><pre class="md-code"><code>${esc(state.graph.result_preview)}</code></pre></details>` : ''}`;
  }

  function renderInspector() {
    const id = state.pinned || state.hover;
    const node = id ? state.model?.nodes.find(item => item.id === id) : null;
    const panel = byId('lineageInspector');
    panel.classList.toggle('collapsed', Boolean(state.insCollapsed));
    panel.innerHTML = `<button class="ins-toggle" data-ins-toggle title="${state.insCollapsed ? 'Show inspector' : 'Hide inspector'}">${state.insCollapsed ? '◧ Inspector' : '✕'}</button>${state.pinned ? '<button class="ins-unpin" data-ins-unpin title="Unpin">📌 Pinned · unpin</button>' : ''}${inspectorHtml(node)}`;
    panel.querySelector('[data-ins-toggle]')?.addEventListener('click', () => { state.insCollapsed = !state.insCollapsed; renderInspector(); });
    panel.querySelector('[data-ins-unpin]')?.addEventListener('click', () => { state.pinned = null; render(); });
    panel.querySelectorAll('[data-ins-trace]').forEach(b => b.addEventListener('click', () => openAgent(b.dataset.insTrace)));
    panel.querySelectorAll('[data-ins-agent-memory]').forEach(b => b.addEventListener('click', () => { window.AgentoodleMemory?.filter({ agent_id: b.dataset.insAgentMemory }); }));
    panel.querySelectorAll('[data-ins-memory]').forEach(b => b.addEventListener('click', () => { window.AgentoodleMemory?.filter({ task_id: b.dataset.insMemory }); }));
  }

  // ------------------------------- header / metrics / console -------------
  function renderHeader() {
    const job = state.selected === 'all' ? null : state.graph?.job;
    const m = state.live?.metrics || {};
    const t = state.graph?.totals || {};
    byId('lineageTitle').textContent = job ? job.title : 'All jobs';
    byId('lineageSub').innerHTML = job
      ? `${chip(job.status)} ${job.schedule ? `<span class="ln-pill">⏱ ${esc(scheduleText(job.schedule))}</span>` : ''} <span class="muted">${esc(job.prompt || '')}</span>`
      : `<span class="muted">${state.jobs.length} jobs. Click a job card to open its agent tree.</span>`;
    const metric = (label, value, cls = '') => `<div class="ln-metric ${cls}"><span>${label}</span><b>${value}</b></div>`;
    byId('lineageMetrics').innerHTML = job ? [
      metric('Agents', `${t.agents ?? 0}`), metric('Running', `${t.running ?? 0}`, t.running ? 'live' : ''),
      metric('Completed', `${t.completed ?? 0}/${t.agents ?? 0}`), metric('Tool calls', `${t.tool_calls ?? 0}`, t.tool_failures ? 'warn' : ''),
      metric('Approvals', `${t.pending_approvals ?? 0}`, t.pending_approvals ? 'warn' : ''), metric('Tokens', compact(t.tokens || 0)),
      metric('Duration', duration(job.started_at, job.finished_at)), metric('MCP', (t.mcp_servers || []).join(', ') || '—'),
    ].join('') : [
      metric('Jobs', state.jobs.length), metric('Running', m.running_tasks ?? 0, m.running_tasks ? 'live' : ''), metric('Queued', m.queued_tasks ?? 0),
      metric('Agents', m.total_agents ?? '—'), metric('Success', `${m.success_rate ?? '—'}%`), metric('Latency', `${m.avg_latency_seconds ?? '—'}s`),
      metric('Tokens 24h', compact(Math.max(m.tokens_24h || 0, m.model_use_24h?.tokens || 0))), metric('MCP', `${m.mcp_online ?? 0}/${m.mcp_servers ?? 0}`),
    ].join('');
    const actions = [];
    if (job?.status === 'scheduled') actions.push(`<button class="small-button" data-job-run="${esc(job.id)}">Run now</button>`);
    if (job && ['running', 'queued', 'awaiting_approval'].includes(job.status)) actions.push(`<button class="small-button danger" data-job-stop="${esc(job.id)}">Stop job</button>`);
    byId('lineageJobActions').innerHTML = actions.join('');
    byId('lineageJobActions').querySelectorAll('[data-job-run]').forEach(b => b.addEventListener('click', async () => { try { await api(`/api/v1/tasks/${b.dataset.jobRun}/run`, { method: 'POST' }); refresh(true); } catch (e) { alert(e.message); } }));
    byId('lineageJobActions').querySelectorAll('[data-job-stop]').forEach(b => b.addEventListener('click', async () => { if (!await AgentoodleUI.confirm('Stop this job?', { title: 'Stop job', confirmLabel: 'Stop job', danger: true })) return; try { await api(`/api/v1/tasks/${b.dataset.jobStop}/stop`, { method: 'POST' }); refresh(true); } catch (e) { alert(e.message); } }));
  }

  function eventKind(type) {
    if (type.startsWith('tool.')) return 'tools';
    if (type.startsWith('llm.')) return 'llm';
    if (type.startsWith('approval') || type.startsWith('permission')) return 'approvals';
    return 'agents';
  }

  function renderConsole() {
    const events = state.selected === 'all'
      ? (state.live?.events || []).map(e => ({ at: e.created_at, type: e.event_type, level: e.level, message: e.message, agent: null }))
      : (state.graph?.events || []).slice().reverse();
    const filtered = events.filter(e => state.consoleFilter === 'all' || (state.consoleFilter === 'errors' ? ['warning', 'error'].includes(e.level) : eventKind(e.type) === state.consoleFilter));
    byId('lineageConsoleCount').textContent = `${filtered.length} events`;
    byId('lineageConsole').innerHTML = filtered.length ? filtered.slice(0, 200).map(e => `
      <div class="ln-log lvl-${esc(e.level)} k-${eventKind(e.type)}"><time>${esc(formatTime(e.at))}</time><span class="ln-log-type">${esc(e.type)}</span>${e.agent ? `<b>${esc(e.agent)}</b>` : ''}<span class="ln-log-msg">${esc(e.message)}</span></div>`).join('') : '<p class="empty-note">No activity yet.</p>';
    document.querySelectorAll('[data-console-filter]').forEach(b => b.classList.toggle('active', b.dataset.consoleFilter === state.consoleFilter));
  }

  // ------------------------------- job list --------------------------------
  function renderJobList() {
    const filter = (byId('jobSearch').value || '').toLowerCase().trim();
    const items = state.jobs.filter(job => !filter || `${job.title} ${job.prompt}`.toLowerCase().includes(filter));
    byId('jobCount').textContent = String(state.jobs.length);
    byId('jobAllBtn').classList.toggle('active', state.selected === 'all');
    byId('jobList').innerHTML = items.length ? items.map(job => `
      <button type="button" class="job-item ${state.selected === job.id ? 'active' : ''}" data-job="${esc(job.id)}">
        <span class="job-item-dot s-${esc(job.status)}"></span>
        <span class="job-item-main"><strong>${esc(job.title)}</strong>
          <small>${job.agent_count} agent${job.agent_count === 1 ? '' : 's'} · ${esc(String(job.status).replace(/_/g, ' '))}${job.schedule ? ` · ⏱ ${esc(job.schedule.description || job.schedule.cron)}` : ''}</small>
          <small>${esc(formatDate(job.created_at))}</small></span>
      </button>`).join('') : `<p class="empty-note">${filter ? 'No jobs match.' : 'No jobs yet.'}</p>`;
    byId('jobList').querySelectorAll('[data-job]').forEach(button => button.addEventListener('click', () => selectJob(button.dataset.job)));
  }

  function selectJob(id) {
    state.selected = id || 'all';
    state.graph = null;
    state.pinned = null;
    state.signature = '';
    state.view = { x: 0, y: 0, k: 1 };
    renderJobList();
    refresh(true).catch(console.warn);
  }

  // ------------------------------- refresh ---------------------------------
  async function refresh(force = false) {
    if (state.busy) return;
    state.busy = true;
    try {
      await loadJobs(force);
      if (state.selected !== 'all') {
        try { state.graph = await api(`/api/v1/lineage/jobs/${state.selected}`); }
        catch { state.selected = 'all'; state.graph = null; renderJobList(); }
      }
      renderHeader();
      render();
      renderConsole();
    } finally { state.busy = false; }
  }

  function schedule() {
    if (state.timer) clearInterval(state.timer);
    state.timer = setInterval(() => {
      if (document.hidden || byId('lineageSection').hidden || byId('lnClassic')?.hidden) return;
      const live = state.selected === 'all'
        ? state.jobs.some(job => ['running', 'queued', 'planning'].includes(job.status))
        : state.graph && !FINAL.has(state.graph.job?.status);
      if (live || Date.now() - state.lastJobsLoad > 12000) refresh(true).catch(console.warn);
    }, 2500);
    // Server-sent events push changes immediately when available.
    if (window.EventSource && !state.stream) {
      try {
        state.stream = new EventSource('/api/v1/events/stream');
        state.stream.addEventListener('execution', () => {
          if (!byId('lineageSection').hidden && !byId('lnClassic')?.hidden && !document.hidden) {
            clearTimeout(state.sseTimer);
            state.sseTimer = setTimeout(() => refresh(true).catch(console.warn), 400);
          }
        });
      } catch { state.stream = null; }
    }
  }

  // ------------------------------- pan / zoom ------------------------------
  function applyView() {
    const stage = byId('lineageCanvas').querySelector('.ln-stage');
    if (stage) stage.style.transform = `translate(${state.view.x}px,${state.view.y}px) scale(${state.view.k})`;
  }
  function fit() {
    const stage = byId('lineageCanvas').querySelector('.ln-stage');
    if (!stage) return;
    const box = byId('lineageCanvas').getBoundingClientRect();
    const usable = box.width > 900 ? box.width - 360 : box.width;
    const k = Math.min(1, (usable - 20) / stage.offsetWidth, (box.height - 20) / stage.offsetHeight);
    const big = stage.querySelectorAll('[data-node]').length > 30;
    const kk = Math.max(big ? 0.34 : 0.62, k); // stay readable; pan for the rest (big jobs start as an overview)
    state.view = { x: Math.max(10, (usable - stage.offsetWidth * kk) / 2), y: Math.max(10, (box.height - stage.offsetHeight * kk) / 2), k: kk };
    applyView();
  }
  function bindPanZoom() {
    const canvas = byId('lineageCanvas');
    canvas.addEventListener('wheel', event => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      state.view.k = Math.min(2, Math.max(0.15, state.view.k * (event.deltaY < 0 ? 1.1 : 0.9)));
      applyView();
    }, { passive: false });
    canvas.addEventListener('pointerdown', event => {
      if (event.target.closest('[data-node]')) return;
      state.drag = { x: event.clientX, y: event.clientY, vx: state.view.x, vy: state.view.y };
      canvas.setPointerCapture(event.pointerId);
    });
    canvas.addEventListener('pointermove', event => {
      if (!state.drag) return;
      state.view.x = state.drag.vx + (event.clientX - state.drag.x);
      state.view.y = state.drag.vy + (event.clientY - state.drag.y);
      applyView();
    });
    canvas.addEventListener('pointerup', () => { state.drag = null; });
    byId('lineageZoomIn').addEventListener('click', () => { state.view.k = Math.min(2, state.view.k * 1.15); applyView(); });
    byId('lineageZoomOut').addEventListener('click', () => { state.view.k = Math.max(0.15, state.view.k / 1.15); applyView(); });
    byId('lineageZoomReset').addEventListener('click', fit);
  }

  // ------------------------------ agent drawer -----------------------------
  const drawer = { id: null, data: null, tab: 'overview' };

  async function openAgent(id) {
    if (!id) return;
    drawer.id = id;
    drawer.tab = 'overview';
    byId('agentDrawer').hidden = false;
    document.body.classList.add('drawer-open');
    byId('drawerTitle').textContent = 'Loading…';
    byId('drawerSub').textContent = '';
    byId('drawerBody').innerHTML = '<p class="empty-note">Loading agent trace…</p>';
    await loadAgent();
  }
  async function loadAgent() {
    try { drawer.data = await api(`/api/v1/agents/${drawer.id}/trace?limit=400`); renderDrawer(); }
    catch (error) { byId('drawerBody').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }
  function closeAgent() {
    byId('agentDrawer').hidden = true;
    document.body.classList.remove('drawer-open');
    drawer.id = null;
  }
  function kindIcon(kind) {
    return { agent: '◉', tool: '⚙', llm: '✳', permission: '🛡', approval: '🛡', memory: '◈', lifecycle: '↻', audit: '✎', delegation: '⇢', plan: '☰' }[kind] || '•';
  }
  function renderDrawer() {
    const d = drawer.data;
    if (!d) return;
    const a = d.agent;
    byId('drawerTitle').innerHTML = `${AgentoodleFace.html({ key: a.id, name: a.name }, 'small')}<span>${esc(a.name)}</span>`;
    byId('drawerSub').innerHTML = `${esc(a.role)} · ${esc(a.lifecycle)} · ${chip(a.status)}${a.is_system ? ' · <b>system</b>' : ''}`;
    document.querySelectorAll('#agentDrawer [data-drawer-tab]').forEach(tab => tab.classList.toggle('active', tab.dataset.drawerTab === drawer.tab));
    let html = '';
    if (drawer.tab === 'overview') {
      const o = d.origin;
      html = `
        <div class="trace-grid">
          <div><span>Created by</span><strong>${esc(o.created_by)}</strong></div>
          <div><span>Created</span><strong>${esc(formatDate(a.created_at))}</strong></div>
          <div><span>Parent</span><strong>${o.parent ? `<a href="#" data-open-agent="${esc(o.parent.id)}">${esc(o.parent.name)}</a>` : '—'}</strong></div>
          <div><span>Model</span><strong>${esc(a.model || 'platform default')}</strong></div>
          <div><span>Runs</span><strong>${d.usage.runs}</strong></div>
          <div><span>Tool calls</span><strong>${d.usage.tool_calls}</strong></div>
          <div><span>Tokens</span><strong>${d.usage.total_tokens}</strong></div>
          <div><span>Model time</span><strong>${d.usage.latency_ms} ms</strong></div>
        </div>
        ${o.job ? `<div class="trace-block"><p class="trace-label">Created for job</p><p>${esc(o.job.prompt)}</p><button class="small-button" data-open-job="${esc(o.job.id)}">Open job lineage</button> ${chip(o.job.status)}</div>` : ''}
        ${a.description ? `<div class="trace-block"><p class="trace-label">Responsibility</p><p>${esc(a.description)}</p></div>` : ''}
        <div class="trace-block"><p class="trace-label">MCP servers</p><p>${d.mcp_servers.length ? d.mcp_servers.map(name => `<code>${esc(name)}</code>`).join(' ') : '<span class="muted">Built-in tools only</span>'}</p></div>
        <div class="trace-block" data-agent-ten><p class="muted small">Its memories…</p></div>
        <div class="trace-block"><p class="trace-label">Memory</p><p>${Object.keys(d.memory).length ? Object.entries(d.memory).map(([key, value]) => `<code>${esc(key.toUpperCase())} ${value}</code>`).join(' ') : '<span class="muted">No memory yet</span>'}</p><button class="small-button" data-open-memory="${esc(a.id)}">Open agent memory</button></div>
        ${d.children.length ? `<div class="trace-block"><p class="trace-label">Sub-agents</p>${d.children.map(child => `<p><a href="#" data-open-agent="${esc(child.id)}">${esc(child.name)}</a> <small>${esc(child.role)} · ${esc(child.status)}</small></p>`).join('')}</div>` : ''}
        <details class="trace-block"><summary class="trace-label">System prompt</summary><pre class="md-code"><code>${esc(a.system_prompt)}</code></pre></details>`;
    } else if (drawer.tab === 'timeline') {
      html = d.timeline.length ? `<ol class="trace-timeline">${d.timeline.slice().reverse().map(item => `
        <li class="lvl-${esc(item.level)}"><span class="trace-icon">${kindIcon(item.kind)}</span>
          <div><div class="trace-row"><strong>${esc(item.message)}</strong><time>${esc(formatDate(item.at))}</time></div>
          <small>${esc(item.type)}</small>
          ${item.details && Object.keys(item.details).length ? `<details><summary>details</summary><pre class="md-code"><code>${esc(JSON.stringify(item.details, null, 2).slice(0, 4000))}</code></pre></details>` : ''}</div></li>`).join('')}</ol>` : '<p class="empty-note">No activity recorded yet.</p>';
    } else if (drawer.tab === 'tools') {
      html = d.tools.length ? `<table class="trace-table"><thead><tr><th>Tool</th><th>Provider</th><th>Access</th><th>Calls</th><th>Last used</th></tr></thead><tbody>
        ${d.tools.map(tool => `<tr><td><code>${esc(short(tool.name))}</code></td><td>${tool.server === 'built-in' ? 'built-in' : `MCP · ${esc(tool.server)}`}</td>
          <td>${tool.granted ? chip('granted') : tool.pending ? chip('pending') : chip('idle')}</td>
          <td>${tool.calls}${tool.failed ? ` <em class="bad">(${tool.failed} failed)</em>` : ''}</td><td>${tool.last_used ? esc(formatDate(tool.last_used)) : '—'}</td></tr>`).join('')}</tbody></table>` : '<p class="empty-note">This agent has not requested any tools.</p>';
    } else if (drawer.tab === 'permissions') {
      html = `<p class="trace-label">Active and past grants</p>${d.permissions.length ? d.permissions.map(grant => `
        <div class="trace-perm"><div><code>${esc(grant.resource)}</code><small>${esc(grant.permission)} · granted by ${esc(grant.granted_by)} · ${esc(formatDate(grant.at))}${grant.expires_at ? ` · expires ${esc(formatDate(grant.expires_at))}` : ''}</small></div>
          <div class="row-actions">${chip(grant.status === 'active' ? 'granted' : 'cancelled')}${grant.status === 'active' ? `<button class="small-button danger" data-revoke="${esc(grant.id)}">Revoke</button>` : ''}</div></div>`).join('') : '<p class="empty-note">No grants.</p>'}
        <p class="trace-label">Approval requests</p>${d.approvals.length ? d.approvals.map(item => `
        <div class="trace-perm"><div><code>${esc(item.resource)}</code><small>requested by ${esc(item.requested_by)} · ${esc(formatDate(item.at))}${item.decided_at ? ` · decided by ${esc(item.decided_by || 'user')} ${esc(formatDate(item.decided_at))}` : ''}</small></div>
          ${chip(item.status === 'approved' ? 'completed' : item.status === 'pending' ? 'awaiting_approval' : 'failed')}</div>`).join('') : '<p class="empty-note">No approval requests.</p>'}
        ${d.delegations.length ? `<p class="trace-label">Delegations</p>${d.delegations.map(item => `<div class="trace-perm"><div>${esc(item.parent)} → ${esc(item.child)}<small>depth ${item.depth} · ${item.capabilities.length} capabilities · ${esc(item.status)}</small></div></div>`).join('')}` : ''}`;
    } else if (drawer.tab === 'runs') {
      html = d.activations.length ? d.activations.map(run => `
        <div class="trace-perm"><div><strong>${esc(run.job || 'Run')}</strong><small>${esc(run.lifecycle)} · started ${esc(formatDate(run.started_at))}${run.finished_at ? ` · finished ${esc(formatDate(run.finished_at))}` : ''}</small></div>
          <div class="row-actions">${chip(run.state)}${run.task_id ? `<button class="small-button" data-open-job="${esc(run.task_id)}">Job</button>` : ''}</div></div>`).join('') : '<p class="empty-note">This agent has not been activated yet.</p>';
    }
    const actions = a.is_system ? '' : `<div class="drawer-actions">
      ${a.status === 'active' ? '<button class="small-button danger" data-agent-act="pause">Pause</button>' : a.status !== 'retired' ? '<button class="small-button success" data-agent-act="activate">Resume</button>' : ''}
      <button class="small-button" data-agent-refresh>Refresh</button></div>`;
    byId('drawerBody').innerHTML = html + actions;
    const body = byId('drawerBody');
    const ten = body.querySelector('[data-agent-ten]');
    if (ten) window.AgentoodleMemory?.ofAgent(ten, a.id);
    body.querySelectorAll('[data-open-agent]').forEach(link => link.addEventListener('click', event => { event.preventDefault(); openAgent(link.dataset.openAgent); }));
    body.querySelectorAll('[data-open-job]').forEach(button => button.addEventListener('click', () => { closeAgent(); selectJob(button.dataset.openJob); navigate('lineage'); }));
    body.querySelectorAll('[data-open-memory]').forEach(button => button.addEventListener('click', () => { closeAgent(); window.AgentoodleMemory?.filter({ agent_id: button.dataset.openMemory }); }));
    body.querySelectorAll('[data-revoke]').forEach(button => button.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm('Revoke this permission now? The agent loses access immediately.', { title: 'Revoke permission', confirmLabel: 'Revoke', danger: true })) return;
      try { await api(`/api/v1/approvals/grants/${button.dataset.revoke}`, { method: 'DELETE' }); await loadAgent(); } catch (error) { alert(error.message); }
    }));
    body.querySelectorAll('[data-agent-act]').forEach(button => button.addEventListener('click', async () => {
      try { await api(`/api/v1/agents/${drawer.id}/${button.dataset.agentAct}`, { method: 'POST' }); await loadAgent(); } catch (error) { alert(error.message); }
    }));
    body.querySelectorAll('[data-agent-refresh]').forEach(button => button.addEventListener('click', loadAgent));
  }

  // -------------------------------- wiring ---------------------------------
  byId('jobSearch').addEventListener('input', renderJobList);
  byId('jobAllBtn').addEventListener('click', () => selectJob('all'));
  byId('refreshLineageBtn').addEventListener('click', () => refresh(true));
  document.querySelectorAll('[data-console-filter]').forEach(b => b.addEventListener('click', () => { state.consoleFilter = b.dataset.consoleFilter; renderConsole(); }));
  byId('drawerClose').addEventListener('click', closeAgent);
  byId('agentDrawer').addEventListener('click', event => { if (event.target.id === 'agentDrawer') closeAgent(); });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && !byId('agentDrawer').hidden) closeAgent(); });
  document.querySelectorAll('#agentDrawer [data-drawer-tab]').forEach(tab => tab.addEventListener('click', () => { drawer.tab = tab.dataset.drawerTab; renderDrawer(); }));
  bindPanZoom();

  window.AgentoodleLineage = { refresh, selectJob, openAgent };
  window.openAgentTrace = openAgent;
  schedule();
  if (!byId('lineageSection').hidden) refresh(true).catch(console.warn);
})();
