// ---------------------------------------------------------------------------
// Autonomous (Jobs -> Autonomous) — compact triage, budget/signal bar, standing rules & mode control.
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
  const section = (title, note, html, right = '') => html ? `<section class="card ac-section"><div class="card-head"><div><h3>${title}</h3>${note ? `<p>${note}</p>` : ''}</div>${right}</div>${html}</section>` : '';

  function now(a) {
    return `<article class="ac-item"><header><h4><i class="ac-dot${a.queued || a.waits_for ? ' still' : ''}"></i>${esc(a.title)}</h4><span class="ac-meta">${esc(cost(a))}</span></header>
      ${line('Why', a.why)}${line('Now', a.waits_for ? `Waits for permission: ${a.waits_for}` : a.queued ? 'Queued' : a.now)}
      <footer>${a.waits_for ? '<a class="button primary small" href="#/approvals">Decide</a>' : ''}<button class="button ghost small" data-ac-stop="${esc(a.id)}">Stop</button>${a.task_id ? `<button class="button ghost small" data-ac-tell="${esc(a.task_id)}">Tell it</button><button class="button ghost small" data-ac-open="${esc(a.task_id)}">See steps</button>` : ''}</footer></article>`;
  }

  function question(a) {
    const opts = (a.question?.options || []);
    const dup = a.dup_count > 1 ? `<span class="ac-dup">+${a.dup_count - 1} similar</span>` : '';
    const est = a.est_tokens ? `<span class="ac-est">~${many(a.est_tokens)} tok</span>` : '';
    const buttons = opts.map((o, n) => {
      const kind = o.do === 'start' ? 'primary' : o.do === 'always' ? 'ghost ac-opt-allow' : o.do === 'never' ? 'ghost ac-opt-never' : 'ghost';
      return `<button class="button ${kind} small" data-ac-answer="${esc(a.id)}" data-option="${n}">${esc(o.label)}</button>`;
    }).join('');
    return `<article class="ac-row">
      <details class="ac-row-main">
        <summary><span class="ac-row-title">${esc(a.question?.text || a.title)}</span>${dup}${est}</summary>
        <div class="ac-row-detail">${line('Why', a.source === 'review' ? '' : a.why)}${line('Topic', a.title !== (a.question?.text || '') ? a.title : '')}</div>
      </details>
      <div class="ac-row-actions">${buttons}</div>
    </article>`;
  }

  function done(a) {
    const options = (a.question?.options || []).map((o, n) => `<button class="button ghost small" data-ac-answer="${esc(a.id)}" data-option="${n}">${esc(o.label)}</button>`).join('');
    const state = { failed: 'Did not work', stopped: 'Stopped' }[a.status];
    return `<article class="ac-item"><header><h4>${esc(a.title)}</h4><span class="ac-meta">${state ? `<span class="ac-worth low">${state}</span>` : ''}${worth(a.worth)}</span></header>
      ${line(a.source === 'review' ? 'Decided' : 'Result', a.found)}${line('Why', a.source === 'review' || a.status === 'stopped' ? a.decided || a.why : a.why)}${line('Learned', a.lesson)}
      <footer><span class="ac-meta">${esc([when(a.at), cost(a)].filter(Boolean).join(' · '))}</span>${a.task_id ? `<button class="button ghost small" data-ac-open="${esc(a.task_id)}">See steps</button>` : ''}${options}${a.source === 'job' ? `
        <button class="ac-vote${a.feedback === 1 ? ' on' : ''}" data-ac-vote="${esc(a.id)}" data-useful="1" aria-pressed="${a.feedback === 1}">Useful</button><button class="ac-vote${a.feedback === -1 ? ' on' : ''}" data-ac-vote="${esc(a.id)}" data-useful="0" aria-pressed="${a.feedback === -1}">Not useful</button>` : ''}</footer></article>`;
  }
  const short = a => `<article class="ac-item"><header><h4>${esc(a.title)}</h4><span class="ac-meta">${a.kept ? 'kept in memory · ' : ''}${a.status === 'later' ? 'later' : a.status === 'waiting' ? 'next' : esc(when(a.at))}</span></header>${line('Why', a.why)}${line(a.status === 'left_out' ? 'Skipped' : 'Decided', a.decided)}
      ${a.status === 'left_out' ? '' : `<footer><button class="button ghost small" data-ac-stop="${esc(a.id)}">Skip</button></footer>`}</article>`;
  const more = (key, all) => all.length > open[key] ? `<button class="button ghost small" data-ac-more="${key}">Show ${all.length - open[key]} more</button>` : '';

  function plans(list) {
    return `<div class="table-wrap"><table class="ac-plans"><thead><tr><th>What</th><th>Set up by</th><th>Next</th><th>Runs (7d)</th><th>Used</th><th>Worth</th></tr></thead><tbody>${list.map(p => `<tr><td><b>${esc(p.name)}</b>${p.review ? `<div class="muted">${esc(p.review)}</div>` : ''}</td>
      <td>${p.by === 'me' ? 'Agentoodle' : 'You'}</td><td>${esc(when(p.next))}</td><td>${p.runs}</td><td>${many(p.tokens)} tokens</td><td>${p.worth == null ? '<span class="muted">unrated</span>' : worth(Math.round(p.worth))}</td></tr>`).join('')}</tbody></table></div>`;
  }

  function render() {
    const d = data, day = d.day, share = day.tokens ? Math.round(100 * day.tokens_for_something_useful / day.tokens) : null;
    const cfg = d.settings || { mode: 'balanced', daily_token_budget: 10000000, budget_pct: 0, always_allow_count: 0, never_ask_count: 0 };
    const rulesCount = (cfg.always_allow_count || 0) + (cfg.never_ask_count || 0);
    const asks = d.needs_you.length + d.now.filter(a => a.waits_for).length;
    const visibleNeeds = d.needs_you.filter(a => !a.is_dup);
    const dupHidden = d.needs_you.length - visibleNeeds.length;
    const meterTone = cfg.budget_pct >= 100 || (share != null && share < 40) ? 'bad' : cfg.budget_pct >= 75 ? 'warn' : 'good';
    const modeBtns = [['quiet', 'Quiet'], ['balanced', 'Balanced'], ['proactive', 'Proactive']].map(([k, lbl]) =>
      `<button type="button" class="${cfg.mode === k ? 'on' : ''}" data-ac-mode="${k}" aria-pressed="${cfg.mode === k}">${lbl}</button>`
    ).join('');
    const rulesBtn = rulesCount ? `<button type="button" class="button ghost small" data-ac-clear-rules="1" title="Clear ${rulesCount} saved Always/Never rules">${rulesCount} rule${rulesCount === 1 ? '' : 's'} · Reset</button>` : '';
    const needsRight = d.needs_you.length
      ? `<div class="ac-head-tools">${rulesBtn}<button type="button" class="button ghost small" data-ac-dismiss-all="1">Dismiss all (${d.needs_you.length})</button></div>`
      : (rulesBtn ? `<div class="ac-head-tools">${rulesBtn}</div>` : '');
    const needsHtml = visibleNeeds.length
      ? `<div class="ac-triage">${visibleNeeds.map(question).join('')}</div>${dupHidden ? `<p class="ac-dup-note">${dupHidden} near-duplicate prompt${dupHidden === 1 ? '' : 's'} grouped above — Dismiss all clears them too.</p>` : ''}`
      : '';
    const kinds = { goal: 'your goals and requests', project: 'your projects', world: 'news that touches them', opportunistic: 'other ideas' };
    const room = Object.entries(d.attention?.budgets || {}).map(([k, b]) => `${kinds[k] || k} <b>${b.used}</b> of ${b.limit}`).join(' · ');
    const html = `
      <div class="ac-top">
        <div class="ac-top-row">
          <p class="ac-now">${d.now.length ? `<b>${d.now.length} running</b>.` : 'Nothing running.'} ${asks ? `<b>${asks} need${asks === 1 ? 's' : ''} you.</b>` : '<span class="muted">All clear — nothing needs you.</span>'}</p>
          <div class="ac-modes" role="group" aria-label="Autonomy level"><span>Autonomy</span>${modeBtns}</div>
        </div>
        <div class="ac-meter-wrap">
          <div class="ac-meter ${meterTone}"><i style="width:${Math.min(100, cfg.budget_pct || 0)}%"></i></div>
          <span class="ac-meter-lbl">Today: <b>${many(day.tokens)}</b> / ${many(cfg.daily_token_budget)} tokens (${cfg.budget_pct || 0}%) · Useful: <b class="ac-share ${share != null && share < 40 ? 'low' : ''}">${share == null ? '–' : `${share}%`}</b> · 7d: ${d.week.activities} runs · ${many(d.week.tokens)}</span>
          ${room ? `<span class="ac-meter-lbl">Work it may give itself today: ${room} <button type="button" class="button ghost small" data-ac-limits="1">Change</button></span>` : ''}
        </div>
      </div>
      ${section('Needs you', 'Click a row for context. Always/Never saves a standing rule.', needsHtml, needsRight)}
      ${section('Now', 'Autonomous work currently running.', d.now.map(now).join(''))}
      ${section('Up next', 'Queued by expected usefulness.', d.next.map(short).join(''))}
      ${section('Repeating work', 'Low-value self-created jobs are automatically slowed down or removed.', d.plans.length ? plans(d.plans) : '')}
      ${section('Done', 'Your Useful vote steers future autonomous priority.', d.done.slice(0, open.done).map(done).join('') + more('done', d.done))}
      ${section('Lessons learned', '', d.lessons.length ? `<ul class="ac-lessons">${d.lessons.map(l => `<li>${esc(l.text)} <span class="muted">${esc(l.from)}</span></li>`).join('')}</ul>` : '')}
      ${section('Skipped', 'What was noticed and is not worth work. Some of it is kept in memory; nothing was started.', d.left_out.length ? d.left_out.slice(0, open.left_out).map(short).join('') + more('left_out', d.left_out) : '')}`;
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
  document.addEventListener('click', async event => {
    const b = event.target.closest('#activityBody button');
    if (!b) return;
    const s = b.dataset;
    if (s.acTell) { const text = ((await AgentoodleUI.prompt('What should this job know or do differently? It hears it before its next step.', '', { title: 'Tell this job', confirmLabel: 'Send' })) || '').trim(); if (text) send(b, `/api/v1/tasks/${s.acTell}/tell`, { text }); }
    else if (s.acStop) send(b, `/api/v1/activities/${s.acStop}/stop`);
    else if (s.acAnswer) send(b, `/api/v1/activities/${s.acAnswer}/answer`, { option: Number(s.option) });
    else if (s.acVote) send(b, `/api/v1/activities/${s.acVote}/feedback`, { useful: b.classList.contains('on') ? null : s.useful === '1' });
    else if (s.acDismissAll) { if (await AgentoodleUI.confirm('Dismiss all pending autonomous questions?', { title: 'Dismiss all', confirmLabel: 'Dismiss', danger: true })) send(b, '/api/v1/activities/dismiss-all'); }
    else if (s.acMode) send(b, '/api/v1/activities/settings', { mode: s.acMode });
    else if (s.acClearRules) { if (await AgentoodleUI.confirm('Clear all saved Always/Never rules?', { title: 'Clear rules', confirmLabel: 'Clear', danger: true })) send(b, '/api/v1/activities/settings', { clear_rules: true }); }
    else if (s.acLimits) {
      const now = Object.entries(data.attention.budgets).map(([k, v]) => `${k} ${v.limit}`).join(', ');
      const text = await AgentoodleUI.prompt('How many pieces of work may it give itself in a day? goal: what you set or asked. project: what you work on. world: news that touches these. opportunistic: anything else. 0 means none.', now, { title: 'Work it may give itself', confirmLabel: 'Save' });
      const attention = Object.fromEntries([...(text || '').matchAll(/([a-z]+)\s*[:=]?\s*(\d+)/gi)].map(m => [m[1].toLowerCase(), Number(m[2])]));
      if (Object.keys(attention).length) send(b, '/api/v1/activities/settings', { attention });
    }
    else if (s.acMore) { open[s.acMore] += 20; shown = ''; render(); }
    else if (s.acOpen) window.AgentoodleExecutions?.open(s.acOpen);
  });
  window.AgentoodleActivity = { refresh };
  setTimeout(refresh, 1500);
})();
