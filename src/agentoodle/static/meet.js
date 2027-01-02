// The meeting of the person with their agents, on the Agents page: a room as one knows it from video calls. Who speaks next the Overseer decides (overseer/meeting.py); here it is spoken, heard, shown, and told back
// what was really heard. While one speaks the next word is already thought of. Without the voice everything is written, at the pace of reading.
(() => {
  const V = window.AgentoodleVoice, { v, call, esc } = V, byId = id => document.getElementById(id), section = byId('agentsSection'), PAGE = crypto.randomUUID();
  const ICON = {
    mic: 'M12 15a3 3 0 0 0 3-3V6a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm6-3a6 6 0 0 1-12 0H4a8 8 0 0 0 7 7.9V22h2v-2.1A8 8 0 0 0 20 12z', people: 'M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8zm8 0a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM1 20c0-4 3.6-7 8-7s8 3 8 7zm18 0h4c0-3.3-2.4-5.7-5.6-6 1 1.600 1.600 3.700 1.600 6z',
    chat: 'M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H9l-5 4v-4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z', full: 'M4 4h6v2H6v4H4zm10 0h6v6h-2V6h-4zM4 14h2v4h4v2H4zm14 0h2v6h-6v-2h4z', end: 'M12 9c-3.200 0-6.300.6-9 1.900-.6.3-1 .9-1 1.600v2.500c0 .8.800 1.400 1.600 1.200l3-.8c.5-.1.900-.6.900-1.100v-1.900c1.400-.4 2.900-.6 4.500-.6s3.100.2 4.500.6v1.900c0 .5.400 1 .9 1.100l3 .8c.8.2 1.600-.4 1.600-1.200v-2.500c0-.7-.4-1.300-1-1.600C18.300 9.600 15.200 9 12 9z',
  };
  const icon = (n, off) => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${ICON[n]}"/>${off ? '<path d="M3.300 4.700l1.400-1.400 16 16-1.400 1.400z"/>' : ''}</svg>`;
  const time = t => t ? new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '', day = t => t ? new Date(t).toLocaleDateString([], { day: 'numeric', month: 'short' }) : '';
  const face = (p, small) => AgentoodleFace.html(p, small ? 'small' : '');
  const calls = p => esc((p.name || '').replace(/_/g, ' '));
  const owner = () => ({ key: 'person', name: window.AgentoodleAppearance?.get?.()?.owner || 'You', hue: 160, role: 'You' });
  const does = p => p.now?.length ? `Now: ${p.now.map(n => n.title).join(', ')}` : p.last ? `Last: ${p.last.title} (${p.last.state}, ${day(p.last.at)})` : p.key === 'overseer' ? 'Leads all agents and chairs the meeting' : p.key === 'person' ? '' : 'No job done yet';
  const fits = p => seek.toLowerCase().split(/\s+/).every(w => `${p.name} ${p.role || ''} ${p.description || ''} ${p.last?.title || ''}`.toLowerCase().includes(w));
  async function earlier() { if (!over) over = await call('/api/v1/meetings/finished'); }
  // At work: has a job now. Available: has worked already. Idle: has had nothing to do yet.
  const stands = p => p.now?.length ? ['work', 'At work'] : p.key === 'overseer' || p.did ? ['free', 'Available'] : ['idle', 'Idle'];
  const is = p => p.now?.length ? p.now[0].state : p.did ? `${p.did} ${p.did === 1 ? 'job' : 'jobs'} done` : 'free';

  let all = null, over = null, seek = '', M = null, picked = null, side = 'people', mine = false, left = null;

  // ------------------------------------------------------------------ how the meeting goes on
  const show = m => ({ ...m, turn: null, cur: null, ahead: null, waits: false, gen: 0, thinks: false, caption: null, done: null });
  async function enter(m) {
    M = show(m); left = null; side = innerWidth > 900 ? 'people' : ''; room(); card().scrollIntoView({ block: 'start' }); V.v.meeting = said;
    const last = m.words[m.words.length - 1], goes = !last || last.key === 'person', at = M;
    if (goes) { at.thinks = true; at.ahead = ask(at); at.ahead.catch(() => {}); draw(); }                                   // thought of while the voice gets ready
    if (v.settings.on && !V.active()) { mine = true; try { await V.start(); } catch { /* then it is written */ } } else if (V.active()) V.refreshNames().catch(() => {});      // the name need not be said here
    if (M !== at) return; if (goes) { if (!at.gen) run(); } else at.waits = true;
    draw();
  }
  async function start() { const keys = [...picked]; await enter(await call('/api/v1/meetings', 'POST', { topic: byId('mrTopic').value.trim(), with: keys, page: PAGE })); }
  const ask = async at => (await call(`/api/v1/meetings/${at.id}/next`, 'POST', { page: PAGE })).word;
  async function run() {
    const at = M, gen = ++at.gen; at.waits = false;
    for (;;) {
      let t; at.thinks = true; draw();
      try { t = await (at.ahead || ask(at)); } catch (e) { if (M !== at || gen !== at.gen) return; at.ahead = null; at.thinks = false; if (/over|another window/.test(e.message)) return leave(); at.waits = true; note(e.message); return; }
      if (M !== at || gen !== at.gen) return;
      at.ahead = null; at.thinks = false; if (t?.changed) look(); if (!t) { at.waits = true; break; }
      if (!t.waits && !t.ends) { at.ahead = ask(at); at.ahead.catch(() => {}); }
      const how = await speak(at, t);
      if (M !== at || gen !== at.gen) return;
      if (how === 'interrupted') { at.ahead = null; setTimeout(() => { if (M === at && gen === at.gen) run(); }, 6000); break; }       // what was said comes as words of the person; was it only a noise, it goes on
      if (t.ends) return finish();
      if (t.waits) { at.waits = true; break; }
    }
    draw();
  }
  function speak(at, t) {
    at.cur = t; at.caption = null;
    return new Promise(yes => {
      let over = false;
      const done = (how, text) => {
        if (over) return; over = true; clearTimeout(clock); at.cur = at.done = null;
        call(`/api/v1/meetings/${at.id}/words/${t.id}`, 'POST', { how, text }).catch(() => {});
        if (how === 'heard' || text) at.words.push({ ...t, how, ...(how === 'interrupted' ? { text } : {}) });
        talk(); draw(); yes(how);
      };
      const read = () => { at.caption = { key: t.key, name: t.name, text: t.text }; draw(); clock = setTimeout(() => done('heard'), 1200 + t.text.length * 55); };
      let clock = 0; at.done = done; at.turn = `meeting:${t.id}`; at.read = read;
      if (V.active()) V.say(at.turn, { name: t.name, sound: t.sound }, t.text); else read();
      draw();
    });
  }
  V.on.addEventListener('turn', e => { if (M?.done && e.detail.turn === M.turn) M.done(e.detail.how, e.detail.text); });
  V.on.addEventListener('spoken', e => { if (M?.cur && e.detail.turn === M.turn) { M.caption = { key: M.cur.key, name: M.cur.name, text: e.detail.text }; draw(); } });
  V.on.addEventListener('words', e => { if (M && e.detail.text) { M.caption = { key: 'person', name: owner().name, text: e.detail.text }; draw(); } });
  V.on.addEventListener('state', () => { if (M?.cur && ['error', 'idle', 'paused'].includes(v.state)) M.read(); draw(); });
  async function said(text, spoken = true) {
    if (!M || !text) return; const at = M; at.gen++; at.ahead = null; at.waits = false;
    if (at.done) { if (V.active()) V.quiet(); at.done('interrupted', at.caption?.key === at.cur?.key ? at.caption?.text : ''); }
    at.caption = { key: 'person', name: owner().name, text }; at.words.push({ id: Date.now(), key: 'person', name: owner().name, text, at: new Date().toISOString() }); talk(); draw();
    try { await call(`/api/v1/meetings/${at.id}/say`, 'POST', { text, spoken }); } catch (e) { note(e.message); return; }
    if (M === at) run();
  }
  function leave() { M = null; V.v.meeting = null; if (mine) V.stop(); else if (V.active()) V.refreshNames().catch(() => {}); mine = false; if (document.fullscreenElement) document.exitFullscreen(); byId('meetingCard')?.remove(); look(); }
  async function finish() {
    const at = M; if (!at) return; at.gen++; if (V.active()) V.quiet(); leave(); left = { writes: true }; lobby();
    try { const got = await call(`/api/v1/meetings/${at.id}/end`, 'POST', {}); left = got.minutes?.summary ? got : null; } catch { left = null; } lobby();
  }
  const note = text => { if (M) { M.caption = { key: '', name: '', text }; draw(); } };

  // ------------------------------------------------------------------ the card on the page
  function card() { let c = byId('meetingCard'); if (!c) { c = document.createElement('article'); c.className = 'card'; c.id = 'meetingCard'; section.prepend(c); c.hidden = !!window.AgentoodleMeeting?.shown(); } return c; }
  const info = p => `<dl>${p.description ? `<dt>What it is for</dt><dd>${esc(p.description)}</dd>` : ''}${p.now?.length ? `<dt>At work on</dt><dd>${p.now.map(n => `<a href="#/agents?job=${esc(n.task_id)}">${esc(n.title)}</a>, ${esc(n.state)}`).join('<br>')}</dd>` : ''}
    ${p.key === 'person' ? '' : p.key === 'overseer' ? '<dt>In the meeting</dt><dd>Gives the word, answers you, begins what you ask for</dd>' : `<dt>Done so far</dt><dd>${p.did ? `${p.did} ${p.did === 1 ? 'job' : 'jobs'}` : 'No job yet'}${p.last ? `, last <a href="#/agents?job=${esc(p.last.task_id)}">${esc(p.last.title)}</a> on ${day(p.last.at)}` : ''}</dd>`}
    ${p.tone ? `<dt>Manner</dt><dd>${esc([p.tone, p.personality].filter(Boolean).join('. '))}</dd>` : ''}${p.tools?.length ? `<dt>May use</dt><dd>${esc(p.tools.join(', ').replace(/_/g, ' '))}</dd>` : ''}</dl>`;
  function lobby() {
    if (M || !all) return;
    const c = card(), them = all.people, typed = byId('mrTopic')?.value || '', busy = them.filter(p => p.active).length, on = all.meeting, was = document.activeElement?.id === 'mrTopic';
    picked ||= new Set(all.invited);
    const html = `<header class="card-head"><div><h3>Meeting</h3><p>${on ? 'A meeting is on.' : busy ? `${busy === 1 ? 'One of your agents is' : `${busy} of your agents are`} at work and ${busy === 1 ? 'sits' : 'sit'} in the meeting. Call in others as you like.` : 'Nobody leads a job just now. Choose whom you want to call in.'}</p></div>
        <div class="toolbar">${on ? '<button class="button primary" type="button" data-mr="join">Join</button>' : ''}</div></header>
      ${left?.writes ? '<p class="muted">The Overseer writes down what was agreed…</p>' : left ? `<div class="mr-minutes"><h4>${esc(left.title || 'The last meeting')}</h4><p>${esc(left.minutes.summary)}</p>${[['Agreed', left.minutes.agreed], ['Still open', left.minutes.open], ['Seen differently', left.minutes.differing]].map(([t, l]) => l?.length ? `<b>${t}</b><ul>${l.map(x => `<li>${esc(x)}</li>`).join('')}</ul>` : '').join('')}</div>` : ''}
      ${on ? '' : `<div class="mr-pick">${[all.overseer, ...them, ...(over || []).filter(p => picked.has(p.key) && !them.some(x => x.key === p.key))].map(p => { const fixed = p.key === 'overseer', yes = fixed || picked.has(p.key), [at, says] = stands(p); return `<label class="mr-one${yes ? ' yes' : ''}"><input type="checkbox" data-mr-pick="${esc(p.key)}" ${yes ? 'checked' : ''} ${fixed ? 'disabled' : ''}>${face(p)}<b><i data-sign="${esc(p.key)}" aria-hidden="true">${esc(AgentoodleFace.sign(p.key))}</i><span data-who="${esc(p.key)}">${calls(p)}</span></b><small class="mr-place">${esc(fixed ? 'Overseer' : [p.position || p.role, p.department].filter(Boolean).join(', '))}</small><small class="mr-did">${esc(does(p))}</small><span class="mr-is ${at}">${says}</span></label>`; }).join('')}</div>
      <details class="mr-over" data-mr-over><summary>Call in an agent whose job is done</summary><input type="search" data-mr-seek placeholder="Name or what it did" aria-label="Search" value="${esc(seek)}"><div class="mr-list">${over ? finishedOnes() : '<p class="muted">Loading…</p>'}</div></details>
      <form class="mr-begin"><input id="mrTopic" placeholder="What is it about? (may stay empty)" aria-label="What the meeting is about" value="${esc(typed)}"><button class="button primary" type="submit">Start meeting</button></form>
      <p class="muted small">${v.settings.on ? 'You talk with them through the microphone, or type. Speak whenever you like: they stop at once.' : 'The voice is switched off in <a href="#/profile">Profile</a>: you read along and type.'}</p>
      ${all.earlier.length ? `<details class="mr-earlier"><summary>Earlier meetings</summary><ul>${all.earlier.map(e => `<li><button class="link" type="button" data-mr-old="${esc(e.id)}">${esc(e.title)}</button> <span class="muted small">${day(e.at)}, ${time(e.at)}</span></li>`).join('')}</ul></details>` : ''}`}`;
    if (c.dataset.same === html) return; c.dataset.same = html; const open = [...c.querySelectorAll('details[open]')].map(d => d.className), sought = document.activeElement?.dataset?.mrSeek !== undefined, far = c.querySelector('.mr-list')?.scrollTop || 0; c.innerHTML = html; open.forEach(n => { const d = c.querySelector(`.${n}`); if (d) d.open = true; }); if (c.querySelector('.mr-list')) c.querySelector('.mr-list').scrollTop = far; if (sought) { const q = c.querySelector('[data-mr-seek]'); q.focus(); q.setSelectionRange(seek.length, seek.length); }
    if (was) { const f = byId('mrTopic'); f?.focus(); f?.setSelectionRange(typed.length, typed.length); }
    const f = c.querySelector('form'); if (f) f.onsubmit = e => { e.preventDefault(); f.querySelector('button').disabled = true; start().catch(x => { f.querySelector('button').disabled = false; AgentoodleUI.toast?.(x.message); }); };
  }
  const finishedOnes = () => { const some = (over || []).filter(p => !(M ? M.people.some(x => x.key === p.key) : picked.has(p.key)) && fits(p)); return some.map(p => `<div class="mr-gone">${face(p, true)}<span><b data-who="${esc(p.key)}">${calls(p)}</b><small>${esc(p.role || '')}</small><small>${esc(does(p))}</small></span><button class="small-button" type="button" data-mr-${M ? 'call' : 'add'}="${esc(p.key)}">Call in</button></div>`).join('') || '<p class="muted">Nobody fits.</p>'; };
  function room() {
    const c = card(); c.dataset.same = '';
    c.innerHTML = `<div class="mr" id="mrRoom"><div class="mr-top"><b id="mrTitle"></b><span id="mrClock"></span></div>
      <div class="mr-mid"><div class="mr-stage"><div class="mr-grid" id="mrGrid"></div><p class="mr-caption" id="mrCaption" aria-live="polite"></p></div>
        <aside class="mr-side" id="mrSide" hidden><div class="mr-people" id="mrPeople"></div><div class="mr-chat" id="mrChat"><div class="mr-words" id="mrWords"></div><form><textarea id="mrText" rows="1" placeholder="Type to everyone…" aria-label="Message"></textarea><button class="button primary" type="submit">Send</button></form></div></aside></div>
      <div class="mr-bar"><button type="button" data-mr="mic" id="mrMic"></button><button type="button" data-mr="people" id="mrTabPeople">${icon('people')}<span>People</span></button><button type="button" data-mr="chat" id="mrTabChat">${icon('chat')}<span>Chat</span></button><button type="button" data-mr="full">${icon('full')}<span>Full screen</span></button><button type="button" class="end" data-mr="end">${icon('end')}<span>End</span></button></div></div>`;
    const f = c.querySelector('form'), t = byId('mrText'); f.onsubmit = e => { e.preventDefault(); const text = t.value.trim(); t.value = ''; said(text, false); };
    t.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); f.requestSubmit(); } };
    seats(); talk();
  }
  const here = () => [owner(), M.overseer, ...M.people];
  function seats() {
    const g = byId('mrGrid'); if (!g || !M) return;
    g.innerHTML = here().map(p => `<button type="button" class="mr-tile" data-key="${esc(p.key)}" style="--h:${Number(p.hue ?? 265)}" title="${esc(p.description || '')}"><span class="mr-state"></span>${face(p)}<span class="mr-line">${esc(does(p))}</span><span class="mr-name"><i></i><b data-who="${esc(p.key)}">${calls(p)}</b><small>${esc(p.key === 'overseer' ? 'Overseer, chairs' : p.role && p.role !== p.name ? p.role : 'Agent')}</small></span></button>`).join('');
    g.style.setProperty('--n', here().length); byId('mrTitle').textContent = M.topic || 'Meeting'; who(); draw();
  }
  function who() {
    const box = byId('mrPeople'); if (!box || !M) return; const out = (all?.people || []).filter(p => !M.people.some(x => x.key === p.key)), open = new Set([...box.querySelectorAll('details[open]')].map(d => d.dataset.key));
    const row = (p, button) => `<details data-key="${esc(p.key)}" ${open.has(p.key) ? 'open' : ''}><summary>${face(p, true)}<span><b data-who="${esc(p.key)}">${calls(p)}</b><small>${esc(p.key === 'person' ? 'You' : p.key === 'overseer' ? 'Chairs the meeting' : is(p))}</small></span>${button || ''}</summary>${info(p)}</details>`;
    const had = box.querySelector('.mr-over')?.open, sought = document.activeElement?.dataset?.mrSeek !== undefined, far = box.scrollTop;
    box.innerHTML = `<h4>In this meeting (${here().length})</h4>${here().map(p => row(p, ['person', 'overseer'].includes(p.key) ? '' : `<button class="small-button" type="button" data-mr-go="${esc(p.key)}">Let go</button>`)).join('')}
      ${out.length ? `<h4>Call in</h4>${out.map(p => row(p, `<button class="small-button" type="button" data-mr-call="${esc(p.key)}">Call in</button>`)).join('')}` : ''}<details class="mr-over" data-mr-over ${had ? 'open' : ''}><summary><b>Agents whose job is done ▾</b></summary><input type="search" data-mr-seek placeholder="Name or what it did" aria-label="Search" value="${esc(seek)}"><div class="mr-list">${over ? finishedOnes() : ''}</div></details>`;
    box.scrollTop = far; if (sought) { const q = box.querySelector('[data-mr-seek]'); q.focus(); q.setSelectionRange(seek.length, seek.length); }
  }
  function talk() {
    const box = byId('mrWords'); if (!box || !M) return; const hue = Object.fromEntries(here().map(p => [p.key, p.hue]));
    box.innerHTML = M.words.length ? M.words.map(w => `<div class="mr-word${w.key === 'person' ? ' me' : ''}"><small>${calls(w)} · ${time(w.at)}</small><div style="--h:${Number(hue[w.key] ?? 220)}">${esc(w.text)}${w.how === 'interrupted' ? ' …' : ''}</div>${(w.begun || []).map(j => `<a href="#/agents?job=${esc(j.task_id)}">Begun, by ${esc(j.by)}: ${esc(j.task)}</a>`).join('')}</div>`).join('') : '<p class="muted">What is said stands here.</p>';
    box.scrollTop = box.scrollHeight;
  }
  function draw() {
    if (!M || !byId('mrRoom')) return;
    const active = V.active(), speaks = M.cur && (M.caption?.key === M.cur.key) ? M.cur.key : null, hears = active && !v.muted && M.caption?.key === 'person' && !M.cur && !M.thinks;
    document.querySelectorAll('.mr-tile').forEach(t => {
      const k = t.dataset.key, me = k === 'person', off = me && (!active || v.muted);
      t.classList.toggle('speaks', k === speaks || (me && hears)); t.classList.toggle('next', k === 'overseer' && M.thinks && !M.cur);
      t.querySelector('i').innerHTML = icon('mic', off); t.querySelector('i').className = off ? 'off' : '';
      t.querySelector('.mr-state').textContent = k === speaks ? 'Speaking' : me ? (!active ? 'You type' : v.muted ? 'Muted' : hears ? 'Speaking' : M.waits ? 'Your turn' : 'Listening') : k === 'overseer' && M.thinks && !M.cur ? 'Thinking…' : '';
    });
    const cap = byId('mrCaption'); cap.innerHTML = M.caption ? `${M.caption.name ? `<b>${esc(M.caption.name.replace(/_/g, ' '))}</b> ` : ''}${esc(M.caption.text)}` : ''; cap.hidden = !M.caption;
    byId('mrMic').innerHTML = `${icon('mic', !active || v.muted)}<span>${!active ? 'Talk' : v.muted ? 'Unmute' : 'Mute'}</span>`; byId('mrMic').classList.toggle('off', !active || v.muted); byId('mrMic').disabled = !v.settings.on;
    byId('mrSide').hidden = !side; byId('mrPeople').hidden = side !== 'people'; byId('mrChat').hidden = side !== 'chat'; byId('mrTabPeople').classList.toggle('on', side === 'people'); byId('mrTabChat').classList.toggle('on', side === 'chat');
  }
  setInterval(() => {                                       // the ring follows the loudness, and the clock goes on
    if (!M || document.hidden) return; const t = document.querySelector('.mr-tile.speaks'); if (t) t.style.setProperty('--l', V.active() ? V.level().toFixed(2) : (.35 + .25 * Math.sin(performance.now() / 260)).toFixed(2));
    const s = Math.max(0, Math.round((Date.now() - new Date(M.began)) / 1000)), c = byId('mrClock'), text = `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`; if (c && c.textContent !== text) c.textContent = text;
  }, 70);

  section.addEventListener('click', async e => {
    const b = e.target.closest('[data-mr], [data-mr-call], [data-mr-go], [data-mr-old], [data-mr-add], .mr-tile'); if (!b) return;
    const what = b.dataset.mr, bring = async body => { const got = await call(`/api/v1/meetings/${M.id}/with`, 'POST', body); M.people = got.people; seats(); };
    if (b.dataset.mrCall) { e.preventDefault(); await bring({ call: [b.dataset.mrCall] }); } else if (b.dataset.mrGo) { e.preventDefault(); await bring({ let_go: [b.dataset.mrGo] }); }
    else if (b.dataset.mrAdd) { picked.add(b.dataset.mrAdd); lobby(); }
    else if (b.dataset.mrOld) { left = await call(`/api/v1/meetings/${b.dataset.mrOld}`); lobby(); }
    else if (b.classList.contains('mr-tile')) { side = 'people'; draw(); const d = byId('mrPeople').querySelector(`details[data-key="${CSS.escape(b.dataset.key)}"]`); if (d) { d.open = true; d.scrollIntoView({ block: 'nearest' }); } }
    else if (what === 'join') enter(await call(`/api/v1/meetings/${all.meeting.id}/join`, 'POST', { page: PAGE }));
    else if (what === 'mic') { if (V.active()) V.mute(); else { mine = true; V.start().catch(x => note(x.message)); } }
    else if (what === 'people' || what === 'chat') { side = side === what ? '' : what; draw(); if (side === 'chat') talk(); }
    else if (what === 'full') { if (document.fullscreenElement) document.exitFullscreen(); else byId('mrRoom').requestFullscreen?.(); }
    else if (what === 'end') finish();
  });
  section.addEventListener('change', e => { const k = e.target.dataset?.mrPick; if (!k) return; if (e.target.checked) picked.add(k); else picked.delete(k); lobby(); });
  section.addEventListener('toggle', async e => { if (e.target.dataset?.mrOver === undefined || !e.target.open || over) return; await earlier(); const l = e.target.querySelector('.mr-list'); if (l) l.innerHTML = finishedOnes(); }, true);
  section.addEventListener('input', e => { if (e.target.dataset?.mrSeek === undefined) return; seek = e.target.value; e.target.parentElement.querySelector('.mr-list').innerHTML = finishedOnes(); });
  // One look at a time, and an answer asked for before one sat down here does not count: it threw the person out again in the moment they had joined.
  let looks = null;
  const look = () => looks ||= look_().finally(() => { looks = null; });
  async function look_() {
    const was = M;
    if (!v.settings.meeting) { if (!M) byId('meetingCard')?.remove(); return; }
    if (document.hidden && !M || !M && !location.hash.startsWith('#/agents')) return;
    try {
      const got = await call(`/api/v1/meetings/now${M ? `?page=${PAGE}` : ''}`); all = got; if (M !== was) return;
      if (!M) { if (got.meeting && !got.meeting.page && !document.hidden) return enter(await call(`/api/v1/meetings/${got.meeting.id}/join`, 'POST', { page: PAGE })); return lobby(); }     // an agent was asked to begin one while talking
      if (!got.meeting || got.meeting.id !== M.id || got.meeting.page !== PAGE) return leave();
      if (JSON.stringify(got.meeting.people) !== JSON.stringify(M.people)) { M.people = got.meeting.people; seats(); } else who();
    } catch { /* the next look */ }
  }
  window.addEventListener('hashchange', () => look()); V.on.addEventListener('settings', () => look()); setInterval(() => look(), 5000);
  // Closed or loaded again: the meeting is free at once, and whoever opens the Agents page goes on with it.
  window.addEventListener('pagehide', () => { if (M) call(`/api/v1/meetings/${M.id}/away`, 'POST', { page: PAGE }, { keepalive: true }).catch(() => {}); });
  // A whole department is chosen in the chart (structure.js).
  const choose = (keys, about) => { if (M || !all || all.meeting) return AgentoodleUI.toast?.(all ? 'A meeting is on already.' : 'Meetings are switched off in Profile.'); picked = new Set(keys); card().dataset.same = ''; lobby(); const f = byId('mrTopic'); if (f) { f.value ||= about || ''; f.focus(); } card().scrollIntoView({ behavior: 'smooth', block: 'start' }); };
  window.AgentoodleMeet = { said, state: () => M, look, choose };
})();
