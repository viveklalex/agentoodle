// Departments, levels and positions of the agents, on the Agents page (core/structure.py): the chart, and changing it by hand. What is said in the chat or by voice shows here within seconds.
(() => {
  const { call, esc } = window.AgentoodleVoice, section = document.getElementById('agentsSection');
  let S = null, unit = '', level = '', drawn = '';
  const said = n => esc((n || '').replace(/_/g, ' ')), by = id => S.people.find(p => p.id === id), dep = id => S.departments.find(d => d.id === id);
  const face = p => `<span class="mr-face small" style="--h:${Number(p.hue ?? [...p.name].reduce((n, c) => (n * 31 + c.charCodeAt(0)) % 360, 7))}" aria-hidden="true">${esc(p.name.replace(/_/g, ' ').trim()[0]?.toUpperCase() || '?')}</span>`;
  const shows = p => (!level || p.level === level);
  const under = id => { const out = new Set([id]); for (let n = 0; n !== out.size;) { n = out.size; S.departments.forEach(d => out.has(d.within) && out.add(d.id)); } return out; };

  function person(p, group, seen) {
    if (seen.has(p.id)) return ''; seen.add(p.id);
    const team = group.filter(x => x.reports_to === p.id && !seen.has(x.id)), boss = p.reports_to && !group.some(x => x.id === p.reports_to) ? by(p.reports_to) : null;
    const tile = `<button type="button" class="st-one${p.now?.length ? ' busy' : ''}${shows(p) ? '' : ' dim'}" data-who="${esc(p.id)}" title="${esc(p.duties || p.description || '')}">${face(p)}<span><b>${said(p.name)}</b><small>${esc(p.position || p.role || '')}${p.level ? ` · ${esc(p.level)}` : ''}</small>${boss ? `<small>reports to ${said(boss.name)}</small>` : ''}${p.now?.length ? `<small class="st-now">${esc(p.now[0].title)}</small>` : ''}</span></button>`;
    return `<li>${tile}${team.length ? `<ul>${team.map(t => person(t, group, seen)).join('')}</ul>` : ''}</li>`;
  }
  const tree = group => { const seen = new Set(), heads = group.filter(p => !group.some(x => x.id === p.reports_to)); return group.length ? `<ul class="st-tree">${heads.map(p => person(p, group, seen)).join('')}</ul>` : '<p class="muted small">Nobody yet.</p>'; };
  function box(d, deep = 0) {
    const group = S.people.filter(p => p.department === d.id), teams = S.departments.filter(x => x.within === d.id);
    return `<section class="st-box${deep ? ' in' : ''}"><header><button type="button" class="st-name" data-st="department" data-id="${esc(d.id)}" title="Change">${esc(d.name)}</button>${S.people.some(p => under(d.id).has(p.department)) ? `<button type="button" class="small-button" data-st="meet" data-id="${esc(d.id)}" title="Choose these for a meeting">Meet</button>` : ''}</header>
      ${d.about ? `<p class="muted small">${esc(d.about)}</p>` : ''}${tree(group)}${teams.map(t => box(t, deep + 1)).join('')}</section>`;
  }
  function draw() {
    let c = document.getElementById('structureCard');
    if (!c) { c = document.createElement('article'); c.className = 'card'; c.id = 'structureCard'; section.insertBefore(c, document.getElementById('agentRegistry').closest('.card')); c.hidden = !!window.AgentoodleMeeting?.shown(); }
    const tops = S.departments.filter(d => unit ? d.id === unit : !d.within), none = S.people.filter(p => !p.department), owner = window.AgentoodleAppearance?.get?.()?.owner || 'You', placed = none.filter(p => p.position || p.reports_to || p.team.length);
    const html = `<header class="card-head"><div><h3>Structure</h3><p>${S.departments.length ? 'Who belongs where, and who reports to whom. Press a name to change it, or say it in Chat or by voice.' : 'Give your agents departments, levels and positions. Say it in Chat or by voice, for example “create a design department with a lead and two workers”, or begin here.'}</p></div>
      <div class="toolbar">${S.departments.length ? `<select data-st-unit aria-label="Department"><option value="">All departments</option>${S.departments.map(d => `<option value="${esc(d.id)}" ${d.id === unit ? 'selected' : ''}>${esc(d.name)}</option>`).join('')}</select>` : ''}${S.levels.length ? `<select data-st-level aria-label="Level"><option value="">All levels</option>${S.levels.map(l => `<option ${l === level ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>` : ''}<button type="button" class="button secondary" data-st="new">New department</button></div></header>
      ${S.departments.length ? `${unit ? '' : `<div class="st-top"><span>${esc(owner)}</span><i></i><span class="st-lead">${esc(S.overseer)}<small>leads everybody</small></span></div>`}<div class="st-boxes">${tops.map(d => box(d)).join('')}</div>
      ${!unit && none.length ? `<details class="st-none" ${placed.length ? 'open' : ''}><summary>In no department (${none.length})</summary>${tree(none)}</details>` : ''}` : ''}`;
    if (html === drawn && c.innerHTML) return; drawn = html; c.innerHTML = html;
  }

  // ------------------------------------------------------------------ changing it
  const send = async departments => { const got = await call('/api/v1/structure', 'POST', { departments }); await look(true); return got; };
  const options = (some, now, first) => `<option value="">${first}</option>${some.map(x => `<option ${x.name === now ? 'selected' : ''}>${esc(x.name)}</option>`).join('')}`;
  function ask(title, inner, done, more = '') {
    const d = document.createElement('dialog'); d.className = 'st-dialog';
    d.innerHTML = `<form method="dialog"><h3>${esc(title)}</h3>${inner}<p class="st-wrong" role="alert"></p><footer>${more}<span></span><button type="button" class="button ghost" data-no>Cancel</button><button type="submit" class="button primary">Save</button></footer></form>`;
    document.body.append(d); d.showModal(); d.addEventListener('close', () => d.remove()); d.querySelector('[data-no]').onclick = () => d.close();
    const f = d.querySelector('form'), go = async work => { const all = [...f.querySelectorAll('button')]; all.forEach(b => b.disabled = true); try { await work(); d.close(); } catch (e) { f.querySelector('.st-wrong').textContent = e.message; all.forEach(b => b.disabled = false); } };
    f.onsubmit = e => { e.preventDefault(); go(() => done(Object.fromEntries(new FormData(f)))); };
    return { d, f, go };
  }
  function department(d) {
    const can = d ? S.departments.filter(x => !under(d.id).has(x.id)) : S.departments;
    const { f, go } = ask(d ? d.name : 'New department', `<label>Name<input name="name" required maxlength="120" value="${esc(d?.name || '')}"></label><label>Responsible for<textarea name="about" rows="2">${esc(d?.about || '')}</textarea></label>
      <label>Part of<select name="within">${options(can, dep(d?.within)?.name, 'nothing, stands by itself')}</select></label>`,
    v => send([d ? { name: d.name, ...(v.name.trim() !== d.name ? { new_name: v.name } : {}), about: v.about, within: v.within } : { name: v.name, about: v.about, within: v.within }]),
    d ? '<button type="button" class="button ghost danger" data-out>Remove</button><button type="button" class="button ghost" data-add>Add somebody</button>' : '');
    if (!d) return;
    f.querySelector('[data-add]').onclick = () => { f.closest('dialog').close(); add(d); };
    f.querySelector('[data-out]').onclick = async () => { if (await AgentoodleUI.confirm(`${d.name} is removed. Its agents stay and can be placed anew.`, { title: 'Remove department', confirmLabel: 'Remove', danger: true })) go(async () => { await call(`/api/v1/structure/departments/${d.id}`, 'DELETE'); unit = ''; await look(true); }); };
  }
  const place = (p, d) => `<label>Department<select name="department">${options(S.departments, d?.name, 'none')}</select></label><label>Position<input name="position" maxlength="120" value="${esc(p?.position || '')}" placeholder="In your own words"></label><label>Level<input name="level" maxlength="80" list="stLevels" value="${esc(p?.level || '')}" placeholder="In your own words"><datalist id="stLevels">${S.levels.map(l => `<option>${esc(l)}</option>`).join('')}</datalist></label>
      <label>Responsible for<textarea name="duties" rows="2">${esc(p?.duties || '')}</textarea></label><label>Reports to<select name="reports_to">${options(S.people.filter(x => x.id !== p?.id), by(p?.reports_to)?.name, esc(S.overseer))}</select></label>`;
  const person_ = p => { const { f } = ask(p.name.replace(/_/g, ' '), `<label>Name<input name="name" required maxlength="60" value="${esc(p.name)}"></label>${place(p, dep(p.department))}`, async v => { if (v.name.trim() && v.name.trim() !== p.name) { await call(`/api/v1/voice/people/${p.id}`, 'PUT', { name: v.name.trim() }); p = { ...p, name: v.name.trim() }; } return send([{ name: v.department, people: [{ name: p.name, position: v.position, level: v.level, duties: v.duties, reports_to: v.reports_to }] }]); }, '<button type="button" class="button ghost" data-trace>What it did</button>'); f.querySelector('[data-trace]').onclick = () => { f.closest('dialog').close(); window.openAgentTrace?.(p.id); }; };
  function add(d) {
    const free = S.people.filter(p => p.department !== d.id);
    const { f } = ask(`Add somebody to ${d.name}`, `<label>Who<select name="who"><option value="">a new agent</option>${free.map(p => `<option>${esc(p.name)}</option>`).join('')}</select></label><div data-fresh><label>Name<input name="name" maxlength="120" placeholder="A name like a person's; what it does is its position"></label><label>How it works<textarea name="instructions" rows="4" placeholder="Its aim, how it works, what it checks, what it must not do"></textarea></label></div>${place(null, d)}`,
    v => send([{ name: v.department, people: [{ name: v.who || v.name, position: v.position, level: v.level, duties: v.duties, reports_to: v.reports_to, ...(v.who ? {} : { instructions: v.instructions, description: v.duties || v.position }) }] }]));
    const w = f.elements.who; w.onchange = () => { f.querySelector('[data-fresh]').hidden = !!w.value; const p = S.people.find(x => x.name === w.value); if (p) { f.elements.position.value = p.position; f.elements.level.value = p.level; f.elements.duties.value = p.duties; f.elements.reports_to.value = by(p.reports_to)?.name || ''; } };
  }
  section.addEventListener('click', e => {
    const b = e.target.closest('[data-st]'); if (!b || !S) return; const id = b.dataset.id;
    if (b.dataset.st === 'new') department(null); else if (b.dataset.st === 'department') department(dep(id)); 
    else if (b.dataset.st === 'meet') { const those = under(id); window.AgentoodleMeet?.choose(S.people.filter(p => those.has(p.department)).map(p => p.id), dep(id).name); }
  });
  section.addEventListener('change', e => { if (e.target.dataset.stUnit !== undefined) unit = e.target.value; else if (e.target.dataset.stLevel !== undefined) level = e.target.value; else return; draw(); });
  async function look(now) {
    if (!now && (document.hidden || !location.hash.startsWith('#/agents') || document.querySelector('dialog.st-dialog'))) return;
    try { S = await call('/api/v1/structure'); } catch { return; }
    if (unit && !dep(unit)) unit = ''; if (!S.levels.includes(level)) level = ''; draw();
  }
  window.addEventListener('hashchange', () => look()); setInterval(look, 6000); look();
  window.AgentoodleStructure = { look, change: async id => { S = S || await call('/api/v1/structure'); const p = by(id); if (p) person_(p); } };
})();
