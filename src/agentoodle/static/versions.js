// Kept versions with a way back, and a line above every page when a connected app has dropped (2026-12-26).
(() => {
  const byId = id => document.getElementById(id), esc = escapeHtml;

  // ------------------------------------------------------------------ versions
  const day = v => new Date(v).toLocaleString([], { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  async function versions() {
    const box = byId('versionsBody'); if (!box) return;
    let d; try { d = await api('/api/v1/versions'); } catch (e) { box.innerHTML = `<p class="widget-error">${esc(e.message)}</p>`; return; }
    if (!d.versions.length) { box.innerHTML = '<p class="empty-note">The first version is kept once it has run well for a minute.</p>'; return; }
    box.innerHTML = (d.went_back ? `<div class="sh-notice"><p><b>An earlier version is running.</b> ${esc(d.went_back.why)}</p><button type="button" class="button primary small" data-version="${esc(d.newest)}">Use the newest again</button></div>` : '')
      + d.versions.map(v => `<article class="sh-version${v.running ? ' on' : ''}"><div><h4>${esc(v.label || 'Version')} ${v.running ? '<span class="pill">Running now</span>' : ''}${v.newest && !v.running ? '<span class="pill">Newest</span>' : ''}</h4><small>${esc(day(v.made_at))}</small>
          ${v.points?.length ? `<details${v.running ? ' open' : ''}><summary>What was new</summary><ul>${v.points.map(p => `<li>${esc(p)}</li>`).join('')}</ul></details>` : ''}</div>
          ${v.running ? '' : v.can_run ? `<button type="button" class="button small secondary" data-version="${esc(v.id)}">${v.newest ? 'Use this one' : 'Go back to this one'}</button>` : '<small class="muted">No longer kept</small>'}</article>`).join('');
  }
  async function use(id, b) {
    if (!await AgentoodleUI.confirm('Agentoodle starts anew with this version. It takes about half a minute, and jobs that run now go on afterwards. Your chats, files and memories stay as they are.', { title: 'Switch version', confirmLabel: 'Restart with version', danger: false })) return;
    b.disabled = true;
    try { await api(`/api/v1/versions/${id}/use`, { method: 'POST' }); } catch (e) { b.disabled = false; alert(e.message); return; }
    byId('versionsBody').innerHTML = '<p class="empty-note" role="status">Starting anew… this page comes back by itself.</p>';
    const began = Date.now();
    const back = setInterval(async () => {
      try { const d = await (await fetch('/api/v1/versions', { cache: 'no-store', headers: byId('apiKey').value ? { 'X-API-Key': byId('apiKey').value } : {} })).json(); if (d.running === id) { clearInterval(back); location.reload(); } } catch { /* it is starting */ }
      if (Date.now() - began > 180000) { clearInterval(back); versions(); }
    }, 3000);
  }

  // ------------------------------------------------------------------ an app that dropped
  async function dropped() {
    const box = byId('shDropped');
    let d = []; try { d = await api('/api/v1/integrations/dropped'); } catch { return; }
    box.hidden = !d.length;
    box.innerHTML = d.map(x => `<p><b>${esc(x.title)} is not connected.</b> ${esc(x.why)} <a href="${esc(x.open)}">${x.sign_in ? 'Sign in again' : 'Look at it'}</a></p>`).join('');
  }

  document.addEventListener('click', e => { const b = e.target.closest('[data-version]'); if (b) use(b.dataset.version, b); });
  const here = () => { if (/^#\/versions\b/.test(location.hash)) versions(); };
  addEventListener('hashchange', here); here();
  dropped(); setInterval(() => { if (!document.hidden) dropped(); }, 60000);
})();
