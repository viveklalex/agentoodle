// ---------------------------------------------------------------------------
// Inline analysis for the orchestrator chat: answer + chart (SVG) + table + SQL +
// evidence, and multi-panel dashboards. Charts: one axis, thin marks, rounded
// data ends, recessive grid, hover tooltips, legend only for 2+ series,
// palette in fixed order (reference palette), downloadable as PNG.
// ---------------------------------------------------------------------------
(() => {
  const esc = v => escapeHtml(v ?? '');
  const SERIES = ['var(--viz-s1)', 'var(--viz-s2)', 'var(--viz-s3)'];
  const fmt = v => {
    if (typeof v !== 'number') return String(v ?? '');
    const a = Math.abs(v);
    if (a >= 1e9) return `${(v / 1e9).toFixed(1)}B`;
    if (a >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
    if (a >= 1e4) return `${(v / 1e3).toFixed(1)}k`;
    return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  };
  const full = v => (typeof v === 'number' ? v.toLocaleString(undefined, { maximumFractionDigits: 2 }) : String(v ?? ''));
  const label = v => { const s = String(v ?? ''); return /^\d{4}-\d{2}-\d{2}[ T]00:00:00/.test(s) ? s.slice(0, 7) : s; };
  const pretty = s => String(s || '').replace(/_/g, ' ');

  function niceMax(max) {
    if (max <= 0) return 1;
    const p = 10 ** Math.floor(Math.log10(max));
    return [1, 2, 2.5, 5, 10].map(m => m * p).find(v => v >= max) || max;
  }

  // ------------------------------------------------------------ chart (SVG)
  function chart(spec, columns, rows, W = 640) {
    if (!spec || !rows?.length) return '';
    const xi = columns.indexOf(spec.x);
    const yis = (spec.y || []).map(c => columns.indexOf(c)).filter(i => i >= 0).slice(0, 3);
    if (xi < 0 || !yis.length) return '';
    const data = rows.slice(0, 60);
    const values = data.flatMap(r => yis.map(i => Number(r[i]) || 0));
    const max = niceMax(Math.max(...values, 0));
    const legend = yis.length > 1 ? `<div class="viz-legend">${yis.map((i, k) => `<span><i style="background:${SERIES[k]}"></i>${esc(pretty(columns[i]))}</span>`).join('')}</div>` : '';
    const horizontal = spec.type !== 'line' && (data.length > 8 || data.some(r => String(r[xi]).length > 12));
    const body = spec.type === 'line' ? line(data, xi, yis, max, columns, W) : horizontal ? hbars(data, xi, yis, max, columns, W) : vbars(data, xi, yis, max, columns, W);
    return `<figure class="viz-figure"><figcaption>${esc(pretty(spec.title || ''))}</figcaption>${legend}${body}</figure>`;
  }

  function tipAttr(row, xi, yis, columns) {
    return esc(`${label(row[xi])}\n${yis.map(i => `${pretty(columns[i])}: ${full(row[i])}`).join('\n')}`);
  }

  function vbars(data, xi, yis, max, columns, W) {
    const H = W < 600 ? 220 : 260, L = 48, B = 34, T = 12, plotH = H - B - T, plotW = W - L - 8;
    const band = plotW / data.length, gap = 2, barW = Math.max(4, Math.min(42, (band - 10) / yis.length - gap));
    const ticks = [0, 0.25, 0.5, 0.75, 1].map(f => f * max);
    let s = ticks.map(t => { const y = T + plotH - (t / max) * plotH; return `<line class="viz-grid" x1="${L}" x2="${W - 8}" y1="${y}" y2="${y}"/><text class="viz-axis" x="${L - 6}" y="${y + 4}" text-anchor="end">${fmt(t)}</text>`; }).join('');
    data.forEach((r, j) => {
      const cx = L + band * j + band / 2, groupW = yis.length * (barW + gap) - gap;
      yis.forEach((i, k) => {
        const v = Math.max(0, Number(r[i]) || 0), h = (v / max) * plotH, x = cx - groupW / 2 + k * (barW + gap), y = T + plotH - h;
        s += `<path class="viz-mark" fill="${SERIES[k]}" d="${roundedTop(x, y, barW, h)}"/>`;
      });
      s += `<rect class="viz-hit" x="${L + band * j}" y="${T}" width="${band}" height="${plotH}" data-tip="${tipAttr(r, xi, yis, columns)}"/>`;
      if (data.length <= 14 || j % Math.ceil(data.length / 14) === 0) s += `<text class="viz-axis" x="${cx}" y="${H - 14}" text-anchor="middle">${esc(label(r[xi]).slice(0, 12))}</text>`;
    });
    if (data.length <= 8 && yis.length === 1) data.forEach((r, j) => { const v = Number(r[yis[0]]) || 0; const y = T + plotH - (v / max) * plotH; s += `<text class="viz-val" x="${L + band * j + band / 2}" y="${y - 5}" text-anchor="middle">${fmt(v)}</text>`; });
    return `<svg class="viz-svg" viewBox="0 0 ${W} ${H}" role="img">${s}<line class="viz-base" x1="${L}" x2="${W - 8}" y1="${T + plotH}" y2="${T + plotH}"/></svg>`;
  }

  function hbars(data, xi, yis, max, columns, W) {
    const rowH = yis.length > 1 ? 30 : 24, L = W < 600 ? 110 : 150, R = 60, T = 6, H = T + data.length * rowH + 22, plotW = W - L - R;
    const barH = Math.max(6, (rowH - 8) / yis.length - 2);
    let s = [0, 0.5, 1].map(f => { const x = L + f * plotW; return `<line class="viz-grid" x1="${x}" x2="${x}" y1="${T}" y2="${H - 18}"/><text class="viz-axis" x="${x}" y="${H - 4}" text-anchor="middle">${fmt(f * max)}</text>`; }).join('');
    data.forEach((r, j) => {
      const y0 = T + j * rowH;
      s += `<text class="viz-axis viz-cat" x="${L - 8}" y="${y0 + rowH / 2 + 4}" text-anchor="end">${esc(label(r[xi]).slice(0, 22))}</text>`;
      yis.forEach((i, k) => {
        const v = Math.max(0, Number(r[i]) || 0), w = (v / max) * plotW, y = y0 + 4 + k * (barH + 2);
        s += `<path class="viz-mark" fill="${SERIES[k]}" d="${roundedRight(L, y, w, barH)}"/>`;
        if (yis.length === 1) s += `<text class="viz-val" x="${L + w + 6}" y="${y + barH / 2 + 4}">${fmt(v)}</text>`;
      });
      s += `<rect class="viz-hit" x="0" y="${y0}" width="${W}" height="${rowH}" data-tip="${tipAttr(r, xi, yis, columns)}"/>`;
    });
    return `<svg class="viz-svg" viewBox="0 0 ${W} ${H}" role="img">${s}</svg>`;
  }

  function line(data, xi, yis, max, columns, W) {
    const H = W < 600 ? 220 : 260, L = 48, B = 34, T = 12, plotH = H - B - T, plotW = W - L - 16;
    const step = data.length > 1 ? plotW / (data.length - 1) : 0;
    const px = j => L + step * j, py = v => T + plotH - (Math.max(0, Number(v) || 0) / max) * plotH;
    let s = [0, 0.25, 0.5, 0.75, 1].map(f => { const y = T + plotH - f * plotH; return `<line class="viz-grid" x1="${L}" x2="${W - 16}" y1="${y}" y2="${y}"/><text class="viz-axis" x="${L - 6}" y="${y + 4}" text-anchor="end">${fmt(f * max)}</text>`; }).join('');
    yis.forEach((i, k) => {
      s += `<polyline class="viz-line" stroke="${SERIES[k]}" points="${data.map((r, j) => `${px(j)},${py(r[i])}`).join(' ')}"/>`;
      if (data.length <= 24) data.forEach((r, j) => { s += `<circle class="viz-dot" cx="${px(j)}" cy="${py(r[i])}" r="4" fill="${SERIES[k]}"/>`; });
    });
    const every = Math.ceil(data.length / (W < 600 ? 6 : 12));
    data.forEach((r, j) => {
      if (j % every === 0) s += `<text class="viz-axis" x="${px(j)}" y="${H - 14}" text-anchor="middle">${esc(label(r[xi]).slice(0, 10))}</text>`;
      s += `<rect class="viz-hit" x="${px(j) - Math.max(step, 12) / 2}" y="${T}" width="${Math.max(step, 12)}" height="${plotH}" data-tip="${tipAttr(r, xi, yis, columns)}" data-cross="${px(j)}"/>`;
    });
    return `<svg class="viz-svg" viewBox="0 0 ${W} ${H}" role="img">${s}<line class="viz-base" x1="${L}" x2="${W - 16}" y1="${T + plotH}" y2="${T + plotH}"/><line class="viz-cross" x1="0" x2="0" y1="${T}" y2="${T + plotH}" hidden/></svg>`;
  }

  const roundedTop = (x, y, w, h) => { const r = Math.min(4, w / 2, h); return h <= 0 ? '' : `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`; };
  const roundedRight = (x, y, w, h) => { const r = Math.min(4, h / 2, w); return w <= 0 ? '' : `M${x},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h - r}Q${x + w},${y + h} ${x + w - r},${y + h}H${x}Z`; };

  // ------------------------------------------------------------ table / evidence
  function table(result, max = 12) {
    const cols = result.columns || [], rows = result.rows || [];
    if (!cols.length) return '';
    return `<div class="viz-table-wrap"><table class="viz-table"><thead><tr>${cols.map(c => `<th>${esc(pretty(c))}</th>`).join('')}</tr></thead><tbody>
      ${rows.slice(0, max).map(r => `<tr>${r.map(v => `<td class="${typeof v === 'number' ? 'num' : ''}">${esc(typeof v === 'number' ? full(v) : label(v))}</td>`).join('')}</tr>`).join('')}</tbody></table>
      ${rows.length > max ? `<small class="muted">${rows.length - max} more row(s)${result.truncated ? ' (result truncated at 500)' : ''}</small>` : ''}</div>`;
  }

  function evidence(q) {
    const e = q.evidence || {};
    const tables = (e.tables || []).map(t => `<li><b>${esc(t.table)}</b> <span class="muted">${esc(t.entity || '')} · ${Number(t.rows || 0).toLocaleString()} rows · ${esc(String(t.file || '').split(/[\\/]/).pop())}${t.sheet ? ` › ${esc(t.sheet)}` : ''}</span></li>`).join('');
    const joins = (e.joins || []).map(j => `<li><code>${esc(j.left)}.${esc(j.left_column)} = ${esc(j.right)}.${esc(j.right_column)}</code> <span class="muted">${Math.round((j.overlap || 0) * 100)}% values match</span></li>`).join('');
    const passages = (e.passages || e.related_passages || []).map(p => `<li><b>${p.n ? `[${p.n}] ` : ''}${esc(p.document)}</b> <span class="muted">lines ${esc(p.pointer?.line_start)}–${esc(p.pointer?.line_end)}</span><blockquote>${esc(p.text)}</blockquote></li>`).join('');
    const steps = (q.plan?.steps || []).map(s => `<li>${esc(s.step)}${s.ok === false ? ` ✕ <span class="muted">${esc((s.error || '').slice(0, 140))}</span>` : s.ok ? ' ✓' : ''}${s.rows !== undefined ? ` · ${s.rows} rows` : ''}${s.tables ? ` · ${esc(s.tables.join(', '))}` : ''}</li>`).join('');
    return `<details class="viz-evidence"><summary>Evidence · ${esc(q.status)} · ${Math.round(q.latency_ms || 0)} ms</summary>
      ${e.explanation ? `<p class="small">${esc(e.explanation)}</p>` : ''}
      ${tables ? `<h5>Data used</h5><ul>${tables}</ul>` : ''}${joins ? `<h5>Joins</h5><ul>${joins}</ul>` : ''}
      ${e.concepts?.length ? `<h5>Ontology concepts</h5><p class="small">${e.concepts.map(c => `<span class="viz-chip">${esc(c)}</span>`).join(' ')}</p>` : ''}
      ${q.sql ? `<h5>SQL (read-only, DuckDB)</h5><pre class="viz-pre">${esc(q.sql)}</pre>` : ''}
      ${passages ? `<h5>Passages</h5><ul class="viz-passages">${passages}</ul>` : ''}
      ${steps ? `<h5>Plan</h5><ol class="small">${steps}</ol>` : ''}</details>`;
  }

  function analysisCard(q, { compact = false } = {}) {
    const r = q.result || {};
    const graph = chart(r.chart, r.columns, r.rows, compact ? 420 : 640);
    const one = !graph && r.rows?.length === 1 && r.columns?.length <= 2 && typeof r.rows[0][r.columns.length - 1] === 'number';
    const stat = one ? `<div class="viz-stat"><b>${esc(full(r.rows[0][r.columns.length - 1]))}</b><span>${esc(pretty(r.columns[r.columns.length - 1]))}</span></div>` : '';
    const tbl = one ? '' : table(r, compact ? 6 : 12);
    return `<div class="viz-card" data-query="${esc(q.id)}">
      ${compact ? `<h4 class="viz-q">${esc(q.question)}</h4><p class="small">${esc(q.answer)}</p>` : ''}
      ${stat}${graph ? `<div class="viz-chart">${graph}</div>` : ''}
      ${tbl && (!graph || !compact) ? `<details class="viz-tabledet" ${graph ? '' : 'open'}><summary>Table · ${r.row_count ?? 0} row(s)</summary>${tbl}</details>` : ''}
      <div class="viz-actions">${graph ? '<button type="button" class="small-button" data-viz-png>⬇ PNG</button>' : ''}${r.columns?.length ? '<button type="button" class="small-button" data-viz-csv>⬇ CSV</button>' : ''}</div>
      ${evidence(q)}</div>`;
  }

  function dashboard(d) {
    return `<div class="viz-dash"><div class="viz-dash-grid">${(d.panels || []).map(p => analysisCard(p, { compact: true })).join('')}</div></div>`;
  }

  // ------------------------------------------------------------ interaction + export
  let tip;
  function bind(root, lookup) {
    root.querySelectorAll('.viz-hit').forEach(hit => {
      hit.addEventListener('mousemove', e => {
        tip = tip || Object.assign(document.body.appendChild(document.createElement('div')), { className: 'viz-tip' });
        tip.textContent = hit.dataset.tip;
        tip.style.left = `${e.clientX + 14}px`; tip.style.top = `${e.clientY + 12}px`; tip.hidden = false;
        const cross = hit.closest('svg').querySelector('.viz-cross');
        if (cross && hit.dataset.cross) { cross.hidden = false; cross.setAttribute('x1', hit.dataset.cross); cross.setAttribute('x2', hit.dataset.cross); }
      });
      hit.addEventListener('mouseleave', () => { if (tip) tip.hidden = true; const c = hit.closest('svg').querySelector('.viz-cross'); if (c) c.hidden = true; });
    });
    root.querySelectorAll('[data-viz-png]').forEach(b => { b.onclick = () => png(b.closest('.viz-card').querySelector('svg'), b.closest('.viz-card').querySelector('figcaption')?.textContent || 'chart'); });
    root.querySelectorAll('[data-viz-csv]').forEach(b => {
      b.onclick = () => {
        const q = lookup?.(b.closest('.viz-card').dataset.query);
        if (!q) return;
        const r = q.result || {};
        const csv = [r.columns, ...(r.rows || [])].map(row => row.map(v => `"${String(v ?? '').replace(/"/g, '""')}"`).join(',')).join('\n');
        download(new Blob([csv], { type: 'text/csv' }), `${slug(q.question)}.csv`);
      };
    });
  }

  function png(svg, name) {
    const clone = svg.cloneNode(true);
    const style = getComputedStyle(svg);
    const vars = ['--viz-s1', '--viz-s2', '--viz-s3', '--viz-ink', '--viz-muted', '--viz-grid', '--viz-surface'].map(v => `${v}:${style.getPropertyValue(v)}`).join(';');
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('style', vars);
    clone.insertAdjacentHTML('afterbegin', `<style>${VIZ_SVG_CSS}</style><rect width="100%" height="100%" fill="var(--viz-surface)"/>`);
    clone.querySelectorAll('.viz-hit,.viz-cross').forEach(n => n.remove());
    const vb = svg.viewBox.baseVal, scale = 2;
    const img = new Image();
    img.onload = () => {
      const c = Object.assign(document.createElement('canvas'), { width: vb.width * scale, height: vb.height * scale });
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
      c.toBlob(b => download(b, `${slug(name)}.png`));
    };
    img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(new XMLSerializer().serializeToString(clone))}`;
  }
  const slug = s => String(s || 'chart').toLowerCase().replace(/[^a-z0-9]+/g, '-').slice(0, 60);
  function download(blob, name) { const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: name }); a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000); }
  const VIZ_SVG_CSS = '.viz-grid{stroke:var(--viz-grid);stroke-width:1}.viz-base{stroke:var(--viz-muted);stroke-width:1}.viz-axis{fill:var(--viz-muted);font:11px system-ui,sans-serif}.viz-val{fill:var(--viz-ink);font:600 11px system-ui,sans-serif}.viz-line{fill:none;stroke-width:2;stroke-linejoin:round}.viz-dot{stroke:var(--viz-surface);stroke-width:2}';

  window.AgentoodleViz = { chart, table, analysisCard, dashboard, bind };
})();
