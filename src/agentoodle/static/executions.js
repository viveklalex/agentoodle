// ---------------------------------------------------------------------------
// The side panel of a job, over any page: what it does and when, what it does now, its result with the talk about it, its runs, and on further tabs
// the full trace (decision → model calls with reasoning → tool calls with input/output → result), its agents, approvals and the audit log.
// Depends on app.js helpers: api, escapeHtml, formatDate, formatTime, navigate; deliveries.js shows the result.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(named(v));
  const state = { card: null, about: null, run: null, detail: null, tab: 'job', stepFilter: 'all', live: new Map(), full: false };
  const chip = (s, words) => `<span class="status-chip s-${esc(String(s || '').replace(/[^a-z_]/gi, ''))}">${esc(String(words || s || '').replace(/_/g, ' '))}</span>`;
  const TEAM_STATE = { 'at work': 'running', done: 'completed', stopped: 'cancelled', stopping: 'cancel_requested', waiting: 'queued', paused: 'blocked', 'waiting for you': 'awaiting_approval' };
  const TRIG_ICON = { chat: '💬', workflow: '☰', cli: '⌨', schedule: '⏱', watch: '👁', api: '⇄', mcp: '⚙', integration: '⇆', run_now: '▶' };
  const KIND_ICON = { decision: '⚖', plan: '☰', agent: '◉', model: '✳', tool: '⚙', permission: '🛡', memory: '◈', job: '▣', board: '▦', other: '•' };
  function dur(a, b) {
    if (!a) return '—';
    const s = Math.max(0, ((b ? new Date(b) : new Date()) - new Date(a)) / 1000);
    return s < 90 ? `${s.toFixed(s < 10 ? 1 : 0)}s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  }
  const compact = n => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n || 0));
  const short = t => String(t || '').split('__').pop();

  // ------------------------------------------------------------ the panel: `id` is a run; openCard takes any card of the Jobs page
  const open = id => openCard(`run:${id}`);
  async function openCard(card) {
    Object.assign(state, { card, about: null, run: null, detail: null, tab: 'job', stepFilter: 'all', full: false });
    byId('exDrawer').hidden = false;
    document.body.classList.add('drawer-open');
    byId('exTitle').textContent = 'Loading…';
    byId('exSub').textContent = byId('exBody').textContent = '';
    tabs();
    await load();
    byId('exClose').focus({ preventScroll: true });
  }
  async function load() {
    const card = state.card;
    try {
      if (state.tab === 'job') {
        const about = await api(`/api/v1/jobs/card/${encodeURIComponent(card)}`);
        if (state.card !== card) return;
        state.about = about; state.run = about.run && about.what === 'run' ? about.run : null;
        tabs(); renderJob();
      } else {
        const detail = await api(`/api/v1/executions/${state.run}`);
        if (state.card === card) { state.detail = detail; renderDetail(); }
      }
    } catch (error) { if (state.card === card) { byId('exTitle').textContent = 'Not found'; byId('exBody').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; } }
  }
  function close() { byId('exDrawer').hidden = true; document.body.classList.remove('drawer-open'); state.card = null; if (/^#\/jobs\?/.test(location.hash)) history.replaceState(null, '', '#/jobs'); }
  function tabs() {
    document.querySelectorAll('[data-ex-tab]').forEach(b => { b.classList.toggle('active', b.dataset.exTab === state.tab); b.hidden = b.dataset.exTab !== 'job' && !state.run; });
    byId('exTabs').hidden = !state.run;
  }

  const when = t => t ? new Date(t).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '';
  const took = s => s == null ? '' : s < 90 ? `${s < 10 ? s.toFixed(1) : Math.round(s)} s` : s < 5400 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
  const fact = (label, value) => value ? `<div><dt>${label}</dt><dd>${value}</dd></div>` : '';
  const OVER = ['completed', 'failed', 'cancelled'], WORKS = ['running', 'planning', 'retrying', 'cancel_requested'];
  function planHtml(p) {
    const w = p.standing;
    return `<dl class="ex-facts">${fact('Runs', esc(p.when) + (p.timezone && p.kind === 'schedule' ? ` · ${esc(p.timezone)}` : ''))}${fact('Next', esc(when(p.next)))}${fact('Last', esc(when(p.last)))}${fact('Set up', esc(when(p.created)))}
        ${fact('State', p.enabled ? 'Switched on' : 'Switched off')}${p.read_only ? fact('May change things', 'No, it only looks') : ''}
        ${w ? fact('Looked', `${(w.looked || 0).toLocaleString()} times${w.last_look ? `, last ${esc(when(w.last_look))}` : ''}`) + fact('Changed', `${w.changes || 0} times${w.last_change ? `, last ${esc(when(w.last_change))}` : ''}`) + fact('Cannot see it', esc(w.cannot_see_it || '')) : ''}</dl>`;
  }
  function runsHtml(p) {
    const some = state.full ? p.runs : p.runs.slice(0, 8);
    return p.runs.length ? `<section class="ex-part"><h4>Runs</h4><ul class="ex-runs">${some.map(r => `<li><button type="button" data-ex-card="run:${esc(r.id)}" ${`run:${r.id}` === state.card ? 'aria-current="true"' : ''}>${chip(r.status)}<span>${esc(when(r.created))}</span>
        <small>${esc(r.quiet ? 'nothing to tell' : '')}</small><small>${esc(took(r.took))}</small></button></li>`).join('')}</ul>${p.runs.length > some.length ? `<button class="small-button" data-ex-act="more">Show all ${p.runs.length}</button>` : ''}</section>` : '';
  }
  function doing() {
    const steps = (state.live.get(state.run) || []).slice(-12);
    return steps.map((t, i) => `<li class="${i === steps.length - 1 ? 'now' : ''}">${esc(t)}</li>`).join('') || `<li class="now">${esc(state.about?.now || 'Starting')}</li>`;
  }
  function renderJob() {
    const a = state.about, p = a.plan, run = a.what === 'run', st = a.status, act = (name, label, cls = '') => `<button type="button" class="small-button ${cls}" data-ex-act="${name}">${label}</button>`;
    byId('exTitle').textContent = a.title;
    byId('exSub').innerHTML = [run ? chip(st) : '', a.words && a.words !== st ? esc(a.words) : '', a.who ? `from ${esc(a.who)}` : '', a.took != null ? esc(took(a.took)) : '', a.steps ? `${a.steps} ${a.steps === 1 ? 'step' : 'steps'}` : ''].filter(Boolean).join(' · ');
    const acts = [
      run && ['running', 'queued'].includes(st) ? act('pause', 'Pause') : '', run && st === 'blocked' ? act('resume', 'Go on', 'success') : '',
      run && st === 'awaiting_approval' ? '<a class="small-button success" href="#/approvals">Decide</a>' : '',
      run && !OVER.includes(st) ? act('tell', 'Tell it something') + act('stop', 'Stop', 'danger') : '',
      run && ['failed', 'cancelled'].includes(st) ? act('retry', 'Try again', 'success') : '',
      p ? act('run', 'Run now') + (p.kind === 'manual' ? '' : act(p.enabled ? 'off' : 'on', p.enabled ? 'Switch off' : 'Switch on')) : '',
      a.what === 'flow' ? act('flow', 'Run now', 'success') + act('build', 'Open in the builder') : '', a.what === 'plan' ? act('drop', 'Delete', 'danger') : '',
      a.what === 'idea' && !a.question?.options?.length ? act('leave', 'Leave it out') : '',
      run ? act('lineage', 'Lineage') : '', run && OVER.includes(st) ? act('delete', 'Delete', 'danger') : ''].join('');
    const words = (run && p ? p.task : a.task) || '';
    byId('exBody').innerHTML = `
      ${acts ? `<div class="ex-acts">${acts}<span id="exSaid" class="small" role="status"></span></div>` : ''}
      ${a.question?.options?.length ? `<section class="ex-part ask"><h4>${esc(a.question.text || a.title)}</h4><div class="ex-acts">${a.question.options.map((o, n) => `<button type="button" class="button ${n ? 'ghost' : 'primary'} small" data-ex-option="${n}">${esc(o.label)}</button>`).join('')}</div></section>` : ''}
      <section class="ex-part"><h4>What it does</h4><p class="ex-task">${esc(words)}</p>${a.expects ? `<p class="muted">${esc(a.expects)}</p>` : ''}${p ? planHtml(p) : ''}
        ${!p && a.created ? `<dl class="ex-facts">${fact('Asked', esc(when(a.created)))}${fact('Finished', esc(when(a.ended)))}</dl>` : ''}</section>
      ${(a.places || []).length ? `<section class="ex-part"><h4>Who looks after what</h4><ul class="ex-runs">${a.places.map(w => `<li><div>${chip(w.state)}<span>${esc(w.name)}</span><small>${esc(w.note)}</small><small>${esc(when(w.last))}</small></div></li>`).join('')}</ul></section>` : ''}
      ${run && WORKS.includes(st) && a.standup ? `<section class="ex-part"><h4>Standup <small>${esc(formatTime(a.standup.at))}</small></h4>${[['done', 'Done'], ['next', 'Next'], ['blocked', 'Held up by'], ['needs', 'Needs from you']].filter(([k]) => a.standup[k]).map(([k, w]) => `<p><strong>${w}:</strong> ${esc(a.standup[k])}</p>`).join('')}</section>` : ''}
      ${run && (a.team || []).length ? `<section class="ex-part"><h4>Team</h4><ul class="ex-runs ex-team">${a.team.map(w => `<li><div style="padding-left:${w.level * 18}px">${w.state ? chip(TEAM_STATE[w.state] || w.state, w.state) : ''}<span>${escapeHtml(w.name)}</span><small>${esc(w.note)}</small></div></li>`).join('')}</ul></section>` : ''}
      ${run && WORKS.includes(st) ? `<section class="ex-part"><h4>Now</h4><ol class="ex-doing" id="exDoing">${doing()}</ol></section>` : ''}
      ${run && OVER.includes(st) ? '<section class="ex-part"><h4>Result</h4><div id="exResult"><p class="muted">Loading…</p></div></section>' : ''}
      ${(a.parts || []).length ? `<section class="ex-part"><h4>Parts</h4><ul class="ex-runs">${a.parts.map(x => `<li><button type="button" data-ex-card="run:${esc(x.id)}">${chip(x.status)}<span>${esc(x.title)}</span></button></li>`).join('')}</ul></section>` : ''}
      ${p ? runsHtml(p) : ''}`;
    if (byId('exResult')) window.AgentoodleDeliveries?.show(state.run, byId('exResult'));
  }
  const post = path => api(path, { method: 'POST' });
  async function act(name) {
    const a = state.about, id = state.run, plan = a.plan?.id;
    const say = t => { const el = byId('exSaid'); if (el) el.textContent = t; };
    try {
      if (name === 'more') { state.full = true; return renderJob(); }
      if (name === 'lineage') { close(); window.AgentoodleLineage?.selectJob(id); return navigate('lineage'); }
      if (name === 'build') { const wf = await api(`/api/v1/workflows/${a.id.split(':')[1]}`); close(); navigate('workflows'); return window.AgentoodleWorkflows?.openBuilder(wf); }
      if (name === 'tell') { const text = ((await AgentoodleUI.prompt('What should this job know or do differently? It hears it before its next step.', '', { title: 'Tell this job', confirmLabel: 'Send' })) || '').trim(); if (!text) return; await api(`/api/v1/tasks/${id}/tell`, { method: 'POST', body: JSON.stringify({ text }) }); return say('It hears this before its next step.'); }
      if (name === 'stop' && !await AgentoodleUI.confirm('Stop this job?', { title: 'Stop job', confirmLabel: 'Stop job', danger: true })) return;
      if (name === 'delete') { if (!await AgentoodleUI.confirm('Delete this run? This cannot be undone.', { title: 'Delete run', confirmLabel: 'Delete', danger: true })) return; await api(`/api/v1/tasks/${id}`, { method: 'DELETE' }); close(); return window.AgentoodleJobs?.refresh(); }
      if (name === 'drop') { if (!await AgentoodleUI.confirm('Delete this plan? It will not run again; what it did stays.', { title: 'Delete plan', confirmLabel: 'Delete', danger: true })) return; await api(`/api/v1/schedules/${plan}`, { method: 'DELETE' }); close(); return window.AgentoodleJobs?.refresh(); }
      say('…');
      if (['pause', 'resume', 'stop', 'retry'].includes(name)) await post(`/api/v1/tasks/${id}/${name}`);
      if (name === 'run') await post(`/api/v1/jobs/${plan}/run`);
      if (name === 'on' || name === 'off') await post(`/api/v1/jobs/${plan}/enabled?enabled=${name === 'on'}`);
      if (name === 'leave') await post(`/api/v1/activities/${a.id.split(':')[1]}/stop`);
      if (name === 'flow') { const r = await post(`/api/v1/workflows/${a.id.split(':')[1]}/run`); window.AgentoodleJobs?.refresh(); return open(r.task_id); }
      await load(); say({ run: 'Started.', stop: 'Stopping.', retry: 'Started again.' }[name] || 'Done.');
      window.AgentoodleJobs?.refresh();
    } catch (error) { say(error.message); }
  }
  // What a job does while the panel is open: every step as it comes, and the panel anew when the job moves on.
  let soon;
  window.addEventListener('agentoodle:live', ({ detail: m }) => {
    if (m.k === 'all') Object.entries(m.jobs).forEach(([j, items]) => state.live.set(j, items.filter(i => i.k === 'step').map(i => i.t)));
    else if (m.k === 'step') { const l = state.live.get(m.j) || []; l.push(m.t); state.live.set(m.j, l); }
    else if (m.k === 'over') setTimeout(() => state.live.delete(m.j), 60000);
    if (byId('exDrawer').hidden || !state.card) return;
    if (m.k === 'step' && m.j === state.run && byId('exDoing')) byId('exDoing').innerHTML = doing();
    if (m.k === 'board' && state.tab === 'job' && (!m.j || m.j === state.run || !state.run) && !byId('exBody').contains(document.activeElement?.matches('input,textarea') ? document.activeElement : null)) { clearTimeout(soon); soon = setTimeout(load, 120); }
  });

  const pre = (label, value) => value == null || value === '' ? '' : `<details class="ex-io"><summary>${label}</summary><pre class="md-code"><code>${esc(typeof value === 'string' ? value : JSON.stringify(value, null, 2)).slice(0, 8000)}</code></pre></details>`;

  function stepsHtml(d) {
    const kinds = ['all', ...new Set(d.steps.map(s => s.kind))];
    const steps = d.steps.filter(s => state.stepFilter === 'all' || s.kind === state.stepFilter);
    return `<div class="seg ex-filter">${kinds.map(k => `<button type="button" data-step-filter="${k}" class="${state.stepFilter === k ? 'active' : ''}">${k === 'all' ? 'All' : `${KIND_ICON[k] || ''} ${k}`}</button>`).join('')}</div>
      <ol class="ex-steps">${steps.map((s, i) => `
        <li class="ex-step k-${esc(s.kind)} lvl-${esc(s.level)}">
          <span class="ex-step-icon">${KIND_ICON[s.kind] || '•'}</span>
          <div class="ex-step-body">
            <div class="ex-step-head"><strong>${esc(s.title)}</strong><time>${esc(formatTime(s.at))}${s.offset_s != null ? ` · +${s.offset_s}s` : ''}</time></div>
            <div class="ex-step-meta"><code>${esc(s.type)}</code>${s.agent ? ` · ${s.agent_id ? `<a href="#" data-agent="${esc(s.agent_id)}">${esc(s.agent)}</a>` : esc(s.agent)}` : ''}${s.tool ? ` · ${s.server === 'built-in' ? 'built-in' : `MCP ${esc(s.server)}`} · <code>${esc(short(s.tool))}</code>` : ''}${s.metrics ? ` · ${esc(s.metrics.model || '')} · ${s.metrics.total_tokens || 0} tok · ${Math.round(s.metrics.latency_ms || 0)} ms` : ''}${s.trace_id ? ` · <span class="ex-trace" title="OpenTelemetry trace id">trace ${esc(s.trace_id.slice(0, 12))}</span>` : ''}</div>
            ${s.thinking ? pre('Reasoning (model thinking)', s.thinking) : ''}
            ${s.input != null ? pre('Input', s.input) : ''}
            ${s.output ? pre(s.kind === 'model' ? 'Model output' : 'Result', s.output) : ''}
            ${!s.input && !s.output && !s.thinking && s.details && Object.keys(s.details).filter(k => !['trace_id', 'span_id'].includes(k)).length ? pre('Details', s.details) : ''}
          </div></li>`).join('') || '<li class="empty-note">No steps recorded.</li>'}</ol>`;
  }

  function renderDetail() {
    const d = state.detail;
    const t = d.trigger || {};
    byId('exTitle').textContent = d.title;
    byId('exSub').innerHTML = `${chip(d.status)} ${TRIG_ICON[t.type] || ''} ${esc(t.label)}${t.detail ? ` · ${esc(t.detail)}` : ''} · by ${esc(t.by || 'user')} · ${esc(dur(d.started_at, d.finished_at))}${d.leader ? ` · by ${esc(d.leader.name)}` : ''}`;
    tabs();
    let html = '';
    if (state.tab === 'steps') {
      html = `<div class="trace-grid">
        <div><span>Request</span><strong>${esc(d.prompt)}</strong></div>
        <div><span>Triggered by</span><strong>${esc(t.label)} · ${esc(t.by || 'user')}</strong></div>
        <div><span>Steps recorded</span><strong>${d.steps.length}</strong></div>
        <div><span>OpenTelemetry traces</span><strong>${d.trace_ids.length ? d.trace_ids.map(x => `<code>${esc(x.slice(0, 16))}</code>`).join(' ') : 'none (tracing off when this ran)'}</strong></div>
      </div>${d.error ? `<div class="chat-error">${esc(d.error)}</div>` : ''}${stepsHtml(d)}`;
    } else if (state.tab === 'agents' && (d.nodes || []).length) {
      const ex = d.execution;
      const names = Object.fromEntries(d.nodes.map(n => [n.key, n.name || n.key]));
      const counts = d.nodes.reduce((acc, n) => { acc[n.state] = (acc[n.state] || 0) + 1; return acc; }, {});
      const live = ['running', 'queued'].includes(d.status);
      const rule = n => ({ all_success: 'all succeed', any_success: 'any succeeds', all_complete: 'partial OK' }[n.mode] || (n.depends_on.length ? 'default' : '—'));
      html = `<div class="trace-grid">
          <div><span>Outcome</span><strong>${ex ? chip(ex.outcome === 'success' ? 'completed' : ex.outcome === 'partial' ? 'retrying' : 'failed') + ' ' + esc(ex.outcome) : esc(d.status)}</strong></div>
          <div><span>Agent states</span><strong>${Object.entries(counts).map(([k, v]) => `${chip(k)} ${v}`).join(' ')}</strong></div>
        </div>
        <table class="trace-table ex-nodes"><thead><tr><th>Agent</th><th>State</th><th>Tries</th><th>Waits for</th><th>Rule</th><th>Why / error</th><th></th></tr></thead><tbody>${d.nodes.map(n => `
        <tr><td>${esc(n.name || n.key)}${n.parent ? '' : ' <span class="ln-badge">main</span>'}</td><td>${chip(n.state)}</td><td>${n.attempts || 0}${n.model ? ` <small>${esc(n.model)}</small>` : ''}</td>
          <td>${n.depends_on.map(k => esc(names[k] || k)).join(', ') || '—'}${n.optional.length ? `<br><small>optional: ${n.optional.map(k => esc(names[k] || k)).join(', ')}</small>` : ''}${n.condition ? `<br><small>if ${esc(names[n.condition.node] || n.condition.node)} ${esc(n.condition.op || 'succeeded')} ${esc(n.condition.value || '')}</small>` : ''}</td>
          <td>${esc(rule(n))}</td><td><small>${esc(n.error || n.reason || '')}</small></td>
          <td>${live && !['succeeded', 'failed', 'timed_out', 'blocked', 'skipped', 'cancelled'].includes(n.state) && !n.cancel_requested ? `<button class="small-button danger" data-node-cancel="${esc(n.key)}">Cancel</button>` : ''}</td></tr>`).join('')}</tbody></table>`;
    } else if (state.tab === 'agents') {
      html = `<table class="trace-table"><thead><tr><th>Agent</th><th>Role</th><th>Reports to</th><th>Lifecycle</th><th>Status</th></tr></thead><tbody>${d.agents.map(a => `
        <tr><td class="with-face">${AgentoodleFace.html({ key: a.id, name: a.name }, 'tiny')}<a href="#" data-agent="${esc(a.id)}">${esc(a.name)}</a>${d.leader && d.leader.id === a.id ? ' <span class="ln-badge">main</span>' : ''}</td><td>${esc(a.role)}</td><td>${esc(a.parent || '—')}</td><td>${esc(a.lifecycle)}</td><td>${chip(a.status)}</td></tr>`).join('')}</tbody></table>`;
    } else if (state.tab === 'approvals') {
      html = d.approvals.length ? `<table class="trace-table"><thead><tr><th>Tool</th><th>Agent</th><th>Status</th><th>Requested</th><th>Decided</th></tr></thead><tbody>${d.approvals.map(a => `
        <tr><td><code>${esc(short(a.tool))}</code></td><td>${esc(a.agent || '—')}</td><td>${chip(a.status === 'approved' ? 'granted' : a.status)}</td><td>${esc(a.requested_by)} · ${esc(formatDate(a.created_at))}</td><td>${a.decided_at ? `${esc(a.decided_by || 'user')} · ${esc(formatDate(a.decided_at))}` : '—'}</td></tr>`).join('')}</tbody></table>` : '<p class="empty-note">This run needed no permissions.</p>';
    } else if (state.tab === 'audit') {
      html = d.audit.length ? `<table class="trace-table ex-audit"><thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Resource</th><th>Details</th></tr></thead><tbody>${d.audit.map(a => `
        <tr><td>${esc(formatTime(a.at))}</td><td>${esc(a.actor)}</td><td><code>${esc(a.action)}</code></td><td>${esc(a.resource)}</td><td><details><summary>view</summary><pre class="md-code"><code>${esc(JSON.stringify(a.details, null, 2).slice(0, 3000))}</code></pre></details></td></tr>`).join('')}</tbody></table>` : '<p class="empty-note">No audit records.</p>';
    }
    const resumable = ['failed', 'cancelled', 'blocked'].includes(d.status) || (d.status === 'completed' && d.execution?.outcome === 'partial');
    byId('exBody').innerHTML = `${html}<div class="drawer-actions"><button class="small-button" data-ex-refresh>Refresh</button>${resumable && (d.nodes || []).length ? '<button class="small-button success" data-ex-resume title="Re-run only the agents that did not succeed">Resume from checkpoint</button>' : ''}<button class="small-button" data-ex-go-lineage>Open in Lineage</button>${(d.nodes || []).length ? '<button class="small-button" data-ex-save-wf title="Save this job as a reusable workflow">Save as workflow</button>' : ''}</div>`;
    const body = byId('exBody');
    body.querySelectorAll('[data-agent]').forEach(a => a.addEventListener('click', e => { e.preventDefault(); window.openAgentTrace?.(a.dataset.agent); }));
    body.querySelectorAll('[data-step-filter]').forEach(b => b.addEventListener('click', () => { state.stepFilter = b.dataset.stepFilter; renderDetail(); }));
    body.querySelector('[data-ex-refresh]').addEventListener('click', load);
    body.querySelectorAll('[data-node-cancel]').forEach(b => b.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm(`Cancel ${b.dataset.nodeCancel}? Agents that depend on it are cancelled too; the rest of the job continues.`, { title: 'Cancel agent', confirmLabel: 'Cancel agent', danger: true })) return;
      try { await api(`/api/v1/executions/${state.run}/nodes/${encodeURIComponent(b.dataset.nodeCancel)}/cancel`, { method: 'POST' }); await load(); }
      catch (error) { alert(error.message); }
    }));
    body.querySelector('[data-ex-save-wf]')?.addEventListener('click', async () => {
      const name = await AgentoodleUI.prompt('Name for the saved workflow', d.title || '', { title: 'Save workflow', confirmLabel: 'Save' });
      if (name === null) return;
      try { const wf = await api(`/api/v1/workflows/from-task/${state.run}?name=${encodeURIComponent(name)}`, { method: 'POST' }); close(); navigate('workflows'); window.AgentoodleWorkflows?.openBuilder(await api(`/api/v1/workflows/${wf.id}`)); }
      catch (error) { alert(error.message); }
    });
    body.querySelector('[data-ex-resume]')?.addEventListener('click', async () => {
      try { const r = await api(`/api/v1/executions/${state.run}/resume`, { method: 'POST' }); alert(`Resumed: ${r.restored} agent(s) restored, ${r.to_run} to run.`); await load(); }
      catch (error) { alert(error.message); }
    });
    body.querySelector('[data-ex-go-lineage]').addEventListener('click', () => { const id = state.run; close(); window.AgentoodleLineage?.selectJob(id); navigate('lineage'); });
  }

  byId('exClose').addEventListener('click', close);
  byId('exDrawer').addEventListener('click', e => { if (e.target.id === 'exDrawer') close(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !byId('exDrawer').hidden) close(); });
  byId('exTabs').addEventListener('click', e => { const b = e.target.closest('[data-ex-tab]'); if (!b) return; state.tab = b.dataset.exTab; tabs(); if (state.tab !== 'job' && state.detail) renderDetail(); load(); });
  byId('exBody').addEventListener('click', async e => {
    const b = e.target.closest('[data-ex-act],[data-ex-card],[data-ex-option]');
    if (!b) return;
    if (b.dataset.exCard) return openCard(b.dataset.exCard);
    if (b.dataset.exAct) return act(b.dataset.exAct);
    b.disabled = true;
    try { await api(`/api/v1/activities/${state.about.id.split(':')[1]}/answer`, { method: 'POST', body: JSON.stringify({ option: Number(b.dataset.exOption) }) }); close(); window.AgentoodleJobs?.refresh(); }
    catch (error) { b.disabled = false; b.textContent = error.message; }
  });
  window.AgentoodleExecutions = { open, openCard };
})();
