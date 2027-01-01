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
    monkeypatch.setattr(ollama, "max", lambda *a: 0.2 if a[0] == ollama.FIRST else max(*a), raising=False)          # quiet for 0.2 s is long here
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


def _streams(pieces, body=None):
    """What `request` makes of an answer that comes in these pieces, and how many of them it took."""
    import json

    taken = []

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):
            for piece in pieces:
                taken.append(piece)
                yield f"data: {json.dumps({'choices': [{'delta': piece}]})}\n\n".encode()
            yield b"data: [DONE]\n\n"

    async def go():
        transport = httpx.MockTransport(lambda r: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Endless()))
        target = SimpleNamespace(provider="far", model="big", ctx=32768, extra=None, url=lambda p: f"http://far/{p}", headers=lambda: {})
        async with httpx.AsyncClient(transport=transport) as client:
            return await llamacpp.request(client, "", {"model": "big", "messages": [{"role": "user", "content": "q"}], **(body or {})}, target=target)
    return asyncio.run(go())["message"], len(taken)


def test_an_answer_that_is_one_object_is_whole_when_the_object_closes():
    says_it = [{"reasoning_content": 'maybe {"a": 0} or'}, {"content": '{"a": "}\\"{", "b"'}, {"content": ': [{"c": 1}]}{"a": "inven'}, {"content": 'ted"}'}]
    said, taken = _streams(says_it, {"format": "json"})
    assert said["content"] == '{"a": "}\\"{", "b": [{"c": 1}]}' and taken == 3 and "maybe" in said["thinking"]
    assert _streams(says_it)[1] == 4 and "invented" in _streams(says_it)[0]["content"]                      # no object asked for: all of it is the answer
    long = [{"content": '{"a": "'}, *[{"content": "x" * 1000}] * 500, {"content": '"}'}]
    assert len(_streams(long, {"format": "json"})[0]["content"]) == 500_009                                 # of any length


def test_only_the_object_itself_ends_the_answer():
    def ends(text):
        follow = llamacpp.OneObject()
        return next((follow.text for c in text if follow.add(c)), None)
    assert ends('As in [1] and {this}: {"a": 1} and more') == 'As in [1] and {this}: {"a": 1}'
    assert ends('<think>say {"a": 0}</think>{"a": 1}{"a": 2}') == '<think>say {"a": 0}</think>{"a": 1}'
    assert ends('{"a": 1') is None and ends('[1, 2]') is None


def test_as_long_as_all_are_silent_one_more_is_asked(lines):
    go, asked = lines(dead, dead, dead, says("at last"))
    assert asyncio.run(asyncio.wait_for(go(), 5))["message"]["content"] == "at last" and len(asked) == 4


def test_who_listens_for_an_answer_does_not_wait_long_for_a_dead_line(lines, monkeypatch):
    from agentoodle.llm.priority import IN_TALK

    monkeypatch.setattr(ollama, "FIRST", 60.0)
    monkeypatch.setattr(ollama, "TALK", 0.2)
    go, asked = lines(dead, says("here"))

    async def heard():
        IN_TALK.set(True)
        return await go()
    assert asyncio.run(asyncio.wait_for(heard(), 3))["message"]["content"] == "here" and len(asked) == 2
