"""EvoMind PLE — Policy Learning & Evolution with strict Anti-Autophagy Defense.

Guards against self-poisoning feedback loops:
1. Only EXTERNAL deterministic verifiers (`delta`, `exit_code`, `sql_assertion`, `api_receipt`,
   `human_approval`, `eval_suite`) count toward promotion — NEVER raw `llm_self_report`.
2. `taint="external"` patches CANNOT auto-promote without human sign-off.
3. Promotion (`candidate|shadow -> validated`) requires `eval_passed=True`, min samples, and
   reliability beating `baseline_success_rate`.
4. Daily mutation budget caps policy drift (`max_promotions_per_day`).
5. Automatic rollback (`validated -> rolled_back`) if live reliability drops below baseline margin.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.evomind.contracts import EXTERNAL_VERIFIERS, EvoEvent, VerifierKind, new_id, utcnow
from agentoodle.evomind.storage import EvoDecisionPatch, EvoOutcome, EvoOutboxEvent, emit_event


def _reliability(s: int, f: int) -> float:
    return (max(0, s) + 1.0) / (max(0, s) + max(0, f) + 2.0)


def record_outcome(
    db: Session,
    *,
    succeeded: bool,
    verifier: VerifierKind = "api_receipt",
    patch_id: str | None = None,
    scope_key: str = "scope:general",
    agent_id: str = "",
    task_id: str = "",
    latency_ms: float = 0.0,
    cost_usd: float = 0.0,
    diagnosis: str = "",
    side_effects: list[str] | None = None,
    cell_id: str = "default",
) -> dict[str, Any]:
    """Record an execution outcome; update patch counters ONLY for external deterministic verifiers."""
    out = EvoOutcome(
        outcome_id=new_id(),
        cell_id=cell_id,
        patch_id=patch_id,
        scope_key=str(scope_key or "scope:general").lower()[:120],
        agent_id=str(agent_id or "")[:80],
        task_id=str(task_id or "")[:80],
        succeeded=bool(succeeded),
        verifier=verifier,
        latency_ms=max(0.0, float(latency_ms)),
        cost_usd=max(0.0, float(cost_usd)),
        diagnosis=str(diagnosis or "")[:400],
        side_effects_json=list(side_effects or [])[:12],
    )
    db.add(out)
    db.flush()

    trusted_verifier = verifier in EXTERNAL_VERIFIERS
    updated_patch = None
    if patch_id and trusted_verifier:
        patch = db.get(EvoDecisionPatch, patch_id)
        if patch is not None and patch.cell_id == cell_id:
            if succeeded:
                patch.success_count += 1
            else:
                patch.fail_count += 1
            patch.confidence = round(_reliability(patch.success_count, patch.fail_count), 4)
            if verifier == "eval_suite" and succeeded:
                patch.eval_passed = True
            updated_patch = {
                "patch_id": patch.patch_id,
                "status": patch.status,
                "reliability": patch.confidence,
                "success_count": patch.success_count,
                "fail_count": patch.fail_count,
            }
            db.flush()

    emit_event(
        db,
        EvoEvent(
            event_type="agent.outcome.recorded",
            cell_id=cell_id,
            agent_id=agent_id,
            task_id=task_id,
            refs={"outcome_id": out.outcome_id, "patch_id": patch_id},
            payload={"succeeded": bool(succeeded), "verifier": verifier, "counted": trusted_verifier},
        ),
    )
    return {
        "outcome_id": out.outcome_id,
        "counted_for_learning": trusted_verifier,
        "patch": updated_patch,
    }


def _promotions_last_24h(db: Session, cell_id: str) -> int:
    cutoff = utcnow() - timedelta(hours=24)
    return int(
        db.scalar(
            select(func.count()).select_from(EvoOutboxEvent).where(
                EvoOutboxEvent.cell_id == cell_id,
                EvoOutboxEvent.event_type == "decision.patch.validated",
                EvoOutboxEvent.occurred_at >= cutoff,
            )
        )
        or 0
    )


def evaluate_and_evolve(
    db: Session,
    *,
    patch_id: str,
    cell_id: str = "default",
    min_samples: int = 3,
    rollback_margin: float = 0.10,
    max_promotions_per_day: int = 10,
    human_approved: bool = False,
) -> dict[str, Any]:
    """Evaluate a patch under anti-autophagy rules: promote, hold, or auto-rollback."""
    patch = db.get(EvoDecisionPatch, patch_id)
    if patch is None or patch.cell_id != cell_id:
        return {"ok": False, "action": "not_found"}

    total = patch.success_count + patch.fail_count
    rel = _reliability(patch.success_count, patch.fail_count)
    raw_rate = (patch.success_count / total) if total > 0 else 0.0

    # 1. Auto-rollback if a validated patch degraded below baseline margin!
    if patch.status == "validated" and total >= min_samples and raw_rate < (patch.baseline_success_rate - rollback_margin):
        patch.status = "rolled_back"
        patch.valid_to = utcnow()
        db.flush()
        emit_event(
            db,
            EvoEvent(
                event_type="policy.rollback.triggered",
                cell_id=cell_id,
                scope=patch.scope,  # type: ignore[arg-type]
                refs={"patch_id": patch.patch_id},
                payload={"raw_rate": round(raw_rate, 3), "baseline": patch.baseline_success_rate},
            ),
        )
        return {"ok": True, "action": "rolled_back", "status": patch.status, "reliability": round(rel, 3)}

    # 2. Taint defense: external-taint patches NEVER auto-promote without explicit human approval.
    if patch.taint == "external" and not human_approved:
        return {"ok": True, "action": "held_external_taint", "status": patch.status, "reason": "External-tainted patch requires human approval before promotion."}

    # 3. Promotion gate: candidate|shadow -> validated
    if patch.status in {"candidate", "shadow"}:
        if total < min_samples:
            return {"ok": True, "action": "needs_more_evidence", "status": patch.status, "samples": total, "required": min_samples}
        if not (patch.eval_passed or human_approved):
            return {"ok": True, "action": "held_eval_required", "status": patch.status, "reason": "Holdout eval_suite pass (or human approval) required."}
        if raw_rate <= patch.baseline_success_rate:
            return {"ok": True, "action": "below_baseline", "status": patch.status, "raw_rate": round(raw_rate, 3), "baseline": patch.baseline_success_rate}
        if _promotions_last_24h(db, cell_id) >= max_promotions_per_day and not human_approved:
            return {"ok": True, "action": "held_mutation_budget", "status": patch.status, "reason": "Daily policy mutation budget reached."}

        patch.status = "validated"
        patch.version += 1
        patch.confidence = round(rel, 4)
        db.flush()
        emit_event(
            db,
            EvoEvent(
                event_type="decision.patch.validated",
                cell_id=cell_id,
                scope=patch.scope,  # type: ignore[arg-type]
                taint=patch.taint,  # type: ignore[arg-type]
                refs={"patch_id": patch.patch_id},
                payload={"raw_rate": round(raw_rate, 3), "samples": total, "version": patch.version},
            ),
        )
        return {"ok": True, "action": "promoted", "status": patch.status, "version": patch.version, "reliability": round(rel, 3)}

    return {"ok": True, "action": "unchanged", "status": patch.status, "reliability": round(rel, 3)}
