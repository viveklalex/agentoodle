"""One job at a time on the desktop.

The worker runs several jobs side by side (a job waiting for the owner must not stall the queue), but there is one
mouse and one keyboard. The first job to use desktop control holds the desktop; other jobs wait for it. A holder that
has not used the desktop for DESKTOP_LEASE_IDLE_SECONDS (default 90) loses it, so a stuck job never locks it forever.
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any

_holder: dict[str, Any] = {"task": None, "at": 0.0}
_lock = asyncio.Lock()
DESKTOP_PREFIXES = ("mcp__computer__", "mcp__cua__")


def _idle() -> float:
    return float(os.environ.get("DESKTOP_LEASE_IDLE_SECONDS", "90"))


def is_desktop(tool_name: str) -> bool:
    return tool_name.startswith(DESKTOP_PREFIXES)


async def acquire(task_id: Any, max_wait: float | None = None) -> bool:
    """Wait until this job may use the desktop. False when it waited longer than max_wait."""
    key = str(task_id)
    max_wait = float(os.environ.get("DESKTOP_LEASE_WAIT_SECONDS", "1800")) if max_wait is None else max_wait
    started = time.monotonic()
    while True:
        async with _lock:
            if _holder["task"] in (None, key) or time.monotonic() - _holder["at"] > _idle():
                _holder.update(task=key, at=time.monotonic())
                return True
        if time.monotonic() - started > max_wait:
            return False
        await asyncio.sleep(1.0)


def release(task_id: Any) -> None:
    if _holder["task"] == str(task_id):
        _holder.update(task=None, at=0.0)


def holder() -> str | None:
    return _holder["task"] if _holder["task"] and time.monotonic() - _holder["at"] <= _idle() else None
