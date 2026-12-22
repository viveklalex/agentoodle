"""Saved workflows: design once (hand-built agents or an objective the planner expands), run, schedule and reuse.

Each run is an ordinary planned job (same approvals, execution manager, lineage). Tools a person approved for an
agent of this workflow on an earlier run are re-approved automatically (attributed to the workflow, audited) unless
the workflow turns that off — so a reused workflow does not ask the same questions again.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from agentoodle.models import Agent, AgentSchedule, ApprovalRequest, Task, WorkflowTemplate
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


def check_definition(definition: dict[str, Any], tz: str) -> dict[str, Any]:
    from agentoodle.planning.prompt_planner import definition_to_plan

    if not definition or not definition.get("agents"):
        raise HTTPException(400, "A designed workflow needs at least one agent")
    try:
        return definition_to_plan(definition, tz, True)
    except ValueError as exc:
        raise HTTPException(400, f"Workflow definition is invalid: {exc}") from None
    except Exception as exc:  # pydantic ValidationError and friends
        raise HTTPException(400, f"Workflow definition is invalid: {str(exc)[:600]}") from None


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


def _agent_key(agent: Agent | None) -> str | None:
    return (agent.metadata_json or {}).get("agent_key") if agent else None


def auto_approve_known(db: Session, wf: WorkflowTemplate, task: Task) -> int:
    """Re-approve tools a person already approved for the same agent of this workflow."""
    from agentoodle.approvals.manager import approval_manager

    if not wf.auto_approve_known_tools or not wf.approved_tools:
        return 0
    count = 0
    pending = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id,
                                                            ApprovalRequest.status == "pending",
                                                            ApprovalRequest.request_type == "tool_access")))
    for request in pending:
        key = _agent_key(db.get(Agent, request.agent_id))
        if key and request.resource_name in set((wf.approved_tools or {}).get(key, [])):
            approval_manager.decide(db, request.id, True, actor=f"workflow:{wf.name}"[:120],
                                    reason="Approved by a person on an earlier run of this saved workflow")
            count += 1
    return count


def remember_approval(db: Session, request: ApprovalRequest) -> None:
    """Called when a person approves tool access: remember it on the saved workflow the job came from."""
    task = db.get(Task, request.task_id) if request.task_id else None
    wid = ((task.trigger_json or {}) if task else {}).get("workflow_id")
    if not wid or str(request.decided_by or "").startswith("workflow:"):
        return
    try:
        import uuid
        wf = db.get(WorkflowTemplate, uuid.UUID(str(wid)))
    except ValueError:
        return
    key = _agent_key(db.get(Agent, request.agent_id))
    if not wf or not key:
        return
    tools = dict(wf.approved_tools or {})
    tools[key] = sorted(set(tools.get(key, [])) | {request.resource_name})
    wf.approved_tools = tools
    flag_modified(wf, "approved_tools")


async def run(db: Session, wf: WorkflowTemplate, actor: str = "user", trigger_type: str = "workflow",
              schedule: dict[str, Any] | None = None) -> Task:
    from agentoodle.planning.service import plan_submission_service

    trigger = {"type": trigger_type, "by": actor, "workflow_id": str(wf.id), "workflow_name": wf.name,
               "client": "saved-workflow"}
    prompt = (wf.objective or wf.description or wf.name).strip()
    if wf.mode == "designed":
        definition = dict(wf.definition or {})
        definition["summary"] = definition.get("summary") or wf.name
        if schedule:
            definition["schedule"] = schedule
        task = await plan_submission_service.submit(db, prompt or wf.name, timezone_name=wf.timezone,
                                                    run_now=not schedule, trigger=trigger, definition=definition)
    else:
        if not prompt:
            raise HTTPException(400, "This workflow has no objective for the planner")
        task = await plan_submission_service.submit(db, prompt, timezone_name=wf.timezone, run_now=not schedule,
                                                    trigger=trigger, schedule_override=schedule)
    wf = db.get(WorkflowTemplate, wf.id)
    approved = auto_approve_known(db, wf, task)
    wf.run_count += 1
    wf.last_run_at = datetime.now(timezone.utc)
    wf.last_task_id = task.id
    if schedule:
        wf.schedule_id = task.schedule_id
    add_execution_event(db, "workflow.template.run", f"Started from saved workflow “{wf.name}”", task_id=task.id,
                        details={"workflow_id": str(wf.id), "mode": wf.mode, "auto_approved": approved, "scheduled": bool(schedule)})
    record_audit(db, "workflow.run", "workflow", str(wf.id), {"task_id": str(task.id), "auto_approved": approved,
                                                             "scheduled": bool(schedule), "by": actor})
    db.commit()
    db.refresh(task)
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


_RUN_WORDS = re.compile(r"\b(run|start|execute|launch|trigger|re-?run|reuse|use)\b", re.I)


def match_saved(db: Session, prompt: str) -> WorkflowTemplate | None:
    """Fallback only (model unavailable): the request names a saved workflow and uses a run word."""
    text = " ".join(prompt.lower().split())
    if not _RUN_WORDS.search(text):
        return None
    best = None
    for wf in db.scalars(select(WorkflowTemplate).where(WorkflowTemplate.status == "active")):
        name = " ".join(wf.name.lower().split())
        if len(name) >= 4 and name in text and (best is None or len(name) > len(best.name)):
            best = wf
    return best


async def choose_saved(db: Session, prompt: str) -> WorkflowTemplate | None:
    """The model decides whether the request asks to run one of the saved workflows (by meaning, so "do my morning
    digest again" finds "Daily news digest"). No saved workflows → no model call. match_saved() is the fallback."""
    import json as _json

    saved = list(db.scalars(select(WorkflowTemplate).where(WorkflowTemplate.status == "active")))
    if not saved:
        return None
    names = [wf.name for wf in saved][:60]
    menu = "\n".join(f"- {wf.name}: {(wf.description or '')[:160]}" for wf in saved[:60])
    schema = {"type": "object", "properties": {"workflow": {"type": "string", "enum": [*names, "none"]},
                                               "reason": {"type": "string"}}, "required": ["workflow", "reason"]}
    try:
        from agentoodle.llm.decider import configured_decision_model
        from agentoodle.llm.ollama import OllamaClient

        r = await OllamaClient().chat(
            [{"role": "system", "content": "The person has these saved workflows:\n" + menu + "\nDoes their message ask to "
                                           "RUN one of them now (by name or by clearly describing it)? A new or different "
                                           "request, a question about a workflow, or editing one is \"none\". Reply JSON "
                                           "{\"workflow\": \"<exact name>\"|\"none\", \"reason\": \"...\"}."},
             {"role": "user", "content": prompt[:2000]}],
            model=configured_decision_model(db), temperature=0.0, response_format=schema, max_tokens=120)
        pick = _json.loads(r.get("content") or "{}").get("workflow")
    except Exception:  # noqa: BLE001 — model unavailable: the name-and-run-word rule
        return match_saved(db, prompt)
    return next((wf for wf in saved if wf.name == pick), None)


def from_task(task: Task) -> dict[str, Any]:
    """Turn a finished job's plan into a reusable definition."""
    keep = ("key", "name", "role", "description", "system_prompt", "lifecycle_type", "parent_key", "depends_on",
            "requested_tools", "memory_policy", "dependency_mode", "optional_dependencies", "required_outputs",
            "condition", "max_attempts", "timeout_seconds", "fallback_model", "critical")
    plan = task.plan_json or {}
    return {"summary": plan.get("summary") or task.prompt[:160],
            "agents": [{k: v for k, v in node.items() if k in keep and v not in (None, [], {})} for node in plan.get("agents") or []]}
