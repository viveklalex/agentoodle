// ---------------------------------------------------------------------------
// What a finished job produced (text, images, files, boards, charts) and the talk about it, for the side panel of a job (executions.js).
// Depends on app.js (api, escapeHtml, openAiBoard) and chat.js (renderMarkdown, AgentoodleChat.messageHtml) + viz.js (AgentoodleViz).
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(named(v));
  const md = t => (window.renderMarkdown ? window.renderMarkdown(t || '') : esc(t || '').replace(/\n/g, '<br>'));
  const state = { detail: null, box: null, sending: false, pending: null };
  const fileUrl = p => `/api/v1/deliveries/files?path=${encodeURIComponent(p)}`;

  async function show(id, box) {
    if (state.detail?.id !== id) Object.assign(state, { detail: null, pending: null, sending: false });
    state.box = box;
    if (state.detail) renderDetail();
    try {
      const got = await api(`/api/v1/deliveries/${id}`);
      if (state.box !== box || state.sending) return;
      state.detail = got;
      renderDetail();
    } catch (error) { if (state.box === box) box.innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }

  function renderDetail() {
    const d = state.detail;
    const box = state.box;
    const images = [...d.files.filter(f => f.image && !/^([A-Za-z]:|\/)/.test(f.path)).map(f => ({ src: fileUrl(f.path), name: f.name })), ...d.images.map(u => ({ src: u, name: u }))];
    const thread = [...d.followup, ...(state.pending ? [state.pending] : [])];
    box.innerHTML = `
      <section class="dl-card">
        ${d.error && !d.final_output ? `<div class="chat-error">${esc(d.error)}</div>` : ''}
        <div class="dl-output msg-text">${md(d.final_output || '_This job produced no final output._')}</div>
        ${images.length ? `<h4>Images</h4><div class="dl-images">${images.map(i => `<a href="${esc(i.src)}" target="_blank" rel="noopener"><img src="${esc(i.src)}" alt="${esc(i.name)}" loading="lazy"><span>${esc(i.name)}</span></a>`).join('')}</div>` : ''}
        ${d.files.length ? `<h4>Files</h4>${window.AgentoodleFiles ? window.AgentoodleFiles.filesHtml(d.files) : `<div class="file-cards">${d.files.map(f => `<a href="${esc(fileUrl(f.path))}" target="_blank" rel="noopener">${esc(f.name)}</a>`).join('')}</div>`}` : ''}
        ${d.boards.length ? `<h4>AI Boards</h4><div class="dl-boards">${d.boards.map(b => `<button class="small-button" data-dl-board="${esc(b.id)}">▦ ${esc(b.name)}</button>`).join('')}</div>` : ''}
        ${d.evaluation ? `<details class="dl-more"><summary>Output evaluation: ${esc(d.evaluation.passed === false ? 'failed' : 'passed')}</summary><pre class="viz-pre">${esc(JSON.stringify(d.evaluation, null, 2))}</pre></details>` : ''}
        ${d.outputs.length ? `<details class="dl-more"><summary>What each agent delivered (${d.outputs.length})</summary>${d.outputs.map(o => `
          <div class="dl-agent"><strong>${esc(o.agent || 'Agent')}</strong> <small class="muted">${esc(o.role || '')}${o.tools.length ? ` · tools: ${esc([...new Set(o.tools)].join(', '))}` : ''}</small><div class="msg-text">${md(o.output.slice(0, 4000))}</div></div>`).join('')}</details>` : ''}
      </section>
      <section class="dl-chat">
        <h4>Ask about this result</h4>
        <div id="dlThread" class="dl-thread chat-thread">${thread.map(m => window.AgentoodleChat?.messageHtml ? window.AgentoodleChat.messageHtml(m) : `<p>${esc(m.content)}</p>`).join('') || '<p class="muted small">No follow-ups yet.</p>'}</div>
        <form id="dlForm" class="dl-form"><input id="dlInput" placeholder="e.g. Which of these jobs are remote? · Summarise in 3 bullets · Email this to me tomorrow" autocomplete="off" ${state.sending ? 'disabled' : ''}>
          <button class="button primary" ${state.sending ? 'disabled' : ''}>Send</button></form>
      </section>`;
    window.AgentoodleViz?.bind(box, () => null);
    box.querySelectorAll('[data-view-file]').forEach(c => c.addEventListener('click', () => window.AgentoodleFiles?.openFileViewer(c.dataset.viewFile)));
    box.querySelectorAll('[data-dl-board]').forEach(b => b.addEventListener('click', () => window.openAiBoard?.(b.dataset.dlBoard)));
    box.querySelectorAll('[data-open-board]').forEach(b => b.addEventListener('click', () => window.openAiBoard?.(b.dataset.openBoard)));
    // Jobs started from a follow-up: show their live status here (the chat page's poller is not running on this page).
    box.querySelectorAll('[data-job-card]').forEach(async el => {
      const id = el.dataset.jobCard;
      try {
        const t = await api(`/api/v1/tasks/${id}`);
        const label = t.status === 'awaiting_approval' ? 'waiting for your approval (Approvals)' : t.status.replace(/_/g, ' ');
        el.innerHTML = `<div class="chat-card-head"><span class="chat-card-icon">⚙</span><div><strong>New job started</strong><small>${esc(label)}</small></div></div>
          <div class="chat-card-actions"><button class="small-button" data-dl-open="${esc(id)}">Open the job</button></div>`;
        el.querySelector('[data-dl-open]')?.addEventListener('click', () => window.AgentoodleExecutions?.open(id));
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

  window.AgentoodleDeliveries = { show };
})();
