"""Trust scores with decay. Trust can only make things STRICTER (lower trust ⇒ higher risk, probation ⇒ approvals);
it never unlocks class C or D."""
from __future__ import annotations

import uuid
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


# ------------------------------------------------------------------------------------------------ by kind of work (the plan of the memory, 10.5)
def records(db: Session, days: int = 180) -> dict[str, dict[str, dict[str, Any]]]:
    """{agent: {kind of work: {runs, right, last, jobs, likely}}}, only from answers that somebody else held against what was asked, or the person themself; never from what an agent says of itself.
    `likely`: between which two shares the true one lies nine times in ten: wide while there are few runs."""
    from datetime import timedelta

    from agentoodle.cognition.models import Judgement
    from agentoodle.cognition.reasoning import ANSWER
    from agentoodle.models import ExecutionEvent, Task

    told = {j.ref.split(":", 1)[1]: j for j in db.scalars(select(Judgement).where(Judgement.ref.like("answer:%"), Judgement.outcome.is_not(None), Judgement.domain != ANSWER,
                                                                                   Judgement.created_at > datetime.now(timezone.utc) - timedelta(days=days)))}
    who: dict[str, set[str]] = {str(i): {str(a) for a in (ids or [])[:1]} for i, ids in db.execute(select(Task.id, Task.agent_ids).where(Task.id.in_([uuid.UUID(i) for i in told])))} if told else {}
    of = ExecutionEvent.details["helper_agent_id"].as_string()
    for task, helper in db.execute(select(ExecutionEvent.task_id, of).where(ExecutionEvent.event_type == "agent.completed", ExecutionEvent.task_id.in_([uuid.UUID(i) for i in told]))) if told else ():
        if helper and str(task) in who:
            who[str(task)].add(str(helper))                       # an agent the person keeps, that did its part of it
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for job, agents in who.items():
        j = told[job]
        for a in agents:
            r = out.setdefault(a, {}).setdefault(j.domain.removeprefix(ANSWER), {"runs": 0, "right": 0, "last": "", "jobs": []})
            r["runs"], r["right"], r["last"] = r["runs"] + 1, r["right"] + bool(j.outcome), max(r["last"], j.created_at.isoformat())
            r["jobs"].append(job)
    for kinds in out.values():
        for r in kinds.values():
            r["likely"] = _between(r["right"], r["runs"])
    return out


def _between(right: int, runs: int, z: float = 1.645) -> list[float]:
    share, room = right / runs, z * z / runs
    middle, half = (share + room / 2) / (1 + room), z * ((share * (1 - share) + room / 4) / runs) ** 0.5 / (1 + room)
    return [round(max(0.0, middle - half), 2), round(min(1.0, middle + half), 2)]


def words(kinds: dict[str, dict[str, Any]] | None, job: Any = None) -> str:
    """In words, for whoever chooses an agent or weighs what it wrote. With `job`: only the kind of work that job was."""
    said = [f"{k}: right in {r['right']} of {r['runs']}" for k, r in sorted((kinds or {}).items(), key=lambda x: -x[1]["runs"]) if job is None or str(job) in r["jobs"]]
    return "checked by others so far, " + "; ".join(said) if said else ""


def as_dict(row: AgentTrust) -> dict[str, Any]:
    return {"subject": row.subject, "name": row.name, "trust": round(row.trust, 3), "state": row.state,
            "probation_remaining": row.probation_remaining, "successes": row.successes, "failures": row.failures,
            "violations": row.violations, "history": (row.history or [])[-30:]}
