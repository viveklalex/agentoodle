# MVP roadmap

## Implemented in this package

- FastAPI control plane and basic dashboard.
- Ollama chat adapter and configurable local model.
- Agent definitions, lifecycle metadata and per-task instances.
- Sequential and parallel workflows.
- Separate SQLAlchemy sessions for parallel agents, plus worker lease refresh during long local-model runs.
- PostgreSQL task queue with lock-based claiming, retry and backoff.
- PostgreSQL relational graph memory with private/shared scopes, memory tiers, edges and bounded traversal.
- PostgreSQL-backed recurring schedules polled by APScheduler.
- Local tool gateway with allowlists and workspace file sandbox.
- Optional external MCP tool bridge and Agentoodle MCP server.
- Audit logs, tests and Docker Compose deployment.

## Next engineering milestones

1. **Migrations and operations:** Alembic migrations, backup/restore, health/readiness checks, retention sweeper and structured metrics.
2. **Security:** agent identities, scoped delegation, communication permissions, policy evaluation, approval gates and isolated tool execution.
3. **Workflow durability:** cancellation, checkpoints, conditional branches, nested subagent creation and recovery from worker restarts.
4. **Memory quality:** embeddings from Ollama, semantic retrieval, fact extraction, temporal validity, provenance verification, contradiction handling and compaction.
5. **Knowledge integrations:** OpenCortyx provider and NVIDIA AutoOntology provider.
6. **Automation:** hardened CUA sessions, browser provider management and per-action audit evidence.
7. **Production:** multi-tenancy, authentication, secrets manager, rate limits, quotas, metrics dashboards and deployment hardening.
