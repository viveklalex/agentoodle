// Capabilities tab (MCP & tools): the universal catalog — base set status, intent check, and install on demand.
(() => {
  const esc = value => escapeHtml(value);
  const state = { q: '', level: '', category: '', data: null, plan: null, timer: null, root: null };
  const LEVEL = { base: 'Base (default)', on_demand: 'On demand', integration: 'Connect', specialist: 'Specialist' };
  const ACCESS = { install: '', api: 'Online API', credentials: 'Needs your account', paid: 'Paid plan', hardware: 'Needs GPU' };
  const STATUS = {
    installed: ['s-succeeded', 'Installed'], builtin: ['s-succeeded', 'Built in'], missing: ['s-pending', 'Not installed'],
    unsupported: ['s-failed', 'Not on this OS'], connect: ['s-running', 'Connect account'], container: ['s-running', 'Service'],
    unknown: ['s-pending', 'Unknown'],
  };

  async function load(refresh = false) {
    const p = new URLSearchParams({ q: state.q, level: state.level, category: state.category, refresh: refresh ? 'true' : 'false' });
    state.data = await api(`/api/v1/capabilities?${p}`);
    draw();
    const running = state.data.items.some(i => ['running', 'queued'].includes(i.job?.state));
    clearTimeout(state.timer);
    if (running && state.root?.isConnected) state.timer = setTimeout(() => load(true).catch(console.warn), 4000);
  }

  function card(item) {
    const st = item.state?.status || 'unknown';
    const [cls, label] = STATUS[st] || STATUS.unknown;
    const job = item.job;
    const busy = job && ['running', 'queued'].includes(job.state);
    const canInstall = st === 'missing' && !busy;
    const tags = [LEVEL[item.level], ACCESS[item.access], item.requirements?.gpu === 'required' ? 'GPU required' : item.requirements?.gpu === 'optional' ? 'GPU optional' : '',
      item.requirements?.disk === 'high' ? 'Large download' : '', item.kind === 'python' ? 'Python library' : item.kind === 'app' ? 'App' : item.kind === 'cli' ? 'Command-line tool' : item.kind]
      .filter(Boolean).map(t => `<span class="cap-tag">${esc(t)}</span>`).join('');
    return `<article class="cap-card">
      <header><strong>${esc(item.title)}</strong><span class="status-chip ${cls}">${esc(busy ? job.state : label)}</span></header>
      <p class="muted small">${esc(item.summary)}</p>
      <div class="cap-tags">${tags}</div>
      ${item.state?.detail ? `<p class="muted small">${esc(item.state.detail)}</p>` : ''}
      ${item.state?.path ? `<p class="muted small"><code>${esc(item.state.path)}</code></p>` : ''}
      <div class="cap-actions">
        ${canInstall ? `<button class="small-button success" data-cap-install="${esc(item.id)}">Install</button>` : ''}
        ${job?.state === 'failed' ? `<button class="small-button" data-cap-install="${esc(item.id)}">Retry</button>` : ''}
        ${item.url ? `<a class="small-button" href="${esc(item.url)}" target="_blank" rel="noopener">Docs</a>` : ''}
      </div>
      ${job?.log ? `<details${busy ? ' open' : ''}><summary class="small">Install log (${esc(job.state)})</summary><pre class="pl-log">${esc(job.log)}</pre></details>` : ''}
      ${job?.message ? `<p class="muted small">${esc(job.message)}</p>` : ''}
    </article>`;
  }

  function draw() {
    const d = state.data;
    if (!d || !state.root) return;
    const plan = state.plan;
    state.root.innerHTML = `
      <section class="cap-head card">
        <div>
          <h3>Base set — ${d.base.installed}/${d.base.total} ready</h3>
          <p class="muted small">Installed by default on ${esc(d.mode)}: documents, spreadsheets, slides, PDFs, images, charts, math, OCR, audio/video, speech, archives, git, browser, desktop control. Everything else installs when a job needs it — you approve each install.</p>
        </div>
        ${d.base.missing.length ? `<button class="small-button success" data-cap-base>Install ${d.base.missing.length} missing</button>` : '<span class="status-chip s-succeeded">All base tools ready</span>'}
      </section>
      <section class="card cap-intent">
        <label class="small">What do you want to do? The decision model picks the tools it needs.</label>
        <div class="pl-folder-add"><input data-cap-intent placeholder="e.g. design a 3D part and check its strength · remove a photo background · transcribe a meeting"><button class="small-button" data-cap-resolve>Check</button></div>
        ${plan ? `<div class="cap-plan">${plan.capabilities.length ? plan.capabilities.map(c => `<div class="cap-plan-row"><strong>${esc(c.title)}</strong> <span class="status-chip ${(STATUS[c.status] || STATUS.unknown)[0]}">${esc(c.action)}</span></div>`).join('') : '<p class="muted small">Nothing to install: the assistant can do this with what it has.</p>'}
          <p class="muted small">${esc(plan.decision?.source === 'model' ? `Decided by ${plan.decision.model} (${Math.round((plan.decision.confidence || 0) * 100)}%): ${plan.decision.reason || ''}` : plan.decision?.reason || '')}</p></div>` : ''}
      </section>
      <div class="cap-filters">
        <input data-cap-q placeholder="Search ${d.items.length} capabilities" value="${esc(state.q)}">
        <select data-cap-level><option value="">All levels</option>${d.levels.map(l => `<option value="${l}" ${state.level === l ? 'selected' : ''}>${esc(LEVEL[l])}</option>`).join('')}</select>
        <select data-cap-cat><option value="">All categories</option>${d.categories.map(c => `<option ${state.category === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select>
        <button class="small-button" data-cap-refresh>Re-check</button>
      </div>
      <div class="cap-grid">${d.items.map(card).join('') || '<p class="empty-note">No capability matches.</p>'}</div>`;
    bind();
  }

  function bind() {
    const r = state.root;
    let t;
    r.querySelector('[data-cap-q]')?.addEventListener('input', ev => { clearTimeout(t); t = setTimeout(() => { state.q = ev.target.value; load().catch(alert); }, 300); });
    r.querySelector('[data-cap-level]')?.addEventListener('change', ev => { state.level = ev.target.value; load().catch(alert); });
    r.querySelector('[data-cap-cat]')?.addEventListener('change', ev => { state.category = ev.target.value; load().catch(alert); });
    r.querySelector('[data-cap-refresh]')?.addEventListener('click', () => load(true).catch(alert));
    r.querySelector('[data-cap-base]')?.addEventListener('click', async ev => {
      ev.target.disabled = true;
      try { await api('/api/v1/capabilities/base/install', { method: 'POST' }); } catch (e) { alert(e.message); }
      load(true).catch(console.warn);
    });
    r.querySelectorAll('[data-cap-install]').forEach(b => b.addEventListener('click', async () => {
      const item = state.data.items.find(i => i.id === b.dataset.capInstall);
      const big = item?.requirements?.disk === 'high' ? '\nThis is a large download.' : '';
      if (!await AgentoodleUI.confirm(`Install ${item?.title || b.dataset.capInstall}?${big}\nThe package manager accepts its license on your behalf.`, { title: 'Install capability', confirmLabel: 'Install', danger: false })) return;
      b.disabled = true;
      try { const res = await api(`/api/v1/capabilities/${b.dataset.capInstall}/install`, { method: 'POST' }); if (res.state === 'manual') alert(res.message); }
      catch (e) { alert(e.message); }
      load(true).catch(console.warn);
    }));
    const resolve = async () => {
      const prompt = r.querySelector('[data-cap-intent]').value.trim();
      if (!prompt) return;
      r.querySelector('[data-cap-resolve]').disabled = true;
      try { state.plan = await api('/api/v1/capabilities/resolve', { method: 'POST', body: JSON.stringify({ prompt }) }); }
      catch (e) { alert(e.message); }
      draw();
      r.querySelector('[data-cap-intent]').value = prompt;
    };
    r.querySelector('[data-cap-resolve]')?.addEventListener('click', resolve);
    r.querySelector('[data-cap-intent]')?.addEventListener('keydown', ev => { if (ev.key === 'Enter') resolve(); });
  }

  window.AgentoodleCapabilities = {
    show(root) {
      state.root = root;
      root.innerHTML = '<p class="empty-note">Checking what is installed…</p>';
      load().catch(e => { root.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; });
    },
  };
})();
