"""Expectation Intelligence for delegated work.

When an agent starts a task, it receives the owner's relevant expectations (quality standards, what they rejected,
what they want from this project/person) — ONLY from memory domains the owner switched to `share`. Each hand-over is a
logged, time-limited context slice; agents never query the vault. With no shared domains this returns ""."""
from __future__ import annotations

import logging
import time

logger = logging.getLogger("agentoodle.overseer.expectations")
_cache: dict[str, tuple[float, str]] = {}


def for_task(task_id: str, purpose: str) -> str:
    hit = _cache.get(task_id)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    text = ""
    try:
        from agentoodle.overseer.vault.memory_engine import usable_domain_ids
        from agentoodle.overseer.vault.service import context_slice
        from agentoodle.overseer.vault.store import vault_session
        with vault_session() as vdb:
            if usable_domain_ids(vdb, "share"):
                sl = context_slice(vdb, task_id, purpose[:500], [], max_items=6)
                if sl.get("context"):
                    text = ("\n\nThe owner's expectations relevant to this work (follow them; they come from the owner's "
                            "own statements):\n" + sl["context"])
    except Exception as exc:  # noqa: BLE001 - vault locked / unavailable must never break a job
        logger.debug("expectations unavailable: %s", exc)
    _cache[task_id] = (time.time(), text)
    if len(_cache) > 500:
        _cache.clear()
    return text
