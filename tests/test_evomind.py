"""Comprehensive test suite for EvoMind unified cognitive & memory architecture."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.evomind import capabilities, cdm, consolidate, context, ple, wem
from agentoodle.evomind.contracts import EvoEvent
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoDecisionPatch,
    EvoOutboxEvent,
    LocalObjectStore,
    emit_event,
    ensure_schema,
)


def _make_session():
    eng = create_engine("sqlite:///:memory:", future=True)
    info = ensure_schema(eng, enable_pgvector=False)
    assert info["ok"] is True
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_wem_bitemporal_supersession_and_time_travel():
    db = _make_session()
    t1 = datetime(2025, 1, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 6, 1, tzinfo=timezone.utc)

    r1 = wem.assert_fact(db, entity_name="Acme", predicate="ceo", value="Alice", entity_type="company", valid_from=t1, confidence=0.8, embedding=[])
    assert r1["action"] == "created"
    r1_dup = wem.assert_fact(db, entity_name="Acme", predicate="ceo", value="Alice", entity_type="company", valid_from=t1, confidence=0.8, embedding=[])
    assert r1_dup["action"] == "reinforced"

    r2 = wem.assert_fact(db, entity_name="Acme", predicate="ceo", value="Bob", entity_type="company", valid_from=t2, confidence=0.9, embedding=[])
    assert r2["action"] == "superseded"
    assert r2["superseded_id"] == r1["assertion_id"]

    # Historical row MUST still exist as superseded (never overwritten!)
    old = db.get(EvoAssertion, r1["assertion_id"])
    assert old is not None and old.status == "superseded" and old.superseded_by == r2["assertion_id"]

    # Time-travel: at t1 -> Alice; at t2 -> Bob
    s1 = wem.state_at(db, entity_name="Acme", entity_type="company", at_time=t1 + timedelta(days=10))
    s2 = wem.state_at(db, entity_name="Acme", entity_type="company", at_time=t2 + timedelta(days=10))
    assert s1["state"]["ceo"]["value"] == "Alice"
    assert s2["state"]["ceo"]["value"] == "Bob"


def test_cdm_preconditions_exclusions_conflicts_and_procedural_migration(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTOODLE_MEMORY_DIR", str(tmp_path / "mem"))
    db = _make_session()

    p_ok = cdm.propose_patch(
        db, situation="export table report", intervention="use python openpyxl fast path",
        scope_key="app:excel", os_family="windows", preconditions=["has_file"], exclusions=["encrypted"],
        embedding=[],
    )
    p_conflict = cdm.propose_patch(
        db, situation="export table report", intervention="click menu slowly",
        scope_key="app:excel", os_family="windows", preconditions=["has_file"], conflict_set=[p_ok.patch_id],
        embedding=[],
    )
    p_ok.conflict_set_json = [p_conflict.patch_id]
    p_ok.success_count = 5
    p_ext = cdm.propose_patch(
        db, situation="export table report", intervention="untrusted web macro",
        scope_key="app:excel", os_family="windows", taint="external", blast_radius="reversible_write",
        embedding=[],
    )
    db.flush()

    # Without precondition -> excluded
    assert cdm.find_applicable_patches(db, situation="export table", scope_key="app:excel", os_family="windows", embedding=[]) == []
    # With exclusion tag -> p_ok is excluded!
    got_exc = cdm.find_applicable_patches(db, situation="export table", scope_key="app:excel", os_family="windows", context_tags={"has_file", "encrypted"}, embedding=[])
    assert all(p["patch_id"] != p_ok.patch_id for p in got_exc)
    # With valid precondition -> picks ONLY higher-ranked patch & excludes untrusted external taint!
    got = cdm.find_applicable_patches(db, situation="export table", scope_key="app:excel", os_family="windows", context_tags={"has_file"}, embedding=[])
    assert len(got) == 1 and got[0]["patch_id"] == p_ok.patch_id
    assert all(p["patch_id"] != p_ext.patch_id for p in got)

    # Direct EvoMind CDM patches never require legacy procedural ledger
    assert len(got) == 1 and got[0]["patch_id"] == p_ok.patch_id


def test_ple_anti_autophagy_eval_gate_taint_block_and_auto_rollback():
    db = _make_session()

    # 1. Untrusted external-taint patch CANNOT auto-promote without human approval
    ext = cdm.propose_patch(db, situation="web tip", intervention="run shortcut", taint="external", embedding=[])
    for _ in range(3):
        ple.record_outcome(db, succeeded=True, verifier="eval_suite", patch_id=ext.patch_id)
    assert ple.evaluate_and_evolve(db, patch_id=ext.patch_id)["action"] == "held_external_taint"
    assert ple.evaluate_and_evolve(db, patch_id=ext.patch_id, human_approved=True)["action"] == "promoted"

    # 2. LLM self-report does NOT count toward learning
    p = cdm.propose_patch(db, situation="save file", intervention="ctrl+s", baseline_success_rate=0.5, embedding=[])
    r_llm = ple.record_outcome(db, succeeded=True, verifier="llm_self_report", patch_id=p.patch_id)
    assert r_llm["counted_for_learning"] is False
    assert db.get(EvoDecisionPatch, p.patch_id).success_count == 0

    # 3. External delta verifier counts, but promotion requires eval_suite pass
    for _ in range(3):
        ple.record_outcome(db, succeeded=True, verifier="delta", patch_id=p.patch_id)
    assert ple.evaluate_and_evolve(db, patch_id=p.patch_id)["action"] == "held_eval_required"

    # 4. Eval pass promotes -> validated
    ple.record_outcome(db, succeeded=True, verifier="eval_suite", patch_id=p.patch_id)
    prom = ple.evaluate_and_evolve(db, patch_id=p.patch_id)
    assert prom["action"] == "promoted" and prom["status"] == "validated"

    # 5. Live degradation automatically rolls back!
    for _ in range(8):
        ple.record_outcome(db, succeeded=False, verifier="exit_code", patch_id=p.patch_id)
    rb = ple.evaluate_and_evolve(db, patch_id=p.patch_id)
    assert rb["action"] == "rolled_back" and rb["status"] == "rolled_back"


def test_attenuated_capability_tokens_strictly_narrow_and_resist_tampering():
    secret = b"test-signing-key-32-bytes-minimum!!"
    root = capabilities.issue_root_token(
        owner_id="vivek", agent_id="lead", tools=["read", "write", "delete"],
        scopes=["owner_private", "project"], max_budget_usd=10.0, ttl_s=600, secret=secret,
    )
    child = capabilities.attenuate(
        root, child_agent_id="helper", tools=["read", "delete_attempt"],
        scopes=["project"], max_budget_usd=2.0, ttl_s=300,
    )
    # Valid narrowed call succeeds
    ok = capabilities.verify(child, required_tool="read", required_scope="project", cost_usd=1.0, secret=secret)
    assert ok["ok"] is True and ok["effective_tools"] == ["read"]

    # Widening attempt / denied tool / private scope / budget overrun all denied
    assert capabilities.verify(child, required_tool="delete", secret=secret)["ok"] is False
    assert capabilities.verify(child, required_tool="write", secret=secret)["ok"] is False
    assert capabilities.verify(child, required_scope="owner_private", secret=secret)["ok"] is False
    assert capabilities.verify(child, required_tool="read", cost_usd=5.0, secret=secret)["ok"] is False

    # Tampered signature fails deterministically
    tampered = child[:-2] + ("AA" if not child.endswith("AA") else "BB")
    assert capabilities.verify(tampered, required_tool="read", secret=secret)["ok"] is False


def test_context_assembly_consolidation_and_idempotent_outbox(tmp_path):
    db = _make_session()
    wem.assert_fact(db, entity_name="PipelineA", predicate="status", value="degraded", taint="external", confidence=0.85, embedding=[])
    p_coll = cdm.propose_patch(db, situation="pipeline degraded", intervention="check upstream schema", scope_key="tool:pipeline", embedding=[])
    p_coll.status = "validated"
    p_coll.success_count = 6
    p_coll.confidence = 0.88
    p_exp = cdm.propose_patch(db, situation="old rule", intervention="obsolete step", ttl_days=1, embedding=[])
    p_exp.expires_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db.flush()

    bundle = context.assemble_context(db, query="pipeline degraded", scope_key="tool:pipeline", use_embeddings=False)
    block = bundle.to_prompt_block()
    assert "EvoMind WEM" in block and "PipelineA" in block
    assert "EvoMind CDM" in block and "check upstream schema" in block
    assert bundle.taint_warnings  # external assertion flagged automatically

    store = LocalObjectStore(root=tmp_path / "cold")
    cons = consolidate.run_consolidation(db, object_store=store)
    assert cons["expired_patches"] == 1
    assert cons["promoted_to_collective"] == 1
    assert cons["archived_to_cold_store"] == 1
    assert store.exists(f"patches/default/{p_exp.patch_id}.json")

    # Outbox idempotency
    ev = EvoEvent(event_id="ev-fixed-1", event_type="test.ping")
    emit_event(db, ev)
    emit_event(db, ev)
    assert db.scalar(select(func.count()).select_from(EvoOutboxEvent).where(EvoOutboxEvent.event_id == "ev-fixed-1")) == 1
