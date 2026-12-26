"""Event bus: one table (overseer_events) + PostgreSQL NOTIFY so the Live Intelligence stream is push-based.

Also the agent-awareness adapter: copies ExecutionEvent / ActivityEvent / task status changes into the shared
event format, remembering a cursor so nothing is read twice."""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from agentoodle.models import ActivityEvent, Agent, ExecutionEvent, Task
from agentoodle.overseer.models import OverseerCursor, OverseerEvent

logger = logging.getLogger(__name__)
CHANNEL = "overseer_events"
STREAMS = {"observation", "thinking", "decision", "communication", "action", "escalation"}


def new_correlation() -> str:
    return uuid.uuid4().hex[:16]


def emit(db: Session, *, source: str, kind: str, message: str, stream: str = "observation", actor: str = "",
         severity: int = 1, subject_type: str | None = None, subject_id: str | None = None, data: dict | None = None,
         dedupe_key: str | None = None, correlation_id: str | None = None, privacy: str = "normal",
         handled: bool = False, commit: bool = True) -> OverseerEvent | None:
    """Record one event. Returns None when an event with the same dedupe_key arrived in the last 10 minutes."""
    if stream not in STREAMS:
        stream = "observation"
    if dedupe_key:
        recent = datetime.now(timezone.utc) - timedelta(minutes=10)
        if db.scalar(select(OverseerEvent.seq).where(OverseerEvent.dedupe_key == dedupe_key, OverseerEvent.ts > recent).limit(1)):
            return None
    ev = OverseerEvent(source=source, kind=kind, stream=stream, actor=actor or source, severity=max(0, min(5, severity)),
                       subject_type=subject_type, subject_id=subject_id, message=message[:4000], data=data or {},
                       dedupe_key=dedupe_key, correlation_id=correlation_id, privacy=privacy, handled=handled)
    db.add(ev)
    db.flush()
    _notify(db, ev)
    if commit:
        db.commit()
    return ev


def _notify(db: Session, ev: OverseerEvent) -> None:
    if db.bind is None or db.bind.dialect.name != "postgresql":
        return
    try:
        db.execute(text("SELECT pg_notify(:c, :p)"), {"c": CHANNEL, "p": json.dumps({"seq": ev.seq, "stream": ev.stream})})
    except Exception as exc:  # noqa: BLE001 - notify is best effort; the stream also polls
        logger.debug("pg_notify failed: %s", exc)


def to_dict(ev: OverseerEvent, reveal: bool = False) -> dict[str, Any]:
    masked = ev.privacy == "sensitive" and not reveal
    return {"seq": ev.seq, "id": str(ev.id), "ts": ev.ts.isoformat() if ev.ts else None, "source": ev.source, "kind": ev.kind,
            "stream": ev.stream, "actor": ev.actor, "subject": {"type": ev.subject_type, "id": ev.subject_id},
            "severity": ev.severity, "message": "[sensitive — click to reveal]" if masked else ev.message,
            "data": {} if masked else ev.data, "correlation_id": ev.correlation_id, "privacy": ev.privacy}


# ------------------------------------------------------------------------------------------------- adapters
def _cursor(db: Session, name: str) -> OverseerCursor:
    cur = db.get(OverseerCursor, name)
    if cur is None:
        cur = OverseerCursor(name=name, position=datetime.now(timezone.utc).isoformat())
        db.add(cur)
        db.flush()
    return cur


_SEVERITY = {"debug": 0, "info": 1, "warning": 3, "warn": 3, "error": 4, "critical": 5}


# Agent ↔ agent (and agent ↔ owner) traffic: handoffs, delegations, relayed messages, shared memory, critic feedback, approvals.
COMMUNICATION_KINDS = ("handoff", "agent.message", "message", "agent.delegated", "memory.shared_to_agent", "critic.",
                       "approval.requested", "prompt.received", "notify")


def pull_agent_events(db: Session, limit: int = 500) -> int:
    """Copy new ExecutionEvents and ActivityEvents into overseer_events. Returns how many were copied."""
    n = 0
    cur = _cursor(db, "execution_events")
    since = datetime.fromisoformat(cur.position)
    rows = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.created_at > since)
                           .order_by(ExecutionEvent.created_at.asc()).limit(limit)))
    names = {a.id: a.name for a in db.scalars(select(Agent))} if rows else {}
    for r in rows:
        cur.position = r.created_at.isoformat()
        if (r.details or {}).get("source") == "overseer":
            continue  # the Overseer's own notifications: already in its stream, never re-observe them (echo loop)
        stream = "communication" if r.event_type.startswith(COMMUNICATION_KINDS) else "observation"
        actor = names.get(r.agent_id, "Agent") if r.agent_id else "Agent fleet"
        emit(db, source="agent", kind=r.event_type, message=r.message, stream=stream, actor=actor,
             severity=_SEVERITY.get((r.level or "info").lower(), 1), subject_type="task" if r.task_id else "agent",
             subject_id=str(r.task_id or r.agent_id or ""), data={"agent_id": str(r.agent_id) if r.agent_id else None,
                                                                  "task_id": str(r.task_id) if r.task_id else None, **(r.details or {})},
             commit=False)
        cur.position = r.created_at.isoformat()
        n += 1
    cur2 = _cursor(db, "activity_events")
    since2 = datetime.fromisoformat(cur2.position)
    acts = list(db.scalars(select(ActivityEvent).where(ActivityEvent.created_at > since2)
                           .order_by(ActivityEvent.created_at.asc()).limit(limit)))
    for a in acts:
        emit(db, source="agent", kind=f"activity.{a.action}", message=f"{a.action} → {a.target} ({a.status})",
             actor=a.actor or a.actor_type, severity=3 if a.status not in {"ok", "success"} else 1,
             subject_type="task" if a.task_id else "agent", subject_id=str(a.task_id or a.agent_id or ""),
             data={"target": a.target, "status": a.status, "latency_ms": a.latency_ms, "namespace": a.namespace}, commit=False)
        cur2.position = a.created_at.isoformat()
        n += 1
    db.commit()
    score_agent_outcomes(db)
    return n


# How agent work moves trust. Neutral 0.5 is the START, not the answer: finished, failed and critic-reviewed work counts.
TRUST_SUCCESS = ("agent.completed", "critic.pass")
TRUST_FAILURE = ("agent.attempt_failed", "tool.repeated_failure", "task.failed", "agent.failed")


def score_agent_outcomes(db: Session, limit: int = 1000) -> int:
    """Per-agent trust from real outcomes. Own cursor, first run looks back 30 days so existing history counts."""
    from datetime import timedelta

    from agentoodle.overseer import trust
    cur = db.get(OverseerCursor, "trust_outcomes")
    if cur is None:
        cur = OverseerCursor(name="trust_outcomes", position=(datetime.now(timezone.utc) - timedelta(days=30)).isoformat())
        db.add(cur)
        db.flush()
    since = datetime.fromisoformat(cur.position)
    rows = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.created_at > since, ExecutionEvent.agent_id.is_not(None),
                                                        ExecutionEvent.event_type.in_(TRUST_SUCCESS + TRUST_FAILURE))
                           .order_by(ExecutionEvent.created_at.asc()).limit(limit)))
    names = {a.id: a.name for a in db.scalars(select(Agent))} if rows else {}
    for r in rows:
        name = names.get(r.agent_id, "")
        if r.event_type in TRUST_SUCCESS:
            trust.record_success(db, str(r.agent_id), name, f"{r.event_type}: {(r.message or '')[:120]}")
        else:
            trust.record_failure(db, str(r.agent_id), name, f"{r.event_type}: {(r.message or '')[:120]}")
        cur.position = r.created_at.isoformat()
    db.commit()
    return len(rows)


def task_snapshot(db: Session) -> list[dict[str, Any]]:
    """Running / waiting tasks with how long since their last event — input for the stuck detector."""
    out = []
    for t in db.scalars(select(Task).where(Task.status.in_(["running", "awaiting_approval", "blocked", "queued"])).limit(200)):
        last, last_kind = db.execute(select(ExecutionEvent.created_at, ExecutionEvent.event_type).where(ExecutionEvent.task_id == t.id)
                                     .order_by(ExecutionEvent.created_at.desc()).limit(1)).first() or (None, "")
        acted = db.scalar(select(ExecutionEvent.id).where(ExecutionEvent.task_id == t.id, ExecutionEvent.event_type == "tool.started").limit(1)) is not None
        errors = [m or "" for m in db.scalars(select(ExecutionEvent.message).where(ExecutionEvent.task_id == t.id, ExecutionEvent.event_type == "task.retrying")
                                              .order_by(ExecutionEvent.created_at.desc()).limit(2))] if t.attempts >= 2 else []
        out.append({"id": str(t.id), "status": t.status, "prompt": (t.prompt or "")[:300], "attempts": t.attempts, "last_errors": errors, "acted": acted, "waits_for_person": last_kind == "hitl.requested",
                    "agent_ids": t.agent_ids or [], "last_event": (last or t.updated_at or t.created_at).isoformat(), "merged_into": (t.trigger_json or {}).get("merged_into")})
    return out
