"""Exhaustive tests for closed-loop state-delta verification (omni_desktop.delta)."""
from __future__ import annotations

import asyncio
import base64
import io
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.omni_desktop.base import CaptureResult, WindowInfo
from agentoodle.omni_desktop.delta import compute_visual_delta, compute_window_delta


def _make_png(w: int, h: int, rect: tuple[int, int, int, int] | None = None, color=(220, 40, 40)) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (w, h), (255, 255, 255))
    if rect is not None:
        ImageDraw.Draw(img).rectangle(rect, fill=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_visual_delta_identical_frames():
    png = _make_png(400, 300)
    res = compute_visual_delta(png, png, source_width=800, source_height=600, scale=0.5)
    assert res["screen_changed"] is False
    assert res["change_pct"] == 0.0
    assert res["changed_region"] is None
    assert res["crop_png_bytes"] is None


def test_visual_delta_detects_localized_change_and_scales_region():
    before = _make_png(400, 300)
    after = _make_png(400, 300, rect=(100, 80, 180, 120), color=(20, 120, 240))
    res = compute_visual_delta(before, after, source_width=800, source_height=600, scale=0.5, include_crop=True)
    assert res["screen_changed"] is True
    assert res["change_pct"] > 0.0
    reg = res["changed_region"]
    assert reg is not None
    # Drawn at image x=[100..180], y=[80..120] -> real window pixels at scale=0.5 are ~[200..360], [160..240]
    assert 190 <= reg["x"] <= 210
    assert 150 <= reg["y"] <= 170
    assert 140 <= reg["width"] <= 180
    assert 60 <= reg["height"] <= 100
    assert res["crop_png_bytes"] is not None
    from PIL import Image

    with Image.open(io.BytesIO(res["crop_png_bytes"])) as crop:
        assert crop.width < 400 and crop.height < 300


def test_visual_delta_detects_resized_window():
    b = _make_png(400, 300)
    a = _make_png(600, 400)
    res = compute_visual_delta(b, a, source_width=1200, source_height=800, scale=0.5)
    assert res["screen_changed"] is True
    assert res.get("resized") is True
    assert res["change_pct"] == 100.0


def test_window_delta_detects_modal_popup_and_focus_switch():
    w_main_b = WindowInfo(window_id=10, pid=100, title="Editor", is_foreground=True)
    w_main_a = WindowInfo(window_id=10, pid=100, title="Editor", is_foreground=False)
    w_dlg = WindowInfo(window_id=20, pid=100, title="Save changes?", is_foreground=True)

    d = compute_window_delta([w_main_b], [w_main_a, w_dlg], target_pid=100, active_popup_id=20, target_window_id=10)
    assert d["active_window_changed"] is True
    assert d["foreground_window_id"] == 20
    assert d["foreground_title"] == "Save changes?"
    assert d["dialog_opened"] is not None
    assert d["dialog_opened"]["kind"] == "modal_popup"
    assert d["dialog_opened"]["window_id"] == 20
    assert len(d["new_windows"]) == 1


def test_execute_batch_attaches_state_delta_when_requested(monkeypatch):
    state = {"step": 0}
    b_png = _make_png(400, 300)
    a_png = _make_png(400, 300, rect=(50, 50, 120, 90))

    class _FakeDriver:
        def list_windows(self):
            return [WindowInfo(window_id=7, pid=42, title="App", is_foreground=True, width=800, height=600)]

        def capture(self, region=None, window_id=0, max_dimension=1000):
            png = b_png if state["step"] == 0 else a_png
            return CaptureResult(png_bytes=png, width=400, height=300, source_width=800, source_height=600)

        def in_the_way(self, window_id, x=None, y=None):
            return ""

        def element_at(self, x, y):
            return "" if y == 99 else 'Button "Before"' if state["step"] == 0 else 'Button "After"'

        def click(self, x, y, button="left", clicks=1):
            state["step"] = 1
            return {"ok": True}

        def get_focused_element(self, window_id=0):
            return {"role": "Edit", "name": "Search", "value": "hello"}

    from agentoodle.mcp_servers import omni_desktop as od

    monkeypatch.setattr(od, "get_driver", lambda: _FakeDriver())
    mcp = od.build_server()

    # Default (include_delta=False) stays clean & backwards-compatible
    _, plain = asyncio.run(mcp.call_tool("execute_batch", {"actions": [{"action": "click", "x": 10, "y": 20}]}))
    assert "delta" not in plain and plain["results"][0]["hit"] == 'Button "Before"'        # what stood there when it was clicked, not what came up after
    _, untold = asyncio.run(mcp.call_tool("execute_batch", {"actions": [{"action": "click", "x": 10, "y": 99}]}))
    assert untold["ok"] and "hit" not in untold["results"][0]

    # Opt-in include_delta=True returns full closed-loop delta + cropped image
    state["step"] = 0
    _, with_d = asyncio.run(
        mcp.call_tool("execute_batch", {"actions": [{"action": "click", "x": 10, "y": 20}], "include_delta": True, "target_window_id": 7})
    )
    assert with_d["ok"] is True
    assert with_d["delta"]["screen_changed"] is True
    assert with_d["delta"]["focused_control"]["name"] == "Search"
    assert "delta_image_base64" in with_d
    assert len(base64.b64decode(with_d["delta_image_base64"])) > 0


def test_no_step_goes_into_a_window_it_was_not_meant_for(monkeypatch):
    """Clicks for the calculator had landed in a program of the person's that came to the front while the step was being checked (2026-12-31)."""
    did, over = [], {"now": "Mail", "after": ""}

    class Pc:
        platform_name = "Windows"

        def in_the_way(self, window_id, x=None, y=None):
            return over["now"] if window_id == 7 else ""

        def focus_window(self, window_id=0, **k):
            did.append("front")
            over["now"] = over["after"]

        def element_at(self, x, y):
            return ""

        def click(self, x, y, button="left", clicks=1):
            did.append((x, y))
            if x == 3:
                over["now"] = "Mail"                    # the person comes back to their mail in the middle of it

        def type_text(self, text):
            did.append(text)

        def hotkey(self, keys):
            did.append(tuple(keys))
            over["now"] = "Run"

        def drag_path(self, pts, **k):
            did.append("path")
            return {"ok": True}

    from agentoodle.mcp_servers import omni_desktop as od

    monkeypatch.setattr(od, "get_driver", lambda: Pc())
    mcp = od.build_server()

    def batch(*actions, window=7, after=""):
        did.clear()
        over.update(now="Mail", after=after)
        return asyncio.run(mcp.call_tool("execute_batch", {"actions": list(actions), "target_window_id": window}))[1]
    one, three, word = {"action": "click", "x": 1, "y": 1}, {"action": "click", "x": 3, "y": 1}, {"action": "type_text", "text": "hi"}
    assert batch(one, word)["ok"] and did == ["front", (1, 1), "hi"]                    # brought up again first
    told = batch(one, three, word, one)
    assert not told["ok"] and told["completed"] == 2 and did == ["front", (1, 1), (3, 1)] and "'Mail'" in told["error"]
    path = {"action": "drag_path", "points": [[1, 2], [3, 4]]}
    for step in (one, word, path):
        assert not batch(step, after="Mail")["ok"] and did == ["front"]                 # it does not come up: nothing is pressed
    assert batch(one, word, window=0)["ok"] and did == [(1, 1), "hi"]                   # no window was named
    assert batch({"action": "hotkey", "keys": ["win", "r"]}, word)["ok"] and did[-1] == "hi"     # it went on to another window itself
    over["now"] = "Mail"
    assert not asyncio.run(mcp.call_tool("click", {"window_id": 7, "x": 1, "y": 1}))[1]["ok"]


def test_loop_unwrap_batch_delta_lifts_image_and_sets_hints():
    from agentoodle.core import loop as core_loop

    agent = core_loop.Loop.__new__(core_loop.Loop)
    agent.screen_win_cache = {"window_id": 7, "title": "App"}

    # 1. No visual change -> crisp hint referencing focused_control
    raw_noop = {
        "ok": True,
        "structured_content": {
            "ok": True,
            "completed": 1,
            "delta": {"screen_changed": False, "focused_control": {"role": "Button", "name": "File"}},
        },
    }
    res1 = agent._unwrap_batch_delta(raw_noop)
    assert "NO VISUAL CHANGE DETECTED" in res1["hint"]
    assert "File" in res1["hint"]

    # 2. Modal popup opened -> invalidates window cache + pops crop into images[]
    b64 = base64.b64encode(_make_png(40, 40)).decode("ascii")
    raw_dlg = {
        "ok": True,
        "structured_content": {
            "ok": True,
            "completed": 1,
            "delta": {"screen_changed": True, "dialog_opened": {"window_id": 99, "title": "Save As"}},
            "delta_image_base64": b64,
        },
    }
    res2 = agent._unwrap_batch_delta(raw_dlg)
    assert "delta_image_base64" not in res2
    assert res2["images"] == [{"mime_type": "image/png", "data": b64}]
    assert "Save As" in res2["hint"]
    assert agent.screen_win_cache == {}


def test_windows_get_focused_element_never_raises():
    if sys.platform != "win32":
        pytest.skip("Windows-only")
    from agentoodle.omni_desktop.windows import WindowsDriver

    drv = WindowsDriver()
    got = drv.get_focused_element()
    assert got is None or isinstance(got, dict)


def test_cross_os_driver_feature_parity():
    from agentoodle.omni_desktop.linux import LinuxDriver
    from agentoodle.omni_desktop.macos import MacDriver
    from agentoodle.omni_desktop.windows import WindowsDriver

    os_overrides = (
        "list_windows", "list_apps", "launch_app", "focus_window",
        "set_window_frame", "kill_app", "get_ui_tree", "get_focused_element",
        "capture", "click", "move_mouse", "mouse_down", "mouse_up",
        "scroll", "type_text", "press_key", "hotkey",
        "clipboard_read", "clipboard_write", "clipboard_write_image",
    )
    shared_helpers = ("drag", "drag_path", "resolve_window", "invoke_element", "set_element_value")

    for cls in (WindowsDriver, MacDriver, LinuxDriver):
        for method in os_overrides:
            assert callable(getattr(cls, method, None)), f"{cls.__name__} missing {method}"
            # Verify method is overridden on the OS driver itself (not falling back to empty base stub)
            assert method in cls.__dict__, f"{cls.__name__} must explicitly implement {method}"
        for method in shared_helpers:
            assert callable(getattr(cls, method, None)), f"{cls.__name__} missing shared helper {method}"


def test_linux_set_window_frame_minimize_without_wmctrl(monkeypatch):
    from agentoodle.omni_desktop.linux import LinuxDriver

    calls = []

    def _fake_run(cmd, **kwargs):
        calls.append(cmd)
        class _R:
            returncode = 0
            stdout = ""
            stderr = ""
        return _R()

    drv = LinuxDriver.__new__(LinuxDriver)
    drv._wmctrl = None
    drv._xdotool = "xdotool"
    monkeypatch.setattr("agentoodle.omni_desktop.linux.subprocess.run", _fake_run)
    monkeypatch.setattr(drv, "resolve_window", lambda **kw: WindowInfo(window_id=42, pid=100, title="App", width=800, height=600))

    drv.set_window_frame(window_id=42, state="minimize")
    assert calls == [["xdotool", "windowminimize", "42"]]

    calls.clear()
    drv.set_window_frame(window_id=42, state="restore")
    assert calls == [["xdotool", "windowmap", "42"], ["xdotool", "windowactivate", "--sync", "42"]]


def test_linux_scroll_supports_xdisplay_and_horizontal(monkeypatch):
    import types
    from agentoodle.omni_desktop.linux import LinuxDriver

    events = []
    fake_xtest = types.SimpleNamespace(fake_input=lambda d, ev, btn: events.append((ev, btn)))
    fake_xlib = types.SimpleNamespace(ext=types.SimpleNamespace(xtest=fake_xtest))
    monkeypatch.setitem(sys.modules, "Xlib", fake_xlib)
    monkeypatch.setitem(sys.modules, "Xlib.ext", fake_xlib.ext)
    monkeypatch.setitem(sys.modules, "Xlib.ext.xtest", fake_xtest)

    drv = LinuxDriver.__new__(LinuxDriver)
    drv.session = "x11"
    drv._xdisplay = types.SimpleNamespace(sync=lambda: events.append(("sync", 0)))
    drv._xdotool = None
    drv._ydotool = None

    drv.scroll(amount=2, horizontal=-1)
    assert events == [(4, 5), (5, 5), (4, 5), (5, 5), (4, 6), (5, 6), ("sync", 0)]
