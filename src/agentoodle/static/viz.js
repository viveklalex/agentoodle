// ---------------------------------------------------------------------------
// Inline analysis for the orchestrator chat: answer + chart (SVG) + table + SQL +
// evidence, and multi-panel dashboards. Charts: one axis, thin marks, rounded
// data ends, recessive grid, hover tooltips, legend only for 2+ series,
// palette in fixed order (reference palette), downloadable as PNG.
// ---------------------------------------------------------------------------
(() => {
  const esc = v => escapeHtml(v ?? '');
  const SERIES = [1, 2, 3, 4, 5, 6, 7, 8].map(n => `var(--viz-s${n})`);
  const fmt = v => {
    if (typeof v !== 'number') return String(v ?? '');
    const a = Math.abs(v);
    if (a >= 1e9) return `${(v / 1e9).toFixed(1)}B`;
    if (a >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
    if (a >= 1e4) return `${(v / 1e3).toFixed(1)}k`;
    return Number.isInteger(v) ? v.toLocaleString() : v.toLocaleString(undefined, { maximumFractionDigits: 2 });
  };
  const full = v => (typeof v === 'number' ? v.toLocaleString(undefined, { maximumFractionDigits: 2 }) : String(v ?? ''));
  // Dates at midnight: days as 2026-12-09, or 2026-12 when a chart holds nothing but first days of months.
  let monthly = false;
  const DAY = /^\d{4}-\d{2}-\d{2}([ T]00:00:00|$)/;
  const label = v => { const s = String(v ?? ''); return DAY.test(s) ? s.slice(0, monthly ? 7 : 10) : s; };
  const pretty = s => String(s || '').replace(/_/g, ' ');

  function niceMax(max) {
    if (max <= 0) return 1;
    const p = 10 ** Math.floor(Math.log10(max));
    return [1, 2, 2.5, 5, 10].map(m => m * p).find(v => v >= max) || max;
  }

  // ------------------------------------------------------------ chart (SVG)
  // One value axis that always contains 0 and reaches the smallest and largest value (negative values are drawn as such).
  function scale(values, count = 4) {
    const top = Math.max(...values, 0), low = Math.min(...values, 0);
    const step = niceMax(((top - low) || 1) / count);
    const lo = Math.floor(low / step) * step, hi = Math.max(Math.ceil(top / step) * step, lo + step);
    const ticks = [];
    for (let t = lo; t <= hi + step / 1e6; t += step) ticks.push(Math.abs(t) < step / 1e6 ? 0 : Number(t.toPrecision(12)));
    return { lo, hi, ticks, at: v => ((Number(v) || 0) - lo) / (hi - lo) };
  }
  const swatches = items => `<div class="viz-legend">${items.map(([text, color]) => `<span><i style="background:${color}"></i>${esc(text)}</span>`).join('')}</div>`;
  const figure = (spec, body, legend = '', note = '') => `<figure class="viz-figure"><figcaption>${esc(pretty(spec.title || ''))}</figcaption>${legend}${body}${note ? `<small class="muted">${esc(note)}</small>` : ''}</figure>`;

  function chart(spec, columns, rows, W = 640) {
    if (!spec) return '';
    if (spec.type === 'diagram') return figure(spec, diagram(spec, W));
    if (!rows?.length) return '';
    const xi = columns.indexOf(spec.x);
    if (spec.type === 'network') return figure(spec, network(rows, xi, columns.indexOf(spec.to), columns.indexOf(spec.y?.[0]), columns, W), '', 'Drag a point to move it. A bigger point has more connections.');
    const yis = (spec.y || []).map(c => columns.indexOf(c)).filter(i => i >= 0).slice(0, 3);
    const days = rows.map(r => String(r[xi] ?? '')).filter(s => DAY.test(s));
    monthly = days.length > 0 && days.every(s => s.slice(8, 10) === '01');
    if (xi < 0 || !yis.length) return '';
    if (spec.type === 'scatter') return figure(spec, scatter(rows.slice(0, 500), xi, yis[0], columns.indexOf(spec.label), columns, W));
    if (spec.type === 'pie') return figure(spec, pie(rows, xi, yis[0], columns, W));
    const most = spec.type === 'line' ? 400 : 60, data = rows.slice(0, most);
    const sc = scale(data.flatMap(r => yis.map(i => Number(r[i]) || 0)));
    const legend = yis.length > 1 ? swatches(yis.map((i, k) => [pretty(columns[i]), SERIES[k]])) : '';
    const horizontal = spec.type !== 'line' && sc.lo === 0 && (data.length > 8 || data.some(r => String(r[xi]).length > 12));
    const body = spec.type === 'line' ? line(data, xi, yis, sc, columns, W) : horizontal ? hbars(data, xi, yis, sc, columns, W) : vbars(data, xi, yis, sc, columns, W);
    return figure(spec, body, legend, rows.length > most ? `The first ${most} of ${rows.length} rows; the table has the rest.` : '');
  }

  function tipAttr(row, xi, yis, columns) {
    return esc(`${label(row[xi])}\n${yis.map(i => `${pretty(columns[i])}: ${full(row[i])}`).join('\n')}`);
  }
  const yAxis = (sc, y, L, right) => sc.ticks.map(t => `<line class="${t === 0 ? 'viz-base' : 'viz-grid'}" x1="${L}" x2="${right}" y1="${y(t)}" y2="${y(t)}"/><text class="viz-axis" x="${L - 6}" y="${y(t) + 4}" text-anchor="end">${fmt(t)}</text>`).join('');

  function vbars(data, xi, yis, sc, columns, W) {
    const H = W < 600 ? 220 : 260, L = 52, B = 34, T = 14, plotH = H - B - T, plotW = W - L - 8;
    const band = plotW / data.length, gap = 2, barW = Math.max(4, Math.min(24, (band - 10) / yis.length - gap));
    const y = v => T + plotH - sc.at(v) * plotH;
    let s = yAxis(sc, y, L, W - 8);
    data.forEach((r, j) => {
      const cx = L + band * j + band / 2, groupW = yis.length * (barW + gap) - gap;
      yis.forEach((i, k) => {
        const v = Number(r[i]) || 0, x = cx - groupW / 2 + k * (barW + gap);
        s += `<path class="viz-mark" fill="${SERIES[k]}" d="${v >= 0 ? roundedTop(x, y(v), barW, y(0) - y(v)) : roundedBottom(x, y(0), barW, y(v) - y(0))}"/>`;
      });
      s += `<rect class="viz-hit" x="${L + band * j}" y="${T}" width="${band}" height="${plotH}" data-tip="${tipAttr(r, xi, yis, columns)}"/>`;
      if (data.length <= 14 || j % Math.ceil(data.length / 14) === 0) s += `<text class="viz-axis" x="${cx}" y="${H - 14}" text-anchor="middle">${esc(label(r[xi]).slice(0, 12))}</text>`;
    });
    if (data.length <= 8 && yis.length === 1) data.forEach((r, j) => { const v = Number(r[yis[0]]) || 0; s += `<text class="viz-val" x="${L + band * j + band / 2}" y="${v >= 0 ? y(v) - 5 : y(v) + 13}" text-anchor="middle">${fmt(v)}</text>`; });
    return `<svg class="viz-svg" viewBox="0 0 ${W} ${H}" role="img">${s}</svg>`;
  }

  function hbars(data, xi, yis, sc, columns, W) {
    const rowH = yis.length > 1 ? 30 : 24, L = W < 600 ? 110 : 150, R = 60, T = 6, H = T + data.length * rowH + 22, plotW = W - L - R;
    const barH = Math.max(6, (rowH - 8) / yis.length - 2);
    let s = sc.ticks.map(t => { const x = L + sc.at(t) * plotW; return `<line class="viz-grid" x1="${x}" x2="${x}" y1="${T}" y2="${H - 18}"/><text class="viz-axis" x="${x}" y="${H - 4}" text-anchor="middle">${fmt(t)}</text>`; }).join('');
    data.forEach((r, j) => {
      const y0 = T + j * rowH;
      s += `<text class="viz-axis viz-cat" x="${L - 8}" y="${y0 + rowH / 2 + 4}" text-anchor="end">${esc(short(label(r[xi]), W < 600 ? 16 : 22))}</text>`;
      yis.forEach((i, k) => {
        const v = Number(r[i]) || 0, w = sc.at(v) * plotW, y = y0 + 4 + k * (barH + 2);
        s += `<path class="viz-mark" fill="${SERIES[k]}" d="${roundedRight(L, y, w, barH)}"/>`;
        if (yis.length === 1) s += `<text class="viz-val" x="${L + w + 6}" y="${y + barH / 2 + 4}">${fmt(v)}</text>`;
      });
      s += `<rect class="viz-hit" x="0" y="${y0}" width="${W}" height="${rowH}" data-tip="${tipAttr(r, xi, yis, columns)}"/>`;
    });
    return `<svg class="viz-svg" viewBox="0 0 ${W} ${H}" role="img">${s}</svg>`;
  }

  function line(data, xi, yis, sc, columns, W) {
    const H = W < 600 ? 220 : 260, L = 52, B = 34, T = 14, plotH = H - B - T, plotW = W - L - 16;
    const step = data.length > 1 ? plotW / (data.length - 1) : 0;
    const px = j => L + step * j, y = v => T + plotH - sc.at(v) * plotH;
    let s = yAxis(sc, y, L, W - 16);
    yis.forEach((i, k) => {
      s += `<polyline class="viz-line" stroke="${SERIES[k]}" points="${data.map((r, j) => (r[i] == null ? '' : `${px(j)},${y(r[i])}`)).join(' ')}"/>`;
      if (data.length <= 24) data.forEach((r, j) => { if (r[i] != null) s += `<circle class="viz-dot" cx="${px(j)}" cy="${y(r[i])}" r="4" fill="${SERIES[k]}"/>`; });
    });
    const widest = Math.max(...data.map(r => Math.min(10, label(r[xi]).length))) * 6.5 + 14, every = Math.max(1, Math.ceil(data.length / Math.max(2, Math.floor(plotW / widest))));
    data.forEach((r, j) => {
      if (j % every === 0) s += `<text class="viz-axis" x="${px(j)}" y="${H - 14}" text-anchor="middle">${esc(label(r[xi]).slice(0, 10))}</text>`;
      s += `<rect class="viz-hit" x="${px(j) - Math.max(step, 12) / 2}" y="${T}" width="${Math.max(step, 12)}" height="${plotH}" data-tip="${tipAttr(r, xi, yis, columns)}" data-cross="${px(j)}"/>`;
    });
    return `<svg class="viz-svg" viewBox="0 0 ${W} ${H}" role="img">${s}<line class="viz-cross" x1="0" x2="0" y1="${T}" y2="${T + plotH}" hidden/></svg>`;
  }

  // Shares of a whole: at most 7 parts and "Other"; every part named with its share beside the ring.
  function pie(rows, xi, yi, columns, W) {
    const all = rows.map(r => [label(r[xi]), Math.max(0, Number(r[yi]) || 0)]).sort((a, b) => b[1] - a[1]);
    const parts = all.length > 8 ? [...all.slice(0, 7), ['Other', all.slice(7).reduce((s, p) => s + p[1], 0)]] : all;
    const total = parts.reduce((s, p) => s + p[1], 0) || 1, H = Math.max(220, parts.length * 24 + 24), R = 92, r0 = 54, cx = 120, cy = H / 2;
    let a = -Math.PI / 2, s = '';
    parts.forEach(([name, v], k) => {
      const share = v / total, b = a + share * 2 * Math.PI, big = b - a > Math.PI ? 1 : 0, p = (r, t) => `${(cx + r * Math.cos(t)).toFixed(2)},${(cy + r * Math.sin(t)).toFixed(2)}`;
      const d = share > 0.9999 ? `M${p(R, a)}A${R},${R} 0 1 1 ${p(R, a + Math.PI)}A${R},${R} 0 1 1 ${p(R, a)}ZM${p(r0, a)}A${r0},${r0} 0 1 0 ${p(r0, a + Math.PI)}A${r0},${r0} 0 1 0 ${p(r0, a)}Z`
        : `M${p(R, a)}A${R},${R} 0 ${big} 1 ${p(R, b)}L${p(r0, b)}A${r0},${r0} 0 ${big} 0 ${p(r0, a)}Z`;
      const tip = esc(`${name}\n${pretty(columns[yi])}: ${full(v)}\n${(share * 100).toFixed(1)}% of the total`);
      if (v > 0) s += `<path class="viz-slice viz-hit" style="fill:${SERIES[k]}" d="${d}" data-tip="${tip}"/>`;
      const y = cy - (parts.length * 24) / 2 + k * 24 + 12;
      s += `<rect class="viz-mark" x="${cx + R + 40}" y="${y - 6}" width="11" height="11" rx="3" fill="${SERIES[k]}"/><text class="viz-name" x="${cx + R + 58}" y="${y + 4}">${esc(short(name, 24))}</text>`
        + `<text class="viz-val" x="${Math.min(W - 10, 560)}" y="${y + 4}" text-anchor="end">${(share * 100).toFixed(share < 0.1 ? 1 : 0)}% · ${fmt(v)}</text>`;
      a = b;
    });
    return `<svg class="viz-svg" viewBox="0 0 ${W} ${H}" role="img">${s}<text class="viz-total" x="${cx}" y="${cy + 2}" text-anchor="middle">${fmt(total)}</text><text class="viz-axis" x="${cx}" y="${cy + 17}" text-anchor="middle">total</text></svg>`;
  }

  function scatter(rows, xi, yi, li, columns, W) {
    const H = 300, L = 56, B = 44, T = 12, plotH = H - B - T, plotW = W - L - 20;
    const span = i => { const v = rows.map(r => Number(r[i])).filter(Number.isFinite), lo = Math.min(...v), hi = Math.max(...v), step = niceMax(((hi - lo) || Math.abs(hi) || 1) / 5);
      const a = Math.floor(lo / step) * step, b = Math.max(Math.ceil(hi / step) * step, a + step), t = []; for (let x = a; x <= b + step / 1e6; x += step) t.push(Number(x.toPrecision(12))); return { t, at: x => (x - a) / (b - a) }; };
    const X = span(xi), Y = span(yi), px = v => L + X.at(v) * plotW, py = v => T + plotH - Y.at(v) * plotH;
    let s = Y.t.map(t => `<line class="viz-grid" x1="${L}" x2="${W - 20}" y1="${py(t)}" y2="${py(t)}"/><text class="viz-axis" x="${L - 6}" y="${py(t) + 4}" text-anchor="end">${fmt(t)}</text>`).join('')
      + X.t.map(t => `<text class="viz-axis" x="${px(t)}" y="${H - 24}" text-anchor="middle">${fmt(t)}</text>`).join('')
      + `<text class="viz-axis" x="${L + plotW / 2}" y="${H - 6}" text-anchor="middle">${esc(pretty(columns[xi]))} →</text><text class="viz-axis" x="${L}" y="${T - 2}">↑ ${esc(pretty(columns[yi]))}</text>`;
    rows.forEach(r => {
      if (!Number.isFinite(Number(r[xi])) || !Number.isFinite(Number(r[yi])) || r[xi] == null || r[yi] == null) return;
      const tip = esc(`${li >= 0 ? label(r[li]) : 'Point'}\n${pretty(columns[xi])}: ${full(r[xi])}\n${pretty(columns[yi])}: ${full(r[yi])}`);
      s += `<circle class="viz-dot" cx="${px(r[xi])}" cy="${py(r[yi])}" r="5" fill="${SERIES[0]}"/><circle class="viz-hit" cx="${px(r[xi])}" cy="${py(r[yi])}" r="11" data-tip="${tip}"/>`;
    });
    return `<svg class="viz-svg" viewBox="0 0 ${W} ${H}" role="img">${s}</svg>`;
  }

  // ------------------------------------------------------------ networks and diagrams (nodes can be dragged)
  const short = (s, n) => (String(s).length > n ? `${String(s).slice(0, n - 1)}…` : String(s));
  let drawn = 0;
  function link(a, b, boxes) {
    if (!boxes) return { d: `M${a.x},${a.y}L${b.x},${b.y}`, mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2 };
    const down = b.y - a.y > a.h, up = a.y - b.y > a.h, side = b.x >= a.x ? 1 : -1;
    if (down || up) {
      const k = down ? 1 : -1, y1 = a.y + k * a.h / 2, y2 = b.y - k * (b.h / 2 + 2), m = (y1 + y2) / 2;
      return { d: `M${a.x},${y1}C${a.x},${m} ${b.x},${m} ${b.x},${y2}`, mx: (a.x + b.x) / 2, my: m };
    }
    const x1 = a.x + side * a.w / 2, x2 = b.x - side * (b.w / 2 + 2);
    return { d: `M${x1},${a.y}L${x2},${b.y}`, mx: (x1 + x2) / 2, my: (a.y + b.y) / 2 - 6 };
  }
  const edgeSvg = (e, k, nodes, boxes, id) => {
    const p = link(nodes[e.a], nodes[e.b], boxes);
    return `<g class="viz-edge" data-e="${k}"><path d="${p.d}" stroke-width="${e.w || 1.5}" ${boxes ? `marker-end="url(#viz-arrow-${id})"` : ''}/>${e.label ? `<text class="viz-axis" x="${p.mx}" y="${p.my + 4}" text-anchor="middle">${esc(short(e.label, 26))}</text>` : ''}</g>`;
  };
  const graphSvg = (nodes, edges, W, H, boxes, nodeSvg) => {
    const id = ++drawn, data = esc(JSON.stringify({ boxes, W, H, nodes: nodes.map(({ x, y, w, h, r }) => ({ x, y, w, h, r })), edges: edges.map(({ a, b }) => ({ a, b })) }));
    return `<svg class="viz-svg viz-graph" viewBox="0 0 ${W} ${H}" role="img" data-graph="${data}">${boxes ? `<defs><marker id="viz-arrow-${id}" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path class="viz-arrow" d="M0,0L8,4L0,8Z"/></marker></defs>` : ''}`
      + `${edges.map((e, k) => edgeSvg(e, k, nodes, boxes, id)).join('')}${nodes.map((n, i) => `<g class="viz-node" data-n="${i}" transform="translate(${n.x},${n.y})" data-tip="${esc(n.tip)}">${nodeSvg(n)}</g>`).join('')}</svg>`;
  };

  function network(rows, ai, bi, wi, columns, W) {
    if (ai < 0 || bi < 0) return '';
    const index = new Map(), nodes = [], edges = [];
    const node = v => { const k = label(v); if (!index.has(k)) { if (nodes.length >= 60) return -1; index.set(k, nodes.length); nodes.push({ name: k, links: [], total: 0 }); } return index.get(k); };
    const weights = rows.map(r => Math.max(0, Number(r[wi]) || (wi < 0 ? 1 : 0))), top = Math.max(...weights, 1);
    rows.forEach((r, j) => {
      if (r[ai] == null || r[bi] == null) return;
      const a = node(r[ai]), b = node(r[bi]);
      if (a < 0 || b < 0 || a === b) return;
      edges.push({ a, b, w: 1 + 3 * (weights[j] / top) });
      nodes[a].links.push(`→ ${nodes[b].name}${wi >= 0 ? `: ${full(r[wi])}` : ''}`); nodes[b].links.push(`← ${nodes[a].name}${wi >= 0 ? `: ${full(r[wi])}` : ''}`);
    });
    const n = nodes.length, H = Math.max(300, Math.min(520, 220 + n * 9)), area = Math.sqrt((W * H) / Math.max(n, 1)) * 0.62;
    nodes.forEach((p, i) => { const t = (2 * Math.PI * i) / n; p.x = W / 2 + Math.cos(t) * W * 0.3; p.y = H / 2 + Math.sin(t) * H * 0.33; p.r = Math.min(20, 7 + Math.sqrt(p.links.length) * 2.4); });
    for (let heat = W / 8, i = 0; i < 260; i += 1, heat *= 0.982) {        // springs pull what is connected, everything else pushes apart
      nodes.forEach(p => { p.dx = (W / 2 - p.x) * 0.03; p.dy = (H / 2 - p.y) * 0.05; });
      for (let a = 0; a < n; a += 1) for (let b = a + 1; b < n; b += 1) {
        const p = nodes[a], q = nodes[b], dx = p.x - q.x || 0.1, dy = p.y - q.y || 0.1, d = Math.hypot(dx, dy) || 0.1, f = (area * area) / d / d;
        p.dx += dx * f; p.dy += dy * f; q.dx -= dx * f; q.dy -= dy * f;
      }
      edges.forEach(e => { const p = nodes[e.a], q = nodes[e.b], dx = p.x - q.x, dy = p.y - q.y, f = Math.hypot(dx, dy) / area / 2.2; p.dx -= dx * f; p.dy -= dy * f; q.dx += dx * f; q.dy += dy * f; });
      nodes.forEach(p => { const d = Math.hypot(p.dx, p.dy) || 1, m = Math.min(d, heat); p.x = Math.max(60, Math.min(W - 60, p.x + (p.dx / d) * m)); p.y = Math.max(24, Math.min(H - 30, p.y + (p.dy / d) * m)); });
    }
    nodes.forEach(p => { p.tip = `${p.name}\n${p.links.slice(0, 10).join('\n')}${p.links.length > 10 ? `\nand ${p.links.length - 10} more` : ''}`; });
    return graphSvg(nodes, edges, W, H, false, p => `<circle class="viz-dot" r="${p.r}" fill="${SERIES[0]}"/><text class="viz-name" y="${p.r + 13}" text-anchor="middle">${esc(short(p.name, 18))}</text>`);
  }

  function diagram(spec, W) {
    const ids = new Map((spec.nodes || []).map((n, i) => [n.id, i]));
    const nodes = (spec.nodes || []).map(n => ({ name: n.label, group: n.group || '', layer: 0 }));
    const edges = (spec.edges || []).filter(e => ids.has(e.from) && ids.has(e.to)).map(e => ({ a: ids.get(e.from), b: ids.get(e.to), label: e.label }));
    // Rows from top to bottom along the arrows; an arrow that closes a circle does not count.
    const state = nodes.map(() => 0), back = new Set();
    const visit = i => { state[i] = 1; edges.forEach((e, k) => { if (e.a !== i) return; if (state[e.b] === 1) back.add(k); else if (!state[e.b]) visit(e.b); }); state[i] = 2; };
    const entered = new Set(edges.map(e => e.b));
    nodes.forEach((_, i) => { if (!entered.has(i) && !state[i]) visit(i); });
    nodes.forEach((_, i) => { if (!state[i]) visit(i); });
    for (let pass = 0; pass < nodes.length; pass += 1) edges.forEach((e, k) => { if (!back.has(k)) nodes[e.b].layer = Math.max(nodes[e.b].layer, nodes[e.a].layer + 1); });
    const layers = [];
    nodes.forEach((n, i) => { (layers[n.layer] = layers[n.layer] || []).push(i); });
    for (let pass = 0; pass < 6; pass += 1) layers.forEach(row => {               // fewer crossings: a box stands below the middle of what leads to it
      row.forEach((i, k) => { nodes[i].order = nodes[i].order ?? k; });
      const near = i => { const v = edges.filter(e => e.a === i || e.b === i).map(e => { const o = nodes[e.a === i ? e.b : e.a]; return (o.order ?? 0) / Math.max(1, layers[o.layer].length - 1); }); return v.length ? v.reduce((x, y) => x + y, 0) / v.length : 0.5; };
      row.map(i => [near(i), i]).sort((x, y) => x[0] - y[0]).forEach(([, i], k) => { row[k] = i; nodes[i].order = k; });
    });
    const widest = Math.max(...layers.map(r => r.length)), slot = 156, wide = Math.max(W, widest * slot + 20), rowH = 104, H = layers.length * rowH + 4;
    const groups = [...new Set(nodes.map(n => n.group).filter(Boolean))];
    layers.forEach((row, l) => row.forEach((i, k) => {
      const n = nodes[i]; n.w = 136; n.h = n.group ? 48 : 38; n.x = (wide / (row.length + 1)) * (k + 1); n.y = 30 + l * rowH;
      const seen = edges.filter(e => e.a === i || e.b === i).map(e => (e.a === i ? `→ ${nodes[e.b].name}` : `← ${nodes[e.a].name}`) + (e.label ? ` (${e.label})` : ''));
      n.tip = `${n.name}\n${seen.join('\n')}`; n.color = n.group && groups.indexOf(n.group) < SERIES.length ? SERIES[groups.indexOf(n.group)] : 'var(--viz-muted)';
    }));
    return graphSvg(nodes, edges, wide, H, true, n => `<rect class="viz-box" x="${-n.w / 2}" y="${-n.h / 2}" width="${n.w}" height="${n.h}" rx="9"/><rect class="viz-mark" x="${-n.w / 2 + 7}" y="${-n.h / 2 + 9}" width="4" height="${n.h - 18}" rx="2" fill="${n.color}"/>`
      + `<text class="viz-name" y="${n.group ? -1 : 4}" x="4" text-anchor="middle">${esc(short(n.name, 20))}</text>${n.group ? `<text class="viz-axis" y="14" x="4" text-anchor="middle">${esc(short(n.group, 20))}</text>` : ''}`);
  }

  function bindGraph(svg) {
    const g = JSON.parse(svg.dataset.graph), edges = [...svg.querySelectorAll('.viz-edge')];
    const at = e => { const m = svg.getScreenCTM().inverse(); return { x: e.clientX * m.a + m.e, y: e.clientY * m.d + m.f }; };
    svg.querySelectorAll('.viz-node').forEach(el => {
      const i = Number(el.dataset.n), n = g.nodes[i];
      const mine = g.edges.map((e, k) => (e.a === i || e.b === i ? k : -1)).filter(k => k >= 0), near = new Set([i, ...mine.flatMap(k => [g.edges[k].a, g.edges[k].b])]);
      let grip = null;
      const focus = on => { svg.classList.toggle('viz-focus', on); edges.forEach((x, k) => x.classList.toggle('on', on && mine.includes(k))); svg.querySelectorAll('.viz-node').forEach(x => x.classList.toggle('on', on && near.has(Number(x.dataset.n)))); };
      el.addEventListener('mouseenter', () => focus(true));
      el.addEventListener('mouseleave', () => { if (!grip) focus(false); });
      el.addEventListener('pointerdown', e => { const p = at(e); grip = { x: p.x - n.x, y: p.y - n.y }; el.setPointerCapture(e.pointerId); e.preventDefault(); });
      el.addEventListener('pointermove', e => {
        if (!grip) return;
        const p = at(e); n.x = Math.max(20, Math.min(g.W - 20, p.x - grip.x)); n.y = Math.max(16, Math.min(g.H - 16, p.y - grip.y));
        el.setAttribute('transform', `translate(${n.x},${n.y})`);
        mine.forEach(k => { const l = link(g.nodes[g.edges[k].a], g.nodes[g.edges[k].b], g.boxes), t = edges[k].querySelector('text'); edges[k].querySelector('path').setAttribute('d', l.d); if (t) { t.setAttribute('x', l.mx); t.setAttribute('y', l.my + 4); } });
      });
      ['pointerup', 'pointercancel'].forEach(x => el.addEventListener(x, () => { grip = null; focus(false); }));
    });
  }

  const roundedTop = (x, y, w, h) => { const r = Math.min(4, w / 2, h); return h <= 0 ? '' : `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`; };
  const roundedBottom = (x, y, w, h) => { const r = Math.min(4, w / 2, h); return h <= 0 ? '' : `M${x},${y}V${y + h - r}Q${x},${y + h} ${x + r},${y + h}H${x + w - r}Q${x + w},${y + h} ${x + w},${y + h - r}V${y}Z`; };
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
    root.querySelectorAll('.viz-graph').forEach(bindGraph);
    root.querySelectorAll('.viz-hit, .viz-node').forEach(hit => {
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
    const vars = [...SERIES.map(v => v.slice(4, -1)), '--viz-ink', '--viz-muted', '--viz-grid', '--viz-surface'].map(v => `${v}:${style.getPropertyValue(v)}`).join(';');
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    clone.setAttribute('style', vars);
    clone.insertAdjacentHTML('afterbegin', `<style>${VIZ_SVG_CSS}</style><rect width="100%" height="100%" fill="var(--viz-surface)"/>`);
    clone.querySelectorAll('.viz-hit:not(.viz-slice),.viz-cross').forEach(n => n.remove());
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
  const VIZ_SVG_CSS = '.viz-grid{stroke:var(--viz-grid);stroke-width:1}.viz-base{stroke:var(--viz-muted);stroke-width:1}.viz-axis{fill:var(--viz-muted);font:11px system-ui,sans-serif}.viz-val{fill:var(--viz-ink);font:600 11px system-ui,sans-serif}.viz-line{fill:none;stroke-width:2;stroke-linejoin:round}.viz-dot,.viz-slice{stroke:var(--viz-surface);stroke-width:2}.viz-name{fill:var(--viz-ink);font:600 12px system-ui,sans-serif}.viz-total{fill:var(--viz-ink);font:650 20px system-ui,sans-serif}.viz-edge path{fill:none;stroke:var(--viz-muted);opacity:.6}.viz-arrow{fill:var(--viz-muted);opacity:1}.viz-box{fill:var(--viz-surface);stroke:var(--viz-muted)}';

  window.AgentoodleViz = { chart, table, analysisCard, dashboard, bind };
})();
