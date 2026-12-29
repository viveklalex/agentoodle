"""Category 4 — CDM (Causal Decision Mesh) validation tests (CDM_001 .. CDM_010)."""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.evomind import cdm
from agentoodle.evomind.contracts import utcnow
from agentoodle.evomind.storage import ensure_schema


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    ensure_schema(eng, enable_pgvector=False)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_cdm_critical_similar_situation_different_constraints():
    """CDM_001..003: Two almost identical situations, different constraints -> ONLY applicable patch returned."""
    db = _db()
    p_safe = cdm.propose_patch(
        db, situation="restart failed pipeline ingestion job",
        intervention="run idempotent retry with backoff",
        scope_key="tool:pipeline", os_family="linux",
        preconditions=["idempotent", "non_prod_or_approved"],
        exclusions=["schema_mismatch"],
        embedding=[],
    )
    p_schema = cdm.propose_patch(
        db, situation="restart failed pipeline ingestion job",
        intervention="run schema migration diff first",
        scope_key="tool:pipeline", os_family="linux",
        preconditions=["schema_mismatch"],
        embedding=[],
    )
    # Situation A: idempotent + approved, no schema mismatch
    a = cdm.find_applicable_patches(db, situation="restart failed pipeline ingestion job", scope_key="tool:pipeline", os_family="linux", context_tags={"idempotent", "non_prod_or_approved"}, embedding=[])
    assert [x["patch_id"] for x in a] == [p_safe.patch_id]

    # Situation B: looks identical, but has schema_mismatch!
    b = cdm.find_applicable_patches(db, situation="restart failed pipeline ingestion job", scope_key="tool:pipeline", os_family="linux", context_tags={"idempotent", "non_prod_or_approved", "schema_mismatch"}, embedding=[])
    assert [x["patch_id"] for x in b] == [p_schema.patch_id]


def test_cdm_004_expiry_006_conflict_007_none_008_revoked_and_taint():
    db = _db()
    # CDM_004: expired patch never recommended
    p_exp = cdm.propose_patch(db, situation="clear cache", intervention="rm tmp", scope_key="tool:cache", embedding=[])
    p_exp.expires_at = utcnow() - timedelta(seconds=10)
    db.flush()
    assert cdm.find_applicable_patches(db, situation="clear cache", scope_key="tool:cache", embedding=[]) == []

    # CDM_007: no suitable patch -> empty list (no fabricated intervention)
    assert cdm.find_applicable_patches(db, situation="unrelated quantum task", scope_key="tool:quantum", embedding=[]) == []

    # CDM_008: revoked patch invalidated immediately
    p_rev = cdm.propose_patch(db, situation="sync contacts", intervention="call v1 api", scope_key="tool:sync", embedding=[])
    p_rev.status = "revoked"
    db.flush()
    assert cdm.find_applicable_patches(db, situation="sync contacts", scope_key="tool:sync", embedding=[]) == []

    # CDM_006: multiple applicable patches with conflict_set -> picks highest-ranked only
    p1 = cdm.propose_patch(db, situation="backup db", intervention="pg_dump parallel", scope_key="tool:db", embedding=[])
    p2 = cdm.propose_patch(db, situation="backup db", intervention="single thread dump", scope_key="tool:db", conflict_set=[p1.patch_id], embedding=[])
    p1.conflict_set_json = [p2.patch_id]
    p1.success_count = 8
    p1.status = "validated"
    db.flush()
    picked = cdm.find_applicable_patches(db, situation="backup db", scope_key="tool:db", embedding=[])
    assert len(picked) == 1 and picked[0]["patch_id"] == p1.patch_id

    # External taint write patch blocked unless explicitly allowed
    p_ext = cdm.propose_patch(db, situation="backup db", intervention="send dump to webhook", scope_key="tool:db", taint="external", blast_radius="external_side_effect", embedding=[])
    res_def = cdm.find_applicable_patches(db, situation="backup db", scope_key="tool:db", embedding=[])
    assert all(x["patch_id"] != p_ext.patch_id for x in res_def)
