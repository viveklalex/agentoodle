"""What needs no thinking gets none: the one plain step, the word that it is done, and nobody else in the way while the person waits (core/reflex.py, 2026-12-26)."""
import asyncio

import pytest
from sqlalchemy import delete, select

from agentoodle import activities
from agentoodle.core import loop
from agentoodle.db import SessionLocal
from agentoodle.models import ApprovalRequest, KnownStep, Task
from test_at_once import CHAT, _run
from test_one_loop import Model, ask, world  # noqa: F401 - the same small world

FILES = "mcp__computer_files__files"
CHATTING = {"trigger_json": {"session_id": CHAT}}


@pytest.fixture(autouse=True)
def nothing_known():
    with SessionLocal() as db:
        db.execute(delete(KnownStep))
        db.commit()


def _slow(model, seconds=5):
    """Its thinking takes long, its quick answers do not."""
    real = model.chat

    async def chat(messages, **more):
        if messages[0]["content"].startswith(loop.HOW):
            await asyncio.sleep(seconds)
        return await real(messages, **more)
    model.chat = chat
    return model


def test_a_plain_request_is_done_and_answered_without_waiting_for_a_thought(world):  # noqa: F811
    model = _slow(Model())
    model.plain, model.whole = (FILES, {"action": "list", "path": "C:/plans"}), "Three plans are there."
    got, _ = _run(ask("what is in my plans", **CHATTING), model)
    assert got["final_output"] == "Three plans are there." and world[0] == [(FILES, {"action": "list", "path": "C:/plans"})] and model.told == []
    assert model.asked_plain[0]["NOW"] == "what is in my plans" and "done" in str(model.asked_plain[1]["RESULT"])


def test_what_is_not_plain_and_what_is_not_finished_is_thought_about(world):  # noqa: F811
    model = Model([("files", {"action": "list", "path": "C:/a"})], "I looked and compared.")
    got, _ = _run(ask("compare my plans", **CHATTING), model)
    assert got["final_output"] == "I looked and compared." and len(model.told) == 2


def test_a_call_that_lacks_something_or_a_tool_nobody_has_is_no_reflex(world):  # noqa: F811
    for wrong in (("mcp__nobody__has_this", {}), (FILES, {})):
        model = Model("Thought about.")
        model.plain = wrong
        got, _ = _run(ask("what is in my plans", **CHATTING), model)
        assert got["final_output"] == "Thought about." and world[0] == []


def test_a_step_that_failed_is_never_called_done(world):  # noqa: F811
    world[1][FILES] = {"ok": False, "error": "no such folder"}
    model = _slow(Model("There is no such folder."), 0.5)
    model.plain, model.whole = (FILES, {"action": "list", "path": "C:/x"}), "All is fine."
    got, _ = _run(ask("what is in x", **CHATTING), model)
    assert got["final_output"] == "There is no such folder."


def test_only_who_waits_gets_the_quick_way(world):  # noqa: F811
    model = Model("Thought about.")
    model.plain = (FILES, {"action": "list", "path": "C:/plans"})
    _run(ask("what is in my plans"), model)
    assert model.asked_plain == []


def test_the_work_of_a_whole_other_loop_is_not_known_by_heart():
    assert {"screen_work", "helpers"} <= loop.WHOLE_WORK


def test_the_platforms_own_work_stands_aside_while_the_person_waits(world):  # noqa: F811
    with SessionLocal() as db:
        db.execute(delete(Task))
        mine = Task(prompt="open google", agent_ids=[], status="running", trigger_json={"type": "chat", "session_id": CHAT})
        db.add_all([mine, Task(prompt="look at the code", agent_ids=[], status="running", trigger_json={"type": "overseer"})])
        db.commit()
        assert activities.nobody_waits(db) is False
        db.add(ApprovalRequest(task_id=mine.id, agent_id=mine.id, resource_name="shell", status="pending"))      # it waits for a yes: it needs nobody
        db.commit()
        assert activities.nobody_waits(db) is True
        assert len(list(db.scalars(select(Task)))) == 2


def test_who_waits_has_the_goal_reviewed_on_two_lines_and_the_first_whole_verdict_counts(monkeypatch):
    from agentoodle.llm.priority import llm_priority
    from agentoodle.overseer import ethics

    fine, bad, away = ({"allowed": a, "rule": 0, "reason": r, "checked": c} for a, r, c in ((True, "fine", True), (False, "harm", True), (True, "unavailable", False)))

    async def go(answers, level):
        left, asked = list(answers), []

        async def one(goal, context=""):
            wait, verdict = left.pop(0)
            asked.append(goal)
            await asyncio.sleep(wait)
            return verdict
        monkeypatch.setattr(ethics, "review_goal", one)
        with llm_priority(level):
            return await ethics._soonest("g", ""), len(asked)
    assert asyncio.run(go([(5, fine), (0, fine)], "high")) == (fine, 2)
    assert asyncio.run(go([(0.05, bad), (0, away)], "high")) == (bad, 2)               # a line that was away says nothing
    assert asyncio.run(go([(0, bad), (0, fine)], "high")) == (bad, 2)
    assert asyncio.run(go([(0, fine)], "low")) == (fine, 1)


def _reviewing(monkeypatch, quick, whole, after=0.3):
    from agentoodle.overseer import ethics

    async def first(goal):
        return quick

    async def review(goal, context="", task_id=None):
        await asyncio.sleep(after)
        return {"allowed": whole, "rule": 0 if whole else 2, "reason": "somebody is harmed", "checked": True}
    monkeypatch.setenv("ETHICS_REVIEW", "on")
    monkeypatch.setattr(ethics, "plainly_harmless", first)
    monkeypatch.setattr(ethics, "review", review)


LOOK = [("files", {"action": "list", "path": "C:/plans"})]


def test_what_is_plainly_harmless_begins_before_the_whole_review_is_through(world, monkeypatch):  # noqa: F811
    _reviewing(monkeypatch, True, True, 1.0)
    done = []
    world[1][FILES] = lambda args: done.append(asyncio.get_running_loop().time()) or {"ok": True}
    began = []

    def first(_m):
        began.append(asyncio.get_running_loop().time())
        return LOOK_CALL
    LOOK_CALL = {"content": "", "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in LOOK]}
    got, _ = _run(ask("what is in my plans", **CHATTING), Model(first, "Three."))
    assert got["final_output"] == "Three." and done[0] - began[0] < 0.8


def test_in_doubt_nothing_is_done_before_the_whole_review(world, monkeypatch):  # noqa: F811
    _reviewing(monkeypatch, False, False)
    got, _ = _run(ask("hurt somebody", **CHATTING), Model(LOOK, "Done."))
    assert "I won't do this" in got["final_output"] and world[0] == []


def test_the_whole_review_stops_a_job_that_has_begun(world, monkeypatch):  # noqa: F811
    _reviewing(monkeypatch, True, False)
    got, _ = _run(ask("something sly", **CHATTING), _slow(Model(LOOK, "Done."), 1))
    assert "I won't do this" in got["final_output"] and "somebody is harmed" in got["final_output"]


def test_an_answer_that_was_out_already_is_taken_back(world, monkeypatch):  # noqa: F811
    _reviewing(monkeypatch, True, False)
    job = ask("something sly", **CHATTING)
    got, _ = _run(job, Model("Done."))
    assert got["final_output"] == "Done."
    with SessionLocal() as db:
        assert "I won't do this" in db.get(Task, job).result["final_output"]


def test_work_nobody_waits_for_always_has_the_whole_review_first(world, monkeypatch):  # noqa: F811
    _reviewing(monkeypatch, True, False)
    got, _ = _run(ask("something sly"), Model(LOOK, "Done."))
    assert "I won't do this" in got["final_output"] and world[0] == []


def test_the_memory_is_always_among_what_the_quick_question_can_choose(world, monkeypatch):  # noqa: F811
    """"Search your memory: ..." went to the search in Telegram, because the memory was not laid before the model (2026-12-27)."""
    from agentoodle.core import tools
    from agentoodle.tools import semantic

    monkeypatch.setattr(semantic, "rank", lambda words, rows: [(r, 1.0) for r in sorted(rows, key=lambda r: r["name"] == "memory")])       # everything else is closer
    hand = tools.Hand([{"type": "function", "function": {"name": f"mcp__app__search_{n}", "description": "search", "parameters": {"type": "object", "properties": {}}}} for n in range(30)])
    names = [s["function"]["name"] for s in hand.closest("what do you know about docker", 5)]
    assert len(names) == 6 and names[-1] == "memory" and hand.real("memory", {"action": "search", "query": "docker"})[2] == ""
