// The receipt under an answer: what was done for it, what each statement rests on, and the way back. Used by chat.js and the job page.
(() => {
  const esc = v => escapeHtml(v);
  const known = new Map();                       // taskId -> { data, open, asking, error, said }
  const UNDONE = { made: 'Made', changed: 'Changed', moved: 'Moved', deleted: 'Deleted' };
  const RESTS = {
    step: ['✓', 'Shown', 'ok'], question: ['✓', 'You said it', 'ok'],
    own_work: ['≈', 'Worked out', 'own'], nothing: ['?', 'Not shown', 'no'],
  };
  const n = (count, one, many) => `${count} ${count === 1 ? one : many}`;
  const took = s => s == null ? '' : s < 90 ? `${s} s` : `${Math.round(s / 60)} min`;

  function line(r) {
    const undone = r.changes.length && r.changes.every(c => c.undone);
    return [
      r.steps.length ? n(r.steps.length, 'step', 'steps') : 'From what it knows, nothing looked up',
      r.pages.length ? n(r.pages.length, 'page read', 'pages read') : '',
      r.changes.length ? `${n(r.changes.length, 'file changed', 'files changed')}${undone ? ', taken back' : ''}` : '',
      r.checked ? (r.checked.put_right ? 'read over and put right' : r.checked.fine ? 'read over' : 'read over: a doubt') : '',
      took(r.seconds)].filter(Boolean).join(' · ');
  }

  function statements(entry) {
    if (entry.asking) return '<p class="rc-note">Looking up what each statement rests on…</p>';
    if (entry.error) return `<p class="rc-note bad">${esc(entry.error)} <button class="rc-link" data-rc-prove>Try again</button></p>`;
    const list = entry.data.proof;
    if (!list) return '';
    if (!list.length) return '<p class="rc-note">There is nothing in this answer to look up.</p>';
    return `<ul class="rc-list">${list.map(s => {
      const [icon, name, cls] = RESTS[s.rests_on] || RESTS.nothing;
      return `<li class="rc-${cls}"><i aria-hidden="true">${icon}</i><div><span>${esc(s.statement)}</span>
        <small>${name}${s.step ? ` in step ${s.step}` : ''}${s.words ? `: “${esc(s.words)}”` : s.rests_on === 'nothing' ? ': nothing in the record shows it, so check it yourself' : ''}</small></div></li>`;
    }).join('')}</ul>`;
  }

  function contractHtml(entry) {
    const ct = entry.data.contract;
    if (!ct || !Array.isArray(ct.clauses) || !ct.clauses.length) return '';
    const icon = st => st === 'proved' ? '✓' : st === 'gap' ? '!' : '◎';
    const cls = st => st === 'proved' ? 'ok' : st === 'gap' ? 'no' : 'own';
    return `<section><h4>Outcome Contract <small class="muted">deterministic code checks — zero LLM</small></h4>
      <ul class="rc-list">${ct.clauses.map(c => `<li class="rc-${cls(c.status)}"><i aria-hidden="true">${icon(c.status)}</i>
        <div><span><strong>${esc(c.label)}</strong> — ${esc(c.detail)}</span>
          ${c.items?.length ? `<small>${esc(c.items.join(' · '))}</small>` : ''}</div></li>`).join('')}</ul></section>`;
  }

  function body(entry) {
    const r = entry.data;
    const steps = r.steps.map(s => `<li class="${s.ok ? '' : 'rc-failed'}"><details><summary><b>${s.n}</b> ${esc(s.what || s.tool)}${s.ok ? '' : ' <em>did not work</em>'}</summary>
      <pre>${esc(JSON.stringify(s.with, null, 1))}\n\n${esc(s.came_back)}</pre></details></li>`).join('');
    const changes = r.changes.map(c => `<li><div><span>${UNDONE[c.did] || c.did} <code>${esc(c.path)}</code>${c.from ? ` from <code>${esc(c.from)}</code>` : ''}</span></div>
      ${c.undone ? '<small>Taken back</small>' : c.can_undo ? `<button class="small-button" data-rc-undo="${c.id}">Undo</button>` : '<small>No earlier version was kept</small>'}</li>`).join('');
    return `${contractHtml(entry)}
      ${r.steps.length || r.proof ? `<section><h4>What each statement rests on</h4>${statements(entry)}</section>` : ''}
      ${changes ? `<section><h4>What was changed${r.can_undo && r.changes.length > 1 ? '<button class="small-button" data-rc-undo="">Undo everything</button>' : ''}</h4><ul class="rc-changes">${changes}</ul>
        ${entry.said ? `<p class="rc-note ${entry.bad ? 'bad' : ''}">${esc(entry.said)}</p>` : ''}</section>` : ''}
      ${r.lasting.length ? `<section><h4>What cannot be taken back</h4><ul>${r.lasting.map(x => `<li>Step ${x.n}: ${esc(x.what || x.tool)}</li>`).join('')}</ul></section>` : ''}
      ${r.checked?.found ? `<section><h4>What the second reader said</h4><p class="rc-note">${esc(r.checked.found)}</p></section>` : ''}
      ${steps ? `<section><h4>What was done</h4><ol class="rc-steps">${steps}</ol></section>` : ''}`;
  }

  // Whether the answer was right: the person's word is what the agents learn most from.
  function rating(entry) {
    const r = entry.data.rated;
    if (!['completed', 'failed'].includes(entry.data.status)) return '';
    if (entry.telling) return `<form class="rc-tell" data-rc-tell><input type="text" name="words" placeholder="What was wrong, or how do you want it?" aria-label="What was wrong"><button class="small-button">Send</button></form>`;
    return `<span class="rc-rate"><button type="button" data-rc-rate="1" class="${r?.right === true ? 'on' : ''}" aria-pressed="${r?.right === true}">Right</button>
      <button type="button" data-rc-rate="" class="${r?.right === false ? 'on' : ''}" aria-pressed="${r?.right === false}">Not right</button>${entry.thanks ? `<small>${esc(entry.thanks)}</small>` : ''}</span>`;
  }

  async function rate(id, right, words = '') {
    const entry = known.get(id), before = entry.data.rated;
    entry.data.rated = { right, words }; entry.telling = !right && !words; entry.thanks = words ? 'Thank you, the agents learn from it.' : '';
    redraw(id);
    if (entry.telling) document.querySelector(`[data-receipt="${CSS.escape(id)}"] .rc-tell input`)?.focus();
    try { await api(`/api/v1/tasks/${id}/rate`, { method: 'POST', body: JSON.stringify({ right, words }) }); }
    catch (error) { entry.data.rated = before; entry.telling = false; entry.thanks = `That was not kept: ${error.message}`; redraw(id); }
  }

  function wowRow(entry) {
    const r = entry.data;
    const parts = [];
    const ct = r.contract;
    if (ct && ct.total) {
      if (ct.gaps > 0) {
        parts.push(`<button type="button" class="rc-stamp gap" data-rc-open title="Click to inspect unproved clauses">⚠ ${ct.proved}/${ct.total} Proved · ${ct.gaps} gap${ct.gaps === 1 ? '' : 's'}</button>`);
      } else if (ct.verdict === 'proved') {
        parts.push(`<button type="button" class="rc-stamp ok" data-rc-open title="Verified deterministically in Python">✓ ${ct.proved}/${ct.total} Proved</button>`);
      } else {
        parts.push(`<button type="button" class="rc-stamp eyes" data-rc-open title="Some claims require your judgment">◎ ${ct.proved} proved · ${ct.needs_eyes} needs eyes</button>`);
      }
    }
    const c = r.compounding;
    if (c && c.run_number >= 2) {
      const bits = [`Run #${c.run_number}`];
      if (c.speedup && c.speedup >= 1.15) bits.push(`${c.speedup}× faster`);
      if (c.token_saved_pct && c.token_saved_pct >= 5) bits.push(`${c.token_saved_pct}% fewer tokens`);
      if (r.helpers?.length) bits.push(`${r.helpers.length} specialist${r.helpers.length === 1 ? '' : 's'}`);
      parts.push(`<a class="rc-compound" href="#/jobs?open=run:${esc(c.prev_task_id)}" title="Compared against previous matching run">⚡ ${esc(bits.join(' · '))}</a>`);
    }
    if (r.helpers?.length && ['completed', 'failed'].includes(r.status)) {
      const unkept = r.helpers.filter(h => !h.kept).length;
      if (entry.keptMsg) {
        parts.push(`<a class="rc-kept" href="#/agents">✓ ${esc(entry.keptMsg)}</a>`);
      } else if (unkept > 0) {
        parts.push(`<button type="button" class="rc-keep" data-rc-keep>Keep this team (${r.helpers.length})</button>`);
      } else {
        parts.push(`<a class="rc-kept" href="#/agents">✓ Team saved in Agents</a>`);
      }
    }
    return parts.length ? `<div class="rc-wow">${parts.join('')}</div>` : '';
  }

  function html(id) {
    const entry = known.get(id);
    if (!entry?.data) return `<div class="receipt" data-receipt="${esc(id)}"></div>`;
    return `<div class="receipt" data-receipt="${esc(id)}">${wowRow(entry)}<button type="button" class="rc-line" data-rc-open aria-expanded="${!!entry.open}">
      <span>${esc(line(entry.data))}</span><b>${entry.open ? 'Hide proof' : 'Show proof'}</b></button>${rating(entry)}${entry.open ? `<div class="rc-body">${body(entry)}</div>` : ''}</div>`;
  }

  function redraw(id) {
    document.querySelectorAll(`[data-receipt="${CSS.escape(id)}"]`).forEach(box => { const next = document.createElement('div'); next.innerHTML = html(id); const fresh = next.firstElementChild; box.replaceWith(fresh); wire(fresh); });
  }

  async function load(id, anew) {
    const entry = known.get(id) || {};
    known.set(id, entry);
    if (entry.data && !anew || entry.loading) return;
    entry.loading = true;
    try { entry.data = await api(`/api/v1/tasks/${id}/receipt`); } catch { /* the job is gone: no receipt */ } finally { entry.loading = false; }
    redraw(id);
  }

  async function prove(id) {
    const entry = known.get(id);
    if (!entry || entry.asking || entry.data.proof) return;
    entry.asking = true; entry.error = ''; redraw(id);
    try { entry.data.proof = (await api(`/api/v1/tasks/${id}/proof`, { method: 'POST' })).statements; }
    catch (error) { entry.error = error.message; }
    entry.asking = false; redraw(id);
  }

  async function undo(id, change) {
    const entry = known.get(id);
    if (!change && !await AgentoodleUI.confirm('Take back everything this job changed? What stands there now is set aside, not lost.', { title: 'Undo changes', confirmLabel: 'Undo changes', danger: false })) return;
    try {
      const done = await api(`/api/v1/tasks/${id}/undo`, { method: 'POST', body: JSON.stringify(change ? { changes: [Number(change)] } : {}) });
      entry.bad = !done.ok;
      entry.said = [done.undone.length ? `Taken back: ${n(done.undone.length, 'change', 'changes')}.` : '', ...done.failed.map(f => `${f.path}: ${f.why}`)].filter(Boolean).join(' ');
    } catch (error) { entry.bad = true; entry.said = error.message; }
    await load(id, true);
  }

  function wire(box) {
    const id = box.dataset.receipt;
    box.querySelectorAll('[data-rc-open]').forEach(btn => btn.addEventListener('click', () => { const e = known.get(id); e.open = !e.open; redraw(id); if (e.open && e.data.steps.length) prove(id); }));
    box.querySelectorAll('[data-rc-rate]').forEach(b => b.addEventListener('click', () => rate(id, b.dataset.rcRate === '1')));
    box.querySelector('[data-rc-tell]')?.addEventListener('submit', e => {
      e.preventDefault();
      const entry = known.get(id), words = new FormData(e.target).get('words').trim();
      entry.telling = false;
      words ? rate(id, false, words) : redraw(id);
    });
    box.querySelector('[data-rc-prove]')?.addEventListener('click', () => prove(id));
    box.querySelector('[data-rc-keep]')?.addEventListener('click', async e => {
      const btn = e.currentTarget;
      btn.disabled = true;
      btn.textContent = 'Saving…';
      try {
        const res = await api(`/api/v1/tasks/${id}/keep-team`, { method: 'POST' });
        const entry = known.get(id);
        const total = res.total || 0;
        entry.keptMsg = res.created?.length
          ? `Kept ${res.created.length} new agent${res.created.length === 1 ? '' : 's'} in Agents`
          : `All ${total} already in Agents`;
        if (Array.isArray(entry.data?.helpers)) entry.data.helpers.forEach(h => { h.kept = 'true'; });
        redraw(id);
      } catch (err) {
        btn.disabled = false;
        btn.textContent = err.message;
      }
    });
    box.querySelectorAll('[data-rc-undo]').forEach(b => b.addEventListener('click', () => { b.disabled = true; undo(id, b.dataset.rcUndo); }));
  }
  function bind(root) {
    root.querySelectorAll('[data-receipt]').forEach(box => { wire(box); if (!known.get(box.dataset.receipt)?.data) load(box.dataset.receipt); });
  }
  window.AgentoodleReceipt = { html, bind, forget: id => known.delete(id) };
})();
