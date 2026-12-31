"""EvoMind Memory Consolidation Engine — expiry sweep, cold-tier archival, and collective promotion."""
from __future__ import annotations

from datetime import timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind.contracts import EvoEvent, utcnow
from agentoodle.evomind.storage import EvoAssertion, EvoDecisionPatch, LocalObjectStore, emit_event


def _as_utc(dt):
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def run_consolidation(
    db: Session,
    *,
    cell_id: str = "default",
    object_store: LocalObjectStore | None = None,
    archive_superseded: bool = True,
) -> dict[str, Any]:
    """Keep warm memory crisp & bounded:
    1. Expire DecisionPatches past `expires_at`.
    2. Archive superseded assertions & rolled-back patches to cold ObjectStore (`LocalObjectStore` / MinIO).
    3. Promote eligible high-reliability untainted `validated` patches -> `collective` scope.
    """
    now_dt = utcnow()
    store = object_store or LocalObjectStore()

    expired = 0
    promoted_collective = 0
    archived = 0

    for p in db.scalars(select(EvoDecisionPatch).where(EvoDecisionPatch.cell_id == cell_id)).all():
        exp = _as_utc(p.expires_at)
        if p.status in {"candidate", "shadow", "validated"} and exp is not None and exp <= now_dt:
            p.status = "expired"
            p.valid_to = now_dt
            expired += 1
        if (
            p.status == "validated"
            and p.taint != "external"
            and p.scope == "agent_private"
            and p.success_count >= 5
            and p.confidence >= 0.80
        ):
            p.scope = "collective"
            promoted_collective += 1
            emit_event(
                db,
                EvoEvent(
                    event_type="collective.patch.promoted",
                    cell_id=cell_id,
                    scope="collective",
                    refs={"patch_id": p.patch_id},
                    payload={"scope_key": p.scope_key, "confidence": p.confidence},
                ),
            )
        if archive_superseded and p.status in {"rolled_back", "expired", "rejected"} and not store.exists(key := f"patches/{cell_id}/{p.patch_id}.json"):
            store.put_json(
                key,
                {
                    "patch_id": p.patch_id,
                    "scope_key": p.scope_key,
                    "status": p.status,
                    "situation": p.situation,
                    "intervention": p.intervention,
                    "success_count": p.success_count,
                    "fail_count": p.fail_count,
                    "archived_at": now_dt.isoformat(),
                },
            )
            archived += 1

    if archive_superseded:
        for a in db.scalars(
            select(EvoAssertion).where(EvoAssertion.cell_id == cell_id, EvoAssertion.status == "superseded")
        ).all():
            if store.exists(key := f"assertions/{cell_id}/{a.assertion_id}.json"):         # it does not change any more
                continue
            store.put_json(
                key,
                {
                    "assertion_id": a.assertion_id,
                    "entity_id": a.entity_id,
                    "predicate": a.predicate,
                    "value": a.value_json,
                    "valid_from": a.valid_from.isoformat() if a.valid_from else None,
                    "valid_to": a.valid_to.isoformat() if a.valid_to else None,
                    "superseded_by": a.superseded_by,
                },
            )
            archived += 1

    db.flush()
    return {
        "ok": True,
        "cell_id": cell_id,
        "expired_patches": expired,
        "promoted_to_collective": promoted_collective,
        "archived_to_cold_store": archived,
    }
