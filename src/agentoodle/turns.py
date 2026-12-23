"""One process runs hundreds of agents on one thread. What keeps it answering while they all start at once:

- `fair(work)`: agents take turns. In one round of the event loop they get 50 ms together; the rest wait for the next round, and between two rounds
  the heartbeat, web requests, stops and timeouts have their go.
- `off_loop(fn)`: long reading and comparing is done beside the loop, by two helpers (more would only fight over the same processor).
- `once(key, fn)`: what is the same for all agents of a job is found out once, and all of them wait for that one result.

Measured on the owner's own data: looking up what is known about a job took 5 to 10 s and was done again for each of its agents, on the loop.
"""
from __future__ import annotations

import asyncio
import contextvars
import time
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any
from weakref import WeakKeyDictionary

ROUND = 0.05
_helpers = ThreadPoolExecutor(2, thread_name_prefix="agentoodle-prepare")
_rounds: WeakKeyDictionary[asyncio.AbstractEventLoop, "_Round"] = WeakKeyDictionary()
_found: dict[Any, tuple[float, asyncio.Future]] = {}


class _Round:
    used = 0.0
    counting = False

    def over(self) -> None:
        self.used, self.counting = 0.0, False


class _Fair:
    def __init__(self, work: Coroutine) -> None:
        self.work = work

    def __await__(self):
        loop = asyncio.get_running_loop()
        now, steps, trouble = _rounds.setdefault(loop, _Round()), self.work.__await__(), None
        waits_for: Any = None
        while True:
            while now.used >= ROUND:
                try:
                    yield None                           # the next round
                except GeneratorExit:
                    self.work.close()
                    raise
                except BaseException as exc:  # noqa: BLE001 - a stop: handed on to the work when its turn comes
                    trouble = exc
            if not now.counting:
                now.counting = True
                loop.call_soon(now.over)
            began = time.perf_counter()
            try:
                waits_for = steps.send(None) if trouble is None else steps.throw(trouble)
            except StopIteration as done:
                return done.value
            finally:
                now.used += time.perf_counter() - began
            trouble = None
            try:
                yield waits_for
            except GeneratorExit:
                self.work.close()
                raise
            except BaseException as exc:  # noqa: BLE001 - handed on to the work itself (a stop, a timeout)
                trouble = exc


async def fair(work: Coroutine) -> Any:
    return await _Fair(work)


async def off_loop(fn: Callable[..., Any], *args: Any) -> Any:
    """`fn` opens a database session of its own: the caller's belongs to the loop's thread."""
    from sqlalchemy.pool import StaticPool

    from agentoodle.db import engine

    if isinstance(engine.pool, StaticPool):              # a database with a single connection cannot be used from two threads
        return fn(*args)
    return await asyncio.get_running_loop().run_in_executor(_helpers, partial(contextvars.copy_context().run, fn, *args))


async def once(key: Any, fn: Callable[..., Any], *args: Any, seconds: float = 300) -> Any:
    loop, now = asyncio.get_running_loop(), time.monotonic()
    until, found = _found.get(key, (0.0, None))
    if found is None or until < now or found.get_loop() is not loop or (found.done() and (found.cancelled() or found.exception())):
        for old in [k for k, (end, _) in _found.items() if end < now]:
            del _found[old]
        found = asyncio.ensure_future(off_loop(fn, *args))
        _found[key] = (now + seconds, found)
    return await asyncio.shield(found)                   # one agent that is stopped does not take it away from the others
