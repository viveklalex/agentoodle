"""Resource-aware capacity: how much work the machine can take right now.

There are no fixed caps on agents, sub-jobs or map items. Instead, before starting more work the platform asks this
module, which reads the live state of the computer (free memory, CPU load) and of the model server (the inference
gateway's queue). Work that does not fit right now waits instead of being refused, so a job can use thousands of
sub-agents on a big machine and still behave on a small one.
"""
from __future__ import annotations

import asyncio
from collections import deque
import os
import time
from typing import Any

import httpx

AGENT_MB = int(os.environ.get("CAPACITY_AGENT_MB", "10"))      # memory one running agent step needs (a coroutine; the model is shared)
RESERVE_MB = int(os.environ.get("CAPACITY_RESERVE_MB", "1024"))  # always leave this much free for the owner
DISK_WARN_MB = int(os.environ.get("CAPACITY_DISK_WARN_MB", "3000"))    # the owner is told
DISK_STOP_MB = int(os.environ.get("CAPACITY_DISK_STOP_MB", "1000"))    # no step begins; below about 500 results are no longer kept and databases may break
_cache: tuple[float, dict[str, Any]] = (0.0, {})


def _inference() -> dict[str, Any]:
    from agentoodle.config import get_settings

    s = get_settings()
    from agentoodle.llm import registry
    main = registry.target_for(s.ollama_model)
    if main is not None and main.provider not in ("llamacpp", "ollama"):
        # A remote provider: its per-minute budget is the limit (an agent step makes a call every few seconds).
        p = registry.provider(main.provider) or {}
        active = int(p.get("max_parallel") or (max(2, main.rpm // 8) if main.rpm else 8))
        return {"max_active": active, "max_waiting": active * 2, "waiting": 0, "provider": main.provider}
    if (s.llm_backend or "").lower() != "llamacpp":
        return {}
    try:
        r = httpx.get(s.llamacpp_url.rstrip("/") + "/status", timeout=1.5)
        return r.json() if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}


def snapshot(fresh: bool = False) -> dict[str, Any]:
    """Current machine state and how many agent steps may run at once (cached 2 s)."""
    global _cache
    if not fresh and time.monotonic() - _cache[0] < 2:
        return _cache[1]
    try:
        import psutil

        vm = psutil.virtual_memory()
        free_mb = vm.available // (1024 * 1024)
        cpu = psutil.cpu_percent(interval=None)
        cores = psutil.cpu_count() or 4
    except Exception:  # noqa: BLE001
        free_mb, cpu, cores = 4096, 50.0, os.cpu_count() or 4
    inf = _inference()
    by_memory = max(1, (free_mb - RESERVE_MB) // AGENT_MB)
    by_cpu = max(1, int(cores * 4 * (1.0 - min(cpu, 95) / 100)))   # agent steps mostly wait on I/O and the model
    # The model server is the real bottleneck: keep its queue fed but not overflowing.
    by_model = None
    if inf:
        by_model = max(1, int(inf.get("max_active", 4)) + max(0, int(inf.get("max_waiting", 50)) - int(inf.get("waiting", 0))) // 2)
    parallel = min(x for x in (by_memory, by_cpu, by_model) if x is not None)
    data = {"free_mb": int(free_mb), "cpu_percent": cpu, "cores": cores, "inference": inf,
            "parallel": int(parallel), "limited_by": min((("memory", by_memory), ("cpu", by_cpu)) +
                                                        ((("model", by_model),) if by_model else ()), key=lambda x: x[1])[0]}
    _cache = (time.monotonic(), data)
    return data


_disk: tuple[float, int | None] = (0.0, None)
_full = False


def disk_free_mb(fresh: bool = False) -> int | None:
    """Free space on the computer's own drive, where the files are saved (in Docker the program lies on a virtual disk that looks empty)."""
    global _disk
    if fresh or time.monotonic() - _disk[0] > 5 or _disk[1] is None:
        try:
            import shutil

            from agentoodle.config import get_settings

            saved = get_settings().workspace_dir / "outputs"
            _disk = (time.monotonic(), shutil.disk_usage(saved if saved.exists() else os.getcwd()).free // (1024 * 1024))
        except OSError:
            _disk = (time.monotonic(), None)
    return _disk[1]


def disk_full() -> bool:
    """True while there is too little space to work. It ends only with half as much again, or work would stop and start all the time."""
    global _full
    free = disk_free_mb()
    if free is not None:
        _full = free < (DISK_STOP_MB * 1.5 if _full else DISK_STOP_MB)
    return _full


def parallel() -> int:
    return snapshot()["parallel"]


def can_start_more() -> bool:
    s = snapshot()
    return s["free_mb"] > RESERVE_MB and s["cpu_percent"] < 97


class AdaptiveGate:
    """Like a semaphore whose size follows the machine. Who waits stands in line and is called when a place is free: waking everybody each time grew
    with the square of the list (45,000 wake-ups for 150 entries)."""

    LOOK = 2                                    # seconds after which the size is looked at again while somebody waits: it may have grown

    def __init__(self, ceiling: int | None = None) -> None:
        self.ceiling, self.active = ceiling, 0
        self._line: deque[asyncio.Future] = deque()
        self._timer: asyncio.TimerHandle | None = None

    def _limit(self) -> int:
        n = parallel()
        return min(n, self.ceiling) if self.ceiling else n

    def _call(self) -> None:
        while self._line and self.active < self._limit():
            place = self._line.popleft()
            if not place.done():
                self.active += 1
                place.set_result(None)
        if self._timer:
            self._timer.cancel()
        self._timer = asyncio.get_running_loop().call_later(self.LOOK, self._call) if self._line else None

    async def __aenter__(self):
        place = asyncio.get_running_loop().create_future()
        self._line.append(place)
        self._call()
        try:
            await place
        except asyncio.CancelledError:
            if place.done() and not place.cancelled():      # it was called in the same moment: the place goes to the next
                await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *exc):
        self.active -= 1
        self._call()
