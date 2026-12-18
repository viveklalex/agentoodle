from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.approvals.manager import approval_manager
from agentoodle.db import get_db
from agentoodle.models import Agent, ApprovalRequest, Task
from agentoodle.schemas import ApprovalDecision
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/approvals", tags=["human approvals"], dependencies=[Depends(require_api_key)])


def _serialize(item: ApprovalRequest, db: Session) -> dict:
    agent = db.get(Agent, item.agent_id)
    task = db.get(Task, item.task_id) if item.task_id else None
    return {
        "id": str(item.id), "task_id": str(item.task_id) if item.task_id else None,
        "task_prompt": task.prompt[:300] if task else None,
        "task_status": task.status if task else None,
        "agent_id": str(item.agent_id), "agent_name": agent.name if agent else "Deleted agent",
        "parent_agent_id": str(agent.parent_agent_id) if agent and agent.parent_agent_id else None,
        "request_type": item.request_type, "resource_name": item.resource_name,
        "permission": item.permission, "description": item.description,
        "scope": item.scope_json or {}, "status": item.status,
        "requested_by": item.requested_by, "decided_by": item.decided_by,
        "decision_reason": item.decision_reason, "created_at": item.created_at,
        "decided_at": item.decided_at,
        "node_key": item.node_key, "payload": item.payload or None, "expires_at": item.expires_at,
        "on_timeout": item.on_timeout, "is_hitl": item.request_type in ("hitl_tool", "hitl_output", "hitl_final"),
    }


@router.get("")
def list_approvals(status: str = "pending", limit: int = 200, db: Session = Depends(get_db)):
    if status not in {"pending", "approved", "rejected", "modified", "timed_out", "all"}:
        raise HTTPException(status_code=400, detail="status must be pending, approved, rejected, modified, timed_out or all")
    from agentoodle.hitl.controller import expire_overdue

    if expire_overdue(db):
        db.commit()
    rows = approval_manager.list_pending(db, status, limit) if status != "all" else list(
        db.scalars(select(ApprovalRequest).order_by(ApprovalRequest.created_at.desc()).limit(min(max(limit, 1), 500)))
    )
    return [_serialize(item, db) for item in rows]


@router.post("/{request_id}/approve")
def approve(request_id: UUID, payload: ApprovalDecision = ApprovalDecision(), db: Session = Depends(get_db)):
    item = approval_manager.decide(db, request_id, True, actor=payload.actor, reason=payload.reason)
    return _serialize(item, db)


@router.post("/{request_id}/reject")
def reject(request_id: UUID, payload: ApprovalDecision = ApprovalDecision(), db: Session = Depends(get_db)):
    item = approval_manager.decide(db, request_id, False, actor=payload.actor, reason=payload.reason)
    return _serialize(item, db)


@router.post("/approve-all")
def approve_all(payload: ApprovalDecision = ApprovalDecision(), db: Session = Depends(get_db)):
    rows = approval_manager.list_pending(db, "pending", 500)
    decisions = []
    for row in rows:
        decisions.append(_serialize(approval_manager.decide(db, row.id, True, actor=payload.actor, reason=payload.reason), db))
    return {"approved": len(decisions), "items": decisions}


@router.delete("/{request_id}")
def delete_approval(request_id: UUID, db: Session = Depends(get_db)):
    item = db.get(ApprovalRequest, request_id)
    if not item:
        raise HTTPException(status_code=404, detail="Approval request not found")
    if item.status == "pending":
        item.status = "rejected"
        item.decision_reason = "Removed by user"
        item.decided_by = "dashboard-user"
        from datetime import datetime, timezone
        item.decided_at = datetime.now(timezone.utc)
    from agentoodle.services.audit import record_audit
    record_audit(db, "approval.dismissed", "approval_request", str(item.id), {"status": item.status})
    db.commit()
    return {"ok": True, "id": str(request_id), "status": "dismissed"}


@router.get("/grants")
def list_active_grants(limit: int = 300, db: Session = Depends(get_db)):
    from agentoodle.models import AgentPermission
    rows = list(db.scalars(select(AgentPermission).where(AgentPermission.status == "active")
                            .order_by(AgentPermission.created_at.desc()).limit(min(max(limit, 1), 500))))
    output = []
    for row in rows:
        agent = db.get(Agent, row.agent_id)
        output.append({"id": str(row.id), "agent_id": str(row.agent_id), "agent_name": agent.name if agent else "Deleted agent",
                       "resource_type": row.resource_type, "resource_name": row.resource_name,
                       "permission": row.permission, "scope": row.scope_json or {}, "granted_by": row.granted_by,
                       "expires_at": row.expires_at.isoformat() if row.expires_at else None})
    return output


@router.delete("/grants/{grant_id}")
def revoke_grant(grant_id: UUID, db: Session = Depends(get_db)):
    from agentoodle.models import AgentPermission
    from agentoodle.services.audit import record_audit
    grant = db.get(AgentPermission, grant_id)
    if not grant:
        raise HTTPException(status_code=404, detail="Permission grant not found")
    grant.status = "revoked"
    agent = db.get(Agent, grant.agent_id)
    if agent and grant.resource_type == "tool":
        still_active = db.scalar(select(AgentPermission.id).where(
            AgentPermission.agent_id == agent.id,
            AgentPermission.resource_type == "tool",
            AgentPermission.resource_name == grant.resource_name,
            AgentPermission.status == "active",
            AgentPermission.id != grant.id,
        ))
        if not still_active:
            agent.allowed_tools = [name for name in (agent.allowed_tools or []) if name != grant.resource_name]
    record_audit(db, "permission.revoked", "agent_permission", str(grant.id),
                 {"agent_id": str(grant.agent_id), "resource": grant.resource_name})
    db.commit()
    return {"ok": True, "id": str(grant.id), "status": "revoked"}
