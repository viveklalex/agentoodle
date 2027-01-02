from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentSchedule
from agentoodle.schemas import AgentCreate
from agentoodle.services.audit import record_audit

MAIN = {"name": "Agentoodle", "role": "main agent", "description": "The one agent you talk to. It does the work itself, with every tool, and gives parts of it to helpers or to agents you keep.",
        "lifecycle_type": "permanent", "status": "active", "is_system": True, "allowed_tools": [], "delegation_depth_limit": 3,
        "system_prompt": "You are Agentoodle, the person's own agent."}      # how it works stands in core/loop.py


def main_agent(db: Session) -> Agent | None:
    return db.scalar(select(Agent).where(Agent.is_system.is_(True)).order_by((Agent.name == MAIN["name"]).desc(), Agent.created_at).limit(1))


def seed_default_agents(db: Session) -> None:
    """There is one agent of the platform. Every other one is an agent the person keeps, or a helper that lives as long as its part of a job."""
    main = main_agent(db)
    if main is None:
        db.add(Agent(**MAIN))
    else:
        for key, value in MAIN.items():
            if getattr(main, key) != value:
                setattr(main, key, value)
    let_go_of_planned(db)
    db.commit()


def let_go_of_planned(db: Session) -> int:
    """The planner of the engine before this one made agents for every single job, and they stayed: 388 of them stood among the person's agents as ready for work
    (2026-12-26). They are kept as the record of their jobs, and are no agents of today. Whoever a plan of the person still names stays."""
    named = {str(i) for ids in db.scalars(select(AgentSchedule.agent_ids).where(AgentSchedule.enabled.is_(True))) for i in ids or []}
    n = 0
    for agent in db.scalars(select(Agent).where(Agent.is_system.is_(False), Agent.status != "retired")):
        if (agent.metadata_json or {}).get("created_by") == "prompt_planner" and str(agent.id) not in named:
            agent.metadata_json = {**agent.metadata_json, "status_before": agent.status}
            agent.status = "retired"
            n += 1
    return n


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
        raise HTTPException(status_code=403, detail="The main agent cannot be paused or retired")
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


def remove(db: Session, agent: Agent) -> dict[str, Any]:
    """Out of the platform, for good or until it is called back: it gets no work, its plans are switched off, a meeting goes on without it. What it did stays on record, so this can be undone (`bring_back`)."""
    from agentoodle.overseer import meeting

    from agentoodle.core import structure

    number, off, left = str(agent.id), [], structure.empty_without(db, agent)
    set_agent_status(db, agent.id, "retired")
    for plan in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True))):
        if number in {str(i) for i in plan.agent_ids or []}:
            plan.enabled = False
            off.append(plan.name)
            record_audit(db, "schedule.disabled_after_agent_removed", "schedule", str(plan.id), {"agent": number})
    if (m := meeting.now(db)) is not None:
        meeting.leave(m, [number])
    db.commit()
    return {"removed": agent.name, **({"plans_switched_off": off} if off else {}), **({"department_now_empty": f"{left} stays, with nobody in it; was it to go as well, it is removed by itself."} if left else {})}


def bring_back(db: Session, agent: Agent) -> dict[str, Any]:
    agent.status = "active"
    record_audit(db, "agent.brought_back", "agent", str(agent.id))
    db.commit()
    return {"back": agent.name, "note": "Plans that were switched off with it stay off until they are switched on."}
