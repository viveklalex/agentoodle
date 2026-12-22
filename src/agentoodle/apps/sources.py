"""Where a board's numbers come from: for every widget its source, the tables and columns its query reads, and the query itself.

Read from what the board stores (each widget's query and the schema of its source), never written by a model, so it cannot differ from
what the board really does. Passwords and headers of a connection are never part of it.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AppLineage, DataSource, ExecutionEvent, GeneratedApp, Task

KIND = {"platform": ("activity", "This platform's own records"), "postgresql": ("database", "PostgreSQL database"), "mysql": ("database", "MySQL database"),
        "sqlite_file": ("database", "SQLite file"), "rest": ("api", "Web API"), "json_file": ("records", "Records kept by this board")}


def used_columns(sql: str, schema: dict[str, Any]) -> list[dict[str, Any]]:
    """The tables of the source that the query names, each with those of its columns that the query names."""
    code = re.sub(r"'(?:[^']|'')*'", " ", re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql or "", flags=re.S))      # words inside text values are not columns
    words = {w.lower() for w in re.findall(r"[A-Za-z_]\w*", code)}
    out = []
    for t in (schema or {}).get("tables") or []:
        if str(t.get("name") or "").lower().split(".")[-1] not in words:
            continue
        cols = [c for c in t.get("columns") or [] if str(c.get("name") or "").lower() in words]
        everything = bool(re.search(r"(?<!count\()\*(?=\s*(,|from\b))", code, re.I))
        out.append({"table": t["name"], "all_columns": everything and not cols,
                    "columns": [{"name": c["name"], "type": str(c.get("type") or "").lower(), "about": c.get("description") or ""} for c in cols]})
    return out


def _fields(widget: dict[str, Any]) -> list[str]:
    found: list[str] = []

    def walk(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, k)
        elif isinstance(value, list):
            for v in value:
                walk(v, key)
        elif isinstance(value, str) and re.search(r"field|column|group_by|order_by|sort", key):
            found.append(value)

    walk({k: v for k, v in widget.items() if k not in {"title", "id", "type", "sql", "source_id"}})
    return list(dict.fromkeys(f for f in found if f and f != "value"))


def _looked_up(db: Session, task_ids: list[UUID]) -> list[dict[str, Any]]:
    """What the jobs that made the board read on the web: searches and pages, with how often."""
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    if not task_ids:
        return []
    for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id.in_(task_ids), ExecutionEvent.event_type == "tool.completed").limit(2000)):
        args = (e.details or {}).get("arguments") or {}
        if not isinstance(args, dict):
            continue
        for kind, value in (("search", args.get("query")), ("page", args.get("url"))):
            web = kind == "page" and str(value).startswith("http") or kind == "search" and "web" in str((e.details or {}).get("tool"))
            if isinstance(value, str) and value.strip() and web:
                item = seen.setdefault((kind, value.strip()), {"kind": kind, "text": value.strip()[:300], "site": urlsplit(value).netloc if kind == "page" else "", "times": 0})
                item["times"] += 1
    return list(seen.values())[:40]


def describe(db: Session, app: GeneratedApp) -> dict[str, Any]:
    widgets = [w for w in (app.app_spec or {}).get("widgets") or [] if isinstance(w, dict)]
    rows = list(db.scalars(select(AppLineage).where(AppLineage.app_id == app.id)))
    ids = {str(w.get("source_id") or "") for w in widgets} | set(app.source_ids or []) | {str(r.source_id) for r in rows if r.source_id}
    sources: dict[str, DataSource] = {}
    for i in ids:
        try:
            row = db.get(DataSource, UUID(i))
        except ValueError:
            continue
        if row is not None:
            sources[i] = row
    shown, totals = [], {}
    for w in widgets:
        s = sources.get(str(w.get("source_id") or ""))
        sql, query = str(w.get("sql") or ""), w.get("query") if isinstance(w.get("query"), dict) else {}
        tables = used_columns(sql, s.schema_json or {}) if s is not None and sql else []
        item = {"id": w.get("id"), "title": w.get("title") or w.get("id"), "type": w.get("type"), "source_id": str(s.id) if s else None, "sql": sql, "tables": tables,
                "request": f"GET {query.get('path')}" if query.get("path") else "", "fields": [] if tables else _fields(w)}
        shown.append(item)
        if s is not None:
            t = totals.setdefault(str(s.id), {"widgets": 0, "tables": {}})
            t["widgets"] += 1
            for x in tables:
                t["tables"].setdefault(x["table"], {}).update({c["name"]: c for c in x["columns"]})
            if item["fields"]:
                t["tables"].setdefault("records" if s.kind == "json_file" else query.get("path") or "answer", {}).update({f: {"name": f, "type": "", "about": ""} for f in item["fields"]})
    listed = []
    for i, s in sources.items():
        kind, words = KIND.get(s.kind, ("other", s.kind.replace("_", " ")))
        t = totals.get(i) or {"widgets": 0, "tables": {}}
        listed.append({"id": i, "name": s.name, "kind": kind, "kind_label": words, "status": s.status, "widgets": t["widgets"],
                       "read_only": bool((s.config_json or {}).get("read_only", True)), "checked_at": s.last_checked_at.isoformat() if s.last_checked_at else None,
                       "tables": [{"table": n, "columns": list(c.values())} for n, c in t["tables"].items()]})
    listed.sort(key=lambda x: -x["widgets"])
    task_ids = {r.task_id for r in rows if r.task_id} | ({app.created_by_task_id} if app.created_by_task_id else set())
    maker = db.get(Agent, app.created_by_agent_id) if app.created_by_agent_id else None
    return {"sources": listed, "widgets": shown, "web": _looked_up(db, list(task_ids)),
            "made": {"request": app.prompt or "", "by": maker.name if maker else None, "version": app.spec_version, "refresh_seconds": app.refresh_seconds,
                     "at": app.created_at.isoformat() if app.created_at else None, "changed_at": app.updated_at.isoformat() if app.updated_at else None,
                     "jobs": [{"id": str(t.id), "prompt": (t.prompt or "")[:140]} for t in (db.get(Task, x) for x in task_ids) if t is not None]}}
