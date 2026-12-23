"""Reminders: stored with the task they belong to and fired by the scheduler without any LLM.

A reminder is an AgentSchedule whose plan_json says {"action": "notify", ...}. It is one-time ("@once", a fixed local time)
or recurring (a cron). When it is due, the scheduler:
  1. checks the linked task record (AI Board app record or workspace record): done/closed → skip, the reminder is moot;
  2. publishes a "notify" execution event → bell + desktop pop-up (notifications API);
  3. records the outcome on the reminder (status, fired_at) and switches one-time reminders off.
Agents create, list and cancel reminders with the single `reminder` tool.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from agentoodle.models import AgentSchedule, GeneratedApp, Task, WorkspaceRecord
from agentoodle.scheduling.natural_language import ONCE, natural_language_scheduler
from agentoodle.services.execution_events import add_execution_event

DONE_STATES = {"done", "completed", "complete", "closed", "finished", "cancelled", "canceled", "resolved", "true", "yes", "1"}
STATUS_FIELDS = ("status", "state", "done", "completed", "is_done")


def _zone(name: str | None) -> str:
    try:
        ZoneInfo(name or "UTC")
        return name or "UTC"
    except ZoneInfoNotFoundError:
        return "UTC"


def _local(when: datetime, tz: str) -> str:
    return when.astimezone(ZoneInfo(tz)).strftime("%a %d %b %Y, %H:%M")


def _own_schedule(db: Session, task_id: str) -> AgentSchedule | None:
    """The schedule that the job itself was planned with."""
    try:
        task = db.get(Task, UUID(str(task_id)))
    except ValueError:
        return None
    return db.get(AgentSchedule, task.schedule_id) if task and task.schedule_id else None


def replace_same(db: Session, new: AgentSchedule) -> list[str]:
    """The same request given again takes the place of the earlier one at the same times: otherwise each trial of a daily job runs every day from then on."""
    same = [s for s in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True), AgentSchedule.execution_mode == new.execution_mode,
                                                              AgentSchedule.cron_expression == new.cron_expression, AgentSchedule.timezone == new.timezone))
            if s.id != new.id and s.prompt and s.prompt.split() == (new.prompt or "").split()]
    for s in same:
        s.enabled = False
    return [str(s.id) for s in same]


def create(db: Session, message: str, when: str | None = None, repeat_cron: str | None = None, tz: str | None = None,
           title: str = "Reminder", linked: dict[str, Any] | None = None, task_id: str | None = None) -> dict[str, Any]:
    tz = _zone(tz)
    message = (message or "").strip()
    if not message:
        return {"ok": False, "error": "message is required"}
    if repeat_cron:
        cron = repeat_cron.strip()
        try:
            due = natural_language_scheduler.next_run(cron, tz)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Invalid repeat cron '{cron}': {exc}"}
    else:
        if not when:
            return {"ok": False, "error": "Give 'when' as local date-time YYYY-MM-DDTHH:MM (use the current time you were given)."}
        cron = ONCE
        try:
            due = natural_language_scheduler.next_run(ONCE, tz, when)
        except ValueError:
            return {"ok": False, "error": f"Could not read when='{when}'. Use local date-time YYYY-MM-DDTHH:MM, e.g. 2026-12-09T17:00."}
        if datetime.fromisoformat(when).replace(tzinfo=ZoneInfo(tz)) < datetime.now(ZoneInfo(tz)).replace(second=0, microsecond=0):
            return {"ok": False, "error": f"{when} ({tz}) is in the past. Check today's date and time and try again."}
    if repeat_cron and task_id and (own := _own_schedule(db, task_id)) and (own.cron_expression, own.timezone) == (cron, tz):
        # A leader "set up" the daily run of a job that was already set up: the person got the job and a reminder of it (2026-12-23).
        return {"ok": True, "status": "not_needed", "note": f"This job is already scheduled and runs by itself at that time (next: {_local(own.next_run_at, own.timezone)}). No reminder was made."}
    schedule = AgentSchedule(name=f"{title}: {message}"[:140], cron_expression=cron, timezone=tz, prompt=message, agent_ids=[],
                             execution_mode="notify", enabled=True, next_run_at=due,
                             plan_json={"action": "notify", "title": title[:80], "message": message[:900], "linked": linked or None,
                                        "status": "scheduled", "created_by_task": task_id, "history": []})
    db.add(schedule)
    db.flush()
    return {"ok": True, "reminder_id": str(schedule.id), "message": message, "due_local": _local(due, tz), "timezone": tz,
            "repeats": None if cron == ONCE else cron, "linked": linked or None, "status": "scheduled",
            "note": "The scheduler fires it at that time without needing an agent; the person gets a desktop pop-up and a bell notification."}


def list_all(db: Session, include_done: bool = False) -> list[dict[str, Any]]:
    rows = db.scalars(select(AgentSchedule).where(AgentSchedule.execution_mode == "notify").order_by(AgentSchedule.next_run_at.asc()))
    out = []
    for s in rows:
        plan = s.plan_json or {}
        if not include_done and not s.enabled:
            continue
        out.append({"reminder_id": str(s.id), "message": plan.get("message"), "due_local": _local(s.next_run_at, s.timezone),
                    "repeats": None if s.cron_expression == ONCE else s.cron_expression, "status": plan.get("status"),
                    "linked": plan.get("linked"), "enabled": s.enabled})
    return out


def cancel(db: Session, reminder_id: str) -> dict[str, Any]:
    try:
        s = db.get(AgentSchedule, UUID(str(reminder_id)))
    except ValueError:
        s = None
    if not s or s.execution_mode != "notify":
        return {"ok": False, "error": "No reminder with that id."}
    s.enabled = False
    s.plan_json = {**(s.plan_json or {}), "status": "cancelled"}
    flag_modified(s, "plan_json")
    return {"ok": True, "reminder_id": str(s.id), "status": "cancelled"}


def linked_is_done(db: Session, linked: dict[str, Any] | None) -> bool | None:
    """True when the task the reminder belongs to is already done; None when it cannot be checked."""
    if not linked or not linked.get("record_id"):
        return None
    record_id = str(linked["record_id"])
    row: dict[str, Any] | None = None
    try:
        if linked.get("app_id"):
            from agentoodle.apps.storage import app_storage_manager

            app = db.get(GeneratedApp, UUID(str(linked["app_id"])))
            if app:
                row = next((r for r in app_storage_manager.list_records(db, app, 500) if str(r.get("id")) == record_id), None)
        else:
            rec = db.get(WorkspaceRecord, UUID(record_id))
            row = rec.data_json if rec else None
    except Exception:  # noqa: BLE001 — a storage problem must not stop the reminder
        return None
    if row is None:
        return None
    for field in STATUS_FIELDS:
        if field in row and str(row[field]).strip().lower() in DONE_STATES:
            return True
    return False


def fire(db: Session, schedule: AgentSchedule, now: datetime) -> str:
    """Run one due reminder (called by the scheduler). Returns 'sent' or 'skipped'."""
    plan = dict(schedule.plan_json or {})
    done = linked_is_done(db, plan.get("linked"))
    if done:
        outcome = "skipped"
        add_execution_event(db, "reminder.skipped", f"Reminder skipped, the task is already done: {plan.get('message')}",
                            details={"reminder_id": str(schedule.id), "linked": plan.get("linked")})
    else:
        outcome = "sent"
        add_execution_event(db, "notify", f"{plan.get('title') or 'Reminder'}: {plan.get('message')}", level="warning",
                            details={"title": plan.get("title") or "Reminder", "message": plan.get("message"),
                                     "reminder_id": str(schedule.id), "linked": plan.get("linked"), "urgency": "high"})
    history = (plan.get("history") or [])[-20:] + [{"at": now.isoformat(), "outcome": outcome}]
    plan.update({"status": outcome if schedule.cron_expression == ONCE else "scheduled", "last_outcome": outcome,
                 "fired_at": now.isoformat(), "history": history})
    schedule.plan_json = plan
    flag_modified(schedule, "plan_json")
    schedule.last_run_at = now
    if schedule.cron_expression == ONCE:
        schedule.enabled = False
    else:
        schedule.next_run_at = natural_language_scheduler.next_run(schedule.cron_expression, schedule.timezone)
    return outcome


def tool(db: Session, args: dict[str, Any], default_tz: str | None) -> dict[str, Any]:
    action = str(args.get("action") or "create").lower()
    if action in {"create", "add", "set", "schedule"}:
        linked = None
        if args.get("record_id"):
            linked = {"record_id": str(args["record_id"]), "app_id": args.get("app_id") or None,
                      "label": str(args.get("task_title") or "")[:200] or None}
        return create(db, str(args.get("message") or ""), args.get("when"), args.get("repeat_cron"),
                      args.get("timezone") or default_tz, str(args.get("title") or "Reminder"), linked, args.get("_caller_task_id"))
    if action in {"list", "show"}:
        return {"ok": True, "reminders": list_all(db, bool(args.get("include_done")))}
    if action in {"cancel", "delete", "remove"}:
        return cancel(db, str(args.get("reminder_id") or ""))
    return {"ok": False, "error": f"Unknown action '{action}'. Use create, list or cancel."}
