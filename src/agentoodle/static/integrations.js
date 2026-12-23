// ---------------------------------------------------------------------------
// Integrations — connect apps (Telegram), browse stored data and extracted
// knowledge, manage which agents may read/write, and watch every API call.
// Depends on app.js helpers: api, escapeHtml, formatDate, setMessage, navigate.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(v);
  const state = { list: [], selected: null, tab: 'overview', agents: [], data: {}, busy: false };
  const statusClass = s => ({ connected: 'completed', error: 'failed', paused: 'paused', disconnected: 'cancelled' })[s] || 'queued';
  const ago = d => (d ? formatDate(d) : 'never');

  async function refresh() {
    if (state.busy) return;
    state.busy = true;
    try {
      const [list, agents] = await Promise.all([api('/api/v1/integrations'), api('/api/v1/agents')]);
      state.list = list.filter(c => c.status !== 'disconnected');
      state.agents = (Array.isArray(agents) ? agents : agents.agents || []).filter(a => a.status !== 'retired' && !a.is_system);
      if (state.selected && !state.list.some(c => c.namespace === state.selected)) state.selected = null;
      renderGallery();
      if (state.selected) await renderDetail();
    } catch (error) {
      byId('intGallery').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`;
    } finally { state.busy = false; }
  }

  // ----------------------------------------------------------- gallery: one tile per linked account + "add" tile
  function renderGallery() {
    const gallery = byId('intGallery');
    const detail = byId('intDetail');
    gallery.hidden = Boolean(state.selected);
    detail.hidden = !state.selected;
    if (state.selected) return;
    gallery.innerHTML = '';
    const apps = document.createElement('div');
    apps.className = 'int-apps';
    gallery.appendChild(apps);
    window.AgentoodlePlugins?.renderApps(apps).catch(e => { apps.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; });
  }

  // Telegram's card inside the app catalog (Messaging): its linked accounts and "Link account".
  window.AgentoodleTelegram = {
    linked: () => state.list.filter(x => x.provider === 'telegram').length,
    card: (c, logo, brand) => {
      const list = state.list.filter(x => x.provider === 'telegram');
      const n = list.length;
      return `<article class="card pl-card pl-telegram${n ? ' pl-connected' : ''}" data-catalog="telegram" style="--brand:${brand}">
        <div class="pl-card-head"><div class="pl-title">${logo}<div><strong>${esc(c.title)}</strong><small>${esc(c.official_api || 'Telegram Bot API')}</small></div></div>
          <span class="status-chip s-${n ? 'completed' : 'queued'}">${n ? `${n} linked` : 'ready'}</span></div>
        <div><span class="pl-impl">${esc(c.implementation || 'Agentoodle adapter (built-in)')}</span></div>
        <p class="pl-desc">${esc(c.description || 'Read and send messages through your own bot. Each linked account keeps its own memory.')}</p>
        ${n ? `<div class="tg-accounts">${list.map(x => `
          <button type="button" class="tg-account" data-int="${esc(x.namespace)}">
            <span class="tg-logo xs"></span><span><strong>${esc(x.name)}</strong><small>@${esc(x.account.username || 'bot')} · ${x.items} messages · ${x.agents.length} agents</small></span>
            <span class="status-chip s-${statusClass(x.status)}">${esc(x.status)}</span></button>`).join('')}</div>` : ''}
        <div class="pl-actions"><button type="button" class="button primary small" data-add-account>${n ? 'Link another account' : 'Link account'}</button>
          <span class="muted small">Bot token from @BotFather</span></div></article>`;
    },
    bind: el => {
      el.querySelectorAll('[data-int]').forEach(b => b.addEventListener('click', () => { state.selected = b.dataset.int; state.tab = 'overview'; state.data = {}; renderGallery(); renderDetail(); }));
      el.querySelectorAll('[data-add-account]').forEach(b => b.addEventListener('click', openConnect));
    },
  };

  function openConnect() {
    setMessage('intMsg', '');
    byId('intConnectDialog').showModal();
    byId('intToken').focus();
  }

  const conn = () => state.list.find(c => c.namespace === state.selected);

  async function renderDetail() {
    const c = conn();
    const root = byId('intDetail');
    if (!c) { state.selected = null; renderGallery(); return; }
    const tabs = [['overview', 'Overview'], ['messages', `${c.app ? 'Entries' : 'Messages'} (${c.items})`], ['knowledge', `Knowledge graph (${c.memory_nodes})`], ['access', `Agent access (${c.agents.length})`], ['activity', 'Activity & lineage']];
    const others = state.list.filter(x => x.namespace !== c.namespace);
    root.innerHTML = `
      <div class="int-crumbs"><button type="button" class="small-button" data-back>← All apps</button>
        ${others.length ? `<span class="muted small">Switch:</span>${others.map(o => `<button type="button" class="int-chip" data-switch="${esc(o.namespace)}">${o.app ? '' : '<span class="tg-logo xs"></span>'}${esc(o.name)}</button>`).join('')}` : ''}</div>
      <header class="int-head">
        <div class="int-head-id">${c.app ? '' : '<span class="tg-logo lg" aria-hidden="true"></span>'}
          <div><h2>${esc(c.name)} <span class="status-chip s-${statusClass(c.status)}">${esc(c.status)}</span></h2><p class="muted">${c.app ? esc(c.account.email || c.account.name || (c.signed_in ? 'signed in' : 'connected with a key')) : '@' + esc(c.account.username || '')} · memory namespace <code>${esc(c.namespace)}</code> · linked by ${esc(c.created_by)} ${ago(c.created_at)}</p></div></div>
        <div class="int-head-actions">
          <button class="small-button" data-act="sync">Sync now</button>
          ${c.status === 'paused' ? '<button class="small-button success" data-act="resume">Resume</button>' : '<button class="small-button" data-act="pause">Pause</button>'}
          ${c.signed_in ? '<button class="small-button" data-act="again">Sign in again</button><span class="form-message" id="intAgainMsg" role="status"></span>' : ''}
          <button class="small-button danger" data-act="disconnect">Disconnect</button>
        </div>
      </header>
      ${c.last_error ? `<div class="chat-error">${esc(c.last_error)}</div>` : ''}
      <div class="seg int-tabs">${tabs.map(([k, l]) => `<button type="button" data-tab="${k}" class="${state.tab === k ? 'active' : ''}">${esc(l)}</button>`).join('')}</div>
      <div id="intTabBody" class="int-body"><p class="empty-note">Loading…</p></div>`;
    root.querySelector('[data-back]').addEventListener('click', () => { state.selected = null; renderGallery(); });
    root.querySelectorAll('[data-switch]').forEach(b => b.addEventListener('click', () => { state.selected = b.dataset.switch; state.data = {}; renderDetail(); }));
    root.querySelectorAll('[data-tab]').forEach(b => b.addEventListener('click', () => { state.tab = b.dataset.tab; renderDetail(); }));
    root.querySelectorAll('[data-act]').forEach(b => b.addEventListener('click', () => action(b, b.dataset.act)));
    const body = byId('intTabBody');
    try {
      if (state.tab === 'overview') { state.wishes = await api('/api/v1/integrations/wishes').catch(() => null); body.innerHTML = overviewHtml(c); }
      if (state.tab === 'messages') await renderMessages(body, c);
      if (state.tab === 'knowledge') await renderKnowledge(body, c);
      if (state.tab === 'access') renderAccess(body, c);
      if (state.tab === 'activity') await renderActivity(body, c);
      if (state.tab === 'overview') bindOverview(body, c);
    } catch (error) { body.innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }

  function overviewHtml(c) {
    const s = c.sync;
    return `
      <div class="int-stats">
        <div><span>Status</span><strong><span class="status-chip s-${statusClass(c.status)}">${esc(c.status)}</span></strong></div>
        <div><span>Stored items</span><strong>${c.items}</strong></div>
        <div><span>Knowledge nodes</span><strong>${c.memory_nodes}</strong></div>
        <div><span>Still to be read</span><strong>${c.pending_extraction}</strong></div>
        <div><span>Agents with access</span><strong>${c.agents.length}</strong></div>
      </div>
      ${ownerChannelHtml(c)}
      <div class="grid-2 align-start">
        <article class="card"><header class="card-head"><div><h3>How data is collected</h3><p>Change it any time; every change is audited</p></div></header>
          <label class="field">Mode<select id="intEdMode"><option value="on_demand" ${c.mode === 'on_demand' ? 'selected' : ''}>On demand</option><option value="sync" ${c.mode === 'sync' ? 'selected' : ''}>Continuous sync</option></select></label>
          <label class="field">Sync interval (seconds)<input id="intEdInterval" type="number" min="30" value="${c.sync_interval_seconds}"></label>
${c.app ? `
          <label class="check-row"><input id="intEdOnlyRead" type="checkbox" ${c.only_read ? 'checked' : ''}> Read only: agents can change, send or delete nothing in this account</label>` : ''}
          <p class="muted small">New entries are judged by themselves: what matters is told to you and remembered, and what they say becomes knowledge in the graph. For this their sender, title and preview go to your configured model. Nothing in the app is changed or marked as read. To stop it, press Pause.${c.reads?.none ? ` ${esc(c.reads.none)}` : ''}</p>
          <label class="field">What matters to you <small class="muted">(for all apps, in your own words)</small><textarea id="intEdWishes" rows="3" maxlength="2000" placeholder="Tell me about interviews, bills and my family. Not about offers.">${esc(state.wishes?.own || '')}</textarea></label>
          ${state.wishes?.note ? `<details class="pl-log"><summary>Learned from your ${state.wishes.reactions} reaction(s)</summary><p class="muted small" style="white-space:pre-line">${esc(state.wishes.note)}</p><button type="button" class="small-button" id="intEdForget">Forget this</button></details>` : ''}
          <label class="field" ${c.app ? 'style="display:none"' : ''}>Rotate bot token <small class="muted">(same bot only)</small><input id="intEdToken" type="password" autocomplete="off" placeholder="leave empty to keep"></label>
          <div class="row-end"><p id="intEdMsg" class="form-message"></p><button id="intEdSave" class="button secondary" type="button">Save</button></div>
        </article>
        <article class="card"><header class="card-head"><div><h3>Sync state</h3><p>integration_sync_state</p></div></header>
          <dl class="int-dl">
            <dt>Last run</dt><dd>${ago(s.last_run_at)} (${esc(s.last_status)})</dd>
            <dt>Last success</dt><dd>${ago(s.last_success_at)}</dd>
            <dt>Cursor</dt><dd><code>${esc(s.cursor || 'start')}</code></dd>
            <dt>Runs / items synced</dt><dd>${s.runs} / ${s.items_synced}</dd>
            <dt>Credential</dt><dd>${c.credential.stored ? `encrypted · <code>${esc(c.credential.fingerprint || '')}</code>` : '<span class="danger-text">missing</span>'}</dd>
            ${s.last_error ? `<dt>Last error</dt><dd class="danger-text">${esc(s.last_error)}</dd>` : ''}
          </dl>
          <h4>Agent tools for this connection</h4>
          <div class="pl-tools">${c.tools.map(t => `<code>${esc(t)}</code>`).join(' ')}</div>
          <p class="muted small">Planners request these when a job is about this app; they are granted with the job, or grant access in the Agent access tab.</p>
        </article>
      </div>`;
  }

  function ownerChannelHtml(c) {
    const o = c.owner_channel;
    if (!o) return '';
    const bot = c.account?.username ? '@' + c.account.username : 'the bot';
    const pairing = o.enabled && !o.paired
      ? `<div class="int-pair"><strong>Link your Telegram chat:</strong> open ${esc(bot)} in Telegram and send <code>/start ${esc(o.pair_code || '')}</code>. Only that chat will be able to talk to the Overseer and approve things.${(o.known_chats || []).length ? `<div class="int-pair-chats">Or link a chat that already wrote to the bot: ${o.known_chats.map((k) => `<button class="small-button" type="button" data-oc-link="${esc(k.id)}">Link ${esc(k.name)}</button>`).join(' ')}</div>` : ''}${o.last_poll ? ` <span class="muted small">Listening · checked ${ago(o.last_poll)}</span>` : ''}</div>`
      : '';
    const linked = o.paired ? `<p class="muted small">Linked to <strong>${esc(o.chat_name || 'your chat')}</strong>${o.last_out ? ` · last sent ${ago(o.last_out)}` : ''}${o.last_in ? ` · last received ${ago(o.last_in)}` : ''} · <button class="small-button" id="intOcUnpair" type="button">Link a different chat</button></p>` : '';
    return `<article class="card" id="intOwnerChannel"><header class="card-head"><div><h3>Overseer communication</h3>
        <p>When ticked, the Overseer talks to you here 24/7: everything it says, approvals with Approve / Reject buttons, finished jobs and investigation results. Reply to talk to it, send <code>/feedback …</code> to correct it, <code>/status</code> for what is running.</p></div></header>
      <label class="check-row"><input id="intOcOn" type="checkbox" ${o.enabled ? 'checked' : ''}> Enable communication</label>
      <label class="field">Send<select id="intOcEvents" ${o.enabled ? '' : 'disabled'}><option value="all" ${o.events === 'all' ? 'selected' : ''}>Everything (messages, approvals, jobs, investigations)</option><option value="essential" ${o.events === 'essential' ? 'selected' : ''}>Only messages and approvals</option></select></label>
      ${pairing}${linked}
      ${o.error ? `<div class="chat-error">${esc(o.error)}</div>` : ''}
      <p id="intOcMsg" class="form-message"></p></article>`;
  }

  function bindOverview(body, c) {
    const oc = async extra => {
      try { await api(`/api/v1/integrations/${c.namespace}/owner-channel`, { method: 'POST', body: JSON.stringify({ enabled: byId('intOcOn').checked, events: byId('intOcEvents').value, ...extra }) }); await refresh(); }
      catch (error) { setMessage('intOcMsg', error.message, 'error'); }
    };
    byId('intOcOn')?.addEventListener('change', () => oc({}));
    byId('intOcEvents')?.addEventListener('change', () => oc({}));
    byId('intOcUnpair')?.addEventListener('click', () => oc({ unpair: true }));
    document.querySelectorAll('[data-oc-link]').forEach((b) => b.addEventListener('click', () => oc({ link_chat_id: b.dataset.ocLink })));
    byId('intEdForget')?.addEventListener('click', async () => { await api('/api/v1/integrations/wishes', { method: 'PUT', body: JSON.stringify({ forget: true }) }); await refresh(); });
    byId('intEdSave')?.addEventListener('click', async () => {
      const payload = { mode: byId('intEdMode').value, sync_interval_seconds: Number(byId('intEdInterval').value) || 300 };
      if (byId('intEdOnlyRead')) payload.only_read = byId('intEdOnlyRead').checked;
      if (byId('intEdToken')?.value.trim()) payload.bot_token = byId('intEdToken').value.trim();
      try { await api(`/api/v1/integrations/${c.namespace}`, { method: 'PATCH', body: JSON.stringify(payload) });
        if (byId('intEdWishes').value.trim() !== (state.wishes?.own || '')) await api('/api/v1/integrations/wishes', { method: 'PUT', body: JSON.stringify({ own: byId('intEdWishes').value }) });
        setMessage('intEdMsg', 'Saved', 'good'); await refresh(); }
      catch (error) { setMessage('intEdMsg', error.message, 'error'); }
    });
  }

  async function renderMessages(body, c) {
    const q = state.data.q || '';
    const chat = state.data.chat || '';
    const data = await api(`/api/v1/integrations/${c.namespace}/items?limit=100&q=${encodeURIComponent(q)}${chat ? `&chat=${encodeURIComponent(chat)}` : ''}`);
    body.innerHTML = `
      <div class="int-toolbar">
        <input id="intQ" placeholder="Search stored messages…" value="${esc(q)}">
        <select id="intChat"><option value="">All chats</option>${data.chats.map(ch => `<option value="${esc(ch.chat_id)}" ${ch.chat_id === chat ? 'selected' : ''}>${esc(ch.name)} (${ch.messages})</option>`).join('')}</select>
        <button class="small-button" id="intSearch">Search</button>
      </div>
      <div class="int-msgs">${data.messages.map(m => `
        <div class="int-msg ${m.direction === 'out' ? 'out' : ''}">
          <div class="int-msg-meta"><strong>${esc(m.from || '')}</strong> in ${esc(m.chat || m.chat_id)} · ${m.at ? formatDate(m.at) : ''} · <code title="source reference">${esc(m.id)}</code></div>
          <div>${esc(m.text)}</div>
        </div>`).join('') || '<p class="empty-note">No stored messages match. Use Sync now to fetch new ones.</p>'}</div>
      ${data.knowledge.length ? `<h4>Matching knowledge</h4>${data.knowledge.map(k => `<div class="int-kn"><strong>${esc(k.entity)}</strong> <small>${esc(k.type || '')} · ${k.mentions || 1} mention(s)</small>${k.facts.map(f => `<div class="muted small">${esc(f)}</div>`).join('')}</div>`).join('')}` : ''}
      <article class="card int-send" ${c.app ? 'style="display:none"' : ''}><header class="card-head"><div><h3>Send a message as @${esc(c.account.username || 'bot')}</h3><p>Recorded in the activity log like an agent send</p></div></header>
        <div class="int-toolbar"><select id="intSendChat">${data.chats.map(ch => `<option value="${esc(ch.chat_id)}">${esc(ch.name)}</option>`).join('')}</select>
        <input id="intSendText" placeholder="Message text"><button class="small-button" id="intSendBtn" ${data.chats.length ? '' : 'disabled'}>Send</button></div>
        <p id="intSendMsg" class="form-message"></p></article>`;
    const run = () => { state.data.q = byId('intQ').value; state.data.chat = byId('intChat').value; renderMessages(body, c); };
    byId('intSearch').addEventListener('click', run);
    byId('intQ').addEventListener('keydown', e => { if (e.key === 'Enter') run(); });
    byId('intChat').addEventListener('change', run);
    byId('intSendBtn').addEventListener('click', async () => {
      const text = byId('intSendText').value.trim();
      if (!text) return;
      try {
        const r = await api(`/api/v1/integrations/${c.namespace}/send`, { method: 'POST', body: JSON.stringify({ chat_id: byId('intSendChat').value, text }) });
        setMessage('intSendMsg', r.ok ? `Sent to ${r.chat}` : r.error, r.ok ? 'good' : 'error');
        if (r.ok) setTimeout(() => renderMessages(body, c), 400);
      } catch (error) { setMessage('intSendMsg', error.message, 'error'); }
    });
  }

  // ----------------------------------------------------------- knowledge graph (entities + facts, messages as sources)
  const KG_COLORS = { person: '#60a5fa', organization: '#a78bfa', place: '#22d3ee', product: '#f472b6', project: '#fb923c', event: '#34d399', topic: '#94a3b8', other: '#cbd5e1' };

  // Small force layout: repulsion between all nodes, springs along edges, gentle pull to the centre.
  function forceLayout(nodes, edges, iterations = 320) {
    const n = nodes.length;
    const idx = new Map(nodes.map((node, i) => [node.id, i]));
    const P = nodes.map((node, i) => {
      const a = (i / Math.max(1, n)) * Math.PI * 2, r = node.type === 'message' ? 320 : 160;
      return { x: Math.cos(a) * r + (i % 7), y: Math.sin(a) * r + (i % 5), vx: 0, vy: 0, r: node._r };
    });
    const links = edges.map(e => [idx.get(e.source), idx.get(e.target), e._len]).filter(l => l[0] != null && l[1] != null);
    for (let it = 0; it < iterations; it++) {
      const cool = 1 - it / iterations;
      for (let i = 0; i < n; i++) {
        for (let j = i + 1; j < n; j++) {
          let dx = P[i].x - P[j].x, dy = P[i].y - P[j].y;
          let d2 = dx * dx + dy * dy || 0.01;
          const min = P[i].r + P[j].r + 26;
          const f = (2200 / d2) + (d2 < min * min ? 1.2 : 0);
          const d = Math.sqrt(d2); dx /= d; dy /= d;
          P[i].vx += dx * f; P[i].vy += dy * f; P[j].vx -= dx * f; P[j].vy -= dy * f;
        }
      }
      links.forEach(([a, b, len]) => {
        const dx = P[b].x - P[a].x, dy = P[b].y - P[a].y, d = Math.hypot(dx, dy) || 0.01;
        const f = (d - len) * 0.035;
        P[a].vx += dx / d * f; P[a].vy += dy / d * f; P[b].vx -= dx / d * f; P[b].vy -= dy / d * f;
      });
      P.forEach(p => {
        p.vx -= p.x * 0.004; p.vy -= p.y * 0.004;
        const v = Math.hypot(p.vx, p.vy), cap = 18 * cool + 1;
        if (v > cap) { p.vx *= cap / v; p.vy *= cap / v; }
        p.x += p.vx; p.y += p.vy; p.vx *= 0.55; p.vy *= 0.55;
      });
    }
    return new Map(nodes.map((node, i) => [node.id, P[i]]));
  }

  async function renderKnowledge(body, c) {
    const g = await api(`/api/v1/integrations/${c.namespace}/graph?limit=200`);
    const showSources = state.data.kgSources !== false;
    const entities = g.nodes.filter(n => n.type === 'entity');
    if (!entities.length) { body.innerHTML = `<div class="lineage-empty"><strong>No knowledge extracted yet</strong><p>${c.pending_extraction ? `${c.pending_extraction} message(s) are waiting. Click Extract knowledge.` : 'Sync messages first.'}</p></div>`; return; }
    const SRC = new Set(['mentioned_in', 'stated_in']);
    const nodes = g.nodes.filter(n => n.type === 'entity' || (showSources && n.type === 'message'));
    nodes.forEach(n => { n._r = n.type === 'message' ? 6 : 12 + Math.min(14, (n.mentions || 1) * 2.5); });
    const ids = new Set(nodes.map(n => n.id));
    const edges = g.edges.filter(e => ids.has(e.source) && ids.has(e.target));
    edges.forEach(e => { e._src = SRC.has(e.relationship); e._len = e._src ? 70 : 150; });
    const pos = forceLayout(nodes, edges);
    const xs = [...pos.values()].map(p => p.x), ys = [...pos.values()].map(p => p.y);
    const pad = 80, minX = Math.min(...xs) - pad, minY = Math.min(...ys) - pad;
    const W = Math.max(...xs) + pad - minX, H = Math.max(...ys) + pad - minY;
    // Parallel facts between the same two entities fan out instead of overlapping.
    const pairCount = {};
    const path = e => {
      const a = pos.get(e.source), b = pos.get(e.target);
      const key = [e.source, e.target].sort().join('|');
      const k = (pairCount[key] = (pairCount[key] || 0) + 1) - 1;
      const dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy) || 1;
      const bend = e._src ? 0 : 0.18 * d * (k % 2 ? -1 : 1) * (1 + Math.floor(k / 2)) + (k ? 0 : 0.12 * d);
      const mx = (a.x + b.x) / 2 - dy / d * bend, my = (a.y + b.y) / 2 + dx / d * bend;
      return { d: `M ${a.x} ${a.y} Q ${mx} ${my} ${b.x} ${b.y}`, lx: (a.x + 2 * mx + b.x) / 4, ly: (a.y + 2 * my + b.y) / 4 };
    };
    const edgeSvg = edges.map((e, i) => {
      const p = path(e);
      return `<g class="kg2-edge ${e._src ? 'src' : 'fact'}" data-a="${esc(e.source)}" data-b="${esc(e.target)}">
        <path id="kge${i}" d="${p.d}"/>${e._src ? '' : `<text x="${p.lx}" y="${p.ly}">${esc(e.relationship.replace(/_/g, ' '))}</text>`}</g>`;
    }).join('');
    const nodeSvg = nodes.map(n => {
      const p = pos.get(n.id);
      if (n.type === 'message') return `<g class="kg2-msg" data-kg="${esc(n.id)}" transform="translate(${p.x},${p.y})"><circle r="${n._r}"/><text y="3">✉</text><title>${esc(n.label)}</title></g>`;
      const col = KG_COLORS[n.entity_type] || KG_COLORS.other;
      return `<g class="kg2-node" data-kg="${esc(n.id)}" transform="translate(${p.x},${p.y})" style="--c:${col}">
        <circle class="halo" r="${n._r + 7}"/><circle class="core" r="${n._r}"/>
        <text class="ini" y="4">${esc((n.label || '?').trim().slice(0, 2).toUpperCase())}</text>
        <text class="lbl" y="${n._r + 15}">${esc(n.label.slice(0, 28))}</text></g>`;
    }).join('');
    const types = [...new Set(entities.map(n => n.entity_type || 'other'))];
    body.innerHTML = `
      <div class="kg2-bar">
        <div class="kg-legend">${types.map(k => `<span><i style="background:${KG_COLORS[k] || KG_COLORS.other}"></i>${esc(k)}</span>`).join('')}<span><i class="msg"></i>source message</span></div>
        <label class="check-row"><input type="checkbox" id="kgSources" ${showSources ? 'checked' : ''}> Show source messages</label>
        <div class="kg2-zoom"><button type="button" class="icon-button" data-z="1.25">+</button><button type="button" class="icon-button" data-z="0.8">−</button><button type="button" class="small-button" data-z="0">Fit</button></div>
      </div>
      <div class="kg2">
        <div class="kg2-canvas"><svg class="kg2-svg" viewBox="${minX} ${minY} ${W} ${H}" preserveAspectRatio="xMidYMid meet"><g class="kg2-edges">${edgeSvg}</g><g>${nodeSvg}</g></svg></div>
        <aside id="kgInfo" class="kg2-info"><p class="ins-eyebrow">Knowledge graph</p><h3>${entities.length} entities · ${edges.filter(e => !e._src).length} facts</h3>
          <p class="muted small">Extracted by the local model from the stored messages. Every entity and fact links back to the message it came from. Hover a node to trace its connections; click for details.</p></aside>
      </div>`;
    const svg = body.querySelector('.kg2-svg');
    let view = { x: minX, y: minY, w: W, h: H };
    const setView = () => svg.setAttribute('viewBox', `${view.x} ${view.y} ${view.w} ${view.h}`);
    body.querySelectorAll('[data-z]').forEach(b => b.addEventListener('click', () => {
      const z = Number(b.dataset.z);
      if (!z) view = { x: minX, y: minY, w: W, h: H };
      else { const cx = view.x + view.w / 2, cy = view.y + view.h / 2; view.w /= z; view.h /= z; view.x = cx - view.w / 2; view.y = cy - view.h / 2; }
      setView();
    }));
    let drag = null;
    svg.addEventListener('pointerdown', e => { if (e.target.closest('[data-kg]')) return; drag = { x: e.clientX, y: e.clientY, v: { ...view } }; svg.setPointerCapture(e.pointerId); });
    svg.addEventListener('pointermove', e => { if (!drag) return; const k = view.w / svg.clientWidth; view.x = drag.v.x - (e.clientX - drag.x) * k; view.y = drag.v.y - (e.clientY - drag.y) * k; setView(); });
    svg.addEventListener('pointerup', () => { drag = null; });
    byId('kgSources').addEventListener('change', e => { state.data.kgSources = e.target.checked; renderKnowledge(body, c); });
    const neighbours = id => new Set(edges.filter(e => e.source === id || e.target === id).flatMap(e => [e.source, e.target]));
    body.querySelectorAll('[data-kg]').forEach(el => {
      el.addEventListener('mouseenter', () => {
        const near = neighbours(el.dataset.kg);
        svg.classList.add('focus');
        svg.querySelectorAll('[data-kg]').forEach(x => x.classList.toggle('on', near.has(x.dataset.kg) || x === el));
        svg.querySelectorAll('.kg2-edge').forEach(x => x.classList.toggle('on', x.dataset.a === el.dataset.kg || x.dataset.b === el.dataset.kg));
      });
      el.addEventListener('mouseleave', () => svg.classList.remove('focus'));
      el.addEventListener('click', () => {
        const n = g.nodes.find(x => x.id === el.dataset.kg);
        const label = id => g.nodes.find(x => x.id === id)?.label || '?';
        const facts = g.edges.filter(e => (e.source === n.id || e.target === n.id) && !SRC.has(e.relationship));
        const sources = g.edges.filter(e => (e.source === n.id || e.target === n.id) && SRC.has(e.relationship)).map(e => label(e.source === n.id ? e.target : e.source));
        byId('kgInfo').innerHTML = `<p class="ins-eyebrow">${esc(n.type === 'message' ? 'Source message' : n.entity_type || 'entity')}</p>
          <h3>${esc(n.label)}</h3>
          ${n.mentions ? `<p class="muted small">${n.mentions} mention(s)</p>` : ''}
          ${facts.length ? `<p class="ins-section">Facts</p>${facts.map(e => `<div class="kg2-fact"><span>${esc(label(e.source))}</span><b>${esc(e.relationship.replace(/_/g, ' '))}</b><span>${esc(label(e.target))}</span>${e.source_message ? `<code>${esc(e.source_message)}</code>` : ''}</div>`).join('')}` : ''}
          ${(n.source_items || []).length ? `<p class="ins-section">Source references</p><div>${n.source_items.map(s => `<code>${esc(s)}</code>`).join(' ')}</div>` : ''}
          ${sources.length ? `<p class="ins-section">${n.type === 'message' ? 'Mentions' : 'Mentioned in'}</p>${sources.slice(0, 12).map(s => `<div class="muted small">• ${esc(s)}</div>`).join('')}` : ''}`;
      });
    });
  }

  // ----------------------------------------------------------- agent access (memory_permissions)
  function renderAccess(body, c) {
    const perms = Object.fromEntries(c.agents.map(a => [a.id, a.permission]));
    body.innerHTML = `
      <p class="muted">Read lets an agent search messages, list chats and sync. Write also lets it send messages as the bot. No agent has access until you grant it here or a job's planner grants it (sending still waits for your approval). Every grant is stored in <code>memory_permissions</code> and audited.</p>
      <input id="intAgFilter" class="int-filter" placeholder="Filter agents…">
      <div class="int-access">${state.agents.map(a => `
        <div class="int-access-row" data-name="${esc(`${a.name} ${a.role}`.toLowerCase())}">
          <span><strong>${esc(a.name)}</strong><small>${esc(a.role)} · ${esc(a.status)}</small></span>
          <select data-perm="${esc(a.id)}"><option value="">No access</option><option value="read" ${perms[a.id] === 'read' ? 'selected' : ''}>Read</option><option value="write" ${perms[a.id] === 'write' ? 'selected' : ''}>Read + send</option></select>
        </div>`).join('') || '<p class="empty-note">No agents yet.</p>'}</div>
      <p id="intAccMsg" class="form-message"></p>`;
    byId('intAgFilter').addEventListener('input', e => body.querySelectorAll('.int-access-row').forEach(r => { r.hidden = !r.dataset.name.includes(e.target.value.toLowerCase()); }));
    body.querySelectorAll('[data-perm]').forEach(sel => sel.addEventListener('change', async () => {
      const id = sel.dataset.perm;
      try {
        if (!sel.value) await api(`/api/v1/integrations/${c.namespace}/access/revoke`, { method: 'POST', body: JSON.stringify({ agent_ids: [id] }) });
        else {
          if (perms[id] === 'write' && sel.value === 'read') await api(`/api/v1/integrations/${c.namespace}/access/revoke`, { method: 'POST', body: JSON.stringify({ agent_ids: [id] }) });
          await api(`/api/v1/integrations/${c.namespace}/access/grant`, { method: 'POST', body: JSON.stringify({ agent_ids: [id], permission: sel.value }) });
        }
        setMessage('intAccMsg', 'Access updated', 'good');
        await refresh();
      } catch (error) { setMessage('intAccMsg', error.message, 'error'); }
    }));
  }

  // ----------------------------------------------------------- activity & lineage (activity_events)
  async function renderActivity(body, c) {
    const filter = state.data.action || '';
    const [rows, lin] = await Promise.all([
      api(`/api/v1/integrations/${c.namespace}/activity?limit=200${filter ? `&action=${filter}` : ''}`),
      api(`/api/v1/integrations/${c.namespace}/lineage`),
    ]);
    const agents = {};
    lin.flows.filter(f => f.agent).forEach(f => { const a = agents[f.agent] = agents[f.agent] || { reads: 0, sends: 0, syncs: 0, jobs: new Set(), id: f.agent_id };
      if (f.action === 'search') a.reads += f.count; if (f.action === 'send') a.sends += f.count; if (f.action === 'sync' || f.action === 'api_call') a.syncs += f.count; if (f.task_id) a.jobs.add(f.task_id); });
    const apiCalls = lin.flows.filter(f => f.action === 'api_call').reduce((n, f) => n + f.count, 0);
    const extracts = lin.flows.filter(f => f.action === 'extract').reduce((n, f) => n + f.count, 0);
    const agentList = Object.entries(agents);
    body.innerHTML = `
      <div class="int-flow">
        <div class="int-flow-node api"><small>External API</small><strong>${esc(lin.api_host)}</strong><span>${apiCalls} call(s)</span></div>
        <div class="int-flow-arrow">→</div>
        <div class="int-flow-node ns"><small>PostgreSQL memory</small><strong>${esc(c.namespace)}</strong><span>${c.items} items · ${c.memory_nodes} nodes</span></div>
        <div class="int-flow-arrow">→</div>
        <div class="int-flow-node llm"><small>Knowledge extraction</small><strong>Your model</strong><span>${extracts} run(s)</span></div>
        <div class="int-flow-arrow">→</div>
        <div class="int-flow-agents">${agentList.length ? agentList.map(([name, a]) => `
          <a href="#" class="int-flow-node agent" data-agent="${esc(a.id)}"><small>Agent</small><strong>${esc(name)}</strong><span>${a.reads} read · ${a.sends} sent · ${a.jobs.size} job(s)</span></a>`).join('') : '<div class="int-flow-node muted"><small>Agents</small><strong>none yet</strong></div>'}</div>
      </div>
      <div class="int-toolbar"><select id="intActFilter">${['', 'api_call', 'sync', 'extract', 'search', 'send', 'permission', 'denied', 'connect', 'configure'].map(a => `<option value="${a}" ${a === filter ? 'selected' : ''}>${a || 'All activity'}</option>`).join('')}</select><span class="muted small">${rows.length} event(s) · stored in activity_events, mirrored to the live event stream</span></div>
      <table class="int-table"><thead><tr><th>When</th><th>Action</th><th>Target</th><th>Who</th><th>Status</th><th>Latency</th><th>Job</th><th>Trace</th></tr></thead><tbody>
        ${rows.map(r => `<tr><td>${formatDate(r.created_at)}</td><td><span class="int-act a-${esc(r.action)}">${esc(r.action.replace('_', ' '))}</span></td><td><code>${esc(r.target)}</code>${r.details?.results !== undefined ? ` <small class="muted">${r.details.results} result(s)</small>` : ''}${r.details?.stored !== undefined ? ` <small class="muted">${r.details.stored} stored</small>` : ''}</td>
          <td>${esc(r.agent || r.actor || r.actor_type)}<small class="muted"> ${esc(r.actor_type)}</small></td><td><span class="status-chip s-${r.status === 'ok' ? 'completed' : 'failed'}">${esc(r.status)}</span></td>
          <td>${r.latency_ms != null ? `${Math.round(r.latency_ms)} ms` : '—'}</td>
          <td>${r.task_id ? `<a href="#" data-job="${esc(r.task_id)}">open</a>` : '—'}</td><td>${r.trace_id ? `<code title="${esc(r.trace_id)}">${esc(r.trace_id.slice(0, 8))}</code>` : '—'}</td></tr>`).join('') || '<tr><td colspan="8" class="empty-note">No activity yet.</td></tr>'}
      </tbody></table>`;
    byId('intActFilter').addEventListener('change', e => { state.data.action = e.target.value; renderActivity(body, c); });
    body.querySelectorAll('[data-job]').forEach(a => a.addEventListener('click', ev => { ev.preventDefault(); window.AgentoodleLineage?.selectJob?.(a.dataset.job); navigate('lineage'); }));
    body.querySelectorAll('[data-agent]').forEach(a => a.addEventListener('click', ev => { ev.preventDefault(); window.openAgentTrace?.(a.dataset.agent); }));
  }

  async function action(button, act) {
    const c = conn();
    if (act === 'again') { window.AgentoodlePlugins.signIn({ connection: c.id }, (text, kind) => setMessage('intAgainMsg', text, kind)); return; }
    button.disabled = true;
    try {
      if (act === 'sync') { const r = await api(`/api/v1/integrations/${c.namespace}/sync`, { method: 'POST' }); if (!r.ok) alert(r.error); }
      if (act === 'pause' || act === 'resume') await api(`/api/v1/integrations/${c.namespace}`, { method: 'PATCH', body: JSON.stringify({ status: act === 'pause' ? 'paused' : 'connected' }) });
      if (act === 'disconnect') {
        if (!confirm(`Disconnect ${c.namespace}? ${c.signed_in ? 'Its access ends at the app too, and' : 'The stored key is deleted and'} every agent loses access.`)) { button.disabled = false; return; }
        const purge = confirm('Also delete the copied entries and extracted knowledge? (Cancel keeps them for history.)');
        await api(`/api/v1/integrations/${c.namespace}?purge=${purge}`, { method: 'DELETE' });
        state.selected = null;
      }
      await refresh();
    } catch (error) { alert(error.message); button.disabled = false; }
  }

  byId('intConnect').addEventListener('click', async () => {
    const token = byId('intToken').value.trim();
    if (!token) { setMessage('intMsg', 'Paste the bot token from @BotFather', 'error'); return; }
    setMessage('intMsg', 'Verifying token with Telegram…');
    try {
      const c = await api('/api/v1/integrations/telegram/connect', { method: 'POST', body: JSON.stringify({
        bot_token: token, name: byId('intName').value.trim(), mode: byId('intMode').value,
        sync_interval_seconds: Number(byId('intInterval').value) || 300 }) });
      byId('intToken').value = '';
      setMessage('intMsg', `Connected @${c.account.username} as ${c.namespace}`, 'good');
      byId('intConnectDialog').close();
      state.selected = c.namespace; state.tab = 'overview'; state.data = {};
      await refresh();
    } catch (error) { setMessage('intMsg', error.message, 'error'); }
  });

  byId('intConnectClose').addEventListener('click', () => byId('intConnectDialog').close());
  byId('intToken').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); byId('intConnect').click(); } });

  // The connected accounts of a signed-in app, for its card in the gallery.
  const accounts = names => state.list.filter(x => names.includes(x.namespace)).map(x => `
    <button type="button" class="tg-account" data-int="${esc(x.namespace)}"><span><strong>${esc(x.account.email || x.name)}</strong><small>${x.items} entries · ${x.agents.length} agents${x.only_read ? ' · read only' : ''}</small></span>
      <span class="status-chip s-${statusClass(x.status)}">${x.status === 'error' ? 'needs a look' : esc(x.status)}</span></button>`).join('');
  window.AgentoodleIntegrations = { refresh, accounts };
  if (!byId('integrationsSection').hidden) refresh();
})();
