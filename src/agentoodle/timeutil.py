"""Time and number settings, once for the whole platform. (The Guardian and the file protection keep their own: they stand alone on purpose.)"""
from __future__ import annotations

import os
from datetime import datetime, timezone


def now() -> datetime:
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
