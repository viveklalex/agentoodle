import asyncio
import json

import httpx
import pytest

from agentoodle.inference.scheduler import AdmissionScheduler, QueueFull, QueueTimeout
from agentoodle.llm import llamacpp
from agentoodle.llm.priority import current, llm_priority


def run(coro):
    return asyncio.run(coro)


# ---------- scheduler ----------

def test_admits_up_to_max_active_then_queues_and_rejects():
    async def go():
        s = AdmissionScheduler(max_active=2, max_waiting=1, wait_timeout=5)
        await s.acquire()
        await s.acquire()
        waiting = asyncio.create_task(s.acquire())
        await asyncio.sleep(0)
        with pytest.raises(QueueFull):
            await s.acquire()
        s.release()
        await asyncio.wait_for(waiting, 1)
        assert s.active == 2 and s.stats["rejected_full"] == 1
    run(go())


def test_priority_order_and_fifo():
    async def go():
        s = AdmissionScheduler(max_active=1, max_waiting=10, wait_timeout=5, aging_seconds=1000)
        await s.acquire()
        order = []

        async def req(name, prio):
            await s.acquire(prio)
            order.append(name)
            s.release()
        tasks = [asyncio.create_task(req("low", "low")), asyncio.create_task(req("n1", "normal")),
                 asyncio.create_task(req("high", "high")), asyncio.create_task(req("n2", "normal"))]
        await asyncio.sleep(0.01)
        s.release()
        await asyncio.gather(*tasks)
        assert order == ["high", "n1", "n2", "low"]
    run(go())


def test_aging_prevents_starvation():
    async def go():
        s = AdmissionScheduler(max_active=1, max_waiting=10, wait_timeout=5, aging_seconds=0.01)
        await s.acquire()
        order = []

        async def req(name, prio):
            await s.acquire(prio)
            order.append(name)
            s.release()
        low = asyncio.create_task(req("low", "low"))
        await asyncio.sleep(0.1)                      # low has waited 10 aging periods
        high = asyncio.create_task(req("high", "high"))
        await asyncio.sleep(0.01)
        s.release()
        await asyncio.gather(low, high)
        assert order[0] == "low"
    run(go())


def test_wait_timeout_frees_queue_place():
    async def go():
        s = AdmissionScheduler(max_active=1, max_waiting=1, wait_timeout=0.05)
        await s.acquire()
        with pytest.raises(QueueTimeout):
            await s.acquire()
        assert s.snapshot()["waiting"] == 0 and s.stats["timed_out"] == 1
    run(go())


# ---------- translation ----------

class _Settings:
    llm_backend = "llamacpp"


def test_routes_text_to_llamacpp_and_images_to_ollama():
    assert llamacpp.wants_llamacpp(_Settings(), {"messages": [{"role": "user", "content": "hi"}]})
    assert not llamacpp.wants_llamacpp(_Settings(), {"messages": [{"role": "user", "content": "x", "images": ["b64"]}]})


def test_to_openai_maps_options_format_tools_think():
    body = llamacpp.to_openai({
        "model": "qwen3:8b", "think": True, "format": {"type": "object"},
        "options": {"temperature": 0.1, "num_predict": 100},
        "tools": [{"type": "function", "function": {"name": "t"}}],
        "messages": [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "t", "arguments": {"a": 1}}}]}],
    })
    assert body["max_tokens"] == 100 and body["temperature"] == 0.1
    assert body["response_format"]["type"] == "json_schema"
    assert body["chat_template_kwargs"] == {"enable_thinking": True}
    assert json.loads(body["messages"][0]["tool_calls"][0]["function"]["arguments"]) == {"a": 1}


def test_agents_think_with_a_model_that_can_and_runs_elsewhere(monkeypatch):
    from agentoodle.llm import registry
    from agentoodle.llm.ollama import OllamaClient

    for provider, kinds, yes in (("nvidia", ["chat", "reasoning"], True), ("nvidia", ["chat"], False), ("llamacpp", ["chat", "reasoning"], False)):
        monkeypatch.setattr(registry, "target_for", lambda m, p=provider, k=kinds: registry.Target(provider=p, adapter="openai", base_url="http://x", model="m", kinds=k))
        assert OllamaClient.thinks("m") is yes
    got = llamacpp.from_openai({"choices": [{"message": {"content": "4", "reasoning_content": "2 and 2"}}]}, "m")["message"]
    assert got["thinking"] == "2 and 2" and got["content"] == "4"


def test_from_openai_gives_ollama_shape():
    data = llamacpp.from_openai({"choices": [{"finish_reason": "length", "message": {
        "content": "<think>hmm</think>Answer", "tool_calls": [{"function": {"name": "t", "arguments": '{"x": 2}'}}]}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 7}}, "m")
    assert data["message"]["content"] == "Answer"
    assert data["message"]["tool_calls"][0]["function"]["arguments"] == {"x": 2}
    assert data["done_reason"] == "length" and data["prompt_eval_count"] == 5 and data["eval_count"] == 7


def test_request_sends_priority_header_and_streams():
    seen = {}

    def handler(request: httpx.Request):
        seen["prio"] = request.headers.get("x-priority")
        body = json.loads(request.content)
        if body["stream"]:
            sse = ('data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
                   'data: {"choices":[{"delta":{"content":"lo"},"finish_reason":"stop"}],"usage":{"prompt_tokens":3,"completion_tokens":2}}\n\n'
                   "data: [DONE]\n\n")
            return httpx.Response(200, text=sse)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    async def go():
        parts = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            with llm_priority("high"):
                data = await llamacpp.request(c, "http://gw", {"messages": [{"role": "user", "content": "hi"}]}, parts.append)
        assert data["message"]["content"] == "Hello" and parts[-1] == "Hello" and data["eval_count"] == 2
        assert seen["prio"] == "high" and current() == "normal"
    run(go())


def _hosted(text, kind="text/event-stream"):
    from types import SimpleNamespace

    told = []

    def handler(request):
        told.append(json.loads(request.content))
        return httpx.Response(200, text=text, headers={"content-type": kind})
    target = SimpleNamespace(provider="nvidia", url=lambda p: "http://x/" + p, headers=dict, extra=None, ctx=100_000, model="m")

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await llamacpp.request(c, "", {"messages": [{"role": "user", "content": "hi"}], "think": True, "tools": [], "options": {}}, None, target=target)
    return run(go()), told


def _sse(*deltas, finish="tool_calls"):
    rows = [{"choices": [{"delta": d}]} for d in deltas] + ([{"choices": [{"delta": {}, "finish_reason": finish}]}] if finish else [])
    return "".join(f"data: {json.dumps(r)}\n\n" for r in rows)


def test_a_hosted_model_is_heard_while_it_thinks_and_its_calls_are_put_together():
    piece = lambda n, args, **k: {"tool_calls": [{"index": n, "function": {"arguments": args, **({"name": k["name"]} if "name" in k else {})}, **({"id": k["id"]} if "id" in k else {})}]}  # noqa: E731
    data, told = _hosted(_sse({"reasoning_content": "let me "}, {"reasoning_content": "see"}, piece(0, '{"q": ', id="a", name="web"), piece(0, '"x"}'), piece(1, "{}", id="b", name="look")))
    m = data["message"]
    assert told[0]["stream"] is True and m["thinking"] == "let me see"
    assert [(c["id"], c["function"]["name"], c["function"]["arguments"]) for c in m["tool_calls"]] == [("a", "web", {"q": "x"}), ("b", "look", {})]


def test_half_an_answer_is_none_and_one_in_one_piece_is_understood():
    with pytest.raises(httpx.RemoteProtocolError):
        _hosted(_sse({"content": "The price is"}, finish=None))
    data, _ = _hosted(json.dumps({"choices": [{"message": {"content": "whole"}, "finish_reason": "stop"}]}), "application/json")
    assert data["message"]["content"] == "whole"


def test_context_fit_keeps_instruction_and_recent_turns():
    from agentoodle.llm.context import fit
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "ORIGINAL: book the 9am slot"}]
    for i in range(60):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "web_fetch", "arguments": {}}}]})
        msgs.append({"role": "tool", "content": "x" * 3000})
    msgs.append({"role": "user", "content": "latest note"})
    out = fit(msgs, 4096, reserve_tokens=512, local=True)
    text = "".join(str(m.get("content")) for m in out)
    assert out[0]["content"] == "sys" and out[1]["content"].startswith("ORIGINAL")
    assert out[-1]["content"] == "latest note" and len(text) < 4096 * 3.2
    assert any("condensed" in str(m.get("content")) for m in out)
    assert not (out[2].get("role") == "tool")          # never a tool result without its call


def test_fit_tools_keeps_relevant_and_used_tools_within_budget():
    import json
    from agentoodle.llm.context import fit_tools
    tools = [{"type": "function", "function": {"name": f"mcp__x__tool_{i}", "description": "unrelated helper " * 40,
                                                "parameters": {"type": "object", "properties": {"a": {"type": "string"}}}}}
             for i in range(300)]
    tools.append({"type": "function", "function": {"name": "web_search", "description": "Search the web for pages", "parameters": {}}})
    tools.append({"type": "function", "function": {"name": "mcp__x__used_before", "description": "zzz", "parameters": {}}})
    msgs = [{"role": "user", "content": "search the web for llama.cpp news"},
            {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "mcp__x__used_before", "arguments": {}}}]}]
    out = fit_tools(tools, msgs, 8192)
    names = {t["function"]["name"] for t in out}
    assert "web_search" in names and "mcp__x__used_before" in names
    assert len(json.dumps(out)) <= 8192 * 0.35 * 3.2 + 2000 and len(out) < len(tools)
    assert fit_tools(tools[:3], msgs, 8192) == tools[:3]          # small lists are untouched
