// ---------------------------------------------------------------------------
// Executions — every job run with trigger, leader, agents, tools, and a full
// step-by-step trace (decision → plan → approvals → model calls with reasoning →
// tool calls with input/output → memory → result), plus the audit log.
// Depends on app.js helpers: api, escapeHtml, formatDate, formatTime, navigate.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(named(v));
  const state = { rows: [], detail: null, tab: 'steps', open: null, busy: false, stepFilter: 'all' };
  const chip = s => `<span class="status-chip s-${esc(String(s || '').replace(/[^a-z_]/gi, ''))}">${esc(String(s || '').replace(/_/g, ' '))}</span>`;
  const TRIG_ICON = { chat: '💬', workflow: '☰', cli: '⌨', schedule: '⏱', api: '⇄', mcp: '⚙', integration: '⇆', run_now: '▶' };
  const KIND_ICON = { decision: '⚖', plan: '☰', agent: '◉', model: '✳', tool: '⚙', permission: '🛡', memory: '◈', job: '▣', board: '▦', other: '•' };
  function dur(a, b) {
    if (!a) return '—';
    const s = Math.max(0, ((b ? new Date(b) : new Date()) - new Date(a)) / 1000);
    return s < 90 ? `${s.toFixed(s < 10 ? 1 : 0)}s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  }
  const compact = n => (n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n || 0));
  const short = t => String(t || '').split('__').pop();

  async function refresh() {
    if (state.busy || byId('executionsSection').hidden) return;
    state.busy = true;
    try {
      const p = new URLSearchParams({ limit: '150' });
      if (byId('exSearch').value.trim()) p.set('q', byId('exSearch').value.trim());
      if (byId('exStatus').value) p.set('status', byId('exStatus').value);
      if (byId('exTrigger').value) p.set('trigger', byId('exTrigger').value);
      state.rows = await api(`/api/v1/executions?${p}`);
      renderRows();
    } catch (error) {
      byId('exRows').innerHTML = `<tr><td colspan="10" class="widget-error">${esc(error.message)}</td></tr>`;
    } finally { state.busy = false; }
  }

  function renderRows() {
    byId('exCount').textContent = `${state.rows.length} runs`;
    byId('exRows').innerHTML = state.rows.length ? state.rows.map(r => {
      const t = r.trigger || {};
      const live = ['running', 'queued', 'awaiting_approval', 'scheduled', 'planning'].includes(r.status);
      return `<tr class="ex-row" data-ex="${esc(r.id)}">
        <td class="task-cell"><strong title="${esc(r.prompt)}">${esc(r.title)}</strong><small>${esc(r.id.slice(0, 8))}${r.schedule ? ` · ⏱ ${esc(r.schedule.description || r.schedule.cron || '')}` : ''}</small></td>
        <td><span class="ex-trig">${TRIG_ICON[t.type] || '•'} ${esc(t.label || t.type)}</span><small class="ex-sub">${esc(t.detail || `by ${t.by || 'user'}`)}</small></td>
        <td>${r.leader ? `<a href="#" data-agent="${esc(r.leader.id)}">${esc(r.leader.name)}</a>` : '<span class="muted">—</span>'}</td>
        <td><span title="${esc(r.agents.map(a => a.name).join(', '))}">${r.agents.length}</span><small class="ex-sub">${esc(r.agents.slice(0, 3).map(a => a.name).join(', '))}${r.agents.length > 3 ? '…' : ''}</small></td>
        <td>${r.tools_used.length ? r.tools_used.slice(0, 3).map(x => `<code class="ex-tool">${esc(short(x))}</code>`).join(' ') + (r.tools_used.length > 3 ? ` +${r.tools_used.length - 3}` : '') : '<span class="muted">none</span>'}<small class="ex-sub">${r.tool_calls} calls${r.tool_failures ? ` · <em class="bad">${r.tool_failures} failed</em>` : ''}</small></td>
        <td>${chip(r.status)}${r.pending_approvals ? `<small class="ex-sub warn">${r.pending_approvals} approvals waiting</small>` : ''}</td>
        <td>${dur(r.started_at, r.finished_at)}</td>
        <td>${compact(r.tokens)} tok<small class="ex-sub">${r.llm_calls} model calls</small></td>
        <td>${esc(formatDate(r.created_at))}</td>
        <td class="ex-actions"><button class="small-button" data-ex-open="${esc(r.id)}">Trace</button>
          <button class="small-button" data-ex-lineage="${esc(r.id)}">Lineage</button>
          ${['running', 'queued'].includes(r.status) ? `<button class="small-button" data-ex-hold="${esc(r.id)}" data-hold="pause">Pause</button>` : r.status === 'blocked' ? `<button class="small-button success" data-ex-hold="${esc(r.id)}" data-hold="resume">Resume</button>` : ''}
          ${live ? `<button class="small-button danger" data-ex-stop="${esc(r.id)}">Stop</button>` : `<button class="small-button danger" data-ex-del="${esc(r.id)}">Delete</button>`}</td></tr>`;
    }).join('') : '<tr><td colspan="10" class="empty-note">No executions match.</td></tr>';
    const root = byId('exRows');
    root.querySelectorAll('[data-ex-open]').forEach(b => b.addEventListener('click', e => { e.stopPropagation(); open(b.dataset.exOpen); }));
    root.querySelectorAll('.ex-row').forEach(tr => tr.addEventListener('click', e => { if (!e.target.closest('button,a')) open(tr.dataset.ex); }));
    root.querySelectorAll('[data-agent]').forEach(a => a.addEventListener('click', e => { e.preventDefault(); window.openAgentTrace?.(a.dataset.agent); }));
    root.querySelectorAll('[data-ex-lineage]').forEach(b => b.addEventListener('click', () => { window.AgentoodleLineage?.selectJob(b.dataset.exLineage); navigate('lineage'); }));
    root.querySelectorAll('[data-ex-hold]').forEach(b => b.addEventListener('click', async () => { try { await api(`/api/v1/tasks/${b.dataset.exHold}/${b.dataset.hold}`, { method: 'POST' }); refresh(); } catch (e) { alert(e.message); } }));
    root.querySelectorAll('[data-ex-stop]').forEach(b => b.addEventListener('click', async () => { if (!confirm('Stop this job?')) return; try { await api(`/api/v1/tasks/${b.dataset.exStop}/stop`, { method: 'POST' }); refresh(); } catch (e) { alert(e.message); } }));
    root.querySelectorAll('[data-ex-del]').forEach(b => b.addEventListener('click', async () => { if (!confirm('Delete this execution record? This cannot be undone.')) return; try { await api(`/api/v1/tasks/${b.dataset.exDel}`, { method: 'DELETE' }); refresh(); } catch (e) { alert(e.message); } }));
  }

  // ------------------------------------------------------------ detail drawer
  async function open(id) {
    state.open = id;
    state.tab = 'steps';
    byId('exDrawer').hidden = false;
    document.body.classList.add('drawer-open');
    byId('exTitle').textContent = 'Loading…';
    byId('exBody').innerHTML = '<p class="empty-note">Loading trace…</p>';
    await load();
  }
  async function load() {
    try { state.detail = await api(`/api/v1/executions/${state.open}`); renderDetail(); }
    catch (error) { byId('exBody').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }
  function close() { byId('exDrawer').hidden = true; document.body.classList.remove('drawer-open'); state.open = null; }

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
    document.querySelectorAll('[data-ex-tab]').forEach(b => b.classList.toggle('active', b.dataset.exTab === state.tab));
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
        <tr><td><a href="#" data-agent="${esc(a.id)}">${esc(a.name)}</a>${d.leader && d.leader.id === a.id ? ' <span class="ln-badge">main</span>' : ''}</td><td>${esc(a.role)}</td><td>${esc(a.parent || '—')}</td><td>${esc(a.lifecycle)}</td><td>${chip(a.status)}</td></tr>`).join('')}</tbody></table>`;
    } else if (state.tab === 'approvals') {
      html = d.approvals.length ? `<table class="trace-table"><thead><tr><th>Tool</th><th>Agent</th><th>Status</th><th>Requested</th><th>Decided</th></tr></thead><tbody>${d.approvals.map(a => `
        <tr><td><code>${esc(short(a.tool))}</code></td><td>${esc(a.agent || '—')}</td><td>${chip(a.status === 'approved' ? 'granted' : a.status)}</td><td>${esc(a.requested_by)} · ${esc(formatDate(a.created_at))}</td><td>${a.decided_at ? `${esc(a.decided_by || 'user')} · ${esc(formatDate(a.decided_at))}` : '—'}</td></tr>`).join('')}</tbody></table>` : '<p class="empty-note">This run needed no permissions.</p>';
    } else if (state.tab === 'audit') {
      html = d.audit.length ? `<table class="trace-table ex-audit"><thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Resource</th><th>Details</th></tr></thead><tbody>${d.audit.map(a => `
        <tr><td>${esc(formatTime(a.at))}</td><td>${esc(a.actor)}</td><td><code>${esc(a.action)}</code></td><td>${esc(a.resource)}</td><td><details><summary>view</summary><pre class="md-code"><code>${esc(JSON.stringify(a.details, null, 2).slice(0, 3000))}</code></pre></details></td></tr>`).join('')}</tbody></table>` : '<p class="empty-note">No audit records.</p>';
    } else if (state.tab === 'output') {
      html = d.final_output ? `<div class="msg-text">${typeof window.renderMarkdown === 'function' ? window.renderMarkdown(d.final_output) : `<pre class="md-code"><code>${esc(d.final_output)}</code></pre>`}</div>` : '<p class="empty-note">No final output yet.</p>';
    }
    const resumable = ['failed', 'cancelled', 'blocked'].includes(d.status) || (d.status === 'completed' && d.execution?.outcome === 'partial');
    byId('exBody').innerHTML = `${html}<div class="drawer-actions"><button class="small-button" data-ex-refresh>Refresh</button>${resumable && (d.nodes || []).length ? '<button class="small-button success" data-ex-resume title="Re-run only the agents that did not succeed">Resume from checkpoint</button>' : ''}<button class="small-button" data-ex-go-lineage>Open in Lineage</button>${(d.nodes || []).length ? '<button class="small-button" data-ex-save-wf title="Save this job as a reusable workflow">Save as workflow</button>' : ''}</div>`;
    const body = byId('exBody');
    body.querySelectorAll('[data-agent]').forEach(a => a.addEventListener('click', e => { e.preventDefault(); window.openAgentTrace?.(a.dataset.agent); }));
    body.querySelectorAll('[data-step-filter]').forEach(b => b.addEventListener('click', () => { state.stepFilter = b.dataset.stepFilter; renderDetail(); }));
    body.querySelector('[data-ex-refresh]').addEventListener('click', load);
    body.querySelectorAll('[data-node-cancel]').forEach(b => b.addEventListener('click', async () => {
      if (!confirm(`Cancel ${b.dataset.nodeCancel}? Agents that depend on it are cancelled too; the rest of the job continues.`)) return;
      try { await api(`/api/v1/executions/${state.open}/nodes/${encodeURIComponent(b.dataset.nodeCancel)}/cancel`, { method: 'POST' }); await load(); }
      catch (error) { alert(error.message); }
    }));
    body.querySelector('[data-ex-save-wf]')?.addEventListener('click', async () => {
      const name = prompt('Name for the saved workflow', d.title || '');
      if (name === null) return;
      try { const wf = await api(`/api/v1/workflows/from-task/${state.open}?name=${encodeURIComponent(name)}`, { method: 'POST' }); close(); navigate('workflows'); window.AgentoodleWorkflows?.openBuilder(await api(`/api/v1/workflows/${wf.id}`)); }
      catch (error) { alert(error.message); }
    });
    body.querySelector('[data-ex-resume]')?.addEventListener('click', async () => {
      try { const r = await api(`/api/v1/executions/${state.open}/resume`, { method: 'POST' }); alert(`Resumed: ${r.restored} agent(s) restored, ${r.to_run} to run.`); await load(); refresh(); }
      catch (error) { alert(error.message); }
    });
    body.querySelector('[data-ex-go-lineage]').addEventListener('click', () => { const id = state.open; close(); window.AgentoodleLineage?.selectJob(id); navigate('lineage'); });
  }

  byId('exClose').addEventListener('click', close);
  byId('exDrawer').addEventListener('click', e => { if (e.target.id === 'exDrawer') close(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !byId('exDrawer').hidden) close(); });
  document.querySelectorAll('[data-ex-tab]').forEach(b => b.addEventListener('click', () => { state.tab = b.dataset.exTab; renderDetail(); }));
  let timer;
  byId('exSearch').addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(refresh, 300); });
  ['exStatus', 'exTrigger'].forEach(id => byId(id).addEventListener('change', refresh));
  window.addEventListener('hashchange', () => { if (location.hash.startsWith('#/executions')) refresh(); });
  setInterval(() => { if (!document.hidden) refresh(); }, 5000);
  window.AgentoodleExecutions = { refresh, open };
  refresh();
})();
