"""A hosted model that went silent is asked once more on a second line; one that thinks long is never cut (2026-12-25)."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from agentoodle.llm import llamacpp, ollama

TARGET = SimpleNamespace(provider="far", model="big")


@pytest.fixture
def lines(monkeypatch):
    async def take(_):
        return None
    monkeypatch.setattr(ollama.registry, "take", take)
    monkeypatch.setattr(ollama, "max", lambda *a: 0.2 if a[0] == 15.0 else max(*a), raising=False)          # quiet for 0.2 s is long here
    ollama._PAUSES.clear()

    def run(*behave):
        asked = []

        async def request(client, base, payload, on_text=None, target=None):
            n = len(asked)
            asked.append(client)
            return await behave[n](llamacpp.SIGN.get())
        monkeypatch.setattr(llamacpp, "request", request)

        async def go():
            return await ollama._on_two_lines("first", "", {}, None, TARGET, httpx.Timeout(5))
        return go, asked
    return run


async def dead(sign):
    await asyncio.sleep(30)


def says(what, after=0.0, signs=0):
    async def answer(sign):
        for _ in range(signs):
            await asyncio.sleep(0.1)
            sign()
        await asyncio.sleep(after)
        return {"message": {"content": what}}
    return answer


def fails(after=0.0):
    async def answer(sign):
        await asyncio.sleep(after)
        raise httpx.ReadTimeout("dead")
    return answer


def test_a_dead_line_costs_seconds_not_minutes(lines):
    go, asked = lines(dead, says("here"))
    assert asyncio.run(asyncio.wait_for(go(), 5))["message"]["content"] == "here" and len(asked) == 2


def test_a_long_thought_that_moves_is_left_alone(lines):
    go, asked = lines(says("thought through", signs=8))
    assert asyncio.run(go())["message"]["content"] == "thought through" and len(asked) == 1


def test_the_first_line_may_still_win(lines):
    go, asked = lines(says("slow but there", after=0.4), dead)
    assert asyncio.run(asyncio.wait_for(go(), 5))["message"]["content"] == "slow but there" and len(asked) == 2


def test_a_failure_on_one_line_waits_for_the_other_and_two_are_a_failure(lines):
    go, _ = lines(fails(0.3), says("second", after=0.3))
    assert asyncio.run(go())["message"]["content"] == "second"
    go, asked = lines(fails())
    with pytest.raises(httpx.ReadTimeout):
        asyncio.run(go())
    assert len(asked) == 1
