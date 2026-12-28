"""Regression tests for the universal cross-model desktop pipeline."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.orchestration import desktop_loop as dl
from agentoodle.omni_desktop.windows import WindowsDriver


def test_plan_schema_batch_has_explicit_properties():
    schema = dl.plan_schema(dl.ACTIONS)
    variants = schema["properties"]["actions"]["items"]["anyOf"]
    batch_variant = next(v for v in variants if v["properties"]["action"]["enum"] == ["batch"])
    items = batch_variant["properties"]["args"]["properties"]["actions"]["items"]
    assert items["type"] == "object"
    assert "action" in items["properties"]
    assert "enum" in items["properties"]["action"]
    for key in ("x", "y", "from_x", "from_y", "to_x", "to_y", "points", "text", "key", "keys"):
        assert key in items["properties"]


def test_reader_schema_requires_visible_before_done():
    props = list(dl.READER_SCHEMA["properties"].keys())
    assert props[0] == "visible"
    assert "visible" in dl.READER_SCHEMA["required"]
    assert "done" in dl.READER_SCHEMA["required"]


def test_execute_batch_normalizes_coords(monkeypatch):
    calls = []

    class _FakeDriver:
        def click(self, x, y, button="left", clicks=1):
            calls.append(("click", x, y, button, clicks))
            return {"ok": True}

        def drag(self, fx, fy, tx, ty, steps=20, dwell_ms=70, button="left"):
            calls.append(("drag", fx, fy, tx, ty))
            return {"ok": True}

        def drag_path(self, pts, duration_ms=250, dwell_ms=70, button="left", step_px=4.0):
            calls.append(("drag_path", pts))
            return {"ok": True}

    from agentoodle.mcp_servers import omni_desktop as od

    monkeypatch.setattr(od, "get_driver", lambda: _FakeDriver())
    mcp = od.build_server()
    _, structured = asyncio.run(
        mcp.call_tool(
            "execute_batch",
            {
                "actions": [
                    {"action": "click", "from_x": 10, "from_y": 20},
                    {"action": "drag", "points": [[1, 2], [3, 4]]},
                    {"action": "drag_path", "from_x": 5, "from_y": 6, "to_x": 7, "to_y": 8},
                ]
            },
        )
    )
    assert structured["ok"] is True
    assert structured["completed"] == 3
    assert calls[0] == ("click", 10, 20, "left", 1)
    assert calls[1] == ("drag", 1, 2, 3, 4)
    assert calls[2] == ("drag_path", [(5.0, 6.0), (7.0, 8.0)])


def test_judge_forces_fresh_screenshot():
    seen_show = []

    loop = dl.DesktopLoop.__new__(dl.DesktopLoop)
    loop.show = False
    loop.shown = ["fake_b64"]
    loop.seen = {}
    loop.actions = ["batch: 16/16 ops"]
    loop.talk = ""
    loop.before = ""
    loop._ask_ahead = lambda goal, said: None

    async def fake_observe():
        seen_show.append(loop.show)
        loop.show = False
        return "Window Paint (canvas empty)"

    async def fake_chat(ask, json_mode=False, schema=None, think=None):
        assert ask[1].get("images") == ["fake_b64"]
        return {"content": '{"visible":"empty white canvas","shown":"missing all bands","done":false,"missing":"draw flag","getting_on":true}'}

    loop.observe = fake_observe
    loop.chat = fake_chat
    verdict = asyncio.run(loop.judge("draw Indian flag", "I drew it!"))
    assert seen_show == [True]
    assert verdict["done"] is False
    assert "empty white canvas" in verdict["visible"]


def test_windows_driver_modal_helpers_safe_on_zero():
    if sys.platform != "win32":
        pytest.skip("Windows-only helper")
    drv = WindowsDriver()
    assert drv._is_responsive(0, timeout_ms=50) is False
    assert drv._active_popup(0) == 0
