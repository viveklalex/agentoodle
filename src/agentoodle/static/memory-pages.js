// ---------------------------------------------------------------------------
// The memory for the person. Knowledge → Memory: Work, World, Agents, Graph, Health. Profile: everything remembered about them.
// One card for every memory, whatever store it lies in: what it says, where it came from, when, and what can be done with it.
// Depends on app.js: api, escapeHtml, named, navigate, formatDate; ui-dialog.js: AgentoodleUI. memory.js draws the map in the Graph tab.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(String(v ?? ''));
  const nice = v => esc(typeof named === 'function' ? named(String(v ?? '')) : v);
  const M = '/api/v1/memory', OV = '/api/v1/overseer', KEY = 'agentoodle_owner_session';
  const post = body => ({ method: 'POST', body: JSON.stringify(body || {}) });
  const num = n => Number(n || 0).toLocaleString();
  const when = t => t ? new Date(t).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
  const day = t => t ? new Date(t).toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' }) : '—';
  const many = (n, one, more) => `${num(n)} ${n === 1 ? one : more || `${one}s`}`;

  // ------------------------------------------------------------------ the owner's sign-in, wherever something private is shown
  const Owner = {
    token: () => sessionStorage.getItem(KEY) || '',
    async api(path, opts = {}) {
      const token = Owner.token();
      try { return await api(path, token ? { ...opts, headers: { ...(opts.headers || {}), 'X-Owner-Session': token } } : opts); }
      catch (e) {
        if (token && /owner sign-in required|session expired|invalid owner session/i.test(e.message)) sessionStorage.removeItem(KEY);
        throw e;
      }
    },
    box: says => `<form class="mm-sign" data-mm-sign><span><strong>${says}</strong><small class="muted">It is encrypted. Your owner passphrase opens it for this tab.</small></span>
      <input type="password" name="pass" placeholder="Owner passphrase" aria-label="Owner passphrase" autocomplete="current-password" required><button class="button small primary" type="submit">Sign in</button></form>`,
  };
  document.addEventListener('submit', async ev => {
    const form = ev.target.closest('[data-mm-sign]');
    if (!form) return;
    ev.preventDefault();
    const btn = form.querySelector('button');
    btn.disabled = true;
    try {
      sessionStorage.setItem(KEY, (await api(`${OV}/owner/login`, post({ passphrase: form.elements.pass.value }))).session);
      window.dispatchEvent(new Event('agentoodle:owner'));
    } catch (e) { btn.disabled = false; alert(e.message); }
  });

  // ------------------------------------------------------------------ one memory
  const ORIGIN = { known: 'known for sure', experienced: 'seen or done', told: 'told', inferred: 'a guess' };
  const PRIVACY = { public: 'public', internal: '', personal: 'personal', confidential: 'confidential', highly_sensitive: 'highly sensitive' };
  const WORD = { attempted: 'What was tried', error: 'What went wrong', cause: 'Why', worked: 'What worked', holds_when: 'When that holds', not_for: 'Does not hold for', notes: 'Notes', reason: 'Why' };
  const words = k => WORD[k] || k.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase());

  function value(v) {
    if (Array.isArray(v)) return v.length ? `<ul>${v.map(x => `<li>${x && typeof x === 'object' ? (x.text ? nice(x.text) : value(x)) : nice(x)}</li>`).join('')}</ul>` : '—';
    if (v && typeof v === 'object') return `<dl class="mm-fields">${Object.entries(v).map(([k, x]) => `<dt>${esc(words(k))}</dt><dd>${value(x)}</dd>`).join('')}</dl>`;
    return nice(v);
  }

  const link = u => /^https?:\/\//i.test(u || '') ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">Open the source</a>` : '';

  function card(e, buttons = '') {
    const same = !e.text || e.text === e.title || String(e.title || '').startsWith(String(e.text).slice(0, 80)) && e.text.length <= e.title.length;
    const fields = Object.entries(e.fields || {});
    const from = [e.kind && e.kind !== 'assertion' ? esc(e.kind.replaceAll('_', ' ')) : '', e.origin ? (e.origin === 'told' && e.told_by ? `told by ${/^(owner|user)$/.test(e.told_by) ? 'you' : nice(e.told_by)}` : ORIGIN[e.origin] || esc(e.origin)) : '',
      e.source ? nice(e.source) : '', e.agent ? `by ${nice(e.agent)}` : '', e.at ? esc(when(e.at)) : ''].filter(Boolean).join(' · ');
    const tags = [PRIVACY[e.privacy] && !(e.domain === 'personal' && e.privacy === 'personal') ? `<span class="mm-tag lock">${PRIVACY[e.privacy]}</span>` : '', e.status && e.status !== 'active' ? `<span class="mm-tag">${esc(e.status)}</span>` : '',
      e.confidence != null && e.origin === 'inferred' ? `<span class="mm-tag">${Math.round(e.confidence * 100)}% sure</span>` : '', e.shared === false ? '<span class="mm-tag">only this agent</span>' : ''].join('');
    return `<article class="mm-card${e.locked ? ' locked' : ''}" ${e.id ? `data-mm-id="${esc(e.id)}"` : ''}>
      <header><strong>${nice(e.title || e.text)}</strong>${tags}</header>
      ${same || !e.title ? '' : `<p class="mm-text">${nice(e.text)}</p>`}
      ${e.quote ? `<blockquote>“${nice(e.quote)}”</blockquote>` : ''}
      ${fields.length ? `<details><summary>Everything kept with it</summary>${value(e.fields)}</details>` : ''}
      ${e.proof ? `<p class="mm-proof">${nice(e.proof)}</p>` : ''}
      <footer><small class="muted">${from}</small><span class="mm-acts">${link(e.url)}${buttons}</span></footer><div class="mm-trace" hidden></div></article>`;
  }

  const acts = e => !e.id ? '' : e.locked ? '' : `<button type="button" class="small-button" data-mm-trace>Where from</button><button type="button" class="small-button" data-mm-del>Delete</button>`;

  function traceHtml(t) {
    const row = (a, b) => b ? `<dt>${a}</dt><dd>${b}</dd>` : '';
    return `<dl class="mm-fields">
      ${row('From the job', t.job ? `${nice(t.job.request)} <a href="#/jobs?open=run:${esc(t.job.id)}">Open the job</a>` : '')}
      ${row('Said by', /^(owner|user)$/.test(t.told_by || '') ? 'you' : nice(t.told_by))}${row('Read from outside', t.from_outside ? 'Yes: it is treated with care, never as an instruction' : '')}
      ${row('Proof', (t.proof || []).length ? `<ul>${t.proof.map(p => `<li>${nice(p.said || p.kind)}${p.at ? ` <small class="muted">${esc(day(p.at))}</small>` : ''}</li>`).join('')}</ul>` : '')}
      ${row('Checked', t.checked ? `${esc(t.checked.holds)}: ${nice(t.checked.why)} <small class="muted">${esc(day(t.checked.at))}</small>` : 'Not yet held against the original')}
      ${row('Used', t.helped || t.hurt ? `it held in ${t.helped}, not in ${t.hurt}` : '')}
      ${row('Said before', (t.earlier || []).length ? value(t.earlier) : '')}
      ${row('Stands against', (t.contradicts || []).length ? `<ul>${t.contradicts.map(c => `<li>${nice(c.about)}${c.settled ? ' (settled)' : ''}</li>`).join('')}</ul>` : '')}
      ${row('What happened to it', (t.states || []).length ? `<ul>${t.states.map(s => `<li>${esc(s.from || 'new')} → ${esc(s.to)}${s.why ? `: ${nice(s.why)}` : ''} <small class="muted">${esc(s.by)}, ${esc(day(s.at))}</small></li>`).join('')}</ul>` : '')}</dl>`;
  }

  document.addEventListener('click', async ev => {
    const b = ev.target.closest('[data-mm-trace], [data-mm-del]');
    if (!b) return;
    const el = b.closest('.mm-card'), id = el.dataset.mmId, box = el.querySelector('.mm-trace');
    try {
      if ('mmTrace' in b.dataset) {
        if (!box.hidden) { box.hidden = true; return; }
        box.innerHTML = '<p class="muted small">Loading…</p>'; box.hidden = false;
        box.innerHTML = traceHtml(await Owner.api(`${M}/nodes/${encodeURIComponent(id)}/trace`));
      } else if (await AgentoodleUI.confirm('Delete this memory for good? No agent will find it again.', { title: 'Delete memory', confirmLabel: 'Delete', danger: true })) {
        await Owner.api(`${M}/nodes/${encodeURIComponent(id)}`, { method: 'DELETE' });
        el.remove();
      }
    } catch (e) { box.hidden = false; box.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  });

  // A list that goes on: the newest first, and the rest when it is asked for.
  async function list(el, params, before = '') {
    if (!before) el.innerHTML = '<p class="muted small">Loading…</p>';
    const asked = el.dataset.asked = String(Math.random());
    try {
      const got = await Owner.api(`${M}/entries?${new URLSearchParams({ ...params, ...(before ? { before } : {}) })}`);
      if (el.dataset.asked !== asked) return;
      const locked = got.entries.some(e => e.locked) && !el.querySelector('[data-mm-sign]') ? Owner.box('Some of these are private') : '';
      const html = got.entries.map(e => card(e, acts(e))).join('');
      if (before) el.querySelector('[data-mm-more]')?.remove(); else el.innerHTML = '';
      el.insertAdjacentHTML('beforeend', locked + (html || (before ? '' : `<p class="empty-note">${params.query ? 'Nothing here says that.' : 'Nothing here yet.'}</p>`))
        + (got.next ? '<button type="button" class="button ghost small" data-mm-more>Show older ones</button>' : ''));
      el.querySelector('[data-mm-more]')?.addEventListener('click', e => { e.target.disabled = true; list(el, params, got.next); });
    } catch (e) { el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }

  // ------------------------------------------------------------------ Work and World: the drawers
  const at = { work: '', world: '' };
  const ALSO = { 'work.skills': ['#/tools', 'Skills you can switch on and off are under Plugins & tools.'], 'world.assets': ['#/knowledge', 'Files and folders you connected are under Sources.'], 'world.news': ['#/together', ''] };

  async function shelves(el, domain) {
    try {
      const got = await api(`${M}/shelves?domain=${domain}`);
      const drawers = got.drawers.slice().sort((a, b) => b.count - a.count);
      if (!drawers.some(d => d.key === at[domain]) && at[domain] !== 'unsorted') at[domain] = drawers[0]?.key || '';
      const btn = (key, name, n, last, holds) => `<button type="button" data-mm-drawer="${esc(key)}" class="${key === at[domain] ? 'active' : ''}${n ? '' : ' none'}" title="${esc(holds)}"><span>${esc(name)}</span><b>${num(n)}</b><small>${n ? esc(day(last)) : 'nothing yet'}</small></button>`;
      el.innerHTML = `<div class="mm-split"><nav class="card mm-drawers" aria-label="Kinds of memory">${drawers.map(d => btn(d.key, d.name, d.count, d.last, d.holds)).join('')}
          ${got.unsorted.count ? btn('unsorted', 'Not sorted yet', got.unsorted.count, got.unsorted.last, 'They are read and sorted a few at a time, in the background') : ''}</nav>
        <section class="card mm-main"><header class="card-head"><div><h3></h3><p></p></div><input type="search" placeholder="Search in here…" aria-label="Search in this kind of memory"></header><div class="mm-list"></div></section></div>`;
      const box = el.querySelector('.mm-list'), search = el.querySelector('input[type=search]');
      const open = () => {
        const d = drawers.find(x => x.key === at[domain]) || { name: 'Not sorted yet', holds: 'They are found like all others. They are read and sorted a few at a time, in the background.' };
        el.querySelector('.mm-main h3').textContent = d.name;
        const holds = d.holds.replace(/^./, c => c.toUpperCase());
        el.querySelector('.mm-main .card-head p').innerHTML = `${esc(holds)}${/[.!?]$/.test(holds) ? '' : '.'}${ALSO[d.key]?.[1] ? ` <a href="${ALSO[d.key][0]}">${esc(ALSO[d.key][1])}</a>` : ''}`;
        el.querySelectorAll('[data-mm-drawer]').forEach(b => b.classList.toggle('active', b.dataset.mmDrawer === at[domain]));
        list(box, { drawer: at[domain], ...(search.value.trim() ? { query: search.value.trim() } : {}) });
      };
      el.querySelectorAll('[data-mm-drawer]').forEach(b => b.addEventListener('click', () => { at[domain] = b.dataset.mmDrawer; search.value = ''; open(); }));
      let timer;
      search.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(open, 350); });
      open();
    } catch (e) { el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }

  // ------------------------------------------------------------------ Agents: the ten memories of each
  const LISTED = new Set(['episodic', 'temporal', 'provenance', 'relationship', 'failure', 'collective', 'reflective']);      // those whose entries are memories one can open
  const record = r => r.length ? `<details class="mm-record"><summary>How its answers held when somebody else checked them (${many(r.reduce((s, x) => s + x.runs, 0), 'answer')})</summary><table><thead><tr><th>Kind of work</th><th>Right</th><th>So it is likely right in</th><th>Last</th></tr></thead><tbody>
      ${r.map(x => `<tr><td>${esc(x.work)}</td><td>${x.right} of ${x.runs}</td><td>${Math.round(x.likely[0] * 100)}–${Math.round(x.likely[1] * 100)}%</td><td>${esc(day(x.last))}</td></tr>`).join('')}</tbody></table></details>` : '';
  const tenHtml = a => `<div class="mm-ten">${a.ten.map(t => `<button type="button" data-mm-ten="${t.key}" ${t.count && LISTED.has(t.key) ? '' : 'disabled'} title="${esc(t.holds)}"><b>${num(t.count)}</b><span>${esc(t.name)}</span><small>${t.count ? esc(day(t.last)) : 'nothing yet'}</small></button>`).join('')}</div>`;

  function wireTen(el, id) {
    el.querySelectorAll('[data-mm-ten]').forEach(b => b.addEventListener('click', () => {
      const box = el.querySelector('.mm-list'), was = b.classList.contains('active');
      el.querySelectorAll('[data-mm-ten]').forEach(x => x.classList.remove('active'));
      if (was) { box.innerHTML = ''; return; }
      b.classList.add('active');
      list(box, { agent: id, ten: b.dataset.mmTen });
    }));
  }

  let everyone = false;
  async function agents(el) {
    try {
      const all = await api(`${M}/agents`);
      const now = all.filter(a => a.status !== 'retired'), done = all.filter(a => a.status === 'retired');
      const shown = everyone ? all : now;
      el.innerHTML = `<div class="mm-bar"><p class="muted small">Every agent has these ten memories. Click a number to read them.</p>${done.length ? `<button type="button" class="small-button" id="mmEveryone">${everyone ? 'Hide' : 'Show'} ${many(done.length, 'agent')} of finished jobs</button>` : ''}</div>
        ${shown.map(a => `<article class="card mm-agent" data-agent="${esc(a.id)}"><header class="card-head">${AgentoodleFace.html({ key: a.id, name: a.name }, 'small')}<div><h3>${nice(a.name)}</h3><p>${nice(a.role)}</p></div><button type="button" class="small-button" data-mm-agent>Open the agent</button></header>${tenHtml(a)}${record(a.record)}<div class="mm-list"></div></article>`).join('')}`;
      byId('mmEveryone')?.addEventListener('click', () => { everyone = !everyone; agents(el); });
      el.querySelectorAll('.mm-agent').forEach(c => { wireTen(c, c.dataset.agent); c.querySelector('[data-mm-agent]').addEventListener('click', () => window.openAgentTrace?.(c.dataset.agent)); });
    } catch (e) { el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  // On the agent's own page (the drawer) the same ten.
  async function ofAgent(el, id) {
    try {
      const [a] = await api(`${M}/agents?agent=${encodeURIComponent(id)}`);
      if (!a || !el.isConnected) return;
      el.innerHTML = `<p class="ins-section">Its ten memories</p>${tenHtml(a)}${record(a.record)}<div class="mm-list"></div>`;
      wireTen(el, id);
    } catch (e) { el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }

  // ------------------------------------------------------------------ Graph: how two things hang together, and what changed
  const thing = t => `<b>${nice(t.name)}</b> <small class="muted">${esc(t.kind)}</small>`;
  const changeHtml = c => `<article class="mm-card"><header><strong>${nice(c.thing.name)}</strong><span class="mm-tag">${esc(c.thing.kind)}</span></header>
      <ul class="mm-changes">${c.changes.map(x => `<li><span>${esc(x.what)}</span> <del>${nice(typeof x.was === 'object' ? JSON.stringify(x.was) : x.was)}</del> → <ins>${nice(typeof x.is === 'object' ? JSON.stringify(x.is) : x.is)}</ins> <small class="muted">${esc(when(x.at))} · ${esc(x.source)}</small></li>`).join('')}</ul>
      ${c.touches_in_all ? `<footer><small class="muted">It touches ${many(c.touches_in_all, 'thing')}: ${c.touches.map(nice).join(', ')}${c.touches_in_all > c.touches.length ? ' …' : ''}</small></footer>` : ''}</article>`;

  function waysHtml(r) {
    const ways = r.ways.map(w => `<ol class="mm-way">${w.map(s => `<li>${thing(s.from)} <i>${esc(s.is)}</i> ${thing(s.to)}<small class="muted">${s.seen_in ? `Seen in: ${nice(s.seen_in)}` : `From ${esc(s.source)}`} · ${Math.round(s.confidence * 100)}% sure${s.until ? ` · until ${esc(day(s.until))}` : ''}</small></li>`).join('')}</ol>`).join('');
    const both = r.memories_that_name_both || [];
    return `${r.note ? `<p class="empty-note">${nice(r.note)}</p>` : ''}${ways}${both.length ? `<h4>${many(both.length, 'memory names', 'memories name')} both</h4><ul>${both.map(m => `<li>${nice(m.title)} <small class="muted">${esc(m.kind)}, ${esc(day(m.at))}</small></li>`).join('')}</ul>` : ''}
      ${(r.personal || []).length ? `<h4>What you said about both</h4><ul>${r.personal.map(x => `<li>${nice(x)}</li>`).join('')}</ul>` : ''}`;
  }

  async function graph() {
    const el = byId('mmGraph');
    if (el.dataset.drawn) return;
    el.dataset.drawn = '1';
    el.innerHTML = `<article class="card"><header class="card-head"><div><h3>How are these connected?</h3><p>Two names show the way between them, with the proof of every link. One name alone shows what changed about it.</p></div></header>
        <form class="mm-ask" id="mmAsk"><input name="one" class="input" placeholder="A project, file, person, app…" aria-label="First thing" required><span>and</span><input name="other" class="input" placeholder="…and another (optional)" aria-label="Second thing"><button class="button primary small" type="submit">Look</button></form><div id="mmWays"></div></article>
      <article class="card"><header class="card-head"><div><h3>What changed lately</h3><p>What something was, what it is now, and what hangs on it.</p></div></header><div id="mmChanges" class="mm-list"><p class="muted small">Loading…</p></div></article>`;
    byId('mmAsk').addEventListener('submit', async ev => {
      ev.preventDefault();
      const box = byId('mmWays'), f = ev.target.elements;
      box.innerHTML = '<p class="muted small">Looking…</p>';
      try {
        const r = await Owner.api(`${M}/connected?${new URLSearchParams({ one: f.one.value.trim(), other: f.other.value.trim() })}`);
        box.innerHTML = r.changes ? (r.changes.map(changeHtml).join('') || '<p class="empty-note">No change is known about it.</p>') : waysHtml(r);
      } catch (e) { box.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
    });
    try {
      const r = await api(`${M}/changes`), few = 8;
      byId('mmChanges').innerHTML = `${r.changes.slice(0, few).map(changeHtml).join('') || '<p class="empty-note">No change yet.</p>'}
        ${r.changes.length > few ? `<details><summary>${many(r.changes.length - few, 'more change')}</summary>${r.changes.slice(few).map(changeHtml).join('')}</details>` : ''}
        ${r.merges.length ? `<details><summary>${many(r.merges.length, 'time')} two entries turned out to be one thing</summary>${r.merges.map(m => `<div class="mm-row"><span>${thing(m)} is now part of ${m.into ? thing(m.into) : '—'}<small class="muted">${nice(m.why || '')} ${esc(day(m.at))}</small></span><button type="button" class="small-button" data-mm-undo="${esc(m.id)}">They are two</button></div>`).join('')}</details>` : ''}`;
    } catch (e) { byId('mmChanges').innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  document.addEventListener('click', async ev => {
    const b = ev.target.closest('[data-mm-undo]');
    if (!b) return;
    b.disabled = true;
    try { await api(`${M}/merges/${b.dataset.mmUndo}/undo`, { method: 'POST' }); b.closest('.mm-row').remove(); } catch (e) { b.disabled = false; alert(e.message); }
  });

  // ------------------------------------------------------------------ Health: what stands against each other, and how the memory does
  const questionHtml = q => `<article class="mm-card" data-mm-q="${esc(q.id)}"><header><strong>${nice(q.about || 'These two contradict each other')}</strong></header><div class="mm-two">
      ${q.claims.map(c => `<div><p>${nice(c.title)}</p>${Object.keys(c.content || {}).length === 1 ? value(Object.values(c.content)[0]) : value(c.content)}<small class="muted">${esc(when(c.at))}</small><button type="button" class="small-button" data-mm-right="${esc(c.id)}">This one is right</button></div>`).join('')}</div>
      <footer><button type="button" class="small-button" data-mm-right="">Both are right, each in its own case</button></footer></article>`;
  document.addEventListener('click', async ev => {
    const b = ev.target.closest('[data-mm-right]');
    if (!b) return;
    const el = b.closest('[data-mm-q]');
    el.querySelectorAll('button').forEach(x => { x.disabled = true; });
    try { await api(`${M}/questions/${encodeURIComponent(el.dataset.mmQ)}`, post({ right: b.dataset.mmRight || null })); el.remove(); window.dispatchEvent(new Event('agentoodle:next')); }
    catch (e) { el.querySelectorAll('button').forEach(x => { x.disabled = false; }); alert(e.message); }
  });

  async function health(el) {
    try {
      const [h, questions] = await Promise.all([api(`${M}/health`), api(`${M}/questions`)]);
      const n = h.now, c = n.checked_against_the_original || {}, held = c.yes || 0, all = Object.values(c).reduce((a, b) => a + b, 0);
      const tile = (v, name, says) => `<div class="mm-tile"><b>${v}</b><span>${name}</span><small class="muted">${says}</small></div>`;
      el.innerHTML = `<div class="mm-tiles">${[
        tile(num(n.active), 'in use', 'memories an agent can find'),
        tile(num(n.not_sorted_yet), 'not sorted yet', 'they are found all the same'),
        tile(num(n.not_compared_yet), 'not compared yet', 'whether another one says the same or the opposite'),
        tile(num(n.put_together_this_week), 'put together', 'copies made one, in the last 7 days'),
        tile(all ? `${held} of ${all}` : '—', 'held when checked', 'a memory held against the job it came from'),
        tile(`${num(n.used_and_helped)} / ${num(n.used_and_hurt)}`, 'helped / misled', 'when an agent used one')].join('')}</div>
        <article class="card"><header class="card-head"><div><h3>Only you can say</h3><p>Memories that contradict each other, where nothing else decides.</p></div></header><div class="mm-list">${questions.map(questionHtml).join('') || '<p class="empty-note">Nothing contradicts at the moment.</p>'}</div></article>`;
    } catch (e) { el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }

  // ------------------------------------------------------------------ the tabs of Knowledge → Memory
  // ------------------------------------------------------------------ Context: where it all comes from, and what belongs together across the sources
  const STATE = { alive: 'delivers', quiet: 'nothing yet', off: 'off', failing: 'fails', silent: 'silent' };
  const ago = t => { const m = Math.round((Date.now() - new Date(t)) / 60000); return m < 2 ? 'just now' : m < 90 ? `${m} minutes ago` : m < 2880 ? `${Math.round(m / 60)} hours ago` : `on ${day(t)}`; };
  function sourceHtml(s, got) {
    const input = s.key === 'calendar' ? `<form class="mm-ask" data-mm-links><input name="links" class="input" type="password" autocomplete="off" placeholder="${got.calendar_links ? `${many(got.calendar_links, 'link')} kept in the vault; a new one replaces it` : 'https://… secret iCal link'}" aria-label="Secret iCal link of your calendar"><button class="button small primary" type="submit">Save</button></form>` : '';
    return `<div class="mm-source ${esc(s.state)}" data-mm-source="${esc(s.key)}"><i class="mm-dot" title="${esc(STATE[s.state] || s.state)}"></i>
      <div><strong>${nice(s.name)}</strong> <small class="muted">${esc(STATE[s.state] || s.state)}${s.last ? `, last ${esc(ago(s.last))}` : ''}</small><p class="muted small">${nice(s.gives)}</p>
        ${s.state === 'failing' && s.detail ? `<p class="widget-error small">${nice(s.detail)}</p>` : s.state === 'silent' ? '<p class="widget-error small">It is on, but has not answered for more than a day.</p>' : s.on && s.detail ? `<p class="small">${nice(s.detail)}</p>` : ''}${s.needs && (!s.on || input || s.state !== 'alive') ? `<p class="small">${nice(s.needs)}</p>` : ''}${input}</div>
      ${s.switch ? `<label class="switch"><input type="checkbox" data-mm-switch ${s.on ? 'checked' : ''} aria-label="${esc(s.name)} on or off"><span></span></label>` : s.open ? `<a class="small-button" href="${esc(s.open)}">Open</a>` : ''}</div>`;
  }
  let names = {};                                        // key of a source → what it is called
  const sourceName = k => names[k] || (/^memory:/.test(k) ? 'remembered' : /^plans:/.test(k) ? 'your plans' : String(k).replace(/^app:/, ''));
  const togetherHtml = e => {
    const f = e.fields || {};
    if (!e.joined || e.locked) return card(e, acts(e));
    return `<article class="mm-card" data-mm-id="${esc(e.id)}"><header><strong>${nice(e.title)}</strong></header><p class="mm-text">${nice(f.means || e.text)}</p>${f.helps ? `<p><b>What would help:</b> ${nice(f.helps)}</p>` : ''}
      ${(f.made_of || []).length ? `<ul class="mm-parts">${f.made_of.map(p => `<li><span class="mm-tag">${nice(sourceName(p.from))}</span> ${nice(p.what)}</li>`).join('')}</ul>` : ''}
      <footer><small class="muted">${esc(when(e.at))}</small><span class="mm-acts">${acts(e)}</span></footer><div class="mm-trace" hidden></div></article>`;
  };
  async function context(el) {
    try {
      const got = await Owner.api(`${M}/context`), joined = got.connected.filter(e => e.joined), single = got.connected.filter(e => !e.joined);
      const locked = got.connected.some(e => e.locked);
      names = Object.fromEntries(got.sources.map(s => [s.key, s.name]));
      el.innerHTML = `${got.signed_in ? '' : Owner.box(locked ? 'Some of these are private, and switches need you' : 'Switching a source on or off needs you')}
        <article class="card"><header class="card-head"><div><h3>What belongs together</h3><p>Seen only when your sources are read side by side.${got.last ? ` Last read ${esc(ago(got.last))}.` : ''}</p></div><label class="switch" title="Read what comes in and connect it"><input type="checkbox" data-mm-switch="connect" ${got.reading ? 'checked' : ''} aria-label="Read what comes in and connect it"><span></span></label></header>
          <div class="mm-list">${joined.map(togetherHtml).join('') || `<p class="empty-note">${got.reading ? 'Nothing yet. It is said here when, for example, an appointment, a page you read and a document of yours belong to one matter.' : 'This is switched off.'}</p>`}</div></article>
        <article class="card"><header class="card-head"><div><h3>Sources</h3><p>Where Agentoodle gets its picture of your world from. What is off is never read.</p></div></header>
          <div class="mm-sources">${Object.entries(got.groups).map(([g, name]) => { const list = got.sources.filter(s => s.group === g); return list.length ? `<section><h4>${esc(name)}</h4>${list.map(s => sourceHtml(s, got)).join('')}</section>` : ''; }).join('')}</div></article>
        <article class="card"><header class="card-head"><div><h3>Kept from what came in</h3><p>Most of what comes in is not worth keeping. This was.</p></div></header><div class="mm-list">${single.map(togetherHtml).join('') || '<p class="empty-note">Nothing yet.</p>'}</div></article>`;
    } catch (e) { el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  const setSource = (key, body) => Owner.api(`${OV}/sensors/${encodeURIComponent(key)}`, { method: 'PUT', body: JSON.stringify(body) });
  byId('mmContext')?.addEventListener('change', async ev => {
    const b = ev.target.closest('[data-mm-switch]');
    if (!b) return;
    b.disabled = true;
    try { await setSource(b.dataset.mmSwitch || b.closest('[data-mm-source]').dataset.mmSource, { enabled: b.checked }); await context(byId('mmContext')); }
    catch (e) { b.checked = !b.checked; b.disabled = false; alert(/sign-in/i.test(e.message) ? 'Sign in with your owner passphrase first (at the top of this page).' : e.message); }
  });
  byId('mmContext')?.addEventListener('submit', async ev => {
    const form = ev.target.closest('[data-mm-links]');
    if (!form) return;
    ev.preventDefault();
    try { await setSource('calendar', { enabled: true, config: { sources: form.elements.links.value.split(/\s+/).filter(Boolean) } }); await context(byId('mmContext')); }
    catch (e) { alert(/sign-in/i.test(e.message) ? 'Sign in with your owner passphrase first (at the top of this page).' : e.message); }
  });

  const TABS = ['work', 'world', 'agents', 'context', 'graph', 'health'];
  let tab = 'work';
  function show(name, force = true) {
    tab = TABS.includes(name) ? name : 'work';
    document.querySelectorAll('[data-mm-tab]').forEach(b => { b.classList.toggle('active', b.dataset.mmTab === tab); b.setAttribute('aria-selected', b.dataset.mmTab === tab); });
    document.querySelectorAll('[data-mm-pane]').forEach(p => { p.hidden = p.dataset.mmPane !== tab; });
    if (location.hash.startsWith('#/memory')) history.replaceState(null, '', `#/memory?tab=${tab}`);
    if (!force) return;
    if (tab === 'work' || tab === 'world') shelves(byId(tab === 'work' ? 'mmWork' : 'mmWorld'), tab);
    else if (tab === 'agents') agents(byId('mmAgents'));
    else if (tab === 'context') context(byId('mmContext'));
    else if (tab === 'graph') { graph(); window.AgentoodleMemoryMap?.refresh(true).catch(console.warn); }
    else { health(byId('mmHealth')); window.AgentoodleMemoryMap?.refresh(true).catch(console.warn); }
  }
  byId('mmTabs')?.addEventListener('click', ev => { const b = ev.target.closest('[data-mm-tab]'); if (b) show(b.dataset.mmTab); });

  // ------------------------------------------------------------------ Profile: everything remembered about the person
  const DRAWER = { identity: 'Who you are', preferences: 'How you want things', goals: 'What you mean to do', people: 'People', knowledge: 'What you told or noted', behaviour: 'Habits', episodic: 'What happened', diary: 'Diary', emotional: 'How things make you feel',
    predictions: 'What you may need next', permissions: 'What you allowed', temporal: 'What is changing' };
  let opened = new Set(), needle = '';
  async function personal() {
    const el = byId('personalBody');
    if (!el) return;
    try {
      const [got, sorted] = await Promise.all([Owner.api('/api/v1/profile/memory'), Owner.api(`${M}/entries?domain=personal`)]);
      const all = [...got.entries, ...sorted.entries.map(e => ({ ...e, of_the_common: true }))];
      const groups = new Map();
      for (const e of all) { const k = String((e.memory || [])[0] || 'personal.knowledge').split('.')[1]; groups.set(k, [...(groups.get(k) || []), e]); }
      const draw = () => {
        const w = needle.toLowerCase();
        el.querySelector('.mm-groups').innerHTML = [...groups].map(([k, list]) => [k, list.filter(e => !w || `${e.title || ''} ${e.text} ${e.quote || ''}`.toLowerCase().includes(w))]).filter(([, l]) => l.length).map(([k, l]) => `
          <details data-mm-group="${esc(k)}" ${w || opened.has(k) ? 'open' : ''}><summary>${esc(DRAWER[k] || words(k))} <span class="muted">${l.length}</span></summary><div class="mm-list">${l.map(e => card(e, e.of_the_common ? acts(e)
            : `${String(e.id).startsWith('vault:') ? `<button type="button" class="small-button" data-why="memory" data-ref="${esc(e.id.slice(6))}">Why?</button>` : ''}${/pending|disputed/.test(e.status || '') ? '<button type="button" class="small-button success" data-mm-say="confirm">That is right</button>' : ''}<button type="button" class="small-button" data-mm-say="edit">Edit</button><button type="button" class="small-button" data-mm-say="delete">Delete</button>`)).join('')}</div></details>`).join('')
          || `<p class="empty-note">${w ? 'Nothing here says that.' : 'Nothing is remembered about you yet.'}</p>`;
        el.querySelectorAll('[data-mm-group]').forEach(d => d.addEventListener('toggle', () => { if (d.open) opened.add(d.dataset.mmGroup); else opened.delete(d.dataset.mmGroup); }));
      };
      const about = got.signed_in ? Object.keys(await Owner.api(`${OV}/vault/consents`)) : [];
      const tell = got.signed_in ? `<form class="mm-ask" id="mmTell"><input name="text" class="input" placeholder="Tell me something about you that should be remembered…" aria-label="Something to remember" required><input name="days" class="input mm-days" type="number" min="1" placeholder="for … days" title="Leave empty when it is to stay" aria-label="For how many days"><select name="about" aria-label="What it is about">${about.map(c => `<option value="${esc(c)}">${esc(words(c))}</option>`).join('')}</select><button class="button primary small" type="submit">Remember</button></form>` : '';
      el.innerHTML = `${tell}${got.signed_in ? '' : Owner.box(got.locked ? `${many(got.locked, 'private entry is', 'private entries are')} locked` : 'Private entries are locked')}<input type="search" class="mm-search" placeholder="Search in what is remembered about you…" aria-label="Search" value="${esc(needle)}"><div class="mm-groups"></div>`;
      byId('mmTell')?.addEventListener('submit', async ev => {
        ev.preventDefault();
        const f = ev.target.elements;
        try { await Owner.api(`${OV}/vault/memories`, post({ category: f.about.value, statement: f.text.value.trim(), temporary_days: Number(f.days.value) || null })); personal(); } catch (e) { alert(e.message); }
      });
      el.querySelector('.mm-search').addEventListener('input', e => { needle = e.target.value.trim(); draw(); });
      draw();
    } catch (e) { el.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  byId('personalBody')?.addEventListener('click', async ev => {
    const b = ev.target.closest('[data-mm-say]');
    if (!b) return;
    const el = b.closest('.mm-card'), id = el.dataset.mmId, what = b.dataset.mmSay;
    let text = '';
    if (what === 'edit') {
      const now = el.querySelector('.mm-text')?.textContent || el.querySelector('header strong').textContent;
      const start = id.startsWith('profile:') && !id.startsWith('profile:facts:') ? now.replace(/^[^:]+:\s*/, '') : now;
      text = await AgentoodleUI.prompt('What is right?', start, { title: 'Put it right', confirmLabel: 'Save' });
      if (!text || text === start) return;
    } else if (what === 'delete' && !await AgentoodleUI.confirm('Delete this for good? No agent will be told it again.', { title: 'Delete what is remembered', confirmLabel: 'Delete', danger: true })) return;
    b.disabled = true;
    try { await Owner.api(`/api/v1/profile/memory/${encodeURIComponent(id)}`, post({ what, text })); await personal(); window.AgentoodleProfile?.refresh?.(); }
    catch (e) { b.disabled = false; alert(e.message); }
  });

  window.addEventListener('agentoodle:owner', () => {
    if (!byId('memorySection').hidden) show(tab);
    if (!byId('profileSection').hidden) personal();
  });
  window.AgentoodleOwner = Owner;
  window.AgentoodlePersonal = { refresh: personal };
  window.AgentoodleMemory = {
    async refresh() { const t = (location.hash.match(/[?&]tab=([\w-]+)/) || [])[1]; show(t || tab); },
    filter(filters) { tab = 'graph'; navigate('memory'); show('graph'); window.AgentoodleMemoryMap?.filter(filters); byId('memGraph')?.scrollIntoView({ block: 'center' }); },
    ofAgent,
  };
  if (!byId('memorySection').hidden) window.AgentoodleMemory.refresh();
  if (!byId('profileSection').hidden) personal();
})();
