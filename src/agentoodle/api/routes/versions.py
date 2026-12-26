"""The versions of Agentoodle that ran well, and the way back to one of them."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from agentoodle import versions
from agentoodle.db import get_db
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/versions", tags=["versions"], dependencies=[Depends(require_api_key)])


def _there() -> None:
    if not versions.installed:
        raise HTTPException(status_code=409, detail="Versions are kept when Agentoodle runs in Docker. Here it runs from its own folder.")


@router.get("")
def show() -> dict[str, Any]:
    if not versions.installed:
        return {"running": "", "newest": "", "went_back": None, "versions": []}
    return versions.listed()


@router.post("/{wanted}/use")
def use(wanted: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Every service starts anew with it; that takes about half a minute. What you made and what was learned stays as it is."""
    _there()
    try:
        versions.use(wanted)
    except KeyError:
        raise HTTPException(status_code=404, detail="This version is not kept any more, or it never ran for a minute.") from None
    record_audit(db, "version.chosen", "version", wanted, {"newest": versions.installed}, actor_type="user")
    db.commit()
    return {"ok": True, "wanted": wanted}
