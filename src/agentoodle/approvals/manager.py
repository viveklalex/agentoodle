from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentDelegation, AgentPermission, AgentSchedule, ApprovalRequest, Task
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


_NON_PLAN_TYPES = ("tool_creation", "hitl_tool", "hitl_output", "hitl_final")


class ApprovalManager:
    """Resolves explicit human approvals and only queues tasks after all required decisions."""

    def decide(self, db: Session, request_id: UUID, approve: bool, actor: str = "local-user", reason: str | None = None) -> ApprovalRequest:
        request = db.get(ApprovalRequest, request_id)
        if not request:
            raise HTTPException(status_code=404, detail="Approval request not found")
        if request.status != "pending":
            raise HTTPException(status_code=409, detail=f"Approval request is already {request.status}")
        agent = db.get(Agent, request.agent_id)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent no longer exists")
        if request.request_type in ("hitl_tool", "hitl_output", "hitl_final"):
            from agentoodle.hitl.controller import decide_hitl

            decide_hitl(db, request, "approve" if approve else "reject", actor, reason)
            db.commit()
            db.refresh(request)
            return request
        request.status = "approved" if approve else "rejected"
        request.decided_by = actor[:120]
        request.decision_reason = reason
        request.decided_at = datetime.now(timezone.utc)
        if request.request_type == "tool_creation":
            self._decide_tool_creation(db, request, agent, approve, actor, reason)
            db.commit()
            db.refresh(request)
            return request
        if approve and request.request_type == "tool_access":
            from agentoodle.workflow.templates import remember_approval

            remember_approval(db, request)
            if request.resource_name not in set(agent.allowed_tools or []):
                agent.allowed_tools = list(agent.allowed_tools or []) + [request.resource_name]
            existing = db.scalar(select(AgentPermission).where(
                AgentPermission.agent_id == agent.id,
                AgentPermission.resource_type == "tool",
                AgentPermission.resource_name == request.resource_name,
                AgentPermission.permission == request.permission,
            ))
            if not existing:
                db.add(AgentPermission(agent_id=agent.id, resource_type="tool", resource_name=request.resource_name,
                                       permission=request.permission, status="active", granted_by=actor,
                                       scope_json=request.scope_json or {}))
            else:
                existing.status = "active"
                existing.granted_by = actor
            if request.resource_name.startswith("int__"):
                from agentoodle.integrations.platform.service import sync_grant_from_tool_approval

                sync_grant_from_tool_approval(db, agent, request.resource_name, actor)
        elif not approve and request.request_type == "tool_access":
            agent.allowed_tools = [name for name in (agent.allowed_tools or []) if name != request.resource_name]
            grants = db.scalars(select(AgentPermission).where(
                AgentPermission.agent_id == agent.id, AgentPermission.resource_name == request.resource_name
            ))
            for grant in grants:
                grant.status = "revoked"

        # Update delegated capability manifests; a child only receives tools explicitly approved for that child.
        for delegation in db.scalars(select(AgentDelegation).where(AgentDelegation.child_agent_id == agent.id)):
            pending_for_child = db.scalar(select(ApprovalRequest.id).where(
                ApprovalRequest.agent_id == agent.id, ApprovalRequest.status == "pending"
            ))
            delegation.capabilities_json = list(agent.allowed_tools or [])
            rejected_for_child = db.scalar(select(ApprovalRequest.id).where(
                ApprovalRequest.agent_id == agent.id, ApprovalRequest.status == "rejected"
            ))
            delegation.status = "pending_approval" if pending_for_child else ("rejected" if rejected_for_child else "active")

        record_audit(db, f"approval.{request.status}", "approval_request", str(request.id),
                     {"agent_id": str(agent.id), "resource": request.resource_name, "reason": reason},
                     actor_type="user", actor_id=actor)
        add_execution_event(db, f"approval.{request.status}", f"{request.resource_name} {request.status} for {agent.name}",
                            task_id=request.task_id, agent_id=agent.id,
                            details={"request_id": str(request.id), "resource": request.resource_name})
        db.flush()
        if request.task_id:
            self._finalize_plan_if_resolved(db, request.task_id)
        db.commit()
        db.refresh(request)
        return request

    def _decide_tool_creation(self, db: Session, request: ApprovalRequest, agent: Agent, approve: bool,
                              actor: str, reason: str | None) -> None:
        """Agent-proposed tool: approving activates the code and grants it to the proposing agent.

        It never re-queues or blocks the job that proposed it; the tool is available from the next agent turn/job.
        """
        from agentoodle.models import CustomTool

        tool_id = (request.scope_json or {}).get("custom_tool_id")
        tool = db.get(CustomTool, UUID(str(tool_id))) if tool_id else None
        example = (request.scope_json or {}).get("example")
        if tool is not None and approve and isinstance(example, dict):       # approved code is tried once before anyone can use it
            from agentoodle.tools.custom import execute

            trial = execute(tool.code, example, min(int(tool.timeout_seconds or 60), 60))
            if not trial.get("ok"):
                why = str(trial.get("error") or (trial.get("stderr") or "").strip().splitlines()[-1:] or "no result")[:400]
                tool.status, tool.reviewed_by, tool.reviewed_at = "disabled", actor[:120], datetime.now(timezone.utc)
                record_audit(db, "custom_tool.trial_failed", "custom_tool", str(tool_id), {"name": request.resource_name, "error": why}, actor_type="user", actor_id=actor)
                add_execution_event(db, "tool.trial_failed", f"New tool {request.resource_name} was approved but failed its trial run, so it stays off: {why}",
                                    task_id=request.task_id, agent_id=agent.id, details={"tool": request.resource_name, "error": why})
                return
        if tool is not None:
            tool.status = "active" if approve else "rejected"
            tool.reviewed_by = actor[:120]
            tool.reviewed_at = datetime.now(timezone.utc)
        if approve:
            if request.resource_name not in set(agent.allowed_tools or []):
                agent.allowed_tools = list(agent.allowed_tools or []) + [request.resource_name]
            existing = db.scalar(select(AgentPermission).where(
                AgentPermission.agent_id == agent.id, AgentPermission.resource_type == "tool",
                AgentPermission.resource_name == request.resource_name))
            if existing:
                existing.status, existing.granted_by = "active", actor
            else:
                db.add(AgentPermission(agent_id=agent.id, resource_type="tool", resource_name=request.resource_name,
                                       permission="execute", status="active", granted_by=actor,
                                       scope_json={"custom_tool_id": tool_id}))
        record_audit(db, f"custom_tool.{'approved' if approve else 'rejected'}", "custom_tool", str(tool_id),
                     {"name": request.resource_name, "agent_id": str(agent.id), "reason": reason,
                      "version": (request.scope_json or {}).get("version")},
                     actor_type="user", actor_id=actor)
        add_execution_event(db, f"tool.{'approved' if approve else 'rejected'}",
                            f"New tool {request.resource_name} {'approved and granted to' if approve else 'rejected for'} {agent.name}",
                            task_id=request.task_id, agent_id=agent.id,
                            details={"request_id": str(request.id), "tool": request.resource_name})

    def _finalize_plan_if_resolved(self, db: Session, task_id: UUID) -> None:
        task = db.get(Task, task_id)
        if not task:
            return
        pending = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id,
                                                                ApprovalRequest.status == "pending", ApprovalRequest.request_type.notin_(_NON_PLAN_TYPES))))
        if pending:
            return
        denied = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id,
                                                               ApprovalRequest.status == "rejected", ApprovalRequest.request_type.notin_(_NON_PLAN_TYPES))))
        if denied:
            task.status = "blocked"
            task.error = "One or more requested tool permissions were rejected. Revise the workflow or approve the required capabilities."
            if task.schedule_id:
                schedule = db.get(AgentSchedule, task.schedule_id)
                if schedule:
                    schedule.enabled = False
            add_execution_event(db, "plan.blocked", "Workflow remains blocked because required permissions were rejected", task_id=task.id,
                                level="warning", details={"rejected_requests": [str(r.id) for r in denied]})
            return

        plan = dict(task.plan_json or {})
        if plan.get("unmet_requirements"):
            task.status = "needs_configuration"
            task.error = "Connect the required integrations before this workflow can run: " + "; ".join(plan["unmet_requirements"])
            if task.schedule_id:
                schedule = db.get(AgentSchedule, task.schedule_id)
                if schedule:
                    schedule.enabled = False
            add_execution_event(db, "plan.needs_configuration", "Workflow is waiting for missing tool integrations", task_id=task.id,
                                level="warning", details={"unmet_requirements": plan["unmet_requirements"]})
            return
        agent_ids = [UUID(str(value)) for value in (task.agent_ids or [])]
        for agent in db.scalars(select(Agent).where(Agent.id.in_(agent_ids))):
            if agent.status == "pending_approval":
                agent.status = "active"
        schedule = db.get(AgentSchedule, task.schedule_id) if task.schedule_id else None
        if schedule:
            schedule.enabled = True
            from agentoodle.scheduling.reminders import replace_same

            replace_same(db, schedule)
        task.status = "queued" if plan.get("run_now", True) else "scheduled"
        task.error = None
        add_execution_event(db, "plan.approved", "All requested tool permissions were resolved; workflow is authorized", task_id=task.id,
                            details={"run_now": plan.get("run_now", True), "schedule_enabled": bool(schedule and schedule.enabled)})
        if task.status == "queued":
            add_execution_event(db, "task.queued", "Approved workflow added to PostgreSQL task queue", task_id=task.id)

    def list_pending(self, db: Session, status: str = "pending", limit: int = 200) -> list[ApprovalRequest]:
        stmt = select(ApprovalRequest).where(ApprovalRequest.status == status).order_by(ApprovalRequest.created_at.asc()).limit(min(max(limit, 1), 500))
        return list(db.scalars(stmt))


approval_manager = ApprovalManager()
