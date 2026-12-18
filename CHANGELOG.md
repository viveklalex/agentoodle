## Unreleased

- Added a dark live control-room dashboard with agent-flow visualization, selected-agent details, execution timeline, persisted logs, health indicators, MCP/tool inventory, execution history and analytics.
- Added PostgreSQL `execution_events` for task, agent, tool and Ollama response telemetry.
- Captured Ollama prompt/completion tokens and request latency for dashboard KPIs.
- Added `GET /api/v1/ops/live`, polled every two seconds by the dashboard.

# Changelog

## 0.1.0 — MVP foundation

- FastAPI dashboard and REST API.
- Ollama local inference adapter.
- PostgreSQL metadata, queue, scheduler definitions, audit and graph-memory tables.
- Sequential and parallel workflows with task-scoped orchestrator-mediated hand-offs.
- Agent definitions, runtime instances and lifecycle metadata.
- Per-agent STM/WM/LTM graph memory and explicitly shared memory.
- Tool Gateway with local workspace tools, optional read-only external PostgreSQL query and optional MCP bridge.
- APScheduler process, async worker process and Docker Compose.
- Documentation, brand assets and tests.


## Storage isolation clarification

- Documented the per-generated-app storage decision model.
- Clarified that platform state remains in PostgreSQL while structured agent-maintained apps can receive isolated MySQL databases and users.
- Documented JSON and workspace-filesystem alternatives and the current single-`records`-table limitation.
- Added storage planner classification tests and corrected a unit-test invocation to pass the DB dependency by keyword.
