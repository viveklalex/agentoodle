"""Keep a job running when an agent it was planned with is gone.

Jobs can live for months (schedules, 24/7 and triggered jobs), and agents come and go meanwhile: the owner deletes
one, a task-scoped agent is cleaned up, or an older plan names an agent that never became active. Failing the job
(and retrying it three times with the same missing agent) throws the work away. Instead, each missing step is given
to the active agent whose purpose is closest IN MEANING to what that step has to do (embeddings; no name or keyword
matching), and the job, and its schedule, are re-pointed at it so later runs do not repeat the search.

Two things are never worked around:
- an agent that the owner or the Overseer STOPPED (paused, suspended, quarantined, revoked). A stop is a decision
  about that work; handing the step to another agent would undo it. The job stops with a message that says so.
- permissions: the replacement runs with ITS OWN grants. Nothing the missing agent held is transferred.
"""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from agentoodle.models import Agent, AgentSchedule, Task
from agentoodle.services.execution_events import add_execution_event

# Statuses set by a stop power (owner, parent agent or Overseer). Those agents are never replaced.
STOPPED_STATUSES = {"paused", "suspended", "quarantined", "revoked", "stopped", "disabled"}


class AgentsUnavailable(RuntimeError):
    """The job cannot run with the agents it has, and retrying would not change that."""

    retryable = False


def _need_text(node: dict[str, Any] | None, old: Agent | None, prompt: str) -> str:
    """What the missing step has to do, in words: the plan's step first, then the old agent's purpose, then the job."""
    parts: list[str] = []
    if node:
        parts += [str(node.get("name") or ""), str(node.get("role") or ""), str(node.get("description") or "")]
    if old is not None:
        parts += [old.name, old.role, old.description or ""]
    text = " — ".join(p for p in parts if p.strip())
    return text or prompt


def _agent_item(agent: Agent) -> dict[str, Any]:
    return {"name": agent.name, "description": f"{agent.role}. {agent.description or ''} {(agent.system_prompt or '')[:300]}"}


def choose_replacement(need: str, candidates: list[Agent], avoid: set[UUID]) -> Agent | None:
    """The candidate closest in meaning to `need`. Agents already doing other steps of this job are used only when no
    other candidate exists. Without an embedding model, the general system orchestrator takes the step."""
    from agentoodle.tools import semantic

    if not candidates:
        return None
    pool = [a for a in candidates if a.id not in avoid] or candidates
    ranked = semantic.rank(need, [_agent_item(a) for a in pool])
    by_name = {a.name: a for a in pool}
    if ranked and ranked[0][1] > 0:
        return by_name[ranked[0][0]["name"]]
    # No meaning signal: the generalist is the honest choice; never a specialist picked at random.
    return next((a for a in pool if a.is_system), None) or next((a for a in candidates if a.is_system), None) or pool[0]


def resolve_task_agents(db: Session, task: Task) -> list[Agent]:
    """The job's agents in order, with missing ones replaced. Updates task (and its schedule) when anything changed."""
    agent_ids = [UUID(str(value)) for value in (task.agent_ids or [])]
    rows = {a.id: a for a in db.scalars(select(Agent).where(Agent.id.in_(agent_ids)))} if agent_ids else {}
    stopped = [rows[i] for i in agent_ids if i in rows and rows[i].status in STOPPED_STATUSES]
    if stopped:
        names = ", ".join(f"{a.name} ({a.status})" for a in stopped)
        raise AgentsUnavailable(
            f"This job uses agents that were stopped: {names}. A stop is not worked around by giving the work to "
            "another agent. Resume the agent on the Agents page, or ask again to plan the job with other agents.")
    missing = [i for i in agent_ids if i not in rows or rows[i].status != "active"]
    if not missing:
        return [rows[i] for i in agent_ids]

    plan = dict(task.plan_json or {})
    nodes = list(plan.get("agents") or [])
    id_map = dict(plan.get("agent_id_map") or {})
    node_for: dict[str, dict[str, Any]] = {}
    for node in nodes:
        aid = str(node.get("agent_id") or id_map.get(node.get("key"), ""))
        node_for.setdefault(aid, node)

    candidates = list(db.scalars(select(Agent).where(Agent.status == "active").order_by(Agent.created_at)))
    in_use = {i for i in agent_ids if i not in missing}
    swaps: dict[UUID, Agent] = {}
    for old_id in missing:
        old = rows.get(old_id)
        need = _need_text(node_for.get(str(old_id)), old, task.prompt)
        new = choose_replacement(need, candidates, in_use)
        if new is None:
            raise AgentsUnavailable("No active agent is available to run this job. Create or resume an agent, then run it again.")
        swaps[old_id] = new
        in_use.add(new.id)
        add_execution_event(db, "agent.substituted",
                            f"{old.name if old else 'A deleted agent'} is not available ({old.status if old else 'deleted'}); "
                            f"{new.name} takes over its step with its own permissions",
                            task_id=task.id, agent_id=new.id, level="warning",
                            details={"missing_agent_id": str(old_id), "missing_status": old.status if old else "deleted",
                                     "replacement_agent_id": str(new.id), "need": need[:300]})

    def remap(value: Any) -> str:
        key = UUID(str(value)) if value else None
        return str(swaps[key].id) if key in swaps else str(value)

    ordered: list[Agent] = []
    for i in agent_ids:
        agent = swaps.get(i) or rows[i]
        if agent not in ordered:
            ordered.append(agent)
    task.agent_ids = [str(a.id) for a in ordered]
    if nodes:
        plan["agents"] = [{**n, "agent_id": remap(n.get("agent_id") or id_map.get(n.get("key"), ""))} for n in nodes]
        plan["agent_id_map"] = {k: remap(v) for k, v in id_map.items()}
        task.plan_json = plan
        flag_modified(task, "plan_json")
    if task.schedule_id:
        # Later runs of the same schedule start from the working agents instead of searching again.
        schedule = db.get(AgentSchedule, task.schedule_id)
        if schedule is not None:
            schedule.agent_ids = list(task.agent_ids)
            if nodes:
                schedule.plan_json = dict(task.plan_json)
                flag_modified(schedule, "plan_json")
    db.flush()
    return ordered
