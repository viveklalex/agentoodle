"""Agents ask the person to a meeting (owner, 2027-01-02): when something serious has to be talked about or decided. It stands in the calendar like every planned meeting, with who called it, why, and what is to be decided; the
person accepts, declines or names another time on the page, in the chat, by voice, or on their own linked Telegram.

Whether a matter is worth a meeting, and whether two are about the same, the agent that calls judges. What is fixed here is only what has to hold: the person is never in two places at once, and nobody says "sent" of what was not."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.orm import Session, object_session

from agentoodle.core import agents
from agentoodle.models import Agent
from agentoodle.overseer import calendar, meeting
from agentoodle.services.execution_events import add_execution_event
from agentoodle.timeutil import aware, iso
from agentoodle.voice import identity
from agentoodle.voice.models import PlannedMeeting
from agentoodle.whereabouts import here, zone

OPEN, YES, NO = "open", "yes", "no"
STEP = timedelta(minutes=15)
FAR = timedelta(days=14)                   # so far ahead a free time is looked for
_LOCK = 7_301_220


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------------------------------------ when the person is free
def _elsewhere(db: Session) -> list[tuple[datetime, datetime, str]]:
    """What stands in the calendars the person connected. What lasts whole days (a holiday, a birthday) does not take the hours."""
    try:
        from agentoodle.overseer.vault.store import state_get, vault_session

        with vault_session() as vault:
            rows = state_get(vault, "calendar_events") or []
    except Exception:  # noqa: BLE001 - no calendar is connected, or it cannot be read here
        return []
    return [(aware(datetime.fromisoformat(e["start"])), aware(datetime.fromisoformat(e["end"])), str(e.get("summary") or "an appointment")) for e in rows if e.get("start") and e.get("end") and not e.get("all_day")]


def taken(db: Session, first: datetime, last: datetime, but: UUID | None = None) -> list[tuple[datetime, datetime, str]]:
    """Every meeting here is one of the person, so what is free for them is free for the agents as well."""
    planned = [(calendar.local(p["start"]), calendar.local(p["end"]), p["title"]) for p in calendar._planned(db, first - timedelta(days=1), last) if p["id"] != str(but) and p["status"] == "planned"]
    quiet = identity.quiet(db)
    return [t for t in [*planned, *_elsewhere(db), *([(_now(), aware(quiet), "they want quiet")] if quiet else [])] if t[0] < last and t[1] > first]


def clash(db: Session, start: datetime, minutes: int, but: UUID | None = None) -> str:
    end = start + timedelta(minutes=minutes)
    return ", ".join(dict.fromkeys(t[2] for t in taken(db, start, end, but)))


def free(db: Session, after: datetime, minutes: int, but: UUID | None = None, how_many: int = 1, like: datetime | None = None) -> list[datetime]:
    """The next free times after that, all within three hours of the hour that was wanted (`like`), on that day and the next ones: who asked for three in the afternoon is not given three at night."""
    here_, out, busy = ZoneInfo(zone()), [], taken(db, after, after + FAR, but)
    wanted = (like or after).astimezone(here_)
    at = after
    while at < after + FAR and len(out) < how_many:
        local = at.astimezone(here_)
        near = abs((local.hour * 60 + local.minute) - (wanted.hour * 60 + wanted.minute)) <= 180
        if at > _now() and near and not any(s < at + timedelta(minutes=minutes) and e > at for s, e, _ in busy):
            out.append(at)
            at += timedelta(hours=1)
        else:
            at += STEP
    return out


# ------------------------------------------------------------------------------------------------ inviting
def called_by(p: PlannedMeeting) -> str:
    """Who asked, by the name it has now: an agent that was given another name lost what it had asked for."""
    asked = p.asked or {}
    one = object_session(p).get(Agent, UUID(asked["by_id"])) if asked.get("by_id") and object_session(p) is not None else None
    return one.name if one is not None else str(asked.get("by") or "")


def settled(db: Session, event: Any) -> bool:
    """News of an invitation that was answered meanwhile is none any more: one that was declined was read out twenty minutes later (2027-01-02)."""
    number = (event.details or {}).get("planned")
    p = db.get(PlannedMeeting, UUID(str(number))) if number else None
    return bool(number) and (p is None or p.status != "planned" or p.answer not in ("", OPEN))


def shown(p: PlannedMeeting) -> dict[str, Any] | None:
    """What the invitation is, for the page, the Overseer and Telegram. None: the person planned it themselves."""
    asked = p.asked or {}
    return None if not asked.get("by") else {"by": called_by(p), "why": asked.get("why") or "", "decide": asked.get("decide") or [], "answer": p.answer or OPEN, "sent": asked.get("sent"), "not_sent": asked.get("not_sent") or ""}


def waiting(db: Session) -> list[PlannedMeeting]:
    return [p for p in db.scalars(select(PlannedMeeting).where(PlannedMeeting.status == "planned", PlannedMeeting.answer == OPEN).order_by(PlannedMeeting.starts_at)) if aware(p.starts_at) + timedelta(minutes=p.minutes) > _now()]


def _one_after_the_other(db: Session) -> None:
    """Two that want the same hour at the same moment: the second looks when the first stands in the calendar."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK})


def invite(db: Session, by: str, title: str, why: str, decide: list[str] | None, when: str = "", minutes: int = 30, people: list[str] | None = None, join: str = "", another: bool = False) -> dict[str, Any]:
    """{ok, meeting …}. Is the hour taken, it is the next free one, and that is said. `join`: the number of an open one about the same matter."""
    caller, name = agents.caller(db, by)
    points = [d.strip() for d in decide or [] if d.strip()]
    if not why.strip():
        raise ValueError("Say why it needs the person: what is serious about it, in one or two sentences.")
    _one_after_the_other(db)
    some = meeting._numbers(db, [*([name] if caller is not None else []), *(people or [])])
    there = waiting(db)
    if join:
        p = next((p for p in there if str(p.id) == join), None)
        if p is None:
            raise ValueError(f"There is no open invitation {join}. There are: {'; '.join(f'{p.id} {p.title}' for p in there) or 'none'}.")
        asked = dict(p.asked or {})
        p.asked = {**asked, "decide": list(dict.fromkeys([*(asked.get("decide") or []), *points])), "why": asked.get("why", "") if why.strip() in asked.get("why", "") else f"{asked.get('why', '')}\n{name}: {why.strip()}"}
        p.people = list(dict.fromkeys([*(p.people or []), *some]))
        db.flush()
        return {"ok": True, "joined": calendar.shown(db, p)}
    if there and not another:
        return {"ok": False, "not_invited_yet": "The person has open invitations already. Is one of them about the same matter, call again with its number in join, and it becomes one meeting. Is none of them, call again with another true.",
                "open": [{"number": str(p.id), "title": p.title, "begins": here(p.starts_at), **{k: v for k, v in (shown(p) or {}).items() if k in ("by", "why", "decide")}} for p in there]}
    wanted = calendar.local(when) if when else _now() + timedelta(hours=1)
    wanted = wanted.replace(minute=wanted.minute // 15 * 15, second=0, microsecond=0) + (STEP if not when else timedelta())
    if wanted < _now():
        raise ValueError(f"{here(wanted)} is over already.")
    busy = clash(db, wanted, minutes)
    at = wanted if not busy else next(iter(free(db, wanted, minutes)), None)
    if at is None:
        raise ValueError("The person has no free time in the next two weeks near that hour. Write it to them instead.")
    p = calendar.plan(db, title, at, minutes, None, some or None)
    p.asked, p.answer = {"by": name, **({"by_id": str(caller.id)} if caller is not None else {}), "why": why.strip(), "decide": points}, OPEN
    db.flush()
    begins = here(p.starts_at)
    add_execution_event(db, "notify", f"{name} asks you to a meeting: {p.title}, {begins}", level="warning", details={"title": f"{name} asks you to a meeting", "message": f"{p.title}, {begins}. {why.strip()}", "source": "calendar", "planned": str(p.id),
                                                                                                                          "open": f"#/calendar?meeting={p.id}", "urgency": "high"})
    return {"ok": True, "meeting": calendar.shown(db, p), "begins": begins, **({"moved": f"{here(wanted)} was taken ({busy}), so it is {begins}."} if busy else {}),
            "told": "It stands in their calendar and on their page. To Telegram it goes within seconds where one is linked; that is not done yet, so do not say that it was sent. They have not answered."}


def answer(db: Session, p: PlannedMeeting, how: str, when: str = "", note: str = "") -> PlannedMeeting:
    """The person's answer. Another time is a yes to that one; what else they have then is only said, they may meet when they like."""
    if p.status == "cancelled":
        raise ValueError("This meeting was cancelled.")
    if not p.answer:
        raise ValueError("They planned this meeting themselves; there is no invitation to answer.")
    if how == "another time":
        if not when:
            raise ValueError("Which time suits them? Ask for it.")
        calendar.change(db, p, starts_at=when)
    elif how == NO:
        calendar.cancel(db, p)
    elif how != YES:
        raise ValueError("An answer is yes, no, or another time.")
    p.answer = NO if how == NO else YES
    p.asked = {**(p.asked or {}), "answered": iso(_now()), **({"note": note.strip()} if note.strip() else {})}
    db.flush()
    add_execution_event(db, "invitation.answered", f"{p.title}: {how}", details={"planned": str(p.id), "by": called_by(p), "answer": how, "note": note, "starts_at": iso(p.starts_at)})
    return p


def of(db: Session, agent: Agent) -> str:
    """What became of the meetings one asked the person to, for its next piece of work."""
    out = []
    for p in db.scalars(select(PlannedMeeting).where(PlannedMeeting.answer != "", PlannedMeeting.created_at > _now() - timedelta(days=14)).order_by(PlannedMeeting.created_at)):
        asked = p.asked or {}
        if asked.get("by_id") == str(agent.id) or not asked.get("by_id") and asked.get("by") == agent.name:
            out.append(f"- {p.title}, {here(p.starts_at)}: " + ({OPEN: "not answered yet", YES: "they come" if p.status == "planned" else "it was held" if p.status == "held" else p.status, NO: "they declined"}.get(p.answer, p.answer)) + (f" ({asked['note']})" if asked.get("note") else ""))
    return "Meetings you asked the person to:\n" + "\n".join(out) if out else ""


def moved(db: Session, p: PlannedMeeting, by: str = "") -> None:
    """After an invitation got another time. By the person it is their answer; by an agent they are asked anew."""
    if p.answer in (OPEN, YES):
        p.answer = OPEN if by else YES
        db.flush()


def open_ones(db: Session) -> str:
    """For who answers the person in writing: "yes, I come" on Telegram is about one of these."""
    some = [f"- {p.id}: {p.title}, {here(p.starts_at)}, called by {called_by(p)}: {(p.asked or {}).get('why')}" for p in waiting(db)]
    return "Agents asked the person to these meetings, and they have not answered yet. Do they answer one in this talk, carry it out (tool platform: answer an invitation):\n" + "\n".join(some) if some else ""


# ------------------------------------------------------------------------------------------------ on their own Telegram (telegram_channel.py)
def outbound(db: Session, sent: set[str]) -> list[dict[str, Any]]:
    """What goes out now, each thing once: an invitation, again when somebody else moved it; that it was called off; that it begins soon."""
    out = []
    for p in db.scalars(select(PlannedMeeting).where(PlannedMeeting.answer != "", PlannedMeeting.starts_at > _now() - timedelta(hours=1)).order_by(PlannedMeeting.created_at)):
        asked, name = p.asked or {}, f"i:{p.id}"
        was = [s for s in sent if s.startswith(name)]
        now_ = f"{name}:{int(aware(p.starts_at).timestamp())}"
        when = f"{here(p.starts_at)}, {p.minutes} minutes"
        if p.status == "planned" and p.answer == OPEN and now_ not in sent:
            with_ = ", ".join(x["name"] for x in calendar._people(db, p.people))
            points = "\n".join(f"• {d}" for d in asked.get("decide") or [])
            out.append({"id": now_, "invitation": str(p.id), "text": f"📅 {'Moved: ' if was else ''}{meeting.called(called_by(p))} asks you to a meeting\n{p.title}\n{when}\nWith: {with_ or 'the Overseer'}\n\n{asked.get('why', '')}" + (f"\n\nTo decide:\n{points}" if points else ""),
                        "buttons": [("✅ I come", f"i:{p.id}:1"), ("🕒 Another time", f"i:{p.id}:t"), ("❌ No", f"i:{p.id}:0")]})
        elif p.status == "cancelled" and p.answer != NO and was and f"{name}:off" not in sent:
            out.append({"id": f"{name}:off", "text": f"📅 Called off: {p.title}, {when}"})
        elif p.status == "planned" and p.answer == YES and p.told.endswith(" comes") and f"{now_}:soon" not in sent and aware(p.starts_at) > _now():
            out.append({"id": f"{now_}:soon", "text": f"⏰ In {max(1, round((aware(p.starts_at) - _now()).total_seconds() / 60))} minutes: {p.title}. Open Agentoodle, Agents page, or say that you want to begin."})
    return out


def went_out(db: Session, item: dict[str, Any]) -> None:
    if (number := item.get("invitation")) and (p := db.get(PlannedMeeting, UUID(number))) is not None:
        p.asked = {**{k: v for k, v in (p.asked or {}).items() if k != "not_sent"}, "sent": iso(_now())}


def stuck(db: Session, why: str) -> None:
    """Telegram cannot be reached: it is tried again, and until then the page says that it has not arrived."""
    for p in waiting(db):
        if not (p.asked or {}).get("sent") and not (p.asked or {}).get("not_sent"):
            p.asked = {**(p.asked or {}), "not_sent": why[:200]}
            add_execution_event(db, "notify", f"The invitation to {p.title} has not reached Telegram", level="warning", details={"title": "An invitation has not reached Telegram", "source": "calendar", "planned": str(p.id), "open": f"#/calendar?meeting={p.id}", "urgency": "high",
                                                                                                                                         "message": f"{called_by(p)} asks you to a meeting: {p.title}, {here(p.starts_at)}. Telegram cannot be reached just now; it is tried again."})


def pressed(db: Session, number: str, what: str) -> tuple[str, list[tuple[str, str]]]:
    """A button on Telegram: what is said back, with buttons where there is something to choose."""
    p = db.get(PlannedMeeting, UUID(number))
    if p is None or p.status == "cancelled":
        return "This meeting was called off.", []
    if what == "t":
        some = free(db, max(aware(p.starts_at), _now()) + timedelta(minutes=p.minutes), p.minutes, p.id, 3, aware(p.starts_at))
        return "Which time? Choose one, or write me another.", [(here(t), f"i:{p.id}:{int(t.timestamp())}") for t in some]
    if what in ("1", "0"):
        answer(db, p, YES if what == "1" else NO)
    else:
        answer(db, p, "another time", iso(datetime.fromtimestamp(int(what), timezone.utc)))
    return (f"Declined: {p.title}." if what == "0" else f"See you {here(p.starts_at)}: {p.title}."), []
