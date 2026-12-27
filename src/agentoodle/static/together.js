// ---------------------------------------------------------------------------
// Together — the diary the person and Agentoodle both write, when the person was last there, and what Agentoodle thought of by itself.
// Depends on app.js helpers: api, escapeHtml.
// ---------------------------------------------------------------------------
(() => {
  const esc = value => escapeHtml(String(value ?? ''));
  const byId = id => document.getElementById(id);
  const at = '/api/v1/together', json = (method, body) => ({ method, body: JSON.stringify(body) });
  const BY = { computer: 'keyboard or mouse', chat: 'a message in the chat', telegram: 'a message on Telegram', page: 'you opened Agentoodle' };
  let data = null, older = [], from = null, editing = null, shown = { diary: '', side: '' };

  const day = d => new Date(`${d}T12:00:00`);
  const named = d => d === data.today ? 'Today' : (day(data.today) - day(d)) / 864e5 === 1 ? 'Yesterday' : day(d).toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
  const clock = t => new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const when = t => `${new Date(t).toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' })}, ${clock(t)}`;
  function ago(t) {
    const m = Math.max(0, Math.round((Date.now() - new Date(t)) / 6e4)), n = (x, one) => `${x} ${one}${x === 1 ? '' : 's'} ago`;
    return m < 2 ? 'Just now' : m < 90 ? n(m, 'minute') : m < 2880 ? n(Math.round(m / 60), 'hour') : n(Math.round(m / 1440), 'day');
  }

  function entry(e) {
    const mine = e.by === 'me';
    if (editing === e.id) return `<form class="tg-note you" data-tg-save="${esc(e.id)}"><textarea aria-label="Change your entry" rows="3">${esc(e.text)}</textarea>
      <footer><button class="button primary small" type="submit">Save</button><button class="button ghost small" type="button" data-tg-cancel>Cancel</button></footer></form>`;
    return `<article class="tg-note ${mine ? 'me' : 'you'}${e.about ? ' answer' : ''}"><header><b>${mine ? 'Agentoodle' : 'You'}</b>${mine && !e.about ? '' : `<time>${clock(e.at)}</time>`}<span class="tg-tools">${mine ? '' : `<button type="button" data-tg-edit="${esc(e.id)}">Change</button>`}<button type="button" data-tg-delete="${esc(e.id)}">Delete</button></span></header>
      <p>${esc(e.text)}</p>${!mine && !e.answered ? '<small class="muted">Agentoodle is reading it…</small>' : ''}</article>`;
  }
  function diary() {
    const days = new Map();
    for (const e of [...data.diary, ...older]) days.set(e.day, [...(days.get(e.day) || []), e]);
    const order = list => { const tops = list.filter(e => !list.some(x => x.id === e.about)); return tops.flatMap(e => [e, ...list.filter(x => x.about === e.id)]); };
    return [...days].map(([d, list]) => `<section class="tg-day"><h4>${esc(named(d))}</h4>${order(list).map(entry).join('')}</section>`).join('')
      || '<p class="empty-note">Nothing here yet. Write the first line, or let me write about today. When a day is over, I write a few lines about it by myself.</p>';
  }
  function hours() {
    const days = data.rhythm.slice(-14);
    if (!days.length) return '';
    return `<div class="tg-hours" role="img" aria-label="The hours you were there on the last ${days.length} days">${days.map(d => `<span class="tg-d">${day(d.day).toLocaleDateString([], { weekday: 'short', day: 'numeric' })}</span>
      <span class="tg-h">${Array.from({ length: 24 }, (_, h) => `<i class="${d.there.includes(h) ? 'on' : d.ran.includes(h) ? 'ran' : ''}" title="${h}:00 to ${h + 1}:00 · ${d.there.includes(h) ? 'you were there' : d.ran.includes(h) ? 'computer on, no sign of you' : 'not seen'}"></i>`).join('')}</span>`).join('')}
      <span></span><span class="tg-scale"><b>0</b><b>6</b><b>12</b><b>18</b><b>24</b></span></div>
      <p class="tg-key"><span><i class="on"></i>You were there</span><span><i class="ran"></i>Computer on, no sign</span></p>`;
  }
  function thought(t) {
    const what = { quiet: 'Stayed quiet', say: 'Wrote to you', find_out: 'Looked something up' }[t.did];
    return `<article class="tg-thought ${t.did}"><header><b>${what}</b><time>${esc(when(t.at))}</time></header>${t.text ? `<p>${esc(t.text)}</p>` : ''}${t.why ? `<p class="muted">${esc(t.why)}</p>` : ''}
      ${t.did === 'quiet' ? '' : `<footer><button class="ac-vote${t.feedback === 1 ? ' on' : ''}" data-tg-vote="${esc(t.id)}" data-useful="1" aria-pressed="${t.feedback === 1}">Useful</button><button class="ac-vote${t.feedback === -1 ? ' on' : ''}" data-tg-vote="${esc(t.id)}" data-useful="0" aria-pressed="${t.feedback === -1}">Not wanted</button></footer>`}</article>`;
  }
  function side() {
    const s = data.sign, loud = data.thoughts.filter(t => t.did !== 'quiet'), quiet = data.thoughts.filter(t => t.did === 'quiet');
    return `<article class="card"><header class="card-head"><div><h3>Last sign of life</h3><p>Only the time is kept, never what you did.</p></div>
        <label class="ws-switch"><input type="checkbox" id="tgOn" aria-label="Note when I was last there, and think of me" ${data.on ? 'checked' : ''}><span></span></label></header>
        ${data.on ? s ? `<p class="tg-sign">${ago(s.at)}</p><p class="muted small">${esc(when(s.at))} · ${esc(BY[s.by] || '')}</p>${hours()}` : '<p class="empty-note">No sign seen yet. This takes a minute.</p>'
          : '<p class="muted small">Off. I do not note when you are there, what I had noted is deleted, and I do not think ahead for you.</p>'}</article>
      ${data.on ? `<article class="card"><header class="card-head"><div><h3>What I thought of for you</h3><p>${data.next_at ? `Next look: ${esc(when(data.next_at))}${data.thoughts[0]?.next_for ? `, ${esc(data.thoughts[0].next_for)}` : ''}` : 'I will look soon.'}</p></div></header>
        ${loud.map(thought).join('') || '<p class="muted small">I have not needed to write to you yet.</p>'}
        ${quiet.length ? `<details class="tg-quiet"><summary>${quiet.length} time${quiet.length === 1 ? '' : 's'} I looked and stayed quiet</summary>${quiet.map(thought).join('')}</details>` : ''}</article>` : ''}`;
  }
  // Only what changed is drawn anew, and nothing under the hands of the person.
  function render() {
    const html = { diary: diary(), side: side() };
    if (html.diary !== shown.diary) byId('tgDiary').innerHTML = html.diary;
    if (html.side !== shown.side) { const open = document.querySelector('.tg-quiet')?.open; byId('tgSide').innerHTML = html.side; if (open) document.querySelector('.tg-quiet')?.setAttribute('open', ''); }
    shown = html;
    byId('tgOlder').hidden = !from;
  }
  const say = (text, bad) => { byId('tgSays').textContent = text; byId('tgSays').className = bad ? 'widget-error' : 'muted small'; };
  function take(d) { if (!older.length) from = d.older; data = d; render(); }
  async function refresh() {
    try { take(await api(at)); } catch (e) { say(e.message, true); }
  }
  async function act(call, done = '') {
    try { const d = await call; take(d); say(done); return d; } catch (e) { say(e.message, true); }
  }

  byId('tgWrite').addEventListener('submit', async e => {
    e.preventDefault();
    const box = byId('tgText'), text = box.value.trim();
    if (!text) { box.focus(); return; }
    if (await act(api(`${at}/diary`, json('POST', { text })), 'Written down.')) box.value = '';
  });
  byId('tgToday').addEventListener('click', async e => {
    e.target.disabled = true; say('Writing about today…');
    const d = await act(api(`${at}/diary/today`, { method: 'POST' }));
    if (d?.nothing) say('There is nothing about today to tell yet.');
    e.target.disabled = false;
  });
  byId('tgOlder').addEventListener('click', async () => {
    try { const d = await api(`${at}?before=${from}`); older.push(...d.diary); from = d.older; render(); } catch (e) { say(e.message, true); }
  });
  byId('togetherSection').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.tgEdit) { editing = b.dataset.tgEdit; render(); document.querySelector('[data-tg-save] textarea')?.focus(); }
    if ('tgCancel' in b.dataset) { editing = null; render(); }
    if (b.dataset.tgDelete) {
      if (b.dataset.sure) { older = older.filter(x => x.id !== b.dataset.tgDelete && x.about !== b.dataset.tgDelete); act(api(`${at}/diary/${b.dataset.tgDelete}`, { method: 'DELETE' }), 'Deleted. What I remembered from it stays until you remove it under Memory.'); }
      else { b.dataset.sure = 1; b.textContent = 'Really delete?'; }
    }
    if (b.dataset.tgVote) act(api(`${at}/thoughts/${b.dataset.tgVote}/feedback`, json('POST', { useful: b.classList.contains('on') ? null : b.dataset.useful === '1' })));
  });
  byId('togetherSection').addEventListener('submit', e => {
    const id = e.target.dataset.tgSave; if (!id) return;
    e.preventDefault();
    const text = e.target.querySelector('textarea').value.trim(); if (!text) return;
    const old = older.find(x => x.id === id); if (old) old.text = text;
    editing = null;
    act(api(`${at}/diary/${id}`, json('PUT', { text })), 'Changed.');
  });
  byId('togetherSection').addEventListener('change', e => {
    if (e.target.id === 'tgOn') act(api(at, json('PUT', { on: e.target.checked })));
  });
  setInterval(() => { if (!document.hidden && !byId('togetherSection').hidden && !editing) refresh(); }, 20000);
  window.AgentoodleTogether = { refresh };
  if (!byId('togetherSection').hidden) refresh();
})();
