"""A bell for waiting work: who puts a job in line rings, and the worker comes at once instead of looking every two seconds (a job lay one second on average before
anybody saw it, 2026-12-26). PostgreSQL carries the ring between the programs (LISTEN/NOTIFY), and only when the change is saved. Looking now and then stays, for a
ring nobody heard and for jobs whose time comes later."""
from __future__ import annotations

import asyncio
import logging
import threading

from sqlalchemy import event, text
from sqlalchemy.orm import Session

logger = logging.getLogger("agentoodle.bell")
WORK = "agentoodle_work"
_beside: set[asyncio.Event] = set()             # who waits in this program for something else than a new job (a person's answer)
SELDOM = 5                                      # with a bell that works, looking is needed this many times less often


@event.listens_for(Session, "after_flush")
def _ring(session, _context) -> None:
    from agentoodle.models import AgentSchedule, ApprovalRequest, Task

    if any(isinstance(o, AgentSchedule) and o.cron_expression == "@watch" or isinstance(o, Task) and o.status in {"queued", "cancel_requested"} or isinstance(o, ApprovalRequest) and o.status != "pending" for o in [*session.new, *session.dirty]) and session.get_bind().dialect.name == "postgresql":
        session.execute(text(f"NOTIFY {WORK}"))            # inside the transaction: heard when it is saved, never before


async def next_ring(seconds: float) -> None:
    """Until the bell of this program rings, at most `seconds`. A job went on up to a second and a half after the person had said yes (2026-12-26)."""
    _beside.add(rung := asyncio.Event())
    try:
        await asyncio.wait_for(rung.wait(), seconds)
    except TimeoutError:
        pass
    finally:
        _beside.discard(rung)


def ring_here() -> None:
    for other in _beside:
        other.set()


class Bell:
    def __init__(self) -> None:
        self._rung = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self.hears = False
        self._ended = threading.Event()

    def ring(self) -> None:
        self._rung.set()
        for other in _beside:
            other.set()

    async def wait(self, seconds: float) -> None:
        """Until it rings, at most `seconds` (longer when the bell works)."""
        try:
            await asyncio.wait_for(self._rung.wait(), seconds * SELDOM if self.hears else seconds)
        except TimeoutError:
            pass
        self._rung.clear()

    def listen(self) -> None:
        from agentoodle.db import engine

        if engine.dialect.name == "postgresql":
            threading.Thread(target=self._listen, daemon=True, name="bell").start()

    def stop(self) -> None:
        self._ended.set()

    def _listen(self) -> None:
        import psycopg

        from agentoodle.db import engine

        url = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
        while not self._ended.is_set():
            try:
                with psycopg.connect(url, autocommit=True) as line:
                    line.execute(f"LISTEN {WORK}")
                    self.hears = True
                    self._loop.call_soon_threadsafe(self.ring)          # what came while nobody listened
                    while not self._ended.is_set():
                        for _ in line.notifies(timeout=5.0, stop_after=1):
                            self._loop.call_soon_threadsafe(self.ring)
            except Exception as exc:  # noqa: BLE001 - the database restarts: until it is back the worker looks by itself
                logger.warning("the bell for new jobs is silent for a moment: %s", type(exc).__name__)
            finally:
                self.hears = False
            self._ended.wait(5)
