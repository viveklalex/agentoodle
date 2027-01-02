"""Who works on a job: the Overseer over all of them, one leader for each job, and the leader's helpers, some of whom lead helpers of their own.

Read from what the job wrote down itself (agent.started, job.board), so that it cannot say anything else than what was. A leader is the agent the job was given to; where that is the main agent,
it leads this one job in the Overseer's name, and is called by what it leads (`lead_as`, its own words, as soon as it has said them)."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.timeutil import iso as _iso

OVERSEER = "Overseer"
STATES = {"queued": "waiting", "running": "at work", "retrying": "at work", "planning": "at work", "cancel_requested": "stopping", "awaiting_approval": "waiting for you", "needs_configuration": "waiting for you", "blocked": "paused",
          "completed": "done", "failed": "failed", "cancelled": "stopped", "scheduled": "waiting"}
OVER = ("completed", "failed", "cancelled")


def _short(text: Any, n: int = 60) -> str:
    said = " ".join(str(text or "").split())
    return said if len(said) <= n else said[:n - 1].rsplit(" ", 1)[0] + "…"


def title(task: Task) -> str:
    """What a job is called: the leader's own words for it, the name of its plan, or how the request begins."""
    trigger = task.trigger_json or {}
    return str(trigger.get("lead_as") or trigger.get("schedule_name") or ((task.plan_json or {}).get("job") or {}).get("title") or _short(task.prompt))


def name_it(db: Session, task_id: UUID, lead_as: Any) -> None:
    """The leader says in a few words what it leads."""
    said = _short(lead_as, 60)
    task = db.get(Task, task_id, with_for_update=True)
    if said and task is not None and (task.trigger_json or {}).get("lead_as") != said:
        task.trigger_json = {**(task.trigger_json or {}), "lead_as": said}


def of(db: Session, tasks: list[Task]) -> dict[UUID, dict[str, Any]]:
    """For each job {title, leader, helpers}. `level` of a helper: 1 under the leader, 2 under a helper who leads."""
    if not tasks:
        return {}
    chosen = {t.id: next((UUID(str(a)) for a in t.agent_ids or [] if a), None) for t in tasks}
    named = {t.id: UUID(str(n)) for t in tasks if (n := (t.trigger_json or {}).get("led_by"))}           # who was put over it (overseer/leaders.py)
    agents = {a.id: a for a in db.scalars(select(Agent).where(Agent.id.in_({*(a for a in chosen.values() if a), *named.values()})))}
    out: dict[UUID, dict[str, Any]] = {}
    for t in tasks:
        a = agents.get(chosen[t.id]) if chosen[t.id] else None
        own = a is not None and not a.is_system
        over = None if own else agents.get(named.get(t.id))
        out[t.id] = {"title": title(t), "helpers": {},
                     "leader": {"name": a.name if own else over.name if over else f"Leader of {title(t)}", "agent_id": str((over or a).id) if (over or a) is not None else None, "for_the_overseer": not own, "state": STATES.get(t.status, t.status)}}
    for job, kind, at, d in db.execute(select(ExecutionEvent.task_id, ExecutionEvent.event_type, ExecutionEvent.created_at, ExecutionEvent.details)
                                       .where(ExecutionEvent.task_id.in_(list(out)), ExecutionEvent.event_type.in_(("agent.started", "agent.completed", "agent.failed", "job.board"))).order_by(ExecutionEvent.created_at, ExecutionEvent.id)):
        d, team = d or {}, out[job]["helpers"]
        name = d.get("helper_name") or d.get("by")
        key = d.get("key") or name
        if kind == "agent.started" and d.get("role") == "helper" and key:
            team[key] = {"key": key, "name": name, "leader": d.get("leader"), "agent_id": d.get("helper_agent_id") or None, "position": d.get("position") or "", "what": str(d.get("task") or ""), "state": "at work", "since": _iso(at), "last": _iso(at)}
        elif d.get("state") and key and key not in team:             # it waits for what others find
            team[key] = {"key": key, "name": name, "leader": d.get("leader"), "agent_id": None, "what": str(d.get("what") or ""), "state": d["state"], "since": _iso(at), "last": _iso(at)}
        elif key in team:
            team[key].update(last=_iso(at), **({"state": d["state"]} if d.get("state") else {"state": "done"} if kind == "agent.completed" else {"state": "failed"} if kind == "agent.failed" else {}))
    for t in tasks:
        team = out[t.id]["helpers"]
        for h in team.values():
            above = team.get(h["leader"])
            h["level"], h["under"] = (2, above["name"]) if above else (1, out[t.id]["leader"]["name"])
            if t.status in OVER and h["state"] in ("at work", "waiting"):              # the job ended over it
                h["state"] = "stopped"
        top = [h for h in team.values() if h["level"] == 1]
        out[t.id]["helpers"] = [x for h in top for x in (h, *(b for b in team.values() if b["leader"] == h["key"]))]
    return out


def rows(team: dict[str, Any]) -> list[dict[str, Any]]:
    """From the Overseer down, one line for each, for a page."""
    lead = team["leader"]
    return [{"name": OVERSEER, "level": 0, "state": "", "note": "leads all jobs"}, {"name": lead["name"], "level": 1, "state": lead["state"], "note": "leads this job"},
            *({"name": h["name"], "position": h.get("position", ""), "level": h["level"] + 1, "state": h["state"], "note": _short(h["what"].strip().split("\n")[0], 110), "last": h["last"]} for h in team["helpers"])]
