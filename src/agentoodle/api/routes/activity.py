from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.models import AuditLog, ExecutionEvent
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/activity", tags=["activity and audit"], dependencies=[Depends(require_api_key)])


@router.get("")
def activity(task_id: UUID | None = None, agent_id: UUID | None = None, limit: int = 200, db: Session = Depends(get_db)):
    maximum = min(max(limit, 1), 500)
    stmt = select(ExecutionEvent).order_by(ExecutionEvent.created_at.desc())
    if task_id:
        stmt = stmt.where(ExecutionEvent.task_id == task_id)
    if agent_id:
        stmt = stmt.where(ExecutionEvent.agent_id == agent_id)
    events = list(db.scalars(stmt.limit(maximum)))
    return [{"id": str(item.id), "task_id": str(item.task_id) if item.task_id else None,
             "agent_id": str(item.agent_id) if item.agent_id else None,
             "event_type": item.event_type, "level": item.level, "message": item.message,
             "details": item.details or {}, "created_at": item.created_at} for item in events]


@router.get("/audit")
def audit(limit: int = 200, db: Session = Depends(get_db)):
    rows = db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(min(max(limit, 1), 500)))
    return [{"id": str(item.id), "actor_type": item.actor_type, "actor_id": item.actor_id,
             "action": item.action, "resource_type": item.resource_type, "resource_id": item.resource_id,
             "details": item.details or {}, "created_at": item.created_at} for item in rows]
