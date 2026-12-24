"""Every call of every agent thinks: by itself in a free answer, before the answer when the answer has a fixed form."""
import json

import pytest

from agentoodle.llm.ollama import OllamaClient


@pytest.fixture
def calls(monkeypatch):
    seen = []

    async def once(self, messages, model, tools, temperature, response_format, max_tokens, think, on_text, attempts=None):
        seen.append({"messages": messages, "form": response_format, "think": think, "tools": tools})
        return {"content": '{"ok": true}' if response_format else "For: a. Against: b.", "thinking": "hm" if think else "", "_done_reason": "stop",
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
    await OllamaClient().chat(ASK, response_format="json")
    assert len(calls) == 1 and not calls[0]["think"]


@pytest.mark.asyncio
async def test_a_model_that_cannot_think_is_asked_as_before(calls, monkeypatch):
    monkeypatch.setattr(OllamaClient, "thinks", staticmethod(lambda model: False))
    await OllamaClient().chat(ASK)
    await OllamaClient().chat(ASK, response_format="json", think=True)
    assert [c["think"] for c in calls] == [None, True]
