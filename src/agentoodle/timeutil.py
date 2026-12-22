"""Time and number settings, once for the whole platform. (The Guardian and the file protection keep their own: they stand alone on purpose.)"""
from __future__ import annotations

import os
from datetime import datetime, timezone


def now() -> datetime:
    """Wall-clock time, also for the rows of a table: the now() of PostgreSQL is the start of the transaction, so rows written late in a long
    request (a 2-minute planning call) were stamped minutes early and the job timeline was wrong."""
    return datetime.now(timezone.utc)


def aware(t: datetime | None) -> datetime | None:
    """A time from the database with its timezone: SQLite forgets it, PostgreSQL keeps it."""
    return t if t is None or t.tzinfo else t.replace(tzinfo=timezone.utc)


def env_number(name: str, default: float) -> float:
    """A number from the settings; empty or unreadable = the default."""
    try:
        value = float(os.environ.get(name) or default)
    except ValueError:
        return default
    return int(value) if value.is_integer() and isinstance(default, int) else value


def iso(t: datetime | None) -> str | None:
    return aware(t).isoformat() if t else None
