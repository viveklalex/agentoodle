// The voice in the page: the microphone in the chat, the names and voices in Profile and in an agent's settings, the meeting on the Agents page, and the workspace of a leader (docs/VOICE_PRD.md).
// What changes the look of a page is there only when the person has switched it on in Profile.
(() => {
  const V = window.AgentoodleVoice, { v, call, esc } = V, byId = id => document.getElementById(id);
  const runs = () => !['idle', 'paused', 'error'].includes(v.state);
  const face = (p, small) => `<span class="mt-face${small ? ' small' : ''}" style="--h:${Number(p.hue ?? 265)}" aria-hidden="true">${esc((p.name || '?').trim()[0]?.toUpperCase())}</span>`;
  const time = t => t ? new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';

  // ------------------------------------------------------------------ the chat: a microphone beside the field, and a line that says what is heard
  const mic = document.createElement('button');
  Object.assign(mic, { type: 'button', className: 'vx-mic', textContent: '🎙', hidden: true, id: 'voiceMic' });
  byId('chatSend').before(mic);
  const line = document.createElement('div');
  line.className = 'vx-line'; line.hidden = true; line.id = 'voiceLine';
  line.innerHTML = '<span class="vx-orb"></span><b role="status"></b><span class="vx-words" aria-live="polite"></span><button class="small-button" type="button" data-vx="mute"></button><button class="small-button" type="button" data-vx="stop">End</button>';
  byId('chatComposer').prepend(line);
  const pill = document.createElement('button');            // wherever the person is: whether the microphone is open, and the way to shut it
  Object.assign(pill, { type: 'button', className: 'vx-pill', hidden: true, id: 'voicePill', title: 'The microphone: press to mute or unmute it' });
  pill.innerHTML = '<span class="vx-orb"></span><span></span>';
  document.querySelector('.topbar-actions')?.prepend(pill);
  const toggle = () => runs() ? V.stop() : V.start().catch(() => {});
  mic.onclick = toggle; pill.onclick = () => V.mute();
  line.addEventListener('click', e => { const b = e.target.closest('[data-vx]'); if (b?.dataset.vx === 'mute') V.mute(); else if (b) V.stop(); });
  const words = text => { line.querySelector('.vx-words').textContent = text || ''; const s = byId('mtSaid'); if (s && text) s.textContent = text; };
  function draw() {
    const now = v.muted && runs() && v.state !== 'speaking' ? 'muted' : v.state;
    mic.hidden = !v.settings.on; mic.classList.toggle('on', runs()); mic.title = runs() ? 'End the talk' : 'Talk instead of typing'; mic.setAttribute('aria-label', mic.title); mic.setAttribute('aria-pressed', runs());
    line.hidden = !runs() && v.state !== 'error'; line.dataset.state = pill.dataset.state = now; pill.hidden = !runs();
    line.querySelector('b').textContent = pill.lastChild.textContent = V.label(); line.querySelector('[data-vx="mute"]').textContent = v.muted ? 'Unmute' : 'Mute';
    if (v.state === 'error') words(v.error); else if (v.state === 'listening') words(v.to ? `You speak with ${v.people[v.to.key]?.name || 'the leader'}.` : '');
    table();
  }
  V.on.addEventListener('state', draw); V.on.addEventListener('settings', draw);
  V.on.addEventListener('words', e => words(e.detail.text));
  V.on.addEventListener('spoken', e => words(e.detail.text));
  V.on.addEventListener('trouble', e => words(e.detail.text));
  V.on.addEventListener('message', e => { words(e.detail.text); if (e.detail.task && e.detail.task === shown) workspace(shown); });

  // ------------------------------------------------------------------ one voice: used for the Overseer in Profile and for each agent in its settings
  const KIND = { af: 'woman, American', am: 'man, American', bf: 'woman, British', bm: 'man, British' };
  const nice = n => `${n[3].toUpperCase()}${n.slice(4)} (${KIND[n.slice(0, 2)]})`;
  function voiceForm(box, p, registry, after) {
    const s = p.sound, strongest = Object.entries(s.mix).sort((a, b) => b[1] - a[1]), mixed = strongest.length > 1;
    const slider = (k, l, low, high, step) => `<label>${l} <span data-of="${k}">${s[k]}</span><input type="range" data-vs="${k}" min="${low}" max="${high}" step="${step}" value="${s[k]}"></label>`;
    box.innerHTML = `<div class="vx-set">
      <div class="vx-row"><label>Name<input data-vi="name" maxlength="60" value="${esc(p.name)}"></label>
        <label>Say the name like this <input data-vi="say" maxlength="120" value="${esc(p.say)}" placeholder="as it sounds, e.g. vih vake"></label>
        <label>Tone<input data-vi="tone" list="vxTones" maxlength="300" value="${esc(p.tone)}"></label><datalist id="vxTones">${registry.tones.map(t => `<option>${esc(t)}</option>`).join('')}</datalist></div>
      <div class="vx-row"><label>Voice<select data-vv><option value="">${mixed ? 'Mixed: ' + esc(strongest.map(([n]) => nice(n).split(' (')[0]).join(' and ')) : 'As it is now'}</option>
          ${registry.voices.length ? `<optgroup label="Kept voices">${registry.voices.map(k => `<option value="profile:${esc(k.id)}" ${p.voice.profile === k.id ? 'selected' : ''}>${esc(k.name)} (version ${k.version})</option>`).join('')}</optgroup>` : ''}
          <optgroup label="Voices">${registry.built_in.map(n => `<option value="${n}" ${!p.voice.profile && !mixed && strongest[0][0] === n ? 'selected' : ''}>${nice(n)}</option>`).join('')}</optgroup></select></label>
        ${slider('speed', 'Speed', 0.6, 1.6, 0.02)}${slider('pitch', 'Height', -6, 6, 0.5)}${slider('pause', 'Pauses', 0.3, 3, 0.1)}</div>
      <div class="vx-row"><label>Or say how it should sound<input data-vd maxlength="1000" placeholder="a calm, deep voice, a little slower"></label></div>
      <div class="vx-row"><button class="small-button" type="button" data-vb="hear">▶ Hear it</button><button class="small-button" type="button" data-vb="another">Another voice</button><button class="small-button" type="button" data-vb="keep">Keep this voice</button>
        <button class="small-button success" type="button" data-vb="save">Save</button><span class="muted small" data-vm role="status"></span></div></div>`;
    const q = s => box.querySelector(s), say = t => { q('[data-vm]').textContent = t; };
    const recipe = () => { const n = q('[data-vv]').value, base = n.startsWith('profile:') ? registry.voices.find(k => `profile:${k.id}` === n).recipe : n ? { ...s, mix: { [n]: 1 }, accent: n[0] === 'b' ? 'british' : 'american' } : { ...s }; box.querySelectorAll('[data-vs]').forEach(i => { base[i.dataset.vs] = Number(i.value); }); return base; };
    box.querySelectorAll('[data-vs]').forEach(i => i.addEventListener('input', () => { q(`[data-of="${i.dataset.vs}"]`).textContent = i.value; }));
    q('[data-vv]').onchange = e => { const k = registry.voices.find(x => `profile:${x.id}` === e.target.value); if (k) box.querySelectorAll('[data-vs]').forEach(i => { i.value = k.recipe[i.dataset.vs]; q(`[data-of="${i.dataset.vs}"]`).textContent = i.value; }); };
    const change = async what => { const got = await call(`/api/v1/voice/people/${encodeURIComponent(p.key)}`, 'PUT', what); await V.refreshNames().catch(() => {}); return got; };
    box.querySelectorAll('[data-vb]').forEach(b => { b.onclick = async () => {
      const does = b.dataset.vb; b.disabled = true;
      try {
        if (does === 'hear') { say('Getting ready…'); await V.preview(recipe(), `Hello, I am ${q('[data-vi="name"]').value}. This is how I sound.`); say(''); }
        if (does === 'another') { const got = await change({ another: true }); voiceForm(box, got, registry, after); after?.(got); V.preview(got.sound, `Hello, I am ${got.name}.`).catch(e => say(e.message)); return; }
        if (does === 'keep') { const k = await call('/api/v1/voice/voices', 'POST', { name: `${q('[data-vi="name"]').value}'s voice`, recipe: recipe() }); registry.voices.push(k); say(`Kept as “${k.name}”.`); }
        if (does === 'save') {
          const n = q('[data-vv]').value, r = recipe(), kept = n.startsWith('profile:') && registry.voices.find(k => `profile:${k.id}` === n), same = kept && ['speed', 'pitch', 'pause'].every(k => kept.recipe[k] === r[k]);
          const what = { voice: same ? { profile: kept.id } : r, ...Object.fromEntries([...box.querySelectorAll('[data-vi]')].map(i => [i.dataset.vi, i.value.trim()])) };
          const words = q('[data-vd]').value.trim(); if (words) { what.described = words; delete what.voice; }
          const renamed = what.name && what.name !== p.name; say(words ? 'Finding a voice like that…' : 'Saving…');
          const got = await change(what); voiceForm(box, got, registry, after); after?.(got, renamed); box.querySelector('[data-vm]').textContent = got.cannot ? `Saved. ${got.cannot}` : 'Saved.'; return;
        }
      } catch (e) { say(e.message); }
      b.disabled = false;
    }; });
  }

  // ------------------------------------------------------------------ Profile
  const SWITCHES = [['on', 'Talk with Agentoodle', 'A microphone in the chat. What you say and what you hear stays on this computer until it is a message.'], ['wake', 'Listen all the time for the name', 'While the microphone is open it waits for the name and throws away everything else unheard. Nothing of it is written down or sent.'],
    ['news', 'Tell me important news aloud', 'When a job is done or needs you. Never while you speak.'], ['meeting', 'Meeting on the Agents page', 'You, the Overseer and the leaders of your jobs at one table; each has a workspace.'], ['widget_at_start', 'Small window when Windows starts', 'It floats over other programs and listens also when this page is closed.']];
  async function profile() {
    const section = byId('profileSection'); if (!section) return;
    let card = byId('voiceCard');
    if (!card) { card = document.createElement('article'); card.className = 'card'; card.id = 'voiceCard'; card.innerHTML = '<header class="card-head"><div><h3>The Overseer’s name and voice</h3><p>What you call it, how it sounds, and when it listens.</p></div></header><div id="voiceBody"><p class="empty-note">Loading…</p></div>'; byId('profileCard').after(card); }
    const body = byId('voiceBody');
    try {
      const [now, registry, kept] = await Promise.all([V.load(), call('/api/v1/voice/voices'), call('/api/v1/voice/records')]);
      const s = now.settings, gone = now.service.ok === false ? now.service.error : now.service.missing?.length ? `Not on this computer: ${now.service.missing.join(', ')}.` : '';
      body.innerHTML = `${gone ? `<p class="widget-error">${esc(gone)}</p>` : ''}<div id="vxMe"></div><div class="lw-part vx-set" style="margin-top:14px">${SWITCHES.map(([k, l, d]) => `<label class="vx-check"><input type="checkbox" data-vw="${k}" ${s[k] ? 'checked' : ''}><span>${l}<small>${d}</small></span></label>`).join('')}
          <div class="vx-row"><button class="small-button" type="button" data-vx="window">${now.service.window ? 'Close the small window' : 'Open the small window'}</button></div></div>
        <div class="lw-part vx-set"><div class="vx-row"><label>Keep the sound of what I say<select data-vk="keep_audio_days">${[[0, 'Never'], [1, '1 day'], [7, '7 days'], [30, '30 days'], [365, '1 year']].map(([d, l]) => `<option value="${d}" ${s.keep_audio_days === d ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label>Keep the words of talks with leaders<select data-vk="keep_words_days">${[[0, 'For good'], [7, '7 days'], [30, '30 days'], [365, '1 year']].map(([d, l]) => `<option value="${d}" ${s.keep_words_days === d ? 'selected' : ''}>${l}</option>`).join('')}</select></label></div>
          <p class="muted small">Kept now: ${kept.audio.files} recordings, ${kept.words} messages with leaders. Messages with the Overseer are in your chats.</p>
          <div class="vx-row"><button class="small-button danger" type="button" data-vx="audio">Delete recordings</button><button class="small-button danger" type="button" data-vx="words">Delete talks with leaders</button></div></div><p class="muted small" id="vxMsg" role="status"></p>`;
      const msg = t => { byId('vxMsg').textContent = t; };
      voiceForm(byId('vxMe'), now.me, registry, async (got, renamed) => { if (!renamed) return; msg(`Learning how “${got.name}” is heard…`); const heard = await V.learn(got.name); await call('/api/v1/voice/people/overseer', 'PUT', { also: heard.also }); await V.refreshNames(); msg(`It now answers to “${got.name}”.${heard.woke < heard.of * 0.7 ? ` It heard it in ${heard.woke} of ${heard.of} voices; another name may wake it more surely.` : ''}`); });
      body.querySelectorAll('[data-vw]').forEach(i => { i.onchange = async () => { try { v.settings = await call('/api/v1/voice/settings', 'PUT', { [i.dataset.vw]: i.checked }); await V.refreshNames(); draw(); if (i.dataset.vw === 'on' && !i.checked) V.stop(); msg('Saved.'); } catch (e) { i.checked = !i.checked; msg(e.message); } }; });
      body.querySelectorAll('[data-vk]').forEach(i => { i.onchange = async () => { try { v.settings = await call('/api/v1/voice/settings', 'PUT', { [i.dataset.vk]: Number(i.value) }); await V.refreshNames(); msg('Saved.'); } catch (e) { msg(e.message); } }; });
      body.querySelectorAll('[data-vx]').forEach(b => { b.onclick = async () => {
        const what = b.dataset.vx;
        try {
          if (what === 'window') { const got = await call('/api/v1/voice/widget', 'POST', { what: b.textContent.startsWith('Open') ? 'open' : 'close' }); b.textContent = got.open ? 'Close the small window' : 'Open the small window'; return; }
          if (!await AgentoodleUI.confirm(what === 'audio' ? 'Delete all recordings of your voice? This cannot be undone.' : 'Delete all talks with leaders, and the record of what was read out? This cannot be undone.', { title: 'Delete', confirmLabel: 'Delete', danger: true })) return;
          await call(`/api/v1/voice/records?what=${what}`, 'DELETE'); profile();
        } catch (e) { msg(e.message); }
      }; });
    } catch (e) { body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  async function agentVoice(box, key) {
    box.innerHTML = '<p class="empty-note">Loading…</p>';
    try { const [people, registry] = await Promise.all([call('/api/v1/voice/people'), call('/api/v1/voice/voices')]); const p = people.find(x => x.key === key); if (p) voiceForm(box, p, registry, () => window.refresh?.(true)); else box.innerHTML = '<p class="muted">This one speaks with the Overseer’s voice, which is in Profile.</p>'; }
    catch (e) { box.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }

  // ------------------------------------------------------------------ the meeting, on the Agents page
  let there = null, shown = null;
  const section = byId('agentsSection');
  function table() {
    const card = byId('meetingCard');
    if (!v.settings.meeting || shown) { if (card) card.hidden = true; return; }
    if (!there || location.hash.slice(0, 8) !== '#/agents') return;
    if (!card) { const c = document.createElement('article'); c.className = 'card'; c.id = 'meetingCard'; section.prepend(c); }
    const c = byId('meetingCard'), now = v.state; c.hidden = false;
    const speaks = name => now === 'speaking' && v.who === name, to = v.to && (v.to.key || v.to.task);
    const seat = (p, role, state, line, more = '') => `<button type="button" class="mt-seat${speaks(p.name) ? ' speaks' : ''}${more.includes('hears') ? ' hears' : ''}" ${more.replace('hears', '')}>${face(p)}<b>${esc(p.name)}</b><small>${esc(role)}</small><span class="status-pill">${esc(state)}</span>${line ? `<span class="mt-now">${esc(line)}</span>` : ''}</button>`;
    const you = { name: window.AgentoodleAppearance?.get?.()?.owner || 'You', hue: 160 };
    c.innerHTML = `<header class="card-head"><div><h3>Meeting</h3><p>${there.leaders.length ? 'Say a name to talk with that one: “' + esc(there.leaders.find(l => l.who)?.who.name || there.overseer.name) + ', how far are you?” Press one to open its workspace.' : 'Work that takes longer gets a leader, who then sits here.'}</p></div>
        <div class="toolbar">${v.settings.on ? `<button class="button ${runs() ? 'ghost' : 'primary'} small" type="button" data-mt="mic">${runs() ? 'End the talk' : '🎙 Talk'}</button>${runs() ? `<button class="button ghost small" type="button" data-mt="mute">${v.muted ? 'Unmute' : 'Mute'}</button>` : ''}` : '<span class="muted small">Switch the voice on in <a href="#/profile">Profile</a> to talk.</span>'}</div></header>
      <div class="mt-grid">${seat(you, 'You', runs() ? (v.muted ? 'muted' : now === 'listening' ? 'you may speak' : 'here') : 'here', '', `disabled ${runs() && !v.muted && now === 'listening' ? 'hears' : ''}`)}
        ${seat(there.overseer, 'Overseer, leads all jobs', speaks(there.overseer.name) ? 'speaking' : runs() && !to ? { processing: 'thinking', listening: 'listening', asleep: 'waiting for its name' }[now] || 'here' : 'here', '', 'data-mt="overseer"')}
        ${there.leaders.map(l => seat(l.who || { name: l.title, hue: 220 }, l.who ? (l.who.role || 'Job leader') : 'its leader comes in a moment', speaks(l.who?.name) ? 'speaking' : l.state, `${l.title}${l.waits_for_you.length ? ' · needs your yes' : l.now ? ` · ${l.now}` : ''}${l.helpers.length ? ` · ${l.helpers.length} helper${l.helpers.length > 1 ? 's' : ''}` : ''}`, `data-mt-job="${esc(l.task_id)}"`)).join('')}</div>
      ${there.free.length ? `<div class="mt-free"><small class="muted">Leading nothing now:</small>${there.free.map(f => `<button type="button" class="vx-pill" ${f.last ? `data-mt-job="${esc(f.last.task_id)}"` : 'disabled'} title="${esc(f.last ? `Last: ${f.last.title}` : f.description || '')}">${face(f, true)}${esc(f.name)}</button>`).join('')}</div>` : ''}
      ${runs() || v.last ? `<p class="mt-said" id="mtSaid" aria-live="polite">${esc(v.words || v.last || '…')}</p>` : ''}`;
  }
  section.addEventListener('click', e => {
    const b = e.target.closest('[data-mt], [data-mt-job], [data-lw]'); if (!b) return;
    if (b.dataset.mtJob) location.hash = `#/agents?job=${b.dataset.mtJob}`;
    else if (b.dataset.mt === 'mic') toggle(); else if (b.dataset.mt === 'mute') V.mute(); else if (b.dataset.mt === 'overseer') navigate('home');
  });
  async function meeting() {
    if (!v.settings.meeting || !location.hash.startsWith('#/agents') || document.hidden || shown) return;
    try { const got = await call('/api/v1/leaders'); if (JSON.stringify(got) !== JSON.stringify(there)) { there = got; table(); } else if (!byId('meetingCard')) table(); } catch { /* the next look */ }
  }

  // ------------------------------------------------------------------ the workspace of one leader
  const list = (title, items) => items?.length ? `<p class="small"><b>${title}</b></p><ul>${items.map(i => `<li>${esc(i)}</li>`).join('')}</ul>` : '';
  async function workspace(id) {
    let c = byId('leaderCard');
    if (!id) { shown = null; c?.remove(); section.querySelectorAll(':scope > .card').forEach(x => { x.hidden = false; }); V.talkTo(null); meeting(); return; }
    const fresh = shown !== id; shown = id;
    let w; try { w = await call(`/api/v1/leaders/${id}`); } catch (e) { location.hash = '#/agents'; return; }
    if (shown !== id) return;
    if (!c) { c = document.createElement('article'); c.className = 'card'; c.id = 'leaderCard'; section.prepend(c); }
    section.querySelectorAll(':scope > .card').forEach(x => { x.hidden = x !== c; });
    if (fresh) V.talkTo({ key: w.who.key, task: id });
    const same = JSON.stringify(w); if (!fresh && c.dataset.same === same) return; c.dataset.same = same;
    const typed = byId('lwText')?.value || '', plan = w.plan[w.plan.length - 1], held = w.status === 'blocked', at = c.querySelector('.lw-talk'), down = !at || at.scrollHeight - at.scrollTop - at.clientHeight < 60, open = new Set([...c.querySelectorAll('details[open]')].map(d => d.dataset.d));
    const more = (key, title, inner) => `<details data-d="${key}" ${open.has(key) ? 'open' : ''}><summary>${title}</summary>${inner}</details>`;
    c.innerHTML = `<div class="lw-head"><a class="small-button" href="#/agents">← All</a>${face(w.who, true)}<div><h3>${esc(w.who.name)}</h3><p class="muted small">${esc([w.who.role, w.title].filter(Boolean).join(' · '))}</p></div><span class="status-pill">${esc(w.state)}</span>
        <div class="lw-do">${w.over ? '' : `<button class="small-button" type="button" data-lw="${held ? 'resume' : 'pause'}">${held ? 'Go on' : 'Pause'}</button><button class="small-button danger" type="button" data-lw="stop">Stop the job</button>`}${v.settings.on ? `<button class="small-button" type="button" data-mt="mic">${runs() ? 'End the talk' : '🎙 Talk'}</button>` : ''}<button class="small-button" type="button" data-lw="voice">Voice</button></div></div>
      <div id="lwVoice"></div>
      <div class="lw" style="margin-top:16px"><div><div class="lw-talk" aria-live="polite">${w.said.length ? w.said.map(s => `<div class="lw-word ${s.who}">${esc(s.text)}${s.did?.change ? `<small>Plan, version ${s.did.version}: ${esc(s.did.change)}</small>` : ''}${s.did?.control ? `<small>${{ pause: 'Paused', resume: 'Goes on', stop: 'Stopped' }[s.did.control]}</small>` : ''}${s.did?.new_job ? `<small><a href="#/agents?job=${esc(s.did.new_job)}">New job</a></small>` : ''}<small>${s.who === 'person' ? 'You' : esc(s.name)} · ${time(s.at)}${s.spoken ? ' · spoken' : ''}</small></div>`).join('') : `<p class="empty-note">Ask ${esc(w.who.name)} how far it is, or tell it what should be different. Its work goes on meanwhile.</p>`}</div>
          <form class="lw-say"><textarea id="lwText" rows="1" placeholder="Message ${esc(w.who.name)}…" aria-label="Message">${esc(typed)}</textarea><button class="button primary" type="submit">Send</button></form><p class="form-message" id="lwMsg" role="status"></p></div>
        <div><div class="lw-part"><h4>Now</h4><p>${w.waits_for_you.length ? `<a href="#/approvals">Waits for your yes: ${esc(w.waits_for_you.join(', '))}</a>` : esc(w.now || w.state)}</p><p class="muted small">${w.steps} steps${w.started ? ` · since ${time(w.started)}` : ''}${w.finished ? ` · ended ${time(w.finished)}` : ''}</p>${w.error ? `<p class="widget-error">${esc(w.error)}</p>` : ''}</div>
          <div class="lw-part"><h4>Plan${plan ? `, version ${plan.version}` : ''}</h4>${plan ? `${plan.why ? `<p class="muted small">Changed because you said: ${esc(plan.why)}</p>` : ''}<pre>${esc(plan.plan)}</pre>${list('Touched by the change', plan.affected)}${list('Stays good', plan.stays)}${list('No longer of use', plan.void)}${w.plan.length > 1 ? more('plans', 'Earlier versions', w.plan.slice(0, -1).reverse().map(x => `<p class="small"><b>Version ${x.version}</b>${x.why ? `: ${esc(x.why)}` : ''}</p><pre>${esc(x.plan)}</pre>`).join('')) : ''}` : '<p class="muted small">It has not written one down. Short work has none.</p>'}</div>
          <div class="lw-part"><h4>Helpers</h4>${w.helpers.length ? `<ul>${w.helpers.map(h => `<li><b>${esc(h.name)}</b>, ${esc(h.state)}${h.under !== w.who.name ? `, for ${esc(h.under)}` : ''}<br><span class="muted small">${esc(h.what.split('\n')[0])}</span></li>`).join('')}</ul>` : '<p class="muted small">It works alone.</p>'}</div>
          ${w.result || w.files.length ? `<div class="lw-part"><h4>What it brought</h4>${w.result ? more('result', 'The answer', `<div class="msg-text">${window.AgentoodleChat?.markdown ? window.AgentoodleChat.markdown(w.result) : `<pre>${esc(w.result)}</pre>`}</div>`) : ''}${window.AgentoodleFiles?.filesHtml(w.files) || ''}</div>` : ''}
          ${w.approvals.length ? `<div class="lw-part"><h4>Approvals</h4><ul>${w.approvals.map(a => `<li>${esc(a.what)}: ${esc(a.status)}</li>`).join('')}</ul></div>` : ''}
          <div class="lw-part"><h4>What happened</h4><ul class="lw-events">${w.happened.slice().reverse().map(h => `<li>${time(h.at)} ${esc(h.text)}${h.what ? `<br><span class="muted">${esc(h.what.split('\n')[0].slice(0, 200))}</span>` : ''}</li>`).join('')}</ul><p><a href="#/jobs?open=run:${esc(id)}">Every step</a></p></div></div></div>`;
    const talk = c.querySelector('.lw-talk'); if (down) talk.scrollTop = talk.scrollHeight; else talk.scrollTop = at.scrollTop;
    c.querySelectorAll('[data-view-file]').forEach(b => { b.onclick = () => window.AgentoodleFiles.openFileViewer(b.dataset.viewFile); });
    const msg = t => { const m = byId('lwMsg'); if (m) m.textContent = t; }, form = c.querySelector('form'), field = byId('lwText');
    field.onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); } };
    form.onsubmit = async e => {
      e.preventDefault(); const text = field.value.trim(); if (!text) return; field.value = '';
      talk.querySelector('.empty-note')?.remove(); talk.insertAdjacentHTML('beforeend', `<div class="lw-word person">${esc(text)}</div>`); talk.scrollTop = talk.scrollHeight; msg(`${w.who.name} thinks…`);
      try { await call(`/api/v1/leaders/${id}/talk`, 'POST', { text }); msg(''); } catch (error) { msg(error.message); field.value = text; }
      workspace(id);
    };
    c.querySelectorAll('[data-lw]').forEach(b => { b.onclick = async () => {
      const what = b.dataset.lw;
      if (what === 'voice') { const box = byId('lwVoice'); if (box.innerHTML) box.innerHTML = ''; else agentVoice(box, w.who.key); return; }
      if (what === 'stop' && !await AgentoodleUI.confirm('Stop this job for good? What is done stays.', { title: 'Stop the job', confirmLabel: 'Stop', danger: true })) return;
      try { await call(`/api/v1/tasks/${id}/${what}`, 'POST', {}); } catch (error) { msg(error.message); } workspace(id);
    }; });
  }
  function route() {
    const q = new URLSearchParams(location.hash.split('?')[1] || '');
    if (location.hash.startsWith('#/agents') && v.settings.meeting) { if (q.get('job')) workspace(q.get('job')); else if (shown) workspace(null); else meeting(); } else if (shown) { shown = null; byId('leaderCard')?.remove(); section.querySelectorAll(':scope > .card').forEach(x => { x.hidden = false; }); V.talkTo(null); }
    if (location.hash.startsWith('#/profile')) profile();
    if (location.hash.startsWith('#/home') && q.get('session')) { window.AgentoodleChat?.openSession(q.get('session')); history.replaceState(null, '', '#/home'); }
  }
  window.addEventListener('hashchange', route);
  setInterval(() => { if (document.hidden) return; if (shown) { if (!byId('lwVoice')?.innerHTML) workspace(shown); } else meeting(); }, 4000);
  window.AgentoodleMeeting = { agentVoice };
  V.load().catch(() => {}).finally(() => { draw(); route(); });
})();
