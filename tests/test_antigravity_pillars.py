"""Unit tests for all 4 Antigravity-grade cross-platform pillars."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.omni_desktop.annotate import draw_coordinate_ruler, extract_large_areas
from agentoodle.omni_desktop.base import UIElement


def _tiny_png(w: int = 400, h: int = 300) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_pillar3_ruler_annotates_copy_same_dimensions():
    src = _tiny_png(400, 300)
    out = draw_coordinate_ruler(src, source_width=800, source_height=600, scale=0.5, step_px=100)
    assert out != src
    from PIL import Image

    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (400, 300)


def test_pillar3_extract_large_areas_window_relative():
    elems = [
        UIElement(element_index=1, role="Window", name="App", x=100, y=50, width=1000, height=700),
        UIElement(element_index=2, role="Pane", name="Canvas", x=200, y=200, width=700, height=450),
        UIElement(element_index=3, role="Button", name="OK", x=210, y=100, width=80, height=30),
    ]
    areas = extract_large_areas(elems, win_x=100, win_y=50, win_w=1000, win_h=700)
    assert len(areas) == 1
    assert areas[0]["name"] == "Canvas"
    assert (areas[0]["x"], areas[0]["y"], areas[0]["width"], areas[0]["height"]) == (100, 150, 700, 450)


def test_pillar1_screen_act_exposed_in_hand():
    from agentoodle.core import tools

    specs = [
        {"type": "function", "function": {"name": tools.PYTHON, "description": "py", "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {"name": "mcp__cua__execute_batch", "description": "batch", "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {"name": "mcp__cua__click", "description": "click", "parameters": {"type": "object", "properties": {}}}},
        {"type": "function", "function": {"name": "mcp__cua__get_window_state", "description": "state", "parameters": {"type": "object", "properties": {}}}},
    ]
    hand = tools.Hand(specs)
    names = {s["function"]["name"] for s in hand.own}
    assert "screen_act" in names
    assert "code" in names
    assert "screen_work" in names


def test_pillar2_screen_act_batch_file_and_path_guard(tmp_path):
    from agentoodle.core import loop as core_loop

    png_file = tmp_path / "asset.png"
    png_bytes = _tiny_png(40, 30)
    png_file.write_bytes(png_bytes)

    ops_file = tmp_path / "batch_ops.json"
    ops_file.write_text(
        json.dumps([
            {"action": "click", "x": 10, "y": 20},
            {"action": "drag_path", "from_x": 1, "from_y": 2, "to_x": 3, "to_y": 4},
            {"action": "set_clipboard_image_file", "path": "asset.png"},
        ]),
        encoding="utf-8",
    )

    recorded = []
    agent = core_loop.Loop.__new__(core_loop.Loop)
    agent.workspace = tmp_path

    async def fake_small(name, args):
        recorded.append((name, args))
        if name.endswith("list_windows"):
            return {"ok": True, "structured_content": {"windows": [{"window_id": 7, "pid": 99, "title": "Untitled - App", "is_foreground": True, "bounds": {"x": 100, "y": 200, "width": 800, "height": 600}}]}}
        return {"ok": True, "structured_content": {"ok": True, "completed": len(args.get("actions") or [])}}

    agent._small = fake_small

    # Valid workspace actions_file shifts window-relative coords and encodes image
    res = asyncio.run(agent._screen_act({"action": "batch", "window": "Untitled", "actions_file": "batch_ops.json"}))
    assert res["ok"] is True
    exec_call = next(a for n, a in recorded if n.endswith("execute_batch"))
    ops = exec_call["actions"]
    assert (ops[0]["x"], ops[0]["y"]) == (110.0, 220.0)
    assert ops[1]["points"] == [[101.0, 202.0], [103.0, 204.0]]
    assert ops[2]["action"] == "set_clipboard_image_base64"
    assert base64.b64decode(ops[2]["png_base64"]) == png_bytes

    # Path traversal outside workspace is rejected
    with pytest.raises(ValueError, match="must be inside the workspace"):
        agent._workspace_file("../outside.json")


def test_screen_act_visual_verify_catches_incomplete():
    from agentoodle.core import loop as core_loop

    agent = core_loop.Loop.__new__(core_loop.Loop)
    agent.screen_last_win = (99, 7)
    agent.job = SimpleNamespace(goal="Draw a complete flag with pole and 24 spokes", model="models/gemini-3.5-flash-lite")

    class _FakeClient:
        async def looks_itself(self, _model):
            return True

        async def chat(self, messages, **_kwargs):
            assert messages[1]["images"] == ["clean_png_b64"]
            return {"content": '{"visible":"tricolor bands, no pole, no spokes","shown":"missing pole and spokes","done":false,"missing":"draw flagpole on left and 24 spokes","getting_on":true}'}

    agent.job.client = _FakeClient()
    events = []
    agent._event = lambda *args: events.append(args)

    async def fake_small(_name, args):
        assert args["ruler"] is False
        return {"ok": True, "images": [{"data": "clean_png_b64"}]}

    agent._small = fake_small
    verdict = asyncio.run(agent._verify_screen_result())
    assert verdict is not None
    assert verdict["done"] is False
    assert "flagpole" in verdict["missing"]
    assert events and events[0][0] == "desktop.judge"
