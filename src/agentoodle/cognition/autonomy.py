"""Phase 4 — earned autonomy: how much the core may do on its own grows with its track record, per action class.

Levels: 0 suggest only · 1 act after the owner approves · 2 act, then report · 3 act silently.
A class moves up one level after a run of successes with a low failure rate, never above the owner's ceiling, and
moves down after failures. This governs only what the cognitive core starts by itself (suggestions, research jobs);
the Guardian, approvals and the permission system still apply to every tool call as before.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition.models import Autonomy

LEVELS = {0: "suggest", 1: "act after approval", 2: "act and report", 3: "act silently"}
DEFAULT_CEILING = {"research.job": 1, "suggest": 3}


def get(db: Session, action: str) -> Autonomy:
    row = db.get(Autonomy, action)
    if row is None:
        prefix = action.split(".")[0]
        ceiling = DEFAULT_CEILING.get(action, DEFAULT_CEILING.get(prefix, 1))
        row = Autonomy(action=action, level=0, ceiling=ceiling, successes=0, failures=0)
        db.add(row)
        db.flush()
    return row


def record(db: Session, action: str, ok: bool) -> Autonomy:
    row = get(db, action)
    if ok:
        row.successes += 1
    else:
        row.failures += 1
    n = row.successes + row.failures
    fail_rate = row.failures / n if n else 0.0
    if ok and row.successes >= 5 * (row.level + 1) and fail_rate < 0.1 and row.level < row.ceiling:
        row.level += 1
    elif not ok and n >= 4 and fail_rate > 0.25 and row.level > 0:
        row.level -= 1
    return row


def set_ceiling(db: Session, action: str, ceiling: int) -> Autonomy:
    row = get(db, action)
    row.ceiling = max(0, min(3, int(ceiling)))
    row.level = min(row.level, row.ceiling)
    return row


def allowed(db: Session, action: str, needed: int) -> bool:
    return get(db, action).level >= needed


def table(db: Session) -> list[dict[str, Any]]:
    return [{"action": r.action, "level": r.level, "level_name": LEVELS[r.level], "ceiling": r.ceiling,
             "successes": r.successes, "failures": r.failures} for r in db.scalars(select(Autonomy).order_by(Autonomy.action))]
