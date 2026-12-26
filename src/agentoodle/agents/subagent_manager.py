from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentDelegation
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


class SubagentManager:
    """Who works for whom, and what a helper was allowed by the one that started it."""

    def children(self, db: Session, parent_agent_id: UUID) -> list[dict[str, Any]]:
        rows = db.scalars(select(Agent).where(Agent.parent_agent_id == parent_agent_id).order_by(Agent.created_at.asc()))
        return [{"id": str(a.id), "name": a.name, "role": a.role, "lifecycle_type": a.lifecycle_type,
                 "status": a.status, "allowed_tools": a.allowed_tools or []} for a in rows]

    def revoke_delegations(self, db: Session, parent_agent_id: UUID, reason: str = "parent_revoked") -> int:
        rows = list(db.scalars(select(AgentDelegation).where(AgentDelegation.parent_agent_id == parent_agent_id,
                                                              AgentDelegation.status == "active")))
        for row in rows:
            row.status = "revoked"
            add_execution_event(db, "delegation.revoked", reason, task_id=row.task_id, agent_id=row.parent_agent_id,
                                details={"child_agent_id": str(row.child_agent_id)})
        record_audit(db, "agent.delegations.revoked", "agent", str(parent_agent_id), {"count": len(rows), "reason": reason})
        db.flush()
        return len(rows)


subagent_manager = SubagentManager()
