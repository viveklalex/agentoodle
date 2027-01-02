"""Everything that has a time, in one place: meetings with agents that are planned, those that were held, jobs that run by a plan, and reminders (owner, 2027-01-02: "a calendar like in Teams"). Jobs and reminders stay what they are, rows of
the schedules; here they are only read. A planned meeting is told of before it begins and when it begins; it never begins by itself, because nobody may be there."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Iterator
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentSchedule
from agentoodle.overseer import meeting
from agentoodle.scheduling.cron import trigger
from agentoodle.scheduling.natural_language import ONCE
from agentoodle.services.execution_events import add_execution_event
from agentoodle.timeutil import aware, iso
from agentoodle.voice.models import Meeting, PlannedMeeting
from agentoodle.whereabouts import zone

LATE = timedelta(minutes=30)               # so long after its end nobody came: then it was missed
OFTEN = 6                                  # what runs more often than this on a day stands once on that day, with how often


def _now() -> datetime:
    return datetime.now(timezone.utc)


def local(text: str | datetime, tz: str | None = None) -> datetime:
    """A time as it was said or typed; without a zone it is the person's own."""
    when = text if isinstance(text, datetime) else datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    return (when if when.tzinfo else when.replace(tzinfo=ZoneInfo(tz or zone()))).astimezone(timezone.utc)


def _times(cron: str, tz: str, first: datetime, last: datetime) -> Iterator[datetime]:
    rule, at = trigger(cron, ZoneInfo(tz)), first
    while (at := rule.get_next_fire_time(None, at)) is not None and at < last:
        yield at.astimezone(timezone.utc)
        at += timedelta(seconds=1)


def _next(p: PlannedMeeting, after: datetime) -> datetime | None:
    return next((t for t in _times(p.repeats, p.zone, after, after + timedelta(days=400)) if iso(t) not in (p.left_out or [])), None) if p.repeats else None


def _people(db: Session, keys: list[str] | None) -> list[dict[str, str]]:
    some = {str(a.id): a for a in db.scalars(select(Agent).where(Agent.id.in_([UUID(k) for k in keys or []])))} if keys else {}
    return [{"key": k, "name": meeting.called(some[k].name), "gone": some[k].status != "active"} for k in keys or [] if k in some]


def _invitation(p: PlannedMeeting) -> dict[str, Any] | None:
    from agentoodle.overseer import invitations

    return invitations.shown(p)


def shown(db: Session, p: PlannedMeeting, at: datetime | None = None) -> dict[str, Any]:
    start = aware(at or p.starts_at)
    return {"id": str(p.id), "kind": "meeting", "title": p.title, "start": iso(start), "end": iso(start + timedelta(minutes=p.minutes)), "minutes": p.minutes, "agenda": p.agenda or [], "people": _people(db, p.people), "everybody": not p.people,
            "repeats": p.repeats, "remind": p.remind, "status": p.status, "meeting": str(p.meeting_id) if p.meeting_id else None, "invitation": _invitation(p)}


def _beside(db: Session, p: PlannedMeeting) -> list[dict[str, str]]:
    """Other planned meetings at the same time. That is allowed; it is only said."""
    start, end = aware(p.starts_at), aware(p.starts_at) + timedelta(minutes=p.minutes)
    return [{"title": o["title"], "start": o["start"]} for o in _planned(db, start - timedelta(hours=12), end) if o["id"] != str(p.id) and local(o["start"]) < end and local(o["end"]) > start]


def _check(db: Session, p: PlannedMeeting) -> None:
    if not (p.title or "").strip():
        raise ValueError("A meeting needs a title.")
    if not 5 <= p.minutes <= 24 * 60:
        raise ValueError("A meeting lasts from 5 minutes to a day.")
    if p.repeats:
        ZoneInfo(p.zone)
        trigger(p.repeats, ZoneInfo(p.zone))                # says itself what is wrong with it
    if aware(p.starts_at) < _now() - timedelta(minutes=1):
        raise ValueError(f"{aware(p.starts_at).astimezone(ZoneInfo(p.zone)).strftime('%A %d %B %H:%M')} is over already.")
    if gone := [k for k in p.people or [] if db.get(Agent, UUID(k)) is None]:
        raise ValueError(f"There is no agent {', '.join(gone)}.")


def plan(db: Session, title: str, starts_at: str | datetime, minutes: int = 30, agenda: list[str] | None = None, people: list[str] | None = None, repeats: str = "", remind: int = 15, tz: str | None = None) -> PlannedMeeting:
    p = PlannedMeeting(title=" ".join(title.split())[:200], starts_at=local(starts_at, tz), minutes=int(minutes), agenda=[a.strip() for a in agenda or [] if a.strip()], people=meeting._numbers(db, people), repeats=repeats.strip(), remind=max(0, int(remind)), zone=tz or zone(),
                       told="", left_out=[], status="planned")
    if p.repeats:
        _first(p, aware(p.starts_at))
    _check(db, p)
    db.add(p)
    db.flush()
    return p


def _first(p: PlannedMeeting, since: datetime) -> None:
    """The row begins with the first time its rule really gives, and not with one that is over."""
    trigger(p.repeats, ZoneInfo(p.zone))                    # says itself what is wrong with it
    p.starts_at = _next(p, max(since, _now()) - timedelta(seconds=1)) or p.starts_at


def _row_moved(p: PlannedMeeting, was: str, before: datetime, given: datetime) -> None:
    """All of a row got another time, told at one of them: the ones before that one belong to the row too, and a time that was cancelled or moved by hand stays away at the new hour."""
    here, old, new = ZoneInfo(p.zone), was.split(), p.repeats.split()
    days = (int(new[4]) - 1) % 7 - (int(old[4]) - 1) % 7 if old and old[4].isdigit() and new[4].isdigit() else 0
    if old and new[0].isdigit() and new[1].isdigit():
        p.left_out = [iso((local(t).astimezone(here) + timedelta(days=days)).replace(hour=int(new[1]), minute=int(new[0])).astimezone(timezone.utc)) for t in p.left_out or []]
    first = min(before, given) if old else given
    _first(p, first.astimezone(here).replace(hour=0, minute=0) if old else first)


def change(db: Session, p: PlannedMeeting, only: str | None = None, **new: Any) -> PlannedMeeting:
    """`only`: of one that repeats, only the time that began then; it becomes a meeting of its own."""
    if p.status == "cancelled":
        raise ValueError("This meeting was cancelled. Plan a new one.")
    if only and p.repeats:
        one = PlannedMeeting(title=p.title, agenda=p.agenda, people=p.people, starts_at=local(only), minutes=p.minutes, remind=p.remind, zone=p.zone, repeats="", told="", left_out=[], status="planned")
        new.pop("repeats", None)
        _put(db, one, new)
        _check(db, one)
        leave_out(db, p, only)
        db.add(one)
        db.flush()
        return one
    was, before = p.repeats, aware(p.starts_at)
    _put(db, p, new)
    if p.repeats and new.keys() & {"starts_at", "repeats"}:
        _row_moved(p, was, before, aware(p.starts_at))
    if new.keys() & {"starts_at", "remind", "repeats"}:
        p.told, p.status = "", "planned"
        _check(db, p)
    db.flush()
    return p


def _put(db: Session, p: PlannedMeeting, new: dict[str, Any]) -> None:
    for k, value in new.items():
        if k == "starts_at":
            before, p.starts_at = aware(p.starts_at).astimezone(ZoneInfo(p.zone)), local(value, p.zone)
            if p.repeats and "repeats" not in new:          # the whole row moves: to the new hour, and where it is held on one day of the week to the new day
                now_, f = p.starts_at.astimezone(ZoneInfo(p.zone)), p.repeats.split()
                f[0], f[1] = str(now_.minute), str(now_.hour)
                if f[4].isdigit() and now_.weekday() != before.weekday():
                    f[4] = str((now_.weekday() + 1) % 7)
                p.repeats = " ".join(f)
        elif k == "people":
            p.people = meeting._numbers(db, value)
        elif k == "agenda":
            p.agenda = [a.strip() for a in value or [] if a.strip()]
        elif k in ("title", "minutes", "repeats", "remind"):
            setattr(p, k, value)


def leave_out(db: Session, p: PlannedMeeting, at: str) -> None:
    when = local(at)
    p.left_out = list(dict.fromkeys([*(p.left_out or []), iso(when)]))
    if aware(p.starts_at) == when:
        _go_on(p, when)
    db.flush()


def _go_on(p: PlannedMeeting, after: datetime) -> None:
    """The next time of one that repeats."""
    if (at := _next(p, after + timedelta(seconds=1))) is None:
        p.status = "held"
    else:
        p.starts_at, p.told = at, ""


def cancel(db: Session, p: PlannedMeeting, only: str | None = None) -> None:
    if only and p.repeats:
        leave_out(db, p, only)
    else:
        p.status = "cancelled"
    db.flush()


def begin(db: Session, p: PlannedMeeting, page: str = "") -> Meeting:
    """Now, whether its time has come or not."""
    if p.status == "cancelled":
        raise ValueError("This meeting was cancelled.")
    on = meeting.now(db)
    if on is not None and on.id == p.meeting_id:
        return on
    keys = [k for k in p.people if (a := db.get(Agent, UUID(k))) is not None and a.status == "active"] if p.people else [x["key"] for x in meeting.people(db)]
    from agentoodle.overseer import invitations

    asked = p.asked or {}
    m = meeting.begin(db, p.title, keys, page, [*([f"Why {invitations.called_by(p)} called this meeting: {asked.get('why')}"] if asked.get("by") else []), *(p.agenda or []), *(f"To decide by the person: {d}" for d in asked.get("decide") or [])])
    p.answer = "yes" if p.answer else ""
    p.meeting_id = m.id
    if p.repeats:
        _go_on(p, max(aware(p.starts_at), _now()) if aware(p.starts_at) - _now() < timedelta(hours=1) else _now())
    else:
        p.status = "held"
    db.flush()
    return m


# ------------------------------------------------------------------------------------------------ what stands in it
def _planned(db: Session, first: datetime, last: datetime) -> list[dict[str, Any]]:
    out = []
    for p in db.scalars(select(PlannedMeeting).where(PlannedMeeting.status.in_(("planned", "missed")), PlannedMeeting.starts_at < last)):
        if not p.repeats:
            out += [shown(db, p)] if aware(p.starts_at) >= first else []
        else:
            out += [shown(db, p, t) for t in _times(p.repeats, p.zone, max(first, aware(p.starts_at)), last) if iso(t) not in (p.left_out or [])]
    return out


def _schedules(db: Session, first: datetime, last: datetime) -> list[dict[str, Any]]:
    out, names = [], {}
    for s in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True))):
        told = s.execution_mode == "notify"
        about = {"kind": "reminder" if told else "job", "title": str((s.plan_json or {}).get("message") or s.name) if told else s.name, "about": "" if told else s.prompt, "repeats": "" if s.cron_expression.startswith("@") else s.cron_expression, "minutes": 15 if told else 30,
                 "people": _people(db, [str(i) for i in s.agent_ids or [] if names.setdefault(str(i), True)]), "schedule": str(s.id)}
        try:
            times = [aware(s.next_run_at)] if s.cron_expression == ONCE else [] if s.cron_expression.startswith("@") else list(_times(s.cron_expression, s.timezone or "UTC", max(first, _now()), last))
        except (ValueError, KeyError):
            continue
        days: dict[Any, list[datetime]] = {}
        for t in times:
            if first <= t < last:
                days.setdefault(t.astimezone(ZoneInfo(zone())).date(), []).append(t)
        for day, those in days.items():
            if len(those) > OFTEN:
                out.append({**about, "id": f"{s.id}:{day}", "start": iso(those[0]), "end": iso(those[-1]), "times": len(those)})
            else:
                out += [{**about, "id": f"{s.id}:{iso(t)}", "start": iso(t), "end": iso(t + timedelta(minutes=about["minutes"]))} for t in those]
    return out


def _held(db: Session, first: datetime, last: datetime) -> list[dict[str, Any]]:
    return [{"id": str(m.id), "kind": "held", "title": m.title or m.topic or "Meeting", "start": iso(m.created_at), "end": iso(m.ended_at), "people": _people(db, m.people), "minutes_of_it": m.minutes or {}, "agenda": m.agenda or []}
            for m in db.scalars(select(Meeting).where(Meeting.created_at >= first, Meeting.created_at < last, Meeting.ended_at.is_not(None)))]


def items(db: Session, first: datetime, last: datetime) -> list[dict[str, Any]]:
    return sorted([*_planned(db, first, last), *_schedules(db, first, last), *_held(db, first, last)], key=lambda i: i["start"] or "")


def ahead(db: Session, days: int = 14) -> list[dict[str, Any]]:
    """The planned meetings of the next days, as the Overseer has them at hand while it talks."""
    here = ZoneInfo(zone())
    return [{"number": p["id"], "title": p["title"], "begins": local(p["start"]).astimezone(here).strftime("%a %d %b %Y %H:%M"), "minutes": p["minutes"], "with": [x["name"] for x in p["people"]] or "everybody", **({"repeats": p["repeats"]} if p["repeats"] else {}), **({"agenda": p["agenda"]} if p["agenda"] else {}),
             **({"called_by": i["by"], "why": i["why"], "to_decide": i["decide"], "their_answer": "not given yet" if i["answer"] == "open" else i["answer"]} if (i := p["invitation"]) else {})}
            for p in sorted(_planned(db, _now() - LATE, _now() + timedelta(days=days)), key=lambda p: p["start"]) if p["status"] == "planned"]


def soon(db: Session) -> list[dict[str, Any]]:
    """What the page reminds of: begins within its time of notice, or has begun and waits for them."""
    now = _now()
    return [{**shown(db, p), "in_minutes": round((aware(p.starts_at) - now).total_seconds() / 60)} for p in db.scalars(select(PlannedMeeting).where(PlannedMeeting.status == "planned", PlannedMeeting.starts_at < now + timedelta(days=1)).order_by(PlannedMeeting.starts_at))
            if now >= aware(p.starts_at) - timedelta(minutes=p.remind) and now < aware(p.starts_at) + timedelta(minutes=p.minutes)]


# ------------------------------------------------------------------------------------------------ telling of it (scheduler.py)
def tell(db: Session, now: datetime | None = None) -> int:
    """Called every few seconds: who is to be told that a meeting comes or begins, and what was missed."""
    now, n = now or _now(), 0
    for p in db.scalars(select(PlannedMeeting).where(PlannedMeeting.status == "planned", PlannedMeeting.starts_at < now + timedelta(days=1)).with_for_update(skip_locked=True)):
        start, what = aware(p.starts_at), iso(p.starts_at)
        if now >= start + timedelta(minutes=p.minutes) + LATE:
            if p.repeats:
                _go_on(p, now)
            else:
                p.status = "missed"
            continue
        if now >= start and p.told != f"{what} begins":
            p.told, title, left = f"{what} begins", "Your meeting begins now" if now < start + timedelta(minutes=2) else "Your meeting waits for you", 0
        elif p.remind and start > now >= start - timedelta(minutes=p.remind) and not p.told.startswith(what):
            p.told, left = f"{what} comes", max(1, round((start - now).total_seconds() / 60))
            title = f"Meeting in {left} {'minute' if left == 1 else 'minutes'}"
        else:
            continue
        who = ", ".join(x["name"] for x in _people(db, p.people)) or "all agents"
        text = f"{p.title}, at {start.astimezone(ZoneInfo(p.zone)).strftime('%H:%M')} with {who}." + (f" To talk about: {'; '.join(p.agenda)}." if p.agenda else "")
        add_execution_event(db, "notify", f"{title}: {text}", level="warning", details={"title": title, "message": text, "source": "calendar", "planned": str(p.id), "open": f"#/calendar?meeting={p.id}", "urgency": "high"})
        n += 1
    return n
