"""Exact facts a model cannot know by itself: the time anywhere, and what this platform has. The one who answers looks them up.
"""
from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo

from agentoodle.whereabouts import zone


def local_now(tz_name: str | None) -> datetime:
    """The owner's time. Without a zone: where their device is, not that of the container, whose UTC put "yesterday" on the wrong day."""
    try:
        return datetime.now(ZoneInfo(tz_name or zone()))
    except Exception:  # noqa: BLE001 — unknown zone name: fall back to this computer's zone
        return datetime.now().astimezone()


def clock_line(tz_name: str | None) -> str:
    now = local_now(tz_name)
    offset = f"{now:%z}"
    return f"{now:%A, %d %B %Y, %H:%M} ({now.tzinfo}, UTC{offset[:3]}:{offset[3:]})"


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}
