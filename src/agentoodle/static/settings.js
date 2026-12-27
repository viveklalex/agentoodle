// Overview → decision test and live system metrics (the Model registry is models.js) (psutil, tracing).
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(v);
  async function loadMetrics() {
    if (byId('systemMetrics').closest('.page')?.hidden) return;
    try {
      const live = await api('/api/v1/ops/live');
      const s = live.health?.system || {};
      const t = live.health?.tracing || {};
      if (!s.available) { byId('systemMetrics').innerHTML = '<p class="muted">Install psutil for host metrics.</p>'; return; }
      const bar = (label, pct, text) => `<div class="sys-row"><span>${label}</span><div class="health-track"><i style="width:${Math.min(100, pct)}%;${pct > 90 ? 'background:var(--red)' : ''}"></i></div><b>${text}</b></div>`;
      byId('systemMetrics').innerHTML = bar('CPU', s.cpu_percent, `${s.cpu_percent}% of ${s.cpu_count} cores`) +
        bar('Memory', s.memory_percent, `${s.memory_used_gb}/${s.memory_total_gb} GB`) +
        bar('Disk', s.disk?.percent || 0, `${s.disk?.free_gb ?? '—'} GB free`) +
        `<p class="muted small">API process ${s.process?.rss_mb} MB · ${s.process?.threads} threads · OpenTelemetry ${t.enabled ? `on${t.otlp_endpoint ? ` → ${esc(t.otlp_endpoint)}` : ' (set OTEL_EXPORTER_OTLP_ENDPOINT to export)'}` : 'off'}</p>`;
    } catch { /* overview keeps showing the last values */ }
  }
  const LONG = new Set(['about', 'goals', 'preferences', 'working_style', 'people', 'skills']);
  const HINT = { about: 'A few lines about you — what you do, what matters to you', organization: 'Your company, team or household',
    goals: 'What you are working towards right now', people: 'People agents should know: family, team, clients (names and roles)',
    preferences: 'How you like answers and work done', working_style: 'e.g. ask before big changes, short updates, daily summary' };
  const LABELS = { about: 'About me', organization: 'Organization / team', goals: 'Current goals', people: 'Important people',
    name: 'Name', profession: 'Profession', skills: 'Skills', preferences: 'Preferences', working_style: 'Working style',
    location: 'Location', timezone: 'Time zone', language: 'Language' };
  async function loadProfile() {
    const body = byId('profileBody');
    if (!body) return;
    try {
      const p = await api('/api/v1/profile');
      body.innerHTML = p.fields.map(f => LONG.has(f)
        ? `<label class="small profile-wide">${esc(LABELS[f] || f)}<textarea data-prof="${f}" rows="3" placeholder="${esc(HINT[f] || '')}">${esc(p[f] || '')}</textarea></label>`
        : `<label class="small">${esc(LABELS[f] || f)}<input data-prof="${f}" value="${esc(p[f] || '')}" placeholder="${f === 'timezone' ? esc(Intl.DateTimeFormat().resolvedOptions().timeZone) : esc(HINT[f] || '')}"></label>`).join('') +
        `<label class="small profile-wide">Things to remember (one per line)<textarea data-prof-facts rows="4">${esc((p.facts || []).join('\n'))}</textarea></label>
         <div class="profile-wide"><button class="small-button success" data-prof-save>Save profile</button> <span class="muted small" id="profileMsg"></span></div>`;
      body.querySelector('[data-prof-save]').addEventListener('click', async () => {
        const data = {};
        body.querySelectorAll('[data-prof]').forEach(i => { data[i.dataset.prof] = i.value.trim(); });
        data.facts = body.querySelector('[data-prof-facts]').value.split('\n').map(x => x.trim()).filter(Boolean);
        try { await api('/api/v1/profile', { method: 'PUT', body: JSON.stringify(data) }); byId('profileMsg').textContent = 'Saved — every agent now knows this.';
          if (data.name) window.AgentoodleAppearance?.set('owner', data.name.split(' ')[0]); }
        catch (e) { byId('profileMsg').textContent = e.message; }
      });
    } catch (e) { body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  // Whether agents may know where the owner is. Their computer says it, not this page.
  async function loadPlace(known) {
    const body = byId('placeBody');
    if (!body) return;
    try {
      const p = known || await api('/api/v1/profile/position');
      const seen = p.latitude != null ? `${p.latitude.toFixed(4)}, ${p.longitude.toFixed(4)} · exact to about ${p.accuracy_m} m · ${new Date(p.at).toLocaleString()}` : '';
      const says = !p.on ? 'Off. Agents only know your country, from your time zone.' : p.error ? `${p.error}${seen ? ` Last known: ${seen}` : ''}` : seen || 'On.';
      body.innerHTML = `<div class="int-access-row"><span><strong>Let agents use my location</strong><small id="placeSays" aria-live="polite">${esc(says)}</small></span>
        <label class="ws-switch"><input type="checkbox" id="placeOn" aria-label="Let agents use my location" ${p.on ? 'checked' : ''}><span></span></label></div>`;
      byId('placeOn').addEventListener('change', async e => {
        const on = e.target.checked;
        e.target.disabled = true;
        byId('placeSays').textContent = on ? 'Asking this computer where it is…' : 'Switching off…';
        try { loadPlace(await api('/api/v1/profile/position', { method: 'PUT', body: JSON.stringify({ on }) })); }
        catch (err) { await loadPlace(); byId('placeSays').textContent = err.message; }
      });
    } catch (e) { body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  // What was learned from working with the owner; they can strike out what is wrong.
  async function loadLearned(list) {
    const body = byId('learnedBody');
    if (!body) return;
    try {
      const { notes } = list || await api('/api/v1/profile/learned');
      body.innerHTML = notes.map(n => `<div class="int-access-row"><span><strong>${esc(n.text)}</strong>
          <small>From your words: “${esc(n.proof[n.proof.length - 1].quote)}” · seen ${n.seen}× ${n.used ? '' : '· a guess, used once it shows again'}</small></span>
          <button class="small-button" type="button" data-strike="${esc(n.id)}">Not right</button></div>`).join('')
        || '<p class="empty-note">Nothing yet. It learns from what you write and correct, a few minutes later.</p>';
      body.querySelectorAll('[data-strike]').forEach(b => b.addEventListener('click', async () => {
        b.disabled = true;
        try { loadLearned(await api(`/api/v1/profile/learned/${b.dataset.strike}`, { method: 'DELETE' })); } catch (e) { b.disabled = false; b.textContent = e.message; }
      }));
    } catch (e) { body.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; }
  }
  loadProfile();
  loadLearned();
  loadPlace();
  addEventListener('hashchange', () => { if (location.hash.startsWith('#/profile')) { loadLearned(); loadPlace(); } });

  loadMetrics();
  setInterval(loadMetrics, 5000);
})();
