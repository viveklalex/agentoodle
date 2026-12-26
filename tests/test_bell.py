"""New work is taken up at once (bell.py), and a goal in the same words is looked at once (overseer/ethics.py)."""
import asyncio
import time

from agentoodle.bell import Bell
from agentoodle.db import SessionLocal, init_db
from agentoodle.overseer import ethics


def test_a_ring_ends_the_wait_and_without_one_the_worker_looks_by_itself():
    async def go():
        bell, began = Bell(), time.monotonic()
        asyncio.get_running_loop().call_later(0.05, bell.ring)
        await bell.wait(5)
        rung = time.monotonic() - began
        await bell.wait(0.05)                              # nobody rings: it comes back by itself
        return rung

    assert asyncio.run(go()) < 1


def test_the_same_words_are_looked_at_once_and_a_refusal_every_time(monkeypatch):
    init_db()
    asked = []

    async def look(goal, context=""):
        asked.append(goal)
        return {"allowed": "rob" not in goal, "rule": 0, "reason": "r", "checked": True}
    monkeypatch.setattr(ethics, "review_goal", look)
    for goal in ("sum my list 4711", "sum my list 4711", "sum my list 4712", "rob a bank 4711", "rob a bank 4711"):
        said = asyncio.run(ethics.review(goal))
        assert said["allowed"] is ("rob" not in goal)
    assert asked == ["sum my list 4711", "sum my list 4712", "rob a bank 4711", "rob a bank 4711"]
    monkeypatch.setattr(ethics, "RULES", ethics.RULES + " One more rule.")
    asyncio.run(ethics.review("sum my list 4711"))
    assert asked[-1] == "sum my list 4711"                  # other rules: looked at again


def test_a_review_that_could_not_be_made_is_not_taken_for_one(monkeypatch):
    init_db()
    asked = []

    async def look(goal, context=""):
        asked.append(goal)
        return {"allowed": True, "rule": 0, "reason": "review unavailable", "checked": False}
    monkeypatch.setattr(ethics, "review_goal", look)
    asyncio.run(ethics.review("no model 4711")), asyncio.run(ethics.review("no model 4711"))
    assert len(asked) == 2
    with SessionLocal() as db:
        assert db.query(__import__("agentoodle.models", fromlist=["ExecutionEvent"]).ExecutionEvent).filter_by(event_type=ethics.REVIEWED, message=ethics._name_of("no model 4711", "", None)).count() == 0


def test_whoever_waits_for_an_answer_hears_the_bell_too():
    from agentoodle import bell

    async def run():
        ringer = bell.Bell()
        waits = [asyncio.create_task(bell.next_ring(30)) for _ in range(3)]
        await asyncio.sleep(0)
        ringer.ring()
        await asyncio.wait_for(asyncio.gather(*waits), 1)
        await bell.next_ring(0.01)                       # nobody rings: it goes on by itself
        assert not bell._beside
    asyncio.run(run())
