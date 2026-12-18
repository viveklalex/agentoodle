# Contributing

Thanks for helping improve Agentoodle.

## Development setup

1. Use Python 3.11 or newer.
2. Create and activate a virtual environment.
3. Install `pip install -e '.[dev,mcp]'`.
4. Set `DATABASE_URL` to a local PostgreSQL instance and `OLLAMA_BASE_URL` to your Ollama service for a live integration run. Unit tests use an in-memory SQLite database only as a test fixture; the application deployment uses PostgreSQL.

## Before opening a pull request

```bash
pytest -q
python -m compileall -q src tests
```

Keep interfaces provider-neutral where practical. Do not add Redis, Celery, Airflow or another required data store without an explicit design discussion. Do not weaken tool allowlists, workspace path checks or private-memory scope checks.

## Contribution expectations

- Add tests for behavior changes.
- Document new environment variables and API endpoints.
- Avoid logging prompts, secrets or raw private memory unless needed for a test.
- Keep optional integrations optional.
