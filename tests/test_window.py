"""How much a model reads is found by trying (llm/window.py)."""
import asyncio
import threading
import json
import re

import httpx
import pytest

from agentoodle.llm import ollama, registry, window

TARGET = registry.Target(provider="p", adapter="openai", base_url="http://m", model="m", ctx=65536, kinds=["chat"])


def _model(limit: int, asked: list[int]):
    """Reads up to `limit` tokens of five characters; beyond that it answers something wrong."""
    def answer(request: httpx.Request) -> httpx.Response:
        text = json.loads(request.content)["messages"][0]["content"]
        tokens = len(text) // 5
        asked.append(tokens)
        word = re.search(r"password of this text is (\w+)\.", text).group(1) if tokens <= limit else "RIVER"
        return httpx.Response(200, json={"choices": [{"message": {"content": word}}], "usage": {"prompt_tokens": tokens}})
    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


def test_it_starts_small_and_doubles_until_the_model_does_not_follow():
    asked: list[int] = []
    got = asyncio.run(window.measure(TARGET, _model(100_000, asked)))
    assert 80_000 <= got <= 100_000 and 9_900 < asked[0] < 10_300 and 19_000 < asked[1] < 21_000
    assert asyncio.run(window.measure(TARGET, _model(5, []))) == 0


def test_a_long_talk_that_is_refused_is_tried_with_less_and_that_is_remembered(monkeypatch):
    kept = []
    monkeypatch.setattr(window, "_write", lambda t, tokens, at: kept.append(tokens))
    client = ollama.OllamaClient()
    works = []

    async def once(*call):
        if works:
            return {"content": "answer"}
        raise ollama.OllamaError("still no")
    monkeypatch.setattr(client, "_chat_once", once)
    talk, failed = [{"role": "user", "content": "x" * 320_000}], ollama.OllamaError("too long")
    with pytest.raises(ollama.OllamaError, match="too long"):          # less did not help: length was not the cause, nothing is learned
        asyncio.run(client._with_less(TARGET, talk, failed))
    assert not kept and not registry.narrowed
    works.append(1)
    assert asyncio.run(client._with_less(TARGET, talk, failed))["content"] == "answer" and 74_000 < kept[0] < 76_000 and not registry.narrowed
    with pytest.raises(ollama.OllamaError):                            # a short talk is not refused for its length
        asyncio.run(client._with_less(TARGET, [{"role": "user", "content": "hi"}], failed))


def test_a_model_that_is_refused_does_not_keep_the_others_waiting(monkeypatch):
    models = [{"provider": "p", "name": n, "ctx": 65536, "kinds": ["chat"]} for n in ("closed", "open")]
    monkeypatch.setattr(registry, "load", lambda fresh=False: {"models": models, "roles": {}})
    monkeypatch.setattr(registry, "role_target", lambda role: registry.Target(provider="p", adapter="openai", base_url="http://m", model="closed" if role == "main" else "open"))
    monkeypatch.setattr(window, "_tried", {})
    seen, kept = [], []

    async def measure(t):
        seen.append(t.model)
        return 90_000 if t.model == "open" else 0
    monkeypatch.setattr(window, "measure", measure)
    monkeypatch.setattr(window, "_write", lambda t, tokens, at: kept.append((t.model, tokens)))
    for _ in range(3):
        asyncio.run(window.keep_known())
    assert seen == ["closed", "open"] and kept == [("open", 90_000)]


def test_a_provider_that_refuses_says_nothing_about_the_length(monkeypatch):
    """In a minute full of refusals the main model was given a window of 8,131 tokens, and the agents lost their tools."""
    def refuses_after(n: int, status: int):
        asked, real = [], _model(500_000, [])

        async def answer(request: httpx.Request) -> httpx.Response:
            asked.append(1)
            if len(asked) > n:
                if not status:
                    raise httpx.ReadTimeout("no sign")
                return httpx.Response(status, json={"title": "Too Many Requests"})
            return await real._transport.handle_async_request(request)
        return httpx.AsyncClient(transport=httpx.MockTransport(answer))

    for status in (429, 503, 0):
        assert asyncio.run(window.measure(TARGET, refuses_after(1, status))) == 0
    # and a window far smaller than the known one is believed only when it is found again
    kept = []
    monkeypatch.setattr(window, "due", lambda: TARGET)
    monkeypatch.setattr(window, "_doubted", {})
    monkeypatch.setattr(window, "_tried", {})
    monkeypatch.setattr(window, "_write", lambda t, tokens, at: kept.append(tokens))

    async def small(t):
        return 8_131
    monkeypatch.setattr(window, "measure", small)
    asyncio.run(window.keep_known())
    assert kept == []
    asyncio.run(window.keep_known())
    assert kept == [8_131]
    # the same for a call of 24,000 tokens that got no answer in a bad minute and got one the next time
    kept.clear()
    big = registry.Target(provider="p", adapter="openai", base_url="http://m", model="m", ctx=479_729, kinds=["chat"])
    for _ in range(2):
        assert not kept
        registry.narrowed[("p", "m")] = 18_000
        window.stepped(big, True)
    assert kept == [18_000]


def test_a_long_talk_reaches_a_providers_model_whole(monkeypatch):
    """It was cut twice: the second time to what the local server takes, 57,000 characters, whatever the model could read."""
    from agentoodle.llm import llamacpp

    big = registry.Target(provider="p", adapter="openai", base_url="http://m", model="m", ctx=262144, kinds=["chat", "reasoning"])
    monkeypatch.setattr(registry, "target_for", lambda model: big)
    sent = []

    async def send(self, request, **kw):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}}, request=request)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    text = "a" * 150_000 + " THE MIDDLE " + "b" * 150_000
    asyncio.run(ollama.OllamaClient().chat([{"role": "system", "content": "s"}, {"role": "user", "content": text}], model="m", think=True))
    assert sent and text in str(sent[-1]["messages"][-1]["content"])
    small = llamacpp.to_openai({"messages": [{"role": "user", "content": text}], "options": {}}, None)
    assert len(str(small["messages"])) < 60_000                      # the server on this computer still gets what it can take


def test_a_picture_the_service_cannot_look_at_does_not_stop_the_work(monkeypatch):
    """The provider's check of pictures was down for minutes: an agent that had just read three shops lost all of it (2026-12-25)."""
    big = registry.Target(provider="p", adapter="openai", base_url="http://m", model="m", ctx=262144, kinds=["chat", "vision"])
    monkeypatch.setattr(registry, "target_for", lambda model: big)
    sent = []

    async def nap(_):
        return None

    async def send(self, request, **kw):
        sent.append(json.loads(request.content))
        if "image_url" in str(sent[-1]["messages"]):
            return httpx.Response(503, text="screening is unavailable", request=request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}}, request=request)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(ollama.asyncio, "sleep", nap)
    seen = {"role": "user", "content": "The page says 17,150.", "images": ["QUJD"]}
    talk = [{"role": "system", "content": "s"}, seen]
    assert asyncio.run(ollama.OllamaClient().chat(talk, model="m"))["content"] == "ok"
    sent[:] = [s for s in sent if "17,150" in str(s)]                  # what a job of an earlier test still asks in the background is not meant
    assert len(sent) == 3 and "17,150" in str(sent[-1]) and "could not be looked at" in str(sent[-1]) and seen["images"]
    with pytest.raises(ollama.ModelAway):                              # only the picture was asked about: no answer is made up
        asyncio.run(ollama.OllamaClient().chat([seen], model="m"))



def test_a_model_that_refuses_is_asked_again_at_an_even_pace_and_in_turns(monkeypatch):
    """65 of the 74 seconds of "open WhatsApp" were pauses that grew (2026-12-27)."""
    from agentoodle.llm import llamacpp
    from agentoodle.llm.priority import llm_priority

    slept, answers, told, mine, rest = [], [429] * 7 + [200], [], threading.get_ident(), asyncio.sleep

    async def nap(seconds):
        if threading.get_ident() != mine:                    # what an earlier test left running rests as well: that is not counted here
            return await rest(seconds)
        slept.append(seconds)

    async def send(self, request, **kw):
        if threading.get_ident() != mine:
            return httpx.Response(503, json={}, request=request)
        code = answers.pop(0)
        return httpx.Response(code, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}} if code == 200 else {"status": 429}, request=request)
    monkeypatch.setattr(ollama.registry, "target_for", lambda _m: TARGET)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(ollama.asyncio, "sleep", nap)
    monkeypatch.setattr(ollama, "_TURNS", {})
    heard = llamacpp.BUSY.set(lambda: told.append(1))
    try:
        with llm_priority("high"):
            assert asyncio.run(ollama.OllamaClient().chat([{"role": "user", "content": "q"}], model="m"))["content"] == "ok"
    finally:
        llamacpp.BUSY.reset(heard)
    waits = [round(b - a) for a, b in zip([0, *slept], slept)]
    assert len(slept) == 7 and waits == [1, 2, 2, 2, 2, 2, 2] and told == [1]
