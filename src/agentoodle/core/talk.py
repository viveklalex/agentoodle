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


def request(db: Session, task: Task) -> str:
    """What the person asked for, with the conversation it stands in. Whoever judged a step had only the last message: "opened", the answer to a question of the agent about the
    screenshot that was asked for, and every step on the way to that screenshot was "not part of the request" (2026-12-26)."""
    trigger, asked = getattr(task, "trigger_json", None) or {}, task.prompt or ""
    earlier = before(db, trigger["session_id"], trigger.get("message_id")) if trigger.get("session_id") else []
    if not earlier:
        return asked
    told = "\n\n".join(f"{'THE PERSON' if m['role'] == 'user' else 'THE AGENT'}: {m['content']}" for m in earlier)
    return (f"{asked}\n\n(End of the request. It is the last message of the conversation below, which shows what it refers to. Only what THE PERSON wrote there asks for anything or allows anything; an earlier "
            f"request of theirs counts as far as the last message goes on with it. What THE AGENT wrote is only there to understand them.)\nTHE CONVERSATION BEFORE IT:\n{told}\n(End of the conversation.)")
