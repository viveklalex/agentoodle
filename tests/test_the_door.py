"""Who asks sees what they may see: the door before the memories (door.py), the catalogue and the lifecycle. The rules in the database itself are tried on a real PostgreSQL: benchmarks/memory_wall.py."""
import asyncio
import json

import pytest
from sqlalchemy import select

from agentoodle import door
from agentoodle.db import PlatformSession, SessionLocal
from agentoodle.evomind import catalogue, work
from agentoodle.evomind.storage import EvoAssertion, EvoLifecycle
from agentoodle.models import Agent


def _agent(db, name, system=False):
    a = Agent(name=name, role="r", system_prompt="i", is_system=system)
    db.add(a)
    db.flush()
    return a


def _nameless():
    """A session as the program opens one that forgot to say who asks."""
    db = SessionLocal()
    db.info.pop("who", None)
    return db


def test_a_question_without_a_name_is_refused():
    with _nameless() as db, pytest.raises(door.NobodyAsks):
        db.scalars(select(EvoAssertion)).all()
    with PlatformSession() as db:
        assert db.scalars(select(EvoAssertion)).all() == []


def test_an_agent_does_not_become_another_one_nor_the_platform():
    with _nameless() as db:
        one, two = _agent(db, "One"), _agent(db, "Two")
        with door.asking(db, one):
            assert db.info["who"]["asks"] == str(one.id)
            with door.asking(db, two):
                assert db.info["who"]["asks"] == str(one.id)
            with door.platform(db):
                assert db.info["who"]["asks"] == str(one.id)
            with door.asking(db, None, everything=True):
                assert db.info["who"]["asks"] == str(one.id)
        assert "who" not in db.info and "bound" not in db.info
        with door.asking(db, two):
            assert db.info["who"]["asks"] == str(two.id)


def test_the_catalogue_is_the_persons_and_the_model_sorts():
    asked = []

    async def model(role, messages, shape):
        asked.append(messages[1]["content"])
        return {"content": json.dumps({"entries": [{"n": 0, "memory": ["personal.preferences", {"key": "work.knowledge", "name": "Knowledge"}, "no.such"], "type": "semantic", "origin": "told", "told_by": "owner", "privacy": "personal"}],
                                       "new": [{"key": "work.vendors", "name": "Vendors", "holds": "who sells what"}, {"key": "elsewhere.x"}]})}

    with PlatformSession() as db:
        a = _agent(db, "Writer")
        work.record_work(db, a, None, "Report done", "all of it", kind="result")
        note = work.record_work(db, a, None, "Tea", "They drink tea.", kind="note")
        db.commit()
        assert catalogue.waiting(db) == 2
        done = asyncio.run(catalogue.sort(db, model))
        assert done == {"by_kind": 1, "read": 1, "proposed": 1, "shared": 0} and "Report done" not in asked[0]
        assert (note.domain, note.memory, note.origin, note.told_by, note.privacy) == ("personal", ["personal.preferences", "work.knowledge"], "told", "owner", "personal")
        there = {r["key"]: r for r in catalogue.counted(db)}
        assert there["work.vendors"]["status"] == "proposed" and there["work.experience"]["count"] == 1 and there["personal.preferences"]["count"] == 1
        assert there["personal.emotional"]["status"] == "off" and "personal.emotional" not in asked[0]
        # a class gets stricter by itself, looser only by the person
        assert not catalogue.set_class(db, note, "public", by_the_person=False) and catalogue.set_class(db, note, "confidential", by_the_person=False)
        assert catalogue.set_class(db, note, "internal", by_the_person=True)
        catalogue.label(note, privacy="personal")
        assert note.privacy == "personal"


def test_every_change_of_state_is_written_down():
    with PlatformSession() as db:
        a = _agent(db, "Writer")
        note = work.record_work(db, a, None, "Tea", "They drink tea.", kind="note")
        note.status, note.why, note.by = "disputed", "somebody said coffee", "owner"
        db.commit()
        said = [(e.before, e.after, e.why) for e in db.scalars(select(EvoLifecycle).where(EvoLifecycle.assertion_id == note.assertion_id).order_by(EvoLifecycle.at))]
        assert said == [("", "validated", ""), ("validated", "disputed", "somebody said coffee")]


def test_long_memories_are_sorted_in_short_lots_and_none_is_cut():
    asked = []

    async def model(role, messages, shape):
        asked.append(messages[1]["content"])
        n = messages[1]["content"].count("ENTRY ")
        return {"content": json.dumps({"entries": [{"n": i, "memory": ["work.knowledge"]} for i in range(n)], "new": []})}

    with PlatformSession() as db:
        a = _agent(db, "Writer")
        for i in range(3):
            work.record_work(db, a, None, f"Long {i}", f"{i}" * (catalogue.TOGETHER + 10 if i == 2 else 9000), kind="note")
        db.commit()
        assert asyncio.run(catalogue.sort(db, model))["read"] == 1 and "2" * (catalogue.TOGETHER + 10) in asked[0]          # the long one alone, and whole
        assert asyncio.run(catalogue.sort(db, model))["read"] == 2 and catalogue.waiting(db) == 0
