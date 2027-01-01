"""Agents the person wants to keep: each has a name, its own way of working and, if they want it so, only certain tools. It works in the same loop as the main agent."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind import access
from agentoodle.models import Agent

SPEC = {"type": "function", "function": {
    "name": "agents",
    "description": ("Agents the person wants to keep, for a kind of work that comes again, each with a name and a way of working of its own. Not for a part of the work at hand: that is what "
                    "helpers are for. Choose an action:\n- create: `name`, `description` in one sentence, `instructions` with everything it has to know (its aim, how it works, what it checks, what it "
                    "must not do), and the `tools` it needs, by the names of your own.\n- list: the agents there are. - change: new `instructions`, `tools` or `sees` for `name`.\n"
                    "`sees`: names of other agents whose memory and jobs it may read, their helpers with them; the whole list each time. Only when the person wants that; by itself each sees its own and that of its helpers."),
    "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["create", "list", "change"]}, "name": {"type": "string"}, "role": {"type": "string"},
                                                    "description": {"type": "string"}, "instructions": {"type": "string"}, "tools": {"type": "array", "items": {"type": "string"}},
                                                    "sees": {"type": "array", "items": {"type": "string"}}},
                   "required": ["action"]}}}


def kept(db: Session) -> list[Agent]:
    """Not the ones a job of earlier days made for itself."""
    return [a for a in db.scalars(select(Agent).where(Agent.status == "active", Agent.is_system.is_(False), Agent.lifecycle_type.in_(("persistent", "permanent"))).order_by(Agent.name))
            if not {"task_id", "agent_key"} & set(a.metadata_json or {})]


def named(db: Session, name: str) -> Agent | None:
    return next((a for a in kept(db) if a.name.lower() == str(name or "").strip().lower()), None)


def chosen(db: Session, ids: list[Any] | None) -> list[Agent]:
    """The kept agents a job was given to."""
    wanted = {str(i) for i in ids or []}
    return [a for a in kept(db) if str(a.id) in wanted] if wanted else []


def own_words(db: Session, agent: Agent) -> str:
    from agentoodle.plugins.service import skills_prompt

    return f"You are {agent.name}{f' ({agent.role})' if agent.role else ''}, an agent the person keeps for this kind of work. How you work:\n{agent.system_prompt or agent.description or ''}{skills_prompt(db, agent)}"


def for_this_job(name: str, instructions: Any) -> str:
    """Nobody the person keeps fits a part: then the one who leads says who does it and how. It is there for this job and gone afterwards."""
    said = str(instructions or "").strip()
    return f"You are {name}, made for this job. How you work:\n{said}" if said else ""


def there(db: Session) -> str:
    from agentoodle.overseer import trust

    rows = kept(db)
    record = trust.records(db) if rows else {}
    lines = [f"- {a.name}: {a.description or a.role}" + (f" ({w})" if (w := trust.words(record.get(str(a.id)))) else "") for a in rows]
    return "Agents the person keeps; a helper can be one of them:\n" + "\n".join(lines) if rows else ""


def _let_see(db: Session, agent: Agent, others: list[Agent], by: str) -> None:
    from agentoodle.access import service

    wanted = {str(a.id) for a in others} - {str(agent.id)}
    for g in service.active_grants(db, agent.id, access.SEES):
        if g.resource_name not in wanted:
            service.revoke(db, g.id, by, "it no longer sees this agent")
    for i in sorted(wanted):
        service.grant(db, agent, access.SEES, i, "read", by=by)


def run(db: Session, args: dict[str, Any], groups: dict[str, list[str]], by: str) -> dict[str, Any]:
    """`groups`: what the caller holds itself, each tool with the small ones behind it. It can hand on no more than that."""
    from agentoodle.plugins.service import grant_tools, revoke_tools
    from agentoodle.schemas import AgentCreate
    from agentoodle.services.agents import create_agent

    action, name = str(args.get("action") or ""), " ".join(str(args.get("name") or "").split())
    if action == "list":
        called = {str(a.id): a.name for a in kept(db)}
        return {"ok": True, "agents": [{"name": a.name, "role": a.role, "instructions": a.system_prompt, "sees": sorted(called[i] for i in access.given_to_see(db, a) if i in called),
                                        "tools": sorted(g for g, small in groups.items() if set(small) & set(a.allowed_tools or []))}
                                       for a in kept(db)]}
    said, tools = str(args.get("instructions") or "").strip(), args.get("tools")
    if unknown := [str(t) for t in tools or [] if t not in groups]:
        return {"ok": False, "error": f"There is no tool {', '.join(unknown)} to hand on. There are: {', '.join(groups)}."}
    small = [t for g in tools or [] for t in groups[g]]
    others = {str(n): named(db, n) for n in args.get("sees") or []}
    if gone := [n for n, a in others.items() if a is None]:
        return {"ok": False, "error": f"sees: there is no agent {', '.join(gone)}. There are: {', '.join(a.name for a in kept(db)) or 'none yet'}."}
    if action == "change":
        agent = named(db, name)
        if agent is None:
            return {"ok": False, "error": f"There is no agent {name}. There are: {', '.join(a.name for a in kept(db)) or 'none yet'}."}
        agent.system_prompt = said or agent.system_prompt
        if tools is not None:
            revoke_tools(db, agent, [t for t in agent.allowed_tools or [] if t not in small])
            grant_tools(db, agent, small, by, {"via": "chat"})
        if args.get("sees") is not None:
            _let_see(db, agent, [a for a in others.values()], by)
        db.commit()
        return {"ok": True, "changed": agent.name}
    if action != "create" or not name or not said:
        return {"ok": False, "error": "create needs name, instructions and tools; the other actions are list and change."}
    if db.scalar(select(Agent.id).where(Agent.name == name)):
        return {"ok": False, "error": f"There is an agent {name} already. Change it, or take another name."}
    made = create_agent(db, AgentCreate(name=name, role=str(args.get("role") or "specialist"), description=str(args.get("description") or said.split("\n")[0]), lifecycle_type="persistent",
                                        system_prompt=said, metadata={"made_in": "chat"}))
    _let_see(db, made, [a for a in others.values()], by)
    grant_tools(db, made, small, by, {"via": "chat"})             # what is risky still goes through the gate, each time
    db.commit()
    return {"ok": True, "made": made.name, "id": str(made.id), "how_to_use": "The person finds it under Agents. It gets work there, or as a helper when they name it."}
