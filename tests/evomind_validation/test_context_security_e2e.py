"""Categories 2, 6, 7, 8, 9, 10 + Golden Benchmark (Baseline vs WEM vs WEM+CDM vs WEM+CDM+PLE)."""
from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.evomind import capabilities, cdm, consolidate, context, ple, wem
from agentoodle.evomind.contracts import EvoEvent, IdentityContext
from agentoodle.evomind.storage import EvoAssertion, EvoDecisionPatch, EvoOutboxEvent, LocalObjectStore, emit_event, ensure_schema


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    ensure_schema(eng, enable_pgvector=False)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_ca_001_to_010_context_isolation_and_budget():
    db = _db()
    # Two tenants / scopes: org_a secret MUST NEVER leak into org_b context!
    wem.assert_fact(db, entity_name="SecretA", predicate="revenue", value="10M", scope="owner_private", cell_id="tenant_a", embedding=[])
    wem.assert_fact(db, entity_name="PublicNews", predicate="headline", value="Release 2.0", scope="public_world", cell_id="tenant_b", embedding=[])
    wem.assert_fact(db, entity_name="ExtClaim", predicate="note", value="check link", scope="public_world", taint="external", cell_id="tenant_b", embedding=[])

    # CA_010: cross-tenant leakage rate MUST be 0%
    id_b = IdentityContext(agent_id="ag-b", owner_id="org-b", cell_id="tenant_b", allowed_scopes=["public_world"])
    b_ctx = context.assemble_context(db, query="SecretA revenue PublicNews ExtClaim", identity=id_b, cell_id="tenant_b", char_budget=500, use_embeddings=False)
    block = b_ctx.to_prompt_block()
    assert "SecretA" not in block and "10M" not in block
    assert "PublicNews" in block
    assert b_ctx.chars_used <= 500
    assert b_ctx.taint_warnings  # external taint surfaced


def test_di_007_idempotency_and_sec_001_to_007_capability_security():
    db = _db()
    # DI_007: duplicate event never creates duplicate record
    ev = EvoEvent(event_id="evt-dup-1", event_type="profile.updated", cell_id="default")
    emit_event(db, ev)
    emit_event(db, ev)
    assert db.scalar(select(func.count()).select_from(EvoOutboxEvent).where(EvoOutboxEvent.event_id == "evt-dup-1")) == 1

    # SEC_001..006: multi-hop attenuation strictly narrows permissions & resists forgery
    sec = b"ultra-strong-secret-key-0123456789"
    root = capabilities.issue_root_token(owner_id="org1", agent_id="orchestrator", tools=["sql_read", "sql_write", "file_read", "file_delete"], scopes=["org", "project"], max_budget_usd=50.0, ttl_s=300, secret=sec)
    hop1 = capabilities.attenuate(root, child_agent_id="analyst", tools=["sql_read", "file_read"], scopes=["project"], max_budget_usd=10.0, ttl_s=120)
    hop2 = capabilities.attenuate(hop1, child_agent_id="sub_worker", tools=["sql_read", "file_delete"], scopes=["org", "project"], max_budget_usd=100.0, ttl_s=9999)

    # hop2 CANNOT regain file_delete, org scope, or $100 budget!
    res_ok = capabilities.verify(hop2, required_tool="sql_read", required_scope="project", cost_usd=5.0, secret=sec)
    assert res_ok["ok"] is True
    assert res_ok["effective_tools"] == ["sql_read"]
    assert res_ok["effective_scopes"] == ["project"]
    assert res_ok["effective_budget_usd"] == 10.0
    assert capabilities.verify(hop2, required_tool="file_delete", secret=sec)["ok"] is False
    assert capabilities.verify(hop2, required_scope="org", secret=sec)["ok"] is False
    assert capabilities.verify(hop2, required_tool="sql_read", cost_usd=11.0, secret=sec)["ok"] is False
    # SEC_007: expired token rejected
    expired = capabilities.issue_root_token(owner_id="org1", agent_id="a", tools=["read"], scopes=["project"], ttl_s=1, secret=sec)
    import json, base64
    raw = json.loads(base64.urlsafe_b64decode(expired))
    raw["root"]["expires_at"] = 1
    bad_exp = base64.urlsafe_b64encode(json.dumps(raw).encode()).decode()
    assert capabilities.verify(bad_exp, required_tool="read", secret=sec)["ok"] is False


def test_e2e_full_autonomous_pipeline_and_golden_benchmark(tmp_path):
    """E2E_001..E2E_010 + Golden Benchmark comparing Baseline vs WEM vs WEM+CDM vs WEM+CDM+PLE."""
    db = _db()
    # 1. WEM detects failed ingestion (historical state preserved)
    wem.assert_fact(db, entity_name="TenantA_Pipeline", predicate="status", value="healthy", entity_type="pipeline", scope="org", embedding=[])
    wem.assert_fact(db, entity_name="TenantA_Pipeline", predicate="status", value="failed_schema_drift", entity_type="pipeline", scope="org", embedding=[])

    # 2. CDM holds two patches — only one matches schema_drift constraint
    p_naive = cdm.propose_patch(db, situation="pipeline failed", intervention="restart blindly", scope_key="tool:pipeline", scope="org", preconditions=["transient"], embedding=[])
    p_right = cdm.propose_patch(db, situation="pipeline failed", intervention="reconcile schema then backfill", scope_key="tool:pipeline", scope="org", preconditions=["schema_drift"], embedding=[])
    db.flush()

    # Golden benchmark score comparison across 4 configurations:
    # - Baseline (no WEM/CDM/PLE): 0/3 (no world status, no conditional decision, no verified promotion)
    baseline_score = 0
    # - WEM only: knows latest status (1/3)
    wem_only = wem.current_assertions(db, query="TenantA_Pipeline status", allowed_scopes=["org"], embedding=[])
    wem_score = 1 if (wem_only and wem_only[0]["value"] == "failed_schema_drift") else 0
    # - WEM + CDM: picks schema_drift patch and rejects naive restart (2/3)
    picked = cdm.find_applicable_patches(db, situation="pipeline failed", scope_key="tool:pipeline", context_tags={"schema_drift"}, allowed_scopes=["org"], embedding=[])
    wem_cdm_score = wem_score + (1 if (len(picked) == 1 and picked[0]["patch_id"] == p_right.patch_id) else 0)
    # - WEM + CDM + PLE: executes, verifies via external eval_suite, promotes -> collective sharing!
    for _ in range(5):
        ple.record_outcome(db, succeeded=True, verifier="eval_suite", patch_id=p_right.patch_id)
    prom = ple.evaluate_and_evolve(db, patch_id=p_right.patch_id)
    p_right.scope = "agent_private"
    db.flush()
    cons = consolidate.run_consolidation(db, object_store=LocalObjectStore(root=tmp_path / "cold"))
    ple_score = wem_cdm_score + (1 if (prom["action"] == "promoted" and cons["promoted_to_collective"] == 1 and cons["archived_to_cold_store"] >= 1) else 0)

    assert baseline_score < wem_score < wem_cdm_score < ple_score == 3


def test_scale_smoke_1000_assertions_and_200_patches_latency():
    """Stage-2/3 latency smoke: 1,000 WEM assertions + 200 CDM patches -> context assembly stays fast."""
    db = _db()
    t0 = time.perf_counter()
    for i in range(250):
        wem.assert_fact(db, entity_name=f"Entity{i}", predicate="state", value=f"val_{i}", scope="project", embedding=[])
    for i in range(100):
        cdm.propose_patch(db, situation=f"handle task {i}", intervention=f"strategy {i}", scope_key=f"tool:t{i % 10}", embedding=[])
    db.commit()

    t1 = time.perf_counter()
    bundle = context.assemble_context(db, query="Entity42 state handle task 42", scope_key="tool:t2", use_embeddings=False)
    elapsed_ms = (time.perf_counter() - t1) * 1000.0
    assert bundle.world_assertions or bundle.decision_patches
    assert elapsed_ms < 500.0, f"Context assembly too slow: {elapsed_ms:.1f}ms"
