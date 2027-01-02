// ---------------------------------------------------------------------------
// Home = a chat with Agentoodle: persistent sessions, a message
// thread, and live job cards (agents, approvals, progress, final output).
// Depends on helpers from app.js: api, escapeHtml, navigate, refresh,
// refreshAiBoardCatalog, openAiBoard, refreshApprovals.
// ---------------------------------------------------------------------------
(() => {
  const byId = id => document.getElementById(id);
  const esc = value => escapeHtml(value);
  const FINAL = new Set(['completed', 'failed', 'cancelled']);
  const SESSION_KEY = 'agentoodle_chat_session';

  const state = { attachments: [],
    sessions: [],
    sessionId: localStorage.getItem(SESSION_KEY) || null,
    messages: [],
    sending: false,
    jobs: new Map(),        // taskId -> { graph, approvals }
    openJobs: new Set(),    // jobs whose "How it was done" the person has opened
    jobTimer: null,
    live: new Map(),        // taskId -> { items, since, open, left }: what its agents think, do and write right now
  };

  // ------------------------------- helpers --------------------------------
  // Maths ($…$, $$…$$, \(…\), \[…\]) is rendered with KaTeX bundled in /static/vendor (no CDN). Formulas are cut out
  // before the markdown pass (so * and _ inside them stay maths) and put back as rendered HTML afterwards.
  function renderTex(tex, display) {
    if (!window.katex) return `<code>${esc(tex)}</code>`;
    try { return window.katex.renderToString(tex, { displayMode: display, throwOnError: false, output: 'html' }); }
    catch { return `<code>${esc(tex)}</code>`; }
  }
  function cutMath(block, store) {
    return block.replace(/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(^|[^\\\w$])\$(?![\s\d])([^$\n]+?)(?<![\s\\])\$(?![\w])/g,
      (m, a, b, c, pre, d) => {
        const display = a !== undefined || b !== undefined;
        store.push(renderTex((a ?? b ?? c ?? d).trim(), display));
        return `${pre || ''}\u0000M${store.length - 1}\u0000`;
      });
  }
  function markdown(text) {
    const store = [];
    const html = markdownCore(String(text || ''), store);
    return store.length ? html.replace(/\u0000M(\d+)\u0000/g, (m, i) => store[Number(i)] || '') : html;
  }
  function splitPipeRow(line) {
    return String(line || '').trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
  }
  function isSepLine(line) {
    return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(line || '');
  }
  function isGfmRow(line, outerPipe) {
    const s = String(line || '').trim();
    if (!s || !s.includes('|')) return false;
    return outerPipe ? (s.startsWith('|') && s.endsWith('|')) : (splitPipeRow(s).length >= 2);
  }
  function parsePipeHeaderHint(line) {
    const m = String(line || '').trim().match(/^(?:\*{0,2}[^(:]{0,40}\*{0,2}\s*)?\(([^()\n]+\|[^()\n]+)\)\s*:?\s*$/);
    if (!m) return null;
    const cols = m[1].split('|').map(c => c.trim()).filter(Boolean);
    return cols.length >= 2 ? cols : null;
  }
  function parseNumberedPipeRow(line) {
    const m = String(line || '').match(/^\s*\d{1,9}[.)]\s+(.+\|.+\|.+)$/);
    if (!m) return null;
    const cells = splitPipeRow(m[1]);
    return cells.length >= 3 ? cells : null;
  }
  function detectFilterCol(head, rows) {
    if (rows.length < 3) return null;
    let best = null;
    for (let j = head.length - 1; j >= 0; j--) {
      const counts = new Map();
      let valid = true;
      for (const r of rows) {
        const v = String(r[j] || '').trim();
        if (!v || v.length > 24) { valid = false; break; }
        counts.set(v, (counts.get(v) || 0) + 1);
      }
      if (!valid || counts.size < 2 || counts.size > 6) continue;
      if (Math.max(...counts.values()) < 2) continue;
      const values = [...counts.entries()].sort((a, b) => b[1] - a[1]);
      if (!best || values.length < best.values.length) best = { col: j, name: head[j], values };
    }
    return best;
  }
  function cellHtml(raw, isCatCol) {
    const clean = String(raw || '').trim();
    if (isCatCol && clean && clean.length <= 18) {
      if (/^(yes|active|true|pass(?:ed)?|done|ok|completed?|verified|enabled)$/i.test(clean))
        return `<span class="lt-cell-pill is-pos">${esc(clean)}</span>`;
      if (/^(no|inactive|false|fail(?:ed)?|closed|disabled|none|pending)$/i.test(clean))
        return `<span class="lt-cell-pill is-neg">${esc(clean)}</span>`;
    }
    return mdInline(raw);
  }
  function csvCell(raw) {
    let s = String(raw ?? '').replace(/\r?\n/g, ' ').trim();
    if (/^[=+\-@\t\r]/.test(s) && !/^[-+]?\d+(?:\.\d+)?%?$/.test(s)) s = "'" + s;
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }
  function renderLivingTable(head, rows, sourceKind = 'gfm') {
    const interactive = rows.length >= 2;
    const filter = interactive ? detectFilterCol(head, rows) : null;
    const filterColIdx = filter ? filter.col : -1;
    const encoded = esc(JSON.stringify({ head, rows }));
    const ths = `${interactive ? '<th class="lt-chk-col"><input type="checkbox" class="lt-chk-all" aria-label="Select all rows"></th>' : ''}${
      head.map((h, j) => interactive
        ? `<th class="lt-sort" data-lt-col="${j}" data-sort-dir="">${mdInline(h)}<span class="lt-arrow">⇅</span></th>`
        : `<th>${mdInline(h)}</th>`).join('')}`;
    const trs = rows.map((r, i) => {
      const tds = head.map((_, j) => {
        const val = r[j] ?? '';
        return `<td data-lt-val="${esc(String(val).replace(/[`*_~]/g, '').trim())}">${cellHtml(val, j === filterColIdx)}</td>`;
      }).join('');
      const searchVal = esc(r.join(' ').toLowerCase());
      const filterVal = filterColIdx >= 0 ? esc(String(r[filterColIdx] || '').trim()) : '';
      return `<tr data-lt-idx="${i}" data-lt-search="${searchVal}" data-lt-filter="${filterVal}">${
        interactive ? `<td class="lt-chk-col"><input type="checkbox" class="lt-chk" data-lt-row="${i}" aria-label="Select row ${i + 1}"></td>` : ''}${tds}</tr>`;
    }).join('');
    if (!interactive) {
      return `<div class="md-table-wrap"><table class="md-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`;
    }
    const pills = filter
      ? `<div class="lt-pills"><button type="button" class="lt-pill active" data-lt-pill="">All (${rows.length})</button>${
        filter.values.map(([v, c]) => `<button type="button" class="lt-pill" data-lt-pill="${esc(v)}">${esc(v)} (${c})</button>`).join('')}</div>`
      : '';
    const rescuedNote = sourceKind === 'pipe_list' ? ' · Auto-structured' : '';
    return `<div class="lt-card" data-lt-data="${encoded}" data-lt-active-pill="" data-lt-total="${rows.length}">
      <div class="lt-toolbar">
        <input type="search" class="lt-search" placeholder="Filter ${rows.length} rows…" aria-label="Filter table rows">
        ${pills}
        <div class="lt-actions">
          <button type="button" class="lt-btn lt-ask" data-lt-ask hidden>Ask about <span data-lt-sel>0</span></button>
          <button type="button" class="lt-btn" data-lt-copy title="Copy as TSV (pastes cleanly into Excel or Sheets)">Copy TSV</button>
          <button type="button" class="lt-btn" data-lt-csv title="Download as Excel-compatible UTF-8 CSV">Export CSV</button>
        </div>
      </div>
      <div class="md-table-wrap"><table class="md-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>
      <div class="lt-footer">
        <span class="lt-count">${rows.length} of ${rows.length} rows · ${head.length} cols${rescuedNote}</span>
        <span class="lt-badge">✓ Verified Table</span>
      </div>
    </div>`;
  }
  function markdownCore(text, store) {
    const blocks = String(text || '').split(/```/);
    return blocks.map((block, index) => {
      if (index % 2 === 1) {
        const body = block.replace(/^[\w-]*\n/, '');
        return `<pre class="md-code"><code>${esc(body)}</code></pre>`;
      }
      block = cutMath(block, store);
      // GitHub-style tables (outer-pipe optional) + automatic rescue of numbered pipe lists.
      const parts = [];
      const lines = block.split('\n');
      let buf = [];
      const flush = () => { if (buf.length) { parts.push(mdText(buf.join('\n'))); buf = []; } };
      for (let i = 0; i < lines.length; i++) {
        const outerPipe = /^\s*\|.*\|\s*$/.test(lines[i]);
        if (lines[i].includes('|') && isSepLine(lines[i + 1] || '')) {
          flush();
          const head = splitPipeRow(lines[i]);
          const rows = [];
          i += 2;
          while (i < lines.length && isGfmRow(lines[i], outerPipe)) rows.push(splitPipeRow(lines[i++]));
          i--;
          parts.push(renderLivingTable(head, rows, 'gfm'));
          continue;
        }
        // Automatic rescue: "List (Col A | Col B | Col C):" followed by numbered pipe rows
        const hintCols = parsePipeHeaderHint(lines[i]);
        if (hintCols) {
          let k = i + 1;
          while (k < lines.length && !lines[k].trim()) k++;
          const rows = [];
          while (k < lines.length) {
            const parsed = parseNumberedPipeRow(lines[k]);
            if (!parsed) break;
            rows.push(parsed);
            k++;
          }
          if (rows.length >= 2) {
            flush();
            parts.push(renderLivingTable(hintCols, rows, 'pipe_list'));
            i = k - 1;
            continue;
          }
        }
        // Automatic rescue: 3+ bare numbered pipe rows with consistent column count >= 3
        const firstNum = parseNumberedPipeRow(lines[i]);
        if (firstNum) {
          const rows = [firstNum];
          let k = i + 1;
          while (k < lines.length) {
            const parsed = parseNumberedPipeRow(lines[k]);
            if (!parsed || parsed.length !== firstNum.length) break;
            rows.push(parsed);
            k++;
          }
          if (rows.length >= 3) {
            flush();
            const head = firstNum.map((_, j) => `Column ${j + 1}`);
            parts.push(renderLivingTable(head, rows, 'pipe_list'));
            i = k - 1;
            continue;
          }
        }
        buf.push(lines[i]);
      }
      flush();
      return parts.join('');
    }).join('');
  }
  const wsFile = p => '/api/v1/deliveries/files?path=' + encodeURIComponent(p.replace(/&amp;/g, '&'));
  function mdInline(raw) {
    return esc(raw)
      .replace(/&lt;br\s*\/?&gt;/gi, '<br>')            // the only way to begin a new line in a table cell
      .replace(/!\[([^\]]*)\]\((https?:\/\/[^)\s]+)\)/g, '<img class="md-img" src="$2" alt="$1" loading="lazy">')
      // Images in the agent workspace (screenshots/…, outputs/…) or inside AGENTOODLE_OUTPUT_DIR (mapped safely server-side).
      .replace(/!\[([^\]]*)\]\(((?![a-z]{2,}:|\/)[^)\s]+\.(?:png|jpe?g|gif|webp))\)/gi,
        (m, alt, p) => p.includes('..') ? m : `<a href="${wsFile(p)}" target="_blank" rel="noopener"><img class="md-img" src="${wsFile(p)}" alt="${alt}" loading="lazy"></a>`)
      .replace(/`((?:screenshots|outputs|uploads)\/[^`\s]+\.(?:png|jpe?g|gif|webp))`/gi,
        (m, p) => p.includes('..') ? m : `<code>${p}</code><br><a href="${wsFile(p)}" target="_blank" rel="noopener"><img class="md-img" src="${wsFile(p)}" alt="" loading="lazy"></a>`)
      .replace(/`([A-Za-z]:[\\/][^`\r\n]+\.(?:png|jpe?g|gif|webp))`/gi,
        (m, p) => p.includes('..') ? m : `<code>${p}</code><br><a href="${wsFile(p)}" target="_blank" rel="noopener"><img class="md-img" src="${wsFile(p)}" alt="" loading="lazy" onerror="this.remove()"></a>`)
      .replace(/`(https?:\/\/[^`\s]+\.(?:png|jpe?g|gif|webp|svg)(?:\?[^`\s]*)?)`/gi,
        '<img class="md-img" src="$1" alt="" loading="lazy" onerror="this.remove()">')
      .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
      .replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>')
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*|__(?=\S)([^_]*?\S)__/g, (m, a, b) => `<strong>${a ?? b}</strong>`)
      .replace(/(^|[^*\w])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?!\*)/g, '$1<em>$2</em>')
      .replace(/(^|[^_\w])_(?=[^\s_])([^_\n]*?[^\s_])_(?![_\w])/g, '$1<em>$2</em>')
      .replace(/~~(?=\S)([^~]*?\S)~~/g, '<del>$1</del>');
  }
  // Block-level markdown: headings (# to ######), --- rules, > quotes, nested - * + and 1. lists, paragraphs.
  function mdText(block) {
    const lines = block.split('\n');
    const out = [];
    let para = [];
    const endPara = () => {
      if (!para.length) return;
      // Lines that hold pictures and nothing else: one stands as it is, several stand side by side as cards.
      const pictures = para.every(line => /^\s*(!\[[^\]]*\]\([^)\s]+\)\s*)+$/.test(line));
      out.push(pictures ? `<div class="md-pictures">${para.map(mdInline).join('')}</div>` : `<p>${para.map(mdInline).join('<br>')}</p>`);
      para = [];
    };
    const LIST = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      let m;
      if (!line.trim()) { endPara(); continue; }
      if ((m = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/))) {
        endPara();
        const level = Math.min(6, m[1].length + 1);   // # → h2 … the card title is the page's h1
        out.push(`<h${level} class="md-h">${mdInline(m[2])}</h${level}>`);
      } else if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) {
        endPara(); out.push('<hr class="md-hr">');
      } else if (/^\s{0,3}>/.test(line)) {
        endPara();
        const quote = [];
        while (i < lines.length && /^\s{0,3}>/.test(lines[i])) quote.push(lines[i++].replace(/^\s{0,3}>\s?/, ''));
        i--;
        out.push(`<blockquote class="md-quote">${mdText(quote.join('\n'))}</blockquote>`);
      } else if (LIST.test(line)) {
        endPara();
        const items = [];
        while (i < lines.length) {
          const l = lines[i];
          const lm = l.match(LIST);
          if (lm) items.push({ indent: lm[1].replace(/\t/g, '    ').length, ordered: /\d/.test(lm[2]), start: parseInt(lm[2], 10), text: lm[3] });
          else if (l.trim() && /^\s+/.test(l) && items.length) items[items.length - 1].text += '\n' + l.trim();   // continuation line
          else if (!l.trim() && LIST.test(lines[i + 1] || '')) { /* blank line between items: same list */ }
          else break;
          i++;
        }
        i--;
        out.push(renderList(items));
      } else para.push(line);
    }
    endPara();
    return out.join('').replaceAll('</div><div class="md-pictures">', '');
  }
  function renderList(items) {
    let html = '';
    const stack = [];   // open lists: { indent, tag }
    for (const it of items) {
      while (stack.length && it.indent < stack[stack.length - 1].indent) html += `</li></${stack.pop().tag}>`;
      const top = stack[stack.length - 1];
      if (!top || it.indent > top.indent) {
        const tag = it.ordered ? 'ol' : 'ul';
        html += `<${tag} class="md-list"${it.ordered && it.start !== 1 ? ` start="${it.start}"` : ''}>`;
        stack.push({ indent: it.indent, tag });
      } else html += '</li>';
      html += `<li>${it.text.split('\n').map(mdInline).join('<br>')}`;
    }
    while (stack.length) html += `</li></${stack.pop().tag}>`;
    return html;
  }

  function relativeTime(value) {
    if (!value) return '';
    const diff = (Date.now() - new Date(value).getTime()) / 1000;
    if (diff < 60) return 'just now';
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return new Date(value).toLocaleDateString();
  }

  function statusChip(status) {
    const value = String(status || 'idle').toLowerCase();
    return `<span class="status-chip s-${esc(value.replace(/[^a-z_]/g, ''))}">${esc(value.replace(/_/g, ' '))}</span>`;
  }

  // ------------------------------- sessions -------------------------------
  async function loadSessions() {
    try {
      state.sessions = await api('/api/v1/chat/sessions?limit=100');
    } catch (error) {
      state.sessions = [];
      byId('chatSessionList').innerHTML = `<p class="empty-note">Sessions unavailable: ${esc(error.message)}</p>`;
      return;
    }
    renderSessions();
  }

  function renderSessions() {
    const filter = (byId('chatSessionSearch').value || '').toLowerCase().trim();
    const items = state.sessions.filter(item => !filter || (item.title || '').toLowerCase().includes(filter));
    byId('chatSessionList').innerHTML = items.length ? items.map(item => `
      <div class="chat-session ${item.id === state.sessionId ? 'active' : ''}" data-session="${esc(item.id)}" role="button" tabindex="0">
        <span class="chat-session-title">${esc(item.title || 'New chat')}</span>
        <small>${esc(relativeTime(item.updated_at || item.created_at))}</small>
        <button class="chat-session-delete" data-delete-session="${esc(item.id)}" title="Delete chat" aria-label="Delete chat">×</button>
      </div>`).join('') : `<p class="empty-note">${filter ? 'No chats match.' : 'No chats yet.'}</p>`;
    byId('chatSessionList').querySelectorAll('[data-session]').forEach(row => {
      row.addEventListener('click', event => {
        if (event.target.closest('[data-delete-session]')) return;
        openSession(row.dataset.session);
      });
      row.addEventListener('keydown', event => { if (event.key === 'Enter') openSession(row.dataset.session); });
    });
    byId('chatSessionList').querySelectorAll('[data-delete-session]').forEach(button => button.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm('Delete this chat? Its jobs and the agents you keep stay; an agent made only for this chat goes with it.', { title: 'Delete chat', confirmLabel: 'Delete', danger: true })) return;
      try {
        await api(`/api/v1/chat/sessions/${button.dataset.deleteSession}`, { method: 'DELETE' });
        if (state.sessionId === button.dataset.deleteSession) newChat();
        await loadSessions();
      } catch (error) { alert(error.message); }
    }));
  }

  async function openSession(id) {
    try {
      const data = await api(`/api/v1/chat/sessions/${id}`);
      state.sessionId = data.id;
      localStorage.setItem(SESSION_KEY, data.id);
      state.messages = data.messages || [];
      renderSessions();
      renderThread(true);
    } catch (error) {
      if (String(error.message).includes('not found')) { newChat(); return; }
      alert(error.message);
    }
  }

  function newChat() {
    state.sessionId = null;
    localStorage.removeItem(SESSION_KEY);
    state.messages = [];
    renderSessions();
    renderThread(true);
    byId('chatInput').focus();
  }

  // -------------------------------- thread --------------------------------
  function jobIdsOf(message) {
    const payload = message.payload || {};
    return payload.task?.id ? [payload.task.id] : [];
  }

  function payloadHtml(message) {
    const payload = message.payload || {};
    let html = '';
    if (payload.kind === 'error') html += `<div class="chat-error">${esc(payload.message || message.content)}</div>`;
    if (payload.app) {
      const app = payload.app;
      html += `<div class="chat-card board-card-inline">
        <div class="chat-card-head"><span class="chat-card-icon">▦</span><div><strong>${esc(app.name)}</strong>
        <small>AI Board · ${(app.spec?.widgets || []).length} widgets · ${esc(app.status)} · storage ${esc(app.storage_backend || app.storage?.backend || 'managed')}</small></div></div>
        <div class="chat-card-actions"><button class="small-button" data-open-board="${esc(app.id)}">Open board</button>
        <button class="small-button" data-modify-board="${esc(app.id)}" data-board-name="${esc(app.name)}">Modify in chat</button></div></div>`;
    }
    if (payload.decision) {
      const d = payload.decision;
      html += `<details class="decision-badge"><summary>⚖ Decided: <b>${esc(String(d.intent).replace(/_/g, ' + '))}</b> · ${esc(d.model)}</summary>
        <p>${esc(d.reason || '')}</p><small>${d.source === 'model' ? `${Math.round(d.latency_ms || 0)} ms` : 'no answer from the model'} · hints ${esc(Object.entries(d.hints || {}).filter(([, v]) => v && v.length !== 0).map(([k]) => k).join(', ') || 'none')}</small></details>`;
    }
    const viz = window.AgentoodleViz;
    if (viz && payload.kind === 'analysis' && payload.analysis) html += viz.analysisCard(payload.analysis);
    if (payload.image) html += `<figure class="chat-picture"><img src="${esc(payload.image.url)}" alt="${esc(payload.image.name)}"><figcaption>${esc(payload.image.by)}
      <a class="small-button" href="${esc(payload.image.url)}" download="${esc(payload.image.name)}">⬇ Download</a><span>${esc(payload.image.path)}</span></figcaption></figure>`;
    if (payload.agent) html += `<details class="decision-badge"><summary>🤖 ${esc(payload.agent.name)} · ${esc(payload.agent.role)}${payload.agent.tools?.length ? ` · ${payload.agent.tools.length} tools` : ''}</summary>
      <p>${esc(payload.agent.instructions)}</p>${payload.agent.tools?.length ? `<small>${esc(payload.agent.tools.join(', '))}</small>` : ''}</details>`;
    if (payload.confirm && message === state.messages[state.messages.length - 1]) html += `<div class="chat-card-actions"><button class="small-button ${/^delete/.test(payload.confirm.action) ? 'danger' : ''}" data-chat-reply="Yes, ${esc(payload.confirm.yes.toLowerCase())}">${esc(payload.confirm.yes)}</button>
      <button class="small-button" data-chat-reply="No, ${esc(payload.confirm.no.toLowerCase())}">${esc(payload.confirm.no)}</button></div>`;
    if (payload.choose && message === state.messages[state.messages.length - 1]) html += `<div class="chat-card-actions">${payload.choose.options.map(o => `<button class="small-button" data-chat-reply="${esc(o)}">${esc(o)}</button>`).join('')}</div>`;
    if (viz && payload.kind === 'dashboard' && payload.dashboard) html += viz.dashboard(payload.dashboard);
    if (payload.planning_error) html += `<div class="chat-error">Workflow planning needs attention: ${esc(payload.planning_error)}</div>`;
    jobIdsOf(message).forEach(id => { html += `<div class="chat-card job-card" data-job-card="${esc(id)}">${jobCardHtml(id)}</div>`; });
    return html;
  }

  // -------------------------------- attachments ---------------------------
  function attIcon(category) { return { structured: '▦', semi_structured: '{ }', unstructured: '¶', binary: '◧' }[category] || '📄'; }
  function sizeText(n) { return n > 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`; }
  function isPicture(a) { return Boolean(a.path) && /\.(png|jpe?g|gif|webp|svg|bmp|avif)$/i.test(a.path); }
  function renderAttachments() {
    const box = byId('chatAttachments');
    box.hidden = !state.attachments.length;
    box.innerHTML = state.attachments.map((a, i) => `<span class="att-chip ${a.error ? 'err' : a.uploading ? 'busy' : 'done'}" title="${esc(a.error || a.path || '')}">
      ${a.uploading ? '<i class="att-spin"></i>' : isPicture(a) ? `<img class="att-thumb" src="${esc(wsFile(a.path))}" alt="">` : attIcon(a.category)} ${esc(a.filename)} <small>${a.error ? esc(a.error) : a.uploading ? 'uploading…' : `${esc((a.category || '').replace('_', '-'))} · ${sizeText(a.size_bytes || 0)}`}</small>
      <button type="button" data-att-remove="${i}" aria-label="Remove ${esc(a.filename)}">×</button></span>`).join('');
    box.querySelectorAll('[data-att-remove]').forEach(b => b.addEventListener('click', () => { state.attachments.splice(Number(b.dataset.attRemove), 1); renderAttachments(); }));
  }
  async function addFiles(files) {
    for (const file of Array.from(files || [])) {
      const item = { filename: file.name, uploading: true };
      state.attachments.push(item);
      renderAttachments();
      try {
        const form = new FormData();
        form.append('file', file);
        if (state.sessionId) form.append('session_id', state.sessionId);
        Object.assign(item, await apiForm('/api/v1/chat/upload', form), { uploading: false });
      } catch (error) { Object.assign(item, { uploading: false, error: error.message }); }
      renderAttachments();
    }
  }

  function messageHtml(message) {
    if (message.role === 'user') {
      const sent = message.payload?.attachments || [];
      const pictures = picturesHtml(sent.filter(isPicture).map(a => ({ name: a.filename, path: a.path })));
      const files = sent.filter(a => !isPicture(a)).map(a => `<span class="att-chip done" title="${esc(a.path)}">${attIcon(a.category)} ${esc(a.filename)}</span>`).join('');
      return `<div class="msg user"><div class="msg-bubble">${pictures}${files ? `<div class="msg-files">${files}</div>` : ''}${esc(message.content).replace(/\n/g, '<br>')}</div></div>`;
    }
    const body = message.pending
      ? (message.live
        ? `${message.live.text ? `<div class="msg-text">${markdown(message.live.text)}</div>` : ''}<div class="typing"><i></i><i></i><i></i><span>${esc(message.live.phase || 'Thinking…')}${message.live.text ? '' : '…'}</span></div>`
        : '<div class="typing"><i></i><i></i><i></i><span>Thinking…</span></div>')
      : (message.payload?.kind === 'error' ? '' : `<div class="msg-text">${markdown(message.content)}</div>`);
    return `<div class="msg assistant">${AgentoodleFace.html({ key: 'overseer', name: 'Agentoodle' }, 'msg-avatar')}
      <div class="msg-body"><div class="msg-name">Agentoodle${message.payload?.watch_name ? ` <span class="msg-watch">👁 ${esc(message.payload.watch_name)}</span>` : ''}</div>${body}${message.pending ? '' : payloadHtml(message)}</div></div>`;
  }

  function renderThread(scroll = false) {
    const thread = byId('chatThread');
    if (!state.messages.length) {
      const starters = [
        ['5-agent research brief', 'Spawn 5 specialist agents to evaluate launching an AI personal finance app (Market, Pricing, Risks, Tech, Launch) and give a concise executive summary.'],
        ['Interactive table + chart', 'Compare PostgreSQL, SQLite, DuckDB, and ClickHouse across speed, scale, best use case, and cost in a table plus a visual chart.'],
        ['What you know about me', 'Show me what you know from my profile and learned preferences, and explain how you use it.'],
      ];
      thread.innerHTML = `<div class="chat-empty"><img src="/static/agentoodle-logo.png" alt=""><h2>Agentoodle</h2>
        <p>Describe an outcome once. It assembles a team of agents, runs them with proof, and gets faster every time.</p>
        <div class="chat-starters">${starters.map(([title, prompt]) => `<button type="button" class="chat-starter" data-starter="${esc(prompt)}"><strong>${esc(title)}</strong><small>${esc(prompt.slice(0, 74))}…</small></button>`).join('')}</div></div>`;
      thread.querySelectorAll('[data-starter]').forEach(btn => btn.addEventListener('click', () => {
        const box = byId('chatInput');
        if (!box) return;
        box.value = btn.dataset.starter;
        box.focus();
        box.dispatchEvent(new Event('input', { bubbles: true }));
      }));
      return;
    }
    const nearBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
    thread.innerHTML = state.messages.map(messageHtml).join('');
    bindThreadActions();
    if (scroll || nearBottom) thread.scrollTop = thread.scrollHeight;
    ensureJobPolling();
  }

  function bindThreadActions() {
    const thread = byId('chatThread');
    thread.querySelectorAll('[data-open-board]').forEach(button => button.addEventListener('click', async () => {
      navigate('boards');
      await refreshAiBoardCatalog(true);
      await openAiBoard(button.dataset.openBoard);
    }));
    thread.querySelectorAll('[data-modify-board]').forEach(button => button.addEventListener('click', () => {
      setBoardTarget(button.dataset.modifyBoard);
      byId('chatInput').placeholder = `Describe a change to ${button.dataset.boardName}…`;
      byId('chatInput').focus();
    }));
    thread.querySelectorAll('[data-chat-reply]').forEach(button => button.addEventListener('click', () => {
      byId('chatInput').value = button.dataset.chatReply;
      send();
    }));
    bindJobActions(thread);
    window.AgentoodleViz?.bind(thread, id => {
      for (const m of state.messages) {
        const p = m.payload || {};
        const all = [p.analysis, ...(p.dashboard?.panels || []), ...jobIdsOf(m).flatMap(j => state.jobs.get(j)?.graph.shown || [])].filter(Boolean);
        const hit = all.find(q => String(q.id) === String(id));
        if (hit) return hit;
      }
      return null;
    });
  }

  // --------------------- what agents think, while they think ---------------------
  const secondsOf = l => Math.max(1, Math.round(((l.ended || Date.now()) - l.since) / 1000));
  function liveOf(id) {
    if (!state.live.has(id)) state.live.set(id, { items: [], since: Date.now(), open: null, ended: 0 });
    return state.live.get(id);
  }
  function answerSoFar(l) {                      // the last words of the main agent, when nothing came after them
    const last = l.items[l.items.length - 1];
    return last && last.k === 'say' && !last.w ? last.t.trim() : '';
  }
  function thinkHtml(id, over) {
    const l = state.live.get(id);
    if (!l || !l.items.length) return '';
    const answer = answerSoFar(l), items = answer ? l.items.slice(0, -1) : l.items;
    const open = l.open ?? !(over || answer);
    const doing = items.length && items[items.length - 1].k === 'step' ? items[items.length - 1].t : 'Thinking';
    const text = items.map((i, n) => i.k === 'step' ? `<div class="think-step">${esc(i.t)}</div>`
      : `<div class="think-words">${i.w && i.w !== items[n - 1]?.w ? `<b>${esc(i.w)}</b> ` : ''}${esc(i.t.trim())}</div>`).join('');
    return `<details class="think" data-think="${esc(id)}" ${open ? 'open' : ''}><summary>${over || answer ? `Thought for ${secondsOf(l)} s`
      : `<span class="typing"><i></i><i></i><i></i></span><span class="think-now">${esc(doing)}</span> <small>${secondsOf(l)} s</small>`}</summary><div class="think-text">${text}</div></details>`;
  }
  function liveHtml(id, over) {
    const l = state.live.get(id), answer = !over && l ? answerSoFar(l) : '';
    return `${thinkHtml(id, over)}${answer ? `<div class="msg-text think-answer">${markdown(answer)}</div>` : ''}`;
  }
  const isOver = id => FINAL.has(state.jobs.get(id)?.graph.job?.status);
  function bindThink(box) {
    box.querySelectorAll('[data-think] > summary').forEach(s => s.addEventListener('click', () => {
      const d = s.parentElement; liveOf(d.dataset.think).open = !d.open;
    }));
    box.querySelectorAll('.think-text').forEach(t => { t.scrollTop = t.scrollHeight; });
  }
  const changed = new Set();
  function drawLive() {
    const thread = byId('chatThread');
    const nearBottom = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
    changed.forEach(id => document.querySelectorAll(`[data-live="${CSS.escape(id)}"]`).forEach(box => {
      const old = box.querySelector('.think-text'), at = old && old.scrollHeight - old.scrollTop - old.clientHeight > 40 ? old.scrollTop : null;
      box.innerHTML = liveHtml(id, isOver(id));
      bindThink(box);
      const text = box.querySelector('.think-text');
      if (at !== null && text) text.scrollTop = at;          // somebody is reading further up
      box.closest('[data-job-card]')?.querySelector('[data-now]')?.remove();
    }));
    changed.clear();
    if (nearBottom) thread.scrollTop = thread.scrollHeight;
  }
  function hear(m) {
    window.dispatchEvent(new CustomEvent('agentoodle:live', { detail: m }));       // one line to the platform for the whole page: jobs.js listens too
    if (m.k === 'chat' && m.j === state.sessionId && !state.sending) openSession(m.j);
    if (!['all', 'over', 'again', 'step', 'think', 'say'].includes(m.k)) return;       // no piece of a job's work
    if (m.k === 'all') {
      Object.entries(m.jobs).forEach(([id, items]) => { liveOf(id).items = items; changed.add(id); });
    } else if (m.k === 'over') {
      if (state.live.has(m.j)) liveOf(m.j).ended ||= Date.now();
      if (visibleJobIds().includes(m.j)) pollJobs(true).catch(console.warn);
      return;
    } else {
      const items = liveOf(m.j).items, last = items[items.length - 1];
      if (m.k === 'again') { while (items.length && items[items.length - 1].w === m.w && items[items.length - 1].k !== 'step') items.pop(); }
      else if (last && m.k !== 'step' && last.k === m.k && last.w === m.w) last.t += m.t;
      else items.push({ k: m.k, w: m.w, t: m.t });
      changed.add(m.j);
    }
    if (changed.size && !hear.waits) { hear.waits = true; setTimeout(() => { hear.waits = false; drawLive(); }, 40); }
  }
  async function listen() {                       // read by hand and not with EventSource, which could send the key only in the address
    for (;;) {
      try {
        const key = byId('apiKey')?.value;
        const answer = await fetch('/api/v1/chat/live', { headers: key ? { 'X-API-Key': key } : {} });
        if (!answer.ok) throw new Error(answer.status);
        const reader = answer.body.getReader(), words = new TextDecoder();
        for (let rest = ''; ;) {
          const { done, value } = await reader.read();
          if (done) break;
          const parts = (rest + words.decode(value, { stream: true })).split('\n\n');
          rest = parts.pop();
          parts.forEach(p => { if (p.startsWith('data: ')) hear(JSON.parse(p.slice(6))); });
        }
      } catch { /* the platform restarts, or the key is missing: the page goes on asking every few seconds as before */ }
      await new Promise(r => setTimeout(r, 2000));
    }
  }
  listen();
  setInterval(() => document.querySelectorAll('[data-live] .think summary small').forEach(s => {
    const l = state.live.get(s.closest('[data-think]').dataset.think); if (l) s.textContent = `${secondsOf(l)} s`;
  }), 1000);

  // ------------------------------ job cards -------------------------------
  function jobCardHtml(id) {
    const entry = state.jobs.get(id);
    if (!entry) return '<div class="job-loading">Loading job…</div>';
    const { graph, approvals } = entry;
    const job = graph.job || {};
    const agents = (graph.nodes || []).filter(node => ['leader', 'assistant', 'sub_assistant'].includes(node.type));
    const pending = approvals.filter(item => item.task_id === id);
    const done = agents.filter(node => node.status === 'completed').length;
    const progress = agents.length ? Math.round((done / agents.length) * 100) : 0;
    const scheduleNode = (graph.nodes || []).find(node => node.type === 'job')?.schedule;
    const agentRows = agents.map(node => `
      <div class="job-agent depth-${Math.min(node.depth || 1, 3)}" data-agent-trace="${esc(node.id.replace('agent:', ''))}" role="button" tabindex="0" title="Open agent trace">
        <span class="job-agent-dot s-${esc(node.status)}"></span>${AgentoodleFace.html({ key: node.agent_id, name: node.label }, 'tiny')}
        <div class="job-agent-main"><strong${node.agent_id ? ` data-who="${esc(node.agent_id)}"` : ''}>${esc(node.label)}</strong>
          <small>${esc(node.type.replace('_', '-'))} · ${esc(node.role || '')} · ${esc(node.lifecycle || '')}${node.tools_requested?.length ? ` · ${node.tools_requested.length} tools` : ''}</small>
          ${node.activity ? `<small class="job-agent-activity">${esc(node.activity)}</small>` : ''}</div>
        ${statusChip(node.status)}
      </div>`).join('');
    const approvalRows = pending.length ? `
      <div class="job-approvals"><div class="job-approvals-head"><strong>${pending.length} permission${pending.length === 1 ? '' : 's'} waiting for you</strong>
        <button class="small-button success" data-approve-all="${esc(id)}">Approve all</button></div>
        ${pending.map(item => `<div class="job-approval"><div><strong>${esc(item.agent_name || 'Agent')}</strong> wants <code>${esc(item.resource_name)}</code>
          <small>${esc(item.description || item.permission || '')}</small></div>
          <div class="row-actions"><button class="small-button success" data-approve="${esc(item.id)}">Approve</button>
          <button class="small-button danger" data-reject="${esc(item.id)}">Reject</button></div></div>`).join('')}</div>` : '';
    const answer = (graph.result_preview || '') + (entry.more || '');
    const total = graph.result_total ?? answer.length;
    const loadMore = answer.length < total
      ? `<div class="load-more-row"><button class="small-button" data-load-more="${esc(id)}">Load more</button>
         <small>${answer.length.toLocaleString()} of ${total.toLocaleString()} characters shown</small></div>` : '';
    const result = job.status === 'completed' && answer
      ? `<div class="job-result"><div class="msg-text">${markdown(answer)}</div>${graph.put_right ? '<small class="muted">Read over once more and put right after you first saw it.</small>' : ''}${loadMore}</div>` : '';
    const draft = graph.draft ? `<div class="job-result"><small>First version. A second reader is checking it, so it may still change.</small><div class="msg-text">${markdown(graph.draft)}</div></div>` : '';
    const drawings = (graph.shown || []).map(card => window.AgentoodleViz?.analysisCard(card) || '').join('');
    const files = (entry.files || []).length ? filesHtml(entry.files) : '';
    const error = graph.error ? `<div class="chat-error">${esc(graph.error)}</div>` : '';
    const runNow = job.status === 'scheduled' && !pending.length ? `<button class="small-button" data-run-job="${esc(id)}">Run now</button>` : '';
    const stop = ['running', 'queued', 'awaiting_approval'].includes(job.status) ? `<button class="small-button" data-tell-job="${esc(id)}">Add something</button>${job.status === 'awaiting_approval' ? '' : `<button class="small-button" data-hold-job="${esc(id)}" data-hold="pause">Pause</button>`}<button class="small-button danger" data-stop-job="${esc(id)}">Stop</button>` : job.status === 'blocked' ? `<button class="small-button success" data-hold-job="${esc(id)}" data-hold="resume">Resume</button><button class="small-button danger" data-stop-job="${esc(id)}">Stop</button>` : '';
    const over = FINAL.has(job.status);
    const teamStrip = agents.length > 1 ? `<div class="team-strip" aria-label="Agent team">
      <span class="team-strip-label">Team (${agents.length})</span>
      ${agents.slice(0, 8).map(node => {
        const icon = node.status === 'completed' ? '✓' : node.status === 'failed' ? '!' : node.status === 'running' ? '●' : '○';
        return `<button type="button" class="team-pill s-${esc(node.status)}" data-open-lineage="${esc(id)}" title="Open in Lineage"><i>${icon}</i>${esc(node.label)}</button>`;
      }).join('')}${agents.length > 8 ? `<button type="button" class="team-pill" data-open-lineage="${esc(id)}">+${agents.length - 8} more</button>` : ''}
    </div>` : '';
    const now = job.status === 'blocked' ? '<p class="muted">Paused. It goes on from here when you press Resume.</p>' : !over && !pending.length && !state.live.get(id)?.items.length ? `<div class="typing" data-now><i></i><i></i><i></i><span>${esc(agents.map(node => node.activity).filter(Boolean).pop() || 'Thinking…')}</span></div>` : '';
    return `${teamStrip}${now}<div data-live="${esc(id)}">${liveHtml(id, over)}</div>${approvalRows}${error}${draft}${result}${drawings}${files}${over && (answer || job.status !== 'completed') ? window.AgentoodleReceipt?.html(id) || '' : ''}
      <details class="job-more" ${state.openJobs.has(id) ? 'open' : ''} data-job-more="${esc(id)}"><summary>How it was done</summary>
      <div class="chat-card-head"><span class="chat-card-icon">◈</span><div><strong>Job: ${esc(job.title || 'Workflow')}</strong>
        <small>${agents.length > 1 ? `Agentoodle and ${agents.length - 1} helper${agents.length > 2 ? 's' : ''}` : 'Done by one agent'}${scheduleNode ? ` · ⏱ ${esc(scheduleNode.cron)} ${scheduleNode.enabled ? '' : '(paused)'}` : ''}</small></div>${statusChip(job.status)}</div>
      <div class="job-progress"><i style="width:${progress}%"></i></div>
      <div class="job-agents">${agentRows}</div>
      <div class="chat-card-actions"><button class="small-button" data-open-lineage="${esc(id)}">Open in Lineage</button>${runNow}</div></details>
      ${stop ? `<div class="chat-card-actions">${stop}</div>` : ''}`;
  }

  function bindJobActions(root) {
    bindThink(root);
    window.AgentoodleReceipt?.bind(root);
    root.querySelectorAll('[data-job-more]').forEach(box => box.addEventListener('toggle', () => state.openJobs[box.open ? 'add' : 'delete'](box.dataset.jobMore)));
    root.querySelectorAll('[data-view-file]').forEach(card => card.addEventListener('click', () => openFileViewer(card.dataset.viewFile)));
    root.querySelectorAll('[data-approve]').forEach(button => button.addEventListener('click', () => decide(button.dataset.approve, true, button)));
    root.querySelectorAll('[data-reject]').forEach(button => button.addEventListener('click', () => decide(button.dataset.reject, false, button)));
    root.querySelectorAll('[data-approve-all]').forEach(button => button.addEventListener('click', async () => {
      button.disabled = true;
      const entry = state.jobs.get(button.dataset.approveAll);
      for (const item of (entry?.approvals || []).filter(row => row.task_id === button.dataset.approveAll)) {
        try { await api(`/api/v1/approvals/${item.id}/approve`, { method: 'POST', body: JSON.stringify({ actor: 'user', reason: 'Approved from chat' }) }); }
        catch (error) { alert(error.message); break; }
      }
      await pollJobs(true);
      refreshApprovals?.().catch?.(console.warn);
    }));
    root.querySelectorAll('[data-open-lineage]').forEach(button => button.addEventListener('click', () => {
      window.AgentoodleLineage?.selectJob(button.dataset.openLineage);
      navigate('lineage');
    }));
    root.querySelectorAll('[data-load-more]').forEach(button => button.addEventListener('click', async () => {
      const id = button.dataset.loadMore;
      const entry = state.jobs.get(id);
      if (!entry) return;
      button.disabled = true;
      button.textContent = 'Loading…';
      try {
        const offset = (entry.graph.result_preview || '').length + (entry.more || '').length;
        const page = await api(`/api/v1/lineage/jobs/${id}/result?offset=${offset}`);
        entry.more = (entry.more || '') + (page.text || '');
        if (page.total != null) entry.graph.result_total = page.total;
      } catch (error) { alert(`Could not load more: ${error.message}`); }
      document.querySelectorAll(`[data-job-card="${CSS.escape(id)}"]`).forEach(card => { card.innerHTML = jobCardHtml(id); bindJobActions(card); });
    }));
    root.querySelectorAll('[data-run-job]').forEach(button => button.addEventListener('click', async () => {
      button.disabled = true;
      try { await api(`/api/v1/tasks/${button.dataset.runJob}/run`, { method: 'POST' }); await pollJobs(true); }
      catch (error) { alert(error.message); button.disabled = false; }
    }));
    root.querySelectorAll('[data-tell-job]').forEach(button => button.addEventListener('click', async () => {
      const text = ((await AgentoodleUI.prompt('What should this job know or do differently? It hears it before its next step.', '', { title: 'Tell this job', confirmLabel: 'Send' })) || '').trim();
      if (!text) return;
      button.disabled = true;
      try { await api(`/api/v1/tasks/${button.dataset.tellJob}/tell`, { method: 'POST', body: JSON.stringify({ text }) }); button.textContent = 'Told'; }
      catch (error) { alert(error.message); button.disabled = false; }
    }));
    root.querySelectorAll('[data-hold-job]').forEach(button => button.addEventListener('click', async () => {
      button.disabled = true;
      try { await api(`/api/v1/tasks/${button.dataset.holdJob}/${button.dataset.hold}`, { method: 'POST' }); await pollJobs(true); }
      catch (error) { alert(error.message); button.disabled = false; }
    }));
    root.querySelectorAll('[data-stop-job]').forEach(button => button.addEventListener('click', async () => {
      if (!await AgentoodleUI.confirm('Stop this job? Running agents are cancelled.', { title: 'Stop job', confirmLabel: 'Stop job', danger: true })) return;
      button.disabled = true;
      try { await api(`/api/v1/tasks/${button.dataset.stopJob}/stop`, { method: 'POST' }); await pollJobs(true); }
      catch (error) { alert(error.message); button.disabled = false; }
    }));
    root.querySelectorAll('[data-agent-trace]').forEach(row => {
      const open = () => window.AgentoodleLineage?.openAgent(row.dataset.agentTrace);
      row.addEventListener('click', open);
      row.addEventListener('keydown', event => { if (event.key === 'Enter') open(); });
    });
  }

  async function decide(id, approve, button) {
    button.disabled = true;
    try {
      await api(`/api/v1/approvals/${id}/${approve ? 'approve' : 'reject'}`, { method: 'POST', body: JSON.stringify({ actor: 'user', reason: approve ? 'Approved from chat' : 'Rejected from chat' }) });
      await pollJobs(true);
      refreshApprovals?.().catch?.(console.warn);
    } catch (error) { alert(error.message); button.disabled = false; }
  }

  function visibleJobIds() {
    return Array.from(document.querySelectorAll('[data-job-card]')).map(node => node.dataset.jobCard);
  }

  async function pollJobs(force = false) {
    const ids = Array.from(new Set(visibleJobIds()));
    if (!ids.length) return;
    const stale = ids.filter(id => force || !state.jobs.has(id) || !FINAL.has(state.jobs.get(id).graph.job?.status));
    if (!stale.length) return;
    let approvals = [];
    try { approvals = await api('/api/v1/approvals?status=pending&limit=200'); } catch { approvals = []; }
    await Promise.all(stale.map(async id => {
      try {
        const graph = await api(`/api/v1/lineage/jobs/${id}`);
        const prev = state.jobs.get(id);   // keep pages already loaded with "Load more"
        state.jobs.set(id, { graph, approvals, more: prev?.graph?.result_preview === graph.result_preview ? prev.more : '' });
      } catch (error) {
        state.jobs.set(id, { graph: { job: { status: 'missing', title: 'Job no longer exists' }, nodes: [], error: error.message }, approvals: [] });
      }
    }));
    // Files the job created (anywhere on the computer) appear as cards once it has finished.
    await Promise.all(stale.filter(id => FINAL.has(state.jobs.get(id)?.graph.job?.status)).map(async id => {
      try { state.jobs.get(id).files = (await api(`/api/v1/deliveries/${id}`)).files || []; } catch { /* no delivery */ }
    }));
    stale.forEach(id => document.querySelectorAll(`[data-job-card="${CSS.escape(id)}"]`).forEach(card => {
      card.innerHTML = jobCardHtml(id);
      bindJobActions(card);
      window.AgentoodleViz?.bind(card, q => (state.jobs.get(id)?.graph.shown || []).find(c => String(c.id) === String(q)) || null);
    }));
  }

  function ensureJobPolling() {
    pollJobs().catch(console.warn);
    if (state.jobTimer) return;
    state.jobTimer = setInterval(() => {
      if (document.hidden || byId('chatSection').hidden) return;
      pollJobs().catch(console.warn);
    }, 3000);
  }

  // ------------------------------ file viewer ------------------------------
  const FILE_ICON = { md: '📝', markdown: '📝', csv: '▦', tsv: '▦', xlsx: '▦', txt: '¶', json: '{ }', pdf: '📕', png: '🖼', jpg: '🖼', jpeg: '🖼', gif: '🖼', webp: '🖼', svg: '🖼', docx: '📄', pptx: '📊', py: '⌨', html: '⌨' };
  function fileCardHtml(f) {
    const ext = String(f.name || '').split('.').pop().toLowerCase();
    const where = f.on_computer || f.path;
    if (f.image && f.bytes) return picturesHtml([f]);
    return `<button type="button" class="file-card" data-view-file="${esc(f.on_computer || f.path)}" title="${esc(where)}">
      <span class="file-card-icon">${FILE_ICON[ext] || '📄'}</span><span class="file-card-main"><strong>${esc(f.name)}</strong>
      <small>${esc(ext.toUpperCase())}${f.bytes != null ? ` · ${sizeText(f.bytes)}` : ''}${f.by ? ` · ${esc(f.by)}` : ''}</small></span></button>`;
  }
  // One picture stands large in the chat, several stand side by side as cards; each opens in the viewer.
  function picturesHtml(pictures) {
    if (!pictures.length) return '';
    const card = f => { const where = f.on_computer || f.path; return `<button type="button" class="${pictures.length > 1 ? 'picture-card' : 'file-picture'}" data-view-file="${esc(where)}" title="${esc(where)}"><img src="${esc(wsFile(f.path))}" alt="${esc(f.name)}" loading="lazy"><small>${esc(f.name)}</small></button>`; };
    return pictures.length > 1 ? `<div class="picture-cards">${pictures.map(card).join('')}</div>` : card(pictures[0]);
  }
  function filesHtml(files) {
    const pictures = files.filter(f => f.image && f.bytes), others = files.filter(f => !(f.image && f.bytes));
    return picturesHtml(pictures) + (others.length ? `<div class="file-cards">${others.map(fileCardHtml).join('')}</div>` : '');
  }
  function csvTable(text) {
    const rows = [];
    for (const line of String(text).split(/\r?\n/)) {
      if (!line.trim()) continue;
      const cells = []; let cur = '', q = false;
      for (let i = 0; i < line.length; i++) {
        const ch = line[i];
        if (q) { if (ch === '"' && line[i + 1] === '"') { cur += '"'; i++; } else if (ch === '"') q = false; else cur += ch; }
        else if (ch === '"') q = true; else if (ch === ',' || ch === '\t') { cells.push(cur); cur = ''; } else cur += ch;
      }
      cells.push(cur); rows.push(cells);
    }
    if (!rows.length) return '<p class="empty-note">Empty file.</p>';
    const [head, ...body] = rows;
    return `<div class="md-table-wrap"><table class="md-table"><thead><tr>${head.map(h => `<th>${esc(h)}</th>`).join('')}</tr></thead>
      <tbody>${body.map(r => `<tr>${head.map((_, j) => `<td>${esc(r[j] ?? '')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  }
  function viewerPanel(name) {
    let panel = byId('fileViewer');
    if (!panel) {
      document.body.insertAdjacentHTML('beforeend', `<aside id="fileViewer" class="file-viewer" aria-label="File viewer">
        <div class="file-viewer-head"><strong id="fileViewerName"></strong><span class="file-viewer-actions" id="fileViewerActions"></span>
        <button type="button" class="small-button" id="fileViewerClose" aria-label="Close">✕</button></div>
        <div class="file-viewer-where" id="fileViewerWhere"></div><div class="file-viewer-body" id="fileViewerBody"></div></aside>`);
      panel = byId('fileViewer');
      byId('fileViewerClose').addEventListener('click', () => panel.classList.remove('open'));
    }
    panel.classList.add('open');
    byId('fileViewerName').textContent = name;
    byId('fileViewerWhere').textContent = '';
    byId('fileViewerActions').innerHTML = '';
  }
  // A see-through picture made for a light page is not seen on a dark one: a logo with dark letters was shown and could not be read (2026-12-28).
  // What it really holds is looked at, against what really lies behind it; only one that cannot be read gets a backing, the one it reads best on.
  const SEE_THROUGH = '#chatThread img, #fileViewer img, .picture-card img, .file-picture img';
  const light = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
  function behind(el) {
    for (let e = el; e; e = e.parentElement) {
      const c = (getComputedStyle(e).backgroundColor.match(/[\d.]+/g) || []).map(Number);
      if (c.length >= 3 && (c.length < 4 || c[3] > .6)) return light(c.slice(0, 3));
    }
    return light([255, 255, 255]);
  }
  function readable(img) {
    if (!img.matches(SEE_THROUGH) || !/\.(svg|png|webp|gif|avif)(\?|$)/i.test(img.currentSrc || img.src)) return;
    const look = new Image(); look.crossOrigin = 'anonymous';
    look.onload = () => {
      try {
        const c = document.createElement('canvas'); c.width = c.height = 96;
        const pen = c.getContext('2d', { willReadFrequently: true }); pen.drawImage(look, 0, 0, 96, 96);
        const all = pen.getImageData(0, 0, 96, 96).data, seen = []; let through = 0;
        for (let i = 0; i < all.length; i += 4) { if (all[i + 3] > 128) seen.push(light([all[i], all[i + 1], all[i + 2]])); else if (all[i + 3] < 32) through++; }
        img.style.background = '';
        if (!seen.length || !through) return;
        const lost = back => seen.filter(l => (Math.max(l, back) + .05) / (Math.min(l, back) + .05) < 1.6).length / seen.length;
        if (lost(behind(img)) > .1) img.style.background = lost(light([255, 255, 255])) <= lost(light([17, 20, 28])) ? '#fff' : '#11141c';
      } catch { /* the site does not let its picture be looked at: it stays as it is */ }
    };
    look.src = img.currentSrc || img.src;
  }
  document.addEventListener('load', e => { if (e.target instanceof HTMLImageElement) readable(e.target); }, true);
  new MutationObserver(() => document.querySelectorAll(SEE_THROUGH).forEach(readable)).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  function openPicture(src, name) {                       // a picture that stands in the text of an answer
    viewerPanel(name || 'Picture');
    byId('fileViewerActions').innerHTML = `<a class="small-button" href="${esc(src)}" target="_blank" rel="noopener noreferrer">Open</a>`;
    byId('fileViewerBody').innerHTML = `<img class="md-img" src="${esc(src)}" alt="${esc(name || '')}">`;
  }
  function parseCsvMatrix(text, isTsv) {
    const delim = isTsv ? '\t' : ',';
    const rows = [];
    let row = [];
    let cell = '';
    let quoted = false;
    const s = String(text || '');
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (quoted) {
        if (ch === '"') {
          if (s[i + 1] === '"') { cell += '"'; i++; } else quoted = false;
        } else cell += ch;
      } else if (ch === '"') quoted = true;
      else if (ch === delim) { row.push(cell.trim()); cell = ''; }
      else if (ch === '\n' || ch === '\r') {
        if (ch === '\r' && s[i + 1] === '\n') i++;
        row.push(cell.trim()); cell = '';
        if (row.some(c => c !== '')) rows.push(row);
        row = [];
      } else cell += ch;
    }
    row.push(cell.trim());
    if (row.some(c => c !== '')) rows.push(row);
    if (!rows.length) return { head: [], body: [] };
    return { head: rows[0], body: rows.slice(1) };
  }
  function renderSpreadsheetInViewer(body, sheets) {
    const list = Array.isArray(sheets) && sheets.length ? sheets : [];
    if (!list.length) { body.innerHTML = '<p class="empty-note">This workbook has no sheets.</p>'; return; }
    let active = 0;
    const drawSheet = () => {
      const sh = list[active] || list[0];
      const tabs = list.length > 1
        ? `<div class="fv-sheets">${list.map((s, i) => `<button type="button" class="fv-sheet-tab${i === active ? ' active' : ''}" data-fv-sheet="${i}">${esc(s.name || `Sheet ${i + 1}`)} <span class="muted">(${Number(s.total_rows ?? (s.rows || []).length)})</span></button>`).join('')}</div>`
        : `<div class="fv-sheet-single"><strong>${esc(sh.name || 'Sheet 1')}</strong> <span class="muted">· ${Number(sh.total_rows ?? (sh.rows || []).length)} rows</span></div>`;
      const trunc = sh.truncated ? `<p class="muted small">Showing ${(sh.rows || []).length} of ${sh.total_rows} rows${sh.total_columns > (sh.columns || []).length ? ` and ${sh.columns.length} of ${sh.total_columns} columns` : ''}. Use Download for the full workbook.</p>` : '';
      const tableHtml = (sh.columns || []).length
        ? renderLivingTable(sh.columns, sh.rows || [], 'xlsx')
        : '<p class="empty-note">This sheet is empty.</p>';
      body.innerHTML = tabs + tableHtml + trunc;
      body.querySelectorAll('[data-fv-sheet]').forEach(btn => btn.addEventListener('click', () => {
        active = Number(btn.dataset.fvSheet);
        drawSheet();
      }));
    };
    drawSheet();
  }
  async function openFileViewer(path) {
    viewerPanel(path.split(/[\\/]/).pop());
    byId('fileViewerBody').innerHTML = '<div class="job-loading">Opening…</div>';
    try {
      const f = await api(`/api/v1/deliveries/view?path=${encodeURIComponent(path)}`);
      byId('fileViewerName').textContent = f.name;
      byId('fileViewerWhere').textContent = f.on_computer ? `On your computer: ${f.on_computer}` : '';
      if (f.url) byId('fileViewerActions').innerHTML = `<a class="small-button" href="${esc(f.url)}" target="_blank" rel="noopener">Open</a> <a class="small-button" href="${esc(f.url)}" download>Download</a>`;
      const body = byId('fileViewerBody');
      if (f.kind === 'spreadsheet' && Array.isArray(f.sheets)) {
        renderSpreadsheetInViewer(body, f.sheets);
      }
      else if (['markdown', 'csv', 'text'].includes(f.kind) && f.content != null) {
        // Long files come in pages; "Load more" fetches the next one. Nothing is ever cut off.
        const view = { text: f.content || '', next: f.next_offset, total: f.total_chars };
        const isTsv = /\.tsv$/i.test(String(f.name || path || ''));
        const draw = () => {
          // While more is coming, a CSV shows whole rows only (a page can end mid-row).
          const text = view.next != null && f.kind === 'csv' ? view.text.slice(0, view.text.lastIndexOf('\n') + 1) : view.text;
          let inner;
          if (f.kind === 'markdown') inner = `<div class="msg-text">${markdown(text)}</div>`;
          else if (f.kind === 'csv') {
            const { head, body: rows } = parseCsvMatrix(text, isTsv);
            inner = head.length ? renderLivingTable(head, rows, 'csv') : '<p class="empty-note">Empty table.</p>';
          } else inner = `<pre class="md-code"><code>${esc(text)}</code></pre>`;
          const more = view.next != null ? `<div class="load-more-row"><button type="button" class="small-button" id="fileViewerMore">Load more</button>
            <small>${view.text.length.toLocaleString()} of ${Number(view.total || 0).toLocaleString()} characters shown</small></div>` : '';
          body.innerHTML = inner + more;
          byId('fileViewerMore')?.addEventListener('click', async event => {
            event.target.disabled = true; event.target.textContent = 'Loading…';
            try {
              const page = await api(`/api/v1/deliveries/view?path=${encodeURIComponent(path)}&offset=${view.next}`);
              view.text += page.content || ''; view.next = page.next_offset; view.total = page.total_chars ?? view.total;
              draw();
            } catch (error) { event.target.disabled = false; event.target.textContent = 'Load more'; alert(`Could not load more: ${error.message}`); }
          });
        };
        draw();
      }
      else if (f.kind === 'image') body.innerHTML = `<img class="md-img" src="${esc(f.url || f.data_url || '')}" alt="${esc(f.name)}">`;
      else if (f.kind === 'pdf' && f.url) body.innerHTML = `<iframe class="file-viewer-frame" src="${esc(f.url)}" title="${esc(f.name)}"></iframe>`;
      else if (f.content != null) body.innerHTML = `<pre class="md-code"><code>${esc(f.content)}</code></pre>`;
      else body.innerHTML = '<p class="empty-note">This file type cannot be shown here. Use Open or Download.</p>';
    } catch (error) {
      byId('fileViewerBody').innerHTML = `<div class="chat-error">${esc(error.message)}</div>`;
    }
  }
  window.AgentoodleFiles = { openFileViewer, fileCardHtml, filesHtml };

  // -------------------------------- send ----------------------------------
  function setBoardTarget(id) {
    const select = byId('chatBoardTarget');
    if (id && !Array.from(select.options).some(option => option.value === id)) {
      select.insertAdjacentHTML('beforeend', `<option value="${esc(id)}">${esc(id)}</option>`);
    }
    select.value = id || '';
    byId('chatBoardTargetWrap').classList.toggle('active', Boolean(id));
  }

  function heard(text, got) {                     // said aloud, and answered as one talks (voice.js)
    if (got.session_id !== state.sessionId) { state.sessionId = got.session_id; localStorage.setItem(SESSION_KEY, got.session_id); state.messages = []; openSession(got.session_id); return; }
    state.messages.push({ role: 'user', content: text, payload: { spoken: true } }, got.task ? { role: 'assistant', content: '', payload: { kind: 'job', message: '', task: got.task } } : { role: 'assistant', content: got.say, payload: { spoken: true } });
    renderThread(true); loadSessions(); if (got.task) refresh?.(true);
  }

  async function send(event) {
    event?.preventDefault();
    const input = byId('chatInput');
    let prompt = input.value.trim();
    const ready = state.attachments.filter(a => a.id);
    if (state.attachments.some(a => a.uploading)) { alert('Wait for the files to finish uploading.'); return; }
    if (!prompt && ready.length) prompt = 'Look at the attached file(s) and tell me what they contain.';
    if (!prompt || state.sending) return;
    state.sending = true;
    byId('chatSend').disabled = true;
    input.value = '';
    autoSize();
    state.messages.push({ role: 'user', content: prompt, payload: ready.length ? { attachments: ready } : {} });
    const attachmentIds = ready.map(a => a.id);
    state.attachments = [];
    renderAttachments();
    const placeholder = { role: 'assistant', content: '', pending: true };
    state.messages.push(placeholder);
    renderThread(true);
    try {
      const result = await api('/api/v1/chat', { method: 'POST', body: JSON.stringify({
        prompt, session_id: state.sessionId, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || undefined,
        retain_memory: true, app_id: byId('chatBoardTarget').value || null,
        attachment_ids: attachmentIds,
      }) });
      if (result.session_id) {
        state.sessionId = result.session_id;
        localStorage.setItem(SESSION_KEY, result.session_id);
      }
      Object.assign(placeholder, { pending: false, content: result.message || '', payload: result });
      if (result.app) setBoardTarget('');
      byId('chatInput').placeholder = 'Message Agentoodle…';
      loadSessions();
      if (result.task || result.app) { refresh?.(true); refreshAiBoardCatalog?.(true); refreshApprovals?.(); }
      return result;
    } catch (error) {
      Object.assign(placeholder, { pending: false, content: '', payload: { kind: 'error', message: error.message } });
    } finally {
      state.sending = false;
      byId('chatSend').disabled = false;
      renderThread(true);
      input.focus();
    }
  }

  function autoSize() {
    const input = byId('chatInput');
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 220)}px`;
  }

  function syncBoards() {
    const select = byId('chatBoardTarget');
    const current = select.value;
    const boards = (typeof aiApps !== 'undefined' ? aiApps : []).filter(app => app.status !== 'deleted');
    select.innerHTML = `<option value="">— none —</option>${boards.map(app => `<option value="${esc(app.id)}">${esc(app.name)}</option>`).join('')}`;
    if (current) select.value = current;
    byId('chatBoardTargetWrap').classList.toggle('active', Boolean(select.value));
  }

  // -------------------------------- wiring --------------------------------
  byId('chatComposer').addEventListener('submit', send);
  byId('chatInput').addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) send(event);
  });
  byId('chatInput').addEventListener('input', autoSize);
  byId('newChatBtn').addEventListener('click', newChat);
  byId('newTaskBtn')?.addEventListener('click', event => { event.stopImmediatePropagation(); navigate('home'); newChat(); }, true);
  byId('chatSessionSearch').addEventListener('input', renderSessions);
  byId('chatBoardTarget').addEventListener('change', () => byId('chatBoardTargetWrap').classList.toggle('active', Boolean(byId('chatBoardTarget').value)));

  byId('chatAttachBtn').addEventListener('click', () => byId('chatFileInput').click());
  byId('chatFileInput').addEventListener('change', () => { addFiles(byId('chatFileInput').files); byId('chatFileInput').value = ''; });
  const composer = byId('chatComposer');
  ['dragenter', 'dragover'].forEach(ev => composer.addEventListener(ev, e => { e.preventDefault(); composer.classList.add('drop'); }));
  ['dragleave', 'drop'].forEach(ev => composer.addEventListener(ev, e => { e.preventDefault(); composer.classList.remove('drop'); }));
  composer.addEventListener('drop', e => addFiles(e.dataTransfer.files));
  byId('chatInput').addEventListener('paste', e => {      // a screenshot from the clipboard; copied text goes its usual way
    const files = e.clipboardData?.files;
    if (files?.length && !e.clipboardData.getData('text/plain')) { e.preventDefault(); addFiles(files); }
  });
  byId('chatThread').addEventListener('click', e => {
    const sent = e.target.closest('.msg.user [data-view-file]'), shown = e.target.closest('.msg-text img.md-img');
    if (sent) openFileViewer(sent.dataset.viewFile);
    else if (shown) { e.preventDefault(); openPicture(shown.getAttribute('src'), shown.alt); }
  });
  function initLivingTables() {
    const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
    const parseCardData = card => {
      try { return JSON.parse(card.dataset.ltData || '{"head":[],"rows":[]}'); }
      catch { return { head: [], rows: [] }; }
    };
    const visibleRows = card => [...card.querySelectorAll('tbody tr')].filter(tr => !tr.hidden);
    const updateCardCount = card => {
      const total = Number(card.dataset.ltTotal || 0);
      const shown = visibleRows(card).length;
      const el = card.querySelector('.lt-count');
      if (el) el.textContent = el.textContent.replace(/^\d+ of \d+ rows/, `${shown} of ${total} rows`);
      const sel = [...card.querySelectorAll('.lt-chk:checked')].length;
      const askBtn = card.querySelector('[data-lt-ask]');
      const selSpan = card.querySelector('[data-lt-sel]');
      if (selSpan) selSpan.textContent = String(sel);
      if (askBtn) askBtn.hidden = sel === 0;
    };
    const applyFilter = card => {
      const q = String(card.querySelector('.lt-search')?.value || '').trim().toLowerCase();
      const pill = String(card.dataset.ltActivePill || '');
      card.querySelectorAll('tbody tr').forEach(tr => {
        const matchQ = !q || String(tr.dataset.ltSearch || '').includes(q);
        const matchP = !pill || String(tr.dataset.ltFilter || '') === pill;
        tr.hidden = !(matchQ && matchP);
      });
      updateCardCount(card);
    };
    const getVisibleMatrix = card => {
      const data = parseCardData(card);
      const idxs = visibleRows(card).map(tr => Number(tr.dataset.ltIdx));
      return { head: data.head, rows: idxs.map(i => data.rows[i]).filter(Boolean) };
    };
    document.addEventListener('input', e => {
      const input = e.target.closest('.lt-search');
      if (input) applyFilter(input.closest('.lt-card'));
    });
    document.addEventListener('change', e => {
      const allChk = e.target.closest('.lt-chk-all');
      if (allChk) {
        const card = allChk.closest('.lt-card');
        visibleRows(card).forEach(tr => {
          const cb = tr.querySelector('.lt-chk');
          if (cb) { cb.checked = allChk.checked; tr.classList.toggle('lt-selected', allChk.checked); }
        });
        updateCardCount(card);
        return;
      }
      const rowChk = e.target.closest('.lt-chk');
      if (rowChk) {
        rowChk.closest('tr')?.classList.toggle('lt-selected', rowChk.checked);
        updateCardCount(rowChk.closest('.lt-card'));
      }
    });
    document.addEventListener('click', async e => {
      const pill = e.target.closest('[data-lt-pill]');
      if (pill) {
        const card = pill.closest('.lt-card');
        card.dataset.ltActivePill = pill.dataset.ltPill || '';
        card.querySelectorAll('[data-lt-pill]').forEach(p => p.classList.toggle('active', p === pill));
        applyFilter(card);
        return;
      }
      const th = e.target.closest('th.lt-sort');
      if (th) {
        const card = th.closest('.lt-card');
        const col = Number(th.dataset.ltCol);
        const dir = th.dataset.sortDir === 'asc' ? 'desc' : 'asc';
        card.querySelectorAll('th.lt-sort').forEach(h => {
          h.dataset.sortDir = h === th ? dir : '';
          const ar = h.querySelector('.lt-arrow');
          if (ar) ar.textContent = h === th ? (dir === 'asc' ? '▲' : '▼') : '⇅';
        });
        const offset = card.querySelector('.lt-chk-col') ? 1 : 0;
        const tbody = card.querySelector('tbody');
        const trs = [...tbody.querySelectorAll('tr')];
        trs.sort((a, b) => {
          const va = a.children[col + offset]?.dataset.ltVal ?? '';
          const vb = b.children[col + offset]?.dataset.ltVal ?? '';
          const cmp = collator.compare(va, vb);
          return dir === 'asc' ? cmp : -cmp;
        });
        trs.forEach(tr => tbody.appendChild(tr));
        return;
      }
      const csvBtn = e.target.closest('[data-lt-csv]');
      if (csvBtn) {
        const { head, rows } = getVisibleMatrix(csvBtn.closest('.lt-card'));
        const csv = '\uFEFF' + [head, ...rows].map(r => head.map((_, j) => csvCell(r[j] ?? '')).join(',')).join('\r\n');
        const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url; a.download = 'agentoodle-table.csv';
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        return;
      }
      const copyBtn = e.target.closest('[data-lt-copy]');
      if (copyBtn) {
        const { head, rows } = getVisibleMatrix(copyBtn.closest('.lt-card'));
        const tsv = [head, ...rows].map(r => head.map((_, j) => String(r[j] ?? '').replace(/[\t\r\n]+/g, ' ')).join('\t')).join('\n');
        try {
          await navigator.clipboard.writeText(tsv);
          const prev = copyBtn.textContent; copyBtn.textContent = 'Copied ✓';
          setTimeout(() => { copyBtn.textContent = prev; }, 1200);
        } catch { /* clipboard blocked */ }
        return;
      }
      const askBtn = e.target.closest('[data-lt-ask]');
      if (askBtn) {
        const card = askBtn.closest('.lt-card');
        const data = parseCardData(card);
        const selected = [...card.querySelectorAll('.lt-chk:checked')].map(cb => data.rows[Number(cb.dataset.ltRow)]).filter(Boolean);
        const keys = selected.slice(0, 25).map(r => String(r[0] || '').replace(/[`*]/g, '').trim()).filter(Boolean);
        const input = byId('chatInput');
        if (input && keys.length) {
          input.value = `For these ${selected.length} selected rows (${keys.join(', ')}${selected.length > 25 ? ', …' : ''}): `;
          input.focus();
          autoSize();
        }
      }
    });
  }
  function initTeachMode() {
    const btn = byId('chatTeachBtn');
    if (!btn) return;
    let recording = false;
    let timer = null;
    let lastRecipe = null;

    const setBtn = (on, elapsed = 0, count = 0) => {
      recording = on;
      btn.classList.toggle('is-recording', on);
      btn.textContent = on ? `■ Stop (${Math.floor(elapsed)}s · ${count})` : '● Teach';
    };

    const poll = async () => {
      try {
        const st = await api('/api/v1/desktop/teach/status');
        if (st && st.recording) setBtn(true, Number(st.elapsed_s || 0), Number(st.event_count || 0));
        else if (recording) { clearInterval(timer); timer = null; setBtn(false); }
      } catch { /* host temporarily unreachable */ }
    };

    const renderTeachCard = recipe => {
      lastRecipe = recipe;
      const thread = byId('chatThread');
      if (!thread) return;
      document.getElementById('activeTeachCard')?.remove();
      const mods = (recipe.modalities || []).map(m => {
        const fast = m === 'code_read_table' || m === 'hotkey';
        const lbl = m === 'code_read_table' ? '⚡ Python Fast-Path' : m === 'browser_semantic' ? '🌐 Browser Semantic' : m === 'hotkey' ? '⌨ Shortcut' : '◎ UI Accessibility';
        return `<span class="teach-badge${fast ? ' is-fast' : ''}">${lbl}</span>`;
      }).join('');
      const lockBadge = `<span class="teach-badge is-lock">🔒 Draft-Only Safety Lock</span>`;
      const paramChips = Object.entries(recipe.params || {}).map(([k, v]) => `<span><code>${esc(k)}</code>: ${esc(String(v).slice(0, 60))}</span>`).join('');
      const stepsHtml = (recipe.steps || []).slice(0, 12).map(s =>
        `<li>${esc(s.description)} <span class="muted">(${esc(s.postcondition)})${s.requires_approval ? ' · 🔒 ask before executing' : ''}</span></li>`).join('');
      const card = document.createElement('div');
      card.id = 'activeTeachCard';
      card.className = 'teach-card';
      card.innerHTML = `
        <div class="teach-head">
          <strong>✦ Taught Workflow: ${esc(recipe.name || 'Untitled')}</strong>
          <div class="teach-badges">${mods}${lockBadge}</div>
        </div>
        ${paramChips ? `<div class="teach-params">${paramChips}</div>` : ''}
        ${stepsHtml ? `<ol class="teach-steps">${stepsHtml}</ol>` : '<p class="muted">No app actions were captured yet. Switch to any app/browser while recording and repeat your steps.</p>'}
        <div class="teach-actions">
          ${recipe.step_count ? '<button type="button" class="small-button primary" data-teach-run>Run now</button>' : ''}
          ${recipe.step_count ? `<select data-teach-cron aria-label="Schedule">
            <option value="30 8 * * *"${recipe.suggested_cron === '30 8 * * *' ? ' selected' : ''}>Daily 8:30 AM</option>
            <option value="0 9 * * 1-5">Weekdays 9:00 AM</option>
            <option value="0 9 * * 5"${recipe.suggested_cron === '0 9 * * 5' ? ' selected' : ''}>Fridays 9:00 AM</option>
          </select>
          <button type="button" class="small-button" data-teach-sched>Schedule</button>` : ''}
          <button type="button" class="small-button" data-teach-dismiss>Dismiss</button>
          <span class="teach-status" data-teach-status></span>
        </div>`;
      thread.appendChild(card);
      thread.scrollTop = thread.scrollHeight;
      card.querySelector('[data-teach-dismiss]')?.addEventListener('click', () => card.remove());
      card.querySelector('[data-teach-run]')?.addEventListener('click', () => {
        const input = byId('chatInput');
        if (input && lastRecipe?.prompt) { input.value = lastRecipe.prompt; autoSize(); card.remove(); send(); }
      });
      card.querySelector('[data-teach-sched]')?.addEventListener('click', async b => {
        const cron = card.querySelector('[data-teach-cron]')?.value || '0 9 * * 5';
        const statusEl = card.querySelector('[data-teach-status]');
        b.currentTarget.disabled = true;
        try {
          const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
          const out = await api('/api/v1/desktop/teach/schedule', { method: 'POST', body: JSON.stringify({ recipe: lastRecipe, cron, timezone_name: tz }) });
          if (statusEl) statusEl.textContent = `✓ Scheduled (${out.cron}) — visible in Jobs`;
        } catch (err) {
          if (statusEl) statusEl.textContent = `Could not schedule: ${err.message}`;
          b.currentTarget.disabled = false;
        }
      });
    };

    btn.addEventListener('click', async () => {
      if (!recording) {
        try {
          await api('/api/v1/desktop/teach/start', { method: 'POST', body: JSON.stringify({ label: '' }) });
          setBtn(true, 0, 0);
          timer = setInterval(poll, 1000);
        } catch (err) {
          alert(`Could not start Teach recording: ${err.message}`);
        }
      } else {
        clearInterval(timer); timer = null;
        btn.disabled = true;
        try {
          const out = await api('/api/v1/desktop/teach/stop', { method: 'POST', body: JSON.stringify({ name: '', persist: true }) });
          setBtn(false);
          if (out?.recipe) renderTeachCard(out.recipe);
        } catch (err) {
          setBtn(false);
          alert(`Could not compile taught workflow: ${err.message}`);
        } finally { btn.disabled = false; }
      }
    });
  }
  function initBrowserHandoverBar() {
    const form = byId('chatForm') || document.querySelector('.chat-composer');
    if (!form || !form.parentElement) return;
    const bar = document.createElement('div');
    bar.id = 'aiBrowserHandoverBar';
    bar.hidden = true;
    bar.style.cssText = 'display:none;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:10px 14px;margin:0 0 8px 0;border-radius:10px;border:1px solid rgba(245,158,11,0.45);background:rgba(245,158,11,0.12);font-size:13px;';
    form.parentElement.insertBefore(bar, form);
    const send = async (op, btn) => {
      btn.disabled = true;
      try {
        await api(`/api/v1/desktop/ai-browser/${op}`, { method: 'POST' });
        await poll();
      } catch (e) {
        alert(e.message || String(e));
        btn.disabled = false;
      }
    };
    const render = hold => {
      if (!hold) {
        bar.hidden = true;
        bar.style.display = 'none';
        bar.innerHTML = '';
        return;
      }
      const modeText = hold.mode === 'wait'
        ? 'Agent is paused waiting for you. Click <b>Done — Agent Take Over</b> when ready.'
        : 'Browser stays open for you. Click <b>Done — Agent Take Over</b> or <b>Close Browser</b> when finished.';
      bar.innerHTML = `<div style="min-width:0;flex:1 1 220px">
          <b>🌐 AI Browser handed over to you</b> — ${esc(hold.reason || 'Manual input needed')}
          ${hold.url ? `<div class="muted small" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(hold.url)}</div>` : ''}
          <div class="muted small">${modeText}</div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button type="button" class="small-button success" data-aib-chat-op="take-over">Done — Agent Take Over</button>
          <button type="button" class="small-button danger" data-aib-chat-op="release-hold">Close Browser</button>
        </div>`;
      bar.hidden = false;
      bar.style.display = 'flex';
      bar.querySelectorAll('[data-aib-chat-op]').forEach(btn =>
        btn.addEventListener('click', () => send(btn.dataset.aibChatOp, btn))
      );
    };
    const poll = async () => {
      try {
        const m = await api('/api/v1/desktop/ai-browser/monitor');
        render(m?.health?.user_hold || null);
      } catch {
        // Ignore transient host/network blips while polling.
      }
    };
    poll();
    setInterval(poll, 2500);
  }
  initLivingTables();
  initTeachMode();
  initBrowserHandoverBar();
  window.renderMarkdown = markdown;
  window.AgentoodleTables = { splitPipeRow, isSepLine, parsePipeHeaderHint, parseNumberedPipeRow, detectFilterCol, csvCell, parseCsvMatrix };
  window.AgentoodleChat = { heard, session: () => state.sessionId, syncBoards, newChat, openSession, messageHtml, markdown };
  loadSessions().then(() => {
    if (state.sessionId && state.sessions.some(item => item.id === state.sessionId)) openSession(state.sessionId);
    else newChat();
  });
  setInterval(syncBoards, 5000);
  syncBoards();
})();
