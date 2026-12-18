# API quick reference

Base URL: `http://localhost:8000`

Interactive OpenAPI docs: `/docs`

If `API_KEY` is configured, include `X-API-Key: <value>` on API requests. `/health` is intentionally open for container health checks.

## Agents

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/agents` | List definitions |
| POST | `/api/v1/agents` | Register an agent |
| GET | `/api/v1/agents/{agent_id}` | Get definition |
| POST | `/api/v1/agents/{agent_id}/activate` | Activate |
| POST | `/api/v1/agents/{agent_id}/pause` | Pause |
| POST | `/api/v1/agents/{agent_id}/retire` | Retire permanently |
| GET | `/api/v1/agents/{agent_id}/instances` | List runtime instances |
| DELETE | `/api/v1/agents/{agent_id}?cascade=true` | Delete agent hierarchy (system Orchestrator is protected) |

## Tasks

| Method | Path | Description |
|---|---|---|
| POST | `/api/v1/tasks` | Queue a sequential or parallel workflow |
| GET | `/api/v1/tasks` | List recent tasks |
| GET | `/api/v1/tasks/{task_id}` | Inspect task and result |
| POST | `/api/v1/tasks/{task_id}/stop` | Stop a queued or running task (cooperative for active work) |
| POST | `/api/v1/tasks/{task_id}/retry` | Retry a failed/cancelled task |
| DELETE | `/api/v1/tasks/{task_id}` | Delete a non-running task |

If `agent_ids` is omitted, the task is routed through the single permanent Main Orchestrator. Specialist agent definitions and instances are proposed dynamically by the prompt planner; tool permissions remain subject to approval.

## AI Boards and data sources

| Method | Path | Description |
|---|---|---|
| POST | `/api/v1/chat` | Prompt-driven workflow and/or AI Board creation/update |
| POST | `/api/v1/apps/generate` | Generate a declarative AI Board |
| GET | `/api/v1/apps` | List boards |
| GET | `/api/v1/apps/{app_id}/data` | Render board data |
| POST | `/api/v1/apps/{app_id}/stop` | Stop refreshes |
| POST | `/api/v1/apps/{app_id}/resume` | Resume board |
| DELETE | `/api/v1/apps/{app_id}` | Delete board, versions and lineage |
| POST | `/api/v1/data-sources/upload` | Upload CSV/JSON/XLSX into PostgreSQL workspace tables |
| POST | `/api/v1/data-sources/{source_id}/stop` | Stop source |
| POST | `/api/v1/data-sources/{source_id}/resume` | Resume source |
| DELETE | `/api/v1/data-sources/{source_id}` | Delete source and encrypted credentials |

## Graph memory

| Method | Path | Description |
|---|---|---|
| POST | `/api/v1/agents/{agent_id}/memory` | Add private memory node |
| GET | `/api/v1/agents/{agent_id}/memory` | Search/list own and shared nodes |
| POST | `/api/v1/agents/{agent_id}/memory/edges` | Link nodes in permitted scope |
| GET | `/api/v1/agents/{agent_id}/memory/{node_id}/graph` | Traverse graph |
| POST | `/api/v1/memory/shared` | Add explicitly shared node |
| GET | `/api/v1/memory/shared` | List shared nodes |
| GET | `/api/v1/memory/stats` | Counts by scope/type |
| DELETE | `/api/v1/memory/nodes/{node_id}` | Delete memory node and its edges |
| DELETE | `/api/v1/memory/edges/{edge_id}` | Delete graph edge |

## Schedules

| Method | Path | Description |
|---|---|---|
| POST | `/api/v1/schedules` | Create recurring cron schedule |
| GET | `/api/v1/schedules` | List schedules |
| POST | `/api/v1/schedules/{schedule_id}/disable` | Stop/disable schedule |
| POST | `/api/v1/schedules/{schedule_id}/enable` | Resume schedule |
| DELETE | `/api/v1/schedules/{schedule_id}` | Delete schedule |
| DELETE | `/api/v1/schedules/{schedule_id}` | Delete schedule |

## Tools and system

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/tools` | List loaded local and external MCP tools |
| GET | `/api/v1/tools/servers` | List configured MCP servers |
| POST | `/api/v1/tools/servers/{server_name}/stop` | Stop MCP server for this runtime |
| POST | `/api/v1/tools/servers/{server_name}/resume` | Resume MCP server |
| DELETE | `/api/v1/tools/servers/{server_name}` | Remove MCP server from this runtime session |
| POST | `/api/v1/tools/execute` | Execute an allowlisted tool as an agent |
| GET | `/api/v1/ollama/status` | Check local Ollama/model status |
| GET | `/health` | API health |

## Operations

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/ops/overview` | Task/agent/memory counts and recent failures |
| GET | `/api/v1/ops/audit` | Recent audit events |

### Live operations dashboard

`GET /api/v1/ops/live` returns the dashboard snapshot: aggregate metrics, selected task, agent instances, execution events, configured MCP servers, tool inventory and system health. Optional query parameter `task_id` selects a specific run. The browser dashboard polls this route every two seconds while Live mode is enabled.

