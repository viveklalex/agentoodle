# Integration guide

## 1. Ollama (the only LLM provider in this MVP)

Agentoodle calls Ollama's local `/api/chat` endpoint. Configure:

```env
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5:3b
OLLAMA_TIMEOUT_SECONDS=180
```

The selected model must be pulled into the Ollama instance. JSON planning and tool calling quality vary by model. For screenshot understanding from CUA, select an Ollama vision-capable model and set `OLLAMA_MODEL` to the tag you installed. The default text-only model can still work with textual accessibility trees and tool output, but cannot visually interpret screenshot image bytes.

## 2. Supported MCP providers

Agentoodle discovers each provider's tool names at startup/refresh. The discovered name has the form `mcp__<server>__<tool>`. A connected provider does **not** grant tool access: the planner requests individual tools and the user approves each request from the dashboard.

### Playwright MCP

Install Node.js 20+ on the host. Agentoodle launches the official Playwright MCP package using `npx`:

```json
{
  "playwright": {
    "transport": "stdio",
    "command": "cmd",
    "args": ["/c", "npx", "-y", "@playwright/mcp@latest", "--headless","--isolated"]
  }
}
```

On macOS/Linux, replace `cmd` + `/c` with `npx` and remove `/c` from `args`.

Playwright MCP can be run headless. If the browser binary is missing, follow the Playwright MCP installation notes for the compatible browser runtime. The provider runs with the same OS user identity as the Agentoodle process.

### Filesystem MCP

The server is explicitly rooted to Agentoodle's `workspace` directory:

```json
{
  "filesystem": {
    "transport": "stdio",
    "command": "cmd",
    "args": ["/c", "npx", "-y", "@modelcontextprotocol/server-filesystem", "./workspace"]
  }
}
```

Do not replace `./workspace` with a drive root or user profile unless you deliberately want that broader access and understand the risk. Prefer a dedicated output folder. Filesystem MCP has the effective permissions of the user running Agentoodle.

### TryCua CUA Driver MCP

Install the TryCua CUA Driver for Windows:

```powershell
irm https://cua.ai/driver/install.ps1 | iex
cua-driver doctor
```

Configure:

```json
{
  "cua": {
    "transport": "stdio",
    "command": "cua-driver",
    "args": ["mcp"]
  }
}
```

The driver must be available on `PATH`, and the Agentoodle Worker must run in the logged-in interactive Windows desktop session. Do not run it as a Windows service in Session 0. Desktop control can interact with many visible UI workflows but is not an unrestricted replacement for OS APIs; some elevated/UAC, secure desktop, locked-session or app-protected actions remain unavailable.

## 3. Windows native mode for CUA desktop control

When Agentoodle runs inside Linux Docker containers, the container cannot directly control the logged-in Windows desktop session. To use CUA Driver against the actual Windows desktop, use this deployment shape:

- Docker: PostgreSQL and Ollama only.
- Native Windows: FastAPI API, worker and APScheduler process.
- Native Windows MCP processes: Playwright, Filesystem and CUA Driver.

Create `.env` from `.env.windows.example`, review the PostgreSQL password and local workspace path, then run:

```powershell
.\scripts\setup-windows.ps1
.\scripts\run-windows.ps1
```

The native launcher opens three PowerShell windows. Keep the Worker window open in the logged-in session while using CUA. The API and worker each launch their own MCP stdio sessions; this is expected because MCP process sessions are process-local.

If you prefer to set up manually:

```powershell
# Terminal 1: PostgreSQL + Ollama
Docker compose -f docker-compose.infra.yml up -d

# Terminal 2: Python environment
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[mcp,dev]"

# Copy .env.windows.example to .env and edit credentials/provider config.

# Terminal 3: API
$env:PYTHONPATH = "src"
python -m uvicorn agentoodle.main:app --host 127.0.0.1 --port 8000

# Terminal 4: worker (interactive desktop session)
$env:PYTHONPATH = "src"
python -m agentoodle.worker

# Terminal 5: scheduler
$env:PYTHONPATH = "src"
python -m agentoodle.scheduler
```

## 4. MCP server configuration in `.env`

`MCP_SERVERS_JSON` must be one JSON object encoded as a single environment variable. The provided `.env.windows.example` includes all three integrations. Example (Windows):

```env
MCP_SERVERS_JSON='{"playwright":{"transport":"stdio","command":"cmd","args":["/c","npx","-y","@playwright/mcp@latest","--headless","--isolated"]},"filesystem":{"transport":"stdio","command":"cmd","args":["/c","npx","-y","@modelcontextprotocol/server-filesystem","./workspace"]},"cua":{"transport":"stdio","command":"cua-driver","args":["mcp"]}}'
```

Restart API and Worker after changing server configuration. The dashboard's Tools/MCP view shows discovered tools and provider status. The API also exposes `POST /api/v1/tools/refresh` to re-discover servers within the current process. On native Windows mode, restart both API and Worker after changing server definitions so both processes reload their sessions.

## 5. PostgreSQL graph memory

Agentoodle's own graph memory uses the PostgreSQL tables `memory_nodes` and `memory_edges`; no Memgraph, Neo4j or Graphiti setup is needed. The Python memory service performs bounded BFS traversal. Optional pgvector can be added later for embedding similarity, but semantic vector retrieval is not required for the first MVP.

## 6. DBMS tool access

The built-in `database_query` tool is an optional read-only PostgreSQL query connector. Configure `EXTERNAL_DATABASE_URL` only if you need to read a separate PostgreSQL source. The tool accepts a single `SELECT`, starts a read-only transaction and fetches at most 100 rows. Use a database account that is itself read-only.

For other DBMS products (MySQL, SQL Server, MongoDB, etc.), add a scoped MCP provider/connector later; do not grant arbitrary shell access just to get database connectivity.

## 7. OpenCortyx and NVIDIA AutoOntology

These are future extension points, not live MVP connectors. OpenCortyx can later normalize structured/unstructured sources; AutoOntology can later propose entity/relationship/schema definitions. Confirm their external API, auth, tenant model and data-write contract before enabling them.

## Integration memory platform (Telegram)

Connect an application, store its data in one PostgreSQL memory platform, and let only authorized agents use it.

| Table | Purpose |
|---|---|
| `integration_connections` | One row per connected app (provider, namespace such as `telegram_001`, mode, status). No secrets. |
| `integration_credentials` | The bot token, Fernet-encrypted with `DATA_SOURCE_ENCRYPTION_KEY`, stored apart from the connection and never returned by the API. |
| `integration_sync_state` | Cursor (Telegram update offset), last run/success, error, counts. |
| `integration_items` | Every message (one row per `chat_id:message_id`, the source reference agents cite). |
| `memory_namespaces` | One namespace per connection. |
| `memory_nodes` / `memory_edges` | Knowledge extracted by Ollama (`namespace` column): entities, facts, and `mentioned_in` / `stated_in` edges back to source messages. Entities that do not literally appear in the cited message are discarded. |
| `memory_permissions` | Which agent may `read` (search, list chats, sync) or `write` (send) a namespace. Deny by default. |
| `activity_events` | Every outbound API call, sync, extraction, search, send, permission change and denial with latency, agent, job and OpenTelemetry trace id; mirrored to the live event stream. |

**Modes.** *On demand* fetches when a person or an agent asks (`search_messages` with `refresh=true`, or `sync_now`). *Continuous sync* lets the worker poll `getUpdates` every N seconds and extract knowledge in the background.

**Agent tools** (per connection): `int__telegram_001__search_messages`, `__list_chats`, `__sync_now`, `__send_message`. The planner adds the read tools when a request mentions Telegram and the send tool only when it asks to send or reply. Every tool still needs approval; approving one also creates the matching `memory_permissions` row.

**Connect.** Integrations page, then Connect Telegram, then paste a token from @BotFather. Bots see only messages sent to them or posted in groups where they are members; turn off privacy mode (`/setprivacy`) to see every group message. Telegram keeps undelivered updates for 24 hours, and polling does not work while a webhook is set.

## Agent-created tools

When no tool fits, an agent can call `tool_create` with Python code that defines `run(**arguments)`. The proposal appears on Permissions with its code and risk notes ("uses the network", "deletes files", …). Nothing runs before a person approves it. Approved tools become `custom__<name>`, are granted to the proposing agent, and run in the isolated Python sandbox (`-I`, scrubbed environment, workspace folder, timeout). People can also write tools directly under MCP & tools → Custom tools, test them, and grant them to agents.

## Workflow definitions (large or hand-designed workflows)

`POST /api/v1/plans/import`, the Workflow dialog's *Import a workflow definition*, or `agentoodle import file.json` create a job from JSON (`summary`, `agents[key, name, role, system_prompt, parent_key, depends_on, requested_tools]`). The same rules apply as for planner output: catalog-only tools, one Job Leader, bounded nesting, approvals, lineage. A parent automatically waits for its children. See `docs/examples/falcon-launch-100-agents.json` for a 100-agent, three-level example.

## Agent Execution Manager

Every planned job (chat, New workflow, CLI import, schedule) runs under `orchestration/execution_manager.py`.
An agent starts the moment its dependencies resolve; up to `MAX_PARALLEL_AGENTS` run at once.

| Field in a workflow definition | Meaning |
|---|---|
| `depends_on` | Hard dependencies (sequential order). Independent agents run in parallel. |
| `dependency_mode` | `all_success` (default): every dependency must succeed, otherwise the agent is **blocked**. `any_success`: one success is enough. `all_complete`: run with whatever finished; missing inputs are named in the prompt. A coordinator waiting on its own assistants defaults to `all_complete`. |
| `optional_dependencies` | Wait for them and use their output if available; never block on them. |
| `required_outputs` | Data dependency: these must have succeeded with non-empty output. |
| `condition` | `{"node": "gate", "op": "contains", "value": "GO"}` (ops: contains, not_contains, equals, matches, succeeded, failed). False → **skipped**; agents depending only on skipped branches are skipped too. |
| `max_attempts`, `timeout_seconds`, `fallback_model`, `critical` | Retry budget (recoverable errors only), per-attempt timeout, a model tried once after retries fail, and whether a failure fails the job (the Job Leader is critical). |

Agent states: pending → waiting → running → (retrying) → succeeded | failed | timed_out | blocked | skipped | cancelled.
Errors are classified: Ollama 5xx/connection errors, empty output → recoverable (retry, then fallback);
permission or 4xx errors → fatal (no retry); timeouts → timed_out.

A single failure does not fail the job. The job ends `completed` with `result.execution.outcome` = `success` or `partial`,
or `failed` when a critical agent (the leader) cannot finish. Every transition is a `node.*` event (Executions, Lineage,
live stream) and an `execution_checkpoints` row.

* **Resume**: `POST /api/v1/executions/{id}/resume` (or *Resume from checkpoint* in Executions) re-runs only the agents that
  did not succeed. `POST /api/v1/tasks/{id}/retry?resume=false` starts from scratch. Worker re-queues of a recoverable
  failure also resume from checkpoints.
* **Cancel one agent**: `POST /api/v1/executions/{id}/nodes/{key}/cancel`; its `all_success` dependents are cancelled,
  the rest of the job continues.
* Example: `agentoodle import docs/examples/execution-policies.json --now` (gate → conditional branches, a timed-out
  audit that blocks one reviewer but not the report).
