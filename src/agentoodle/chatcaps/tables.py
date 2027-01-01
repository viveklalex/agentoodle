"""Data as SQL tables for one question, whatever it comes from. DuckDB in a temporary file, opened read-only for queries."""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

from sqlalchemy import select

from agentoodle.knowledge.connectors import TABLE_EXT, DuckStore, Item, profile_table, run_sql, table_name, validate_sql

# The platform's own activity. Column -> (SQL type, what it means). This is the only description of these tables: questions,
# charts and AI Boards all read it.
PLATFORM: dict[str, dict[str, tuple[str, str]]] = {
    "jobs": {"job_id": ("VARCHAR", ""), "request": ("VARCHAR", "what the person asked for"),
             "status": ("VARCHAR", "completed, failed, running, queued, scheduled, cancelled, waiting_approval..."),
             "agents": ("INTEGER", "number of agents"), "created_at": ("TIMESTAMP", "UTC"), "started_at": ("TIMESTAMP", ""), "finished_at": ("TIMESTAMP", ""),
             "minutes": ("DOUBLE", "running time, started to finished"), "attempts": ("INTEGER", ""), "error": ("VARCHAR", "why it failed")},
    "agent_runs": {"agent": ("VARCHAR", "agent name"), "role": ("VARCHAR", ""), "job_id": ("VARCHAR", ""),
                   "state": ("VARCHAR", "how this run of the agent ended: completed, failed..."), "started_at": ("TIMESTAMP", ""), "finished_at": ("TIMESTAMP", ""),
                   "seconds": ("DOUBLE", "running time")},
    "agents": {"agent": ("VARCHAR", "name"), "role": ("VARCHAR", ""), "lifetime": ("VARCHAR", "permanent, persistent, task (made for one job)"),
               "status": ("VARCHAR", ""), "created_at": ("TIMESTAMP", "")},
    "tool_calls": {"tool": ("VARCHAR", ""), "succeeded": ("BOOLEAN", ""), "agent": ("VARCHAR", ""), "job_id": ("VARCHAR", ""), "at": ("TIMESTAMP", "")},
    "model_calls": {"model": ("VARCHAR", "language model"), "latency_ms": ("DOUBLE", "time for one answer of the model"), "prompt_tokens": ("INTEGER", ""),
                    "completion_tokens": ("INTEGER", ""), "total_tokens": ("INTEGER", ""), "agent": ("VARCHAR", ""), "job_id": ("VARCHAR", ""), "at": ("TIMESTAMP", "")},
    "approvals": {"kind": ("VARCHAR", ""), "what": ("VARCHAR", "tool or resource asked for"), "status": ("VARCHAR", "pending, approved, rejected, expired"),
                  "decided_by": ("VARCHAR", ""), "job_id": ("VARCHAR", ""), "created_at": ("TIMESTAMP", ""), "decided_at": ("TIMESTAMP", "")},
    "schedules": {"name": ("VARCHAR", ""), "request": ("VARCHAR", ""), "cron": ("VARCHAR", ""), "enabled": ("BOOLEAN", ""), "next_run_at": ("TIMESTAMP", ""),
                  "last_run_at": ("TIMESTAMP", "")},
    "boards": {"name": ("VARCHAR", "AI Board"), "status": ("VARCHAR", ""), "widgets": ("INTEGER", ""), "created_at": ("TIMESTAMP", ""), "refreshed_at": ("TIMESTAMP", "")},
}
MAX_EVENTS = 20000


def platform_schema() -> dict[str, Any]:
    """The same tables in the form data sources describe themselves (for AI Boards)."""
    return {"tables": [{"name": t, "columns": [{"name": c, "type": kind, **({"description": note} if note else {})} for c, (kind, note) in cols.items()],
                        "foreign_keys": []} for t, cols in PLATFORM.items()], "dialect": "duckdb"}


def _seconds(a: datetime | None, b: datetime | None) -> float | None:
    return round((b - a).total_seconds(), 2) if a and b else None


def _platform_rows(db, asker: Any = None) -> dict[str, list[tuple]]:
    from agentoodle.models import Agent, AgentInstance, AgentSchedule, ApprovalRequest, ExecutionEvent, GeneratedApp, Task

    from agentoodle.overseer import aware

    people = {a.id: a for a in db.scalars(select(Agent))}
    name = lambda i: people[i].name if i in people else None  # noqa: E731
    jid = lambda i: str(i) if i else None  # noqa: E731
    rows: dict[str, list[tuple]] = {t: [] for t in PLATFORM}
    for t in db.scalars(select(Task)):
        if str(t.id) == str(asker or "") or aware.aloud(t):
            continue
        s = _seconds(t.started_at, t.finished_at)
        rows["jobs"].append((str(t.id), (t.prompt or "")[:300], t.status, len(t.agent_ids or []), t.created_at, t.started_at, t.finished_at,
                             round(s / 60, 2) if s is not None else None, t.attempts, (t.error or "")[:300] or None))
    for i in db.scalars(select(AgentInstance)):
        rows["agent_runs"].append((name(i.agent_id), people[i.agent_id].role if i.agent_id in people else None, jid(i.task_id), i.state,
                                   i.started_at, i.finished_at, _seconds(i.started_at, i.finished_at)))
    for a in people.values():
        rows["agents"].append((a.name, a.role, a.lifecycle_type, a.status, a.created_at))
    kinds = ("tool.completed", "tool.failed", "llm.response")
    for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type.in_(kinds)).order_by(ExecutionEvent.created_at.desc()).limit(MAX_EVENTS)):
        d = e.details or {}
        if e.event_type == "llm.response":
            rows["model_calls"].append((d.get("model"), d.get("latency_ms"), d.get("prompt_tokens"), d.get("completion_tokens"), d.get("total_tokens"),
                                        name(e.agent_id), jid(e.task_id), e.created_at))
        else:
            rows["tool_calls"].append((d.get("tool"), bool(d.get("ok")), name(e.agent_id), jid(e.task_id), e.created_at))
    for a in db.scalars(select(ApprovalRequest)):
        rows["approvals"].append((a.request_type, (a.resource_name or "")[:160], a.status, a.decided_by, jid(a.task_id), a.created_at, a.decided_at))
    for s in db.scalars(select(AgentSchedule)):
        rows["schedules"].append((s.name, (s.prompt or "")[:300], s.cron_expression, bool(s.enabled), s.next_run_at, s.last_run_at))
    for b in db.scalars(select(GeneratedApp)):
        rows["boards"].append((b.name, b.status, len((b.app_spec or {}).get("widgets") or []), b.created_at, b.last_refreshed_at))
    return rows


def _value(v: Any) -> Any:
    if isinstance(v, datetime):                              # stored without zone, always UTC
        v = v.astimezone(timezone.utc) if v.tzinfo else v
        return v.strftime("%Y-%m-%d %H:%M:%S.%f")
    return v if isinstance(v, (int, float, bool, str)) or v is None else str(v)


def today() -> str:
    """The calendar for the model: it does not know the date, and should not have to work out where a week began."""
    now = datetime.now(timezone.utc)
    week = now - timedelta(days=now.weekday())
    return (f"NOW (UTC): {now:%Y-%m-%d %H:%M} (a {now:%A}). This week began {week:%Y-%m-%d}, last week {week - timedelta(days=7):%Y-%m-%d}, "
            f"this month {now:%Y-%m}-01.")


class Tables:
    """A few tables, their description for the model, and safe queries over them."""

    dialect = "DuckDB"

    def __init__(self, folder: Path) -> None:
        self.store = DuckStore(folder / "tables.duckdb")
        self.folder = folder
        self.names: list[str] = []
        self.notes: dict[str, dict[str, str]] = {}

    def add_rows(self, name: str, columns: dict[str, str], rows: list[tuple], notes: dict[str, str] | None = None) -> None:
        file = self.folder / f"{name}.jsonl"
        with file.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps({c: _value(v) for c, v in zip(columns, row)}, ensure_ascii=False, default=str) + "\n")
        kinds = ", ".join(f"'{c}': '{k}'" for c, k in columns.items())
        source = str(file).replace("'", "''")
        with self.store.write() as con:
            if rows:
                con.execute(f"CREATE OR REPLACE TABLE \"{name}\" AS SELECT * FROM read_json('{source}', format='newline_delimited', columns={{{kinds}}})")
            else:
                con.execute(f'CREATE OR REPLACE TABLE "{name}" (' + ", ".join(f'"{c}" {k}' for c, k in columns.items()) + ")")
        self.names.append(name)
        self.notes[name] = notes or {}

    def add_file(self, path: Path, label: str) -> None:
        kind = TABLE_EXT.get(path.suffix.lower())
        if not kind:
            return
        name = table_name(Path(label).stem, set(self.names))
        self.store.load_table(name, Item(path=path, kind="table", format=kind, sheet=""))
        self.names.append(name)

    def describe(self) -> list[SimpleNamespace]:
        out = []
        for n in self.names:
            p = profile_table(self.store, n)
            columns = [{**c, **({"semantic": None, "about": self.notes.get(n, {}).get(c["name"])})} for c in p["columns"]]
            out.append(SimpleNamespace(name=n, entity="", row_count=p["row_count"], path="", columns=columns))
        return out

    def schema(self) -> str:
        from agentoodle.knowledge.planner import QueryEngine

        text = QueryEngine.schema_context(self.describe(), [])
        notes = [f'"{t}"."{c}": {note}' for t, cols in self.notes.items() for c, note in cols.items() if note]
        return text + ("\nMEANING:\n" + "\n".join(notes) if notes else "") + "\n" + today()

    def query(self, sql: str, limit: int = 500) -> dict[str, Any]:
        return run_sql(self.store, validate_sql(sql, set(self.names)), limit=limit)


SQL_KINDS = {"postgresql": "PostgreSQL", "mysql": "MySQL", "sqlite_file": "SQLite"}


def connected(db) -> list[Any]:
    """The databases and data files the person registered (Tools & Integrations), newest first."""
    from agentoodle.models import DataSource

    return list(db.scalars(select(DataSource).where(DataSource.status == "active", DataSource.kind.in_(SQL_KINDS)).order_by(DataSource.created_at.desc())))


def at_hand(db) -> str:
    """For every agent: which databases there are. One that did not know looked for the person's connected shop database among the files of the disk (2026-12-26)."""
    rows = [f"- {s.name}: {', '.join(t['name'] for t in (s.schema_json or {}).get('tables') or []) or 'no tables found yet'}" for s in connected(db)]
    return "DATABASES THE PERSON CONNECTED (tool data, with the name as database; each with its tables):\n" + "\n".join(rows) if rows else ""


def outline(source) -> str:
    """One line on what a database holds, for choosing it."""
    parts = [f"{t['name']} ({', '.join(c['name'] for c in t.get('columns') or [])})" for t in (source.schema_json or {}).get("tables") or []]
    return f"{source.name}: {'; '.join(parts)}"[:700]


class Connected:
    """A registered database, asked in its own SQL through the platform's read-only connector. Same face as Tables."""

    def __init__(self, source) -> None:
        self.source, self.dialect = source, SQL_KINDS[source.kind]
        self.found = (source.schema_json or {}).get("tables") or []
        self.names = [t["name"] for t in self.found]

    def describe(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name=t["name"], row_count=None) for t in self.found]

    def schema(self) -> str:
        links = [f"{t['name']}.{', '.join(k['columns'])} -> {k['references_table']}.{', '.join(k['references_columns'])}" for t in self.found for k in t.get("foreign_keys") or []]
        return (f"DATABASE: {self.dialect}. Write {self.dialect} syntax, one plain SELECT: no WITH, no UNION, joins as JOIN ... ON.\n"
                + "\n".join(f"TABLE \"{t['name']}\": " + ", ".join(f"\"{c['name']}\" {c['type']}" for c in t.get("columns") or []) for t in self.found)
                + ("\nLINKS:\n" + "\n".join(links) if links else "") + self._meanings() + "\n" + today())

    def _meanings(self) -> str:
        """What the ontology knows about these columns, in the person's own words where they gave them."""
        from agentoodle.db import SessionLocal
        from agentoodle.knowledge import semantics

        with SessionLocal() as db:
            lines = semantics.dictionary(semantics.view(db, semantics.tables_of(db, self.source)))
        return "\nMEANING (= other words for it):\n" + "\n".join(lines) if lines else ""

    def query(self, sql: str, limit: int = 500) -> dict[str, Any]:
        from agentoodle.apps.connectors import data_connector_manager
        from agentoodle.config import get_settings

        found = data_connector_manager.query_sql(self.source, sql.replace('"', "`") if self.source.kind == "mysql" else sql)[:limit]
        columns = list(found[0]) if found else []
        plain = lambda v: float(v) if isinstance(v, Decimal) else v if isinstance(v, (int, float, bool, str)) or v is None else str(v)  # noqa: E731
        return {"columns": columns, "rows": [[plain(r[c]) for c in columns] for r in found], "row_count": len(found), "truncated": len(found) >= min(limit, get_settings().app_max_rows)}


@contextmanager
def opened() -> Iterator[Tables]:
    folder = Path(tempfile.mkdtemp(prefix="agentoodle_tables_"))
    try:
        yield Tables(folder)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def load_platform(tables: Tables, db, asker: Any = None) -> Tables:
    """`asker`: the job that asks. It is not among the jobs: "one job is running right now" was the answer being given (2027-01-01)."""
    for name, rows in _platform_rows(db, asker).items():
        columns = PLATFORM[name]
        tables.add_rows(name, {c: k for c, (k, _) in columns.items()}, rows, {c: note for c, (_, note) in columns.items()})
    return tables


_live: tuple[float, Tables | None] = (0.0, None)


def platform_live(db, max_age: float = 10.0) -> Tables:
    """The platform's activity for AI Boards: one snapshot serves all widgets of a refresh."""
    global _live
    if _live[1] is None or time.monotonic() - _live[0] > max_age:
        fresh = load_platform(Tables(Path(tempfile.mkdtemp(prefix="agentoodle_live_"))), db)
        old, _live = _live[1], (time.monotonic(), fresh)
        if old is not None:
            shutil.rmtree(old.folder, ignore_errors=True)
    return _live[1]
