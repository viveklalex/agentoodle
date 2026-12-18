from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.config import get_settings
from agentoodle.models import Agent, AgentDelegation
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


class SubagentManager:
    """Enforces parent-child ownership, bounded depth, and capability-scoped delegation."""

    def validate_plan(self, nodes: list[dict[str, Any]]) -> None:
        by_key = {item["key"]: item for item in nodes}
        max_depth = get_settings().max_agent_delegation_depth
        for item in nodes:
            # Planned root agents are direct children of the permanent orchestrator.
            depth = 1
            parent_key = item.get("parent_key")
            seen = {item["key"]}
            while parent_key:
                if parent_key in seen:
                    raise ValueError("Subagent plan contains a parent cycle")
                seen.add(parent_key)
                depth += 1
                parent = by_key.get(parent_key)
                if not parent:
                    raise ValueError(f"Unknown parent agent key: {parent_key}")
                parent_key = parent.get("parent_key")
            if depth > max_depth:
                raise ValueError(f"Subagent nesting exceeds configured depth {max_depth}")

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
