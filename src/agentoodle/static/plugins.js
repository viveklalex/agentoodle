// ---------------------------------------------------------------------------
// MCP & tools — plugin marketplace (MCP servers), skills, agent access.
// Depends on app.js helpers: api, escapeHtml, formatDate, navigate.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = value => escapeHtml(value);
  const state = { tab: 'installed', plugins: [], catalog: [], skills: [], known: [], tools: [], custom: [], agents: [], access: null, busy: false };
  const chip = s => `<span class="status-chip s-${esc(String(s || '').replace(/[^a-z_]/gi, ''))}">${esc(String(s || '').replace(/_/g, ' '))}</span>`;
  const statusMap = { online: 'completed', error: 'failed', stopped: 'paused', connecting: 'queued' };

  async function refresh() {
    if (state.busy) return;
    state.busy = true;
    try {
      const [plugins, catalog, skills, tools, agents, custom, servers, desktop, files, hand, known] = await Promise.all([
        api('/api/v1/plugins'), api('/api/v1/plugins/catalog'), api('/api/v1/skills'), api('/api/v1/tools'), api('/api/v1/agents'), api('/api/v1/custom-tools'),
        api('/api/v1/tools/servers').catch(() => []), api('/api/v1/desktop/status').catch(() => null),
        api('/api/v1/desktop/files').catch(() => null), api('/api/v1/tools/hand'), api('/api/v1/tools/known'),
        window.AgentoodleIntegrations?.load().catch(console.warn),
      ]);
      state.hist = await api('/api/v1/cognition/history/agents').catch(() => state.hist || null);
      Object.assign(state, { plugins, catalog, skills, tools, custom, servers, desktop, files, hand, known, agents: (Array.isArray(agents) ? agents : agents.agents || []).filter(a => a.status !== 'retired') });
      byId('plInstalledCount').textContent = plugins.length + linkedAdapters().length;
      byId('plSkillCount').textContent = skills.length;
      byId('plToolCount').textContent = hand.length;
      byId('plCustomCount').textContent = custom.filter(t => t.status === 'active').length;
      render();
    } catch (error) {
      byId('plBody').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`;
    } finally { state.busy = false; }
  }

  function render() {
    document.querySelectorAll('[data-pl-tab]').forEach(b => b.classList.toggle('active', b.dataset.plTab === state.tab));
    const body = byId('plBody');
    if (state.tab === 'web') { window.AgentoodleWebSearch?.show(); return; }
    if (state.tab === 'caps') { window.AgentoodleCapabilities?.show(body); return; }
    if (!state.hand) { body.innerHTML = '<p class="empty-note">Loading…</p>'; return; }        // pressed before all of it is here: refresh() draws it
    if (state.tab === 'installed') body.innerHTML = installedHtml();
    if (state.tab === 'discover') body.innerHTML = discoverHtml();
    if (state.tab === 'skills') body.innerHTML = skillsHtml();
    if (state.tab === 'tools') body.innerHTML = toolsHtml();
    if (state.tab === 'custom') body.innerHTML = customHtml();
    bind(body);
    window.AgentoodleTelegram?.bind(body);
    if (state.tab === 'installed') bindHistory(body);
    if (state.tab === 'custom') bindCustom(body);
  }

  const agentPills = agents => agents.length
    ? agents.slice(0, 6).map(a => `<a href="#" class="ln-badge" data-open-agent="${esc(a.id)}">${esc(a.name)}</a>`).join(' ') + (agents.length > 6 ? ` <span class="muted">+${agents.length - 6}</span>` : '')
    : '<span class="muted">No agent has access yet</span>';

  // ------------------------------------------------------------ built-in tools: on/off switches + CUA install
  const BUILTIN = {
    terminal: ['Terminal Execution', 'Run PowerShell, cmd or bash commands, scripts, installs, git and builds; start and stop long-running processes. Suspicious commands are held back and reported to you.'],
    cua: ['Desktop automation · Omni Desktop', 'Cross-platform desktop control (Windows UIA/SendInput, macOS AX/CGEvent, Linux X11/Wayland): screenshots, windows, apps, mouse, keyboard, clipboard and UI trees. Legacy CUA Driver is kept intact (DESKTOP_BACKEND=cua).'],
    computer_files: ['Computer files', 'Read, search, write, move, delete and open files on your computer. Earlier versions of changed files are kept; deleting your files is asked for.'],
    filesystem: ['Workspace files', 'Agentoodle\'s own workspace folder (job outputs, uploads, screenshots).'],
    playwright: ['Web browser', 'Open web pages, click, fill forms and read content (your Chrome/Edge with a separate profile when the desktop helper runs).'],
    python: ['Python analysis', 'Run Python with pandas/numpy in an isolated environment with no secrets.'],
    computer: ['Basic computer control (fallback)', 'Agentoodle\'s minimal screenshots/mouse/keyboard server, used only when CUA is not switched on.'],
  };
  const sw = (name, on, extra = '') => `<label class="pl-switch" title="${on ? 'On: agents can be granted these tools' : 'Off: no agent can use these tools'}"><input type="checkbox" data-pl-toggle="${esc(name)}" ${on ? 'checked' : ''} ${extra}><span></span></label>`;
  function builtinHtml() {
    const servers = state.servers || [];
    const d = state.desktop;
    const byName = Object.fromEntries(servers.map(x => [x.name, x]));
    const names = [...new Set(['terminal', 'cua', ...servers.map(x => x.name)])].filter(n => n === 'cua' || byName[n]);
    const rows = names.map(name => {
      const srv = byName[name];
      const [title, desc] = BUILTIN[name] || [(state.plugins.find(x => x.name === name) || {}).title || name, (state.plugins.find(x => x.name === name) || {}).description || ''];
      let control = srv ? sw(name, srv.enabled) : '';
      let extra = '';
      let status = !srv ? 'not installed' : !srv.enabled ? 'off' : srv.status === 'online' ? `on · ${srv.tool_count} tools` : srv.status;
      if (name === 'cua' && d) {
        const inst = d.installer || {};
        const installing = inst.state === 'running';
        control = installing ? `<span class="muted small">Installing…</span> ${sw('cua', true)}` : sw('cua', d.cua.enabled && d.cua.installed);
        if (installing) status = 'installing the driver';
        else if (!d.cua.installed) status = 'off · driver installs when you switch it on';
        if (inst.state && inst.state !== 'idle') {
          extra += `<details class="pl-log" ${installing || inst.state === 'failed' ? 'open' : ''}><summary>Driver install: ${esc(inst.state)}${inst.error ? ` — ${esc(inst.error)}` : ''}</summary><pre>${esc(inst.log || '')}</pre></details>`;
        }
        if (!d.cua.installed && !installing) {
          extra += `<p class="muted small">Installs only the CUA Driver from cua.ai for ${esc(d.os)} (<code>${esc(d.cua.install_command || '')}</code>) · <a href="${esc(d.cua.docs)}" target="_blank" rel="noreferrer">docs</a></p>`;
        }
        if (d.cua.installed) extra += `<p class="muted small">Driver: <code>${esc(d.cua.path)}</code>${d.cua.needs_permissions ? ' · <button class="small-button" data-cua-perms>Grant macOS permissions</button>' : ''}</p>`;
        if (!d.desktop_session) extra += `<div class="chat-error">${esc(d.desktop_note)}</div>`;
      }
      if (name === 'computer_files' && state.files) {
        const f = state.files;
        extra += `<div class="pl-files">
          <div class="pl-files-head">
            <label>Scope <select data-files-mode><option value="computer" ${f.mode === 'computer' ? 'selected' : ''}>Whole computer</option><option value="folders" ${f.mode === 'folders' ? 'selected' : ''}>Only these folders</option></select></label>
            ${f.mode === 'computer' ? `<label class="pl-inline">Allow writing ${sw('__files_write', f.write).replace('data-pl-toggle="__files_write"', 'data-files-write')}</label>` : ''}
            <span class="muted small">${esc(f.where || '')}${f.home ? ` · home: <code>${esc(f.home)}</code>` : ''}</span>
          </div>
          ${f.error ? `<div class="chat-error">${esc(f.error)}</div>` : ''}
          ${f.mode === 'folders' ? `<table class="pl-folders"><tbody>${(f.folders || []).map((x, i) => `<tr>
              <td><code>${esc(x.path)}</code>${x.exists === false ? ' <span class="status-chip s-failed">not found</span>' : ''}</td>
              <td><label class="pl-inline">Use ${sw('__fe' + i, x.enabled !== false).replace(`data-pl-toggle="__fe${i}"`, `data-folder-enabled="${i}"`)}</label></td>
              <td><label class="pl-inline">Write ${sw('__fw' + i, x.write).replace(`data-pl-toggle="__fw${i}"`, `data-folder-write="${i}"`)}</label></td>
              <td><button class="small-button danger" data-folder-remove="${i}">Remove</button></td></tr>`).join('') || '<tr><td class="muted small">No folders yet: agents cannot read any files.</td></tr>'}</tbody></table>
            <div class="pl-folder-add"><input data-folder-path placeholder="Folder path, e.g. ${esc((f.home || 'C:\\Users\\me') + (f.home && f.home.includes('/') ? '/Downloads' : '\\Downloads'))}"><button class="small-button success" data-folder-add>Add folder</button></div>` : ''}
        </div>`;
      }
      if (srv?.error && srv.enabled) extra += `<div class="chat-error">${esc(String(srv.error).slice(0, 300))}</div>`;
      return `<div class="pl-builtin-row"><div><strong>${esc(title)}</strong> <code class="muted">${esc(name)}</code> <span class="muted small">· ${esc(status)}</span><p class="muted small">${esc(desc)}</p>${extra}</div><div>${control}</div></div>`;
    }).join('');
    return `<article class="card pl-builtin"><header class="card-head"><div><h3>Built-in tools</h3><p>Switch a tool off and no agent can use it, even one that was granted it. </p></div></header>${rows}</article>`;
  }
  async function pollInstaller() {
    for (let i = 0; i < 600; i++) {
      await new Promise(r => setTimeout(r, 2000));
      try { state.desktop = await api('/api/v1/desktop/status'); } catch { continue; }
      if (state.tab === 'installed') render();
      const st = state.desktop.installer.state;
      if (st === 'succeeded') { await refresh(); return; }  // the server connected it already
      if (st !== 'running') { await refresh(); return; }
    }
  }

  // ------------------------------------------------------------ coding-agent histories (CASS + Agentoodle's readers)
  function historyHtml() {
    const h = state.hist;
    if (!h) return '';
    const c = h.cass || {};
    const hsw = (attr, on, title) => `<label class="pl-switch" title="${esc(title)}"><input type="checkbox" ${attr} ${on ? 'checked' : ''}><span></span></label>`;
    const inst = c.install || {};
    const cassStatus = c.available
      ? `installed · ${Number(c.conversations || 0).toLocaleString()} conversations, ${Number(c.messages || 0).toLocaleString()} messages indexed`
      : c.checking ? 'looking…'
      : (inst.status && inst.status !== 'idle' ? `install: ${inst.status}${inst.error ? ' — ' + inst.error : ''}` : 'not installed yet');
    const withData = h.agents.filter(a => a.local_sources || a.cass_conversations);
    const rest = h.agents.filter(a => !(a.local_sources || a.cass_conversations));
    const row = a => `<div class="pl-builtin-row" data-hist-row="${esc(a.agent)}"><div><strong>${esc(a.label)}</strong> <code class="muted">${esc(a.agent)}</code>
        <span class="muted small">· ${a.enabled ? 'on' : 'off'}${a.cass_conversations ? ` · ${a.cass_conversations} in CASS` : ''}${a.local_sources ? ` · ${a.local_sources} local source${a.local_sources === 1 ? '' : 's'}` : ''}${a.synced_sources ? ` · ${a.synced_sources} synced` : ''}</span>
        <p class="muted small">${a.own_reader ? 'Read by Agentoodle into memory (graph, decisions, fixes)' : ''}${a.own_reader && a.cass_supported ? ' and ' : ''}${a.cass_supported ? 'searched through CASS' : ''}. Read-only.</p></div>
        <div>${hsw(`data-hist-agent="${esc(a.agent)}"`, a.enabled, a.enabled ? 'On: Agentoodle reads this agent\'s history' : 'Off: never read')}</div></div>`;
    return `<article class="card pl-builtin" id="plHistory"><header class="card-head"><div><h3>Coding-agent histories</h3>
      <p>Let Agentoodle remember your conversations with other coding agents: requests, decisions, files changed, errors and their fixes. Every agent is off until you switch it on. Nothing is ever written to those apps.</p></div></header>
      <div class="pl-builtin-row"><div><strong>CASS search</strong> <code class="muted">coding_agent_session_search</code> <span class="muted small">· ${esc(cassStatus)}</span>
        <p class="muted small">Fast search over 30+ coding agents' local histories, used only through its non-interactive commands.</p></div><div>${hsw('data-hist-cass', c.enabled, 'Use CASS for history search')}</div></div>
      <div class="pl-builtin-row"><div><strong>Live sync</strong> <span class="muted small">· ${h.live ? 'on' : 'off'}${h.last_sync ? ` · last sync ${esc(formatDate(h.last_sync))}` : ''}</span>
        <p class="muted small">Keep reading new history from the switched-on agents in the background (every minute; CASS re-indexes every 10 minutes).</p></div>
        <div>${hsw('data-hist-live', h.live, 'Live sync')} <button class="small-button" data-hist-sync>Sync now</button></div></div>
      <div data-hist-msg class="muted small"></div>
      ${withData.map(row).join('')}
      ${rest.length ? `<details class="pl-log"><summary>${rest.length} more agents CASS supports (no history found on this computer)</summary>${rest.map(row).join('')}</details>` : ''}
    </article>`;
  }

  function bindHistory(root) {
    const msg = root.querySelector('[data-hist-msg]');
    const reload = async () => { state.hist = await api('/api/v1/cognition/history/agents'); render(); };
    root.querySelectorAll('[data-hist-agent]').forEach(i => i.addEventListener('change', async () => {
      i.disabled = true;
      try { await api(`/api/v1/cognition/history/agents/${encodeURIComponent(i.dataset.histAgent)}`, { method: 'PUT', body: JSON.stringify({ enabled: i.checked }) }); await reload(); }
      catch (error) { alert(error.message); i.disabled = false; }
    }));
    const setting = (sel, key) => root.querySelector(sel)?.addEventListener('change', async ev => {
      try { await api('/api/v1/cognition/history/settings', { method: 'PUT', body: JSON.stringify({ [key]: ev.target.checked }) }); await reload(); }
      catch (error) { alert(error.message); }
    });
    setting('[data-hist-cass]', 'cass');
    setting('[data-hist-live]', 'live');
    root.querySelector('[data-hist-sync]')?.addEventListener('click', async ev => {
      ev.target.disabled = true; if (msg) msg.textContent = 'Syncing…';
      try {
        const r = await api('/api/v1/cognition/history/sync-now', { method: 'POST' });
        const turns = Object.values(r.histories || {}).reduce((n, x) => n + ((x && x.turns) || 0), 0);
        state.hist = await api('/api/v1/cognition/history/agents'); render();
        const m = document.querySelector('[data-hist-msg]');
        if (m) m.textContent = r.agents?.length ? `Synced ${r.agents.join(', ')}: ${turns} new turns${r.cass_index ? ' · CASS re-indexing in the background' : ''}.` : 'Switch at least one agent on first.';
      } catch (error) { if (msg) msg.textContent = error.message; ev.target.disabled = false; }
    });
  }

  function installedHtml() {
    const builtins = builtinHtml() + historyHtml();
    if (!state.plugins.length && !linkedAdapters().length) return builtins + '<div class="lineage-empty"><strong>No plugins installed</strong><p>Open Discover to add browser, files, Python, desktop control and more.</p></div>';
    return builtins + installedCardsHtml() + keyList();
  }

  // Apps the platform has its own adapter for and an account is linked to: plugins like all the others.
  const linkedAdapters = () => state.catalog.filter(c => c.managed_in && c.id === 'telegram' && window.AgentoodleTelegram?.linked());
  const entryOf = p => state.catalog.find(c => c.id === p.catalog_id) || { id: p.catalog_id || p.name, title: p.title, category: '' };

  function installedCardsHtml() {
    return `<div class="pl-grid">${linkedAdapters().map(c => window.AgentoodleTelegram.card(c, appLogo(c), brand(c))).join('')}${state.plugins.map(p => `
      <article class="card pl-card">
        <div class="pl-card-head"><div class="pl-title">${appLogo(entryOf(p))}<div><strong>${esc(p.title)}</strong><small><code>${esc(p.name)}</code> · ${esc(p.transport)} · ${p.source === 'env' ? 'from .env' : p.source === 'signin' ? 'signed in' : esc(p.source)}</small></div></div>${chip(statusMap[p.status] ? p.status : p.status)}</div>
        <p class="pl-desc">${esc(p.description || '')}</p>
        ${p.error ? `<div class="chat-error">${esc(p.error.slice(0, 400))}</div>` : ''}
        <div class="tg-accounts">${window.AgentoodleIntegrations?.accounts([p.name]) || ''}</div>
        <div class="pl-kv"><span>Command</span><code class="pl-cmd">${esc(p.command)}</code></div>
        <div class="pl-kv"><span>Tools (${p.tools.length})</span><div class="pl-tools">${p.tools.slice(0, 12).map(t => `<code>${esc(t.split('__').pop())}</code>`).join(' ')}${p.tools.length > 12 ? ` <span class="muted">+${p.tools.length - 12}</span>` : ''}</div></div>
        <div class="pl-kv"><span>Agents with access</span><div>${agentPills(p.agents)}</div></div>
        <div class="pl-actions">
          <button class="small-button" data-pl-access="${esc(p.name)}" ${p.tools.length ? '' : 'disabled'}>Manage agent access</button>
          ${p.status === 'stopped' ? `<button class="small-button success" data-pl-resume="${esc(p.name)}">Resume</button>` : `<button class="small-button" data-pl-stop="${esc(p.name)}">Stop</button>`}
          ${p.removable ? `<button class="small-button danger" data-pl-remove="${esc(p.name)}">Uninstall</button>` : (p.source === 'signin' ? `<a class="small-button" href="#/integrations/${encodeURIComponent(p.name)}">Open the account</a>${p.catalog_id ? `<button class="small-button" type="button" data-signin="${esc(p.catalog_id)}">Connect another account</button><span class="form-message" data-signin-msg="${esc(p.catalog_id)}" role="status"></span>` : ''}` : '<span class="muted small">Edit .env to remove</span>')}
        </div>
      </article>`).join('')}</div>`;
  }

  const CAT_ORDER = ['Email & calendar', 'Messaging', 'Files & docs', 'Productivity', 'Databases & APIs', 'Data lakes & warehouses', 'File stores & cloud', 'Developer'];
  // App logos: drawn here (brand colour + a simple glyph), so the page needs nothing from the internet.
  const G = {
    mail: '<rect x="3.5" y="6" width="17" height="12" rx="2"/><path d="m4 7 8 6 8-6"/>',
    calendar: '<rect x="4" y="5.5" width="16" height="14" rx="2"/><path d="M4 10h16M8.5 3.5v4M15.5 3.5v4"/><path d="M8 14h2M14 14h2M8 17h2"/>',
    drive: '<path d="M9 4h6l6 10.5-3 5H6l-3-5z"/><path d="M9 4l6 10.5H3M15 4 9 14.5"/>',
    doc: '<path d="M7 3.5h7l4 4v13H7z"/><path d="M14 3.5v4h4M9.5 12h6M9.5 15h6M9.5 18h4"/>',
    sheet: '<rect x="5" y="4" width="14" height="16" rx="1.5"/><path d="M5 9h14M5 14h14M10.5 9v11"/>',
    slides: '<rect x="3.5" y="5" width="17" height="11" rx="1.5"/><path d="M12 16v3.5M8.5 19.5h7"/>',
    chat: '<path d="M4.5 6.5a2 2 0 0 1 2-2h11a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H10l-4.5 3.5v-3.5h0a2 2 0 0 1-1-2z"/><path d="M8.5 10.5h7"/>',
    tasks: '<rect x="4.5" y="4.5" width="15" height="15" rx="3"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
    person: '<circle cx="12" cy="9" r="3.5"/><path d="M5 19.5c1.2-3.3 3.8-5 7-5s5.8 1.7 7 5"/>',
    hash: '<path d="M9.5 4 8 20M16 4l-1.5 16M4.5 9h15.5M4 15h15.5"/>',
    check: '<circle cx="12" cy="12" r="8"/><path d="m8.5 12.2 2.4 2.4 4.6-5"/>',
    windows: '<rect x="4" y="4" width="7" height="7" rx="1"/><rect x="13" y="4" width="7" height="7" rx="1"/><rect x="4" y="13" width="7" height="7" rx="1"/><rect x="13" y="13" width="7" height="7" rx="1"/>',
    voice: '<path d="M5 7.5a3 3 0 0 1 3-3h8a3 3 0 0 1 3 3v6a3 3 0 0 1-3 3h-5l-4 3v-3H8a3 3 0 0 1-3-3z"/><circle cx="9.5" cy="10.5" r=".9" fill="#fff"/><circle cx="14.5" cy="10.5" r=".9" fill="#fff"/>',
    phone: '<path d="M12 3.5a8.5 8.5 0 0 0-7.3 12.8L3.5 20.5l4.3-1.2A8.5 8.5 0 1 0 12 3.5z"/><path d="M9 9c.3 2.6 3.4 5.7 6 6l1-1.5-2-1-1 .7c-1-.5-1.7-1.2-2.2-2.2l.7-1-1-2z"/>',
    plane: '<path d="m4 11.5 15-6-2.5 13-4.5-3.5-2.5 2.5.5-4 6-5.5-7.5 4.5z"/>',
    db: '<ellipse cx="12" cy="6" rx="7" ry="2.5"/><path d="M5 6v12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5V6M5 12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5"/>',
    snow: '<path d="M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9M9.5 4.5 12 7l2.5-2.5M9.5 19.5 12 17l2.5 2.5"/>',
    layers: '<path d="m12 4 8.5 4.5L12 13 3.5 8.5z"/><path d="m3.5 12.5 8.5 4.5 8.5-4.5M3.5 16.5 12 21l8.5-4.5"/>',
    cloud: '<path d="M7 18.5a4 4 0 0 1-.6-8 5.5 5.5 0 0 1 10.7 1.2A3.5 3.5 0 0 1 17 18.5z"/>',
    share: '<path d="M3.5 7a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/><circle cx="12" cy="13" r="1.8"/><path d="M12 14.8v2"/>',
    api: '<path d="M8.5 4.5c-2 0-2.5 1-2.5 3v2.5c0 1-.7 2-2 2 1.3 0 2 1 2 2v2.5c0 2 .5 3 2.5 3M15.5 4.5c2 0 2.5 1 2.5 3v2.5c0 1 .7 2 2 2-1.3 0-2 1-2 2v2.5c0 2-.5 3-2.5 3"/>',
    globe: '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.5 2.5 3.5 5.5 3.5 8.5s-1 6-3.5 8.5c-2.5-2.5-3.5-5.5-3.5-8.5s1-6 3.5-8.5z"/>',
    folder: '<path d="M3.5 7a2 2 0 0 1 2-2h4l2 2.5h7a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
    code: '<path d="m8.5 8-4 4 4 4M15.5 8l4 4-4 4M13.5 5.5l-3 13"/>',
    clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.5 2"/>',
    brain: '<circle cx="7" cy="8" r="2.2"/><circle cx="17" cy="8" r="2.2"/><circle cx="12" cy="17" r="2.2"/><path d="M9.2 8h5.6M8 9.9l3 5.2M16 9.9l-3 5.2"/>',
    screen: '<rect x="3.5" y="4.5" width="17" height="11.5" rx="1.5"/><path d="M12 16v3.5M8.5 19.5h7M10 9l2.5 2-2.5 2"/>',
    py: '<path d="M12 3.5c-3.5 0-4 1.3-4 3v2h4.5v1H6c-2 0-3 1.5-3 4s1 4 3 4h2v-2.5c0-1.7 1.3-3 3-3h4c1.4 0 2.5-1.1 2.5-2.5v-3c0-1.7-1.5-3-5.5-3z"/><circle cx="10" cy="6" r=".9" fill="#fff"/>',
  };
  const LOGOS = {
    'google-gmail': ['#EA4335', '#C5221F', 'mail'], 'google-calendar': ['#4285F4', '#1A73E8', 'calendar'],
    'google-drive': ['#1FA463', '#188038', 'drive'], 'google-docs': ['#4285F4', '#2B63C7', 'doc'],
    'google-sheets': ['#0F9D58', '#0B7A44', 'sheet'], 'google-slides': ['#F4B400', '#E08A00', 'slides'],
    'google-chat': ['#00AC47', '#00832D', 'chat'], 'google-tasks': ['#2684FC', '#1967D2', 'tasks'],
    'google-people': ['#1A73E8', '#174EA6', 'person'], slack: ['#611F69', '#4A154B', 'hash'],
    clickup: ['#7B68EE', '#FD71AF', 'check'], 'microsoft-365': ['#0078D4', '#005A9E', 'windows'],
    discord: ['#5865F2', '#4752C4', 'voice'], whatsapp: ['#25D366', '#128C7E', 'phone'], telegram: ['#2AABEE', '#229ED9', 'plane'],
    'ph-postgres': ['#336791', '#22476A', 'db'], 'ph-snowflake': ['#29B5E8', '#1A8BB8', 'snow'],
    'ph-databricks': ['#FF3621', '#C42B1C', 'layers'], 'ph-s3': ['#FF9900', '#D97E00', 'cloud'],
    'ph-sharepoint': ['#038387', '#03595C', 'share'], 'ph-rest': ['#8B5CF6', '#6D28D9', 'api'],
    playwright: ['#2EAD33', '#1F7A23', 'globe'], filesystem: ['#64748B', '#475569', 'folder'], python: ['#3776AB', '#FFB703', 'py'],
    cua: ['#0EA5E9', '#0369A1', 'screen'], fetch: ['#14B8A6', '#0F766E', 'globe'], time: ['#F59E0B', '#B45309', 'clock'],
    git: ['#F05032', '#B93A22', 'code'], sqlite: ['#0F80CC', '#0B5E96', 'db'], 'memory-kg': ['#A855F7', '#7E22CE', 'brain'],
    'sequential-thinking': ['#EC4899', '#BE185D', 'brain'], github: ['#24292F', '#57606A', 'code'],
  };
  function appLogo(c, size = 'md') {
    const [a, b, g] = LOGOS[c.id] || ['#475569', '#334155', null];
    const glyph = g ? `<svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">${G[g]}</svg>`
      : `<b>${esc((c.title || '?').replace(/[^A-Za-z0-9]/g, '').slice(0, 2))}</b>`;
    return `<span class="app-logo ${size}" style="--a:${a};--b:${b}" aria-hidden="true">${glyph}</span>`;
  }
  const brand = c => (LOGOS[c.id] || ['#475569'])[0];
  const implClass = i => /^Official/.test(i || '') ? 'good' : /adapter/i.test(i || '') ? 'info' : /Planned/.test(i || '') ? 'muted' : '';
  function catalogCard(c) {
    if (c.id === 'telegram' && window.AgentoodleTelegram) return window.AgentoodleTelegram.card(c, appLogo(c), brand(c));
    const missing = Object.entries(c.requirements || {}).filter(([, ok]) => !ok).map(([k]) => k);
    const secrets = (c.secrets || []).map(s => `<input type="password" autocomplete="off" data-secret="${esc(s.key)}" placeholder="${esc(s.label)}${s.optional ? '' : ' *'}">`).join('');
    const badge = `<span class="pl-impl ${implClass(c.implementation)}">${esc(c.implementation || '')}</span>`;
    const status = c.placeholder ? chip('planned') : c.installed ? chip('installed') : missing.length ? chip('missing') : chip('ready');
    let action;
    if (c.one_click && !c.installed) return signinCard(c, badge, secrets);
    if (c.placeholder) action = '<span class="muted small">Placeholder — not available yet</span>';
    else if (c.managed_in) action = `<a class="button small" href="${esc(c.managed_in)}">${esc(c.managed_label || 'Set up')}</a>`;
    else if (c.installed) action = '<span class="muted">Installed — manage it under Installed</span>';
    else action = `<button class="button primary small" data-pl-install="${esc(c.id)}" ${missing.length ? 'disabled' : ''}>Install</button>`;
    return `<article class="card pl-card${c.placeholder ? ' pl-placeholder' : ''}" data-catalog="${esc(c.id)}" style="--brand:${brand(c)}">
      <div class="pl-card-head"><div class="pl-title">${appLogo(c)}<div><strong>${esc(c.title)}</strong><small>${esc(c.publisher || c.category)}${c.official_api ? ' · ' + esc(c.official_api) : ''}</small></div></div>${status}</div>
      <div>${badge}${c.docs ? ` <a class="small" href="${esc(c.docs)}" target="_blank" rel="noopener">Setup docs ↗</a>` : ''}</div>
      <p class="pl-desc">${esc(c.description)}</p>
      ${c.command_preview ? `<div class="pl-kv"><span>${c.transport === 'http' ? 'Endpoint' : 'Runs'}</span><code class="pl-cmd">${esc(c.command_preview)}</code></div>` : ''}
      ${missing.length ? `<div class="pl-missing">Needs <b>${missing.map(esc).join(', ')}</b> on this computer.${c.install_hint?.windows ? `<br>${esc(c.install_hint.note)}<pre class="md-code"><code>${esc(c.install_hint.windows)}\n${esc(c.install_hint.check)}</code></pre>` : ''}</div>` : ''}
      ${!c.installed && !c.placeholder && !c.managed_in && secrets && !missing.length
        ? `<details class="pl-connect"><summary class="button primary small">Connect…</summary><div class="pl-secrets">${c.install_hint?.note ? `<small class="muted">${esc(c.install_hint.note)}</small>` : ''}${secrets}<small class="muted">Stored encrypted; never shown again.${c.secrets_any ? ' Fill one of the option sets.' : ''}</small></div>
           <div class="pl-actions">${action}<span class="form-message" data-pl-msg="${esc(c.id)}"></span></div></details>`
        : `<div class="pl-actions">${action}<span class="form-message" data-pl-msg="${esc(c.id)}"></span></div>`}
    </article>`;
  }
  // The keys the owner made at a maker. Deleting one makes Connect ask for a new one.
  const keyOf = c => (state.keys || []).find(k => k.page && k.page === c.key_page);
  const keyButton = k => k ? `<button class="small-button danger" type="button" data-key-delete="${esc(k.issuer)}">Delete saved key</button>` : '';
  const keyList = () => (state.keys || []).length ? `<section class="card"><strong>Saved sign-in keys</strong>
      <p class="muted small">Delete a key to sign in with a new one. Accounts that are already connected stay connected.</p>
      ${state.keys.map(k => `<div class="pl-actions"><span>${esc(k.maker)} · <code>${esc(k.key)}</code> · ${k.accounts} connected ${k.accounts === 1 ? 'account' : 'accounts'}</span>${keyButton(k)}</div>`).join('')}</section>` : '';
  // One click: the app's own sign-in page opens, the person allows access there, and the app is connected.
  function signinCard(c, badge, secrets) {
    return `<article class="card pl-card" data-catalog="${esc(c.id)}" style="--brand:${brand(c)}">
      <div class="pl-card-head"><div class="pl-title">${appLogo(c)}<div><strong>${esc(c.title)}</strong><small>${esc(c.publisher || '')}</small></div></div>${chip('ready')}</div>
      <div>${badge}</div><p class="pl-desc">${esc(c.description)}</p>
      <div class="pl-actions"><button class="button primary small" type="button" data-signin="${esc(c.id)}">Connect</button>${keyButton(keyOf(c))}<span class="form-message" data-signin-msg="${esc(c.id)}" role="status"></span></div>
      ${secrets ? `<details class="pl-log"><summary>Use a token instead</summary><div class="pl-secrets">${secrets}</div><div class="pl-actions"><button class="small-button" data-pl-install="${esc(c.id)}">Connect with token</button><span class="form-message" data-pl-msg="${esc(c.id)}"></span></div></details>` : ''}
    </article>`;
  }
  async function signIn(ask, say) {
    const page = window.open('', '_blank', 'popup,width=560,height=760');        // opened by the click itself, or the browser blocks it
    if (page) page.document.title = 'Opening the sign-in page…';
    say('Opening the sign-in page…');
    let begun;
    try { begun = await api('/api/v1/signin/start', { method: 'POST', body: JSON.stringify(ask) }); } catch (error) { page?.close(); say(error.message, 'error'); return; }
    if (begun.needs_key) { page?.close(); say(''); askForKey(begun.needs_key, { ...ask, new_key: false }, say); return; }
    if (page) { page.opener = null; page.location.href = begun.open; say('Sign in and allow access in the window that opened.', '', '', begun.own_key); }
    else say('Your browser blocked the window.', '', begun.open, begun.own_key);       // a link the person clicks is never blocked
    for (let i = 0, shut = 0; i < 450; i++) {
      await new Promise(r => setTimeout(r, 2000));
      const how = await api(`/api/v1/signin/ended?state=${encodeURIComponent(begun.state)}`).catch(() => ({ status: 'waiting' }));
      if (how.status === 'connected') { say(`${how.name} is connected.`, 'good'); await refresh(); await window.AgentoodleIntegrations?.refresh(); return; }
      if (how.status === 'failed') { say(how.why, 'error'); return; }
      if (how.status === 'unknown') { say('This sign-in is no longer open. Click Connect again.', 'error'); return; }
      if (page?.closed && ++shut === 5) say('The window was closed. If you did not finish, click Connect again.', '', '', begun.own_key);
    }
  }
  function askForKey(need, ask, say) {
    const box = document.createElement('dialog');
    box.className = 'modal';
    const steps = need.steps || [`Make a key for a program ("OAuth client") at ${need.maker}, with the callback address below.`, 'Paste its client ID and client secret here.'];
    box.innerHTML = `<form method="dialog" class="modal-card"><div class="modal-heading"><div><p class="eyebrow">Once for ${esc(need.maker)}</p><h2>${esc(need.title)} needs your own key first</h2></div>
        <button type="button" class="icon-button" aria-label="Close" data-shut>×</button></div>
      <p>This maker does not let a program introduce itself. You make the key once; after that every app from there is one click.</p>
      <ol class="int-steps">${steps.map(t => `<li>${esc(t)}</li>`).join('')}</ol>
      ${need.open ? `<p><a class="button secondary small" href="${esc(need.open)}" target="_blank" rel="noopener noreferrer">Open the page ↗</a></p>` : ''}
      <p class="muted small">Callback address, if it is asked for: <code>${esc(need.redirect)}</code></p>
      <label class="field">Key file (.json)<input type="file" accept=".json,application/json" data-key-file></label>
      <div class="form-grid"><label class="field">or client ID<input data-key-id autocomplete="off"></label><label class="field">and client secret<input type="password" data-key-secret autocomplete="off"></label></div>
      <p class="muted small">Stored encrypted on this computer.</p>
      <div class="modal-actions"><p class="form-message" data-key-msg role="status"></p><button type="button" class="button primary" data-key-save>Save key</button></div></form>`;
    document.body.appendChild(box);
    box.addEventListener('close', () => box.remove());
    box.querySelector('[data-shut]').addEventListener('click', () => box.close());
    const save = box.querySelector('[data-key-save]'), msg = box.querySelector('[data-key-msg]');
    save.addEventListener('click', async () => {
      if (save.dataset.ready) { box.close(); signIn(ask, say); return; }
      const file = box.querySelector('[data-key-file]').files[0];
      try {
        await api('/api/v1/signin/key', { method: 'POST', body: JSON.stringify({ issuer: need.issuer, page: need.open || '', file: file ? await file.text() : '',
          client_id: box.querySelector('[data-key-id]').value, client_secret: box.querySelector('[data-key-secret]').value }) });
        state.keys = (await api('/api/v1/signin/keys')).keys; save.dataset.ready = '1'; save.textContent = 'Sign in now'; msg.className = 'form-message good'; msg.textContent = 'Key saved.';
      } catch (error) { msg.className = 'form-message error'; msg.textContent = error.message; }
    });
    box.showModal();
  }
  function bindSignIn(root) {
    const sayIn = (el, ask) => (text, kind = '', link = '', ownKey = '') => {
      if (!el) return;
      el.textContent = text; el.className = `form-message ${kind}`;
      if (link) el.insertAdjacentHTML('beforeend', ` <a href="${esc(link)}" target="_blank" rel="noopener noreferrer">Open the sign-in page ↗</a>`);
      if (!ownKey) return;
      el.insertAdjacentHTML('beforeend', `<br><span class="muted small">${esc(ownKey)}</span> <button type="button" class="small-button" data-new-key>Use another key</button>`);
      el.querySelector('[data-new-key]').addEventListener('click', async () => {
        try { askForKey((await api('/api/v1/signin/start', { method: 'POST', body: JSON.stringify({ ...ask, new_key: true }) })).needs_key, ask, sayIn(el, ask)); }
        catch (error) { sayIn(el, ask)(error.message, 'error'); }
      });
    };
    root.querySelectorAll('[data-signin]').forEach(b => b.addEventListener('click', () =>
      signIn({ catalog_id: b.dataset.signin }, sayIn(b.parentElement.querySelector('[data-signin-msg]'), { catalog_id: b.dataset.signin }))));
    root.querySelectorAll('[data-key-delete]').forEach(b => b.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm(`Delete the saved key for ${new URL(b.dataset.keyDelete).hostname}? Connect will ask for a new one. Accounts already connected stay connected.`, { title: 'Delete saved key', confirmLabel: 'Delete', danger: true })) return;
      b.disabled = true;
      try { state.keys = (await api(`/api/v1/signin/key?issuer=${encodeURIComponent(b.dataset.keyDelete)}`, { method: 'DELETE' })).keys; render(); }
      catch (error) { alert(error.message); b.disabled = false; }
    }));
    root.querySelectorAll('[data-signin-again]').forEach(b => b.addEventListener('click', () =>
      signIn({ connection: b.dataset.signinAgain }, sayIn(b.parentElement.querySelector('[data-signin-msg]'), { connection: b.dataset.signinAgain }))));
  }

  function discoverHtml() {
    const groups = {};
    state.catalog.forEach(c => { const k = CAT_ORDER.includes(c.category) ? c.category : 'Agent tools (MCP)'; (groups[k] = groups[k] || []).push(c); });
    const order = [...CAT_ORDER, 'Agent tools (MCP)'].filter(k => groups[k]);
    const cards = order.map(k => `<h3 class="pl-group">${esc(k)} <small class="muted">${groups[k].length}</small></h3><div class="pl-grid">${groups[k].map(catalogCard).join('')}</div>`).join('');
    return `${onlineSearchHtml('mcp')}<p class="muted">Every app connects the official way: the vendor's own MCP server when one exists, otherwise an Agentoodle adapter over the vendor's official API. Installed apps become tools you grant to agents (deny by default).</p>${cards}
      <article class="card pl-custom">
        <header class="card-head"><div><h3>Add a custom MCP server</h3><p>Any MCP server — a local command (stdio) or a remote URL. It runs with your user's rights, so only add servers you trust.</p></div></header>
        <div class="form-grid">
          <label class="field">Name (tool prefix)<input id="plcName" placeholder="weather"></label>
          <label class="field">Title<input id="plcTitle" placeholder="Weather service"></label>
          <label class="field">Transport<select id="plcTransport"><option value="stdio">stdio (local command)</option><option value="http">HTTP (streamable)</option></select></label>
          <label class="field">Command or URL<input id="plcCommand" placeholder="uvx  or  https://example.com/mcp"></label>
        </div>
        <label class="field">Arguments (one per line)<textarea id="plcArgs" rows="2" placeholder="mcp-server-weather"></textarea></label>
        <label class="field">Secret environment (KEY=value per line, stored encrypted)<textarea id="plcEnv" rows="2" placeholder="API_KEY=..."></textarea></label>
        <div class="row-end"><p id="plcMsg" class="form-message"></p><button id="plcSignin" class="button secondary" type="button">Sign in to this address</button><button id="plcInstall" class="button primary" type="button">Install custom server</button></div>
      </article>`;
  }

  // ---- online directories: MCP Registry + mcpservers.org list, and agentic-awesome-skills (only the search words go out)
  function onlineSearchHtml(kind) {
    const label = kind === 'mcp' ? 'Search public MCP servers (official MCP Registry + mcpservers.org list)' : 'Search the agentic-awesome-skills directory';
    return `<article class="card pl-online"><header class="card-head"><div><h3>${label}</h3><p class="muted">Only your search words are sent. Nothing installs until you choose it.</p></div></header>
      <form class="row-end" data-online-form="${kind}"><input class="field-input" data-online-q="${kind}" placeholder="${kind === 'mcp' ? 'e.g. pdf, postgres, jira, weather' : 'e.g. pdf report, code review, seo'}" style="flex:1">
      <button class="button primary" type="submit">Search</button></form><div data-online-results="${kind}"></div></article>`;
  }
  async function onlineSearch(kind, q, box) {
    box.innerHTML = '<div class="job-loading">Searching…</div>';
    try {
      const data = await api(kind === 'mcp' ? `/api/v1/plugins/discover?q=${encodeURIComponent(q)}` : `/api/v1/skills/discover?q=${encodeURIComponent(q)}`);
      const items = data.results || [];
      if (!items.length) { box.innerHTML = `<p class="empty-note">Nothing found${data.error ? ': ' + esc(data.error) : ''}.</p>`; return; }
      box.innerHTML = `<div class="pl-grid">${items.map((r, i) => kind === 'mcp' ? `
        <article class="card pl-card"><div class="pl-card-head"><div><strong>${esc(r.name)}</strong><small>${esc(r.source)}${r.version ? ' · v' + esc(r.version) : ''}</small></div></div>
          <p class="pl-desc">${esc(r.description || '')}</p>
          <div class="pl-kv"><span>Runs</span><div>${esc(r.install.runs)}</div></div>
          ${r.install.needs.length ? `<div class="pl-kv"><span>Needs</span><div>${r.install.needs.map(n => `<code>${esc(n.name)}</code>${n.secret ? ' (secret)' : ''}`).join(' ')}</div></div>` : ''}
          <div class="pl-actions">${r.url ? `<a class="small-button" href="${esc(r.url)}" target="_blank" rel="noopener">Project page</a>` : ''}
          ${r.install.transport ? `<button class="small-button" data-online-use="${i}">Fill install form</button>` : ''}</div></article>` : `
        <article class="card pl-card"><div class="pl-card-head"><div><strong>${esc(r.name)}</strong><small>${esc(data.source || '')}</small></div></div>
          <p class="pl-desc">${esc(r.description || '')}</p>
          <div class="pl-actions"><button class="small-button" data-online-import="${esc(r.path)}">Import skill</button><span class="form-message"></span></div></article>`).join('')}</div>`;
      box.querySelectorAll('[data-online-use]').forEach(b => b.addEventListener('click', () => {
        const r = items[Number(b.dataset.onlineUse)], ins = r.install;
        byId('plcName').value = String(r.name).toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 40) || 'server';
        byId('plcTitle').value = r.name;
        byId('plcTransport').value = ins.transport === 'http' ? 'http' : 'stdio';
        byId('plcCommand').value = ins.transport === 'http' ? ins.url : ins.command;
        byId('plcArgs').value = (ins.args || []).join('\n');
        byId('plcEnv').value = ins.needs.map(n => `${n.name}=`).join('\n');
        byId('plcName').scrollIntoView({ behavior: 'smooth', block: 'center' });
        byId('plcMsg').textContent = 'Check the details, enter any secrets, then click Install custom server.';
      }));
      box.querySelectorAll('[data-online-import]').forEach(b => b.addEventListener('click', async () => {
        b.disabled = true;
        try { await api('/api/v1/skills/discover/import', { method: 'POST', body: JSON.stringify({ path: b.dataset.onlineImport }) }); b.nextElementSibling.textContent = 'Imported'; refresh(); }
        catch (error) { b.nextElementSibling.textContent = error.message; b.disabled = false; }
      }));
    } catch (error) { box.innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }
  document.addEventListener('submit', event => {
    const form = event.target.closest?.('[data-online-form]');
    if (!form) return;
    event.preventDefault();
    const kind = form.dataset.onlineForm, q = form.querySelector('[data-online-q]').value.trim();
    if (q) onlineSearch(kind, q, form.parentElement.querySelector(`[data-online-results="${kind}"]`));
  });

  function skillsHtml() {
    const cards = state.skills.map(s => `
      <article class="card pl-card">
        <div class="pl-card-head"><div><strong>${esc(s.title)}</strong><small><code>${esc(s.name)}</code> · ${esc(s.source)}</small></div></div>
        <p class="pl-desc">${esc(s.description || '')}</p>
        <details class="ins-details"><summary>Instructions</summary><pre class="md-code"><code>${esc(s.instructions)}</code></pre></details>
        ${s.recommended_tools.length ? `<div class="pl-kv"><span>Works best with</span><div class="pl-tools">${s.recommended_tools.map(t => `<code>${esc(t.split('__').pop())}</code>`).join(' ')}</div></div>` : ''}
        <div class="pl-kv"><span>Agents with this skill</span><div>${agentPills(s.agents)}</div></div>
        <div class="pl-actions"><button class="small-button" data-sk-access="${esc(s.id)}">Manage agent access</button>${s.source !== 'builtin' ? `<button class="small-button danger" data-sk-delete="${esc(s.id)}">Delete</button>` : ''}</div>
      </article>`).join('');
    const known = state.known.length ? `<article class="card pl-known"><header class="card-head"><div><h3>Known by heart</h3><p>First steps it has worked out itself and now does at once, before it thinks. Forget one that is not right.</p></div></header>
      <table class="pl-folders"><tbody>${state.known.map(k => `<tr><td>${esc(k.words)}</td><td><small>${k.steps.map(s => `<code>${esc(s.name)} ${esc(Object.values(s.arguments || {}).filter(v => typeof v === 'string').join(' · '))}</code>`).join(' ')}</small></td>
        <td class="muted small">used ${k.used}×</td><td><button class="small-button" data-known-forget="${esc(k.id)}">Forget</button></td></tr>`).join('')}</tbody></table></article>` : '';
    return `${onlineSearchHtml('skills')}${known}<p class="pl-intro">A skill is a reusable instruction pack. Granting it to an agent adds its instructions to that agent's system prompt on every run. Skills never grant tool access on their own.</p>
      <div class="pl-grid">${cards}</div>
      <div class="grid-2 align-start">
        <article class="card"><header class="card-head"><div><h3>Create a skill</h3><p>Write the instructions an agent should follow</p></div></header>
          <label class="field">Name<input id="skName" placeholder="invoice-checker"></label>
          <label class="field">Short description<input id="skDesc" placeholder="Checks invoices for missing fields"></label>
          <label class="field">Instructions<textarea id="skInstr" rows="6" placeholder="1. Open the invoice…"></textarea></label>
          <div class="row-end"><p id="skMsg" class="form-message"></p><button id="skCreate" class="button primary" type="button">Create skill</button></div></article>
        <article class="card"><header class="card-head"><div><h3>Import a SKILL.md</h3><p>Paste a skill file (front matter with name/description, then instructions) or pick one from disk</p></div></header>
          <input id="skFile" type="file" accept=".md,.txt,text/markdown">
          <textarea id="skImport" rows="8" placeholder="---\nname: my-skill\ndescription: What it does\n---\n# Instructions…"></textarea>
          <div class="row-end"><p id="skImpMsg" class="form-message"></p><button id="skImportBtn" class="button secondary" type="button">Import skill</button></div></article>
      </div>`;
  }

  function toolsHtml() {
    const by = Object.fromEntries(state.tools.map(t => [t.name, t]));
    const from = name => {
      const server = /^(mcp|int)__/.test(name) ? name.split('__')[1] : '';
      const p = state.plugins.find(x => x.name === server);
      return name.startsWith('custom__') ? 'Written by your agents, approved by you' : !server ? 'Agentoodle' : p && p.source !== 'env' ? `${p.title} (connected by you)` : `${(BUILTIN[server] || [server])[0]}`;
    };
    const actions = names => {
      const groups = {};
      names.forEach(n => { (groups[from(n)] = groups[from(n)] || []).push(n); });
      return Object.entries(groups).map(([who, list]) => `<p class="muted small">${esc(who)} · ${list.length} ${list.length === 1 ? 'action' : 'actions'}</p>
        <div class="pl-toollist">${list.map(n => `<div class="pl-tool"><code>${esc(n.split('__').pop())}</code><small>${esc((by[n] || {}).description || '')}</small></div>`).join('')}</div>`).join('');
    };
    return `<p class="pl-intro">An agent sees these ${state.hand.length} tools. What your apps can do stands inside them as actions: ${state.tools.length} in all. When many apps are connected, the agent sees their names and searches for the action it needs, so more apps do not slow it down.</p>
      ${state.hand.map(t => `<article class="card"><header class="card-head"><div><h3>${esc(t.name.replace(/_/g, ' '))}</h3><p>${esc(t.about)}</p></div>${t.searched ? '<span class="pill">searched when needed</span>' : ''}</header>
        ${t.actions.length ? `<details class="ins-details"><summary>${t.actions.length} ${t.actions.length === 1 ? 'action' : 'actions'}</summary>${actions(t.actions)}</details>` : ''}</article>`).join('')}`;
  }

  // ------------------------------------------------------------ custom tools (agent-proposed or user-written code)
  const SAMPLE_CODE = 'def run(text: str = ""):\n    # Count words and characters in a text.\n    return {"words": len(text.split()), "characters": len(text)}\n';
  const ctStatusClass = s => ({ active: 'completed', pending_review: 'awaiting_approval', rejected: 'failed', disabled: 'paused' })[s] || 'queued';
  function customHtml() {
    const cards = state.custom.map(t => `
      <article class="card pl-card" data-ct="${esc(t.id)}">
        <div class="pl-card-head"><div><strong><code>${esc(t.name)}</code></strong><small>v${t.version} · by ${esc(t.created_by)}${t.created_by_agent_id ? ' (agent)' : ''} · ${formatDate(t.created_at)}${t.reviewed_by ? ` · reviewed by ${esc(t.reviewed_by)}` : ''}</small></div><span class="status-chip s-${ctStatusClass(t.status)}">${esc(t.status.replace('_', ' '))}</span></div>
        <p class="pl-desc">${esc(t.description)}</p>
        ${t.risk_notes.length ? `<div class="ct-risk">⚠ Code ${esc(t.risk_notes.join(', '))}</div>` : '<div class="ct-safe">No risky operations detected (still review the code)</div>'}
        <details class="ct-code"><summary>Code &amp; parameters</summary><pre>${esc(t.code)}</pre><pre>${esc(JSON.stringify(t.parameters, null, 2))}</pre></details>
        <div class="pl-kv"><span>Agents with access</span><div>${agentPills(t.agents)}</div></div>
        <div class="ct-test"><input data-ct-args placeholder='Test arguments as JSON, e.g. {"text": "hello world"}'><button class="small-button" data-ct-run="${esc(t.id)}">Test run</button></div>
        <pre class="ct-out" data-ct-out hidden></pre>
        <div class="pl-actions">
          ${t.status === 'active' ? `<button class="small-button" data-ct-access="${esc(t.id)}">Manage agent access</button><button class="small-button" data-ct-status="${esc(t.id)}" data-to="disabled">Disable</button>` : ''}
          ${t.status === 'disabled' ? `<button class="small-button success" data-ct-status="${esc(t.id)}" data-to="active">Enable</button>` : ''}
          ${t.status === 'pending_review' ? '<a class="small-button" href="#/approvals">Review in Approvals</a>' : ''}
          <button class="small-button danger" data-ct-delete="${esc(t.id)}">Delete</button>
        </div>
      </article>`).join('');
    return `
      <p class="muted">Agents can propose new tools with <code>tool_create</code> when no existing tool fits. The code waits in Approvals until you approve it; then it runs in the isolated Python sandbox (no secrets, workspace folder only, time-limited) as <code>custom__name</code>.</p>
      <div class="pl-grid">${cards || '<div class="lineage-empty"><strong>No custom tools yet</strong><p>Write one below, or let an agent propose one during a job.</p></div>'}</div>
      <article class="card"><header class="card-head"><div><h3>Write a tool</h3><p>Python with a <code>run(**arguments)</code> function that returns JSON data. Active immediately; you choose which agents get it.</p></div></header>
        <div class="grid-2 align-start">
          <div><label class="field">Name<input id="ctName" placeholder="word_count"></label>
          <label class="field">Description<input id="ctDesc" placeholder="Counts words and characters in a text"></label>
          <label class="field">Parameters (JSON schema)<textarea id="ctParams" rows="5">{"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}</textarea></label></div>
          <label class="field">Code<textarea id="ctCode" rows="11" class="mono">${esc(SAMPLE_CODE)}</textarea></label>
        </div>
        <div class="row-end"><p id="ctMsg" class="form-message"></p><button id="ctCreate" class="button primary" type="button">Add tool</button></div></article>`;
  }
  function bindCustom(root) {
    root.querySelectorAll('[data-ct-run]').forEach(b => b.addEventListener('click', async () => {
      const card = b.closest('[data-ct]'); const out = card.querySelector('[data-ct-out]');
      let args = {};
      try { args = JSON.parse(card.querySelector('[data-ct-args]').value || '{}'); } catch { out.hidden = false; out.textContent = 'Arguments must be JSON'; return; }
      b.disabled = true; out.hidden = false; out.textContent = 'Running in sandbox…';
      try { const r = await api(`/api/v1/custom-tools/${b.dataset.ctRun}/test`, { method: 'POST', body: JSON.stringify({ arguments: args }) }); out.textContent = JSON.stringify(r, null, 2); }
      catch (error) { out.textContent = error.message; } finally { b.disabled = false; }
    }));
    root.querySelectorAll('[data-ct-status]').forEach(b => b.addEventListener('click', () => act(b, () => api(`/api/v1/custom-tools/${b.dataset.ctStatus}/status`, { method: 'POST', body: JSON.stringify({ status: b.dataset.to }) }))));
    root.querySelectorAll('[data-ct-delete]').forEach(b => b.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm('Delete this tool? Agents that have it lose it.', { title: 'Delete tool', confirmLabel: 'Delete', danger: true })) return;
      act(b, () => api(`/api/v1/custom-tools/${b.dataset.ctDelete}`, { method: 'DELETE' }));
    }));
    root.querySelectorAll('[data-ct-access]').forEach(b => b.addEventListener('click', () => {
      const t = state.custom.find(x => x.id === b.dataset.ctAccess);
      openAccess({ kind: 'custom', key: t.id, title: t.name, current: t.agents.map(a => a.id), hint: 'Selected agents can call this tool (recorded as a permission grant you can revoke).' });
    }));
    byId('ctCreate')?.addEventListener('click', async () => {
      let parameters;
      try { parameters = JSON.parse(byId('ctParams').value); } catch { setMessage('ctMsg', 'Parameters must be valid JSON', 'error'); return; }
      try {
        await api('/api/v1/custom-tools', { method: 'POST', body: JSON.stringify({ name: byId('ctName').value.trim(), description: byId('ctDesc').value.trim(), parameters, code: byId('ctCode').value, actor: 'dashboard-user' }) });
        await refresh();
      } catch (error) { setMessage('ctMsg', error.message, 'error'); }
    });
  }

  // ------------------------------------------------------------ actions
  async function act(button, fn) {
    button.disabled = true;
    try { await fn(); await refresh(); } catch (error) { alert(error.message); } finally { button.disabled = false; }
  }

  // Before anything is fetched and started: who made it, what is known against it, what its code does. Goes on by itself when all is well; else the person reads why and decides.
  const WORDS = { fine: 'Looks fine', look_out: 'Think twice', dont: 'Better not' };
  const near = n => n == null ? '' : new Intl.NumberFormat(undefined, { notation: 'compact' }).format(n);
  function vetHtml(c, busy) {
    const f = c.facts || {}, p = f.project || {};
    const facts = [f.name && `${f.name} ${f.version || ''}`, f.publishers?.length && `by ${f.publishers.join(', ')}`, f['downloads last month'] != null && `${near(f['downloads last month'])} downloads last month`,
      p.stars != null && `${near(p.stars)} stars`, f['first published'] && `since ${new Date(f['first published']).toLocaleDateString([], { month: 'short', year: 'numeric' })}`, f.address].filter(Boolean);
    return `<div class="pl-vet ${esc(c.verdict || 'reading')}" role="status"><b>${busy ? 'Reading its code before it is installed…' : esc(WORDS[c.verdict] || '')}</b>${c.does ? `<p>${esc(c.does)}</p>` : ''}
      ${c.reasons?.length ? `<ul>${c.reasons.map(r => `<li>${esc(r)}</li>`).join('')}</ul>` : ''}${facts.length ? `<small>${esc(facts.join(' · '))}</small>` : ''}
      ${busy || c.verdict === 'fine' ? '' : '<div class="pl-actions"><button type="button" class="small-button" data-vet="no">Leave it</button><button type="button" class="small-button danger" data-vet="yes">Install it all the same</button></div>'}</div>`;
  }
  async function vet(what, after) {
    after.parentElement.querySelector('.pl-vet')?.remove();
    const box = document.createElement('div'); after.insertAdjacentElement('afterend', box);
    let c = {}; box.innerHTML = vetHtml(c, true);
    do {
      c = await api('/api/v1/plugins/check', { method: 'POST', body: JSON.stringify(what) });
      box.innerHTML = vetHtml(c, c.state === 'reading');
      if (c.state === 'reading') await new Promise(r => setTimeout(r, 1500));
    } while (c.state === 'reading' && box.isConnected);
    if (c.verdict === 'fine') return { go: true, despite: false };
    return new Promise(done => box.querySelectorAll('[data-vet]').forEach(b => b.addEventListener('click', () => { const go = b.dataset.vet === 'yes'; box.remove(); done({ go, despite: true }); })));
  }

  function bind(root) {
    bindSignIn(root);
    root.querySelectorAll('[data-open-agent]').forEach(a => a.addEventListener('click', ev => { ev.preventDefault(); window.openAgentTrace?.(a.dataset.openAgent); }));
    root.querySelectorAll('[data-pl-install]').forEach(b => b.addEventListener('click', async () => {
      const card = b.closest('[data-catalog]');
      const secrets = {};
      card.querySelectorAll('[data-secret]').forEach(i => { secrets[i.dataset.secret] = i.value; });
      const msg = card.querySelector('[data-pl-msg]');
      b.disabled = true; msg.textContent = ''; msg.className = 'form-message';
      try {
        const { go, despite } = await vet({ catalog_id: b.dataset.plInstall }, msg.parentElement);
        if (!go) { b.disabled = false; return; }
        msg.textContent = 'Installing and connecting… (first run may download the server)';
        const r = await api('/api/v1/plugins/install', { method: 'POST', body: JSON.stringify({ catalog_id: b.dataset.plInstall, secrets, despite }) });
        msg.textContent = r.status === 'online' ? `Online · ${r.tools.length} tools` : `Installed but ${r.status}: ${(r.error || '').slice(0, 160)}`;
        msg.className = `form-message ${r.status === 'online' ? 'good' : 'error'}`;
        await refresh();
      } catch (error) { msg.textContent = error.message; msg.className = 'form-message error'; b.disabled = false; }
    }));
    root.querySelectorAll('[data-pl-remove]').forEach(b => b.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm(`Uninstall ${b.dataset.plRemove}? Every agent loses access to its tools immediately.`, { title: 'Uninstall plugin', confirmLabel: 'Uninstall', danger: true })) return;
      act(b, () => api(`/api/v1/plugins/${b.dataset.plRemove}`, { method: 'DELETE' }));
    }));
    root.querySelectorAll('[data-pl-toggle]').forEach(input => input.addEventListener('change', async () => {
      const name = input.dataset.plToggle;
      if (!name || name.startsWith('__')) return;
      input.disabled = true;
      try {
        if (name === 'cua') {
          state.desktop = await api(`/api/v1/desktop/cua/${input.checked ? 'enable' : 'disable'}`, { method: 'POST' });
          if (state.desktop.installer.state === 'running') { render(); pollInstaller(); return; }
        } else {
          await api(`/api/v1/tools/servers/${name}/${input.checked ? 'resume' : 'stop'}`, { method: 'POST' });
        }
      } catch (error) { alert(error.message); }
      await refresh();
    }));
    const saveFiles = async patch => {
      try { state.files = await api('/api/v1/desktop/files', { method: 'PUT', body: JSON.stringify({ ...state.files, ...patch }) }); }
      catch (error) { alert(error.message); }
      render();
    };
    root.querySelector('[data-files-mode]')?.addEventListener('change', ev => saveFiles({ mode: ev.target.value }));
    root.querySelector('[data-files-write]')?.addEventListener('change', ev => saveFiles({ write: ev.target.checked }));
    root.querySelectorAll('[data-folder-enabled]').forEach(i => i.addEventListener('change', () => {
      const folders = state.files.folders.map((x, n) => n === +i.dataset.folderEnabled ? { ...x, enabled: i.checked } : x); saveFiles({ folders });
    }));
    root.querySelectorAll('[data-folder-write]').forEach(i => i.addEventListener('change', () => {
      const folders = state.files.folders.map((x, n) => n === +i.dataset.folderWrite ? { ...x, write: i.checked } : x); saveFiles({ folders });
    }));
    root.querySelectorAll('[data-folder-remove]').forEach(b => b.addEventListener('click', () => {
      saveFiles({ folders: state.files.folders.filter((_, n) => n !== +b.dataset.folderRemove) });
    }));
    root.querySelector('[data-folder-add]')?.addEventListener('click', () => {
      const path = root.querySelector('[data-folder-path]').value.trim();
      if (path) saveFiles({ folders: [...(state.files.folders || []), { path, write: false, enabled: true }] });
    });
    root.querySelector('[data-cua-perms]')?.addEventListener('click', ev => act(ev.target, async () => {
      const r = await api('/api/v1/desktop/cua/permissions', { method: 'POST' });
      alert(r.output || (r.ok ? 'Done' : 'Not granted yet'));
    }));
    root.querySelectorAll('[data-pl-stop]').forEach(b => b.addEventListener('click', () => act(b, () => api(`/api/v1/tools/servers/${b.dataset.plStop}/stop`, { method: 'POST' }))));
    root.querySelectorAll('[data-pl-resume]').forEach(b => b.addEventListener('click', () => act(b, () => api(`/api/v1/tools/servers/${b.dataset.plResume}/resume`, { method: 'POST' }))));
    root.querySelectorAll('[data-pl-access]').forEach(b => b.addEventListener('click', () => {
      const p = state.plugins.find(x => x.name === b.dataset.plAccess);
      openAccess({ kind: 'plugin', key: p.name, title: p.title, current: p.agents.map(a => a.id),
        hint: `Selected agents get all ${p.tools.length} tools of ${p.title} immediately (recorded as a permission grant you can revoke).` });
    }));
    root.querySelectorAll('[data-sk-access]').forEach(b => b.addEventListener('click', () => {
      const s = state.skills.find(x => x.id === b.dataset.skAccess);
      openAccess({ kind: 'skill', key: s.id, title: s.title, current: s.agents.map(a => a.id), hint: 'Selected agents get these instructions added to their system prompt.' });
    }));
    root.querySelectorAll('[data-known-forget]').forEach(b => b.addEventListener('click', () => act(b, () => api(`/api/v1/tools/known/${b.dataset.knownForget}`, { method: 'DELETE' }))));
    root.querySelectorAll('[data-sk-delete]').forEach(b => b.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm('Delete this skill? Agents that have it lose it.', { title: 'Delete skill', confirmLabel: 'Delete', danger: true })) return;
      act(b, () => api(`/api/v1/skills/${b.dataset.skDelete}`, { method: 'DELETE' }));
    }));
    byId('plcSignin')?.addEventListener('click', () => {
      if (!byId('plcCommand').value.trim().startsWith('http')) { setMessage('plcMsg', 'Enter the https address of the app under "Command or URL".', 'error'); return; }
      signIn({ url: byId('plcCommand').value.trim(), title: byId('plcTitle').value.trim() || byId('plcName').value.trim() }, (text, kind) => setMessage('plcMsg', text, kind));
    });
    byId('plcInstall')?.addEventListener('click', async () => {
      const transport = byId('plcTransport').value;
      const target = byId('plcCommand').value.trim();
      const env = Object.fromEntries(byId('plcEnv').value.split('\n').map(l => l.trim()).filter(l => l.includes('=')).map(l => [l.slice(0, l.indexOf('=')).trim(), l.slice(l.indexOf('=') + 1).trim()]));
      const body = { name: byId('plcName').value.trim(), title: byId('plcTitle').value.trim(), transport, secrets: env,
        ...(transport === 'stdio' ? { command: target, args: byId('plcArgs').value.split('\n').map(x => x.trim()).filter(Boolean) } : { url: target }) };
      setMessage('plcMsg', '');
      try {
        const { go, despite } = await vet({ transport, command: body.command, args: body.args, url: body.url }, byId('plcMsg').parentElement);
        if (!go) return;
        setMessage('plcMsg', 'Installing and connecting…');
        const r = await api('/api/v1/plugins/custom', { method: 'POST', body: JSON.stringify({ ...body, despite }) });
        setMessage('plcMsg', r.status === 'online' ? `Online · ${r.tools.length} tools` : `Installed but ${r.status}: ${(r.error || '').slice(0, 160)}`, r.status === 'online' ? 'good' : 'error');
        await refresh();
      } catch (error) { setMessage('plcMsg', error.message, 'error'); }
    });
    byId('skCreate')?.addEventListener('click', async () => {
      try {
        await api('/api/v1/skills', { method: 'POST', body: JSON.stringify({ name: byId('skName').value, title: byId('skName').value, description: byId('skDesc').value, instructions: byId('skInstr').value }) });
        await refresh();
      } catch (error) { setMessage('skMsg', error.message, 'error'); }
    });
    byId('skFile')?.addEventListener('change', async () => { const f = byId('skFile').files[0]; if (f) byId('skImport').value = await f.text(); });
    byId('skImportBtn')?.addEventListener('click', async () => {
      try { await api('/api/v1/skills/import', { method: 'POST', body: JSON.stringify({ markdown: byId('skImport').value }) }); await refresh(); }
      catch (error) { setMessage('skImpMsg', error.message, 'error'); }
    });
  }

  // ------------------------------------------------------------ access dialog
  function openAccess(info) {
    state.access = { ...info, selected: new Set(info.current) };
    byId('accessEyebrow').textContent = info.kind === 'plugin' ? 'Plugin access' : info.kind === 'custom' ? 'Custom tool access' : 'Skill access';
    byId('accessTitle').textContent = info.title;
    byId('accessHint').textContent = info.hint;
    byId('accessFilter').value = '';
    byId('accessMessage').textContent = '';
    renderAccess();
    byId('accessDialog').showModal();
  }
  function renderAccess() {
    const f = byId('accessFilter').value.toLowerCase();
    const a = state.access;
    byId('accessAgents').innerHTML = state.agents.filter(x => !f || `${x.name} ${x.role}`.toLowerCase().includes(f)).map(x => `
      <label class="access-row"><input type="checkbox" value="${esc(x.id)}" ${a.selected.has(x.id) ? 'checked' : ''}><span><strong>${esc(x.name)}</strong><small>${esc(x.role)} · ${esc(x.lifecycle || '')} · ${esc(x.status)}</small></span></label>`).join('') || '<p class="empty-note">No agents.</p>';
    byId('accessAgents').querySelectorAll('input').forEach(i => i.addEventListener('change', () => { if (i.checked) a.selected.add(i.value); else a.selected.delete(i.value); }));
  }
  byId('accessFilter').addEventListener('input', renderAccess);
  byId('closeAccessDialog').addEventListener('click', () => byId('accessDialog').close());
  byId('accessSave').addEventListener('click', async () => {
    const a = state.access;
    const add = [...a.selected].filter(id => !a.current.includes(id));
    const remove = a.current.filter(id => !a.selected.has(id));
    const base = a.kind === 'plugin' ? `/api/v1/plugins/${a.key}` : a.kind === 'custom' ? `/api/v1/custom-tools/${a.key}` : `/api/v1/skills/${a.key}`;
    try {
      if (add.length) await api(`${base}/grant`, { method: 'POST', body: JSON.stringify({ agent_ids: add }) });
      if (remove.length) await api(`${base}/revoke`, { method: 'POST', body: JSON.stringify({ agent_ids: remove }) });
      byId('accessDialog').close();
      await refresh();
    } catch (error) { setMessage('accessMessage', error.message, 'error'); }
  });

  document.querySelectorAll('[data-pl-tab]').forEach(b => b.addEventListener('click', () => { state.tab = b.dataset.plTab; render(); }));
  window.AgentoodlePlugins = { refresh, appLogo, signIn };
  if (!byId('toolsSection').hidden) refresh();
})();
