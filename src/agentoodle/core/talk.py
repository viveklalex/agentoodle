"""What was said in a chat, and what the jobs it began have brought."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import ChatMessage, Task

OVER = {"completed", "failed", "cancelled", "blocked", "partially_completed"}


def _job(db: Session, payload: dict[str, Any] | None) -> Task | None:
    try:
        return db.get(Task, UUID(str(((payload or {}).get("task") or {}).get("id") or "")))
    except ValueError:
        return None


def said(db: Session, row: ChatMessage) -> str:
    """Where a job was begun stands what it brought: a later "which of them is cheaper?" is about that."""
    task = _job(db, row.payload) if row.role == "assistant" else None
    if task is None:
        return row.content or ""
    if task.status not in OVER:
        return f"(I am still at work on this: job {task.id}, {task.status.replace('_', ' ')}; no result yet)"
    return str((task.result or {}).get("final_output") or f"(job {task.id} {task.status}: {task.error or 'no result'})")


def before(db: Session, session: Any, message: Any = None) -> list[dict[str, str]]:
    """The conversation word for word, up to this message."""
    out = []
    for row in db.scalars(select(ChatMessage).where(ChatMessage.session_id == UUID(str(session))).order_by(ChatMessage.created_at, ChatMessage.role.desc())):
        if str(row.id) == str(message):
            break
        if row.role in {"user", "assistant"} and (text := said(db, row)):
            out.append({"role": row.role, "content": text})
    return out
