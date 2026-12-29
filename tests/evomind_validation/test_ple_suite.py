"""Category 5 — PLE (Policy Learning & Evolution) validation tests (PLE_001 .. PLE_010 + Anti-Autophagy)."""
from __future__ import annotations

import sys
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.evomind import cdm, ple
from agentoodle.evomind.storage import EvoDecisionPatch, EvoOutcome, ensure_schema


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    ensure_schema(eng, enable_pgvector=False)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_ple_001_to_006_evidence_integrity_and_contradictions():
    db = _db()
    p = cdm.propose_patch(db, situation="fetch api", intervention="retry with jitter", baseline_success_rate=0.6, embedding=[])

    # PLE_001 & PLE_006: both success and failure retained
    ple.record_outcome(db, succeeded=True, verifier="api_receipt", patch_id=p.patch_id, latency_ms=120)
    ple.record_outcome(db, succeeded=False, verifier="exit_code", patch_id=p.patch_id, diagnosis="timeout")
    assert len(db.scalars(select(EvoOutcome).where(EvoOutcome.patch_id == p.patch_id)).all()) == 2

    # PLE_005: insufficient evidence -> no auto promotion
    assert ple.evaluate_and_evolve(db, patch_id=p.patch_id, min_samples=3)["action"] == "needs_more_evidence"

    # PLE_010: LLM self-report CANNOT count or pollute patch counters
    r = ple.record_outcome(db, succeeded=True, verifier="llm_self_report", patch_id=p.patch_id)
    assert r["counted_for_learning"] is False
    row = db.get(EvoDecisionPatch, p.patch_id)
    assert row.success_count == 1 and row.fail_count == 1


def test_ple_007_to_009_learning_without_regression_and_mutation_budget():
    db = _db()
    p = cdm.propose_patch(db, situation="parse xlsx", intervention="use openpyxl read_only", baseline_success_rate=0.5, embedding=[])

    # Require eval_suite before promoting candidate -> validated
    for _ in range(3):
        ple.record_outcome(db, succeeded=True, verifier="delta", patch_id=p.patch_id)
    assert ple.evaluate_and_evolve(db, patch_id=p.patch_id)["action"] == "held_eval_required"

    # Independent eval suite pass -> promotes cleanly with version bump
    ple.record_outcome(db, succeeded=True, verifier="eval_suite", patch_id=p.patch_id)
    prom = ple.evaluate_and_evolve(db, patch_id=p.patch_id)
    assert prom["action"] == "promoted" and prom["status"] == "validated" and prom["version"] == 2

    # Daily mutation budget cap blocks runaway policy churn
    p2 = cdm.propose_patch(db, situation="parse csv", intervention="use utf8 bom", baseline_success_rate=0.5, embedding=[])
    for _ in range(4):
        ple.record_outcome(db, succeeded=True, verifier="eval_suite", patch_id=p2.patch_id)
    assert ple.evaluate_and_evolve(db, patch_id=p2.patch_id, max_promotions_per_day=1)["action"] == "held_mutation_budget"

    # PLE_009: regression triggers automatic rollback!
    for _ in range(10):
        ple.record_outcome(db, succeeded=False, verifier="exit_code", patch_id=p.patch_id)
    rb = ple.evaluate_and_evolve(db, patch_id=p.patch_id, rollback_margin=0.10)
    assert rb["action"] == "rolled_back" and rb["status"] == "rolled_back"
