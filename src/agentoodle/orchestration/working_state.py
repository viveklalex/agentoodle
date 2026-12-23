"""Where an agent is in its step, kept after everything it does, so that a restart of the platform costs it nothing.

An agent that was cut off used to begin its step again: it read the same pages, asked the person the same thing in other words, and could have done
a second time what was done already. Now it goes on with the very call it was at. Rows go when the step or the job ends.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import delete, or_, select

from agentoodle.db import SessionLocal
from agentoodle.models import AgentWorkingState, ApprovalRequest

logger = logging.getLogger("agentoodle.working_state")


def step_key(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(p or "") for p in parts).encode()).hexdigest()[:40]


def save(task_id: UUID, step: str, state: dict[str, Any]) -> None:
    """Best effort: an agent that cannot be saved still works, it only starts its step again after a restart."""
    state = {**state, "messages": [{k: v for k, v in m.items() if k != "images"} for m in state["messages"]]}        # pixels are looked at once
    try:
        with SessionLocal() as db:
            db.merge(AgentWorkingState(task_id=task_id, step=step, state=state))
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not keep where an agent is: %s", type(exc).__name__)


def load(task_id: UUID, step: str) -> dict[str, Any] | None:
    with SessionLocal() as db:
        row = db.get(AgentWorkingState, (task_id, step))
        return dict(row.state) if row else None


def clear(task_id: UUID, step: str | None = None) -> None:
    with SessionLocal() as db:
        gone = delete(AgentWorkingState).where(AgentWorkingState.task_id == task_id)
        db.execute(gone.where(AgentWorkingState.step == step) if step else gone)
        db.commit()


def was_asking(task_id: UUID, node_key: str | None) -> bool:
    """Was the call that was cut off still waiting for the person? Then nothing was done yet, and it can simply be made."""
    with SessionLocal() as db:
        last = db.scalar(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id, ApprovalRequest.node_key == node_key,
                                                       or_(ApprovalRequest.request_type == "hitl_tool", ApprovalRequest.status == "pending"))
                         .order_by(ApprovalRequest.created_at.desc()).limit(1))
        return last is not None and not (last.payload or {}).get("answer_taken")


UNSURE = {"ok": False, "outcome_unknown": True,
          "error": "The platform was restarted while this call was running, so it is not known whether it took effect. Look first whether it is done "
                   "(read or list what it was to change). Do it again only when it clearly was not; when you cannot tell, say so in your answer."}
