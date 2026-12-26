"""Finished jobs as the overview pages show them, kept in memory: they do not change any more, and their plans are long. The database says each time which jobs there are and when each
was last changed; only those that are new or were changed since are read (2026-12-26: 1,400 plans were read for every look at the page)."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Task

OVER = {"completed", "failed", "cancelled"}
_kept: dict[UUID, tuple[Any, Task]] = {}
_helpers: dict[UUID, tuple[Any, list[dict]]] = {}


def jobs(db: Session, where=None) -> list[Task]:
    """To look at only: the finished ones belong to no session."""
    q = select(Task.id, Task.updated_at, Task.status)
    now = {i: (at, status) for i, at, status in db.execute(q if where is None else q.where(where))}
    out = {i: held[1] for i, mark in now.items() if (held := _kept.get(i)) and held[0] == mark}
    missing = [i for i in now if i not in out]
    for n in range(0, len(missing), 1000):
        for t in db.scalars(select(Task).where(Task.id.in_(missing[n:n + 1000]))):
            out[t.id] = t
            if t.status in OVER and t not in db.dirty:
                db.expunge(t)
                _kept[t.id] = ((t.updated_at, t.status), t)
    return list(out.values())


def helpers(db: Session, tasks: list[Task]) -> dict[UUID, list[dict]]:
    """lineage.helpers_of, asked once for a finished job."""
    from agentoodle.api.routes.lineage import helpers_of

    known = {t.id: held[1] for t in tasks if (held := _helpers.get(t.id)) and held[0] == (t.updated_at, t.status)}
    ask = [t for t in tasks if t.id not in known]
    found = helpers_of(db, ask)
    _helpers.update({t.id: ((t.updated_at, t.status), found.get(t.id)) for t in ask if t.status in OVER})
    return {i: rows for i, rows in {**known, **found}.items() if rows is not None}
