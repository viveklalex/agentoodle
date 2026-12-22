"""Strict OpenAI-style providers refuse a tool result that does not name its call: the shared adapter always pairs them."""
from agentoodle.llm import llamacpp


TOOLS = [{"type": "function", "function": {"name": n, "description": n, "parameters": {"type": "object", "properties": {}}}} for n in "ab"]


def _call(name, **kw):
    return {"function": {"name": name, "arguments": {}}, **kw}


def _paired(messages):
    open_calls = set()
    for m in llamacpp.to_openai({"messages": messages, "tools": TOOLS})["messages"]:
        if m["role"] == "tool":
            assert m["tool_call_id"] in open_calls
            open_calls.discard(m["tool_call_id"])
        else:
            assert not open_calls, "a call was left without a result"
            open_calls = {c["id"] for c in m.get("tool_calls") or []}
    assert not open_calls


def test_results_without_ids_are_paired_in_order():
    msgs = [{"role": "user", "content": "x"}, {"role": "assistant", "tool_calls": [_call("a"), _call("b", id="call_xyz")]},
            {"role": "tool", "tool_name": "a", "content": "1"}, {"role": "tool", "tool_name": "b", "content": "2"},
            {"role": "assistant", "tool_calls": [_call("a")]}, {"role": "tool", "tool_name": "a", "content": "3"}]
    _paired(msgs)
    out = llamacpp.to_openai({"messages": msgs, "tools": TOOLS})["messages"]
    assert [m["content"] for m in out if m["role"] == "tool"] == ["1", "2", "3"] and out[3]["tool_call_id"] == "call_xyz"
    ids = [c["id"] for m in out for c in m.get("tool_calls") or []]
    assert len(ids) == len(set(ids))


def test_unanswered_calls_and_orphan_results_do_not_break_the_conversation():
    _paired([{"role": "assistant", "tool_calls": [_call("a"), _call("b")]}, {"role": "tool", "tool_name": "a", "content": "1"},
             {"role": "user", "content": "go on"}])
    _paired([{"role": "assistant", "tool_calls": [_call("a")]}])
    out = llamacpp.to_openai({"messages": [{"role": "user", "content": "x"}, {"role": "tool", "tool_name": "a", "content": "1"}], "tools": TOOLS})["messages"]
    assert out[-1]["role"] == "user" and "Result of a" in out[-1]["content"]
