// ---------------------------------------------------------------------------
// Together — unified companion hub: Messages, Briefings (with inline schedule settings),
// shared Diary, Last sign of life, and What I thought of for you.
// Absorbs the former standalone Briefings page and owns #navTogetherBadge + window.openNotification.
// Depends on app.js globals: api, escapeHtml, named (optional), window.renderMarkdown (optional).
// ---------------------------------------------------------------------------
(() => {
  const esc = v => escapeHtml(String(v ?? ''));
  const byId = id => document.getElementById(id);
  const safeNamed = v => (typeof named === 'function' ? named(v) : v);
  const md = t => (window.renderMarkdown
    ? `<div class="msg-text">${window.renderMarkdown(safeNamed(t || ''))}</div>`
    : esc(safeNamed(t || '')).replace(/\n/g, '<br>'));

  const TG = '/api/v1/together';
  const OV = '/api/v1/overseer';
  const json = (method, body) => ({ method, body: JSON.stringify(body) });
  const owner = () => sessionStorage.getItem('agentoodle_owner_session') || '';

  const BY = {
    computer: 'keyboard or mouse',
    chat: 'a message in the chat',
    telegram: 'a message on Telegram',
    page: 'you opened Agentoodle',
  };
  const THREAD_NAMES = {
    main: 'Conversation',
    'overseer-initiated': 'Questions for you',
    digest: 'Digest',
    briefings: 'Briefings',
    together: 'Together',
    telegram: 'Telegram',
    'job-updates': 'Job updates',
    discoveries: 'Discoveries',
    apps: 'From your apps',
    drafts: 'Drafts to read',
    feedback: 'Your feedback',
  };
  const threadLabel = t => THREAD_NAMES[t.thread] || (t.title && safeNamed(t.title)) || (t.thread.startsWith('n-') ? 'Notification' : t.thread);
  const GOTO = [[/approvals/, 'Open approval'], [/executions/, 'Open job'], [/schedules/, 'Open schedules'], [/integrations/, 'Open app'], [/./, 'Open']];

  const day = d => new Date(`${d}T12:00:00`);
  const dayLabel = d => d === diaryData.today ? 'Today'
    : (day(diaryData.today) - day(d)) / 864e5 === 1 ? 'Yesterday'
    : day(d).toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
  const clock = t => new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const when = t => t ? new Date(t).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
  const whenShort = t => `${new Date(t).toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' })}, ${clock(t)}`;
  function ago(t) {
    const m = Math.max(0, Math.round((Date.now() - new Date(t)) / 6e4));
    const n = (x, one) => `${x} ${one}${x === 1 ? '' : 's'} ago`;
    return m < 2 ? 'Just now' : m < 90 ? n(m, 'minute') : m < 2880 ? n(Math.round(m / 60), 'hour') : n(Math.round(m / 1440), 'day');
  }

  const TABS = ['messages', 'next', 'briefings', 'diary'];
  let activeTab = 'messages';
  let thread = null;
  let unreadOnly = false;
  let awaiting = 0;
  let threadsCache = [];
  let deleteConfirmThread = null;

  let diaryData = null;
  let older = [];
  let from = null;
  let editing = null;
  let shown = { diary: '', side: '' };

  function tabFromHash() {
    const m = location.hash.match(/[?&]tab=([\w-]+)/);
    return m && TABS.includes(m[1]) ? m[1] : null;
  }

  function setTab(name, updateHash = false) {
    activeTab = TABS.includes(name) ? name : 'messages';
    document.querySelectorAll('#tgTabs button[data-tg-tab]').forEach(b => {
      b.classList.toggle('active', b.dataset.tgTab === activeTab);
    });
    const mPane = byId('tgMessagesPane');
    const bPane = byId('tgBriefingsPane');
    const dPane = byId('tgDiaryPane');
    if (mPane) mPane.hidden = activeTab !== 'messages';
    if (bPane) bPane.hidden = activeTab !== 'briefings';
    if (byId('tgNextPane')) byId('tgNextPane').hidden = activeTab !== 'next';
    if (dPane) dPane.hidden = activeTab !== 'diary';
    if (updateHash && location.hash.startsWith('#/together')) {
      history.replaceState(null, '', `#/together?tab=${activeTab}`);
    }
    refreshActive();
  }

  // ------------------------------------------------------------------ Badge (actionable last-7-days unread count)
  const recentUnread = t => (typeof t.unread_recent === 'number' ? t.unread_recent : (t.unread || 0));

  async function updateBadge() {
    try {
      const threads = await api(`${OV}/chat/threads`);
      threadsCache = threads;
      const total = threads.reduce((s, t) => s + recentUnread(t), 0);
      const navB = byId('navTogetherBadge');
      if (navB) { navB.hidden = !total; navB.textContent = total > 99 ? '99+' : String(total); }
      const tabB = byId('tgTabMsgCount');
      if (tabB) { tabB.hidden = !total; tabB.textContent = total > 99 ? '99+' : String(total); }
      return total;
    } catch { return 0; }
  }

  // ------------------------------------------------------------------ Tab 1: Messages
  function msgButtons(m) {
    if (m.role === 'owner') return '';
    const r = m.refs || {};
    const open = r.open && !String(r.open).startsWith('overseer:') ? r.open : '';
    const ask = !m.initiated ? ''
      : r.answered ? `<small class="muted">You answered: ${esc(r.answer || r.answered)}</small>`
      : (r.answers?.length ? r.answers : [{ label: 'Yes, go ahead' }, { label: 'No, leave it' }])
        .map(o => `<button class="button small" type="button" data-answer="${esc(m.id)}" data-say="${esc(o.label)}">${esc(o.label)}</button>`).join(' ');
    const go = open ? `<a class="button small ghost" href="${esc(open)}">${GOTO.find(([k]) => k.test(open))[1]}</a>` : '';
    return ask || go ? `<div class="bf-answer">${ask} ${go}</div>` : '';
  }

  async function sendReply(text, replyTo) {
    try {
      const got = await api(`${OV}/chat`, json('POST', { text, thread, reply_to: replyTo || null }));
      awaiting = got.waiting ? Date.now() : 0;
    } catch (e) {
      alert(e.message);
    }
    await renderMessages();
    updateBadge();
  }

  async function renderMessages() {
    const el = byId('tgMessagesPane');
    if (!el) return;
    try {
      const allThreads = (await api(`${OV}/chat/threads`)).sort((a, b) => (b.last || '').localeCompare(a.last || ''));
      threadsCache = allThreads;
      const totalUnread = allThreads.reduce((s, t) => s + (t.unread || 0), 0);
      const actionableUnread = allThreads.reduce((s, t) => s + recentUnread(t), 0);
      const staleUnread = Math.max(0, totalUnread - actionableUnread);
      const navB = byId('navTogetherBadge');
      if (navB) { navB.hidden = !actionableUnread; navB.textContent = actionableUnread > 99 ? '99+' : String(actionableUnread); }
      const tabB = byId('tgTabMsgCount');
      if (tabB) { tabB.hidden = !actionableUnread; tabB.textContent = actionableUnread > 99 ? '99+' : String(actionableUnread); }

      const shownThreads = unreadOnly ? allThreads.filter(t => recentUnread(t) > 0 || (t.unread || 0) > 0) : allThreads;
      const summaryText = `${allThreads.length} thread${allThreads.length === 1 ? '' : 's'} · <strong>${actionableUnread}</strong> recent (7d)${staleUnread ? ` · <span class="muted">${staleUnread} older</span>` : ''}`;
      const toolbar = `<div class="tg-toolbar">
        <span class="small muted">${summaryText}</span>
        <div class="tg-toolbar-actions">
          <button type="button" class="small-button${unreadOnly ? ' active' : ''}" id="tgUnreadOnly" aria-pressed="${unreadOnly}">${unreadOnly ? 'Showing unread' : 'Unread only'}</button>
          ${staleUnread ? `<button type="button" class="small-button" id="tgArchiveStale" title="Mark unread messages older than 7 days as read">Archive &gt;7d (${staleUnread})</button>` : ''}
          <button type="button" class="small-button" id="tgPruneOld" title="Delete read passive updates (job-updates, digest, notifications) older than 30 days">Prune &gt;30d</button>
          <button type="button" class="small-button" id="tgMarkAllRead"${totalUnread ? '' : ' disabled'}>Mark all read${totalUnread ? ` (${totalUnread})` : ''}</button>
        </div>
      </div>`;

      if (!shownThreads.length) {
        el.innerHTML = toolbar + `<p class="empty-note">${unreadOnly ? 'No unread threads — you are all caught up.' : 'No messages yet.'}</p>`;
        return;
      }

      thread = thread && shownThreads.some(t => t.thread === thread) ? thread : shownThreads[0].thread;
      const currentMeta = allThreads.find(t => t.thread === thread);
      const rows = (await api(`${OV}/chat/${encodeURIComponent(thread)}`)).sort((a, b) => a.created_at.localeCompare(b.created_at));
      const waits = awaiting && rows.at(-1)?.role === 'owner';
      if (!waits) awaiting = 0;

      // Refresh badge asynchronously since opening a thread marks all rows inside it read.
      if (currentMeta?.unread) updateBadge();

      el.innerHTML = `${toolbar}<div class="bf-split">
        <ul class="bf-threads">${shownThreads.map(t => {
          const u = t.thread === thread ? 0 : recentUnread(t);
          const stale = t.thread === thread ? 0 : (t.unread_stale || 0);
          const badge = u ? `<span class="nav-badge">${u > 99 ? '99+' : u}</span>` : (stale ? `<span class="muted small">${stale} old</span>` : '');
          return `<li><button type="button" data-thread="${esc(t.thread)}" class="${t.thread === thread ? 'active' : ''}">
            <span>${esc(threadLabel(t))}</span>${badge}
            <small>${esc(when(t.last))}</small></button></li>`;
        }).join('')}</ul>
        <div class="bf-thread">
          <div class="bf-thread-head">
            <div><strong>${esc(threadLabel(currentMeta || { thread }))}</strong> <small class="muted">${rows.length} shown</small></div>
            <button type="button" class="small-button bf-del" data-del-thread="${esc(thread)}">${deleteConfirmThread === thread ? 'Confirm delete?' : 'Delete thread'}</button>
          </div>
          <div class="bf-msgs">${rows.map(m => `<div class="bf-msg ${m.role === 'owner' ? 'me' : ''}">
            <small>${m.role === 'owner' ? 'You' : 'Agentoodle'} · ${esc(when(m.created_at))}</small>${md(m.text)}${msgButtons(m)}</div>`).join('') || '<p class="muted">Nothing here.</p>'}${waits ? '<div class="typing"><i></i><i></i><i></i><span>Agentoodle is working on it…</span></div>' : ''}</div>
          <form class="bf-reply"><input class="input" name="text" placeholder="Reply…" autocomplete="off">
            <button class="button primary small" type="submit">Send</button></form>
        </div></div>`;

      const box = el.querySelector('.bf-msgs');
      if (box) box.scrollTop = box.scrollHeight;
      const last = [...rows].reverse().find(m => m.role !== 'owner');
      el.querySelector('.bf-reply')?.addEventListener('submit', async ev => {
        ev.preventDefault();
        const input = ev.target.elements.text;
        const text = input.value.trim();
        if (!text) return;
        input.disabled = true;
        sendReply(text, last?.id);
      });
    } catch (e) {
      el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`;
    }
  }

  // ------------------------------------------------------------------ Next for you: what they mean to do, what waits for them, and a few ideas
  const KIND = { intention: 'You mean to', goal: 'Goal', plan: 'Plan', reminder: 'Reminder', promise: 'You promised', waits_for_you: 'Waits for you', event: 'In your calendar', question: 'Only you can say', suggestion: 'An idea' };
  const nextCard = e => {
    const mine = /^(intention|suggestion|promise|waits_for_you)$/.test(e.kind) && !e.open;
    const due = e.due ? (Number.isNaN(Date.parse(e.due)) ? esc(e.due) : `${e.kind === 'event' ? 'on' : e.late ? 'late: it was due' : 'by'} ${esc(e.kind === 'event' ? new Date(e.due).toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : new Date(e.due).toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' }))}`) : '';
    return `<article class="mm-card${e.late ? ' late' : ''}" data-next="${esc(e.id)}"><header><span class="mm-tag">${esc(KIND[e.kind] || e.kind)}</span><strong>${esc(safeNamed(e.what))}</strong></header>
      ${e.text ? `<p class="mm-text">${esc(safeNamed(e.text))}</p>` : ''}${e.sentence && e.kind === 'intention' ? `<blockquote>“${esc(safeNamed(e.sentence))}”</blockquote>` : ''}
      <footer><small class="muted">${[due, e.for_whom ? `for ${esc(safeNamed(e.for_whom))}` : '', e.upon ? `when ${esc(safeNamed(e.upon))}` : ''].filter(Boolean).join(' · ')}</small><span class="mm-acts">
        ${mine ? `<button type="button" class="small-button success" data-next-say="do">Do it</button>${e.kind !== 'suggestion' ? '<button type="button" class="small-button" data-next-say="done">Done</button>' : ''}<button type="button" class="small-button" data-next-say="later">Not now</button><button type="button" class="small-button" data-next-say="never">Never</button>`
          : e.kind === 'question' ? '<a class="small-button" href="#/memory?tab=health">Decide</a>' : e.open ? `<a class="small-button" href="${esc(/^(https?:|#)/.test(e.open) ? e.open : '#/together')}"${/^https?:/.test(e.open) ? ' target="_blank" rel="noopener noreferrer"' : ''}>Open</a>` : ''}</span></footer></article>`;
  };
  async function renderNext() {
    const el = byId('tgNextPane');
    try {
      const n = await api(`${TG}/next`), badge = byId('tgTabNextCount'), late = n.items.filter(e => e.late).length;
      if (badge) { badge.hidden = !late; badge.textContent = String(late); }
      el.innerHTML = `<div class="tg-toolbar"><span class="small muted">What you said you mean to do, what waits for you, and at most a couple of ideas. “Never” also teaches what not to bring up.</span></div>
        <div class="mm-list">${n.items.map(nextCard).join('') || '<p class="empty-note">Nothing is waiting for you.</p>'}</div>
        ${n.more || n.elsewhere ? `<button type="button" class="button ghost small" id="tgAhead">Show everything that lies ahead (${n.more + n.elsewhere} more)</button>` : ''}`;
      byId('tgAhead')?.addEventListener('click', async ev => {
        ev.target.disabled = true;
        try { el.querySelector('.mm-list').innerHTML = (await api(`${TG}/ahead`)).map(nextCard).join(''); ev.target.remove(); } catch (e) { ev.target.disabled = false; alert(e.message); }
      });
    } catch (e) { el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  byId('tgNextPane')?.addEventListener('click', async ev => {
    const b = ev.target.closest('[data-next-say]');
    if (!b) return;
    const card = b.closest('[data-next]');
    card.querySelectorAll('button').forEach(x => { x.disabled = true; });
    try {
      const r = await api(`${TG}/ahead/${encodeURIComponent(card.dataset.next)}`, json('POST', { answer: b.dataset.nextSay }));
      if (r.ask) {                                       // in the chat, in their words: they see it before it goes
        location.hash = '#/home';
        byId('newChatBtn')?.click();
        setTimeout(() => { const box = byId('chatInput'); if (box) { box.value = r.ask; box.dispatchEvent(new Event('input', { bubbles: true })); box.focus(); } }, 250);
        return;
      }
      renderNext();
    } catch (e) { card.querySelectorAll('button').forEach(x => { x.disabled = false; }); alert(e.message); }
  });
  window.addEventListener('agentoodle:next', () => { if (activeTab === 'next') renderNext(); });

  // ------------------------------------------------------------------ Tab 2: Briefings (+ inline schedule settings)
  const mark = st => ({ done: '✅ prepared', 'awaiting your approval': '⏳ waiting in Access', failed: '⚠️ failed', dismissed: '✖ dismissed' }[st] || '');

  function briefCard(b) {
    const c = (b.facts || {}).composed;
    if (!c) return `<article class="ov-brief"><small>${esc(b.kind)} · ${esc(when(b.created_at))}</small>${md(b.text)}</article>`;
    return `<article class="ov-brief"><small>${esc(b.kind)} · ${esc(when(b.created_at))}</small>
      <h3>${b.kind === 'morning' ? 'Good morning' : 'Briefing'}</h3>
      ${c.headline ? `<p><b>${esc(c.headline)}</b></p>` : ''}
      ${(c.sections || []).map((s, n) => `<h4>${n + 1}. ${esc(s.title)}</h4><ul>${(s.items || []).map(i => `<li>${esc(i.text)}</li>`).join('')}</ul>`).join('')}
      ${(c.recommended_actions || []).length ? `<h4>Recommended actions</h4><ol class="ov-recs">${c.recommended_actions.map((a, k) => `<li>${esc(a.text)}
          <small class="muted">${a.action && a.action !== 'none' ? esc(a.action.replace(/_/g, ' ')) : 'advice'}</small> ${mark(a.status)}
          ${a.result ? `<div class="muted">${esc(a.result)}</div>` : ''}
          ${owner() && !['done', 'awaiting your approval', 'dismissed'].includes(a.status) ? `<span class="ov-rec-btns">
            ${a.action && a.action !== 'none' ? `<button class="button small" type="button" data-sugg="${esc(b.id)}" data-i="${k}" data-ok="1">Do it</button>` : `<button class="button small" type="button" data-sugg="${esc(b.id)}" data-i="${k}" data-ok="1">Useful</button>`}
            <button class="button small" type="button" data-sugg="${esc(b.id)}" data-i="${k}" data-ok="0">Not useful</button></span>` : ''}</li>`).join('')}</ol>` : ''}
      ${c.one_thing ? `<div class="ov-onething"><b>One thing you should know:</b> ${esc(c.one_thing.text)}</div>` : ''}
      <details><summary>The record (exact numbers) · ${(c.sources || []).length} sources</summary>${md(String(b.text || '').split('The record (exact numbers):')[1] || '')}</details>
    </article>`;
  }

  async function renderBriefings() {
    const el = byId('tgBriefingsPane');
    if (!el) return;
    try {
      const [rows, s] = await Promise.all([api(`${OV}/briefings`), api(`${OV}/briefings/settings`)]);
      const schedSummary = s.enabled ? `Daily at ${String(s.hour).padStart(2, '0')}:00 (${s.timezone})` : 'Daily briefing paused';
      el.innerHTML = `<div class="tg-toolbar">
        <button class="button primary small" type="button" id="bfMake">Make a briefing now</button>
        <span class="small muted">${esc(schedSummary)}</span>
      </div>
      <details class="bf-settings-box">
        <summary>Schedule &amp; delivery settings</summary>
        <form class="bf-settings" id="bfSettingsForm">
          <label class="check"><input type="checkbox" name="enabled" ${s.enabled ? 'checked' : ''}> Send me a daily briefing</label>
          <div class="bf-settings-row">
            <label>Time of day <select class="input" name="hour">${Array.from({ length: 24 }, (_, h) =>
              `<option value="${h}" ${h === s.hour ? 'selected' : ''}>${String(h).padStart(2, '0')}:00</option>`).join('')}</select></label>
            <label>Timezone <input class="input" name="timezone" value="${esc(s.timezone)}"></label>
          </div>
          <p class="muted small">Messages also reach your linked Telegram chat when one is connected.</p>
          <div><button class="button small primary" type="submit">Save schedule</button> <span class="muted small" id="bfSaved"></span></div>
        </form>
      </details>
      <div class="bf-list">${rows.length ? rows.map(briefCard).join('') : '<p class="empty-note">No briefings yet.</p>'}</div>`;

      byId('bfMake')?.addEventListener('click', async ev => {
        const btn = ev.currentTarget;
        btn.disabled = true;
        btn.textContent = 'Preparing…';
        try { await api(`${OV}/briefings`, { method: 'POST' }); } catch (e) { alert(e.message); }
        renderBriefings();
      });

      byId('bfSettingsForm')?.addEventListener('submit', async ev => {
        ev.preventDefault();
        const f = ev.target.elements;
        try {
          await api(`${OV}/briefings/settings`, json('PUT', {
            enabled: f.enabled.checked, hour: +f.hour.value, timezone: f.timezone.value.trim(),
          }));
          byId('bfSaved').textContent = 'Saved.';
        } catch (e) {
          byId('bfSaved').textContent = e.message;
        }
      });
    } catch (e) {
      el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`;
    }
  }

  // ------------------------------------------------------------------ Tab 3: Diary & Presence
  function diaryEntry(e) {
    const mine = e.by === 'me';
    if (editing === e.id) {
      return `<form class="tg-note you" data-tg-save="${esc(e.id)}"><textarea aria-label="Change your entry" rows="3">${esc(e.text)}</textarea>
        <footer><button class="button primary small" type="submit">Save</button><button class="button ghost small" type="button" data-tg-cancel>Cancel</button></footer></form>`;
    }
    return `<article class="tg-note ${mine ? 'me' : 'you'}${e.about ? ' answer' : ''}"><header><b>${mine ? 'Agentoodle' : 'You'}</b>${mine && !e.about ? '' : `<time>${clock(e.at)}</time>`}<span class="tg-tools">${mine ? '' : `<button type="button" data-tg-edit="${esc(e.id)}">Change</button>`}<button type="button" data-tg-delete="${esc(e.id)}">Delete</button></span></header>
      <p>${esc(e.text)}</p>${!mine && !e.answered ? '<small class="muted">Agentoodle is reading it…</small>' : ''}</article>`;
  }

  function diaryHtml() {
    const days = new Map();
    for (const e of [...diaryData.diary, ...older]) days.set(e.day, [...(days.get(e.day) || []), e]);
    const order = list => {
      const tops = list.filter(e => !list.some(x => x.id === e.about));
      return tops.flatMap(e => [e, ...list.filter(x => x.about === e.id)]);
    };
    return [...days].map(([d, list]) => `<section class="tg-day"><h4>${esc(dayLabel(d))}</h4>${order(list).map(diaryEntry).join('')}</section>`).join('')
      || '<p class="empty-note">Nothing here yet. Write the first line if you like.</p>';
  }

  function hoursHtml() {
    const days = diaryData.rhythm.slice(-14);
    if (!days.length) return '';
    return `<div class="tg-hours" role="img" aria-label="Hours you were active on the last ${days.length} days">${days.map(d => `<span class="tg-d">${day(d.day).toLocaleDateString([], { weekday: 'short', day: 'numeric' })}</span>
      <span class="tg-h">${Array.from({ length: 24 }, (_, h) => `<i class="${d.there.includes(h) ? 'on' : d.ran.includes(h) ? 'ran' : ''}" title="${h}:00 to ${h + 1}:00 · ${d.there.includes(h) ? 'you were there' : d.ran.includes(h) ? 'computer on, no sign of you' : 'not seen'}"></i>`).join('')}</span>`).join('')}
      <span></span><span class="tg-scale"><b>0</b><b>6</b><b>12</b><b>18</b><b>24</b></span></div>
      <p class="tg-key"><span><i class="on"></i>You were there</span><span><i class="ran"></i>Computer on, no sign</span></p>`;
  }

  function thoughtCard(t) {
    const what = { quiet: 'Stayed quiet', say: 'Wrote to you', find_out: 'Looked something up' }[t.did] || t.did;
    return `<article class="tg-thought ${t.did}"><header><b>${what}</b><time>${esc(whenShort(t.at))}</time></header>${t.text ? `<p>${esc(t.text)}</p>` : ''}${t.why ? `<p class="muted">${esc(t.why)}</p>` : ''}
      ${t.did === 'quiet' ? '' : `<footer><button class="ac-vote${t.feedback === 1 ? ' on' : ''}" type="button" data-tg-vote="${esc(t.id)}" data-useful="1" aria-pressed="${t.feedback === 1}">Useful</button><button class="ac-vote${t.feedback === -1 ? ' on' : ''}" type="button" data-tg-vote="${esc(t.id)}" data-useful="0" aria-pressed="${t.feedback === -1}">Not wanted</button></footer>`}</article>`;
  }

  function sideHtml() {
    const s = diaryData.sign;
    const loud = diaryData.thoughts.filter(t => t.did !== 'quiet');
    const quiet = diaryData.thoughts.filter(t => t.did === 'quiet');
    return `<article class="card"><header class="card-head"><div><h3>Last sign of life</h3><p>Only the time is kept, never what you did.</p></div>
        <label class="ws-switch"><input type="checkbox" id="tgOn" aria-label="Note when I was last there" ${diaryData.on ? 'checked' : ''}><span></span></label></header>
        ${diaryData.on ? s ? `<p class="tg-sign">${ago(s.at)}</p><p class="muted small">${esc(whenShort(s.at))} · ${esc(BY[s.by] || '')}</p>${hoursHtml()}` : '<p class="empty-note">No sign seen yet.</p>'
          : '<p class="muted small">Off. Activity times are cleared and proactive thoughts are paused.</p>'}</article>
      ${diaryData.on ? `<article class="card"><header class="card-head"><div><h3>What I thought of for you</h3><p>${diaryData.next_at ? `Next look: ${esc(whenShort(diaryData.next_at))}${diaryData.thoughts[0]?.next_for ? `, ${esc(diaryData.thoughts[0].next_for)}` : ''}` : 'I will look soon.'}</p></div></header>
        ${loud.map(thoughtCard).join('') || '<p class="muted small">No proactive notes yet.</p>'}
        ${quiet.length ? `<details class="tg-quiet"><summary>${quiet.length} time${quiet.length === 1 ? '' : 's'} I looked and stayed quiet</summary>${quiet.map(thoughtCard).join('')}</details>` : ''}</article>` : ''}`;
  }

  function renderDiary() {
    if (!diaryData) return;
    const html = { diary: diaryHtml(), side: sideHtml() };
    if (html.diary !== shown.diary) byId('tgDiary').innerHTML = html.diary;
    if (html.side !== shown.side) {
      const open = document.querySelector('.tg-quiet')?.open;
      byId('tgSide').innerHTML = html.side;
      if (open) document.querySelector('.tg-quiet')?.setAttribute('open', '');
    }
    shown = html;
    byId('tgOlder').hidden = !from;
  }

  const say = (text, bad) => {
    const el = byId('tgSays');
    if (!el) return;
    el.textContent = text;
    el.className = bad ? 'widget-error' : 'muted small';
  };
  const takeDiary = d => { if (!older.length) from = d.older; diaryData = d; renderDiary(); };
  async function refreshDiary() {
    try { takeDiary(await api(TG)); } catch (e) { say(e.message, true); }
  }
  async function actDiary(call, done = '') {
    try { const d = await call; takeDiary(d); say(done); return d; } catch (e) { say(e.message, true); }
  }

  // ------------------------------------------------------------------ Unified dispatcher
  function refreshActive() {
    if (activeTab === 'messages') renderMessages();
    else if (activeTab === 'next') renderNext();
    else if (activeTab === 'briefings') renderBriefings();
    else refreshDiary();
  }

  function refresh() {
    const fromUrl = tabFromHash();
    if (fromUrl && fromUrl !== activeTab) {
      activeTab = fromUrl;
      document.querySelectorAll('#tgTabs button[data-tg-tab]').forEach(b => b.classList.toggle('active', b.dataset.tgTab === activeTab));
      if (byId('tgMessagesPane')) byId('tgMessagesPane').hidden = activeTab !== 'messages';
      if (byId('tgBriefingsPane')) byId('tgBriefingsPane').hidden = activeTab !== 'briefings';
      if (byId('tgNextPane')) byId('tgNextPane').hidden = activeTab !== 'next';
      if (byId('tgDiaryPane')) byId('tgDiaryPane').hidden = activeTab !== 'diary';
    }
    updateBadge();
    refreshActive();
  }

  // Notification bell deep-link into Together → Messages
  window.openNotification = async id => {
    try { thread = (await api(`${OV}/chat/from-notification/${id}`, { method: 'POST' })).thread; }
    catch { thread = 'overseer-initiated'; }
    activeTab = 'messages';
    location.hash = '#/together?tab=messages';
    setTab('messages', false);
  };

  // Event wiring
  byId('tgTabs')?.addEventListener('click', ev => {
    const b = ev.target.closest('button[data-tg-tab]');
    if (b) setTab(b.dataset.tgTab, true);
  });

  byId('tgMessagesPane')?.addEventListener('click', async ev => {
    const b = ev.target.closest('button');
    if (!b) return;
    if (b.id === 'tgUnreadOnly') { unreadOnly = !unreadOnly; renderMessages(); return; }
    if (b.id === 'tgArchiveStale') {
      b.disabled = true;
      try {
        await api(`${OV}/chat/archive-stale`, json('POST', { days: 7 }));
        await renderMessages();
        updateBadge();
      } catch (e) { b.disabled = false; alert(e.message); }
      return;
    }
    if (b.id === 'tgPruneOld') {
      b.disabled = true;
      try {
        const res = await api(`${OV}/chat/prune`, json('POST', { days: 30 }));
        b.textContent = res.pruned ? `Pruned ${res.pruned}` : 'Nothing >30d';
        if (res.pruned) await renderMessages();
        setTimeout(() => { if (byId('tgPruneOld')) { byId('tgPruneOld').textContent = 'Prune >30d'; byId('tgPruneOld').disabled = false; } }, 2500);
      } catch (e) { b.disabled = false; alert(e.message); }
      return;
    }
    if (b.id === 'tgMarkAllRead') {
      b.disabled = true;
      try { await api(`${OV}/chat/mark-all-read`, json('POST', {})); await renderMessages(); updateBadge(); }
      catch (e) { b.disabled = false; alert(e.message); }
      return;
    }
    if (b.dataset.delThread) {
      const target = b.dataset.delThread;
      if (deleteConfirmThread === target) {
        deleteConfirmThread = null;
        b.disabled = true;
        try {
          await api(`${OV}/chat/${encodeURIComponent(target)}`, { method: 'DELETE' });
          if (thread === target) thread = null;
          await renderMessages();
          updateBadge();
        } catch (e) { b.disabled = false; alert(e.message); }
      } else {
        deleteConfirmThread = target;
        b.textContent = 'Confirm delete?';
        setTimeout(() => { if (deleteConfirmThread === target) { deleteConfirmThread = null; b.textContent = 'Delete thread'; } }, 4000);
      }
      return;
    }
    if (b.dataset.answer) { b.disabled = true; sendReply(b.dataset.say, b.dataset.answer); return; }
    if (b.dataset.thread) { thread = b.dataset.thread; deleteConfirmThread = null; awaiting = 0; renderMessages(); }
  });

  byId('tgBriefingsPane')?.addEventListener('click', ev => {
    const g = ev.target.closest('[data-sugg]');
    if (!g) return;
    g.disabled = true;
    api(`${OV}/briefings/${g.dataset.sugg}/feedback`, {
      method: 'POST',
      headers: { 'X-Owner-Session': owner() },
      body: JSON.stringify({ index: +g.dataset.i, accepted: g.dataset.ok === '1' }),
    }).catch(e => alert(e.message)).then(renderBriefings);
  });

  byId('tgWrite')?.addEventListener('submit', async e => {
    e.preventDefault();
    const box = byId('tgText');
    const text = box.value.trim();
    if (!text) { box.focus(); return; }
    if (await actDiary(api(`${TG}/diary`, json('POST', { text })), 'Written down.')) box.value = '';
  });

  byId('tgOlder')?.addEventListener('click', async () => {
    try { const d = await api(`${TG}?before=${from}`); older.push(...d.diary); from = d.older; renderDiary(); }
    catch (e) { say(e.message, true); }
  });

  byId('tgDiaryPane')?.addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    if (b.dataset.tgEdit) { editing = b.dataset.tgEdit; renderDiary(); document.querySelector('[data-tg-save] textarea')?.focus(); }
    if ('tgCancel' in b.dataset) { editing = null; renderDiary(); }
    if (b.dataset.tgDelete) {
      if (b.dataset.sure) {
        older = older.filter(x => x.id !== b.dataset.tgDelete && x.about !== b.dataset.tgDelete);
        actDiary(api(`${TG}/diary/${b.dataset.tgDelete}`, { method: 'DELETE' }), 'Deleted.');
      } else { b.dataset.sure = 1; b.textContent = 'Really delete?'; }
    }
    if (b.dataset.tgVote) {
      actDiary(api(`${TG}/thoughts/${b.dataset.tgVote}/feedback`, json('POST', { useful: b.classList.contains('on') ? null : b.dataset.useful === '1' })));
    }
  });

  byId('tgDiaryPane')?.addEventListener('submit', e => {
    const id = e.target.dataset.tgSave;
    if (!id) return;
    e.preventDefault();
    const text = e.target.querySelector('textarea').value.trim();
    if (!text) return;
    const old = older.find(x => x.id === id);
    if (old) old.text = text;
    editing = null;
    actDiary(api(`${TG}/diary/${id}`, json('PUT', { text })), 'Changed.');
  });

  byId('tgDiaryPane')?.addEventListener('change', e => {
    if (e.target.id === 'tgOn') actDiary(api(TG, json('PUT', { on: e.target.checked })));
  });

  // Single unified poller
  setInterval(() => {
    if (document.hidden) return;
    const sec = byId('togetherSection');
    if (sec && !sec.hidden) {
      if (activeTab === 'messages' && awaiting && !byId('tgMessagesPane')?.querySelector('input[name=text]')?.value) renderMessages();
      if (activeTab === 'diary' && !editing) refreshDiary();
    }
  }, 15000);
  updateBadge();
  setInterval(updateBadge, 60000);

  window.AgentoodleTogether = { refresh, setTab, updateBadge };
  if (byId('togetherSection') && !byId('togetherSection').hidden) refresh();
})();
