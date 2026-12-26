"""A first step that went well is known by heart: said again, it is done before the model is asked; in other words, after half a second (core/known.py, 2026-12-26)."""
import asyncio

import pytest
from sqlalchemy import delete, select

from agentoodle.core import known, loop
from agentoodle.db import SessionLocal
from agentoodle.hitl import supervisor
from agentoodle.models import KnownStep
from agentoodle.overseer import ethics
from agentoodle.tools import semantic
from test_at_once import CHAT, _run
from test_one_loop import Model, ask, world  # noqa: F401 - the same small world

LOOK = [("files", {"action": "list", "path": "C:/plans"})]
CHATTING = {"trigger_json": {"session_id": CHAT}}


@pytest.fixture(autouse=True)
def nothing_known():
    with SessionLocal() as db:
        db.execute(delete(KnownStep))
        db.commit()


def _known():
    with SessionLocal() as db:
        return [(k.words, k.used) for k in db.scalars(select(KnownStep))]


def _learned(world, words="what is in my plans"):  # noqa: F811
    model = Model(LOOK, "Three plans.")
    model.always = True
    _run(ask(words, **CHATTING), model)
    assert _known() == [(words, 0)]
    world[0].clear()


def test_the_same_words_do_the_step_before_the_model_is_asked(world):  # noqa: F811
    _learned(world)
    model = Model(lambda m: "Three plans." if m[-1]["role"] == "tool" else "NOT YET DONE")
    got, _ = _run(ask("What is in  my Plans", **CHATTING), model)
    assert got["final_output"] == "Three plans." and len(world[0]) == 1 and len(model.told) == 1 and _known() == [("what is in my plans", 1)]


def test_the_step_that_got_there_is_kept_and_a_useless_one_that_was_known_gives_way(world):  # noqa: F811
    _learned(world)
    model = Model([("files", {"action": "read", "path": "C:/plans/all.txt"})], "Three plans.")
    model.always, model.always_step = True, 2
    _run(ask("what is in my plans", **CHATTING), model)
    with SessionLocal() as db:
        assert [k.calls[0]["function"]["arguments"] for k in db.scalars(select(KnownStep))] == [{"action": "read", "path": "C:/plans/all.txt"}]
    model = Model([("files", {"action": "read", "path": "C:/plans/b.txt"})], "Three plans.")                    # nor did that one: it is thought about again from now on
    _run(ask("what is in my plans", **CHATTING), model)
    assert _known() == []


def test_other_words_are_the_model_s_to_decide_and_are_known_from_then_on(world):  # noqa: F811
    _learned(world)

    async def slow():
        await asyncio.sleep(5)
        return {"content": "too late"}
    model = Model("never said", "Three plans.")
    model.same, model.always, real = 1, True, model.chat

    async def chat(messages, **more):
        return await slow() if messages[0]["content"].startswith(loop.HOW) and messages[-1]["role"] == "user" else await real(messages, **more)
    model.chat, model.script = chat, ["Three plans."]
    got, _ = _run(ask("whats in my plans?", **CHATTING), model)
    assert got["final_output"] == "Three plans." and len(world[0]) == 1
    assert sorted(_known()) == [("what is in my plans", 1), ("whats in my plans?", 0)]


def test_what_is_only_alike_is_thought_about(world):  # noqa: F811
    _learned(world)
    model = Model([("files", {"action": "read", "path": "C:/a"})], "Read.")
    got, _ = _run(ask("delete my plans", **CHATTING), model)
    assert got["final_output"] == "Read." and [a.get("path") for _, a in world[0]] == ["C:/a"] and "delete my plans" in model.asked_known[0]


def test_only_what_is_right_every_time_is_kept_and_nothing_of_a_job_that_is_not_to_be_remembered(world):  # noqa: F811
    _run(ask("remind me tomorrow", **CHATTING), Model(LOOK, "Done."))
    model = Model(LOOK, "Done.")
    model.always = True
    _run(ask("between us", retain_memory=False, **CHATTING), model)
    assert _known() == []


def test_a_step_that_fails_is_forgotten_and_the_agent_finds_another_way(world):  # noqa: F811
    _learned(world)
    world[1]["mcp__computer_files__list_folder"] = world[1]["mcp__computer_files__read_file"] = {"ok": False, "error": "gone"}
    for name in list(world[1]):
        world[1][name] = {"ok": False, "error": "gone"}
    from agentoodle.tools.gateway import tool_gateway

    async def fails(*_a, **_k):
        return {"ok": False, "error": "gone"}
    tool_gateway.execute, before = fails, tool_gateway.execute
    try:
        got, _ = _run(ask("what is in my plans", **CHATTING), Model("The folder is gone."))
    finally:
        tool_gateway.execute = before
    assert got["final_output"] == "The folder is gone." and _known() == []


def test_the_goal_is_looked_at_before_a_known_step_too(world, monkeypatch):  # noqa: F811
    _learned(world)

    async def refused(goal, context="", task_id=None):
        return {"allowed": False, "rule": 1, "reason": "no", "checked": True}
    monkeypatch.setenv("ETHICS_REVIEW", "on")
    monkeypatch.setattr(ethics, "review", refused)
    got, _ = _run(ask("what is in my plans", **CHATTING), Model())
    assert "I won't do this" in got["final_output"] and not world[0]


def test_the_closest_come_first_and_the_same_step_only_once(monkeypatch):
    with SessionLocal() as db:
        db.add_all([KnownStep(key=str(n), words=w, calls=[{"function": {"name": c, "arguments": {}}}]) for n, (w, c) in enumerate([("a", "x"), ("b", "x"), ("c", "y")])])
        db.commit()
    monkeypatch.setattr(semantic, "rank", lambda words, rows, keep=False: [(r, 0.5) for r in sorted(rows, key=lambda r: r["description"], reverse=True)])
    assert [r["description"] for r in known._near("c")] == ["c", "b"]


# ------------------------------------------------------------------ what was looked at and found right is not looked at again
def test_the_very_same_step_for_the_very_same_request_is_looked_at_once(monkeypatch):
    import json

    from agentoodle.llm import ollama

    asked = []

    class Judge:
        fine = True

        async def chat(self, messages, **_):
            asked.append(messages[1]["content"])
            return {"content": json.dumps({**{k: False for k in supervisor._QUESTIONS}, "requested": self.fine, "sends": not self.fine, "only_calculates": False, "only_looks": False, "does": "d", "reason": "r"})}
    monkeypatch.setattr(ollama, "OllamaClient", Judge)

    def look(goal="open it at once", args=None):
        return asyncio.run(supervisor.review(goal, "t", args or {"a": 1}))
    assert look()[0] and look()[0] and len(asked) == 1
    assert look("open it at once, please")[0] and look(args={"a": 2})[0] and len(asked) == 3
    Judge.fine = False
    assert not look("send it all")[0] and not look("send it all")[0] and len(asked) == 5


def test_the_closest_one_is_taken_only_when_it_is_the_same(monkeypatch):
    """"Open Calculator" had opened Notepad (2026-12-26)."""
    import asyncio
    import json

    from agentoodle.core import known

    monkeypatch.setattr(known, "_near", lambda words: [{"id": "1", "description": "Open Notepad", "calls": [{"function": {"name": "open_app", "arguments": {"name": "Notepad"}}}]}])

    class Says:
        def __init__(self, same):
            self.same = same

        async def chat(self, **_):
            return {"content": json.dumps({"closest": 1, "its_step": "opens Notepad", "wanted_now": "opens Calculator", "same": self.same})}
    assert asyncio.run(known.meant(Says(False), "m", "Open Calculator")) is None
    assert asyncio.run(known.meant(Says(True), "m", "open notpad"))["id"] == "1"
