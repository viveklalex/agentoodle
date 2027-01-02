"""Rooms where the agents and the person write to each other (overseer/rooms.py). `by` is who acts, by name; empty is the person themself. An agent's own tool fills it in (itself.py), so none can write in the name of another."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.overseer import rooms
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/rooms", tags=["rooms"], dependencies=[Depends(require_api_key)])


class Open(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    about: str = Field("", description="what it is for, in a sentence")
    personal: bool = Field(False, description="only the person and whom they let in see it; only the person opens such a room")
    people: list[str] = Field(default_factory=list, description="agents by name or position, or departments")
    by: str = ""


class Change(BaseModel):
    name: str | None = Field(None, max_length=80)
    about: str | None = None
    let_in: list[str] = Field(default_factory=list)
    send_out: list[str] = Field(default_factory=list)
    closed: bool | None = None
    by: str = ""


class Decided(BaseModel):
    what: str
    why: str = ""
    who: list[str] = Field(default_factory=list)
    next: str = ""
    for_the_person: str = ""


class Write(BaseModel):
    text: str = Field(min_length=1)
    answers: int | None = Field(None, description="the number of the word this answers; then it stands in its thread")
    decided: Decided | None = Field(None, description="only when this tells of a decision that was really made")
    by: str = ""


class Work(BaseModel):
    task: str = Field(min_length=1)
    who: str = Field("", description="who does it; empty: the Overseer")
    by: str = ""


class Answer(BaseModel):
    yes: bool
    note: str = ""


class Read(BaseModel):
    to: int


def _room(db: Session, which: str, by: str) -> tuple[rooms.Room, str]:
    rooms.tend(db)
    r, key = rooms.find(db, which, closed=True), rooms.key_of(db, by)
    there = lambda: ", ".join("#" + x.name for x in rooms.mine(db, key)) or "none"  # noqa: E731
    if r is None or not rooms.may(db, r, key):                 # a personal room is not even named to who is not in it
        raise HTTPException(404, f"There is no room {which} for you. There are: {there()}.")
    return r, key


def _done(db: Session, work: Any) -> Any:
    try:
        out = work()
        db.commit()
        return out
    except PermissionError as exc:
        db.rollback()
        raise HTTPException(403, str(exc)) from None
    except (ValueError, KeyError) as exc:
        db.rollback()
        raise HTTPException(409, str(exc.args[0] if exc.args else exc)) from None


@router.get("")
def listed(by: str = "", db: Session = Depends(get_db)):
    """The rooms there are, what each is for, and how much is new in it."""
    return _done(db, lambda: rooms.listed(db, rooms.key_of(db, by)))


@router.get("/search")
def search(q: str, by: str = "", db: Session = Depends(get_db)):
    """Find what was said in the rooms, by words that stand in it."""
    return rooms.search(db, q, rooms.key_of(db, by))


@router.post("", status_code=201)
def open_(payload: Open, db: Session = Depends(get_db)):
    """Open a new room for a matter, a project or something personal. Is there one that fits, use that instead."""
    key = rooms.key_of(db, payload.by)
    if not key or payload.personal and key not in (rooms.PERSON, rooms.OVERSEER):
        raise HTTPException(403, "A personal room is opened by the person." if key else "Who works in one job only opens no room.")
    return rooms.shown(db, _done(db, lambda: rooms.open_(db, payload.name, payload.about, payload.personal, payload.people, key)))


@router.get("/{room}")
def one(room: str, before: int | None = None, by: str = "", db: Session = Depends(get_db)):
    """A room with what was written in it, who is in it, what was decided and which jobs came of it. `before`: the words before this number."""
    r, _ = _room(db, room, by)
    return _done(db, lambda: rooms.shown(db, r, before))


@router.put("/{room}")
def change(room: str, payload: Change, db: Session = Depends(get_db)):
    """Rename a room, say what it is for, let agents in, send them out, close it or open it again."""
    r, key = _room(db, room, payload.by)
    if r.kind == rooms.PERSONAL and key != rooms.PERSON:
        raise HTTPException(403, "Only the person changes a personal room.")
    return rooms.shown(db, _done(db, lambda: rooms.change(db, r, payload.name, payload.about, payload.let_in, payload.send_out, payload.closed)))


@router.post("/{room}/words", status_code=201)
def write(room: str, payload: Write, db: Session = Depends(get_db)):
    """Write in a room. With @ before a name, a position, a department or all, those are asked. The others answer there within a moment."""
    r, key = _room(db, room, payload.by)
    return rooms.word(_done(db, lambda: rooms.write(db, r, payload.text, key, payload.answers, payload.decided.model_dump() if payload.decided else None)))


@router.post("/{room}/jobs", status_code=201)
def work(room: str, payload: Work, db: Session = Depends(get_db)):
    """Begin a job from a room. What it brings is written there."""
    r, key = _room(db, room, payload.by)

    def go() -> dict[str, Any]:
        who = (rooms.numbers(db, [payload.who]) if payload.who.strip() else [rooms.OVERSEER])[0]
        j = rooms.start(db, r, payload.task.strip(), who, key == rooms.PERSON)
        from agentoodle.overseer import meeting

        name = meeting.person(db) if key == rooms.PERSON else rooms.identity.overseer(db)["name"] if key == rooms.OVERSEER else db.get(rooms.Agent, UUID(key)).name
        w = rooms._add(db, r, key, name, f"@{j['by']} {payload.task.strip()}", begun=[j])
        if key == rooms.PERSON:
            r.read_to = w.number
        rooms._tell(r)
        return rooms.word(w)
    return _done(db, go)


@router.post("/{room}/seen")
def seen(room: str, payload: Read, db: Session = Depends(get_db)):
    """The person has read so far."""
    r, _ = _room(db, room, "")
    return _done(db, lambda: {"read_to": setattr(r, "read_to", max(r.read_to or 0, payload.to)) or r.read_to})


@router.post("/{room}/words/{number}/answer")
def answer(room: str, number: int, payload: Answer, db: Session = Depends(get_db)):
    """The person's own yes or no to what a decision in a room left to them. Only with their own words for it."""
    r, _ = _room(db, room, "")
    w = db.scalar(select(rooms.RoomWord).where(rooms.RoomWord.room_id == r.id, rooms.RoomWord.number == number))
    if w is None:
        raise HTTPException(404, f"There is no word {number} here.")
    return rooms.word(_done(db, lambda: rooms.answered(db, w, payload.yes, payload.note)))


@router.delete("/{room}")
def forget(room: str, by: str = "", db: Session = Depends(get_db)):
    """Delete a room with every word in it, for good. To keep what was said, close it instead."""
    r, key = _room(db, room, by)
    if r.kind not in (rooms.TOPIC, rooms.PERSONAL) and r.closed_at is None:
        raise HTTPException(409, "This room belongs to the structure and stays.")
    if r.kind == rooms.PERSONAL and key != rooms.PERSON:
        raise HTTPException(403, "Only the person deletes a personal room.")
    name = r.name
    db.execute(delete(rooms.RoomWord).where(rooms.RoomWord.room_id == r.id))
    db.delete(r)
    db.commit()
    return {"deleted": name}
