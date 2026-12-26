"""What the person should hear about: notify() calls, approvals waiting, and finished or failed jobs.

The UI polls this and shows desktop pop-ups (browser notifications) plus the bell list.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.models import ExecutionEvent, Task
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"], dependencies=[Depends(require_api_key)])
KINDS = {"notify", "task.completed", "task.failed", "approval.pending", "hitl.requested", "plan.needs_configuration"}


def _destination(r: ExecutionEvent, d: dict, ask: bool) -> str:
    """Where clicking a notification takes the person. Every kind opens something."""
    if ask:
        return f"overseer:{d.get('thread') or 'overseer-initiated'}"          # Home → Overseer chat → Questions for you
    if r.event_type in {"approval.pending", "hitl.requested"}:
        return "#/approvals"                                                  # the approval card itself
    if d.get("open") and d.get("source") == "apps":
        return str(d["open"])                                                 # the app that dropped
    if d.get("activity"):
        return "#/activity"                                                   # what the platform does by itself
    if d.get("reminder_id"):
        return "#/schedules"                                                  # reminders live with schedules
    if r.event_type == "plan.needs_configuration" and not r.task_id:
        return "#/integrations"                                               # connect the missing tool
    if r.task_id:
        return f"#/executions?task={r.task_id}"                               # the job: progress, output, errors
    return "#/overseer-live"


def describe(r: ExecutionEvent, job: str = "") -> dict:
    """One notification as the bell shows it (title, body, where it leads)."""
    if r.event_type == "notify":
        title, body = (r.details or {}).get("title") or "Agentoodle", (r.details or {}).get("message") or r.message
    elif r.event_type == "task.completed":
        title, body = "Job finished", job or r.message
    elif r.event_type == "task.failed":
        title, body = "Job failed", f"{job} — {r.message}"[:300]
    elif r.event_type in {"approval.pending", "hitl.requested"}:
        title, body = "Approval needed", f"{r.message}" + (f" ({job})" if job else "")
    else:
        title, body = "Setup needed", r.message
    d = r.details or {}
    ask = r.event_type == "notify" and d.get("source") == "overseer"
    return {"id": str(r.id), "kind": r.event_type, "title": title, "body": body[:400], "full": str(body), "task_id": str(r.task_id) if r.task_id else None,
            "open": _destination(r, d, ask),
            "question": ask and (str(title).startswith(("Question", "Your decision", "Overseer needs")) or str(body).rstrip().endswith("?")),
            "urgent": r.level in {"warning", "error"} or r.event_type in {"approval.pending", "hitl.requested", "task.failed"},
            "at": r.created_at.isoformat() if r.created_at else None}


@router.get("")
def notifications(since: str | None = None, limit: int = 30, db: Session = Depends(get_db)):
    try:
        after = datetime.fromisoformat(since.replace("Z", "+00:00")) if since else datetime.now(timezone.utc) - timedelta(days=2)
    except ValueError:
        after = datetime.now(timezone.utc) - timedelta(days=2)
    rows = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type.in_(KINDS), ExecutionEvent.created_at > after)
                           .order_by(ExecutionEvent.created_at.desc()).limit(min(max(limit, 1), 100))))
    titles = {t.id: t.prompt for t in db.scalars(select(Task).where(Task.id.in_({r.task_id for r in rows if r.task_id})))} if rows else {}
    out = [describe(r, (titles.get(r.task_id) or "")[:90]) for r in rows]
    return {"items": out, "now": datetime.now(timezone.utc).isoformat()}
