"""The orchestrator thinks a request through and may look things up; what it writes is help and never a demand."""
import json

import pytest

from agentoodle.planning import brief


class Model:
    def __init__(self, *said):
        self.said, self.seen = list(said), []

    @staticmethod
    def thinks(model):
        return True

    async def chat(self, messages, **k):
        self.seen.append((json.loads(json.dumps(messages)), k))
        return self.said.pop(0)


def call(name, **args):
    return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


async def yes():
    return True


async def no():
    return False


@pytest.mark.asyncio
async def test_it_thinks_and_looks_up_only_what_it_decides_to(monkeypatch):
    async def look(name, args):
        return {"ok": True, "results": [{"title": "Onam", "url": "https://x.example"}]}
    monkeypatch.setattr(brief, "_look", look)
    m = Model(call("search", query="what is Onam"), {"content": "A harvest festival (https://x.example). Assumption: a dinner."})
    got = await brief.think(m, "plan my onam", may_look=yes)
    assert got == {"text": "A harvest festival (https://x.example). Assumption: a dinner.", "looked_up": ["what is Onam"]}
    assert m.seen[0][1]["think"] is True and "https://x.example" in str(m.seen[1][0][-1])


@pytest.mark.asyncio
async def test_a_clear_request_gets_no_briefing_and_a_refused_one_no_look_at_the_web(monkeypatch):
    assert (await brief.think(Model({"content": "NOTHING."}), "2+2?"))["text"] == ""

    async def never(name, args):
        pytest.fail("the web was asked")
    monkeypatch.setattr(brief, "_look", never)
    m = Model(call("search", query="x"), {"content": "Written without."})
    assert await brief.think(m, "something refused", may_look=no) == {"text": "Written without.", "looked_up": []}
    assert m.seen[1][1]["tools"] is None
    offline = Model({"content": "ok then"})
    await brief.think(offline, "no web at all")
    assert offline.seen[0][1]["tools"] is None


@pytest.mark.asyncio
async def test_it_comes_to_an_end(monkeypatch):
    async def look(name, args):
        return {"ok": True}
    monkeypatch.setattr(brief, "_look", look)
    m = Model(*[call("search", query=str(i)) for i in range(brief.ROUNDS)], {"content": "Enough."})
    assert (await brief.think(m, "endless", may_look=yes))["text"] == "Enough." and m.seen[-1][1]["tools"] is None


def test_the_agents_get_it_as_help():
    assert brief.for_agents({"brief": {"text": "Know this."}}) == brief.HEAD + "Know this." and "own words come first" in brief.HEAD
    assert brief.for_agents({}) == brief.for_agents(None) == ""
