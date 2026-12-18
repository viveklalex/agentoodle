// ---------------------------------------------------------------------------
// Deliveries — what finished jobs produced (text, images, files, boards,
// charts), one place per job, with a follow-up chat to the Main Orchestrator.
// Depends on app.js (api, escapeHtml, formatDate, openAiBoard) and chat.js
// (renderMarkdown, AgentoodleChat.messageHtml) + viz.js (AgentoodleViz).
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(v);
  const md = t => (window.renderMarkdown ? window.renderMarkdown(t || '') : esc(t || '').replace(/\n/g, '<br>'));
  const state = { list: [], selected: null, detail: null, q: '', sending: false, pending: null };
  const statusClass = s => ({ completed: 'completed', completed_with_warnings: 'paused', failed: 'failed', cancelled: 'cancelled', stopped: 'cancelled' })[s] || 'queued';
  const fileUrl = p => `/api/v1/deliveries/files?path=${encodeURIComponent(p)}`;
  const kb = n => n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;

  async function refresh() {
    const root = byId('dlRoot');
    if (!root) return;
    if (!root.dataset.ready) shell(root);
    try {
      state.list = await api(`/api/v1/deliveries?q=${encodeURIComponent(state.q)}`);
      renderList();
      if (!state.selected && state.list.length) state.selected = state.list[0].id;
      if (state.selected) await loadDetail(state.selected);
      else byId('dlDetail').innerHTML = '<div class="lineage-empty"><strong>No deliveries yet</strong><p>When a job finishes, its output appears here.</p></div>';
    } catch (error) { byId('dlList').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }

  function shell(root) {
    root.dataset.ready = '1';
    root.innerHTML = `<div class="dl-layout">
      <aside class="card dl-side"><input id="dlSearch" class="dl-search" placeholder="Search deliveries…"><div id="dlList" class="dl-list"><p class="muted">Loading…</p></div></aside>
      <section id="dlDetail" class="dl-detail"></section></div>`;
    let t;
    byId('dlSearch').addEventListener('input', e => { clearTimeout(t); t = setTimeout(() => { state.q = e.target.value; refresh(); }, 250); });
  }

  function renderList() {
    byId('dlList').innerHTML = state.list.length ? state.list.map(d => `
      <button type="button" class="dl-item ${d.id === state.selected ? 'active' : ''}" data-dl="${esc(d.id)}">
        <div class="dl-item-top"><span class="status-chip s-${statusClass(d.status)}">${esc(d.status.replace(/_/g, ' '))}</span>
          <small class="muted">${esc(d.finished_at ? formatDate(d.finished_at) : '')}</small></div>
        <strong>${esc(d.title)}</strong>
        <small class="muted">${d.runs > 1 ? `⟳ ${d.runs} runs · ` : ''}${esc(d.trigger)} · ${d.agents} agent${d.agents === 1 ? '' : 's'}${d.has_followup ? ' · 💬' : ''}</small>
      </button>`).join('') : '<p class="muted">Nothing matches.</p>';
    byId('dlList').querySelectorAll('[data-dl]').forEach(b => b.addEventListener('click', async () => {
      state.selected = b.dataset.dl; renderList(); await loadDetail(state.selected);
    }));
  }

  async function loadDetail(id) {
    const box = byId('dlDetail');
    try { state.detail = await api(`/api/v1/deliveries/${id}`); } catch (error) { box.innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; return; }
    renderDetail();
  }

  function renderDetail() {
    const d = state.detail;
    const box = byId('dlDetail');
    const images = [...d.files.filter(f => f.image && !/^([A-Za-z]:|\/)/.test(f.path)).map(f => ({ src: fileUrl(f.path), name: f.name })), ...d.images.map(u => ({ src: u, name: u }))];
    const thread = [...d.followup, ...(state.pending ? [state.pending] : [])];
    box.innerHTML = `
      <article class="card dl-card">
        <header class="dl-head"><div><p class="eyebrow">Delivery · ${esc(d.trigger)}${d.runs > 1 ? ` · latest of ${d.runs} runs` : ''}</p><h2>${esc(d.title)}</h2>
          <small class="muted">Finished ${esc(d.finished_at ? formatDate(d.finished_at) : '—')} · ${d.agents} agent${d.agents === 1 ? '' : 's'}</small></div>
          <span class="status-chip s-${statusClass(d.status)}">${esc(d.status.replace(/_/g, ' '))}</span></header>
        ${d.error && !d.final_output ? `<div class="chat-error">${esc(d.error)}</div>` : ''}
        <div class="dl-output msg-text">${md(d.final_output || '_This job produced no final output._')}</div>
        ${images.length ? `<h4>Images</h4><div class="dl-images">${images.map(i => `<a href="${esc(i.src)}" target="_blank" rel="noopener"><img src="${esc(i.src)}" alt="${esc(i.name)}" loading="lazy"><span>${esc(i.name)}</span></a>`).join('')}</div>` : ''}
        ${d.files.length ? `<h4>Files</h4><div class="file-cards">${d.files.map(f => window.AgentoodleFiles ? window.AgentoodleFiles.fileCardHtml(f) : `<a href="${esc(fileUrl(f.path))}" target="_blank" rel="noopener">${esc(f.name)}</a>`).join('')}</div>` : ''}
        ${d.boards.length ? `<h4>AI Boards</h4><div class="dl-boards">${d.boards.map(b => `<button class="small-button" data-dl-board="${esc(b.id)}">▦ ${esc(b.name)}</button>`).join('')}</div>` : ''}
        ${d.evaluation ? `<details class="dl-more"><summary>Output evaluation: ${esc(d.evaluation.passed === false ? 'failed' : 'passed')}</summary><pre class="viz-pre">${esc(JSON.stringify(d.evaluation, null, 2))}</pre></details>` : ''}
        ${d.outputs.length ? `<details class="dl-more"><summary>What each agent delivered (${d.outputs.length})</summary>${d.outputs.map(o => `
          <div class="dl-agent"><strong>${esc(o.agent || 'Agent')}</strong> <small class="muted">${esc(o.role || '')}${o.tools.length ? ` · tools: ${esc([...new Set(o.tools)].join(', '))}` : ''}</small><div class="msg-text">${md(o.output.slice(0, 4000))}</div></div>`).join('')}</details>` : ''}
        ${d.history.length > 1 ? `<details class="dl-more"><summary>Run history (${d.history.length})</summary><ul class="dl-history">${d.history.map(h => `
          <li><button type="button" class="link-button" data-dl-run="${esc(h.id)}">${esc(h.finished_at ? formatDate(h.finished_at) : '')}</button> <span class="status-chip s-${statusClass(h.status)}">${esc(h.status)}</span> <span class="muted">${esc(h.preview)}</span></li>`).join('')}</ul></details>` : ''}
        <details class="dl-more"><summary>Original request</summary><p>${esc(d.prompt)}</p><a class="small" href="#/executions" data-dl-exec="${esc(d.id)}">Open in Executions →</a></details>
      </article>
      <article class="card dl-chat">
        <header><h3>Follow up on this delivery</h3><p class="muted small">Ask about the result, analyse it further, or ask for a new version. The Main Orchestrator sees this job's output and decides whether to answer, analyse or start a new job.</p></header>
        <div id="dlThread" class="dl-thread chat-thread">${thread.map(m => window.AgentoodleChat?.messageHtml ? window.AgentoodleChat.messageHtml(m) : `<p>${esc(m.content)}</p>`).join('') || '<p class="muted small">No follow-ups yet.</p>'}</div>
        <form id="dlForm" class="dl-form"><input id="dlInput" placeholder="e.g. Which of these jobs are remote? · Summarise in 3 bullets · Email this to me tomorrow" autocomplete="off" ${state.sending ? 'disabled' : ''}>
          <button class="button primary" ${state.sending ? 'disabled' : ''}>Send</button></form>
      </article>`;
    window.AgentoodleViz?.bind(box, () => null);
    box.querySelectorAll('[data-view-file]').forEach(c => c.addEventListener('click', () => window.AgentoodleFiles?.openFileViewer(c.dataset.viewFile)));
    box.querySelectorAll('[data-dl-board]').forEach(b => b.addEventListener('click', () => window.openAiBoard?.(b.dataset.dlBoard)));
    box.querySelectorAll('[data-open-board]').forEach(b => b.addEventListener('click', () => window.openAiBoard?.(b.dataset.openBoard)));
    box.querySelectorAll('[data-dl-run]').forEach(b => b.addEventListener('click', () => loadDetail(b.dataset.dlRun)));
    // Jobs started from a follow-up: show their live status here (the chat page's poller is not running on this page).
    box.querySelectorAll('[data-job-card]').forEach(async el => {
      const id = el.dataset.jobCard;
      try {
        const t = await api(`/api/v1/tasks/${id}`);
        const label = t.status === 'awaiting_approval' ? 'waiting for your approval (Approvals)' : t.status.replace(/_/g, ' ');
        el.innerHTML = `<div class="chat-card-head"><span class="chat-card-icon">⚙</span><div><strong>New job started</strong><small>${esc(label)}</small></div></div>
          <div class="chat-card-actions">${t.status === 'completed' ? `<button class="small-button" data-dl-open="${esc(id)}">Open its delivery</button>` : ''}<a class="small-button" href="#/executions">Follow in Executions</a></div>`;
        el.querySelector('[data-dl-open]')?.addEventListener('click', () => { state.selected = id; refresh(); });
      } catch { el.innerHTML = '<small class="muted">Job no longer exists.</small>'; }
    });
    const t = byId('dlThread'); t.scrollTop = t.scrollHeight;
    byId('dlForm').addEventListener('submit', async e => {
      e.preventDefault();
      const text = byId('dlInput').value.trim();
      if (!text || state.sending) return;
      state.sending = true;
      d.followup.push({ role: 'user', content: text, payload: {} });
      state.pending = { role: 'assistant', pending: true, content: '', payload: {} };
      renderDetail();
      try {
        const r = await api(`/api/v1/deliveries/${d.id}/followup`, { method: 'POST', body: JSON.stringify({ prompt: text }) });
        d.followup.push({ role: 'assistant', content: r.message || '', payload: r });
      } catch (error) {
        d.followup.push({ role: 'assistant', content: '', payload: { kind: 'error', message: error.message } });
      }
      state.sending = false; state.pending = null;
      renderDetail();
      byId('dlInput')?.focus();
    });
  }

  window.AgentoodleDeliveries = { refresh };
  window.addEventListener('hashchange', () => { if (location.hash.startsWith('#/deliveries')) refresh(); });
  if (location.hash.startsWith('#/deliveries')) refresh();
})();
