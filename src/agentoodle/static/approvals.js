// ---------------------------------------------------------------------------
// Approvals inbox (human-in-the-loop reviews + tool requests), the reusable
// rule/schema library, output evaluations, and the per-agent settings dialog
// with "Human-in-the-Loop" and "Output Evaluation" tabs.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(named(v));
  const KIND = { hitl_tool: 'Tool call review', hitl_output: 'Output review (evaluation)', hitl_final: 'Final output sign-off',
                 tool_access: 'Tool access', tool_creation: 'New tool' };
  const OPS = ['eq', 'ne', 'lt', 'lte', 'gt', 'gte', 'contains', 'not_contains', 'in', 'not_in', 'exists', 'missing', 'matches'];
  const ACTIONS = ['require_approval', 'flag', 'retry', 'fail'];
  const state = { tab: 'pending', timer: null };
  const ago = d => { if (!d) return ''; const s = (Date.now() - new Date(d)) / 1000; return s < 60 ? `${Math.round(s)}s ago` : s < 3600 ? `${Math.round(s / 60)}m ago` : s < 86400 ? `${Math.round(s / 3600)}h ago` : new Date(d).toLocaleString(); };
  const left = d => { if (!d) return ''; const s = Math.round((new Date(d) - Date.now()) / 1000); if (s <= 0) return 'expiring'; return s < 120 ? `${s}s left` : s < 7200 ? `${Math.round(s / 60)}m left` : `${Math.round(s / 3600)}h left`; };

  // ----------------------------------------------------------------- inbox
  async function refresh() {
    const root = byId('apRoot');
    if (!root) return;
    root.querySelectorAll('[data-ap-tab]').forEach(b => b.classList.toggle('active', b.dataset.apTab === state.tab));
    renderRisk();                       // re-read every time: a setting loaded once went stale and showed approval as off
    const body = byId('apBody');
    try {
      if (state.tab === 'pending') await renderPending(body);
      else if (state.tab === 'history') await renderHistory(body);
      else if (state.tab === 'evaluations') await renderEvaluations(body);
      else if (window.AgentoodleAccess?.tabs[state.tab]) await window.AgentoodleAccess.tabs[state.tab](body);
      else await renderLibrary(body);
    } catch (error) { body.innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }

  function checksHtml(checks) {
    return `<ul class="ev-checks">${(checks || []).map(c => `<li class="${c.ok ? 'ok' : 'bad'}"><b>${c.ok ? '✓' : '✕'} ${esc(c.name)}</b> <span class="muted small">${esc(c.kind)}${!c.ok && c.action ? ` → ${esc(c.action)}` : ''}</span><div class="small">${esc(c.detail)}</div></li>`).join('')}</ul>`;
  }

  function reviewCard(item) {
    const p = item.payload || {};
    const isTool = item.request_type === 'hitl_tool';
    const editable = isTool ? JSON.stringify(p.arguments || {}, null, 2) : (p.output || '');
    return `<article class="ap-card hitl" data-id="${esc(item.id)}">
      <header><span class="ap-kind ${esc(item.request_type)}">${esc(KIND[item.request_type] || item.request_type)}</span>
        <span class="ap-due" title="${esc(item.expires_at)}">⏱ ${esc(left(item.expires_at))} · then ${esc(item.on_timeout || 'reject')}</span></header>
      <h4>${esc(item.agent_name)} <span class="muted small">· node ${esc(item.node_key || '—')}</span></h4>
      <p class="ap-why">${esc(item.description)}</p>
      ${p.instructions ? `<p class="ap-instr">Reviewer note: ${esc(p.instructions)}</p>` : ''}
      <p class="muted small">Job: ${esc((item.task_prompt || '').slice(0, 160))} · <a href="#/executions" data-open-task="${esc(item.task_id)}">open execution</a></p>
      ${p.evaluation ? `<details class="ap-eval" open><summary>Evaluation · score ${Number(p.evaluation.score ?? 0).toFixed(2)} · ${esc(p.evaluation.action)}</summary>${checksHtml(p.evaluation.checks)}</details>` : ''}
      <label class="ap-edit-label">${isTool ? `Arguments for <code>${esc(p.tool || item.resource_name)}</code>` : 'Output under review'}${p.allow_modify !== false ? ' — edit, then “Approve with changes”' : ''}</label>
      <textarea class="ap-edit ${isTool ? 'mono' : ''}" rows="${isTool ? 6 : 10}" ${p.allow_modify === false ? 'readonly' : ''}>${esc(editable)}</textarea>
      <input class="ap-reason" placeholder="Reason (optional, kept in the audit trail)">
      <div class="approval-actions">
        <button class="small-button approve-button" data-act="approve">Approve</button>
        ${p.allow_modify !== false ? '<button class="small-button primary" data-act="modify">Approve with changes</button>' : ''}
        <button class="small-button reject-button" data-act="reject">Reject</button>
        <button class="small-button ghost" data-act="history">History</button>
      </div>
      <div class="ap-history" hidden></div>
    </article>`;
  }

  function accessCard(item) {
    return `<article class="ap-card" data-id="${esc(item.id)}">
      <header><span class="ap-kind ${esc(item.request_type)}">${esc(KIND[item.request_type] || item.request_type)}</span><span class="muted small">${esc(ago(item.created_at))}</span></header>
      <h4>${esc(item.agent_name)}</h4><div class="approval-resource">${esc(item.resource_name)}</div>
      <p class="muted small">${esc((item.task_prompt || '').slice(0, 160))}</p>
      <div class="approval-actions"><button class="small-button approve-button" data-act="approve">Approve</button><button class="small-button reject-button" data-act="reject">Reject</button></div>
    </article>`;
  }

  async function renderPending(body) {
    const items = await api('/api/v1/approvals?status=pending&limit=200');
    const reviews = items.filter(i => i.is_hitl), access = items.filter(i => !i.is_hitl);
    updateBadge(items.length);
    body.innerHTML = `
      <div class="ap-summary"><div><b>${reviews.length}</b><span>human reviews</span></div><div><b>${access.length}</b><span>tool requests</span></div>
        ${access.length > 1 ? '<button class="small-button" id="apApproveAllAccess">Approve all tool requests</button>' : ''}</div>
      <h4 class="ws-h">Human-in-the-loop reviews</h4>
      <div class="ap-list">${reviews.map(reviewCard).join('') || '<div class="approval-empty"><span>✓</span><strong>Nothing to review</strong><small>Agents with a Human-in-the-Loop policy pause here before sensitive tool calls or when an output fails evaluation.</small></div>'}</div>
      <h4 class="ws-h">Tool access requests</h4>
      <div class="ap-grid">${access.map(accessCard).join('') || '<p class="empty-note">No tool requests waiting.</p>'}</div>`;
    body.querySelectorAll('.ap-card').forEach(card => card.querySelectorAll('[data-act]').forEach(btn => btn.addEventListener('click', () => act(card, btn.dataset.act, btn))));
    body.querySelectorAll('[data-open-task]').forEach(a => a.addEventListener('click', () => window.AgentoodleExecutions?.open?.(a.dataset.openTask)));
    byId('apApproveAllAccess')?.addEventListener('click', async () => {
      for (const item of access) { try { await api(`/api/v1/approvals/${item.id}/approve`, { method: 'POST', body: JSON.stringify({ actor: 'dashboard-user' }) }); } catch (e) { console.warn(e); } }
      refresh(); window.refreshApprovals?.();
    });
  }

  async function act(card, action, btn) {
    const id = card.dataset.id;
    const reason = card.querySelector('.ap-reason')?.value.trim() || null;
    if (action === 'history') {
      const box = card.querySelector('.ap-history');
      box.hidden = !box.hidden;
      if (!box.hidden) {
        const rows = await api(`/api/v1/approvals/${id}/history`);
        box.innerHTML = rows.map(r => `<div class="small"><b>${esc(r.action)}</b> by ${esc(r.actor)} · ${esc(ago(r.at))}${r.reason ? ` — ${esc(r.reason)}` : ''}</div>`).join('');
      }
      return;
    }
    btn.disabled = true;
    try {
      if (action === 'modify') {
        await api(`/api/v1/approvals/${id}/modify`, { method: 'POST', body: JSON.stringify({ modified: card.querySelector('.ap-edit').value, reason, actor: 'dashboard-user' }) });
      } else {
        await api(`/api/v1/approvals/${id}/${action}`, { method: 'POST', body: JSON.stringify({ actor: 'dashboard-user', reason }) });
      }
      card.classList.add('done');
      setTimeout(refresh, 250);
      window.refreshApprovals?.();
    } catch (error) { alert(error.message); btn.disabled = false; }
  }

  async function renderHistory(body) {
    const items = (await api('/api/v1/approvals?status=all&limit=150')).filter(i => i.status !== 'pending');
    body.innerHTML = `<table class="ap-table"><thead><tr><th>When</th><th>Type</th><th>Agent</th><th>Subject</th><th>Decision</th><th>By</th><th>Reason</th></tr></thead><tbody>
      ${items.map(i => `<tr><td>${esc(ago(i.decided_at || i.created_at))}</td><td>${esc(KIND[i.request_type] || i.request_type)}</td><td>${esc(i.agent_name)}</td><td><code>${esc(i.resource_name)}</code></td>
        <td><span class="ap-status ${esc(i.status)}">${esc(i.status.replace('_', ' '))}</span></td><td>${esc(i.decided_by || '')}</td><td class="small">${esc((i.decision_reason || '').slice(0, 140))}</td></tr>`).join('') || '<tr><td colspan="7" class="empty-note">No decisions yet.</td></tr>'}</tbody></table>`;
  }

  async function renderEvaluations(body) {
    const rows = await api('/api/v1/evaluations?limit=100');
    body.innerHTML = rows.length ? `<div class="ap-list">${rows.map(r => `<article class="ap-card ev ${r.passed ? 'pass' : 'fail'}">
      <header><span class="ap-status ${r.passed ? 'approved' : 'rejected'}">${r.passed ? 'passed' : esc(r.action)}</span><span class="muted small">score ${Number(r.score).toFixed(2)} · ${esc(ago(r.created_at))}</span></header>
      <h4>${esc(r.agent_name)} <span class="muted small">· node ${esc(r.node_key || '—')}</span></h4>${checksHtml(r.checks)}
      <details><summary class="small">Output</summary><pre class="ap-pre">${esc(r.output_preview)}</pre></details></article>`).join('')}</div>`
      : '<p class="empty-note">No evaluations yet. Configure Output Evaluation on an agent (Agents → ⚙ Settings) and run a job.</p>';
  }

  // ----------------------------------------------------------------- reusable library
  async function renderLibrary(body) {
    const rules = await api('/api/v1/evaluation-rules');
    body.innerHTML = `
      <p class="muted">Reusable schemas and business rules. Attach them to any agent's Output Evaluation tab; editing one here updates every agent that uses it.</p>
      <div class="ap-grid">${rules.map(r => `<article class="ap-card"><header><span class="ap-kind ${r.kind === 'schema' ? 'hitl_output' : 'tool_access'}">${r.kind === 'schema' ? 'Schema' : 'Business rule'}</span><span class="muted small">used by ${r.used_by} agent(s)</span></header>
        <h4>${esc(r.name)}</h4><p class="small muted">${esc(r.description)}</p>
        ${r.kind === 'schema' ? `<pre class="ap-pre">${esc(JSON.stringify(r.definition, null, 2).slice(0, 600))}</pre>` : `<code>${esc(r.definition.field)} ${esc(r.definition.op)} ${esc(JSON.stringify(r.definition.value ?? ''))}</code> → <b>${esc(r.definition.action || 'require_approval')}</b>`}
        <div class="approval-actions"><button class="small-button danger" data-del-rule="${esc(r.id)}">Delete</button></div></article>`).join('') || '<p class="empty-note">No shared rules yet.</p>'}</div>
      <h4 class="ws-h">New shared rule</h4>
      <div class="ap-newrule">
        <input id="nrName" placeholder="Name, e.g. Salary floor 50k"><select id="nrKind"><option value="business_rule">Business rule</option><option value="schema">JSON schema</option></select>
        <input id="nrDesc" placeholder="Description (optional)">
        <div id="nrRuleFields" class="ap-rule-row">${ruleRow({ field: '', op: 'lt', value: '', action: 'require_approval' }, 0, true)}</div>
        <textarea id="nrSchema" class="mono" rows="7" hidden placeholder='{"type":"array","items":{"type":"object","required":["title","link"]}}'></textarea>
        <button class="small-button primary" id="nrSave">Save shared rule</button><p id="nrMsg" class="form-message"></p>
      </div>`;
    body.querySelectorAll('[data-del-rule]').forEach(b => b.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm('Delete this shared rule? Agents using it stop applying it.', { title: 'Delete rule', confirmLabel: 'Delete', danger: true })) return;
      await api(`/api/v1/evaluation-rules/${b.dataset.delRule}`, { method: 'DELETE' }); refresh();
    }));
    byId('nrKind').addEventListener('change', () => { const s = byId('nrKind').value === 'schema'; byId('nrSchema').hidden = !s; byId('nrRuleFields').hidden = s; });
    byId('nrSave').addEventListener('click', async () => {
      try {
        const kind = byId('nrKind').value;
        const definition = kind === 'schema' ? JSON.parse(byId('nrSchema').value || '{}') : readRule(byId('nrRuleFields').querySelector('.rule'));
        await api('/api/v1/evaluation-rules', { method: 'POST', body: JSON.stringify({ name: byId('nrName').value, kind, description: byId('nrDesc').value, definition }) });
        refresh();
      } catch (error) { setMessage('nrMsg', error.message, 'error'); }
    });
  }

  function ruleRow(r, i, bare) {
    return `<div class="rule" data-i="${i}">
      ${bare ? '' : `<input class="r-name" placeholder="Name (optional)" value="${esc(r.name || '')}">`}
      <input class="r-field" placeholder="field e.g. country or jobs[*].salary" value="${esc(r.field || '')}">
      <select class="r-op">${OPS.map(o => `<option ${o === (r.op || 'eq') ? 'selected' : ''}>${o}</option>`).join('')}</select>
      <input class="r-value" placeholder="value" value="${esc(typeof r.value === 'object' ? JSON.stringify(r.value) : (r.value ?? ''))}">
      <select class="r-action">${ACTIONS.map(a => `<option value="${a}" ${a === (r.action || 'require_approval') ? 'selected' : ''}>${a.replace('_', ' ')}</option>`).join('')}</select>
      <input class="r-msg" placeholder="Message shown to the reviewer" value="${esc(r.message || '')}">
      ${bare ? '' : '<button class="small-button danger r-del" type="button">✕</button>'}</div>`;
  }
  function readRule(el) {
    const raw = el.querySelector('.r-value').value.trim();
    let value = raw;
    if (raw !== '' && !Number.isNaN(Number(raw))) value = Number(raw);
    else if (/^\[.*\]$/.test(raw)) { try { value = JSON.parse(raw); } catch { /* keep text */ } }
    return { name: el.querySelector('.r-name')?.value.trim() || undefined, field: el.querySelector('.r-field').value.trim(), op: el.querySelector('.r-op').value,
             value, action: el.querySelector('.r-action').value, message: el.querySelector('.r-msg').value.trim() || undefined };
  }

  function updateBadge(n) {
    const badge = byId('navHitlBadge');
    if (badge) { badge.textContent = String(n); badge.hidden = !n; }
  }

  // ----------------------------------------------------------------- per-agent settings dialog
  async function openSettings(agentId, tab = 'hitl') {
    const dialog = byId('agentSettingsDialog');
    const [h, o, library] = await Promise.all([api(`/api/v1/agents/${agentId}/hitl`), api(`/api/v1/agents/${agentId}/output-evaluation`), api('/api/v1/evaluation-rules')]);
    const schemas = library.filter(r => r.kind === 'schema'), shared = library.filter(r => r.kind === 'business_rule');
    const toolNames = [...new Set([...h.tools.map(t => t.name), ...Object.keys(h.tool_policies).filter(k => !/[*?[]/.test(k))])];
    const patterns = Object.entries(h.tool_policies).filter(([k]) => /[*?[]/.test(k));
    const q = o.quality || {};
    dialog.innerHTML = `<form method="dialog" class="as-form">
      <header class="as-head"><div><h3>${esc(h.agent.name)}</h3><p class="muted small">Agent settings — enforced by the shared HITL controller and Output Evaluation engine on every run.</p></div><button class="icon-button" value="cancel" aria-label="Close">✕</button></header>
      <div class="seg as-tabs"><button type="button" data-as-tab="hitl">Human-in-the-Loop</button><button type="button" data-as-tab="eval">Output Evaluation</button><button type="button" data-as-tab="voice">Voice &amp; tone</button></div>
      <section data-as-pane="voice" hidden><div id="asVoice"></div></section>
      <section data-as-pane="hitl">
        <label class="as-row"><input type="checkbox" id="asHEnabled" ${h.enabled || !h.configured ? 'checked' : ''}> Enable human-in-the-loop for this agent</label>
        <h4 class="ws-h">1 · Before tool execution</h4>
        <p class="muted small">Tools set to <b>Ask first</b> pause the agent until a person approves, edits or rejects the exact call. Sensitive tools are highlighted.</p>
        <table class="ap-table as-tools"><thead><tr><th>Tool</th><th>Approval</th></tr></thead><tbody>
          ${toolNames.map(t => { const tool = h.tools.find(x => x.name === t); const on = (h.tool_policies[t] || tool?.policy) === 'always'; return `<tr class="${tool?.sensitive ? 'sens' : ''}"><td><code>${esc(t)}</code>${tool?.sensitive ? ' <span class="pill amber">sensitive</span>' : ''}</td><td><label class="ws-switch"><input type="checkbox" data-tool="${esc(t)}" ${on ? 'checked' : ''}><span></span></label> ${on ? 'Ask first' : ''}</td></tr>`; }).join('') || '<tr><td colspan="2" class="empty-note">This agent has no tools yet.</td></tr>'}
        </tbody></table>
        <div class="ws-inline"><input id="asPattern" placeholder="Add a tool or pattern, e.g. *send_message or int__gmail_001__send_email" value="${esc(patterns.map(([k]) => k).join(', '))}"></div>
        <h4 class="ws-h">2 · After output evaluation</h4>
        <label class="as-row"><input type="checkbox" id="asHAfter" ${h.after_evaluation ? 'checked' : ''}> When an evaluation check asks for approval, pause for a person</label>
        <h4 class="ws-h">3 · Before final output</h4>
        <label class="as-row"><input type="checkbox" id="asHFinal" ${h.before_final ? 'checked' : ''}> Every final answer of this agent needs sign-off</label>
        <h4 class="ws-h">Timeout & review</h4>
        <div class="as-grid">
          <label>Wait for a person<select id="asHTimeout">${[[300, '5 minutes'], [900, '15 minutes'], [1800, '30 minutes'], [3600, '1 hour'], [14400, '4 hours'], [86400, '1 day']].map(([v, l]) => `<option value="${v}" ${Number(h.timeout_seconds) === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label>If nobody answers<select id="asHOnTimeout">${[['reject', 'Reject (skip the action)'], ['approve', 'Approve automatically'], ['fail', 'Fail the agent']].map(([v, l]) => `<option value="${v}" ${h.on_timeout === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label class="as-row"><input type="checkbox" id="asHModify" ${h.allow_modify ? 'checked' : ''}> Reviewers may edit before approving</label>
        </div>
        <label>Note for reviewers<input id="asHInstr" value="${esc(h.instructions)}" placeholder="e.g. Check recipients are internal"></label>
      </section>
      <section data-as-pane="eval" hidden>
        <label class="as-row"><input type="checkbox" id="asEEnabled" ${o.enabled || !o.configured ? 'checked' : ''}> Evaluate this agent's output after every run</label>
        <div class="as-grid">
          <label>Output format<select id="asEFormat"><option value="text" ${o.output_format === 'text' ? 'selected' : ''}>Text</option><option value="json" ${o.output_format === 'json' ? 'selected' : ''}>JSON (structured)</option></select></label>
          <label>When a schema/quality check fails<select id="asEOnFail">${[['request_approval', 'Ask a person'], ['retry', 'Retry the agent'], ['fail', 'Fail the agent'], ['flag', 'Only record it']].map(([v, l]) => `<option value="${v}" ${o.on_fail === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label>Minimum overall score<input id="asEMin" type="number" min="0" max="1" step="0.05" value="${esc(o.min_score || 0)}"></label>
        </div>
        <h4 class="ws-h">Schema validation</h4>
        <label>Shared schema<select id="asESchemaRule"><option value="">— inline schema below —</option>${schemas.map(s => `<option value="${esc(s.id)}" ${o.schema_rule_id === s.id ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select></label>
        <textarea id="asESchema" class="mono" rows="6" placeholder='{"type":"array","items":{"type":"object","required":["title","link"]}}'>${esc(Object.keys(o.schema || {}).length ? JSON.stringify(o.schema, null, 2) : '')}</textarea>
        <h4 class="ws-h">Business rules <span class="muted small">— a rule triggers when its condition is true</span></h4>
        <div id="asERules">${o.rules.filter(r => !r.rule_id).map((r, i) => ruleRow(r, i)).join('')}</div>
        <div class="ws-inline"><button type="button" class="small-button" id="asEAddRule">+ Add rule</button>
          ${shared.length ? `<select id="asEShared"><option value="">+ Attach shared rule…</option>${shared.map(r => `<option value="${esc(r.id)}">${esc(r.name)}</option>`).join('')}</select>` : ''}</div>
        <div id="asEAttached" class="small">${o.rules.filter(r => r.rule_id).map(r => `<span class="chip" data-rid="${esc(r.rule_id)}">${esc(r.shared_name)} <button type="button" class="chip-x">✕</button></span>`).join('')}</div>
        <h4 class="ws-h">Quality</h4>
        <div class="as-grid">
          <label>Min length<input id="asQMin" type="number" min="0" value="${esc(q.min_length || '')}"></label>
          <label>Min source URLs<input id="asQSrc" type="number" min="0" value="${esc(q.min_sources || '')}"></label>
          <label>Min confidence (0–1)<input id="asQConf" type="number" min="0" max="1" step="0.05" value="${esc(q.min_confidence || '')}"></label>
          <label>Min relevance to task (0–1)<input id="asQRel" type="number" min="0" max="1" step="0.05" value="${esc(q.min_relevance || '')}"></label>
        </div>
        <label>Required fields (completeness)<input id="asQFields" value="${esc((q.required_fields || []).join(', '))}" placeholder="title, link"></label>
        <label>Required terms<input id="asQTerms" value="${esc((q.required_terms || []).join(', '))}"></label>
        <label>Forbidden terms<input id="asQBan" value="${esc((q.forbidden_terms || []).join(', '))}" placeholder="lorem ipsum, TODO"></label>
        <details class="as-try"><summary>Try it on a sample output</summary><textarea id="asTry" class="mono" rows="5" placeholder="Paste an output…"></textarea><button type="button" class="small-button" id="asTryBtn">Evaluate (saved settings)</button><div id="asTryOut"></div></details>
      </section>
      <footer class="as-foot"><p id="asMsg" class="form-message"></p><button class="button" value="cancel">Close</button><button type="button" class="button primary" id="asSave">Save settings</button></footer>
    </form>`;
    const show = t => { dialog.querySelectorAll('[data-as-tab]').forEach(b => b.classList.toggle('active', b.dataset.asTab === t)); dialog.querySelectorAll('[data-as-pane]').forEach(p => { p.hidden = p.dataset.asPane !== t; }); };
    dialog.querySelectorAll('[data-as-tab]').forEach(b => b.addEventListener('click', () => show(b.dataset.asTab)));
    show(tab);
    dialog.querySelector('[data-as-tab="voice"]').addEventListener('click', () => { if (!byId('asVoice').innerHTML) window.AgentoodleMeeting?.agentVoice(byId('asVoice'), agentId); });
    const rulesBox = byId('asERules');
    const bindDel = () => rulesBox.querySelectorAll('.r-del').forEach(b => { b.onclick = () => b.closest('.rule').remove(); });
    bindDel();
    byId('asEAddRule').addEventListener('click', () => { rulesBox.insertAdjacentHTML('beforeend', ruleRow({ op: 'lt', action: 'require_approval' }, rulesBox.children.length)); bindDel(); });
    byId('asEShared')?.addEventListener('change', e => { const opt = e.target.selectedOptions[0]; if (!opt.value) return; byId('asEAttached').insertAdjacentHTML('beforeend', `<span class="chip" data-rid="${esc(opt.value)}">${esc(opt.textContent)} <button type="button" class="chip-x">✕</button></span>`); e.target.value = ''; });
    byId('asEAttached').addEventListener('click', e => { if (e.target.classList.contains('chip-x')) e.target.closest('.chip').remove(); });
    const list = v => v.split(',').map(s => s.trim()).filter(Boolean);
    const num = id => { const v = byId(id).value; return v === '' ? undefined : Number(v); };
    byId('asSave').addEventListener('click', async () => {
      try {
        const policies = {};
        dialog.querySelectorAll('[data-tool]').forEach(cb => { if (cb.checked) policies[cb.dataset.tool] = 'always'; });
        list(byId('asPattern').value).forEach(p => { policies[p] = 'always'; });
        await api(`/api/v1/agents/${agentId}/hitl`, { method: 'PUT', body: JSON.stringify({
          enabled: byId('asHEnabled').checked, tool_policies: policies, after_evaluation: byId('asHAfter').checked,
          before_final: byId('asHFinal').checked, timeout_seconds: Number(byId('asHTimeout').value), on_timeout: byId('asHOnTimeout').value,
          allow_modify: byId('asHModify').checked, instructions: byId('asHInstr').value }) });
        const schemaText = byId('asESchema').value.trim();
        await api(`/api/v1/agents/${agentId}/output-evaluation`, { method: 'PUT', body: JSON.stringify({
          enabled: byId('asEEnabled').checked, output_format: byId('asEFormat').value, on_fail: byId('asEOnFail').value,
          min_score: Number(byId('asEMin').value || 0), schema_rule_id: byId('asESchemaRule').value || null,
          schema: schemaText ? JSON.parse(schemaText) : {},
          quality: { min_length: num('asQMin'), min_sources: num('asQSrc'), min_confidence: num('asQConf'), min_relevance: num('asQRel'),
                     required_fields: list(byId('asQFields').value), required_terms: list(byId('asQTerms').value), forbidden_terms: list(byId('asQBan').value) },
          rules: [...[...rulesBox.querySelectorAll('.rule')].map(readRule).filter(r => r.field || r.op === 'missing'),
                  ...[...byId('asEAttached').querySelectorAll('[data-rid]')].map(c => ({ rule_id: c.dataset.rid }))] }) });
        setMessage('asMsg', 'Saved — applies from the next run of this agent', 'good');
      } catch (error) { setMessage('asMsg', error.message, 'error'); }
    });
    byId('asTryBtn').addEventListener('click', async () => {
      try {
        const r = await api(`/api/v1/agents/${agentId}/output-evaluation/test`, { method: 'POST', body: JSON.stringify({ output: byId('asTry').value }) });
        byId('asTryOut').innerHTML = `<p><b>${r.passed ? 'Passed' : `Action: ${esc(r.action)}`}</b> · score ${Number(r.score).toFixed(2)}</p>${checksHtml(r.checks)}`;
      } catch (error) { byId('asTryOut').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
    });
    dialog.showModal();
  }

  // Platform risk policy: high-risk outward actions wait for a person; low-risk work runs unattended.
  async function renderRisk() {
    const box = byId('apRisk');
    if (!box) return;
    try {
      const p = await api('/api/v1/hitl/risk-policy');
      const modes = [
        ['approve', 'Ask me', 'Every high-risk action (computer and browser control, send, post, delete, payment) waits for you.'],
        ['supervised', 'Free use, supervised', 'Agents read, search, browse, write files and use your apps without asking; everything is recorded, and a copy of a changed file is kept. Something suspicious is blocked and reported to you. You are asked only about what your constitution keeps for you: sending, deleting or moving files, installing, and commands on this computer.'],
        ['allow', 'Free use, unchecked', 'Nothing is checked. Only for trusted, closed setups.']];
      box.innerHTML = `<b>Access to your computer and outward actions</b>
        <div class="risk-modes">${modes.map(([v, l, d]) => `<label class="risk-mode ${p.high_risk === v ? 'on' : ''}"><input type="radio" name="apRiskMode" value="${v}" ${p.high_risk === v ? 'checked' : ''}><span><b>${l}</b><small>${d}</small></span></label>`).join('')}</div>
        <small class="muted">Always kept: after reading untrusted web pages, files or mail, actions toward people you did not name go to you; the ethics rules and the kill switch apply in every mode. ${p.high_risk_tools.length} installed tools are high-risk. An agent's own settings override this per tool.</small>`;
      box.querySelectorAll('input[name=apRiskMode]').forEach(r => r.addEventListener('change', async e => {
        if (e.target.value === 'allow' && !await AgentoodleUI.confirm('Free use, unchecked?\n\nSending, posting, deleting and payments will then run WITHOUT any check.', { title: 'Enable unchecked access?', confirmLabel: 'Enable', danger: true })) { renderRisk(); return; }
        try { await api('/api/v1/hitl/risk-policy', { method: 'PUT', body: JSON.stringify({ high_risk: e.target.value }) }); }
        catch (error) { alert(error.message); }
        renderRisk();
      }));
    } catch (error) { box.innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }

  function init() {
    renderRisk();
    const root = byId('apRoot');
    root?.querySelectorAll('[data-ap-tab]').forEach(b => b.addEventListener('click', () => { state.tab = b.dataset.apTab; refresh(); }));
    // Opened directly at #/approvals: the router ran before this module loaded, so draw now.
    if (location.hash.startsWith('#/approvals')) refresh();
    // Keep the badge current and the open inbox fresh (reviews block running agents).
    setInterval(async () => {
      try {
        if (!document.hidden && byId('approvalsInbox') && !byId('approvalsInbox').hidden && state.tab === 'pending' && !document.activeElement?.closest?.('.ap-card')) refresh();
        else updateBadge((await api('/api/v1/approvals?status=pending&limit=200')).length);
      } catch { /* offline */ }
    }, 6000);
  }

  window.AgentoodleApprovals = { refresh, openSettings };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
