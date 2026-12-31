"""Keeping house in the memory, in the background, a little at a time: only when nobody's work needs the model. Each part is one short round; what is left waits for the next one."""
from __future__ import annotations

import asyncio
import logging

from agentoodle.evomind import catalogue, lifecycle
from agentoodle.evomind.contracts import utcnow

logger = logging.getLogger("agentoodle.memory")
LOTS = 5


async def _round() -> dict[str, dict]:
    from agentoodle import activities
    from agentoodle.cognition import graph, reasoning
    from agentoodle.cognition.consolidation import STRUCTURAL
    from agentoodle.db import PlatformSession

    done = {}
    with PlatformSession() as db:
        async def copies() -> dict[str, int]:
            return {"put together": lifecycle.copies(db)}

        async def sorted_() -> dict[str, int]:                       # several short lots: thousands lie unsorted, and one lot takes seconds
            all_ = {"by_kind": 0, "read": 0, "proposed": 0, "shared": 0}
            for _ in range(LOTS):
                if not activities.nobody_waits(db):
                    break
                got = await catalogue.sort(db, activities.ask)
                all_ = {k: v + got.get(k, 0) for k, v in all_.items()}
                if not got["read"]:
                    break
            return all_

        async def checked() -> dict[str, str]:                       # one an hour is held against its original: that reads a whole job
            return await lifecycle.sample(db, activities.ask) if utcnow().minute < 5 else {}

        for name, work in (("sorted", sorted_), ("copies", copies), ("compared", lambda: lifecycle.compare(db, activities.ask)), ("checked", checked),
                           ("guesses", lambda: reasoning.settle_due(db, activities.ask)),
                           ("things", lambda: graph.settle(db, activities.ask, {"file", *STRUCTURAL}))):
            if not activities.nobody_waits(db):
                break
            try:
                done[name] = await work()
            except Exception:  # noqa: BLE001 - what one part stumbles over does not keep the others from their turn
                db.rollback()
                logger.exception("keeping the memory in order: %s", name)
        lifecycle.written_down(db)
    return done


def round_() -> None:
    """Called by the scheduler."""
    try:
        logger.info("memory kept in order: %s", asyncio.run(_round()))
    except Exception:  # noqa: BLE001 - the next round goes on
        logger.exception("the memory was not kept in order")
