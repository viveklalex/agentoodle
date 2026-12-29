"""EvoMind Contradiction Detection, Classification, Independence & Resolution Engine.

Core invariant: NEVER silently overwrite conflicting claims.
Supports all 8 contradiction classes:
`factual`, `temporal`, `contextual`, `logical`, `causal`, `policy`, `instructional`, `self_contradiction`.
Also enforces evidence independence (`root_source_id`): 1,000,000 copies of 1 claim = 1 independent source.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind.contracts import EvoEvent, new_id, utcnow
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoContradiction,
    EvoEvidence,
    emit_event,
)
from agentoodle.evomind.utils import scrub_secrets

CONTRADICTION_TYPES = (
    "factual",
    "temporal",
    "contextual",
    "logical",
    "causal",
    "policy",
    "instructional",
    "self_contradiction",
)

_GOV_PRIORITY = {
    "constitution": 100,
    "org_policy": 80,
    "owner_instruction": 60,
    "agent_inference": 20,
}


def _norm_dt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _is_bool_negation(a: Any, b: Any) -> bool:
    if isinstance(a, bool) and isinstance(b, bool):
        return a != b
    sa, sb = str(a).strip().lower(), str(b).strip().lower()
    pairs = {("true", "false"), ("yes", "no"), ("enabled", "disabled"), ("allow", "deny")}
    return (sa, sb) in pairs or (sb, sa) in pairs


def independent_evidence_count(db: Session, evidence_ids: list[str] | None) -> tuple[int, float]:
    """Count *independent* evidence roots (copied claims sharing a root_source_id count ONCE)."""
    if not evidence_ids:
        return 0, 0.0
    rows = list(db.scalars(select(EvoEvidence).where(EvoEvidence.evidence_id.in_(evidence_ids))))
    if not rows:
        return 0, 0.0
    roots: dict[str, float] = {}
    for ev in rows:
        # Derive root origin: explicit `root:<id>` suffix in source_id or strip agent copy tag (`copy_of:`)
        src = str(ev.source_id or "")
        root = src.split("|root:", 1)[1] if "|root:" in src else src.split("@agent:", 1)[0].split("copy_of:", 1)[-1]
        roots[root] = max(roots.get(root, 0.0), float(ev.reliability or 0.5))
    return len(roots), (sum(roots.values()) / len(roots)) if roots else 0.0


def classify_contradiction(
    a: EvoAssertion,
    b: EvoAssertion,
    *,
    explicit_type: str = "",
) -> str:
    """Classify conflict between two assertions into one of the 8 canonical EvoMind types."""
    if explicit_type in CONTRADICTION_TYPES:
        return explicit_type
    ma, mb = (a.metadata_json or {}), (b.metadata_json or {})
    if ma.get("governance_tier") or mb.get("governance_tier"):
        return "instructional"
    if (a.agent_id and b.agent_id and a.agent_id == b.agent_id) and (a.evidence_ids_json == b.evidence_ids_json or not b.evidence_ids_json):
        return "self_contradiction"
    if a.predicate.startswith("cause") or b.predicate.startswith("cause") or ma.get("causal") or mb.get("causal"):
        return "causal"
    if a.predicate.startswith("policy") or b.predicate.startswith("policy"):
        return "policy"
    ctx_a, ctx_b = ma.get("context_env"), mb.get("context_env")
    if ctx_a and ctx_b and ctx_a != ctx_b:
        return "contextual"
    if _is_bool_negation(a.value_json, b.value_json):
        return "logical"
    va_from, va_to = _norm_dt(a.valid_from), _norm_dt(a.valid_to)
    vb_from, vb_to = _norm_dt(b.valid_from), _norm_dt(b.valid_to)
    if va_from and vb_from and (va_to or vb_to):
        # Overlapping validity windows with differing values -> temporal contradiction
        end_a = va_to or datetime(9999, 1, 1, tzinfo=timezone.utc)
        end_b = vb_to or datetime(9999, 1, 1, tzinfo=timezone.utc)
        if va_from < end_b and vb_from < end_a:
            return "temporal"
    return "factual"


def detect_and_record(
    db: Session,
    assertion_a: EvoAssertion,
    assertion_b: EvoAssertion,
    *,
    explicit_type: str = "",
    cell_id: str = "default",
    auto_resolve: bool = True,
) -> dict[str, Any]:
    """Detect, classify, score independence, preserve both claims, and optionally reconcile safely."""
    ja = json.dumps(assertion_a.value_json, sort_keys=True, default=str)
    jb = json.dumps(assertion_b.value_json, sort_keys=True, default=str)
    if ja == jb and not explicit_type:
        return {"detected": False, "reason": "values_agree"}

    ctype = classify_contradiction(assertion_a, assertion_b, explicit_type=explicit_type)
    n_a, rel_a = independent_evidence_count(db, assertion_a.evidence_ids_json)
    n_b, rel_b = independent_evidence_count(db, assertion_b.evidence_ids_json)
    score_a = rel_a * (1.0 + 0.15 * min(n_a, 5)) * max(0.2, float(assertion_a.confidence or 0.5))
    score_b = rel_b * (1.0 + 0.15 * min(n_b, 5)) * max(0.2, float(assertion_b.confidence or 0.5))

    status = "unresolved"
    resolution = "preserved_both_claims"
    winner_id: str | None = None

    if auto_resolve:
        if ctype == "contextual":
            status = "contextualized"
            resolution = "preserved_both_by_context_env"
        elif ctype == "instructional":
            ta = _GOV_PRIORITY.get(str((assertion_a.metadata_json or {}).get("governance_tier") or "agent_inference"), 10)
            tb = _GOV_PRIORITY.get(str((assertion_b.metadata_json or {}).get("governance_tier") or "agent_inference"), 10)
            if ta != tb:
                status = "resolved"
                winner_id = assertion_a.assertion_id if ta > tb else assertion_b.assertion_id
                resolution = "governance_hierarchy_precedence"
        elif ctype == "causal":
            status = "unresolved"
            resolution = "competing_causal_hypotheses_preserved"
        elif ctype == "self_contradiction":
            status = "unresolved"
            resolution = "flagged_unexplained_inconsistency"
        elif abs(score_a - score_b) >= 0.25 and (n_a >= 1 or n_b >= 1):
            status = "resolved"
            winner_id = assertion_a.assertion_id if score_a > score_b else assertion_b.assertion_id
            resolution = "independent_evidence_weight"
            # Recalibrate loser confidence down without deleting its historical claim
            loser = assertion_b if winner_id == assertion_a.assertion_id else assertion_a
            loser.confidence = round(max(0.1, float(loser.confidence or 0.5) * 0.5), 3)
        else:
            # Evidence too close/weak -> explicitly abstain & preserve uncertainty!
            status = "unresolved"
            resolution = "insufficient_evidence_to_resolve"
            assertion_a.confidence = round(min(float(assertion_a.confidence or 0.5), 0.55), 3)
            assertion_b.confidence = round(min(float(assertion_b.confidence or 0.5), 0.55), 3)

    row = EvoContradiction(
        contradiction_id=new_id(),
        cell_id=cell_id,
        contradiction_type=ctype,
        assertion_a_id=assertion_a.assertion_id,
        assertion_b_id=assertion_b.assertion_id,
        winner_id=winner_id,
        status=status,
        resolution=resolution,
        summary=scrub_secrets(f"[{ctype}] {assertion_a.predicate}: {str(assertion_a.value_json)[:100]} vs {str(assertion_b.value_json)[:100]}")[:500],
        details_json={
            "independent_roots_a": n_a,
            "independent_roots_b": n_b,
            "score_a": round(score_a, 3),
            "score_b": round(score_b, 3),
            "context_a": (assertion_a.metadata_json or {}).get("context_env"),
            "context_b": (assertion_b.metadata_json or {}).get("context_env"),
        },
        recorded_at=utcnow(),
    )
    db.add(row)
    db.flush()
    emit_event(
        db,
        EvoEvent(
            event_type="world.contradiction.detected",
            cell_id=cell_id,
            scope="project",
            refs={"contradiction_id": row.contradiction_id, "a": assertion_a.assertion_id, "b": assertion_b.assertion_id},
            payload={"type": ctype, "status": status, "resolution": resolution, "winner_id": winner_id},
        ),
    )
    return {
        "detected": True,
        "contradiction_id": row.contradiction_id,
        "type": ctype,
        "status": status,
        "resolution": resolution,
        "winner_id": winner_id,
        "independent_roots_a": n_a,
        "independent_roots_b": n_b,
    }


def list_contradictions(db: Session, *, cell_id: str = "default", status: str = "", limit: int = 50) -> list[dict[str, Any]]:
    stmt = select(EvoContradiction).where(EvoContradiction.cell_id == cell_id)
    if status:
        stmt = stmt.where(EvoContradiction.status == status)
    rows = db.scalars(stmt.order_by(EvoContradiction.recorded_at.desc()).limit(max(1, min(limit, 200)))).all()
    return [
        {
            "contradiction_id": r.contradiction_id,
            "type": r.contradiction_type,
            "assertion_a_id": r.assertion_a_id,
            "assertion_b_id": r.assertion_b_id,
            "winner_id": r.winner_id,
            "status": r.status,
            "resolution": r.resolution,
            "summary": r.summary,
            "details": r.details_json or {},
            "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
        }
        for r in rows
    ]
