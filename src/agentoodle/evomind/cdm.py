"""EvoMind CDM — Causal Decision Mesh (versioned DecisionPatch registry, applicability, conflict resolution).

Principle: Similarity search finds *candidate* patches; explicit preconditions, exclusions,
expiry TTL, taint checks, and conflict resolution decide what actually applies.
"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind.utils import normalize_os, normalize_scope, scrub_secrets
from agentoodle.evomind.contracts import BlastRadius, EvoEvent, Scope, TaintLevel, new_id, utcnow
from agentoodle.evomind.storage import EvoDecisionPatch, cosine, embed_text, emit_event


def _tokens(text_val: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", str(text_val or "").lower())}


def _reliability(success: int, fail: int) -> float:
    return (max(0, success) + 1.0) / (max(0, success) + max(0, fail) + 2.0)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def propose_patch(
    db: Session,
    *,
    situation: str,
    intervention: str,
    scope_key: str = "scope:general",
    os_family: str = "any",
    baseline: str = "",
    mechanism: str = "",
    preconditions: list[str] | None = None,
    exclusions: list[str] | None = None,
    conflict_set: list[str] | None = None,
    blast_radius: BlastRadius = "reversible_write",
    baseline_success_rate: float = 0.5,
    expected_improvement: float = 0.1,
    scope: Scope = "agent_private",
    taint: TaintLevel = "internal",
    source_id: str = "system",
    ttl_days: int = 90,
    cell_id: str = "default",
    embedding: list[float] | None = None,
) -> EvoDecisionPatch:
    """Register a candidate causal DecisionPatch (never auto-promoted without PLE eval gate)."""
    now_dt = utcnow()
    clean_sit = scrub_secrets(situation).strip()[:400]
    clean_int = scrub_secrets(intervention).strip()[:500]
    clean_os = normalize_os(os_family)
    vec = embedding if embedding is not None else embed_text(f"{scope_key} {clean_sit} {clean_int}")
    patch = EvoDecisionPatch(
        patch_id=new_id(),
        cell_id=cell_id,
        scope=scope,
        scope_key=str(scope_key or "scope:general").lower()[:120],
        os_family=clean_os,
        taint=taint,
        source_id=scrub_secrets(source_id)[:160],
        situation=clean_sit,
        baseline=scrub_secrets(baseline)[:300],
        intervention=clean_int,
        mechanism=scrub_secrets(mechanism)[:300],
        preconditions_json=[str(p).strip() for p in (preconditions or []) if str(p).strip()][:12],
        exclusions_json=[str(x).strip() for x in (exclusions or []) if str(x).strip()][:12],
        conflict_set_json=[str(c).strip() for c in (conflict_set or []) if str(c).strip()][:12],
        blast_radius=blast_radius,
        baseline_success_rate=max(0.0, min(1.0, float(baseline_success_rate))),
        expected_improvement=max(-1.0, min(1.0, float(expected_improvement))),
        confidence=0.5,
        status="candidate",
        expires_at=now_dt + timedelta(days=max(1, ttl_days)) if ttl_days > 0 else None,
        embedding_json=vec,
        created_at=now_dt,
        recorded_at=now_dt,
        valid_from=now_dt,
    )
    db.add(patch)
    db.flush()
    emit_event(
        db,
        EvoEvent(
            event_type="decision.patch.proposed",
            cell_id=cell_id,
            scope=scope,
            taint=taint,
            refs={"patch_id": patch.patch_id},
            payload={"scope_key": patch.scope_key, "os_family": clean_os, "blast_radius": blast_radius},
        ),
    )
    return patch


def _conditions_match(patch: EvoDecisionPatch, context_tags: set[str]) -> bool:
    """Explicit precondition & exclusion check — similarity alone NEVER activates a patch."""
    pre = {p.lower() for p in (patch.preconditions_json or [])}
    exc = {e.lower() for e in (patch.exclusions_json or [])}
    if exc and (exc & context_tags):
        return False
    if pre and not pre.issubset(context_tags):
        return False
    return True


def find_applicable_patches(
    db: Session,
    *,
    situation: str = "",
    scope_key: str = "",
    os_family: str = "",
    context_tags: set[str] | None = None,
    allowed_scopes: list[str] | None = None,
    include_candidates: bool = True,
    allow_external_taint: bool = False,
    cell_id: str = "default",
    limit: int = 5,
    embedding: list[float] | None = None,
) -> list[dict[str, Any]]:
    """Find candidate patches by hybrid similarity, then filter by preconditions, exclusions, expiry, taint & conflicts."""
    now_dt = utcnow()
    target_os = normalize_os(os_family) if os_family else "any"
    tags = {t.lower() for t in (context_tags or set())}
    if target_os and target_os != "any":
        tags.add(f"os:{target_os}")

    allowed_statuses = ["validated", "shadow"] + (["candidate"] if include_candidates else [])
    q = select(EvoDecisionPatch).where(
        EvoDecisionPatch.cell_id == cell_id,
        EvoDecisionPatch.status.in_(allowed_statuses),
        EvoDecisionPatch.valid_to.is_(None),
    )
    if allowed_scopes:
        q = q.where(EvoDecisionPatch.scope.in_(allowed_scopes))
    rows = db.scalars(q).all()
    if not rows:
        return []

    q_toks = _tokens(f"{scope_key} {situation}")
    q_vec = embedding if (embedding is not None or not situation) else embed_text(f"{scope_key} {situation}")
    scored: list[tuple[float, EvoDecisionPatch, float]] = []

    for p in rows:
        exp = _as_utc(p.expires_at)
        if exp is not None and exp <= now_dt:
            continue
        if p.taint == "external" and not allow_external_taint and p.blast_radius != "read_only":
            continue
        if target_os and target_os != "any" and p.os_family not in {"any", target_os}:
            continue
        if not _conditions_match(p, tags):
            continue

        scope_bonus = 0.0
        if scope_key and p.scope_key == scope_key.lower():
            scope_bonus = 2.0
        elif scope_key and ":" in scope_key and p.scope_key.endswith(scope_key.lower().split(":", 1)[1]):
            scope_bonus = 1.0

        os_bonus = 0.5 if p.os_family == target_os else (0.2 if p.os_family == "any" else -0.3)
        r_toks = _tokens(f"{p.scope_key} {p.situation} {p.intervention}")
        lex = (len(q_toks & r_toks) / max(1.0, math.sqrt(len(q_toks) * len(r_toks)))) if (q_toks and r_toks) else 0.0
        sem = cosine(q_vec, p.embedding_json) if (q_vec and p.embedding_json) else 0.0
        rel = _reliability(p.success_count, p.fail_count)
        status_mult = 1.25 if p.status == "validated" else (1.0 if p.status == "shadow" else 0.85)
        score = (scope_bonus + os_bonus + (2.0 * sem if sem else 0.0) + 1.5 * lex) * rel * status_mult
        if score > 0.25 or not (q_toks or scope_key):
            scored.append((score, p, rel))

    scored.sort(key=lambda t: -t[0])

    # Conflict resolution: keep highest-ranked patch per conflict_set group
    selected: list[dict[str, Any]] = []
    blocked_ids: set[str] = set()
    for score, p, rel in scored:
        if p.patch_id in blocked_ids:
            continue
        for cid in p.conflict_set_json or []:
            blocked_ids.add(cid)
        selected.append({
            "patch_id": p.patch_id,
            "scope_key": p.scope_key,
            "os_family": p.os_family,
            "situation": p.situation,
            "intervention": p.intervention,
            "blast_radius": p.blast_radius,
            "status": p.status,
            "taint": p.taint,
            "reliability": round(rel, 3),
            "success_count": p.success_count,
            "fail_count": p.fail_count,
            "score": round(score, 3),
        })
        if len(selected) >= max(1, limit):
            break
    return selected


def record_episode(
    *,
    scope: str,
    summary: str,
    succeeded: bool,
    os_family: str = "",
    goal: str = "",
    avoid_note: str = "",
    postcondition: str = "",
    failure_kind: str = "",
    modality: str = "",
    steps: list[str] | None = None,
    semantic_targets: list[str] | None = None,
    cell_id: str = "default",
) -> dict[str, Any]:
    """Record a verified or failed workflow episode directly into EvoMind CDM + PLE."""
    import hashlib
    from agentoodle.db import SessionLocal
    from agentoodle.evomind import ple
    from agentoodle.evomind.storage import ensure_schema

    clean_scope = str(scope or "scope:general").strip()[:120]
    clean_os = normalize_os(os_family)
    clean_summary = scrub_secrets(str(summary or "")).strip()[:280]
    if not clean_summary:
        return {"ok": False, "error": "empty summary"}
    clean_goal = scrub_secrets(str(goal or "")).strip()[:200]
    clean_avoid = scrub_secrets(str(avoid_note or "")).strip()[:220]
    clean_post = scrub_secrets(str(postcondition or "")).strip()[:160]
    clean_kind = str(failure_kind or "").strip().lower()[:40]
    rid = hashlib.sha256(f"{clean_scope}|{clean_os}|{clean_kind if not succeeded else ''}|{clean_summary.lower()}".encode("utf-8")).hexdigest()[:16]
    src_id = f"cdm_episode:{rid}"
    intervention = clean_avoid if (not succeeded and clean_avoid) else clean_summary
    ensure_schema()
    with SessionLocal() as db:
        existing = db.scalar(
            select(EvoDecisionPatch).where(EvoDecisionPatch.cell_id == cell_id, EvoDecisionPatch.source_id == src_id).limit(1)
        )
        if existing is None:
            patch = propose_patch(
                db,
                situation=clean_goal or clean_scope,
                intervention=intervention,
                scope_key=clean_scope,
                os_family=clean_os,
                mechanism=clean_post,
                source_id=src_id,
                taint="internal",
                cell_id=cell_id,
                embedding=[],
            )
        else:
            patch = existing
            if succeeded:
                patch.success_count += 1
            else:
                patch.fail_count += 1
            patch.confidence = round(_reliability(patch.success_count, patch.fail_count), 4)
        ple.record_outcome(
            db,
            succeeded=succeeded,
            verifier="delta" if succeeded else "exit_code",
            patch_id=patch.patch_id,
            scope_key=clean_scope,
            diagnosis=clean_kind or clean_post,
            cell_id=cell_id,
        )
        db.commit()
        return {"ok": True, "patch_id": patch.patch_id, "scope": clean_scope, "os_family": clean_os, "store": "evomind"}
