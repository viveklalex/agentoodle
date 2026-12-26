"""A page that is asked for again gets the finished answer as long as nothing was written (2026-12-27)."""
import json
import threading
import time

import pytest

from agentoodle.db import SessionLocal
from agentoodle.services import held


@pytest.fixture
def page(monkeypatch):
    monkeypatch.setattr(held, "_kept", {})
    state, built = {"mark": 1}, []
    monkeypatch.setattr(held, "mark", lambda db: state["mark"])

    def build():
        built.append(1)
        return {"n": len(built), "at": "old", "health": {"queue": "idle", "load": 0}}

    def ask(also=None, key="page"):
        return json.loads(held.answer(None, key, build, lambda whole: {"at": "now", "health": {**whole["health"], "load": 7}}, also).body)
    return state, built, ask


def test_nothing_written_nothing_built_and_what_moves_is_of_this_moment(page):
    state, built, ask = page
    want = {"at": "now", "health": {"queue": "idle", "load": 7}, "n": 1}
    assert ask() == want and ask() == want and len(built) == 1
    state["mark"] = 2                                          # something was written
    assert ask()["n"] == 2 and ask()["n"] == 2
    assert ask(also="another model")["n"] == 3                 # something outside of the database changed
    assert ask(also="another model", key="other")["n"] == 4


def test_it_is_built_anew_after_a_while_and_always_where_the_database_cannot_say(page, monkeypatch):
    state, built, ask = page
    ask()
    later = time.monotonic() + held.AGE + 1
    monkeypatch.setattr(held.time, "monotonic", lambda: later)
    assert ask()["n"] == 2
    state["mark"] = None
    assert ask()["n"] == 3 and ask()["n"] == 4
    with SessionLocal() as db:
        if db.get_bind().dialect.name != "postgresql":
            monkeypatch.undo()
            assert held.mark(db) is None


def test_who_asks_at_the_same_time_waits_for_one_answer(page):
    state, built, ask = page
    slow, got = ask, []
    threads = [threading.Thread(target=lambda: got.append(slow()["n"])) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert got == [1] * 5 and len(built) == 1


def test_every_table_the_pages_read_is_asked_about():
    asked = str(held._MARK)
    for table in ("tasks", "agents", "agent_instances", "approval_requests", "agent_schedules", "memory_nodes", "model_use", "cog_investigations", "execution_events"):
        assert f"FROM {table}" in asked
