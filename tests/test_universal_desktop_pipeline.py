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
        def in_the_way(self, window_id, x=None, y=None):
            return ""

        def element_at(self, x, y):
            return ""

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


@pytest.mark.parametrize("by_place", [True, False])
def test_what_was_drawn_is_judged_by_a_new_picture_and_thought_about_before_it_is_sent_back(by_place):
    seen_show, thought = [], []

    loop = dl.DesktopLoop.__new__(dl.DesktopLoop)
    loop.show, loop.shown, loop.seen, loop.actions, loop.talk, loop.before = False, ["fake_b64"], {}, ["batch: 16/16 ops"], "", ""
    loop.current, loop.by_picture = {"window_id": 5}, {5} if by_place else set()
    loop._ask_ahead = lambda goal, said: None

    async def fake_observe():
        seen_show.append(loop.show)
        loop.show = False
        return "Window Paint (canvas empty)"

    async def fake_chat(ask, json_mode=False, schema=None, think=None):
        assert ask[1].get("images") == ["fake_b64"]
        thought.append(think)
        return {"content": '{"visible":"empty white canvas","shown":"missing all bands","done":false,"missing":"draw flag","getting_on":true}'}

    loop.observe = fake_observe
    loop.chat = fake_chat
    verdict = asyncio.run(loop.judge("draw Indian flag", "I drew it!"))
    assert seen_show == [by_place] and thought == [False, True]
    assert verdict["done"] is False and "empty white canvas" in verdict["visible"]


def test_places_are_told_in_the_picture_and_go_back_to_the_window_with_the_size_they_were_read_in():
    tree = '- [1] Button "Save" @200,100\n- (area 2) Document "Page" @500,400 rect=(100,100,800x600)\n- [3] Edit "Name"'
    told = dl.attach_coords(tree, {"3": (10, 20, 40, 20)}, 0.5)
    assert '"Save" @100,50' in told and "@250,200 rect=(50,50,400x300)" in told and '"Name" @15,15' in told
    loop = dl.DesktopLoop.__new__(dl.DesktopLoop)
    loop.scale, loop.meant, sent = 1.0, 0.5, []                      # read in a picture half as large; since then another look was taken without one
    loop.wrote, loop.by_picture = set(), set()

    async def call(tool, args):
        sent.append((tool, args))
        return {"ok": True, "structured_content": {"windows": [{"window_id": 5, "is_on_screen": True, "z_index": 1, "bounds": {"x": 30, "y": 40, "width": 1000, "height": 800}}]}}
    loop.call = call
    asyncio.run(loop._run_batch([{"action": "click", "x": 100, "y": 50}], 5, 1))
    assert sent[-1][1]["actions"] == [{"action": "click", "x": 230.0, "y": 140.0}] and loop.by_picture == {5}


def test_windows_driver_modal_helpers_safe_on_zero():
    if sys.platform != "win32":
        pytest.skip("Windows-only helper")
    drv = WindowsDriver()
    assert drv._is_responsive(0, timeout_ms=50) is False
    assert drv._active_popup(0) == 0
