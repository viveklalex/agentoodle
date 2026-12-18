// Bell + desktop pop-ups: notify() calls from agents (reminders, alerts), approvals waiting, finished or failed jobs.
(() => {
  const esc = v => escapeHtml(v);
  const KEY = 'agentoodle.notifications.since';
  let since = localStorage.getItem(KEY) || new Date(Date.now() - 5 * 60000).toISOString();
  const seen = new Set();
  const items = [];
  const wrap = document.createElement('div');
  wrap.className = 'notif-wrap';
  wrap.innerHTML = `<button class="icon-button notif-bell" type="button" title="Notifications" aria-label="Notifications">🔔<b class="notif-count" hidden>0</b></button>
    <div class="notif-panel" hidden><header><b>Notifications</b><button class="small-button" data-notif-allow type="button">Allow desktop pop-ups</button></header><ul></ul></div>`;
  document.querySelector('.topbar-actions')?.prepend(wrap);
  const bell = wrap.querySelector('.notif-bell'), panel = wrap.querySelector('.notif-panel'), count = wrap.querySelector('.notif-count');
  const allow = wrap.querySelector('[data-notif-allow]');
  let unread = 0;
  function syncAllow() { allow.hidden = !('Notification' in window) || Notification.permission === 'granted'; }
  allow.addEventListener('click', async () => { if ('Notification' in window) await Notification.requestPermission(); syncAllow(); });
  bell.addEventListener('click', () => { panel.hidden = !panel.hidden; unread = 0; count.hidden = true; syncAllow(); });
  function render() {
    panel.querySelector('ul').innerHTML = items.length ? items.slice(0, 30).map(n =>
      `<li class="${n.urgent ? 'urgent' : ''}"><b>${esc(n.title)}</b><span>${esc(n.body)}</span><small>${esc(new Date(n.at).toLocaleString())}</small>
       <a href="#" data-notif-open="${esc(n.id)}">${n.question ? 'Answer' : 'Discuss'}</a></li>`).join('') : '<li class="muted">Nothing yet.</li>';
  }
  function openTarget(t) {
    panel.hidden = true;
    // Every notification opens its own Overseer chat session: what was observed, what is asked, and a link to the details.
    if (window.ovFromNotification) window.ovFromNotification(t);
  }
  panel.addEventListener('click', ev => {
    const a = ev.target.closest('[data-notif-open]') || ev.target.closest('li')?.querySelector('[data-notif-open]');
    if (a) { ev.preventDefault(); openTarget(a.dataset.notifOpen); }
  });
  function popup(n) {
    if (!('Notification' in window) || Notification.permission !== 'granted') return;
    try {
      const note = new Notification(n.title, { body: n.body, tag: n.id, requireInteraction: !!n.urgent });
      note.onclick = () => { window.focus(); openTarget(n.id); note.close(); };
    } catch { /* some browsers only allow notifications from a service worker */ }
  }
  async function poll() {
    try {
      const r = await api(`/api/v1/notifications?since=${encodeURIComponent(since)}`);
      const fresh = r.items.filter(n => !seen.has(n.id)).reverse();
      for (const n of fresh) { seen.add(n.id); items.unshift(n); popup(n); }
      if (fresh.length) { unread += fresh.length; count.textContent = unread; count.hidden = false; render(); }
      since = r.now; localStorage.setItem(KEY, since);
    } catch { /* keep the last list */ }
  }
  async function history() {          // the list shows the last two days after a reload (no pop-ups for old ones)
    try {
      const r = await api('/api/v1/notifications?limit=60');
      for (const n of r.items) if (!seen.has(n.id)) { seen.add(n.id); items.push(n); }
      render();
    } catch { /* the live poll still runs */ }
  }
  render(); syncAllow();
  history().then(poll); setInterval(poll, 10000);
})();
