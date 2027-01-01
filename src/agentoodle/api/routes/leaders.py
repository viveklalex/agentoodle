"""The leaders of jobs: who is there, what each one's workspace shows, and talking to one beside its work."""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.jobs import team, updates
from agentoodle.models import ApprovalRequest, ExecutionEvent, Task
from agentoodle.overseer import lead, leaders
from agentoodle.security import require_api_key
from agentoodle.timeutil import iso
from agentoodle.voice import identity
from agentoodle.voice.models import LeaderWord

router = APIRouter(prefix="/api/v1/leaders", tags=["leaders"], dependencies=[Depends(require_api_key)])
SHOWN = ("task.started", "job.leader", "job.plan", "job.told", "job.heard", "job.update", "agent.started", "agent.completed", "agent.failed", "approval.pending", "hitl.requested", "task.paused", "task.resumed", "task.completed", "task.failed",
         "task.cancelled", "helper.told", "voice.spoken")


def _card(db: Session, j: dict, task: Task) -> dict:
    who = identity.of(db, leaders.led_by(db, task))
    return {"task_id": j["id"], "title": j["job"], "state": j["state"], "minutes": j.get("minutes") or 0, "now": j["now"], "waits_for_you": j.get("waits_for_the_person") or [],
            "helpers": [{k: h[k] for k in ("name", "state", "does", "under")} for h in j["helpers"]], "who": {k: who.get(k) for k in ("key", "name", "role", "hue", "tone")} if who["key"] != "overseer" else None}


@router.get("")
def meeting(db: Session = Depends(get_db)):
    """Who is at the table: the Overseer, and the leader of every job the person has under way."""
    me = identity.overseer(db)
    there = [_card(db, j, db.get(Task, UUID(j["id"]))) for j in lead.under_way(db) if j["theirs"]]
    busy = {c["who"]["key"] for c in there if c["who"]}
    free = [{k: i.get(k) for k in ("key", "name", "role", "hue", "tone", "description")} for a in leaders.all_of(db) if str(a.id) not in busy and (i := identity.of(db, a))]
    last = {}
    for t in db.scalars(select(Task).where(Task.status.in_(team.OVER)).order_by(Task.finished_at.desc()).limit(200)):
        if (n := (t.trigger_json or {}).get("led_by")) and n not in last:
            last[n] = {"task_id": str(t.id), "title": team.title(t), "state": team.STATES.get(t.status, t.status), "at": iso(t.finished_at)}
    db.commit()
    return {"overseer": {k: me.get(k) for k in ("key", "name", "hue", "tone")}, "leaders": there, "free": [{**f, "last": last.get(f["key"])} for f in free]}


def _task(db: Session, task_id: UUID) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(404, "There is no such job.")
    return task


@router.get("/{task_id}")
def workspace(task_id: UUID, db: Session = Depends(get_db)):
    """Everything of one job in one place: its leader, its helpers, its plan with every earlier version, what happened, what was said, what it brought."""
    task = _task(db, task_id)
    agent, its, s = leaders.led_by(db, task), team.of(db, [task])[task.id], updates.state(db, task)
    who = identity.of(db, agent)
    events = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type.in_(SHOWN)).order_by(ExecutionEvent.created_at, ExecutionEvent.id)))
    files = []
    try:
        from agentoodle.api.routes.deliveries import get_delivery

        files = (get_delivery(task_id, db) or {}).get("files") or []
    except Exception:  # noqa: BLE001 - it has brought nothing yet
        db.rollback()
    out = {"task_id": str(task.id), "title": its["title"], "asked": task.prompt, "state": its["leader"]["state"], "status": task.status, "over": task.status in team.OVER, "started": iso(s["started"]), "finished": iso(task.finished_at),
           "steps": s["steps"], "now": s["now"] if task.status == "running" else "", "waits_for_you": s["waiting_for_you"],
           "who": {**{k: who.get(k) for k in ("key", "name", "role", "description", "tone", "personality", "hue")}, "sound": identity.sound(db, who)},
           "helpers": its["helpers"], "plan": leaders.versions(db, task), "said": leaders.words(db, task_id), "result": (task.result or {}).get("final_output") or "", "error": task.error or "", "files": files,
           "approvals": [{"id": str(a.id), "what": a.resource_name, "status": a.status, "at": iso(a.created_at)} for a in db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id).order_by(ApprovalRequest.created_at))],
           "happened": [{"kind": e.event_type, "text": e.message, "at": iso(e.created_at), "level": e.level, "what": str((e.details or {}).get("text") or (e.details or {}).get("task") or "")} for e in events]}
    db.commit()
    return out


class Said(BaseModel):
    text: str = Field(min_length=1)
    spoken: bool = False


@router.post("/{task_id}/talk")
async def talk(task_id: UUID, payload: Said):
    """Say something to the leader of a job: ask how far it is, change or add something, pause, go on or stop it. It answers beside its work."""
    from agentoodle.activities import ask

    try:
        return await leaders.talk(task_id, payload.text.strip(), payload.spoken, ask)
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc


@router.delete("/{task_id}/words")
def forget(task_id: UUID, db: Session = Depends(get_db)):
    """Delete what was said with the leader of this job, for good. The work and its record stay."""
    n = db.execute(delete(LeaderWord).where(LeaderWord.task_id == task_id)).rowcount
    db.commit()
    return {"deleted": n}
