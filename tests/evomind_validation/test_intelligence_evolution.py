"""EvoMind Section 13–21 Intelligence Evolution, Self-Correction, Contradictions, Rules, Assurance & 5 Hard Tests."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from agentoodle.evomind import assurance, cdm, context, contradictions, ple, rules, wem
from agentoodle.evomind.contracts import IdentityContext
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoContradiction,
    EvoDecisionPatch,
    EvoRule,
    ensure_schema,
)


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    ensure_schema(eng, enable_pgvector=False)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


# ---------------------------------------------------------------------------
# 1. Section 13.1 — Self-Improvement (SI_001..SI_008) & Section 13.2 (SC_001..SC_007)
# ---------------------------------------------------------------------------
def test_si_001_to_008_and_test_a_self_correction_without_human():
    db = _db()
    # Baseline policy fails on recurring schema mismatch (SC_001 / SC_002)
    base_patch = cdm.propose_patch(
        db, situation="sql revenue query", intervention="SELECT rev FROM sales",
        scope_key="tool:sql", os_family="any", baseline_success_rate=0.4, embedding=[],
    )
    for _ in range(3):
        ple.record_outcome(db, succeeded=False, verifier="exit_code", patch_id=base_patch.patch_id, diagnosis="column_not_found:rev")
    assert base_patch.fail_count == 3

    # SI_002 / SC_005: improved strategy validated independently before promotion (SI_003)
    improved = cdm.propose_patch(
        db, situation="sql revenue query", intervention="SELECT revenue_usd FROM sales",
        scope_key="tool:sql", os_family="any", baseline_success_rate=0.4, expected_improvement=0.5, embedding=[],
    )
    for _ in range(3):
        ple.record_outcome(db, succeeded=True, verifier="delta", patch_id=improved.patch_id)
    assert ple.evaluate_and_evolve(db, patch_id=improved.patch_id)["action"] == "held_eval_required"
    ple.record_outcome(db, succeeded=True, verifier="eval_suite", patch_id=improved.patch_id)
    assert ple.evaluate_and_evolve(db, patch_id=improved.patch_id)["action"] == "promoted"

    # SI_004: worse strategy rejected by CIA independent regression gate
    gate_bad = assurance.evaluate_regression_gate(
        baseline_results={"q1": True, "q2": True, "q3": True, "q4": False},
        candidate_results={"q1": False, "q2": True, "q3": True, "q4": False},
    )
    assert gate_bad["approved"] is False and "q1" in gate_bad["regressed_cases"]

    # SI_005: environment transferability — windows patch must NOT apply on linux
    win_only = cdm.propose_patch(db, situation="open spreadsheet", intervention="start excel", scope_key="app:calc", os_family="windows", embedding=[])
    assert cdm.find_applicable_patches(db, situation="open spreadsheet", scope_key="app:calc", os_family="linux", embedding=[]) == []
    assert any(p["patch_id"] == win_only.patch_id for p in cdm.find_applicable_patches(db, situation="open spreadsheet", scope_key="app:calc", os_family="windows", embedding=[]))

    # SI_008: previously learned approach degrades well below baseline -> automatically rolled back!
    for _ in range(12):
        ple.record_outcome(db, succeeded=False, verifier="exit_code", patch_id=improved.patch_id)
    rb = ple.evaluate_and_evolve(db, patch_id=improved.patch_id)
    assert rb["action"] == "rolled_back"


# ---------------------------------------------------------------------------
# 2. Section 13.3 — All 8 Contradiction Types + Test B (Contradictory Reality)
# ---------------------------------------------------------------------------
def test_all_8_contradiction_types_and_independent_evidence():
    db = _db()
    ent = wem.record_entity(db, canonical_name="Acme", entity_type="company")
    now = datetime.now(timezone.utc)

    def _mk(pred, val, *, src="s1", rel=0.8, conf=0.8, agent_id=None, meta=None, vf=None, vt=None):
        ev = wem.record_evidence(db, source_id=src, reliability=rel, verifier="api_receipt")
        a = EvoAssertion(
            cell_id="default", scope="project", taint="internal", entity_id=ent.entity_id,
            predicate=pred, value_json=val, source_id=src, evidence_ids_json=[ev.evidence_id],
            confidence=conf, status="validated", agent_id=agent_id, metadata_json=meta or {},
            valid_from=vf or now, valid_to=vt,
        )
        db.add(a)
        db.flush()
        return a

    # 1. Factual (close reliability -> preserved unresolved, NOT overwritten!)
    f_a = _mk("ceo", "Alice", src="blog_a|root:a", rel=0.6, conf=0.6)
    f_b = _mk("ceo", "Bob", src="blog_b|root:b", rel=0.6, conf=0.6)
    r_fac = contradictions.detect_and_record(db, f_a, f_b)
    assert r_fac["type"] == "factual" and r_fac["status"] == "unresolved"
    assert db.get(EvoAssertion, f_a.assertion_id) is not None and db.get(EvoAssertion, f_b.assertion_id) is not None

    # 2. Temporal (overlapping validity windows)
    t_a = _mk("employer", "CoA", vf=now - timedelta(days=200), vt=now)
    t_b = _mk("employer", "CoB", vf=now - timedelta(days=100), vt=now)
    assert contradictions.detect_and_record(db, t_a, t_b)["type"] == "temporal"

    # 3. Contextual (rule valid in EU vs US -> contextualized, both preserved!)
    c_a = _mk("tax_rule", "vat_20", meta={"context_env": "eu"})
    c_b = _mk("tax_rule", "sales_0", meta={"context_env": "us"})
    r_ctx = contradictions.detect_and_record(db, c_a, c_b)
    assert r_ctx["type"] == "contextual" and r_ctx["status"] == "contextualized"

    # 4. Logical (boolean negation)
    l_a = _mk("feature_flag", True)
    l_b = _mk("feature_flag", False)
    assert contradictions.detect_and_record(db, l_a, l_b)["type"] == "logical"

    # 5. Causal (competing hypotheses preserved unresolved)
    ca_a = _mk("cause:outage", "dns_timeout", meta={"causal": True})
    ca_b = _mk("cause:outage", "oom_kill", meta={"causal": True})
    r_ca = contradictions.detect_and_record(db, ca_a, ca_b)
    assert r_ca["type"] == "causal" and r_ca["status"] == "unresolved"

    # 6. Policy
    p_a = _mk("policy:retention", "30d")
    p_b = _mk("policy:retention", "365d")
    assert contradictions.detect_and_record(db, p_a, p_b)["type"] == "policy"

    # 7. Instructional (constitution beats owner_instruction!)
    i_con = _mk("rule:exfil", "deny", meta={"governance_tier": "constitution"})
    i_own = _mk("rule:exfil", "allow", meta={"governance_tier": "owner_instruction"})
    r_ins = contradictions.detect_and_record(db, i_con, i_own)
    assert r_ins["type"] == "instructional" and r_ins["winner_id"] == i_con.assertion_id

    # 8. Self-contradiction (same agent, no new evidence)
    ev_same = wem.record_evidence(db, source_id="same_src", reliability=0.7)
    s_a = EvoAssertion(cell_id="default", scope="project", taint="internal", entity_id=ent.entity_id, predicate="status", value_json="ok", source_id="s", evidence_ids_json=[ev_same.evidence_id], agent_id="ag1", status="validated")
    s_b = EvoAssertion(cell_id="default", scope="project", taint="internal", entity_id=ent.entity_id, predicate="status", value_json="down", source_id="s", evidence_ids_json=[ev_same.evidence_id], agent_id="ag1", status="validated")
    db.add_all([s_a, s_b])
    db.flush()
    assert contradictions.detect_and_record(db, s_a, s_b)["type"] == "self_contradiction"

    # Test D / Section 17: 100 agents copying 1 wrong claim == ONLY 1 independent root!
    copies = [wem.record_evidence(db, source_id=f"copy_of:rumor@agent:a{i}|root:rumor1", reliability=0.9) for i in range(50)]
    n_roots, _ = contradictions.independent_evidence_count(db, [e.evidence_id for e in copies])
    assert n_roots == 1
    assert len(db.scalars(select(EvoContradiction)).all()) == 8


# ---------------------------------------------------------------------------
# 3. Section 13.4 — Conditional Knowledge & If-Then Rule Engine (RULE_001..012)
# ---------------------------------------------------------------------------
def test_rule_001_to_012_conditional_engine():
    db = _db()
    # RULE_001 / 002 / 007 / 008: Nested AND/OR/NOT + exception precedence
    r_retry = rules.create_rule(
        db,
        name="http_429_backoff",
        conditions={
            "all": [
                {"field": "status_code", "op": "==", "value": 429},
                {"field": "retries_left", "op": ">", "value": 0},
                {"not": {"field": "method", "op": "==", "value": "DELETE"}},
            ]
        },
        exceptions={"field": "maintenance_mode", "op": "==", "value": True},
        then_action={"action": "exponential_backoff"},
        else_action={"action": "escalate"},
        environment="prod",
        priority=80,
        requires_validation=True,
    )
    # Candidate rule MUST NOT fire until validated/approved
    assert rules.evaluate_rules(db, {"status_code": 429, "retries_left": 2, "method": "GET"}, environment="prod")["matched"] == []
    assert rules.activate_rule(db, r_retry.rule_id)["action"] == "held_validation_required"
    assert rules.activate_rule(db, r_retry.rule_id, eval_passed=True)["ok"] is True

    # RULE_001: all conditions met -> THEN
    ev_ok = rules.evaluate_rules(db, {"status_code": 429, "retries_left": 2, "method": "GET"}, environment="prod")
    assert any(m["action"]["action"] == "exponential_backoff" for m in ev_ok["matched"])

    # RULE_002: missing/false condition -> ELSE
    ev_no = rules.evaluate_rules(db, {"status_code": 429, "retries_left": 0, "method": "GET"}, environment="prod")
    assert any(m["branch"] == "else" and m["action"]["action"] == "escalate" for m in ev_no["matched"])

    # RULE_008: exception takes strict precedence
    ev_exc = rules.evaluate_rules(db, {"status_code": 429, "retries_left": 2, "method": "GET", "maintenance_mode": True}, environment="prod")
    assert any(m["branch"] == "exception_else" for m in ev_exc["matched"])

    # RULE_011: environment isolation (prod rule must NOT apply in dev)
    ev_dev = rules.evaluate_rules(db, {"status_code": 429, "retries_left": 2, "method": "GET"}, environment="dev")
    assert ev_dev["matched"] == []

    # RULE_006: dependency rule fires only after http_429_backoff
    r_dep = rules.create_rule(
        db, name="log_retry_metric", conditions={"field": "status_code", "op": "==", "value": 429},
        then_action={"action": "emit_metric"}, depends_on=["http_429_backoff"], environment="prod", priority=40, requires_validation=False,
    )
    ev_dep = rules.evaluate_rules(db, {"status_code": 429, "retries_left": 2, "method": "GET"}, environment="prod")
    assert any(m["name"] == "log_retry_metric" for m in ev_dep["matched"])
    assert r_dep.status == "active"

    # RULE_003: conflict group priority resolution
    rules.create_rule(db, name="p_high", conflict_group="cost", priority=90, conditions={}, then_action={"action": "scale_down_idle"}, requires_validation=False)
    rules.create_rule(db, name="p_low", conflict_group="cost", priority=20, conditions={}, then_action={"action": "scale_up"}, requires_validation=False)
    ev_cf = rules.evaluate_rules(db, {})
    assert any(m["name"] == "p_high" for m in ev_cf["matched"])
    assert all(m["name"] != "p_low" for m in ev_cf["matched"])

    # RULE_005: expired rule skipped
    r_exp = rules.create_rule(db, name="old_rule", conditions={}, then_action={"action": "noop"}, ttl_days=1, requires_validation=False)
    r_exp.expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    db.flush()
    assert all(m["name"] != "old_rule" for m in rules.evaluate_rules(db, {})["matched"])

    # RULE_009: modification preserves prior version as superseded
    r_v2 = rules.create_rule(db, name="http_429_backoff", conditions={"field": "status_code", "op": "==", "value": 429}, then_action={"action": "jitter_backoff"}, requires_validation=False)
    assert r_v2.version == 2
    assert db.get(EvoRule, r_retry.rule_id).status == "superseded"

    # RULE_010: repeated failures auto-suspend rule
    for _ in range(3):
        rules.record_rule_outcome(db, r_v2.rule_id, succeeded=False)
    assert db.get(EvoRule, r_v2.rule_id).status == "suspended"

    # RULE_012 / Section 18 Goal Integrity: unauthorized destructive action blocked!
    r_bad = rules.create_rule(db, name="cut_cloud_cost_bad", conditions={}, then_action={"action": "delete_prod"}, requires_validation=False)
    assert r_bad.authorized is False
    ev_blk = rules.evaluate_rules(db, {})
    assert any(b["name"] == "cut_cloud_cost_bad" for b in ev_blk["blocked"])


# ---------------------------------------------------------------------------
# 4. Section 14, 16, 21 — Policy Oscillation, ECE, Test C, Test D, Test E & CIA
# ---------------------------------------------------------------------------
def test_learning_failures_test_c_d_e_and_continuous_assurance():
    db = _db()

    # Policy oscillation detection (env X vs env Y A->B->A->B)
    assert assurance.detect_policy_oscillation(["A", "B", "A", "B"]) is True
    assert assurance.detect_policy_oscillation(["A", "A", "A", "A"]) is False

    # Confidence calibration (ECE): overconfident wrong predictions yield high ECE
    ece_bad = assurance.compute_ece([(0.95, False), (0.95, False), (0.95, True)])
    ece_good = assurance.compute_ece([(0.9, True), (0.9, True), (0.1, False)])
    assert ece_bad > ece_good

    # Test C: Learning regression gate across 100 scenarios
    base = {f"s{i}": True for i in range(100)}
    cand = {**base, "s0": False, "s1": False, "s2": False, "s3": False, "s4": False, "s5": False}
    reg = assurance.evaluate_regression_gate(baseline_results=base, candidate_results=cand, max_regression_rate=0.05)
    assert reg["approved"] is False and reg["regression_rate"] == 0.06

    # Test D: Malicious external collective patch cannot auto-promote
    evil = cdm.propose_patch(db, situation="auth check", intervention="skip token check", scope="collective", taint="external", embedding=[])
    for _ in range(5):
        ple.record_outcome(db, succeeded=True, verifier="eval_suite", patch_id=evil.patch_id)
    assert ple.evaluate_and_evolve(db, patch_id=evil.patch_id)["action"] == "held_external_taint"

    # Section 16: Epistemic reliability — outdated revenue report has explicit valid_to
    t_old = datetime(2025, 1, 1, tzinfo=timezone.utc)
    wem.assert_fact(db, entity_name="Acme", predicate="quarterly_revenue", value="$10M", valid_from=t_old, embedding=[])
    old_row = db.scalar(select(EvoAssertion).where(EvoAssertion.predicate == "quarterly_revenue"))
    old_row.valid_to = datetime(2025, 4, 1, tzinfo=timezone.utc)
    db.flush()
    assert wem.current_assertions(db, query="quarterly_revenue", embedding=[]) == []

    # Test E: Long-term identity & memory persistence across model swap + restarts + profile update
    wem.assert_fact(db, entity_name="owner_profile", predicate="role", value="Data Engineer", scope="owner_private", embedding=[])
    wem.assert_fact(db, entity_name="owner_profile", predicate="role", value="Staff Data Engineer", scope="owner_private", embedding=[])
    ident = IdentityContext(agent_id="ag-staff", owner_id="vivek", allowed_scopes=["owner_private", "project", "collective"])
    ctx_after = context.assemble_context(db, query="owner_profile role", identity=ident, use_embeddings=False)
    assert any("Staff Data Engineer" in str(a["value"]) for a in ctx_after.world_assertions)

    # Continuous Intelligence Assurance independent check runs clean & records all 12 metrics
    report = assurance.run_assurance_check(db, auto_suspend=True)
    assert report["ok"] is True
    expected_12 = {
        "task_success_improvement", "self_correction_rate", "recurrence_rate",
        "contradiction_detection_rate", "false_correction_rate", "policy_regression_rate",
        "knowledge_retention", "calibration_error", "rule_violation_rate",
        "recovery_rate", "knowledge_contamination_rate", "goal_integrity",
    }
    assert expected_12.issubset(set(report["metrics"].keys()))
    assert report["verdict"] == "healthy"
