"""Saved workflows: design once (hand-built agents or an objective the planner expands), run, schedule and reuse.

Each run is an ordinary planned job (same approvals, execution manager, lineage). Tools a person approved for an
agent of this workflow on an earlier run are re-approved automatically (attributed to the workflow, audited) unless
the workflow turns that off — so a reused workflow does not ask the same questions again.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import AgentSchedule, Task, WorkflowTemplate
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


def validate_cron(expr: str, tz: str) -> str:
    from agentoodle.scheduling.cron import trigger as cron_trigger

    expr = " ".join((expr or "").split())
    try:
        cron_trigger(expr, timezone=ZoneInfo(tz))
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(400, f"Invalid schedule '{expr}' ({tz}): {exc}") from None
    return expr


def check_definition(definition: dict[str, Any]) -> dict[str, Any]:
    from agentoodle.core import begin

    try:
        return begin.check(definition)
    except ValueError as exc:
        raise HTTPException(400, f"Workflow definition is invalid: {exc}") from None


def summary(db: Session, wf: WorkflowTemplate) -> dict[str, Any]:
    last = db.get(Task, wf.last_task_id) if wf.last_task_id else None
    schedule = db.get(AgentSchedule, wf.schedule_id) if wf.schedule_id else None
    agents = (wf.definition or {}).get("agents") or []
    return {
        "id": str(wf.id), "name": wf.name, "description": wf.description, "mode": wf.mode, "objective": wf.objective,
        "definition": wf.definition, "layout": wf.layout, "timezone": wf.timezone,
        "agent_count": len(agents), "tools": sorted({t for a in agents for t in a.get("requested_tools") or []}),
        "cron_expression": wf.cron_expression, "schedule_enabled": bool(schedule and schedule.enabled and wf.schedule_enabled),
        "next_run_at": schedule.next_run_at if schedule and schedule.enabled else None,
        "auto_approve_known_tools": wf.auto_approve_known_tools,
        "approved_tools": wf.approved_tools or {}, "run_count": wf.run_count, "last_run_at": wf.last_run_at,
        "last_task": {"id": str(last.id), "status": last.status} if last else None,
        "created_by": wf.created_by, "created_at": wf.created_at, "updated_at": wf.updated_at, "status": wf.status,
    }


def run(db: Session, wf: WorkflowTemplate, actor: str = "user", trigger_type: str = "workflow", schedule: dict[str, Any] | None = None) -> Task | AgentSchedule:
    """Carry it out now, or, with `schedule`, plan it for its times."""
    from agentoodle.core import MODE, begin
    from agentoodle.scheduling.natural_language import natural_language_scheduler

    prompt = (wf.objective or wf.description or wf.name).strip()
    drawn = check_definition({**(wf.definition or {}), "summary": (wf.definition or {}).get("summary") or wf.name}) if wf.mode == "designed" else None
    if schedule:
        made = AgentSchedule(name=wf.name[:140], cron_expression=schedule["cron_expression"], timezone=schedule["timezone"], prompt=prompt, agent_ids=[], execution_mode=MODE, retain_memory=True,
                             enabled=True, next_run_at=natural_language_scheduler.next_run(schedule["cron_expression"], schedule["timezone"], None), plan_json=drawn)
        db.add(made)
        db.flush()
        wf.schedule_id = made.id
        record_audit(db, "schedule.created", "schedule", str(made.id), {"workflow": wf.name, "by": actor})
        db.commit()
        return made
    task = begin.job(db, prompt, timezone=wf.timezone, laid_out=drawn, trigger={"type": trigger_type, "by": actor, "workflow_id": str(wf.id), "workflow_name": wf.name, "client": "saved-workflow"})
    wf.run_count += 1
    wf.last_run_at = datetime.now(timezone.utc)
    wf.last_task_id = task.id
    add_execution_event(db, "workflow.template.run", f"Started from saved workflow “{wf.name}”", task_id=task.id, details={"workflow_id": str(wf.id), "mode": wf.mode})
    record_audit(db, "workflow.run", "workflow", str(wf.id), {"task_id": str(task.id), "by": actor})
    db.commit()
    return task


def set_schedule(db: Session, wf: WorkflowTemplate, cron: str | None, tz: str | None, enabled: bool) -> dict[str, Any] | None:
    """Turn the saved workflow's recurring schedule on/off. Returns the schedule spec to start, or None."""
    if wf.schedule_id:
        old = db.get(AgentSchedule, wf.schedule_id)
        if old and old.enabled:
            old.enabled = False
            record_audit(db, "schedule.disabled", "schedule", str(old.id), {"workflow": wf.name})
    wf.schedule_enabled = enabled
    if tz:
        wf.timezone = tz
    if not enabled:
        db.commit()
        return None
    wf.cron_expression = validate_cron(cron or wf.cron_expression or "", wf.timezone)
    db.commit()
    return {"cron_expression": wf.cron_expression, "timezone": wf.timezone, "description": f"cron {wf.cron_expression}"}


def saved(db: Session) -> list[WorkflowTemplate]:
    return list(db.scalars(select(WorkflowTemplate).where(WorkflowTemplate.status == "active").order_by(WorkflowTemplate.name)))


def from_task(task: Task) -> dict[str, Any]:
    """Turn a finished job's plan into a reusable definition."""
    keep = ("key", "name", "role", "description", "system_prompt", "lifecycle_type", "parent_key", "depends_on",
            "requested_tools", "memory_policy", "dependency_mode", "optional_dependencies", "required_outputs",
            "condition", "max_attempts", "timeout_seconds", "fallback_model", "critical")
    plan = task.plan_json or {}
    return {"summary": plan.get("summary") or task.prompt[:160],
            "agents": [{k: v for k, v in node.items() if k in keep and v not in (None, [], {})} for node in plan.get("agents") or []]}
