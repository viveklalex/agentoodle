/* Overseer UI: chat agent selector, Control Center, Live Intelligence.
   Uses app.js globals: api(), escapeHtml(). Owner-only calls add X-Owner-Session (Control Center sign-in). */
(() => {
  const $ = id => document.getElementById(id);
  const esc = v => escapeHtml(v == null ? '' : String(v));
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
  const STREAMS = ['observation', 'thinking', 'decision', 'communication', 'action', 'escalation'];
  const whyBtn = (kind, ref) => (owner() && ref != null && ref !== '') ? ` <button class="small-button ghost" data-why="${kind}" data-ref="${esc(ref)}" title="Why do you think that? / fix it">Why?</button>` : '';
  const md = t => (window.renderMarkdown ? `<div class="msg-text">${window.renderMarkdown(t || '')}</div>` : esc(t).replace(/\n/g, '<br>'));
  let status = null;

  // ============================================================== chat agent selector
  const select = $('chatAgentSelect');
  const ovThread = $('overseerThread');
  const chatThread = $('chatThread');
  const input = $('chatInput');
  const hint = $('chatAgentHint');
  let ovThreadName = 'main';

  function setMode(mode) {
    localStorage.setItem('agentoodle_chat_agent', mode);
    if (select) select.value = mode;
    const ov = mode === 'overseer';
    ovThread.hidden = !ov;
    chatThread.hidden = ov;
    document.querySelector('.chat-shell')?.classList.toggle('ov-mode', ov);
    input.placeholder = ov ? 'Ask the Overseer: what did you observe? why did you…? investigate…' : 'Message the Main Orchestrator…';
    hint.textContent = ov
      ? 'You are talking to the Overseer. This changes who you talk to, not what it may do — approvals only happen on approval cards.'
      : 'Every request becomes an answer or a job.';
    const sec = $('chatSection');
    if (sec) sec.dataset.subtitle = ov ? 'Talk to the Overseer: observations, decisions, priorities, approvals.' : 'Talk to the Main Orchestrator. Every request becomes an answer or a job.';
    const sub = $('pageSubtitle');
    if (sub && sec && !sec.hidden) sub.textContent = sec.dataset.subtitle;
    if (ov) loadOverseerThread();
  }

  async function loadOverseerThread() {
    try {
      const threads = await api(`${OV}/chat/threads`);
      const rows = await api(`${OV}/chat/${encodeURIComponent(ovThreadName)}`);
      const initiated = threads.filter(t => t.thread !== 'main' && t.unread);
      ovThread.innerHTML = `
        <div class="ov-thread-tabs">${(() => {
          const names = threads.map(t => t.thread).filter(t => t !== 'main');
          const notes = names.filter(t => t.startsWith('n-'));
          const keep = ['main', ...names.filter(t => !t.startsWith('n-')), ...notes.slice(0, 6)];
          if (!keep.includes(ovThreadName)) keep.push(ovThreadName);
          return keep;
        })().map(t =>
          `<button class="${t === ovThreadName ? 'active' : ''}" data-ov-thread="${esc(t)}">${t === 'main' ? 'Conversation' : t === 'overseer-initiated' ? '❓ Questions for you' : t.startsWith('n-') ? '🔔 ' + esc(((threads.find(x => x.thread === t) || {}).title || 'Notification').slice(0, 28)) : esc(t)}${(threads.find(x => x.thread === t) || {}).unread ? ' •' : ''}</button>`).join('')}</div>
        <div class="ov-quick">${['What happened overnight?', 'What are agents doing now?', 'Why did you make your last decision?', 'Pending approvals', 'What should I work on today?', 'Investigate: ']
          .map(q => `<button data-ov-quick="${esc(q)}">${esc(q)}</button>`).join('')}</div>
        ${rows.map(m => `<div class="chat-msg ${m.role === 'owner' ? 'user' : 'assistant'} ov-msg">
           <div class="ov-msg-head">${m.role === 'owner' ? 'You' : 'Overseer'}${m.initiated ? ' <span class="ov-pill">started by the Overseer</span>' : ''} · ${fmtTime(m.created_at)}</div>
           <div class="ov-msg-body">${md(m.text)}</div>
           ${m.initiated && m.role === 'overseer' ? (m.refs?.answered
             ? `<small class="muted">You answered: ${esc(m.refs.answer || m.refs.answered)}</small>`
             : `<div class="ov-answer">${(m.refs?.answers && m.refs.answers.length ? m.refs.answers : [{ label: 'Yes, go ahead', means: 'proceed' }, { label: 'No, leave it', means: 'decline' }])
                  .map((o, i) => `<button class="button small ${i === 0 && o.means !== 'decline' ? 'primary' : ''}" data-ov-answer="${m.id}" data-say="${esc(o.label)}">${esc(o.label)}</button>`).join(' ')}
                <button class="button small ghost" data-ov-answer-text="${m.id}">Write my own answer…</button></div>`) : ''}
           ${m.refs?.open && !String(m.refs.open).startsWith('overseer:') ? `<button class="button small ghost" data-ov-goto="${esc(m.refs.open)}">${/approvals/.test(m.refs.open) ? 'Open the approval card' : /executions/.test(m.refs.open) ? 'Open the job' : /schedules/.test(m.refs.open) ? 'Open reminders' : /integrations/.test(m.refs.open) ? 'Connect the tool' : 'Open details'}</button>` : ''}
           ${(m.refs?.pending || []).length ? `<button class="button small" data-goto-approvals>Open approval cards</button>` : ''}
           ${(m.refs?.decisions || []).slice(0, 1).map(d => `<button class="button small ghost" data-ov-decision="${d}">Show decision record</button>`).join('')}
         </div>`).join('') || '<p class="muted ov-empty">Ask the Overseer what it has observed, what agents are doing, or why it made a decision.</p>'}
        ${initiated.length ? `<p class="muted">The Overseer started ${initiated.length} other thread(s) — see the tabs above.</p>` : ''}`;
      ovThread.scrollTop = ovThread.scrollHeight;
    } catch (e) { ovThread.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
  }

  let ovReplyTo = null;
  window.ovFromNotification = async id => {
    try { const r = await api(`${OV}/chat/from-notification/${id}`, { method: 'POST' }); window.ovOpenThread(r.thread); }
    catch (e) { window.ovOpenThread('overseer-initiated'); }
  };
  window.ovOpenThread = thread => {
    localStorage.setItem('agentoodle_chat_agent', 'overseer');
    location.hash = '#/home';
    ovThreadName = thread || 'overseer-initiated';
    setMode('overseer');
    setTimeout(() => input.focus(), 300);
  };
  async function sendOverseer(text, replyTo = ovReplyTo) {
    ovReplyTo = null;
    input.placeholder = 'Ask the Overseer: what did you observe? why did you…? investigate…';
    ovThread.insertAdjacentHTML('beforeend', `<div class="chat-msg user ov-msg"><div class="ov-msg-head">You</div><div class="ov-msg-body">${md(text)}</div></div>
      <div class="chat-msg assistant ov-msg" id="ovTyping"><div class="ov-msg-body muted">Overseer is checking its records…</div></div>`);
    ovThread.scrollTop = ovThread.scrollHeight;
    try {
      if (/^pending approvals$/i.test(text.trim())) { location.hash = '#/overseer'; openTab('approvals'); }
      await api(`${OV}/chat`, { method: 'POST', body: JSON.stringify({ text, thread: ovThreadName, reply_to: replyTo }) });
    } catch (e) { $('ovTyping')?.insertAdjacentHTML('beforeend', `<p class="error">${esc(e.message)}</p>`); }
    loadOverseerThread();
  }

  if (select) {
    select.addEventListener('change', () => setMode(select.value));
    // Capture phase: when the Overseer is selected, the Orchestrator chat handler never sees the submit.
    $('chatComposer').addEventListener('submit', ev => {
      if (select.value !== 'overseer') return;
      ev.preventDefault(); ev.stopImmediatePropagation();
      const text = input.value.trim();
      if (!text) return;
      input.value = '';
      sendOverseer(text);
    }, true);
    input.addEventListener('keydown', ev => {
      if (select.value !== 'overseer' || ev.key !== 'Enter' || ev.shiftKey) return;
      ev.preventDefault(); ev.stopImmediatePropagation();
      $('chatComposer').requestSubmit();
    }, true);
    ovThread.addEventListener('click', ev => {
      const t = ev.target.closest('[data-ov-thread]'); if (t) { ovThreadName = t.dataset.ovThread; loadOverseerThread(); return; }
      const go = ev.target.closest('[data-ov-goto]'); if (go) { location.hash = go.dataset.ovGoto.slice(1); return; }
      const ans = ev.target.closest('[data-ov-answer]'); if (ans) { ans.disabled = true; sendOverseer(ans.dataset.say, ans.dataset.ovAnswer); return; }
      const rt = ev.target.closest('[data-ov-answer-text]');
      if (rt) { ovReplyTo = rt.dataset.ovAnswerText; input.placeholder = 'Type your answer to the Overseer’s question…'; input.focus(); return; }
      const q = ev.target.closest('[data-ov-quick]'); if (q) { const v = q.dataset.ovQuick; if (v.endsWith(': ')) { input.value = v; input.focus(); } else sendOverseer(v); return; }
      if (ev.target.closest('[data-goto-approvals]')) { location.hash = '#/overseer'; setTimeout(() => openTab('approvals'), 50); return; }
      const d = ev.target.closest('[data-ov-decision]'); if (d) showDecision(d.dataset.ovDecision);
    });
    setMode(localStorage.getItem('agentoodle_chat_agent') || 'orchestrator');
  }

  // ============================================================== status + owner sign-in
  async function refreshStatus() {
    try { status = await api(`${OV}/status`); } catch { return; }
    const badge = $('navOverseerBadge');
    const n = status.pending_approvals + status.unread_overseer_messages;
    if (badge) { badge.hidden = !n; badge.textContent = n; }
    const unread = $('overseerUnread');
    if (unread) { unread.hidden = !status.unread_overseer_messages; unread.textContent = `${status.unread_overseer_messages} new from the Overseer`; }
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
        const typed = prompt(`Only the owner can restart. Type exactly:\n\n${phrase}`);
        if (!typed) return;
        try { await ownerApi(`${OV}/kill/clear`, { method: 'POST', body: JSON.stringify({ phrase: typed }) }); } catch (e) { alert(e.message); }
      } else {
        const reason = prompt('KILL SWITCH: stop every agent, computer control and the Overseer now. Reason (optional):', '');
        if (reason === null) return;
        try { await api(`${OV}/kill`, { method: 'POST', body: JSON.stringify({ reason }) }); } catch (e) { alert(e.message); }
      }
      refreshStatus();
    }
  });

  // ---- Memory Domains + installer actions
  document.addEventListener('click', async ev => {
    const t = ev.target;
    const trace = $('ovMemTrace');
    try {
      if (t.id === 'ovInstallOsquery') {
        t.disabled = true; t.textContent = 'Waiting for Windows admin approval…';
        await ownerApi(`${OV}/computer/install/osquery`, { method: 'POST' });
        const poll = setInterval(async () => {
          const s = await api(`${OV}/computer/install`).catch(() => null);
          if (s && (s.osquery_installed || (s.install && s.install.ok !== null))) { clearInterval(poll); renderTab(); }
        }, 4000);
      } else if (t.id === 'ovMemIngest') {
        const text = $('ovMemText').value.trim(); if (!text) return;
        t.disabled = true; trace.innerHTML = '<p class="muted">Analysing → entities → patterns → domains → organising → relationships → consolidating…</p>';
        const r = await ownerApi(`${OV}/memory/ingest`, { method: 'POST', body: JSON.stringify({ text }) });
        await renderTab();
        $('ovMemTrace').innerHTML = `<div class="ov-trace"><b>What I did</b><ul>
          ${r.facts.map(f => `<li>“${esc(f.statement)}” → <b>${esc(f.domain)}</b> (${esc(f.type)}${f.held ? ', held for your authorization' : ''})</li>`).join('')}
          ${r.domains_created.map(x => `<li>New domain discovered: <b>${esc(x.name)}</b>${x.sensitive ? ' (sensitive, needs you)' : ''}</li>`).join('')}
          ${r.entities.length ? `<li>Entities: ${r.entities.map(e => esc(e.name) + (e.new ? ' (new)' : '')).join(', ')}</li>` : ''}
          ${r.relations.map(x => `<li>Relationship: ${esc(x.relation)}${x.bridges_domains ? ' (connects domains)' : ''}</li>`).join('')}
          ${r.consolidated.map(c => `<li>Consolidated: ${esc(c.action)}</li>`).join('')}
          ${r.patterns.map(p => `<li>Pattern: ${esc(p.entity)} ${esc(p.pattern)} (${p.mentions}×)</li>`).join('')}
          ${r.discarded.map(c => `<li>Not stored: ${esc(c.why)}</li>`).join('')}</ul></div>`;
      } else if (t.id === 'ovMemEvolve') {
        t.disabled = true;
        const r = await ownerApi(`${OV}/memory/evolve`, { method: 'POST' });
        await renderTab();
        $('ovMemTrace').innerHTML = `<div class="ov-trace"><b>Re-organised:</b> ${r.merged.length} merged · ${r.split.length} split · ${r.reclassified.length} reclassified · ${r.connected.length} connected · ${r.archived.length} archived</div>`;
      } else if (t.dataset.auth) {
        if (t.dataset.auth === '0' && !confirm('Delete the held information in this sensitive domain?')) return;
        await ownerApi(`${OV}/memory/domains/${t.dataset.id}/authorize`, { method: 'POST', body: JSON.stringify({ allow: t.dataset.auth === '1' }) });
        renderTab();
      } else if (t.closest('.ov-dom') && !t.closest('button') && $('ovDomDetail')) {
        const id = t.closest('.ov-dom').dataset.dom;
        const d = await ownerApi(`${OV}/memory/domains/${id}`);
        $('ovDomDetail').innerHTML = `<div class="ov-trace"><h3>${esc(d.name)} <small>v${d.version}</small></h3>
          <div><b>Permissions:</b> ${Object.entries(d.permissions).map(([k, v]) => `<label><input type="checkbox" data-perm="${k}" data-id="${d.id}" ${v ? 'checked' : ''} ${d.sensitive && !d.authorized ? 'disabled' : ''}> ${k}</label>`).join(' ')}
            <button class="button small" data-archive="${d.id}">Archive</button></div>
          <h4>Memories</h4><ul>${d.memories.map(m => `<li class="${m.status}">${esc(m.statement)} <small>(${esc(m.type)}, ${esc(m.status)}, ${m.confidence})</small>${whyBtn('memory', m.id)}
            ${m.status === 'needs_confirmation' ? `<button class="button small" data-confirm="${m.id}" data-ok="1">True</button> <button class="button small" data-confirm="${m.id}" data-ok="0">Not true</button>` : ''}</li>`).join('')}</ul>
          <h4>Entities</h4><p>${d.entities.map(e => `${esc(e.name)} <small>${esc(e.kind)} ×${e.mentions}</small>`).join(' · ') || '—'}</p>
          <h4>Relationships</h4><ul>${d.relations.map(r => `<li>${esc(r.src)} — ${esc(r.relation)} → ${esc(r.dst)}</li>`).join('') || '<li class="muted">—</li>'}</ul>
          <h4>History</h4>${d.history.map(h => `<div class="ov-ev"><time>${fmtDate(h.ts)}</time> <b>${esc(h.action)}</b> <small>${esc(JSON.stringify(h.detail)).slice(0, 200)}</small></div>`).join('')}</div>`;
      } else if (t.dataset.sugg) {
        t.disabled = true;
        const r = await ownerApi(`${OV}/briefings/${t.dataset.sugg}/feedback`, { method: 'POST', body: JSON.stringify({ index: +t.dataset.i, accepted: t.dataset.ok === '1' }) });
        if (r.verdict === 'DENY') alert('Not allowed: ' + (r.reasons || []).join('; '));
        renderTab();
      } else if (t.dataset.confirm) {
        await ownerApi(`${OV}/vault/memories/${t.dataset.confirm}/confirm`, { method: 'POST', body: JSON.stringify({ still_true: t.dataset.ok === '1' }) });
        t.closest('li').querySelectorAll('button').forEach(b => b.remove());
        t.closest('li')?.insertAdjacentHTML('beforeend', t.dataset.ok === '1' ? ' ✅ confirmed' : ' ✖ removed');
      } else if (t.dataset.archive) {
        await ownerApi(`${OV}/memory/domains/${t.dataset.archive}/archive`, { method: 'POST' }); renderTab();
      }
    } catch (e) { alert(e.message); t.disabled = false; }
  });
  document.addEventListener('change', async ev => {
    const t = ev.target; if (!t.dataset.perm) return;
    try { await ownerApi(`${OV}/memory/domains/${t.dataset.id}`, { method: 'PATCH', body: JSON.stringify({ permissions: { [t.dataset.perm]: t.checked } }) }); }
    catch (e) { alert(e.message); t.checked = !t.checked; }
  });

  // ============================================================== Control Center tabs
  let tab = 'overview';
  const panel = () => $('ovPanel');
  function openTab(name) {
    tab = name;
    document.querySelectorAll('#ovTabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
    renderTab();
  }
  $('ovTabs')?.addEventListener('click', ev => { const b = ev.target.closest('button[data-tab]'); if (b) openTab(b.dataset.tab); });
  const needOwner = what => `<div class="ov-need-owner">Sign in as the owner (top right) to ${what}.</div>`;

  async function renderTab() {
    const el = panel(); if (!el) return;
    el.innerHTML = '<p class="muted">Loading…</p>';
    try { await (TABS[tab] || TABS.overview)(el); } catch (e) { el.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
  }

  const TABS = {
    async overview(el) {
      await refreshStatus();
      const [stats, briefs] = await Promise.all([api(`${OV}/stream/stats`), api(`${OV}/briefings?limit=1`)]);
      el.innerHTML = `
        <div class="ov-grid">
          <div class="ov-tile"><small>State</small><b>${esc(status.state)}</b></div>
          <div class="ov-tile"><small>Autonomy</small><b>${esc(status.autonomy)}</b></div>
          <div class="ov-tile"><small>Approvals waiting</small><b>${status.pending_approvals}</b></div>
          <div class="ov-tile"><small>Events / min</small><b>${stats.events_per_min}</b></div>
          <div class="ov-tile"><small>Decisions / hour</small><b>${stats.thinking_calls_per_hour}</b></div>
          <div class="ov-tile"><small>LLM calls saved by detectors (1 h)</small><b>${stats.llm_calls_saved_by_detectors}</b></div>
        </div>
        ${!status.constitution.ok ? `<div class="ov-warn">The constitution is not active (${esc(status.constitution.reason)}). The Overseer runs in <b>observe-only</b> mode until the owner signs it in the Constitution tab.</div>` : ''}
        <h3>Services</h3>
        <table class="ov-table"><tr><th>Service</th><th>Mode</th><th>Healthy</th></tr>
          ${Object.entries(status.services).map(([k, v]) => `<tr><td>${k}</td><td>${esc(v.mode)}</td><td>${v.ok === null ? '—' : v.ok ? '✅' : '❌ ' + esc(v.error || '')}</td></tr>`).join('')}</table>
        <h3>Sensors</h3>
        <table class="ov-table"><tr><th>Sensor</th><th>Enabled</th><th>Healthy</th><th>Last seen</th><th>Detail</th></tr>
          ${status.sensors.map(s => `<tr><td>${esc(s.name)}</td><td>${s.enabled ? 'on' : 'off'}</td><td>${s.healthy ? '✅' : /^idle/.test(s.detail || '') ? '⏸' : '❌'}</td><td>${fmtDate(s.last_seen)}</td><td>${esc(s.detail)}</td></tr>`).join('') || '<tr><td colspan=5 class="muted">No sensor has reported yet. Start the host agent: <code>python -m agentoodle.overseer.host_agent</code></td></tr>'}</table>
        <h3>Latest briefing</h3>${briefs[0] ? `<div class="ov-brief">${md(briefs[0].text)}<small>${fmtDate(briefs[0].created_at)}</small></div>` : '<p class="muted">None yet.</p>'}`;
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
            <button class="button ghost" data-ask="${p.id}">Ask the Overseer why</button>
          </div>
        </div>`).join('') || '<p class="muted">Nothing is waiting for you.</p>');
    },

    async decisions(el) {
      const rows = await api(`${OV}/decisions?limit=60`);
      el.innerHTML = rows.map(d => `
        <div class="ov-card">
          <div class="ov-card-head"><b>${esc(d.trigger)}</b> <small>${fmtDate(d.created_at)} · confidence ${(d.confidence * 100).toFixed(0)}%</small> ${d.outcome ? `<span class="ov-pill">${esc(d.outcome)}</span>` : ''}</div>
          <div><small>Situation</small><div>${esc(d.situation.replace(/^\[[^\]]*\]\s*/, ''))}</div></div>
          <div><small>Reasoning</small><div>${esc(d.justification)}</div></div>
          ${d.options?.length ? `<div><small>Options considered</small><ul>${d.options.map(o => `<li>${esc(typeof o === 'string' ? o : JSON.stringify(o))}</li>`).join('')}</ul></div>` : ''}
          <div><small>Chosen</small><div>${esc(d.chosen)}</div></div>
          ${d.devils_advocate ? `<div class="ov-da"><small>Devil's advocate</small><div>${esc(d.devils_advocate)}</div></div>` : ''}
          ${d.proposals.map(p => `<div class="ov-prop"><span class="ov-pill">${esc(p.action)}</span> → <b>${esc(p.status)}</b> ${p.verdict ? `<small>${esc(p.verdict.verdict)}: ${esc((p.verdict.reasons || []).join('; '))}</small>` : ''}</div>`).join('')}
          <button class="button small ghost" data-ov-decision="${d.id}">Open full record</button>
        </div>`).join('') || '<p class="muted">No decisions yet.</p>';
    },

    async fleet(el) {
      const f = await api(`${OV}/fleet`);
      el.innerHTML = `${f.overseer_trust ? `<p>Overseer's own trust: <b>${f.overseer_trust.trust}</b></p>` : ''}
        <table class="ov-table"><tr><th>Agent</th><th>Status</th><th>Trust</th><th>State</th><th>Jobs</th><th>✓/✗/violations</th><th></th></tr>
        ${f.agents.map(a => `<tr><td><b>${esc(a.name)}</b><br><small>${esc(a.role)}</small></td><td>${esc(a.status)}</td>
          <td><div class="ov-bar"><i style="width:${(a.trust.trust * 100).toFixed(0)}%"></i></div>${a.trust.trust}</td><td>${esc(a.trust.state)}${a.trust.probation_remaining ? ` (${a.trust.probation_remaining} left)` : ''}</td>
          <td>${a.jobs.map(j => `<div class="mono small">${esc(j.id.slice(0, 8))} ${esc(j.status)}</div>`).join('') || '—'}</td>
          <td>${a.trust.successes ?? 0}/${a.trust.failures ?? 0}/${a.trust.violations ?? 0}</td>
          <td>${owner() ? (a.trust.state === 'suspended' || a.status === 'suspended'
            ? `<button class="button small" data-owner-action="resume_agent" data-target="${a.id}">Resume (probation)</button>`
            : `<button class="button small danger" data-owner-action="suspend_agent" data-target="${a.id}">Suspend</button>`) : ''}</td></tr>`).join('')}</table>`;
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
      el.innerHTML = `<div class="${c.ok ? 'ov-ok' : 'ov-warn'}">${c.ok ? `Signed and active (version ${esc(c.version)}).` : `Not active: ${esc(c.reason)}. The Overseer is observe-only.`}</div>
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

    async computer(el) {
      const [c, sensors] = await Promise.all([api(`${OV}/computer`), api(`${OV}/sensors`)]);
      const list = rows => rows.map(e => `<div class="ov-ev sev-${e.severity}"><time>${fmtTime(e.ts)}</time> ${esc(e.message)}</div>`).join('') || '<p class="muted">No data.</p>';
      let inst = null; try { inst = await api(`${OV}/computer/install`); } catch (e) { inst = { error: e.message }; }
      const osq = sensors.find(s => s.name === 'osquery');
      const installBox = inst?.osquery_installed ? '' : `<div class="ov-install"><b>osquery is not installed.</b> It adds process, network and installed-program checks.
        ${inst?.error ? `<span class="muted">${esc(inst.error)}</span>` :
          owner() ? `<button class="button small" id="ovInstallOsquery">Install osquery</button> <span class="muted">Runs <code>winget install --id osquery.osquery -e</code>; Windows will ask you for admin approval.</span>`
                  : '<span class="muted">Sign in as the owner to install it.</span>'}
        ${inst?.install ? `<div>Install: <b>${esc(inst.install.state)}</b></div>` : ''}</div>`;
      el.innerHTML = installBox + `<h3>Sensors</h3><table class="ov-table"><tr><th>Sensor</th><th>On</th><th>Healthy</th><th>Last seen</th><th>Detail</th><th></th></tr>
        ${sensors.map(s => `<tr><td>${esc(s.name)}${s.name === 'activitywatch' ? ' <small>(privacy-sensitive)</small>' : ''}${s.name === 'wazuh' ? ' <small>(optional profile)</small>' : ''}</td><td>${s.enabled ? 'on' : 'off'}</td><td>${s.healthy == null ? '—' : s.healthy ? '✅' : '❌'}</td><td>${fmtDate(s.last_seen)}</td><td>${esc(s.detail)}</td>
          <td>${owner() ? `<button class="button small" data-sensor="${s.name}" data-on="${s.enabled ? 0 : 1}">${s.enabled ? 'Turn off' : 'Turn on'}</button>` : ''}</td></tr>`).join('')}</table>
        <div class="ov-cols"><div><h3>System</h3>${list(c.system)}</div><div><h3>osquery</h3>${list(c.osquery)}</div></div>
        <div class="ov-cols"><div><h3>ActivityWatch</h3>${list(c.activitywatch)}</div><div><h3>Wazuh alerts</h3>${list(c.wazuh)}</div></div>`;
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
        ${d.links.length ? `<h3>Connections</h3><ul>${d.links.map(l => `<li>${esc(name[l.a] || l.a)} ⟷ ${esc(name[l.b] || l.b)} <small>(${l.strength}: ${esc(l.reason)})</small></li>`).join('')}</ul>` : ''}
        ${old.length ? `<details><summary>Merged / split / archived (${old.length})</summary><div class="ov-doms">${old.map(card).join('')}</div></details>` : ''}
        <div id="ovDomDetail"></div>
        <h3>Structural history</h3><div class="ov-hist">${hist.map(h => `<div class="ov-ev"><time>${fmtDate(h.ts)}</time> <b>${esc(h.action)}</b> ${h.domains.map(i => esc(name[i] || i.slice(0, 8))).join(' + ')} <small>by ${esc(h.actor)}</small> <small class="muted">${esc(JSON.stringify(h.detail)).slice(0, 220)}</small></div>`).join('')}</div>`;
    },

    async profile(el) {
      if (!owner()) { el.innerHTML = needOwner('see what the Overseer believes about you'); return; }
      const [prof, review, consents] = await Promise.all([ownerApi(`${OV}/vault/profile`), ownerApi(`${OV}/vault/review`), ownerApi(`${OV}/vault/consents`)]);
      const perms = ['observe', 'remember', 'analyse', 'infer', 'share', 'act'];
      el.innerHTML = `
        <h3>Is this still true?</h3>
        ${review.map(m => `<div class="ov-item"><span class="ov-pill">${esc(m.category)}</span> <span class="ov-pill">${esc(m.memory_type)} ${m.confidence}</span> ${esc(m.statement)}
          <button class="button small primary" data-confirm="${m.id}" data-true="1">Yes</button><button class="button small" data-confirm="${m.id}" data-true="0">No</button></div>`).join('') || '<p class="muted">Nothing to confirm.</p>'}
        <h3>What the Overseer believes about you</h3>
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

    async briefings(el) {
      const rows = await api(`${OV}/briefings`);
      const badge = st => ({ 'done': '✅ prepared', 'awaiting your approval': '⏳ waiting in Approvals', 'failed': '⚠️ failed', 'dismissed': '✖ dismissed' }[st] || '');
      const brief = b => {
        const c = (b.facts || {}).composed;
        if (!c) return `<div class="ov-brief"><small>${esc(b.kind)} · ${fmtDate(b.created_at)}</small>${md(b.text)}</div>`;
        return `<div class="ov-brief"><small>${esc(b.kind)} · ${fmtDate(b.created_at)}</small>
          <h3>${b.kind === 'morning' ? 'GOOD MORNING — DAILY INTELLIGENCE' : 'BRIEFING'}</h3>${c.headline ? `<p><b>${esc(c.headline)}</b></p>` : ''}
          ${c.sections.map((s, n) => `<h4>${n + 1}. ${esc(s.title)}</h4><ul>${s.items.map(i => `<li>${esc(i.text)}</li>`).join('')}</ul>`).join('')}
          ${c.recommended_actions.length ? `<h4>Recommended actions</h4><ol class="ov-recs">${c.recommended_actions.map((a, k) => `<li>${esc(a.text)}
              <small class="muted">${a.action && a.action !== 'none' ? esc(a.action.replace(/_/g, ' ')) : 'advice'}</small> ${badge(a.status)}
              ${a.result ? `<div class="muted">${esc(a.result)}</div>` : ''}
              ${owner() && !['done', 'awaiting your approval', 'dismissed'].includes(a.status) ? `<span class="ov-rec-btns">
                ${a.action && a.action !== 'none' ? `<button class="button small" data-sugg="${b.id}" data-i="${k}" data-ok="1">Do it</button>` : `<button class="button small" data-sugg="${b.id}" data-i="${k}" data-ok="1">Useful</button>`}
                <button class="button small" data-sugg="${b.id}" data-i="${k}" data-ok="0">Not useful</button></span>` : ''}</li>`).join('')}</ol>` : ''}
          ${c.one_thing ? `<div class="ov-onething"><b>One thing you should know:</b> ${esc(c.one_thing.text)}</div>` : ''}
          <details><summary>The record (exact numbers) · ${c.sources.length} sources</summary>${md(b.text.split('The record (exact numbers):')[1] || '')}</details></div>`;
      };
      el.innerHTML = `<button class="button primary" id="ovMakeBrief">Brief me now</button>` + rows.map(brief).join('');
    },

    async intelligence(el) {
      if (!owner()) { el.innerHTML = needOwner('see how the Overseer thinks'); return; }
      el.innerHTML = '<p class="muted">Loading…</p>';
      let d;
      try { d = await ownerApi(`${OV}/intel`); } catch (e) { el.innerHTML = `<p class="error">${esc(e.message)}</p>`; return; }
      const pct = x => `${Math.round((x || 0) * 100)}%`;
      const when = s => s ? esc(String(s).slice(0, 16).replace('T', ' ')) : '';
      const none = t => `<p class="muted">${t}</p>`;
      const SENS = ['calendar', 'email', 'messages', 'screen'];
      let sensors = [];
      try { sensors = (await api(`${OV}/sensors`)).filter(x => SENS.includes(x.name)); } catch (e) { /* optional */ }
      const HOW = {
        calendar: 'Set OVERSEER_CALENDAR_ICS in .env to your calendar\'s secret iCal link (Google: Settings → your calendar → "Secret address in iCal format") or an .ics file.',
        email: 'Set OVERSEER_IMAP_HOST, OVERSEER_IMAP_USER and OVERSEER_IMAP_PASSWORD (an app password) in .env. Read-only: senders and subjects, never bodies.',
        messages: 'Learns from chats already connected under Integrations (e.g. Telegram). Off until you switch it on.',
        screen: 'Off until you switch it on AND start the host agent with --screen 10. The local vision model says what kind of work is on screen; the image is never stored.' };
      const cal = d.calibration || {};
      el.innerHTML = `<div class="ov-cov-top"><div><h3>🧠 Intelligence</h3><p class="muted">How the Overseer checks, links, explains, forecasts and learns. All of it runs on this computer.</p></div>
        <div><button class="button primary" id="ovIntelRun">Think now</button> <button class="button" id="ovIntelForecast">Forecast now</button></div></div>

        <h3>❓ Is this still true?</h3>${d.review.length ? d.review.map(q => `<div class="ov-item"><b>“${esc(q.statement)}”</b>${whyBtn('memory', q.id)}<br><small class="muted">${esc(q.why)}</small><br>
          <button class="small-button success" data-intel-confirm="${q.id}" data-v="1">Still true</button> <button class="small-button danger" data-intel-confirm="${q.id}" data-v="0">Not any more</button></div>`).join('')
          : none('Nothing to check. Facts get a shelf life by kind (changing 30 days, preferences 120, stable 365); then I ask here.')}
        ${d.faded.length ? `<details><summary>${d.faded.length} faded fact(s) (no answer for 30 days; kept, not used)</summary>${d.faded.map(f => `<div class="ov-item">${esc(f.statement)} <button class="small-button" data-intel-restore="${f.id}">Restore</button></div>`).join('')}</details>` : ''}

        <h3>⚖️ Contradictions</h3>${d.contradictions.length ? d.contradictions.map(c => `<div class="ov-item"><b>${esc(c.a.type)}:</b> ${esc(c.a.text)}${['memory', 'world'].includes(c.a.type) ? whyBtn(c.a.type, c.a.id) : ''}<br><b>${esc(c.b.type)}:</b> ${esc(c.b.text)}${['memory', 'world'].includes(c.b.type) ? whyBtn(c.b.type, c.b.id) : ''}<br><small class="muted">${esc(c.note)} · ${pct(c.score)} sure</small>${whyBtn('link', c.id)}<br>
          <button class="small-button" data-intel-link="${c.id}" data-s="resolved">Resolved</button> <button class="small-button" data-intel-link="${c.id}" data-s="dismissed">Not a contradiction</button></div>`).join('')
          : none('None found across your facts, the world model and recent agent answers.')}

        <h3>📰 News linked to you</h3>${d.world_links.length ? `<table class="ov-table"><tr><th>Link</th><th>How</th><th></th></tr>${d.world_links.map(x =>
          `<tr><td>${esc(x.note)}${whyBtn('link', x.id)}</td><td><small>${esc(x.detail.method || '')} · ${pct(x.score)}</small></td><td>${x.status === 'open' ? `<button class="small-button" data-intel-link="${x.id}" data-s="dismissed">Not relevant</button>` : esc(x.status)}</td></tr>`).join('')}</table>`
          : none('Nothing in the news touches what I know about you yet.')}

        <h3>🔀 Causes I inferred</h3>${d.causes.length ? `<table class="ov-table"><tr><th>Cause</th><th>Effect</th><th>How</th><th>Sure</th><th>Second opinion</th></tr>${d.causes.map(c =>
          `<tr><td>${esc(c.a.text)}</td><td>${esc(c.b.text)}</td><td>${esc(c.note)}${whyBtn('link', c.id)}</td><td>${pct(c.score)}</td><td><small>${esc((c.detail.second_opinion || {}).verdict || '')} (${esc((c.detail.second_opinion || {}).checker || '')})</small></td></tr>`).join('')}</table>`
          : none('No cause-and-effect links yet. I look for them once a day.')}

        <h3>🔮 Forecasts and calibration</h3><p><b>${esc(cal.summary || '')}</b></p>
        ${(cal.buckets || []).length ? `<table class="ov-table"><tr><th>I said</th><th>Forecasts</th><th>Came true</th></tr>${cal.buckets.map(b => `<tr><td>${esc(b.said)}</td><td>${b.n}</td><td>${pct(b.came_true)}</td></tr>`).join('')}</table>` : ''}
        ${d.predictions.length ? `<table class="ov-table"><tr><th>Forecast</th><th>Chance</th><th>Check by</th><th>Result</th><th>Second opinion</th></tr>${d.predictions.map(p =>
          `<tr><td>${esc(p.statement)}${whyBtn('prediction', p.id)}<br><small class="muted">${esc(p.basis)}</small></td><td>${pct(p.probability)}<br><small>${esc(p.in_words)}</small></td><td>${when(p.resolve_by)}<br><small>${esc(p.check.type === 'market' ? `${p.check.symbol} ${p.check.op} ${p.check.value}` : 'news')}</small></td>
           <td>${p.status === 'open' ? '⏳' : p.status === 'true' ? '✅ came true' : p.status === 'false' ? '❌ did not' : '❔ unknown'}<br><small>${esc(p.resolution)}</small></td><td><small>${esc((p.detail.second_opinion || {}).verdict || '')}</small></td></tr>`).join('')}</table>`
          : none('No forecasts yet. I make a few each day and check them when they are due.')}

        <h3>🤔 What if…?</h3><p class="muted">Simulate before acting. Nothing is changed.</p>
        <div class="ov-ask"><input id="ovWhatIf" class="input" style="flex:1" placeholder="What if I move the FreightLane call to next week?"><button class="button" id="ovWhatIfGo">Simulate</button></div><div id="ovWhatIfOut"></div>

        <h3>🗓 Plans over days</h3><p class="muted">Each step checks its condition when due, then goes through the Guardian (sending always needs your approval).</p>
        <div class="ov-ask"><input id="ovPlanText" class="input" style="flex:1" placeholder="Follow up with Priya on Friday if there's no reply"><button class="button" id="ovPlanGo">Make plan</button> <button class="button" id="ovPlanCheck">Check now</button></div>
        ${d.plans.length ? d.plans.map(p => `<div class="ov-item"><b>${esc(p.goal)}</b> <span class="ov-pill">${esc(p.status)}</span> ${p.status === 'active' ? `<button class="small-button danger" data-intel-cancel="${p.id}">Cancel</button>` : ''}
          <table class="ov-table"><tr><th>Step</th><th>When</th><th>Only if</th><th>Action</th><th>Status</th></tr>${p.steps.map(s => `<tr><td>${esc(s.title)}</td><td>${when(s.when)}</td><td>${s.condition.type === 'always' ? '—' : esc(s.condition.type.replace(/_/g, ' ') + ' ' + s.condition.who)}</td><td>${esc(s.action)} <small>(class ${esc(s.class)})</small></td><td>${esc(s.status)}<br><small>${esc(s.result)}</small></td></tr>`).join('')}</table>
          <details><summary>Check-ins (${p.log.length})</summary>${p.log.map(l => `<div><small>${when(l.at)} — ${esc(l.what)}</small></div>`).join('')}</details></div>`).join('') : none('No plans yet.')}

        <h3>📈 What works for which tasks</h3>${d.learning.kinds.length ? `<table class="ov-table"><tr><th>Kind of task</th><th>Runs</th><th>OK</th><th>Best agent</th><th>Tools that fail</th></tr>${d.learning.kinds.map(k =>
          `<tr><td>${esc(k.kind)}</td><td>${k.runs}</td><td>${pct(k.success_rate)}</td><td>${k.agents[0] ? esc(k.agents[0].name) + ` (${pct(k.agents[0].success_rate)})` : '—'}</td><td>${esc(k.tools.filter(t => t.runs >= 2 && t.success_rate < 0.5).map(t => `${t.name} ${pct(1 - t.success_rate)}`).join(', ') || '—')}</td></tr>`).join('')}</table>` : none('No finished jobs learned from yet.')}
        ${d.learning.procedures.length ? `<details><summary>${d.learning.procedures.length} reusable procedure(s)</summary>${d.learning.procedures.map(p => `<div class="ov-item"><b>${esc(p.kind)}</b> · ${p.successes} ok / ${p.failures} failed · offered ${p.uses}×<br><small>${p.steps.map(s => esc(s.tool + (s.action ? `(${s.action})` : ''))).join(' → ')}</small><br><small class="muted">e.g. ${esc(p.example)}</small></div>`).join('')}</details>` : ''}
        ${(d.learning.playbooks || []).length ? `<details open><summary>What the agents wrote down for themselves (a new guide stays only if jobs are graded at least as well with it)</summary>${d.learning.playbooks.map(p => `<div class="ov-item"><b>${p.tool ? 'Tool: ' : ''}${esc(p.name)}</b>${p.guide.text ? ` <span class="ov-pill">${p.on_trial ? 'on trial' : 'in use'}</span> · version ${esc(p.guide.version)}${p.guide.grades.length ? ` · grades ${esc(p.guide.grades.join(', '))}` : ''}${p.before.length ? ` (before: ${esc(p.before.join(', '))})` : ''}` : ''}${p.taken_back ? ` · ${p.taken_back} version(s) taken back` : ''}${p.guide.text ? `<br><small>${esc(p.guide.text).replace(/\n/g, '<br>')}</small>` : ''}${p.notes.map(n => `<div><small>• ${esc(n.text)} (helped ${n.helped}, harmed ${n.hurt})</small></div>`).join('')}</div>`).join('')}</details>` : ''}

        <h3>👁 Perception of your world</h3><table class="ov-table"><tr><th>Source</th><th>On</th><th>Status</th><th>How to set up</th></tr>${SENS.map(n => { const x = sensors.find(y => y.name === n) || {};
          const on = x.enabled !== undefined ? x.enabled : (n === 'calendar' || n === 'email');
          return `<tr><td><b>${n}</b></td><td><input type="checkbox" data-intel-sensor="${n}" ${on ? 'checked' : ''}></td><td><small>${esc(x.detail || 'not configured')}</small></td><td><small>${esc(HOW[n])}</small></td></tr>`; }).join('')}</table>
        ${d.calendar.length ? `<details><summary>Upcoming calendar (${d.calendar.length})</summary>${d.calendar.map(e => `<div><small>${when(e.start)} — ${esc(e.summary)}${e.location ? ' @ ' + esc(e.location) : ''}</small></div>`).join('')}</details>` : ''}`;

      const busy = (b, t) => { b.disabled = true; b.textContent = t; };
      el.querySelector('#ovIntelRun').onclick = async e => { busy(e.target, 'Thinking… (a few minutes)'); try { await ownerApi(`${OV}/intel/run`, { method: 'POST' }); } catch (x) { alert(x.message); } renderTab(); };
      el.querySelector('#ovIntelForecast').onclick = async e => { busy(e.target, 'Forecasting…'); try { await ownerApi(`${OV}/intel/forecast`, { method: 'POST' }); } catch (x) { alert(x.message); } renderTab(); };
      el.querySelector('#ovPlanCheck').onclick = async e => { busy(e.target, 'Checking…'); try { await ownerApi(`${OV}/plans/check`, { method: 'POST' }); } catch (x) { alert(x.message); } renderTab(); };
      el.querySelector('#ovPlanGo').onclick = async e => {
        const text = el.querySelector('#ovPlanText').value.trim(); if (!text) return;
        busy(e.target, 'Planning…'); try { await ownerApi(`${OV}/plans`, { method: 'POST', body: JSON.stringify({ text }) }); } catch (x) { alert(x.message); } renderTab(); };
      el.querySelector('#ovWhatIfGo').onclick = async e => {
        const question = el.querySelector('#ovWhatIf').value.trim(); if (!question) return;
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
          if (t.dataset.intelConfirm) { await ownerApi(`${OV}/vault/memories/${t.dataset.intelConfirm}/confirm`, { method: 'POST', body: JSON.stringify({ still_true: t.dataset.v === '1' }) }); renderTab(); }
          else if (t.dataset.intelRestore) { await ownerApi(`${OV}/intel/memory/${t.dataset.intelRestore}/restore`, { method: 'POST' }); renderTab(); }
          else if (t.dataset.intelLink) { await ownerApi(`${OV}/intel/links/${t.dataset.intelLink}`, { method: 'POST', body: JSON.stringify({ status: t.dataset.s }) }); renderTab(); }
          else if (t.dataset.intelCancel) { if (confirm('Cancel this plan?')) { await ownerApi(`${OV}/plans/${t.dataset.intelCancel}`, { method: 'DELETE' }); renderTab(); } }
        } catch (x) { alert(x.message); }
      };
      el.onchange = async ev => {
        const t = ev.target; if (!t.dataset.intelSensor) return;
        try { await ownerApi(`${OV}/sensors/${t.dataset.intelSensor}`, { method: 'PUT', body: JSON.stringify({ enabled: t.checked }) }); }
        catch (x) { alert(x.message); t.checked = !t.checked; }
      };
    },

    async understanding(el) {
      if (!owner()) { el.innerHTML = needOwner('see what the Overseer knows about you'); return; }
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
          <h3>🧠 Intelligence</h3><table class="ov-table"><tr><th></th><th>Kind</th><th>What it means</th><th>Evidence</th></tr>${c.intelligence.map(i =>
            `<tr><td>${st[i.strength] || ''}</td><td><b>${esc(i.name)}</b> <small>${esc(i.strength)}</small></td><td>${esc(i.about)}</td><td>${esc(i.evidence)}</td></tr>`).join('')}</table>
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
          el.querySelector('#ovCovBack').onclick = () => renderTab();
          el.querySelector('#ovCovSave').onclick = async () => {
            try { await ownerApi(`${OV}/memory/coverage/model`, { method: 'PUT', body: JSON.stringify(JSON.parse(el.querySelector('#ovCovModel').value)) }); renderTab(); }
            catch (err) { alert(err.message); }
          };
        };
        el.querySelectorAll('[data-cov-add]').forEach(b => b.onclick = async () => {
          const p = c.proposals[Number(b.dataset.covAdd)];
          try { await ownerApi(`${OV}/memory/coverage/areas`, { method: 'POST', body: JSON.stringify({ group: p.group, name: p.name, about: p.about, ask: p.ask }) }); renderTab(); }
          catch (err) { alert(err.message); }
        });
        el.querySelectorAll('[data-cov-answer]').forEach(b => b.onclick = async () => {
          const text = prompt(b.dataset.q);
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
      const list = (rows, empty) => rows.length ? `<table class="ov-table"><tr><th>What</th><th>Who</th><th>Detail</th><th>For</th></tr>${rows.map(r =>
        `<tr><td>${esc(r.kind)}</td><td>${esc(r.who)}</td><td>${esc(r.what)}</td><td>${esc(r.age)}</td></tr>`).join('')}</table>` : `<p class="muted">${empty}</p>`;
      el.innerHTML = `<p class="muted">Built from records only: connected messages, approvals, drafts, reminders, delegated jobs and questions to agents.</p>
        <h3>⏳ Waiting on you (${c.waiting_on_me.length})</h3>${list(c.waiting_on_me, 'Nothing is waiting on you.')}
        <h3>📤 Waiting on others (${c.waiting_on_others.length})</h3>${list(c.waiting_on_others, 'You are not waiting on anyone.')}`;
    },

    async playbooks(el) {
      const pb = await api(`${OV}/playbooks`);
      el.innerHTML = `${owner() ? '' : needOwner('edit playbooks')}<p class="muted">The Overseer may only choose among each playbook's allowed actions; the Guardian still decides.</p>
        <textarea id="ovPlaybooks" class="ov-con" rows="30" ${owner() ? '' : 'readonly'}>${esc(JSON.stringify(pb, null, 2))}</textarea>
        ${owner() ? '<button class="button primary" id="ovSavePlaybooks">Save playbooks</button>' : ''}`;
    },

    async audit(el) {
      const [rows, v] = await Promise.all([api(`${OV}/audit?limit=300`), api(`${OV}/audit/verify`)]);
      el.innerHTML = `<div class="${v.ok ? 'ov-ok' : 'ov-warn'}">Hash chain ${v.ok ? 'intact' : 'BROKEN at #' + v.broken_at_seq} · ${v.rows_checked} rows checked</div>
        <table class="ov-table"><tr><th>#</th><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Hash</th></tr>
        ${rows.map(r => `<tr><td>${r.seq}</td><td>${fmtDate(r.ts)}</td><td>${esc(r.actor)}</td><td>${esc(r.action)}</td><td class="mono small">${esc(r.target)}</td><td class="mono small">${esc(r.hash)}</td></tr>`).join('')}</table>`;
    },
  };

  // Control Center actions (event delegation)
  document.addEventListener('click', async ev => {
    const t = ev.target;
    const act = async (fn, after = () => { renderTab(); refreshStatus(); }) => { try { await fn(); } catch (e) { alert(e.message); } after(); };
    if (t.dataset.approve || t.dataset.deny) {
      const id = t.dataset.approve || t.dataset.deny;
      const area = document.querySelector(`[data-params="${id}"]`);
      let edited = null;
      try { edited = area ? JSON.parse(area.value) : null; } catch { return alert('The content is not valid JSON.'); }
      return act(() => ownerApi(`${OV}/approvals/${id}`, { method: 'POST', body: JSON.stringify({ approve: !!t.dataset.approve, edited_params: t.dataset.approve ? edited : null }) }));
    }
    if (t.dataset.ask) { localStorage.setItem('agentoodle_chat_agent', 'overseer'); location.hash = '#/home'; setMode('overseer'); return sendOverseer(`Why are you proposing action ${t.dataset.ask}? What happens if I deny it?`); }
    if (t.dataset.ownerAction) return act(() => ownerApi(`${OV}/owner/actions`, { method: 'POST', body: JSON.stringify({ action: t.dataset.ownerAction, target: t.dataset.target }) }));
    if (t.dataset.autonomy) {
      const cur = (await api(`${OV}/permissions`)).policy;
      return act(() => ownerApi(`${OV}/policy`, { method: 'PUT', body: JSON.stringify({ body: { ...cur, autonomy: t.dataset.autonomy }, note: `autonomy → ${t.dataset.autonomy}` }) }));
    }
    if (t.id === 'ovPolicyHistory') { const h = await api(`${OV}/policy/history`); $('ovPanel').insertAdjacentHTML('beforeend', `<pre class="ov-pre">${esc(JSON.stringify(h, null, 2))}</pre>`); }
    if (t.id === 'ovSign') return act(() => ownerApi(`${OV}/constitution/sign`, { method: 'POST' }));
    if (t.id === 'ovCancelAmend') return act(() => ownerApi(`${OV}/constitution/pending`, { method: 'DELETE' }));
    if (t.id === 'ovAmend') {
      const confirm = prompt('Type: I amend my constitution'); if (!confirm) return;
      return act(async () => { const r = await ownerApi(`${OV}/constitution`, { method: 'PUT', body: JSON.stringify({ text: $('ovConText').value, confirm }) }); alert(r.status === 'pending' ? `Pending until ${fmtDate(r.effective_at)} (loosens class D).` : 'Applied and signed.'); });
    }
    if (t.id === 'ovAddTopic') return act(() => ownerApi(`${OV}/world/topics`, { method: 'POST', body: JSON.stringify({ topic: $('ovTopic').value, keywords: $('ovKeywords').value.split(',').map(s => s.trim()).filter(Boolean), project: $('ovProject').value || null }) }));
    if (t.dataset.delTopic) return act(() => ownerApi(`${OV}/world/topics/${t.dataset.delTopic}`, { method: 'DELETE' }));
    if (t.id === 'ovPollNow') return act(() => ownerApi(`${OV}/world/poll`, { method: 'POST' }));
    if (t.id === 'ovWorldDigest' || t.id === 'ovDeriveTopics') {
      t.disabled = true; t.textContent = t.id === 'ovWorldDigest' ? 'Reading the world… (a few minutes)' : 'Thinking about what to follow…';
      return act(() => ownerApi(`${OV}/${t.id === 'ovWorldDigest' ? 'world/digest' : 'world/topics/derive'}`, { method: 'POST' }));
    }
    if (t.dataset.sensor) return act(() => ownerApi(`${OV}/sensors/${t.dataset.sensor}`, { method: 'PUT', body: JSON.stringify({ enabled: t.dataset.on === '1' }) }));
    if (t.dataset.confirm) return act(() => ownerApi(`${OV}/vault/memories/${t.dataset.confirm}/confirm`, { method: 'POST', body: JSON.stringify({ still_true: t.dataset.true === '1' }) }));
    if (t.dataset.correct) { const s = prompt('Corrected statement:'); if (s) return act(() => ownerApi(`${OV}/vault/memories/${t.dataset.correct}`, { method: 'PUT', body: JSON.stringify({ statement: s }) })); }
    if (t.dataset.forget) { if (confirm('Delete this memory?')) return act(() => ownerApi(`${OV}/vault/memories/${t.dataset.forget}`, { method: 'DELETE' })); }
    if (t.id === 'ovMemAdd') return act(() => ownerApi(`${OV}/vault/memories`, { method: 'POST', body: JSON.stringify({ category: $('ovMemCat').value, statement: $('ovMemText').value, temporary_days: +$('ovMemDays').value || null }) }));
    if (t.id === 'ovAccessLog' || t.id === 'ovSlices' || t.id === 'ovExport' || t.id === 'ovRecovery') {
      const path = { ovAccessLog: 'access-log', ovSlices: 'slices', ovExport: 'export', ovRecovery: 'recovery-key' }[t.id];
      try { const d = await ownerApi(`${OV}/vault/${path}`); $('ovProfileExtra').innerHTML = `<pre class="ov-pre">${esc(JSON.stringify(d, null, 2))}</pre>`;
        if (t.id === 'ovExport') { const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([JSON.stringify(d, null, 2)], { type: 'application/json' })); a.download = 'owner-intelligence-export.json'; a.click(); } } catch (e) { alert(e.message); }
    }
    if (t.id === 'ovDeleteAll') { const c = prompt('This shreds your whole profile and destroys its key. Type: delete everything about me'); if (c) return act(() => ownerApi(`${OV}/vault/delete-all`, { method: 'POST', body: JSON.stringify({ confirm: c }) })); }
    if (t.id === 'ovMakeBrief') return act(() => api(`${OV}/briefings`, { method: 'POST' }));
    if (t.id === 'ovSavePlaybooks') { let body; try { body = JSON.parse($('ovPlaybooks').value); } catch { return alert('Not valid JSON'); } return act(() => ownerApi(`${OV}/playbooks`, { method: 'PUT', body: JSON.stringify(body) })); }
    const d = t.closest?.('[data-ov-decision]'); if (d && !ovThread.contains(d)) showDecision(d.dataset.ovDecision);
  });
  document.addEventListener('change', async ev => {
    const t = ev.target;
    if (t.dataset.perm && t.tagName === 'SELECT') {
      const cur = (await api(`${OV}/permissions`)).policy;
      const perms = { ...(cur.permissions || {}) }; if (t.value) perms[t.dataset.perm] = t.value; else delete perms[t.dataset.perm];
      try { await ownerApi(`${OV}/policy`, { method: 'PUT', body: JSON.stringify({ body: { ...cur, permissions: perms }, note: `${t.dataset.perm} → ${t.value || 'default'}` }) }); } catch (e) { alert(e.message); }
      renderTab();
    }
    if (t.dataset.consent) {
      const purge = !t.checked && confirm(`Also delete what was already stored under "${t.dataset.consent}" for "${t.dataset.perm}"?`);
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
      location.hash = '#/home'; setMode('overseer'); sendOverseer(text);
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
  setInterval(() => { if (select?.value === 'overseer' && !$('chatSection')?.hidden && document.activeElement !== input) loadOverseerThread(); }, 30000);
  window.AgentoodleOverseer = { openTab, setMode, refreshStatus };
})();


// ============================================================== "Why?" + one-click fixes (any memory, world fact, impact, link, forecast, decision)
(() => {
  const OVW = '/api/v1/overseer';
  const esc = v => escapeHtml(v == null ? '' : String(v));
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
