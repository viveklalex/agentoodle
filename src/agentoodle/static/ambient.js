/* Ambient Theme Engine + Appearance & Personalisation (UI only; stored in this browser).
   Visual layer: #ambient (sky, sun/moon, hills, clouds, stars, optional weather).
   Interface layer: CSS variables on <html> (theme.css).  Motion layer: data-motion + CSS keyframes. */
(() => {
  const KEY = 'agentoodle.appearance.v1';
  const MOMENTS = [   // local hour → theme
    ['midnight', 0], ['sunrise', 5], ['morning', 7], ['afternoon', 12], ['golden', 17], ['dusk', 19], ['night', 21]];
  const LIGHT = new Set(['sunrise', 'morning', 'afternoon', 'golden']);
  const LABEL = { sunrise: '🌅 Sunrise', morning: '☀️ Morning', afternoon: '🌤️ Afternoon', golden: '🌇 Golden hour',
                  dusk: '🌆 Dusk', night: '🌙 Night', midnight: '✨ Midnight' };
  const ACCENTS = ['', '#7a5cf2', '#3d8bf0', '#0e9fb8', '#10a36d', '#e8794a', '#d9608b', '#c27a06'];
  const DEFAULTS = {
    auto: true, theme: 'afternoon', followTz: true, tz: '', schedule: '', // schedule: "6:sunrise,8:morning,..." overrides hours
    animated: true, intensity: 'balanced', speed: 'normal', weather: 'none', season: 'auto',
    accent: '', density: 'comfortable', radius: 12, shadow: 1, fontScale: 1,
    sidebar: 'shown', sidebarW: 248,
    owner: '', workspace: 'Agentoodle', logo: '', landing: 'home',
  };
  let s = { ...DEFAULTS, ...(JSON.parse(localStorage.getItem(KEY) || '{}')) };
  const save = () => localStorage.setItem(KEY, JSON.stringify(s));
  const root = document.documentElement;

  function hourNow() {
    try {
      if (!s.followTz && s.tz) return +new Intl.DateTimeFormat('en-GB', { hour: 'numeric', hourCycle: 'h23', timeZone: s.tz }).format(new Date());
    } catch { /* bad zone: fall back to local */ }
    const d = new Date(); return d.getHours() + d.getMinutes() / 60;
  }
  function momentFor(h) {
    let table = MOMENTS;
    if (s.schedule) {
      const custom = s.schedule.split(',').map(x => x.split(':')).filter(p => LABEL[p[1]?.trim()]).map(p => [p[1].trim(), +p[0]]);
      if (custom.length) table = custom.sort((a, b) => a[1] - b[1]);
    }
    let pick = table[table.length - 1][0];
    for (const [name, start] of table) if (h >= start) pick = name;
    return pick;
  }
  function season() {
    if (s.season !== 'auto') return s.season;
    const m = new Date().getMonth();
    return ['winter', 'winter', 'spring', 'spring', 'spring', 'summer', 'summer', 'summer', 'autumn', 'autumn', 'autumn', 'winter'][m];
  }

  function buildLayer() {
    if (document.getElementById('ambient')) return;
    const el = document.createElement('div');
    el.id = 'ambient'; el.setAttribute('aria-hidden', 'true');
    const clouds = Array.from({ length: 5 }, (_, i) =>
      `<div class="cloud" style="top:${6 + i * 9}%;--cloud-s:${140 + i * 37}s;animation-delay:-${i * 31}s;transform:translateX(${i * 22}vw);opacity:${.5 + (i % 3) * .15}"></div>`).join('');
    el.innerHTML = `<div class="stars"></div><div class="orb"></div><div class="clouds">${clouds}</div><div class="weather"></div>
      <svg class="hills" viewBox="0 0 1440 400" preserveAspectRatio="none">
        <path opacity=".35" d="M0 260 C 220 160 380 220 560 180 C 760 135 900 230 1100 170 C 1260 125 1360 160 1440 150 L1440 400 L0 400Z"/>
        <path opacity=".55" d="M0 320 C 260 250 420 300 640 260 C 860 220 1020 310 1220 270 C 1330 250 1400 262 1440 258 L1440 400 L0 400Z"/>
        <path opacity=".8" d="M0 370 C 300 330 520 360 760 340 C 1000 320 1200 365 1440 345 L1440 400 L0 400Z"/></svg>`;
    document.body.prepend(el);
  }

  function apply() {
    const theme = s.auto ? momentFor(hourNow()) : s.theme;
    root.dataset.theme = theme;
    root.dataset.tone = LIGHT.has(theme) ? 'light' : 'dark';
    root.dataset.ambient = s.intensity;
    root.dataset.motion = s.animated && !matchMedia('(prefers-reduced-motion: reduce)').matches ? 'on' : 'off';
    root.dataset.season = season();
    root.dataset.sidebar = s.sidebar;
    root.style.setProperty('--theme-speed', { slow: '3s', normal: '1.2s', instant: '0s' }[s.speed] || '1.2s');
    root.style.setProperty('--density', { compact: .82, comfortable: 1, spacious: 1.2 }[s.density] || 1);
    root.style.setProperty('--font-scale', s.fontScale);
    root.style.setProperty('--shadow-k', s.shadow);
    root.style.setProperty('--r', `${s.radius}px`);
    root.style.setProperty('--r-lg', `${Math.round(s.radius * 1.35)}px`);
    root.style.setProperty('--r-sm', `${Math.max(4, Math.round(s.radius * .66))}px`);
    root.style.setProperty('--sidebar-user-w', `${s.sidebarW}px`);
    if (s.accent) { root.style.setProperty('--accent', s.accent); } else root.style.removeProperty('--accent');
    // sun/moon position follows the clock: rises left, sets right
    const h = hourNow(), day = LIGHT.has(theme), t = day ? Math.min(1, Math.max(0, (h - 5) / 15)) : ((h + 24 - 19) % 24) / 10;
    root.style.setProperty('--orb-x', `${8 + t * 78}%`);
    root.style.setProperty('--orb-y', `${6 + Math.pow((t - .5) * 2, 2) * 22}%`);
    const w = document.querySelector('#ambient .weather');
    if (w) w.className = 'weather ' + (s.weather === 'rainy' ? 'rain' : s.weather === 'snowy' ? 'snow' : '');
    document.querySelectorAll('#ambient .cloud').forEach((c, i) => { c.style.display = (s.weather === 'sunny' && i > 1) ? 'none' : ''; });
    // identity
    const brand = document.querySelector('.brand strong'); if (brand && s.workspace) brand.textContent = s.workspace;
    const logo = document.querySelector('.brand img'); if (logo) logo.src = s.logo || '/static/agentoodle-logo.png';
    document.dispatchEvent(new CustomEvent('agentoodle:appearance', { detail: { ...s, theme } }));
  }

  // ---------------------------------------------------------------- panel
  function panelHtml() {
    const opt = (v, cur, label) => `<option value="${v}" ${v === cur ? 'selected' : ''}>${label || v}</option>`;
    const tzs = (Intl.supportedValuesOf ? Intl.supportedValuesOf('timeZone') : []).slice(0, 600);
    return `<h3>Appearance</h3><p class="muted" style="font-size:12px">Saved in this browser. Changes apply at once.</p>
    <h4>You & workspace</h4>
    <div class="amb-row"><span>Your name</span><input type="text" data-k="owner" value="${s.owner || ''}" placeholder="e.g. Vivek"></div>
    <div class="amb-row"><span>Workspace name</span><input type="text" data-k="workspace" value="${s.workspace || ''}"></div>
    <div class="amb-row"><span>Logo URL</span><input type="text" data-k="logo" value="${s.logo || ''}" placeholder="/static/agentoodle-logo.png"></div>
    <div class="amb-row"><span>Landing page</span><select data-k="landing">${['home', 'jobs', 'agents', 'overseer', 'knowledge'].map(v => opt(v, s.landing)).join('')}</select></div>
    <h4>Ambient experience</h4>
    <div class="amb-row"><span>Automatic time-based theme</span><input type="checkbox" data-k="auto" ${s.auto ? 'checked' : ''}></div>
    <div class="amb-themes">${Object.keys(LABEL).map(k => `<button type="button" data-theme-pick="${k}" aria-pressed="${!s.auto && s.theme === k}">${LABEL[k]}</button>`).join('')}</div>
    <div class="amb-row"><span>Follow this computer's time zone</span><input type="checkbox" data-k="followTz" ${s.followTz ? 'checked' : ''}></div>
    <div class="amb-row"><span>Time zone</span><select data-k="tz"><option value="">—</option>${tzs.map(z => opt(z, s.tz)).join('')}</select></div>
    <div class="amb-row"><span title="hour:theme pairs, e.g. 6:sunrise,9:morning,13:afternoon,18:golden,20:dusk,22:night">Custom schedule</span><input type="text" data-k="schedule" value="${s.schedule}" placeholder="6:sunrise,9:morning,…"></div>
    <div class="amb-row"><span>Animated background</span><input type="checkbox" data-k="animated" ${s.animated ? 'checked' : ''}></div>
    <div class="amb-row"><span>Ambient intensity</span><select data-k="intensity">${['off', 'minimal', 'balanced', 'immersive'].map(v => opt(v, s.intensity)).join('')}</select></div>
    <div class="amb-row"><span>Transition speed</span><select data-k="speed">${['slow', 'normal', 'instant'].map(v => opt(v, s.speed)).join('')}</select></div>
    <div class="amb-row"><span>Weather look</span><select data-k="weather">${['none', 'sunny', 'cloudy', 'rainy', 'snowy'].map(v => opt(v, s.weather)).join('')}</select></div>
    <div class="amb-row"><span>Season</span><select data-k="season">${['auto', 'spring', 'summer', 'autumn', 'winter'].map(v => opt(v, s.season)).join('')}</select></div>
    <h4>Interface</h4>
    <div class="amb-row"><span>Accent colour</span><span class="amb-swatches">${ACCENTS.map(c => `<button type="button" data-accent="${c}" aria-pressed="${s.accent === c}" title="${c || 'theme default'}" style="background:${c || 'var(--grad)'}"></button>`).join('')}<input type="color" data-k="accent" value="${s.accent || '#7a5cf2'}" style="width:28px;height:24px;border:0;background:none"></span></div>
    <div class="amb-row"><span>Density</span><select data-k="density">${['compact', 'comfortable', 'spacious'].map(v => opt(v, s.density)).join('')}</select></div>
    <div class="amb-row"><span>Corner radius</span><input type="range" min="0" max="24" data-k="radius" value="${s.radius}"></div>
    <div class="amb-row"><span>Shadow intensity</span><input type="range" min="0" max="2" step=".1" data-k="shadow" value="${s.shadow}"></div>
    <div class="amb-row"><span>Text size</span><input type="range" min=".85" max="1.25" step=".05" data-k="fontScale" value="${s.fontScale}"></div>
    <h4>Layout</h4>
    <div class="amb-row"><span>Sidebar</span><select data-k="sidebar">${['shown', 'hidden'].map(v => opt(v, s.sidebar)).join('')}</select></div>
    <div class="amb-row"><span>Sidebar width</span><input type="range" min="200" max="320" data-k="sidebarW" value="${s.sidebarW}"></div>
    <div class="amb-actions"><button type="button" class="button secondary" data-amb-reset>Reset to default</button><button type="button" class="button primary" data-amb-close>Done</button></div>`;
  }
  function openPanel() {
    let p = document.getElementById('ambPanel');
    if (!p) { p = document.createElement('div'); p.id = 'ambPanel'; p.className = 'amb-panel'; p.setAttribute('role', 'dialog'); p.setAttribute('aria-label', 'Appearance'); document.body.append(p); }
    p.innerHTML = panelHtml(); p.hidden = false;
    p.querySelectorAll('[data-k]').forEach(el => el.addEventListener(el.type === 'text' ? 'change' : 'input', () => {
      const k = el.dataset.k;
      s[k] = el.type === 'checkbox' ? el.checked : el.type === 'range' ? +el.value : el.value;
      save(); apply();
      if (k === 'auto') openPanel();
    }));
    p.querySelectorAll('[data-theme-pick]').forEach(b => b.onclick = () => { s.auto = false; s.theme = b.dataset.themePick; save(); apply(); openPanel(); });
    p.querySelectorAll('[data-accent]').forEach(b => b.onclick = () => { s.accent = b.dataset.accent; save(); apply(); openPanel(); });
    p.querySelector('[data-amb-reset]').onclick = () => { s = { ...DEFAULTS, owner: s.owner }; save(); apply(); openPanel(); };
    p.querySelector('[data-amb-close]').onclick = () => { p.hidden = true; };
  }
  function addButton() {
    const bar = document.querySelector('.topbar-actions');
    if (!bar || document.getElementById('ambBtn')) return;
    const b = document.createElement('button');
    b.id = 'ambBtn'; b.type = 'button'; b.className = 'amb-btn'; b.title = 'Appearance'; b.setAttribute('aria-label', 'Appearance');
    b.innerHTML = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg>';
    b.onclick = () => { const p = document.getElementById('ambPanel'); if (p && !p.hidden) p.hidden = true; else openPanel(); };
    bar.prepend(b);
    document.addEventListener('keydown', e => { if (e.key === 'Escape') { const p = document.getElementById('ambPanel'); if (p) p.hidden = true; } });
  }

  window.AgentoodleAppearance = { get: () => ({ ...s }), set: (k, v) => { s[k] = v; save(); apply(); }, open: openPanel, greeting };
  function greeting() {
    const h = new Date().getHours();
    const part = h < 5 ? 'Good night' : h < 12 ? 'Good morning' : h < 17 ? 'Good afternoon' : h < 22 ? 'Good evening' : 'Good night';
    return s.owner ? `${part}, ${s.owner}` : part;
  }

  apply();   // before paint where possible (script is in <head>)
  const ready = () => {
    buildLayer(); addButton(); apply();
    if (!s.owner) fetch('/api/v1/profile').then(r => r.ok ? r.json() : {}).then(p => {   // identity from Memory → Your profile
      const n = (p.values || p.profile || p).name; if (n && typeof n === 'string') { s.owner = n.split(' ')[0]; save(); apply(); }
    }).catch(() => {});
    if (!location.hash && s.landing && s.landing !== 'home') location.hash = '#/' + s.landing;
    setInterval(apply, 60 * 1000);   // the day moves on: re-evaluate every minute
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ready); else ready();
})();
