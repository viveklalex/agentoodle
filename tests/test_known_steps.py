"""A first step that went well is known by heart: said again, it is done before the model is asked; in other words, after half a second (core/known.py, 2026-12-26)."""
import asyncio
import json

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


# ------------------------------------------------------------------ the same words, the same step, the same result: the same answer, without the model (2026-12-27)
FILES = "mcp__computer_files__files"


def _answers():
    with SessionLocal() as db:
        return [a["said"] for k in db.scalars(select(KnownStep)) for a in k.answers or []]


def _told(world, back, again=("after_ms",), says="Three plans.", reader=None):  # noqa: F811
    """Once asked, answered and read over."""
    world[1][FILES] = back
    model = Model(LOOK, says, "STANDS")
    model.always, model.again = True, list(again) if again is not None else None
    if reader:
        model.reader = reader
    _run(ask("what is in my plans", **CHATTING), model)
    world[0].clear()
    return model


def test_the_same_that_comes_back_is_answered_without_the_model(world):  # noqa: F811
    _told(world, {"ok": True, "plans": ["a", "b", "c"], "after_ms": 812})
    assert _answers() == ["Three plans."]
    world[1][FILES] = {"ok": True, "plans": ["a", "b", "c"], "after_ms": 97}
    model = Model()
    got, _ = _run(ask("What is in my plans", **CHATTING), model)
    assert got["final_output"] == "Three plans." and len(world[0]) == 1
    assert not (model.told or model.read or model.asked_plain or model.asked_known or model.asked_again)


def test_anything_else_that_comes_back_is_thought_about(world):  # noqa: F811
    _told(world, {"ok": True, "plans": ["a", "b", "c"], "after_ms": 812})
    world[1][FILES] = {"ok": True, "plans": ["a", "b", "d"], "after_ms": 812}
    model = Model("Another three.")
    got, _ = _run(ask("what is in my plans", **CHATTING), model)
    assert got["final_output"] == "Another three." and len(model.told) == 1 and len(model.read) == 1


@pytest.mark.parametrize("why", [{"again": None}, {"reader": "Wrong.\nFAULTS: it is two"}, {"reader": "nothing one can use"}, {"says": "It took 812 ms."}])
def test_an_answer_somebody_doubted_or_that_says_what_changes_is_not_kept(world, why):  # noqa: F811
    _told(world, {"ok": True, "plans": ["a"], "after_ms": 812}, **why)
    assert _answers() == []


def test_a_step_that_failed_is_never_answered_from_before(world):  # noqa: F811
    _told(world, {"ok": True, "plans": ["a"]}, again=())
    world[1][FILES] = {"ok": False, "error": "gone"}
    got, _ = _run(ask("what is in my plans", **CHATTING), Model("The folder is gone."))
    assert got["final_output"] == "The folder is gone."


def test_what_took_more_than_one_step_is_not_answered_from_before(world):  # noqa: F811
    model = Model(LOOK, [("files", {"action": "read", "path": "C:/plans/all.txt"})], "Three plans.")
    model.always, model.again = True, []
    _run(ask("what is in my plans", **CHATTING), model)
    assert _known() and _answers() == [] and model.asked_again == []


def test_a_text_that_holds_json_is_compared_by_what_it_says():
    a, b = ([{"ok": True, "content": [f'{{"note": "open", "window": {{"window_id": {n}}}, "after_ms": {n}}}']}] for n in (1, 2))
    assert known._mark(a, ["window_id", "after_ms"]) == known._mark(b, ["window_id", "after_ms"]) and known._mark(a, ["after_ms"]) != known._mark(b, ["after_ms"])


def _rate(right):
    from agentoodle import receipt
    from agentoodle.models import Task

    with SessionLocal() as db:
        receipt.rate(db, db.scalars(select(Task).order_by(Task.created_at.desc())).first(), right)


def test_what_the_person_calls_not_right_is_forgotten_until_they_say_right(world):  # noqa: F811
    from agentoodle.models import ExecutionEvent

    with SessionLocal() as db:
        db.execute(delete(ExecutionEvent).where(ExecutionEvent.event_type == "answer.rated"))
        db.commit()
    back = {"ok": True, "plans": ["a"]}
    _told(world, back)
    with SessionLocal() as db:                                   # the same step under other words goes too
        db.add(KnownStep(key="other", words="my plans?", calls=db.scalars(select(KnownStep)).first().calls))
        db.commit()
    _rate(False)
    assert _known() == []
    _told(world, back, says="One plan.")                         # thought about, and not kept
    assert _known() == []
    _rate(True)
    _told(world, back, says="One plan.")
    assert _answers() == ["One plan."]
    with SessionLocal() as db:
        db.execute(delete(ExecutionEvent).where(ExecutionEvent.event_type == "answer.rated"))
        db.commit()


SAID = 'The app is open (window ID 2298464, title "App"). It is not in front.'


@pytest.mark.parametrize("kept, right", [
    ("The app is open. It is not in front.", True),                 # the number of the window goes, and what stood with it
    ("The app is open. It is in front.", False),                    # a lost "not" would turn it round
    ("The app is open and ready. It is not in front.", False),      # nothing is put in
    ("The app is open.", False), ("", False), (SAID, False)])
def test_what_only_numbers_this_run_is_left_out_of_a_kept_answer_and_nothing_else(monkeypatch, kept, right):
    """Opening an app was answered by the model each time, because the answer had named the number of the window (2026-12-27)."""
    step, held = [{"function": {"name": "open_app", "arguments": {"name": "App"}}}], []
    monkeypatch.setattr(known, "by_heart", lambda words: {"id": "1", "calls": step, "answers": []})
    monkeypatch.setattr(known, "_hold", lambda step_id, one: held.append(one))

    class Says:
        async def chat(self, **_):
            return {"content": json.dumps({"reason": "", "only_this_time": ["window_id"], "to_say": kept, "again": True})}
    done = asyncio.run(known.keep_answer(Says(), "m", "open app", step, [{"ok": True, "window": {"window_id": 2298464, "title": "App"}}], SAID))
    assert done is right and [h["said"] for h in held] == ([kept] if right else [])


def test_an_answer_is_not_kept_when_the_model_only_said_yes_to_another_one(monkeypatch):
    """"It came today" was held although the model had said yes to "it came": the day after, it would have been wrong (2026-12-27)."""
    step, held = [{"function": {"name": "mail", "arguments": {}}}], []
    monkeypatch.setattr(known, "by_heart", lambda words: {"id": "1", "calls": step, "answers": []})
    monkeypatch.setattr(known, "_hold", lambda step_id, one: held.append(one))

    class Says:
        async def chat(self, **_):
            return {"content": json.dumps({"reason": "", "only_this_time": ["after_ms"], "to_say": "One mail, it came from Anita.", "again": True})}
    assert not asyncio.run(known.keep_answer(Says(), "m", "new mail", step, [{"ok": True, "from": "Anita", "after_ms": 40}], "One mail, it came today from Anita."))
    assert held == [] and '"today"' in known.AGAIN


def test_a_step_that_says_what_its_tool_does_not_take_any_more_is_thought_about_again(world):  # noqa: F811
    _learned(world)
    with SessionLocal() as db:
        row = db.scalar(select(KnownStep))
        call = row.calls[0]["function"]
        row.calls = [{"function": {"name": call["name"], "arguments": {**call["arguments"], "in_front": True}}}]
        db.commit()
    model = Model(LOOK, "Three plans.")
    got, _ = _run(ask("what is in my plans", **CHATTING), model)
    assert got["final_output"] == "Three plans." and len(model.told) == 2          # the model chose the step itself
    with SessionLocal() as db:
        assert all("in_front" not in json.dumps(k.calls) for k in db.scalars(select(KnownStep)))
