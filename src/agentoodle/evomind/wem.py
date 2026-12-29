"""EvoMind WEM — World Evolution Model (bi-temporal append-only entity/assertion/evidence engine).

Guarantees historical knowledge is NEVER silently overwritten:
- `valid_from` / `valid_to`: when a fact was true in reality.
- `recorded_at`: when EvoMind learned it.
- Changing an assertion closes the old row (`valid_to`, `status="superseded"`, `superseded_by`) and appends the new row.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from agentoodle.evomind.utils import scrub_secrets
from agentoodle.evomind.contracts import EvoEvent, Scope, TaintLevel, VerifierKind, new_id, utcnow
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoEntity,
    EvoEvidence,
    cosine,
    embed_text,
    emit_event,
)


def _norm_dt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _tokens(text_val: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", str(text_val or "").lower())}


def record_entity(
    db: Session,
    *,
    canonical_name: str,
    entity_type: str = "concept",
    scope: Scope = "owner_private",
    cell_id: str = "default",
    aliases: list[str] | None = None,
    attributes: dict[str, Any] | None = None,
) -> EvoEntity:
    """Get-or-create canonical entity scoped to `(cell_id, scope, entity_type, canonical_name)`."""
    clean_name = scrub_secrets(str(canonical_name or "")).strip()[:200]
    clean_type = str(entity_type or "concept").strip().lower()[:64]
    existing = db.scalar(
        select(EvoEntity).where(
            EvoEntity.cell_id == cell_id,
            EvoEntity.scope == scope,
            EvoEntity.entity_type == clean_type,
            EvoEntity.canonical_name == clean_name,
        )
    )
    if existing is not None:
        if aliases:
            existing.aliases_json = list(dict.fromkeys([*(existing.aliases_json or []), *aliases]))[:20]
        if attributes:
            existing.attributes_json = {**(existing.attributes_json or {}), **attributes}
        existing.updated_at = utcnow()
        db.flush()
        return existing

    ent = EvoEntity(
        entity_id=new_id(),
        cell_id=cell_id,
        scope=scope,
        entity_type=clean_type,
        canonical_name=clean_name,
        aliases_json=list(dict.fromkeys(aliases or []))[:20],
        attributes_json=dict(attributes or {}),
    )
    db.add(ent)
    db.flush()
    emit_event(
        db,
        EvoEvent(
            event_type="world.entity.created",
            cell_id=cell_id,
            scope=scope,
            refs={"entity_id": ent.entity_id},
            payload={"canonical_name": clean_name, "entity_type": clean_type},
        ),
    )
    return ent


def record_evidence(
    db: Session,
    *,
    source_id: str,
    summary: str = "",
    source_kind: str = "tool",
    verifier: VerifierKind = "api_receipt",
    reliability: float = 0.75,
    taint: TaintLevel = "internal",
    artifact_ref: str = "",
    cell_id: str = "default",
) -> EvoEvidence:
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=scrub_secrets(source_id)[:160],
        source_kind=source_kind[:48],
        verifier=verifier,
        reliability=max(0.0, min(1.0, float(reliability))),
        taint=taint,
        summary=scrub_secrets(summary)[:1000],
        artifact_ref=str(artifact_ref or "")[:300],
    )
    db.add(ev)
    db.flush()
    return ev


def assert_fact(
    db: Session,
    *,
    entity_name: str,
    predicate: str,
    value: Any,
    entity_type: str = "concept",
    scope: Scope = "owner_private",
    taint: TaintLevel = "internal",
    source_id: str = "system",
    verifier: VerifierKind = "api_receipt",
    evidence_summary: str = "",
    confidence: float = 0.75,
    valid_from: datetime | None = None,
    cell_id: str = "default",
    embedding: list[float] | None = None,
) -> dict[str, Any]:
    """Append a bi-temporal assertion; supersedes differing active assertions without losing history."""
    now_dt = utcnow()
    vf = _norm_dt(valid_from) or now_dt
    pred = scrub_secrets(str(predicate or "")).strip().lower()[:120]
    ent = record_entity(db, canonical_name=entity_name, entity_type=entity_type, scope=scope, cell_id=cell_id)
    ev = record_evidence(
        db,
        source_id=source_id,
        summary=evidence_summary or f"{entity_name}.{pred} = {value}",
        verifier=verifier,
        reliability=confidence,
        taint=taint,
        cell_id=cell_id,
    )

    active = db.scalar(
        select(EvoAssertion)
        .where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.entity_id == ent.entity_id,
            EvoAssertion.predicate == pred,
            EvoAssertion.status == "validated",
            EvoAssertion.valid_to.is_(None),
        )
        .order_by(EvoAssertion.recorded_at.desc())
    )
    new_json = json.dumps(value, sort_keys=True, default=str)
    if active is not None and json.dumps(active.value_json, sort_keys=True, default=str) == new_json:
        # Same claim reinforced by fresh evidence — raise confidence smoothly without duplicating rows.
        active.evidence_ids_json = list(dict.fromkeys([*(active.evidence_ids_json or []), ev.evidence_id]))[-20:]
        active.confidence = min(0.99, round(max(active.confidence, confidence) + 0.03 * (1.0 - max(active.confidence, confidence)), 4))
        active.recorded_at = now_dt
        db.flush()
        return {"action": "reinforced", "assertion_id": active.assertion_id, "entity_id": ent.entity_id, "version": active.version}

    new_version = (active.version + 1) if active is not None else 1
    vec = embedding if embedding is not None else embed_text(f"{ent.canonical_name} {pred} {value}")
    fresh = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope=scope,
        taint=taint,
        entity_id=ent.entity_id,
        predicate=pred,
        value_json=value,
        source_id=scrub_secrets(source_id)[:160],
        evidence_ids_json=[ev.evidence_id],
        confidence=max(0.0, min(1.0, float(confidence))),
        version=new_version,
        status="validated",
        embedding_json=vec,
        created_at=now_dt,
        recorded_at=now_dt,
        valid_from=vf,
        valid_to=None,
    )
    db.add(fresh)
    db.flush()

    superseded_id = None
    if active is not None:
        active.status = "superseded"
        active.valid_to = vf
        active.superseded_by = fresh.assertion_id
        superseded_id = active.assertion_id
        db.flush()

    emit_event(
        db,
        EvoEvent(
            event_type="world.assertion.created",
            cell_id=cell_id,
            scope=scope,
            taint=taint,
            refs={"entity_id": ent.entity_id, "assertion_id": fresh.assertion_id, "superseded_id": superseded_id},
            payload={"entity": ent.canonical_name, "predicate": pred, "version": new_version},
        ),
    )
    return {
        "action": "superseded" if superseded_id else "created",
        "assertion_id": fresh.assertion_id,
        "superseded_id": superseded_id,
        "entity_id": ent.entity_id,
        "version": new_version,
    }


def state_at(
    db: Session,
    *,
    entity_name: str,
    entity_type: str = "concept",
    at_time: datetime | None = None,
    known_at: datetime | None = None,
    cell_id: str = "default",
    scope: Scope | None = None,
) -> dict[str, Any]:
    """Bi-temporal time-travel: what was true at `at_time`, using only facts known by `known_at`."""
    q = select(EvoEntity).where(EvoEntity.cell_id == cell_id, EvoEntity.canonical_name == entity_name)
    if scope:
        q = q.where(EvoEntity.scope == scope)
    if entity_type:
        q = q.where(EvoEntity.entity_type == entity_type.lower())
    ent = db.scalar(q)
    if ent is None:
        return {"entity": entity_name, "found": False, "state": {}}

    vt = _norm_dt(at_time) or utcnow()
    kt = _norm_dt(known_at) or utcnow()

    rows = db.scalars(
        select(EvoAssertion)
        .where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.entity_id == ent.entity_id,
            EvoAssertion.recorded_at <= kt,
            EvoAssertion.valid_from <= vt,
        )
        .order_by(EvoAssertion.valid_from.asc(), EvoAssertion.recorded_at.asc(), EvoAssertion.version.asc())
    ).all()
    state: dict[str, Any] = {}
    for r in rows:
        # True bi-temporal projection: a row superseded at a *later* recorded_at (> kt)
        # must still reflect what was believed at (vt, kt). Only honor valid_to if explicitly expired
        # without a newer future-recorded replacement hiding it.
        sup_rec = None
        if r.superseded_by:
            sup = db.get(EvoAssertion, r.superseded_by)
            sup_rec = _norm_dt(sup.recorded_at) if sup is not None else None
        effective_valid_to = _norm_dt(r.valid_to) if (r.superseded_by is None or (sup_rec is not None and sup_rec <= kt)) else None
        if effective_valid_to is not None and effective_valid_to <= vt:
            continue
        state[r.predicate] = {
            "value": r.value_json,
            "confidence": r.confidence,
            "taint": r.taint,
            "version": r.version,
            "valid_from": r.valid_from.isoformat() if r.valid_from else None,
            "recorded_at": r.recorded_at.isoformat() if r.recorded_at else None,
            "assertion_id": r.assertion_id,
        }
    return {"entity": ent.canonical_name, "entity_id": ent.entity_id, "found": True, "state": state}


def current_assertions(
    db: Session,
    *,
    query: str = "",
    cell_id: str = "default",
    allowed_scopes: list[str] | None = None,
    limit: int = 8,
    embedding: list[float] | None = None,
) -> list[dict[str, Any]]:
    """Hot-read hybrid retrieval (embedding cosine + lexical overlap + confidence) over active assertions."""
    q = (
        select(EvoAssertion, EvoEntity.canonical_name)
        .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
        .where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.status == "validated",
            EvoAssertion.valid_to.is_(None),
        )
    )
    if allowed_scopes:
        q = q.where(EvoAssertion.scope.in_(allowed_scopes))
    rows = db.execute(q).all()
    if not rows:
        return []

    q_toks = _tokens(query)
    q_vec = embedding if (embedding is not None or not query) else embed_text(query)
    scored: list[tuple[float, dict[str, Any]]] = []
    for a, ent_name in rows:
        r_toks = _tokens(f"{ent_name} {a.predicate} {a.value_json}")
        lex = (len(q_toks & r_toks) / max(1.0, math.sqrt(len(q_toks) * len(r_toks)))) if (q_toks and r_toks) else 0.0
        sem = cosine(q_vec, a.embedding_json) if (q_vec and a.embedding_json) else 0.0
        score = (0.55 * sem + 0.45 * lex if (q_vec and a.embedding_json) else (lex if q_toks else 0.5)) * (0.6 + 0.4 * a.confidence)
        if not q_toks or score > 0.12:
            scored.append((score, {
                "assertion_id": a.assertion_id,
                "entity": ent_name,
                "predicate": a.predicate,
                "value": a.value_json,
                "confidence": round(a.confidence, 3),
                "taint": a.taint,
                "scope": a.scope,
                "version": a.version,
                "score": round(score, 3),
            }))
    scored.sort(key=lambda pair: -pair[0])
    return [item for _, item in scored[: max(1, limit)]]
