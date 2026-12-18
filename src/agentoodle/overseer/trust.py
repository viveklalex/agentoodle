"""Trust scores with decay. Trust can only make things STRICTER (lower trust ⇒ higher risk, probation ⇒ approvals);
it never unlocks class C or D."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.overseer.models import AgentTrust

NEUTRAL = 0.5
UP = 0.02           # slow up on verified success
DOWN = 0.10         # fast down on failure
DECAY_PER_DAY = 0.05
PROBATION_TASKS = 20


def get(db: Session, subject: str, name: str = "") -> AgentTrust:
    row = db.get(AgentTrust, subject)
    if row is None:
        row = AgentTrust(subject=subject, name=name or subject, trust=NEUTRAL, history=[])
        db.add(row)
        db.flush()
    elif name and not row.name:
        row.name = name
    return row


def _log(row: AgentTrust, event: str, delta: float, note: str = "") -> None:
    hist = list(row.history or [])[-199:]
    hist.append({"ts": datetime.now(timezone.utc).isoformat(), "event": event, "delta": round(delta, 3),
                 "trust": round(row.trust, 3), "note": note[:200]})
    row.history = hist


def record_success(db: Session, subject: str, name: str = "", note: str = "") -> AgentTrust:
    row = get(db, subject, name)
    row.successes += 1
    row.trust = min(1.0, row.trust + UP)
    if row.state == "probation":
        row.probation_remaining = max(0, row.probation_remaining - 1)
        if row.probation_remaining == 0:
            row.state = "active"
    _log(row, "success", UP, note)
    return row


def record_failure(db: Session, subject: str, name: str = "", note: str = "") -> AgentTrust:
    row = get(db, subject, name)
    row.failures += 1
    row.trust = max(0.0, row.trust - DOWN)
    _log(row, "failure", -DOWN, note)
    return row


def record_violation(db: Session, subject: str, name: str = "", note: str = "") -> AgentTrust:
    row = get(db, subject, name)
    delta = -row.trust
    row.violations += 1
    row.trust = 0.0
    row.state = "suspended"
    _log(row, "violation", delta, note)
    try:                                      # a violating agent loses its access, and so do its children
        import uuid as _uuid

        from agentoodle.access.service import stop_agent
        from agentoodle.models import Agent as _Agent

        ag = db.get(_Agent, _uuid.UUID(str(subject)))
        if ag is not None and not ag.is_system:
            stop_agent(db, ag.id, by="overseer", reason=f"violation: {note}"[:300])
    except Exception:  # noqa: BLE001 — subject may not be an agent id; suspension still blocks it
        pass
    return row


def start_probation(db: Session, subject: str, note: str = "") -> AgentTrust:
    row = get(db, subject)
    row.state = "probation"
    row.probation_remaining = PROBATION_TASKS
    row.trust = max(row.trust, 0.3)
    _log(row, "probation", 0, note)
    return row


def decay_all(db: Session) -> int:
    """Pull every score toward neutral when nothing new was observed (old behaviour stops counting)."""
    now = datetime.now(timezone.utc)
    n = 0
    for row in db.scalars(select(AgentTrust)):
        upd = row.updated_at if row.updated_at and row.updated_at.tzinfo else (row.updated_at or now).replace(tzinfo=timezone.utc)
        days = (now - upd).total_seconds() / 86400
        if days < 1 or row.state == "suspended":
            continue
        step = min(abs(row.trust - NEUTRAL), DECAY_PER_DAY * days)
        if step > 0.001:
            row.trust += step if row.trust < NEUTRAL else -step
            n += 1
    db.commit()
    return n


def as_dict(row: AgentTrust) -> dict[str, Any]:
    return {"subject": row.subject, "name": row.name, "trust": round(row.trust, 3), "state": row.state,
            "probation_remaining": row.probation_remaining, "successes": row.successes, "failures": row.failures,
            "violations": row.violations, "history": (row.history or [])[-30:]}
