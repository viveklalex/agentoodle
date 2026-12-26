/* Briefings page: messages and questions for you with your replies, the daily briefing, and its settings.
   Uses app.js globals: api(), escapeHtml(). */
(() => {
  const $ = id => document.getElementById(id);
  const esc = v => escapeHtml(v == null ? '' : String(v));
  const OV = '/api/v1/overseer';
  const md = t => (window.renderMarkdown ? `<div class="msg-text">${window.renderMarkdown(named(t))}</div>` : esc(named(t)).replace(/\n/g, '<br>'));
  const when = iso => iso ? new Date(iso).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
  const NAMES = { main: 'Conversation', 'overseer-initiated': 'Questions for you', digest: 'Digest', briefings: 'Briefings',
                  telegram: 'Telegram', 'job-updates': 'News of your jobs', discoveries: 'Discoveries', apps: 'From your apps', drafts: 'Drafts to read', feedback: 'Your feedback' };
  const label = t => NAMES[t.thread] || (t.title && named(t.title)) || (t.thread.startsWith('n-') ? 'Notification' : t.thread);
  let tab = 'messages';
  let thread = null;
  let awaiting = 0;          // a reply is being worked on: the page looks for it
  const GOTO = [[/approvals/, 'Open the approval'], [/executions/, 'Open the job'], [/schedules/, 'Open reminders'], [/integrations/, 'Open the app'], [/./, 'Open']];
  const buttons = m => {
    if (m.role === 'owner') return '';
    const r = m.refs || {}, open = r.open && !String(r.open).startsWith('overseer:') ? r.open : '';
    const ask = !m.initiated ? '' : r.answered ? `<small class="muted">You answered: ${esc(r.answer || r.answered)}</small>`
      : (r.answers?.length ? r.answers : [{ label: 'Yes, go ahead' }, { label: 'No, leave it' }]).map(o => `<button class="button small" type="button" data-answer="${esc(m.id)}" data-say="${esc(o.label)}">${esc(o.label)}</button>`).join(' ');
    const go = open ? `<a class="button small ghost" href="${esc(open)}">${GOTO.find(([k]) => k.test(open))[1]}</a>` : '';
    return ask || go ? `<div class="bf-answer">${ask} ${go}</div>` : '';
  };
  async function say(text, replyTo) {
    try { const got = await api(`${OV}/chat`, { method: 'POST', body: JSON.stringify({ text, thread, reply_to: replyTo || null }) }); awaiting = got.waiting ? Date.now() : 0; }
    catch (e) { alert(e.message); }
    render();
  }

  async function messages(el) {
    const threads = (await api(`${OV}/chat/threads`)).sort((a, b) => (b.last || '').localeCompare(a.last || ''));
    if (!threads.length) { el.innerHTML = '<p class="empty-note">No messages yet.</p>'; return; }
    thread = thread && threads.some(t => t.thread === thread) ? thread : threads[0].thread;
    const rows = (await api(`${OV}/chat/${encodeURIComponent(thread)}`)).sort((a, b) => a.created_at.localeCompare(b.created_at));
    const waits = awaiting && rows.at(-1)?.role === 'owner';
    if (!waits) awaiting = 0;
    el.innerHTML = `<div class="bf-split">
      <ul class="bf-threads">${threads.map(t => `<li><button data-thread="${esc(t.thread)}" class="${t.thread === thread ? 'active' : ''}">
        <span>${esc(label(t))}</span>${t.unread ? `<span class="nav-badge">${t.unread}</span>` : ''}
        <small>${esc(when(t.last))}</small></button></li>`).join('')}</ul>
      <div class="bf-thread">
        <div class="bf-msgs">${rows.map(m => `<div class="bf-msg ${m.role === 'owner' ? 'me' : ''}">
          <small>${m.role === 'owner' ? 'You' : 'Agentoodle'} · ${esc(when(m.created_at))}</small>${md(m.text)}${buttons(m)}</div>`).join('') || '<p class="muted">Nothing here.</p>'}${waits ? '<div class="typing"><i></i><i></i><i></i><span>Agentoodle is working on it…</span></div>' : ''}</div>
        <form class="bf-reply"><input class="input" name="text" placeholder="Reply…" autocomplete="off">
          <button class="button" type="submit">Send</button></form>
      </div></div>`;
    const box = el.querySelector('.bf-msgs'); box.scrollTop = box.scrollHeight;
    const last = [...rows].reverse().find(m => m.role !== 'owner');
    el.querySelector('.bf-reply').addEventListener('submit', async ev => {
      ev.preventDefault();
      const input = ev.target.elements.text; const text = input.value.trim(); if (!text) return;
      input.disabled = true;
      say(text, last?.id);
    });
  }

  const owner = () => sessionStorage.getItem('agentoodle_owner_session') || '';
  const mark = st => ({ 'done': '✅ prepared', 'awaiting your approval': '⏳ waiting in Approvals', 'failed': '⚠️ failed', 'dismissed': '✖ dismissed' }[st] || '');
  const brief = b => {
    const c = (b.facts || {}).composed;
    if (!c) return `<div class="ov-brief"><small>${esc(b.kind)} · ${when(b.created_at)}</small>${md(b.text)}</div>`;
    return `<div class="ov-brief"><small>${esc(b.kind)} · ${when(b.created_at)}</small>
      <h3>${b.kind === 'morning' ? 'Good morning' : 'Briefing'}</h3>${c.headline ? `<p><b>${esc(c.headline)}</b></p>` : ''}
      ${c.sections.map((s, n) => `<h4>${n + 1}. ${esc(s.title)}</h4><ul>${s.items.map(i => `<li>${esc(i.text)}</li>`).join('')}</ul>`).join('')}
      ${c.recommended_actions.length ? `<h4>Recommended actions</h4><ol class="ov-recs">${c.recommended_actions.map((a, k) => `<li>${esc(a.text)}
          <small class="muted">${a.action && a.action !== 'none' ? esc(a.action.replace(/_/g, ' ')) : 'advice'}</small> ${mark(a.status)}
          ${a.result ? `<div class="muted">${esc(a.result)}</div>` : ''}
          ${owner() && !['done', 'awaiting your approval', 'dismissed'].includes(a.status) ? `<span class="ov-rec-btns">
            ${a.action && a.action !== 'none' ? `<button class="button small" data-sugg="${b.id}" data-i="${k}" data-ok="1">Do it</button>` : `<button class="button small" data-sugg="${b.id}" data-i="${k}" data-ok="1">Useful</button>`}
            <button class="button small" data-sugg="${b.id}" data-i="${k}" data-ok="0">Not useful</button></span>` : ''}</li>`).join('')}</ol>` : ''}
      ${c.one_thing ? `<div class="ov-onething"><b>One thing you should know:</b> ${esc(c.one_thing.text)}</div>` : ''}
      <details><summary>The record (exact numbers) · ${c.sources.length} sources</summary>${md(b.text.split('The record (exact numbers):')[1] || '')}</details></div>`;
  };

  async function briefings(el) {
    const rows = await api(`${OV}/briefings`);
    el.innerHTML = `<div class="bf-actions"><button class="button" id="bfMake">Make a briefing now</button></div>` +
      (rows.length ? rows.map(brief).join('')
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
  $('bfPanel')?.addEventListener('click', ev => {
    const ans = ev.target.closest('[data-answer]'); if (ans) { ans.disabled = true; say(ans.dataset.say, ans.dataset.answer); return; }
    const g = ev.target.closest('[data-sugg]');
    if (g) {
      g.disabled = true;
      api(`${OV}/briefings/${g.dataset.sugg}/feedback`, { method: 'POST', headers: { 'X-Owner-Session': owner() }, body: JSON.stringify({ index: +g.dataset.i, accepted: g.dataset.ok === '1' }) })
        .catch(e => alert(e.message)).then(render);
      return;
    }
    const b = ev.target.closest('button[data-thread]'); if (b) { thread = b.dataset.thread; awaiting = 0; render().then(badge); }
  });
  // A notification opens its own conversation here: what was noticed, what is asked, and the way to the details.
  window.openNotification = async id => {
    tab = 'messages';
    try { thread = (await api(`${OV}/chat/from-notification/${id}`, { method: 'POST' })).thread; } catch { thread = 'overseer-initiated'; }
    if (location.hash === '#/briefings') onRoute(); else location.hash = '#/briefings';
  };
  const typing = () => $('bfPanel')?.querySelector('input[name=text]')?.value;
  setInterval(() => { if (awaiting && !document.hidden && location.hash.startsWith('#/briefings') && tab === 'messages' && !typing()) render(); }, 5000);
  const onRoute = () => { if (location.hash.startsWith('#/briefings')) render().then(badge); };
  window.addEventListener('hashchange', onRoute);
  onRoute(); badge(); setInterval(badge, 60000);
})();
