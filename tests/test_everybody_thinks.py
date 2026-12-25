"""Every call of every agent thinks: by itself in a free answer, before the answer when the answer has a fixed form."""
import json

import pytest

from agentoodle.llm.ollama import OllamaClient


@pytest.fixture
def calls(monkeypatch):
    class Seen(list):
        said = "For: a. Against: b."
    seen = Seen()

    async def once(self, messages, model, tools, temperature, response_format, max_tokens, think, on_text, attempts=None):
        seen.append({"messages": messages, "form": response_format, "think": think, "tools": tools})
        return {"content": '{"ok": true}' if response_format else seen.said, "thinking": "hm" if think else "", "_done_reason": "stop",
                "_telemetry": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "latency_ms": 100.0}}
    monkeypatch.setattr(OllamaClient, "_chat_once", once)
    monkeypatch.setattr(OllamaClient, "thinks", staticmethod(lambda model: True))
    return seen


ASK = [{"role": "user", "content": "x"}]


@pytest.mark.asyncio
async def test_free_answers_and_steps_with_tools_think(calls):
    await OllamaClient().chat(ASK)
    await OllamaClient().chat(ASK, tools=[{"type": "function"}])
    await OllamaClient().chat(ASK, think=False)
    assert [c["think"] for c in calls] == [True, True, False]


@pytest.mark.asyncio
async def test_a_fixed_form_is_considered_first_when_it_matters(calls):
    got = await OllamaClient().chat(ASK, response_format="json", think=True)
    assert [(c["think"], c["form"]) for c in calls] == [(True, None), (False, "json")]
    assert "For: a. Against: b." in calls[1]["messages"][-1]["content"] and json.loads(got["content"]) == {"ok": True}
    assert got["thinking"] == "hm" and got["_telemetry"]["total_tokens"] == 30 and ASK == [{"role": "user", "content": "x"}]
    calls.clear()
    form = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}
    for said, asked in (('Here: ```json\n{"ok": true}\n```', 1), ('{"ok": "maybe"}', 2), ("I think yes.", 2)):      # one call when the first answer has the form
        calls.said = said
        got = await OllamaClient().chat(ASK, response_format=form, think=True)
        assert len(calls) == asked and json.loads(got["content"]) == {"ok": True} and got["thinking"] == "hm"
        calls.clear()
    await OllamaClient().chat(ASK, response_format="json")
    assert len(calls) == 1 and not calls[0]["think"]


@pytest.mark.asyncio
async def test_a_model_that_cannot_think_is_asked_as_before(calls, monkeypatch):
    monkeypatch.setattr(OllamaClient, "thinks", staticmethod(lambda model: False))
    await OllamaClient().chat(ASK)
    await OllamaClient().chat(ASK, response_format="json", think=True)
    assert [c["think"] for c in calls] == [None, True]


def test_a_thought_is_never_cut_short(monkeypatch):
    from types import SimpleNamespace as N

    from agentoodle.llm import llamacpp

    target = N(provider="nvidia", ctx=65536, extra={}, model="m")
    ask = lambda think: llamacpp.to_openai({"model": "m", "messages": [{"role": "user", "content": "x" * 3200}], "think": think, "options": {"num_predict": 300}}, target)  # noqa: E731
    assert 60000 < ask(True)["max_tokens"] < 64600 and ask(False)["max_tokens"] == 300         # all the room there is
    assert "temperature" not in ask(True) and "temperature" in ask(False)                       # and it runs as its maker set it


def test_the_window_is_used():
    from agentoodle.llm.context import reserve

    small = [{"type": "function", "function": {"name": "a", "description": "x" * 640}}]
    assert reserve(65536, 2048, small) < 2400 and reserve(65536, 2048, None, True) == 16384      # small tools take little room; a thought has its own
    assert reserve(8192, 2048, small * 100) == 2048 + int(8192 * 0.35)
