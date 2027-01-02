// The calendar, as one knows it from Teams: meetings with agents, the jobs that run by a plan, reminders, and the meetings that were held (api/routes/calendar.py).
(() => {
  const root = document.getElementById('cal'); if (!root) return;
  const esc = t => String(t ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const call = (path, method = 'GET', body) => api(`/api/v1/calendar${path}`, body === undefined ? { method } : { method, body: JSON.stringify(body) });
  const KINDS = { meeting: 'Meetings', job: 'Jobs', reminder: 'Reminders', held: 'Held' }, VIEWS = { day: 'Day', work: 'Work week', week: 'Week', month: 'Month' }, MIN = 60000, DAY = 864e5, HOUR = 52;
  const kept = JSON.parse(localStorage.getItem('agentoodle.calendar') || '{}');
  const S = { view: kept.view || (innerWidth < 720 ? 'day' : 'work'), at: new Date(), off: new Set(kept.off || []), items: [], first: null, last: null, drawn: '' };
  const keep = () => localStorage.setItem('agentoodle.calendar', JSON.stringify({ view: S.view, off: [...S.off] }));
  const svg = d => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${d}"/></svg>`, CAM = 'M3 7h11v10H3zM14 11l7-4v10l-7-4', PLUS = 'M12 5v14M5 12h14', CAL = 'M4 5h16v15H4zM4 10h16M8 3v4M16 3v4';
  const midnight = d => { const x = new Date(d); x.setHours(0, 0, 0, 0); return x; }, plus = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; }, same = (a, b) => midnight(a).getTime() === midnight(b).getTime();
  const clock = t => new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }), pad = n => String(n).padStart(2, '0');
  const typed = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const monday = d => plus(midnight(d), -((d.getDay() + 6) % 7));

  function span() {
    if (S.view === 'day') return [midnight(S.at), 1];
    if (S.view === 'work') return [monday(S.at), [0, 6].includes(S.at.getDay()) ? 7 : 5];      // on a weekend its days are shown too
    if (S.view === 'week') return [monday(S.at), 7];
    const one = monday(new Date(S.at.getFullYear(), S.at.getMonth(), 1)), end = new Date(S.at.getFullYear(), S.at.getMonth() + 1, 0);
    return [one, Math.ceil((Math.round((midnight(end) - one) / DAY) + 1) / 7) * 7];
  }
  const shown = () => S.items.filter(i => !S.off.has(i.kind));
  const range = (d, n) => S.view === 'day' ? d.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' }) : S.view === 'month' ? S.at.toLocaleDateString([], { month: 'long', year: 'numeric' })
    : (() => { const e = plus(d, n - 1), m = x => x.toLocaleDateString([], { month: 'long' }); return d.getMonth() === e.getMonth() ? `${m(d)} ${d.getFullYear()}` : `${m(d)}${d.getFullYear() === e.getFullYear() ? '' : ` ${d.getFullYear()}`} – ${m(e)} ${e.getFullYear()}`; })();

  // ------------------------------------------------------------------ how it looks
  const people = i => i.everybody ? 'All agents' : (i.people || []).map(p => p.name).join(', ');
  const card = (i, style = '', more = '') => `<button type="button" class="cal-it k-${i.kind} ${i.status || ''} ${more}" data-it="${esc(i.id)}|${esc(i.start)}" style="${style}" title="${esc(i.title)}"><b>${esc(i.title)}</b><small>${i.times ? `${i.times} times` : clock(i.start)}${more !== 'flat' && i.kind === 'meeting' && people(i) ? ` · ${esc(people(i))}` : ''}</small></button>`;
  function side(list) {                                     // those at the same time stand side by side
    let group = [], end = 0; const out = [];
    const close = () => { const cols = []; for (const g of group) { let c = cols.findIndex(t => t <= g.a); if (c < 0) c = cols.length; cols[c] = g.b; g.c = c; } group.forEach(g => { g.n = cols.length; out.push(g); }); group = []; };
    for (const g of list.sort((x, y) => x.a - y.a || y.b - x.b)) { if (group.length && g.a >= end) close(); end = group.length ? Math.max(end, g.b) : g.b; group.push(g); }
    close(); return out;
  }
  function column(day) {
    const from = midnight(day).getTime(), now = new Date(), mine = shown().filter(i => !i.times && same(i.start, day)).map(i => { const d = new Date(i.start), a = d.getHours() * 60 + d.getMinutes(); return { i, a, b: Math.min(1440, a + Math.max(25, (new Date(i.end) - d) / MIN || 25)) }; });
    const t = now.getHours() * 60 + now.getMinutes(), px = m => `${(m * HOUR / 60).toFixed(1)}px`;
    return `<div class="cal-day${[0, 6].includes(day.getDay()) ? ' off' : ''}" data-day="${from}">${same(day, now) ? `<div class="past" style="height:${px(t)}"></div><div class="cal-now" style="top:${px(t)}"></div>` : midnight(now) > from ? '<div class="past" style="height:100%"></div>' : ''}
      ${side(mine).map(g => card(g.i, `top:${px(g.a)};height:${px(g.b - g.a - 1)};left:calc(${g.c * 100 / g.n}% + 2px);width:calc(${100 / g.n}% - ${g.c === g.n - 1 ? 9 : 3}px)`, g.b - g.a < 45 ? 'short' : '')).join('')}</div>`;
  }
  function grid(first, n) {
    const days = Array.from({ length: n }, (_, k) => plus(first, k)), often = days.map(d => shown().filter(i => i.times && same(i.start, d)));
    return `<div class="cal-heads"><span></span>${days.map(d => `<button type="button" class="cal-head${same(d, new Date()) ? ' today' : ''}" data-go="${d.getTime()}"><b>${d.getDate()}</b><span>${d.toLocaleDateString([], { weekday: 'long' })}</span></button>`).join('')}</div>
      ${often.some(o => o.length) ? `<div class="cal-all"><small>All day</small>${often.map(o => `<div>${o.map(i => card(i, '', 'flat')).join('')}</div>`).join('')}</div>` : ''}
      <div class="cal-grid"><div class="cal-hours">${Array.from({ length: 23 }, (_, h) => `<span style="top:${(h + 1) * HOUR}px">${esc(new Date(2000, 0, 1, h + 1).toLocaleTimeString([], { hour: 'numeric' }))}</span>`).join('')}</div>${days.map(column).join('')}</div>`;
  }
  function month(first, n) {
    const fits = Math.max(1, Math.floor(((root.clientHeight - 150) / (n / 7) - 30) / 24));
    return `<div class="cal-month" style="--weeks:${n / 7}">${Array.from({ length: 7 }, (_, k) => `<span>${plus(first, k).toLocaleDateString([], { weekday: 'long' })}</span>`).join('')}${Array.from({ length: n }, (_, k) => {
      const d = plus(first, k), mine = shown().filter(i => same(i.start, d)), most = mine.length > fits ? Math.max(1, fits - 1) : fits;
      return `<div class="cal-cell${d.getMonth() !== S.at.getMonth() ? ' other' : ''}${same(d, new Date()) ? ' today' : ''}" data-cell="${d.getTime()}"><button type="button" data-go="${d.getTime()}" aria-label="${esc(d.toDateString())}">${d.getDate()}</button>${mine.slice(0, most).map(i => card(i, '', 'flat')).join('')}${mine.length > most ? `<button type="button" class="more" data-go="${d.getTime()}">+${mine.length - most} more</button>` : ''}</div>`;
    }).join('')}</div>`;
  }
  function draw(jump) {
    const [first, n] = span(), html = `<div class="cal-top"><h2>${svg(CAL).replace('<svg', '<svg fill="none" stroke="currentColor" stroke-width="2"')}Calendar</h2>
        <button type="button" class="cal-btn" data-do="now">${svg(CAM)}<span class="wide">Meet now</span></button><button type="button" class="cal-btn" data-do="remind">${svg('M6 10a6 6 0 0 1 12 0c0 6 2 7 2 7H4s2-1 2-7M10 21h4')}<span class="wide">Reminder</span></button><button type="button" class="cal-btn prime" data-do="new">${svg(PLUS)}<span class="wide">New meeting</span></button></div>
      <div class="cal-bar"><button type="button" class="cal-btn" data-do="today">${svg(CAL)}Today</button><button type="button" class="cal-btn" data-do="back" aria-label="Earlier">${svg('M15 5l-7 7 7 7')}</button><button type="button" class="cal-btn" data-do="on" aria-label="Later">${svg('M9 5l7 7-7 7')}</button><span class="cal-range" aria-live="polite">${esc(range(first, n))}</span>
        <div class="cal-kinds">${Object.entries(KINDS).map(([k, t]) => `<button type="button" class="k-${k}" data-kind="${k}" aria-pressed="${!S.off.has(k)}"><i></i>${t}</button>`).join('')}</div>
        <select data-do="view" aria-label="View">${Object.entries(VIEWS).map(([k, t]) => `<option value="${k}"${k === S.view ? ' selected' : ''}>${t}</option>`).join('')}</select></div>
      <div class="cal-scroll" style="--days:${n}">${S.view === 'month' ? month(first, n) : grid(first, n)}</div>`;
    if (html === S.drawn && !jump) return; S.drawn = html;
    const was = root.querySelector('.cal-scroll'), top = was?.scrollTop, left = was?.scrollLeft, f = document.activeElement, back = root.contains(f) && (f.dataset.do ? `[data-do="${f.dataset.do}"]` : f.dataset.it ? `[data-it="${CSS.escape(f.dataset.it)}"]` : f.dataset.kind ? `[data-kind="${f.dataset.kind}"]` : '');
    root.innerHTML = html; const box = root.querySelector('.cal-scroll');
    if (S.view !== 'month') { if (jump || top === undefined) { const h = new Date().getHours(); box.scrollTop = (Math.max(9, Math.min(h, 17)) - 1.5) * HOUR; } else { box.scrollTop = top; box.scrollLeft = left; } }
    if (back) root.querySelector(back)?.focus({ preventScroll: true });
  }
  async function load(jump) {
    const [first, n] = span(); if (jump) draw(true);
    try { const got = (await call(`?first=${encodeURIComponent(first.toISOString())}&last=${encodeURIComponent(plus(first, n).toISOString())}`)).items; if (span()[0].getTime() !== first.getTime()) return; S.items = got; if (!S.drag) draw(); } catch (e) { AgentoodleUI.toast?.(`The calendar could not be read: ${e.message}`, 'error'); }
  }
  const find = key => S.items.find(i => `${i.id}|${i.start}` === key);

  // ------------------------------------------------------------------ one of them
  let pop = null;
  const shut = () => { pop?.remove(); pop = null; root.querySelector('.cal-it.sel')?.classList.remove('sel'); };
  const often = c => !c ? '' : ({ '* * *': 'Every day', '* * 1-5': 'Every weekday' }[c.split(' ').slice(2).join(' ')] || (/^\d+ \d+ \* \* \d$/.test(c) ? `Every ${['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'][c.slice(-1) % 7]}` : `Repeats (${c})`));
  function open(i, by) {
    shut(); pop = document.createElement('div'); pop.className = `cal-pop k-${i.kind}`; pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-label', i.title);
    const d = new Date(i.start), when = `${d.toLocaleDateString([], { weekday: 'long', day: 'numeric', month: 'long' })}, ${clock(d)}${i.end && i.kind !== 'reminder' && i.kind !== 'job' ? ` – ${clock(i.end)}` : ''}`, who = i.everybody ? [{ name: 'All agents' }] : i.people || [], m = i.minutes_of_it || {}, inv = i.invitation, name = n => (n || '').replace(/_/g, ' ');
    const list = (t, l, o) => l?.length ? `<h4>${t}</h4><${o || 'ul'}>${l.map(x => `<li>${esc(x)}</li>`).join('')}</${o || 'ul'}>` : '';
    pop.innerHTML = `<header><i></i><h3>${esc(i.title)}</h3><button type="button" class="x" data-p="x" aria-label="Close">×</button></header><p>${esc(when)}${i.times ? `, ${i.times} times this day` : ''}</p>${i.repeats ? `<p>${esc(often(i.repeats))}</p>` : ''}${i.status === 'missed' ? '<p>Nobody came to it.</p>' : ''}${inv ? `<div class="cal-inv"><p class="with-face">${AgentoodleFace.html({ name: inv.by }, 'small')}<b>${esc(name(inv.by))}</b> asks you to this meeting. ${{ open: 'You have not answered yet.', yes: 'You come.', no: 'You declined.' }[inv.answer] || ''}</p><p>${esc(inv.why).replace(/\n/g, '<br>')}</p>${list('To decide', inv.decide)}${inv.answer === 'open' ? `<p class="cal-small">${inv.sent ? `Sent to Telegram at ${clock(inv.sent)}.` : inv.not_sent ? 'Not sent to Telegram yet: it cannot be reached. It is tried again.' : ''}</p>` : ''}</div>` : ''}
      ${who.length ? `<h4>With</h4><div class="cal-who">${who.map(p => `<span${p.key && !p.gone ? ` data-who="${esc(p.key)}" role="button" tabindex="0"` : ''}>${AgentoodleFace.html({ key: p.key, name: p.name }, 'tiny')}${esc(p.name)}${p.gone ? ' (removed)' : ''}</span>`).join('')}</div>` : ''}${m.summary ? `<h4>What was said</h4><p>${esc(m.summary)}</p>` : ''}${list('Agreed', m.agreed)}${list('Still open', m.open)}${list('Seen differently', m.differing)}${i.kind === 'held' && m.summary ? '' : list('Agenda', i.agenda, 'ol')}${i.about ? `<h4>What is done</h4><p>${esc(i.about)}</p>` : ''}
      <div class="cal-acts">${inv?.answer === 'open' ? '<button type="button" class="cal-btn prime" data-p="yes">I come</button><button type="button" class="cal-btn" data-p="edit">Another time</button><button type="button" class="cal-btn bad" data-p="no">No</button>' : i.kind === 'meeting' ? `<button type="button" class="cal-btn prime" data-p="join">${svg(CAM)}${d - Date.now() > 15 * MIN ? 'Start now' : 'Join'}</button><button type="button" class="cal-btn" data-p="edit">Edit</button><button type="button" class="cal-btn bad" data-p="cancel">Cancel meeting</button>` : i.kind === 'held' ? '<button type="button" class="cal-btn" data-p="again">Meet again</button>' : `${i.kind === 'reminder' ? '<button type="button" class="cal-btn" data-p="change">Edit</button>' : '<a class="cal-btn" href="#/schedules">Open in Scheduled</a>'}<button type="button" class="cal-btn bad" data-p="stop">${i.repeats ? 'Stop it' : 'Cancel it'}</button>`}</div>`;
    document.body.append(pop); by?.classList.add('sel');
    const r = by?.getBoundingClientRect() || { left: innerWidth / 2, right: innerWidth / 2, top: 140 }, w = pop.offsetWidth, h = pop.offsetHeight;
    pop.style.left = `${Math.max(12, r.right + 8 + w < innerWidth ? r.right + 8 : r.left - w - 8 > 0 ? r.left - w - 8 : (innerWidth - w) / 2)}px`; pop.style.top = `${Math.max(12, Math.min(r.top, innerHeight - h - 12))}px`; pop.querySelector('.cal-acts .cal-btn')?.focus();
    pop.onclick = async e => {
      const what = e.target.closest('[data-p]')?.dataset.p; if (!what) return; if (what === 'x') return shut();
      try {
        if (what === 'join') { shut(); return await join(i.id); }
        if (what === 'yes' || what === 'no') await call(`/meetings/${i.id}/answer`, 'POST', { answer: what });
        if (what === 'edit') { shut(); return form({ ...i }); }
        if (what === 'again') { shut(); return form({ title: i.title, people: i.people, agenda: m.open?.length ? m.open : i.agenda, start: null }); }
        if (what === 'change') { shut(); return remind(i); }
        if (what === 'stop' && i.kind === 'reminder') { if (!await AgentoodleUI.confirm(`Cancel the reminder “${i.title}”?`, { confirmLabel: 'Cancel reminder', cancelLabel: 'Keep it' })) return; await call(`/reminders/${i.schedule}/cancel`, 'POST', {}); }
        else if (what === 'stop') { if (!await AgentoodleUI.confirm(`Stop “${i.title}”? It can be switched on again under Jobs, Scheduled.`)) return; await api(`/api/v1/schedules/${i.schedule}/disable`, { method: 'POST' }); }
        if (what === 'cancel') { const only = i.repeats ? await which('Cancel') : ''; if (only === null) return; if (!i.repeats && !await AgentoodleUI.confirm(`Cancel “${i.title}”?`, { confirmLabel: 'Cancel meeting', cancelLabel: 'Keep it' })) return; await call(`/meetings/${i.id}/cancel`, 'POST', only ? { only: i.start } : {}); }
        shut(); await load();
      } catch (x) { AgentoodleUI.toast?.(x.message, 'error'); }
    };
  }
  function which(verb) {                                    // one of a row, or the whole row. null: neither
    return new Promise(done => {
      const d = document.createElement('dialog'); d.className = 'cal-form'; d.style.width = 'min(380px, calc(100vw - 24px))';
      d.innerHTML = `<header><h3>It repeats</h3></header><div class="in"><button type="button" class="cal-btn" data-w="one">${verb} only this one</button><button type="button" class="cal-btn" data-w="all">${verb} all of them</button></div><footer><button type="button" class="cal-btn" data-w="">Back</button></footer>`;
      document.body.append(d); d.showModal(); let said = null; d.onclick = e => { const w = e.target.closest('[data-w]')?.dataset.w; if (w === undefined) return; said = w === 'one' ? true : w === 'all' ? false : null; d.close(); }; d.onclose = () => { d.remove(); done(said); };
    });
  }
  async function join(id) { await call(`/meetings/${id}/begin`, 'POST', {}); soon.gone?.(); await meet(); }
  async function meet() { location.hash = '#/agents'; await window.AgentoodleMeet?.look?.(); }

  // ------------------------------------------------------------------ a new one, or a change of one
  let staff = null, deps = null;
  async function form(i = {}, now = false) {
    try { [staff, deps] = await Promise.all([api('/api/v1/meetings/now').then(x => x.people), api('/api/v1/structure').catch(() => null)]); } catch (x) { return AgentoodleUI.toast?.(x.message, 'error'); }
    const old = i.id && i.kind === 'meeting', start = i.start ? new Date(i.start) : new Date(Math.ceil((Date.now() + 5 * MIN) / (30 * MIN)) * 30 * MIN), length = i.minutes || (i.end ? Math.round((new Date(i.end) - start) / MIN) : 30), all = !i.people?.length, day = start.getDay();
    const some = (list, v) => list.map(([k, t]) => `<option value="${esc(k)}"${String(k) === String(v) ? ' selected' : ''}>${esc(t)}</option>`).join(''), lengths = [15, 30, 45, 60, 90, 120]; if (!lengths.includes(length)) lengths.push(length);
    const row = !i.repeats ? '' : /\* \* \*$/.test(i.repeats) ? 'day' : /1-5$/.test(i.repeats) ? 'work' : /^\d+ \d+ \* \* \d$/.test(i.repeats) ? 'week' : i.repeats;
    const d = document.createElement('dialog'); d.className = 'cal-form';
    d.innerHTML = `<form method="dialog"><header><h3>${old ? 'Change meeting' : now ? 'Meet now' : 'New meeting'}</h3><button type="button" class="cal-btn" data-f="x">Close</button></header><div class="in">
      <label>Title<input name="title" maxlength="200" placeholder="Add title" value="${esc(i.title || '')}"${now ? '' : ' required'}></label>
      <fieldset><span>With</span><div class="cal-pick"><label><input type="checkbox" name="all"${all ? ' checked' : ''}>All agents</label>${staff.map(p => `<label><input type="checkbox" name="who" value="${esc(p.key)}"${!all && i.people.some(x => x.key === p.key) ? ' checked' : ''}>${esc(p.name)}</label>`).join('')}</div>${deps?.departments.length ? `<div class="cal-deps">${deps.departments.map(x => `<button type="button" class="cal-btn" data-f="dep" data-id="${esc(x.id)}">${esc(x.name)}</button>`).join('')}${deps.levels.map(l => `<button type="button" class="cal-btn" data-f="dep" data-level="${esc(l)}">${esc(l)}</button>`).join('')}</div>` : ''}</fieldset>
      ${now ? '' : `<div class="row"><label>Day<input type="date" name="day" value="${typed(start).slice(0, 10)}" required></label><label>Starts<input type="time" name="time" step="300" value="${typed(start).slice(11)}" required></label><label>Length<select name="minutes">${some(lengths.sort((a, b) => a - b).map(m => [m, m < 60 ? `${m} minutes` : `${m / 60} ${m === 60 ? 'hour' : 'hours'}`]), length)}</select></label></div>
      <div class="row"><label>Repeat<select name="repeats">${some([['', 'Does not repeat'], ['day', 'Every day'], ['work', 'Every weekday (Mon – Fri)'], ['week', 'Every week'], ...(row && !['day', 'work', 'week'].includes(row) ? [[row, often(row)]] : [])], row)}</select></label><label>Tell me before<select name="remind">${some([[5, '5 minutes'], [10, '10 minutes'], [15, '15 minutes'], [30, '30 minutes'], [60, '1 hour'], [0, 'Only when it begins']], i.remind ?? 15)}</select></label></div>`}
      <label>Agenda, one point on a line<textarea name="agenda" rows="4" placeholder="What is to be talked about">${esc((i.agenda || []).join('\n'))}</textarea></label><button type="button" class="link" data-f="suggest">Let Buddy suggest an agenda</button><p class="wrong" role="alert" hidden></p></div>
      <footer><button type="submit" class="cal-btn prime">${old ? 'Save' : now ? 'Start meeting' : 'Save'}</button></footer></form>`;
    const f = d.querySelector('form'), wrong = t => { const p = d.querySelector('.wrong'); p.textContent = t; p.hidden = !t; }, who = () => f.all.checked ? [] : [...f.querySelectorAll('[name=who]:checked')].map(x => x.value), points = () => f.agenda.value.split('\n').map(x => x.trim()).filter(Boolean);
    d.querySelector('[data-f=suggest]').textContent = `Let ${window.AgentoodleVoice?.v?.me?.name || 'the Overseer'} suggest an agenda`;
    f.addEventListener('change', e => { if (e.target.name === 'all' && e.target.checked) f.querySelectorAll('[name=who]').forEach(x => { x.checked = false; }); if (e.target.name === 'who') f.all.checked = !f.querySelector('[name=who]:checked'); });
    d.addEventListener('click', async e => {
      const what = e.target.closest('[data-f]')?.dataset.f; if (what === 'x') d.close(); if (what === 'dep') { const { id, level } = e.target.dataset, ins = new Set([id]); for (let n = 0; n !== ins.size;) { n = ins.size; deps.departments.forEach(x => ins.has(x.within) && ins.add(x.id)); } const those = new Set(deps.people.filter(p => level ? p.level === level : ins.has(p.department)).map(p => p.id)); f.querySelectorAll('[name=who]').forEach(x => { if (those.has(x.value)) x.checked = true; }); f.all.checked = !f.querySelector('[name=who]:checked'); return; } if (what !== 'suggest') return;
      const b = e.target, t = b.textContent; b.disabled = true; b.textContent = 'Thinking of an agenda…'; try { const got = await call('/agenda', 'POST', { title: f.elements.title.value, people: who() }); if (got.agenda.length) f.agenda.value = got.agenda.join('\n'); } catch (x) { wrong(x.message); } b.disabled = false; b.textContent = t;
    });
    f.addEventListener('submit', async e => {
      e.preventDefault(); wrong(''); const b = f.querySelector('[type=submit]'), v = n => f.elements[n]?.value; b.disabled = true;
      try {
        if (now) { await api('/api/v1/meetings', { method: 'POST', body: JSON.stringify({ topic: v('title').trim(), with: f.all.checked ? staff.map(p => p.key) : who(), agenda: points() }) }); d.close(); return await meet(); }
        const at = new Date(`${v('day')}T${v('time')}`), cron = { '': '', day: '* * *', work: '* * 1-5', week: `* * ${at.getDay()}` }, r = v('repeats'), body = { title: v('title').trim(), people: who(), starts_at: typed(at), minutes: Number(v('minutes')), remind: Number(v('remind')), agenda: points(), repeats: r in cron ? (r && `${at.getMinutes()} ${at.getHours()} ${cron[r]}`) : r };
        let got; if (!old) got = await call('/meetings', 'POST', body);
        else { const only = i.repeats && body.repeats === i.repeats.replace(/^\d+ \d+/, `${at.getMinutes()} ${at.getHours()}`) ? await which('Change') : false; if (only === null) { b.disabled = false; return; } if (only) { delete body.repeats; body.only = i.start; } got = await call(`/meetings/${i.id}`, 'PATCH', body); }
        d.close(); if (got.beside?.length) AgentoodleUI.toast?.(`At the same time: ${got.beside.map(x => x.title).join(', ')}`, 'info'); S.at = new Date(got.start); await load(true);
      } catch (x) { wrong(x.message); b.disabled = false; }
    });
    d.addEventListener('close', () => d.remove()); document.body.append(d); d.showModal(); f.elements.title.focus();
  }

  function remind(i = {}) {
    const old = i.schedule, start = i.start ? new Date(i.start) : new Date(Math.ceil((Date.now() + 5 * MIN) / (30 * MIN)) * 30 * MIN), kinds = [['', 'Once'], ['* * *', 'Every day'], ['* * 1-5', 'Every weekday (Mon – Fri)'], ['week', 'Every week']], row = !i.repeats ? '' : /\* \* \*$/.test(i.repeats) ? '* * *' : /1-5$/.test(i.repeats) ? '* * 1-5' : /^\d+ \d+ \* \* \d$/.test(i.repeats) ? 'week' : 'same';
    if (row === 'same') kinds.push(['same', often(i.repeats)]);
    const d = document.createElement('dialog'); d.className = 'cal-form'; d.style.width = 'min(460px, calc(100vw - 24px))';
    d.innerHTML = `<form method="dialog"><header><h3>${old ? 'Change reminder' : 'New reminder'}</h3><button type="button" class="cal-btn" data-f="x">Close</button></header><div class="in"><label>Remind me of<input name="title" maxlength="900" required placeholder="What" value="${esc(i.title || '')}"></label>
      <div class="row"><label>Day<input type="date" name="day" required value="${typed(start).slice(0, 10)}"></label><label>Time<input type="time" name="time" required value="${typed(start).slice(11)}"></label><label>Repeat<select name="repeats">${kinds.map(([k, t]) => `<option value="${k}"${k === row ? ' selected' : ''}>${esc(t)}</option>`).join('')}</select></label></div><p class="wrong" role="alert" hidden></p></div><footer><button type="submit" class="cal-btn prime">Save</button></footer></form>`;
    const f = d.querySelector('form'), v = n => f.elements[n].value; d.onclick = e => { if (e.target.closest('[data-f=x]')) d.close(); }; d.onclose = () => d.remove();
    f.onsubmit = async e => {
      e.preventDefault(); const b = f.querySelector('[type=submit]'), at = new Date(`${v('day')}T${v('time')}`), r = v('repeats'); b.disabled = true;
      const body = { message: v('title').trim(), when: typed(at), repeats: r === 'same' ? i.repeats : r && `${at.getMinutes()} ${at.getHours()} ${r === 'week' ? `* * ${at.getDay()}` : r}` };
      try { await call(old ? `/reminders/${old}` : '/reminders', old ? 'PUT' : 'POST', body); d.close(); S.off.delete('reminder'); S.at = at; await load(true); } catch (x) { const p = d.querySelector('.wrong'); p.textContent = x.message; p.hidden = false; b.disabled = false; }
    };
    document.body.append(d); d.showModal(); f.elements.title.focus();
  }

  // ------------------------------------------------------------------ the mouse: choose a time, move a meeting
  const minute = (day, y) => Math.max(0, Math.min(1425, Math.round((y - day.getBoundingClientRect().top) * 60 / HOUR / 15) * 15)), at = (day, m) => { const d = new Date(Number(day.dataset.day)); d.setHours(0, m, 0, 0); return d; };
  root.addEventListener('pointerdown', e => {
    if (e.button) return; const day = e.target.closest('.cal-day'), it = e.target.closest('.cal-it'); if (!day) return;
    const i = it && find(it.dataset.it), y = e.clientY, x = e.clientX; if (it && (i?.kind !== 'meeting' || i.status === 'missed') || !it && e.pointerType === 'touch') return;
    const grab = it ? y - it.getBoundingClientRect().top : 0, from = it ? 0 : Math.floor((y - day.getBoundingClientRect().top) * 60 / HOUR / 30) * 30; let box = null, to = null, where = day;
    const move = ev => {
      if (!S.drag && Math.hypot(ev.clientX - x, ev.clientY - y) < 6) return; S.drag = true;
      if (it) { where = [...root.querySelectorAll('.cal-day')].find(c => { const r = c.getBoundingClientRect(); return ev.clientX >= r.left && ev.clientX < r.right; }) || where; to = minute(where, ev.clientY - grab); if (it.parentElement !== where) where.append(it); it.classList.add('moves'); Object.assign(it.style, { top: `${to * HOUR / 60}px`, left: '2px', width: 'calc(100% - 9px)' }); it.querySelector('small').textContent = clock(at(where, to)); }
      else { to = Math.max(from + 15, minute(day, ev.clientY)); box ||= day.appendChild(Object.assign(document.createElement('div'), { className: 'cal-new' })); box.style.top = `${from * HOUR / 60}px`; box.style.height = `${(to - from) * HOUR / 60}px`; box.textContent = `${clock(at(day, from))} – ${clock(at(day, to))}`; }
    };
    const end = async ev => {
      removeEventListener('pointermove', move); removeEventListener('pointerup', end); removeEventListener('pointercancel', end); const moved = S.drag; S.drag = false; box?.remove();
      if (ev.type === 'pointercancel') { S.drawn = ''; return draw(); }
      if (!it) { shut(); return form({ start: at(day, from), minutes: moved ? to - from : 30 }); }
      if (!moved) return; S.moved = Date.now();
      try { const only = i.repeats ? await which('Move') : false; if (only !== null) await call(`/meetings/${i.id}`, 'PATCH', { starts_at: typed(at(where, to)), ...(only ? { only: i.start } : {}) }); } catch (x) { AgentoodleUI.toast?.(x.message, 'error'); }
      S.drawn = ''; draw(); load();
    };
    addEventListener('pointermove', move); addEventListener('pointerup', end); addEventListener('pointercancel', end); if (!it) e.preventDefault();
  });
  root.addEventListener('click', e => {
    if (S.moved && Date.now() - S.moved < 300) return; const it = e.target.closest('.cal-it'), go = e.target.closest('[data-go]'), kind = e.target.closest('[data-kind]'), what = e.target.closest('button[data-do]')?.dataset.do, cell = e.target.closest('[data-cell]');
    if (it) { const i = find(it.dataset.it); return i && open(i, it); } shut();
    if (go) { S.at = new Date(Number(go.dataset.go)); S.view = 'day'; keep(); return load(true); }
    if (kind) { const k = kind.dataset.kind; S.off.has(k) ? S.off.delete(k) : S.off.add(k); keep(); return draw(); }
    if (what === 'new') return form(); if (what === 'now') return form({}, true); if (what === 'remind') return remind(); if (what === 'today') { S.at = new Date(); return load(true); }
    if (what) { const s = what === 'on' ? 1 : -1; S.at = S.view === 'month' ? new Date(S.at.getFullYear(), S.at.getMonth() + s, 1) : plus(S.at, s * (S.view === 'day' ? 1 : 7)); return load(true); }
    if (cell) { const d = new Date(Number(cell.dataset.cell)); d.setHours(9); form({ start: d }); }
  });
  root.addEventListener('change', e => { if (e.target.dataset.do === 'view') { S.view = e.target.value; keep(); load(true); } });
  addEventListener('keydown', e => { if (e.key === 'Escape') shut(); }); addEventListener('pointerdown', e => { if (pop && !pop.contains(e.target) && !e.target.closest('.cal-it')) shut(); }, true);

  // ------------------------------------------------------------------ it begins in a moment: on whatever page the person is
  const away = new Set(); let note = null;
  async function soon() {
    let next; try { next = (await call('/soon')).find(m => !away.has(`${m.start}${m.in_minutes <= 0}`)); } catch { return; }
    if (!next || window.AgentoodleMeet?.state?.()) { note?.remove(); note = null; return; }
    const key = `${next.start}${next.in_minutes <= 0}`, line = next.in_minutes > 0 ? `Starts in ${next.in_minutes} ${next.in_minutes === 1 ? 'minute' : 'minutes'}` : 'Has begun, waits for you';
    if (note?.dataset.key !== key) { note?.remove(); note = document.createElement('div'); note.className = 'cal-soon'; note.setAttribute('role', 'alert'); note.dataset.key = key; note.innerHTML = `<b>${esc(next.title)}</b><p></p><div><button type="button" class="cal-btn prime">Join</button><button type="button" class="cal-btn">Later</button></div>`; document.body.append(note);
      const [yes, no] = note.querySelectorAll('button'); yes.onclick = () => join(next.id).catch(x => AgentoodleUI.toast?.(x.message, 'error')); no.onclick = () => { away.add(key); note.remove(); note = null; }; }
    note.querySelector('p').textContent = `${line} · ${people(next)}`;
  }
  soon.gone = () => { note?.remove(); note = null; };
  const here = () => location.hash.startsWith('#/calendar');
  async function route() { if (!here()) return shut(); const id = new URLSearchParams(location.hash.split('?')[1] || '').get('meeting'); if (id) { try { const m = await call(`/meetings/${id}`); S.at = new Date(m.start); await load(true); const b = [...root.querySelectorAll('.cal-it')].find(x => x.dataset.it.startsWith(id)); open(m, b); } catch { load(true); } history.replaceState(null, '', '#/calendar'); } else load(true); }
  addEventListener('hashchange', route); route(); soon(); setInterval(() => { if (!document.hidden && here() && !pop) load(); }, 20000); setInterval(soon, 20000);
  window.AgentoodleCalendar = { form, load };
})();
