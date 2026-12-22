"""The nightly tidying of memory: it really runs, it merges only what is the same, and private text stays on this computer."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from agentoodle.cognition import consolidation as con, kernel as k, memory as mem
from agentoodle.cognition.models import Cursor, Episode
from agentoodle.db import SessionLocal


@pytest.mark.parametrize("hours_ago,active,runs", [(1, False, False), (7, False, True), (7, True, False), (13, True, True), (10**6, True, True)])
def test_it_runs_when_nobody_is_there_or_when_it_is_long_overdue(monkeypatch, hours_ago, active, runs):
    monkeypatch.setattr(k.proactive, "owner_active", lambda db, minutes=30: active)
    assert k.Kernel()._time_to_tidy(None, Cursor(name="x", data={"consolidate": time.time() - hours_ago * 3600})) is runs


def test_old_conversations_are_not_sent_to_a_provider(monkeypatch):
    sent = []

    async def chat(messages, schema):
        sent.append(messages[-1]["content"])
        return {"content": json.dumps({"facts": []})}

    with SessionLocal() as db:
        for kind in ("conversation.turn", "chat.message"):
            db.add(Episode(source="test", kind=kind, summary=f"private {kind} text", status="filed", content_hash=f"tidy-{kind}"))
        db.flush()
        monkeypatch.setattr(con, "_on_this_computer", lambda role: False)
        asyncio.run(con.extract_facts(db, chat, limit=5000))
        assert "private chat.message text" in sent[0] and "private conversation.turn text" not in sent[0]
        monkeypatch.setattr(con, "_on_this_computer", lambda role: True)
        asyncio.run(con.extract_facts(db, chat, limit=5000))
        assert "private conversation.turn text" in sent[1]
        db.rollback()


def test_only_the_same_name_is_merged_never_a_similar_one():
    with SessionLocal() as db:
        a, b, c = (mem.entity(db, "package", n, n) for n in ("tidy-identity", "tidy.identity", "tidy-identity2"))
        for e in (a, b, c):
            e.embedding = [1.0, 0.0]
        db.flush()
        con.dedupe(db, limit=100000)
        assert b.merged_into == a.id and c.merged_into is None
        db.rollback()
