"""The Jobs page: every piece of work as a card in one of five columns, from what was only planned to what is done.

A card is one run, or something that starts runs: a plan with its times, a watch, a workflow, an idea of the platform itself. Work started by another job belongs to the card of that job.
Everything is read from the records; which column a card stands in follows from its state alone."""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.jobs import live as live_work
from agentoodle.jobs import service, team, watch
from agentoodle.models import AgentSchedule, ApprovalRequest, ExecutionEvent, Task, WorkflowTemplate
from agentoodle.services import job_rows
from agentoodle.timeutil import aware
from agentoodle.timeutil import iso as _iso

COLUMNS = ("todo", "doing", "input", "done", "error")
OVER = ("completed", "failed", "cancelled")
FROM = {"chat": "You", "api": "You", "workflow": "You", "cli": "You", "run_now": "You", "mcp": "Another program", "overseer": "Agentoodle", "agent": "An agent", "subjob": "An agent"}
KIND = {"schedule": "Scheduled", "continuous": "24/7", "after": "After other jobs", "watch": "Watch", "manual": "On demand", "reminder": "Reminder", "overseer": "Background", "chat": "Chat", "workflow": "Workflow"}
_steps: dict[uuid.UUID, tuple[Any, int]] = {}          # of a job that is over: how many steps it took


def _line(text: Any, n: int = 180) -> str:
    said = " ".join(str(text or "").split())
    return said if len(said) <= n else said[:n - 1] + "…"


def _took(t: Task) -> float | None:
    return round((aware(t.finished_at) - aware(t.started_at)).total_seconds(), 1) if t.started_at and t.finished_at else None


def _count(db: Session, tasks: list[Task]) -> dict[uuid.UUID, int]:
    out = {t.id: held[1] for t in tasks if (held := _steps.get(t.id)) and held[0] == t.updated_at}
    ask = [t for t in tasks if t.id not in out]
    found = dict(db.execute(select(ExecutionEvent.task_id, func.count()).where(ExecutionEvent.task_id.in_([t.id for t in ask]), ExecutionEvent.event_type == "tool.started")
                            .group_by(ExecutionEvent.task_id)).all()) if ask else {}
    for t in ask:
        out[t.id] = int(found.get(t.id, 0))
        if t.status in OVER:
            _steps[t.id] = (t.updated_at, out[t.id])
    return out


def _now_doing(db: Session, running: list[Task]) -> dict[uuid.UUID, str]:
    from agentoodle.live import doing

    out = {}
    for t in running:
        e = db.scalar(select(ExecutionEvent).where(ExecutionEvent.task_id == t.id, ExecutionEvent.event_type.in_(("tool.started", "tool.completed", "tool.failed", "llm.response", "answer.drafted", "desktop.step")))
                      .order_by(ExecutionEvent.created_at.desc()).limit(1))
        out[t.id] = _line(doing(e.event_type, e.message, e.details), 90) if e is not None else "Starting"
    return out


def _of_run(t: Task, asks: dict[uuid.UUID, list[str]], told: dict[uuid.UUID, Any]) -> tuple[str, str, str]:
    """(column, state, in words)"""
    state, words = live_work.state_of(t)
    if t.id in asks and t.status not in OVER:
        return "input", "needs_you", f"Asks: {_line(', '.join(asks[t.id]), 80)}"
    if state == "running":
        return "doing", state, words
    if state in {"needs_you", "paused"}:
        return "input", state, words
    if state in {"queued", "scheduled"} or t.status == "scheduled":
        put_off = t.available_at and aware(t.available_at) > datetime.now(timezone.utc) + timedelta(days=30)
        same = (t.trigger_json or {}).get("merged_into")
        return "todo", "queued", "Gets the answer of a job that does the same" if same else "Put off until it is worth it" if put_off else words
    if state == "failed":
        return "error", state, _line(t.error or words, 160)
    if state == "stopped":
        return "done", state, _line((told.get(t.id) and told[t.id].decided) or t.error or words, 160)
    return "done", state, words


def _plan_words(s: AgentSchedule, kind: str, state: watch.WatchState | None, names: dict[str, str]) -> tuple[str, str]:
    """(when it starts, how it stands)"""
    trigger = s.trigger_json or {}
    if kind == "watch":
        what = trigger.get("watch") or {}
        stands = "" if state is None else f"Cannot see it: {_line(state.error, 90)}" if state.error else f"{state.looks:,} looks, {state.changes} change{'' if state.changes == 1 else 's'}"
        return f"{watch.in_words(what)}, {watch.rhythm(what)}" + (", until it came once" if trigger.get("once") else "") + (", told at once" if trigger.get("as_it_is") else ""), stands
    if kind == "continuous":
        return f"all the time, {trigger.get('gap_seconds')} seconds after each run", ""
    if kind == "after":
        return f"after {'any' if trigger.get('mode') == 'any' else 'all'} of: {', '.join(names.get(j, 'a job that is gone') for j in trigger.get('jobs') or [])}", ""
    if kind == "manual":
        return "when you start it", ""
    return times(s.cron_expression), ""


_DAYS = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def times(cron: str) -> str:
    """'0 7 * * 1-5' as somebody would say it; what has no short way to be said stays as it is written."""
    if cron.startswith("@"):
        return "once" if cron == "@once" else cron
    try:
        minute, hour, day, month, week = cron.split()
    except ValueError:
        return cron
    if hour == "*" and day == month == week == "*":
        return "every minute" if minute == "*" else f"every {minute[2:]} minutes" if minute.startswith("*/") else f"every hour at :{int(minute):02d}" if minute.isdigit() else cron
    if hour.startswith("*/") and minute.isdigit() and day == month == week == "*":
        return f"every {hour[2:]} hours"
    if not minute.isdigit() or not all(h.isdigit() for h in hour.split(",")) or month != "*":
        return cron
    at = " and ".join(f"{int(h):02d}:{int(minute):02d}" for h in hour.split(","))
    if day == "*" and week == "*":
        return f"every day at {at}"
    if day == "*" and week in {"1-5", "mon-fri", "MON-FRI"}:
        return f"weekdays at {at}"
    if day == "*" and all(d.isdigit() and int(d) < 8 for d in week.split(",")):
        return f"every {', '.join(_DAYS[int(d)] for d in week.split(','))} at {at}"
    return f"on day {day} of the month at {at}" if day.isdigit() and week == "*" else cron


def kind_of(s: AgentSchedule) -> str:
    return (s.trigger_json or {}).get("kind") or ("reminder" if s.execution_mode == "notify" else "schedule")


def _card(number: str, title: str, column: str, state: str, words: str, kind: str, **more: Any) -> dict[str, Any]:
    short = number.split(":")[-1].replace("-", "")[:6].upper()
    return {"id": number, "ref": short, "title": title, "column": column, "state": state, "words": words, "kind": kind, "label": KIND.get(kind, kind.capitalize()), **{k: v for k, v in more.items() if v not in (None, "", [])}}


def _runs(db: Session, tasks: list[Task]) -> list[dict[str, Any]]:
    from agentoodle.activities import Activity
    from agentoodle.api.routes.lineage_dashboard import _title

    there = {str(t.id) for t in tasks}
    parts: dict[str, list[Task]] = defaultdict(list)
    for t in tasks:
        if (up := str((t.trigger_json or {}).get("parent_task_id") or "")) in there:
            parts[up].append(t)
    below = {t.id for some in parts.values() for t in some}
    top = [t for t in tasks if t.id not in below and not (t.status == "scheduled" and t.schedule_id)]      # the plan it was made for has a card of its own
    asks: dict[uuid.UUID, list[str]] = defaultdict(list)
    for number, name in db.execute(select(ApprovalRequest.task_id, ApprovalRequest.resource_name).where(ApprovalRequest.status == "pending")):
        asks[number].append(name)
    # What the platform started by itself has a title and a reason written for the person (activities.py); its task is a briefing for an agent.
    ids = [t.id for t in top]
    told = {a.task_id: a for a in db.scalars(select(Activity).where(Activity.task_id.in_(ids)).order_by(Activity.created_at))} if ids else {}
    count, doing, out = _count(db, top), _now_doing(db, [t for t in top if t.status in live_work.RUNNING]), []
    for t in top:
        trigger, a = t.trigger_json or {}, told.get(t.id)
        column, state, words = _of_run(t, asks, told)
        kind = trigger.get("type") or ("schedule" if t.schedule_id else "chat")
        kind = kind if kind in KIND else "chat"
        title = (a.title if a is not None and kind == "overseer" else "") or trigger.get("schedule_name") or _title(t)
        out.append(_card(f"run:{t.id}", _line(title), column, state, words, kind, who="You" if trigger.get("by") == "user" else FROM.get(kind, "Agentoodle"), now=doing.get(t.id), steps=count.get(t.id),
                         parts=len(parts.get(str(t.id), [])), parts_done=sum(p.status in OVER for p in parts.get(str(t.id), [])), created=_iso(t.created_at), started=_iso(t.started_at), ended=_iso(t.finished_at), took=_took(t),
                         plan=str(t.schedule_id) if t.schedule_id else None, quiet=trigger.get("quiet"), found=_line(a.found, 200) if a is not None else None, worth=a.worth if a is not None else None))
    return out


def _plans(db: Session) -> list[dict[str, Any]]:
    rows = list(db.scalars(select(AgentSchedule).order_by(AgentSchedule.next_run_at)))
    names = {str(s.id): s.name for s in rows}
    seen = {w.schedule_id: w for w in db.scalars(select(watch.WatchState))}
    runs = dict(db.execute(select(Task.schedule_id, func.count()).where(Task.schedule_id.is_not(None)).group_by(Task.schedule_id)).all())
    out = []
    for s in rows:
        kind = kind_of(s)
        if not s.enabled and (s.cron_expression == "@once" or (s.trigger_json or {}).get("once")):      # it came, or its time is over: its run tells of it
            continue
        when, stands = _plan_words(s, kind, seen.get(s.id), names)
        busy = kind in {"watch", "continuous"}
        failing = kind == "watch" and seen.get(s.id) is not None and seen[s.id].error
        nxt = _iso(aware(s.next_run_at)) if s.enabled and s.next_run_at and s.next_run_at.year < 9000 else None
        out.append(_card(f"plan:{s.id}", _line(s.name), "doing" if busy and s.enabled else "todo", "off" if not s.enabled else "failing" if failing else "watching" if busy else "planned",
                         "Switched off" if not s.enabled else stands or ("Runs without end" if busy else "Planned"), kind, who="Agentoodle" if (s.trigger_json or {}).get("read_only") or "cognition" in (s.plan_json or {}) else "You",
                         when=when, next=nxt, last=_iso(s.last_run_at), runs=int(runs.get(s.id, 0)), created=_iso(s.created_at)))
    for w in db.scalars(select(WorkflowTemplate).where(WorkflowTemplate.status == "active")):
        out.append(_card(f"flow:{w.id}", _line(w.name), "todo", "ready", "Starts when you say so", "workflow", who="You", when=_line(w.description or w.objective, 120), created=_iso(w.created_at)))
    return out


def _background(db: Session, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the platform thinks of doing, asks about, and looks after all the time."""
    from agentoodle.activities import Activity

    shown, out = {c["id"].split(":")[1] for c in runs}, []
    for a in db.scalars(select(Activity).where(Activity.status.in_(("waiting", "later", "needs_you"))).order_by(Activity.created_at.desc())):
        if a.task_id and str(a.task_id) in shown and a.status != "needs_you":
            continue
        asks = a.status == "needs_you"
        out.append(_card(f"idea:{a.id}", _line(a.title), "input" if asks else "todo", "needs_you" if asks else "queued", _line((a.question or {}).get("text"), 200) if asks else "Next in line" if a.status == "waiting" else "Put off until it is worth it",
                         "overseer", who="Agentoodle", when=_line(a.why, 160), created=_iso(a.created_at), options=[o.get("label") for o in (a.question or {}).get("options") or []] if asks else None))
    try:
        for w in live_work._rounds(db):
            out.append(_card(f"round:{w['id'].split(':')[1]}", w["title"], "doing" if w["state"] == "watching" else "error", "watching" if w["state"] == "watching" else "failed", w["state_text"], "overseer", who="Agentoodle",
                             last=w.get("last_run")))
    except Exception:  # noqa: BLE001 - the Overseer's tables are not set up
        db.rollback()
    return out


def board(db: Session, hours: int = 24) -> dict[str, Any]:
    from agentoodle import capacity

    since = datetime.now(timezone.utc) - timedelta(hours=max(1, min(hours, 24 * 90)))
    tasks = job_rows.jobs(db, Task.status.not_in(OVER) | (Task.created_at >= since) | (Task.finished_at >= since))
    runs = _runs(db, tasks)
    cards = [*runs, *_plans(db), *_background(db, runs)]
    newest = lambda c: c.get("ended") or c.get("started") or c.get("created") or c.get("last") or ""  # noqa: E731
    cards.sort(key=newest, reverse=True)
    # Within a column: what runs before what watches, what comes next before what has no time, then the newest.
    cards.sort(key=lambda c: (COLUMNS.index(c["column"]), {"watching": 1, "failing": 1, "off": 3, "stopped": 1}.get(c["state"], 0) if c["column"] != "todo" else 0 if c["state"] == "queued" else 3 if c["state"] == "off" else 1,
                              c.get("next") or "9" if c["column"] == "todo" and c["state"] == "planned" else ""))
    return {"hours": hours, "cards": cards, "places": max(2, capacity.parallel())}


def mark(db: Session) -> tuple:
    """Changes with what the page shows and the general mark (services/held.py) does not know of."""
    from agentoodle.activities import Activity

    if db.get_bind().dialect.name != "postgresql":
        return ()
    from sqlalchemy import text

    return tuple(db.execute(text(" UNION ALL ".join(f"SELECT count(*), max(xmin::text::bigint)::text FROM {t}" for t in (Activity.__tablename__, WorkflowTemplate.__tablename__)) +
                                 " UNION ALL SELECT count(*), (sum(changes) || max(error))::text FROM watch_states")).all())


def search(db: Session, words: str, limit: int = 100) -> list[dict[str, Any]]:
    """Of all jobs there ever were, the newest whose task or plan holds these words."""
    like = f"%{words.strip()}%"
    named = select(AgentSchedule.id).where(AgentSchedule.name.ilike(like))
    rows = select(Task.id).where(Task.prompt.ilike(like) | Task.schedule_id.in_(named)).order_by(Task.created_at.desc()).limit(limit)
    if (one := service.find(db, words)) is not None:
        rows = select(Task.id).where(Task.id == one.id)
    return sorted(_runs(db, job_rows.jobs(db, Task.id.in_(rows))), key=lambda c: c.get("created") or "", reverse=True)


def _standup(db: Session, t: Task) -> dict[str, Any] | None:
    """What its leader last said of it (overseer/lead.py)."""
    row = db.execute(select(ExecutionEvent.created_at, ExecutionEvent.details).where(ExecutionEvent.task_id == t.id, ExecutionEvent.event_type.in_(("job.update", "job.looked_at"))).order_by(ExecutionEvent.created_at.desc()).limit(1)).first()
    says = ((row[1] or {}).get("standup") or {}) if row else {}
    return {"at": _iso(row[0]), **{k: str(says[k]) for k in ("done", "next", "blocked", "needs") if says.get(k)}} if says else None


def open_card(db: Session, number: str) -> dict[str, Any] | None:
    """What a card is: its definition, how it stands, and its runs."""
    what, _, raw = number.partition(":")
    if what == "round":
        w = next((w for w in live_work._rounds(db) if w["id"] == f"watch:{raw}"), None)
        return w and {"id": number, "what": what, "title": w["title"], "kind": "overseer", "words": w["state_text"], "task": "Agentoodle does this by itself, all the time.", "last": w.get("last_run"),
                      "places": [{"name": a["label"], "state": a["state"], "note": a["note"], "last": a["last_seen"]} for a in w["agents"]]}
    try:
        key = uuid.UUID(raw)
    except ValueError:
        return None
    if what == "idea":
        from agentoodle.activities import Activity

        a = db.get(Activity, key)
        return a and {"id": number, "what": what, "title": a.title, "kind": "overseer", "task": a.why, "expects": a.expects, "decided": a.decided, "question": a.question or None, "run": str(a.task_id) if a.task_id else None,
                      "state": a.status, "created": _iso(a.created_at)}
    if what == "flow":
        w = db.get(WorkflowTemplate, key)
        return w and {"id": number, "what": what, "title": w.name, "kind": "workflow", "task": w.objective or w.description, "created": _iso(w.created_at), "when": "When you start it"}
    t = db.get(Task, key) if what == "run" else None
    plan = db.get(AgentSchedule, key) if what == "plan" else db.get(AgentSchedule, t.schedule_id) if t is not None and t.schedule_id else None
    if t is None and plan is None:
        return None
    out: dict[str, Any] = {"id": number, "what": what}
    if t is not None:
        card = next(iter(_runs(db, [t])))
        parts = db.scalars(select(Task).where(Task.trigger_json["parent_task_id"].as_string() == str(t.id)).order_by(Task.created_at))
        out.update(title=card["title"], kind=card["kind"], state=card["state"], words=card["words"], column=card["column"], who=card["who"], now=card.get("now"), run=str(t.id), status=t.status, task=t.prompt, error=t.error, created=card.get("created"),
                   started=card.get("started"), ended=card.get("ended"), took=card.get("took"), steps=card.get("steps"), chat=(t.trigger_json or {}).get("session_id"),
                   standup=_standup(db, t), team=team.rows(team.of(db, [t])[t.id]), parts=[{"id": str(p.id), "title": _line(p.prompt, 120), "status": p.status} for p in parts])
    if plan is not None:
        kind, names = kind_of(plan), {str(i): n for i, n in db.execute(select(AgentSchedule.id, AgentSchedule.name))}
        when, _ = _plan_words(plan, kind, None, names)
        rows = list(db.scalars(select(Task).where(Task.schedule_id == plan.id).order_by(Task.created_at.desc()).limit(50)))
        out["plan"] = {"id": str(plan.id), "name": plan.name, "task": plan.prompt, "kind": kind, "label": KIND.get(kind, kind), "when": when, "timezone": plan.timezone, "enabled": plan.enabled, "created": _iso(plan.created_at),
                       "next": _iso(aware(plan.next_run_at)) if plan.enabled and plan.next_run_at and plan.next_run_at.year < 9000 else None, "last": _iso(plan.last_run_at), "read_only": bool((plan.trigger_json or {}).get("read_only")),
                       **({"watch": (plan.trigger_json or {}).get("watch"), "once": bool((plan.trigger_json or {}).get("once")), "standing": watch.standing(db, plan.id)} if kind == "watch" else {}),
                       "runs": [{"id": str(r.id), "status": r.status, "quiet": bool((r.trigger_json or {}).get("quiet")), "created": _iso(r.created_at), "took": _took(r)} for r in rows]}
        if t is None:
            out.update(title=plan.name, kind=kind, task=plan.prompt, state="planned" if plan.enabled else "off")
    return out
