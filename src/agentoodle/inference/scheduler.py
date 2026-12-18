"""Admission scheduler for the one shared model: at most `max_active` requests run at once (= llama-server slots),
at most `max_waiting` wait; the rest get "queue full" (HTTP 429) right away instead of piling up.

Order: priority first (high > normal > low), FIFO within a priority. A waiting request gains one priority level
every `aging_seconds`, so background work is delayed, never starved. A request that waits longer than
`wait_timeout` gives up with QueueTimeout. The scheduler only holds requests; the model stays loaded once.
"""
from __future__ import annotations

import asyncio
import contextlib
import itertools
import time
from dataclasses import dataclass, field

RANK = {"high": 0, "normal": 1, "low": 2}


class QueueFull(RuntimeError):
    pass


class QueueTimeout(RuntimeError):
    pass


@dataclass
class _Waiter:
    rank: int
    seq: int
    since: float
    future: asyncio.Future = field(repr=False)


class AdmissionScheduler:
    def __init__(self, max_active: int = 4, max_waiting: int = 50, wait_timeout: float = 120.0,
                 aging_seconds: float = 30.0) -> None:
        self.max_active = max_active
        self.max_waiting = max_waiting
        self.wait_timeout = wait_timeout
        self.aging_seconds = aging_seconds
        self.active = 0
        self._waiters: list[_Waiter] = []
        self._seq = itertools.count()
        self.stats = {"admitted": 0, "rejected_full": 0, "timed_out": 0, "completed": 0, "wait_seconds_total": 0.0}

    def _effective(self, w: _Waiter, now: float) -> tuple[float, int]:
        boost = (now - w.since) / self.aging_seconds if self.aging_seconds > 0 else 0
        return (w.rank - boost, w.seq)

    def _dispatch(self) -> None:
        now = time.monotonic()
        while self.active < self.max_active and self._waiters:
            best = min(self._waiters, key=lambda w: self._effective(w, now))
            self._waiters.remove(best)
            if best.future.done():          # cancelled or timed out meanwhile
                continue
            self.active += 1
            best.future.set_result(now - best.since)

    async def acquire(self, priority: str = "normal") -> float:
        """Wait for a slot; returns seconds waited."""
        rank = RANK.get(priority, 1)
        if self.active < self.max_active and not self._waiters:
            self.active += 1
            self.stats["admitted"] += 1
            return 0.0
        if len(self._waiters) >= self.max_waiting:
            self.stats["rejected_full"] += 1
            raise QueueFull(f"{len(self._waiters)} requests already waiting")
        waiter = _Waiter(rank, next(self._seq), time.monotonic(), asyncio.get_running_loop().create_future())
        self._waiters.append(waiter)
        self._dispatch()
        try:
            waited = await asyncio.wait_for(asyncio.shield(waiter.future), self.wait_timeout)
        except asyncio.TimeoutError:
            if waiter.future.done() and not waiter.future.cancelled():   # admitted at the last moment
                waited = waiter.future.result()
            else:
                waiter.future.cancel()
                with contextlib.suppress(ValueError):
                    self._waiters.remove(waiter)
                self.stats["timed_out"] += 1
                raise QueueTimeout(f"waited {self.wait_timeout:.0f} s for a free model slot") from None
        except asyncio.CancelledError:
            if waiter.future.done() and not waiter.future.cancelled():
                self.release()
            else:
                waiter.future.cancel()
                with contextlib.suppress(ValueError):
                    self._waiters.remove(waiter)
            raise
        self.stats["admitted"] += 1
        self.stats["wait_seconds_total"] += waited
        return waited

    def release(self) -> None:
        self.active = max(0, self.active - 1)
        self.stats["completed"] += 1
        self._dispatch()

    @contextlib.asynccontextmanager
    async def slot(self, priority: str = "normal"):
        waited = await self.acquire(priority)
        try:
            yield waited
        finally:
            self.release()

    def snapshot(self) -> dict:
        by = {k: 0 for k in RANK}
        inv = {v: k for k, v in RANK.items()}
        for w in self._waiters:
            by[inv[w.rank]] += 1
        return {"active": self.active, "max_active": self.max_active, "waiting": len(self._waiters),
                "max_waiting": self.max_waiting, "waiting_by_priority": by, **self.stats}
