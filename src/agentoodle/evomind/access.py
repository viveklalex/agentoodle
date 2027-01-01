"""Who reads and who changes which memory (owner's rule, 2026-12-25).

The main agent and the Overseer read everything: every agent's memory and every job as it went. Any other agent reads the common memory, all of its
own, and that of the agents its work is tied to: those it builds on and those that build on it, who gave it its part and whom it gave one.
Since 2027-01-01 (the owner's rule on leaders): who leads a job reads all of its own helpers and nothing of another leader, but where it was given that (`sees`), and then that one's
helpers as well. What the platform writes down of a job by itself (the job, its results, failures, files: OF_A_JOB) is read by whoever may see that job. Who helps on a part sees its own work, the common memory and what its leader hands it, also where it works with the main agent's tools.
It changes and forgets what it wrote itself and what this job or an earlier run of it wrote; the main agent any of it.
What came out of a connected app (scope owner_private, with the namespace of the app) is read through that app's own tools, by whom the person gave it to.
"""
from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import String, cast, or_, select, true
from sqlalchemy.orm import Session

from agentoodle.evomind.contracts import utcnow
from agentoodle.evomind.storage import EvoAssertion
from agentoodle.models import Agent, AgentPermission, ExecutionEvent, Task

SHARED = ("project", "collective")
OF_A_JOB = ("job", "result", "failure", "artifact")          # stood in the common memory, where an agent read the results of another it had no access to (2027-01-01); lessons and what was told to all stay common
SEES = "agent"                     # the kind of permission with which one leader reads another
PRIVATE = "agent_private"
FORGOTTEN = "revoked"              # the status of a memory an agent let go of: nobody finds it, it can come back until it is cleared away
BACK = timedelta(days=30)


def alive() -> Any:
    return or_(EvoAssertion.valid_to.is_(None), EvoAssertion.valid_to > utcnow()) & (EvoAssertion.status == "validated")


@dataclass(frozen=True)
class Helper:
    key: str
    name: str
    itself: bool                   # an agent the person keeps, with a memory of its own; else one made for the part, which works under the number of its leader


HELPER: ContextVar[Helper | None] = ContextVar("helper", default=None)


@contextmanager
def as_helper(key: str, name: str, itself: bool) -> Iterator[None]:
    """What runs in here is done by a helper, not by the leader whose tools it uses."""
    token = HELPER.set(Helper(key, name, itself))
    try:
        yield
    finally:
        HELPER.reset(token)


def knows_all(agent: Agent | None) -> bool:
    return agent is not None and bool(getattr(agent, "is_system", False)) and HELPER.get() is None


def who(agent: Agent | None) -> str:
    """The name the one who asks goes by: "all", the number of an agent, a helper, or nobody."""
    if knows_all(agent):
        return "all"
    h = HELPER.get()
    return f"helper:{h.key}" if h is not None and not h.itself else str(agent.id) if agent is not None else ""


def led_by(db: Session, leaders: set[str]) -> set[str]:
    """Agents with a memory of their own who helped one of these, and who helped them."""
    seen, todo = set(), set(leaders)
    while todo:
        rows = db.scalars(select(ExecutionEvent.details["helper_agent_id"].as_string()).where(ExecutionEvent.event_type == "agent.started", ExecutionEvent.agent_id.in_([uuid.UUID(i) for i in todo])).distinct())
        todo = {i for i in rows if i} - seen - leaders
        seen |= todo
    return seen


def given_to_see(db: Session, agent: Agent) -> set[str]:
    """Other leaders whose work it was allowed to read."""
    now = utcnow()
    return set(db.scalars(select(AgentPermission.resource_name).where(AgentPermission.agent_id == agent.id, AgentPermission.resource_type == SEES, AgentPermission.status == "active",
                                                                      or_(AgentPermission.expires_at.is_(None), AgentPermission.expires_at > now))))


def sees_job(db: Session, agent: Agent | None, task: Task, here: Any = None) -> bool:
    """May it open this job with all its steps? A leader those it or its helpers led and those of whom it may see; a helper those it led itself, not the one it helps on."""
    if knows_all(agent):
        return True
    h = HELPER.get()
    if agent is None or h is not None and (not h.itself or str(task.id) == str(here or "")):
        return False
    return bool({str(i) for i in task.agent_ids or []} & ({str(agent.id)} if h is not None else circle(db, agent, None)))


def _reach(ties: dict[str, set[str]], start: set[str]) -> set[str]:
    seen, todo = set(start), list(start)
    while todo:
        for k in ties.get(todo.pop(), set()) - seen:
            seen.add(k)
            todo.append(k)
    return seen


def circle(db: Session, agent: Agent, task_id: Any) -> set[str]:
    """The agent and those its work in this job is tied to."""
    if (h := HELPER.get()) is not None:
        return {str(agent.id)} if h.itself else set()
    near = {str(agent.id), *(given := given_to_see(db, agent))}
    near |= led_by(db, {str(agent.id), *given})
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
    if agent is None:
        return EvoAssertion.scope.in_(SHARED)
    near = circle(db, agent, task_id)
    parts = [(EvoAssertion.scope == PRIVATE) & EvoAssertion.agent_id.in_(near)]
    if shared:
        theirs = [str(i) for i in db.scalars(select(Task.id).where(or_(*(cast(Task.agent_ids, String).contains(a) for a in sorted(near)))))] if near else []
        if task_id and HELPER.get() is None:
            theirs.append(str(task_id))
        parts.append(EvoAssertion.scope.in_(SHARED) & or_(EvoAssertion.kind.not_in(OF_A_JOB), EvoAssertion.agent_id.in_(near), EvoAssertion.task_id.in_(theirs)))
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
