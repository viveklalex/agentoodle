"""What the platform does by itself, for the person: why, what came of it, what it cost, and what it needs from them."""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agentoodle import activities
from agentoodle.db import get_db
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/activities", tags=["activities"], dependencies=[Depends(require_api_key)])


class Answer(BaseModel):
    option: int


class Feedback(BaseModel):
    useful: bool | None = None


class AutonomySettings(BaseModel):
    mode: str | None = None
    daily_token_budget: int | None = None
    clear_rules: bool = False
    attention: dict[str, int] | None = None                  # how many pieces of work of each kind it may give itself in a day
    contract: dict[str, int] | None = None                   # agents, minutes and tokens each of them gets at most


def _one(db: Session, activity_id: uuid.UUID) -> activities.Activity:
    a = db.get(activities.Activity, activity_id)
    if a is None:
        raise HTTPException(status_code=404, detail="Not found")
    return a


@router.get("")
def page(db: Session = Depends(get_db)) -> dict[str, Any]:
    return activities.page(db)


@router.post("/dismiss-all")
def dismiss_all(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"ok": True, "dismissed": activities.dismiss_all(db)}


@router.post("/settings")
def update_settings(body: AutonomySettings, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return {"ok": True, "settings": activities.update_settings(db, mode=body.mode, daily_token_budget=body.daily_token_budget, clear_rules=body.clear_rules, attention=body.attention, contract=body.contract)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/{activity_id}/answer")
def answer(activity_id: uuid.UUID, body: Answer, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return activities._card(db, activities.answer(db, _one(db, activity_id), body.option))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{activity_id}/stop")
def stop(activity_id: uuid.UUID, db: Session = Depends(get_db)) -> dict[str, Any]:
    return activities._card(db, activities.stop(db, _one(db, activity_id)))


@router.post("/{activity_id}/feedback")
def feedback(activity_id: uuid.UUID, body: Feedback, db: Session = Depends(get_db)) -> dict[str, Any]:
    a = _one(db, activity_id)
    a.feedback = 0 if body.useful is None else 1 if body.useful else -1
    db.commit()
    return activities._card(db, a)
