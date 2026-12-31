/* Watch: what the platform notices, decides and holds back, and its events live.
   Uses app.js globals: api(), escapeHtml(). Owner-only calls add X-Owner-Session (Control Center sign-in). */
(() => {
  const $ = id => document.getElementById(id);
  const esc = v => escapeHtml(named(v));
  const OV = '/api/v1/overseer';
  const SESSION_KEY = 'agentoodle_owner_session';
  const owner = () => sessionStorage.getItem(SESSION_KEY) || '';
  // An expired owner session is forgotten at once, so the page shows the sign-in box instead of "signed in".
  const ownerApi = (path, opts = {}) => api(path, { ...opts, headers: { ...(opts.headers || {}), 'X-Owner-Session': owner() } })
    .catch(err => {
      if (owner() && /owner sign-in required|session expired|invalid owner session/i.test(String(err && err.message))) {
        sessionStorage.removeItem(SESSION_KEY);
        try { renderOwnerBox(); } catch { /* not drawn yet */ }
        throw new Error('Your owner session expired. Sign in again (top right).');
      }
      throw err;
    });
  const fmtTime = iso => iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '';
  const fmtDate = iso => iso ? new Date(iso).toLocaleString() : '';
  const pct = x => `${Math.round((x || 0) * 100)}%`;
  const STREAMS = ['observation', 'thinking', 'decision', 'communication', 'action', 'escalation'];
  const whyBtn = (kind, ref) => (owner() && ref != null && ref !== '') ? ` <button class="small-button ghost" data-why="${kind}" data-ref="${esc(ref)}" title="Why do you think that? / fix it">Why?</button>` : '';
  const md = t => (window.renderMarkdown ? `<div class="msg-text">${window.renderMarkdown(t || '')}</div>` : esc(t).replace(/\n/g, '<br>'));
  let status = null;

  // Asking about something seen here opens the chat with the question in it.
  const askInChat = text => {
    location.hash = '#/home';
    document.getElementById('newChatBtn')?.click();
    setTimeout(() => { const box = $('chatInput'); if (box) { box.value = text; box.focus(); } }, 200);
  };

  // ============================================================== status + owner sign-in
  async function refreshStatus() {
    try { status = await api(`${OV}/status`); } catch { return; }
    const badge = $('navOverseerBadge');
    const n = status.pending_approvals;
    if (badge) { badge.hidden = !n; badge.textContent = n; }
    const dot = $('ovStateDot'); const st = $('ovState');
    if (st) {
      st.textContent = status.state;
      dot.className = `ov-dot ${status.kill_switch ? 'killed' : status.state.toLowerCase()}`;
      $('ovStateMeta').textContent = ` · autonomy: ${status.autonomy} · constitution: ${status.constitution.ok ? 'signed' : 'NOT ACTIVE (' + status.constitution.reason + ')'} · last heartbeat ${fmtTime(status.last_heartbeat) || '—'}`;
      const kill = $('ovKillBtn');
      kill.textContent = status.kill_switch ? 'KILLED — clear (owner)' : 'KILL SWITCH';
      kill.classList.toggle('engaged', status.kill_switch);
      const c = $('ovApprovalCount'); c.hidden = !status.pending_approvals; c.textContent = status.pending_approvals;
      renderOwnerBox();
    }
  }

  function renderOwnerBox() {
    const box = $('ovOwnerBox'); if (!box) return;
    const mode = owner() ? 'in' : (status && !status.owner_passphrase_set ? 'setup' : 'login');
    if (box.dataset.mode === mode) return;  // don't wipe a half-typed passphrase on the 15 s refresh
    box.dataset.mode = mode;
    if (owner()) { box.innerHTML = `<span class="ov-pill ok">Owner signed in</span> <button class="button small ghost" id="ovLogout">Sign out</button>`; return; }
    const setup = status && !status.owner_passphrase_set;
    box.innerHTML = `<input type="password" id="ovPass" placeholder="${setup ? 'Create owner passphrase (10+ chars)' : 'Owner passphrase'}">
      <button class="button small primary" id="ovLogin">${setup ? 'Set & sign in' : 'Owner sign-in'}</button>`;
  }

  document.addEventListener('click', async ev => {
    if (ev.target.id === 'ovLogin') {
      const pass = $('ovPass').value;
      try {
        const r = await api(`${OV}/owner/${status && !status.owner_passphrase_set ? 'setup' : 'login'}`, { method: 'POST', body: JSON.stringify({ passphrase: pass }) });
        sessionStorage.setItem(SESSION_KEY, r.session); renderOwnerBox(); renderTab();
      } catch (e) { alert(e.message); }
    }
    if (ev.target.id === 'ovLogout') { try { await ownerApi(`${OV}/owner/logout`, { method: 'POST' }); } catch {} sessionStorage.removeItem(SESSION_KEY); renderOwnerBox(); renderTab(); }
    if (ev.target.id === 'ovKillBtn') {
      if (status?.kill_switch) {
        const phrase = (await api(`${OV}/kill/phrase`)).phrase;
        const typed = await AgentoodleUI.prompt(`Only the owner can restart. Type exactly:\n\n${phrase}`, '', { title: 'Clear kill switch', confirmLabel: 'Restart', danger: true });
        if (!typed) return;
        try { await ownerApi(`${OV}/kill/clear`, { method: 'POST', body: JSON.stringify({ phrase: typed }) }); } catch (e) { alert(e.message); }
      } else {
        const reason = await AgentoodleUI.prompt('KILL SWITCH: stop every agent, and all computer control now. Reason (optional):', '', { title: 'Activate Kill Switch', confirmLabel: 'Stop everything', danger: true });
        if (reason === null) return;
        try { await api(`${OV}/kill`, { method: 'POST', body: JSON.stringify({ reason }) }); } catch (e) { alert(e.message); }
      }
      refreshStatus();
    }
  });

  // This file listens to the whole page, so it takes only what stands on its own pages: other pages have
  // buttons and lists with the same names (Approve in a chat, an app's access per agent).
  const mine = t => !!t.closest?.('#overseerSection, #overseerLiveSection, #ovModal, #ovDrawer');
  // Draw the tab again after an action, unless another one was opened meanwhile.
  const redraw = node => { const of = node?.closest?.('[data-of-tab]')?.dataset.ofTab; return !of || of === tab ? renderTab() : undefined; };
  // The text of a field; an empty one is pointed at instead of being sent.
  const filled = id => { const box = $(id), text = box.value.trim(); box.required = true; box.setCustomValidity(text ? '' : 'Write something here first.'); if (!text) box.reportValidity(); return text; };
  const traceSays = html => { const box = $('ovMemTrace'); if (box) box.innerHTML = html; };

  // ---- Memory Domains + installer actions
  document.addEventListener('click', async ev => {
    const t = ev.target; if (!mine(t)) return;
    try {
      if (t.id === 'ovInstallOsquery') {
        t.disabled = true; t.textContent = 'Waiting for Windows admin approval…';
        await ownerApi(`${OV}/computer/install/osquery`, { method: 'POST' });
        const poll = setInterval(async () => {
          const s = await api(`${OV}/computer/install`).catch(() => null);
          if (s && (s.osquery_installed || (s.install && s.install.ok !== null))) { clearInterval(poll); redraw(t); }
        }, 4000);
      } else if (t.id === 'ovMemIngest') {
        const text = filled('ovMemText'); if (!text) return;
        t.disabled = true; traceSays('<p class="muted">Analysing → entities → patterns → domains → organising → relationships → consolidating…</p>');
        const r = await ownerApi(`${OV}/memory/ingest`, { method: 'POST', body: JSON.stringify({ text }) });
        await redraw(t);
        traceSays(`<div class="ov-trace"><b>What I did</b><ul>
          ${r.facts.map(f => `<li>“${esc(f.statement)}” → <b>${esc(f.domain)}</b> (${esc(f.type)}${f.held ? ', held for your authorization' : ''})</li>`).join('')}
          ${r.domains_created.map(x => `<li>New domain discovered: <b>${esc(x.name)}</b>${x.sensitive ? ' (sensitive, needs you)' : ''}</li>`).join('')}
          ${r.entities.length ? `<li>Entities: ${r.entities.map(e => esc(e.name) + (e.new ? ' (new)' : '')).join(', ')}</li>` : ''}
          ${r.relations.map(x => `<li>Relationship: ${esc(x.relation)}${x.bridges_domains ? ' (connects domains)' : ''}</li>`).join('')}
          ${r.consolidated.map(c => `<li>Consolidated: ${esc(c.action)}</li>`).join('')}
          ${r.patterns.map(p => `<li>Pattern: ${esc(p.entity)} ${esc(p.pattern)} (${p.mentions}×)</li>`).join('')}
          ${r.discarded.map(c => `<li>Not stored: ${esc(c.why)}</li>`).join('')}</ul></div>`);
      } else if (t.id === 'ovMemEvolve') {
        t.disabled = true;
        const r = await ownerApi(`${OV}/memory/evolve`, { method: 'POST' });
        await redraw(t);
        traceSays(`<div class="ov-trace"><b>Re-organised:</b> ${r.merged.length} merged · ${r.split.length} split · ${r.reclassified.length} reclassified · ${r.connected.length} connected · ${r.archived.length} archived</div>`);
      } else if (t.dataset.auth) {
        if (t.dataset.auth === '0' && !await AgentoodleUI.confirm('Delete the held information in this sensitive domain?', { title: 'Delete held data', confirmLabel: 'Delete', danger: true })) return;
        await ownerApi(`${OV}/memory/domains/${t.dataset.id}/authorize`, { method: 'POST', body: JSON.stringify({ allow: t.dataset.auth === '1' }) });
        redraw(t);
      } else if (t.closest('.ov-dom') && !t.closest('button') && $('ovDomDetail')) {
        const id = t.closest('.ov-dom').dataset.dom;
        const d = await ownerApi(`${OV}/memory/domains/${id}`);
        const box = $('ovDomDetail'); if (!box) return;
        box.innerHTML = `<div class="ov-trace"><h3>${esc(d.name)} <small>v${d.version}</small></h3>
          <div><b>Permissions:</b> ${Object.entries(d.permissions).map(([k, v]) => `<label><input type="checkbox" data-perm="${k}" data-id="${d.id}" ${v ? 'checked' : ''} ${d.sensitive && !d.authorized ? 'disabled' : ''}> ${k}</label>`).join(' ')}
            <button class="button small" data-archive="${d.id}">Archive</button></div>
          <h4>Memories</h4><ul>${d.memories.map(m => `<li class="${m.status}">${esc(m.statement)} <small>(${esc(m.type)}, ${esc(m.status)}, ${m.confidence})</small>${whyBtn('memory', m.id)}
            ${m.status === 'needs_confirmation' ? `<button class="button small" data-confirm="${m.id}" data-ok="1">True</button> <button class="button small" data-confirm="${m.id}" data-ok="0">Not true</button>` : ''}</li>`).join('')}</ul>
          <h4>Entities</h4><p>${d.entities.map(e => `${esc(e.name)} <small>${esc(e.kind)} ×${e.mentions}</small>`).join(' · ') || '—'}</p>
          <h4>Relationships</h4><ul>${d.relations.map(r => `<li>${esc(r.src)} — ${esc(r.relation)} → ${esc(r.dst)}</li>`).join('') || '<li class="muted">—</li>'}</ul>
          <h4>History</h4>${d.history.map(h => `<div class="ov-ev"><time>${fmtDate(h.ts)}</time> <b>${esc(h.action)}</b> <small>${esc(JSON.stringify(h.detail)).slice(0, 200)}</small></div>`).join('')}</div>`;
      } else if (t.dataset.confirm && t.dataset.ok) {          // in a domain; My Profile has buttons of its own (data-true)
        await ownerApi(`${OV}/vault/memories/${t.dataset.confirm}/confirm`, { method: 'POST', body: JSON.stringify({ still_true: t.dataset.ok === '1' }) });
        const li = t.closest('li');
        li?.querySelectorAll('button').forEach(b => b.remove());
        li?.insertAdjacentHTML('beforeend', t.dataset.ok === '1' ? ' ✅ confirmed' : ' ✖ removed');
      } else if (t.dataset.archive) {
        await ownerApi(`${OV}/memory/domains/${t.dataset.archive}/archive`, { method: 'POST' }); redraw(t);
      }
    } catch (e) { alert(e.message); t.disabled = false; }
  });
  document.addEventListener('change', async ev => {
    const t = ev.target; if (!mine(t) || !t.dataset.perm || !t.dataset.id) return;      // a domain's own; policy and consent are below
    try { await ownerApi(`${OV}/memory/domains/${t.dataset.id}`, { method: 'PATCH', body: JSON.stringify({ permissions: { [t.dataset.perm]: t.checked } }) }); }
    catch (e) { alert(e.message); t.checked = !t.checked; }
  });

  // ============================================================== Control Center grouped tabs (15 flat -> 5 clean groups)
  const GROUPS = {
    overview: [['overview', 'Overview']],
    safety: [['approvals', 'Approvals'], ['permissions', 'Permissions'], ['constitution', 'Constitution'], ['playbooks', 'Playbooks']],
    activity: [['decisions', 'Decisions'], ['fleet', 'Fleet & trust'], ['commitments', 'Commitments']],
    host: [['computer', 'Computer'], ['ai_browser', 'AI Browser'], ['world', 'World radar']],
    vault: [['profile', 'Privacy Vault'], ['memory', 'Memory Domains'], ['understanding', 'Understanding'], ['intelligence', 'Intelligence'], ['audit', 'Audit']],
  };
  const GROUP_OF = Object.fromEntries(Object.entries(GROUPS).flatMap(([g, items]) => items.map(([k]) => [k, g])));
  let tab = 'overview';
  const panel = () => $('ovPanel');
  function syncNavTabs() {
    const g = GROUP_OF[tab] || 'overview';
    document.querySelectorAll('#ovTabs button[data-group]').forEach(b => b.classList.toggle('active', b.dataset.group === g));
    const sub = $('ovSubTabs');
    if (sub) {
      const items = GROUPS[g] || [];
      sub.hidden = items.length < 2;
      sub.innerHTML = items.map(([k, label]) => `<button type="button" data-tab="${k}" class="${k === tab ? 'active' : ''}">${label}</button>`).join('');
    }
  }
  function openTab(name) {
    tab = GROUPS[name] ? GROUPS[name][0][0] : (GROUP_OF[name] ? name : 'overview');
    syncNavTabs();
    renderTab();
  }
  $('ovTabs')?.addEventListener('click', ev => { const b = ev.target.closest('button[data-group]'); if (b) openTab(b.dataset.group); });
  $('ovSubTabs')?.addEventListener('click', ev => { const b = ev.target.closest('button[data-tab]'); if (b) openTab(b.dataset.tab); });
  const needOwner = what => `<div class="ov-need-owner">Sign in as the owner above to ${what}.</div>`;

  async function renderTab() {
    const at = panel(); if (!at) return;
    // Every drawing has a box of its own: what a slow tab still brings lands in its own, no longer in the tab opened after it.
    const el = Object.assign(document.createElement('div'), { innerHTML: '<p class="muted">Loading…</p>' });
    el.dataset.ofTab = tab;
    const y = at.firstElementChild?.dataset.ofTab === tab ? window.scrollY : null;
    at.classList.remove('is-locked');
    at.replaceChildren(el);
    try { await (TABS[tab] || TABS.overview)(el); } catch (e) { el.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
    // Keep locked owner-gated panels compact instead of displaying an empty 300px rectangle.
    const onlyGate = el.children.length === 1 && el.firstElementChild?.classList?.contains('ov-need-owner');
    at.classList.toggle('is-locked', onlyGate);
    if (y !== null && el.isConnected) window.scrollTo({ top: y, behavior: 'instant' });       // the same tab again: stay where the person was reading
  }

  const TABS = {
    async overview(el) {
      const [, stats, allSensors, evo] = await Promise.all([
        refreshStatus(),
        api(`${OV}/stream/stats`),
        api(`${OV}/sensors`).catch(() => status?.sensors || []),
        api('/api/v1/evomind/status').catch(() => null),
      ]);
      const sensors = Array.isArray(allSensors) && allSensors.length ? allSensors : (status.sensors || []);
      const sHealthy = sensors.filter(s => s.healthy === true).length;
      const sFailing = sensors.filter(s => s.enabled && s.healthy === false).length;
      const sEnabled = sensors.filter(s => s.enabled).length;
      const evoCounts = evo?.counts || {};
      el.innerHTML = `
        <div class="ov-grid">
          <div class="ov-tile"><small>Approvals waiting</small><b>${status.pending_approvals}</b><span class="ov-tile-sub">${status.pending_approvals ? 'Action needed in Safety' : 'Queue clear'}</span></div>
          <div class="ov-tile"><small>Events / min</small><b>${stats.events_per_min}</b><span class="ov-tile-sub">${stats.observations_per_hour ?? 0} observations / hr</span></div>
          <div class="ov-tile"><small>Decisions / hour</small><b>${stats.thinking_calls_per_hour}</b><span class="ov-tile-sub">Policy v${status.policy_version ?? '—'}</span></div>
          <div class="ov-tile"><small>LLM calls saved (1h)</small><b>${stats.llm_calls_saved_by_detectors}</b><span class="ov-tile-sub">Filtered by deterministic detectors</span></div>
          <div class="ov-tile"><small>Healthy sensors</small><b>${sHealthy}/${sEnabled}</b><span class="ov-tile-sub">${sFailing ? `${sFailing} failing · ` : ''}${sensors.length} total configured</span></div>
          <div class="ov-tile"><small>EvoMind assertions</small><b>${evo ? Number(evoCounts.assertions_active || 0).toLocaleString() : '—'}</b><span class="ov-tile-sub">${evo ? `${evoCounts.patches || 0} CDM patches · ${evoCounts.outcomes || 0} outcomes` : 'EvoMind status unavailable'}</span></div>
        </div>
        ${!status.constitution.ok ? `<div class="ov-warn">The constitution is not active (${esc(status.constitution.reason)}). The platform only watches (<b>observe-only</b>) mode until the owner signs it in Safety → Constitution.</div>` : ''}
        <div class="ov-jumps">
          <button type="button" class="ov-jump" data-ov-jump="intelligence"><b>Intelligence</b><small>Review queue, forecasts &amp; plans</small></button>
          <a class="ov-jump" href="#/memory"><b>EvoMind Memory</b><small>WEM, CDM patches &amp; Assurance</small></a>
          <a class="ov-jump" href="#/overseer-live"><b>Live events</b><small>Real-time 6-stream telemetry</small></a>
          <button type="button" class="ov-jump" data-ov-jump="approvals"><b>Safety &amp; Approvals</b><small>${status.pending_approvals} waiting · Policy v${status.policy_version ?? '—'}</small></button>
        </div>
        <h3>Services</h3>
        <div class="ov-table-wrap"><table class="ov-table"><tr><th>Service</th><th>Mode</th><th>Health</th></tr>
          ${Object.entries(status.services).map(([k, v]) => `<tr><td><b>${esc(k)}</b></td><td>${esc(v.mode)}</td><td>${v.ok === null ? '<span class="ov-pill muted">unknown</span>' : v.ok ? '<span class="ov-pill ok">Healthy</span>' : `<span class="ov-pill bad">Degraded</span> ${esc(v.error || '')}`}</td></tr>`).join('')}</table></div>
        <h3>Sensors <small class="muted">(${sHealthy}/${sEnabled} enabled healthy · ${sensors.length} total · <a href="#" data-ov-jump="computer">manage in Host &amp; World</a>)</small></h3>
        <div class="ov-sensor-pills">${sensors.map(s => {
          const cls = !s.enabled ? 'muted' : s.healthy === true ? 'ok' : s.healthy === false ? 'bad' : 'warn';
          const tag = !s.enabled ? 'off' : s.healthy === true ? 'ok' : s.healthy === false ? 'failing' : (/^idle/.test(s.detail || '') ? 'idle' : 'no data');
          return `<span class="ov-pill ${cls}" title="${esc(s.detail || tag)}">${esc(s.name)} · ${tag}</span>`;
        }).join('') || '<span class="muted small">No sensors reported yet.</span>'}</div>
        <div class="ov-maint-row">
          <span class="small muted">Daily briefings live in <a href="#/together?tab=briefings">Together → Briefings</a>. Copies of agent events are cleared after 14 days; what the Overseer thought and did stays (audit chain is never modified).</span>
          <button type="button" class="small-button" id="ovPruneLogs">Prune old logs</button>
        </div>`;
      el.querySelectorAll('[data-ov-jump]').forEach(node => node.addEventListener('click', ev => { ev.preventDefault(); openTab(ev.currentTarget.dataset.ovJump); }));
      el.querySelector('#ovPruneLogs')?.addEventListener('click', async ev => {
        const b = ev.currentTarget; b.disabled = true; b.textContent = 'Pruning…';
        try {
          const r = await api(`${OV}/maintenance/prune`, { method: 'POST', body: JSON.stringify({ event_days: 14, world_days: 30 }) });
          b.textContent = `Pruned ${r.events_pruned} events · ${r.world_items_pruned} world items`;
        } catch (e) { b.disabled = false; b.textContent = 'Prune old logs'; alert(e.message); }
      });
    },

    async approvals(el) {
      const rows = await api(`${OV}/approvals`);
      el.innerHTML = (owner() ? '' : needOwner('approve or deny')) + (rows.map(p => `
        <div class="ov-card risk-${esc(p.risk)}">
          <div class="ov-card-head"><b>${esc(p.action)}</b> <span class="ov-pill">class ${esc(p.class)}</span> <span class="ov-pill risk">${esc(p.risk)} risk</span> <small>${fmtDate(p.created_at)} · by ${esc(p.proposer)}</small></div>
          ${p.target ? `<div><small>Target / recipient</small><div class="mono">${esc(p.target)}</div></div>` : ''}
          <div><small>Why</small><div>${esc(p.reason)}</div></div>
          ${p.devils_advocate ? `<div class="ov-da"><small>Devil's advocate</small><div>${esc(p.devils_advocate)}</div></div>` : ''}
          <details><summary>Exact content (approval covers only this)</summary><textarea class="ov-params" data-params="${p.id}" rows="6">${esc(JSON.stringify(p.params, null, 2))}</textarea></details>
          <small class="muted">Single use · expires 15 min after approval · hash ${esc(p.action_hash.slice(0, 12))}</small>
          <div class="ov-actions">
            <button class="button primary" data-approve="${p.id}" ${owner() ? '' : 'disabled'}>Approve this exact action</button>
            <button class="button danger" data-deny="${p.id}" ${owner() ? '' : 'disabled'}>Deny</button>
            <button class="button ghost" data-ask="${p.id}">Ask why</button>
          </div>
        </div>`).join('') || '<p class="muted">Nothing is waiting for you.</p>');
    },

    async decisions(el) {
      const rows = await api(`${OV}/decisions?limit=25`);
      const draw = q => {
        const ql = (q || '').trim().toLowerCase();
        const shown = ql ? rows.filter(d => `${d.trigger} ${d.situation} ${d.chosen} ${d.outcome || ''}`.toLowerCase().includes(ql)) : rows;
        el.querySelector('#ovDecList').innerHTML = shown.map(d => `
          <details class="ov-dec-card">
            <summary>
              <span><b>${esc(d.trigger)}</b> <small class="muted">· ${esc(d.chosen).slice(0, 80)}</small></span>
              <span class="ov-actions"><span class="ov-pill">${(d.confidence * 100).toFixed(0)}%</span>${d.outcome ? `<span class="ov-pill">${esc(d.outcome)}</span>` : ''}<small class="muted">${fmtDate(d.created_at)}</small></span>
            </summary>
            <div class="ov-dec-body">
              <div><small class="muted">Situation</small><div>${esc(d.situation.replace(/^\[[^\]]*\]\s*/, ''))}</div></div>
              <div><small class="muted">Reasoning</small><div>${esc(d.justification)}</div></div>
              ${d.devils_advocate ? `<div class="ov-da"><small class="muted">Devil's advocate</small><div>${esc(d.devils_advocate)}</div></div>` : ''}
              ${d.proposals.map(p => `<div class="ov-prop"><span class="ov-pill">${esc(p.action)}</span> → <b>${esc(p.status)}</b> ${p.verdict ? `<small>${esc(p.verdict.verdict)}: ${esc((p.verdict.reasons || []).join('; '))}</small>` : ''}</div>`).join('')}
              <div><button class="button small ghost" type="button" data-ov-decision="${d.id}">Open full record</button></div>
            </div>
          </details>`).join('') || '<p class="muted">No matching decisions.</p>';
      };
      el.innerHTML = `<div class="ov-row"><input id="ovDecSearch" type="search" placeholder="Filter decisions…"><span class="small muted">Showing latest ${rows.length}</span></div><div id="ovDecList"></div>`;
      draw('');
      el.querySelector('#ovDecSearch')?.addEventListener('input', e => draw(e.target.value));
    },

    async fleet(el) {
      const f = await api(`${OV}/fleet`);
      const earlier = f.agents.filter(a => a.status === 'retired');
      const renderJobs = jobs => {
        if (!jobs || !jobs.length) return '<span class="muted small">—</span>';
        const top = jobs.slice(0, 3);
        const rest = jobs.slice(3);
        const chip = j => `<div class="ov-job-chip"><span title="${esc(j.prompt)}">${esc(j.prompt)}</span><span class="ov-pill ${j.status === 'failed' ? 'bad' : j.status === 'running' ? 'ok' : ''}">${esc(j.status)}</span></div>`;
        return `<div class="ov-job-list">${top.map(chip).join('')}${rest.length ? `<details class="ov-job-more"><summary>+${rest.length} more</summary><div class="ov-job-list" style="margin-top:4px">${rest.map(chip).join('')}</div></details>` : ''}</div>`;
      };
      const table = list => `<div class="ov-table-wrap"><table class="ov-table"><tr><th>Agent</th><th>Status</th><th>Trust</th><th>Jobs</th><th class="ov-nowrap">✓ / ✗ / Violations</th><th></th></tr>
        ${list.map(a => {
          const suspended = a.trust.state === 'suspended' || a.status === 'suspended';
          const statusCls = suspended ? 'bad' : a.status === 'active' ? 'ok' : 'muted';
          const trustNote = a.trust.state && a.trust.state !== a.status ? a.trust.state : '';
          return `<tr>
            <td><b>${esc(a.name)}</b><br><small class="muted">${esc(a.role)}</small></td>
            <td class="ov-nowrap"><span class="ov-pill ${statusCls}">${esc(a.status)}</span>${trustNote ? `<div class="small muted">${esc(trustNote)}${a.trust.probation_remaining ? ` (${a.trust.probation_remaining} left)` : ''}</div>` : (a.trust.probation_remaining ? `<div class="small muted">${a.trust.probation_remaining} probation left</div>` : '')}</td>
            <td class="ov-nowrap"><div class="ov-bar"><i style="width:${(a.trust.trust * 100).toFixed(0)}%"></i></div><small>${a.trust.trust}</small></td>
            <td>${renderJobs(a.jobs)}</td>
            <td class="ov-nowrap">${a.trust.successes ?? 0} / ${a.trust.failures ?? 0} / ${a.trust.violations ?? 0}</td>
            <td class="ov-nowrap">${owner() ? (suspended
              ? `<button class="button small" data-owner-action="resume_agent" data-target="${a.id}">Resume (probation)</button>`
              : `<button class="button small danger" data-owner-action="suspend_agent" data-target="${a.id}">Suspend</button>`) : ''}</td>
          </tr>`;
        }).join('')}</table></div>`;
      el.innerHTML = `${f.overseer_trust ? `<div class="ov-item-meta" style="margin-bottom:10px"><span>Trust in its own decisions:</span><span class="ov-pill info">${f.overseer_trust.trust}</span></div>` : ''}
        ${table(f.agents.filter(a => a.status !== 'retired').sort((a, b) => b.jobs.length - a.jobs.length))}
        ${earlier.length ? `<details class="ov-log-fold"><summary>${earlier.length} earlier agents (kept as a record)</summary>${table(earlier)}</details>` : ''}`;
    },

    async permissions(el) {
      const p = await api(`${OV}/permissions`);
      const label = { ON: 'Autonomous', OFF: 'Off', APPROVAL: 'Owner approval', LOCKED: 'Prohibited' };
      el.innerHTML = `${owner() ? '' : needOwner('change permissions')}
        <div class="ov-row">Autonomy dial:
          ${['observe', 'investigate', 'operate', 'full'].map(m => `<button class="button small ${((p.policy.autonomy || status?.autonomy) === m) ? 'primary' : ''}" data-autonomy="${m}" ${owner() ? '' : 'disabled'}>${m}</button>`).join('')}
          <small class="muted">observe → read-only · investigate → class A · operate → A+B · full → A+B+C (C always asks you)</small></div>
        <table class="ov-table"><tr><th>Capability</th><th>Class</th><th>Risk</th><th>Status</th><th></th></tr>
        ${p.table.map(r => `<tr class="st-${r.status.toLowerCase()}"><td>${esc(r.action.replace(/_/g, ' '))}</td><td>${r.class}</td><td>${r.risk}</td>
          <td><span class="ov-pill st">${r.status === 'LOCKED' ? '🔒 ' : ''}${label[r.status]}</span></td>
          <td>${r.owner_editable && owner() ? `<select data-perm="${r.action}"><option value="">default</option>${(r.class === 'C' ? ['APPROVAL', 'OFF'] : ['ON', 'APPROVAL', 'OFF']).map(v => `<option ${p.policy.permissions?.[r.action] === v ? 'selected' : ''}>${v}</option>`).join('')}</select>` : r.status === 'LOCKED' ? '<small>change only by constitution amendment</small>' : ''}</td></tr>`).join('')}</table>
        <p class="muted">Policy v${p.version}. Class C can never be made autonomous; class D is locked. <button class="button small ghost" id="ovPolicyHistory">History</button></p>`;
    },

    async constitution(el) {
      const c = await api(`${OV}/constitution`);
      el.innerHTML = `<div class="${c.ok ? 'ov-ok' : 'ov-warn'}">${c.ok ? `Signed and active (version ${esc(c.version)}).` : `Not active: ${esc(c.reason)}. The platform only watches.`}</div>
        ${c.pending ? `<div class="ov-warn">Amendment pending (loosens: ${esc(c.pending.loosens.join(', '))}) — takes effect ${fmtDate(c.pending.effective_at)}. ${owner() ? '<button class="button small" id="ovCancelAmend">Cancel it</button>' : ''}</div>` : ''}
        ${owner() ? `<div class="ov-row"><button class="button primary" id="ovSign">Sign current constitution</button>
           <button class="button" id="ovAmend">Save amendment</button><small class="muted">Loosening class D waits 24 h.</small></div>` : needOwner('sign or amend the constitution')}
        <textarea id="ovConText" class="ov-con" rows="28" ${owner() ? '' : 'readonly'}>${esc(c.text)}</textarea>
        <p class="muted">Versions: ${c.history.map(h => esc(h)).join(', ') || 'none'}</p>`;
    },

    async world(el) {
      const [topics, items, markets] = await Promise.all([api(`${OV}/world/topics`), api(`${OV}/world/items?limit=80`), api(`${OV}/world/markets`).catch(() => [])]);
      let wm = null;
      if (owner()) { try { wm = await ownerApi(`${OV}/world/facts`); } catch { wm = null; } }
      const sev = n => ['', 'ℹ️', '👀', '⚠️', '🚨'][n] || '';
      const chg = v => v == null ? '' : `<span class="${v >= 0 ? 'ov-up' : 'ov-down'}">${v >= 0 ? '▲' : '▼'} ${Math.abs(v).toFixed(2)}%</span>`;
      const head = `<div class="ov-cov-top"><div><h3>🌍 World knowledge</h3><p class="muted">I follow general headlines, topics I chose from what I know about you, Bluesky and markets. Every day I update my world model and note what may affect you; serious things I research (read-only).</p></div>
          ${owner() ? `<div><button class="button primary" id="ovWorldDigest">Build world summary now</button> <button class="button" id="ovDeriveTopics">Choose topics from what I know</button></div>` : ''}</div>
        ${wm ? `${(wm.last_digest.impacts || []).length ? `<h3>🔗 How the world may affect you</h3>${wm.last_digest.impacts.map((i, n) => `<div class="ov-area"><b>${sev(i.severity)} ${esc(i.note)}</b>${whyBtn('impact', n)}<small class="muted">${esc(i.subject)} → ${esc(i.owner_area)}${i.research ? ` · researching: ${esc(i.research)}` : ''}</small></div>`).join('')}` : ''}
          <h3>🗺 World model <small class="muted">${wm.facts.length} current facts${wm.last_digest.at ? ` · updated ${fmtDate(wm.last_digest.at)} from ${wm.last_digest.items_read} items` : ''}</small></h3>
          ${wm.facts.length ? `<table class="ov-table"><tr><th>Level</th><th>Area</th><th>Fact</th><th>Updated</th></tr>${wm.facts.map(f => `<tr><td>${esc(f.level)}</td><td>${esc(f.area)}</td><td>${esc(f.statement)}${whyBtn('world', f.id)}${f.sources.length ? ` ${f.sources.filter(u => /^https?:/.test(u)).slice(0, 2).map((u, i) => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">[${i + 1}]</a>`).join(' ')}` : ''}</td><td>${fmtDate(f.updated_at)}</td></tr>`).join('')}</table>` : '<p class="muted">No world facts yet: build the world summary.</p>'}`
          : `<p class="muted">${owner() ? 'The world model is unavailable.' : 'Sign in as the owner to see the world model and how it may affect you.'}</p>`}
        <h3>📈 Markets</h3>${markets.length ? `<table class="ov-table"><tr><th>What</th><th>Value</th><th>Change</th><th>As of</th></tr>${markets.map(m => `<tr><td>${esc(m.name)} <small class="muted">${esc(m.kind)}</small></td><td>${Number(m.value).toLocaleString(undefined, { maximumFractionDigits: 4 })} ${esc(m.currency || '')}</td><td>${chg(m.change_pct)}</td><td>${esc(m.as_of || '')}</td></tr>`).join('')}</table>` : '<p class="muted">No market data yet.</p>'}`;
      el.innerHTML = head + `<h3>Watch topics</h3>
        ${topics.map(t => `<div class="ov-row"><b>${esc(t.topic)}</b> <small>${esc((t.keywords || []).join(', '))}</small> ${t.project ? `<span class="ov-pill">${esc(t.project)}</span>` : ''} <small>${esc(t.sources.join(' · '))}</small>${t.enabled === false ? ' <small class="muted">(paused)</small>' : ''}
          ${owner() ? `<button class="button small ghost" data-del-topic="${t.id}">remove</button>` : ''}</div>`).join('') || '<p class="muted">No topics yet — world feeds only keep items relevant to your topics.</p>'}
        ${owner() ? `<div class="ov-row"><input id="ovTopic" placeholder="Topic (e.g. local LLM runtimes)"><input id="ovKeywords" placeholder="keywords, comma separated"><input id="ovProject" placeholder="project (optional)"><button class="button small primary" id="ovAddTopic">Add</button><button class="button small" id="ovPollNow">Poll now</button></div>` : needOwner('edit topics')}
        <h3>Recent items</h3><p class="muted">Feed text is untrusted data — shown, never followed.</p>
        ${items.filter(w => w.source !== 'market').map(w => `<div class="ov-item"><span class="ov-pill">${esc(w.source)}</span> <a href="${esc(w.url)}" target="_blank" rel="noopener noreferrer">${esc(w.title || w.url)}</a> <small>relevance ${w.relevance}</small><div class="muted small">${esc(w.summary).slice(0, 220)}</div></div>`).join('') || '<p class="muted">Nothing yet.</p>'}`;
    },

    async ai_browser(el) {
      const m = await api('/api/v1/desktop/ai-browser/monitor');
      if (m?.unreachable) {
        el.innerHTML = `<div class="ov-need-owner">${esc(m.unreachable)}</div>`;
        return;
      }
      const h = m?.health || {};
      const ex = m?.execution || {};
      const tabs = Array.isArray(m?.tabs) ? m.tabs : [];
      const activeOps = Array.isArray(ex.active_operations) ? ex.active_operations : [];
      const failures = Array.isArray(ex.recent_failures) ? ex.recent_failures : [];
      const events = Array.isArray(ex.recent_events) ? ex.recent_events : [];
      const ctrl = (op, label) => `<button type="button" class="button small" data-aib-op="${op}">${label}</button>`;
      const holdBanner = h.user_hold
        ? `<div class="ov-need-owner" style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:12px">
             <div><b>Handed over to you</b> — ${esc(h.user_hold.reason || 'Manual input needed')}${h.user_hold.url ? ` <span class="muted small">(${esc(h.user_hold.url)})</span>` : ''}</div>
             <div style="display:flex;gap:6px;flex-wrap:wrap">${ctrl('take-over', 'Done — Agent Take Over')} ${ctrl('release-hold', 'Close Browser')}</div>
           </div>`
        : '';
      el.innerHTML = `${holdBanner}
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:12px">
          <div>
            <b>${h.running ? '🟢 Running' : '⚪ Standby'}</b>
            <span class="muted small"> · Google Chrome Stable (persistent) · ${esc(h.profile_dir || '')}</span>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            ${ctrl('refresh', 'Refresh')}
            ${h.running ? ctrl('restart', 'Restart') + ' ' + ctrl('stop', 'Shutdown') : ctrl('start', 'Launch Chrome')}
          </div>
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:14px">
          <div class="ov-kpi"><div class="muted small">Open tabs</div><div style="font-size:20px;font-weight:700">${h.tabs_count ?? 0}</div></div>
          <div class="ov-kpi"><div class="muted small">Active jobs</div><div style="font-size:20px;font-weight:700">${h.active_jobs_count ?? 0}</div></div>
          <div class="ov-kpi"><div class="muted small">Active ops</div><div style="font-size:20px;font-weight:700">${activeOps.length}</div></div>
          <div class="ov-kpi"><div class="muted small">Succeeded / Failed</div><div style="font-size:20px;font-weight:700">${ex.succeeded ?? 0} / ${ex.failed ?? 0}</div></div>
          <div class="ov-kpi"><div class="muted small">Avg / p95 latency</div><div style="font-size:18px;font-weight:700;white-space:nowrap">${ex.avg_latency_ms ?? 0} / ${ex.p95_latency_ms ?? 0} ms</div></div>
          <div class="ov-kpi"><div class="muted small">Restarts</div><div style="font-size:20px;font-weight:700">${h.restart_count ?? 0}</div></div>
        </div>
        <h3>Open tabs (${tabs.length})</h3>
        <table class="ov-table"><tr><th>Tab</th><th>Owner agent</th><th>Active</th><th>URL</th></tr>
          ${tabs.map(t => `<tr><td><code>${esc(t.tab_id)}</code></td><td>${esc(t.owner_agent_id)}</td><td>${t.active ? '●' : ''}</td><td style="word-break:break-all">${esc(t.url)}</td></tr>`).join('') || '<tr><td colspan="4" class="muted">Chrome launches on first browser task (or click Launch Chrome).</td></tr>'}
        </table>
        ${failures.length ? `<h3>Recent failures (${failures.length})</h3><div class="ov-hist">${failures.map(f => `<div class="ov-ev sev-high"><time>${fmtTime(f.ts)}</time> <b>${esc(f.action)}</b> [${esc(f.agent_id)}] · ${f.duration_ms}ms · ${esc(f.failure_reason)}</div>`).join('')}</div>` : ''}
        <h3>Zero-Knowledge Password Vault</h3>
        <div id="ovAibVault" class="ov-section-card" style="padding:12px;margin-bottom:14px"><p class="muted small">Loading vault…</p></div>
        <details class="ov-log-fold" open><summary>Recent execution log <span class="muted small">(${events.length} events)</span></summary>
          ${events.slice().reverse().map(e => `<div class="ov-ev"><time>${fmtTime(e.ts)}</time> ${e.ok ? '✅' : '❌'} <b>${esc(e.action)}</b> <small class="muted">[${esc(e.agent_id)} · ${esc(e.tab_id || '—')} · ${esc(e.method)} · ${e.duration_ms}ms${e.verified === true ? ' · verified' : e.verified === false ? ' · unverified' : ''}]</small></div>`).join('') || '<p class="muted">No operations recorded yet.</p>'}
        </details>`;
      const loadVault = async () => {
        const box = el.querySelector('#ovAibVault');
        if (!box) return;
        try {
          const v = await api('/api/v1/desktop/ai-browser/vault/list');
          const vs = v?.vault || {};
          const creds = Array.isArray(v?.credentials) ? v.credentials : [];
          box.innerHTML = `
            <div class="muted small" style="margin-bottom:10px">
              Encryption: <b>${esc(vs.encryption || 'AES-256-GCM')}</b> · Backend: <b>${esc(vs.backend || 'local_aes256_gcm')}</b>
              · Bitwarden/Vaultwarden CLI: <b>${vs.bitwarden_unlocked ? 'unlocked' : vs.bitwarden_cli_installed ? 'installed (locked)' : 'optional'}</b>
              — AI agents fill logins directly into Chrome DOM and <b>never see passwords or TOTP secrets</b>.
            </div>
            <form id="ovVaultForm" style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin-bottom:10px">
              <input name="domain" placeholder="Domain (e.g. github.com)" required class="input"/>
              <input name="label" placeholder="Label (optional)" class="input"/>
              <input name="username" placeholder="Email or username" required class="input"/>
              <input name="password" type="password" placeholder="Password" required class="input"/>
              <input name="totp_secret" type="password" placeholder="2FA TOTP secret (optional)" class="input"/>
              <div style="display:flex;gap:6px">
                <button type="button" class="button small" id="ovVaultGen">Generate</button>
                <button type="submit" class="button small">Save login</button>
              </div>
            </form>
            <table class="ov-table"><tr><th>Domain</th><th>Label</th><th>Username</th><th>2FA</th><th>Source</th><th></th></tr>
              ${creds.map(c => `<tr><td><code>${esc(c.domain)}</code></td><td>${esc(c.label)}</td><td>${esc(c.username_masked)}</td><td>${c.has_totp ? 'TOTP' : '—'}</td><td>${esc(c.source)}</td><td>${c.source === 'local_vault' ? `<button type="button" class="button small danger" data-vault-del="${esc(c.credential_id)}">Delete</button>` : ''}</td></tr>`).join('') || '<tr><td colspan="6" class="muted">No saved logins yet. Add one above — agents will autofill without ever seeing your password.</td></tr>'}
            </table>`;
          box.querySelector('#ovVaultGen')?.addEventListener('click', async () => {
            const g = await api('/api/v1/desktop/ai-browser/vault/generate', { method: 'POST', body: JSON.stringify({ length: 24 }) });
            const pw = box.querySelector('#ovVaultForm input[name="password"]');
            if (pw && g?.password) { pw.value = g.password; pw.type = 'text'; setTimeout(() => { pw.type = 'password'; }, 4000); }
          });
          box.querySelector('#ovVaultForm')?.addEventListener('submit', async ev => {
            ev.preventDefault();
            const fd = new FormData(ev.target);
            const payload = Object.fromEntries(fd.entries());
            try {
              await api('/api/v1/desktop/ai-browser/vault/save', { method: 'POST', body: JSON.stringify(payload) });
              await loadVault();
            } catch (e) { alert(e.message); }
          });
          box.querySelectorAll('[data-vault-del]').forEach(btn => btn.addEventListener('click', async () => {
            if (!confirm('Delete this saved login from the encrypted vault?')) return;
            await api('/api/v1/desktop/ai-browser/vault/delete', { method: 'POST', body: JSON.stringify({ credential_id: btn.dataset.vaultDel }) });
            await loadVault();
          }));
        } catch (e) {
          box.innerHTML = `<p class="error small">${esc(e.message)}</p>`;
        }
      };
      loadVault();
      el.querySelectorAll('[data-aib-op]').forEach(btn => {
        btn.addEventListener('click', async () => {
          const op = btn.dataset.aibOp;
          if (op === 'refresh') { renderTab(); return; }
          btn.disabled = true;
          try {
            await api(`/api/v1/desktop/ai-browser/${op}`, { method: 'POST' });
            renderTab();
          } catch (e) {
            alert(e.message);
            btn.disabled = false;
          }
        });
      });
    },

    async computer(el) {
      const [c, sensors] = await Promise.all([api(`${OV}/computer`), api(`${OV}/sensors`)]);
      const list = rows => rows.map(e => `<div class="ov-ev sev-${e.severity}"><time>${fmtTime(e.ts)}</time> ${esc(e.message)}</div>`).join('') || '<p class="muted">No data.</p>';
      const osq = sensors.find(s => s.name === 'osquery');
      const installBox = inst => {
        if (!inst || inst.host_agent_online === false) {
          return `<div class="ov-need-owner">Optional host agent is offline. Start <code>python -m agentoodle.overseer.host_agent</code> only if you want osquery/system host telemetry.</div>`;
        }
        if (inst.osquery_installed) return '';
        return `<div class="ov-install"><b>osquery is not installed.</b> Adds process, network, and program checks.
          ${owner() ? `<button class="button small" id="ovInstallOsquery">Install osquery</button>` : '<span class="muted">Sign in above to install it.</span>'}
          ${inst.install ? `<div>Install: <b>${esc(inst.install.state)}</b></div>` : ''}</div>`;
      };
      const fold = (title, rows) => `<details class="ov-log-fold"><summary>${esc(title)} <span class="muted small">(${rows.length} events)</span></summary>${list(rows)}</details>`;
      el.innerHTML = `<div class="ov-inst"></div><h3>Sensors</h3><table class="ov-table"><tr><th>Sensor</th><th>On</th><th>Healthy</th><th>Last seen</th><th>Detail</th><th></th></tr>
        ${sensors.map(s => `<tr><td>${esc(s.name)}${s.name === 'activitywatch' ? ' <small>(privacy-sensitive)</small>' : ''}${s.name === 'wazuh' ? ' <small>(optional)</small>' : ''}</td><td>${s.enabled ? 'on' : 'off'}</td><td>${s.healthy == null ? '—' : s.healthy ? '✅' : '❌'}</td><td>${fmtDate(s.last_seen)}</td><td>${esc(s.detail)}</td>
          <td>${owner() ? `<button class="button small" data-sensor="${s.name}" data-on="${s.enabled ? 0 : 1}">${s.enabled ? 'Turn off' : 'Turn on'}</button>` : ''}</td></tr>`).join('')}</table>
        ${fold('System telemetry', c.system)}${fold('osquery checks', c.osquery)}${fold('ActivityWatch', c.activitywatch)}${fold('Wazuh alerts', c.wazuh)}`;
      let inst; try { inst = await api(`${OV}/computer/install`); } catch (e) { inst = { host_agent_online: false, error: e.message }; }
      const box = el.querySelector('.ov-inst');
      if (box) box.innerHTML = installBox(inst);
    },

    async memory(el) {
      if (!owner()) { el.innerHTML = needOwner('see and shape your memory domains'); return; }
      const [d, hist, be] = await Promise.all([ownerApi(`${OV}/memory/domains?include_inactive=1`), ownerApi(`${OV}/memory/history?limit=40`), ownerApi(`${OV}/memory/backend`)]);
      const name = Object.fromEntries(d.domains.map(x => [x.id, x.name]));
      const act = d.domains.filter(x => x.status === 'active' || x.status === 'pending_authorization');
      const old = d.domains.filter(x => !act.includes(x));
      const card = x => `<div class="ov-dom ${x.sensitive ? 'sensitive' : ''} ${x.status}" data-dom="${x.id}">
          <div class="ov-dom-head"><b>${esc(x.name)}</b> <small>v${x.version} · confidence ${x.confidence}</small></div>
          <div class="muted">${esc(x.description)}</div>
          <div><small>${x.memories} memories · ${x.entities} entities · ${esc(x.status)}</small></div>
          ${x.status === 'pending_authorization' ? `<div class="ov-auth">🔒 Sensitive. Nothing is used until you decide.
              <button class="button small" data-auth="1" data-id="${x.id}">Allow this domain</button>
              <button class="button small danger" data-auth="0" data-id="${x.id}">Decline &amp; delete</button></div>` : ''}
        </div>`;
      el.innerHTML = `<p class="muted">No predefined categories: domains are discovered from what you tell me and stay a hypothesis that can merge, split or be archived.
          Storage: <b>${esc(be.backend)}</b> · embeddings: <b>${esc(be.embedding_model || 'none')}</b></p>
        <div class="ov-mem-in"><textarea id="ovMemText" rows="3" placeholder="Tell me anything: a company you're building, an architecture, a person, a skill you're learning…"></textarea>
          <div><button class="button" id="ovMemIngest">Remember</button> <button class="button" id="ovMemEvolve">Re-organise (evolve)</button></div></div>
        <div id="ovMemTrace"></div>
        <h3>Domains (${act.length})</h3><div class="ov-doms">${act.map(card).join('') || '<p class="muted">Nothing yet.</p>'}</div>
        ${d.links.length ? `<h3>Connections</h3><ul>${d.links.map(l => `<li>${esc(name[l.a] || l.a)} ⟷ ${esc(name[l.b] || l.b)} <small>(${pct(l.strength)}${l.reason ? `: ${esc(l.reason)}` : ''})</small></li>`).join('')}</ul>` : ''}
        ${old.length ? `<details><summary>Merged / split / archived (${old.length})</summary><div class="ov-doms">${old.map(card).join('')}</div></details>` : ''}
        <div id="ovDomDetail"></div>
        <h3>Structural history</h3><div class="ov-hist">${hist.map(h => `<div class="ov-ev"><time>${fmtDate(h.ts)}</time> <b>${esc(h.action)}</b> ${h.domains.map(i => esc(name[i] || i.slice(0, 8))).join(' + ')} <small>by ${esc(h.actor)}</small> <small class="muted">${esc(JSON.stringify(h.detail)).slice(0, 220)}</small></div>`).join('')}</div>`;
    },

    async profile(el) {
      if (!owner()) { el.innerHTML = needOwner('see what is believed about you'); return; }
      const [prof, review, consents, untrue] = await Promise.all([ownerApi(`${OV}/vault/profile`), ownerApi(`${OV}/vault/review`), ownerApi(`${OV}/vault/consents`), ownerApi(`${OV}/vault/rejected`)]);
      const perms = ['observe', 'remember', 'analyse', 'infer', 'share', 'act'];
      el.innerHTML = `
        <h3>Is this still true?</h3>
        ${review.map(m => `<div class="ov-item"><span class="ov-pill">${esc(m.category)}</span> <span class="ov-pill">${esc(m.memory_type)} ${m.confidence}</span> ${esc(m.statement)}
          <button class="button small primary" data-confirm="${m.id}" data-true="1">Yes</button><button class="button small" data-confirm="${m.id}" data-true="0">No</button></div>`).join('') || '<p class="muted">Nothing to confirm.</p>'}
        ${untrue.length ? `<details><summary>You said No to ${untrue.length} (kept, not used)</summary>${untrue.map(m => `<div class="ov-item"><span class="ov-pill">${esc(m.category)}</span> ${esc(m.statement)}
          <button class="button small" data-confirm="${m.id}" data-true="1">It is true</button></div>`).join('')}</details>` : ''}
        <h3>What Agentoodle believes about you</h3>
        <div class="ov-row"><select id="ovMemCat">${Object.keys(prof).map(c => `<option>${c}</option>`).join('')}</select><input id="ovMemText" placeholder="Tell it something (explicit fact)"><input id="ovMemDays" type="number" min="1" placeholder="temporary? days" style="width:130px"><button class="button small primary" id="ovMemAdd">Remember</button></div>
        ${Object.entries(prof).filter(([, v]) => v.length).map(([cat, items]) => `<h4>${esc(cat)}</h4>${items.map(m => `
          <div class="ov-item mem-${esc(m.status)}"><span class="ov-pill">${esc(m.memory_type)}</span> <span class="ov-pill">${m.confidence}</span> ${esc(m.statement)}
            <small class="muted">${esc(m.source)} · first ${fmtDate(m.first_observed)} · confirmed ${fmtDate(m.last_confirmed) || 'never'} · ${esc(m.status)}</small>
            ${whyBtn('memory', m.id)} <button class="button small ghost" data-correct="${m.id}">Correct</button><button class="button small ghost danger" data-forget="${m.id}">Delete</button></div>`).join('')}`).join('') || '<p class="muted">Nothing stored yet.</p>'}
        <h3>Consent (per category)</h3>
        <table class="ov-table"><tr><th>Category</th>${perms.map(p => `<th>${p}</th>`).join('')}</tr>
          ${Object.entries(consents).map(([cat, c]) => `<tr><td>${cat}</td>${perms.map(p => `<td><input type="checkbox" data-consent="${cat}" data-perm="${p}" ${c[p] ? 'checked' : ''}></td>`).join('')}</tr>`).join('')}</table>
        <div class="ov-row"><button class="button" id="ovAccessLog">Who accessed my data</button><button class="button" id="ovSlices">What was shared with agents</button>
          <button class="button" id="ovExport">Export everything</button><button class="button" id="ovRecovery">Show recovery key</button><button class="button danger" id="ovDeleteAll">Delete everything about me</button></div>
        <div id="ovProfileExtra"></div>`;
    },


    async intelligence(el) {
      if (!owner()) { el.innerHTML = needOwner('see how it thinks, forecasts, and plans'); return; }
      el.innerHTML = '<p class="muted">Loading intelligence console…</p>';
      let d, evo = null;
      try {
        [d, evo] = await Promise.all([
          ownerApi(`${OV}/intel`),
          api('/api/v1/evomind/status').catch(() => null),
        ]);
      } catch (e) { el.innerHTML = `<p class="error">${esc(e.message)}</p>`; return; }
      const when = s => s ? esc(String(s).slice(0, 16).replace('T', ' ')) : '';
      const none = t => `<p class="ov-empty-inline">${t}</p>`;
      const SENS = ['calendar', 'email', 'messages', 'screen'];
      let sensors = [];
      try { sensors = (await api(`${OV}/sensors`)).filter(x => SENS.includes(x.name)); } catch (e) { /* optional */ }
      const HOW = {
        calendar: 'Set OVERSEER_CALENDAR_ICS in .env to your calendar\'s secret iCal link or local .ics file.',
        email: 'Set OVERSEER_IMAP_HOST, OVERSEER_IMAP_USER and OVERSEER_IMAP_PASSWORD (app password) in .env. Read-only: senders & subjects only.',
        messages: 'Learns from chats already connected under Integrations (e.g. Telegram). Off until enabled.',
        screen: 'Off until enabled AND host agent runs with --screen 10. Vision label only; images are never stored.',
      };
      const cal = d.calibration || {};
      const openPreds = (d.predictions || []).filter(p => p.status === 'open').length;
      const activePlans = (d.plans || []).filter(p => p.status === 'active').length;
      const evoC = evo?.counts || {};
      const evoA = evo?.assurance_latest || null;
      const evoVerdict = evoA?.verdict || 'unknown';
      const evoVerdictCls = evoVerdict === 'healthy' ? 'ok' : evoVerdict === 'degraded' ? 'warn' : 'muted';
      const card = (title, count, body, sub = '') => `
        <section class="ov-section-card">
          <div class="ov-section-head">
            <h4>${title}${count !== null ? ` <span class="ov-pill${count > 0 && title === 'Contradictions' ? ' warn' : ''}">${count}</span>` : ''}</h4>
            ${sub ? `<span class="ov-section-sub">${sub}</span>` : ''}
          </div>
          <div class="ov-section-body">${body}</div>
        </section>`;
      const bridgeHtml = evo ? `
        <div class="ov-bridge-bar">
          <div class="ov-bridge-info">
            <span class="ov-bridge-title">EvoMind Cognitive Foundation</span>
            <span class="ov-pill ${evoVerdictCls}">Assurance: ${esc(evoVerdict)}</span>
            ${evo.pgvector_enabled ? '<span class="ov-pill info">pgvector</span>' : ''}
          </div>
          <div class="ov-bridge-stats">
            <span><b>${Number(evoC.assertions_active || 0).toLocaleString()}</b> assertions</span>
            <span><b>${Number(evoC.patches || 0).toLocaleString()}</b> CDM patches</span>
            <span><b>${Number(evoC.outcomes || 0).toLocaleString()}</b> outcomes</span>
            <span><b>${Number(evoC.rules_active || 0)}/${Number(evoC.rules_total || 0)}</b> rules</span>
            ${evoC.contradictions_open ? `<span class="ov-pill warn">${evoC.contradictions_open} open conflicts</span>` : ''}
            <a class="ov-bridge-link" href="#/memory">Open EvoMind →</a>
          </div>
        </div>` : '';

      const reviewBody = `${d.review.length ? d.review.map(q => `
        <div class="ov-item">
          <div class="ov-item-head"><span class="ov-item-title">“${esc(q.statement)}”</span>${whyBtn('memory', q.id)}</div>
          <div class="ov-item-meta">${esc(q.why)}</div>
          <div class="ov-item-actions">
            <button class="small-button success" data-intel-confirm="${q.id}" data-v="1">Still true</button>
            <button class="small-button danger" data-intel-confirm="${q.id}" data-v="0">Not any more</button>
          </div>
        </div>`).join('') : none('All facts are within shelf life (30d volatile · 120d preferences · 365d stable).')}
        ${d.faded.length ? `<details class="ov-log-fold"><summary>${d.faded.length} faded fact(s) (kept, not used)</summary>${d.faded.map(f => `<div class="ov-item"><div class="ov-item-head"><span>${esc(f.statement)}</span><button class="small-button" data-intel-restore="${f.id}">Restore</button></div></div>`).join('')}</details>` : ''}`;

      const contradictionsBody = d.contradictions.length ? d.contradictions.map(c => `
        <div class="ov-item">
          <div class="ov-compare-pair">
            <div class="ov-compare-box"><b>${esc(c.a.type)}</b>${esc(c.a.text)}${['memory', 'world'].includes(c.a.type) ? whyBtn(c.a.type, c.a.id) : ''}</div>
            <div class="ov-compare-box"><b>${esc(c.b.type)}</b>${esc(c.b.text)}${['memory', 'world'].includes(c.b.type) ? whyBtn(c.b.type, c.b.id) : ''}</div>
          </div>
          <div class="ov-item-meta"><span>${esc(c.note)}</span><span class="ov-pill warn">${pct(c.score)} sure</span>${whyBtn('link', c.id)}</div>
          <div class="ov-item-actions">
            <button class="small-button" data-intel-link="${c.id}" data-s="resolved">Resolved</button>
            <button class="small-button ghost" data-intel-link="${c.id}" data-s="dismissed">Not a contradiction</button>
          </div>
        </div>`).join('') : none('No open conflicts across owner facts, world model, or recent answers.');

      const whatIfBody = `
        <p class="ov-empty-inline">Simulate a change before acting. Nothing is modified.</p>
        <div class="ov-ask"><input id="ovWhatIf" class="input" placeholder="What if I move the FreightLane call to next week?"><button class="button small primary" id="ovWhatIfGo">Simulate</button></div>
        <div id="ovWhatIfOut"></div>`;

      const plansBody = `
        <div class="ov-ask"><input id="ovPlanText" class="input" placeholder="Follow up with Priya on Friday if there's no reply"><button class="button small primary" id="ovPlanGo">Make plan</button><button class="button small" id="ovPlanCheck">Check now</button></div>
        ${d.plans.length ? d.plans.map(p => `
          <div class="ov-item">
            <div class="ov-item-head">
              <span class="ov-item-title">${esc(p.goal)}</span>
              <span class="ov-item-row"><span class="ov-pill ${p.status === 'active' ? 'info' : 'muted'}">${esc(p.status)}</span>${p.status === 'active' ? `<button class="small-button danger" data-intel-cancel="${p.id}">Cancel</button>` : ''}</span>
            </div>
            <div class="ov-table-wrap"><table class="ov-table"><tr><th>Step</th><th>When</th><th>Only if</th><th>Action</th><th>Status</th></tr>
              ${p.steps.map(s => `<tr><td>${esc(s.title)}</td><td class="ov-nowrap">${when(s.when)}</td><td>${s.condition.type === 'always' ? '—' : esc(s.condition.type.replace(/_/g, ' ') + ' ' + s.condition.who)}</td><td>${esc(s.action)} <small class="muted">(${esc(s.class)})</small></td><td><span class="ov-pill">${esc(s.status)}</span>${s.result ? `<div class="small muted">${esc(s.result)}</div>` : ''}</td></tr>`).join('')}
            </table></div>
            <details class="ov-log-fold"><summary>Check-ins (${p.log.length})</summary>${p.log.map(l => `<div class="small muted">${when(l.at)} — ${esc(l.what)}</div>`).join('') || '<span class="small muted">None yet.</span>'}</details>
          </div>`).join('') : none('No multi-day plans scheduled yet.')}`;

      const forecastsBody = `
        ${cal.summary ? `<div class="ov-item-meta"><span class="ov-pill info">Calibration</span><span>${esc(cal.summary)}</span></div>` : ''}
        ${(cal.buckets || []).length ? `<div class="ov-table-wrap"><table class="ov-table"><tr><th>Stated chance</th><th>Forecasts</th><th>Came true</th></tr>${cal.buckets.map(b => `<tr><td>${esc(b.said)}</td><td>${b.n}</td><td>${pct(b.came_true)}</td></tr>`).join('')}</table></div>` : ''}
        ${d.predictions.length ? `<div class="ov-table-wrap"><table class="ov-table"><tr><th>Forecast</th><th>Chance</th><th>Due</th><th>Result</th><th>2nd opinion</th></tr>${d.predictions.map(p => {
          const stCls = p.status === 'true' ? 'ok' : p.status === 'false' ? 'bad' : p.status === 'open' ? 'info' : 'muted';
          const stLabel = p.status === 'open' ? 'Open' : p.status === 'true' ? 'True' : p.status === 'false' ? 'False' : 'Unknown';
          return `<tr>
            <td>${esc(p.statement)}${whyBtn('prediction', p.id)}<div class="small muted">${esc(p.basis)}</div></td>
            <td class="ov-nowrap"><b>${pct(p.probability)}</b><div class="small muted">${esc(p.in_words)}</div></td>
            <td class="ov-nowrap">${when(p.resolve_by)}<div class="small muted">${esc(p.check.type === 'market' ? `${p.check.symbol} ${p.check.op} ${p.check.value}` : 'news')}</div></td>
            <td><span class="ov-pill ${stCls}">${stLabel}</span>${p.resolution ? `<div class="small muted">${esc(p.resolution)}</div>` : ''}</td>
            <td><small class="muted">${esc((p.detail.second_opinion || {}).verdict || '—')}</small></td>
          </tr>`;
        }).join('')}</table></div>` : none('No forecasts yet. Click "Forecast now" above or wait for the daily cycle.')}`;

      const causesBody = d.causes.length ? `<div class="ov-table-wrap"><table class="ov-table"><tr><th>Cause</th><th>Effect</th><th>Basis</th><th>Sure</th><th>2nd opinion</th></tr>${d.causes.map(c =>
        `<tr><td>${esc(c.a.text)}</td><td>${esc(c.b.text)}</td><td>${esc(c.note)}${whyBtn('link', c.id)}</td><td class="ov-nowrap">${pct(c.score)}</td><td><small class="muted">${esc((c.detail.second_opinion || {}).verdict || '—')}${(c.detail.second_opinion || {}).checker ? ` (${esc(c.detail.second_opinion.checker)})` : ''}</small></td></tr>`).join('')}</table></div>`
        : none('No cause-and-effect links inferred yet.');

      const linksBody = d.world_links.length ? `<div class="ov-table-wrap"><table class="ov-table"><tr><th>Link</th><th>Method</th><th></th></tr>${d.world_links.map(x =>
        `<tr><td>${esc(x.note)}${whyBtn('link', x.id)}</td><td class="ov-nowrap"><small class="muted">${esc(x.detail.method || '')} · ${pct(x.score)}</small></td><td class="ov-nowrap">${x.status === 'open' ? `<button class="small-button" data-intel-link="${x.id}" data-s="dismissed">Dismiss</button>` : `<span class="ov-pill muted">${esc(x.status)}</span>`}</td></tr>`).join('')}</table></div>`
        : none('Nothing in recent news touches your tracked context yet.');

      const learningBody = `
        ${d.learning.kinds.length ? `<div class="ov-table-wrap"><table class="ov-table"><tr><th>Task kind</th><th>Runs</th><th>OK</th><th>Best agent</th><th>Failing tools</th></tr>${d.learning.kinds.map(k =>
          `<tr><td><b>${esc(k.kind)}</b></td><td class="ov-nowrap">${k.runs}</td><td class="ov-nowrap">${pct(k.success_rate)}</td><td>${k.agents[0] ? `${esc(k.agents[0].name)} <small class="muted">(${pct(k.agents[0].success_rate)})</small>` : '—'}</td><td><small class="muted">${esc(k.tools.filter(t => t.runs >= 2 && t.success_rate < 0.5).map(t => `${t.name} ${pct(1 - t.success_rate)}`).join(', ') || '—')}</small></td></tr>`).join('')}</table></div>`
          : none('No completed runs learned from yet.')}
        ${d.learning.procedures.length ? `<details class="ov-log-fold"><summary>Reusable procedures (${d.learning.procedures.length})</summary>${d.learning.procedures.map(p => `<div class="ov-item"><div class="ov-item-head"><b>${esc(p.kind)}</b><span class="ov-pill">${p.successes} ok / ${p.failures} fail · ${p.uses}×</span></div><div class="small">${p.steps.map(s => esc(s.tool + (s.action ? `(${s.action})` : ''))).join(' → ')}</div><div class="small muted">e.g. ${esc(p.example)}</div></div>`).join('')}</details>` : ''}
        ${(d.learning.playbooks || []).length ? `<details class="ov-log-fold"><summary>Self-authored guides (${d.learning.playbooks.length})</summary>${d.learning.playbooks.map(p => `<div class="ov-item"><div class="ov-item-head"><b>${p.tool ? 'Tool: ' : ''}${esc(p.name)}</b>${p.guide.text ? `<span class="ov-pill ${p.on_trial ? 'warn' : 'ok'}">${p.on_trial ? 'on trial' : 'in use'} · v${esc(p.guide.version)}</span>` : ''}</div><div class="ov-item-meta">${p.guide.grades.length ? `Grades: ${esc(p.guide.grades.join(', '))}` : ''}${p.before.length ? ` (before: ${esc(p.before.join(', '))})` : ''}${p.taken_back ? ` · ${p.taken_back} rolled back` : ''}</div>${p.guide.text ? `<div class="small">${esc(p.guide.text).replace(/\n/g, '<br>')}</div>` : ''}${p.notes.map(n => `<div class="small muted">• ${esc(n.text)} (helped ${n.helped}, harmed ${n.hurt})</div>`).join('')}</div>`).join('')}</details>` : ''}`;

      const enabledSens = SENS.filter(n => { const x = sensors.find(y => y.name === n); return x ? x.enabled : (n === 'calendar' || n === 'email'); }).length;
      const perceptionDrawer = `
        <details class="ov-section-card" style="margin-top:12px"${d.calendar.length ? ' open' : ''}>
          <summary class="ov-section-head">
            <h4><span class="ov-section-caret">▸</span> Perception Sources <span class="ov-pill">${enabledSens}/${SENS.length} on</span></h4>
            <span class="ov-section-sub">Calendar, email, messages &amp; screen context${d.calendar.length ? ` · ${d.calendar.length} upcoming event(s)` : ''}</span>
          </summary>
          <div class="ov-section-body">
            <div class="ov-table-wrap"><table class="ov-table"><tr><th>Source</th><th>On</th><th>Status</th><th>Setup</th></tr>
              ${SENS.map(n => {
                const x = sensors.find(y => y.name === n) || {};
                const on = x.enabled !== undefined ? x.enabled : (n === 'calendar' || n === 'email');
                return `<tr><td><b>${n}</b></td><td><input type="checkbox" data-intel-sensor="${n}" ${on ? 'checked' : ''}></td><td class="ov-nowrap"><small class="muted">${esc(x.detail || 'not configured')}</small></td><td><small class="muted">${esc(HOW[n])}</small></td></tr>`;
              }).join('')}
            </table></div>
            ${d.calendar.length ? `<details class="ov-log-fold"><summary>Upcoming calendar (${d.calendar.length})</summary>${d.calendar.map(e => `<div class="small"><span class="ov-nowrap muted">${when(e.start)}</span> — ${esc(e.summary)}${e.location ? ` @ ${esc(e.location)}` : ''}</div>`).join('')}</details>` : ''}
          </div>
        </details>`;

      el.innerHTML = `
        <div class="ov-intel-head">
          <div>
            <h3>Intelligence</h3>
            <p>Owner-scoped reasoning: freshness checks, conflicts, forecasts, simulations, and multi-day plans. Authoritative WEM / CDM / PLE memory and Assurance live in EvoMind.</p>
          </div>
          <div class="ov-intel-btns">
            <button class="button primary small" id="ovIntelRun">Think now</button>
            <button class="button small" id="ovIntelForecast">Forecast now</button>
          </div>
        </div>
        ${bridgeHtml}
        <div class="ov-kpi-strip">
          <div class="ov-kpi-tile${d.review.length ? ' has-alert' : ''}"><small>Needs review</small><b>${d.review.length}</b><span>${d.faded.length ? `${d.faded.length} faded` : 'All fresh'}</span></div>
          <div class="ov-kpi-tile${d.contradictions.length ? ' has-alert' : ''}"><small>Contradictions</small><b>${d.contradictions.length}</b><span>${d.contradictions.length ? 'Needs decision' : 'No open conflicts'}</span></div>
          <div class="ov-kpi-tile"><small>Causes inferred</small><b>${d.causes.length}</b><span>${d.world_links.length} news links</span></div>
          <div class="ov-kpi-tile"><small>Open forecasts</small><b>${openPreds}</b><span>${d.predictions.length} total tracked</span></div>
          <div class="ov-kpi-tile"><small>Active plans</small><b>${activePlans}</b><span>${d.plans.length} total plans</span></div>
        </div>
        <div class="ov-intel-grid">
          <div class="ov-intel-col">
            ${card('Needs Review', d.review.length, reviewBody, 'Freshness checks')}
            ${card('Contradictions', d.contradictions.length, contradictionsBody, 'Conflict resolution')}
            ${card('What-If Simulator', null, whatIfBody, 'Dry-run analysis')}
            ${card('Plans Over Days', activePlans, plansBody, 'Guardian-checked steps')}
          </div>
          <div class="ov-intel-col">
            ${card('Forecasts & Calibration', d.predictions.length, forecastsBody, 'Tracked predictions')}
            ${card('Causes Inferred', d.causes.length, causesBody, '2nd-opinion checked')}
            ${card('News Linked to You', d.world_links.length, linksBody, 'World relevance')}
            ${card('Task Learning & Guides', d.learning.kinds.length, learningBody, 'Empirical run stats')}
          </div>
        </div>
        ${perceptionDrawer}`;

      const busy = (b, t) => { b.disabled = true; b.textContent = t; };
      el.querySelector('#ovIntelRun').onclick = async e => { busy(e.target, 'Thinking…'); try { await ownerApi(`${OV}/intel/run`, { method: 'POST' }); } catch (x) { alert(x.message); } redraw(el); };
      el.querySelector('#ovIntelForecast').onclick = async e => { busy(e.target, 'Forecasting…'); try { await ownerApi(`${OV}/intel/forecast`, { method: 'POST' }); } catch (x) { alert(x.message); } redraw(el); };
      el.querySelector('#ovPlanCheck').onclick = async e => { busy(e.target, 'Checking…'); try { await ownerApi(`${OV}/plans/check`, { method: 'POST' }); } catch (x) { alert(x.message); } redraw(el); };
      el.querySelector('#ovPlanGo').onclick = async e => {
        const text = filled('ovPlanText'); if (!text) return;
        busy(e.target, 'Planning…'); try { await ownerApi(`${OV}/plans`, { method: 'POST', body: JSON.stringify({ text }) }); } catch (x) { alert(x.message); } redraw(el); };
      el.querySelector('#ovWhatIfGo').onclick = async e => {
        const question = filled('ovWhatIf'); if (!question) return;
        const out = el.querySelector('#ovWhatIfOut'); busy(e.target, 'Simulating…'); out.innerHTML = '';
        try {
          const w = await ownerApi(`${OV}/whatif`, { method: 'POST', body: JSON.stringify({ question }) });
          out.innerHTML = `<div class="ov-onething"><b>Advice: ${esc({ yes: 'go ahead', with_care: 'go ahead carefully', no: 'do not do this yet' }[w.proceed] || w.proceed)}</b> (${pct(w.confidence)} sure)
            ${w.consequences.length ? `<p><b>What would change</b></p><ul>${w.consequences.map(c => `<li>${esc(c)}</li>`).join('')}</ul>` : ''}
            <p><b>What could break</b></p>${w.breaks.length ? `<ul>${w.breaks.map(b => `<li>${esc(b.what)} — ${esc(b.why || '')}</li>`).join('')}</ul>` : '<p class="muted">Nothing I can see.</p>'}
            ${w.safer_alternative ? `<p><b>Safer:</b> ${esc(w.safer_alternative)}</p>` : ''}<small class="muted">Looked at: ${esc(Object.entries(w.looked_at || {}).map(([k, v]) => `${v} ${k}`).join(', '))}</small></div>`;
        } catch (x) { out.innerHTML = `<p class="error">${esc(x.message)}</p>`; }
        e.target.disabled = false; e.target.textContent = 'Simulate'; };
      el.onclick = async ev => {
        const t = ev.target;
        try {
          if (t.dataset.intelConfirm) { await ownerApi(`${OV}/vault/memories/${t.dataset.intelConfirm}/confirm`, { method: 'POST', body: JSON.stringify({ still_true: t.dataset.v === '1' }) }); redraw(el); }
          else if (t.dataset.intelRestore) { await ownerApi(`${OV}/intel/memory/${t.dataset.intelRestore}/restore`, { method: 'POST' }); redraw(el); }
          else if (t.dataset.intelLink) { await ownerApi(`${OV}/intel/links/${t.dataset.intelLink}`, { method: 'POST', body: JSON.stringify({ status: t.dataset.s }) }); redraw(el); }
          else if (t.dataset.intelCancel) { if (await AgentoodleUI.confirm('Cancel this plan?', { title: 'Cancel plan', confirmLabel: 'Cancel plan', danger: true })) { await ownerApi(`${OV}/plans/${t.dataset.intelCancel}`, { method: 'DELETE' }); redraw(el); } }
        } catch (x) { alert(x.message); }
      };
      el.onchange = async ev => {
        const t = ev.target; if (!t.dataset.intelSensor) return;
        try { await ownerApi(`${OV}/sensors/${t.dataset.intelSensor}`, { method: 'PUT', body: JSON.stringify({ enabled: t.checked }) }); }
        catch (x) { alert(x.message); t.checked = !t.checked; }
      };
    },

    async understanding(el) {
      if (!owner()) { el.innerHTML = needOwner('see what is known about you'); return; }
      el.innerHTML = '<p class="muted">Studying what I know about you and your world… the first time can take a minute or two.</p>';
      const draw = (c, notes) => {
        const LV = { rich: 'ov-lv-rich', growing: 'ov-lv-growing', thin: 'ov-lv-thin', empty: 'ov-lv-empty' };
        const area = a => `<div class="ov-area ${LV[a.level]}"><div class="ov-area-head"><b>${esc(a.name)}</b><span class="ov-lv">${esc(a.level)}</span></div>
          <small>${a.facts} fact${a.facts === 1 ? '' : 's'}${a.world ? ` · 🌍 ${a.world} world` : ''}${a.held ? ` · ${a.held} held 🔒` : ''}${Object.keys(a.levels || {}).length ? ' · ' + Object.entries(a.levels).map(([k, v]) => `${k}:${v}`).join(' ') : ''}</small>
          ${a.domains.length ? `<small class="muted">${a.domains.map(d => esc(d.name)).join(', ')}</small>` : ''}
          ${a.ask ? `<div class="ov-ask"><small>❓ ${esc(a.ask)}</small><button class="small-button" data-cov-answer="${esc(a.name)}" data-q="${esc(a.ask)}">Answer</button></div>` : ''}</div>`;
        const st = { active: '🟢', emerging: '🟡', missing: '⚪' };
        el.innerHTML = `<div class="ov-cov-top"><div><h3>🌐 ${esc(c.name || 'Universal Context Intelligence')}</h3>
            <p class="muted">${c.total_facts} facts · ${c.summary.rich} rich · ${c.summary.growing} growing · ${c.summary.thin} thin · ${c.summary.empty} empty · judged by ${esc(c.judged_by)}.
            ${esc(c.note)}</p></div><div><button class="button primary" id="ovCovStudy">Study now</button> <button class="button" id="ovCovEdit">Edit model</button></div></div>
          ${notes && notes.length ? `<div class="ov-onething"><b>📝 What changed since my last study:</b><ul>${notes.map(n => `<li>${esc(n)}</li>`).join('')}</ul></div>` : ''}
          ${c.proposals.length ? `<h3>💡 Areas I propose adding</h3>${c.proposals.map((p, i) => `<div class="ov-area"><b>${esc(p.name)}</b> <small class="muted">→ ${esc(p.group)}</small><br><small>${esc(p.about)}</small>
            <button class="small-button success" data-cov-add="${i}">Add this area</button></div>`).join('')}` : ''}
          ${c.groups.map(g => `<h3>${esc(g.name)} <small class="muted">${g.summary.rich + g.summary.growing}/${g.areas.length} known</small></h3><div class="ov-area-grid">${g.areas.map(area).join('')}</div>`).join('')}
          <h3>🧭 Environmental levels</h3><div class="ov-levels">${c.levels.map(l => `<div class="ov-level ${l.facts || l.world ? 'on' : ''}"><b>${esc(l.code)}</b> ${esc(l.name)}<small>${l.facts}${l.world ? ` +🌍${l.world}` : ''}</small></div>`).join('')}</div>
          <h3>🔗 Cross-area connections</h3>${c.connections.length ? `<table class="ov-table"><tr><th>Area</th><th>Area</th><th>Facts</th><th>Relations</th><th>Example</th></tr>${c.connections.map(x =>
            `<tr><td>${esc(x.a)}</td><td>${esc(x.b)}</td><td>${x.facts}</td><td>${x.relations}</td><td>${esc(x.example)}</td></tr>`).join('')}</table>` : '<p class="muted">No connections found yet.</p>'}
          <h3>Cognitive dimensions</h3><div class="ov-table-wrap"><table class="ov-table"><tr><th>Status</th><th>Dimension</th><th>What it means</th><th>Evidence</th></tr>${c.intelligence.map(i =>
            `<tr><td class="ov-nowrap"><span class="ov-pill ${i.strength === 'active' ? 'ok' : i.strength === 'emerging' ? 'warn' : 'muted'}">${esc(i.strength)}</span></td><td><b>${esc(i.name)}</b></td><td>${esc(i.about)}</td><td>${esc(i.evidence)}</td></tr>`).join('')}</table></div>
          <h3>🗺 World · Personal context · Intelligence</h3><table class="ov-table">
            <tr><td><b>World model</b> (what exists)</td><td>${c.models.world_model.world_facts || 0} world facts · ${c.models.world_model.impacts || 0} impacts on you · ${c.models.world_model.entities} entities${Object.keys(c.models.world_model.kinds).length ? ' · ' + Object.entries(c.models.world_model.kinds).map(([k, v]) => `${esc(k)} ${v}`).join(', ') : ''} · ${c.models.world_model.facts_beyond_personal} facts beyond your personal circle</td></tr>
            <tr><td><b>Personal context</b> (you and your world)</td><td>${c.models.personal_context.facts} facts · ${c.models.personal_context.held} held</td></tr>
            <tr><td><b>Intelligence</b> (what it infers)</td><td>${c.models.intelligence_model.relations} relations · ${c.models.intelligence_model.causal} causal · ${c.models.intelligence_model.inferences} observations/inferences</td></tr></table>`;
        el.querySelector('#ovCovStudy').onclick = async e => {
          e.target.disabled = true; e.target.textContent = 'Studying…';
          try { const r = await ownerApi(`${OV}/memory/coverage/refresh`, { method: 'POST' }); draw(r, r.notes.length ? r.notes : ['Nothing changed since my last study.']); }
          catch (err) { alert(err.message); e.target.disabled = false; e.target.textContent = 'Study now'; }
        };
        el.querySelector('#ovCovEdit').onclick = async () => {
          const m = await ownerApi(`${OV}/memory/coverage/model`);
          el.innerHTML = `<p class="muted">Groups → areas (an area may have its own "areas" to nest), environmental levels and intelligence dimensions. Set "enabled": false to hide one. A view only: nothing is collected or moved.</p>
            <textarea id="ovCovModel" class="ov-con" rows="32">${esc(JSON.stringify(m, null, 2))}</textarea>
            <button class="button primary" id="ovCovSave">Save model</button> <button class="button" id="ovCovBack">Back</button>`;
          el.querySelector('#ovCovBack').onclick = () => redraw(el);
          el.querySelector('#ovCovSave').onclick = async () => {
            try { await ownerApi(`${OV}/memory/coverage/model`, { method: 'PUT', body: JSON.stringify(JSON.parse(el.querySelector('#ovCovModel').value)) }); redraw(el); }
            catch (err) { alert(err.message); }
          };
        };
        el.querySelectorAll('[data-cov-add]').forEach(b => b.onclick = async () => {
          const p = c.proposals[Number(b.dataset.covAdd)];
          try { await ownerApi(`${OV}/memory/coverage/areas`, { method: 'POST', body: JSON.stringify({ group: p.group, name: p.name, about: p.about, ask: p.ask }) }); redraw(el); }
          catch (err) { alert(err.message); }
        });
        el.querySelectorAll('[data-cov-answer]').forEach(b => b.onclick = async () => {
          const text = await AgentoodleUI.prompt(b.dataset.q, '', { title: 'Answer', confirmLabel: 'Save' });
          if (!text || !text.trim()) return;
          b.disabled = true; b.textContent = 'Remembering…';
          try { await ownerApi(`${OV}/memory/ingest`, { method: 'POST', body: JSON.stringify({ text }) }); b.textContent = '✓ Remembered (Study now to update)'; }
          catch (err) { alert(err.message); b.disabled = false; b.textContent = 'Answer'; }
        });
      };
      try { draw(await ownerApi(`${OV}/memory/coverage`)); }
      catch (err) { el.innerHTML = `<div class="ov-warn">${esc(err.message)}</div>`; }
    },

    async commitments(el) {
      const c = await api(`${OV}/commitments`);
      const dedupe = rows => {
        const m = new Map();
        for (const r of rows) {
          const k = `${r.kind}|${r.who}|${r.what}`;
          if (m.has(k)) m.get(k).count += 1;
          else m.set(k, { ...r, count: 1 });
        }
        return [...m.values()];
      };
      const list = (rows, empty) => {
        const d = dedupe(rows);
        return d.length ? `<div class="ov-table-wrap"><table class="ov-table"><tr><th>What</th><th>Who</th><th>Detail</th><th class="ov-nowrap">For</th></tr>${d.map(r =>
          `<tr><td class="ov-nowrap">${esc(r.kind)}${r.count > 1 ? ` <span class="ov-pill">×${r.count}</span>` : ''}</td><td>${esc(r.who)}</td><td>${esc(r.what)}${r.until ? ` <b>until ${esc(r.until)}</b>` : ''}</td><td class="ov-nowrap">${esc(r.age)}</td></tr>`).join('')}</table></div>` : `<p class="ov-empty-inline">${empty}</p>`;
      };
      el.innerHTML = `<p class="muted small">Deduplicated from connected messages, promises, approvals, drafts, reminders, and delegated jobs.</p>
        <h3>Waiting on you <span class="ov-pill">${dedupe(c.waiting_on_me).length}</span></h3>${list(c.waiting_on_me, 'Nothing is waiting on you.')}
        <h3>Waiting on others <span class="ov-pill">${dedupe(c.waiting_on_others).length}</span></h3>${list(c.waiting_on_others, 'You are not waiting on anyone.')}`;
    },

    async playbooks(el) {
      const pb = await api(`${OV}/playbooks`);
      const entries = pb && typeof pb === 'object' ? Object.entries(pb) : [];
      const cards = entries.map(([name, cfg]) => {
        const actions = Array.isArray(cfg?.allowed_actions) ? cfg.allowed_actions : (Array.isArray(cfg?.actions) ? cfg.actions : []);
        const title = typeof cfg === 'object' && cfg?.title ? cfg.title : '';
        const desc = typeof cfg === 'object' ? (cfg.guidance || cfg.description || cfg.when || cfg.trigger || '') : String(cfg);
        return `<div class="ov-card">
          <div class="ov-card-head"><b>${esc(name.replace(/_/g, ' '))}</b>${title ? `<span class="ov-pill info">${esc(title)}</span>` : ''}</div>
          ${desc ? `<div class="small muted">${esc(typeof desc === 'string' ? desc : JSON.stringify(desc))}</div>` : ''}
          ${actions.length ? `<div class="ov-item-row">${actions.map(a => `<span class="ov-pill">${esc(a)}</span>`).join('')}</div>` : ''}
        </div>`;
      }).join('') || '<p class="ov-empty-inline">No playbooks defined.</p>';
      el.innerHTML = `${owner() ? '' : needOwner('edit playbooks')}
        <p class="muted small">Allowed actions per response playbook — Guardian always enforces policy.</p>
        <div class="ov-pb-grid">${cards}</div>
        <details class="ov-log-fold"><summary>Raw JSON configuration</summary>
          <textarea id="ovPlaybooks" class="ov-con" rows="20" ${owner() ? '' : 'readonly'}>${esc(JSON.stringify(pb, null, 2))}</textarea>
          ${owner() ? '<div class="ov-actions"><button class="button primary small" id="ovSavePlaybooks">Save playbooks</button></div>' : ''}
        </details>`;
    },

    async audit(el, limit = 50) {
      const [rows, v] = await Promise.all([api(`${OV}/audit?limit=${limit}`), api(`${OV}/audit/verify`)]);
      const cleanTarget = t => String(t || '').replace(/:\s*$/, '');
      const maxSeq = rows.length ? Math.max(...rows.map(r => Number(r.seq || 0))) : 0;
      const gapNote = maxSeq > Number(v.rows_checked || 0) ? ` (latest #${maxSeq}; ${maxSeq - v.rows_checked} pruned/skipped sequence ID(s))` : '';
      const draw = q => {
        const ql = (q || '').trim().toLowerCase();
        const shown = ql ? rows.filter(r => `${r.actor} ${r.action} ${cleanTarget(r.target)}`.toLowerCase().includes(ql)) : rows;
        el.querySelector('#ovAuditBody').innerHTML = shown.map(r => `<tr><td class="ov-nowrap">${r.seq}</td><td class="ov-nowrap">${fmtDate(r.ts)}</td><td>${esc(r.actor)}</td><td>${esc(r.action)}</td><td class="mono small">${esc(cleanTarget(r.target)) || '—'}</td><td class="mono small ov-nowrap">${esc(String(r.hash || '').slice(0, 14))}</td></tr>`).join('');
      };
      el.innerHTML = `<div class="${v.ok ? 'ov-ok' : 'ov-warn'}">Hash chain ${v.ok ? 'intact' : 'BROKEN at #' + v.broken_at_seq} · ${Number(v.rows_checked || 0).toLocaleString()} rows checked${gapNote}</div>
        <div class="ov-row"><input id="ovAuditSearch" type="search" placeholder="Filter actor, action, target…"><span class="small muted">Showing ${rows.length}</span>${limit < 200 ? '<button type="button" class="small-button" id="ovAuditMore">Load 200</button>' : ''}</div>
        <div class="ov-table-wrap"><table class="ov-table"><tr><th class="ov-nowrap">#</th><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Hash</th></tr><tbody id="ovAuditBody"></tbody></table></div>`;
      draw('');
      el.querySelector('#ovAuditSearch')?.addEventListener('input', e => draw(e.target.value));
      el.querySelector('#ovAuditMore')?.addEventListener('click', () => TABS.audit(el, 200));
    },
  };

  // Control Center actions (event delegation)
  document.addEventListener('click', async ev => {
    const t = ev.target; if (!mine(t)) return;
    const act = async fn => { if (t.tagName === 'BUTTON') t.disabled = true; try { await fn(); } catch (e) { alert(e.message); } redraw(t); refreshStatus(); };
    if (t.dataset.approve || t.dataset.deny) {
      const id = t.dataset.approve || t.dataset.deny;
      const area = document.querySelector(`[data-params="${id}"]`);
      let edited = null;
      try { edited = area ? JSON.parse(area.value) : null; } catch { return alert('The content is not valid JSON.'); }
      return act(() => ownerApi(`${OV}/approvals/${id}`, { method: 'POST', body: JSON.stringify({ approve: !!t.dataset.approve, edited_params: t.dataset.approve ? edited : null }) }));
    }
    if (t.dataset.ask) { return askInChat(`Why are you proposing action ${t.dataset.ask}? What happens if I deny it?`); }
    if (t.dataset.ownerAction) return act(() => ownerApi(`${OV}/owner/actions`, { method: 'POST', body: JSON.stringify({ action: t.dataset.ownerAction, target: t.dataset.target }) }));
    if (t.dataset.autonomy) {
      const cur = (await api(`${OV}/permissions`)).policy;
      return act(() => ownerApi(`${OV}/policy`, { method: 'PUT', body: JSON.stringify({ body: { ...cur, autonomy: t.dataset.autonomy }, note: `autonomy → ${t.dataset.autonomy}` }) }));
    }
    if (t.id === 'ovPolicyHistory') { const h = await api(`${OV}/policy/history`); $('ovPanel').insertAdjacentHTML('beforeend', `<pre class="ov-pre">${esc(JSON.stringify(h, null, 2))}</pre>`); }
    if (t.id === 'ovSign') return act(() => ownerApi(`${OV}/constitution/sign`, { method: 'POST' }));
    if (t.id === 'ovCancelAmend') return act(() => ownerApi(`${OV}/constitution/pending`, { method: 'DELETE' }));
    if (t.id === 'ovAmend') {
      const confirm = await AgentoodleUI.prompt('Type: I amend my constitution', '', { title: 'Amend constitution', confirmLabel: 'Amend', danger: true }); if (!confirm) return;
      return act(async () => { const r = await ownerApi(`${OV}/constitution`, { method: 'PUT', body: JSON.stringify({ text: $('ovConText').value, confirm }) }); alert(r.status === 'pending' ? `Pending until ${fmtDate(r.effective_at)} (loosens class D).` : 'Applied and signed.'); });
    }
    if (t.id === 'ovAddTopic') return filled('ovTopic') && act(() => ownerApi(`${OV}/world/topics`, { method: 'POST', body: JSON.stringify({ topic: $('ovTopic').value, keywords: $('ovKeywords').value.split(',').map(s => s.trim()).filter(Boolean), project: $('ovProject').value || null }) }));
    if (t.dataset.delTopic) return act(() => ownerApi(`${OV}/world/topics/${t.dataset.delTopic}`, { method: 'DELETE' }));
    if (t.id === 'ovPollNow') return act(() => ownerApi(`${OV}/world/poll`, { method: 'POST' }));
    if (t.id === 'ovWorldDigest' || t.id === 'ovDeriveTopics') {
      t.disabled = true; t.textContent = t.id === 'ovWorldDigest' ? 'Reading the world… (a few minutes)' : 'Thinking about what to follow…';
      return act(() => ownerApi(`${OV}/${t.id === 'ovWorldDigest' ? 'world/digest' : 'world/topics/derive'}`, { method: 'POST' }));
    }
    if (t.dataset.sensor) return act(() => ownerApi(`${OV}/sensors/${t.dataset.sensor}`, { method: 'PUT', body: JSON.stringify({ enabled: t.dataset.on === '1' }) }));
    if (t.dataset.confirm && t.dataset.true) return act(() => ownerApi(`${OV}/vault/memories/${t.dataset.confirm}/confirm`, { method: 'POST', body: JSON.stringify({ still_true: t.dataset.true === '1' }) }));
    if (t.dataset.correct) { const s = await AgentoodleUI.prompt('Corrected statement:', '', { title: 'Correct memory', confirmLabel: 'Save' }); if (s) return act(() => ownerApi(`${OV}/vault/memories/${t.dataset.correct}`, { method: 'PUT', body: JSON.stringify({ statement: s }) })); }
    if (t.dataset.forget) { if (await AgentoodleUI.confirm('Delete this memory?', { title: 'Delete memory', confirmLabel: 'Delete', danger: true })) return act(() => ownerApi(`${OV}/vault/memories/${t.dataset.forget}`, { method: 'DELETE' })); }
    if (t.id === 'ovMemAdd') return filled('ovMemText') && act(() => ownerApi(`${OV}/vault/memories`, { method: 'POST', body: JSON.stringify({ category: $('ovMemCat').value, statement: $('ovMemText').value, temporary_days: +$('ovMemDays').value || null }) }));
    if (t.id === 'ovAccessLog' || t.id === 'ovSlices' || t.id === 'ovExport' || t.id === 'ovRecovery') {
      const path = { ovAccessLog: 'access-log', ovSlices: 'slices', ovExport: 'export', ovRecovery: 'recovery-key' }[t.id];
      try { const d = await ownerApi(`${OV}/vault/${path}`); const box = $('ovProfileExtra'); if (box) box.innerHTML = `<pre class="ov-pre">${esc(JSON.stringify(d, null, 2))}</pre>`;
        if (t.id === 'ovExport') { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([JSON.stringify(d, null, 2)], { type: 'application/json' })); a.download = 'owner-intelligence-export.json'; a.click(); } } catch (e) { alert(e.message); }
    }
    if (t.id === 'ovDeleteAll') { const c = await AgentoodleUI.prompt('This shreds your whole profile and destroys its key. Type: delete everything about me', '', { title: 'Delete everything', confirmLabel: 'Shred profile', danger: true }); if (c) return act(() => ownerApi(`${OV}/vault/delete-all`, { method: 'POST', body: JSON.stringify({ confirm: c }) })); }
    if (t.id === 'ovSavePlaybooks') { let body; try { body = JSON.parse($('ovPlaybooks').value); } catch { return alert('Not valid JSON'); } return act(() => ownerApi(`${OV}/playbooks`, { method: 'PUT', body: JSON.stringify(body) })); }
    const d = t.closest?.('[data-ov-decision]'); if (d) showDecision(d.dataset.ovDecision);
  });
  document.addEventListener('change', async ev => {
    const t = ev.target; if (!mine(t)) return;
    if (t.dataset.perm && t.tagName === 'SELECT') {
      const cur = (await api(`${OV}/permissions`)).policy;
      const perms = { ...(cur.permissions || {}) }; if (t.value) perms[t.dataset.perm] = t.value; else delete perms[t.dataset.perm];
      try { await ownerApi(`${OV}/policy`, { method: 'PUT', body: JSON.stringify({ body: { ...cur, permissions: perms }, note: `${t.dataset.perm} → ${t.value || 'default'}` }) }); } catch (e) { alert(e.message); }
      redraw(t);
    }
    if (t.dataset.consent) {
      const purge = !t.checked && await AgentoodleUI.confirm(`Also delete what was already stored under "${t.dataset.consent}" for "${t.dataset.perm}"?`, { title: 'Delete stored data?', confirmLabel: 'Delete data', cancelLabel: 'Keep data', danger: true });
      try { await ownerApi(`${OV}/vault/consents`, { method: 'PUT', body: JSON.stringify({ category: t.dataset.consent, permission: t.dataset.perm, value: t.checked, purge }) }); } catch (e) { alert(e.message); t.checked = !t.checked; }
    }
  });

  async function showDecision(id) {
    const d = await api(`${OV}/decisions/${id}`);
    let target = $('ovDrawer');
    if (!target || $('overseerLiveSection').hidden) {
      target = $('ovModal') || document.body.appendChild(Object.assign(document.createElement('aside'), { id: 'ovModal', className: 'ov-drawer ov-modal' }));
    }
    const html = `<button class="button small ghost ov-close">Close</button><h3>Decision: ${esc(d.trigger)}</h3>
      <p>${esc(d.situation.replace(/^\[[^\]]*\]\s*/, ''))}</p><p><b>Reasoning:</b> ${esc(d.justification)}</p><p><b>Chosen:</b> ${esc(d.chosen)}</p>
      ${d.devils_advocate ? `<p><b>Devil's advocate:</b> ${esc(d.devils_advocate)}</p>` : ''}
      <h4>Events</h4>${d.events.map(evRow).join('')}
      <h4>Actions</h4>${d.proposals.map(p => `<div>${esc(p.action)} → <b>${esc(p.status)}</b> ${p.verdict ? `(${esc(p.verdict.verdict)}: ${esc((p.verdict.reasons || []).join('; '))})` : ''}</div>`).join('') || '—'}
      <button class="button small" data-ask-about="${d.id}">Ask about this</button>`;
    target.innerHTML = html; target.hidden = false;
  }

  // ============================================================== Live Intelligence
  const live = { mode: 'timeline', paused: false, rows: [], streams: new Set(STREAMS), es: null, lastSeq: 0 };
  const ICON = { observation: '👁', thinking: '💭', decision: '⚖', communication: '💬', action: '⚙', escalation: '❗' };
  function evRow(e) {
    return `<div class="ov-ev st-${e.stream} sev-${e.severity}" data-seq="${e.seq}">
      <time>${fmtTime(e.ts)}</time><span class="ov-stream">${ICON[e.stream] || ''} ${e.stream.toUpperCase()}</span>
      <span class="ov-actor">${esc(e.actor)}</span><span class="ov-msg-t">${esc(e.message)}</span>
      ${e.privacy === 'sensitive' ? `<button class="button small ghost" data-reveal="${e.seq}">reveal</button>` : ''}</div>`;
  }
  function grouped(rows) {
    // Group low-severity observation noise: "37 file changes in outputs/"
    const out = []; let run = [];
    const flush = () => { if (run.length >= 5) out.push({ ...run[run.length - 1], message: `${run.length} × ${run[0].kind} (${esc(run[0].source)}) — e.g. ${run[run.length - 1].message}`, grouped: true }); else out.push(...run); run = []; };
    for (const e of rows) {
      if (e.stream === 'observation' && e.severity <= 1 && run.length && run[0].kind === e.kind) run.push(e);
      else { flush(); if (e.stream === 'observation' && e.severity <= 1) run = [e]; else out.push(e); }
    }
    flush(); return out;
  }
  function renderLive() {
    const el = $('ovLive'); if (!el) return;
    const q = ($('ovLiveSearch').value || '').toLowerCase(); const minSev = +$('ovLiveSeverity').value;
    const rows = live.rows.filter(e => live.streams.has(e.stream) && e.severity >= minSev && (!q || (e.message + e.actor).toLowerCase().includes(q)));
    if (live.mode === 'timeline') {
      el.className = 'ov-live timeline';
      el.innerHTML = grouped(rows.slice(-1000)).map(evRow).join('') || '<p class="muted">Waiting for events…</p>';
      if (!live.paused) el.scrollTop = el.scrollHeight;
    } else {
      el.className = 'ov-live columns';
      el.innerHTML = STREAMS.filter(s => live.streams.has(s)).map(s => `<div class="ov-col"><h4>${ICON[s]} ${s}</h4>${grouped(rows.filter(e => e.stream === s).slice(-200)).reverse().map(evRow).join('')}</div>`).join('');
    }
  }
  function startLive() {
    if (live.es) return;
    $('ovLiveFilters').innerHTML = STREAMS.map(s => `<label><input type="checkbox" data-stream="${s}" checked> ${ICON[s]} ${s}</label>`).join('');
    const key = (document.getElementById('apiKey') || {}).value;
    // EventSource cannot send headers: when an API key is set, fall back to polling /events.
    if (key) { pollLive(); return; }
    live.es = new EventSource(`${API}${OV}/stream${live.lastSeq ? `?since_seq=${live.lastSeq}` : ''}`);
    live.es.onmessage = live.es.onerror = null;
    STREAMS.forEach(s => live.es.addEventListener(s, m => { const e = JSON.parse(m.data); live.lastSeq = e.seq; live.rows.push(e); if (live.rows.length > 3000) live.rows.splice(0, 1000); if (!live.paused) renderLive(); }));
  }
  async function pollLive() {
    if ($('overseerLiveSection').hidden) { live.polling = false; return; }
    live.polling = true;
    try { const rows = await api(`${OV}/events?since_seq=${live.lastSeq}&limit=500`); if (rows.length) { live.lastSeq = rows[rows.length - 1].seq; live.rows.push(...rows); if (!live.paused) renderLive(); } } catch {}
    setTimeout(pollLive, 1500);
  }
  async function liveStats() { try { const s = await api(`${OV}/stream/stats`); $('ovLiveStats').textContent = `${s.events_per_min}/min · ${s.thinking_calls_per_hour} decisions/h · ${s.llm_calls_saved_by_detectors} LLM calls saved`; } catch {} }
  $('ovLiveMode')?.addEventListener('click', ev => { const b = ev.target.closest('button[data-mode]'); if (!b) return; live.mode = b.dataset.mode; document.querySelectorAll('#ovLiveMode button').forEach(x => x.classList.toggle('active', x === b)); renderLive(); });
  $('ovLiveFilters')?.addEventListener('change', ev => { const s = ev.target.dataset.stream; if (!s) return; ev.target.checked ? live.streams.add(s) : live.streams.delete(s); renderLive(); });
  $('ovLiveSearch')?.addEventListener('input', renderLive);
  $('ovLiveSeverity')?.addEventListener('change', renderLive);
  $('ovLivePause')?.addEventListener('click', ev => { live.paused = !live.paused; ev.target.textContent = live.paused ? 'Resume' : 'Pause'; if (!live.paused) renderLive(); });
  $('ovLive')?.addEventListener('click', async ev => {
    const r = ev.target.closest('[data-reveal]');
    if (r) { if (!owner()) return alert('Owner sign-in needed (Control Center).'); try { const e = await ownerApi(`${OV}/events/${r.dataset.reveal}/reveal`, { method: 'POST' }); r.closest('.ov-ev').querySelector('.ov-msg-t').textContent = e.message; } catch (e) { alert(e.message); } return; }
    const row = ev.target.closest('.ov-ev'); if (!row) return;
    const rel = await api(`${OV}/events/${row.dataset.seq}/related`);
    const d = $('ovDrawer'); d.hidden = false;
    d.innerHTML = `<button class="button small ghost ov-close">Close</button><h3>Related events</h3>${rel.events.map(evRow).join('')}
      ${rel.decision ? `<h3>Decision</h3><p>${esc(rel.decision.justification)}</p><p><b>Chosen:</b> ${esc(rel.decision.chosen)}</p>` : ''}
      <button class="button small primary" data-ask-seq="${row.dataset.seq}">Ask about this</button>`;
  });
  document.addEventListener('click', ev => {
    if (ev.target.classList?.contains('ov-close')) ev.target.closest('.ov-drawer').hidden = true;
    const a = ev.target.closest?.('[data-ask-seq],[data-ask-about]');
    if (a) {
      const text = a.dataset.askSeq ? `Explain event #${a.dataset.askSeq} and what you did about it.` : `Explain decision ${a.dataset.askAbout}: why, what alternatives, and what happens next.`;
      askInChat(text);
    }
  });

  // ============================================================== routing hooks
  function onRoute() {
    const r = (location.hash.match(/^#\/([\w-]+)/) || [])[1];
    if (r === 'overseer') { refreshStatus(); renderTab(); }
    if (r === 'overseer-live') { startLive(); if (live.polling === false) pollLive(); liveStats(); }
  }
  window.addEventListener('hashchange', onRoute);
  onRoute();
  refreshStatus();
  setInterval(refreshStatus, 15000);
  setInterval(() => { if (!$('overseerLiveSection')?.hidden) liveStats(); }, 20000);
  window.AgentoodleOverseer = { openTab, refreshStatus };
})();


// ============================================================== "Why?" + one-click fixes (any memory, world fact, impact, link, forecast, decision)
(() => {
  const OVW = '/api/v1/overseer';
  const esc = v => escapeHtml(named(v));
  const sess = () => sessionStorage.getItem('agentoodle_owner_session') || '';
  const call = (path, opts = {}) => api(path, { ...opts, headers: { ...(opts.headers || {}), 'X-Owner-Session': sess() } });
  let areas = null;
  function box() {
    let b = document.getElementById('ovWhyBox');
    if (!b) {
      b = document.createElement('div'); b.id = 'ovWhyBox'; b.className = 'ov-why-box';
      document.body.appendChild(b);
      b.addEventListener('click', ev => { if (ev.target === b || ev.target.dataset.whyClose) b.classList.remove('open'); });
    }
    return b;
  }
  async function open(kind, ref) {
    const b = box(); b.classList.add('open');
    b.innerHTML = '<div class="ov-why"><p class="muted">Tracing it back to its sources…</p></div>';
    let d;
    try { d = await call(`${OVW}/why/${kind}/${encodeURIComponent(ref)}`); } catch (e) { b.innerHTML = `<div class="ov-why"><p class="error">${esc(e.message)}</p><button class="button" data-why-close="1">Close</button></div>`; return; }
    if (!areas) { try { areas = await api(`${OVW}/coverage/areas`); } catch { areas = { areas: [], levels: [] }; } }
    const text = d.statement || d.note || (d.a ? `${d.a.text} ↔ ${d.b.text}` : '');
    const fixKind = kind === 'impact' ? (d.memory_id ? 'memory' : null) : (['memory', 'world'].includes(kind) ? kind : null);
    const fixRef = kind === 'impact' ? d.memory_id : ref;
    const cur = (d.mapping && d.mapping.areas) || (d.area ? [d.area] : []);
    const lvl = (d.mapping && d.mapping.level) || d.level || '';
    b.innerHTML = `<div class="ov-why"><div class="ov-why-head"><b>Why do I think this?</b><button class="small-button" data-why-close="1">✕</button></div>
      <p class="ov-why-text">“${esc(text)}”</p>
      <ul>${(d.because || []).map(x => `<li>${esc(x)}</li>`).join('')}</ul>
      ${d.mapping ? `<p class="muted">Mapped to: ${esc((d.mapping.areas || []).join(', ') || 'no area')} · ${esc(d.mapping.level || 'no level')} (set by ${esc(d.mapping.set_by)})</p>` : ''}
      ${d.history && d.history.length ? `<details><summary>History (${d.history.length})</summary>${d.history.map(h => `<div><small>${esc(String(h.when || h.from || '').slice(0, 16))} · ${esc(h.action || h.status || '')} ${esc(h.why || h.statement || '')}</small></div>`).join('')}</details>` : ''}
      ${d.items && d.items.length ? `<details open><summary>Sources (${d.items.length})</summary>${d.items.map(i => `<div><small>${esc(i.source)} · ${i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener noreferrer">${esc(i.title)}</a>` : esc(i.title)}</small></div>`).join('')}</details>` : ''}
      ${fixKind && fixRef ? `<div class="ov-why-fix"><b>Fix it</b>
        <div class="ov-row"><input id="ovFixText" class="input" style="flex:1" value="${esc(kind === 'impact' ? '' : (d.statement || ''))}" placeholder="Correct wording"><button class="button primary" data-fix="text">Save wording</button></div>
        <div class="ov-row"><select id="ovFixArea" multiple size="4">${areas.areas.map(a => `<option ${cur.includes(a) ? 'selected' : ''}>${esc(a)}</option>`).join('')}</select>
          <select id="ovFixLevel"><option value="">level…</option>${areas.levels.map(l => `<option value="${l.code}" ${l.code === lvl ? 'selected' : ''}>${l.code} ${esc(l.name)}</option>`).join('')}</select>
          <button class="button" data-fix="map">Save area / level</button></div>
        <button class="button danger" data-fix="wrong">This is wrong</button> <span id="ovFixMsg" class="muted"></span></div>` : ''}</div>`;
    b.querySelectorAll('[data-fix]').forEach(btn => btn.onclick = async () => {
      const how = btn.dataset.fix, msg = b.querySelector('#ovFixMsg');
      const body = how === 'text' ? { statement: b.querySelector('#ovFixText').value.trim() }
        : how === 'wrong' ? { wrong: true }
        : { areas: [...b.querySelector('#ovFixArea').selectedOptions].map(o => o.value), level: b.querySelector('#ovFixLevel').value || null };
      if (how === 'text' && !body.statement) return;
      btn.disabled = true;
      try { await call(`${OVW}/fix/${fixKind}/${fixRef}`, { method: 'POST', body: JSON.stringify(body) }); msg.textContent = '✓ Saved. I will use the corrected version from now on.'; }
      catch (e) { msg.textContent = e.message; }
      btn.disabled = false;
    });
  }
  document.addEventListener('click', ev => {
    const t = ev.target.closest('[data-why]');
    if (t) { ev.preventDefault(); ev.stopPropagation(); open(t.dataset.why, t.dataset.ref); }
  }, true);
  window.ovWhy = open;
})();
