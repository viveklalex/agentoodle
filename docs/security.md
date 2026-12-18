# Security notes and current boundaries

Agentoodle is an early MVP, not a hardened multi-tenant agent security product. Run it locally or inside a trusted network until the controls below are expanded.

## Included now

- Optional single API key (`API_KEY`, header `X-API-Key`) on API routes.
- Per-agent allowlist for local and external MCP tool names.
- Sequential agent-to-agent hand-offs are relayed through the orchestrator and limited to agents selected for the same task.
- Private per-agent graph memory and explicitly shared memory namespaces.
- Memory edge and traversal checks block cross-agent private graph access through the memory API.
- Workspace file tools resolve requested paths under `WORKSPACE_DIR` and reject path traversal.
- Workspace write tool creates new files and refuses to overwrite existing ones.
- Optional external PostgreSQL query tool accepts a single `SELECT` and requests a read-only transaction.
- Agent/task/schedule/memory operations write audit records for key events.
- Agent prompt states that tool output, retrieved memory and prior-agent output are untrusted data.

## Not included yet

- Per-user login, organization tenancy or agent-specific cryptographic identities.
- Per-agent signed delegation tokens or privilege attenuation across nested agents.
- A full policy engine such as OPA.
- Fine-grained resource scopes and human approval queues.
- Isolation of every worker in a separate OS sandbox/container.
- Complete protection from prompt injection, malicious MCP servers or data exfiltration.
- Durable workflow checkpoints and cancellation of already-running model/tool calls.

## Safe operating guidance

1. Change the example PostgreSQL password, set a strong API key and put the API behind TLS before network exposure. The published port binds to loopback by default.
2. Do not publish PostgreSQL, Ollama or MCP endpoints to the public internet.
3. Mount only a dedicated workspace directory. Never mount host home folders or system directories into the app container.
4. Use read-only DB credentials for external data sources. Prefer a database-side read-only role even though Agentoodle requests read-only transactions.
5. Treat every external MCP server as executable code. Run it with minimal OS permissions, restricted filesystem access and restricted egress.
6. Require human approval for destructive actions, credential use, money movement, purchases, sending messages externally or changes to production systems.
7. Back up PostgreSQL volumes and rotate the API key and DB password.
