"""The receipt under an answer: what was done, the proof for what it says, and the way back."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agentoodle import receipt
from agentoodle.cognition import undo
from agentoodle.db import get_db
from agentoodle.models import Task
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/tasks", tags=["receipts"], dependencies=[Depends(require_api_key)])


class Only(BaseModel):
    changes: list[int] | None = None


class Rating(BaseModel):
    right: bool
    words: str = ""


def _task(db: Session, task_id: UUID, over: bool = False) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if over and task.status in {"queued", "running", "cancel_requested"}:
        raise HTTPException(status_code=409, detail="The job is still working. Wait until it is over, or stop it first.")
    return task


@router.get("/{task_id}/receipt")
def show(task_id: UUID, db: Session = Depends(get_db)) -> dict[str, Any]:
    return receipt.of(db, _task(db, task_id))


@router.post("/{task_id}/proof")
async def prove(task_id: UUID, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        return {"statements": await receipt.prove(db, _task(db, task_id, over=True))}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - the model did not answer: the rest of the receipt stands
        raise HTTPException(status_code=503, detail=f"The proof could not be looked up just now ({type(exc).__name__}). Try again.") from exc


@router.post("/{task_id}/rate")
def rate(task_id: UUID, body: Rating, db: Session = Depends(get_db)) -> dict[str, Any]:
    task = _task(db, task_id, over=True)
    receipt.rate(db, task, body.right, body.words)
    try:
        from agentoodle.evomind import flywheel as evomind_flywheel

        tools_used = []
        if isinstance(task.result, dict):
            for o in (task.result.get("outputs") or []):
                if isinstance(o, dict) and isinstance(o.get("tools_used"), list):
                    tools_used.extend(x for x in o["tools_used"] if isinstance(x, dict))
        evomind_flywheel.capture_user_rating(
            db,
            task_id=str(task.id),
            goal=str(task.prompt or ""),
            right=bool(body.right),
            words=str(body.words or ""),
            tools_used=tools_used,
        )
        db.commit()
    except Exception:  # noqa: BLE001 - rating itself already persisted
        db.rollback()
    return {"ok": True}


@router.post("/{task_id}/keep-team")
def keep_team(task_id: UUID, db: Session = Depends(get_db)) -> dict[str, Any]:
    task = _task(db, task_id, over=True)
    res = receipt.keep_team(db, task)
    record_audit(db, "team.promoted", "task", str(task.id), {"created": len(res["created"]), "reused": len(res["reused"])}, actor_type="user")
    db.commit()
    return res


@router.post("/{task_id}/undo")
async def take_back(task_id: UUID, body: Only, db: Session = Depends(get_db)) -> dict[str, Any]:
    task = _task(db, task_id, over=True)
    done = await undo.take_back(db, task.id, body.changes)
    record_audit(db, "task.undone", "task", str(task.id), {"undone": len(done["undone"]), "failed": len(done["failed"])}, actor_type="user")
    db.commit()
    return done
