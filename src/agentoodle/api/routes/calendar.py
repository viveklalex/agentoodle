"""The calendar: meetings with agents that are planned, held or cancelled, beside the jobs and reminders that have a time."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from agentoodle.db import PlatformSession, get_db
from agentoodle.overseer import calendar, invitations, meeting
from agentoodle.scheduling import reminders
from agentoodle.security import require_api_key
from agentoodle.voice.models import PlannedMeeting
from agentoodle.whereabouts import zone

router = APIRouter(prefix="/api/v1/calendar", tags=["calendar"], dependencies=[Depends(require_api_key)])


class Plan(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    starts_at: str = Field(description="ISO time; without a zone it is the person's own, as 2027-01-03T16:00")
    minutes: int = 30
    people: list[str] = Field(default_factory=list, description="numbers or names of agents; empty: everybody there is when it begins")
    agenda: list[str] = []
    repeats: str = Field("", description="a cron expression in the person's time, as 0 16 * * 1-5; empty: once")
    remind: int = Field(15, description="so many minutes before they are told")


class Change(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=200)
    starts_at: str | None = None
    minutes: int | None = None
    people: list[str] | None = Field(None, description="numbers or names of agents")
    agenda: list[str] | None = None
    repeats: str | None = None
    remind: int | None = None
    only: str | None = Field(None, description="of one that repeats, only the time that begins then")
    by: str = Field("", description="the agent that changes it of its own accord; the person who was invited is asked anew then. Empty: the person wants it")


class Which(BaseModel):
    only: str | None = Field(None, description="of one that repeats, only the time that begins then")


class About(BaseModel):
    title: str = ""
    people: list[str] = []


class Here(BaseModel):
    page: str = Field("", max_length=64)


def _one(db: Session, number: UUID) -> PlannedMeeting:
    if (p := db.get(PlannedMeeting, number)) is None:
        raise HTTPException(404, "There is no such meeting in the calendar.")
    return p


def _done(db: Session, work: Any) -> Any:
    try:
        out = work()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return out


@router.get("")
def items(first: datetime, last: datetime, db: Session = Depends(get_db)):
    """Everything that has a time between the two: planned meetings, meetings that were held, jobs that run by a plan, reminders."""
    return {"items": _done(db, lambda: calendar.items(db, calendar.local(first), calendar.local(last)))}


@router.get("/soon")
def soon(db: Session = Depends(get_db)):
    """Meetings that begin in a moment or have begun and wait for the person."""
    return calendar.soon(db)


@router.post("/meetings", status_code=201)
def plan(payload: Plan, db: Session = Depends(get_db)):
    """Plan a meeting with agents, once or again and again."""
    p = _done(db, lambda: calendar.plan(db, payload.title, payload.starts_at, payload.minutes, payload.agenda, payload.people, payload.repeats, payload.remind))
    return {**calendar.shown(db, p), "beside": calendar._beside(db, p)}


@router.get("/meetings/{number}")
def one(number: UUID, db: Session = Depends(get_db)):
    """One planned meeting."""
    return calendar.shown(db, _one(db, number))


@router.patch("/meetings/{number}")
def change(number: UUID, payload: Change, db: Session = Depends(get_db)):
    """Move a planned meeting to another time, or change its length, people, agenda or title."""
    p, new = _one(db, number), payload.model_dump(exclude_none=True)
    by = new.pop("by", "")

    def work() -> PlannedMeeting:
        if by and "starts_at" in new and (busy := invitations.clash(db, calendar.local(new["starts_at"]), new.get("minutes") or p.minutes, p.id)):
            raise ValueError(f"The person has something else then: {busy}.")
        got = calendar.change(db, p, new.pop("only", None), **new)
        if "starts_at" in new:
            invitations.moved(db, got, by)
        return got
    p = _done(db, work)
    return {**calendar.shown(db, p), "beside": calendar._beside(db, p)}


@router.post("/meetings/{number}/cancel")
def cancel(number: UUID, payload: Which, db: Session = Depends(get_db)):
    """Cancel a planned meeting, or one time of it."""
    p = _one(db, number)
    _done(db, lambda: calendar.cancel(db, p, payload.only))
    return calendar.shown(db, p)


class Invite(BaseModel):
    by: str = Field(description="your own name: who calls the meeting")
    title: str = Field(min_length=1, max_length=200)
    why: str = Field(min_length=1, description="what is serious about it, in one or two sentences")
    decide: list[str] = Field(default_factory=list, description="what the person has to decide, one line each")
    when: str = Field("", description="the person's local time as 2027-01-03T16:00, an hour at which a person is up; empty: in an hour, or as soon as they are free after it")
    minutes: int = 30
    people: list[str] = Field(default_factory=list, description="who else comes: agents, departments, levels")
    join: str = Field("", description="the number of an open invitation about the same matter: yours is added to it")
    another: bool = Field(False, description="true when there are open invitations and none of them is about this")


class Answer(BaseModel):
    answer: str = Field(description="yes, no or another time")
    when: str = Field("", description="with another time: the person's local time as 2027-01-03T16:00")
    note: str = Field("", description="what they said to it")


@router.post("/invitations")
def invite(payload: Invite, db: Session = Depends(get_db)):
    """Agents, leaders and departments ask the person to a meeting, when something serious has to be discussed or decided with them. Small things are written or told instead. Never two things at one time: is the hour taken, it is the next free one."""
    return _done(db, lambda: invitations.invite(db, **payload.model_dump()))


@router.post("/meetings/{number}/answer")
def answer(number: UUID, payload: Answer, db: Session = Depends(get_db)):
    """Answer an invitation as the person said it: they come, they do not, or another time suits them. Only with their own words for it."""
    p = _one(db, number)
    return calendar.shown(db, _done(db, lambda: invitations.answer(db, p, payload.answer, payload.when, payload.note)))


@router.post("/meetings/{number}/begin")
def begin(number: UUID, payload: Here, db: Session = Depends(get_db)):
    """Hold a planned meeting now. It goes on on the Agents page."""
    p = _one(db, number)
    return meeting.shown(db, _done(db, lambda: calendar.begin(db, p, payload.page)))


class Remind(BaseModel):
    message: str = Field(min_length=1, max_length=900)
    when: str = Field("", description="the person's local time as 2027-01-03T18:00; not needed when it repeats")
    repeats: str = Field("", description="a cron expression in the person's time; empty: once")


def _reminded(db: Session, got: dict[str, Any]) -> dict[str, Any]:
    if not got.get("ok"):
        db.rollback()
        raise HTTPException(422, got.get("error") or "That did not work.")
    db.commit()
    return got


@router.post("/reminders", status_code=201)
def remind(payload: Remind, db: Session = Depends(get_db)):
    """Remind the person of something at a time, once or again and again."""
    return _reminded(db, reminders.create(db, payload.message, payload.when or None, payload.repeats or None, zone()))


@router.put("/reminders/{number}")
def change_reminder(number: UUID, payload: Remind, db: Session = Depends(get_db)):
    """Change a reminder: its words or its time."""
    got = reminders.create(db, payload.message, payload.when or None, payload.repeats or None, zone())
    if got.get("ok") and not (gone := reminders.cancel(db, str(number))).get("ok"):
        got = gone
    return _reminded(db, got)


@router.post("/reminders/{number}/cancel")
def cancel_reminder(number: UUID, db: Session = Depends(get_db)):
    """Cancel a reminder."""
    return _reminded(db, reminders.cancel(db, str(number)))


AGENDA = ("You are {me}, who leads the agents of {person}. They plan a meeting with agents and have given its title. Write what is to be talked about, in their language: two to five points, a few words each, in the order that makes sense, out of what these agents did, do and are for, and what waits for a "
          "decision. Concrete, nothing made up, nothing that fits any meeting. JSON: \"agenda\"")


@router.post("/agenda")
async def agenda(payload: About):
    """What could be talked about, proposed by the Overseer."""
    from agentoodle.activities import ask
    from agentoodle.llm.priority import llm_priority
    from agentoodle.overseer import aware
    from agentoodle.voice import identity

    with PlatformSession() as db:
        them = meeting.people(db)
        seen = {"title": payload.title or "none yet", "with": [{k: p.get(k) for k in ("name", "role", "description", "now", "did", "last")} for p in them if not payload.people or p["key"] in payload.people], "what_goes_on": aware.going_on(db)}
        me, name = identity.overseer(db)["name"], meeting.person(db)
        db.commit()
    with llm_priority("high"):
        got = await ask("decision", [{"role": "system", "content": AGENDA.format(me=me, person=name)}, {"role": "user", "content": json.dumps(seen, ensure_ascii=False, default=str)}],
                        {"type": "object", "required": ["agenda"], "properties": {"agenda": {"type": "array", "items": {"type": "string"}}}})
    return {"agenda": json.loads(got.get("content") or "{}").get("agenda") or []}
