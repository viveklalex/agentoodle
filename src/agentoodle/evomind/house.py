"""Keeping house in the memory, in the background, a little at a time: only when nobody's work needs the model. Each part is one short round; what is left waits for the next one."""
from __future__ import annotations

import asyncio
import logging

from agentoodle.evomind import catalogue

logger = logging.getLogger("agentoodle.memory")


async def _round() -> dict[str, dict[str, int]]:
    from agentoodle import activities
    from agentoodle.cognition import graph
    from agentoodle.cognition.consolidation import STRUCTURAL
    from agentoodle.db import PlatformSession

    done = {}
    with PlatformSession() as db:
        if activities.nobody_waits(db):
            done["sorted"] = await catalogue.sort(db, activities.ask)
        if activities.nobody_waits(db):
            done["things"] = await graph.settle(db, activities.ask, {"file", *STRUCTURAL})
    return done


def round_() -> None:
    """Called by the scheduler."""
    try:
        logger.info("memory kept in order: %s", asyncio.run(_round()))
    except Exception:  # noqa: BLE001 - the next round goes on
        logger.exception("the memory was not kept in order")
