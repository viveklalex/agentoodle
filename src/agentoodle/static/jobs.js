// ---------------------------------------------------------------------------
// Jobs: one live page for all work. Tiles, a square for every job, jobs over time, the board (to do, in progress, input needed, done, error)
// and the list with search over everything. Cards move by themselves the moment the platform saves that a job moved on.
// Depends on app.js helpers (api, escapeHtml, named, navigate) and the live line of chat.js (window event "agentoodle:live").
// ---------------------------------------------------------------------------
(() => {
  const esc = v => escapeHtml(named(v));
  const byId = id => document.getElementById(id);
  const here = () => currentRoute === 'jobs' && !document.hidden;
  const calm = matchMedia('(prefers-reduced-motion: reduce)');
  const COLUMNS = [['todo', 'To do'], ['doing', 'In progress'], ['input', 'Input needed'], ['done', 'Done'], ['error', 'Error']];
  // state → [name, colour, small drawing in the round icon]
  const RING = '<circle cx="8" cy="8" r="6.2" fill="none" stroke="currentColor" stroke-width="1.6"/>', FULL = '<circle cx="8" cy="8" r="7" fill="currentColor"/>';
  const cut = (d, extra = '') => `<path d="${d}" fill="none" stroke="var(--jb-on)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>${extra}`;
  const STATE = {
    running: ['Working', 'blue', RING + '<path class="jb-pie" d="M8 8V4.2A3.8 3.8 0 0 1 8 11.8Z" fill="currentColor"/>'],
    watching: ['On watch', 'cyan', RING + '<circle class="jb-pie" cx="8" cy="8" r="2.4" fill="currentColor"/>'],
    failing: ['Cannot see it', 'red', RING + '<path d="M8 4.8v4M8 11h0" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>'],
    queued: ['Waiting', 'muted', '<circle cx="8" cy="8" r="6.2" fill="none" stroke="currentColor" stroke-width="1.6" stroke-dasharray="2.2 2.6"/>'],
    planned: ['Planned', 'muted', RING], ready: ['Ready', 'muted', RING],
    off: ['Switched off', 'faint', RING + '<path d="M5.4 8h5.2" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>'],
    needs_you: ['Needs you', 'amber', FULL + cut('M8 4.4v4.2M8 11.4h0')], paused: ['Paused', 'amber', RING + '<path d="M6.4 5.8v4.4M9.6 5.8v4.4" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>'],
    finished: ['Done', 'violet', FULL + cut('M5 8.3l2.1 2.1L11 6.3')], stopped: ['Stopped', 'muted', FULL + cut('M5.4 8h5.2')], failed: ['Error', 'red', FULL + cut('M5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4')],
  };
  const SEEN = ['running', 'watching', 'queued', 'needs_you', 'finished', 'stopped', 'failed'];       // in the legend and the filters; the rest counts with its neighbour
  const LIKE = { planned: 'queued', ready: 'queued', paused: 'needs_you', failing: 'failed' };
  const group = c => LIKE[c.state] || c.state;
  const FROM = [['all', 'All'], ['you', 'You asked'], ['plan', 'Scheduled'], ['always', '24/7 and watches'], ['self', 'Background']];
  const from = c => c.kind === 'overseer' ? 'self' : ['watch', 'continuous'].includes(c.kind) ? 'always' : ['schedule', 'reminder', 'after', 'manual'].includes(c.kind) ? 'plan' : 'you';
  const TINT = { you: 's1', plan: 's4', always: 's3', self: 's7' };
  const HOURS = [[24, '24 hours'], [168, '7 days'], [720, '30 days']];
  const state = { data: null, hours: 24, from: 'all', filter: 'all', words: '', found: null, off: false, shown: { todo: 30, doing: 30, input: 30, done: 30, error: 30 }, rows: 25, now: new Map() };
  try { state.hours = Number(localStorage.getItem('jb.hours')) || 24; } catch { /* no storage */ }
  const cards = new Map();                                                           // card id → its element on the board

  const ms = t => t ? new Date(t).getTime() : 0;
  const lasts = s => s == null ? '' : s < 1 ? `${Math.round(s * 1000)} ms` : s < 60 ? `${s < 10 ? s.toFixed(1) : Math.floor(s)} s` : s < 3600 ? `${Math.floor(s / 60)} m ${Math.floor(s % 60)} s` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} m`;
  function near(t) {                                                                 // "in 3 h", "5 min ago"
    const s = (ms(t) - Date.now()) / 1000, a = Math.abs(s), n = a < 60 ? `${Math.floor(a)} s` : a < 3600 ? `${Math.floor(a / 60)} min` : a < 86400 ? `${Math.floor(a / 3600)} h` : `${Math.floor(a / 86400)} d`;
    return !t ? '' : s > 0 ? `in ${n}` : a < 5 ? 'just now' : `${n} ago`;
  }
  const icon = c => { const [name, , art] = STATE[c.state] || STATE.queued; return `<svg class="jb-state" viewBox="0 0 16 16" role="img" aria-label="${name}">${art}</svg>`; };
  const tone = c => (STATE[c.state] || STATE.queued)[1];
  const WHO = { You: '<path d="M8 8.2a2.6 2.6 0 1 0 0-5.2 2.6 2.6 0 0 0 0 5.2ZM3.4 13c.5-2.4 2.3-3.6 4.6-3.6s4.1 1.2 4.6 3.6"/>', other: '<path d="M8 2.6l1.5 3.9 3.9 1.5-3.9 1.5L8 13.4 6.5 9.5 2.6 8l3.9-1.5Z"/>' };

  // ------------------------------------------------------------------ what is shown
  const mine = () => (state.data?.cards || []).filter(c => state.from === 'all' || from(c) === state.from);
  const holds = c => !state.words || `${c.title} ${c.ref} ${c.label} ${c.words || ''} ${c.when || ''}`.toLowerCase().includes(state.words.toLowerCase());

  function face(c) {
    const now = state.now.get(c.id) || c.now, foot = c.column === 'doing' ? now || c.words : c.column === 'input' ? c.words : c.state === 'failed' ? c.words : c.state === 'planned' || c.state === 'off' ? c.when : c.column === 'todo' ? c.words : c.found;
    const time = c.state === 'running' ? `<time data-since="${c.started || c.created}">${lasts((Date.now() - ms(c.started || c.created)) / 1000)}</time>` : c.next ? `<time data-near="${c.next}">${near(c.next)}</time>`
      : c.state === 'watching' && c.last ? `<time data-near="${c.last}">${near(c.last)}</time>` : c.ended ? `<time data-near="${c.ended}">${near(c.ended)}</time>` : c.column === 'todo' && c.created && c.state === 'queued' ? `<time data-near="${c.created}">${near(c.created)}</time>` : '';
    return `<span class="jb-card-top"><span class="jb-ref">${esc(c.ref)}</span><span class="jb-who w-${TINT[from(c)]}" title="From ${esc(c.who || '')}"><svg viewBox="0 0 16 16">${c.who === 'You' ? WHO.You : WHO.other}</svg></span></span>
      <span class="jb-title">${icon(c)}<b>${esc(c.title)}</b></span>
      ${foot ? `<span class="jb-foot${c.state === 'running' ? ' live' : ''}">${esc(foot)}</span>` : ''}
      <span class="jb-chips"><span class="jb-chip"><i class="d-${TINT[from(c)]}"></i>${esc(c.label)}</span>${c.steps ? `<span class="jb-chip" title="Steps"><svg viewBox="0 0 16 16"><path d="M8 2l5 2.7v6.6L8 14l-5-2.7V4.7ZM3 4.7l5 2.8 5-2.8M8 7.5V14"/></svg>${c.steps}</span>` : ''}
        ${c.parts ? `<span class="jb-chip" title="Parts done">${c.parts_done}/${c.parts}</span>` : ''}${c.took != null ? `<span class="jb-took">${lasts(c.took)}</span>` : ''}${time}</span>`;
  }

  // ------------------------------------------------------------------ the board: cards keep their element, so that a move can be seen
  function board(move) {
    const all = mine().filter(holds), root = byId('jbBoard'), box = root.getBoundingClientRect(), still = !move || calm.matches || box.bottom < 0 || box.top > innerHeight;
    const was = new Map();
    if (!still) cards.forEach((el, id) => was.set(id, { at: (el.jbGhost || el).getBoundingClientRect(), column: el.dataset.column, html: el.innerHTML, tone: el.className }));
    const keep = new Set(), moved = [];
    for (const [key] of COLUMNS) {
      const list = root.querySelector(`[data-list="${key}"]`), here = all.filter(c => c.column === key), on = here.filter(c => c.state !== 'off'), off = here.length - on.length;
      const some = (state.off ? here : on).slice(0, state.shown[key]);
      root.querySelector(`[data-count="${key}"]`).textContent = on.length;
      some.forEach((c, i) => {
        let el = cards.get(c.id);
        if (!el) { el = document.createElement('button'); el.type = 'button'; el.dataset.card = c.id; cards.set(c.id, el); }
        const html = face(c);
        if (el.jbHtml !== html) { el.innerHTML = html; el.jbHtml = html; }
        el.className = `jb-card t-${tone(c)}${c.state === 'off' ? ' off' : ''}`; el.dataset.column = key;
        if (list.children[i] !== el) list.insertBefore(el, list.children[i] || null);
        keep.add(c.id); moved.push([c, el]);
      });
      const more = root.querySelector(`[data-more="${key}"]`), rest = (state.off ? here.length : on.length) - some.length;
      more.innerHTML = (rest > 0 ? `<button type="button" class="jb-more" data-jb-more="${key}">${rest} more</button>` : '') + (off ? `<button type="button" class="jb-more" data-jb-off>${state.off ? 'Hide' : 'Show'} ${off} switched off</button>` : '');
      root.querySelector(`[data-none="${key}"]`).hidden = !!some.length;
    }
    cards.forEach((el, id) => { if (!keep.has(id)) { el.remove(); cards.delete(id); } });
    if (still) return;
    let n = 0;
    for (const [c, el] of moved) {
      const old = was.get(c.id) || (c.plan && was.get(`plan:${c.plan}`)), to = el.getBoundingClientRect(), list = el.parentElement.getBoundingClientRect();
      if (to.top > list.bottom || to.bottom < list.top) continue;                    // below the fold of its column
      if (old && (old.column !== c.column || !was.has(c.id)) && n < 12) fly(el, old, to, n++ * 70);
      else if (!old) el.animate([{ opacity: 0, transform: 'scale(.92) translateY(-10px)' }, { opacity: 1, transform: 'none' }], { duration: 320, easing: 'cubic-bezier(.2,.9,.3,1.2)' });
      else if (old.column === c.column && Math.abs(old.at.top - to.top) > 1) el.animate([{ transform: `translateY(${old.at.top - to.top}px)` }, { transform: 'none' }], { duration: 420, easing: 'cubic-bezier(.3,.8,.3,1)' });
    }
  }
  function fly(el, old, to, delay) {                                                 // lifted off its column, tilted a little, across, and set down in the gap
    const ghost = document.createElement('div');
    ghost.className = `${el.className} jb-fly`; ghost.innerHTML = el.innerHTML; ghost.setAttribute('aria-hidden', 'true');
    Object.assign(ghost.style, { left: `${to.left}px`, top: `${to.top}px`, width: `${to.width}px`, height: `${to.height}px` });
    el.jbGhost?.remove(); el.jbGhost = ghost;                                        // it moves on while it is in the air: from there
    document.body.append(ghost); el.style.visibility = 'hidden';
    const x = old.at.left - to.left, y = old.at.top - to.top, tilt = x < 0 ? 2.5 : -2.5;
    ghost.animate([{ transform: `translate(${x}px,${y}px)` }, { transform: `translate(${x * .92}px,${y - 14}px) rotate(${tilt}deg) scale(1.040)`, offset: .18 }, { transform: `translate(${x * .1}px,${-8}px) rotate(${tilt * .6}deg) scale(1.040)`, offset: .78 }, { transform: 'none' }],
      { duration: 820, delay, easing: 'cubic-bezier(.45,.05,.25,1)', fill: 'backwards' }).finished.catch(() => {}).then(() => { ghost.remove(); if (el.jbGhost === ghost) { el.jbGhost = null; el.style.visibility = ''; } });
  }

  // ------------------------------------------------------------------ tiles, squares, bars
  const line = v => { const top = Math.max(1, ...v), p = v.map((n, i) => [i * 100 / (v.length - 1), 30 - 27 * n / top]), d = p.map(([x, y], i) => `${i ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`).join('');
    return `<svg class="jb-spark" viewBox="0 0 100 32" preserveAspectRatio="none" aria-hidden="true"><path class="area" d="${d}L100 32L0 32Z"/><path class="line" d="${d}"/></svg><i class="jb-dot" style="top:${(p[p.length - 1][1] / 32 * 100).toFixed(1)}%"></i>`; };
  function stretches(runs) {
    const n = state.hours === 24 ? 24 : 30, size = state.hours * 3600e3 / n, first = new Date().setMinutes(60, 0, 0) - n * size, out = Array.from({ length: n }, (_, i) => ({ at: first + i * size, to: first + (i + 1) * size, running: 0, finished: 0, stopped: 0, failed: 0, busy: 0 }));
    runs.forEach(c => {
      const a = ms(c.started || c.created), b = c.ended ? ms(c.ended) : c.column === 'doing' ? Date.now() : a, i = Math.floor((a - first) / size), g = group(c);
      if (out[i]) out[i][g in out[i] ? g : 'running'] += 1;
      for (let k = Math.max(0, i); k <= Math.min(n - 1, Math.floor((b - first) / size)); k++) out[k].busy += 1;
    });
    return out;
  }
  const clock = t => new Date(t).toLocaleString([], state.hours === 24 ? { hour: '2-digit', minute: '2-digit' } : { day: 'numeric', month: 'short', ...(state.hours === 168 ? { hour: '2-digit' } : {}) });
  function above() {
    const all = mine(), runs = all.filter(c => c.id.startsWith('run:')), is = s => all.filter(c => group(c) === s).length, time = stretches(runs);
    const over = runs.filter(c => c.ended), well = over.filter(c => c.state === 'finished').length, bad = over.filter(c => c.state === 'failed').length, working = all.filter(c => c.state === 'running').length, per = time.map(t => t.finished + t.stopped + t.failed + t.running);
    let sum = 0;
    const tile = (label, value, note, art) => `<article class="card jb-tile"><div><h3>${label}</h3><b>${value}</b><p>${note}</p></div><div class="jb-art">${art}</div></article>`;
    byId('jbTiles').innerHTML = tile('Working now', working, `${is('watching')} on watch · ${runs.filter(c => c.state === 'queued').length} waiting · room for ${state.data.places}`, line(time.map(t => t.busy)))
      + tile('Finished', over.length.toLocaleString(), `${well + bad ? `${Math.round(100 * well / (well + bad))}% went well` : 'Nothing yet'} · past ${HOURS.find(h => h[0] === state.hours)[1]}`, line(time.map((t, i) => sum += per[i])))
      + tile(state.hours === 24 ? 'Started per hour' : state.hours === 168 ? 'Started per 6 hours' : 'Started per day', per[per.length - 1], `Right now · peak ${Math.max(...per)}`, `<span class="jb-mini">${per.map(n => `<i style="height:${Math.max(4, 100 * n / Math.max(1, ...per))}%"></i>`).join('')}</span>`);
    byId('jbLegend').innerHTML = SEEN.map(s => `<button type="button" class="t-${STATE[s][1]}" data-jb-filter="${s}" aria-pressed="${state.filter === s}"><i class="g-${s}"></i>${STATE[s][0]} <b>${is(s)}</b></button>`).join('');
    const wall = byId('jbWall'), ids = new Set(), list = all.filter(c => c.state !== 'off').sort((a, b) => ms(a.created || a.last) - ms(b.created || b.last));
    list.forEach((c, i) => {
      let el = wall.children[i];
      if (!el || el.dataset.card !== c.id) {
        el = [...wall.children].find(x => x.dataset.card === c.id);
        if (!el) { el = document.createElement('button'); el.type = 'button'; el.dataset.card = c.id; el.tabIndex = -1; if (state.drawn && !calm.matches) el.animate([{ transform: 'scale(0)' }, { transform: 'none' }], { duration: 380, easing: 'cubic-bezier(.2,.9,.3,1.5)' }); }
        wall.insertBefore(el, wall.children[i] || null);
      }
      const look = `t-${tone(c)} g-${group(c)}${holds(c) && (state.filter === 'all' || group(c) === state.filter) ? '' : ' dim'}`;
      if (el.className !== look) el.className = look;
      el.dataset.tip = `${c.title}\n${STATE[c.state][0]}${c.took != null ? ` · ${lasts(c.took)}` : ''}${c.ended ? ` · ${near(c.ended)}` : ''}`; ids.add(c.id);
    });
    [...wall.children].forEach(el => { if (!ids.has(el.dataset.card)) el.remove(); });
    const top = Math.max(4, ...per), step = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find(s => top / s <= 4) || Math.ceil(top / 4), roof = Math.ceil(top / step) * step;
    byId('jbBars').innerHTML = `<div class="jb-grid">${Array.from({ length: roof / step + 1 }, (_, i) => `<span style="bottom:${100 * i * step / roof}%">${i * step}</span>`).join('')}</div>
      <div class="jb-plot">${time.map((t, i) => `<div class="jb-bar" tabindex="0" data-tip="${esc(`${clock(t.at)} – ${clock(t.to)}\n${per[i]} started${t.finished ? `\n${t.finished} done` : ''}${t.stopped ? `\n${t.stopped} stopped` : ''}${t.failed ? `\n${t.failed} with an error` : ''}${t.running ? `\n${t.running} not over` : ''}`)}">${['failed', 'stopped', 'running', 'finished'].filter(s => t[s]).map(s => `<i class="t-${STATE[s][1]} g-${s}" style="height:${100 * t[s] / roof}%"></i>`).join('')}</div>`).join('')}</div>
      <div class="jb-times">${time.filter((_, i) => i % Math.ceil(time.length / 6) === 0).map(t => `<span>${clock(t.at)}</span>`).join('')}</div>`;
    byId('jbFrom').innerHTML = FROM.map(([k, l]) => `<button type="button" data-jb-from="${k}" class="${state.from === k ? 'active' : ''}" aria-pressed="${state.from === k}">${l} <b>${k === 'all' ? state.data.cards.length : state.data.cards.filter(c => from(c) === k).length}</b></button>`).join('');
  }

  // ------------------------------------------------------------------ the list
  function table() {
    const all = (state.found || mine()).filter(c => state.found ? state.from === 'all' || from(c) === state.from : holds(c)), of = s => all.filter(c => group(c) === s).length, rows = all.filter(c => state.filter === 'all' || group(c) === state.filter)
      .sort((a, b) => ms(b.started || b.created || b.last) - ms(a.started || a.created || a.last));
    byId('jbFilters').innerHTML = [['all', 'All', all.length], ...[...SEEN, 'off'].map(s => [s, STATE[s][0], of(s)])].map(([k, l, n]) => `<button type="button" data-jb-filter="${k}" aria-pressed="${state.filter === k}">${l} <b>${n.toLocaleString()}</b></button>`).join('');
    byId('jbRows').innerHTML = rows.slice(0, state.rows).map(c => `<tr data-card="${esc(c.id)}" class="t-${tone(c)}"><td>${c.started || c.created ? new Date(c.started || c.created).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '–'}</td>
      <td class="jb-ref">${esc(c.ref)}</td><td class="jb-name"><button type="button" data-card="${esc(c.id)}">${esc(c.title)}</button></td><td>${esc(c.label)}</td><td class="num">${c.took != null ? lasts(c.took) : c.runs ? `${c.runs} runs` : ''}</td><td class="num">${c.steps || ''}</td>
      <td><span class="jb-is">${icon(c)}${STATE[c.state][0]}</span></td><td class="jb-do">${c.state === 'running' || (c.state === 'queued' && c.id.startsWith('run:')) ? `<button type="button" class="small-button" data-jb-stop="${esc(c.id.slice(4))}">Stop</button>` : c.id.startsWith('plan:') ? `<button type="button" class="small-button" data-jb-run="${esc(c.id.slice(5))}">Run now</button>` : ''}</td></tr>`).join('')
      || `<tr><td colspan="8" class="empty-note">${state.words ? 'No job has these words.' : 'Nothing here.'}</td></tr>`;
    byId('jbAllRows').innerHTML = rows.length > state.rows ? `<button type="button" class="jb-more" data-jb-rows>${(rows.length - state.rows).toLocaleString()} more</button>` : '';
  }

  // ------------------------------------------------------------------ the page
  function shell() {
    byId('jbRoot').innerHTML = `
      <div class="jb-tools"><label class="jb-search"><svg viewBox="0 0 16 16"><path d="M7 12.2A5.2 5.2 0 1 0 7 1.8a5.2 5.2 0 0 0 0 10.4ZM11 11l3.4 3.4"/></svg><input id="jbSearch" class="jb-find" type="search" placeholder="Search all jobs…" aria-label="Search all jobs" autocomplete="off"></label>
        <div id="jbFrom" class="jb-pills" role="group" aria-label="Where the jobs come from"></div>
        <div class="seg" id="jbHours" role="group" aria-label="Time shown">${HOURS.map(([h, l]) => `<button type="button" data-jb-hours="${h}">${l}</button>`).join('')}</div></div>
      <div class="jb-page"><div class="jb-side"><div id="jbTiles" class="jb-tiles"></div>
        <article class="card jb-all"><header><h3>All jobs</h3><div id="jbLegend" class="jb-legend"></div></header><div id="jbWall" class="jb-wall"></div></article>
        <article class="card jb-time"><header><h3>Jobs started</h3></header><div id="jbBars" class="jb-bars"></div></article></div>
      <div id="jbBoard" class="jb-board">${COLUMNS.map(([k, l]) => `<section class="jb-col c-${k}" aria-label="${l}"><header><svg class="jb-state" viewBox="0 0 16 16" aria-hidden="true">${STATE[{ todo: 'planned', doing: 'running', input: 'needs_you', done: 'finished', error: 'failed' }[k]][2]}</svg><h3>${l}</h3><span data-count="${k}">0</span>${k === 'todo' ? '<button type="button" class="jb-add" data-jb-new title="New job: say it in the chat" aria-label="New job: say it in the chat">+</button>' : ''}</header>
        <div class="jb-list" data-scroll="${k}"><div data-list="${k}"></div><p data-none="${k}" hidden>${{ todo: 'Nothing planned', doing: 'Nothing runs', input: 'Nothing needs you', done: 'Nothing finished in this time', error: 'No errors' }[k]}</p><div data-more="${k}"></div></div></section>`).join('')}</div>
      <section class="jb-table"><div id="jbFilters" class="jb-pills" role="group" aria-label="State"></div><article class="card flush"><div class="table-wrap"><table class="data-table"><thead><tr><th>Started</th><th>ID</th><th>Job</th><th>Kind</th><th class="num">Took</th><th class="num">Steps</th><th>State</th><th></th></tr></thead><tbody id="jbRows"></tbody></table></div><div id="jbAllRows"></div></article></section></div>`;
    let wait;
    byId('jbSearch').addEventListener('input', e => {
      state.words = e.target.value.trim(); state.rows = 25; state.found = null; draw(false); clearTimeout(wait);
      if (state.words.length > 1) wait = setTimeout(async () => { const w = state.words; try { const got = await api(`/api/v1/jobs/search?q=${encodeURIComponent(w)}`); if (w === state.words) { const has = new Set(got.map(c => c.id)); state.found = [...got, ...state.data.cards.filter(c => holds(c) && !has.has(c.id))]; table(); } } catch { /* what is on the page was searched */ } }, 180);
    });
    byId('jbBoard').querySelectorAll('[data-scroll]').forEach(l => l.addEventListener('scroll', () => { const k = l.dataset.scroll; if (l.scrollTop + l.clientHeight > l.scrollHeight - 200 && byId('jbBoard').querySelector(`[data-jb-more="${k}"]`)) { state.shown[k] += 30; board(false); } }, { passive: true }));
  }
  function draw(move) {
    byId('jbHours').querySelectorAll('button').forEach(b => { const on = Number(b.dataset.jbHours) === state.hours; b.classList.toggle('active', on); b.setAttribute('aria-pressed', on); });
    above(); board(move && state.drawn); table(); state.drawn = true;
  }
  let busy = false, again = false, timer;
  async function refresh() {
    const root = byId('jbRoot');
    if (!root) return;
    if (!root.firstChild) shell();
    if (busy) { again = true; return; }
    busy = true; clearTimeout(timer);
    try {
      const got = await api(`/api/v1/jobs/board?hours=${state.hours}`);
      state.data = got; root.querySelector(':scope > .widget-error')?.remove();
      const there = new Set(got.cards.filter(c => c.column === 'doing').map(c => c.id));
      [...state.now.keys()].forEach(k => { if (!there.has(k)) state.now.delete(k); });
      draw(true);
    } catch (e) { root.querySelector(':scope > .widget-error')?.remove(); root.insertAdjacentHTML('afterbegin', `<p class="widget-error">${esc(e.message)}</p>`); }
    busy = false;
    if (again) { again = false; return refresh(); }
    timer = setTimeout(() => here() && refresh(), 30000);                            // the live line tells every move at once; this is for the hours moving on, and for a line that is cut
  }

  // ------------------------------------------------------------------ live
  let soon = 0;
  window.addEventListener('agentoodle:live', ({ detail: m }) => {
    if (m.k === 'all') return Object.entries(m.jobs).forEach(([j, items]) => { const s = items.filter(i => i.k === 'step').pop(); if (s) state.now.set(`run:${j}`, s.t); });
    if (m.k === 'step') {
      state.now.set(`run:${m.j}`, m.t);
      const el = here() && cards.get(`run:${m.j}`), foot = el && el.querySelector('.jb-foot.live');
      if (foot) { foot.textContent = m.t; if (!calm.matches) foot.animate([{ opacity: .2, transform: 'translateY(4px)' }, { opacity: 1, transform: 'none' }], { duration: 220 }); }
    } else if (m.k === 'board' && here() && !soon) soon = setTimeout(() => { soon = 0; refresh(); }, 40);
  });
  setInterval(() => {
    if (!here()) return;
    byId('jbBoard')?.querySelectorAll('[data-since]').forEach(t => { t.textContent = lasts((Date.now() - ms(t.dataset.since)) / 1000); });
    byId('jbBoard')?.querySelectorAll('[data-near]').forEach(t => { const s = near(t.dataset.near); if (t.textContent !== s) t.textContent = s; });
  }, 1000);
  document.addEventListener('visibilitychange', () => here() && refresh());

  // ------------------------------------------------------------------ the hand
  async function press(b, path) { b.disabled = true; try { await api(path, { method: 'POST' }); refresh(); } catch (e) { b.disabled = false; b.textContent = e.message; } }
  byId('jbRoot').addEventListener('click', e => {
    const b = e.target.closest('button,tr[data-card]'), d = b?.dataset;
    if (!d) return;
    if (d.jbStop) return press(b, `/api/v1/tasks/${d.jbStop}/stop`);
    if (d.jbRun) return press(b, `/api/v1/jobs/${d.jbRun}/run`);
    if (d.card) return window.AgentoodleExecutions?.openCard(d.card);
    if (d.jbHours) { state.hours = Number(d.jbHours); try { localStorage.setItem('jb.hours', state.hours); } catch { /* no storage */ } state.drawn = false; return refresh(); }
    if (d.jbFrom) { state.from = d.jbFrom; return draw(false); }
    if (d.jbFilter) { state.filter = state.filter === d.jbFilter ? 'all' : d.jbFilter; state.rows = 25; above(); return table(); }
    if (d.jbMore) { state.shown[d.jbMore] += 30; return board(false); }
    if ('jbOff' in d) { state.off = !state.off; return board(false); }
    if ('jbRows' in d) { state.rows += 100; return table(); }
    if ('jbNew' in d) { navigate('home'); setTimeout(() => byId('chatInput')?.focus(), 60); }
  });
  const tip = Object.assign(document.createElement('div'), { className: 'jb-tip', hidden: true });
  document.body.append(tip);
  const point = e => {
    const t = e.target.closest?.('#jbRoot [data-tip]');
    tip.hidden = !t;
    if (!t) return;
    const at = t.getBoundingClientRect();
    tip.textContent = t.dataset.tip;
    tip.style.left = `${Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8, at.left + at.width / 2 - tip.offsetWidth / 2))}px`;
    tip.style.top = `${at.top - tip.offsetHeight - 8 > 4 ? at.top - tip.offsetHeight - 8 : at.bottom + 8}px`;
  };
  byId('jbRoot').addEventListener('pointerover', point); byId('jbRoot').addEventListener('focusin', point);
  byId('jbRoot').addEventListener('pointerleave', () => { tip.hidden = true; }); addEventListener('scroll', () => { tip.hidden = true; }, { passive: true, capture: true });

  function linked() { const card = /^#\/jobs\?/.test(location.hash) && new URLSearchParams(location.hash.split('?')[1]).get('open'); if (card) window.AgentoodleExecutions?.openCard(card); }
  window.addEventListener('hashchange', linked);
  window.AgentoodleJobs = { refresh };
  if (/^#\/(jobs|executions|deliveries)/.test(location.hash)) { refresh(); if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', linked); else linked(); }        // app.js chose the page before this was loaded
})();
