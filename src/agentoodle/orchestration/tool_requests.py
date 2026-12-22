"""request_tool inside a running job: an agent that finds it lacks a capability asks for it instead of giving up.

1. The agent describes the need in words -> it gets the closest tools in the catalog by meaning (tools/semantic.py).
2. The agent asks for one exact tool with a reason -> a person approves or rejects it (an approval card, same flow as
   every other human review); nothing is granted without that, except what only shows the owner a message.
3. Approved -> the tool is added to this agent's grants and offered to it at once, so the run continues.

Deny by default still holds: the agent never grants itself anything, and the Overseer checks every later call.
"""
from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from agentoodle.models import Agent, AgentPermission, Task

MAX_REQUESTS_PER_RUN = 3
# A tool that is one action of a wider tool: whoever holds the wider one can already do it, so there is nothing to ask a person.
PART_OF = {"web_search": ("web", "action='search' and query"), "web_fetch": ("web", "action='fetch' and url"),
           "web_crawl": ("web", "action='crawl' and url")}
# Reaches nobody but the owner, on their own screen: the owner decided that this needs no approval (the gateway limits how often).
TO_OWNER = frozenset({"notify"})


async def handle(db: Session, task: Task, agent: Agent, arguments: dict[str, Any], *, hitl_cfg,
                 check_cancel: Callable[[], None], asked: list[str]) -> tuple[dict[str, Any], bool]:
    """Return (tool result for the agent, whether a new tool was granted)."""
    from agentoodle.hitl import controller as hitl
    from agentoodle.tools.gateway import tool_gateway
    from agentoodle.tools.semantic import closest

    catalog = tool_gateway.catalog()
    names = {item["name"] for item in catalog}
    have = set(agent.allowed_tools or [])
    need = str(arguments.get("need") or "").strip()
    tool = str(arguments.get("tool") or "").strip()
    reason = str(arguments.get("reason") or need).strip()[:600]

    if not tool or tool not in names:
        matches = closest(need or tool, catalog, limit=8, exclude=have | {"request_tool"})
        note = (f"'{tool}' is not a tool here. " if tool else "") + (
            "Closest tools to your need are listed. Call request_tool again with tool=<exact name> and a reason to ask "
            "the person for one." if matches else "No tool here matches that need: say plainly what is missing.")
        return {"ok": True, "matches": matches, "note": note}, False
    if tool in have:
        return {"ok": True, "granted": True, "note": f"You already have {tool}: call it."}, False
    whole, how = PART_OF.get(tool, ("", ""))
    if whole in have:
        return {"ok": True, "granted": True, "note": f"You can already do this: call {whole} with {how}."}, False
    if tool in TO_OWNER:
        grant(db, agent, tool, actor="owner's standing decision: messages to the owner")
        db.commit()
        return {"ok": True, "granted": True, "tool": tool, "note": f"{tool} is available now. Call it once, with what matters."}, True
    if tool in asked:
        return {"ok": False, "error": f"{tool} was already requested in this run and not approved. Do not ask again; "
                                      "continue without it or say what is blocked."}, False
    if len(asked) >= MAX_REQUESTS_PER_RUN:
        return {"ok": False, "error": "You have reached the limit of tool requests for this run. Finish with what you "
                                      "have and state what was missing."}, False
    asked.append(tool)
    description = next((str(i.get("description") or "") for i in catalog if i["name"] == tool), "")
    decision = await hitl.request_and_wait(
        task_id=task.id, agent=agent, kind="hitl_tool", resource=tool,
        description=f"{agent.name} asks for a tool it was not given: {tool}. Why: {reason}",
        payload={"tool": tool, "arguments": {"request": "grant this tool for the rest of the job", "reason": reason,
                                             "tool_purpose": description[:300]}, "runtime_grant": True},
        cfg=hitl_cfg, check_cancel=check_cancel)
    if not decision.proceed:
        return {"ok": False, "error": f"The person did not approve {tool} ({decision.status}"
                                      f"{': ' + decision.reason if decision.reason else ''}). Do not ask again; continue "
                                      "without it or say what is blocked."}, False
    grant(db, agent, tool, actor=f"approval:{decision.request_id or 'person'}")
    db.commit()
    return {"ok": True, "granted": True, "tool": tool, "note": f"{tool} is approved and available now. Call it."}, True


def grant(db: Session, agent: Agent, tool: str, actor: str) -> None:
    if tool not in set(agent.allowed_tools or []):
        agent.allowed_tools = list(agent.allowed_tools or []) + [tool]
        flag_modified(agent, "allowed_tools")
    existing = db.scalar(select(AgentPermission).where(AgentPermission.agent_id == agent.id,
                                                       AgentPermission.resource_type == "tool",
                                                       AgentPermission.resource_name == tool))
    if existing is None:
        db.add(AgentPermission(agent_id=agent.id, resource_type="tool", resource_name=tool, permission="execute",
                               status="active", granted_by=actor[:120], scope_json={"runtime_request": True}))
    else:
        existing.status = "active"
