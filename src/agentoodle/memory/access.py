"""Who reads and who changes which memory (owner's rule, 2026-12-25).

The orchestrator and the Overseer read everything: every agent's memory and every job as it went. Any other agent reads the common memory, all of its
own, and that of the agents its work is tied to: those it builds on and those that build on it, who gave it its part and whom it gave one.
It changes and forgets what it wrote itself and what this job or an earlier run of it wrote; the orchestrator any of it.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_, select, true
from sqlalchemy.orm import Session

from agentoodle.models import Agent, MemoryNode, Task

FORGOTTEN = "forgotten"            # the scope of a memory an agent let go of: nobody finds it, it can come back until it is cleared away
BACK = timedelta(days=30)


def alive() -> Any:
    return or_(MemoryNode.expires_at.is_(None), MemoryNode.expires_at > datetime.now(timezone.utc)) & (MemoryNode.scope != FORGOTTEN)


def knows_all(agent: Agent | None) -> bool:
    return agent is not None and bool(agent.is_system)


def _reach(ties: dict[str, set[str]], start: set[str]) -> set[str]:
    seen, todo = set(start), list(start)
    while todo:
        for k in ties.get(todo.pop(), set()) - seen:
            seen.add(k)
            todo.append(k)
    return seen


def circle(db: Session, agent: Agent, task_id: Any) -> set[uuid.UUID]:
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
    return {uuid.UUID(i) for i in near if i}


def readable(db: Session, agent: Agent | None, task_id: Any = None, shared: bool = True, everything: bool = False) -> Any:
    """The condition for the memories this one may read. Without an agent only the common ones, unless the caller is the orchestrator or the Overseer."""
    if everything or knows_all(agent):
        return true()
    parts = [MemoryNode.scope == "shared"] if shared or agent is None else []
    if agent is not None:
        parts.append(MemoryNode.agent_id.in_(circle(db, agent, task_id)))
    return or_(*parts)


def may_change(agent: Agent, node: MemoryNode, jobs: set[str]) -> bool:
    return knows_all(agent) or agent.id == node.agent_id or (node.provenance or {}).get("agent_id") == str(agent.id) or str(node.task_id) in jobs


def _keep_what_was(node: MemoryNode, agent: Agent, why: str) -> None:
    now = datetime.now(timezone.utc)
    was = {"title": node.label, "content": node.content, "scope": node.scope, "until": now.isoformat(), "by": agent.name, **({"why": why} if why else {})}
    node.provenance = {**(node.provenance or {}), "earlier": [*((node.provenance or {}).get("earlier") or []), was]}


def change(node: MemoryNode, agent: Agent, title: str = "", text: str = "", why: str = "") -> None:
    """What stood there before is kept with it. One that was let go of comes back."""
    _keep_what_was(node, agent, why)
    if node.scope == FORGOTTEN:
        node.scope, node.expires_at = (node.provenance or {}).get("scope") or "shared", None
    node.label = title.strip()[:240] or node.label
    if text.strip():
        node.content = {**(node.content or {}), next((k for k in ("summary", "fact", "output", "result", "text") if k in (node.content or {})), "summary"): text}


def forget(node: MemoryNode, agent: Agent, why: str = "") -> None:
    _keep_what_was(node, agent, why)
    node.provenance = {**node.provenance, "scope": node.scope}
    node.scope, node.expires_at = FORGOTTEN, datetime.now(timezone.utc) + BACK
