"""The faces of the agents (voice/faces.py): who looks how, the kept pictures, and other faces to choose from. A face is given with PUT /api/v1/voice/people/{who} {"face": {...}}."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.security import require_api_key
from agentoodle.voice import faces, identity
from agentoodle.voice.models import AgentFace

router = APIRouter(prefix="/api/v1/faces", tags=["agents"])
KEY = [Depends(require_api_key)]


class Picture(BaseModel):
    picture: str = Field(max_length=600_000, description="data:image/webp;base64,…")


class Tried(BaseModel):
    face: dict[str, Any] = Field(default_factory=dict, description="parts, in words: {\"glasses\": \"round\", \"hair\": \"bun\"}")


@router.get("", dependencies=KEY)
def everybody(db: Session = Depends(get_db)) -> dict[str, Any]:
    return faces.everybody(db)


@router.get("/{which}.webp")
def picture(which: str, db: Session = Depends(get_db)):
    """The kept picture. Without the key, as a page shows it with a plain <img>: a drawing of somebody who does not exist, under a number nobody guesses."""
    if (kept := db.get(AgentFace, which)) is None:
        raise HTTPException(404, "Not drawn yet.", headers={"Cache-Control": "no-store"})
    return Response(kept.picture, media_type=kept.kind, headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"})


@router.put("/{which}", dependencies=KEY)
def keep(which: str, payload: Picture, db: Session = Depends(get_db)) -> dict[str, Any]:
    """The page that drew it gives it here."""
    try:
        faces.keep(db, which, payload.picture)
        db.commit()
        if not faces.everybody(db)["to_draw"]:
            faces.tell()                                        # the other open pages can load them now
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except IntegrityError:                                     # two pages drew it in the same moment: it is the same picture
        db.rollback()
    return {"ok": True}


def _of(db: Session, who: str) -> dict[str, Any]:
    try:
        return identity.of(db, identity.find(db, who))
    except KeyError as exc:
        raise HTTPException(404, str(exc.args[0])) from None


@router.get("/people/{who}", dependencies=KEY)
def choose(who: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """The face somebody has, six others to choose from, and what there is to put one together."""
    mine = _of(db, who)
    return {"key": mine["key"], "name": mine["name"], "now": mine.get("face"), "others": faces.ideas(db, mine.get("face") or {}, mine["key"]), "parts": faces.PARTS}
