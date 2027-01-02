"""Meetings of the person with their agents: who can come, hold one, what was said, what stays of it."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.overseer import meeting
from agentoodle.security import require_api_key
from agentoodle.timeutil import iso
from agentoodle.voice import identity
from agentoodle.voice.models import Meeting, MeetingWord

router = APIRouter(prefix="/api/v1/meetings", tags=["meetings"], dependencies=[Depends(require_api_key)])


class Begin(BaseModel):
    topic: str = ""
    with_: list[str] | None = Field(None, alias="with", description="numbers or names of agents; left out: who is at work, else who has done something, else all")
    page: str = Field("", max_length=64)


class Here(BaseModel):
    page: str = Field("", max_length=64)


class Said(BaseModel):
    text: str = Field(min_length=1)
    spoken: bool = False


class Heard(BaseModel):
    how: str = Field("heard", pattern="^(heard|interrupted)$")
    text: str | None = None


class With(BaseModel):
    call: list[str] = []
    let_go: list[str] = []


def _on(db: Session, number: UUID) -> Meeting:
    m = db.get(Meeting, number)
    if m is None:
        raise HTTPException(404, "There is no such meeting.")
    if m.ended_at is not None:
        raise HTTPException(409, "This meeting is over.")
    return m


@router.get("/now")
def now(page: str = "", db: Session = Depends(get_db)):
    """The meeting that is on, if there is one, and everybody who could be called, with what each does and did. `page`: the one that holds it says so that it is still there."""
    m, them, me = meeting.now(db), meeting.people(db), identity.overseer(db)
    if m is not None and page and m.page == page:
        m.seen_at = datetime.now(timezone.utc)
    out = {"meeting": meeting.shown(db, m) if m else None, "overseer": {k: me.get(k) for k in ("key", "name", "hue", "tone", "personality")}, "people": them, "invited": meeting.invited(them),
           "earlier": [{"id": str(x.id), "title": x.title or x.topic or "Meeting", "at": iso(x.created_at)} for x in db.scalars(select(Meeting).where(Meeting.ended_at.is_not(None)).order_by(Meeting.created_at.desc())) if x.minutes]}
    db.commit()
    return out


@router.get("/on")
def on(db: Session = Depends(get_db)):
    """Whether the person sits in a meeting just now. Then the Overseer is there, and no other microphone of the platform listens. `waits`: its window is closed or is being loaded again."""
    m = meeting.now(db)
    db.commit()
    return {"on": bool(m and m.page), "waits": bool(m and not m.page)}


@router.get("/finished")
def finished(db: Session = Depends(get_db)):
    """Agents whose work is over and who can be called in to tell of it."""
    return meeting.finished(db)


class Among(BaseModel):
    by: str = Field(description="your own name: who calls the meeting")
    topic: str = Field(min_length=1, max_length=200)
    with_: list[str] = Field(alias="with", description="names of agents, departments or levels")
    points: list[str] = Field(default_factory=list, description="what has to be settled, one line each")


def _known(db: Session, some: list[str] | None) -> list[str] | None:
    try:
        return None if some is None else meeting._numbers(db, some)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("", status_code=201)
def begin(payload: Begin, db: Session = Depends(get_db)):
    """Begin a meeting, with a matter to talk about if there is one. It is held on the Agents page."""
    m = meeting.begin(db, payload.topic, _known(db, payload.with_), payload.page)
    db.commit()
    return meeting.shown(db, m)


@router.post("/among-agents")
async def among(payload: Among):
    """Agents, leaders and departments meet among themselves, without the person, to talk something over and decide it. Gives back what was said and decided; the work that follows is then done by who called it. What the person has to decide goes to them."""
    from agentoodle.activities import ask

    try:
        return await meeting.among(payload.by, payload.topic, payload.with_, payload.points, ask)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/{number}")
def one(number: UUID, db: Session = Depends(get_db)):
    """One meeting: who was there, every word, and what stays of it."""
    m = db.get(Meeting, number)
    if m is None:
        raise HTTPException(404, "There is no such meeting.")
    return meeting.shown(db, m)


@router.post("/{number}/join")
def join(number: UUID, payload: Here, db: Session = Depends(get_db)):
    """The meeting goes on in this window."""
    m = _on(db, number)
    m.page, m.seen_at = payload.page, datetime.now(timezone.utc)
    db.commit()
    return meeting.shown(db, m)


@router.post("/{number}/away")
def away(number: UUID, payload: Here, db: Session = Depends(get_db)):
    """The window that held it was closed or loaded again. The meeting waits half an hour for the person."""
    m = db.get(Meeting, number)
    if m is not None and m.ended_at is None and m.page == payload.page:
        m.page = ""
        db.commit()
    return {"ok": True}


@router.post("/{number}/next")
async def next_(number: UUID, payload: Here):
    """Who speaks next, and what. `word` is empty when the person said something meanwhile."""
    from agentoodle.activities import ask

    try:
        return {"word": await meeting.next_(number, payload.page, ask)}
    except LookupError as exc:
        raise HTTPException(409, str(exc.args[0])) from exc


@router.post("/{number}/say")
def say(number: UUID, payload: Said, db: Session = Depends(get_db)):
    """The person says something in the meeting."""
    w = meeting.said(db, _on(db, number), payload.text.strip(), payload.spoken)
    db.commit()
    return meeting.word(w)


@router.post("/{number}/words/{word}")
def heard(number: UUID, word: UUID, payload: Heard, db: Session = Depends(get_db)):
    """A word of an agent was heard, or the person broke in and only `text` of it was."""
    if (m := db.get(Meeting, number)) is not None:
        meeting.heard(db, m, word, payload.how, payload.text)
        db.commit()
    return {"ok": True}


@router.post("/{number}/with")
def with_(number: UUID, payload: With, db: Session = Depends(get_db)):
    """Call somebody into the meeting, or let somebody go."""
    m = _on(db, number)
    call, let_go = _known(db, payload.call), _known(db, payload.let_go)
    there = {p["key"] for p in meeting.people(db, [*(m.people or []), *call])}
    m.people = [k for k in dict.fromkeys([*(m.people or []), *call]) if k in there and k not in let_go]
    m.sent_away = [k for k in dict.fromkeys([*(m.sent_away or []), *let_go]) if k not in call]
    db.commit()
    return meeting.shown(db, m)


@router.post("/{number}/end")
async def end(number: UUID):
    """End the meeting. What was agreed is written down."""
    from agentoodle.activities import ask

    try:
        return await meeting.end(number, ask)
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from exc


@router.delete("/{number}")
def forget(number: UUID, db: Session = Depends(get_db)):
    """Delete a meeting with every word of it, for good. Jobs that began in it stay."""
    n = db.execute(delete(MeetingWord).where(MeetingWord.meeting_id == number)).rowcount
    db.execute(delete(Meeting).where(Meeting.id == number))
    db.commit()
    return {"deleted": n}
