// Model registry: providers (any OpenAI-compatible endpoint or Ollama), models, and which model does each job.
(() => {
  const byId = id => document.getElementById(id);
  if (!byId('regRoles')) return;
  const esc = v => escapeHtml(v ?? '');
  const R = '/api/v1/settings/registry';
  let reg = null;
  const key = (p, m) => `${p}\u241f${m}`;

  function roleOptions(role, current) {
    const fits = m => role === 'embedding' ? m.kinds.includes('embedding') : role === 'vision' || role === 'image' ? m.kinds.includes(role) : !m.kinds.includes('embedding') || m.kinds.length > 1;
    const eff = reg.effective[role];
    const def = eff ? `Follows main: ${eff.model}` : !reg.local_defaults ? 'Off: this provider has no registered model for it'
      : role === 'image' ? 'None (chat draws simple vector pictures)' : role === 'embedding' || role === 'vision' ? 'Default (Ollama, if installed)' : 'Default (.env)';
    return `<option value="">${def}</option>` + reg.models.filter(fits).map(m =>
      `<option value="${esc(key(m.provider, m.name))}" ${current && current.provider === m.provider && current.model === m.name ? 'selected' : ''}>${esc(m.name)} · ${esc(m.provider)}</option>`).join('');
  }

  function render() {
    const main = reg.roles.main;
    byId('regMain').textContent = main ? `${main.model} · ${main.provider}` : 'Main: .env default';
    byId('regRoles').innerHTML = Object.entries(reg.role_info).map(([role, info]) => `<tr>
      <td><b>${esc(role)}</b></td><td class="muted small">${esc(info)}</td>
      <td><select data-role="${esc(role)}">${roleOptions(role, reg.roles[role])}</select></td>
      <td><button class="button ghost small" data-role-test="${esc(role)}" type="button">Test</button> <span class="small" data-role-out="${esc(role)}"></span></td></tr>`).join('');
    byId('regProviders').innerHTML = reg.providers.map(p => `<tr>
      <td><b>${esc(p.label || p.id)}</b><br><span class="muted small">${esc(p.id)}</span></td><td>${esc(p.adapter)}</td>
      <td class="small">${esc(p.base_url)}</td>
      <td class="small">${p.api_key_env ? `${esc(p.api_key_env)} · <b class="${p.key === 'set' ? 'good' : 'bad'}">${esc(p.key)}</b>` : '<span class="muted">none</span>'}</td>
      <td>${p.requests_per_minute || '—'}</td>
      <td class="small">${p.running === true ? '<b class="good">running</b>' : p.running === false ? '<span class="muted">stopped</span>' : '<span class="muted">remote</span>'}<br><span class="muted">${esc(p.note)}</span></td>
      <td><button class="button ghost small" data-edit-prov="${esc(p.id)}" type="button">Edit</button>${p.builtin ? '' : ` <button class="button ghost small" data-del-prov="${esc(p.id)}" type="button">Remove</button>`}</td></tr>`).join('');
    byId('regModels').innerHTML = reg.models.length ? reg.models.map(m => `<tr>
      <td><b>${esc(m.name)}</b></td><td>${esc(m.provider)}</td><td class="small">${esc(m.kinds.join(', '))}</td><td>${m.ctx || 'default'}${m.price_in || m.price_out ? `<br><span class="muted small">${m.price_in || 0} read / ${m.price_out || 0} written per million</span>` : ''}</td>
      <td>${m.kinds.includes('chat') ? `<button class="button primary small" data-use-model="${esc(key(m.provider, m.name))}" type="button">Use for everything</button> ` : ''}<button class="button ghost small" data-del-model="${esc(key(m.provider, m.name))}" type="button">Remove</button></td></tr>`).join('')
      : '<tr><td colspan="5" class="empty-note">No models registered yet: every role uses the .env defaults.</td></tr>';
    byId('regMProv').innerHTML = reg.providers.map(p => `<option value="${esc(p.id)}">${esc(p.label || p.id)}</option>`).join('');
    byId('regMKinds').innerHTML = reg.kinds.map(k => `<label class="small"><input type="checkbox" value="${esc(k)}" ${k === 'chat' || k === 'tools' ? 'checked' : ''}> ${esc(k)}</label>`).join(' ');
  }

  async function load() {
    try { reg = await api(R); render(); }
    catch (e) { byId('regRoles').innerHTML = `<tr><td colspan="4" class="widget-error">${esc(e.message)}</td></tr>`; }
  }

  byId('modelsCard').addEventListener('change', async ev => {
    const sel = ev.target.closest('select[data-role]');
    if (!sel) return;
    const [provider, model] = sel.value ? sel.value.split('\u241f') : [null, null];
    try { await api(`${R}/roles/${sel.dataset.role}`, { method: 'PUT', body: JSON.stringify({ provider, model }) }); await load(); }
    catch (e) { alert(e.message); }
  });

  byId('modelsCard').addEventListener('click', async ev => {
    const t = ev.target;
    if (t.dataset.roleTest) {
      const role = t.dataset.roleTest, out = document.querySelector(`[data-role-out="${role}"]`);
      const eff = reg.effective[role];
      if (!eff) { out.textContent = reg.local_defaults ? 'Uses the .env default.' : 'Off: register a model that can do this.'; return; }
      const { provider, model } = eff;
      out.textContent = 'Testing…';
      try {
        const r = await api(`${R}/test`, { method: 'POST', body: JSON.stringify({ provider, model, kind: ['embedding', 'vision', 'image'].includes(role) ? role : 'chat' }) });
        out.innerHTML = r.ok ? `<b class="good">OK</b> · ${r.latency_ms} ms${r.dimensions ? ` · ${r.dimensions} dimensions` : ''}${r.reply ? ` · “${esc(r.reply.slice(0, 40))}”` : ''}` : `<b class="bad">Failed</b> · ${esc(r.error)}`;
      } catch (e) { out.innerHTML = `<b class="bad">${esc(e.message)}</b>`; }
    }
    if (t.dataset.editProv) {
      const p = reg.providers.find(x => x.id === t.dataset.editProv);
      byId('regPid').value = p.id; byId('regAdapter').value = p.adapter; byId('regBase').value = p.base_url;
      byId('regKeyEnv').value = p.api_key_env || ''; byId('regRpm').value = p.requests_per_minute || 0; byId('regPar').value = p.max_parallel || 0;
      t.closest('article').querySelector('details.reg-add').open = true;
    }
    if (t.dataset.delProv && await AgentoodleUI.confirm(`Remove provider ${t.dataset.delProv} and its models?`, { title: 'Remove provider', confirmLabel: 'Remove', danger: true })) {
      try { await api(`${R}/providers/${encodeURIComponent(t.dataset.delProv)}`, { method: 'DELETE' }); await load(); } catch (e) { alert(e.message); }
    }
    if (t.dataset.useModel) {
      const [provider, model] = t.dataset.useModel.split('\u241f');
      if (!await AgentoodleUI.confirm(`Use ${model} on ${provider} for the whole platform?\n\nEvery agent, plan, check and routing decision moves to it. Screenshots and memory search move to ${provider} models that can do them.${reg.providers.find(p => p.id === provider)?.local ? '' : '\n\nPrompts, files agents read and screenshots will be sent to this provider.'}`, { title: 'Switch platform model', confirmLabel: 'Switch model', danger: false })) return;
      try { await api(`${R}/use`, { method: 'POST', body: JSON.stringify({ provider, model }) }); await load(); if (typeof refreshOllama === 'function') refreshOllama(); } catch (e) { alert(e.message); }
    }
    if (t.dataset.delModel) {
      const [provider, name] = t.dataset.delModel.split('\u241f');
      try { await api(`${R}/models?provider=${encodeURIComponent(provider)}&name=${encodeURIComponent(name)}`, { method: 'DELETE' }); await load(); } catch (e) { alert(e.message); }
    }
  });

  byId('regSaveProv').addEventListener('click', async () => {
    const body = { id: byId('regPid').value.trim(), adapter: byId('regAdapter').value, base_url: byId('regBase').value.trim(),
      api_key_env: byId('regKeyEnv').value.trim(), requests_per_minute: +byId('regRpm').value || 0, max_parallel: +byId('regPar').value || 0 };
    try { await api(`${R}/providers`, { method: 'PUT', body: JSON.stringify(body) }); setMessage('regProvMsg', 'Saved.', 'good'); await load(); }
    catch (e) { setMessage('regProvMsg', e.message, 'error'); }
  });

  byId('regLoadList').addEventListener('click', async () => {
    setMessage('regModelMsg', 'Asking the provider…');
    try {
      const r = await api(`${R}/providers/${encodeURIComponent(byId('regMProv').value)}/models`);
      byId('regMList').innerHTML = r.models.map(n => `<option value="${esc(n)}">`).join('');
      setMessage('regModelMsg', `${r.models.length} models available: start typing to pick one.`, 'good');
    } catch (e) { setMessage('regModelMsg', e.message, 'error'); }
  });

  byId('regSaveModel').addEventListener('click', async () => {
    let extra = {};
    try { extra = byId('regMExtra').value.trim() ? JSON.parse(byId('regMExtra').value) : {}; }
    catch { setMessage('regModelMsg', 'Extra fields must be JSON.', 'error'); return; }
    const kinds = [...byId('regMKinds').querySelectorAll('input:checked')].map(i => i.value);
    const body = { provider: byId('regMProv').value, name: byId('regMName').value.trim(), kinds, ctx: +byId('regMCtx').value || 0, extra, price_in: +byId('regMIn').value || 0, price_out: +byId('regMOut').value || 0 };
    try { await api(`${R}/models`, { method: 'PUT', body: JSON.stringify(body) }); setMessage('regModelMsg', 'Added. Pick it for a role above.', 'good'); byId('regMName').value = ''; await load(); }
    catch (e) { setMessage('regModelMsg', e.message, 'error'); }
  });

  window.addEventListener('hashchange', () => { if (location.hash.startsWith('#/models')) load(); });
  load();
})();
