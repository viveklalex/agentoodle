"""The user's profile: who they are and how they like to work. Every agent and the chat read it."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agentoodle import together, whereabouts
from agentoodle.agents import owner_model
from agentoodle.agents.fundamentals import PROFILE_FIELDS, load_profile, save_profile
from agentoodle.db import get_db
from agentoodle.overseer.owner_auth import signed_in
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/profile", tags=["profile"], dependencies=[Depends(require_api_key)])


@router.get("")
def get_profile(db: Session = Depends(get_db)):
    z = whereabouts.zone()
    return {"fields": PROFILE_FIELDS, "detected_timezone": z, "country": whereabouts.country(z), **load_profile(db)}


@router.get("/preview")
def preview_profile(db: Session = Depends(get_db)):
    """Exact text and estimated token cost injected into every agent prompt."""
    return owner_model.owner_preview(db)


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


@router.post("/position/refresh")
def refresh_position():
    """Ask this computer for a fresh reading when location sharing is on."""
    return whereabouts.take()


def _learned_payload(db: Session) -> dict[str, Any]:
    raw_notes = owner_model.learned(db).get("notes") or []
    notes = [{**n, "used": owner_model.counts(n), "status": owner_model.note_status(n)} for n in raw_notes]
    return {
        "notes": notes,
        "struck": owner_model.struck_items(db),
        "counts": {
            "active": sum(1 for n in notes if n["status"] == "active"),
            "pending": sum(1 for n in notes if n["status"] == "pending"),
            "conflict": sum(1 for n in notes if n["status"] == "conflict"),
        },
    }


@router.get("/learned")
def learned(db: Session = Depends(get_db)):
    """What was learned about how the owner wants things, with the words it was learned from."""
    return _learned_payload(db)


@router.post("/learned/{note_id}/confirm")
def confirm_note(note_id: str, db: Session = Depends(get_db)):
    if not owner_model.confirm(db, note_id):
        raise HTTPException(404, "This note is already gone")
    return _learned_payload(db)


@router.patch("/learned/{note_id}")
def edit_note(note_id: str, payload: dict[str, Any], db: Session = Depends(get_db)):
    text = str(payload.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "Note text cannot be empty")
    if not owner_model.edit(db, note_id, text):
        raise HTTPException(404, "This note is already gone")
    return _learned_payload(db)


@router.post("/learned/{note_id}/promote")
def promote_note(note_id: str, db: Session = Depends(get_db)):
    profile = owner_model.promote(db, note_id)
    if profile is None:
        raise HTTPException(404, "This note is already gone")
    return {**_learned_payload(db), "profile": {"fields": PROFILE_FIELDS, **profile}}


@router.post("/learned/restore")
def restore_note(payload: dict[str, Any], db: Session = Depends(get_db)):
    if not owner_model.restore_struck(db, str(payload.get("text") or "")):
        raise HTTPException(404, "Struck note not found")
    return _learned_payload(db)


@router.post("/learned/clear-pending")
def clear_pending_notes(db: Session = Depends(get_db)):
    removed = owner_model.clear_pending(db)
    return {**_learned_payload(db), "removed": removed}


@router.delete("/learned/{note_id}")
def strike(note_id: str, db: Session = Depends(get_db)):
    if not owner_model.strike(db, note_id):
        raise HTTPException(404, "This note is already gone")
    return _learned_payload(db)


@router.get("/memory")
def personal_memory(owner: bool = Depends(signed_in)):
    """All that is remembered about the person, with where each came from. The private part only for the owner who signed in."""
    from agentoodle.evomind import personal
    from agentoodle.overseer.vault.store import VaultLocked

    try:
        return {"entries": personal.entries("owner", private=owner), "signed_in": owner, "locked": 0 if owner else personal.locked()}
    except VaultLocked as exc:
        raise HTTPException(423, str(exc)) from exc


class Word(BaseModel):
    what: str
    text: str = ""


@router.post("/memory/{ident:path}")
def change_personal_memory(ident: str, body: Word, owner: bool = Depends(signed_in), db: Session = Depends(get_db)):
    """Confirm, edit or delete one of them."""
    from agentoodle.evomind import personal

    if not owner and ident.partition(":")[0] in ("vault", "document"):
        raise HTTPException(401, "Owner sign-in required")
    try:
        if not personal.change(db, ident, body.what, body.text):
            raise HTTPException(404, "This entry is already gone")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@router.put("")
def put_profile(payload: dict[str, Any], db: Session = Depends(get_db)):
    patch = {k: str(v)[:500] for k, v in payload.items() if k in PROFILE_FIELDS}
    if isinstance(payload.get("facts"), list):
        patch["facts_replace"] = list(dict.fromkeys(str(f).strip() for f in payload["facts"] if str(f).strip()))
    profile = save_profile(db, patch)
    db.commit()
    z = whereabouts.zone()
    return {"fields": PROFILE_FIELDS, "detected_timezone": z, "country": whereabouts.country(z), **profile}
