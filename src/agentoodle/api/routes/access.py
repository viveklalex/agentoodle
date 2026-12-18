"""One place for permissions and approvals: grants (with delegation chains), folder rules, pending approvals,
the checks every call passes, live activity, and stop/revoke."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agentoodle import fsguard
from agentoodle.access import service as access
from agentoodle.db import get_db
from agentoodle.models import Agent, AgentPermission
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/access", tags=["access"], dependencies=[Depends(require_api_key)])


class GrantIn(BaseModel):
    agent_id: UUID
    resource_type: str = Field(pattern="^(tool|integration|memory)$")
    resource_name: str
    permission: str = "execute"
    hours: float | None = None
    from_agent_id: UUID | None = None      # delegate from this agent (must hold it) instead of granting as owner


class RevokeIn(BaseModel):
    reason: str = ""


class FolderRuleIn(BaseModel):
    path: str
    mode: str = Field(default="allow", pattern="^(allow|deny)$")
    ops: list[str] = Field(default_factory=lambda: ["read"])
    agent_id: UUID | None = None
    note: str = ""
    hours: float | None = None


@router.get("")
def overview(db: Session = Depends(get_db)):
    return access.overview(db)


@router.get("/activity")
def activity(limit: int = 100, db: Session = Depends(get_db)):
    return access.live_activity(db, min(max(limit, 1), 500))


@router.get("/grants/{grant_id}/chain")
def grant_chain(grant_id: UUID, db: Session = Depends(get_db)):
    g = db.get(AgentPermission, grant_id)
    if g is None:
        raise HTTPException(404, "grant not found")
    return access.chain(db, g)


@router.post("/grants")
def create_grant(body: GrantIn, db: Session = Depends(get_db)):
    agent = db.get(Agent, body.agent_id)
    if agent is None:
        raise HTTPException(404, "agent not found")
    expires = datetime.now(timezone.utc) + timedelta(hours=body.hours) if body.hours else None
    try:
        if body.from_agent_id:
            parent = db.get(Agent, body.from_agent_id)
            if parent is None:
                raise HTTPException(404, "parent agent not found")
            g = access.delegate(db, parent, agent, body.resource_type, body.resource_name, body.permission, by="owner")
        else:
            g = access.grant(db, agent, body.resource_type, body.resource_name, body.permission, by="owner", expires_at=expires)
    except access.DelegationRefused as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    return {"id": str(g.id), "chain": access.chain(db, g)}


@router.post("/grants/{grant_id}/revoke")
def revoke_grant(grant_id: UUID, body: RevokeIn = RevokeIn(), db: Session = Depends(get_db)):
    revoked = access.revoke(db, grant_id, "owner", body.reason)
    db.commit()
    return {"revoked": [str(g.id) for g in revoked]}


@router.post("/agents/{agent_id}/revoke")
def revoke_agent(agent_id: UUID, body: RevokeIn = RevokeIn(), db: Session = Depends(get_db)):
    n = access.revoke_agent(db, agent_id, "owner", body.reason)
    db.commit()
    return {"revoked": n}


@router.post("/agents/{agent_id}/stop")
def stop_agent(agent_id: UUID, body: RevokeIn = RevokeIn(), db: Session = Depends(get_db)):
    try:
        out = access.stop_agent(db, agent_id, "owner", body.reason)
    except access.DelegationRefused as exc:
        raise HTTPException(409, str(exc)) from exc
    db.commit()
    return out


@router.post("/agents/{agent_id}/resume")
def resume_agent(agent_id: UUID, db: Session = Depends(get_db)):
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(404, "agent not found")
    agent.status = "active"          # grants are not restored: give them again explicitly
    db.commit()
    return {"status": agent.status}


@router.get("/folders")
def folders(db: Session = Depends(get_db)):
    return fsguard.status(db)


@router.post("/folders")
def add_folder_rule(body: FolderRuleIn, db: Session = Depends(get_db)):
    if not body.ops:
        raise HTTPException(400, "choose at least one operation")
    g = fsguard.add_grant(db, body.path, body.ops, body.note, body.hours, "owner", body.mode, body.agent_id)
    return {"id": str(g.id), "path": g.path, "mode": g.mode, "ops": g.ops}


@router.delete("/folders/{rule_id}")
def remove_folder_rule(rule_id: UUID, db: Session = Depends(get_db)):
    g = db.get(fsguard.FsGrant, rule_id)
    if g is None:
        raise HTTPException(404, "rule not found")
    g.revoked = True
    db.commit()
    return {"removed": str(rule_id)}
