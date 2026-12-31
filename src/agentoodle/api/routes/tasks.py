from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, undefer

from agentoodle.db import get_db
from agentoodle.hitl.controller import withdraw_questions
from agentoodle.core import MODE
from agentoodle.models import Agent, Task
from agentoodle.schemas import TaskCreate, TaskRead
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"], dependencies=[Depends(require_api_key)])


def _default_agent_ids(db: Session) -> list[str]:
    main = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active"))
    return [str(main.id)] if main else []


@router.post("", response_model=TaskRead, status_code=202)
def create_task(payload: TaskCreate, db: Session = Depends(get_db)):
    ids = [str(value) for value in payload.agent_ids] if payload.agent_ids else _default_agent_ids(db)
    if not ids:
        raise HTTPException(status_code=400, detail="No active agents are registered")
    found = set(db.scalars(select(Agent.id).where(Agent.id.in_([UUID(value) for value in ids]), Agent.status == "active")))
    missing = [value for value in ids if UUID(value) not in found]
    if missing:
        raise HTTPException(status_code=400, detail=f"Unknown or inactive agent IDs: {missing}")
    task = Task(
        prompt=payload.prompt,
        execution_mode=MODE,
        agent_ids=ids,
        retain_memory=payload.retain_memory,
        max_attempts=payload.max_attempts,
        status="queued",
        trigger_json={"type": "api", "by": "api_client"},
    )
    db.add(task)
    db.flush()
    record_audit(db, "task.queued", "task", str(task.id), {"agent_ids": ids, "mode": task.execution_mode})
    add_execution_event(db, "task.queued", "Request received and queued", task_id=task.id, details={"mode": task.execution_mode, "agent_ids": ids})
    db.commit()
    db.refresh(task)
    return task


@router.get("", response_model=list[TaskRead])
def list_tasks(limit: int = 50, db: Session = Depends(get_db)):
    return list(db.scalars(select(Task).order_by(Task.created_at.desc()).limit(min(max(limit, 1), 200)).options(undefer(Task.result))))


@router.get("/{task_id}", response_model=TaskRead)
def get_task(task_id: UUID, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


class Told(BaseModel):
    text: str = Field(min_length=1)


@router.post("/{task_id}/tell")
def tell_task(task_id: UUID, payload: Told, db: Session = Depends(get_db)):
    """Say something to a job while it runs: a wish, a correction, something it does not know."""
    from agentoodle import activities

    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status not in {"queued", "running", "awaiting_approval", "scheduled", "blocked"}:
        raise HTTPException(status_code=409, detail="This job is over already. Ask in the chat instead.")
    activities.tell(db, task.id, payload.text.strip())
    record_audit(db, "task.told", "task", str(task.id))
    db.commit()
    return {"ok": True}


@router.post("/{task_id}/pause", response_model=TaskRead)
def pause_task(task_id: UUID, db: Session = Depends(get_db)):
    """Hold a job where it is; /resume lets it go on from there."""
    return _held(db, task_id, "pause")


@router.post("/{task_id}/resume", response_model=TaskRead)
def resume_task(task_id: UUID, db: Session = Depends(get_db)):
    return _held(db, task_id, "resume")


def _held(db: Session, task_id: UUID, what: str) -> Task:
    from agentoodle.jobs import service as jobs

    task = db.get(Task, task_id, with_for_update=True)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if not getattr(jobs, what)(db, task):
        raise HTTPException(status_code=409, detail=f"This job is {task.status}; it cannot be {what}d now")
    record_audit(db, f"task.{what}d", "task", str(task.id))
    db.commit()
    db.refresh(task)
    return task


@router.post("/{task_id}/stop", response_model=TaskRead)
@router.post("/{task_id}/cancel", response_model=TaskRead, include_in_schema=False)
def stop_task(task_id: UUID, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status == "running":
        # Cooperative stop: the active model/tool call is allowed to return, then
        # the agent stops before issuing another agent/tool operation.
        task.status, task.error = "cancel_requested", None                      # what an earlier try failed for is not why it stops
        record_audit(db, "task.stop_requested", "task", str(task.id))
        add_execution_event(db, "task.stop_requested", "Stop requested; waiting for the active step to finish", task_id=task.id, level="warning")
        withdraw_questions(db, task.id, "the job was stopped before this was decided.")
    elif task.status in {"queued", "awaiting_approval", "scheduled", "blocked", "needs_configuration", "cancel_requested"}:
        task.status = "cancelled"
        task.finished_at = datetime.now(timezone.utc)
        record_audit(db, "task.cancelled", "task", str(task.id))
        add_execution_event(db, "task.cancelled", "Workflow stopped before execution", task_id=task.id, level="warning")
        withdraw_questions(db, task.id, "the job was stopped before this was decided.")
    else:
        raise HTTPException(status_code=409, detail=f"Task cannot be stopped while status is '{task.status}'")
    db.commit()
    db.refresh(task)
    return task


@router.delete("/{task_id}")
def delete_task(task_id: UUID, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status in {"running", "cancel_requested"}:
        raise HTTPException(status_code=409, detail="Stop the running task and wait for it to finish before deleting it")
    record_audit(db, "task.deleted", "task", str(task.id), {"prompt": task.prompt[:300], "status": task.status})
    db.delete(task)
    db.commit()
    return {"ok": True, "id": str(task_id), "status": "deleted"}


@router.post("/{task_id}/retry", response_model=TaskRead, status_code=202)
def retry_task(task_id: UUID, resume: bool = True, db: Session = Depends(get_db)):
    """Re-run a failed or stopped job. resume=true (default) keeps agents that already succeeded
    (Checkpoint & Recovery); resume=false starts every agent from scratch."""
    from sqlalchemy import delete

    from agentoodle.models import ExecutionCheckpoint

    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status not in {"failed", "cancelled", "blocked"}:
        raise HTTPException(status_code=409, detail="Only failed or cancelled tasks can be retried")
    if not resume:
        db.execute(delete(ExecutionCheckpoint).where(ExecutionCheckpoint.task_id == task.id))
    task.status = "queued"
    task.error = None
    task.result = None
    task.attempts = 0
    task.available_at = datetime.now(timezone.utc)
    task.finished_at = None
    task.locked_by = None
    task.locked_at = None
    record_audit(db, "task.retried", "task", str(task.id), {"resume": resume})
    db.commit()
    db.refresh(task)
    return task


@router.post("/{task_id}/run", response_model=TaskRead, status_code=202)
def run_task_now(task_id: UUID, db: Session = Depends(get_db)):
    """Start an approved job immediately (for example a scheduled job's ad-hoc run)."""
    from agentoodle.models import ApprovalRequest

    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status != "scheduled":
        raise HTTPException(status_code=409, detail=f"Only scheduled jobs can be started now (status is {task.status})")
    pending = db.scalar(select(ApprovalRequest.id).where(ApprovalRequest.task_id == task.id,
                                                         ApprovalRequest.status == "pending").limit(1))
    if pending:
        raise HTTPException(status_code=409, detail="Approve or reject the pending permissions first")
    task.status = "queued"
    task.available_at = datetime.now(timezone.utc)
    record_audit(db, "task.run_now", "task", str(task.id))
    db.commit()
    db.refresh(task)
    return task
