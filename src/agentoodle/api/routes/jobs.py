"""Jobs API: job definitions of every kind (scheduled, continuous 24/7, after other jobs, manual), their runs,
sub-jobs, and agent groups."""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.api.routes.executions import TRIGGER_LABELS
from agentoodle.db import get_db
from agentoodle.jobs import service as jobs
from agentoodle.models import Agent, AgentSchedule, Task
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/jobs", tags=["jobs"], dependencies=[Depends(require_api_key)])


class JobIn(BaseModel):
    name: str
    prompt: str
    kind: str = Field(default="manual", pattern="^(manual|schedule|continuous|after|watch)$")
    watch: dict = Field(default_factory=dict)      # one of repository, address, path, app, tool (jobs/watch.py)
    once: bool = False
    as_it_is: bool = False                         # a watch tells each change itself, at once, without an agent
    cron: str | None = None
    timezone: str = "UTC"
    after: list[str] = Field(default_factory=list)
    after_mode: str = "all"
    after_need: str = "succeeded"
    gap_seconds: int = 300
    group_id: str | None = None
    plan_now: bool = True       # plan the agents once now (reused by every run); False = plan on each run


class GroupIn(BaseModel):
    name: str
    purpose: str = ""
    agent_ids: list[str] = Field(default_factory=list)


def _kind(job: AgentSchedule) -> str:
    return (job.trigger_json or {}).get("kind") or ("schedule" if job.execution_mode != "notify" else "reminder")


def _runs(db: Session, job_id, limit=10) -> list[dict]:
    return [{"id": str(t.id), "status": t.status, "created_at": t.created_at.isoformat() if t.created_at else None,
             "finished_at": t.finished_at.isoformat() if t.finished_at else None}
            for t in db.scalars(select(Task).where(Task.schedule_id == job_id).order_by(Task.created_at.desc()).limit(limit))]


@router.get("/board")
def the_board(hours: int = 24, db: Session = Depends(get_db)):
    """The Jobs page: every card with the column it stands in, and how the last hours went."""
    from agentoodle.jobs import board
    from agentoodle.services import held

    return held.answer(db, ("board", hours), lambda: board.board(db, hours), also=board.mark(db))


@router.get("/search")
def search(q: str, db: Session = Depends(get_db)):
    from agentoodle.jobs import board

    return board.search(db, q)


@router.get("/card/{number}")
def card(number: str, db: Session = Depends(get_db)):
    from agentoodle.jobs import board

    if (found := board.open_card(db, number)) is None:
        raise HTTPException(404, "This job is not there any more")
    return found


@router.get("")
def list_jobs(db: Session = Depends(get_db)):
    defs = list(db.scalars(select(AgentSchedule).where(AgentSchedule.execution_mode != "notify")
                           .order_by(AgentSchedule.created_at.desc()).limit(300)))
    names = {str(d.id): d.name for d in defs}
    return {
        "definitions": [{
            "id": str(d.id), "name": d.name, "kind": _kind(d), "enabled": d.enabled, "prompt": d.prompt[:500],
            "cron": d.cron_expression if not d.cron_expression.startswith("@") or d.cron_expression == "@once" else None,
            "next_run_at": d.next_run_at.isoformat() if d.next_run_at and d.next_run_at.year < 9000 else None,
            "trigger": d.trigger_json or {}, "after_names": [names.get(j, j) for j in (d.trigger_json or {}).get("jobs", [])],
            "runs": _runs(db, d.id, 5)} for d in defs],
        "recent_runs": [{"id": str(t.id), "prompt": t.prompt[:200], "status": t.status,
                         "trigger": TRIGGER_LABELS.get((t.trigger_json or {}).get("type"), (t.trigger_json or {}).get("type")),
                         "parent_task_id": (t.trigger_json or {}).get("parent_task_id"),
                         "schedule_id": str(t.schedule_id) if t.schedule_id else None,
                         "created_at": t.created_at.isoformat() if t.created_at else None}
                        for t in db.scalars(select(Task).order_by(Task.created_at.desc()).limit(100))],
    }


@router.post("")
async def create_job(body: JobIn, db: Session = Depends(get_db)):
    try:
        job = jobs.define(db, name=body.name, prompt=body.prompt, kind=body.kind, cron=body.cron,
                          timezone_name=body.timezone, after=body.after, after_mode=body.after_mode,
                          after_need=body.after_need, gap_seconds=body.gap_seconds, group_id=body.group_id, watch=body.watch, once=body.once, as_it_is=body.as_it_is)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    db.commit()
    return {"id": str(job.id), "kind": body.kind}


@router.post("/{job_id}/run")
def run_now(job_id: UUID, db: Session = Depends(get_db)):
    job = db.get(AgentSchedule, job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    task = jobs.enqueue(db, job, reason="manual")
    db.commit()
    return {"task_id": str(task.id)}


@router.post("/{job_id}/enabled")
def set_enabled(job_id: UUID, enabled: bool, db: Session = Depends(get_db)):
    job = db.get(AgentSchedule, job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    job.enabled = enabled
    db.commit()
    return {"enabled": job.enabled}


@router.get("/{task_id}/tree")
def job_tree(task_id: UUID, db: Session = Depends(get_db)):
    """A run with its sub-jobs (and theirs), for the nested view."""
    def node(t: Task, depth: int) -> dict:
        kids = db.scalars(select(Task).where(Task.trigger_json["parent_task_id"].as_string() == str(t.id)).order_by(Task.created_at)) if depth < 4 else []
        return {"id": str(t.id), "prompt": t.prompt[:200], "status": t.status, "children": [node(c, depth + 1) for c in kids]}
    t = db.get(Task, task_id)
    if t is None:
        raise HTTPException(404, "run not found")
    return node(t, 0)


# ------------------------------------------------------------------------------------------------ groups
@router.get("/groups/all")
def list_groups(db: Session = Depends(get_db)):
    out = []
    for g in db.scalars(select(jobs.AgentGroup).order_by(jobs.AgentGroup.created_at.desc())):
        members = jobs.group_members(db, str(g.id))
        out.append({"id": str(g.id), "name": g.name, "purpose": g.purpose,
                    "members": [{"id": str(a.id), "name": a.name, "role": a.role} for a in members]})
    return out


@router.post("/groups")
def create_group(body: GroupIn, db: Session = Depends(get_db)):
    ids = [str(a.id) for a in db.scalars(select(Agent).where(Agent.id.in_([UUID(i) for i in body.agent_ids])))] if body.agent_ids else []
    g = jobs.AgentGroup(name=body.name[:120], purpose=body.purpose, agent_ids=ids)
    db.add(g)
    db.commit()
    return {"id": str(g.id), "members": ids}


@router.delete("/groups/{group_id}")
def delete_group(group_id: UUID, db: Session = Depends(get_db)):
    g = db.get(jobs.AgentGroup, group_id)
    if g is None:
        raise HTTPException(404, "group not found")
    db.delete(g)
    db.commit()
    return {"deleted": str(group_id)}
