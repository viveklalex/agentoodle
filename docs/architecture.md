# Agentoodle architecture

## Deployment shape

Agentoodle is a Python modular monolith with three process roles:

1. **API** — FastAPI control plane and browser dashboard.
2. **Worker** — claims PostgreSQL tasks using `FOR UPDATE SKIP LOCKED` and executes agent plans asynchronously.
3. **Scheduler** — APScheduler timer that checks enabled schedule rows in PostgreSQL and enqueues due workflows.

The platform has one required database: PostgreSQL. Ollama is the local model runtime. No Redis, Celery, Airflow, Neo4j, Memgraph or separate vector database is required.

## Prompt-to-execution control flow

```text
User prompt
   |
   v
Prompt Planner (Ollama JSON plan)
   |
   +--> validate DAG, parent tree, tool catalogue and schedule
   |
   v
Agent Factory
   |
   +--> agent definitions + parent/child delegation records
   +--> per-agent tool approval requests
   +--> optional recurring schedule definition (disabled initially)
   |
   v
Human approval / missing-integration gate
   |
   v
PostgreSQL task queue
   |
   v
Worker -> Workflow Engine -> Agent Runtime
   |
   +--> Ollama local model calls
   +--> Communication Gateway hand-offs
   +--> Permission Manager -> Tool Gateway -> MCP provider
   +--> Memory Manager -> PostgreSQL graph nodes/edges
   |
   v
Result + Activity + Audit + memory
```

The planner proposes the whole bounded agent DAG before execution. Child agents are associated with a parent via `parent_key` and the persistent `agent_delegations` table. Parent agents are scheduled after their child dependencies so their model context includes child outputs. The default maximum planned hierarchy depth is three, and the default maximum agent count is twelve. This MVP does not let a running LLM recursively create an unbounded runtime agent tree; new agents must be created through the planner/factory path.

## Agent definition vs runtime instance

- `agents` stores reusable definitions: role, system prompt, lifecycle type, tool grants, memory policy, parent ID and metadata.
- `agent_instances` stores a particular runtime for one task.
- `tasks` stores the objective, selected agent IDs, plan JSON, retries, lock lease and result.
- `agent_delegations` records which parent delegated to which child for a task, depth and capability manifest.

A persistent agent definition may have many task instances. Task-scoped, session-scoped and ephemeral instances are terminated on task completion or when their TTL expires. Persistent/scheduled instances are marked complete after a run but the definition remains available.

## Agent lifecycle and runtime states

Lifecycle types describe intended lifespan: `permanent`, `persistent`, `session`, `task`, `ephemeral`, `scheduled`, `event_driven`.

Runtime states are independent: `created`, `initialized`, `running`, `paused`, `completed`, `failed`, `terminated`, `archived`.

`lifecycle_manager` creates instances, records transitions and cleans expired instances. Pausing or retiring a parent revokes active child delegations and propagates pause/retire to descendants.

## Permission and approval model

- Tool access is deny-by-default.
- The planner can request only names present in the connected tool catalogue.
- Each `(agent, tool)` request becomes an `approval_requests` row.
- A human must approve each pending request before the task becomes queued or a recurring schedule becomes enabled.
- Approval adds the exact tool to `agents.allowed_tools` and creates an active `agent_permissions` grant.
- Rejecting a required capability blocks the workflow; a missing MCP provider moves the plan to `needs_configuration`.
- The permanent system Orchestrator has supervisory tool and memory visibility. That privilege is not inherited by its children.
- Delegated capability manifests are limited to explicit grants for each child; there is no implicit parent-wide access inheritance.

The dashboard approval UI is intended for trusted local development. Production use needs authenticated users, tenant isolation, HTTPS and stronger approval identity.

## MCP and tool runtime

The Tool Gateway merges built-in tools with tools discovered from configured MCP servers. The first supported external integrations are:

1. Playwright MCP for browser automation.
2. Model Context Protocol Filesystem server, rooted at the Agentoodle workspace.
3. TryCua CUA Driver MCP for computer-use actions in an interactive desktop session.

The MCP bridge keeps persistent sessions per process so stateful browser/computer sessions are reusable between calls. API and Worker each own their MCP client processes; tool calls are audited and are never automatically replayed after a transport failure because browser, filesystem and desktop actions may not be idempotent.

## PostgreSQL-backed graph memory

Agentoodle does not require Memgraph or Neo4j for its own memory. Two relational tables represent the graph:

- `memory_nodes`: private facts, interactions, task workspace notes and explicitly shared knowledge.
- `memory_edges`: directed labelled relationships between nodes.

Each node records agent namespace (or shared scope), task, memory type, provenance, confidence and optional expiry. A lightweight Python `deque` BFS traverses connected edges with a hard maximum depth of five.

Memory types:

- **STM** — recent interaction context with a short TTL.
- **WM** — task-specific working context with a task TTL.
- **LTM** — persistent fact/experience extracted by Ollama when enabled by the agent memory policy.
- **Shared** — cross-agent facts explicitly published to the global graph.

Ordinary agents retrieve their private graph and only explicitly shared nodes allowed by their policy. The system Orchestrator can inspect global agent memory for supervision. Shared memory defaults to disabled at planning time. No credentials or secret material should be written to memory.

## Scheduling and queue

The API uses `natural_language_scheduler` to parse common simple expressions (daily, weekdays, weekly, named weekday plus clock time) into APScheduler-compatible cron strings. For example, `every day at 9 AM` in the default `Asia/Kolkata` timezone becomes `0 9 * * *`.

The scheduler reads due schedules from PostgreSQL, claims them with `SKIP LOCKED`, enqueues a new task carrying the saved plan and agent definitions, and computes the next local-time occurrence. Unsupported intervals such as `every 2 days` are not silently converted into a daily schedule.

The queue uses task rows and worker lease fields. A worker heartbeat extends its lease; expired worker leases are requeued until the retry limit is reached. This is intentionally lighter than a separate message broker or durable workflow engine. For multi-day human waits, compensation workflows or durable checkpointing, consider a workflow engine in a later release.

## Live dashboard

The browser dashboard polls `GET /api/v1/ops/live` every two seconds. It shows current workflow agent flow, agent inspector details, timeline, model/tool logs, permissions, MCP inventory, token use, model latency, memory counts and service status. The API persists events to `execution_events` and security audit records to `audit_logs`.

## Optional future integrations

OpenCortyx and NVIDIA AutoOntology remain extension points only. They are not required by the MVP and are not called by the current runtime. A future adapter can ingest/normalize structured and unstructured knowledge or propose entities, relationships and schema before writing approved knowledge into the PostgreSQL graph layer.
