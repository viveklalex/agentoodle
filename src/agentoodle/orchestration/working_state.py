"""Where an agent is in its step, kept after everything it does, so that a restart of the platform costs it nothing.

An agent that was cut off used to begin its step again: it read the same pages, asked the person the same thing in other words, and could have done
a second time what was done already. Now it goes on with the very call it was at. Rows go when the step or the job ends.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects import postgresql, sqlite

from agentoodle.db import LightSession, SessionLocal, _without_nul
from agentoodle.models import AgentWorkingState, ApprovalRequest

logger = logging.getLogger("agentoodle.working_state")


def step_key(*parts: Any) -> str:
    return hashlib.sha256("\x1f".join(str(p or "") for p in parts).encode()).hexdigest()[:40]


def save(task_id: UUID, step: str, state: dict[str, Any], certain: bool = True) -> None:
    """Best effort: an agent that cannot be saved still works, it only starts its step again after a restart. `certain`: on the disk before anything else is done, for a step that changes something."""
    state = {**state, "messages": [{k: v for k, v in m.items() if k != "images"} for m in state["messages"]]}        # pixels are looked at once
    try:
        with (SessionLocal if certain else LightSession)() as db:
            _put(db, task_id, step, state)
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not keep where an agent is: %s", type(exc).__name__)


def _put(db: Any, task_id: UUID, step: str, state: dict[str, Any]) -> None:
    """One question to the database in place of a look, a change and an end."""
    insert = (postgresql if db.get_bind().dialect.name == "postgresql" else sqlite).insert(AgentWorkingState).values(task_id=task_id, step=step, state=_without_nul(state))
    db.execute(insert.on_conflict_do_update(index_elements=["task_id", "step"], set_={"state": insert.excluded.state, "updated_at": func.now()}))
    db.commit()


def load(task_id: UUID, step: str) -> dict[str, Any] | None:
    with SessionLocal() as db:
        row = db.get(AgentWorkingState, (task_id, step))
        return dict(row.state) if row else None


_ITEM = "item:"


def item_keys(key: str, items: list[str]) -> list[str]:
    """One name per item of a step that works through a list; the same item twice in the list are two."""
    seen: dict[str, int] = {}
    out = []
    for it in items:
        seen[it] = seen.get(it, 0) + 1
        out.append(_ITEM + step_key(key, it, seen[it])[:34])
    return out


def item_done(task_id: UUID | None, name: str, result: dict[str, Any]) -> None:
    """One item is finished: ticked off with its result. With 500 items a restart (or a stop and "resume") used to begin at the first again."""
    if task_id is None:
        return
    try:
        with SessionLocal() as db:
            _put(db, task_id, name, {"result": result})
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not tick off an item: %s", type(exc).__name__)


def items_done(task_id: UUID | None, names: list[str]) -> dict[str, dict[str, Any]]:
    if task_id is None:
        return {}
    wanted = set(names)
    with SessionLocal() as db:
        rows = db.execute(select(AgentWorkingState.step, AgentWorkingState.state).where(AgentWorkingState.task_id == task_id, AgentWorkingState.step.startswith(_ITEM)))
        return {step: dict(state["result"]) for step, state in rows if step in wanted and isinstance(state.get("result"), dict)}


def clear(task_id: UUID, step: str | None = None, items_too: bool = True) -> None:
    """`items_too` False: the job stopped but can be resumed, so what is ticked off stays."""
    with SessionLocal() as db:
        gone = delete(AgentWorkingState).where(AgentWorkingState.task_id == task_id)
        if not items_too:
            gone = gone.where(AgentWorkingState.step.not_like(_ITEM + "%"))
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
