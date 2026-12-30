// ---------------------------------------------------------------------------
// Knowledge Layer: every file and table the platform can read (structured, semi-structured, unstructured,
// other files), searchable, with editable metadata and an editable ontology (concepts, synonyms, joins).
// Questions are asked in Chat — the agents use this layer by themselves.
// ---------------------------------------------------------------------------
(() => {
  const esc = v => escapeHtml(v ?? '');
  const byId = id => document.getElementById(id);
  const CATS = [['all', 'All'], ['structured', 'Structured'], ['semi_structured', 'Semi-structured'], ['unstructured', 'Unstructured'], ['binary', 'Other files'], ['databases', 'Databases & cloud']];
  const ICON = { structured: '▦', semi_structured: '{ }', unstructured: '¶', binary: '◧' };
  const state = { view: 'catalog', cat: 'all', q: '', selected: null, layer: null, folders: false };
  const ago = t => { if (!t) return 'never'; const s = (Date.now() - new Date(t)) / 1000; return s < 90 ? 'just now' : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 129600 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} d ago`; };
  const size = n => (n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round((n || 0) / 1024))} KB`);
  const catLabel = c => (CATS.find(([k]) => k === c) || [c, c])[1];
  const call = (path, method = 'GET', body) => api(`/api/v1/knowledge${path}`, body === undefined ? { method } : { method, body: JSON.stringify(body) });

  async function load() {
    const [layer, sources] = await Promise.all([call('/layer'), api('/api/v1/data-sources')]);
    state.layer = { ...layer, databases: sources.filter(s => s.kind === 'postgresql' || s.kind === 'mysql') };
    return state.layer;
  }

  async function refresh(reload = true) {
    const root = byId('kgRoot');
    if (!root) return;
    try { if (reload || !state.layer) await load(); } catch (error) { root.innerHTML = `<p class="empty-note">Could not load the knowledge layer: ${esc(error.message)}</p>`; return; }
    const L = state.layer;
    const counts = { ...L.counts, all: L.items.length, databases: L.databases.length };
    root.innerHTML = `
      <div class="kl-bar">
        <div class="seg"><button type="button" data-view="catalog" class="${state.view === 'catalog' ? 'active' : ''}">Catalog</button><button type="button" data-view="ontology" class="${state.view === 'ontology' ? 'active' : ''}">Ontology</button></div>
        <input id="klSearch" class="kl-search" placeholder="Search files, tables, columns, tags, concepts…" value="${esc(state.q)}" autocomplete="off">
        <button type="button" class="small-button" id="klFolders">▤ Folders (${L.sources.length})</button>
      </div>
      <div id="klFolderPanel" ${state.folders ? '' : 'hidden'}>${foldersHtml(L)}</div>
      ${state.view === 'catalog' ? `<div class="kl-cats">${CATS.map(([k, label]) => `<button type="button" class="kl-cat ${state.cat === k ? 'active' : ''}" data-cat="${k}">${k !== 'all' && ICON[k] ? `<i>${ICON[k]}</i>` : ''}${label}<b>${counts[k] || 0}</b></button>`).join('')}</div>
        <div class="kl-main"><div class="kl-list" id="klList"></div><div class="kl-detail" id="klDetail"></div></div>`
      : `<div id="klOnto"></div>`}
      <p class="small muted kl-foot">Ask questions in <a href="#/home">Chat</a> — Agentoodle asks these tables and files and answers with evidence. Edits here (semantic types, concepts, synonyms, joins) are kept across rescans.</p>`;
    root.querySelectorAll('[data-view]').forEach(b => b.onclick = () => { state.view = b.dataset.view; refresh(false); });
    root.querySelectorAll('[data-cat]').forEach(b => b.onclick = () => { state.cat = b.dataset.cat; refresh(false); });
    byId('klFolders').onclick = () => { state.folders = !state.folders; byId('klFolderPanel').hidden = !state.folders; };
    const search = byId('klSearch');
    search.oninput = () => { state.q = search.value; state.view === 'catalog' ? renderList() : renderOntology(); };
    bindFolders();
    if (state.view === 'catalog') { renderList(); renderDetail(); } else renderOntology();
  }

  // ------------------------------------------------------------------ folders
  function foldersHtml(L) {
    return `<div class="kl-folders">${L.sources.map(s => `<div class="kl-folder"><span class="kg-ico">▤</span><div><b>${esc(s.name)}</b>
        <small class="mono">${esc(s.path)}</small><small>${s.tables} tables · ${s.documents} documents · ${s.files || 0} other files · scanned ${ago(s.last_scan_at)}${s.reused_from ? ' · ↺ reused from the filesystem access agents already have' : ''}</small></div>
        <span class="status-chip s-${esc(s.status)}">${esc(s.status)}</span><button class="small-button" data-scan="${esc(s.id)}">↻ Rescan</button><button class="small-button danger" data-del="${esc(s.id)}" data-name="${esc(s.name)}">Remove</button></div>`).join('')}
      <form id="klAdd" class="kl-add"><input id="klName" placeholder="Name" required><input id="klPath" placeholder="Folder path on this machine, e.g. C:\\Users\\me\\Documents\\reports" required><button class="button primary">Add folder</button><span id="klAddMsg" class="small"></span></form></div>`;
  }
  function bindFolders() {
    const panel = byId('klFolderPanel');
    panel.querySelectorAll('[data-scan]').forEach(b => b.onclick = async () => { b.disabled = true; b.textContent = 'Scanning…'; try { await call(`/sources/${b.dataset.scan}/scan`, 'POST'); } catch (e) { alert(e.message); } refresh(); });
    panel.querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {
      if (!await AgentoodleUI.confirm(`Remove "${b.dataset.name}" from the knowledge layer? Profiles and the index are deleted; your files are not touched.`, { title: 'Remove folder', confirmLabel: 'Remove', danger: true })) return;
      await call(`/sources/${b.dataset.del}`, 'DELETE'); refresh();
    });
    byId('klAdd').onsubmit = async e => {
      e.preventDefault(); const msg = byId('klAddMsg'); msg.textContent = 'Adding and scanning…';
      try { await call('/sources', 'POST', { name: byId('klName').value, path: byId('klPath').value }); refresh(); }
      catch (error) { msg.textContent = error.message; msg.className = 'small widget-error'; }
    };
  }

  // ------------------------------------------------------------------ catalog
  function matches(item) {
    const q = state.q.trim().toLowerCase();
    if (!q) return true;
    const hay = [item.name, item.path, item.summary, item.format, item.entity, item.meta?.description, ...(item.meta?.tags || []),
      ...(item.columns || []).map(c => `${c.name} ${c.semantic || ''}`)].join(' ').toLowerCase();
    return q.split(/\s+/).every(w => hay.includes(w));
  }
  function renderList() {
    const list = byId('klList');
    if (!list) return;
    if (state.cat === 'databases') {
      list.innerHTML = state.layer.databases.map(databaseHtml).join('') + state.layer.placeholders.map(g => `<h5 class="kg-h5">${esc(g.group)}</h5>${g.items.filter(n => !state.q || n.toLowerCase().includes(state.q.toLowerCase())).map(n => `<div class="kl-item ph"><span class="kg-ico">⛁</span><span><b>${esc(n)}</b><small>not available yet</small></span></div>`).join('')}`).join('');
      byId('klDetail').innerHTML = `<form id="klDb" class="kl-add"><b style="flex:1 0 100%">Connect a database</b>
        <input id="klDbName" placeholder="Name, e.g. Shop orders" required minlength="2" autocomplete="off">
        <select id="klDbKind"><option value="postgresql">PostgreSQL</option><option value="mysql">MySQL</option></select>
        <input id="klDbUrl" type="password" placeholder="postgresql://user:password@host:5432/database" required minlength="10" autocomplete="off" style="flex:1 1 280px">
        <button class="button primary">Connect</button><span id="klDbMsg" class="small" style="flex:1 0 100%"></span></form>
        <p class="small muted">Then ask about it in <a href="#/home">Chat</a> or build a board on it. Only reading is possible, whatever the user account may do; the address is stored encrypted. Best: use an account that may only read.</p>`;
      bindDatabases();
      return;
    }
    const items = state.layer.items.filter(i => (state.cat === 'all' || i.category === state.cat) && matches(i));
    const sources = Object.fromEntries(state.layer.sources.map(s => [s.id, s.name]));
    list.innerHTML = items.length ? items.map(i => `<button type="button" class="kl-item ${state.selected === i.id ? 'active' : ''}" data-id="${esc(i.id)}">
        <span class="kg-ico c-${esc(i.category)}">${ICON[i.category] || '◧'}</span>
        <span><b>${esc(i.name)}</b><small>${esc(catLabel(i.category))} · ${esc(i.format)} · ${isTable(i) ? `${Number(i.row_count).toLocaleString()} rows` : size(i.size_bytes)} · ${esc(sources[i.source_id] || '')}${i.status !== 'ready' ? ` · <span class="kl-err">${esc(i.status)}</span>` : ''}</small>
        ${(i.meta?.tags || []).length ? `<small>${i.meta.tags.map(t => `<span class="viz-chip">${esc(t)}</span>`).join('')}</small>` : ''}</span></button>`).join('')
      : `<p class="empty-note">${state.q ? 'Nothing matches your search.' : 'No files in this category yet — add a folder.'}</p>`;
    list.querySelectorAll('[data-id]').forEach(b => b.onclick = () => { state.selected = b.dataset.id; list.querySelectorAll('.kl-item').forEach(x => x.classList.toggle('active', x === b)); renderDetail(); });
  }

  function databaseHtml(s) {
    const tables = s.schema?.tables || [], on = s.status === 'active';
    return `<div class="kl-folder kl-db"><span class="kg-ico">⛁</span><div><b>${esc(s.name)}</b><small>${s.kind === 'mysql' ? 'MySQL' : 'PostgreSQL'} · ${tables.length} tables · read ${ago(s.last_checked_at)}</small><small title="${esc(tables.map(t => t.name).join(', '))}">${esc(tables.slice(0, 8).map(t => t.name).join(', '))}</small></div>
      <span class="status-chip s-${esc(s.status)}">${esc(s.status)}</span><nav><button class="small-button" data-db="${on ? 'discover' : 'resume'}" data-id="${esc(s.id)}">${on ? '↻ Read tables again' : 'Resume'}</button>${on ? `<button class="small-button" data-db="stop" data-id="${esc(s.id)}">Stop</button>` : ''}<button class="small-button danger" data-db="remove" data-id="${esc(s.id)}" data-name="${esc(s.name)}">Remove</button></nav></div>`;
  }
  function bindDatabases() {
    byId('klList').querySelectorAll('[data-db]').forEach(b => b.onclick = async () => {
      const gone = b.dataset.db === 'remove';
      if (gone && !await AgentoodleUI.confirm(`Disconnect "${b.dataset.name}"? The database itself is not touched; boards built on it stop.`, { title: 'Disconnect database', confirmLabel: 'Disconnect', danger: true })) return;
      b.disabled = true;
      try { await api(`/api/v1/data-sources/${b.dataset.id}${gone ? '' : `/${b.dataset.db}`}`, { method: gone ? 'DELETE' : 'POST' }); } catch (e) { alert(e.message); }
      refresh();
    });
    byId('klDbKind').onchange = () => { byId('klDbUrl').placeholder = byId('klDbKind').value === 'mysql' ? 'mysql://user:password@host:3306/database' : 'postgresql://user:password@host:5432/database'; };
    byId('klDb').onsubmit = async e => {
      e.preventDefault(); const msg = byId('klDbMsg'); msg.className = 'small'; msg.textContent = 'Connecting and reading the tables…';
      try { await api('/api/v1/data-sources', { method: 'POST', body: JSON.stringify({ name: byId('klDbName').value.trim(), kind: byId('klDbKind').value, connection_url: byId('klDbUrl').value.trim() }) }); refresh(); }
      catch (error) { msg.textContent = error.message; msg.className = 'small widget-error'; }
    };
  }

  const isTable = i => i.kind === 'table' || i.kind === 'db_table';     // a file read as a table, or a table of a connected database

  async function renderDetail() {
    const box = byId('klDetail');
    if (!box || state.cat === 'databases') return;
    if (!state.selected) { box.innerHTML = `<div class="kl-empty"><b>Select a file or table</b><p class="small muted">You will see its metadata, how it was read (columns and semantic types for tables, extracted text for documents) and you can describe, tag and correct it.</p></div>`; return; }
    box.innerHTML = '<p class="muted">Loading…</p>';
    let d;
    try { d = await call(`/datasets/${state.selected}`); } catch (e) { box.innerHTML = `<p class="empty-note">${esc(e.message)}</p>`; return; }
    const L = state.layer, meta = d.meta || {};
    const tables = L.items.filter(i => i.kind === d.kind && isTable(i));
    const myJoins = L.joins.filter(j => j.left_id === d.id || j.right_id === d.id);
    const conceptNames = L.concepts.map(c => c.name);
    const facts = [['Category', catLabel(d.category)], ['Format', d.format + (d.sheet ? ` › sheet ${d.sheet}` : '')], d.kind === 'db_table' ? null : ['Size', size(d.size_bytes)],
      isTable(d) ? ['Rows', Number(d.row_count).toLocaleString()] : d.kind === 'document' ? ['Chunks indexed', d.row_count] : null,
      isTable(d) ? ['Columns', (d.columns || []).length] : null, ['Updated', ago(d.updated_at)], ['Status', d.status]].filter(Boolean);
    box.innerHTML = `
      <header class="kl-head"><span class="kg-ico c-${esc(d.category)}">${ICON[d.category] || '◧'}</span><div><h3>${esc(d.name)}</h3><small class="mono muted">${esc(d.path)}</small></div></header>
      <dl class="kl-facts">${facts.map(([k, v]) => `<div><dt>${esc(k)}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>
      ${d.error ? `<div class="widget-error">${esc(d.error)}</div>` : ''}
      <p class="small">${esc(d.summary || '')}</p>
      <form class="kl-meta" id="klMeta">
        <label>Description<textarea id="klDesc" rows="2" placeholder="What is this file? Who owns it? Anything agents should know.">${esc(meta.description || '')}</textarea></label>
        <div class="kl-meta-row"><label>Tags<input id="klTags" value="${esc((meta.tags || []).join(', '))}" placeholder="finance, monthly"></label>
          ${isTable(d) ? `<label>Entity (what one row is)<input id="klEntity" value="${esc(meta.entity || '')}" placeholder="${esc(d.entity || 'auto')}"></label>` : ''}
          <button class="button primary">Save</button><span class="small" id="klMetaMsg"></span></div></form>
      ${isTable(d) ? `<h5 class="kg-h5">Columns — semantic type & concept (edit to correct the auto-ontology)</h5>
        <div class="viz-table-wrap"><table class="viz-table kl-cols"><thead><tr><th>column</th><th>semantic type</th><th>concept</th><th>description</th><th>also called</th><th>distinct</th><th>nulls</th><th>samples</th></tr></thead><tbody>
        ${(d.columns || []).map(c => { const mapped = (d.concepts || []).find(m => m.column === c.name); return `<tr data-col="${esc(c.name)}">
          <td class="mono">${esc(c.name)}</td>
          <td><select data-f="semantic"><option value="">auto (${esc(c.semantic_user ? '…' : c.semantic || '—')})</option>${L.semantic_types.map(t => `<option ${c.semantic_user === t ? 'selected' : ''}>${t}</option>`).join('')}</select></td>
          <td><input data-f="concept" list="klConcepts" value="${esc(c.concept_user || '')}" placeholder="${esc(mapped?.concept || 'auto')}"></td>
          <td><input data-f="description" value="${esc(c.description || '')}" placeholder="${esc(c.holds || '—')}" title="${esc(c.holds || '')}"></td>
          <td><input data-f="words" value="${esc((c.words_user || []).join(', '))}" placeholder="${esc((c.also || []).join(', ') || '—')}" title="Words people use for this, separated by commas. Yours count before the ones read from the data."></td>
          <td class="num">${c.distinct ?? ''}</td><td class="num">${c.nulls ?? ''}</td><td class="small muted">${esc((c.samples || []).slice(0, 3).map(v => String(v).slice(0, 22)).join(' · '))}</td></tr>`; }).join('')}
        </tbody></table><datalist id="klConcepts">${conceptNames.map(n => `<option value="${esc(n)}">`).join('')}</datalist></div>
        <h5 class="kg-h5">Joins</h5>
        <ul class="kl-joins">${myJoins.map(j => `<li><code>${esc(j.left)}.${esc(j.left_column)} = ${esc(j.right)}.${esc(j.right_column)}</code> <span class="muted small">${j.origin === 'user' ? 'added by you' : `${Math.round(j.overlap * 100)}% values match`}</span> <button class="small-button danger" data-unjoin="${esc(j.id)}">Remove</button></li>`).join('') || '<li class="muted small">No joins found for this table.</li>'}</ul>
        <form class="kl-join" id="klJoin"><select id="klJL">${(d.columns || []).map(c => `<option>${esc(c.name)}</option>`).join('')}</select> =
          <select id="klJT">${tables.filter(t => t.id !== d.id).map(t => `<option value="${esc(t.id)}">${esc(t.name)}</option>`).join('')}</select>.<select id="klJR"></select><button class="small-button">+ Add join</button></form>` : ''}
      ${d.preview ? `<h5 class="kg-h5">Preview</h5>${window.AgentoodleViz.table(d.preview, 8)}` : ''}
      ${(d.chunks || []).length ? `<h5 class="kg-h5">Extracted text (${d.chunks.length} chunk${d.chunks.length > 1 ? 's' : ''} in the retrieval index)</h5><ul class="viz-passages">${d.chunks.slice(0, 6).map(c => `<li><span class="muted small">lines ${esc(c.pointer?.line_start)}–${esc(c.pointer?.line_end)}</span><blockquote>${esc(c.text)}</blockquote></li>`).join('')}</ul>` : ''}`;

    byId('klMeta').onsubmit = async e => {
      e.preventDefault();
      const body = { description: byId('klDesc').value, tags: byId('klTags').value.split(',') };
      if (byId('klEntity')) body.entity = byId('klEntity').value;
      byId('klMetaMsg').textContent = 'Saving…';
      try { await call(`/datasets/${d.id}`, 'PATCH', body); await load(); renderList(); byId('klMetaMsg').textContent = 'Saved ✓'; } catch (err) { byId('klMetaMsg').textContent = err.message; }
    };
    box.querySelectorAll('tr[data-col] [data-f]').forEach(input => input.onchange = async () => {
      const col = input.closest('tr').dataset.col;
      input.disabled = true;
      try { await call(`/datasets/${d.id}/columns/${encodeURIComponent(col)}`, 'PATCH', { [input.dataset.f]: input.dataset.f === 'words' ? input.value.split(',').map(w => w.trim()).filter(Boolean) : input.value }); input.classList.add('kl-saved'); await load(); }
      catch (err) { alert(err.message); }
      input.disabled = false;
    });
    box.querySelectorAll('[data-unjoin]').forEach(b => b.onclick = async () => { await call(`/joins/${b.dataset.unjoin}`, 'DELETE'); await load(); renderDetail(); });
    const jt = byId('klJT'), jr = byId('klJR');
    if (jt) {
      const fill = () => { const t = tables.find(x => x.id === jt.value); jr.innerHTML = (t?.columns || []).map(c => `<option>${esc(c.name)}</option>`).join(''); };
      jt.onchange = fill; fill();
      byId('klJoin').onsubmit = async e => {
        e.preventDefault();
        try { await call(`/datasets/${d.id}/joins`, 'POST', { left_column: byId('klJL').value, right_dataset_id: jt.value, right_column: jr.value }); await load(); renderDetail(); }
        catch (err) { alert(err.message); }
      };
    }
  }

  // ------------------------------------------------------------------ ontology (editable)
  function renderOntology() {
    const box = byId('klOnto');
    if (!box) return;
    const q = state.q.trim().toLowerCase();
    const concepts = state.layer.concepts.filter(c => !q || [c.name, c.description, ...c.synonyms, ...c.mappings.map(m => `${m.dataset} ${m.column}`)].join(' ').toLowerCase().includes(q));
    const kinds = ['entity', 'measure', 'dimension', 'time', 'identifier', 'attribute'];
    box.innerHTML = `
      <form class="kl-add kl-newc" id="klNewC"><b>New concept</b><input id="ncName" placeholder="Name, e.g. Sales" required><select id="ncKind">${kinds.map(k => `<option>${k}</option>`).join('')}</select><input id="ncSyn" placeholder="Synonyms, e.g. turnover, bookings"><button class="button primary">Add</button></form>
      <div class="viz-table-wrap"><table class="viz-table kl-concepts"><thead><tr><th>concept</th><th>kind</th><th>synonyms (comma separated)</th><th>description</th><th>mapped to</th><th></th></tr></thead><tbody>
      ${concepts.map(c => `<tr data-cid="${esc(c.id)}">
        <td><input data-f="name" value="${esc(c.name)}">${c.origin === 'user' ? '<small class="muted">edited</small>' : ''}</td>
        <td><select data-f="kind">${kinds.map(k => `<option ${c.kind === k ? 'selected' : ''}>${k}</option>`).join('')}</select></td>
        <td><input data-f="synonyms" value="${esc(c.synonyms.join(', '))}"></td>
        <td><input data-f="description" value="${esc(c.description || '')}" placeholder="—"></td>
        <td class="small">${c.mappings.slice(0, 4).map(m => `<span class="viz-chip" title="${esc(m.method)} · ${Math.round(m.confidence * 100)}%">${esc(m.dataset)}${m.column ? `.${esc(m.column)}` : ''}</span>`).join('')}${c.mappings.length > 4 ? ` +${c.mappings.length - 4}` : ''}</td>
        <td><button class="small-button danger" data-hide="${esc(c.id)}" title="Remove from the ontology (kept removed across rescans)">Remove</button></td></tr>`).join('')}
      </tbody></table></div>
      <h5 class="kg-h5">Joins (${state.layer.joins.length})</h5>
      <ul class="kl-joins">${state.layer.joins.map(j => `<li><code>${esc(j.left)}.${esc(j.left_column)} = ${esc(j.right)}.${esc(j.right_column)}</code> <span class="muted small">${j.origin === 'user' ? 'added by you' : `verified · ${Math.round(j.overlap * 100)}% values match`}</span> <button class="small-button danger" data-unjoin="${esc(j.id)}">Remove</button></li>`).join('') || '<li class="muted small">No joins yet. Add one from a table in the Catalog.</li>'}</ul>`;
    box.querySelectorAll('tr[data-cid] [data-f]').forEach(input => input.onchange = async () => {
      const id = input.closest('tr').dataset.cid, f = input.dataset.f;
      const value = f === 'synonyms' ? input.value.split(',').map(s => s.trim()).filter(Boolean) : input.value;
      try { await call(`/concepts/${id}`, 'PATCH', { [f]: value }); input.classList.add('kl-saved'); await load(); } catch (err) { alert(err.message); await load(); renderOntology(); }
    });
    box.querySelectorAll('[data-hide]').forEach(b => b.onclick = async () => { await call(`/concepts/${b.dataset.hide}`, 'DELETE'); await load(); renderOntology(); });
    box.querySelectorAll('[data-unjoin]').forEach(b => b.onclick = async () => { await call(`/joins/${b.dataset.unjoin}`, 'DELETE'); await load(); renderOntology(); });
    byId('klNewC').onsubmit = async e => {
      e.preventDefault();
      await call('/concepts', 'POST', { name: byId('ncName').value, kind: byId('ncKind').value, synonyms: byId('ncSyn').value.split(',').map(s => s.trim()).filter(Boolean) });
      await load(); renderOntology();
    };
  }

  function init() {
    const onRoute = () => { if (location.hash.startsWith('#/knowledge')) refresh(); };
    window.addEventListener('hashchange', onRoute);
    onRoute();
  }
  window.AgentoodleKnowledge = { refresh };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
