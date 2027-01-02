// Who is that? One small profile for every agent, the same wherever its name stands (data-who="number or name"): meetings, calendar, chat, lineage, the chart. From there on to everything it did.
(() => {
  const { call, esc } = window.AgentoodleVoice, nice = n => esc((n || '').replace(/_/g, ' '));
  let box = null;
  const shut = () => { box?.remove(); box = null; };
  async function open(who, at) {
    let p; try { p = await call(`/api/v1/structure/people/${encodeURIComponent(who)}`); } catch (e) { shut(); if (e.status === 404 || /no agent/i.test(e.message)) window.AgentoodleUI?.toast?.('This one worked in that job only and is not kept.', 'info'); else window.AgentoodleUI?.toast?.(e.message, 'error'); return; }
    shut(); box = document.createElement('dialog'); box.className = 'who-pop'; box.setAttribute('aria-label', p.name);
    const line = (k, v) => v ? `<div><dt>${k}</dt><dd>${nice(v)}</dd></div>` : '', now = (p.now || []).map(n => typeof n === 'string' ? n : n.title || n.job || '').filter(Boolean);
    box.innerHTML = `<header><button type="button" class="who-face" data-w="face" title="Choose another face" aria-label="Choose another face">${AgentoodleFace.html({ key: p.id, name: p.name, hue: p.hue })}</button><div><h3>${nice(p.name)}</h3><p>${[p.position || p.role, p.department].filter(Boolean).map(nice).join(', ')}</p></div><button type="button" class="x" data-w="x" aria-label="Close">×</button></header>
      <dl>${line('Level', p.level)}${line('Reports to', p.reports_to)}${line('Leads', p.team.join(', '))}${line('Does', p.duties || p.description)}<div><dt>At work on</dt><dd>${now.length ? now.map(nice).join('<br>') : 'nothing now'}</dd></div>${line('Last', p.last?.title)}</dl>
      <footer><button type="button" class="button ghost" data-w="face">Another face</button><button type="button" class="button ghost" data-w="change">Change</button><button type="button" class="button primary" data-w="all">Everything it did</button></footer>`;
    document.body.append(box); box.showModal(); box.addEventListener('close', shut);
    const r = at?.getBoundingClientRect?.(), w = box.offsetWidth, h = box.offsetHeight;
    if (r && innerWidth > 640) Object.assign(box.style, { margin: 0, left: `${Math.max(12, Math.min(r.left, innerWidth - w - 12))}px`, top: `${r.bottom + 8 + h < innerHeight ? r.bottom + 8 : Math.max(12, r.top - h - 8)}px` });
    box.onclick = e => {
      const what = e.target === box ? 'x' : e.target.closest('[data-w]')?.dataset.w; if (!what) return;
      shut(); if (what === 'all') window.openAgentTrace?.(p.id); if (what === 'face') AgentoodleFace.choose(p.id); if (what === 'change') window.AgentoodleStructure?.change(p.id);
    };
  }
  document.addEventListener('click', e => { const b = e.target.closest?.('[data-who]'); if (!b?.dataset.who || ['overseer', 'person'].includes(b.dataset.who)) return; e.preventDefault(); e.stopPropagation(); open(b.dataset.who, b); }, true);
  window.AgentoodleWho = { open };
})();
