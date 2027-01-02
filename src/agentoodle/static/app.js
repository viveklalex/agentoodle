const API = '';
// Detached stand-ins keep shared render code safe on pages whose elements were removed.
const ghostNodes = new Map();
const $ = (id) => document.getElementById(id) || ghostNodes.get(id) || (ghostNodes.set(id, Object.assign(document.createElement('div'), { id })), ghostNodes.get(id));
const apiKeyInput = $('apiKey');
apiKeyInput.value = localStorage.getItem('agentoodle_api_key') || '';
apiKeyInput.addEventListener('change', () => localStorage.setItem('agentoodle_api_key', apiKeyInput.value));

let snapshot = null;
let ollamaStatus = null;
let lastOllamaPoll = 0;
let refreshBusy = false;
let lastUpdated = null;
let aiApps = [];
let activeAiApp = null;
let activeAiBoardTimer = null;
let aiCatalogBusy = false;
let lastAiCatalogRefresh = 0;

const HERE = Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;      // where this device is
// Why a request was refused, in words: a form that was not filled in comes back as a list of fields.
const refusal = detail => Array.isArray(detail)
  ? detail.map(d => { const field = (d.loc || []).filter(x => x !== 'body').join(' ').replace(/_/g, ' '); return `${field ? field[0].toUpperCase() + field.slice(1) + ': ' : ''}${/at least 1 character|required/i.test(d.msg) ? 'please fill this in' : d.msg}`; }).join(' · ')
  : detail && typeof detail === 'object' ? detail.message || detail.error || JSON.stringify(detail) : detail;
async function api(path, options = {}) {
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (apiKeyInput.value) headers['X-API-Key'] = apiKeyInput.value;
  const response = await fetch(`${API}${path}`, { ...options, headers });
  const text = await response.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
  if (!response.ok) throw new Error(refusal(data.detail) || `HTTP ${response.status}`);
  return data;
}

async function apiForm(path, formData) {
  const headers = {};
  if (apiKeyInput.value) headers['X-API-Key'] = apiKeyInput.value;
  const response = await fetch(`${API}${path}`, { method: 'POST', headers, body: formData });
  const text = await response.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
  if (!response.ok) throw new Error(refusal(data.detail) || `HTTP ${response.status}`);
  return data;
}

// What records of earlier days call by the names of the old engine.
function named(text) {
  return String(text ?? '')
    .replace(/Agentoodle\s+(?:Overseer|Orchestrator)/g, 'Agentoodle')
    .replace(/(?<!restart )\b(?:[Tt]he )?(?:Main Orchestrator|Orchestrator|Overseer)\b/g, 'Agentoodle')
    .replace(/Agentoodle's overseer/g, 'Agentoodle')
    .replace(/Agentoodle\s+Agentoodle/g, 'Agentoodle')
    .replace(/Agentoodle\s*→\s*Policies\s*→\s*Constitution\s*→\s*Sign/g, 'Observability → Safety → Constitution → Sign');
}
function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function formatTime(value) { return value ? new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—'; }
function formatDate(value) { return value ? new Date(value).toLocaleString() : '—'; }
function compactNumber(value) {
  const n = Number(value || 0);
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return String(n);
}
function stateClass(value) {
  const normalized = String(value || 'idle').toLowerCase().replace(/[^a-z]/g, '');
  return ['running', 'completed', 'failed', 'queued', 'pending', 'pendingapproval', 'awaitingapproval', 'scheduled', 'blocked', 'needsconfiguration', 'planning'].includes(normalized) ? normalized : 'idle';
}

async function pollOllama(force = false) {
  const now = Date.now();
  if (!force && now - lastOllamaPoll < 12000) return;
  lastOllamaPoll = now;
  try {
    ollamaStatus = await api('/api/v1/ollama/status');
  } catch (error) {
    ollamaStatus = { connected: false, error: error.message };
  }
  renderOllama();
}

function renderOllama() {
  const badge = $('ollamaBadge');
  const dot = $('ollamaDot');
  const model = ollamaStatus?.configured_model || snapshot?.health?.ollama_model || 'local model';
  const served = ollamaStatus?.backend || 'model server';
  const backend = { llamacpp: 'llama.cpp', ollama: 'Ollama', nvidia: 'NVIDIA' }[served] || served;
  $('connectedModel').textContent = model;
  const label = document.querySelector('#ollamaDot + span');
  if (label) label.textContent = backend;
  if (ollamaStatus?.connected && ollamaStatus?.model_available) {
    badge.textContent = `${backend} · ${model}`;
    badge.className = 'service-badge online';
    dot.className = 'dot online';
  } else if (ollamaStatus?.connected) {
    badge.textContent = `${backend} · model missing`;
    badge.className = 'service-badge pending';
    dot.className = 'dot';
  } else {
    badge.textContent = `${backend} offline`;
    badge.className = 'service-badge offline';
    dot.className = 'dot offline';
  }
}

function renderMetrics(data) {
  const m = data.metrics || {};
  $('totalAgents').textContent = m.total_agents ?? 0;
  $('activeAgents').textContent = m.active_agents ?? 0;
  $('activeAgentsSub').textContent = `${Math.max(0, m.total_agents - m.active_agents)} from finished jobs, kept as a record`;
  $('mcpServers').textContent = m.mcp_servers ?? 0;
  $('mcpToolsSub').textContent = `${m.mcp_tools ?? 0} discovered MCP tools`;
  $('runningTasks').textContent = m.running_tasks ?? 0;
  $('queuedTasksSub').textContent = `queued: ${m.queued_tasks ?? 0}`;
  $('successRate').textContent = m.success_rate == null ? '—' : `${m.success_rate}%`;
  $('avgLatency').textContent = m.avg_latency_seconds == null ? '—' : `${m.avg_latency_seconds}s`;
  $('tokenUsage').textContent = compactNumber(Math.max(m.tokens_24h || 0, m.model_use_24h?.tokens || 0));
  $('tokenUsageSub').textContent = `last 24 hours${m.model_use_24h?.cost != null ? ` · cost ${m.model_use_24h.cost}` : ''}`;
  $('scheduleMetric').textContent = m.enabled_schedules ?? 0;
  $('memoryMetric').textContent = m.memory_nodes ?? 0;
  $('instanceMetric').textContent = Object.values(m.agent_instance_counts || {}).reduce((a, b) => a + b, 0);
  $('availableToolsMetric').textContent = m.total_tools ?? 0;
  $('queueDepth').textContent = `${m.queued_tasks ?? 0} queued / ${m.running_tasks ?? 0} running`;
}






function renderHealth(data) {
  const health = data.health || {};
  const ollamaOk = Boolean(ollamaStatus?.connected && ollamaStatus?.model_available);
  const mcp = data.mcp_servers || [];
  const mcpOnline = mcp.filter(server => server.status === 'online').length;
  const mcpConfigured = mcp.length;
  const rows = [
    { label: 'PostgreSQL', value: 'ONLINE', cls: 'good', pct: 100 },
    { label: 'Model · ' + (ollamaStatus?.configured_model || health.ollama_model || 'none'), value: ollamaOk ? 'CONNECTED' : (ollamaStatus?.connected ? 'MODEL MISSING' : 'OFFLINE'), cls: ollamaOk ? 'good' : 'warn', pct: ollamaOk ? 100 : 22 },
    { label: 'MCP connectivity', value: mcpConfigured ? `${mcpOnline}/${mcpConfigured} ONLINE` : 'NOT CONFIGURED', cls: mcpConfigured && mcpOnline === mcpConfigured ? 'good' : 'warn', pct: mcpConfigured ? (mcpOnline / mcpConfigured) * 100 : 0 },
    { label: 'Tool availability', value: `${data.metrics?.total_tools ?? 0} TOOLS`, cls: 'good', pct: data.metrics?.total_tools ? 100 : 0 },
  ];
  $('healthRows').innerHTML = rows.map(row => `<div class="health-row"><span>${escapeHtml(row.label)}</span><b class="health-value ${row.cls}">${escapeHtml(row.value)}</b><div class="health-track"><i class="${row.cls === 'warn' ? 'warn' : ''}" style="width:${row.pct}%"></i></div></div>`).join('');
  $('connectedMcp').textContent = mcpConfigured ? `${mcpOnline}/${mcpConfigured} servers online` : 'no external servers';
  $('mcpDot').className = mcpConfigured && mcpOnline !== mcpConfigured ? 'dot offline' : 'dot online';
}

let showEarlierAgents = false;
function renderAgents(data) {
  const all = data.agents || [], earlier = all.filter(agent => agent.status === 'retired');
  const agents = (showEarlierAgents ? all : all.filter(agent => agent.status !== 'retired')).sort((a, b) => Number(b.is_system) - Number(a.is_system));
  const current = new Map((data.selected_task_agents || []).map(agent => [agent.id, agent]));
  $('agentSectionCount').textContent = `${agents.length} agent${agents.length === 1 ? '' : 's'}`;
  $('agentEarlier').hidden = !earlier.length;
  $('agentEarlier').textContent = showEarlierAgents ? 'Hide agents of finished jobs' : `Show ${earlier.length} agents of finished jobs`;
  $('agentEarlier').onclick = () => { showEarlierAgents = !showEarlierAgents; renderAgents(data); };
  $('agentRegistry').innerHTML = agents.length ? agents.map(agent => {
    const runtime = current.get(agent.id);
    const state = agent.is_system && (agent.status === 'created' || (runtime?.state === 'queued' && agent.status === 'active')) ? 'ready' : runtime?.state || agent.status;
    const cls = stateClass(state);
    const actions = agent.is_system ? '<span class="subtle-pill">You talk to this one</span>' : agent.status === 'retired' ? '<span class="subtle-pill">Kept as a record</span>' :
      `${agent.status === 'active' ? `<button class="small-button danger" data-agent-stop="${escapeHtml(agent.id)}">Stop</button>` : `<button class="small-button success" data-agent-resume="${escapeHtml(agent.id)}">Resume</button>`}
       <button class="small-button" data-agent-settings="${escapeHtml(agent.id)}" title="Human-in-the-Loop and Output Evaluation">⚙ Settings</button>
       <button class="small-button danger" data-agent-delete="${escapeHtml(agent.id)}">Delete</button>`;
    return `<div class="registry-card" data-agent-open="${escapeHtml(agent.id)}" role="button" tabindex="0" title="Open full agent trace"><div class="registry-card-top">${AgentoodleFace.html({ key: agent.id, name: agent.name }, 'card-face')}<div class="registry-info"><strong>${escapeHtml(agent.name)}</strong><small>${escapeHtml(agent.role)} · ${escapeHtml(agent.status === 'retired' ? agent.lifecycle_type : (agent.kinds || []).join(', ') || agent.lifecycle_type)}</small></div><span class="registry-state ${cls}">${escapeHtml(state)}</span></div><div class="source-row-actions">${actions}</div></div>`;
  }).join('') : '<p class="empty-note">No agents registered.</p>';
  $('agentRegistry').querySelectorAll('[data-agent-open]').forEach(card => {
    card.addEventListener('click', event => { if (!event.target.closest('button')) window.openAgentTrace?.(card.dataset.agentOpen); });
    card.addEventListener('keydown', event => { if (event.key === 'Enter' && event.target === card) window.openAgentTrace?.(card.dataset.agentOpen); });
  });
  $('agentRegistry').querySelectorAll('[data-agent-stop]').forEach(button => button.addEventListener('click', () => agentAction(button.dataset.agentStop, 'pause')));
  $('agentRegistry').querySelectorAll('[data-agent-resume]').forEach(button => button.addEventListener('click', () => agentAction(button.dataset.agentResume, 'activate')));
  $('agentRegistry').querySelectorAll('[data-agent-settings]').forEach(button => button.addEventListener('click', () => window.AgentoodleApprovals?.openSettings(button.dataset.agentSettings).catch(error => alert(error.message))));
  $('agentRegistry').querySelectorAll('[data-agent-delete]').forEach(button => button.addEventListener('click', () => deleteAgent(button.dataset.agentDelete)));
}

async function agentAction(id, action) {
  try { await api(`/api/v1/agents/${id}/${action}`, { method: 'POST' }); await refresh(true); }
  catch (error) { alert(error.message); }
}
async function deleteAgent(id) {
  if (!await AgentoodleUI.confirm('Delete this agent and all of its subagents, permissions and private memory? Historical task events are retained.', { title: 'Delete agent', confirmLabel: 'Delete', danger: true })) return;
  try { await api(`/api/v1/agents/${id}?cascade=true`, { method: 'DELETE' }); await refresh(true); }
  catch (error) { alert(error.message); }
}







function renderBars(containerId, values) {
  const entries = Object.entries(values || {}).sort((a, b) => b[1] - a[1]);
  if (!entries.length) { $(containerId).innerHTML = '<p class="empty-note">No data recorded yet.</p>'; return; }
  const max = Math.max(1, ...entries.map(([, value]) => Number(value)));
  $(containerId).innerHTML = entries.map(([label, value]) => `<div class="bar-row"><span>${escapeHtml(label.replaceAll('_', ' '))}</span><div class="bar-track"><i style="width:${Math.max(0, Number(value) / max * 100)}%"></i></div><b>${Number(value)}</b></div>`).join('');
}

function renderSnapshot(data) {
  snapshot = data;
  lastUpdated = new Date(data.updated_at || Date.now());
  $('updatedAt').textContent = lastUpdated.toLocaleTimeString();
  renderMetrics(data);
  renderHealth(data);
  renderAgents(data);
  renderBars('taskOutcomeBars', data.metrics?.task_status_counts || {});
  renderBars('memoryBars', Object.fromEntries(Object.entries(data.metrics?.memory_breakdown || {}).map(([k, n]) => [{ ltm: 'long-term', stm: 'short-term', wm: 'working', shared: 'shared work' }[k] || k, n])));
  $('pollStatus').textContent = 'Live';
}

async function refreshApprovals() { await window.AgentoodleApprovals?.refresh?.(); }

function showError(error) {
  $('pollStatus').textContent = error.message || 'Dashboard update failed';
  console.error(error);
}

async function refresh(force = false) {
  if (refreshBusy) return;
  refreshBusy = true;
  try {
    await pollOllama();
    const data = await api('/api/v1/ops/live');
    renderSnapshot(data);
    refreshAiBoardCatalog(false).catch(error => console.warn('AI Board refresh failed', error));
  } catch (error) {
    showError(error);
  } finally {
    refreshBusy = false;
  }
}


$('closeTaskDialog').addEventListener('click', () => $('taskDialog').close());

$('defImport').addEventListener('click', async () => {
  const file = $('defFile').files[0];
  if (!file) { setMessage('defMsg', 'Choose a JSON file first', 'error'); return; }
  let definition;
  try { definition = JSON.parse(await file.text()); } catch { setMessage('defMsg', 'The file is not valid JSON', 'error'); return; }
  setMessage('defMsg', `Creating ${(definition.agents || []).length} agents…`);
  try {
    const data = await api('/api/v1/plans/import', { method: 'POST', headers: { 'X-Agentoodle-Client': 'ui' },
      body: JSON.stringify({ definition, timezone: $('planTimezone').value || HERE, retain_memory: $('retainMemory').checked }) });
    const pending = (data.approval_requests || []).filter(item => item.status === 'pending').length;
    $('taskDialog').close();
    await refresh(true);
    window.AgentoodleLineage?.selectJob(data.task_id);
    navigate(pending ? 'approvals' : 'lineage');
  } catch (error) { setMessage('defMsg', error.message, 'error'); }
});

document.getElementById('taskForm').addEventListener('submit', async event => {
  event.preventDefault();
  const button = event.submitter;
  const message = $('taskMessage');
  button.disabled = true;
  message.textContent = 'Starting…';
  try {
    const runNowValue = $('runNow').value;
    const data = await api('/api/v1/plans', {
      method: 'POST',
      headers: { 'X-Agentoodle-Client': 'ui' },
      body: JSON.stringify({
        prompt: $('prompt').value,
        timezone: $('planTimezone').value || HERE,
        run_now: runNowValue === '' ? null : runNowValue === 'true',
        retain_memory: $('retainMemory').checked,
      }),
    });
    const pending = (data.approval_requests || []).filter(item => item.status === 'pending').length;
    message.textContent = '';
    $('prompt').value = '';
    $('taskDialog').close();
    await refresh(true);
    window.AgentoodleLineage?.selectJob(data.task_id);
    navigate(pending ? 'approvals' : 'lineage');
  } catch (error) {
    message.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

// ---------------------------------------------------------------------------
// Page router: each area of the control plane is its own page (#/home, #/boards…)
// ---------------------------------------------------------------------------
const pages = Array.from(document.querySelectorAll('.page[data-page]'));
const navLinks = Array.from(document.querySelectorAll('.nav a[data-route]'));
const DEFAULT_ROUTE = 'dashboard';
// Simple navigation: a few sections in the sidebar; each section's pages are tabs at the top of the page.
// Every page and function is still here — only grouped.
const SECTIONS = {
  agents: [['agents', 'Agents'], ['lineage', 'Lineage']],
  knowledge: [['knowledge', 'Sources'], ['memory', 'Memory']],
  jobs: [['jobs', 'Jobs'], ['schedules', 'Scheduled'], ['activity', 'Autonomous']],
  tools: [['tools', 'Plugins & tools']],
  models: [['models', 'Models'], ['versions', 'Versions']],
  overseer: [['overseer', 'Watch'], ['overseer-live', 'Live events'], ['overview', 'Metrics']],
};
const SECTION_OF = Object.fromEntries(Object.entries(SECTIONS).flatMap(([sec, items]) => items.map(([r]) => [r, sec])));
SECTION_OF.workflows = 'jobs';                   // the builder: opened by “New workflow” and from a workflow's card
SECTION_OF.integrations = 'tools';               // one connected account of a plugin: opened from the list of plugins
function renderSubnav(route) {
  let bar = document.getElementById('subnav');
  if (!bar) {
    bar = document.createElement('nav'); bar.id = 'subnav'; bar.className = 'subnav'; bar.setAttribute('aria-label', 'Section');
    const content = document.getElementById('content'); content?.prepend(bar);
  }
  const items = SECTIONS[SECTION_OF[route]] || [];
  bar.hidden = items.length < 2;
  bar.innerHTML = items.map(([r, label]) => `<a href="#/${r}" class="${r === route ? 'active' : ''}"${r === route ? ' aria-current="page"' : ''}>${label}</a>`).join('');
}
let currentRoute = '';

function navigate(route) {
  const target = `#/${route}`;
  if (location.hash === target) showRoute(); else location.hash = target;
}

function showRoute() {
  let route = (location.hash.match(/^#\/([\w-]+)/) || [])[1] || DEFAULT_ROUTE;
  if (route === 'permissions' || route === 'access') route = 'approvals';  // one Access page
  if (route === 'briefings') {                                             // merged into Together
    const qs = new URLSearchParams(location.hash.split('?')[1] || '');
    const tab = qs.get('tab') === 'briefings' ? 'briefings' : 'messages';
    history.replaceState(null, '', `#/together?tab=${tab}`);
    route = 'together';
  }
  if (route === 'executions' || route === 'deliveries') {                  // older links: every run and what it brought is a card on Jobs
    const run = new URLSearchParams(location.hash.split('?')[1] || '').get('task');
    history.replaceState(null, '', run ? `#/jobs?open=run:${run}` : '#/jobs'); route = 'jobs';
  }
  const account = (location.hash.match(/^#\/integrations\/([\w-]+)/) || [])[1];
  if (route === 'integrations' && !account) { history.replaceState(null, '', '#/tools'); route = 'tools'; }      // every app is a plugin: there is one list of them
  if (!pages.some(page => page.dataset.page === route)) route = DEFAULT_ROUTE;
  const changed = route !== currentRoute;
  currentRoute = route;
  pages.forEach(page => { page.hidden = page.dataset.page !== route; });
  renderSubnav(route);
  navLinks.forEach(link => {
    const active = link.dataset.route === (SECTION_OF[route] || route);
    link.classList.toggle('active', active);
    if (active) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current');
  });
  const page = pages.find(item => item.dataset.page === route);
  $('pageTitle').textContent = page?.dataset.title || 'Agentoodle';
  $('pageSubtitle').textContent = page?.dataset.subtitle || '';
  document.title = `${page?.dataset.title || 'Home'} · Agentoodle`;
  document.getElementById('app').classList.remove('nav-open');
  $('scrim').hidden = true;
  if (changed) window.scrollTo({ top: 0 });
  // Refresh the data a page shows as soon as it opens, instead of waiting for the next poll.
  if (route === 'lineage') window.AgentoodleLineage?.refresh(true).catch(console.warn);
  if (route === 'memory') window.AgentoodleMemory?.refresh(true).catch(console.warn);
  if (route === 'boards' || route === 'schedules') refreshAiBoardCatalog(true).catch(console.warn);
  if (route === 'permissions') refreshApprovals().catch(console.warn);
  if (route === 'integrations') window.AgentoodleIntegrations?.open(account).catch(console.warn);
  if (route === 'workflows') window.AgentoodleWorkflows?.refresh().catch(console.warn);
  if (route === 'approvals') window.AgentoodleApprovals?.refresh().catch(console.warn);
  if (route === 'tools') window.AgentoodlePlugins?.refresh();
  if (route === 'jobs') window.AgentoodleJobs?.refresh().catch(console.warn);
  if (route === 'activity') window.AgentoodleActivity?.refresh();
  if (route === 'together') window.AgentoodleTogether?.refresh();
}
window.addEventListener('hashchange', showRoute);

$('menuToggle').addEventListener('click', () => {
  const open = !document.getElementById('app').classList.contains('nav-open');
  document.getElementById('app').classList.toggle('nav-open', open);
  $('scrim').hidden = !open;
});
$('scrim').addEventListener('click', () => { document.getElementById('app').classList.remove('nav-open'); $('scrim').hidden = true; });

// ---------------------------------------------------------------------------
// AI Boards: natural-language generated, data-backed, refreshable applications
// ---------------------------------------------------------------------------
function setMessage(id, message, kind = '') {
  const node = $(id);
  if (!node) return;
  node.textContent = message || '';
  node.className = `form-message ${kind}`.trim();
}



function renderAiApps() {
  $('aiBoardCount').textContent = `${aiApps.length} board${aiApps.length === 1 ? '' : 's'}`;
  $('aiBoardList').innerHTML = aiApps.length ? aiApps.map(app => `
    <article class="board-card ${activeAiApp?.id === app.id ? 'selected' : ''}">
      <h3>${escapeHtml(app.name)}</h3><p>${escapeHtml(app.description || '')}</p>
      <small>${escapeHtml(app.status.toUpperCase())} · v${app.spec_version} · ${(app.spec?.widgets || []).length} widgets · ${app.refresh_seconds}s refresh</small>
      <div class="board-actions"><button class="small-button" data-open-board="${escapeHtml(app.id)}">Open</button>
        ${app.status === 'active' ? `<button class="small-button danger" data-stop-board="${escapeHtml(app.id)}">Stop</button>` : `<button class="small-button success" data-resume-board="${escapeHtml(app.id)}">Resume</button>`}
        <button class="small-button danger" data-delete-board="${escapeHtml(app.id)}">Delete</button></div>
    </article>`).join('') : '<p class="empty-note">No AI Boards yet. Ask for one in Chat.</p>';
  $('aiBoardList').querySelectorAll('[data-open-board]').forEach(button => button.addEventListener('click', () => openAiBoard(button.dataset.openBoard)));
  $('aiBoardList').querySelectorAll('[data-stop-board]').forEach(button => button.addEventListener('click', () => boardAction(button.dataset.stopBoard, 'stop')));
  $('aiBoardList').querySelectorAll('[data-resume-board]').forEach(button => button.addEventListener('click', () => boardAction(button.dataset.resumeBoard, 'resume')));
  $('aiBoardList').querySelectorAll('[data-delete-board]').forEach(button => button.addEventListener('click', () => deleteBoard(button.dataset.deleteBoard)));
}

async function refreshAiBoardCatalog(force = false) {
  if (aiCatalogBusy || (!force && Date.now() - lastAiCatalogRefresh < 7000)) return;
  aiCatalogBusy = true;
  try {
    const [apps, schedules] = await Promise.all([api('/api/v1/apps'), api('/api/v1/schedules')]);
    aiApps = apps;
    window.AgentoodleChat?.syncBoards();
    renderAiApps();
    renderSchedules(schedules);
    lastAiCatalogRefresh = Date.now();
    if (activeAiApp) {
      const refreshed = apps.find(app => app.id === activeAiApp.id);
      if (refreshed) activeAiApp = refreshed;
      else closeAiBoard();
    }
  } catch (error) {
    console.warn('AI Boards could not be loaded', error);
  } finally {
    aiCatalogBusy = false;
  }
}

function renderSchedules(schedules) {
  $('scheduleListCount').textContent = `${schedules.length} schedules`;
  $('scheduleList').innerHTML = schedules.length ? schedules.map(item => `
    <div class="schedule-row"><div class="schedule-row-main"><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(item.cron_expression)} · ${escapeHtml(item.timezone)} · ${item.enabled ? `enabled · next ${formatDate(item.next_run_at)}` : 'stopped'}</small></div>
      <div class="schedule-row-actions">${item.enabled ? `<button class="small-button danger" data-schedule-stop="${escapeHtml(item.id)}">Stop</button>` : `<button class="small-button success" data-schedule-resume="${escapeHtml(item.id)}">Resume</button>`}<button class="small-button danger" data-schedule-delete="${escapeHtml(item.id)}">Delete</button></div></div>`).join('') : '<p class="empty-note">No schedules configured.</p>';
  $('scheduleList').querySelectorAll('[data-schedule-stop]').forEach(button => button.addEventListener('click', () => scheduleAction(button.dataset.scheduleStop, 'disable')));
  $('scheduleList').querySelectorAll('[data-schedule-resume]').forEach(button => button.addEventListener('click', () => scheduleAction(button.dataset.scheduleResume, 'enable')));
  $('scheduleList').querySelectorAll('[data-schedule-delete]').forEach(button => button.addEventListener('click', () => deleteSchedule(button.dataset.scheduleDelete)));
}





async function boardAction(id, action) {
  try {
    await api(`/api/v1/apps/${id}/${action}`, { method: 'POST' });
    await refreshAiBoardCatalog(true);
    if (activeAiApp?.id === id) {
      activeAiApp = aiApps.find(app => app.id === id) || null;
      if (action === 'stop') {
        clearTimeout(activeAiBoardTimer);
        $('boardWidgets').innerHTML = '<p class="empty-note">This AI Board is stopped. Resume it to refresh live data.</p>';
      } else { await openAiBoard(id); }
    }
  } catch (error) { alert(error.message); }
}
async function deleteBoard(id) {
  if (!await AgentoodleUI.confirm('Permanently delete this AI Board and its saved versions/lineage?', { title: 'Delete AI Board', confirmLabel: 'Delete', danger: true })) return;
  try {
    await api(`/api/v1/apps/${id}`, { method: 'DELETE' });
    if (activeAiApp?.id === id) closeAiBoard();
    await refreshAiBoardCatalog(true);
  } catch (error) { alert(error.message); }
}

function closeAiBoard() {
  activeAiApp = null;
  clearTimeout(activeAiBoardTimer);
  $('activeBoardPanel').classList.add('hidden');
}

async function openAiBoard(id) {
  try {
    activeAiApp = await api(`/api/v1/apps/${id}`);
    $('activeBoardPanel').classList.remove('hidden');
    $('activeBoardTitle').textContent = activeAiApp.name;
    $('activeBoardDescription').textContent = [activeAiApp.description, activeAiApp.spec?.not_there && `Not on this board: ${activeAiApp.spec.not_there}`].filter(Boolean).join(' · ');
    $('activeBoardPanel').scrollIntoView({ behavior: 'smooth', block: 'start' });
    await loadBoardSources();
    if (activeAiApp.status === 'active') await refreshBoardData();
    else $('boardWidgets').innerHTML = '<p class="empty-note">This AI Board is stopped. Resume it to load data.</p>';
    renderAiApps();
  } catch (error) { alert(error.message); }
}

function formatWidgetValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'number' || (!Number.isNaN(Number(value)) && String(value).trim() !== '')) {
    const n = Number(value);
    return Number.isInteger(n) ? n.toLocaleString() : n.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  return String(value);
}

function renderWidget(widget) {
  if (widget.status === 'error') return `<article class="board-widget"><h3>${escapeHtml(widget.title)}</h3><div class="widget-error">${escapeHtml(widget.error || 'Widget query failed')}</div></article>`;
  const rows = widget.rows || [];
  if (widget.type === 'text') return `<article class="board-widget"><h3>${escapeHtml(widget.title)}</h3><p class="widget-text">${escapeHtml(widget.text || '')}</p></article>`;
  if (widget.type === 'metric') return `<article class="board-widget"><h3>${escapeHtml(widget.title)}</h3><div class="widget-metric">${escapeHtml(formatWidgetValue(widget.value))}</div><div class="widget-caption">${escapeHtml(/^value$/i.test(widget.value_label || '') ? '' : widget.value_label || '')}</div></article>`;
  if (widget.type === 'table') {
    // User fields first (title, description, link…); bookkeeping columns last, created_at hidden.
    const all = (widget.columns?.length ? widget.columns : Object.keys(rows[0] || {}));
    const system = ['id', 'created_at', 'updated_at'];
    const columns = [...all.filter(c => !system.includes(c)), ...(all.includes('updated_at') ? ['updated_at'] : [])].slice(0, 20);
    const cell = (col, v) => {
      const text = formatWidgetValue(v);
      if (/^https?:\/\//i.test(String(v ?? ''))) {
        let host = String(v); try { host = new URL(v).hostname.replace(/^www\./, ''); } catch {}
        return `<td><a class="widget-link" href="${escapeHtml(v)}" target="_blank" rel="noopener noreferrer">${escapeHtml(host)} ↗</a></td>`;
      }
      if (col === 'updated_at' || col === 'created_at') return `<td class="widget-muted">${escapeHtml(String(v ?? '').replace('T', ' ').slice(0, 16))}</td>`;
      if (/^(title|name)$/i.test(col)) return `<td class="widget-strong">${escapeHtml(text)}</td>`;
      return `<td><span class="widget-clamp" title="${escapeHtml(text)}">${escapeHtml(text)}</span></td>`;
    };
    const body = rows.slice(0, 50).map(row => `<tr>${columns.map(col => cell(col, row[col])).join('')}</tr>`).join('');
    return `<article class="board-widget wide"><h3>${escapeHtml(widget.title)}</h3><div class="widget-table-wrap"><table class="widget-table"><thead><tr>${columns.map(col => `<th>${escapeHtml(col.replace(/_/g, ' '))}</th>`).join('')}</tr></thead><tbody>${body || `<tr><td colspan="${Math.max(columns.length, 1)}">No rows returned</td></tr>`}</tbody></table></div></article>`;
  }
  const category = widget.category_field || Object.keys(rows[0] || {})[0];
  const valueKey = widget.value_field || Object.keys(rows[0] || {})[1];
  const points = rows.map(row => ({ label: String(row[category] ?? ''), value: Number(row[valueKey] ?? 0) })).filter(point => Number.isFinite(point.value)).slice(0, 20);
  const viz = window.AgentoodleViz;
  if (viz && rows.length && ['bar', 'line', 'pie', 'scatter', 'network'].includes(widget.type)) {      // the chat's charts, live on a board
    const columns = Object.keys(rows[0]), numeric = columns.filter(c => rows.every(r => r[c] == null || typeof r[c] === 'number'));
    const axis = (k, other) => numeric.includes(widget[k]) ? widget[k] : numeric.includes(k) ? k : numeric.find(c => c !== other);
    const ax = axis('x'), ay = axis('y', ax), named = c => (c === 'x' || c === 'y') && widget[c] ? widget[c] : c;      // SQL may call its columns x and y
    const spec = widget.type === 'network' ? { type: 'network', x: columns[0], to: columns[1], y: numeric.slice(0, 1) }
      : widget.type === 'scatter' ? { type: 'scatter', label: columns.find(c => !numeric.includes(c)), x: named(ax), y: ay && ay !== ax ? [named(ay)] : [] }
        : { type: widget.type, x: category, y: [valueKey] };
    const data = widget.type === 'network' || widget.type === 'scatter' ? rows : rows.map(r => ({ ...r, [valueKey]: Number(r[valueKey] ?? 0) }));
    const drawn = viz.chart(spec, widget.type === 'scatter' ? columns.map(named) : columns, data.map(r => columns.map(c => r[c])), 560);
    if (drawn) return `<article class="board-widget ${widget.type === 'network' ? 'wide' : ''}"><h3>${escapeHtml(widget.title)}</h3>${drawn}</article>`;
  }
  if (widget.type === 'pie') {
    const total = points.reduce((sum, p) => sum + Math.max(0, p.value), 0) || 1;
    let cursor = 0;
    const stops = points.map(point => { const start = cursor; cursor += Math.max(0, point.value) / total * 100; return `${start}% ${cursor}%`; });
    const gradient = points.map((point, i) => `hsl(${(i * 47 + 205) % 360} 76% 60%) ${stops[i]}`).join(', ');
    return `<article class="board-widget"><h3>${escapeHtml(widget.title)}</h3><div class="pie-layout"><div class="pie-disc" style="background:conic-gradient(${gradient || '#405879 0 100%'})"></div><div class="pie-legend">${points.map((p, i) => `<div><i style="background:hsl(${(i * 47 + 205) % 360} 76% 60%)"></i><span>${escapeHtml(p.label)}</span><b>${escapeHtml(formatWidgetValue(p.value))}</b></div>`).join('')}</div></div></article>`;
  }
  if (widget.type === 'line') {
    const values = points.map(p => p.value); const min = Math.min(0, ...values); const max = Math.max(1, ...values); const span = max - min || 1;
    const coords = points.map((p, i) => `${points.length < 2 ? 300 : 25 + i * (550 / (points.length - 1))},${130 - ((p.value - min) / span) * 110}`);
    return `<article class="board-widget"><h3>${escapeHtml(widget.title)}</h3><svg class="widget-line" viewBox="0 0 600 160" role="img" aria-label="${escapeHtml(widget.title)}"><path d="M25 135 H575" stroke="#344a6d" stroke-width="1" fill="none"/><polyline points="${coords.join(' ')}" stroke="#8e9cff" stroke-width="3" fill="none" stroke-linecap="round" stroke-linejoin="round"/>${coords.map(point => { const [x,y] = point.split(','); return `<circle cx="${x}" cy="${y}" r="4" fill="#73d8d0"/>`; }).join('')}</svg><div class="widget-caption">${points.map(p => escapeHtml(p.label)).join(' · ')}</div></article>`;
  }
  const max = Math.max(1, ...points.map(p => p.value));
  return `<article class="board-widget"><h3>${escapeHtml(widget.title)}</h3><div class="widget-bars">${points.map(point => `<div class="widget-bar"><span title="${escapeHtml(point.label)}">${escapeHtml(point.label)}</span><div class="widget-bar-track"><i style="width:${Math.max(0, point.value / max * 100)}%"></i></div><b>${escapeHtml(formatWidgetValue(point.value))}</b></div>`).join('') || '<span class="empty-note">No data</span>'}</div></article>`;
}

async function refreshBoardData() {
  if (!activeAiApp || activeAiApp.status !== 'active') return;
  clearTimeout(activeAiBoardTimer);
  try {
    const data = await api(`/api/v1/apps/${activeAiApp.id}/data`);
    $('boardUpdatedAt').textContent = `Updated ${new Date(data.updated_at).toLocaleTimeString()}`;
    $('boardWidgets').innerHTML = (data.widgets || []).map(renderWidget).join('') || '<p class="empty-note">No widgets in this AI Board.</p>';
    window.AgentoodleViz?.bind($('boardWidgets'), () => null);
    const delay = Math.max(5, Math.min(30, Number(activeAiApp.refresh_seconds || data.refresh_seconds || 15))) * 1000;
    activeAiBoardTimer = setTimeout(refreshBoardData, delay);
  } catch (error) {
    $('boardWidgets').innerHTML = `<p class="widget-error">Live refresh failed: ${escapeHtml(error.message)}</p>`;
    activeAiBoardTimer = setTimeout(refreshBoardData, Math.max(10, Number(activeAiApp.refresh_seconds || 15)) * 1000);
  }
}

async function loadBoardSources() {
  if (activeAiApp) await window.AgentoodleBoardSources?.show(activeAiApp, $('boardSources'));
}

async function updateActiveBoard(answered = null) {
  if (!activeAiApp) return;
  const prompt = $('appChangePrompt').value.trim();
  document.getElementById('boardAsk')?.remove();
  if (!prompt) { alert('Describe the change you want to make.'); return; }
  $('updateBoardBtn').disabled = true;
  try {
    const got = await api(`/api/v1/apps/${activeAiApp.id}/update`, { method: 'POST', body: JSON.stringify({ prompt, ...(answered ? { answered } : {}) }) });
    if (got.needs_answer) {                  // a word of the request is not in the data, or fits two columns: only the person can say
      const ask = got.needs_answer, box = Object.assign(document.createElement('div'), { id: 'boardAsk', className: 'board-ask' });
      box.append(Object.assign(document.createElement('p'), { textContent: ask.question }));
      ask.options.forEach(o => { const b = Object.assign(document.createElement('button'), { type: 'button', className: 'small-button', textContent: o }); b.onclick = () => updateActiveBoard({ question: ask.question, answer: o, meaning: ask.meaning }); box.append(b); });
      $('appChangePrompt').parentElement.after(box);
      return;
    }
    activeAiApp = got;
    $('appChangePrompt').value = '';
    $('activeBoardTitle').textContent = activeAiApp.name;
    $('activeBoardDescription').textContent = [activeAiApp.description, activeAiApp.spec?.not_there && `Not on this board: ${activeAiApp.spec.not_there}`].filter(Boolean).join(' · ');
    await refreshAiBoardCatalog(true);
    await loadBoardSources();
    await refreshBoardData();
  } catch (error) { alert(error.message); }
  finally { $('updateBoardBtn').disabled = false; }
}

async function scheduleAction(id, action) {
  try { await api(`/api/v1/schedules/${id}/${action}`, { method: 'POST' }); await refreshAiBoardCatalog(true); }
  catch (error) { alert(error.message); }
}
async function deleteSchedule(id) {
  if (!await AgentoodleUI.confirm('Delete this schedule? Future runs will no longer be created. Existing executions are retained.', { title: 'Delete schedule', confirmLabel: 'Delete', danger: true })) return;
  try { await api(`/api/v1/schedules/${id}`, { method: 'DELETE' }); await refreshAiBoardCatalog(true); }
  catch (error) { alert(error.message); }
}


// ---------------------------------------------------------------------------
// One chat entry point: natural-language workflows + dynamic AI Boards
// ---------------------------------------------------------------------------






$('refreshLineageBtn').addEventListener('click', () => window.AgentoodleLineage?.refresh(true));
$('refreshBoardBtn').addEventListener('click', () => refreshBoardData());
$('updateBoardBtn').addEventListener('click', () => updateActiveBoard());
refreshAiBoardCatalog(true).catch(console.warn);
const inView = () => !document.hidden;                        // nobody looks at a hidden page: it asks for nothing, and catches up when it is shown
setInterval(() => inView() && refreshAiBoardCatalog(false), 8000);
document.addEventListener('visibilitychange', () => inView() && refresh(false));


refresh(true);
setInterval(() => inView() && refresh(false), 2000);
setInterval(() => inView() && pollOllama(true), 15000);

if (HERE) {
  $('planTimezone').value ||= HERE;
  api('/api/v1/profile/place', { method: 'POST', body: JSON.stringify({ timezone: HERE }) }).catch(console.warn);
}

// Render the page named in the URL once every module-level variable is initialised.
showRoute();
