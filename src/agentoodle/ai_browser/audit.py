"""Structured per-action execution audit log & live latency/health metrics for AI Browser."""
from __future__ import annotations

import itertools
import statistics
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class ExecutionAuditLog:
    """In-memory bounded execution log backing the Browser Monitoring UI and structured logs."""

    max_entries: int = 500
    _events: deque[dict[str, Any]] = field(default_factory=lambda: deque(maxlen=500))
    _active: dict[str, dict[str, Any]] = field(default_factory=dict)
    _seq: Any = field(default_factory=lambda: itertools.count(1))
    _total_ok: int = 0
    _total_failed: int = 0

    def __post_init__(self) -> None:
        self._events = deque(maxlen=self.max_entries)

    def start(
        self,
        *,
        action: str,
        agent_id: str = "",
        task_id: str = "",
        browser_id: str = "chrome-primary",
        tab_id: str = "",
        method: str = "dom",
    ) -> tuple[str, float]:
        op_id = f"op_{next(self._seq)}"
        self._active[op_id] = {
            "op_id": op_id,
            "started_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "agent_id": agent_id or "shared",
            "task_id": task_id,
            "browser_id": browser_id,
            "tab_id": tab_id,
            "action": action,
            "method": method,
        }
        return op_id, time.perf_counter()

    def finish(
        self,
        op_id: str,
        started_perf: float,
        *,
        ok: bool,
        tab_id: str = "",
        method: str = "",
        verified: bool | None = None,
        failure_reason: str = "",
        recovery_attempts: int = 0,
    ) -> dict[str, Any]:
        meta = self._active.pop(op_id, {})
        duration_ms = round((time.perf_counter() - started_perf) * 1000, 1)
        if ok:
            self._total_ok += 1
        else:
            self._total_failed += 1
        record = {
            "op_id": op_id,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "agent_id": meta.get("agent_id", "shared"),
            "task_id": meta.get("task_id", ""),
            "browser_id": meta.get("browser_id", "chrome-primary"),
            "tab_id": tab_id or meta.get("tab_id", ""),
            "action": meta.get("action", ""),
            "method": method or meta.get("method", "dom"),
            "duration_ms": duration_ms,
            "ok": bool(ok),
            "verified": verified,
            "failure_reason": str(failure_reason or "")[:300],
            "recovery_attempts": int(recovery_attempts or 0),
        }
        self._events.append(record)
        return record

    def summary(self, *, recent_limit: int = 40) -> dict[str, Any]:
        events = list(self._events)
        durations = [e["duration_ms"] for e in events if isinstance(e.get("duration_ms"), (int, float))]
        avg_ms = round(statistics.mean(durations), 1) if durations else 0.0
        p95_ms = round(sorted(durations)[int(0.95 * (len(durations) - 1))], 1) if durations else 0.0
        failed = [e for e in events if not e.get("ok")][-15:]
        return {
            "total_operations": self._total_ok + self._total_failed,
            "succeeded": self._total_ok,
            "failed": self._total_failed,
            "avg_latency_ms": avg_ms,
            "p95_latency_ms": p95_ms,
            "active_operations": list(self._active.values()),
            "recent_failures": failed,
            "recent_events": events[-max(1, min(int(recent_limit or 40), 200)):],
        }
