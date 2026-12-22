const API = '';
// Detached stand-ins keep shared render code safe on pages whose elements were removed.
const ghostNodes = new Map();
const $ = (id) => document.getElementById(id) || ghostNodes.get(id) || (ghostNodes.set(id, Object.assign(document.createElement('div'), { id })), ghostNodes.get(id));
const apiKeyInput = $('apiKey');
apiKeyInput.value = localStorage.getItem('agentoodle_api_key') || '';
apiKeyInput.addEventListener('change', () => localStorage.setItem('agentoodle_api_key', apiKeyInput.value));

let snapshot = null;
let selectedTaskId = '';
let selectedAgentId = '';
let detailTab = 'overview';
let ollamaStatus = null;
let lastOllamaPoll = 0;
let refreshBusy = false;
let lastUpdated = null;
let aiSources = [];
let aiApps = [];
let activeAiApp = null;
let activeAiBoardTimer = null;
let aiCatalogBusy = false;
let lastAiCatalogRefresh = 0;

async function api(path, options = {}) {
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (apiKeyInput.value) headers['X-API-Key'] = apiKeyInput.value;
  const response = await fetch(`${API}${path}`, { ...options, headers });
  const text = await response.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
  if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
  return data;
}

async function apiForm(path, formData) {
  const headers = {};
  if (apiKeyInput.value) headers['X-API-Key'] = apiKeyInput.value;
  const response = await fetch(`${API}${path}`, { method: 'POST', headers, body: formData });
  const text = await response.text();
  let data = {};
  try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
  if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
  return data;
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
function durationSeconds(start, end) {
  if (!start || !end) return null;
  return Math.max(0, (new Date(end) - new Date(start)) / 1000);
}
function stateClass(value) {
  const normalized = String(value || 'idle').toLowerCase().replace(/[^a-z]/g, '');
  return ['running', 'completed', 'failed', 'queued', 'pending', 'pendingapproval', 'awaitingapproval', 'scheduled', 'blocked', 'needsconfiguration', 'planning'].includes(normalized) ? normalized : 'idle';
}
function selectedAgent() {
  return snapshot?.selected_task_agents?.find(agent => agent.id === selectedAgentId)
    || snapshot?.selected_task_agents?.find(agent => agent.state === 'running')
    || snapshot?.selected_task_agents?.[0]
    || null;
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
  $('activeAgentsSub').textContent = `${m.total_agents ? Math.round((m.active_agents / m.total_agents) * 100) : 0}% of registered agents`;
  $('mcpServers').textContent = m.mcp_servers ?? 0;
  $('mcpToolsSub').textContent = `${m.mcp_tools ?? 0} discovered MCP tools`;
  $('runningTasks').textContent = m.running_tasks ?? 0;
  $('queuedTasksSub').textContent = `queued: ${m.queued_tasks ?? 0}`;
  $('successRate').textContent = m.success_rate == null ? '—' : `${m.success_rate}%`;
  $('avgLatency').textContent = m.avg_latency_seconds == null ? '—' : `${m.avg_latency_seconds}s`;
  $('tokenUsage').textContent = compactNumber(m.tokens_24h);
  $('scheduleMetric').textContent = m.enabled_schedules ?? 0;
  $('memoryMetric').textContent = m.memory_nodes ?? 0;
  $('instanceMetric').textContent = Object.values(m.agent_instance_counts || {}).reduce((a, b) => a + b, 0);
  $('availableToolsMetric').textContent = m.total_tools ?? 0;
  $('queueDepth').textContent = `${m.queued_tasks ?? 0} queued / ${m.running_tasks ?? 0} running`;
}

function renderExecutionSelect(tasks, selectedTask) {
  const select = $('executionSelect');
  const wanted = selectedTask?.id || selectedTaskId;
  const options = tasks.map(task => {
    const prompt = (task.prompt || 'Workflow').replace(/\s+/g, ' ').slice(0, 48);
    return `<option value="${escapeHtml(task.id)}">${escapeHtml(task.status.toUpperCase())} · ${escapeHtml(prompt)}</option>`;
  }).join('');
  select.innerHTML = `<option value="">Latest execution</option>${options}`;
  if (wanted && tasks.some(task => task.id === wanted)) {
    select.value = wanted;
    selectedTaskId = wanted;
  } else {
    select.value = '';
    selectedTaskId = selectedTask?.id || '';
  }
}

function renderFlow(data) {
  const task = data.selected_task;
  const agents = data.selected_task_agents || [];
  const canvas = $('agentFlow');
  const meta = $('flowMeta');
  if (!task) {
    meta.innerHTML = '<span>No execution selected · start a workflow to see live agent activity</span><span class="flow-mode">READY</span>';
    canvas.innerHTML = '<div class="empty-flow"><div class="empty-orbit">✳</div><strong>Ready for a new workflow</strong><span>Agent activity, connected tools and task hand-offs will appear here.</span></div>';
    return;
  }
  meta.innerHTML = `<span title="${escapeHtml(task.prompt)}">${escapeHtml(task.prompt.slice(0, 108))}${task.prompt.length > 108 ? '…' : ''}</span><span class="flow-mode">${escapeHtml(task.execution_mode.toUpperCase())} · ${escapeHtml(task.status.toUpperCase())}</span>`;
  if (!agents.length) {
    canvas.innerHTML = '<div class="empty-flow"><strong>Agents are being prepared…</strong><span>Waiting for the execution worker to create runtime instances.</span></div>';
    return;
  }
  const nodes = [];
  nodes.push(`<div class="flow-node user-node"><div class="node-icon">♙</div><strong>User request</strong><small>Objective</small><span class="node-state"><i></i>RECEIVED</span></div>`);
  nodes.push(`<div class="flow-node orchestrator ${stateClass(task.status)}"><div class="node-icon">✳</div><strong>Orchestrator</strong><small>Planner / Control</small><span class="node-state"><i></i>${escapeHtml(task.status.toUpperCase())}</span></div>`);
  agents.forEach((agent, index) => {
    const tools = (agent.tools || []).slice(0, 2);
    const selected = agent.id === selectedAgentId ? ' selected' : '';
    const className = stateClass(agent.state);
    nodes.push(`<button class="flow-node agent-${index % 5} ${className}${selected}" data-agent-id="${escapeHtml(agent.id)}" type="button"><div class="node-icon">${index === 0 ? '⌕' : index === 1 ? '▥' : index === 2 ? '♢' : '▤'}</div><strong>${escapeHtml(agent.name)}</strong><small>${escapeHtml(agent.lifecycle_type)}</small><span class="node-state"><i></i>${escapeHtml(agent.state.toUpperCase())}</span>${tools.length ? `<span class="flow-tools">${tools.map(tool => `<span>${escapeHtml(tool)}</span>`).join('')}</span>` : ''}</button>`);
  });
  const isDone = task.status === 'completed';
  nodes.push(`<div class="flow-node final-node ${isDone ? 'completed' : 'idle'}"><div class="node-icon">↗</div><strong>Final response</strong><small>Result</small><span class="node-state"><i></i>${isDone ? 'READY' : 'WAITING'}</span></div>`);
  canvas.innerHTML = `<div class="flow-track">${nodes.map((node, index) => `${index ? `<span class="flow-edge ${task.status === 'running' ? 'active' : ''}">→</span>` : ''}${node}`).join('')}</div>`;
  canvas.querySelectorAll('[data-agent-id]').forEach(button => button.addEventListener('click', () => {
    selectedAgentId = button.dataset.agentId;
    renderFlow(snapshot);
    renderAgentDetail(snapshot);
  }));
}

function renderAgentDetail(data) {
  const agent = selectedAgent();
  document.querySelectorAll('[data-detail-tab]').forEach(button => button.classList.toggle('active', button.dataset.detailTab === detailTab));
  if (!agent) {
    $('detailName').textContent = 'Select an agent';
    $('detailRole').textContent = 'Live agent details';
    $('detailStatus').textContent = 'IDLE';
    $('detailStatus').className = 'state-pill idle';
    $('detailContent').innerHTML = '<div class="detail-empty">Choose an agent node in the flow to inspect its activity.</div>';
    return;
  }
  $('detailName').textContent = agent.name;
  $('detailRole').textContent = `${agent.role} · ${agent.lifecycle_type}`;
  $('detailSymbol').textContent = agent.role?.toLowerCase().includes('research') ? '⌕' : '✳';
  $('detailStatus').textContent = agent.state.toUpperCase();
  $('detailStatus').className = `state-pill ${stateClass(agent.state)}`;
  const usage = agent.usage || {};
  const latency = usage.latency_ms ? `${(usage.latency_ms / 1000).toFixed(2)}s` : '—';
  const tools = agent.tools || [];
  if (detailTab === 'overview' || detailTab === 'metrics') {
    $('detailContent').innerHTML = `
      <div class="progress-wrap"><div class="progress-label"><span>Execution progress</span><b>${agent.progress ?? 0}%</b></div><div class="progress-track"><i style="width:${Math.max(0, Math.min(100, Number(agent.progress || 0)))}%"></i></div></div>
      <div class="detail-kv">
        <div><span>MODEL</span><strong>${escapeHtml(agent.model || 'Ollama')}</strong></div>
        <div><span>LATENCY</span><strong>${latency}</strong></div>
        <div><span>INPUT TOKENS</span><strong>${compactNumber(usage.prompt_tokens)}</strong></div>
        <div><span>OUTPUT TOKENS</span><strong>${compactNumber(usage.completion_tokens)}</strong></div>
      </div>
      <div class="detail-tool-list"><div class="progress-label"><span>CONNECTED TOOLS</span><b>${tools.length}</b></div>${tools.length ? tools.map(tool => `<div class="detail-tool"><span>↗ ${escapeHtml(tool)}</span><b>USED</b></div>`).join('') : '<div class="detail-tool"><span>No tool calls recorded yet</span><b>—</b></div>'}</div>
      ${agent.output_preview ? `<div class="detail-note">${escapeHtml(agent.output_preview)}</div>` : ''}`;
  } else if (detailTab === 'edges') {
    const index = data.selected_task_agents.findIndex(item => item.id === agent.id);
    const next = data.selected_task_agents[index + 1];
    const previous = data.selected_task_agents[index - 1];
    const edges = [`<div class="edge-item"><span>IN · Orchestrator → ${escapeHtml(agent.name)}</span><b>dispatch</b></div>`];
    if (previous && data.selected_task.execution_mode === 'sequential') edges.push(`<div class="edge-item"><span>IN · ${escapeHtml(previous.name)} → ${escapeHtml(agent.name)}</span><b>handoff</b></div>`);
    tools.forEach(tool => edges.push(`<div class="edge-item"><span>OUT · ${escapeHtml(agent.name)} → ${escapeHtml(tool)}</span><b>tool call</b></div>`));
    if (next && data.selected_task.execution_mode === 'sequential') edges.push(`<div class="edge-item"><span>OUT · ${escapeHtml(agent.name)} → ${escapeHtml(next.name)}</span><b>handoff</b></div>`);
    $('detailContent').innerHTML = `<div class="edge-list">${edges.join('')}</div>`;
  } else if (detailTab === 'logs') {
    const events = (data.events || []).filter(event => event.agent_id === agent.id);
    $('detailContent').innerHTML = events.length ? `<div class="detail-tool-list">${events.slice(-12).reverse().map(event => `<div class="detail-tool"><span>${escapeHtml(event.message)}</span><b>${formatTime(event.created_at)}</b></div>`).join('')}</div>` : '<div class="detail-empty">No events recorded for this agent yet.</div>';
  }
}

function renderTimeline(data) {
  const events = data.events || [];
  const task = data.selected_task;
  $('timelineStatus').textContent = task ? task.status.toUpperCase() : 'NO RUN';
  if (!events.length) {
    $('executionTimeline').innerHTML = '<p class="empty-note">No execution events yet. Queue a workflow to create a live timeline.</p>';
    return;
  }
  $('executionTimeline').innerHTML = events.slice(-35).reverse().map(event => {
    const type = event.event_type || '';
    const state = type.includes('failed') ? 'failed' : (type.includes('completed') || type.includes('started') || type.includes('claimed') ? 'done' : '');
    const label = event.agent_id ? (data.agents.find(agent => agent.id === event.agent_id)?.name || 'Agent') : (type.startsWith('task') ? 'Orchestrator' : 'Platform');
    return `<div class="timeline-item ${state}"><div class="timeline-rail"><i></i></div><div class="timeline-copy"><strong>${escapeHtml(event.message)}</strong><small>${formatTime(event.created_at)} · ${escapeHtml(label)}</small></div></div>`;
  }).join('');
}

function renderLogs(data) {
  const filter = $('logFilter').value;
  let events = (data.events || []).slice().reverse();
  if (filter !== 'all') events = events.filter(event => event.event_type.startsWith(`${filter}.`) || (filter === 'llm' && event.event_type === 'llm.response'));
  if (!events.length) {
    $('liveLogs').innerHTML = '<div class="empty-note">No matching events for this execution.</div>';
    return;
  }
  $('liveLogs').innerHTML = events.slice(0, 50).map(event => {
    const type = event.event_type.replaceAll('.', ' ').toUpperCase();
    return `<div class="log-line"><span class="log-time">${formatTime(event.created_at)}</span><span class="log-type ${escapeHtml(event.level)}">[${escapeHtml(type)}]</span><span class="log-message">${escapeHtml(event.message)}</span></div>`;
  }).join('');
}

function renderHealth(data) {
  const health = data.health || {};
  const ollamaOk = Boolean(ollamaStatus?.connected && ollamaStatus?.model_available);
  const mcp = data.mcp_servers || [];
  const mcpOnline = mcp.filter(server => server.status === 'online').length;
  const mcpConfigured = mcp.length;
  const rows = [
    { label: 'PostgreSQL', value: 'ONLINE', cls: 'good', pct: 100 },
    { label: 'Ollama · ' + (health.ollama_model || 'local model'), value: ollamaOk ? 'CONNECTED' : (ollamaStatus?.connected ? 'MODEL MISSING' : 'OFFLINE'), cls: ollamaOk ? 'good' : 'warn', pct: ollamaOk ? 100 : 22 },
    { label: 'MCP connectivity', value: mcpConfigured ? `${mcpOnline}/${mcpConfigured} ONLINE` : 'NOT CONFIGURED', cls: mcpConfigured && mcpOnline === mcpConfigured ? 'good' : 'warn', pct: mcpConfigured ? (mcpOnline / mcpConfigured) * 100 : 0 },
    { label: 'Tool availability', value: `${data.metrics?.total_tools ?? 0} TOOLS`, cls: 'good', pct: data.metrics?.total_tools ? 100 : 0 },
  ];
  $('healthRows').innerHTML = rows.map(row => `<div class="health-row"><span>${escapeHtml(row.label)}</span><b class="health-value ${row.cls}">${escapeHtml(row.value)}</b><div class="health-track"><i class="${row.cls === 'warn' ? 'warn' : ''}" style="width:${row.pct}%"></i></div></div>`).join('');
  $('connectedMcp').textContent = mcpConfigured ? `${mcpOnline}/${mcpConfigured} servers online` : 'no external servers';
  $('mcpDot').className = mcpConfigured && mcpOnline !== mcpConfigured ? 'dot offline' : 'dot online';
}

function renderAgents(data) {
  const agents = data.agents || [];
  const current = new Map((data.selected_task_agents || []).map(agent => [agent.id, agent]));
  $('agentSectionCount').textContent = `${agents.length} agents`;
  $('agentRegistry').innerHTML = agents.length ? agents.map(agent => {
    const runtime = current.get(agent.id);
    const state = runtime?.state || agent.status;
    const cls = stateClass(state);
    const actions = agent.is_system ? '<span class="subtle-pill">SYSTEM</span>' :
      `${agent.status === 'active' ? `<button class="small-button danger" data-agent-stop="${escapeHtml(agent.id)}">Stop</button>` : `<button class="small-button success" data-agent-resume="${escapeHtml(agent.id)}">Resume</button>`}
       <button class="small-button" data-agent-settings="${escapeHtml(agent.id)}" title="Human-in-the-Loop and Output Evaluation">⚙ Settings</button>
       <button class="small-button danger" data-agent-delete="${escapeHtml(agent.id)}">Delete</button>`;
    return `<div class="registry-card" data-agent-open="${escapeHtml(agent.id)}" role="button" tabindex="0" title="Open full agent trace"><div class="registry-avatar">♙</div><div class="registry-info"><strong>${escapeHtml(agent.name)}</strong><small>${escapeHtml(agent.role)} · ${escapeHtml(agent.lifecycle_type)}</small></div><span class="registry-state ${cls}">${escapeHtml(state)}</span><div class="source-row-actions">${actions}</div></div>`;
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
  if (!confirm('Delete this agent and all of its subagents, permissions and private memory? Historical task events are retained.')) return;
  try { await api(`/api/v1/agents/${id}?cascade=true`, { method: 'DELETE' }); await refresh(true); }
  catch (error) { alert(error.message); }
}


function renderTools(data) {
  const servers = data.mcp_servers || [];
  $('mcpServerCount').textContent = `${servers.length} configured`;
  $('mcpRegistry').innerHTML = servers.length ? servers.map(server => `<div class="compact-row"><div><strong>${escapeHtml(server.name)}</strong><small>${escapeHtml(server.transport)} · ${server.tool_count} tools</small></div><span class="status-text ${server.status === 'error' ? 'error' : ''}">${escapeHtml(server.status.toUpperCase())}</span><div class="source-row-actions">${server.status === 'stopped' ? `<button class="small-button success" data-mcp-resume="${escapeHtml(server.name)}">Resume</button>` : `<button class="small-button danger" data-mcp-stop="${escapeHtml(server.name)}">Stop</button>`}<button class="small-button danger" data-mcp-delete="${escapeHtml(server.name)}">Delete</button></div></div>`).join('') : '<p class="empty-note">No external MCP servers configured. Add entries through MCP_SERVERS_JSON.</p>';
  $('mcpRegistry').querySelectorAll('[data-mcp-stop]').forEach(button => button.addEventListener('click', () => mcpServerAction(button.dataset.mcpStop, 'stop')));
  $('mcpRegistry').querySelectorAll('[data-mcp-resume]').forEach(button => button.addEventListener('click', () => mcpServerAction(button.dataset.mcpResume, 'resume')));
  $('mcpRegistry').querySelectorAll('[data-mcp-delete]').forEach(button => button.addEventListener('click', () => deleteMcpServer(button.dataset.mcpDelete)));
  const tools = data.tools || [];
  $('toolCount').textContent = `${tools.length} tools`;
  $('toolRegistry').innerHTML = tools.length ? tools.map(tool => `<div class="tool-chip"><strong>${escapeHtml(tool.name)}</strong><small>${escapeHtml(tool.provider)}${tool.server ? ' · ' + escapeHtml(tool.server) : ''}</small></div>`).join('') : '<p class="empty-note">No tools registered.</p>';
}

async function mcpServerAction(name, action) {
  try { await api(`/api/v1/tools/servers/${encodeURIComponent(name)}/${action}`, { method: 'POST' }); await refresh(true); }
  catch (error) { alert(error.message); }
}
async function deleteMcpServer(name) {
  if (!confirm(`Remove MCP server ${name} from this running session? It will return after restart unless removed from MCP_SERVERS_JSON.`)) return;
  try { await api(`/api/v1/tools/servers/${encodeURIComponent(name)}`, { method: 'DELETE' }); await refresh(true); }
  catch (error) { alert(error.message); }
}

function renderExecutions(data) {
  const tasks = data.tasks || [];
  $('executionRows').innerHTML = tasks.length ? tasks.map(task => {
    const secs = durationSeconds(task.started_at, task.finished_at);
    const canStop = ['queued', 'running', 'cancel_requested', 'awaiting_approval', 'scheduled', 'blocked', 'needs_configuration'].includes(task.status);
    const canDelete = !['running', 'cancel_requested'].includes(task.status);
    return `<tr><td class="task-cell"><strong title="${escapeHtml(task.prompt)}">${escapeHtml(task.prompt.slice(0, 66))}${task.prompt.length > 66 ? '…' : ''}</strong><small>${escapeHtml(task.id)}</small></td><td>${escapeHtml(task.execution_mode)}</td><td><span class="status-tag ${stateClass(task.status)}">${escapeHtml(task.status)}</span></td><td>${secs == null ? '—' : `${secs.toFixed(1)}s`}</td><td>${compactNumber(task.usage?.total_tokens)}</td><td>${formatDate(task.created_at)}</td><td><button class="small-button" data-open-task="${escapeHtml(task.id)}">Inspect</button>${task.status === 'completed' ? ` <button class="small-button" data-show-result="${escapeHtml(task.id)}">Result</button>` : ''}${canStop ? ` <button class="small-button danger" data-stop-task="${escapeHtml(task.id)}">Stop</button>` : ''}${canDelete ? ` <button class="small-button danger" data-delete-task="${escapeHtml(task.id)}">Delete</button>` : ''}</td></tr>`;
  }).join('') : '<tr><td colspan="7" class="empty-note">No executions yet. Create the first workflow.</td></tr>';
  $('executionRows').querySelectorAll('[data-open-task]').forEach(button => button.addEventListener('click', () => {
    window.AgentoodleLineage?.selectJob(button.dataset.openTask);
    navigate('lineage');
  }));
  $('executionRows').querySelectorAll('[data-show-result]').forEach(button => button.addEventListener('click', () => showResult(button.dataset.showResult)));
  $('executionRows').querySelectorAll('[data-stop-task]').forEach(button => button.addEventListener('click', () => stopTask(button.dataset.stopTask)));
  $('executionRows').querySelectorAll('[data-delete-task]').forEach(button => button.addEventListener('click', () => deleteTask(button.dataset.deleteTask)));
}

async function stopTask(id) {
  try { await api(`/api/v1/tasks/${id}/stop`, { method: 'POST' }); await refresh(true); }
  catch (error) { alert(error.message); }
}
async function deleteTask(id) {
  if (!confirm('Delete this execution record?')) return;
  try { await api(`/api/v1/tasks/${id}`, { method: 'DELETE' }); if (selectedTaskId === id) selectedTaskId = ''; await refresh(true); }
  catch (error) { alert(error.message); }
}


function renderBars(containerId, values) {
  const entries = Object.entries(values || {}).sort((a, b) => b[1] - a[1]);
  if (!entries.length) { $(containerId).innerHTML = '<p class="empty-note">No data recorded yet.</p>'; return; }
  const max = Math.max(1, ...entries.map(([, value]) => Number(value)));
  $(containerId).innerHTML = entries.map(([label, value]) => `<div class="bar-row"><span>${escapeHtml(label)}</span><div class="bar-track"><i style="width:${Math.max(0, Number(value) / max * 100)}%"></i></div><b>${Number(value)}</b></div>`).join('');
}

function renderSnapshot(data) {
  snapshot = data;
  lastUpdated = new Date(data.updated_at || Date.now());
  $('updatedAt').textContent = lastUpdated.toLocaleTimeString();
  renderMetrics(data);
  renderExecutionSelect(data.tasks || [], data.selected_task);
  if (!selectedAgentId || !(data.selected_task_agents || []).some(agent => agent.id === selectedAgentId)) {
    selectedAgentId = data.selected_task_agents?.find(agent => agent.state === 'running')?.id || data.selected_task_agents?.[0]?.id || '';
  }
  renderFlow(data);
  renderAgentDetail(data);
  renderTimeline(data);
  renderLogs(data);
  renderHealth(data);
  renderAgents(data);
  renderTools(data);
  renderExecutions(data);
  renderBars('taskOutcomeBars', data.metrics?.task_status_counts || {});
  renderBars('memoryBars', data.metrics?.memory_breakdown || {});
  $('pollStatus').textContent = ($('liveToggle').checked !== false) ? 'Polling every 2 sec' : 'Live polling paused';
}

async function refreshApprovals() {
  try {
    const [allRequests, grants] = await Promise.all([
      api('/api/v1/approvals?status=pending&limit=100'),
      api('/api/v1/approvals/grants?limit=200')
    ]);
    const requests = allRequests.filter(item => !item.is_hitl);
    if ($('homeApprovalText')) $('homeApprovalText').textContent = requests.length ? `${requests.length} request${requests.length === 1 ? '' : 's'} need your approval` : 'No requests waiting';
    if (!$('approvalRequests')) return;  // the old Permissions page is gone: everything is in Approvals
    $('approvalCount').textContent = `${requests.length} pending`;
    $('navApprovalBadge').textContent = String(requests.length);
    $('navApprovalBadge').hidden = requests.length === 0;
    $('homeApprovalText').textContent = requests.length ? `${requests.length} request${requests.length === 1 ? '' : 's'} need your approval` : 'No requests waiting';
    $('approvalRequests').innerHTML = requests.length ? requests.map(item => `
      <article class="approval-card">
        <div class="approval-card-top"><span class="approval-kind">${escapeHtml(item.request_type.replaceAll('_',' '))}</span><span class="approval-pending">PENDING</span></div>
        <strong>${escapeHtml(item.agent_name)}</strong><div class="approval-resource">${escapeHtml(item.resource_name)}</div>
        <p>${escapeHtml(item.description || 'Tool access requested by the workflow planner.')}</p>
        <small>${escapeHtml(item.task_prompt || 'Agent permission request')}</small>
        ${item.request_type === 'tool_creation' ? `${(item.scope?.risk_notes || []).length ? `<div class="ct-risk">⚠ Code ${escapeHtml(item.scope.risk_notes.join(', '))}</div>` : '<div class="ct-safe">No risky operations detected — still read the code</div>'}<details class="ct-code" open><summary>Proposed code (runs in the isolated Python sandbox after approval)</summary><pre>${escapeHtml(item.scope?.code || '')}</pre><pre>${escapeHtml(JSON.stringify(item.scope?.parameters || {}, null, 2))}</pre></details>` : ''}
        <div class="approval-actions"><button class="small-button approve-button" data-approve="${escapeHtml(item.id)}">Approve</button><button class="small-button reject-button" data-reject="${escapeHtml(item.id)}">Reject</button><button class="small-button danger" data-dismiss="${escapeHtml(item.id)}">Delete</button></div>
      </article>`).join('') : '<div class="approval-empty"><span>✓</span><strong>All clear</strong><small>No pending tool permission requests.</small></div>';
    $('permissionGrants').innerHTML = grants.length ? grants.map(item => `<div class="compact-row"><div><strong>${escapeHtml(item.agent_name)} · ${escapeHtml(item.resource_name)}</strong><small>${escapeHtml(item.resource_type)} / ${escapeHtml(item.permission)} · scope ${escapeHtml(JSON.stringify(item.scope || {}))}</small></div><button class="small-button danger" data-revoke-grant="${escapeHtml(item.id)}">Revoke</button></div>`).join('') : '<p class="empty-note">No active permission grants.</p>';
    $('approvalRequests').querySelectorAll('[data-approve]').forEach(button => button.addEventListener('click', async () => {
      button.disabled = true;
      try { await api(`/api/v1/approvals/${button.dataset.approve}/approve`, { method: 'POST', body: JSON.stringify({ actor: 'dashboard-user' }) }); await refreshApprovals(); await refresh(true); }
      catch (error) { alert(error.message); button.disabled = false; }
    }));
    $('approvalRequests').querySelectorAll('[data-reject]').forEach(button => button.addEventListener('click', async () => {
      button.disabled = true;
      try { await api(`/api/v1/approvals/${button.dataset.reject}/reject`, { method: 'POST', body: JSON.stringify({ actor: 'dashboard-user', reason: 'Rejected in Agentoodle dashboard' }) }); await refreshApprovals(); await refresh(true); }
      catch (error) { alert(error.message); button.disabled = false; }
    }));
    $('approvalRequests').querySelectorAll('[data-dismiss]').forEach(button => button.addEventListener('click', async () => {
      button.disabled = true;
      try { await api(`/api/v1/approvals/${button.dataset.dismiss}`, { method: 'DELETE' }); await refreshApprovals(); await refresh(true); }
      catch (error) { alert(error.message); button.disabled = false; }
    }));
    $('permissionGrants').querySelectorAll('[data-revoke-grant]').forEach(button => button.addEventListener('click', async () => {
      if (!confirm('Revoke this permission immediately?')) return;
      button.disabled = true;
      try { await api(`/api/v1/approvals/grants/${button.dataset.revokeGrant}`, { method: 'DELETE' }); await refreshApprovals(); }
      catch (error) { alert(error.message); button.disabled = false; }
    }));
  } catch (error) {
    if (!$('approvalRequests')) return;
    $('approvalRequests').innerHTML = `<p class="empty-note">Could not load approvals: ${escapeHtml(error.message)}</p>`;
    $('permissionGrants').innerHTML = `<p class="empty-note">Could not load permission grants: ${escapeHtml(error.message)}</p>`;
  }
}

function showError(error) {
  $('pollStatus').textContent = error.message || 'Dashboard update failed';
  console.error(error);
}

async function refresh(force = false) {
  if (refreshBusy || (!($('liveToggle').checked !== false) && !force)) return;
  refreshBusy = true;
  try {
    await pollOllama();
    const query = selectedTaskId ? `?task_id=${encodeURIComponent(selectedTaskId)}` : '';
    const data = await api(`/api/v1/ops/live${query}`);
    renderSnapshot(data);
    await refreshApprovals();
    refreshAiBoardCatalog(false).catch(error => console.warn('AI Board refresh failed', error));
  } catch (error) {
    showError(error);
  } finally {
    refreshBusy = false;
  }
}

async function showResult(taskId) {
  try {
    const task = await api(`/api/v1/tasks/${taskId}`);
    $('resultBody').textContent = task.result?.final_output || JSON.stringify(task.result || { error: task.error }, null, 2);
    $('resultDialog').showModal();
  } catch (error) { alert(error.message); }
}

$('closeTaskDialog').addEventListener('click', () => $('taskDialog').close());
$('closeResultDialog').addEventListener('click', () => $('resultDialog').close());
$('refreshBtn').addEventListener('click', () => refresh(true));
$('executionSelect').addEventListener('change', () => {
  selectedTaskId = $('executionSelect').value;
  selectedAgentId = '';
  refresh(true);
});
$('liveToggle').addEventListener('change', () => {
  $('pollStatus').textContent = ($('liveToggle').checked !== false) ? 'Polling every 2 sec' : 'Live polling paused';
  if (($('liveToggle').checked !== false)) refresh(true);
});
$('logFilter').addEventListener('change', () => { if (snapshot) renderLogs(snapshot); });
document.querySelectorAll('[data-detail-tab]').forEach(button => button.addEventListener('click', () => {
  detailTab = button.dataset.detailTab;
  if (snapshot) renderAgentDetail(snapshot);
}));

$('defImport').addEventListener('click', async () => {
  const file = $('defFile').files[0];
  if (!file) { setMessage('defMsg', 'Choose a JSON file first', 'error'); return; }
  let definition;
  try { definition = JSON.parse(await file.text()); } catch { setMessage('defMsg', 'The file is not valid JSON', 'error'); return; }
  setMessage('defMsg', `Creating ${(definition.agents || []).length} agents…`);
  try {
    const data = await api('/api/v1/plans/import', { method: 'POST', headers: { 'X-Agentoodle-Client': 'ui' },
      body: JSON.stringify({ definition, timezone: $('planTimezone').value || 'Asia/Kolkata', retain_memory: $('retainMemory').checked }) });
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
  message.textContent = 'Planning with Ollama and creating agent hierarchy…';
  try {
    const runNowValue = $('runNow').value;
    const data = await api('/api/v1/plans', {
      method: 'POST',
      headers: { 'X-Agentoodle-Client': 'ui' },
      body: JSON.stringify({
        prompt: $('prompt').value,
        timezone: $('planTimezone').value || 'Asia/Kolkata',
        run_now: runNowValue === '' ? null : runNowValue === 'true',
        retain_memory: $('retainMemory').checked,
      }),
    });
    selectedTaskId = data.task_id;
    selectedAgentId = '';
    const pending = (data.approval_requests || []).filter(item => item.status === 'pending').length;
    const names = (data.agents || []).map(agent => agent.name).join(', ');
    message.textContent = `${data.agents?.length || 0} agents created · ${pending} permission approvals · ${data.status}`;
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
  agents: [['agents', 'Agents'], ['memory', 'Memory'], ['lineage', 'Lineage']],
  profile: [['profile', 'Profile'], ['memory', 'Memory']],
  jobs: [['jobs', 'Jobs'], ['deliveries', 'Deliveries'], ['executions', 'Run history'], ['workflows', 'Job designer'], ['schedules', 'Reminders']],
  tools: [['tools', 'MCP & tools'], ['integrations', 'Integrations']],
  overseer: [['overseer', 'Overseer'], ['overseer-live', 'Live Intelligence'], ['overview', 'Metrics']],
};
const SECTION_OF = Object.fromEntries(Object.entries(SECTIONS).flatMap(([sec, items]) => items.map(([r]) => [r, sec])));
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
  if (route === 'integrations') window.AgentoodleIntegrations?.refresh().catch(console.warn);
  if (route === 'workflows') window.AgentoodleWorkflows?.refresh().catch(console.warn);
  if (route === 'approvals') window.AgentoodleApprovals?.refresh().catch(console.warn);
  if (route === 'jobs') window.AgentoodleJobs?.refresh().catch(console.warn);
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

function renderSourceKindFields() {
  const kind = $('sourceKind').value;
  const sql = kind === 'mysql' || kind === 'postgresql';
  $('sourceConnectionLabel').classList.toggle('hidden', !sql);
  $('sourceRestLabel').classList.toggle('hidden', kind !== 'rest');
  $('sourceRestPathLabel').classList.toggle('hidden', kind !== 'rest');
  $('sourceRestHeadersLabel').classList.toggle('hidden', kind !== 'rest');
  $('sourceFilesystemLabel').classList.toggle('hidden', kind !== 'filesystem');
  $('connectSourceBtn').textContent = kind === 'rest' ? 'Connect REST API' : kind === 'filesystem' ? 'Track folder' : 'Connect database';
}

function renderAiSources() {
  $('aiBoardCount').textContent = `${aiApps.length} boards`;
  const chatSourceSelect = $('chatSourceSelect');
  const selectedChatSources = new Set(Array.from(chatSourceSelect.selectedOptions || []).map(option => option.value));
  chatSourceSelect.innerHTML = aiSources.filter(source => source.status === 'active').map(source =>
    `<option value="${escapeHtml(source.id)}" ${selectedChatSources.has(source.id) ? 'selected' : ''}>${escapeHtml(source.name)} · ${escapeHtml(source.kind)}</option>`
  ).join('') || '<option disabled>No connected sources yet</option>';
  const targetApp = $('chatTargetApp');
  const previousTarget = targetApp.value;
  targetApp.innerHTML = `<option value="">Create something new</option>${aiApps.filter(app => app.status !== 'deleted').map(app => `<option value="${escapeHtml(app.id)}">${escapeHtml(app.name)}</option>`).join('')}`;
  if (previousTarget) targetApp.value = previousTarget;
  $('sourcePickList').innerHTML = aiSources.length ? aiSources.map(source => `
    <label class="source-pick-item"><input class="source-pick" type="checkbox" value="${escapeHtml(source.id)}" ${source.status === 'active' ? 'checked' : 'disabled'}>
      <span>${escapeHtml(source.name)} <small>· ${escapeHtml(source.kind)} · ${escapeHtml(source.status)}</small></span></label>`).join('') : '<p class="empty-note">Connect a database or upload a file first.</p>';
  $('aiSourceList').innerHTML = aiSources.length ? aiSources.map(source => `
    <div class="source-row"><div class="source-row-main"><strong>${escapeHtml(source.name)}</strong><small>${escapeHtml(source.kind)} · ${escapeHtml(source.status)} · ${(source.schema?.tables || []).length} tables</small></div>
      <div class="source-row-actions">${source.status === 'active' ? `<button class="small-button danger" data-source-stop="${escapeHtml(source.id)}">Stop</button>` : `<button class="small-button success" data-source-resume="${escapeHtml(source.id)}">Resume</button>`}<button class="small-button danger" data-source-delete="${escapeHtml(source.id)}">Delete</button></div></div>`).join('') : '<p class="empty-note">No data sources connected yet.</p>';
  $('aiSourceList').querySelectorAll('[data-source-stop]').forEach(button => button.addEventListener('click', () => sourceAction(button.dataset.sourceStop, 'stop')));
  $('aiSourceList').querySelectorAll('[data-source-resume]').forEach(button => button.addEventListener('click', () => sourceAction(button.dataset.sourceResume, 'resume')));
  $('aiSourceList').querySelectorAll('[data-source-delete]').forEach(button => button.addEventListener('click', () => deleteSource(button.dataset.sourceDelete)));
}

function renderAiApps() {
  $('aiBoardList').innerHTML = aiApps.length ? aiApps.map(app => `
    <article class="board-card ${activeAiApp?.id === app.id ? 'selected' : ''}">
      <h3>${escapeHtml(app.name)}</h3><p>${escapeHtml(app.description || '')}</p>
      <small>${escapeHtml(app.status.toUpperCase())} · v${app.spec_version} · ${(app.spec?.widgets || []).length} widgets · ${app.refresh_seconds}s refresh</small>
      <div class="board-actions"><button class="small-button" data-open-board="${escapeHtml(app.id)}">Open</button>
        ${app.status === 'active' ? `<button class="small-button danger" data-stop-board="${escapeHtml(app.id)}">Stop</button>` : `<button class="small-button success" data-resume-board="${escapeHtml(app.id)}">Resume</button>`}
        <button class="small-button danger" data-delete-board="${escapeHtml(app.id)}">Delete</button></div>
    </article>`).join('') : '<p class="empty-note">No AI Boards yet. Describe one here or ask for it in Chat.</p>';
  $('aiBoardList').querySelectorAll('[data-open-board]').forEach(button => button.addEventListener('click', () => openAiBoard(button.dataset.openBoard)));
  $('aiBoardList').querySelectorAll('[data-stop-board]').forEach(button => button.addEventListener('click', () => boardAction(button.dataset.stopBoard, 'stop')));
  $('aiBoardList').querySelectorAll('[data-resume-board]').forEach(button => button.addEventListener('click', () => boardAction(button.dataset.resumeBoard, 'resume')));
  $('aiBoardList').querySelectorAll('[data-delete-board]').forEach(button => button.addEventListener('click', () => deleteBoard(button.dataset.deleteBoard)));
}

async function refreshAiBoardCatalog(force = false) {
  if (aiCatalogBusy || (!force && Date.now() - lastAiCatalogRefresh < 7000)) return;
  aiCatalogBusy = true;
  try {
    const [sources, apps, schedules, agents] = await Promise.all([
      Promise.resolve([]), api('/api/v1/apps'), api('/api/v1/schedules'), api('/api/v1/agents')
    ]);
    aiSources = sources;
    aiApps = apps;
    renderAiSources();
    window.AgentoodleChat?.syncBoards();
    renderAiApps();
    renderSchedules(schedules);
    const previousAgent = $('lineageAgentSelect').value;
    $('lineageAgentSelect').innerHTML = `<option value="">Connect an agent…</option>${agents.map(agent => `<option value="${escapeHtml(agent.id)}">${escapeHtml(agent.name)}</option>`).join('')}`;
    if (previousAgent) $('lineageAgentSelect').value = previousAgent;
    const previousSource = $('lineageSourceSelect').value;
    $('lineageSourceSelect').innerHTML = `<option value="">Connect a data source…</option>${sources.filter(source => source.status === 'active').map(source => `<option value="${escapeHtml(source.id)}">${escapeHtml(source.name)}</option>`).join('')}`;
    if (previousSource) $('lineageSourceSelect').value = previousSource;
    lastAiCatalogRefresh = Date.now();
    if (activeAiApp) {
      const refreshed = apps.find(app => app.id === activeAiApp.id);
      if (refreshed) activeAiApp = refreshed;
      else closeAiBoard();
    }
  } catch (error) {
    setMessage('sourceMessage', `Could not load AI Board resources: ${error.message}`, 'error');
  } finally {
    aiCatalogBusy = false;
  }
}

function renderSchedules(schedules) {
  $('scheduleListCount').textContent = `${schedules.length} schedules`;
  $('scheduleList').innerHTML = schedules.length ? schedules.map(item => `
    <div class="schedule-row"><div class="schedule-row-main"><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(item.cron_expression)} · ${escapeHtml(item.timezone)} · ${item.enabled ? 'enabled' : 'stopped'} · next ${formatDate(item.next_run_at)}</small></div>
      <div class="schedule-row-actions">${item.enabled ? `<button class="small-button danger" data-schedule-stop="${escapeHtml(item.id)}">Stop</button>` : `<button class="small-button success" data-schedule-resume="${escapeHtml(item.id)}">Resume</button>`}<button class="small-button danger" data-schedule-delete="${escapeHtml(item.id)}">Delete</button></div></div>`).join('') : '<p class="empty-note">No schedules configured.</p>';
  $('scheduleList').querySelectorAll('[data-schedule-stop]').forEach(button => button.addEventListener('click', () => scheduleAction(button.dataset.scheduleStop, 'disable')));
  $('scheduleList').querySelectorAll('[data-schedule-resume]').forEach(button => button.addEventListener('click', () => scheduleAction(button.dataset.scheduleResume, 'enable')));
  $('scheduleList').querySelectorAll('[data-schedule-delete]').forEach(button => button.addEventListener('click', () => deleteSchedule(button.dataset.scheduleDelete)));
}

async function connectDataSource() {
  const kind = $('sourceKind').value;
  const name = $('sourceName').value.trim();
  if (!name) { setMessage('sourceMessage', 'Enter a source name.', 'error'); return; }
  const button = $('connectSourceBtn'); button.disabled = true;
  setMessage('sourceMessage', 'Connecting and discovering schema…');
  try {
    let source;
    if (kind === 'rest') {
      let headers = {};
      const rawHeaders = $('sourceRestHeaders').value.trim();
      if (rawHeaders) headers = JSON.parse(rawHeaders);
      source = await api('/api/v1/data-sources/rest', { method: 'POST', body: JSON.stringify({
        name, base_url: $('sourceRestUrl').value.trim(), sample_path: $('sourceRestPath').value.trim() || '/', headers
      }) });
      $('sourceRestHeaders').value = '';
    } else if (kind === 'filesystem') {
      source = await api('/api/v1/data-sources/filesystem', { method: 'POST', body: JSON.stringify({
        name, relative_path: $('sourceFilesystemPath').value.trim() || 'tracked_files'
      }) });
    } else {
      source = await api('/api/v1/data-sources', { method: 'POST', body: JSON.stringify({
        name, kind, connection_url: $('sourceConnection').value.trim()
      }) });
      $('sourceConnection').value = '';
    }
    setMessage('sourceMessage', `Connected ${source.name}; discovered ${(source.schema?.tables || []).length} table(s).`, 'good');
    $('sourceName').value = '';
    await refreshAiBoardCatalog(true);
  } catch (error) { setMessage('sourceMessage', error.message, 'error'); }
  finally { button.disabled = false; }
}

async function uploadDataSource() {
  const file = $('sourceFile').files?.[0];
  if (!file) { setMessage('sourceMessage', 'Choose a CSV, JSON or XLSX file first.', 'error'); return; }
  const form = new FormData();
  form.append('name', $('sourceName').value.trim() || file.name.replace(/\.[^.]+$/, ''));
  form.append('file', file);
  $('uploadSourceBtn').disabled = true;
  setMessage('sourceMessage', `Importing ${file.name}…`);
  try {
    const source = await apiForm('/api/v1/data-sources/upload', form);
    $('sourceFile').value = ''; $('sourceFile').dispatchEvent(new Event('change'));
    $('sourceName').value = '';
    setMessage('sourceMessage', `Imported ${source.name}; ${source.config?.row_count ?? 0} rows available.`, 'good');
    await refreshAiBoardCatalog(true);
  } catch (error) { setMessage('sourceMessage', error.message, 'error'); }
  finally { $('uploadSourceBtn').disabled = false; }
}

async function sourceAction(id, action) {
  try { await api(`/api/v1/data-sources/${id}/${action}`, { method: 'POST' }); await refreshAiBoardCatalog(true); }
  catch (error) { alert(error.message); }
}
async function deleteSource(id) {
  if (!confirm('Delete this data source and remove its saved connection credentials? Linked AI Boards will be stopped.')) return;
  try { await api(`/api/v1/data-sources/${id}`, { method: 'DELETE' }); await refreshAiBoardCatalog(true); if (activeAiApp) await loadBoardLineage(); }
  catch (error) { alert(error.message); }
}

async function generateAiBoard() {
  const prompt = $('appPrompt').value.trim();
  const sourceIds = Array.from(document.querySelectorAll('.source-pick:checked')).map(input => input.value);
  if (!prompt) { setMessage('appGenerateMessage', 'Describe the dashboard you want.', 'error'); return; }
  const button = $('generateBoardBtn'); button.disabled = true;
  setMessage('appGenerateMessage', sourceIds.length ? 'Ollama is designing the dashboard and validating its data queries…' : 'Ollama is designing a workspace schema and dashboard…');
  try {
    const app = await api('/api/v1/apps/generate', { method: 'POST', body: JSON.stringify({ prompt, source_ids: sourceIds }) });
    $('appPrompt').value = '';
    setMessage('appGenerateMessage', `${app.name} created with ${(app.spec?.widgets || []).length} widgets.`, 'good');
    await refreshAiBoardCatalog(true);
    await openAiBoard(app.id);
  } catch (error) { setMessage('appGenerateMessage', error.message, 'error'); }
  finally { button.disabled = false; }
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
  if (!confirm('Permanently delete this AI Board and its saved versions/lineage?')) return;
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
    $('activeBoardDescription').textContent = activeAiApp.description || '';
    $('activeBoardPanel').scrollIntoView({ behavior: 'smooth', block: 'start' });
    await loadBoardLineage();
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

async function loadBoardLineage() {
  if (!activeAiApp) return;
  try {
    const lineage = await api(`/api/v1/apps/${activeAiApp.id}/lineage`);
    $('boardLineage').innerHTML = lineage.nodes.map(node => `<span class="lineage-node ${escapeHtml(node.type)}">${node.type === 'app' ? '▦' : node.type === 'agent' ? '♙' : node.type === 'task' ? '▷' : '▤'} ${escapeHtml(node.label)}</span>`).join('<span class="lineage-edge">↔</span>') || '<p class="empty-note">No lineage links.</p>';
    if (lineage.edges.length) $('boardLineage').insertAdjacentHTML('beforeend', `<div class="lineage-edges-text">${lineage.edges.map(edge => `<span><small>${escapeHtml(edge.from.split(':')[0])} → ${escapeHtml(edge.to.split(':')[0])}: ${escapeHtml(edge.label)}</small> <button class="small-button danger" data-lineage-delete="${escapeHtml(edge.id)}">×</button></span>`).join(' ')}</div>`);
    $('boardLineage').querySelectorAll('[data-lineage-delete]').forEach(button => button.addEventListener('click', async () => { if (!confirm('Remove this lineage connection?')) return; try { await api(`/api/v1/apps/${activeAiApp.id}/lineage/${button.dataset.lineageDelete}`, { method: 'DELETE' }); await loadBoardLineage(); } catch (error) { alert(error.message); } }));
  } catch (error) { $('boardLineage').textContent = error.message; }
}

async function updateActiveBoard() {
  if (!activeAiApp) return;
  const prompt = $('appChangePrompt').value.trim();
  if (!prompt) { alert('Describe the change you want to make.'); return; }
  $('updateBoardBtn').disabled = true;
  try {
    activeAiApp = await api(`/api/v1/apps/${activeAiApp.id}/update`, { method: 'POST', body: JSON.stringify({ prompt }) });
    $('appChangePrompt').value = '';
    $('activeBoardTitle').textContent = activeAiApp.name;
    $('activeBoardDescription').textContent = activeAiApp.description || '';
    await refreshAiBoardCatalog(true);
    await loadBoardLineage();
    await refreshBoardData();
  } catch (error) { alert(error.message); }
  finally { $('updateBoardBtn').disabled = false; }
}

async function connectLineage(type) {
  if (!activeAiApp) return;
  const value = type === 'agent' ? $('lineageAgentSelect').value : $('lineageSourceSelect').value;
  if (!value) { alert(`Select a ${type} first.`); return; }
  const payload = type === 'agent' ? { agent_id: value, relation_type: 'connected_to' } : { source_id: value, relation_type: 'reads_from' };
  try {
    await api(`/api/v1/apps/${activeAiApp.id}/lineage`, { method: 'POST', body: JSON.stringify(payload) });
    if (type === 'source' && !activeAiApp.source_ids.includes(value)) activeAiApp.source_ids.push(value);
    await loadBoardLineage();
    await refreshAiBoardCatalog(true);
  } catch (error) { alert(error.message); }
}

async function scheduleAction(id, action) {
  try { await api(`/api/v1/schedules/${id}/${action}`, { method: 'POST' }); await refreshAiBoardCatalog(true); }
  catch (error) { alert(error.message); }
}
async function deleteSchedule(id) {
  if (!confirm('Delete this schedule? Future runs will no longer be created. Existing executions are retained.')) return;
  try { await api(`/api/v1/schedules/${id}`, { method: 'DELETE' }); await refreshAiBoardCatalog(true); }
  catch (error) { alert(error.message); }
}


// ---------------------------------------------------------------------------
// One chat entry point: natural-language workflows + dynamic AI Boards
// ---------------------------------------------------------------------------
function selectedChatSourceIds() {
  return Array.from($('chatSourceSelect').selectedOptions || []).filter(option => !option.disabled).map(option => option.value);
}

function renderChatResult(data) {
  const task = data.task;
  const app = data.app;
  const taskHtml = task ? `<div class="chat-result-item"><div><strong>Job created</strong><small>${escapeHtml(task.status)} · ${task.approval_count || 0} permission approvals · ${task.agent_ids?.length || 0} specialist agents</small></div><button class="small-button" data-chat-execution="${escapeHtml(task.id)}">View execution</button></div>` : '';
  const appHtml = app ? `<div class="chat-result-item"><div><strong>${data.kind === 'app_updated' ? 'AI Board updated:' : 'AI Board created:'} ${escapeHtml(app.name)}</strong><small>${(app.spec?.widgets || []).length} widgets · ${escapeHtml(app.status)} · refresh ${app.refresh_seconds}s</small></div><button class="small-button" data-chat-board="${escapeHtml(app.id)}">Open AI Board</button></div>` : '';
  const sourceHtml = data.source ? `<div class="chat-result-note">Created data source: ${escapeHtml(data.source.name)} (${escapeHtml(data.source.kind)}).</div>` : '';
  const planningHtml = data.planning_error ? `<div class="widget-error">Dashboard was created, but workflow planning needs attention: ${escapeHtml(data.planning_error)}</div>` : '';
  $('chatResult').innerHTML = `<div class="chat-result-card"><div class="chat-result-head"><span>✳</span><div><strong>${escapeHtml(data.message || 'Agentoodle completed your request.')}</strong><small>${escapeHtml(data.kind || 'result')}</small></div></div>${taskHtml}${appHtml}${sourceHtml}${planningHtml}</div>`;
  $('chatResult').querySelectorAll('[data-chat-board]').forEach(button => button.addEventListener('click', async () => {
    navigate('boards');
    await refreshAiBoardCatalog(true);
    await openAiBoard(button.dataset.chatBoard);
  }));
  $('chatResult').querySelectorAll('[data-chat-execution]').forEach(button => button.addEventListener('click', async () => {
    window.AgentoodleLineage?.selectJob(button.dataset.chatExecution);
    navigate('lineage');
  }));
}

async function sendChatRequest() {
  const prompt = $('chatPrompt').value.trim();
  if (!prompt) { setMessage('chatMessage', 'Describe what you want Agentoodle to build or do.', 'error'); return; }
  const button = $('chatSendBtn'); button.disabled = true;
  let sourceIds = selectedChatSourceIds();
  setMessage('chatMessage', 'Main Orchestrator is understanding your request…');
  try {
    const file = $('chatFile').files?.[0];
    if (file) {
      const form = new FormData();
      form.append('name', file.name.replace(/\.[^.]+$/, ''));
      form.append('file', file);
      setMessage('chatMessage', `Importing ${file.name}…`);
      const source = await apiForm('/api/v1/data-sources/upload', form);
      sourceIds = [...sourceIds, source.id];
      $('chatFile').value = ''; $('chatFile').dispatchEvent(new Event('change'));
      await refreshAiBoardCatalog(true);
    }
    const result = await api('/api/v1/chat', { method: 'POST', body: JSON.stringify({
      prompt, source_ids: sourceIds, timezone: 'Asia/Kolkata', retain_memory: true, create_workspace_if_needed: true, app_id: $('chatTargetApp').value || null
    }) });
    renderChatResult(result);
    $('chatPrompt').value = '';
    $('chatTargetApp').value = '';
    setMessage('chatMessage', 'Request processed.', 'good');
    await refresh(true);
    await refreshAiBoardCatalog(true);
    refreshGlobalLineage(true).catch(console.warn);
    refreshMemoryInventory(true).catch(console.warn);
    if (result.task?.approval_count) setMessage('chatMessage', `Request processed. ${result.task.approval_count} approval(s) are waiting in Approvals.`, 'good');
  } catch (error) {
    setMessage('chatMessage', error.message, 'error');
  } finally { button.disabled = false; }
}

async function refreshGlobalLineage(force = false) {
  // The job lineage page lives in lineage.js.
  return window.AgentoodleLineage?.refresh(force);
}

let lastGlobalLineageRefresh = 0;
let lastMemoryRefresh = 0;
async function refreshMemoryInventory(force = false) {
  // The Memory explorer lives in memory.js.
  return window.AgentoodleMemory?.refresh(force);
}


$('refreshLineageBtn').addEventListener('click', () => refreshGlobalLineage(true));
$('generateBoardBtn').addEventListener('click', generateAiBoard);
$('refreshBoardBtn').addEventListener('click', () => refreshBoardData());
$('updateBoardBtn').addEventListener('click', updateActiveBoard);
$('connectAgentToBoardBtn').addEventListener('click', () => connectLineage('agent'));
refreshAiBoardCatalog(true).catch(console.warn);
refreshGlobalLineage(true).catch(console.warn);
refreshMemoryInventory(true).catch(console.warn);
setInterval(() => refreshAiBoardCatalog(false), 8000);


refresh(true);
setInterval(() => refresh(false), 2000);
setInterval(() => pollOllama(true), 15000);

// Render the page named in the URL once every module-level variable is initialised.
showRoute();
