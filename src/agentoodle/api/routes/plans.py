from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db, released
from agentoodle.models import ApprovalRequest, Task
from agentoodle.planning.service import plan_submission_service
from agentoodle.schemas import PromptPlanCreate
from agentoodle.security import require_api_key
from agentoodle.workflow.engine import plan_summary

router = APIRouter(prefix="/api/v1/plans", tags=["prompt planning"], dependencies=[Depends(require_api_key)])


def _serialize_plan(task: Task, db: Session) -> dict:
    approvals = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id).order_by(ApprovalRequest.created_at.asc())))
    plan = task.plan_json or {}
    return {
        "id": str(task.id),
        "task_id": str(task.id),
        "status": task.status,
        "prompt": task.prompt,
        "summary": plan.get("summary", ""),
        "agents": [
            {"key": node.get("key"), "agent_id": node.get("agent_id"), "name": node.get("name"),
             "role": node.get("role"), "lifecycle_type": node.get("lifecycle_type"),
             "parent_key": node.get("parent_key"), "depends_on": node.get("depends_on", []),
             "requested_tools": node.get("requested_tools", [])}
            for node in plan.get("agents", [])
        ],
        "summary_stats": plan.get("summary_stats") or plan_summary(plan),
        "schedule": plan.get("schedule"),
        "unmet_requirements": plan.get("unmet_requirements", []),
        "run_now": plan.get("run_now", True),
        "approval_requests": [
            {"id": str(item.id), "agent_id": str(item.agent_id), "resource_name": item.resource_name,
             "description": item.description, "status": item.status, "request_type": item.request_type}
            for item in approvals
        ],
        "result": task.result,
        "error": task.error,
        "created_at": task.created_at,
    }


@router.post("", status_code=202)
async def create_plan(payload: PromptPlanCreate, request: Request, db: Session = Depends(get_db)):
    client = (request.headers.get("x-agentoodle-client") or "api").lower()[:20]
    trigger = {"type": "workflow", "by": request.headers.get("x-agentoodle-user") or "user", "client": client,
               "user_agent": (request.headers.get("user-agent") or "")[:120]}
    try:
        task = await released(plan_submission_service.submit(
            db, payload.prompt, timezone_name=payload.timezone,
            run_now=payload.run_now, retain_memory=payload.retain_memory, trigger=trigger,
        ), db)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=f"Could not create a valid plan: {exc}") from exc
    return _serialize_plan(task, db)


@router.post("/import", status_code=202)
async def import_workflow(payload: dict, request: Request, db: Session = Depends(get_db)):
    """Create a workflow from a JSON definition (summary, agents[key,name,role,system_prompt,parent_key,depends_on,
    requested_tools], final_output, schedule). Same validation, approvals and lineage as planner-made workflows."""
    definition = payload.get("definition") if isinstance(payload.get("definition"), dict) else payload
    prompt = str(payload.get("prompt") or definition.get("summary") or "Imported workflow")
    client = (request.headers.get("x-agentoodle-client") or "api").lower()[:20]
    trigger = {"type": "workflow", "by": request.headers.get("x-agentoodle-user") or "user", "client": client,
               "source": "definition", "agents": len(definition.get("agents") or [])}
    try:
        task = await plan_submission_service.submit(db, prompt, timezone_name=payload.get("timezone"),
                                                    run_now=payload.get("run_now"), retain_memory=bool(payload.get("retain_memory", True)),
                                                    trigger=trigger, definition=definition)
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=f"Invalid workflow definition: {exc}") from exc
    return _serialize_plan(task, db)


@router.get("")
def list_plans(limit: int = 50, db: Session = Depends(get_db)):
    tasks = list(db.scalars(select(Task).where(Task.plan_json.is_not(None)).order_by(Task.created_at.desc()).limit(min(max(limit, 1), 200))))
    return [_serialize_plan(task, db) for task in tasks]


@router.get("/{task_id}")
def get_plan(task_id: UUID, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task or not task.plan_json:
        raise HTTPException(status_code=404, detail="Prompt plan not found")
    return _serialize_plan(task, db)
