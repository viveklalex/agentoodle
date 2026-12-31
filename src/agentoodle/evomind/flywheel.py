"""What came of a job is written down: by whoever could check it, never by what an agent says of itself; the person's own word is the highest.

What went wrong and what worked then is learned by the model, which reads the whole run (overseer/playbook.py, evomind/failures.py). Before, four patterns of error texts stood here with
ready-made rules, and the names of the tools were written down as advice (2026-12-31)."""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind import contradictions, ple
from agentoodle.evomind.contracts import VerifierKind
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoOutcome,
    ensure_schema,
)
from agentoodle.evomind.utils import scrub_secrets

def capture_task_outcome(
    db: Session,
    *,
    task_id: str,
    goal: str,
    succeeded: bool,
    verifier: VerifierKind = "api_receipt",
    tools_used: list[dict[str, Any]] | None = None,
    error_text: str = "",
    os_family: str = "",
    agent_id: str = "",
    latency_ms: float = 0.0,
    cell_id: str = "default",
) -> dict[str, Any]:
    """After a job: what came of it."""
    ensure_schema(db.get_bind())
    clean_err = scrub_secrets(str(error_text or "")).strip()[:300]
    used_list = [u for u in (tools_used or []) if isinstance(u, dict)]
    tool_names = list(dict.fromkeys(str(u.get("name") or "") for u in used_list if u.get("name")))
    scope_key = f"tool:{tool_names[0]}" if tool_names else "scope:general"

    # Skip duplicate capture for the same (task_id, verifier)
    existing_out = db.scalar(
        select(EvoOutcome.outcome_id).where(
            EvoOutcome.cell_id == cell_id,
            EvoOutcome.task_id == str(task_id),
            EvoOutcome.verifier == verifier,
        ).limit(1)
    ) if task_id else None
    if existing_out is not None:
        return {"ok": True, "skipped": "already_captured", "outcome_id": existing_out}

    out_res = ple.record_outcome(
        db,
        succeeded=succeeded,
        verifier=verifier,
        patch_id=None,
        scope_key=scope_key,
        agent_id=agent_id,
        task_id=str(task_id),
        latency_ms=latency_ms,
        diagnosis=clean_err[:200],
        cell_id=cell_id,
    )

    db.flush()
    return {
        "ok": True,
        "outcome_id": out_res["outcome_id"],
    }


def capture_user_rating(
    db: Session,
    *,
    task_id: str,
    goal: str,
    right: bool,
    words: str = "",
    tools_used: list[dict[str, Any]] | None = None,
    os_family: str = "",
    cell_id: str = "default",
) -> dict[str, Any]:
    """Handle real user `Right` / `Not right` clicks as high-trust `human_approval` verifier proof."""
    ensure_schema(db.get_bind())
    clean_words = scrub_secrets(str(words or "")).strip()[:280]
    res = capture_task_outcome(
        db,
        task_id=str(task_id),
        goal=goal,
        succeeded=bool(right),
        verifier="human_approval",
        tools_used=tools_used,
        error_text="" if right else (clean_words or "user_marked_not_right"),
        os_family=os_family,
        cell_id=cell_id,
    )
    db.flush()
    return res


def backfill_historical_outcomes(db: Session, *, limit: int = 80, cell_id: str = "default") -> dict[str, Any]:
    """Feed real finished Tasks and real `answer.rated` events already in PostgreSQL into EvoMind PLE/CDM/Rules."""
    from agentoodle.models import ExecutionEvent, Task

    ensure_schema(db.get_bind())
    captured_tasks = 0
    captured_ratings = 0

    tasks = list(
        db.scalars(
            select(Task)
            .where(Task.status.in_(["completed", "failed"]))
            .order_by(Task.finished_at.desc().nulls_last())
            .limit(max(1, min(limit, 300)))
        )
    )
    for t in tasks:
        tools_used: list[dict[str, Any]] = []
        if isinstance(t.result, dict):
            for o in (t.result.get("outputs") or []):
                if isinstance(o, dict) and isinstance(o.get("tools_used"), list):
                    tools_used.extend(x for x in o["tools_used"] if isinstance(x, dict))
        ok = t.status == "completed" and not t.error
        res = capture_task_outcome(
            db,
            task_id=str(t.id),
            goal=str(t.prompt or ""),
            succeeded=ok,
            verifier="exit_code",
            tools_used=tools_used,
            error_text=str(t.error or ""),
            cell_id=cell_id,
        )
        if not res.get("skipped"):
            captured_tasks += 1

    ratings = list(
        db.execute(
            select(ExecutionEvent, Task)
            .join(Task, Task.id == ExecutionEvent.task_id)
            .where(ExecutionEvent.event_type == "answer.rated")
            .order_by(ExecutionEvent.created_at.desc())
            .limit(50)
        ).all()
    )
    for ev, t in ratings:
        det = ev.details or {}
        if "right" not in det:
            continue
        r = capture_user_rating(
            db,
            task_id=str(t.id),
            goal=str(t.prompt or ""),
            right=bool(det.get("right")),
            words=str(det.get("words") or ""),
            cell_id=cell_id,
        )
        if not r.get("skipped"):
            captured_ratings += 1

    db.flush()
    return {
        "ok": True,
        "tasks_captured": captured_tasks,
        "ratings_captured": captured_ratings,
    }


def auto_check_contradiction(db: Session, assertion: EvoAssertion, *, cell_id: str = "default") -> dict[str, Any] | None:
    """Detect conflicts automatically when a new assertion overlaps an active claim on the same (entity, predicate)."""
    other = db.scalar(
        select(EvoAssertion).where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.entity_id == assertion.entity_id,
            EvoAssertion.predicate == assertion.predicate,
            EvoAssertion.assertion_id != assertion.assertion_id,
            EvoAssertion.status == "validated",
            EvoAssertion.valid_to.is_(None),
        ).order_by(EvoAssertion.recorded_at.desc()).limit(1)
    )
    if other is None:
        return None
    res = contradictions.detect_and_record(db, other, assertion, cell_id=cell_id)
    return res if res.get("detected") else None
