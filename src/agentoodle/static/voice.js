// Talking with the platform (docs/VOICE_PRD.md). The page brings the microphone and the loudspeaker; a process on this computer hears and speaks (voice/server.py), and decides who may be heard. What was said goes
// the way of a typed message: the same chat, the same history, each message once. Used by the whole page and by the small window (voice.html).
(() => {
  const keyOf = () => document.getElementById('apiKey')?.value || '';
  async function call(path, method = 'GET', body, more = {}) {
    const r = await fetch(path, { ...more, method, headers: { 'Content-Type': 'application/json', ...(keyOf() ? { 'X-API-Key': keyOf() } : {}) }, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
    const text = await r.text(); let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
    if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`);
    return data;
  }
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const SMALL = document.documentElement.dataset.voiceWindow === 'yes';
  const STAYS = 60000;                                     // so long the talk stays with the leader who was called, without the name being said again
  const v = { state: 'idle', muted: false, people: {}, me: null, settings: {}, words: '', last: '', who: '', error: '', to: null, session: null, meeting: null, metrics: [] };
  const on = new EventTarget();
  const tell = (kind, detail = {}) => on.dispatchEvent(new CustomEvent(kind, { detail }));
  const setState = (state, more = {}) => { Object.assign(v, more); v.state = state; tell('state', { state }); };
  const overseer = () => v.people.overseer || v.me || { name: 'Overseer', sound: {} };

  let door = null, mic = null, micCtx = null, node = null, out = null, ear = null, heard = 0, next = 0, playing = [], coming = null, wanted = false, tries = 0, ready = null, lost = false;
  const send = m => { if (door?.readyState === 1) door.send(JSON.stringify(m)); };

  // ------------------------------------------------------------------ loudspeaker
  function speaker() { if (!out) { out = new AudioContext({ sampleRate: 24000 }); ear = out.createAnalyser(); ear.fftSize = 512; ear.connect(out.destination); } return out; }
  function level() {                                       // how loud it is just now, 0 to 1: who speaks is seen in the round
    if (!playing.length || !ear) return v.muted || !mic ? 0 : heard;
    const now = new Float32Array(ear.fftSize); ear.getFloatTimeDomainData(now); return loudness(now, 1);
  }
  function loudness(all, most) { let sum = 0; for (let i = 0; i < all.length; i++) sum += all[i] * all[i]; return Math.min(1, Math.sqrt(sum / all.length) / most * 6); }
  function play(buffer, meta) {
    const whole = new Int16Array(buffer); if (!whole.length) return;
    const ctx = speaker(), sound = ctx.createBuffer(1, whole.length, 24000), to = sound.getChannelData(0);
    for (let i = 0; i < whole.length; i++) to[i] = whole[i] / 32768;
    const s = ctx.createBufferSource(); s.buffer = sound; s.connect(ear);
    next = Math.max(next, ctx.currentTime + 0.02); s.start(next);
    const begins = (next - ctx.currentTime) * 1000; next += sound.duration;
    const one = { s, turn: meta?.turn, text: meta?.t || '', who: meta?.who || '', began: false };
    playing.push(one);
    setTimeout(() => { if (playing.includes(one)) { one.began = true; v.who = one.who; v.last = one.text; tell('spoken', one); mark('sound'); } }, begins);
    s.onended = () => { playing = playing.filter(p => p !== one); if (!playing.length) tell('quiet'); };
  }
  function here() {                                          // called by its name alone: a soft tone says that it listens
    const ctx = speaker(), at = ctx.currentTime + 0.02, loud = ctx.createGain(); loud.connect(ear); loud.gain.setValueAtTime(0.0001, at);
    for (const [hz, from] of [[587, 0], [880, 0.1]]) { const o = ctx.createOscillator(); o.frequency.value = hz; o.connect(loud); o.start(at + from); o.stop(at + from + (from ? 0.25 : 0.1)); }
    loud.gain.exponentialRampToValueAtTime(0.12, at + 0.03); loud.gain.exponentialRampToValueAtTime(0.0001, at + 0.34);
  }
  function silence() { const was = playing; playing = []; was.forEach(p => { try { p.s.stop(); } catch { /* it had ended */ } }); next = 0; out?.state === 'suspended' && out.resume(); return was; }

  // how long it took, for the targets of the document
  let clock = {};
  function mark(what) {
    clock[what] ??= performance.now();
    if (what === 'sound' && clock.said) { v.metrics.push({ answer_ms: Math.round(clock.sound - clock.said), first_words_ms: clock.text ? Math.round(clock.sound - clock.text) : null }); v.metrics = v.metrics.slice(-50); clock = {}; }
  }

  // ------------------------------------------------------------------ the way to the speaking process
  async function connect() {
    if (door && door.readyState <= 1 && ready) return ready;
    setState('loading', { error: '' });
    const give = await call('/api/v1/voice/start', 'POST', {});
    v.people = Object.fromEntries(give.people.map(p => [p.key, p])); v.me = v.people.overseer;
    ready = new Promise((yes, no) => {
      let was = false;                                       // it was open once: then it is opened again when it breaks
      const d = door = new WebSocket(`${give.url}?ticket=${encodeURIComponent(give.ticket)}`);
      d.binaryType = 'arraybuffer';
      d.onmessage = e => {
        if (typeof e.data !== 'string') { const m = coming; coming = null; if (m?.k === 'preview') { play(e.data, { t: '', who: '' }); tell('preview', m); } else if (m) play(e.data, m); return; }
        const m = JSON.parse(e.data);
        if (m.k === 'ready') { was = true; tries = 0; v.voices = m.voices; yes(give.service); }
        hear(m);
      };
      d.onerror = () => no(new Error('The speech service cannot be reached.'));
      d.onclose = e => {
        no(new Error(e.reason || 'The speech service ended.')); ready = null; if (door === d) door = null;
        if (was && wanted && tries++ < 5) setTimeout(() => wanted && start().catch(() => {}), 800 * tries); else if (was && wanted) fail(new Error('The speech service went away.')); else if (was && v.state !== 'error') setState('idle');
      };
    });
    return ready;
  }
  async function reach() {                                 // just started or just updated, it may need a moment
    for (let n = 0; ; n++) { try { return await connect(); } catch (e) { if (n >= 3 || !/reached|ended/.test(e.message)) throw e; await new Promise(r => setTimeout(r, 1200)); } }
  }
  let hurt = 0;                                            // when to try again what broke by itself; not where the person has to allow something
  function fail(error) { hurt = /permission|[Nn]o microphone|microphone is gone/.test(error.message) ? 0 : Math.max(hurt, Date.now() + 4000); wanted = false; closeMic(); setState('error', { error: error.message }); }

  async function openMic() {
    if (mic) return;
    try { mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } }); }
    catch (e) { throw new Error(e.name === 'NotAllowedError' ? 'The browser has no permission to use the microphone. Allow it at the left end of the address bar.' : `No microphone: ${e.message}`); }
    micCtx = new AudioContext(); await micCtx.audioWorklet.addModule('/static/voice-mic.js?v=1');
    node = new AudioWorkletNode(micCtx, 'agentoodle-mic', { numberOfOutputs: 0 });
    node.port.onmessage = e => { heard = loudness(new Int16Array(e.data), 32768); if (!v.muted && door?.readyState === 1) door.send(e.data); };
    micCtx.createMediaStreamSource(mic).connect(node);
    mic.getTracks()[0].onended = () => fail(new Error('The microphone is gone.'));
  }
  function closeMic() { if (mic) { mic.getTracks().forEach(t => { t.onended = null; t.stop(); }); } mic = null; node = null; micCtx?.close().catch(() => {}); micCtx = null; }

  // While the person sits in a meeting the Overseer is there: only the page of the meeting listens and speaks. Every other microphone rests, and the one that was open opens again when the meeting is over, muted if it was muted.
  let rests = false, again = false, other = false, until = 0, watch = null;
  function aloud() {                                       // opened without a click, a browser may keep a page silent: then it is said, and one click is enough
    setTimeout(() => { if (!wanted || out?.state !== 'suspended' || playing.length) return; window.AgentoodleUI?.toast?.('Click once anywhere on this page, so that the browser lets it speak.', 'info'); addEventListener('pointerdown', () => out?.resume(), { once: true }); }, 1200);
  }
  async function inMeeting() { if (v.meeting) return false; try { const m = await call('/api/v1/meetings/on'); if (!m.on && m.waits && rests && !until) until = Date.now() + 8000; if (!m.waits && !m.on) until = 0; return m.on; } catch { return rests; } }          // loaded again, it is there in a moment
  function rest(back = wanted || lost) {
    if (rests) return; again = back; other = lost; v.wasMuted = back && v.muted; rests = true; lost = false; wanted = false; silence(); send({ k: 'off' }); closeMic(); news(false); setState('meeting', { error: '' }); watches();
  }
  function watches() { watch ||= setInterval(look, 2500); }
  async function look() {
    const on = await inMeeting(); if (on) until = 0;
    if (on && !rests && (wanted || lost)) return rest();
    if (SMALL && hurt && v.state === 'error' && !on && Date.now() > hurt) { hurt = Date.now() + 15000; return start({ muted: v.muted }).catch(() => {}); }          // the service or the helper had just started again
    if (on || !rests || Date.now() < until) return;
    until = 0; rests = false; if (!SMALL) { clearInterval(watch); watch = null; }
    if (again && other) { lost = true; setState('paused', { error: 'Another window of Agentoodle listens now.' }); } else if (again) start({ muted: v.wasMuted }).catch(() => {}); else setState('idle');
  }
  if (SMALL) watches();

  async function start({ muted = false } = {}) {
    if (v.meeting) rests = false; else if (await inMeeting()) { rests = false; return rest(SMALL); }
    wanted = true; lost = false; rests = false;
    try { const service = await reach(); await openMic(); speaker().resume(); aloud(); v.muted = muted; mic.getTracks().forEach(t => { t.enabled = !muted; }); send({ k: 'listen', ...service, ...(v.meeting ? { wake: false } : {}) }); news(true); }
    catch (e) { fail(e); throw e; }
  }
  function pause() { wanted = false; silence(); send({ k: 'off' }); closeMic(); news(false); setState('paused'); }
  function stop() { hurt = 0; wanted = false; rests = false; lost = false; silence(); send({ k: 'off' }); closeMic(); news(false); door?.close(); door = null; ready = null; v.to = null; setState('idle'); }
  function mute(yes = !v.muted) { v.muted = yes; mic?.getTracks().forEach(t => { t.enabled = !yes; }); tell('state', { state: v.state }); }
  function quiet() { silence(); send({ k: 'quiet' }); }
  async function preview(voice, text) { await reach(); speaker().resume(); send({ k: 'preview', voice, t: text }); if (!wanted) setState('idle'); }
  async function asked(what, comes) {                      // a question to the speech service itself; was it just begun anew (another model), the question is lost with the old line and asked once more
    for (let n = 0; n < 2; n++) {
      await reach(); if (!wanted) setState('idle');
      const line = door, id = Math.random().toString(36).slice(2);
      const got = await new Promise(yes => {
        const over = r => { on.removeEventListener(comes, f); line.removeEventListener('close', gone); yes(r); }, f = e => { if (e.detail.id === id) over(e.detail); }, gone = () => over(null);
        on.addEventListener(comes, f); line.addEventListener('close', gone); send({ ...what, id });
      });
      if (got) return got;
    }
    throw new Error('The speech service went away.');
  }
  const learn = name => asked({ k: 'learn_name', name }, 'learned');         // what the recogniser writes when somebody says this name
  const check = () => asked({ k: 'check' }, 'checked');                      // the Models page: says something to itself and tells how long it took
  async function refreshNames() { if (!door || door.readyState !== 1) return; const s = await call('/api/v1/voice/who'); send({ k: 'settings', ...s, ...(v.meeting ? { wake: false } : {}) }); v.people = Object.fromEntries((await call('/api/v1/voice/people')).map(p => [p.key, p])); }

  function hear(m) {
    if (m.k === 'sound' || m.k === 'preview') coming = m;
    else if (m.k === 'hold') { out?.suspend(); tell('hold'); }
    else if (m.k === 'go_on') { out?.resume(); tell('go_on'); }
    else if (m.k === 'stop') { const was = silence(); const heard = was.filter(p => p.began); tell('turn', { turn: m.turn, how: 'interrupted', text: (turns[m.turn]?.heard || []).join(' ') }); if (m.turn && (heard.length || turns[m.turn]?.heard.length)) { v.cut = { ...turns[m.turn], turn: m.turn, at: Date.now() }; record(m.turn, 'interrupted'); } drop(m.turn); }
    else if (m.k === 'heard') { tell('turn', { turn: m.turn, how: 'heard' }); record(m.turn, 'heard'); }
    else if (m.k === 'words') { v.words = m.t; tell('words', { text: m.t }); }
    else if (m.k === 'ahead') ahead(m).catch(() => {});
    else if (m.k === 'called') { v.words = ''; tell('called'); }
    else if (m.k === 'said' || m.k === 'woke') { v.words = ''; tell(m.k, m); clock = { said: performance.now() }; if (m.t || m.whose) said(m).catch(e => { tell('trouble', { text: e.message }); say(`x${Date.now()}`, overseer(), `That did not work. ${e.message}`); }); }
    else if (m.k === 'free') { other = false; if (lost) setTimeout(() => lost && start({ muted: v.wasMuted }).catch(() => {}), SMALL ? 0 : 600); }        // the other window is done: it listens again; were it two, the large one comes last and has it
    else if (m.k === 'taken') { if (rests) return; v.wasMuted = v.muted; lost = true; wanted = false; closeMic(); news(false); setState('paused', { error: 'Another window of Agentoodle listens now.' }); }
    else if (m.k === 'learned_name') tell('learned', m);
    else if (m.k === 'checked') tell('checked', m);
    else if (m.k === 'error') { v.error = m.t; tell('trouble', { text: m.t }); }
    else if (m.k === 'state') { if (!rests && !lost && (m.state === 'loading' || wanted || m.state === 'speaking')) setState(m.state, m.who ? { who: m.who } : {}); }
  }

  // ------------------------------------------------------------------ what is said aloud, and the record of it
  const turns = {};
  on.addEventListener('spoken', e => { const t = turns[e.detail.turn]; if (t && e.detail.text) t.heard.push(e.detail.text); });
  function say(turn, who, text, { more = false, rank = 'answer', task = null, message = null } = {}) {
    if (rests) return;                                     // it stands in the chat; nobody talks into a meeting
    turns[turn] ||= { who: who.name, heard: [], all: '', task, message };
    turns[turn].all += `${text} `;
    send({ k: 'say', turn, who: who.name, t: text, voice: who.sound || who.voice || {}, rank, more });
  }
  function record(turn, how) { const t = turns[turn]; if (!t) return; delete turns[turn]; if (t.heard.length && !turn.startsWith('meeting:')) Promise.resolve(t.message).then(message_id => call('/api/v1/voice/spoken', 'POST', { who: t.who, text: t.heard.join(' '), how, task_id: t.task, message_id })).catch(() => {}); }
  const dropped = new Set();
  function drop(turn) { if (turn) dropped.add(turn); }

  // ------------------------------------------------------------------ what the person said
  async function said(m) {
    if (v.meeting) { send({ k: 'answered' }); return v.meeting(m.t.trim()); }       // in a meeting everything is said to everybody (meet.js)
    const now = Date.now();
    if (m.whose === 'overseer') v.to = null;
    else if (m.whose) v.to = { key: m.whose, at: now };
    else if (v.to && !v.to.stays && now - v.to.at > STAYS) v.to = null;
    const text = (m.whose ? m.rest ?? m.t : m.t).trim();
    if (!text) { send({ k: 'answered' }); tell('called'); here(); v.named = now; return; }         // only the name: it listens
    if (v.to) {
      const at = (await call('/api/v1/leaders')).leaders.find(l => l.task_id === v.to.task || l.who?.key === v.to.key);
      const task = at?.task_id || v.to.task;
      if (task) { v.to.at = now; return toLeader(task, text); }
      v.to = null;
    }
    const called = m.whose === 'overseer' || now - (v.named || 0) < 30000; v.named = 0;       // else it may have been meant for somebody else in the room: the Overseer judges that
    return toOverseer(text, called);
  }
  async function toLeader(task, text) {
    tell('message', { from: 'you', text, task });
    const got = await call(`/api/v1/leaders/${task}/talk`, 'POST', { text, spoken: true });
    mark('text'); tell('message', { from: got.who, key: got.key, text: got.answer, task, did: got.did });
    say(`leader:${task}:${Date.now()}`, { name: got.who, sound: got.voice }, got.answer, { task });
  }
  // What is said while the last is still thought about belongs to it: it goes together in the next turn. Whether it was meant for us at all is judged there (overseer/conversation.py).
  let waiting = [], talks = false;
  async function toOverseer(text, called = false) {
    waiting.push({ text, called }); if (talks) return;
    talks = true;
    try { while (waiting.length) { const all = waiting.splice(0); await talk(all.map(a => a.text).join(' '), all.some(a => a.called)); } } finally { talks = false; }
  }
  const inChat = async () => { const chat = !SMALL && window.AgentoodleChat; return (chat?.session ? chat.session() : (v.session ||= await recent())) || null; };
  const zone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  // In a moment of silence, before it is sure that the sentence is over: the Overseer begins to think. Nothing is done with it until the sentence comes (talk); do they go on, the thought is dropped.
  async function ahead(m) {
    const text = (m.whose ? m.rest ?? m.t : m.t).trim(), now = Date.now();
    if (!text || v.meeting || rests || talks || waiting.length || m.whose && m.whose !== 'overseer' || !m.whose && v.to && (v.to.stays || now - v.to.at <= STAYS)) return;
    await call('/api/v1/voice/talk/ahead', 'POST', { text, called: m.whose === 'overseer' || now - (v.named || 0) < 30000, session_id: await inChat(), timezone: zone() });
  }
  async function flowing(path, body, each, busy) {                // an answer that is read while it is written: a line of JSON for what can be heard so far, the last one holds all
    const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json', ...(keyOf() ? { 'X-API-Key': keyOf() } : {}) }, body: JSON.stringify({ ...body, flow: true }) });
    if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(typeof d.detail === 'string' ? d.detail : `HTTP ${r.status}`); }
    const reader = r.body.getReader(), words = new TextDecoder();
    for (let rest = ''; ;) {
      const { done, value } = await reader.read(); rest += done ? '' : words.decode(value, { stream: true });
      const all = rest.split('\n'); rest = all.pop();
      for (const l of all) { const m = JSON.parse(l); if (m.error) throw new Error(m.error); if (m.done) return m.done; if (m.busy) busy?.(m.busy); else each(m.say); }
      if (done) throw new Error('The answer broke off.');
    }
  }
  async function talk(text, called) {
    const chat = !SMALL && window.AgentoodleChat, session_id = await inChat(), turn = `talk:${Date.now()}`;
    let given = '', known; const message = new Promise(yes => { known = yes; });
    const got = await flowing('/api/v1/voice/talk', { text, called, session_id, timezone: zone() }, all => {
      if (!given) { v.cut = null; mark('text'); }
      const more = all.slice(given.length); given = all; if (!dropped.has(turn)) say(turn, overseer(), more, { message, more: true });
    }, wait => { tell('trouble', { text: wait }); if (called) say(`wait:${Date.now()}`, overseer(), wait, { rank: 'critical' }); }).finally(() => setTimeout(known, 0));
    known(got.message_id || null);
    if (!got.for_me) { send({ k: 'answered' }); send({ k: 'sleep' }); goOn(); return; }      // somebody else was meant: silence (and where it only listens after its name, it waits for that again)
    if (!given) { v.cut = null; mark('text'); } v.session = got.session_id; tell('message', { from: 'you', text });
    const did = what => (got.did || []).some(d => d.ok && d.what === what);
    if (SMALL && did('meet_now')) { until = Date.now() + 25000; rest(true); }          // the meeting opens in its own window and speaks there
    if (did('stop_listening')) { const shut = () => { on.removeEventListener('quiet', shut); clearTimeout(late); mute(true); }, late = setTimeout(shut, 9000); on.addEventListener('quiet', shut); }
    if (got.say) {
      const rest = got.say.startsWith(given) ? got.say.slice(given.length) : ` ${got.say}`;          // asked on two lines, it may have been another answer that came first
      if (!dropped.has(turn)) say(turn, overseer(), rest, { message }); else if (v.cut?.turn === turn) v.cut.all = got.say;
      tell('message', { from: overseer().name, key: 'overseer', text: got.say, task: got.task?.id });
    }
    else if (!got.task) send({ k: 'answered' });
    if (got.task) follow(got.task.id, true);
    chat?.heard?.(text, got);
  }
  function goOn() {                                        // talk with somebody else had cut it off: it says the rest, from the sentence it was in
    const c = v.cut; v.cut = null; if (!c?.all || Date.now() - c.at > 30000) return;
    let from = 0; for (const h of c.heard) { const at = c.all.indexOf(h, from); if (at >= 0) from = at; }
    const turn = `${c.turn}~`, j = Object.values(jobs).find(j => j.turn === c.turn && !j.ends);
    if (j) j.turn = turn;
    say(turn, overseer(), c.all.slice(from).trim(), { more: Boolean(j), task: c.task, message: c.message });
  }
  async function recent() {                                // the small window goes on with the chat the person was in last
    const s = (await call('/api/v1/chat/sessions?limit=1'))[0];
    return s && Date.now() - new Date(s.updated_at) < 12 * 3600e3 ? s.id : null;
  }

  // The answer is read out while it is written: whole sentences go at once, what the agent does in between is only shown.
  const jobs = {};
  const bare = t => t.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '');
  function follow(id, talk = false) { jobs[id] = { talk, by: null, text: '', given: '', turn: `job:${id}`, late: setTimeout(() => ended(id), 15 * 60e3) }; }
  function flow(m) {
    const j = jobs[m.j]; if (!j) return;
    if (m.k === 'over') return ended(m.j);
    if (m.k === 'step') { j.text = ''; return; }
    if (j.talk) return;                                      // written for the eyes; what came of it is told when it is there
    j.by ??= m.w; if (m.w !== j.by) return;
    if (m.k === 'again') { j.text = ''; return; }
    if (m.k !== 'say') return;
    if (!j.text) mark('text');
    j.text += m.t;
    if (/^\s*[{[]/.test(j.text) || (j.text.match(/```/g) || []).length % 2) return;              // a call written down, or the middle of a program
    const whole = j.text.match(/^[\s\S]*[.!?…:](?=\s)/)?.[0];
    if (whole && whole.trim()) { j.text = j.text.slice(whole.length); give(m.j, whole); }
  }
  function give(id, text) { const j = jobs[id]; if (!text.trim() || dropped.has(j.turn)) return; if (j.given.includes(bare(text)) && bare(text)) return; j.given += bare(text); say(j.turn, overseer(), text, { more: true, task: id }); }
  async function ended(id) {
    const j = jobs[id]; if (!j || j.ends) return; j.ends = true; clearTimeout(j.late);
    let answer = '', failed = '';
    try { const w = await call(`/api/v1/leaders/${id}`); answer = w.result; failed = w.error; if (!w.over) { j.ends = false; j.late = setTimeout(() => ended(id), 5000); return; } } catch { /* then only what was heard already */ }
   
    const aloud = j.talk && answer ? (await call(`/api/v1/voice/talk/${id}`).catch(() => ({}))).say || answer : answer;
    const rest = (aloud || (j.given ? '' : failed ? `That did not work. ${failed}` : 'It is done.')).split(/(?<=[.!?…:])\s+|\n+/);
    for (const s of rest) give(id, s);
    if (j.given && !dropped.has(j.turn)) say(j.turn, overseer(), '', { task: id }); else send({ k: 'answered' });
    tell('message', { from: overseer().name, key: 'overseer', text: answer || failed, task: id }); delete jobs[id];
  }

  // ------------------------------------------------------------------ one line to the platform: what is written, and what is to be shown
  function live(m) {
    flow(m);
    if (m.k === 'all') return;
    if (m.k === 'ui' && !SMALL && !document.hidden) { call(`/api/v1/voice/shown/${m.id}`, 'POST', {}).catch(() => {}); if (location.hash === m.open) window.showRoute?.(); else location.hash = m.open; tell('shown', m); }
  }
  async function line() {                                  // the page has one already (chat.js); the small window reads its own
    for (;;) {
      try {
        const r = await fetch('/api/v1/chat/live'), reader = r.body.getReader(), words = new TextDecoder();
        for (let rest = ''; ;) { const { done, value } = await reader.read(); if (done) break; const parts = (rest + words.decode(value, { stream: true })).split('\n\n'); rest = parts.pop(); parts.forEach(p => { if (p.startsWith('data: ')) live(JSON.parse(p.slice(6))); }); }
      } catch { /* the platform restarts */ }
      await new Promise(r => setTimeout(r, 2000));
    }
  }
  if (SMALL) line(); else window.addEventListener('agentoodle:live', e => live(e.detail));

  // ------------------------------------------------------------------ news: critical at once, important in a pause, the rest is only shown
  let newsTimer = null, since = null;
  function news(yes) {
    clearInterval(newsTimer); newsTimer = null;
    if (!yes) return;
    since = null;                                          // the first look only asks what time it is there
    newsTimer = setInterval(async () => {
      if (!wanted) return;
      try {
        const first = !since, got = await call(`/api/v1/voice/news${first ? '' : `?since=${encodeURIComponent(since)}`}`); since = got.now; if (first) return;
        for (const n of got.items) { if (jobs[n.task_id]) continue; tell('news', n); if (v.settings.news !== false && n.rank !== 'informational' && (!v.meeting || n.rank === 'critical')) say(`news:${n.id}`, { name: n.who, sound: n.voice }, n.text, { rank: n.rank, task: n.task_id }); }
        refreshNamesIfNew(got.items);
      } catch { /* asked again in a moment */ }
    }, 4000);
  }
  let namesAt = 0;
  function refreshNamesIfNew() { if (Date.now() - namesAt > 15000) { namesAt = Date.now(); refreshNames().catch(() => {}); } }       // leaders come and go

  const SAYS = { idle: 'Voice is off', loading: 'Getting ready…', listening: 'Listening', asleep: 'Waiting for its name', processing: 'Thinking…', speaking: 'Speaking', interrupted: 'Listening', paused: 'Paused', meeting: 'In your meeting', error: 'Something is wrong' };
  const label = () => v.muted && v.state !== 'speaking' && !['idle', 'paused', 'error', 'meeting'].includes(v.state) ? 'Microphone muted' : v.state === 'asleep' ? `Say “${overseer().name}”` : v.state === 'speaking' && v.who ? `${v.who} speaks` : SAYS[v.state] || v.state;
  async function load() { const got = await call('/api/v1/voice'); v.settings = got.settings; v.languages = got.languages; v.me = got.me; v.service = got.service; tell('settings'); return got; }
  window.AgentoodleVoice = { v, on, call, esc, start, stop, pause, mute, quiet, preview, learn, check, say, load, label, level, refreshNames, overseer, toLeader, active: () => wanted, talkTo: to => { v.to = to ? { at: Date.now(), stays: true, ...to } : null; } };
})();
