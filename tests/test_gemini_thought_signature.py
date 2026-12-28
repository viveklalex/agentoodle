"""Regression tests for Gemini 3 thought_signature (extra_content) preservation."""
from __future__ import annotations

import json
import sys
import types
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.llm import llamacpp


def _target(base_url: str, provider: str = "google"):
    return SimpleNamespace(provider=provider, base_url=base_url, ctx=131072, extra={})


def test_from_openai_preserves_extra_content():
    sig = {"google": {"thought_signature": "abc123sig"}}
    raw = {
        "model": "models/gemini-3-flash-preview",
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "screen", "arguments": "{}"},
                            "extra_content": sig,
                        },
                        {
                            "id": "call_2",
                            "type": "function",
                            "function": {"name": "wait", "arguments": '{"seconds": 1}'},
                        },
                    ],
                },
            }
        ],
    }
    parsed = llamacpp.from_openai(raw, "models/gemini-3-flash-preview")
    calls = parsed["message"]["tool_calls"]
    assert calls[0]["extra_content"] == sig
    assert "extra_content" not in calls[1]


def test_to_openai_preserves_extra_content_for_google_only():
    sig = {"google": {"thought_signature": "abc123sig"}}
    payload = {
        "model": "models/gemini-3-flash-preview",
        "tools": [{"type": "function", "function": {"name": "screen", "parameters": {"type": "object", "properties": {}}}}],
        "messages": [
            {"role": "user", "content": "look"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_1", "function": {"name": "screen", "arguments": {}}, "extra_content": sig},
                    {"id": "call_2", "function": {"name": "wait", "arguments": {"seconds": 1}}},
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
            {"role": "tool", "tool_call_id": "call_2", "content": "ok"},
        ],
    }

    g_body = llamacpp.to_openai(payload, _target("https://generativelanguage.googleapis.com/v1beta/openai"))
    g_calls = g_body["messages"][1]["tool_calls"]
    assert g_calls[0]["extra_content"] == sig
    assert "extra_content" not in g_calls[1]

    o_body = llamacpp.to_openai(payload, _target("https://api.openai.com/v1", provider="openai"))
    o_calls = o_body["messages"][1]["tool_calls"]
    assert "extra_content" not in o_calls[0]
    assert "extra_content" not in o_calls[1]


def test_to_openai_uses_skip_sentinel_for_synthetic_google_tool_call():
    payload = {
        "model": "models/gemini-3-flash-preview",
        "tools": [{"type": "function", "function": {"name": "screen", "parameters": {"type": "object", "properties": {}}}}],
        "messages": [
            {"role": "user", "content": "look"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "call_cached_0", "function": {"name": "screen", "arguments": {}}},
                    {"id": "call_cached_1", "function": {"name": "wait", "arguments": {"seconds": 1}}},
                ],
            },
            {"role": "tool", "tool_call_id": "call_cached_0", "content": "ok"},
            {"role": "tool", "tool_call_id": "call_cached_1", "content": "ok"},
        ],
    }

    g_body = llamacpp.to_openai(payload, _target("https://generativelanguage.googleapis.com/v1beta/openai"))
    g_calls = g_body["messages"][1]["tool_calls"]
    assert g_calls[0]["extra_content"] == {"google": {"thought_signature": "skip_thought_signature_validator"}}
    assert "extra_content" not in g_calls[1]


@pytest.mark.asyncio
async def test_streamed_preserves_extra_content(monkeypatch):
    if "agentoodle.hitl.controller" not in sys.modules:
        stub = types.ModuleType("agentoodle.hitl.controller")
        stub.HITL_PAUSE = ContextVar("HITL_PAUSE", default=None)
        monkeypatch.setitem(sys.modules, "agentoodle.hitl.controller", stub)

    sig = {"google": {"thought_signature": "streamed_sig_xyz"}}
    lines = [
        "data: " + json.dumps({
            "model": "models/gemini-3-flash-preview",
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 0,
                        "id": "call_s1",
                        "extra_content": sig,
                        "function": {"name": "screen", "arguments": ""},
                    }]
                }
            }],
        }),
        "data: " + json.dumps({
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 0,
                        "function": {"arguments": "{}"},
                    }]
                },
                "finish_reason": "tool_calls",
            }]
        }),
        "data: [DONE]",
    ]

    class _FakeResp:
        status_code = 200
        headers = {"content-type": "text/event-stream"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            for line in lines:
                yield line

    class _FakeClient:
        def stream(self, *args, **kwargs):
            return _FakeResp()

    res = await llamacpp._streamed(_FakeClient(), "https://example.invalid", {"stream": True}, {}, "models/gemini-3-flash-preview")
    calls = res["message"]["tool_calls"]
    assert len(calls) == 1
    assert calls[0]["id"] == "call_s1"
    assert calls[0]["function"] == {"name": "screen", "arguments": {}}
    assert calls[0]["extra_content"] == sig
