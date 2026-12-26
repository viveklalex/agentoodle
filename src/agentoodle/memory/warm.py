"""The first search after a start read every stored vector from the database while somebody waited (5 to 20 seconds, 2026-12-26). The worker reads them once by itself, beside its work,
and makes the vectors of what a job wrote down as soon as the job is over. Read without the rights of an agent only the common memories came (1,575 of 5,701): the first question still
read the rest and took 8 seconds, so everything is read here. What an agent may see is decided at its own search."""
from __future__ import annotations

import logging
import threading
import time

logger = logging.getLogger("agentoodle.memory")
_one_at_a_time = threading.Lock()


def _read() -> None:
    from agentoodle.cognition import histories, memory
    from agentoodle.db import SessionLocal
    from agentoodle.memory.work_graph import search_work

    began = time.monotonic()
    for search in (lambda db: search_work(db, "earlier work", 1, everything=True), lambda db: memory.recall(db, "earlier work"), lambda db: histories.search(db, "earlier work")):
        try:
            with SessionLocal() as db:
                search(db)
        except Exception as exc:  # noqa: BLE001 - then the first search reads them, as before
            logger.warning("memory was not read ahead: %s: %s", type(exc).__name__, str(exc)[:200])
    logger.info("memory read ahead in %.1f s", time.monotonic() - began)


def _catch_up() -> None:
    """Memories that were written since: their vectors are made and read now, not while the next person waits."""
    if not _one_at_a_time.acquire(blocking=False):
        return
    try:
        from agentoodle.db import SessionLocal
        from agentoodle.memory.work_graph import search_work

        with SessionLocal() as db:
            search_work(db, "earlier work", 1, everything=True)
    except Exception as exc:  # noqa: BLE001 - then the next search does it, as before
        logger.warning("new memories were not read ahead: %s: %s", type(exc).__name__, str(exc)[:200])
    finally:
        _one_at_a_time.release()


def begin(after_a_job: bool = False) -> None:
    from agentoodle.db import engine

    if engine.dialect.name == "postgresql":
        threading.Thread(target=_catch_up if after_a_job else _read, daemon=True, name="memory-ahead").start()
