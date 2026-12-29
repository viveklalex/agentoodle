"""Validation tests for EvoMind Deterministic Live Situation Frame (PAST | NOW | NEXT)."""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from agentoodle.evomind import cdm, contradictions, rules, situation, wem
from agentoodle.evomind.storage import EvoAssertion, ensure_schema


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    ensure_schema(eng, enable_pgvector=False)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_situation_frame_past_now_next_loop_guard_and_secret_scrub():
    db = _db()
    # Add an unresolved contradiction
    ent = wem.record_entity(db, canonical_name="SalesDB", entity_type="db")
    a1 = EvoAssertion(cell_id="default", scope="project", taint="internal", entity_id=ent.entity_id, predicate="column", value_json="rev", source_id="s1", status="validated")
    a2 = EvoAssertion(cell_id="default", scope="project", taint="internal", entity_id=ent.entity_id, predicate="column", value_json="revenue_usd", source_id="s2", status="validated")
    db.add_all([a1, a2])
    db.flush()
    contradictions.detect_and_record(db, a1, a2)

    # Add an active If-Then rule for schema_mismatch
    rules.create_rule(
        db,
        name="schema_mismatch",
        conditions={"field": "error_class", "op": "==", "value": "schema_mismatch"},
        then_action={"action": "inspect_schema_first", "guidance": "Inspect actual columns before retrying SQL."},
        requires_validation=False,
    )
    # Add a shadow CDM patch
    p = cdm.propose_patch(
        db,
        situation="recover failed sales sql query",
        intervention="Run sql_schema('sales') then retry query",
        scope_key="tool:sql",
        os_family="windows",
        embedding=[],
    )
    p.status = "shadow"
    db.flush()

    frame = situation.build_situation_frame(
        goal="Recover sales SQL query with token=sk_live_secret_999999999",
        step=4,
        receipts=[
            {"name": "sql_query", "ok": False, "error": "UndefinedColumn: column rev does not exist"},
            {"name": "sql_query", "ok": False, "error": "UndefinedColumn: column rev does not exist"},
            {"name": "list_tables", "ok": True, "summary": "found table sales"},
        ],
        os_family="windows",
        scope_key="tool:sql",
        available_tools=["sql_schema", "sql_query", "email__send_message", "omni__kill_app"],
        db=db,
        max_chars=1400,
    )
    assert len(frame) <= 1400
    assert "[LIVE SITUATION FRAME — step 4]" in frame
    assert "PAST" in frame and "NOW:" in frame and "NEXT" in frame
    assert "open_contradictions=1" in frame
    assert "DO NOT repeat identical arguments" in frame
    assert "Inspect actual columns before retrying SQL" in frame
    assert "Run sql_schema('sales')" in frame
    assert "IRREVERSIBLE" in frame and "email__send_message" in frame
    assert "sk_live_secret_999999999" not in frame and "[REDACTED]" in frame


def test_situation_frame_safe_without_db_and_budget_enforced():
    frame = situation.build_situation_frame(
        goal="A" * 500,
        step=2,
        receipts=[{"name": f"step_{i}", "ok": True, "summary": "x" * 100} for i in range(10)],
        os_family="linux",
        db=None,
        max_chars=400,
    )
    assert len(frame) <= 400
    assert "PAST" in frame and "NOW:" in frame and "os=linux" in frame
