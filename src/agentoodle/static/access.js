// ---------------------------------------------------------------------------
// Access page tabs: agents & grants (delegation chains, revoke, stop), folder
// rules (allow / deny per folder, per agent), live activity, and the checks.
// The approvals inbox tabs live in approvals.js; both render into #apBody.
// ---------------------------------------------------------------------------
(() => {
  const esc = v => escapeHtml(v ?? '');
  const OPS = ['read', 'create', 'modify', 'delete', 'move', 'execute'];
  let agentsCache = [];

  async function reload() { await window.AgentoodleApprovals?.refresh(); }

  async function grants(body) {
    const data = await api('/api/v1/access');
    agentsCache = data.agents || [];
    const byId = Object.fromEntries(agentsCache.map(a => [a.id, a]));
    const grantOwner = {};
    agentsCache.forEach(a => (a.grants || []).forEach(g => { grantOwner[g.id] = a.name; }));
    const rows = agentsCache.map(a => {
      const parent = a.parent_agent_id ? byId[a.parent_agent_id]?.name || 'another agent' : null;
      const grantsHtml = (a.grants || []).map(g => `
        <li><code>${esc(g.type)}</code> <b>${esc(g.name)}</b>
          <span class="muted small">${g.delegated_from ? `from ${esc(grantOwner[g.delegated_from] || 'parent')}` : `by ${esc(g.granted_by)}`}${g.expires_at ? ` · until ${esc(new Date(g.expires_at).toLocaleString())}` : ''}</span>
          <button class="small-button danger" data-acc-revoke="${esc(g.id)}" title="Also revokes everything delegated from it">Revoke</button></li>`).join('');
      return `<article class="ap-card">
        <header><b>${esc(a.name)}</b> <span class="pill">${esc(a.status)}</span>${a.is_system ? ' <span class="pill">main agent · holds every tool</span>' : ''}
          ${parent ? `<span class="muted small"> · child of ${esc(parent)}</span>` : ''}</header>
        ${a.is_system ? '<p class="muted small">Tools it hands to child agents become the roots of their grants.</p>' :
          `<ul class="acc-grants">${grantsHtml || '<li class="muted">No grants</li>'}</ul>
          <div class="row-actions"><button class="small-button" data-acc-revoke-all="${esc(a.id)}">Revoke all access</button>
          ${a.status === 'paused' ? `<button class="small-button" data-acc-resume="${esc(a.id)}">Resume</button>` :
            `<button class="small-button danger" data-acc-stop="${esc(a.id)}">Stop agent and its children</button>`}</div>`}
      </article>`;
    }).join('');
    body.innerHTML = `<p class="hint">A child agent can only receive grants its parent holds. Revoking a grant also removes every grant delegated from it.</p>${rows || '<p class="empty-note">No agents with access yet.</p>'}`;
    body.querySelectorAll('[data-acc-revoke]').forEach(b => b.onclick = () => post(`/api/v1/access/grants/${b.dataset.accRevoke}/revoke`, 'Revoke this grant and everything delegated from it?'));
    body.querySelectorAll('[data-acc-revoke-all]').forEach(b => b.onclick = () => post(`/api/v1/access/agents/${b.dataset.accRevokeAll}/revoke`, 'Take every grant away from this agent and its children?'));
    body.querySelectorAll('[data-acc-stop]').forEach(b => b.onclick = () => post(`/api/v1/access/agents/${b.dataset.accStop}/stop`, 'Stop this agent and all its child agents, and revoke their access?'));
    body.querySelectorAll('[data-acc-resume]').forEach(b => b.onclick = () => post(`/api/v1/access/agents/${b.dataset.accResume}/resume`));
  }

  async function post(path, confirmText) {
    if (confirmText && !await AgentoodleUI.confirm(confirmText, { danger: true })) return;
    try { await api(path, { method: 'POST', body: JSON.stringify({ reason: 'from Access page' }) }); await reload(); }
    catch (e) { alert(e.message); }
  }

  async function folders(body) {
    const [data, ov] = await Promise.all([api('/api/v1/access/folders'), agentsCache.length ? null : api('/api/v1/access')]);
    if (ov) agentsCache = ov.agents || [];
    const name = id => id ? (agentsCache.find(a => a.id === id)?.name || 'one agent') : 'all agents';
    const rules = (data.grants || []).map(g => `<tr>
        <td><span class="pill ${g.mode === 'deny' ? 'danger' : ''}">${esc(g.mode)}</span></td><td><code>${esc(g.path)}</code></td>
        <td>${esc((g.ops || []).join(', '))}</td><td>${esc(name(g.agent_id))}</td>
        <td class="muted small">${g.expires_at ? esc(new Date(g.expires_at).toLocaleString()) : 'no expiry'}</td>
        <td><button class="small-button" data-acc-rm="${esc(g.id)}">Remove</button></td></tr>`).join('');
    body.innerHTML = `
      <p class="hint">Deny rules always win and no approval overrides them. Allow rules let agents do the listed operations under a folder without asking each time. Reading anywhere is allowed unless a deny rule covers it (set FS_READ_SCOPE=rules to allow reading only where an allow rule says "read").</p>
      <form id="accFolderForm" class="acc-form">
        <input name="path" placeholder="C:\\Users\\you\\Documents\\Project" required>
        <select name="mode"><option value="allow">allow</option><option value="deny">deny</option></select>
        <span>${OPS.map(o => `<label><input type="checkbox" name="op" value="${o}" ${o === 'read' ? 'checked' : ''}> ${o}</label>`).join(' ')}</span>
        <select name="agent"><option value="">all agents</option>${agentsCache.filter(a => !a.is_system).map(a => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join('')}</select>
        <input name="hours" type="number" min="0" step="1" placeholder="hours (empty = forever)">
        <button class="small-button" type="submit">Add rule</button>
      </form>
      <table class="data-table"><thead><tr><th>Rule</th><th>Folder</th><th>Operations</th><th>Applies to</th><th>Expires</th><th></th></tr></thead>
      <tbody>${rules || '<tr><td colspan="6" class="muted">No folder rules yet.</td></tr>'}</tbody></table>
      <h4>Recent file decisions</h4>
      <ul class="small">${(data.recent || []).slice(0, 20).map(d => `<li>${d.approved ? '✓' : '✕'} ${esc(d.op)} <code>${esc(d.target)}</code> <span class="muted">${esc(d.agent)}</span></li>`).join('') || '<li class="muted">None</li>'}</ul>`;
    body.querySelector('#accFolderForm').onsubmit = async ev => {
      ev.preventDefault();
      const f = new FormData(ev.target);
      const payload = { path: f.get('path'), mode: f.get('mode'), ops: f.getAll('op'), agent_id: f.get('agent') || null,
                        hours: f.get('hours') ? Number(f.get('hours')) : null };
      try { await api('/api/v1/access/folders', { method: 'POST', body: JSON.stringify(payload) }); await reload(); }
      catch (e) { alert(e.message); }
    };
    body.querySelectorAll('[data-acc-rm]').forEach(b => b.onclick = async () => {
      try { await api(`/api/v1/access/folders/${b.dataset.accRm}`, { method: 'DELETE' }); await reload(); } catch (e) { alert(e.message); }
    });
  }

  async function activity(body) {
    const rows = await api('/api/v1/access/activity?limit=150');
    body.innerHTML = `<p class="hint">The latest tool calls by every agent, with the files and folders they touched.</p>
      <table class="data-table"><thead><tr><th>When</th><th>Agent</th><th>Tool</th><th>Files / folders</th><th>Result</th></tr></thead><tbody>
      ${rows.map(r => `<tr><td class="small">${esc(new Date(r.at).toLocaleTimeString())}</td><td>${esc(r.agent)}</td><td><code>${esc(r.tool)}</code></td>
        <td class="small">${(r.paths || []).map(p => `<code>${esc(p)}</code>`).join('<br>')}</td><td class="small">${esc(r.event.replace('tool.', ''))}</td></tr>`).join('') ||
        '<tr><td colspan="5" class="muted">No tool calls yet.</td></tr>'}</tbody></table>`;
  }

  async function checks(body) {
    const data = await api('/api/v1/access');
    body.innerHTML = `<p class="hint">Every tool call passes these checks in order. When one blocks a call, the agent's message names it.</p>
      <ol class="acc-checks">${(data.checks || []).map(c => `<li><b>${esc(c.check)}</b> — ${esc(c.what)}
        ${c.kill_switch ? ' <span class="pill danger">kill switch ON</span>' : ''}
        ${c.mode ? ` <span class="pill">mode: ${esc(c.mode)}</span>` : ''}
        ${c.reachable === false ? ` <span class="pill danger">down</span> <span class="small">${esc(c.note || '')}</span>` : c.reachable ? ' <span class="pill">up</span>' : ''}</li>`).join('')}</ol>`;
  }

  window.AgentoodleAccess = { tabs: { grants, folders, activity, checks } };
})();
