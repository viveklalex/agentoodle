"""The recorded events as the overview pages count them, kept in memory between two looks.

An event is written once and never changed. To read thirty thousand of them again for every look at a page, with five values taken out of the JSON of each, took more than half a
second (2026-12-26). So only what is new is read, and the last minutes again, because a job may write down later what it began earlier. The database is asked each time how many
there are: when that differs from what is held, everything is read anew. So the pages show what is recorded, not what was."""
from __future__ import annotations

from bisect import bisect_left
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import NamedTuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.models import ExecutionEvent as E
from agentoodle.timeutil import aware

AGAIN = timedelta(minutes=10)
KEPT = ("tool.completed", "tool.failed", "agent.delegated", "agent.message.relayed", "memory.shared_to_agent", "agent.completed", "agent.failed", "agent.lifecycle.failed",
        "node.failed", "node.cancelled", "agent.started", "llm.response", "node.awaiting_human", "node.waiting", "node.running")


class Row(NamedTuple):
    event_type: str
    agent_id: str | None
    task_id: object
    created_at: datetime
    latency: float | None
    child: str | None
    sender: str | None
    recipient: str | None
    tool: str | None
    tokens: float


def number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def read(db: Session, *where) -> list[Row]:
    d = E.details
    names: dict = {}
    said = db.execute(select(E.event_type, E.agent_id, E.task_id, E.created_at, *(d[k].as_string() for k in (
        "latency_ms", "child_agent_id", "sender_agent_id", "recipient_agent_id", "tool", "total_tokens"))).where(E.event_type.in_(KEPT), *where).order_by(E.created_at, E.id))
    return [Row(kind, names.setdefault(a, str(a)) if a else None, t, aware(at), number(latency), child, sender, to, tool, number(tokens) or 0.0)
            for kind, a, t, at, latency, child, sender, to, tool, tokens in said]


class _Held:
    def __init__(self) -> None:
        self.lock, self.rows, self.start, self.known, self.bind = Lock(), [], None, 0, None

    def since(self, db: Session, start: datetime | None) -> list[Row]:
        start = start or datetime(1970, 1, 1, tzinfo=timezone.utc)
        with self.lock:
            again = datetime.now(timezone.utc) - AGAIN
            if self.start is not None and self.bind is db.get_bind() and self.start <= start and self.known == self._count(db, self.start, self.until):
                fresh = read(db, E.created_at >= self.until)
                self.rows = self.rows[:bisect_left(self.rows, self.until, key=lambda r: r.created_at)] + fresh
                if again > self.until:
                    self.known, self.until = self.known + self._count(db, self.until, again), again       # those before were counted a moment ago
            else:
                self.rows, self.start, self.until, self.bind = read(db, E.created_at >= start), start, again, db.get_bind()
                self.known = self._count(db, start, again)
            return self.rows[bisect_left(self.rows, start, key=lambda r: r.created_at):]

    @staticmethod
    def _count(db: Session, start: datetime, end: datetime) -> int:
        return db.scalar(select(func.count()).select_from(E).where(E.created_at >= start, E.created_at < end)) or 0


_held = _Held()


def since(db: Session, start: datetime | None) -> list[Row]:
    """All of KEPT from `start` on (None: from the beginning), oldest first."""
    return _held.since(db, start)
