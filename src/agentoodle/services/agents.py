from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentInstance
from agentoodle.schemas import AgentCreate
from agentoodle.services.audit import record_audit

DEFAULT_AGENTS = [
    {
        "name": "Main Orchestrator",
        "role": "orchestrator",
        "description": "Permanent system controller. Plans work, creates authorized agent hierarchies, supervises activity and coordinates memory, tools and AI Boards.",
        "lifecycle_type": "permanent",
        "system_prompt": "You are the permanent Agentoodle system orchestrator. Understand user objectives, create plans and specialist agents when needed, request human approval for capabilities, supervise execution, and never bypass permission gateways.",
        "allowed_tools": [],
        "is_system": True,
        "delegation_depth_limit": 3,
    },
]

_LEGACY_SEEDED_AGENTS = {"Research Agent", "Analysis Agent", "Validation Agent", "Report Agent"}


def seed_default_agents(db: Session) -> None:
    """Seed exactly one platform agent: the permanent Main Orchestrator.

    Earlier MVP builds seeded four specialist agents. They are removed on upgrade so
    a fresh workspace starts with only the orchestrator; all specialists are created
    dynamically in response to user prompts.
    """
    # Only the old *seeded* specialists: planned agents may legitimately reuse these names.
    legacy_ids = [agent.id for agent in db.scalars(select(Agent).where(Agent.name.in_(_LEGACY_SEEDED_AGENTS)))
                  if not (agent.metadata_json or {}).get("created_by") and not (agent.metadata_json or {}).get("task_id")]
    if legacy_ids:
        # AgentInstance, private memory, permissions, delegations and approvals use
        # database-level ON DELETE CASCADE. Remove legacy references from JSON task lists.
        from agentoodle.models import Task
        legacy_values = {str(value) for value in legacy_ids}
        for task in db.scalars(select(Task)):
            old_ids = list(task.agent_ids or [])
            new_ids = [value for value in old_ids if str(value) not in legacy_values]
            if new_ids != old_ids:
                task.agent_ids = new_ids
        db.query(Agent).filter(Agent.id.in_(legacy_ids)).delete(synchronize_session=False)

    orchestrator = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    if orchestrator is None:
        orchestrator = db.scalar(select(Agent).where(Agent.name == "Main Orchestrator"))
    if orchestrator is None:
        orchestrator = Agent(**DEFAULT_AGENTS[0])
        db.add(orchestrator)
    else:
        orchestrator.name = "Main Orchestrator"
        orchestrator.role = "orchestrator"
        orchestrator.description = DEFAULT_AGENTS[0]["description"]
        orchestrator.lifecycle_type = "permanent"
        orchestrator.status = "active"
        orchestrator.is_system = True
        orchestrator.delegation_depth_limit = 3
        orchestrator.system_prompt = DEFAULT_AGENTS[0]["system_prompt"]
        orchestrator.allowed_tools = []
    db.commit()


def create_agent(db: Session, payload: AgentCreate) -> Agent:
    if db.scalar(select(Agent).where(Agent.name == payload.name)):
        raise HTTPException(status_code=409, detail="An agent with this name already exists")
    if payload.parent_agent_id and not db.get(Agent, payload.parent_agent_id):
        raise HTTPException(status_code=404, detail="Parent agent not found")
    data = payload.model_dump()
    # Tool capabilities cannot be self-granted through the agent creation endpoint.
    data["allowed_tools"] = []
    data["metadata_json"] = data.pop("metadata")
    agent = Agent(**data)
    db.add(agent)
    db.flush()
    record_audit(db, "agent.created", "agent", str(agent.id), {"name": agent.name})
    db.commit()
    db.refresh(agent)
    return agent


def set_agent_status(db: Session, agent_id: UUID, status: str) -> Agent:
    agent = db.get(Agent, agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    if agent.status == "retired":
        raise HTTPException(status_code=409, detail="Retired agents cannot be reactivated")
    if status not in {"active", "paused", "retired"}:
        raise HTTPException(status_code=400, detail="Invalid agent status")
    if agent.is_system and status != "active":
        raise HTTPException(status_code=403, detail="The permanent system orchestrator cannot be paused or retired from this endpoint")
    agent.status = status
    if status in {"paused", "retired"}:
        from agentoodle.agents.subagent_manager import subagent_manager
        subagent_manager.revoke_delegations(db, agent.id, reason=f"parent_{status}")
        pending = list(db.scalars(select(Agent).where(Agent.parent_agent_id == agent.id)))
        seen: set[UUID] = set()
        while pending:
            child = pending.pop(0)
            if child.id in seen:
                continue
            seen.add(child.id)
            if status in {"paused", "retired"}:
                child.status = status
            elif status == "active" and child.status == "paused":
                child.status = "active"
            pending.extend(db.scalars(select(Agent).where(Agent.parent_agent_id == child.id)))
    record_audit(db, f"agent.{status}", "agent", str(agent.id))
    db.commit()
    db.refresh(agent)
    return agent


def create_instance(db: Session, agent: Agent, task_id: UUID) -> AgentInstance:
    now = datetime.now(timezone.utc)
    instance = AgentInstance(
        agent_id=agent.id,
        task_id=task_id,
        lifecycle_type=agent.lifecycle_type,
        state="running",
        started_at=now,
        context_json={"agent_name": agent.name, "role": agent.role},
    )
    db.add(instance)
    db.flush()
    return instance
