/* Ambient Theme Engine + Appearance studio (UI only; saved in this browser).
   VISUAL layer: #ambient — a layered landscape (sky, sun/moon, mountains, mist, pines, clouds, stars) per moment of day.
   INTERFACE layer: CSS variables on <html> (premium.css).  MOTION layer: data-motion, gentle parallax, transitions.
   Studio: themes with live previews, palettes, typography, background, layout, identity, undo/redo, saved designs. */
(() => {
  const KEY = 'agentoodle.appearance.v2';
  const MOMENTS = [['midnight', 0], ['sunrise', 5], ['morning', 7], ['afternoon', 11], ['golden', 16], ['sunset', 18], ['dusk', 19.5], ['night', 21]];
  const LIGHT = new Set(['sunrise', 'morning', 'afternoon', 'golden', 'sunset']);
  const LABEL = { sunrise: 'Sunrise', morning: 'Morning', afternoon: 'Afternoon', golden: 'Evening', sunset: 'Sunset',
                  dusk: 'Dusk', night: 'Night', midnight: 'Midnight' };
  // sky top, sky bottom, sun/moon, glow, 4 mountain layers (far → near), mist
  const SCENES = {
    sunrise:   ['#f9c9b6', '#fff1d6', '#ffcf7a', '#ffb36b', '#e9b7c4', '#d79bb2', '#b97f9f', '#8f6a8c', '#fff4e6'],
    morning:   ['#bcd8ff', '#eef5ff', '#fff3c4', '#ffe9a0', '#c5d5f3', '#a9bde6', '#8ba3d6', '#6f86bd', '#f3f7ff'],
    afternoon: ['#d9dcfb', '#f6f4ff', '#fff6dc', '#ffe6f0', '#d7d3f5', '#bdb6ec', '#a198dc', '#8379c4', '#faf8ff'],
    golden:    ['#ffc59a', '#ffe9d2', '#ffd27a', '#ffb25c', '#f0b59a', '#d99784', '#b97a78', '#8d6070', '#fff0e2'],
    sunset:    ['#f6a59b', '#ffd7b8', '#ffb26b', '#ff8f6b', '#e39aa6', '#c27c98', '#9a648a', '#6c4d78', '#ffe2d6'],
    dusk:      ['#6e5a9a', '#d79ab6', '#ffc3a0', '#f2a1b6', '#8c6fa6', '#6f5893', '#53457b', '#3b3363', '#e7c6dc'],
    night:     ['#141c46', '#2c2f6a', '#eef1ff', '#9fb0ff', '#28306a', '#212859', '#1a2049', '#131838', '#3a4180'],
    midnight:  ['#06080f', '#141a2c', '#d9e0f6', '#7c8bd0', '#161c2e', '#121726', '#0e121e', '#0a0d16', '#1c2236'],
  };
  const PALETTES = {
    Lavender: ['#7a5cf2', '#5a8cf5'], Ocean: ['#2f7de1', '#14a3b8'], Peach: ['#e8794a', '#d9608b'],
    Mint: ['#12a37a', '#3d8bf0'], Rose: ['#d9508a', '#8b5cf6'], Graphite: ['#3d4566', '#6a7090'],
  };
  const FONTS = {
    System: '"Segoe UI Variable Text", "SF Pro Text", -apple-system, system-ui, "Segoe UI", Roboto, sans-serif',
    Modern: '"Inter", "Segoe UI Variable Text", system-ui, sans-serif',
    Rounded: '"SF Pro Rounded", "Nunito", "Segoe UI Variable Text", system-ui, sans-serif',
    Editorial: '"Iowan Old Style", "Palatino Linotype", Georgia, serif',
  };
  const DEFAULTS = {
    auto: true, theme: 'afternoon', appearance: 'auto', followTz: true, tz: '', schedule: '',
    animated: true, intensity: 'balanced', speed: 'normal', weather: 'none', season: 'auto', background: 'scene', parallax: true,
    palette: 'Lavender', accent: '', font: 'System', fontScale: 1, density: 'comfortable', radius: 14, shadow: 1,
    sidebar: 'shown', sidebarW: 236, owner: '', workspace: 'Agentoodle', logo: '', landing: 'dashboard', designs: {},
  };
  const load = () => { try { return { ...DEFAULTS, ...(JSON.parse(localStorage.getItem(KEY) || localStorage.getItem('agentoodle.appearance.v1') || '{}')) }; } catch { return { ...DEFAULTS }; } };
  let s = load();
  if (s.landing === 'home') s.landing = 'dashboard';
  const undo = [], redo = [];
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(s)); } catch { /* private mode */ } };
  const change = mut => { undo.push(JSON.stringify(s)); if (undo.length > 60) undo.shift(); redo.length = 0; mut(); save(); apply(); };
  const root = document.documentElement;

  function hourNow() {
    try { if (!s.followTz && s.tz) return +new Intl.DateTimeFormat('en-GB', { hour: 'numeric', hourCycle: 'h23', timeZone: s.tz }).format(new Date()); } catch { /* local */ }
    const d = new Date(); return d.getHours() + d.getMinutes() / 60;
  }
  function momentFor(h) {
    let table = MOMENTS;
    if (s.schedule) {
      const c = s.schedule.split(',').map(x => x.split(':')).filter(p => LABEL[p[1]?.trim()]).map(p => [p[1].trim(), +p[0]]);
      if (c.length) table = c.sort((a, b) => a[1] - b[1]);
    }
    let pick = table[table.length - 1][0];
    for (const [name, start] of table) if (h >= start) pick = name;
    return pick;
  }
  function currentTheme() {
    if (s.appearance === 'light' && !s.auto) return LIGHT.has(s.theme) ? s.theme : 'afternoon';
    if (s.appearance === 'dark' && !s.auto) return LIGHT.has(s.theme) ? 'night' : s.theme;
    if (s.appearance === 'system') return matchMedia('(prefers-color-scheme: dark)').matches ? 'night' : 'afternoon';
    return s.auto ? momentFor(hourNow()) : s.theme;
  }
  function season() {
    if (s.season !== 'auto') return s.season;
    return ['winter', 'winter', 'spring', 'spring', 'spring', 'summer', 'summer', 'summer', 'autumn', 'autumn', 'autumn', 'winter'][new Date().getMonth()];
  }

  /** The landscape for a moment, as SVG (page backdrop, dashboard hero and theme previews). */
  function scene(theme, { w = 1440, h = 520, id = 'sc', orbX = 0.7, orbY = 0.42, stars = null } = {}) {
    const [top, bottom, orb, glow, m1, m2, m3, m4, mist] = SCENES[theme] || SCENES.afternoon;
    const night = !LIGHT.has(theme), ox = w * orbX, oy = h * orbY, r = night ? h * .055 : h * .075;
    const starN = stars ?? (theme === 'midnight' ? 70 : theme === 'night' ? 55 : theme === 'dusk' ? 18 : 0);
    let seed = 7; const rnd = () => (seed = (seed * 9301 + 49297) % 233280) / 233280;
    const st = Array.from({ length: starN }, () => `<circle class="st" cx="${(rnd() * w).toFixed(0)}" cy="${(rnd() * h * .5).toFixed(0)}" r="${(rnd() * 1.3 + .3).toFixed(2)}" style="animation-delay:-${(rnd() * 5).toFixed(1)}s"/>`).join('');
    const ridge = (base, amp, seedK, smooth) => {
      seed = seedK; let d = `M0 ${h} L0 ${base}`, x = 0;
      while (x < w) { const nx = x + w / smooth * (0.6 + rnd() * .8); const py = base - amp * (0.3 + rnd() * .7); d += ` Q ${((x + nx) / 2).toFixed(0)} ${py.toFixed(0)} ${Math.min(nx, w).toFixed(0)} ${(base - amp * rnd() * .4).toFixed(0)}`; x = nx; }
      return d + ` L${w} ${h} Z`;
    };
    seed = 99;
    const pines = Array.from({ length: 26 }, (_, i) => { const x = (i / 26) * w + rnd() * 30, hh = h * (.05 + rnd() * .07), y = h * .95 - rnd() * h * .04;
      return `<path d="M${x.toFixed(0)} ${(y - hh).toFixed(0)} l${(hh * .28).toFixed(0)} ${hh.toFixed(0)} h-${(hh * .56).toFixed(0)}z"/>`; }).join('');
    return `<svg class="scene" viewBox="0 0 ${w} ${h}" preserveAspectRatio="xMidYMax slice" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
      <defs><linearGradient id="${id}s" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${top}"/><stop offset="1" stop-color="${bottom}"/></linearGradient>
        <radialGradient id="${id}g"><stop offset="0" stop-color="${glow}" stop-opacity=".75"/><stop offset="1" stop-color="${glow}" stop-opacity="0"/></radialGradient>
        <linearGradient id="${id}m" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${mist}" stop-opacity="0"/><stop offset="1" stop-color="${mist}" stop-opacity=".85"/></linearGradient></defs>
      <rect width="${w}" height="${h}" fill="url(#${id}s)"/>
      <g class="stars">${st}</g>
      <circle cx="${ox}" cy="${oy}" r="${r * 4.2}" fill="url(#${id}g)"/>
      <circle class="orb" cx="${ox}" cy="${oy}" r="${r}" fill="${orb}"/>
      ${night ? `<circle cx="${ox + r * .35}" cy="${oy - r * .2}" r="${r * .9}" fill="${top}" opacity=".85"/>` : ''}
      <g class="layer l1" fill="${m1}"><path d="${ridge(h * .62, h * .2, 11, 5)}"/></g>
      <rect y="${h * .45}" width="${w}" height="${h * .3}" fill="url(#${id}m)" opacity=".5"/>
      <g class="layer l2" fill="${m2}"><path d="${ridge(h * .72, h * .18, 23, 7)}"/></g>
      <g class="layer l3" fill="${m3}"><path d="${ridge(h * .82, h * .14, 37, 9)}"/></g>
      <rect y="${h * .66}" width="${w}" height="${h * .2}" fill="url(#${id}m)" opacity=".55"/>
      <g class="layer l4" fill="${m4}"><path d="${ridge(h * .93, h * .07, 51, 12)}"/>${pines}</g>
    </svg>`;
  }

  function buildLayer() {
    let el = document.getElementById('ambient');
    if (!el) { el = document.createElement('div'); el.id = 'ambient'; el.setAttribute('aria-hidden', 'true'); document.body.prepend(el); }
    const theme = root.dataset.theme;
    const h = hourNow(), day = LIGHT.has(theme), t = day ? Math.min(1, Math.max(0, (h - 5) / 14)) : ((h + 24 - 19) % 24) / 11;
    const clouds = LIGHT.has(theme) || theme === 'dusk'
      ? Array.from({ length: 4 }, (_, i) => `<div class="cloud" style="top:${8 + i * 7}%;--cloud-s:${160 + i * 40}s;animation-delay:-${i * 37}s;left:${i * 24}vw"></div>`).join('') : '';
    el.innerHTML = `<div class="amb-scene">${scene(theme, { id: 'bg', orbX: .08 + t * .84, orbY: .18 + Math.pow((t - .5) * 2, 2) * .3 })}</div>
      <div class="clouds">${clouds}</div><div class="weather"></div><div class="amb-veil"></div>`;
  }

  function apply() {
    const theme = currentTheme();
    const sceneChanged = root.dataset.theme !== theme;
    root.dataset.theme = theme;
    root.dataset.tone = LIGHT.has(theme) ? 'light' : 'dark';
    root.dataset.ambient = s.intensity;
    root.dataset.bg = s.background;
    root.dataset.motion = s.animated && !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'on' : 'off';
    root.dataset.season = season();
    root.dataset.sidebar = s.sidebar;
    const set = (k, v) => root.style.setProperty(k, v);
    set('--theme-speed', { slow: '3s', normal: '1.2s', instant: '0s' }[s.speed] || '1.2s');
    set('--density', { compact: .8, comfortable: 1, spacious: 1.22 }[s.density] || 1);
    set('--font-scale', s.fontScale);
    set('--font', FONTS[s.font] || FONTS.System);
    set('--shadow-k', s.shadow);
    set('--r', `${s.radius}px`); set('--r-lg', `${Math.round(s.radius * 1.3)}px`); set('--r-sm', `${Math.max(6, Math.round(s.radius * .62))}px`);
    set('--sidebar-user-w', `${s.sidebarW}px`);
    const [a1, a2] = s.accent ? [s.accent, s.accent] : (PALETTES[s.palette] || PALETTES.Lavender);
    set('--accent', a1); set('--accent-2', a2);
    if ((sceneChanged || !document.querySelector('#ambient .scene')) && document.body) buildLayer();
    const w = document.querySelector('#ambient .weather');
    if (w) w.className = 'weather ' + (s.weather === 'rainy' ? 'rain' : s.weather === 'snowy' ? 'snow' : '');
    const brand = document.querySelector('.brand strong'); if (brand && s.workspace) brand.textContent = s.workspace;
    const logo = document.querySelector('.brand img'); if (logo) logo.src = s.logo || '/static/agentoodle-logo.png';
    document.dispatchEvent(new CustomEvent('agentoodle:appearance', { detail: { ...s, theme } }));
  }

  // gentle parallax: far mountains move less than near ones
  let raf = 0;
  addEventListener('pointermove', e => {
    if (!s.parallax || root.dataset.motion !== 'on' || raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      const dx = e.clientX / innerWidth - .5, dy = e.clientY / innerHeight - .5;
      document.querySelectorAll('.scene .layer').forEach(g => { const i = +g.classList[1].slice(1); g.style.transform = `translate(${(-dx * i * 6).toFixed(1)}px, ${(-dy * i * 2).toFixed(1)}px)`; });
    });
  }, { passive: true });

  // ---------------------------------------------------------------- studio panel
  let tab = 'Themes';
  function panelHtml() {
    const opt = (v, cur, label) => `<option value="${v}" ${v === cur ? 'selected' : ''}>${label || v}</option>`;
    const seg = (k, vals) => `<div class="amb-seg">${vals.map(([v, l]) => `<button type="button" data-set="${k}" data-v="${v}" aria-pressed="${String(s[k]) === String(v)}">${l}</button>`).join('')}</div>`;
    const row = (label, ctl) => `<div class="amb-row"><span>${label}</span>${ctl}</div>`;
    const tabs = ['Themes', 'Colours', 'Type', 'Layout', 'Background', 'You', 'Designs'];
    const cur = currentTheme();
    const body = {
      Themes: `${row('Appearance', seg('appearance', [['auto', 'Auto'], ['light', 'Light'], ['dark', 'Dark'], ['system', 'System']]))}
        ${row('Follow the time of day', `<input type="checkbox" data-k="auto" ${s.auto ? 'checked' : ''}>`)}
        <div class="amb-previews">${Object.keys(LABEL).map(k => `<button type="button" class="amb-prev ${k === cur ? 'on' : ''}" data-theme-pick="${k}">
          ${scene(k, { w: 240, h: 120, id: 'p' + k, orbX: .7, orbY: .38, stars: k === 'night' || k === 'midnight' ? 14 : 0 })}<span>${LABEL[k]}</span></button>`).join('')}</div>
        ${row('Time zone', `<select data-k="tz"><option value="">This computer</option>${(Intl.supportedValuesOf ? Intl.supportedValuesOf('timeZone') : []).map(z => opt(z, s.tz)).join('')}</select>`)}
        ${row('Follow that time zone', `<input type="checkbox" data-k="followTz" ${!s.followTz ? '' : 'checked'}>`)}
        ${row('<span title="hour:theme, e.g. 6:sunrise,9:morning,13:afternoon,17:golden,18:sunset,20:dusk,22:night">Custom schedule</span>', `<input type="text" data-k="schedule" value="${s.schedule}" placeholder="6:sunrise,9:morning,…">`)}
        ${row('Transition', seg('speed', [['slow', 'Slow'], ['normal', 'Normal'], ['instant', 'Instant']]))}`,
      Colours: `<div class="amb-pals">${Object.entries(PALETTES).map(([n, [a, b]]) => `<button type="button" data-palette="${n}" class="${!s.accent && s.palette === n ? 'on' : ''}"><i style="background:linear-gradient(135deg,${a},${b})"></i>${n}</button>`).join('')}</div>
        ${row('Custom accent', `<span class="amb-inline"><input type="color" data-k="accent" value="${s.accent || '#7a5cf2'}"><button type="button" class="amb-link" data-clear-accent>Use palette</button></span>`)}`,
      Type: `${row('Typeface', `<select data-k="font">${Object.keys(FONTS).map(f => opt(f, s.font)).join('')}</select>`)}
        ${row('Text size', `<input type="range" min=".85" max="1.25" step=".05" data-k="fontScale" value="${s.fontScale}">`)}
        <p class="amb-sample"><b>Good evening — your agents are productive.</b><br>The quick brown fox jumps over the lazy dog. 0123456789</p>`,
      Layout: `${row('Density', seg('density', [['compact', 'Compact'], ['comfortable', 'Comfortable'], ['spacious', 'Spacious']]))}
        ${row('Corner radius', `<input type="range" min="4" max="24" data-k="radius" value="${s.radius}">`)}
        ${row('Shadow', `<input type="range" min="0" max="2" step=".1" data-k="shadow" value="${s.shadow}">`)}
        ${row('Sidebar', seg('sidebar', [['shown', 'Shown'], ['hidden', 'Hidden']]))}
        ${row('Sidebar width', `<input type="range" min="200" max="320" data-k="sidebarW" value="${s.sidebarW}">`)}`,
      Background: `${row('Backdrop', seg('background', [['scene', 'Landscape'], ['soft', 'Soft sky'], ['plain', 'Plain']]))}
        ${row('Intensity', seg('intensity', [['minimal', 'Minimal'], ['balanced', 'Balanced'], ['immersive', 'Immersive']]))}
        ${row('Animation', `<input type="checkbox" data-k="animated" ${s.animated ? 'checked' : ''}>`)}
        ${row('Parallax', `<input type="checkbox" data-k="parallax" ${s.parallax ? 'checked' : ''}>`)}
        ${row('Weather', `<select data-k="weather">${['none', 'sunny', 'cloudy', 'rainy', 'snowy'].map(v => opt(v, s.weather)).join('')}</select>`)}
        ${row('Season', `<select data-k="season">${['auto', 'spring', 'summer', 'autumn', 'winter'].map(v => opt(v, s.season)).join('')}</select>`)}`,
      You: `${row('Your name', `<input type="text" data-k="owner" value="${s.owner || ''}" placeholder="Shown in the greeting">`)}
        ${row('Workspace', `<input type="text" data-k="workspace" value="${s.workspace || ''}">`)}
        ${row('Logo URL', `<input type="text" data-k="logo" value="${s.logo || ''}" placeholder="/static/agentoodle-logo.png">`)}
        ${row('Start page', `<select data-k="landing">${['dashboard', 'home', 'jobs', 'agents', 'knowledge', 'overseer'].map(v => opt(v, s.landing)).join('')}</select>`)}
        <p class="amb-note">Tell agents who you are on the <a href="#/profile">Profile</a> page.</p>`,
      Designs: `<p class="amb-note">Save this look and switch back to it any time.</p>
        <div class="amb-inline"><input type="text" id="ambDesignName" placeholder="Design name"><button type="button" class="button primary small" data-design-save>Save</button></div>
        <ul class="amb-designs">${Object.keys(s.designs || {}).map(n => `<li><button type="button" class="amb-link" data-design-load="${n}">${n}</button><button type="button" class="amb-x" data-design-del="${n}" aria-label="Delete">×</button></li>`).join('') || '<li class="amb-note">No saved designs yet.</li>'}</ul>`,
    }[tab];
    return `<header class="amb-head"><b>Appearance</b><span class="amb-tools">
        <button type="button" data-amb-undo title="Undo (Ctrl+Z)" ${undo.length ? '' : 'disabled'}>↶</button><button type="button" data-amb-redo title="Redo (Ctrl+Y)" ${redo.length ? '' : 'disabled'}>↷</button>
        <button type="button" data-amb-close aria-label="Close">×</button></span></header>
      <nav class="amb-tabs">${tabs.map(t => `<button type="button" data-tab="${t}" class="${t === tab ? 'on' : ''}">${t}</button>`).join('')}</nav>
      <div class="amb-body">${body}</div>
      <footer class="amb-foot"><button type="button" class="amb-link" data-amb-reset>Reset to default</button><span>Changes apply live</span></footer>`;
  }
  function openPanel() {
    let p = document.getElementById('ambPanel');
    if (!p) { p = document.createElement('div'); p.id = 'ambPanel'; p.className = 'amb-panel'; p.setAttribute('role', 'dialog'); p.setAttribute('aria-label', 'Appearance'); document.body.append(p); }
    p.innerHTML = panelHtml(); p.hidden = false;
    const re = () => openPanel();
    p.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { tab = b.dataset.tab; re(); });
    p.querySelectorAll('[data-k]').forEach(el => el.addEventListener(el.type === 'text' ? 'change' : 'input', () => {
      const k = el.dataset.k;
      change(() => { s[k] = el.type === 'checkbox' ? el.checked : el.type === 'range' ? +el.value : el.value; });
      if (el.type === 'checkbox' || el.tagName === 'SELECT') re();
    }));
    p.querySelectorAll('[data-set]').forEach(b => b.onclick = () => { change(() => { s[b.dataset.set] = b.dataset.v; if (b.dataset.set === 'appearance') s.auto = b.dataset.v === 'auto'; }); re(); });
    p.querySelectorAll('[data-theme-pick]').forEach(b => b.onclick = () => { change(() => { s.auto = false; s.appearance = 'auto'; s.theme = b.dataset.themePick; }); re(); });
    p.querySelectorAll('[data-palette]').forEach(b => b.onclick = () => { change(() => { s.palette = b.dataset.palette; s.accent = ''; }); re(); });
    p.querySelector('[data-clear-accent]')?.addEventListener('click', () => { change(() => { s.accent = ''; }); re(); });
    p.querySelector('[data-amb-undo]').onclick = () => doUndo(true);
    p.querySelector('[data-amb-redo]').onclick = () => doUndo(false);
    p.querySelector('[data-amb-reset]').onclick = () => { change(() => { s = { ...DEFAULTS, owner: s.owner, designs: s.designs }; }); re(); };
    p.querySelector('[data-amb-close]').onclick = () => { p.hidden = true; };
    p.querySelector('[data-design-save]')?.addEventListener('click', () => {
      const n = p.querySelector('#ambDesignName').value.trim(); if (!n) return;
      const { designs, owner, workspace, logo, ...look } = s; change(() => { s.designs = { ...(s.designs || {}), [n]: look }; }); re(); });
    p.querySelectorAll('[data-design-load]').forEach(b => b.onclick = () => { change(() => { Object.assign(s, s.designs[b.dataset.designLoad]); }); re(); });
    p.querySelectorAll('[data-design-del]').forEach(b => b.onclick = () => { change(() => { const d = { ...s.designs }; delete d[b.dataset.designDel]; s.designs = d; }); re(); });
  }
  function doUndo(back) {
    const from = back ? undo : redo, to = back ? redo : undo;
    if (!from.length) return;
    to.push(JSON.stringify(s)); s = JSON.parse(from.pop()); save(); apply();
    const p = document.getElementById('ambPanel'); if (p && !p.hidden) openPanel();
  }
  addEventListener('keydown', e => {
    const p = document.getElementById('ambPanel');
    if (e.key === 'Escape' && p) p.hidden = true;
    if (p && !p.hidden && (e.ctrlKey || e.metaKey) && !/INPUT|TEXTAREA/.test(document.activeElement?.tagName || '')) {
      if (e.key.toLowerCase() === 'z') { e.preventDefault(); doUndo(!e.shiftKey); }
      if (e.key.toLowerCase() === 'y') { e.preventDefault(); doUndo(false); }
    }
  });
  function addButton() {
    const bar = document.querySelector('.topbar-actions');
    if (!bar || document.getElementById('ambBtn')) return;
    const b = document.createElement('button');
    b.id = 'ambBtn'; b.type = 'button'; b.className = 'amb-btn'; b.title = 'Appearance'; b.setAttribute('aria-label', 'Appearance');
    b.innerHTML = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
    b.onclick = () => { const p = document.getElementById('ambPanel'); if (p && !p.hidden) p.hidden = true; else openPanel(); };
    bar.prepend(b);
  }

  function greeting() {
    const h = new Date().getHours();
    const part = h < 5 ? 'Good night' : h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : h < 22 ? 'Good evening' : 'Good night';
    return s.owner ? `${part}, ${s.owner}` : part;
  }
  window.AgentoodleAppearance = { get: () => ({ ...s }), set: (k, v) => change(() => { s[k] = v; }), open: openPanel, greeting, scene,
    theme: () => root.dataset.theme, label: t => LABEL[t] };

  apply();
  const ready = () => {
    buildLayer(); addButton(); apply();
    fetch('/api/v1/profile').then(r => r.ok ? r.json() : {}).then(p => {
      const n = p && p.name; if (n && typeof n === 'string' && !s.owner) { s.owner = n.split(' ')[0]; save(); apply(); }
    }).catch(() => {});
    if (!location.hash && s.landing) location.hash = '#/' + s.landing;
    matchMedia('(prefers-color-scheme: dark)').addEventListener?.('change', apply);
    setInterval(apply, 60 * 1000);
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready); else ready();
})();
