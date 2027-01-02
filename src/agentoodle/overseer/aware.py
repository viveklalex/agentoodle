"""What goes on, at hand before the person has finished their sentence. Who is spoken to and has to look everything up first can only answer; who knows what runs, what came of it, what waits for the person and what
is planned can think along (owner, 2027-01-01: "it feels like a chatbot, not an intelligent assistant"). Only what the records hold, without judging it: what of it matters now the model decides."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.jobs import team
from agentoodle.models import AgentSchedule, ChatMessage, Task
from agentoodle.overseer import calendar, commitments, lead, meeting
from agentoodle.voice import identity
from agentoodle.whereabouts import zone


def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def aloud(task: Task) -> bool:
    """Something looked up or done in the middle of a talk. It runs as a job in the records, but nobody calls it one ("not every question is a task", owner, 2027-01-02), and "one job is running right now" was the answer being
    given. Long enough to get a leader, it is work."""
    trigger = task.trigger_json or {}
    return bool(trigger.get("spoken")) and not trigger.get("led_by")


def going_on(db: Session, but: Any = None) -> dict[str, Any]:
    here, now = ZoneInfo(zone()), datetime.now(timezone.utc)
    at = lambda t: _aware(t).astimezone(here).strftime("%a %d %b %H:%M") if t else ""  # noqa: E731
    trigger = (db.get(Task, but).trigger_json or {}) if but and db.get(Task, but) else {}
    runs = [j for j in lead.under_way(db, lambda t: not aloud(t), but) if j["theirs"]]
    talked = db.scalar(select(ChatMessage.created_at).where(ChatMessage.role == "user", *([ChatMessage.id != _number(trigger["message_id"])] if trigger.get("message_id") else [])).order_by(ChatMessage.created_at.desc()).limit(1))
    from agentoodle.core import agents, structure
    from agentoodle.overseer import rooms, unasked

    gone = agents.away(db)
    over, told = [], _aware(talked) if talked else now
    for t in db.scalars(select(Task).where(Task.finished_at > now - timedelta(hours=24)).order_by(Task.finished_at.desc())):
        if str(t.id) == str(but) or aloud(t) or not lead.theirs(t):
            continue
        new = _aware(t.finished_at) > told
        over.append({"job": str(t.id)[:8], "what": team.title(t), "state": team.STATES.get(t.status, t.status), "at": at(t.finished_at),
                     **({"they_have_not_heard_of_it_yet": True, "what_came_of_it": (t.result or {}).get("final_output") or t.error or ""} if new else {}),
                     **({"since_then": since} if (since := agents.since_then(gone, f"{t.prompt} {(t.result or {}).get('final_output') or ''}", t.finished_at)) else {})})
    promises = commitments.collect(db)
    def dated(p: dict[str, Any]) -> dict[str, Any]:
        """A mail of 23 December said "tomorrow at 4", and ten days later they were told of an interview tomorrow (2027-01-02): each note says the day it speaks from."""
        when = datetime.fromisoformat(p["since"])
        local = _aware(when).astimezone(here)
        return {"written_on": at(when), "days_ago": (now.astimezone(here).date() - local.date()).days, "its_tomorrow_was": (local + timedelta(days=1)).strftime("%a %d %b"), **{k: v for k, v in p.items() if k not in ("since", "age", "proposal_id", "kind") and v},
                "kind": "the person's own word to somebody: offered or promised by them; an answer to it would stand here as a later message" if p["kind"] == "you promised" else p["kind"]}
    return {
        "agents": [{"name": a.name, "for": a.description or a.role} for a in agents.kept(db)] or "none kept",
        **({"departments": its} if (its := structure.at_hand(db)) else {}),
        "agents_taken_out": [a.name for a in agents.away(db)] or "none",
        "jobs_under_way": [{k: v for k, v in j.items() if k != "theirs" and v not in ("", [], None)} for j in runs] or "none",
        "jobs_over_in_the_last_24_hours": over or "none",
        "calendar": calendar.ahead(db) or "no meeting is planned",
        "meetings_held": meeting.held(db) or "none",
        **({"rooms": rooms_} if (rooms_ := rooms.at_hand(db)) else {}),
        **({"you_said_by_yourself_today": own} if (own := unasked.said(db)) else {}),
        **({"you_keep_quiet_until": at(quiet)} if (quiet := identity.quiet(db)) else {}),
        "planned": [{"number": str(s.id), "kind": "reminder" if s.execution_mode == "notify" else "job", "what": s.name, "next": at(s.next_run_at), **({} if s.cron_expression.startswith("@") else {"repeats": s.cron_expression})} for s in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True)).order_by(AgentSchedule.next_run_at))] or "nothing",
        "waits_for_them": sorted((dated(p) for p in promises["waiting_on_me"]), key=lambda p: p["days_ago"]) or "nothing",
        "they_wait_for": [dated(p) for p in promises["waiting_on_others"] if not p.get("task_id")] or "nothing",
    }


def _number(text: Any) -> Any:
    from uuid import UUID

    return UUID(str(text))
