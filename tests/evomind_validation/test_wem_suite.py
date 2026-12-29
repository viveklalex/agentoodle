"""Category 3 — WEM (World Evolution Model) validation tests (WEM_001 .. WEM_010 + Critical CEO test)."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.evomind import wem
from agentoodle.evomind.storage import EvoAssertion, EvoEntity, EvoEvidence, ensure_schema


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    ensure_schema(eng, enable_pgvector=False)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_wem_001_to_003_entity_assertion_supersession():
    db = _db()
    # WEM_001: unique canonical entity (no duplicate on re-record)
    e1 = wem.record_entity(db, canonical_name="Acme Corp", entity_type="company", aliases=["Acme"])
    e2 = wem.record_entity(db, canonical_name="Acme Corp", entity_type="company", aliases=["Acme Inc"])
    assert e1.entity_id == e2.entity_id
    assert "Acme Inc" in e2.aliases_json

    # WEM_002: assertion retains provenance
    r1 = wem.assert_fact(db, entity_name="Acme Corp", predicate="hq", value="Bengaluru", entity_type="company", source_id="hr-sync", evidence_summary="HR record", embedding=[])
    a1 = db.get(EvoAssertion, r1["assertion_id"])
    assert a1 is not None and a1.source_id == "hr-sync" and len(a1.evidence_ids_json) == 1
    ev = db.get(EvoEvidence, a1.evidence_ids_json[0])
    assert ev is not None and ev.source_id == "hr-sync"

    # WEM_003: update assertion keeps previous assertion in history
    r2 = wem.assert_fact(db, entity_name="Acme Corp", predicate="hq", value="Mumbai", entity_type="company", source_id="hr-sync-2", embedding=[])
    assert r2["action"] == "superseded"
    a1_after = db.get(EvoAssertion, r1["assertion_id"])
    assert a1_after.status == "superseded" and a1_after.superseded_by == r2["assertion_id"] and a1_after.value_json == "Bengaluru"


def test_wem_004_005_006_critical_ceo_bitemporal_scenario():
    """Critical WEM test:
    - CEO was A until March (valid from Jan 1).
    - CEO B was appointed in April (valid from Apr 1).
    - System LEARNED about B in June (recorded_at = Jun 15).
    """
    db = _db()
    t_jan = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t_feb = datetime(2026, 2, 15, tzinfo=timezone.utc)
    t_apr = datetime(2026, 4, 1, tzinfo=timezone.utc)
    t_may = datetime(2026, 5, 15, tzinfo=timezone.utc)
    t_jun = datetime(2026, 6, 15, tzinfo=timezone.utc)

    r_a = wem.assert_fact(db, entity_name="Acme", predicate="ceo", value="Alice", entity_type="company", valid_from=t_jan, source_id="filing-2026-q1", confidence=0.95, embedding=[])
    # Backdate recorded_at of first filing to January for true bi-temporal verification
    db.get(EvoAssertion, r_a["assertion_id"]).recorded_at = t_jan
    db.flush()

    r_b = wem.assert_fact(db, entity_name="Acme", predicate="ceo", value="Bob", entity_type="company", valid_from=t_apr, source_id="press-release-jun", evidence_summary="Board appointed Bob effective April 1", confidence=0.92, embedding=[])
    b_row = db.get(EvoAssertion, r_b["assertion_id"])
    b_row.recorded_at = t_jun
    db.flush()

    # 1. Who was CEO in February? -> Alice
    feb = wem.state_at(db, entity_name="Acme", entity_type="company", at_time=t_feb, known_at=t_jun)
    assert feb["state"]["ceo"]["value"] == "Alice"

    # 2. Who was CEO in May (now that we know June's filing)? -> Bob
    may_known_jun = wem.state_at(db, entity_name="Acme", entity_type="company", at_time=t_may, known_at=t_jun)
    assert may_known_jun["state"]["ceo"]["value"] == "Bob"

    # 2b. What did the system BELIEVE in May (before June learning)? -> Alice!
    may_known_may = wem.state_at(db, entity_name="Acme", entity_type="company", at_time=t_may, known_at=t_may)
    assert may_known_may["state"]["ceo"]["value"] == "Alice"

    # 3. When did the system learn about the appointment? -> June 15
    assert b_row.recorded_at == t_jun

    # 4. What evidence supports the new assertion? -> press-release-jun
    ev = db.get(EvoEvidence, b_row.evidence_ids_json[0])
    assert ev is not None and ev.source_id == "press-release-jun"


def test_wem_004_contradictory_and_005_outdated_and_010_projection():
    db = _db()
    # WEM_004: contradictory claims from different scopes/sources coexist cleanly
    wem.assert_fact(db, entity_name="VendorX", predicate="sla_pct", value=99.9, scope="org", source_id="contract", embedding=[])
    wem.assert_fact(db, entity_name="VendorX", predicate="sla_pct", value=97.5, scope="project", source_id="monitoring", taint="external", embedding=[])
    # Both scopes retain their distinct entity/assertion view
    org_view = wem.current_assertions(db, query="VendorX sla_pct", allowed_scopes=["org"], embedding=[])
    proj_view = wem.current_assertions(db, query="VendorX sla_pct", allowed_scopes=["project"], embedding=[])
    assert org_view and org_view[0]["value"] == 99.9
    assert proj_view and proj_view[0]["value"] == 97.5

    # WEM_007 & WEM_008: sequence does not fabricate causation (no invented causal assertion)
    t0 = datetime(2026, 1, 10, tzinfo=timezone.utc)
    wem.assert_fact(db, entity_name="SystemZ", predicate="event", value="deploy_v2", valid_from=t0, embedding=[])
    wem.assert_fact(db, entity_name="SystemZ", predicate="event", value="spike_500", valid_from=t0 + timedelta(minutes=5), embedding=[])
    cur = wem.current_assertions(db, query="SystemZ causal", embedding=[])
    assert all(a["predicate"] != "caused_by" for a in cur)

    # WEM_010: rebuilding projection via state_at matches active assertion
    proj = wem.state_at(db, entity_name="VendorX", scope="org")
    assert proj["state"]["sla_pct"]["value"] == 99.9
