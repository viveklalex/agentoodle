"""The user's profile: who they are and how they like to work. Every agent and the chat read it."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from agentoodle import together, whereabouts
from agentoodle.agents import owner_model
from agentoodle.agents.fundamentals import PROFILE_FIELDS, load_profile, save_profile
from agentoodle.db import get_db
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/profile", tags=["profile"], dependencies=[Depends(require_api_key)])


@router.get("")
def get_profile(db: Session = Depends(get_db)):
    return {"fields": PROFILE_FIELDS, **load_profile(db)}


@router.post("/place")
def place(payload: dict[str, Any], behind: BackgroundTasks, db: Session = Depends(get_db)):
    """The owner's browser says which time zone it is in, each time a page is opened."""
    changed = whereabouts.seen(db, str(payload.get("timezone") or ""))
    behind.add_task(whereabouts.follow)
    behind.add_task(together.opened)
    return {"timezone": whereabouts.zone(), "country": whereabouts.country(whereabouts.zone()), "changed": changed}


@router.get("/position")
def position(db: Session = Depends(get_db)):
    """Whether the owner shares where they are, and what is known of it."""
    return whereabouts.position(db)


@router.put("/position")
def share_position(payload: dict[str, Any]):
    """The owner's switch. Only a plain true switches it on."""
    return whereabouts.share(payload.get("on") is True)


@router.get("/learned")
def learned(db: Session = Depends(get_db)):
    """What was learned about how the owner wants things, with the words it was learned from."""
    return {"notes": [{**n, "used": owner_model.counts(n)} for n in owner_model.learned(db).get("notes") or []]}


@router.delete("/learned/{note_id}")
def strike(note_id: str, db: Session = Depends(get_db)):
    if not owner_model.strike(db, note_id):
        raise HTTPException(404, "This note is already gone")
    return learned(db)


@router.put("")
def put_profile(payload: dict[str, Any], db: Session = Depends(get_db)):
    patch = {k: str(v)[:500] for k, v in payload.items() if k in PROFILE_FIELDS}
    if isinstance(payload.get("facts"), list):
        patch["facts_replace"] = [str(f)[:300] for f in payload["facts"] if str(f).strip()][:60]
    profile = save_profile(db, patch)
    db.commit()
    return {"fields": PROFILE_FIELDS, **profile}
