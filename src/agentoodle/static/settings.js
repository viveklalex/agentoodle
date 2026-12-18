// Overview → Models card (decision model) and live system metrics (psutil, tracing).
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(v);
  async function loadModels() {
    try {
      const m = await api('/api/v1/settings/models');
      byId('mainModel').value = m.main_model;
      const names = m.installed.map(x => x.name);
      byId('decisionModel').innerHTML = `<option value="">Same as main model (${esc(m.main_model)})</option>` +
        m.installed.map(x => `<option value="${esc(x.name)}" ${x.name === m.decision_model && m.decision_model_source !== 'main_model' ? 'selected' : ''}>${esc(x.name)}${x.parameters ? ` · ${esc(x.parameters)}` : ''} · ${x.size_gb} GB</option>`).join('');
      if (m.decision_model_source !== 'main_model' && !names.includes(m.decision_model)) byId('decisionModel').insertAdjacentHTML('beforeend', `<option selected>${esc(m.decision_model)}</option>`);
      setMessage('decisionMsg', `Using ${m.decision_model} (${m.decision_model_source === 'ui' ? 'set here' : m.decision_model_source === 'env' ? 'from DECISION_MODEL' : 'main model'}).`);
    } catch (error) { setMessage('decisionMsg', error.message, 'error'); }
  }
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
  byId('saveDecisionModel').addEventListener('click', async () => {
    try { await api('/api/v1/settings/decision-model', { method: 'PUT', body: JSON.stringify({ model: byId('decisionModel').value || null }) }); await loadModels(); setMessage('decisionMsg', 'Saved.', 'good'); }
    catch (error) { setMessage('decisionMsg', error.message, 'error'); }
  });
  byId('decisionTestBtn').addEventListener('click', async () => {
    const prompt = byId('decisionTestPrompt').value.trim();
    if (!prompt) return;
    byId('decisionTestOut').innerHTML = '<p class="muted">Deciding…</p>';
    try {
      const d = await api('/api/v1/settings/decision-model/test', { method: 'POST', body: JSON.stringify({ prompt }) });
      byId('decisionTestOut').innerHTML = `<div class="decision-badge open"><b>${esc(d.intent.replace(/_/g, ' + '))}</b> · ${Math.round(d.confidence * 100)}% · ${esc(d.model)} · ${Math.round(d.latency_ms)} ms<p>${esc(d.reason)}</p></div>`;
    } catch (error) { byId('decisionTestOut').innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  });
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
  loadProfile();
  loadModels();
  loadMetrics();
  setInterval(loadMetrics, 5000);
})();
