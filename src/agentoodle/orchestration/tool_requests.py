"""request_tool inside a running job: an agent that finds it lacks a capability asks for it instead of giving up.

1. The agent describes the need in words -> it gets the closest tools in the catalog by meaning (tools/semantic.py).
2. The agent asks for one exact tool with a reason -> a person approves or rejects it (an approval card, same flow as
   every other human review). In free use nobody is asked for the tool itself, as for the tools an agent starts with: every
   CALL of it is still judged, and sending, deleting and money stay the owner's.
3. Approved -> the tool is added to this agent's grants and offered to it at once, so the run continues.

Deny by default still holds: the agent never grants itself anything, and the Overseer checks every later call.
"""
from __future__ import annotations

from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from agentoodle.models import Agent, AgentPermission, Task
from agentoodle.permission_manager import BASELINE_TOOLS
from agentoodle.tools.replaced import call, now

MAX_REQUESTS_PER_RUN = 3
# Reaches nobody but the owner, on their own screen: the owner decided that this needs no approval (the gateway limits how often).
TO_OWNER = frozenset({"notify"})
# Only reads the public web. In free use the owner decided that looking something up needs no question; what a page says is still untrusted.
READS_WEB = frozenset({"web", "web_collect"})


async def later_step(plan: dict[str, Any] | None, agent_id: str, tool: str, reason: str) -> dict[str, Any] | None:
    """The step after this agent's that was given the tool, when what the agent wants it for is that step's work. A person is not asked
    whether one agent may do the work of the next. In doubt the person decides, as for any other request."""
    from agentoodle.llm.judge import ask

    steps = {str(a.get("key")): a for a in (plan or {}).get("agents") or [] if isinstance(a, dict)}
    mine = next((k for k, a in steps.items() if str(a.get("agent_id")) == agent_id), None)
    if mine is None:
        return None
    after, grew = {mine}, True
    while grew:
        more = {k for k, a in steps.items() if k not in after and after & set(a.get("depends_on") or [])}
        after, grew = after | more, bool(more)
    holders = [a for k, a in steps.items() if k in after and k != mine and tool in (a.get("requested_tools") or [])]
    if not holders:
        return None
    names = {f"step{i}": a for i, a in enumerate(holders[:6])}
    told = "\n".join(f"{n}: {a.get('name')}: {str(a.get('description') or '')[:400]}" for n, a in names.items())
    said = await ask("An agent in the middle of a job asks for a tool. LATER are steps that other agents do after it. For each of them JSON true or false: "
                     "the result the agent wants to produce with the tool is the result of that later step. False when the agent needs it for its OWN step.",
                     f"OWN step: {str(steps[mine].get('description') or '')[:400]}\nTOOL: {tool}\nWHY: {reason}\nLATER:\n{told}",
                     {"type": "object", "required": list(names), "properties": {n: {"type": "boolean"} for n in names}}, max_tokens=80) or {}
    return next((a for n, a in names.items() if said.get(n) is True), None)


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
    asked_for = str(arguments.get("tool") or "").strip()
    tool, comes = call(asked_for, {})
    tool = now(tool)
    reason = str(arguments.get("reason") or need).strip()[:600]

    if not tool or tool not in names:
        matches = closest(need or tool, catalog, limit=8, exclude=have | {"request_tool"})
        note = (f"'{tool}' is not a tool here. " if tool else "") + (
            "Closest tools to your need are listed. Call request_tool again with tool=<exact name> and a reason to ask "
            "the person for one." if matches else "No tool here matches that need: say plainly what is missing.")
        return {"ok": True, "matches": matches, "note": note}, False
    if tool in have:
        return {"ok": True, "granted": True, "note": f"You already have {tool}: call it" + "".join(f" with {k}='{v}'" for k, v in comes.items()) + "."}, False
    if tool in BASELINE_TOOLS:                                 # every agent may use these; it was only not shown them
        grant(db, agent, tool, actor="open to every agent")
        db.commit()
        return {"ok": True, "granted": True, "tool": tool, "note": f"{tool} is available now. Call it."}, True
    if tool in TO_OWNER:
        grant(db, agent, tool, actor="owner's standing decision: messages to the owner")
        db.commit()
        return {"ok": True, "granted": True, "tool": tool, "note": f"{tool} is available now. Call it once, with what matters."}, True
    if tool in READS_WEB and hitl.risk_mode(db) != "approve":
        grant(db, agent, tool, actor="owner's standing decision: reading the web needs no question")
        db.commit()
        return {"ok": True, "granted": True, "tool": tool, "note": f"{tool} is available now. Call it."}, True
    if tool in asked:
        return {"ok": False, "error": f"{tool} was already requested in this run and not approved. Do not ask again; "
                                      "continue without it or say what is blocked."}, False
    if len(asked) >= MAX_REQUESTS_PER_RUN:
        return {"ok": False, "error": "You have reached the limit of tool requests for this run. Finish with what you "
                                      "have and state what was missing."}, False
    asked.append(tool)
    after = await later_step(task.plan_json, str(agent.id), tool, reason)
    if after:
        return {"ok": False, "error": f"Not needed: {after.get('name')} does that after you ({str(after.get('description') or '')[:200]}) and has {tool}. "
                                      "Give the result of your own step only; it goes to that agent."}, False
    own_account = hitl.account_tool(tool)                      # changing something in the owner's own account: they say which agent may
    if hitl.risk_mode(db) != "approve" and hitl.effective_tool_policy(db, hitl_cfg, tool)[0] != "always" and (own_account is None or own_account["reads"]):
        grant(db, agent, tool, actor="owner's standing decision: free use, every call is supervised")
        db.commit()
        return {"ok": True, "granted": True, "tool": tool, "note": f"{tool} is available now. Call it."}, True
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
