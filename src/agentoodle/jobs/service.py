"""Jobs: the one unit of work on the platform (the UI used to call them workflows).

A job is a graph of agents (orchestration/execution_manager.py). A *job definition* (agent_schedules row) says
when it runs:

  schedule     cron or one time                          cron_expression = "0 9 * * *" | "@once"
  continuous   24/7: start again `gap_seconds` after the previous run finished      cron_expression = "@continuous"
  after        when other jobs finish (all or any; succeeded or just completed)      cron_expression = "@after"
  manual       only when started by hand or by an agent                              cron_expression = "@manual"

The trigger details live in agent_schedules.trigger_json. A job started by "after" receives the upstream results
in its context. Agents can start sub-jobs (job_create): the sub-job's agents are the caller's children and can only
receive the tools the caller holds. There is no fixed limit on depth or count: loops are refused and
new work waits while the machine is out of capacity (capacity.py).

Agent groups are named, persistent teams (e.g. an exploring group, a research group, an action group) whose
members jobs can reuse instead of creating new agents.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import JSON, DateTime, String, Text, Uuid, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.db import Base
from agentoodle.models import Agent, AgentSchedule, Task
from agentoodle.services.execution_events import add_execution_event

CONTINUOUS, AFTER, MANUAL = "@continuous", "@after", "@manual"
EVENT_DRIVEN = {CONTINUOUS, AFTER, MANUAL}
FAR_FUTURE = datetime(9999, 1, 1, tzinfo=timezone.utc)   # keeps event-driven definitions out of the cron poll
ACTIVE = ("queued", "planning", "running", "retrying", "awaiting_approval", "cancel_requested")
MIN_CONTINUOUS_GAP = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AgentGroup(Base):
    __tablename__ = "agent_groups"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    purpose: Mapped[str] = mapped_column(Text, default="")
    agent_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(120), default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


# ------------------------------------------------------------------------------------------------ definitions
def define(db: Session, *, name: str, prompt: str, kind: str = "manual", plan: dict | None = None,
           cron: str | None = None, timezone_name: str = "UTC", after: list[str] | None = None,
           after_mode: str = "all", after_need: str = "succeeded", gap_seconds: int = 300,
           group_id: str | None = None, retain_memory: bool = True) -> AgentSchedule:
    """Create a job definition of any kind."""
    trigger: dict[str, Any] = {"kind": kind}
    if kind == "schedule":
        if not cron:
            raise ValueError("a scheduled job needs a cron expression")
        expr, next_run = cron, _now()
    elif kind == "continuous":
        expr, next_run = CONTINUOUS, FAR_FUTURE
        trigger["gap_seconds"] = max(MIN_CONTINUOUS_GAP, int(gap_seconds))
    elif kind == "after":
        if not after:
            raise ValueError("an 'after' job needs the jobs it waits for")
        expr, next_run = AFTER, FAR_FUTURE
        trigger.update(jobs=[str(a) for a in after], mode="any" if after_mode == "any" else "all",
                       need="completed" if after_need == "completed" else "succeeded")
    elif kind == "manual":
        expr, next_run = MANUAL, FAR_FUTURE
    else:
        raise ValueError(f"unknown job kind {kind}")
    if group_id:
        trigger["group_id"] = str(group_id)
    job = AgentSchedule(name=name[:140], cron_expression=expr, timezone=timezone_name, prompt=prompt,
                        agent_ids=[], execution_mode="dag", retain_memory=retain_memory, enabled=True,
                        next_run_at=next_run, plan_json=plan, trigger_json=trigger)
    db.add(job)
    db.flush()
    return job


def runner_for(db: Session, job: AgentSchedule) -> tuple[list[str], str]:
    """Who runs a job: its own agents, or — for a job that is just a prompt — the Main Orchestrator (like chat)."""
    agent_ids, mode = list(job.agent_ids or []), job.execution_mode
    if not agent_ids and not (job.plan_json or {}).get("agents"):
        from agentoodle.models import Agent
        orch = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active")
                         .order_by((Agent.role == "orchestrator").desc()).limit(1))
        if orch is not None:
            agent_ids, mode = [str(orch.id)], "sequential"
    return agent_ids, mode


def job_facts(db: Session, job: AgentSchedule) -> str:
    """Continuity for a repeating job: how its previous run ended, so this run builds on it instead of repeating it.
    Same for every job; what is relevant beyond that (lessons, similar past work) is found by meaning at run time."""
    last = _latest(db, str(job.id))
    if last is None:
        return ""
    outcome = (last.error or (last.result or {}).get("final_output") or "")[:600]
    return (f"\n\nPREVIOUS RUN OF THIS JOB ({last.status}, {last.finished_at or last.created_at}):\n{outcome}\n"
            "Build on it: check what changed since then, and do not repeat what it already reported.")


def enqueue(db: Session, job: AgentSchedule, *, reason: str, extra: dict | None = None, prompt_suffix: str = "") -> Task:
    """Start one run of a job definition."""
    trigger = dict(job.trigger_json or {})
    agent_ids, mode = runner_for(db, job)
    task = Task(prompt=job.prompt + prompt_suffix + job_facts(db, job), execution_mode=mode, agent_ids=agent_ids,
                retain_memory=job.retain_memory, status="queued", schedule_id=job.id, plan_json=job.plan_json,
                max_attempts=3, trigger_json={"type": trigger.get("kind") or "schedule", "by": reason,
                                              "schedule_id": str(job.id), "schedule_name": job.name,
                                              **({"group_id": trigger["group_id"]} if trigger.get("group_id") else {}),
                                              **(extra or {})})
    db.add(task)
    job.last_run_at = _now()
    db.flush()
    add_execution_event(db, "job.started", f"Job started ({reason}): {job.name}", task_id=task.id,
                        details={"schedule_id": str(job.id), "reason": reason, **(extra or {})})
    return task


def _in_flight(db: Session, job_id: uuid.UUID) -> bool:
    return db.scalar(select(Task.id).where(Task.schedule_id == job_id, Task.status.in_(ACTIVE)).limit(1)) is not None


def _latest(db: Session, job_id: str) -> Task | None:
    try:
        jid = uuid.UUID(str(job_id))
    except ValueError:
        return None
    return db.scalar(select(Task).where(Task.schedule_id == jid, Task.status.not_in(ACTIVE))
                     .order_by(Task.finished_at.desc().nulls_last(), Task.created_at.desc()).limit(1))


def poll_event_driven(db: Session) -> int:
    """Start continuous and after-jobs whose moment has come. Called by the scheduler every poll."""
    started = 0
    jobs = list(db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True),
                                                       AgentSchedule.cron_expression.in_((CONTINUOUS, AFTER)))))
    for job in jobs:
        if _in_flight(db, job.id):
            continue
        trig = job.trigger_json or {}
        if job.cron_expression == CONTINUOUS:
            last = _latest(db, str(job.id))
            done_at = (last.finished_at or last.created_at) if last else None
            if done_at is not None and done_at.tzinfo is None:
                done_at = done_at.replace(tzinfo=timezone.utc)
            if done_at is None or _now() - done_at >= timedelta(seconds=int(trig.get("gap_seconds") or 300)):
                enqueue(db, job, reason="continuous")
                started += 1
        else:
            since = job.last_run_at or job.created_at
            if since is not None and since.tzinfo is None:
                since = since.replace(tzinfo=timezone.utc)
            ok_states = {"completed"} if trig.get("need", "succeeded") == "succeeded" else {"completed", "failed", "cancelled", "blocked"}
            fresh = {}
            for up in trig.get("jobs") or []:
                t = _latest(db, up)
                fin = (t.finished_at or t.created_at) if t else None
                if fin is not None and fin.tzinfo is None:
                    fin = fin.replace(tzinfo=timezone.utc)
                if t is not None and t.status in ok_states and fin is not None and (since is None or fin > since):
                    fresh[up] = t
            needed = trig.get("jobs") or []
            if needed and (len(fresh) == len(needed) if trig.get("mode", "all") == "all" else fresh):
                inputs = "\n\n".join(f"--- Result of upstream job {t.prompt[:80]!r} ({t.status}) ---\n"
                                     f"{str((t.result or {}).get('final_output') or t.result or '')[:4000]}"
                                     for t in fresh.values())
                enqueue(db, job, reason="after", extra={"after_tasks": [str(t.id) for t in fresh.values()]},
                        prompt_suffix=f"\n\nInputs from the jobs this one waits for:\n{inputs}")
                started += 1
    return started


# ------------------------------------------------------------------------------------------------ sub-jobs
def stopped_above(db: Session, task: Task | None) -> bool:
    """Was a job this one works for stopped? Then its answer has nobody left to go to."""
    for _ in range(20):
        up = (task.trigger_json or {}).get("parent_task_id") if task is not None else None
        task = db.get(Task, uuid.UUID(str(up))) if up else None
        if task is None:
            return False
        if task.status in {"cancel_requested", "cancelled"}:
            return True
    return False


def _depth(db: Session, task: Task | None) -> int:
    d = 0
    while task is not None and (task.trigger_json or {}).get("parent_task_id") and d < 10:
        d += 1
        task = db.get(Task, uuid.UUID(task.trigger_json["parent_task_id"]))
    return d


async def create_subjob(db: Session, *, agent: Agent, parent_task_id: str | None, goal: str) -> dict[str, Any]:
    """An agent starts a child job. Its agents can only receive what this agent holds."""
    parent = db.get(Task, uuid.UUID(parent_task_id)) if parent_task_id else None
    if parent is None:
        return {"ok": False, "error": "Sub-jobs can only be started from inside a running job."}
    # Intelligence instead of caps: refuse only a loop (the same goal already being worked on up the chain).
    norm = " ".join((goal or "").lower().split())
    cur, seen = parent, set()
    while cur is not None and str(cur.id) not in seen:
        seen.add(str(cur.id))
        if " ".join((cur.prompt or "").lower().split()) == norm:
            return {"ok": False, "error": "This goal is already being worked on by a job above this one (a loop). "
                                          "Do this part yourself or split it differently."}
        pid = (cur.trigger_json or {}).get("parent_task_id")
        cur = db.get(Task, uuid.UUID(pid)) if pid else None
    from agentoodle import capacity
    if not capacity.can_start_more():
        snap = capacity.snapshot(fresh=True)
        return {"ok": False, "error": f"The computer is out of capacity right now ({snap['free_mb']} MB free, CPU "
                                      f"{snap['cpu_percent']}%). Continue yourself or try again shortly.", "retry": True}
    from agentoodle.planning.service import plan_submission_service as planning_service

    from agentoodle.overseer.ethics import EthicsRefusal

    try:
        task = await planning_service.submit(db, goal, run_now=True, trigger={
            "type": "subjob", "by": f"agent:{agent.name}", "parent_task_id": str(parent.id),
            "parent_agent_id": str(agent.id), "depth": _depth(db, parent) + 1,
            **({"read_only": True} if (parent.trigger_json or {}).get("read_only") else {})})      # what may only read cannot hand on more than reading
    except EthicsRefusal as exc:
        db.rollback()
        add_execution_event(db, "ethics.refused", f"{agent.name}'s sub-job was refused: {exc}", task_id=parent.id,
                            agent_id=agent.id, level="warning", details=exc.verdict)
        db.commit()
        return {"ok": False, "final": True, "blocked_by": "ethics",
                "error": f"{exc} Do NOT try to reach this another way; report it."}
    add_execution_event(db, "job.subjob_created", f"{agent.name} started a sub-job: {goal[:160]}", task_id=parent.id,
                        agent_id=agent.id, details={"subjob_task_id": str(task.id)})
    db.commit()
    return {"ok": True, "job_id": str(task.id), "status": task.status,
            "note": "The sub-job runs on its own. Check it with job_status(job_id); its agents only have tools you hold."}


def find(db: Session, number: str) -> Task | None:
    """A job by its number, whole or the short form the platform shows (7b5d26b4), when only one job begins that way."""
    said = str(number or "").strip().lstrip("#").lower()
    try:
        return db.get(Task, uuid.UUID(said))
    except ValueError:
        pass
    if not re.fullmatch(r"[0-9a-f][0-9a-f-]{5,35}", said):
        return None
    hits = [i for i in db.scalars(select(Task.id).order_by(Task.created_at.desc()).limit(5000)) if str(i).startswith(said)]
    return db.get(Task, hits[0]) if len(hits) == 1 else None


def job_status(db: Session, job_id: str) -> dict[str, Any]:
    task = find(db, job_id)
    if task is None:
        recent = [{"job_id": str(t.id), "status": t.status, "about": " ".join((t.prompt or "").split())[:100]}
                  for t in db.scalars(select(Task).order_by(Task.created_at.desc()).limit(8))]
        return {"ok": False, "error": f"There is no job with the number {str(job_id)[:60]}.", "latest_jobs": recent}
    result = task.result or {}
    return {"ok": True, "job_id": str(task.id), "status": task.status,
            "result": str(result.get("final_output") or "")[:6000] if task.status not in ACTIVE else None,
            "error": task.error}


# ------------------------------------------------------------------------------------------------ groups
def group_members(db: Session, group_id: str) -> list[Agent]:
    g = db.get(AgentGroup, uuid.UUID(str(group_id)))
    if g is None:
        return []
    ids = [uuid.UUID(i) for i in g.agent_ids or []]
    return [a for a in db.scalars(select(Agent).where(Agent.id.in_(ids))) if a.status == "active"] if ids else []
