"""Word from a job that takes long: what is done, what it is doing now, what it still has to do.

The first after ten minutes, then after twenty, forty, eighty...: often enough to know it is alive, never a stream. Short jobs say nothing
in between; their result is the news. Everything said is read from what the job recorded.
"""
from __future__ import annotations

import os
import textwrap
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import ExecutionEvent, Task
from agentoodle.timeutil import aware as _aware

FIRST_MINUTES = float(os.environ.get("JOB_UPDATE_MINUTES", "10") or 10)


def _minutes(m: float) -> str:
    return f"{m:.0f} minutes" if m < 90 else f"{m / 60:.1f} hours"


def state(db: Session, task: Task) -> dict[str, Any]:
    from agentoodle.api.routes.lineage import _doing
    from agentoodle.cognition.models import Investigation
    from agentoodle.models import ApprovalRequest

    started, last, steps = None, None, 0
    for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type.in_(("task.started", "llm.response", "tool.started", "tool.completed", "tool.failed", "answer.drafted")))
                        .order_by(ExecutionEvent.created_at, ExecutionEvent.id)):
        if e.event_type == "task.started":
            started = started or _aware(e.created_at)
        else:
            last, steps = e, steps + (e.event_type == "tool.started")
    inv = db.scalar(select(Investigation).where(Investigation.task_id == str(task.id)).limit(1))     # its prompt is a briefing for the agent
    asked = db.scalars(select(ApprovalRequest.resource_name).where(ApprovalRequest.task_id == task.id, ApprovalRequest.status == "pending"))
    return {"title": f"{inv.title}: {inv.objective}" if inv else "", "started": started, "steps": steps, "now": _doing(last) if last else "", "waiting_for_you": list(asked)}


def text(task: Task, s: dict[str, Any], minutes: float) -> str:
    title = textwrap.shorten(s.get("title") or task.prompt or "", 110, placeholder=" …")
    line = f"Still working on “{title}”, {_minutes(minutes)} so far, {s['steps']} step{'' if s['steps'] == 1 else 's'} taken."
    if s["waiting_for_you"]:
        return line + f" Waiting for your answer: {', '.join(s['waiting_for_you'])}."
    return line + (f" Now: {s['now']}." if s["now"] else "")


def tell(db: Session, now: datetime | None = None) -> int:
    """Called by the Overseer. Returns how many updates were said."""
    from agentoodle.activities import aside
    from agentoodle.overseer.models import OverseerMessage
    from agentoodle.services.execution_events import add_execution_event

    now, n = now or datetime.now(timezone.utc), 0
    for task in db.scalars(select(Task).where(Task.status == "running").limit(50)):
        s = state(db, task)
        if s["started"] is None:
            continue
        waited, waits = aside(db, task.id)
        if waits:                                                         # it does nothing now, on purpose: that is no news
            continue
        minutes = ((now - s["started"]).total_seconds() - waited) / 60
        last = db.scalar(select(ExecutionEvent.created_at).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type == "job.update",
                                                                 ExecutionEvent.created_at >= s["started"]).order_by(ExecutionEvent.created_at.desc()).limit(1))
        due = FIRST_MINUTES
        while last and due <= (_aware(last) - s["started"]).total_seconds() / 60:     # the next one after the last word, not after the number of them:
            due *= 2                                                                  # after a pause of the platform the missed ones came one a minute
        if minutes < due:
            continue
        message = text(task, s, minutes)
        add_execution_event(db, "job.update", message, task_id=task.id, details={"minutes": round(minutes), "steps": s["steps"]})
        if (task.trigger_json or {}).get("type") != "overseer":           # its own investigations are followed on their page
            m = OverseerMessage(thread="job-updates", role="overseer", text=message, initiated=False, refs={"open": f"#/executions?task={task.id}"})
            db.add(m)
            db.flush()
            add_execution_event(db, "notify", message, task_id=task.id, details={"title": "Job update", "message": message, "source": "jobs", "message_id": str(m.id)})
            n += 1
    db.commit()
    return n
