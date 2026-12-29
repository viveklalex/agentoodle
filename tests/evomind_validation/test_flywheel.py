"""Validation tests for EvoMind Closed-Loop Flywheel (Execution -> Outcome -> Patch/Rule -> Next-Run Context)."""
from __future__ import annotations

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from agentoodle.evomind import context, flywheel, rules
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoContradiction,
    EvoDecisionPatch,
    EvoOutcome,
    EvoRule,
    ensure_schema,
)
from agentoodle.evomind import wem


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    ensure_schema(eng, enable_pgvector=False)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_flywheel_failure_mints_rule_and_recovery_mints_patch():
    db = _db()
    # 1. Task fails with HTTP 429 -> records outcome + mints candidate rule + avoid patch
    r_fail = flywheel.capture_task_outcome(
        db,
        task_id="t-fail-1",
        goal="Fetch live weather data",
        succeeded=False,
        verifier="exit_code",
        tools_used=[{"name": "web_search", "ok": False, "error": "HTTP 429 rate limit"}],
        error_text="HTTP 429 rate limit exceeded",
        os_family="windows",
    )
    assert r_fail["ok"] and r_fail["rule_minted"] == "http_429_rate_limit"
    assert r_fail["patch_id"] is not None
    # Candidate rule MUST stay candidate (never silently auto-activated!)
    rule_row = db.scalar(select(EvoRule).where(EvoRule.name == "http_429_rate_limit"))
    assert rule_row is not None and rule_row.status == "candidate"

    # Duplicate capture is idempotent
    r_dup = flywheel.capture_task_outcome(
        db, task_id="t-fail-1", goal="Fetch live weather data", succeeded=False, verifier="exit_code",
    )
    assert r_dup.get("skipped") == "already_captured"

    # 2. Task fails a tool, then self-corrects and succeeds -> compiles recovery patch
    r_rec = flywheel.capture_task_outcome(
        db,
        task_id="t-rec-1",
        goal="Export quarterly sales report",
        succeeded=True,
        verifier="delta",
        tools_used=[
            {"name": "sql_query", "ok": False, "error": "UndefinedColumn: rev"},
            {"name": "sql_schema", "ok": True},
            {"name": "sql_query", "ok": True},
        ],
        error_text="UndefinedColumn: rev",
        os_family="windows",
    )
    assert r_rec["ok"] and r_rec["rule_minted"] == "schema_mismatch"
    rec_patch = db.get(EvoDecisionPatch, r_rec["patch_id"])
    assert "sql_schema" in rec_patch.intervention
    assert len(db.scalars(select(EvoOutcome)).all()) == 2


def test_flywheel_user_rating_promotes_and_corrects_and_context_injects_rules():
    db = _db()
    # User marks answer Not right with correction -> mints owner correction patch
    r_bad = flywheel.capture_user_rating(
        db,
        task_id="t-rate-1",
        goal="Format SQL summary table",
        right=False,
        words="Always include currency column and totals row",
        tools_used=[{"name": "sql_query", "ok": True}],
        os_family="windows",
    )
    assert r_bad["ok"] and r_bad.get("correction_patch_id")
    corr = db.get(EvoDecisionPatch, r_bad["correction_patch_id"])
    assert "currency column" in corr.intervention

    # Activate an If-Then rule and verify ContextAssemblyEngine injects it straight into next-run prompt!
    rule = rules.create_rule(
        db,
        name="retry_policy",
        conditions={"field": "os_family", "op": "==", "value": "windows"},
        then_action={"action": "exponential_backoff", "guidance": "Apply exponential backoff on HTTP 429."},
        requires_validation=False,
    )
    assert rule.status == "active"
    bundle = context.assemble_context(db, query="fetch api", os_family="windows", use_embeddings=False)
    block = bundle.to_prompt_block()
    assert "EvoMind Rules" in block and "exponential backoff" in block

    # Auto contradiction check detects conflicting active claim without overwriting
    ent = wem.record_entity(db, canonical_name="SvcA", entity_type="service")
    a1 = EvoAssertion(cell_id="default", scope="project", taint="internal", entity_id=ent.entity_id, predicate="healthy", value_json=True, source_id="m1", status="validated")
    a2 = EvoAssertion(cell_id="default", scope="project", taint="internal", entity_id=ent.entity_id, predicate="healthy", value_json=False, source_id="m2", status="validated")
    db.add_all([a1, a2])
    db.flush()
    c_res = flywheel.auto_check_contradiction(db, a2)
    assert c_res is not None and c_res["detected"] and c_res["type"] == "logical"
    assert len(db.scalars(select(EvoContradiction)).all()) == 1
