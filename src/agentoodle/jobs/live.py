"""What the platform is doing now, as jobs: running, waiting, watching or due later, each with the agents that belong to it.

A job here is what a person would call one: every run of a schedule and every job started by another job belong to the same one. The things
the platform does by itself all day (watching folders, following the news, its own rounds) are jobs too, and so is the line of specialists it
created and has not started yet. Every state is read from the records; a watcher whose last round is overdue is not called watching.
"""
from __future__ import annotations

import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.models import AgentSchedule, Task
from agentoodle.services import job_rows
from agentoodle.timeutil import aware as _aware
from agentoodle.timeutil import iso as _iso

RUNNING = {"running", "retrying", "planning", "cancel_requested"}
WAITS = {"awaiting_approval": "Needs your approval", "needs_configuration": "Needs a setting from you"}
ACTIVE = ("running", "needs_you", "queued", "watching", "scheduled")   # also the order they are shown in
OVER = {"completed": "finished", "failed": "failed", "cancelled": "stopped"}


def _agent(id_: str, label: str, role: str, state: str, note: str = "", last: datetime | None = None) -> dict[str, Any]:
    return {"id": id_, "label": label, "role": role, "state": state, "note": note, "last_seen": _iso(last)}


def state_of(t: Task) -> tuple[str, str]:
    if t.status in RUNNING:
        return "running", {"retrying": "Trying again", "cancel_requested": "Stopping", "planning": "Planning"}.get(t.status, "Running now")
    if t.status in WAITS:
        return "needs_you", WAITS[t.status]
    if t.status == "queued":
        return "queued", "Next in line"
    if t.status == "blocked":
        return "paused", (t.error or "Held back")[:120].capitalize()
    return OVER.get(t.status, "stopped"), {"completed": "Finished", "failed": "Failed"}.get(t.status, "Stopped")


def _roots(tasks: list[Task]) -> dict[str, str]:
    """task id -> id of the job it belongs to: the schedule it is a run of, else the job that started it, else itself"""
    by = {str(t.id): t for t in tasks}
    out = {}
    for t in tasks:
        at, seen = t, set()
        while (up := str((at.trigger_json or {}).get("parent_task_id") or "")) in by and up not in seen:
            seen.add(up)
            at = by[up]
        out[str(t.id)] = str(at.schedule_id or at.id)
    return out


def _due(s: AgentSchedule, kind: str) -> tuple[str, str]:
    if not s.enabled:
        return "paused", "Switched off"
    if kind == "continuous":
        return "scheduled", "Runs again and again"
    if kind == "after":
        return "scheduled", "Starts when another job ends"
    if kind == "watch":
        return "watching", "Watching"
    if kind == "manual":
        return "ready", "Starts when you say so"
    return "scheduled", "Scheduled"


# ------------------------------------------------------------------------------------------------ what it does by itself
def _rounds(db: Session) -> list[dict[str, Any]]:
    from agentoodle.cognition import perception, vitals
    from agentoodle.cognition.models import Cursor
    from agentoodle.overseer.models import SensorStatus, WatchTopic, WorldItem

    out: list[dict[str, Any]] = []
    kernel = db.get(Cursor, "kernel")
    marks = {k: float(v) for k, v in ((kernel.data or {}) if kernel else {}).items() if isinstance(v, (int, float)) and v > 1e9}
    beat = max(marks.values(), default=0.0)
    alive = time.time() - beat < 60 * max(20.0, 3 * float(os.environ.get("COGNITION_PERCEIVE_MINUTES") or 5))
    at = lambda s: datetime.fromtimestamp(s, timezone.utc) if s else None  # noqa: E731
    broken = vitals.status(db)["failing"]
    if not marks:
        return out

    folders = perception.roots(db)
    if folders:
        out.append({"id": "watch:folders", "kind": "watcher", "title": "Watching your project folders", "last_run": _iso(at(marks.get("perceive"))), "agents": [
            _agent(f"folder:{f}", f.replace("\\", "/").rstrip("/").split("/")[-1], "watcher",
                   "failed" if (bad := broken.get(f"watching {f}")) else "watching" if alive else "idle", str(bad.get("error")) if bad else f, at(marks.get("perceive"))) for f in folders]})
    topics = list(db.scalars(select(WatchTopic).where(WatchTopic.enabled.is_(True)).order_by(WatchTopic.created_at.desc()).limit(60)))
    if topics:
        sensors = {s.name: s for s in db.scalars(select(SensorStatus))}
        found = dict(db.execute(select(WorldItem.topic_id, func.count()).where(WorldItem.seen_at > datetime.now(timezone.utc) - timedelta(days=1)).group_by(WorldItem.topic_id)).all())
        last = max((_aware(sensors[n].last_seen) for t in topics for n in t.sources or [] if n in sensors and sensors[n].last_seen), default=None)
        out.append({"id": "watch:world", "kind": "watcher", "title": "World watch: news that matters to you", "last_run": _iso(last), "agents": [
            _agent(f"topic:{t.id}", t.topic, "news watcher", "watching" if any(n in sensors and sensors[n].enabled for n in t.sources or []) and alive else "idle",
                   f"{found.get(t.id, 0)} items in the last day, from {', '.join(t.sources or [])}", last) for t in topics]})
    marks.pop("failed_since", None)
    names = {"meanings": "Keep the data dictionary", "failures": "Look at failed jobs", "perceive": "Look around", "vitals": "Check itself", "explore": "Explore new things", "consolidate": "Sort memories"}
    out.append({"id": "watch:self", "kind": "watcher", "title": "Watching over everything", "last_run": _iso(at(beat)), "agents": [
        _agent(f"round:{k}", names.get(k, k.replace("_", " ").capitalize()), "overseer", "watching" if alive else "idle", "one of its regular rounds", at(v)) for k, v in sorted(marks.items())]})
    for w in out:
        ok = any(a["state"] == "watching" for a in w["agents"])
        w.update(state="watching" if ok else "failed", state_text="Watching, all the time" if ok else "Not watching: there was no round lately", next_run=None, run=None, task_ids=[])
    return out


def _hired(db: Session) -> dict[str, Any]:
    """task id -> the specialist it was started for"""
    from agentoodle.cognition.models import Investigation

    try:
        return {str(i.task_id): i for i in db.execute(select(Investigation.id, Investigation.task_id, Investigation.title, Investigation.specialty, Investigation.objective)
                                                      .where(Investigation.task_id.is_not(None)))}
    except Exception:  # noqa: BLE001 - no Overseer tables
        db.rollback()
        return {}


def _line(db: Session) -> list[dict[str, Any]]:
    """Specialists it created that have not started: the next ones go first."""
    from agentoodle.cognition.models import Investigation

    rows = sorted(db.scalars(select(Investigation).where(Investigation.status == "waiting")), key=lambda i: (-(i.scope or {}).get("priority", 3), i.created_at))
    if not rows:
        return []
    return [{"id": "line:specialists", "kind": "line", "title": "Specialists waiting for their turn", "state": "queued", "last_run": None, "next_run": None, "run": None, "task_ids": [],
             "state_text": f"{len(rows)} in line, up to {os.environ.get('COGNITION_INVESTIGATIONS_PER_DAY') or 8} start each day",
             "agents": [_agent(f"waiting:{i.id}", i.title, i.specialty.replace("_", " "), "queued", f"number {n} in line: {i.objective[:160]}", i.created_at) for n, i in enumerate(rows, 1)]}]


def work(db: Session, members, since: datetime | None = None, title=lambda t: (t.prompt or "")[:140], known: list[Task] | None = None) -> list[dict[str, Any]]:
    """Every job there is something to say about: what is active or paused, and what ended since `since`.
    members(task) -> [(agent id, name, role)] of one run. `known`: the jobs the caller has read already, at least all of these."""
    if known is None:
        going = Task.status.not_in(list(OVER))
        tasks = list(db.scalars(select(Task).where(going if since is None else (going | (Task.created_at >= since)))))
    else:
        tasks = [t for t in known if t.status not in OVER or since is not None and _aware(t.created_at) >= since]
    schedules = list(db.scalars(select(AgentSchedule)))
    have = {t.id for t in tasks}
    last = select(Task.schedule_id, func.max(Task.created_at).label("at")).where(Task.schedule_id.is_not(None)).group_by(Task.schedule_id).subquery()
    newest_runs = select(Task.id).join(last, (last.c.schedule_id == Task.schedule_id) & (last.c.at == Task.created_at))
    tasks += [t for t in job_rows.jobs(db, Task.id.in_(newest_runs)) if t.id not in have]      # the last run says which agents a schedule uses
    wanted = {str((t.trigger_json or {}).get("parent_task_id") or "") for t in tasks} - {str(t.id) for t in tasks} - {""}
    if wanted:
        import uuid

        tasks += list(db.scalars(select(Task).where(Task.id.in_([uuid.UUID(w) for w in wanted]))))
    root, runs = _roots(tasks), defaultdict(list)
    for t in sorted(tasks, key=lambda t: _aware(t.created_at), reverse=True):
        runs[root[str(t.id)]].append(t)
    out = []
    for s in schedules:
        own = runs.pop(str(s.id), [])
        kind = (s.trigger_json or {}).get("kind") or ("reminder" if s.execution_mode == "notify" else "schedule")
        state, text = _due(s, kind)
        # A run that is on, or one that waits for the person, says more than the plan. An older one that waits was overtaken by a newer run.
        now = next((t for t in own if state_of(t)[0] in {"running", "queued"}), None) or (own[0] if own and s.enabled and state_of(own[0])[0] in {"needs_you", "paused"} else None)
        if now is not None:
            state, text = state_of(now)
        nxt = _aware(s.next_run_at) if s.enabled and s.next_run_at and s.next_run_at.year < 9000 else None
        out.append({"id": str(s.id), "kind": kind, "title": s.name, "state": state, "state_text": text, "next_run": _iso(nxt), "last_run": _iso(s.last_run_at or (own[0].created_at if own else None)),
                    "run": str((now or own[0]).id) if own else None, "runs": [now] if now is not None else own[:1], "plan": s, "task_ids": [str(t.id) for t in own]})
    for key, own in runs.items():
        top = next((t for t in own if str(t.id) == key), own[-1])
        live = next((t for t in own if state_of(t)[0] == "running"), None)
        state, text = state_of(live or top)
        out.append({"id": key, "kind": "job", "title": title(top), "state": state, "state_text": text, "next_run": None, "last_run": _iso(top.finished_at or top.started_at or top.created_at),
                    "run": str(top.id), "runs": own, "task_ids": [str(t.id) for t in own]})
    hired = _hired(db)
    for w in out:
        people, plan = {}, w.pop("plan", None)
        for t in w.pop("runs"):
            for a, name, role in members(t):
                people.setdefault(a, _agent(a, name, role, ""))
        if not people and plan is not None:
            people = {a: _agent(a, name, role, "") for a, name, role in members(plan)}
            for hname in (plan.trigger_json or {}).get("helper_names") or []:
                hn = str(hname or "").strip()
                if hn:
                    people.setdefault(f"helper:{hn}", _agent(f"helper:{hn}", hn, "helper", "", "Helper agent in this scheduled workflow."))
        for i in [hired[x] for x in w["task_ids"] if x in hired]:
            if w["kind"] == "job" and i.task_id == w["run"]:
                w["title"] = f"{i.title}: {i.objective}"[:140]
            people.setdefault(f"specialist:{i.id}", _agent(f"specialist:{i.id}", i.title, i.specialty.replace("_", " "), "", i.objective[:200]))
        w["agents"] = list(people.values()) or [_agent(f"self:{w['id']}", "Agentoodle", "main agent", "", "It does this job on its own, without other agents.")]
    try:
        out += _rounds(db) + _line(db)
    except Exception:  # noqa: BLE001 - jobs are shown also where the Overseer's tables are not set up
        db.rollback()
    order = {s: i for i, s in enumerate([*ACTIVE, "paused", "ready", "failed", "finished", "stopped"])}
    for w in out:
        w["active"] = w["state"] in ACTIVE
    newest = lambda w: w.get("last_run") or ""  # noqa: E731
    return sorted(sorted(out, key=newest, reverse=True), key=lambda w: order.get(w["state"], 99))
