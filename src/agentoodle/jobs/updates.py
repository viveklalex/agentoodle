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


def line(title: str, record: dict[str, Any]) -> str:
    """One job in a line, from the record alone (overseer/lead.py)."""
    waits = ", ".join(record.get("waits_for_the_person") or [])
    return (f"“{title}”: {_minutes(record.get('minutes') or 0)} so far, {record.get('steps') or 0} step{'' if record.get('steps') == 1 else 's'} taken."
            + (f" Waiting for your answer: {waits}." if waits else f" Now: {record['now']}." if record.get("now") else ""))


def due(db: Session, task: Task, now: datetime | None = None, first: float = FIRST_MINUTES) -> float:
    """After how many minutes of its own work a word from this job is due now; 0 when none is."""
    from agentoodle.activities import aside

    now = now or datetime.now(timezone.utc)
    started = db.scalar(select(ExecutionEvent.created_at).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type == "task.started").order_by(ExecutionEvent.created_at).limit(1))
    if started is None:
        return 0
    waited, waits = aside(db, task.id)
    if waits:                                                             # it does nothing now, on purpose: that is no news
        return 0
    started, minutes = _aware(started), ((now - _aware(started)).total_seconds() - waited) / 60
    last = db.scalar(select(ExecutionEvent.created_at).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type == "job.update",
                                                             ExecutionEvent.created_at >= started).order_by(ExecutionEvent.created_at.desc()).limit(1))
    at = first
    while last and at <= (_aware(last) - started).total_seconds() / 60:       # the next one after the last word, not after the number of them:
        at *= 2                                                               # after a pause of the platform the missed ones came one a minute
    return minutes if minutes >= at else 0


def tell(db: Session, now: datetime | None = None, tasks: list[Task] | None = None) -> int:
    """What the record says of jobs that take long, without asking anybody. Returns how many updates were said."""
    from agentoodle.overseer.models import OverseerMessage
    from agentoodle.services.execution_events import add_execution_event

    n = 0
    for task in db.scalars(select(Task).where(Task.status == "running")).all() if tasks is None else tasks:
        if not (minutes := due(db, task, now)):
            continue
        s = state(db, task)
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
