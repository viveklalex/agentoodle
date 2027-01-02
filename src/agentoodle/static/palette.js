// Global Command Palette (Ctrl+K / Cmd+K) — fast jump to any page, tab, action, agent, job, or source.
(() => {
  const esc = v => (typeof escapeHtml === 'function' ? escapeHtml(String(v ?? '')) : String(v ?? ''));
  const isMac = /Mac|iPhone|iPad/i.test(navigator.platform || '');

  const STATIC_ITEMS = [
    { kind: 'Page', title: 'Overview', hint: 'Dashboard KPIs & workspace pulse', go: '#/dashboard' },
    { kind: 'Page', title: 'Chat', hint: 'Talk directly to Agentoodle', go: '#/home' },
    { kind: 'Page', title: 'Rooms', hint: 'Where agents write to each other and decide', go: '#/rooms' },
    { kind: 'Page', title: 'Agents', hint: 'Persistent reusable agents', go: '#/agents' },
    { kind: 'Page', title: 'Lineage', hint: 'Agent graph, task flow & run history', go: '#/lineage' },
    { kind: 'Page', title: 'Jobs', hint: 'All running & finished jobs', go: '#/jobs' },
    { kind: 'Page', title: 'Calendar', hint: 'Meetings, jobs and reminders by day', go: '#/calendar' },
    { kind: 'Page', title: 'Scheduled', hint: 'Recurring cron jobs', go: '#/schedules' },
    { kind: 'Page', title: 'Autonomous', hint: 'Triage, token budget & standing rules', go: '#/activity' },
    { kind: 'Page', title: 'Knowledge · Sources', hint: 'Files, folders & indexed docs', go: '#/knowledge' },
    { kind: 'Page', title: 'Knowledge · Memory', hint: 'Structured EvoMind memory', go: '#/memory' },
    { kind: 'Page', title: 'AI Boards', hint: 'Visual boards & live widgets', go: '#/boards' },
    { kind: 'Page', title: 'Plugins & tools', hint: 'Connected apps & MCP servers', go: '#/tools' },
    { kind: 'Page', title: 'Models', hint: 'Model registry & routing', go: '#/models' },
    { kind: 'Page', title: 'Versions', hint: 'Platform & model versions', go: '#/versions' },
    { kind: 'Page', title: 'Together · Messages', hint: 'Threaded alerts, questions & drafts', go: '#/together?tab=messages' },
    { kind: 'Page', title: 'Together · Briefings', hint: 'Morning/evening briefings & schedule', go: '#/together?tab=briefings' },
    { kind: 'Page', title: 'Together · Diary & Presence', hint: 'Shared diary & activity rhythm', go: '#/together?tab=diary' },
    { kind: 'Page', title: 'Observability · Watch', hint: 'Sensors, kill switch & Privacy Vault', go: '#/overseer' },
    { kind: 'Page', title: 'Observability · Live events', hint: 'Real-time event streams', go: '#/overseer-live' },
    { kind: 'Page', title: 'Observability · Metrics', hint: 'CPU, memory, disk & tracing', go: '#/overview' },
    { kind: 'Page', title: 'Profile', hint: 'Identity, learned notes & prompt preview', go: '#/profile' },
    { kind: 'Page', title: 'Access', hint: 'Approvals & permissions gate', go: '#/approvals' },
    { kind: 'Action', title: 'New chat', hint: 'Start a fresh conversation', run: () => { location.hash = '#/home'; setTimeout(() => document.getElementById('newChatBtn')?.click(), 60); } },
    { kind: 'Action', title: 'New job', hint: 'Open the New job composer', run: () => document.getElementById('newWorkflowBtn')?.click() },
    { kind: 'Action', title: 'Mark all Together messages read', hint: 'Clear unread inbox counter', run: async () => {
      await api('/api/v1/overseer/chat/mark-all-read', { method: 'POST', body: '{}' });
      window.AgentoodleTogether?.updateBadge?.();
      if (location.hash.startsWith('#/together')) window.AgentoodleTogether?.refresh?.();
    } },
    { kind: 'Action', title: 'Make a briefing now', hint: 'Generate an ad-hoc briefing in Together', run: async () => {
      location.hash = '#/together?tab=briefings';
      await api('/api/v1/overseer/briefings', { method: 'POST' });
      window.AgentoodleTogether?.refresh?.();
    } },
  ];

  // Topbar trigger button
  const trigger = document.createElement('button');
  trigger.type = 'button';
  trigger.className = 'cmdk-trigger';
  trigger.title = `Quick jump (${isMac ? 'Cmd' : 'Ctrl'}+K)`;
  trigger.innerHTML = `<span>Search…</span><kbd>${isMac ? '⌘' : 'Ctrl'} K</kbd>`;
  document.querySelector('.topbar-actions')?.prepend(trigger);

  // Modal dialog
  const overlay = document.createElement('div');
  overlay.className = 'cmdk-overlay';
  overlay.hidden = true;
  overlay.innerHTML = `<div class="cmdk-box" role="dialog" aria-modal="true" aria-label="Command palette">
    <input type="search" class="cmdk-input" placeholder="Jump to a page, agent, job, or action…" autocomplete="off">
    <ul class="cmdk-list" role="listbox"></ul>
    <div class="cmdk-foot muted small"><span>↑↓ navigate</span><span>↵ open</span><span>esc close</span></div>
  </div>`;
  document.body.appendChild(overlay);

  const input = overlay.querySelector('.cmdk-input');
  const listEl = overlay.querySelector('.cmdk-list');

  let dynamicItems = [];
  let lastFetch = 0;
  let visible = [];
  let selected = 0;

  async function loadDynamic() {
    if (Date.now() - lastFetch < 30000) return;
    lastFetch = Date.now();
    const out = [];
    const safeGet = p => api(p).catch(() => null);
    const [agents, jobs, sources, chats, threads] = await Promise.all([
      safeGet('/api/v1/agents'),
      safeGet('/api/v1/tasks?limit=15'),
      safeGet('/api/v1/knowledge/sources'),
      safeGet('/api/v1/chat/sessions'),
      safeGet('/api/v1/overseer/chat/threads'),
    ]);
    for (const a of (Array.isArray(agents) ? agents : agents?.items || []).slice(0, 20)) {
      if (a?.name) out.push({ kind: 'Agent', title: a.name, hint: (a.role || a.status || 'agent').slice(0, 70), go: '#/agents' });
    }
    for (const j of (Array.isArray(jobs) ? jobs : jobs?.tasks || jobs?.items || []).slice(0, 12)) {
      const prompt = String(j?.prompt || j?.title || '').trim();
      if (prompt) out.push({ kind: 'Job', title: prompt.slice(0, 72), hint: j.status || 'job', go: `#/jobs?open=run:${j.id}` });
    }
    for (const s of (Array.isArray(sources) ? sources : sources?.sources || []).slice(0, 15)) {
      if (s?.name) out.push({ kind: 'Source', title: s.name, hint: s.kind || 'knowledge', go: '#/knowledge' });
    }
    for (const c of (Array.isArray(chats) ? chats : chats?.sessions || chats?.items || []).slice(0, 15)) {
      const title = String(c?.title || '').trim();
      if (title) out.push({ kind: 'Chat', title: title.slice(0, 72), hint: 'conversation', go: '#/home' });
    }
    for (const t of (Array.isArray(threads) ? threads : []).slice(0, 15)) {
      const label = t?.title || t?.thread;
      if (label) {
        const badge = t.unread_recent ? `${t.unread_recent} recent unread` : (t.unread ? `${t.unread} unread` : `${t.messages || 0} messages`);
        out.push({ kind: 'Together', title: String(label).slice(0, 72), hint: badge, go: '#/together?tab=messages' });
      }
    }
    dynamicItems = out;
    if (!overlay.hidden) render();
  }

  function render() {
    const q = input.value.trim().toLowerCase();
    const pool = [...STATIC_ITEMS, ...dynamicItems];
    visible = (q ? pool.filter(it => `${it.kind} ${it.title} ${it.hint || ''}`.toLowerCase().includes(q)) : STATIC_ITEMS.slice(0, 14)).slice(0, 18);
    selected = Math.min(selected, Math.max(0, visible.length - 1));
    listEl.innerHTML = visible.length
      ? visible.map((it, i) => `<li role="option" aria-selected="${i === selected}" class="${i === selected ? 'active' : ''}" data-i="${i}">
          <span class="cmdk-kind">${esc(it.kind)}</span>
          <span class="cmdk-main"><strong>${esc(it.title)}</strong>${it.hint ? `<small>${esc(it.hint)}</small>` : ''}</span>
        </li>`).join('')
      : '<li class="cmdk-empty muted">No matches.</li>';
  }

  function open() {
    overlay.hidden = false;
    input.value = '';
    selected = 0;
    render();
    input.focus();
    loadDynamic();
  }

  function close() {
    overlay.hidden = true;
  }

  function run(item) {
    if (!item) return;
    close();
    if (item.run) {
      Promise.resolve(item.run()).catch(e => console.warn('palette action failed:', e));
    } else if (item.go) {
      location.hash = item.go;
    }
  }

  trigger.addEventListener('click', open);
  overlay.addEventListener('click', e => {
    if (e.target === overlay) close();
    const li = e.target.closest('li[data-i]');
    if (li) run(visible[Number(li.dataset.i)]);
  });
  input.addEventListener('input', () => { selected = 0; render(); });
  input.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); selected = Math.min(visible.length - 1, selected + 1); render(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); selected = Math.max(0, selected - 1); render(); }
    else if (e.key === 'Enter') { e.preventDefault(); run(visible[selected]); }
    else if (e.key === 'Escape') { e.preventDefault(); close(); }
  });
  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && !e.altKey && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      if (overlay.hidden) open(); else close();
    } else if (e.key === 'Escape' && !overlay.hidden) {
      close();
    }
  });
})();
