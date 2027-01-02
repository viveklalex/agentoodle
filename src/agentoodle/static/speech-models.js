// The speech models of this computer, on the Models page: which hear and speak, choose, download, delete.
(() => {
  const byId = id => document.getElementById(id), V = window.AgentoodleVoice;
  if (!byId('spModels') || !V) return;
  const { esc } = V, R = '/api/v1/voice/models';
  let now = null, again = 0, fetching = [];
  const size = b => !b ? '' : b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(b / 1e6))} MB`;
  const here = () => location.hash.startsWith('#/models');
  const ask = body => api(R, { method: 'POST', body: JSON.stringify(body) });
  const msg = (t, kind) => setMessage('spMsg', t, kind);

  function row(m) {
    const d = m.doing, busy = d && !d.over, k = esc(m.key);
    const state = busy ? `<progress max="${d.of}" value="${d.done}"></progress><br><span class="muted small">${size(d.done) || '0 MB'} of ${size(d.of)}</span>`
      : m.uses ? `<b class="good">in use</b>${now.runs.name === m.key ? `<br><span class="muted small">on the ${esc(now.runs.on)}</span>` : ''}` : m.here ? 'on this computer' : `<span class="muted">not downloaded</span>${d?.error ? `<br><span class="bad small">${esc(d.error)}</span>` : ''}`;
    const does = busy ? `<button class="button ghost small" data-sp="stop" data-key="${k}" type="button">Stop</button>`
      : !m.here ? `<button class="button primary small" data-sp="fetch" data-key="${k}" data-repo="${esc(m.repo)}" type="button">Download</button>`
        : [m.job === 'hearing' && !m.uses ? `<button class="button primary small" data-sp="choose" data-key="${k}" type="button">Use</button>` : '', !m.needed && !m.uses ? `<button class="button ghost small" data-sp="remove" data-key="${k}" type="button">Delete</button>` : ''].join(' ');
    return `<tr data-speech="${k}"><td><b>${esc(m.name)}</b><br><span class="muted small">${esc(m.about)}</span></td><td>${esc(m.job)}</td><td class="small">${esc(m.languages)}</td><td class="small nowrap">${size(m.bytes)}</td>
      <td class="small nowrap">${esc(m.license)}${m.repo ? `<br><a href="https://huggingface.co/${esc(m.repo)}" target="_blank" rel="noopener">source</a>` : ''}</td><td class="small">${state}</td><td>${does}</td></tr>`;
  }

  async function load() {
    clearTimeout(again);
    try {
      now = await api(R);
      byId('spModels').innerHTML = now.models.map(row).join('');
      byId('spNote').textContent = `The speech models run on this computer. Nothing you say leaves it. ${size(now.free)} free on the disk.`;
      const done = now.models.filter(m => m.here && fetching.includes(m.key)); fetching = now.models.filter(m => m.doing && !m.doing.over).map(m => m.key);
      if (done.length) msg(`${done.map(m => m.name).join(', ')} ${done.length > 1 ? 'are' : 'is'} on this computer now.`, 'good');
      if (now.models.some(m => m.doing && !m.doing.over) && here()) again = setTimeout(load, 1000);
    } catch (e) { byId('spModels').innerHTML = `<tr><td colspan="7" class="widget-error">${esc(e.message)}</td></tr>`; }
  }

  async function click(ev) {
    const b = ev.target.closest('[data-sp]'); if (!b) return;
    const { sp: what, key = '', repo = '' } = b.dataset, m = now?.models.find(x => x.key === key), listens = V.active();
    if (what === 'remove' && !await AgentoodleUI.confirm(`Delete ${m.name} from this computer? It frees ${size(m.bytes)}. You can download it again.`, { title: 'Delete model', confirmLabel: 'Delete', danger: true })) return;
    b.disabled = true;
    try {
      const got = await ask({ what, key, repo }); if (what === 'fetch') fetching.push(got.key);
      if (what === 'choose') { msg(`${m.name} reads what you say from now on. Loading it…`); if (!listens) await V.check(); await load(); msg(`${m.name} reads what you say from now on.`, 'good'); return; }
      msg(what === 'remove' ? `Deleted. ${size(got.freed)} are free again.` : what === 'fetch' ? 'Downloading. You can go on working, or leave this page.' : 'Stopped.', 'good');
      if (what === 'fetch' && b.closest('#spFound')) b.textContent = 'Downloading';
    } catch (e) { msg(e.message, 'error'); b.disabled = false; }
    setTimeout(load, 300);
  }
  byId('spModels').addEventListener('click', click); byId('spFound').addEventListener('click', click);

  byId('spTest').addEventListener('click', async ev => {
    ev.target.disabled = true; msg('Saying a sentence to itself and reading it…');
    try { const r = await V.check(); msg(`Heard “${r.heard}” in ${(r.hears_ms / 1000).toFixed(2)} s on the ${r.on}. Speaking it took ${(r.speaks_ms / 1000).toFixed(2)} s.`, 'good'); }
    catch (e) { msg(e.message, 'error'); }
    ev.target.disabled = false;
  });

  async function find() {
    const b = byId('spFind'); b.disabled = true; setMessage('spFindMsg', 'Asking Hugging Face…');
    try {
      const { found, error } = await ask({ what: 'find', words: byId('spWords').value.trim() });
      byId('spFoundTable').hidden = !found.length;
      byId('spFound').innerHTML = found.map(m => `<tr><td><b>${esc(m.repo)}</b><br><a class="small" href="https://huggingface.co/${esc(m.repo)}" target="_blank" rel="noopener">source</a></td><td class="small">${esc(m.languages || 'not stated')}</td><td class="small">${size(m.bytes)}</td><td class="small">${esc(m.license)}</td><td class="small">${m.downloads.toLocaleString()}</td>
        <td>${m.here ? '<span class="muted small">on this computer</span>' : `<button class="button primary small" data-sp="fetch" data-repo="${esc(m.repo)}" type="button">Download</button>`}</td></tr>`).join('');
      setMessage('spFindMsg', error || (found.length ? '' : 'Nothing found that can run here. Try another word.'), error ? 'error' : '');
    } catch (e) { setMessage('spFindMsg', e.message, 'error'); }
    b.disabled = false;
  }
  byId('spFind').addEventListener('click', find);
  byId('spWords').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); find(); } });

  window.addEventListener('hashchange', () => { if (here()) load(); });
  if (here()) load();
})();
