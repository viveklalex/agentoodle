from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentInstance, Task
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


class LifecycleManager:
    """A run of an agent lasts as long as its job does; no clock ends it (until 2027-01-01 one did, after 30 to 480 minutes, also in the middle of the work)."""

    def create_instances(self, db: Session, agents: list[Agent], task_id: UUID) -> dict[UUID, AgentInstance]:
        result: dict[UUID, AgentInstance] = {}
        for agent in agents:
            existing = db.scalar(select(AgentInstance).where(
                AgentInstance.agent_id == agent.id, AgentInstance.task_id == task_id
            ).order_by(AgentInstance.started_at.desc()).limit(1))
            if existing and existing.state not in {"terminated", "archived"}:
                existing.state = "created"
                existing.started_at = None
                existing.finished_at = None
                existing.expires_at = None
                instance = existing
            else:
                instance = AgentInstance(
                    agent_id=agent.id, task_id=task_id, lifecycle_type=agent.lifecycle_type,
                    state="created",
                    context_json={"agent_name": agent.name, "role": agent.role},
                )
                db.add(instance)
                db.flush()
            result[agent.id] = instance
            add_execution_event(db, "agent.instance.created", f"Runtime instance created: {agent.name}",
                                task_id=task_id, agent_id=agent.id,
                                details={"instance_id": str(instance.id), "lifecycle_type": agent.lifecycle_type})
        db.flush()
        return result

    def transition(self, db: Session, instance: AgentInstance, state: str, message: str | None = None) -> None:
        allowed = {"created", "initialized", "running", "paused", "completed", "failed", "terminated", "archived"}
        if state not in allowed:
            raise ValueError(f"Unknown agent runtime state: {state}")
        instance.state = state
        if state == "running" and not instance.started_at:
            instance.started_at = datetime.now(timezone.utc)
        if state in {"completed", "failed", "terminated", "archived"}:
            instance.finished_at = datetime.now(timezone.utc)
        add_execution_event(db, f"agent.lifecycle.{state}", message or f"Agent instance moved to {state}",
                            task_id=instance.task_id, agent_id=instance.agent_id,
                            details={"instance_id": str(instance.id), "lifecycle_type": instance.lifecycle_type})

    def finalize_task(self, db: Session, task_id: UUID, success: bool = True) -> int:
        instances = list(db.scalars(select(AgentInstance).where(AgentInstance.task_id == task_id)))
        count = 0
        for instance in instances:
            if instance.state in {"failed", "terminated", "archived"}:
                continue
            if not success:
                self.transition(db, instance, "failed", "Agent runtime failed during workflow")
            elif instance.lifecycle_type in {"ephemeral", "task", "session", "event_driven"}:
                self.transition(db, instance, "terminated", "Temporary runtime instance terminated after workflow")
                count += 1
            else:
                self.transition(db, instance, "completed", "Persistent runtime instance completed this run")
        db.flush()
        return count

    def clean_up(self, db: Session) -> int:
        """Runs whose job is over without having closed them, and temporary agents whose job or chat is gone."""
        from agentoodle.core import agents

        agents.let_go(db)
        rows = list(db.scalars(select(AgentInstance).join(Task, Task.id == AgentInstance.task_id).where(
            Task.status.in_(("completed", "failed", "cancelled")), AgentInstance.state.notin_(["terminated", "archived", "completed", "failed"]),
        )))
        for instance in rows:
            self.transition(db, instance, "terminated", "Its job is over")
        if rows:
            record_audit(db, "agent.instances.closed", "agent_instance", None, {"count": len(rows)})
        return len(rows)


lifecycle_manager = LifecycleManager()
