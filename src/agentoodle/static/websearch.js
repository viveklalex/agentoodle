// ---------------------------------------------------------------------------
// MCP & tools → Web search: engines (free and keyed), saved websites to search
// and crawl, search MCP servers, and a live test console.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = v => escapeHtml(v ?? '');
  const KIND = { search: 'Search engines', knowledge: 'Knowledge', fetch: 'Page reader', crawl: 'Crawlers' };
  let cfg = null;

  async function show() {
    const body = byId('plBody');
    body.innerHTML = '<p class="empty-note">Loading…</p>';
    try { cfg = await api('/api/v1/web-search'); render(); }
    catch (error) { body.innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
  }

  function providerTile(p) {
    const needsKey = p.needs === 'api_key', needsUrl = p.needs === 'url';
    return `<article class="ws-tile ${p.enabled ? 'on' : ''}">
      <header><strong>${esc(p.name)}</strong><label class="ws-switch"><input type="checkbox" data-enable="${esc(p.id)}" ${p.enabled ? 'checked' : ''}><span></span></label></header>
      <p class="muted small">${esc(p.free)}${p.site ? ` · <a href="${esc(p.site)}" target="_blank" rel="noopener">site</a>` : ''}</p>
      ${needsKey ? `<div class="ws-inline"><input type="password" autocomplete="off" data-key="${esc(p.id)}" placeholder="${p.key_hint ? `stored ${esc(p.key_hint)}` : 'API key'}"><button class="small-button" data-savekey="${esc(p.id)}">Save</button>${p.key_hint ? `<button class="small-button danger" data-clearkey="${esc(p.id)}">✕</button>` : ''}</div>` : ''}
      ${needsUrl ? `<div class="ws-inline"><input data-url="${esc(p.id)}" placeholder="${p.id === 'searxng' ? 'http://localhost:8888' : 'http://localhost:8081 (Nutch REST)'}" value="${esc(cfg[`${p.id}_url`] || '')}"><button class="small-button" data-saveurl="${esc(p.id)}">Save</button></div>` : ''}
      <span class="ws-state">${p.enabled ? (p.configured ? '● ready' : '○ needs setup') : 'off'}</span>
    </article>`;
  }

  function render() {
    const body = byId('plBody');
    const groups = {};
    cfg.providers.forEach(p => { (groups[p.kind] = groups[p.kind] || []).push(p); });
    body.innerHTML = `
      <p class="muted">Agents get <code>web</code> (search, read a page, go through a site, Wikipedia) and <code>web_collect</code> (many single things, each from its own page), granted per agent like any tool. Engines are tried top to bottom until one answers. Free no-key engines are best effort — for reliable search add a free Brave or Tavily key, or point to your own SearXNG.</p>
      ${Object.entries(groups).map(([kind, list]) => `<h4 class="ws-h">${esc(KIND[kind] || kind)}</h4><div class="ws-grid">${list.map(providerTile).join('')}</div>`).join('')}
      <h4 class="ws-h">Websites to search &amp; crawl</h4>
      <p class="muted small">Agents can restrict searches to these sites (<code>saved_sites_only</code>) and crawl them. Crawling stays on the site's own domain, waits between pages and obeys robots.txt.</p>
      <div class="ws-sites">${cfg.sites.map((s, i) => `<div class="ws-site"><strong>${esc(s.label)}</strong><code>${esc(s.url)}</code><span class="muted small">${esc(s.mode)} · up to ${s.max_pages} pages</span><button class="small-button danger" data-delsite="${i}">Remove</button></div>`).join('') || '<p class="empty-note">No websites saved yet.</p>'}</div>
      <div class="ws-addsite"><input id="wsUrl" placeholder="https://en.wikipedia.org"><input id="wsLabel" placeholder="Label (optional)"><select id="wsMode"><option value="both">search + crawl</option><option value="search">search only</option><option value="crawl">crawl only</option></select><input id="wsMax" type="number" min="1" max="100" value="15" title="max pages per crawl"><button class="small-button primary" id="wsAdd">Add website</button></div>
      <h4 class="ws-h">Search MCP servers</h4>
      <p class="muted small">Prefer an MCP server? These are published by the providers (or the MCP project). Adding one downloads and runs its package, so add it yourself under <b>Installed plugins → Add MCP server</b> with this command.</p>
      <div class="ws-grid">${cfg.mcp_servers.map(m => `<article class="ws-tile"><header><strong>${esc(m.title)}</strong></header><code class="pl-cmd">${esc([m.command, ...m.args].join(' '))}</code>${m.env.length ? `<p class="muted small">needs ${m.env.map(e => `<code>${esc(e)}</code>`).join(', ')}</p>` : '<p class="muted small">no key needed</p>'}<a class="small" href="${esc(m.site)}" target="_blank" rel="noopener">documentation</a></article>`).join('')}</div>
      <h4 class="ws-h">Test console</h4>
      <div class="ws-addsite"><select id="wsKind"><option value="search">Search</option><option value="collect">Collect (last 7 days)</option><option value="wikipedia">Wikipedia</option><option value="fetch">Read a page (URL)</option><option value="crawl">Go through a site (URL)</option></select><input id="wsQ" placeholder="data engineer" value="data engineer"><button class="small-button primary" id="wsRun">Run</button></div>
      <div id="wsOut" class="ws-out"></div>
      <p id="wsMsg" class="form-message"></p>`;
    bind(body);
  }

  async function save(patch, msg = 'Saved') {
    try { cfg = await api('/api/v1/web-search', { method: 'PUT', body: JSON.stringify(patch) }); render(); setMessage('wsMsg', msg, 'good'); }
    catch (error) { setMessage('wsMsg', error.message, 'error'); }
  }

  function bind(body) {
    body.querySelectorAll('[data-enable]').forEach(cb => cb.addEventListener('change', () => save({ enabled: { [cb.dataset.enable]: cb.checked } })));
    body.querySelectorAll('[data-savekey]').forEach(b => b.addEventListener('click', () => { const v = body.querySelector(`[data-key="${b.dataset.savekey}"]`).value.trim(); if (v) save({ secrets: { [b.dataset.savekey]: v }, enabled: { [b.dataset.savekey]: true } }, 'Key encrypted and saved'); }));
    body.querySelectorAll('[data-clearkey]').forEach(b => b.addEventListener('click', () => save({ secrets: { [b.dataset.clearkey]: '' } }, 'Key removed')));
    body.querySelectorAll('[data-saveurl]').forEach(b => b.addEventListener('click', () => save({ [`${b.dataset.saveurl}_url`]: body.querySelector(`[data-url="${b.dataset.saveurl}"]`).value.trim(), enabled: { [b.dataset.saveurl]: true } })));
    body.querySelectorAll('[data-delsite]').forEach(b => b.addEventListener('click', () => save({ sites: cfg.sites.filter((_, i) => i !== Number(b.dataset.delsite)) })));
    byId('wsAdd').addEventListener('click', () => {
      const url = byId('wsUrl').value.trim();
      if (!url) return;
      save({ sites: [...cfg.sites, { url, label: byId('wsLabel').value.trim(), mode: byId('wsMode').value, max_pages: Number(byId('wsMax').value) || 15 }] }, 'Website saved');
    });
    byId('wsRun').addEventListener('click', async () => {
      const out = byId('wsOut');
      out.innerHTML = '<p class="muted">Running…</p>';
      try {
        const r = await api('/api/v1/web-search/test', { method: 'POST', body: JSON.stringify({ kind: byId('wsKind').value, query: byId('wsQ').value }) });
        const rows = r.results || r.jobs || r.pages || (r.text ? [{ title: r.title, url: r.url, snippet: r.text.slice(0, 600) }] : []);
        out.innerHTML = `<p class="muted small">${r.ok ? `✓ ${esc(r.engine || r.via || 'ok')}${r.latency_ms ? ` · ${r.latency_ms} ms` : ''}` : `✕ ${esc(r.error || 'failed')}`}${r.attempts ? ` · tried: ${esc(r.attempts.join(' | '))}` : ''}</p>
          ${rows.map(x => `<div class="ws-res"><a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.title || x.url)}</a>${x.company ? ` <span class="muted small">${esc(x.company)} · ${esc(x.location || '')} · ${esc(x.source)}</span>` : ''}<p class="small">${esc((x.snippet || x.description || x.summary || x.text || '').slice(0, 300))}</p></div>`).join('')}`;
      } catch (error) { out.innerHTML = `<p class="widget-error">${esc(error.message)}</p>`; }
    });
  }

  window.AgentoodleWebSearch = { show };
})();
