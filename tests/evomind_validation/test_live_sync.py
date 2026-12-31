"""Validation tests for pure EvoMind-only memory, work graph, edge links, and utilities."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agentoodle.core import memory as core_memory
from agentoodle.evomind import cdm, utils, wem, work
from agentoodle.db import Base
from agentoodle.door import PLATFORM
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoEdge,
    EvoNamespace,
    EvoOutboxEvent,
    ensure_schema,
)


def _make_session():
    eng = create_engine("sqlite:///:memory:", future=True, poolclass=StaticPool, connect_args={"check_same_thread": False})
    ensure_schema(eng, enable_pgvector=False)
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng, future=True, info={"who": PLATFORM})
    return Session, eng


def test_evomind_work_graph_edges_and_search():
    Session, _ = _make_session()
    agent = SimpleNamespace(id=uuid4(), name="Researcher")
    task = SimpleNamespace(id=uuid4(), prompt="Analyze Q4 pipeline latency")
    with Session() as db:
        a1 = work.record_work(db, agent, task, "Latency Spike", "Peak latency at 03:00 UTC on tenant B.", kind="finding")
        a2 = work.record_work(db, agent, task, "Fix Applied", "Partitioned staging table by hour.", kind="result", related_to=[a1.assertion_id])
        assert a1.assertion_id and a2.assertion_id
        assert a1.memory_tier == "work"
        assert a2.task_id == str(task.id)

        found = work.search_work(db, "Latency Spike", limit=5, agent=agent)
        assert any(r["id"] == a1.assertion_id for r in found)

        trav = work.traverse_graph(db, a2.assertion_id, depth=2)
        assert any(n["id"] == a1.assertion_id for n in trav["nodes"])
        assert any(e["relationship"] == "builds_on" for e in trav["edges"])

        assert work.done([{"name": "sql_query"}]) == ["sql_query()"] and work.done([]).startswith("nothing")

        ns = work.ensure_namespace(db, "slack_001", kind="integration", description="Slack")
        assert isinstance(ns, EvoNamespace)
        assert db.get(EvoNamespace, "slack_001") is not None


def test_evomind_only_core_memory_roundtrip(monkeypatch):
    Session, eng = _make_session()

    import agentoodle.db as app_db
    import agentoodle.evomind.storage as evo_storage

    monkeypatch.setattr(app_db, "SessionLocal", Session)
    monkeypatch.setattr(app_db, "PlatformSession", Session)
    monkeypatch.setattr(app_db, "engine", eng)
    monkeypatch.setattr(evo_storage, "default_engine", eng)

    async def noop(tool, args):
        return {"ok": True, "items": []}

    r_add = asyncio.run(core_memory.run({"action": "add", "name": "prefs", "text": "Prefers concise Markdown tables."}, noop, may_write=True))
    assert r_add["ok"] and r_add["store"] == "evomind"

    r_dup = asyncio.run(core_memory.run({"action": "add", "name": "prefs", "text": "Prefers concise Markdown tables."}, noop, may_write=True))
    assert r_dup["ok"] and "already" in r_dup.get("note", "").lower()

    r_open = asyncio.run(core_memory.run({"action": "open", "name": "prefs"}, noop))
    assert r_open["ok"] and r_open["store"] == "evomind" and "concise Markdown tables" in r_open["text"]

    standing = core_memory.at_hand()
    assert "prefs.md" in standing and "concise Markdown tables" in standing

    r_search = asyncio.run(core_memory.run({"action": "search", "query": "Markdown tables"}, noop))
    assert any("concise Markdown tables" in x["text"] and x["file"] == "prefs.md" for x in r_search["files"])

    r_write = asyncio.run(core_memory.run({"action": "write", "name": "prefs", "text": "Prefers CSV downloads and concise tables."}, noop, may_write=True))
    assert r_write["ok"] and r_write["version"] == 2

    r_forget = asyncio.run(core_memory.run({"action": "forget", "name": "prefs"}, noop, may_write=True))
    assert r_forget["ok"] and r_forget["revoked"] == 1
    r_after = asyncio.run(core_memory.run({"action": "open", "name": "prefs"}, noop))
    assert not r_after["ok"]
    assert "prefs.md" not in r_after.get("there_are", [])

    with Session() as db:
        all_rows = db.scalars(select(EvoAssertion)).all()
        assert len(all_rows) == 2
        assert {r.status for r in all_rows} == {"superseded", "revoked"}
        ev_types = [e.event_type for e in db.scalars(select(EvoOutboxEvent)).all()]
        assert "world.assertion.revoked" in ev_types


def test_evomind_utils_and_cdm_record_episode(monkeypatch):
    Session, eng = _make_session()
    import agentoodle.db as app_db
    import agentoodle.evomind.storage as evo_storage

    monkeypatch.setattr(app_db, "SessionLocal", Session)
    monkeypatch.setattr(app_db, "PlatformSession", Session)
    monkeypatch.setattr(app_db, "engine", eng)
    monkeypatch.setattr(evo_storage, "default_engine", eng)

    assert utils.normalize_os("Darwin") == "macos"
    assert utils.normalize_os("Windows") == "windows"
    assert utils.normalize_os("Ubuntu") == "linux"
    assert "[REDACTED]" in utils.scrub_secrets("Authorization: Bearer sk_live_1234567890abcdef")

    res = cdm.record_episode(
        scope="app:editor",
        summary="Used hotkey ctrl+s",
        succeeded=True,
        os_family="windows",
        goal="Save document",
        postcondition="dialog_closed",
    )
    assert res["ok"] and res["store"] == "evomind"
    res2 = cdm.record_episode(
        scope="app:editor",
        summary="Used hotkey ctrl+s",
        succeeded=True,
        os_family="windows",
        goal="Save document",
        postcondition="dialog_closed",
    )
    assert res2["patch_id"] == res["patch_id"]


def test_open_excludes_revoked_entity_names(monkeypatch):
    Session, eng = _make_session()
    import agentoodle.db as app_db
    import agentoodle.evomind.storage as evo_storage

    monkeypatch.setattr(app_db, "SessionLocal", Session)
    monkeypatch.setattr(app_db, "PlatformSession", Session)
    monkeypatch.setattr(app_db, "engine", eng)
    monkeypatch.setattr(evo_storage, "default_engine", eng)

    with Session() as db:
        wem.assert_fact(db, entity_name="live_doc.md", predicate="document", value="Active", entity_type="document", scope="owner_private")
        rev = wem.assert_fact(db, entity_name="dead_doc.md", predicate="document", value="Gone", entity_type="document", scope="owner_private")
        row = db.get(EvoAssertion, rev["assertion_id"])
        row.status = "revoked"
        row.valid_to = datetime.now(timezone.utc)
        db.commit()

    async def noop(tool, args):
        return {"ok": True}

    res = asyncio.run(core_memory.run({"action": "open", "name": "missing"}, noop))
    assert not res["ok"]
    assert "live_doc.md" in res["there_are"]
    assert "dead_doc.md" not in res["there_are"]
