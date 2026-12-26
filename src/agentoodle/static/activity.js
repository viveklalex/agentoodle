// ---------------------------------------------------------------------------
// Activity — what the platform does by itself: why, what came of it, what it cost, what it needs from the person.
// Depends on app.js helpers: api, escapeHtml.
// ---------------------------------------------------------------------------
(() => {
  const esc = value => escapeHtml(String(value ?? ''));
  const body = () => document.getElementById('activityBody');
  const open = { done: 8, left_out: 0 };
  let data = null, timer = null, shown = '';

  const many = n => n >= 1e6 ? `${(n / 1e6).toFixed(1)} M` : n >= 1000 ? `${Math.round(n / 1000)} k` : String(n || 0);
  const lasting = s => s >= 3600 ? `${(s / 3600).toFixed(1)} h` : s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s || 0)} s`;
  const cost = a => a.tokens || a.seconds ? `${many(a.tokens)} tokens · ${lasting(a.seconds)}` : '';
  const when = t => t ? new Date(t).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : '';
  const worth = n => n == null ? '' : `<span class="ac-worth ${n >= 7 ? 'high' : n >= 4 ? 'mid' : 'low'}" title="How much it was worth, 0 to 10">${n >= 7 ? 'Very useful' : n >= 4 ? 'Useful' : n >= 2 ? 'Little use' : 'No use'} · ${n}/10</span>`;
  const line = (label, text) => text ? `<div class="ac-line"><b>${label}</b><span>${esc(text)}</span></div>` : '';
  const section = (title, note, html) => html ? `<section class="card ac-section"><div class="card-head"><div><h3>${title}</h3>${note ? `<p>${note}</p>` : ''}</div></div>${html}</section>` : '';

  function now(a) {
    return `<article class="ac-item"><header><h4><i class="ac-dot${a.queued || a.waits_for ? ' still' : ''}"></i>${esc(a.title)}</h4><span class="ac-meta">${esc(cost(a))}</span></header>
      ${line('Why', a.why)}${line('Hopes for', a.expects)}${line('Changed', a.decided && a.tokens ? a.decided : '')}${line('Now', a.waits_for ? `Waits for your permission: ${a.waits_for}` : a.queued ? 'Waits for its turn' : a.now)}
      <footer>${a.waits_for ? '<a class="button primary small" href="#/approvals">Decide</a>' : ''}<button class="button ghost small" data-ac-stop="${esc(a.id)}">Stop</button>${a.task_id ? `<button class="button ghost small" data-ac-tell="${esc(a.task_id)}">Tell it something</button><button class="button ghost small" data-ac-open="${esc(a.task_id)}">See its steps</button>` : ''}</footer></article>`;
  }
  function question(a) {
    return `<article class="ac-item ask"><header><h4>${esc(a.question.text || a.title)}</h4></header>${line('Why', a.source === 'review' ? '' : a.why)}${line('Hopes for', a.expects)}
      <footer>${(a.question.options || []).map((o, n) => `<button class="button ${n ? 'ghost' : 'primary'} small" data-ac-answer="${esc(a.id)}" data-option="${n}">${esc(o.label)}</button>`).join('')}</footer></article>`;
  }
  function done(a) {
    const options = (a.question.options || []).map((o, n) => `<button class="button ghost small" data-ac-answer="${esc(a.id)}" data-option="${n}">${esc(o.label)}</button>`).join('');
    const state = { failed: 'Did not work', stopped: 'Stopped' }[a.status];
    return `<article class="ac-item"><header><h4>${esc(a.title)}</h4><span class="ac-meta">${state ? `<span class="ac-worth low">${state}</span>` : ''}${worth(a.worth)}</span></header>
      ${line(a.source === 'review' ? 'Decided' : 'Brought', a.found)}${line('Why', a.source === 'review' || a.status === 'stopped' ? a.decided || a.why : a.why)}${line('Learned', a.lesson)}
      <footer><span class="ac-meta">${esc([when(a.at), cost(a)].filter(Boolean).join(' · '))}</span>${options}${a.source === 'job' ? `
        <button class="ac-vote${a.feedback === 1 ? ' on' : ''}" data-ac-vote="${esc(a.id)}" data-useful="1" aria-pressed="${a.feedback === 1}">Useful</button><button class="ac-vote${a.feedback === -1 ? ' on' : ''}" data-ac-vote="${esc(a.id)}" data-useful="0" aria-pressed="${a.feedback === -1}">Not useful</button>` : ''}</footer></article>`;
  }
  const short = a => `<article class="ac-item"><header><h4>${esc(a.title)}</h4><span class="ac-meta">${a.status === 'later' ? 'later' : a.status === 'waiting' ? 'next' : esc(when(a.at))}</span></header>${line('Why', a.why)}${line(a.status === 'left_out' ? 'Left out because' : 'Decided', a.decided)}
      ${a.status === 'left_out' ? '' : `<footer><button class="button ghost small" data-ac-stop="${esc(a.id)}">Leave it out</button></footer>`}</article>`;
  const more = (key, all) => all.length > open[key] ? `<button class="button ghost small" data-ac-more="${key}">Show ${all.length - open[key]} more</button>` : '';

  function plans(list) {
    return `<div class="table-wrap"><table class="ac-plans"><thead><tr><th>What</th><th>Set up by</th><th>Next</th><th>Runs in 7 days</th><th>Used</th><th>Worth</th></tr></thead><tbody>${list.map(p => `<tr><td><b>${esc(p.name)}</b>${p.review ? `<div class="muted">${esc(p.review)}</div>` : ''}</td>
      <td>${p.by === 'me' ? 'Agentoodle' : 'You'}</td><td>${esc(when(p.next))}</td><td>${p.runs}</td><td>${many(p.tokens)} tokens</td><td>${p.worth == null ? '<span class="muted">not judged yet</span>' : worth(Math.round(p.worth))}</td></tr>`).join('')}</tbody></table></div>`;
  }

  function render() {
    const d = data, day = d.day, share = day.tokens ? Math.round(100 * day.tokens_for_something_useful / day.tokens) : null;
    const asks = d.needs_you.length + d.now.filter(a => a.waits_for).length;
    const html = `
      <div class="ac-top"><p class="ac-now">${d.now.length ? `Working on ${d.now.length === 1 ? 'one thing' : `${d.now.length} things`} by myself.` : 'Nothing is running by itself right now.'} ${asks ? `<b>${asks === 1 ? 'One thing needs' : `${asks} things need`} you.</b>` : 'Nothing needs you.'}</p>
        <dl><div><dt>Last 24 hours</dt><dd>${day.activities} activities</dd></div><div><dt>Used</dt><dd>${many(day.tokens)} tokens · ${lasting(day.minutes * 60)}</dd></div><div><dt>Went into something useful</dt><dd>${share == null ? '–' : `${share} %`}</dd></div><div><dt>Last 7 days</dt><dd>${d.week.activities} · ${many(d.week.tokens)} tokens</dd></div></dl></div>
      ${section('Needs you', '', d.needs_you.map(question).join(''))}
      ${section('Now', 'What runs by itself. What you asked for in a chat is not listed here.', d.now.map(now).join(''))}
      ${section('Up next', 'Weighed and found worth its price. The most useful comes first.', d.next.map(short).join(''))}
      ${section('Repeating work', 'Judged again after every few runs. What Agentoodle set up itself and brings nothing, it slows down or removes by itself; for yours it asks.', d.plans.length ? plans(d.plans) : '')}
      ${section('Done, and what came of it', 'Your answer to “Useful” counts most when it decides what to do next.', d.done.slice(0, open.done).map(done).join('') + more('done', d.done))}
      ${section('Learned for the next time', '', d.lessons.length ? `<ul class="ac-lessons">${d.lessons.map(l => `<li>${esc(l.text)} <span class="muted">${esc(l.from)}</span></li>`).join('')}</ul>` : '')}
      ${section('Left out', 'Ideas that were not worth their price, and why.', d.left_out.length ? d.left_out.slice(0, open.left_out).map(short).join('') + more('left_out', d.left_out) : '')}`;
    if (html === shown) return;
    shown = html;
    body().innerHTML = html;
  }

  function badge() {
    const n = data ? data.needs_you.length : 0, el = document.getElementById('navActivityBadge');
    if (el) { el.hidden = !n; el.textContent = n; }
  }
  async function refresh() {
    clearTimeout(timer);
    try { data = await api('/api/v1/activities'); badge(); if (currentRoute === 'activity') render(); }
    catch (error) { if (currentRoute === 'activity') body().innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; shown = ''; }
    timer = setTimeout(() => { if (!document.hidden) refresh(); else timer = setTimeout(refresh, 15000); }, currentRoute === 'activity' ? 5000 : 60000);
  }
  async function send(button, path, payload) {
    button.disabled = true;
    try { await api(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload || {}) }); }
    catch (error) { button.disabled = false; button.textContent = error.message; return; }
    shown = ''; await refresh();
  }
  document.addEventListener('click', event => {
    const b = event.target.closest('#activityBody button');
    if (!b) return;
    const s = b.dataset;
    if (s.acTell) { const text = (prompt('What should this job know or do differently? It hears it before its next step.') || '').trim(); if (text) send(b, `/api/v1/tasks/${s.acTell}/tell`, { text }); }
    else if (s.acStop) send(b, `/api/v1/activities/${s.acStop}/stop`);
    else if (s.acAnswer) send(b, `/api/v1/activities/${s.acAnswer}/answer`, { option: Number(s.option) });
    else if (s.acVote) send(b, `/api/v1/activities/${s.acVote}/feedback`, { useful: b.classList.contains('on') ? null : s.useful === '1' });
    else if (s.acMore) { open[s.acMore] += 20; shown = ''; render(); }
    else if (s.acOpen) { location.hash = '#/executions'; setTimeout(() => window.AgentoodleExecutions?.open(s.acOpen), 50); }
  });
  window.AgentoodleActivity = { refresh };
  setTimeout(refresh, 1500);
})();
