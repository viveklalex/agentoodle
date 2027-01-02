// Rooms: where the agents write to each other and the person reads along and writes (overseer/rooms.py). Rooms on the left, what is written in the middle, who is there, what was decided and the jobs on the right.
(() => {
  const root = document.getElementById('rooms'); if (!root) return;
  const { call, esc } = window.AgentoodleVoice, md = t => window.AgentoodleChat?.markdown?.(t) ?? esc(t), P = '/api/v1/rooms';
  const S = { rooms: [], id: localStorage.getItem('agentoodle.room') || '', room: null, thread: null, older: [], found: null, near: null, drafts: {}, drawn: {} };
  const GROUPS = [['Rooms', r => ['main', 'leaders'].includes(r.kind)], ['Departments', r => r.kind === 'department'], ['Topics', r => r.kind === 'topic'], ['Personal', r => r.kind === 'personal']];
  const here = () => location.hash.startsWith('#/rooms'), bare = t => String(t || '').toLowerCase().replace(/[_-]+/g, ' ').trim(), toast = (t, k = 'error') => AgentoodleUI.toast?.(t, k);
  const clock = t => { const d = new Date(t), now = new Date(), day = d.toDateString() === now.toDateString() ? '' : `${d.toLocaleDateString([], { day: 'numeric', month: 'short' })} `; return day + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }); };
  const hue = (key, name) => S.room?.people.find(p => p.key === key)?.hue ?? (key === 'person' ? 250 : [...name].reduce((n, c) => (n * 31 + c.charCodeAt(0)) % 360, 7));
  const face = (key, name, more = '') => `<span class="mr-face small" style="--h:${Number(hue(key, name))}" aria-hidden="true"${more}>${esc((name || '?').replace(/_/g, ' ').trim()[0]?.toUpperCase() || '?')}</span>`;
  const whom = (key, name) => ['person', 'overseer'].includes(key) ? `<b>${key === 'person' ? 'You' : esc(name)}</b>` : `<button type="button" class="rm-name" data-who="${esc(key)}">${esc(name)}</button>`;
  const set = (at, html) => { const el = root.querySelector(at); if (!el || S.drawn[at] === html && el.innerHTML) return false; S.drawn[at] = html; el.innerHTML = html; return true; };

  // ------------------------------------------------------------------ what is written
  const sign = () => [...(S.room?.people || []).flatMap(p => [p.name, p.position]), 'all', 'everybody', ...S.rooms.filter(r => r.kind === 'department').map(r => r.name)].filter(Boolean).sort((a, b) => b.length - a.length);
  function tags(html) {                                    // whom it is meant for stands out; only in the words, never inside a link or a tag
    const some = sign().map(n => n.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/[ _-]/g, '[ _-]')); if (!some.length) return html;
    const box = document.createElement('div'); box.innerHTML = html; const at = new RegExp(`(^|[^\\w@./])@(${some.join('|')})(?![\\w])`, 'gi'), walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT), nodes = [];
    while (walk.nextNode()) if (!walk.currentNode.parentElement.closest('code,pre,a')) nodes.push(walk.currentNode);
    nodes.forEach(n => { const t = esc(n.data).replace(at, '$1<span class="rm-at">@$2</span>'); if (t !== esc(n.data)) { const s = document.createElement('span'); s.innerHTML = t; n.replaceWith(...s.childNodes); } });
    return box.innerHTML;
  }
  const STATE = j => S.room.jobs.find(x => x.id === j.task_id);
  function body(w) {
    const d = w.decided, gone = d && S.room.decided.find(x => x.number === w.number)?.over, waits = d?.for_the_person && !w.answer && !gone;
    return `${w.of_job ? `<a class="rm-from" href="#/jobs?open=run:${esc(w.of_job.id)}">What came of: ${esc(w.of_job.title)}</a>` : ''}${w.from ? `<button type="button" class="rm-from" data-go="${esc(w.from.room)}">Passed on from #${esc(w.from.name)}</button>` : ''}
      ${d ? `<div class="rm-decided${gone ? ' over' : ''}"><h5>${gone ? 'Decision, replaced since' : 'Decision'}</h5><dl>${[['What', d.what], ['Why', d.why], ['Who', (d.who || []).join(', ')], ['Next', d.next], ['For you', d.for_the_person]].filter(x => x[1]).map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('')}</dl>
        ${waits ? `<footer><button type="button" class="button primary" data-yes="${w.number}">Yes, do it</button><button type="button" class="button ghost" data-no="${w.number}">No</button></footer>` : w.answer ? `<p class="rm-said">You said ${esc(w.answer)}.</p>` : ''}</div>` : `<div class="rm-text">${tags(md(w.text))}</div>`}
      ${(w.unknown || []).length ? `<p class="rm-note">Nobody is called ${w.unknown.map(n => `@${esc(n)}`).join(', ')}.</p>` : ''}
      ${(w.absent || []).length ? `<p class="rm-note">${esc(w.absent.join(', '))} ${w.absent.length > 1 ? 'are' : 'is'} not in this room. <button type="button" class="rm-link" data-let="${esc(w.absent.join('|'))}">Let in</button></p>` : ''}
      ${(w.begun || []).map(j => `<a class="rm-job" href="#/jobs?open=run:${esc(j.task_id)}"><b>Job</b> ${esc(STATE(j)?.title || j.task)}<small>${esc([STATE(j)?.state, j.by].filter(Boolean).join(', '))}</small></a>`).join('')}`;
  }
  function word(w, thread = false) {
    const all = S.room.words.filter(x => x.thread === w.number), last = all[all.length - 1], p = S.room.people.find(x => x.key === w.key);
    return `<article class="rm-word" data-n="${w.number}">${face(w.key, w.name)}<div><header>${whom(w.key, w.name)}<small>${esc([p?.position, clock(w.at)].filter(Boolean).join(' · '))}</small>${thread || S.room.closed ? '' : `<button type="button" class="rm-reply" data-thread="${w.number}">Reply</button>`}</header>${body(w)}
      ${!thread && all.length ? `<button type="button" class="rm-link" data-thread="${w.number}">${all.length} ${all.length > 1 ? 'replies' : 'reply'}, last one ${esc(clock(last.at))}</button>` : ''}</div></article>`;
  }

  // ------------------------------------------------------------------ how it looks
  function frame() {
    if (root.querySelector('.rm-side')) return;
    root.innerHTML = `<aside class="rm-side" aria-label="Rooms"><input type="search" placeholder="Search in rooms" aria-label="Search in rooms" data-seek><div class="rm-list"></div><button type="button" class="button ghost block" data-do="new">New room</button></aside>
      <section class="rm-mid"><header class="rm-top"></header><div class="rm-words" tabindex="0" aria-live="polite" aria-label="What is written"></div><div class="rm-busy" role="status"></div><form class="rm-write" data-write="0"><div class="rm-pick" hidden></div><textarea rows="1" aria-label="Write in this room"></textarea><button type="submit" class="button primary">Send</button></form></section>
      <aside class="rm-more" aria-label="In this room"></aside>`;
  }
  function list() {
    const open = S.rooms.filter(r => !r.closed), shut = S.rooms.filter(r => r.closed), one = r => `<button type="button" class="rm-room${r.id === S.id ? ' on' : ''}${r.new ? ' new' : ''}" data-go="${esc(r.id)}"${r.id === S.id ? ' aria-current="true"' : ''} title="${esc(r.about)}"><i>${r.kind === 'personal' ? '•' : '#'}</i><span>${esc(r.name)}</span>${r.new ? `<em aria-label="${r.new} new">${r.new}</em>` : ''}</button>`;
    set('.rm-list', S.found ? `<h4>Found (${S.found.length})</h4>${S.found.map(f => `<button type="button" class="rm-hit" data-go="${esc(f.room_id)}" data-at="${f.number}" data-in="${f.thread || ''}"><b>${esc(f.name)}</b> <small>#${esc(f.room)}, ${esc(clock(f.at))}</small><span>${esc(f.text)}</span></button>`).join('') || '<p class="muted small">Nothing with these words.</p>'}`
      : GROUPS.map(([t, is]) => { const some = open.filter(is); return some.length ? `<h4>${t}</h4>${some.map(one).join('')}` : ''; }).join('') + (shut.length ? `<details${shut.some(r => r.id === S.id) ? ' open' : ''}><summary>Closed (${shut.length})</summary>${shut.map(one).join('')}</details>` : ''));
    const n = open.reduce((x, r) => x + r.new, 0), b = document.getElementById('navRoomsBadge'); if (b) { b.hidden = !n; b.textContent = n; }
  }
  function draw(jump) {
    frame(); list(); const r = S.room; root.classList.toggle('none', !r); if (!r) return;
    const own = ['topic', 'personal'].includes(r.kind);
    set('.rm-top', `<button type="button" class="rm-back" data-do="back" aria-label="All rooms">‹</button><h3>${r.kind === 'personal' ? '' : '# '}${esc(r.name)}</h3><p>${esc(r.about)}</p>${r.closed ? (own ? '<button type="button" class="button ghost" data-do="reopen">Open again</button><button type="button" class="button ghost danger" data-do="forget">Delete</button>' : '<span class="muted small">closed</span>')
      : `<button type="button" class="button ghost" data-do="meet">Meeting</button><button type="button" class="button ghost" data-do="job">New job</button><button type="button" class="button ghost" data-do="members">Members</button>${own ? '<button type="button" class="button ghost" data-do="change">Change</button>' : ''}`}`);
    const box = root.querySelector('.rm-words'), down = jump || box.scrollHeight - box.scrollTop - box.clientHeight < 90, was = box.scrollHeight, top = box.scrollTop, roots = r.words.filter(w => !w.thread);
    const fresh = set('.rm-words', `${r.more ? '<button type="button" class="button ghost rm-older" data-do="older">Earlier</button>' : ''}${roots.map(w => word(w)).join('') || `<p class="rm-empty">${r.people.length ? 'Nothing was written here yet. Write something, and who has something to say answers.' : 'Only you are in here. Let somebody in under Members, or keep your own notes.'}</p>`}`);
    if (fresh) box.scrollTop = jump === 'older' ? box.scrollHeight - was + top : down ? box.scrollHeight : top;
    root.querySelector('.rm-busy').textContent = r.busy ? 'The others read it …' : '';
    const f = root.querySelector('.rm-mid .rm-write'); f.hidden = r.closed; f.querySelector('textarea').placeholder = `Write in ${r.kind === 'personal' ? '' : '#'}${r.name}. @ for one agent, a department or everybody`;
    side();
  }
  function side() {
    const r = S.room, el = root.querySelector('.rm-more'), t = S.thread && r.words.find(w => w.number === S.thread);
    if (t) {
      if (!el.querySelector('.rm-thread') || el.dataset.t !== String(S.thread)) { S.drawn['.rm-thread'] = ''; S.drawn['.rm-more'] = ''; el.dataset.t = S.thread; el.innerHTML = `<header class="rm-h"><h4>Thread</h4><button type="button" class="icon-button" data-do="shut" aria-label="Close the thread">×</button></header><div class="rm-thread"></div>${r.closed ? '' : `<form class="rm-write" data-write="${S.thread}"><div class="rm-pick" hidden></div><textarea rows="1" aria-label="Answer in this thread" placeholder="Answer here"></textarea><button type="submit" class="button primary">Send</button></form>`}`; }
      const box = el.querySelector('.rm-thread'); if (set('.rm-thread', [t, ...r.words.filter(w => w.thread === t.number)].map(w => word(w, true)).join(''))) box.scrollTop = box.scrollHeight; root.classList.add('threaded'); return;
    }
    S.thread = null; delete el.dataset.t; root.classList.remove('threaded');
    set('.rm-more', `<h4>In this room</h4><ul class="rm-people"><li>${face('person', 'You')}<span><b>You</b></span></li>${r.people.map(p => `<li>${face(p.key, p.name)}<span>${whom(p.key, p.name)}<small>${esc([p.position, p.leads && 'leads', p.key !== 'overseer' && (p.active ? 'at work' : 'free')].filter(Boolean).join(', '))}</small></span></li>`).join('')}</ul>
      ${r.decided.length ? `<h4>Decided here</h4><ul class="rm-rows">${r.decided.map(d => `<li><button type="button" data-at="${d.number}" data-in="${d.thread || ''}" class="${d.over ? 'over' : ''}">${esc(d.what)}<small>${esc(clock(d.at))}${d.over ? ', replaced since' : d.for_the_person && !d.answer ? ', <b>waits for you</b>'.replace(/<\/?b>/g, '') : d.answer ? `, you said ${d.answer}` : ''}</small></button></li>`).join('')}</ul>` : ''}
      ${r.jobs.length ? `<h4>Jobs from here</h4><ul class="rm-rows">${r.jobs.map(j => `<li><a href="#/jobs?open=run:${esc(j.id)}">${esc(j.title)}<small>${esc([j.state, j.by].filter(Boolean).join(', '))}</small></a></li>`).join('')}</ul>` : ''}`);
  }

  // ------------------------------------------------------------------ fetching it
  let looking = null, again = false;
  async function look(jump) {
    if (looking) { again = true; return looking; }
    looking = (async () => {
      try {
        S.rooms = await call(P);
        if (!here()) return frame(), list();
        if (!S.rooms.some(r => r.id === S.id)) S.id = S.rooms.find(r => !r.closed)?.id || '';
        if (S.id) {
          const got = await call(`${P}/${S.id}`); if (got.id !== S.id) return;
          const first = got.words.length ? Math.min(...got.words.filter(w => !w.thread).map(w => w.number)) : Infinity, old = S.older.filter(w => (w.thread || w.number) < first);
          S.room = { ...got, words: [...old, ...got.words], more: old.length ? S.olderMore : got.more };
          draw(jump); const last = Math.max(0, ...got.words.map(w => w.number));
          if (!document.hidden && last > got.read_to) { await call(`${P}/${S.id}/seen`, 'POST', { to: last }); const r = S.rooms.find(x => x.id === S.id); if (r) r.new = 0; list(); }
        } else { S.room = null; draw(); }
      } catch (e) { if (here() && !S.room) { frame(); root.querySelector('.rm-words').innerHTML = `<p class="rm-empty">${esc(e.message)}</p>`; } } finally { looking = null; if (again) { again = false; look(); } }
    })();
    return looking;
  }
  async function go(id, at, inside) {
    root.classList.add('inside');
    if (id && id !== S.id) { keep(); S.id = id; S.room = null; S.older = []; S.thread = null; S.drawn = {}; root.innerHTML = ''; localStorage.setItem('agentoodle.room', id); }
    if (looking) await looking; await look(true); mine();
    if (at) { const first = Number(inside) || at; while (S.room?.more && !S.room.words.some(w => w.number === first)) await older(); if (inside) { S.thread = first; side(); }
      const el = root.querySelector(`.rm-thread [data-n="${at}"]`) || root.querySelector(`.rm-words [data-n="${first}"]`); el?.scrollIntoView({ block: 'center' }); el?.classList.add('hit'); setTimeout(() => el?.classList.remove('hit'), 2500); }
  }
  async function older() {
    const first = Math.min(...S.room.words.filter(w => !w.thread).map(w => w.number)), got = await call(`${P}/${S.id}?before=${first}`);
    S.older = [...got.words, ...S.older.filter(w => !got.words.some(x => x.number === w.number)), ...S.room.words.filter(w => (w.thread || w.number) >= first && !S.older.some(x => x.number === w.number))]; S.olderMore = got.more; S.room = { ...S.room, words: S.older.slice(), more: got.more }; draw('older');
  }

  // ------------------------------------------------------------------ writing
  const keep = () => { const t = root.querySelector('.rm-mid textarea'); if (t && S.id) S.drafts[S.id] = t.value; };
  const mine = () => { const t = root.querySelector('.rm-mid textarea'); if (t && S.drafts[S.id] && !t.value) { t.value = S.drafts[S.id]; grow(t); } };
  const grow = t => { t.style.height = 'auto'; t.style.height = `${Math.min(t.scrollHeight + 2, 190)}px`; };
  async function send(f) {
    const t = f.querySelector('textarea'), text = t.value.trim(), n = Number(f.dataset.write), b = f.querySelector('[type=submit]'); if (!text || b.disabled) return;
    b.disabled = true; try { await call(`${P}/${S.id}/words`, 'POST', { text, ...(n ? { answers: n } : {}) }); t.value = ''; if (!n) delete S.drafts[S.id]; grow(t); await look(!n || undefined); } catch (e) { toast(e.message); } finally { b.disabled = false; t.focus(); }
  }
  function pick(t) {                                       // @ and the first letters: who can be meant
    const box = t.closest('form').querySelector('.rm-pick'), m = t.value.slice(0, t.selectionStart).match(/(?:^|[^\w@./])@([\w .-]{0,40})$/); S.near = null; if (!m) { box.hidden = true; return; }
    const s = bare(m[1]), some = [...(S.room?.people || []).map(p => [p.name, p.position]), ...S.rooms.filter(r => r.kind === 'department' && !r.closed).map(r => [r.name, 'the department']), ['all', 'everybody in this room']].filter(([a, b]) => bare(a).startsWith(s) || bare(b).startsWith(s) || bare(b).split(' ').some(x => s && x.startsWith(s)));
    if (!some.length || some.some(([a]) => bare(a) === s)) { box.hidden = true; return; }
    S.near = { t, from: t.selectionStart - m[1].length, some, at: 0 }; box.hidden = false; box.innerHTML = some.map(([a, b], i) => `<button type="button" data-pick="${i}" class="${i ? '' : 'on'}"><b>${esc(a)}</b> <small>${esc(b || '')}</small></button>`).join('');
  }
  function take(i) { const { t, from, some } = S.near, end = t.selectionStart; t.value = `${t.value.slice(0, from)}${some[i][0]} ${t.value.slice(end)}`; const at = from + some[i][0].length + 1; t.setSelectionRange(at, at); t.closest('form').querySelector('.rm-pick').hidden = true; S.near = null; t.focus(); }

  // ------------------------------------------------------------------ small windows
  function ask(title, inner, done, label = 'Save') {
    const d = document.createElement('dialog'); d.className = 'st-dialog'; d.innerHTML = `<form method="dialog"><h3>${esc(title)}</h3>${inner}<p class="st-wrong" role="alert"></p><footer><span></span><button type="button" class="button ghost" data-no>Cancel</button><button type="submit" class="button primary">${label}</button></footer></form>`;
    document.body.append(d); d.showModal(); d.addEventListener('close', () => d.remove()); d.querySelector('button[data-no]').onclick = () => d.close();
    d.querySelector('form').onsubmit = async e => { e.preventDefault(); const b = d.querySelector('[type=submit]'); b.disabled = true; try { await done(new FormData(e.target)); d.close(); } catch (x) { d.querySelector('.st-wrong').textContent = x.message; b.disabled = false; } };
  }
  async function everybody(inside) { const c = await call('/api/v1/structure'); return `<fieldset class="rm-tick"><legend>Who is in it</legend>${[{ id: 'overseer', name: c.overseer, position: 'Overseer' }, ...c.people].map(p => `<label><input type="checkbox" name="who" value="${esc(p.id === 'overseer' ? 'overseer' : p.id)}"${inside.includes(p.id) ? ' checked' : ''}><span><b>${esc(p.name)}</b><small>${esc([p.position || p.role, c.departments.find(d => d.id === p.department)?.name].filter(Boolean).join(', '))}</small></span></label>`).join('')}</fieldset>`; }
  const DO = {
    back: () => root.classList.remove('inside'), shut: () => { S.thread = null; S.drawn['.rm-more'] = ''; side(); }, older,
    new: async () => ask('New room', `<label>Name<input name="name" required maxlength="80" placeholder="laptop-purchase"></label><label>What it is for<textarea name="about" rows="2"></textarea></label><label class="rm-line"><input type="checkbox" name="personal"><span>Personal: only you and whom you let in can see it</span></label>${await everybody([])}`, async f => { const r = await call(P, 'POST', { name: f.get('name'), about: f.get('about'), personal: !!f.get('personal'), people: f.getAll('who').filter(k => f.get('personal') || k !== 'overseer') }); await look(); go(r.id); }, 'Open'),
    change: () => ask(S.room.name, `<label>Name<input name="name" required maxlength="80" value="${esc(S.room.name)}"></label><label>What it is for<textarea name="about" rows="2">${esc(S.room.about)}</textarea></label><label class="rm-line"><input type="checkbox" name="closed"><span>Close this room. What was written stays and can be found.</span></label>`, async f => { await call(`${P}/${S.id}`, 'PUT', { name: f.get('name'), about: f.get('about'), ...(f.get('closed') ? { closed: true } : {}) }); await look(); }),
    members: async () => { const was = S.room.people.map(p => p.key); ask('Members', await everybody(was), async f => { const now = f.getAll('who'); await call(`${P}/${S.id}`, 'PUT', { let_in: now.filter(k => !was.includes(k)), send_out: was.filter(k => !now.includes(k)) }); await look(); }); },
    job: () => ask('New job', `<label>What is to be done<textarea name="task" rows="4" required></textarea></label><label>Who does it<select name="who"><option value="">${esc(S.room.people.find(p => p.key === 'overseer')?.name || 'The Overseer')}</option>${S.room.people.filter(p => p.key !== 'overseer').map(p => `<option value="${esc(p.key)}">${esc(p.name)}${p.position ? `, ${esc(p.position)}` : ''}</option>`).join('')}</select></label>`, async f => { await call(`${P}/${S.id}/jobs`, 'POST', { task: f.get('task'), who: f.get('who') }); await look(true); }, 'Begin'),
    meet: () => { const some = S.room.people.filter(p => p.key !== 'overseer').map(p => p.key), about = S.room.name; if (!some.length) return toast('Nobody is in this room.', 'info'); location.hash = '#/agents'; let n = 0; const on = setInterval(() => { if (++n > 40 || document.getElementById('mrTopic')) { clearInterval(on); window.AgentoodleMeet?.choose(some, about); } }, 150); },
    reopen: async () => { await call(`${P}/${S.id}`, 'PUT', { closed: false }); look(); },
    forget: async () => { if (await AgentoodleUI.confirm(`#${S.room.name} is deleted with every word in it, for good.`, { title: 'Delete room', confirmLabel: 'Delete', danger: true })) { await call(`${P}/${S.id}`, 'DELETE'); S.id = ''; S.room = null; S.drawn = {}; root.innerHTML = ''; look(true); } },
  };
  root.addEventListener('click', async e => {
    const b = e.target.closest('button'); if (!b || b.type === 'submit' || b.dataset.who) return;
    try {
      if (b.dataset.pick) take(Number(b.dataset.pick)); else if (b.dataset.do) await DO[b.dataset.do](); else if (b.dataset.go) await go(b.dataset.go, Number(b.dataset.at) || 0, b.dataset.in); else if (b.dataset.at) await go(S.id, Number(b.dataset.at), b.dataset.in);
      else if (b.dataset.thread) { S.thread = Number(b.dataset.thread); side(); root.querySelector('.rm-more textarea')?.focus(); }
      else if (b.dataset.let) { await call(`${P}/${S.id}`, 'PUT', { let_in: b.dataset.let.split('|') }); await look(); }
      else if (b.dataset.yes) { b.disabled = true; await call(`${P}/${S.id}/words/${b.dataset.yes}/answer`, 'POST', { yes: true }); await look(); }
      else if (b.dataset.no) ask('No', '<label>Why, or what instead (if you like)<textarea name="note" rows="3"></textarea></label>', async f => { await call(`${P}/${S.id}/words/${b.dataset.no}/answer`, 'POST', { yes: false, note: f.get('note') }); await look(); }, 'Send');
    } catch (x) { toast(x.message); b.disabled = false; }
  });
  root.addEventListener('submit', e => { e.preventDefault(); send(e.target); });
  root.addEventListener('keydown', e => {
    if (e.target.tagName !== 'TEXTAREA') return;
    if (S.near && ['ArrowDown', 'ArrowUp', 'Enter', 'Tab', 'Escape'].includes(e.key)) { e.preventDefault(); const box = e.target.closest('form').querySelector('.rm-pick'); if (e.key === 'Escape') { box.hidden = true; S.near = null; return; } if (['Enter', 'Tab'].includes(e.key)) return take(S.near.at); S.near.at = (S.near.at + (e.key === 'ArrowDown' ? 1 : -1) + S.near.some.length) % S.near.some.length; [...box.children].forEach((x, i) => x.classList.toggle('on', i === S.near.at)); box.children[S.near.at].scrollIntoView({ block: 'nearest' }); return; }
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(e.target.closest('form')); }
  });
  let seek = 0;
  root.addEventListener('input', e => {
    if (e.target.tagName === 'TEXTAREA') { grow(e.target); return pick(e.target); }
    if (e.target.dataset.seek === undefined) return; clearTimeout(seek); const q = e.target.value.trim(); if (!q) { S.found = null; return list(); }
    seek = setTimeout(async () => { try { const got = await call(`${P}/search?q=${encodeURIComponent(q)}`); if (e.target.value.trim() === q) { S.found = got; list(); } } catch (x) { toast(x.message); } }, 250);
  });
  function route() { if (!here()) return; const q = new URLSearchParams(location.hash.split('?')[1] || ''), id = q.get('room'); if (id) go(id, Number(q.get('word')) || 0); else look(true).then(mine); }
  addEventListener('hashchange', route); route(); if (!here()) look();
  addEventListener('agentoodle:live', ({ detail: m }) => { if (m.k === 'room') look(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) look(); }); setInterval(() => { if (!document.hidden) look(); }, 8000);
  window.AgentoodleRooms = { go, look };
})();
