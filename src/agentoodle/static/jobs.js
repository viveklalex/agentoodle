// ---------------------------------------------------------------------------
// Jobs page: running & recent runs (with nested sub-jobs), job definitions of
// every kind (manual, scheduled, 24/7, after other jobs), new job, agent groups.
// ---------------------------------------------------------------------------
(() => {
  const esc = v => escapeHtml(v ?? '');
  const byId = id => document.getElementById(id);
  const state = { tab: 'runs', timer: null, data: null };
  const KIND = { manual: 'Manual', schedule: 'Scheduled', continuous: '24/7', after: 'After other jobs', reminder: 'Reminder' };
  const ACTIVE = new Set(['queued', 'planning', 'running', 'retrying', 'awaiting_approval', 'cancel_requested']);
  const when = d => d ? new Date(d).toLocaleString() : '';

  async function refresh() {
    const root = byId('jbRoot');
    if (!root) return;
    root.querySelectorAll('[data-jb-tab]').forEach(b => b.classList.toggle('active', b.dataset.jbTab === state.tab));
    const body = byId('jbBody');
    try {
      if (state.tab === 'groups') return await groups(body);
      if (state.tab === 'new') return await newJob(body);
      state.data = await api('/api/v1/jobs');
      if (state.tab === 'defs') defs(body); else runs(body);
    } catch (e) { body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
    clearTimeout(state.timer);
    if (state.tab === 'runs' && currentRouteIs('jobs')) state.timer = setTimeout(refresh, 5000);
  }
  const currentRouteIs = r => (location.hash.match(/^#\/([\w-]+)/) || [])[1] === r;

  function runs(body) {
    const all = state.data.recent_runs || [];
    const top = all.filter(r => !r.parent_task_id);
    const kids = id => all.filter(r => r.parent_task_id === id);
    const row = (r, depth) => `
      <div class="jb-run" style="margin-left:${depth * 22}px">
        <span class="pill ${ACTIVE.has(r.status) ? 'live' : r.status === 'completed' ? 'ok' : r.status === 'failed' ? 'danger' : ''}">${esc(r.status)}</span>
        <span class="jb-trigger muted small">${esc(depth ? 'sub-job' : r.trigger || 'job')}</span>
        <span class="jb-prompt">${esc(r.prompt)}</span>
        <span class="muted small">${esc(when(r.created_at))}</span>
        <button class="small-button" data-jb-open="${esc(r.id)}">Open</button>
      </div>${kids(r.id).map(k => row(k, depth + 1)).join('')}`;
    const active = top.filter(r => ACTIVE.has(r.status));
    const rest = top.filter(r => !ACTIVE.has(r.status));
    body.innerHTML = `
      <h4>Running now (${active.length})</h4>${active.map(r => row(r, 0)).join('') || '<p class="muted">Nothing running.</p>'}
      <h4>Recent</h4>${rest.slice(0, 40).map(r => row(r, 0)).join('') || '<p class="muted">No jobs yet. Ask in Chat or create one under New job.</p>'}`;
    body.querySelectorAll('[data-jb-open]').forEach(b => b.onclick = () => {
      location.hash = '#/executions'; setTimeout(() => window.AgentoodleExecutions?.open(b.dataset.jbOpen), 50);
    });
  }

  function defs(body) {
    const list = state.data.definitions || [];
    body.innerHTML = list.map(d => `
      <article class="ap-card">
        <header><b>${esc(d.name)}</b> <span class="pill">${esc(KIND[d.kind] || d.kind)}</span>
          ${d.enabled ? '' : '<span class="pill">paused</span>'}
          <span class="muted small">${d.kind === 'schedule' ? esc(d.cron || '') + (d.next_run_at ? ' · next ' + esc(when(d.next_run_at)) : '') : ''}
          ${d.kind === 'continuous' ? `restarts ${esc(d.trigger.gap_seconds)}s after each run` : ''}
          ${d.kind === 'after' ? `after ${esc(d.trigger.mode)} of: ${esc(d.after_names.join(', '))}` : ''}</span></header>
        <p class="small">${esc(d.prompt)}</p>
        <div class="small muted">Last runs: ${d.runs.map(r => `<span class="pill">${esc(r.status)}</span>`).join(' ') || 'none'}</div>
        <div class="row-actions"><button class="small-button" data-jb-run="${esc(d.id)}">Run now</button>
          <button class="small-button" data-jb-toggle="${esc(d.id)}" data-on="${d.enabled ? 0 : 1}">${d.enabled ? 'Pause' : 'Resume'}</button></div>
      </article>`).join('') || '<p class="empty-note">No job definitions yet.</p>';
    body.querySelectorAll('[data-jb-run]').forEach(b => b.onclick = async () => { await api(`/api/v1/jobs/${b.dataset.jbRun}/run`, { method: 'POST' }); state.tab = 'runs'; refresh(); });
    body.querySelectorAll('[data-jb-toggle]').forEach(b => b.onclick = async () => { await api(`/api/v1/jobs/${b.dataset.jbToggle}/enabled?enabled=${b.dataset.on === '1'}`, { method: 'POST' }); refresh(); });
  }

  async function newJob(body) {
    const [data, grp] = await Promise.all([api('/api/v1/jobs'), api('/api/v1/jobs/groups/all')]);
    const opts = (data.definitions || []).map(d => `<option value="${esc(d.id)}">${esc(d.name)}</option>`).join('');
    body.innerHTML = `
      <form id="jbForm" class="jb-form">
        <label>Name <input name="name" required placeholder="Competitor watch"></label>
        <label>What should the agents do? <textarea name="prompt" rows="4" required placeholder="Research our 5 main competitors' prices and summarise changes"></textarea></label>
        <label>When does it run?
          <select name="kind">
            <option value="manual">Only when I start it (or an agent does)</option>
            <option value="schedule">On a schedule</option>
            <option value="continuous">24/7 (start again after each run)</option>
            <option value="after">After other jobs finish</option>
          </select></label>
        <div data-show="schedule" hidden><label>Cron <input name="cron" placeholder="0 9 * * 1-5"></label>
          <label>Time zone <input name="timezone" value="${esc(Intl.DateTimeFormat().resolvedOptions().timeZone)}"></label></div>
        <div data-show="continuous" hidden><label>Pause between runs (seconds) <input name="gap_seconds" type="number" value="300" min="30"></label></div>
        <div data-show="after" hidden><label>Waits for <select name="after" multiple size="5">${opts}</select></label>
          <label><select name="after_mode"><option value="all">all of them</option><option value="any">any of them</option></select></label>
          <label><select name="after_need"><option value="succeeded">only when they succeed</option><option value="completed">whenever they finish</option></select></label></div>
        <label>Agent group (optional) <select name="group_id"><option value="">none</option>${grp.map(g => `<option value="${esc(g.id)}">${esc(g.name)}</option>`).join('')}</select></label>
        <p class="hint">The agents are planned once now and reused by every run. Patterns (parallel, sub-agents, review loops, routing, sub-jobs) are chosen by the planner from what the job needs.</p>
        <button class="button primary" type="submit">Create job</button> <span id="jbMsg" class="small"></span>
      </form>`;
    const form = body.querySelector('#jbForm');
    const sync = () => form.querySelectorAll('[data-show]').forEach(d => { d.hidden = d.dataset.show !== form.kind.value; });
    form.kind.onchange = sync; sync();
    form.onsubmit = async ev => {
      ev.preventDefault();
      const f = new FormData(form);
      const payload = { name: f.get('name'), prompt: f.get('prompt'), kind: f.get('kind'), cron: f.get('cron') || null,
        timezone: f.get('timezone') || 'UTC', gap_seconds: Number(f.get('gap_seconds') || 300), after: f.getAll('after'),
        after_mode: f.get('after_mode'), after_need: f.get('after_need'), group_id: f.get('group_id') || null };
      byId('jbMsg').textContent = 'Planning the agents…';
      try { await api('/api/v1/jobs', { method: 'POST', body: JSON.stringify(payload) }); state.tab = 'defs'; refresh(); }
      catch (e) { byId('jbMsg').textContent = e.message; }
    };
  }

  async function groups(body) {
    const [list, agents] = await Promise.all([api('/api/v1/jobs/groups/all'), api('/api/v1/agents')]);
    const pool = (Array.isArray(agents) ? agents : agents.items || []).filter(a => !a.is_system && a.status !== 'retired');
    body.innerHTML = `
      <p class="hint">Groups are lasting teams (for example explorers, researchers, doers). Jobs can reuse their members instead of creating new agents.</p>
      ${list.map(g => `<article class="ap-card"><header><b>${esc(g.name)}</b> <span class="muted small">${esc(g.purpose)}</span>
        <button class="small-button" data-jb-delgroup="${esc(g.id)}">Delete</button></header>
        <div class="small">${g.members.map(m => `<span class="pill">${esc(m.name)}</span>`).join(' ') || '<span class="muted">no members</span>'}</div></article>`).join('')}
      <form id="jbGroupForm" class="jb-form"><h4>New group</h4>
        <label>Name <input name="name" required></label><label>Purpose <input name="purpose"></label>
        <label>Members <select name="agents" multiple size="8">${pool.map(a => `<option value="${esc(a.id)}">${esc(a.name)} (${esc(a.role)})</option>`).join('')}</select></label>
        <button class="button" type="submit">Create group</button></form>`;
    body.querySelector('#jbGroupForm').onsubmit = async ev => {
      ev.preventDefault();
      const f = new FormData(ev.target);
      await api('/api/v1/jobs/groups', { method: 'POST', body: JSON.stringify({ name: f.get('name'), purpose: f.get('purpose'), agent_ids: f.getAll('agents') }) });
      refresh();
    };
    body.querySelectorAll('[data-jb-delgroup]').forEach(b => b.onclick = async () => {
      if (!confirm('Delete this group? The agents stay.')) return;
      await api(`/api/v1/jobs/groups/${b.dataset.jbDelgroup}`, { method: 'DELETE' }); refresh();
    });
  }

  document.addEventListener('DOMContentLoaded', () => {
    byId('jbRoot')?.querySelectorAll('[data-jb-tab]').forEach(b => b.addEventListener('click', () => { state.tab = b.dataset.jbTab; refresh(); }));
  });
  if (document.readyState !== 'loading') byId('jbRoot')?.querySelectorAll('[data-jb-tab]').forEach(b => b.addEventListener('click', () => { state.tab = b.dataset.jbTab; refresh(); }));
  window.AgentoodleJobs = { refresh };
  // Opened directly on #/jobs: app.js routed before this script loaded, so load now.
  if (/^#\/jobs/.test(location.hash)) setTimeout(() => refresh().catch(console.warn), 0);
})();
