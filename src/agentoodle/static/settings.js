// Overview → live system metrics (psutil, tracing) and Profile page (identity, learned notes, prompt preview, location).
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(v);

  async function loadMetrics() {
    const el = byId('systemMetrics');
    if (!el || el.closest('.page')?.hidden) return;
    try {
      const live = await api('/api/v1/ops/live');
      const s = live.health?.system || {};
      const t = live.health?.tracing || {};
      if (!s.available) { el.innerHTML = '<p class="muted">Install psutil for host metrics.</p>'; return; }
      const bar = (label, pct, text) => `<div class="sys-row"><span>${label}</span><div class="health-track"><i style="width:${Math.min(100, pct)}%;${pct > 90 ? 'background:var(--red)' : ''}"></i></div><b>${text}</b></div>`;
      el.innerHTML = bar('CPU', s.cpu_percent, `${s.cpu_percent}% of ${s.cpu_count} cores`) +
        bar('Memory', s.memory_percent, `${s.memory_used_gb}/${s.memory_total_gb} GB`) +
        bar('Disk', s.disk?.percent || 0, `${s.disk?.free_gb ?? '—'} GB free`) +
        `<p class="muted small">API process ${s.process?.rss_mb} MB · ${s.process?.threads} threads · OpenTelemetry ${t.enabled ? `on${t.otlp_endpoint ? ` → ${esc(t.otlp_endpoint)}` : ' (set OTEL_EXPORTER_OTLP_ENDPOINT to export)'}` : 'off'}</p>`;
    } catch { /* overview keeps showing the last values */ }
  }

  // ------------------------------------------------------------------ Profile: core fields + More details + facts chips
  const CORE_FIELDS = ['name', 'profession', 'goals', 'preferences', 'working_style'];
  const MORE_FIELDS = ['about', 'organization', 'skills', 'people', 'location', 'timezone', 'language'];
  const LONG = new Set(['about', 'goals', 'preferences', 'working_style', 'people', 'skills']);
  const LABELS = {
    name: 'Name', profession: 'Role / profession', goals: 'Current goals',
    preferences: 'How you like answers', working_style: 'Working style',
    about: 'About me', organization: 'Organization / team', skills: 'Skills',
    people: 'Important people', location: 'City / region', timezone: 'Time zone', language: 'Language',
  };
  const HINT = {
    name: 'e.g. Anna',
    profession: 'e.g. Data Engineer',
    goals: 'What you are actively working toward right now',
    preferences: 'e.g. Concise bullet points, show exact commands, tables for comparisons',
    working_style: 'e.g. Ask before big changes, verify before claiming done',
    about: 'Short background — what you build and what matters to you',
    organization: 'Your company, team, or household',
    skills: 'e.g. Python, SQL, Spark, Docker, AWS',
    people: 'Names and roles agents should recognize (team, family, clients)',
    location: 'e.g. Nagpur, India',
    language: 'e.g. English',
  };

  let savedSnap = null;
  let currentFacts = [];
  let learnedFilter = 'all';
  let editingNoteId = null;
  let detectedPlace = { country: '', timezone: '' };

  function formSnapshot(body) {
    const data = {};
    body.querySelectorAll('[data-prof]').forEach(i => { data[i.dataset.prof] = i.value.trim(); });
    data.facts = [...currentFacts];
    return data;
  }

  function isDirty(body) {
    return savedSnap !== null && JSON.stringify(formSnapshot(body)) !== JSON.stringify(savedSnap);
  }

  function updateDirtyUI(body) {
    const dirty = isDirty(body);
    const badge = byId('profileDirty');
    if (badge) badge.hidden = !dirty;
    const saveBtn = body.querySelector('[data-prof-save]');
    const discardBtn = body.querySelector('[data-prof-discard]');
    if (saveBtn) saveBtn.disabled = !dirty;
    if (discardBtn) discardBtn.hidden = !dirty;
  }

  function renderFactsChips(body) {
    const wrap = body.querySelector('[data-facts-list]');
    if (!wrap) return;
    wrap.innerHTML = currentFacts.length
      ? currentFacts.map((f, i) => `<span class="prof-chip"><span>${esc(f)}</span><button type="button" data-fact-del="${i}" aria-label="Remove fact">×</button></span>`).join('')
      : '<span class="muted small">No pinned facts yet. Add short durable truths below.</span>';
  }

  function fieldHtml(f, p, detectedTz) {
    const ph = f === 'timezone' ? (detectedTz || Intl.DateTimeFormat().resolvedOptions().timeZone) : (HINT[f] || '');
    const extra = f === 'timezone' && detectedTz && !p.timezone ? ` <em class="prof-auto">auto: ${esc(detectedTz)}</em>` : '';
    if (LONG.has(f)) {
      return `<label class="small profile-wide">${esc(LABELS[f] || f)}<textarea data-prof="${f}" rows="2" placeholder="${esc(ph)}">${esc(p[f] || '')}</textarea></label>`;
    }
    return `<label class="small"><span>${esc(LABELS[f] || f)}${extra}</span><input data-prof="${f}" value="${esc(p[f] || '')}" placeholder="${esc(ph)}"></label>`;
  }

  async function loadProfile(known) {
    const body = byId('profileBody');
    if (!body) return;
    try {
      const p = known || await api('/api/v1/profile');
      const detectedTz = p.detected_timezone || '';
      detectedPlace = { country: p.country || '', timezone: p.timezone || detectedTz };
      currentFacts = Array.isArray(p.facts) ? [...p.facts] : [];
      const moreFilled = MORE_FIELDS.filter(f => String(p[f] || '').trim()).length;
      const coreSet = CORE_FIELDS.filter(f => (p.fields || []).includes(f));
      const moreSet = MORE_FIELDS.filter(f => (p.fields || []).includes(f));
      const moreOpen = moreFilled > 0 ? ' open' : '';

      body.innerHTML = `
        <div class="profile-grid">${coreSet.map(f => fieldHtml(f, p, detectedTz)).join('')}</div>
        <div class="prof-facts-box">
          <div class="small prof-facts-head"><strong>Pinned facts</strong><span class="muted">Explicit truths you want every agent to keep in mind.</span></div>
          <div class="prof-chips" data-facts-list></div>
          <div class="prof-fact-add">
            <input type="text" data-fact-input placeholder="Add a durable fact and press Enter (e.g. Always show prices in INR)" maxlength="300">
            <button type="button" class="small-button" data-fact-add-btn>Add</button>
          </div>
        </div>
        <details class="prof-more"${moreOpen}>
          <summary>More details <span class="muted">${moreFilled} of ${moreSet.length} filled</span></summary>
          <div class="profile-grid prof-more-grid">${moreSet.map(f => fieldHtml(f, p, detectedTz)).join('')}</div>
        </details>
        <div class="prof-actions">
          <button class="small-button success" type="button" data-prof-save disabled>Save changes</button>
          <button class="small-button" type="button" data-prof-discard hidden>Discard</button>
          <span class="muted small" id="profileMsg" aria-live="polite"></span>
        </div>`;

      renderFactsChips(body);
      savedSnap = formSnapshot(body);

      body.querySelectorAll('[data-prof]').forEach(el => el.addEventListener('input', () => updateDirtyUI(body)));

      const addFact = () => {
        const inp = body.querySelector('[data-fact-input]');
        const val = inp.value.trim();
        if (!val) return;
        if (!currentFacts.some(x => x.toLowerCase() === val.toLowerCase())) {
          currentFacts.push(val);
          renderFactsChips(body);
          updateDirtyUI(body);
        }
        inp.value = '';
        inp.focus();
      };
      body.querySelector('[data-fact-add-btn]').addEventListener('click', addFact);
      body.querySelector('[data-fact-input]').addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); addFact(); }
      });
      body.querySelector('[data-facts-list]').addEventListener('click', e => {
        const btn = e.target.closest('[data-fact-del]');
        if (!btn) return;
        currentFacts.splice(Number(btn.dataset.factDel), 1);
        renderFactsChips(body);
        updateDirtyUI(body);
      });

      body.querySelector('[data-prof-discard]').addEventListener('click', () => loadProfile(p));

      body.querySelector('[data-prof-save]').addEventListener('click', async () => {
        const btn = body.querySelector('[data-prof-save]');
        const msg = byId('profileMsg');
        btn.disabled = true;
        msg.textContent = 'Saving…';
        try {
          const data = formSnapshot(body);
          const updated = await api('/api/v1/profile', { method: 'PUT', body: JSON.stringify(data) });
          savedSnap = formSnapshot(body);
          updateDirtyUI(body);
          msg.textContent = 'Saved — synced to agents & memory.';
          if (data.name) window.AgentoodleAppearance?.set('owner', data.name.split(' ')[0]);
          if (updated) currentFacts = Array.isArray(updated.facts) ? [...updated.facts] : currentFacts;
          renderFactsChips(body);
          loadPreview();
        } catch (e) {
          btn.disabled = false;
          msg.textContent = e.message;
        }
      });
    } catch (e) {
      body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`;
    }
  }

  // ------------------------------------------------------------------ Exact prompt preview
  async function loadPreview() {
    const body = byId('profilePreviewBody');
    const tok = byId('profilePreviewTok');
    if (!body) return;
    try {
      const p = await api('/api/v1/profile/preview');
      if (tok) {
        tok.textContent = `~${Number(p.est_tokens || 0).toLocaleString()} tok · ${p.active} active · ${p.pending} pending${p.conflicts ? ` · ${p.conflicts} conflict` : ''}`;
      }
      body.innerHTML = `<details class="prof-preview-details">
        <summary>Show exact context block injected into every agent prompt</summary>
        <pre class="prof-preview-pre">${esc(p.text || '(empty)')}</pre>
      </details>`;
    } catch (e) {
      body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`;
    }
  }

  // ------------------------------------------------------------------ Location access
  async function loadPlace(known) {
    const body = byId('placeBody');
    if (!body) return;
    try {
      const p = known || await api('/api/v1/profile/position');
      const country = p.country || detectedPlace.country || '';
      const tz = p.timezone || detectedPlace.timezone || '';
      const rounded = p.latitude != null && p.longitude != null ? `~${p.latitude.toFixed(1)}, ${p.longitude.toFixed(1)} (~10 km in prompts)` : '';
      const areaLine = [country, tz, rounded].filter(Boolean).join(' · ');
      const exactLine = p.latitude != null ? `Exact on-demand cache: ${p.latitude.toFixed(4)}, ${p.longitude.toFixed(4)} (±${p.accuracy_m} m, ${new Date(p.at).toLocaleString()})` : '';
      const says = !p.on
        ? `Off. Agents only know ${country || 'your time zone'}.`
        : p.error
          ? `${p.error}${exactLine ? ` · ${exactLine}` : ''}`
          : [areaLine, exactLine].filter(Boolean).join('\n') || 'On — waiting for first reading.';
      body.innerHTML = `<div class="int-access-row prof-place-row">
        <span><strong>Let agents use my location</strong><small id="placeSays" aria-live="polite" class="prof-preline">${esc(says)}</small></span>
        <div class="prof-place-controls">
          ${p.on ? '<button class="small-button" type="button" id="placeRefresh">Refresh</button>' : ''}
          <label class="ws-switch"><input type="checkbox" id="placeOn" aria-label="Let agents use my location" ${p.on ? 'checked' : ''}><span></span></label>
        </div>
      </div>`;
      byId('placeOn').addEventListener('change', async e => {
        const on = e.target.checked;
        e.target.disabled = true;
        byId('placeSays').textContent = on ? 'Asking this computer where it is…' : 'Turning off and clearing coordinates…';
        try {
          loadPlace(await api('/api/v1/profile/position', { method: 'PUT', body: JSON.stringify({ on }) }));
          loadPreview();
        } catch (err) {
          await loadPlace();
          byId('placeSays').textContent = err.message;
        }
      });
      byId('placeRefresh')?.addEventListener('click', async e => {
        const btn = e.currentTarget;
        btn.disabled = true;
        btn.textContent = 'Refreshing…';
        try {
          loadPlace(await api('/api/v1/profile/position/refresh', { method: 'POST' }));
          loadPreview();
        } catch (err) {
          btn.disabled = false;
          btn.textContent = 'Refresh';
          byId('placeSays').textContent = err.message;
        }
      });
    } catch (e) {
      body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`;
    }
  }

  // ------------------------------------------------------------------ Learned notes triage
  function fmtWhen(iso) {
    try { return iso ? new Date(iso).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : ''; }
    catch { return ''; }
  }

  function statusBadge(n) {
    if (n.status === 'conflict') return '<span class="prof-badge conflict">Conflict</span>';
    if (n.status === 'pending') return '<span class="prof-badge pending">Pending</span>';
    return '<span class="prof-badge active">Active</span>';
  }

  async function loadLearned(data) {
    const body = byId('learnedBody');
    const clearBtn = byId('learnedClearPending');
    if (!body) return;
    try {
      const payload = data || await api('/api/v1/profile/learned');
      const notes = payload.notes || [];
      const struck = payload.struck || [];
      const counts = payload.counts || {
        active: notes.filter(n => n.status === 'active').length,
        pending: notes.filter(n => n.status === 'pending').length,
        conflict: notes.filter(n => n.status === 'conflict').length,
      };
      if (clearBtn) {
        clearBtn.hidden = !counts.pending;
        clearBtn.textContent = `Clear pending (${counts.pending})`;
      }

      const tabs = [
        ['all', `All (${notes.length})`],
        ['review', `Needs review (${counts.pending + counts.conflict})`],
        ['active', `Active (${counts.active})`],
        ['struck', `Struck (${struck.length})`],
      ];
      const filterBar = `<div class="prof-filter-bar">${tabs.map(([k, label]) =>
        `<button type="button" class="prof-filter${learnedFilter === k ? ' active' : ''}" data-lf="${k}">${esc(label)}</button>`).join('')}</div>`;

      let listHtml = '';
      if (learnedFilter === 'struck') {
        listHtml = struck.length
          ? struck.map(s => `<div class="prof-note-row struck">
              <div class="prof-note-main"><strong>${esc(s.text)}</strong><small class="muted">${s.at ? `Struck ${esc(fmtWhen(s.at))} · ` : ''}Blocked from being re-learned</small></div>
              <div class="prof-note-btns"><button class="small-button" type="button" data-restore="${esc(s.text)}">Restore</button></div>
            </div>`).join('')
          : '<p class="empty-note">Nothing struck out yet.</p>';
      } else {
        const shown = notes.filter(n => {
          if (learnedFilter === 'active') return n.status === 'active';
          if (learnedFilter === 'review') return n.status === 'pending' || n.status === 'conflict';
          return true;
        });
        listHtml = shown.length
          ? shown.map(n => {
            if (editingNoteId === n.id) {
              return `<div class="prof-note-row editing">
                <input type="text" class="prof-edit-input" data-edit-val="${esc(n.id)}" value="${esc(n.text)}" maxlength="300">
                <div class="prof-note-btns">
                  <button class="small-button success" type="button" data-save-edit="${esc(n.id)}">Save</button>
                  <button class="small-button" type="button" data-cancel-edit>Cancel</button>
                </div>
              </div>`;
            }
            const proofs = (n.proof || []).map(pr =>
              `<li><span class="prof-proof-src">${esc(pr.where || 'chat')} · ${esc(fmtWhen(pr.at))}</span> “${esc(pr.quote)}”</li>`).join('');
            const conflictHtml = n.conflict
              ? `<div class="prof-conflict-note">Clashes with your profile (<strong>${esc(n.conflict.field)}</strong>: ${esc(n.conflict.value)}). Held out of prompts until you decide.</div>`
              : '';
            const beforeHtml = n.before ? `<div class="small muted">Previously: “${esc(n.before)}”</div>` : '';
            const lastQuote = n.proof?.[n.proof.length - 1]?.quote || '';
            return `<details class="prof-note-row${n.status === 'conflict' ? ' has-conflict' : ''}">
              <summary class="prof-note-summary">
                <div class="prof-note-main">
                  <div class="prof-note-title">${statusBadge(n)}<strong>${esc(n.text)}</strong></div>
                  <small class="muted prof-note-sub">${esc(lastQuote ? `“${lastQuote.slice(0, 110)}${lastQuote.length > 110 ? '…' : ''}” · ` : '')}seen ${n.seen}×${n.status === 'pending' ? ' · not injected yet' : ''}</small>
                </div>
                <div class="prof-note-btns">
                  ${n.status !== 'active' ? `<button class="small-button primary" type="button" data-confirm="${esc(n.id)}">Keep</button>` : ''}
                  <button class="small-button" type="button" data-edit="${esc(n.id)}">Edit</button>
                  <button class="small-button" type="button" data-promote="${esc(n.id)}" title="Move into Pinned facts">Promote</button>
                  <button class="small-button" type="button" data-strike="${esc(n.id)}">Not right</button>
                </div>
              </summary>
              <div class="prof-note-detail">
                ${conflictHtml}
                ${beforeHtml}
                ${proofs ? `<ul class="prof-proof-list">${proofs}</ul>` : '<p class="muted small">No quotes recorded.</p>'}
              </div>
            </details>`;
          }).join('')
          : `<p class="empty-note">${learnedFilter === 'review' ? 'Nothing waiting for review.' : 'Nothing learned yet. Durable preferences appear here after you state or repeat them.'}</p>`;
      }

      body.innerHTML = `${filterBar}<div class="prof-notes-list">${listHtml}</div>`;

      body.querySelectorAll('[data-lf]').forEach(b => b.addEventListener('click', () => {
        learnedFilter = b.dataset.lf;
        loadLearned(payload);
      }));

      // Stop <summary> toggle when clicking any action button inside it
      body.querySelectorAll('.prof-note-btns button').forEach(b => b.addEventListener('click', e => e.stopPropagation()));

      body.querySelectorAll('[data-confirm]').forEach(b => b.addEventListener('click', async e => {
        e.preventDefault();
        b.disabled = true;
        try {
          loadLearned(await api(`/api/v1/profile/learned/${b.dataset.confirm}/confirm`, { method: 'POST' }));
          loadPreview();
        } catch (err) { b.disabled = false; alert(err.message); }
      }));

      body.querySelectorAll('[data-edit]').forEach(b => b.addEventListener('click', e => {
        e.preventDefault();
        editingNoteId = b.dataset.edit;
        loadLearned(payload);
        body.querySelector(`[data-edit-val="${editingNoteId}"]`)?.focus();
      }));

      body.querySelector('[data-cancel-edit]')?.addEventListener('click', () => {
        editingNoteId = null;
        loadLearned(payload);
      });

      body.querySelectorAll('[data-save-edit]').forEach(b => b.addEventListener('click', async () => {
        const id = b.dataset.saveEdit;
        const val = body.querySelector(`[data-edit-val="${id}"]`)?.value.trim();
        if (!val) return;
        b.disabled = true;
        try {
          editingNoteId = null;
          loadLearned(await api(`/api/v1/profile/learned/${id}`, { method: 'PATCH', body: JSON.stringify({ text: val }) }));
          loadPreview();
        } catch (err) { b.disabled = false; alert(err.message); }
      }));

      body.querySelectorAll('[data-promote]').forEach(b => b.addEventListener('click', async e => {
        e.preventDefault();
        b.disabled = true;
        try {
          const res = await api(`/api/v1/profile/learned/${b.dataset.promote}/promote`, { method: 'POST' });
          loadLearned(res);
          if (res.profile) loadProfile(res.profile);
          loadPreview();
        } catch (err) { b.disabled = false; alert(err.message); }
      }));

      body.querySelectorAll('[data-strike]').forEach(b => b.addEventListener('click', async e => {
        e.preventDefault();
        b.disabled = true;
        try {
          loadLearned(await api(`/api/v1/profile/learned/${b.dataset.strike}`, { method: 'DELETE' }));
          loadPreview();
        } catch (err) { b.disabled = false; alert(err.message); }
      }));

      body.querySelectorAll('[data-restore]').forEach(b => b.addEventListener('click', async () => {
        b.disabled = true;
        try {
          loadLearned(await api('/api/v1/profile/learned/restore', { method: 'POST', body: JSON.stringify({ text: b.dataset.restore }) }));
          loadPreview();
        } catch (err) { b.disabled = false; alert(err.message); }
      }));
    } catch (e) {
      body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`;
    }
  }

  byId('learnedClearPending')?.addEventListener('click', async e => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      loadLearned(await api('/api/v1/profile/learned/clear-pending', { method: 'POST' }));
      loadPreview();
    } catch (err) {
      btn.disabled = false;
      alert(err.message);
    }
  });

  window.addEventListener('beforeunload', e => {
    const body = byId('profileBody');
    if (body && !body.closest('.page')?.hidden && isDirty(body)) {
      e.preventDefault();
      e.returnValue = '';
    }
  });

  function refreshProfilePage() {
    loadLearned();
    loadPlace();
    loadPreview();
    window.AgentoodlePersonal?.refresh();
  }
  window.AgentoodleProfile = { refresh() { loadProfile(); loadLearned(); loadPreview(); } };

  loadProfile();
  refreshProfilePage();
  addEventListener('hashchange', () => {
    if (location.hash.startsWith('#/profile')) refreshProfilePage();
  });

  loadMetrics();
  setInterval(loadMetrics, 5000);
})();
