"""A permanent agent from a description in the chat, and work given to it by name."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from agentoodle.chatcaps.understand import Request
from agentoodle.llm.ollama import OllamaClient

MADE_IN_CHAT = "chat"


def tool_names() -> dict[str, str]:
    from agentoodle.api.routes.tools import list_tools

    return {t["name"]: str(t["description"] or "").split("\n")[0][:110] for t in list_tools()}


def own_agents(db) -> list:
    """Agents the person made to keep (not the ones a job creates for itself)."""
    from agentoodle.models import Agent

    return [a for a in db.scalars(select(Agent).where(Agent.status == "active", Agent.is_system.is_(False)).order_by(Agent.created_at.desc()))
            if (a.metadata_json or {}).get("made_in") == MADE_IN_CHAT]


async def create(db, r: Request) -> dict[str, Any] | None:
    from agentoodle.llm import progress
    from agentoodle.models import Agent
    from agentoodle.plugins.service import grant_tools
    from agentoodle.schemas import AgentCreate
    from agentoodle.services.agents import create_agent

    progress.phase("Designing the agent")
    tools = tool_names()
    schema = {"type": "object", "properties": {
        "name": {"type": "string"}, "role": {"type": "string"}, "description": {"type": "string"}, "instructions": {"type": "string"},
        "tools": {"type": "array", "maxItems": 8, "items": {"type": "string", "enum": list(tools)}}}, "required": ["name", "role", "description", "instructions", "tools"]}
    system = ("Design one agent for what the person describes. name: 2 to 4 words that say what it does. role: one or two words. description: one sentence. "
              "instructions: how it should work, written to the agent: its goal, the steps, what to check before it answers, how the result looks, what it "
              "must not do; 80 to 200 words. tools: only those of TOOLS it really needs, none when it works on text it is given.\nTOOLS:\n"
              + "\n".join(f"- {n}: {d}" for n, d in tools.items()) + "\nJSON only.")
    reply = await OllamaClient().chat([{"role": "system", "content": system}, *r.history[-4:], {"role": "user", "content": r.text}],
                                      model=r.model, temperature=0.2, response_format=schema, max_tokens=1500)
    got = json.loads(reply.get("content") or "{}")
    name, instructions = str(got.get("name") or "").strip()[:100], str(got.get("instructions") or "").strip()
    if len(name) < 2 or len(instructions) < 40:
        return None
    base, n = name, 2
    while db.scalar(select(Agent.id).where(Agent.name == name)):
        name, n = f"{base} {n}", n + 1
    agent = create_agent(db, AgentCreate(name=name, role=str(got.get("role") or "specialist")[:80], description=str(got.get("description") or "")[:500],
                                         lifecycle_type="persistent", system_prompt=instructions, metadata={"made_in": MADE_IN_CHAT, "request": r.text[:500]}))
    wanted = [t for t in dict.fromkeys(got.get("tools") or []) if t in tools]
    if wanted:
        grant_tools(db, agent, wanted, "user", {"via": "chat"})   # as for jobs: risky actions still ask while it works
        db.commit()
    return {"kind": "agent", "message": f"I made the agent **{name}**: {agent.description}\n\nGive it work by name, for example “{name}, …”. "
                                        + (f"It can use {len(wanted)} tool(s); risky actions still ask you first." if wanted else "It works on what you give it and has no tools."),
            "agent": {"id": str(agent.id), "name": name, "role": agent.role, "tools": wanted, "instructions": instructions}}


async def give_work(db, r: Request) -> dict[str, Any] | None:
    from agentoodle.api.routes.tasks import create_task
    from agentoodle.schemas import TaskCreate

    agent = next((a for a in own_agents(db) if a.name == r.agent), None)
    if agent is None:
        return None
    task = create_task(TaskCreate(prompt=r.full_text or r.text, agent_ids=[agent.id]), db)
    return {"kind": "workflow", "message": f"**{agent.name}** is on it. The result appears here.",
            "task": {"id": str(task.id), "status": task.status, "agent_ids": task.agent_ids, "schedule_id": None, "approval_count": 0}}
