"""Production contract tests for omni_desktop.schema, atomic pre-flight validation, and hedging defaults."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.omni_desktop.schema import normalize_op, validate_batch


def test_schema_normalizes_hotkey_variants():
    assert normalize_op({"action": "hotkey", "keys": ["Control", "N"]})["keys"] == ["ctrl", "n"]
    assert normalize_op({"action": "hotkey", "modifiers": ["command"], "key": "c"})["keys"] == ["cmd", "c"]
    assert normalize_op({"action": "hotkey", "keys": "ctrl+shift+s"})["keys"] == ["ctrl", "shift", "s"]
    assert normalize_op({"action": "hotkey", "key": "ctrl+n"})["keys"] == ["ctrl", "n"]


def test_schema_normalizes_sleep_and_coords():
    assert normalize_op({"action": "sleep", "amount": 0.25})["seconds"] == 0.25
    assert normalize_op({"action": "sleep", "ms": 500})["seconds"] == 0.5
    assert normalize_op({"action": "click", "from_x": 10, "from_y": 20}) == {"action": "click", "x": 10.0, "y": 20.0}
    assert normalize_op({"action": "drag", "points": [[1, 2], [3, 4]]}) == {
        "action": "drag", "from_x": 1.0, "from_y": 2.0, "to_x": 3.0, "to_y": 4.0
    }
    assert normalize_op({"action": "drag_path", "from_x": 5, "from_y": 6, "to_x": 7, "to_y": 8})["points"] == [
        [5.0, 6.0], [7.0, 8.0]
    ]


def test_schema_preflight_rejects_atomically_before_execution(monkeypatch):
    executed = []

    class _FakeDriver:
        def in_the_way(self, window_id, x=None, y=None):
            return ""

        def element_at(self, x, y):
            return ""

        def click(self, *args, **kwargs):
            executed.append(("click", args))

    from agentoodle.mcp_servers import omni_desktop as od

    monkeypatch.setattr(od, "get_driver", lambda: _FakeDriver())
    mcp = od.build_server()
    _, res = asyncio.run(
        mcp.call_tool(
            "execute_batch",
            {
                "actions": [
                    {"action": "click", "x": 10, "y": 20},
                    {"action": "hotkey"},  # missing keys -> whole batch rejected before step 1!
                ]
            },
        )
    )
    assert res["ok"] is False
    assert "Pre-flight validation failed" in res["error"]
    assert executed == []


def test_loop_caches_window_to_avoid_list_windows_spam():
    from agentoodle.core import loop as core_loop

    agent = core_loop.Loop.__new__(core_loop.Loop)
    agent.screen_win_cache = {}
    calls = []

    async def fake_small(name, _args):
        calls.append(name)
        return {"ok": True, "structured_content": {"windows": [{"window_id": 42, "pid": 9, "title": "App Window", "is_foreground": True, "bounds": {"x": 10, "y": 20, "width": 800, "height": 600}}]}}

    agent._small = fake_small
    w1, _ = asyncio.run(agent._resolve_screen_window({"window": "App"}, force_refresh=True))
    w2, _ = asyncio.run(agent._resolve_screen_window({"window": "App"}, force_refresh=False))
    w3, _ = asyncio.run(agent._resolve_screen_window({}, force_refresh=False))
    assert w1["window_id"] == 42 and w2["window_id"] == 42 and w3["window_id"] == 42
    assert calls == ["mcp__cua__list_windows"]


def test_loop_verifier_resolves_foreground_when_last_win_empty():
    from agentoodle.core import loop as core_loop

    agent = core_loop.Loop.__new__(core_loop.Loop)
    agent.screen_last_win = (0, 0)
    agent.job = SimpleNamespace(goal="Draw a star", model="models/gemini-3.1-flash-lite")

    class _FakeClient:
        async def looks_itself(self, _m):
            return True

        async def chat(self, messages, **_kw):
            return {"content": '{"visible":"blank","shown":"missing star","done":false,"missing":"draw star","getting_on":true}'}

    agent.job.client = _FakeClient()
    agent._event = lambda *a: None

    async def fake_small(name, _args):
        if name.endswith("list_windows"):
            return {"ok": True, "structured_content": {"windows": [{"window_id": 99, "pid": 12, "title": "Paint", "is_foreground": True}]}}
        return {"ok": True, "images": [{"data": "png_b64"}]}

    agent._small = fake_small
    verdict = asyncio.run(agent._verify_screen_result())
    assert verdict is not None and verdict["done"] is False
    assert agent.screen_last_win == (12, 99)


def test_ollama_hedging_threshold_prevents_2s_storms():
    from agentoodle.llm import ollama

    assert ollama.FIRST >= 15.0


def test_loop_marks_cached_window_foreground_after_bring_to_front():
    from agentoodle.core import loop as core_loop

    agent = core_loop.Loop.__new__(core_loop.Loop)
    window = {"window_id": 77, "pid": 15, "title": "Chat", "is_foreground": False, "bounds": {"x": 0, "y": 0, "width": 800, "height": 600}}
    agent.screen_win_cache = {}
    agent.screen_dirty = False
    agent.screen_last_win = (0, 0)
    calls = []

    front = {"yes": False}

    async def fake_small(name, args):
        calls.append(name)
        if name.endswith("bring_to_front"):
            front["yes"] = True
            return {"ok": True}
        if name.endswith("list_windows"):                     # the window is looked up for each action: it may have moved, closed or gone behind since
            return {"ok": True, "structured_content": {"windows": [{**window, "is_foreground": front["yes"]}]}}
        return {"ok": True, "structured_content": {"ok": True, "completed": 1}}

    agent._small = fake_small
    asyncio.run(agent._screen_act({"action": "click", "window": "Chat", "x": 50, "y": 50}))
    asyncio.run(agent._screen_act({"action": "type_text", "window": "Chat", "text": "hello"}))
    assert calls.count("mcp__cua__bring_to_front") == 1
    assert agent.screen_win_cache["is_foreground"] is True
