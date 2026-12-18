# Generated application storage model

## Separation of concerns

Agentoodle has two data planes:

1. **Platform control plane (PostgreSQL):** agent registry, parent/child metadata, permission requests and grants, workflow/task state, schedules, audit/activity events, memory graph nodes/edges, AI Board specifications, data-source metadata and lineage.
2. **Generated application data plane:** selected per application by `StoragePlanner`.

## Storage decision policy

| Backend | Use when | Isolation |
|---|---|---|
| `managed_mysql` | The app maintains structured records over time (trackers, CRM, inventory, expenses, applications, status updates) | Dedicated database and restricted database user per AI Board |
| `local_json` | Small, low-volume personal app state or lightweight lists | Separate JSON file under the app's workspace directory |
| `filesystem` | The app monitors files/folders | Workspace-relative allowlisted directory |
| `external_source` | The user explicitly connects an existing database or API | Existing connector credentials and query permissions; no implicit copying |

The decision is not an unrestricted LLM action. Deterministic rules are applied first for clear cases, Ollama can suggest among the supported backends, and the output is validated against an allowlist. Strong signals such as a job tracker or local file monitor cannot be overridden by an inconsistent model response.

## MySQL topology

There is one optional `app-mysql` service in the local Docker Compose stack. Each generated app gets its own logical database and application-specific database user. Example:

```text
app-mysql (one MySQL server)
  ├── agentoodle_app_<app-id-A>  (user ao_<app-id-A>)
  ├── agentoodle_app_<app-id-B>  (user ao_<app-id-B>)
  └── agentoodle_app_<app-id-C>  (user ao_<app-id-C>)
```

The platform admin credential is only used by the provisioning service. Each app connects with its own generated credential. The current MVP grants that app user CRUD access to its own `records` table only. The table has typed, application-specific columns plus `id`, `created_at` and `updated_at`. A later iteration should expand the schema generator to model multiple normalized entities and foreign keys (for example `jobs`, `applications`, `status_history`, and `recruiters`).

## Credential and deletion safeguards

- A stable Fernet key is required to encrypt app connection URLs in platform PostgreSQL.
- Never put database credentials in an AI Board JSON specification or prompt.
- External database connections remain distinct from Agentoodle-managed app databases.
- Deletion only drops a database if its metadata marks it as Agentoodle-managed and the database/user names match the generated safe-name pattern.
- Deleting a board without `delete_data=true` archives the managed data source rather than dropping the underlying data.
- Stop/resume toggles access to the managed data source without dropping the database.

## Local setup

Configure these in `.env` before creating managed MySQL-backed applications:

```dotenv
APP_MYSQL_HOST=app-mysql       # Docker Compose network hostname
APP_MYSQL_PORT=3306
APP_MYSQL_ADMIN_USER=root
APP_MYSQL_ADMIN_PASSWORD=<strong-local-password>
DATA_SOURCE_ENCRYPTION_KEY=<stable-fernet-key>
```

Generate a key once and keep it backed up:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

If running Agentoodle natively on Windows rather than in Docker, use `127.0.0.1` and the published MySQL port (default `3307`) for `APP_MYSQL_HOST`/`APP_MYSQL_PORT`.

## Current MVP limitations

- Managed MySQL currently provisions one `records` table per app; normalized multi-table relational schema generation is not yet implemented.
- Ollama-based classification is advisory within deterministic rules; always inspect the storage decision shown for a newly generated app.
- `docker compose` includes the MySQL service for apps that need it. The platform metadata remains PostgreSQL-only.
- External source data is not automatically copied into the app's managed MySQL database. Explicit import/migration should be a separate user-approved action.
