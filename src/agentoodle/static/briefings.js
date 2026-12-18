/* Briefings page: the Overseer's messages to you (with replies), its briefings, and briefing settings.
   Uses app.js globals: api(), escapeHtml(). */
(() => {
  const $ = id => document.getElementById(id);
  const esc = v => escapeHtml(v == null ? '' : String(v));
  const OV = '/api/v1/overseer';
  const md = t => (window.renderMarkdown ? `<div class="msg-text">${window.renderMarkdown(t || '')}</div>` : esc(t).replace(/\n/g, '<br>'));
  const when = iso => iso ? new Date(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
  const NAMES = { main: 'Conversation', 'overseer-initiated': 'Questions for you', digest: 'Digest', briefings: 'Briefings',
                  telegram: 'Telegram' };
  const label = t => NAMES[t.thread] || t.title || (t.thread.startsWith('n-') ? 'Notification' : t.thread);
  let tab = 'messages';
  let thread = null;

  async function messages(el) {
    const threads = (await api(`${OV}/chat/threads`)).sort((a, b) => (b.last || '').localeCompare(a.last || ''));
    if (!threads.length) { el.innerHTML = '<p class="empty-note">No messages from the Overseer yet.</p>'; return; }
    thread = thread && threads.some(t => t.thread === thread) ? thread : threads[0].thread;
    const rows = (await api(`${OV}/chat/${encodeURIComponent(thread)}`)).sort((a, b) => a.created_at.localeCompare(b.created_at));
    el.innerHTML = `<div class="bf-split">
      <ul class="bf-threads">${threads.map(t => `<li><button data-thread="${esc(t.thread)}" class="${t.thread === thread ? 'active' : ''}">
        <span>${esc(label(t))}</span>${t.unread ? `<span class="nav-badge">${t.unread}</span>` : ''}
        <small>${esc(when(t.last))}</small></button></li>`).join('')}</ul>
      <div class="bf-thread">
        <div class="bf-msgs">${rows.map(m => `<div class="bf-msg ${m.role === 'owner' ? 'me' : ''}">
          <small>${m.role === 'owner' ? 'You' : 'Overseer'} · ${esc(when(m.created_at))}</small>${md(m.text)}</div>`).join('') || '<p class="muted">Empty thread.</p>'}</div>
        <form class="bf-reply"><input class="input" name="text" placeholder="Reply to the Overseer…" autocomplete="off">
          <button class="button" type="submit">Send</button></form>
      </div></div>`;
    const box = el.querySelector('.bf-msgs'); box.scrollTop = box.scrollHeight;
    const last = [...rows].reverse().find(m => m.role !== 'owner');
    el.querySelector('.bf-reply').addEventListener('submit', async ev => {
      ev.preventDefault();
      const input = ev.target.elements.text; const text = input.value.trim(); if (!text) return;
      input.disabled = true;
      try { await api(`${OV}/chat`, { method: 'POST', body: JSON.stringify({ text, thread, reply_to: last?.id || null }) }); }
      catch (e) { alert(e.message); }
      render();
    });
  }

  async function briefings(el) {
    const rows = await api(`${OV}/briefings`);
    el.innerHTML = `<div class="bf-actions"><button class="button" id="bfMake">Make a briefing now</button></div>` +
      (rows.length ? rows.map(b => `<article class="bf-brief"><small>${esc(b.kind)} · ${esc(when(b.created_at))}</small>${md(b.text)}</article>`).join('')
                   : '<p class="empty-note">No briefings yet.</p>');
    $('bfMake').addEventListener('click', async ev => {
      ev.target.disabled = true; ev.target.textContent = 'Preparing… (the model is writing it)';
      try { await api(`${OV}/briefings`, { method: 'POST' }); } catch (e) { alert(e.message); }
      render();
    });
  }

  async function settings(el) {
    const s = await api(`${OV}/briefings/settings`);
    el.innerHTML = `<form class="bf-settings">
      <label class="check"><input type="checkbox" name="enabled" ${s.enabled ? 'checked' : ''}> Send me a daily briefing</label>
      <label>Time of day <select class="input" name="hour">${Array.from({ length: 24 }, (_, h) =>
        `<option value="${h}" ${h === s.hour ? 'selected' : ''}>${String(h).padStart(2, '0')}:00</option>`).join('')}</select></label>
      <label>Timezone <input class="input" name="timezone" value="${esc(s.timezone)}"></label>
      <p class="muted">If the platform was off or busy at that time, the briefing arrives later the same day.
        Messages also reach your linked Telegram chat when one is connected.</p>
      <button class="button" type="submit">Save</button> <span class="muted" id="bfSaved"></span></form>`;
    el.querySelector('form').addEventListener('submit', async ev => {
      ev.preventDefault(); const f = ev.target.elements;
      try {
        await api(`${OV}/briefings/settings`, { method: 'PUT', body: JSON.stringify({
          enabled: f.enabled.checked, hour: +f.hour.value, timezone: f.timezone.value.trim() }) });
        $('bfSaved').textContent = 'Saved.';
      } catch (e) { $('bfSaved').textContent = e.message; }
    });
  }

  const TABS = { messages, briefings, settings };
  async function render() {
    const el = $('bfPanel'); if (!el) return;
    document.querySelectorAll('#bfTabs button').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
    try { await TABS[tab](el); } catch (e) { el.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
  }
  async function badge() {
    try {
      const n = (await api(`${OV}/chat/threads`)).reduce((s, t) => s + (t.unread || 0), 0);
      const b = $('navBriefBadge'); if (b) { b.hidden = !n; b.textContent = n > 99 ? '99+' : n; }
    } catch { /* offline */ }
  }
  $('bfTabs')?.addEventListener('click', ev => { const b = ev.target.closest('button[data-tab]'); if (b) { tab = b.dataset.tab; render(); } });
  $('bfPanel')?.addEventListener('click', ev => { const b = ev.target.closest('button[data-thread]'); if (b) { thread = b.dataset.thread; render().then(badge); } });
  const onRoute = () => { if (location.hash.startsWith('#/briefings')) render().then(badge); };
  window.addEventListener('hashchange', onRoute);
  onRoute(); badge(); setInterval(badge, 60000);
})();
