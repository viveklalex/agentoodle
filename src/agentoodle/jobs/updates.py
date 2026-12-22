"""Word from a job that takes long: what is done, what it is doing now, what it still has to do.

The first after ten minutes, then after twenty, forty, eighty...: often enough to know it is alive, never a stream. Short jobs say nothing
in between; their result is the news. Everything said is read from what the job recorded.
"""
from __future__ import annotations

import os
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
    started, nodes, tool = None, {}, None
    for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id).order_by(ExecutionEvent.created_at, ExecutionEvent.id)):
        d = e.details or {}
        if e.event_type == "task.started":
            started = started or _aware(e.created_at)
        elif e.event_type.startswith("node.") and d.get("node") and d.get("state"):
            nodes[d["node"]] = d["state"]
        elif e.event_type == "tool.started":
            tool = d.get("tool") or tool
    total = max(len(((task.plan_json or {}).get("agents")) or []), len(nodes), len(task.agent_ids or []), 1)
    named = lambda n: n.replace("_", " ").replace("-", " ")  # noqa: E731
    from agentoodle.cognition.models import Investigation
    from agentoodle.models import ApprovalRequest

    inv = db.scalar(select(Investigation).where(Investigation.task_id == str(task.id)).limit(1))     # its prompt is a briefing for the agent
    asked = [] if nodes else list(db.scalars(select(ApprovalRequest.resource_name).where(ApprovalRequest.task_id == task.id, ApprovalRequest.status == "pending").limit(3)))
    return {"title": f"{inv.title}: {inv.objective}" if inv else "", "started": started, "total": total, "done": [named(n) for n, s in nodes.items() if s == "succeeded"],
            "now": [named(n) for n, s in nodes.items() if s in {"running", "retrying"}],
            "waiting_for_you": [named(n) for n, s in nodes.items() if s == "awaiting_human"] or asked, "tool": tool}


def text(task: Task, s: dict[str, Any], minutes: float) -> str:
    title = " ".join((s.get("title") or task.prompt or "").split())[:110]
    line = f"Still working on “{title}”, {_minutes(minutes)} so far. {len(s['done'])} of {s['total']} step{'s' if s['total'] != 1 else ''} done"
    line += f" (last: {s['done'][-1]})." if s["done"] else "."
    if s["now"]:
        line += f" Now: {', '.join(s['now'][:3])}."
    if s["waiting_for_you"]:
        line += f" Waiting for your answer: {', '.join(s['waiting_for_you'][:3])}."
    return line


def tell(db: Session, now: datetime | None = None) -> int:
    """Called by the Overseer. Returns how many updates were said."""
    from agentoodle.overseer.models import OverseerMessage
    from agentoodle.services.execution_events import add_execution_event

    now, n = now or datetime.now(timezone.utc), 0
    for task in db.scalars(select(Task).where(Task.status == "running").limit(50)):
        s = state(db, task)
        if s["started"] is None:
            continue
        minutes = (now - s["started"]).total_seconds() / 60
        last = db.scalar(select(ExecutionEvent.created_at).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type == "job.update",
                                                                 ExecutionEvent.created_at >= s["started"]).order_by(ExecutionEvent.created_at.desc()).limit(1))
        due = FIRST_MINUTES
        while last and due <= (_aware(last) - s["started"]).total_seconds() / 60:     # the next one after the last word, not after the number of them:
            due *= 2                                                                  # after a pause of the platform the missed ones came one a minute
        if minutes < due:
            continue
        message = text(task, s, minutes)
        add_execution_event(db, "job.update", message, task_id=task.id, details={"minutes": round(minutes), "done": len(s["done"]), "total": s["total"]})
        if (task.trigger_json or {}).get("type") != "overseer":           # its own investigations are followed on their page
            m = OverseerMessage(thread="job-updates", role="overseer", text=message, initiated=False, refs={"open": f"#/executions?task={task.id}"})
            db.add(m)
            db.flush()
            add_execution_event(db, "notify", message, task_id=task.id, details={"title": "Job update", "message": message, "source": "jobs", "message_id": str(m.id)})
            n += 1
    db.commit()
    return n
