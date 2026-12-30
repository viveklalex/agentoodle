"""Saved workflows: create (designed agents or let-agents-decide), edit, run, schedule, duplicate, save-from-job."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.models import Task, WorkflowTemplate
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.workflow import templates

router = APIRouter(prefix="/api/v1/workflows", tags=["workflows"], dependencies=[Depends(require_api_key)])


@router.get("/compiled")
def list_compiled_workflows():
    """List self-compiled deterministic workflow graphs learned from verified runs."""
    from agentoodle.core import workflow_graph

    items = workflow_graph.list_graphs()
    return {"ok": True, "count": len(items), "graphs": items}


@router.get("/compiled/{graph_id}")
def get_compiled_workflow(graph_id: str):
    from agentoodle.core import workflow_graph

    g = workflow_graph.get_graph(graph_id)
    if not g:
        raise HTTPException(404, "Compiled workflow graph not found")
    return {"ok": True, "graph": g}


@router.delete("/compiled/{graph_id}")
def delete_compiled_workflow(graph_id: str):
    from agentoodle.core import workflow_graph

    if not workflow_graph.delete_graph(graph_id):
        raise HTTPException(404, "Compiled workflow graph not found")
    return {"ok": True, "deleted": graph_id}


@router.get("/experience")
def list_experience_graph(limit: int = 30):
    """Inspect the self-healing Right + Wrong Path Experience Graph across all task types."""
    from agentoodle.core import experience_graph

    items = experience_graph.list_states(limit=max(1, min(limit, 100)))
    return {"ok": True, "count": len(items), "states": items}


class WorkflowIn(BaseModel):
    name: str = Field(min_length=2, max_length=140)
    description: str = ""
    mode: str = "designed"
    objective: str = ""
    definition: dict[str, Any] = Field(default_factory=dict)
    layout: dict[str, Any] = Field(default_factory=dict)
    timezone: str = "UTC"
    auto_approve_known_tools: bool = True


class ScheduleIn(BaseModel):
    enabled: bool = True
    cron_expression: str | None = None
    timezone: str | None = None


def _get(db: Session, wid: UUID) -> WorkflowTemplate:
    wf = db.get(WorkflowTemplate, wid)
    if not wf or wf.status == "deleted":
        raise HTTPException(404, "Workflow not found")
    return wf


def _validate(db: Session, payload: WorkflowIn, current: WorkflowTemplate | None = None) -> None:
    if payload.mode not in {"designed", "auto"}:
        raise HTTPException(400, "mode must be 'designed' or 'auto'")
    clash = db.scalar(select(WorkflowTemplate).where(WorkflowTemplate.name == payload.name.strip(), WorkflowTemplate.status != "deleted"))
    if clash and (current is None or clash.id != current.id):
        raise HTTPException(409, f"A workflow named “{payload.name}” already exists")
    if payload.mode == "designed":
        templates.check_definition(payload.definition)
    elif not payload.objective.strip():
        raise HTTPException(400, "Describe the objective; the planner designs the agents at run time")


@router.get("")
def list_workflows(db: Session = Depends(get_db)):
    rows = db.scalars(select(WorkflowTemplate).where(WorkflowTemplate.status != "deleted").order_by(WorkflowTemplate.updated_at.desc()))
    return [templates.summary(db, wf) for wf in rows]


@router.post("", status_code=201)
def create_workflow(payload: WorkflowIn, db: Session = Depends(get_db)):
    _validate(db, payload)
    wf = WorkflowTemplate(name=payload.name.strip(), description=payload.description, mode=payload.mode,
                          objective=payload.objective, definition=payload.definition, layout=payload.layout,
                          timezone=payload.timezone, auto_approve_known_tools=payload.auto_approve_known_tools)
    db.add(wf)
    db.flush()
    record_audit(db, "workflow.created", "workflow", str(wf.id), {"name": wf.name, "mode": wf.mode})
    db.commit()
    return templates.summary(db, wf)


@router.get("/{wid}")
def get_workflow(wid: UUID, db: Session = Depends(get_db)):
    wf = _get(db, wid)
    out = templates.summary(db, wf)
    runs = db.execute(select(Task, Task.result["execution"]["outcome"].as_string()).where(Task.trigger_json["workflow_id"].as_string() == str(wf.id)).order_by(Task.created_at.desc()).limit(30))
    out["runs"] = [{"id": str(t.id), "status": t.status, "created_at": t.created_at, "finished_at": t.finished_at,
                    "trigger": (t.trigger_json or {}).get("type"),
                    "outcome": outcome}
                   for t, outcome in runs]
    return out


@router.put("/{wid}")
def update_workflow(wid: UUID, payload: WorkflowIn, db: Session = Depends(get_db)):
    wf = _get(db, wid)
    _validate(db, payload, wf)
    for field in ("description", "mode", "objective", "definition", "layout", "timezone", "auto_approve_known_tools"):
        setattr(wf, field, getattr(payload, field))
    wf.name = payload.name.strip()
    record_audit(db, "workflow.updated", "workflow", str(wf.id), {"name": wf.name})
    db.commit()
    return templates.summary(db, wf)


@router.delete("/{wid}")
def delete_workflow(wid: UUID, db: Session = Depends(get_db)):
    wf = _get(db, wid)
    templates.set_schedule(db, wf, None, None, False)
    wf.status = "deleted"
    wf.name = f"{wf.name} (deleted {str(wf.id)[:8]})"[:140]
    record_audit(db, "workflow.deleted", "workflow", str(wf.id))
    db.commit()
    return {"ok": True}


@router.post("/{wid}/run", status_code=202)
def run_workflow(wid: UUID, db: Session = Depends(get_db)):
    wf = _get(db, wid)
    task = templates.run(db, wf, actor="user", trigger_type="workflow")
    return {"task_id": str(task.id), "status": task.status}


@router.post("/{wid}/schedule")
def schedule_workflow(wid: UUID, payload: ScheduleIn, db: Session = Depends(get_db)):
    wf = _get(db, wid)
    spec = templates.set_schedule(db, wf, payload.cron_expression, payload.timezone, payload.enabled)
    if not spec:
        return {"ok": True, "enabled": False}
    made = templates.run(db, wf, actor="user", trigger_type="workflow", schedule=spec)
    return {"ok": True, "enabled": True, "schedule_id": str(made.id), "next_run_at": made.next_run_at, "cron_expression": spec["cron_expression"]}


@router.post("/{wid}/duplicate", status_code=201)
def duplicate_workflow(wid: UUID, db: Session = Depends(get_db)):
    wf = _get(db, wid)
    name, n = f"{wf.name} copy", 2
    while db.scalar(select(WorkflowTemplate.id).where(WorkflowTemplate.name == name)):
        name, n = f"{wf.name} copy {n}", n + 1
    copy = WorkflowTemplate(name=name[:140], description=wf.description, mode=wf.mode, objective=wf.objective,
                            definition=wf.definition, layout=wf.layout, timezone=wf.timezone,
                            auto_approve_known_tools=wf.auto_approve_known_tools)
    db.add(copy)
    db.commit()
    return templates.summary(db, copy)


@router.post("/from-task/{task_id}", status_code=201)
def save_job_as_workflow(task_id: UUID, name: str | None = None, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task or not (task.plan_json or {}).get("agents"):
        raise HTTPException(404, "That job has no agent plan to save")
    definition = templates.from_task(task)
    base = (name or definition["summary"] or "Saved workflow")[:120]
    final, n = base, 2
    while db.scalar(select(WorkflowTemplate.id).where(WorkflowTemplate.name == final)):
        final, n = f"{base} ({n})", n + 1
    wf = WorkflowTemplate(name=final, description=task.prompt[:2000], mode="designed", objective=task.prompt,
                          definition=definition, timezone=(task.plan_json or {}).get("timezone") or "UTC")
    db.add(wf)
    db.flush()
    record_audit(db, "workflow.saved_from_job", "workflow", str(wf.id), {"task_id": str(task.id)})
    db.commit()
    return templates.summary(db, wf)
