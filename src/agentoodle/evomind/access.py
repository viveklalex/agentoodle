"""Who reads and who changes which memory (owner's rule, 2026-12-25).

The main agent and the Overseer read everything: every agent's memory and every job as it went. Any other agent reads the common memory, all of its
own, and that of the agents its work is tied to: those it builds on and those that build on it, who gave it its part and whom it gave one.
It changes and forgets what it wrote itself and what this job or an earlier run of it wrote; the main agent any of it.
What came out of a connected app (scope owner_private, with the namespace of the app) is read through that app's own tools, by whom the person gave it to.
"""
from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import or_, select, true
from sqlalchemy.orm import Session

from agentoodle.evomind.contracts import utcnow
from agentoodle.evomind.storage import EvoAssertion
from agentoodle.models import Agent, Task

SHARED = ("project", "collective")
PRIVATE = "agent_private"
FORGOTTEN = "revoked"              # the status of a memory an agent let go of: nobody finds it, it can come back until it is cleared away
BACK = timedelta(days=30)


def alive() -> Any:
    return or_(EvoAssertion.valid_to.is_(None), EvoAssertion.valid_to > utcnow()) & (EvoAssertion.status == "validated")


def knows_all(agent: Agent | None) -> bool:
    return agent is not None and bool(getattr(agent, "is_system", False))


def _reach(ties: dict[str, set[str]], start: set[str]) -> set[str]:
    seen, todo = set(start), list(start)
    while todo:
        for k in ties.get(todo.pop(), set()) - seen:
            seen.add(k)
            todo.append(k)
    return seen


def circle(db: Session, agent: Agent, task_id: Any) -> set[str]:
    """The agent and those its work in this job is tied to."""
    near = {str(agent.id)}
    try:
        task = db.get(Task, uuid.UUID(str(task_id))) if task_id else None
    except ValueError:
        task = None
    if task is not None:
        plan = task.plan_json or {}
        ids, nodes = plan.get("agent_id_map") or {}, {n["key"]: n for n in plan.get("agents") or [] if n.get("key")}
        who = {k: str(n.get("agent_id") or ids.get(k) or "") for k, n in nodes.items()}
        before = {k: {*(n.get("depends_on") or []), *(n.get("optional_dependencies") or []), n.get("parent_key")} & set(nodes) for k, n in nodes.items()}
        after = {k: {o for o, its in before.items() if k in its} for k in nodes}
        mine = {k for k in nodes if who[k] == str(agent.id)}
        near |= {who[k] for k in _reach(before, mine) | _reach(after, mine)}
        near.add(str((task.trigger_json or {}).get("parent_agent_id") or ""))
        for ids_below, plan_below in db.execute(select(Task.agent_ids, Task.plan_json).where(Task.trigger_json["parent_agent_id"].as_string() == str(agent.id))):
            near |= {str(i) for i in ids_below or []} | {str(i) for i in ((plan_below or {}).get("agent_id_map") or {}).values()}
    return near - {""}


def readable(db: Session, agent: Agent | None, task_id: Any = None, shared: bool = True, everything: bool = False) -> Any:
    """The condition for the memories this one may read. Without an agent only the common ones, unless the caller is the main agent or the Overseer."""
    if everything or knows_all(agent):
        return true()
    parts = [EvoAssertion.scope.in_(SHARED)] if shared or agent is None else []
    if agent is not None:
        parts.append((EvoAssertion.scope == PRIVATE) & EvoAssertion.agent_id.in_(circle(db, agent, task_id)))
    return or_(*parts)


def may_change(agent: Agent | None, node: EvoAssertion, jobs: set[str]) -> bool:
    return agent is not None and (knows_all(agent) or str(agent.id) == str(node.agent_id) or (node.metadata_json or {}).get("agent_id") == str(agent.id) or str(node.task_id) in jobs)


def _keep_what_was(node: EvoAssertion, agent: Agent, why: str) -> None:
    now = utcnow()
    was = {"title": node.label, "content": node.value_json, "until": now.isoformat(), "by": agent.name, **({"why": why} if why else {})}
    node.metadata_json = {**(node.metadata_json or {}), "earlier": [*((node.metadata_json or {}).get("earlier") or []), was]}
    node.recorded_at, node.version = now, int(node.version or 1) + 1


def change(node: EvoAssertion, agent: Agent, title: str = "", text: str = "", why: str = "") -> None:
    """What stood there before is kept with it. One that was let go of comes back."""
    _keep_what_was(node, agent, why)
    if node.status == FORGOTTEN:
        node.status, node.valid_to = "validated", None
    if title.strip():
        node.label = title.strip()
    if text.strip():
        said = node.content
        node.value_json = {**said, next((k for k in ("summary", "fact", "output", "result", "text") if k in said), "summary"): text} if isinstance(node.value_json, dict) else text


def forget(node: EvoAssertion, agent: Agent, why: str = "") -> None:
    _keep_what_was(node, agent, why)
    node.status, node.valid_to = FORGOTTEN, utcnow() + BACK
