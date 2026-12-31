"""The page Together: when the person was last there, what Agentoodle thought of by itself, and the diary both write."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle import together
from agentoodle.db import get_db
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/together", tags=["together"], dependencies=[Depends(require_api_key)])


class Switch(BaseModel):
    on: bool


class Entry(BaseModel):
    text: str = Field(min_length=1)
    day: date | None = None


class Feedback(BaseModel):
    useful: bool | None = None


def _one(db: Session, entry_id: uuid.UUID) -> together.DiaryEntry:
    e = db.get(together.DiaryEntry, entry_id)
    if e is None:
        raise HTTPException(status_code=404, detail="This entry no longer exists.")
    return e


def _text(body: Entry) -> str:
    if not body.text.strip():
        raise HTTPException(status_code=422, detail="Write something first.")
    return body.text.strip()


@router.get("")
def page(before: date | None = None, db: Session = Depends(get_db)) -> dict[str, Any]:
    out = together.page(db, before)
    db.commit()
    return out


@router.put("")
def switch(body: Switch, db: Session = Depends(get_db)) -> dict[str, Any]:
    together.switch(db, body.on)
    return together.page(db)


@router.post("/diary")
def write(body: Entry, db: Session = Depends(get_db)) -> dict[str, Any]:
    today = together._now().astimezone(together._zone()).date()
    if body.day and body.day > today:
        raise HTTPException(status_code=422, detail="That day has not come yet.")
    db.add(together.DiaryEntry(day=body.day or today, by="you", text=_text(body)))
    db.commit()
    return together.page(db)


@router.put("/diary/{entry_id}")
def change(entry_id: uuid.UUID, body: Entry, db: Session = Depends(get_db)) -> dict[str, Any]:
    e = _one(db, entry_id)
    if e.by != "you":
        raise HTTPException(status_code=409, detail="This one is mine. You can delete it.")
    if (text := _text(body)) != e.text:
        e.text, e.read = text, False                     # it is answered and remembered anew
    db.commit()
    return together.page(db)


@router.delete("/diary/{entry_id}")
def delete(entry_id: uuid.UUID, db: Session = Depends(get_db)) -> dict[str, Any]:
    e = _one(db, entry_id)
    for answer in db.scalars(select(together.DiaryEntry).where(together.DiaryEntry.about == e.id)):
        db.delete(answer)
    db.delete(e)
    db.commit()
    return together.page(db)


@router.get("/next")
def next_for_you(db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle import ahead

    return ahead.next_for_you(db)


@router.get("/ahead")
def lies_ahead(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Everything that has not happened yet, in one form, whoever keeps it."""
    from agentoodle import ahead

    return ahead.everything(db)


class Word(BaseModel):
    answer: str                                    # do | later | done | never
    until: str = ""


@router.post("/ahead/{ident}")
def answer_ahead(ident: str, body: Word, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle import ahead

    out = ahead.answer(db, ident, body.answer, body.until)
    if not out["ok"]:
        raise HTTPException(status_code=404, detail=out["error"])
    return out


@router.post("/thoughts/{thought_id}/feedback")
def feedback(thought_id: uuid.UUID, body: Feedback, db: Session = Depends(get_db)) -> dict[str, Any]:
    if db.get(together.Thought, thought_id) is None:
        raise HTTPException(status_code=404, detail="Not found")
    together.react(db, thought_id, body.useful)
    return together.page(db)
