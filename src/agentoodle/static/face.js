// One face for everybody, the same wherever somebody is shown (voice/faces.py). A page writes AgentoodleFace.html({ key, name, hue }); the first letter stands there until there is a picture, and again when it does not load.
// A picture is drawn once, by one open window, with Three.js (faces.js) and kept on the server; after that every page only loads a small file, which the browser keeps too.
(() => {
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])), P = '/api/v1/faces', KEPT = 'agentoodle.faces';
  const of = new Map(), named = new Map(), there = new Set(), asked = new Set(), SIZE = 256;
  let looks = null, last = 0, draws = false, maker = null;
  async function call(path, method = 'GET', body) {
    const key = document.getElementById('apiKey')?.value, r = await fetch(path, { method, headers: { 'Content-Type': 'application/json', ...(key ? { 'X-API-Key': key } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) }), data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `HTTP ${r.status}`); return data;
  }
  const bare = n => String(n || '').toLowerCase().replace(/[_\s]+/g, ' ').trim(), hueOf = n => [...String(n || '')].reduce((a, c) => (a * 31 + c.charCodeAt(0)) % 360, 7);
  function take(people) {
    of.clear(); named.clear();
    people.forEach(p => { [p.key, ...(p.also || [])].forEach(k => of.set(k, p)); [...(p.before || []), p.name].forEach(n => { const was = named.get(bare(n)); if (!was || p.here) named.set(bare(n), p); }); });
  }
  const who = (key, name) => of.get(key) || (key ? null : named.get(bare(name))) || null, src = p => `${P}/${p.face}.webp`;
  const picture = p => p?.face && p.drawn ? `<img src="${src(p)}" alt="" width="${SIZE}" height="${SIZE}" decoding="sync" draggable="false">` : '';
  // `key`: number of the agent, "overseer" or "person"; where only a name is known, the name.
  function html({ key, name, hue } = {}, cls = '') {
    const p = key === 'person' ? null : who(key, name);
    if (!p && key !== 'person' && !asked.has(key || name)) { asked.add(key || name); later(); }                    // somebody new
    return `<span class="mr-face ${cls}${p?.drawn && there.has(p.face) ? ' has' : ''}" data-face="${esc(key || '')}" data-face-name="${esc(name || '')}" style="--h:${Number(hue ?? p?.hue ?? hueOf(name))}" aria-hidden="true">${esc(bare(name || p?.name || '?')[0]?.toUpperCase() || '?')}${picture(p)}</span>`;
  }
  function paint() {                                         // what stands on the page already
    document.querySelectorAll('[data-face]').forEach(el => {
      const p = el.dataset.face === 'person' ? null : who(el.dataset.face, el.dataset.faceName), img = el.querySelector('img'), now = p?.face && p.drawn ? src(p) : '';
      if (p?.face && !p.drawn && img) return;                 // the new one is being drawn: the old one stands until then
      if ((img?.getAttribute('src') || '') === now) return;
      img?.remove(); el.classList.toggle('has', !!now && there.has(p.face)); if (now) el.insertAdjacentHTML('beforeend', picture(p));
    });
    document.querySelectorAll('[data-sign]').forEach(el => { const s = sign(el.dataset.sign); if (el.textContent !== s) el.textContent = s; });
  }
  document.addEventListener('load', e => { const f = e.target.parentElement; if (e.target.tagName === 'IMG' && f?.dataset?.face !== undefined) { f.classList.add('has'); there.add(e.target.src.split('/').pop().slice(0, -5)); } }, true);
  document.addEventListener('error', e => { const f = e.target.parentElement; if (e.target.tagName === 'IMG' && f?.dataset?.face !== undefined) { f.classList.remove('has'); e.target.remove(); } }, true);
  const sign = key => of.get(key)?.sign || '';

  const look = () => looks ||= (async () => {
    last = Date.now();
    try { const got = await call(P); take(got.people); try { localStorage.setItem(KEPT, JSON.stringify(got.people.filter(p => p.here))); } catch { /* full */ } paint(); if (got.to_draw.length) drawAll(got.to_draw); } catch { /* the next look */ }
  })().finally(() => { looks = null; });
  let waits = null;
  const later = () => { waits ||= setTimeout(() => { waits = null; look(); }, Math.max(300, 8000 - (Date.now() - last))); };

  // ------------------------------------------------------------------ drawing, one after the other and only while nothing else is to do
  const make = async (parts, size) => { maker ||= import('/static/faces.js'); return (await maker).draw({ ...parts, lashes: parts.looks }, size); };
  const idle = () => new Promise(yes => window.requestIdleCallback ? requestIdleCallback(yes, { timeout: 1500 }) : setTimeout(yes, 60));
  function drawAll(some) {
    if (draws || document.hidden || document.documentElement.dataset.voiceWindow) return; draws = true;
    const work = async () => {
      for (const one of some) {
        await idle(); if (document.hidden) break;
        try { const c = await make(one.parts, SIZE); await call(`${P}/${one.number}`, 'PUT', { picture: c.toDataURL('image/webp', .9) }); of.forEach(p => { if (p.face === one.number) p.drawn = true; }); paint(); } catch (e) { if (/WebGL/i.test(e.message)) break; }
      }
    };
    const once = navigator.locks ? navigator.locks.request('agentoodle-faces', { ifAvailable: true }, lock => lock && work()) : work();
    Promise.resolve(once).catch(() => {}).finally(() => { draws = false; });
  }

  // ------------------------------------------------------------------ another face
  async function choose(key) {
    let got; try { got = await call(`${P}/people/${encodeURIComponent(key)}`); } catch (e) { return window.AgentoodleUI?.toast?.(e.message, 'error'); }
    const d = document.createElement('dialog'), LABEL = { looks: 'Looks like a', skin: 'Skin', hair: 'Hair', colour: 'Colour of the hair', eyes: 'Eyes', beard: 'Beard', glasses: 'Glasses', hat: 'Hat', cap: 'Colour of the hat', headset: 'Headset', top: 'Clothes', mouth: 'Mouth', wide: 'Head', nose: 'Nose', ground: 'Background' };
    let now = { ...(got.now || got.others[0]) }, turn = 0;
    d.className = 'st-dialog fc-dialog'; d.setAttribute('aria-label', `A face for ${got.name}`);
    d.innerHTML = `<form method="dialog"><h3>A face for ${esc(got.name.replace(/_/g, ' '))}</h3><div class="fc-top"><div class="fc-now" aria-hidden="true"></div><div class="fc-some" role="group" aria-label="Other faces"></div></div>
      <button type="button" class="small-button" data-fc="more">Show six others</button><details><summary>Change single things</summary><div class="fc-parts">${Object.entries(got.parts).map(([k, v]) => `<label>${LABEL[k] || k}<select data-fc-part="${esc(k)}">${Object.keys(v).map(n => `<option>${esc(n)}</option>`).join('')}</select></label>`).join('')}</div></details>
      <p class="st-wrong" role="alert"></p><footer><span></span><button type="button" class="button ghost" data-fc="no">Cancel</button><button type="submit" class="button primary">Use this face</button></footer></form>`;
    document.body.append(d); d.showModal(); d.addEventListener('close', () => d.remove());
    const at = s => d.querySelector(s), put = async (el, parts) => { try { const c = await make(parts, 220); el.replaceChildren(c); } catch { el.textContent = 'This browser cannot draw it.'; } };
    const show = () => { const t = ++turn; d.querySelectorAll('[data-fc-part]').forEach(s => { s.value = Object.entries(got.parts[s.dataset.fcPart]).find(([, v]) => v === now[s.dataset.fcPart])?.[0] ?? s.value; }); setTimeout(() => t === turn && put(at('.fc-now'), now)); };
    const offer = async () => { const box = at('.fc-some'); box.innerHTML = got.others.map((_, i) => `<button type="button" data-fc-one="${i}" aria-label="Face ${i + 1}"></button>`).join(''); for (const [i, f] of got.others.entries()) { await new Promise(r => setTimeout(r)); if (!d.isConnected) return; const b = box.querySelector(`[data-fc-one="${i}"]`); if (b) await put(b, f); } };
    d.onclick = async e => {
      const b = e.target.closest('button'); if (!b) return;
      if (b.dataset.fc === 'no') d.close();
      else if (b.dataset.fc === 'more') { b.disabled = true; try { got.others = (await call(`${P}/people/${encodeURIComponent(key)}`)).others; await offer(); } catch (x) { at('.st-wrong').textContent = x.message; } b.disabled = false; }
      else if (b.dataset.fcOne) { now = { ...got.others[b.dataset.fcOne] }; d.querySelectorAll('[data-fc-one]').forEach(x => x.classList.toggle('on', x === b)); show(); }
    };
    d.onchange = e => { const k = e.target.dataset.fcPart; if (!k) return; now = { ...now, [k]: got.parts[k][e.target.value] }; if (k === 'looks' && now.looks) now.beard = 'none'; if (k === 'hat' && now.hat !== 'none') now.headset = false; if (k === 'headset' && now.headset) now.hat = 'none'; show(); };
    d.querySelector('form').onsubmit = async e => {
      e.preventDefault(); const b = e.submitter; b.disabled = true;
      try { await call(`/api/v1/voice/people/${encodeURIComponent(key)}`, 'PUT', { face: now }); d.close(); await look(); } catch (x) { at('.st-wrong').textContent = x.message; b.disabled = false; }
    };
    show(); offer();
  }

  try { take(JSON.parse(localStorage.getItem(KEPT)) || []); } catch { /* looked up now */ }
  window.addEventListener('agentoodle:live', e => { if (e.detail?.k === 'faces') look(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && Date.now() - last > 60000) look(); });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', look); else look();
  window.AgentoodleFace = { html, look, choose, sign, known: (key, name) => !!who(key, name)?.face };
})();
