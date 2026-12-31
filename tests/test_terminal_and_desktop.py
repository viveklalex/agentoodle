import json
import os
import sys
import time
from pathlib import Path

import pytest

from agentoodle.mcp_servers import terminal


def test_secrets_never_reach_commands(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h/db")
    monkeypatch.setenv("DATA_SOURCE_ENCRYPTION_KEY", "abc")
    monkeypatch.setenv("SLACK_USER_TOKEN", "xoxp")
    env = terminal.scrubbed_env()
    assert "DATABASE_URL" not in env and "DATA_SOURCE_ENCRYPTION_KEY" not in env and "SLACK_USER_TOKEN" not in env
    assert "PATH" in env


def test_working_folder(tmp_path):
    assert terminal.resolve_cwd(tmp_path, "") == tmp_path
    (tmp_path / "sub").mkdir()
    assert terminal.resolve_cwd(tmp_path, "sub") == (tmp_path / "sub").resolve()
    with pytest.raises(ValueError):
        terminal.resolve_cwd(tmp_path, "missing-folder")


def test_shell_argv():
    argv = terminal.argv_for(terminal.default_shell(), "echo hi")
    assert argv[-1] == "echo hi"
    with pytest.raises(ValueError):
        terminal.argv_for("no-such-shell", "echo hi")


def test_output_is_clipped():
    text = "x" * 50_000
    out = terminal.clip(text, 1000)
    assert len(out) < 1100 and "characters cut" in out


def test_background_process_output_and_stop(tmp_path):
    shell = "powershell" if os.name == "nt" else "sh"
    cmd = "Write-Output hello; Start-Sleep -Seconds 30" if os.name == "nt" else "echo hello; sleep 30"
    bg = terminal.Background(cmd, shell, tmp_path, terminal.scrubbed_env())
    try:
        for _ in range(100):
            if any("hello" in line for line in bg.lines):
                break
            time.sleep(0.1)
        assert any("hello" in line for line in bg.lines)
        assert bg.status()["running"]
    finally:
        bg.stop()
    assert not bg.status()["running"]


def test_cua_install_requires_confirmation_and_streams_log(tmp_path, monkeypatch):
    """The install button runs the installer only when confirmed; here a stand-in installer replaces CUA's script."""
    from fastapi.testclient import TestClient

    from agentoodle.api.routes import desktop
    from agentoodle.main import app

    script = tmp_path / "fake_install.py"
    script.write_text("print('downloading cua-driver'); print('installed')")
    monkeypatch.setenv("CUA_INSTALL_COMMAND", json.dumps([sys.executable, str(script)]))
    monkeypatch.setattr(desktop.job, "log_path", tmp_path / "cua-install.log")
    monkeypatch.setattr(desktop, "locate_driver", lambda: None)
    from agentoodle import cua_setup
    monkeypatch.setattr(cua_setup, "locate_driver", lambda: None)
    client = TestClient(app)
    assert client.post("/api/v1/desktop/cua/install", json={}).status_code == 400  # no silent installs
    assert client.post("/api/v1/desktop/cua/install", json={"confirm": True}).status_code == 202
    for _ in range(100):
        status = client.get("/api/v1/desktop/status").json()
        if status["installer"]["state"] != "running":
            break
        time.sleep(0.1)
    assert "downloading cua-driver" in status["installer"]["log"]
    # The stand-in exits 0 but no driver exists, so the job reports it instead of claiming success.
    assert status["installer"]["state"] == "failed" and "not found" in status["installer"]["error"]
    assert client.post("/api/v1/desktop/cua/connect").status_code == 404


def test_cua_switch_installs_then_connects(tmp_path, monkeypatch):
    """Switching CUA on with no driver runs the installer and then connects it, with no second click."""
    from fastapi.testclient import TestClient

    from agentoodle.api.routes import desktop
    from agentoodle.db import SessionLocal
    from agentoodle.integrations.mcp_bridge import TOGGLES_KEY
    from agentoodle.main import app
    from agentoodle.models import PlatformSetting, PluginInstall

    marker = tmp_path / "installed"
    script = tmp_path / "fake_install.py"
    script.write_text(f"import pathlib; pathlib.Path(r'{marker}').write_text('x'); print('cua-driver installed')")
    monkeypatch.setenv("CUA_INSTALL_COMMAND", json.dumps([sys.executable, str(script)]))
    monkeypatch.setattr(desktop.job, "log_path", tmp_path / "cua-install.log")
    monkeypatch.setattr(desktop, "locate_driver", lambda: sys.executable if marker.exists() else None)
    from agentoodle import cua_setup
    monkeypatch.setattr(cua_setup, "locate_driver", lambda: sys.executable if marker.exists() else None)
    from agentoodle.config import get_settings
    monkeypatch.setattr(get_settings(), "desktop_host_url", "")  # native mode (a developer .env may point at a host helper)
    monkeypatch.setattr(get_settings(), "desktop_backend", "cua")  # explicitly test legacy CUA installer flow
    from agentoodle.integrations.mcp_bridge import mcp_bridge
    monkeypatch.setattr(mcp_bridge, "env_servers", {k: v for k, v in mcp_bridge.env_servers.items() if k != "cua"})
    monkeypatch.setattr(mcp_bridge, "servers", {k: v for k, v in mcp_bridge.servers.items() if k != "cua"})
    client = TestClient(app)
    assert client.post("/api/v1/desktop/cua/enable").status_code == 202
    for _ in range(100):
        if desktop.job.state != "running":
            break
        time.sleep(0.1)
    assert desktop.job.state == "succeeded", desktop.job.tail()
    with SessionLocal() as db:
        assert db.get(PlatformSetting, TOGGLES_KEY).value.get("cua") is True
        assert db.query(PluginInstall).filter_by(name="cua").one().config["args"] == ["mcp"]
    assert client.post("/api/v1/desktop/cua/disable").json()["cua"]["enabled"] is False


def test_installer_does_not_touch_other_agent_apps():
    from agentoodle.api.routes import desktop

    for cmd in desktop.INSTALL_SOURCES.values():
        assert "-NoConnect" in cmd or "--no-connect" in cmd
    assert "-NoAutoStart" in desktop.INSTALL_SOURCES["Windows"]


def test_desktop_host_helper_requires_token_and_reports_status(monkeypatch):
    from starlette.testclient import TestClient

    from agentoodle import desktop_host

    monkeypatch.setattr(desktop_host, "locate_driver", lambda: None)
    token = "t" * 32
    with TestClient(desktop_host.build_app(token)) as client:
        assert client.get("/status").status_code == 401
        assert client.get("/status", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert client.post("/mcp/", json={}).status_code == 401
        status = client.get("/status", headers={"Authorization": f"Bearer {token}"}).json()
        assert status["cua"]["installed"] is False and "-NoConnect" in (status["cua"]["install_command"] or "-NoConnect")


def test_docker_mode_points_cua_at_host_helper(monkeypatch):
    from agentoodle.config import get_settings
    from agentoodle.integrations.mcp_bridge import MCPBridge

    monkeypatch.setattr(get_settings(), "desktop_host_url", "http://host.docker.internal:8765")
    monkeypatch.setattr(get_settings(), "desktop_host_token", "x" * 32)
    cfg = MCPBridge().servers["cua"]
    assert cfg["transport"] == "http" and cfg["url"] == "http://host.docker.internal:8765/mcp/"
    assert cfg["headers"]["Authorization"] == "Bearer " + "x" * 32


def test_windows_mcp_commands_run_elsewhere(monkeypatch):
    from agentoodle.integrations import mcp_bridge

    monkeypatch.setattr(os, "name", "posix")
    command, args = mcp_bridge.portable_command("cmd", ["/c", "uvx", "some-server", "--flag"])
    assert command == "uvx" and args == ["some-server", "--flag"]


def test_omni_desktop_default_backend_in_bridge_and_host(monkeypatch):
    from starlette.testclient import TestClient

    from agentoodle import desktop_host
    from agentoodle.config import get_settings
    from agentoodle.integrations.mcp_bridge import MCPBridge

    monkeypatch.setattr(get_settings(), "desktop_host_url", "")
    monkeypatch.setattr(get_settings(), "desktop_backend", "omni")
    cfg = MCPBridge().servers["cua"]
    assert cfg["transport"] == "stdio" and cfg["args"] == ["-m", "agentoodle.mcp_servers.omni_desktop"]

    monkeypatch.delenv("DESKTOP_BACKEND", raising=False)
    token = "o" * 32
    with TestClient(desktop_host.build_app(token)) as client:
        st = client.get("/status", headers={"Authorization": f"Bearer {token}"}).json()
        assert st["backend"] == "omni"
        assert st["omni_desktop"]["installed"] is True
        assert st["omni_desktop"]["path"] == "agentoodle.mcp_servers.omni_desktop"


def test_omni_desktop_helpers_and_mcp_server():
    from agentoodle.mcp_servers import omni_desktop
    from agentoodle.omni_desktop.base import SnapshotStore, UIElement, format_tree_markdown, interpolate_points
    from agentoodle.omni_desktop.keys import parse_hotkey

    assert parse_hotkey("Ctrl+Shift+T") == ["ctrl", "shift", "t"]
    pts = interpolate_points([(0, 0), (10, 0)], step_px=5)
    assert pts[0] == (0, 0) and pts[-1] == (10, 0) and len(pts) >= 3

    store = SnapshotStore()
    el = UIElement(element_index=3, role="Button", name="Save", x=10, y=20, width=80, height=30)
    sid = store.save(1234, 567, [el], title="Test")
    snap, resolved = store.resolve(f"{sid}:3")
    assert snap and snap["window_id"] == 1234 and resolved and resolved.center == (50, 35)
    assert '[3] Button "Save"' in format_tree_markdown([el])

    srv = omni_desktop.build_server()
    assert srv is not None

    from agentoodle.omni_desktop.apps import resolve_app
    assert "paint" in resolve_app("paint", system="Windows").lower()
    assert resolve_app("calculator", system="Darwin") == "Calculator"
    assert resolve_app("files", system="Darwin") == "Finder"
    assert resolve_app("edge", system="Darwin") == "Microsoft Edge"
    assert resolve_app("firefox", system="Linux") in {"firefox", "/usr/bin/firefox"} or "firefox" in resolve_app("firefox", system="Linux").lower()


def test_desktop_loop_unwraps_fastmcp_structured_content():
    from agentoodle.orchestration.desktop_loop import _sc

    wrapped = {
        "structured_content": {
            "result": [
                {"type": "text", "text": '{"ok": true, "frame_scale": 0.729167, "screenshot_width": 1400}'},
                {"type": "image", "data": "abc"},
            ]
        }
    }
    parsed = _sc(wrapped)
    assert parsed["ok"] is True
    assert parsed["frame_scale"] == 0.729167
    assert parsed["screenshot_width"] == 1400


def test_omni_desktop_execute_batch_and_wait(monkeypatch):
    import asyncio
    import base64
    from agentoodle.hitl.controller import is_high_risk
    from agentoodle.mcp_servers import omni_desktop
    from agentoodle.omni_desktop.base import WindowInfo

    calls = []

    class FakeDriver:
        platform_name = "Darwin"

        def list_windows(self):
            return [WindowInfo(window_id=99, pid=123, title="Preview", app_name="Preview", is_on_screen=True, x=0, y=0, width=1000, height=700)]

        def focus_window(self, window_id=0, title="", pid=0):
            calls.append(("focus", window_id, title))
            return self.list_windows()[0]

        def set_window_frame(self, window_id=0, title="", pid=0, **kw):
            calls.append(("frame", kw.get("state")))
            return self.list_windows()[0]

        def in_the_way(self, window_id, x=None, y=None):
            return ""

        def element_at(self, x, y):
            return ""

        def click(self, x, y, button="left", clicks=1):
            calls.append(("click", x, y, button, clicks))

        def move_mouse(self, x, y):
            calls.append(("move", x, y))

        def drag_path(self, points, **kw):
            calls.append(("drag_path", len(points)))
            return {"ok": True, "points": len(points)}

        def hotkey(self, keys):
            calls.append(("hotkey", keys))

        def press_key(self, key, modifiers=None):
            calls.append(("press_key", key, modifiers))

        def type_text(self, text):
            calls.append(("type_text", text))

        def clipboard_write_image(self, png_bytes):
            calls.append(("clip_img", len(png_bytes)))

    monkeypatch.setattr(omni_desktop, "get_driver", lambda: FakeDriver())
    srv = omni_desktop.build_server()
    tools = {t.name for t in asyncio.run(srv.list_tools())}
    assert {"execute_batch", "wait_for_window"} <= tools
    assert "draw_canvas_image" not in tools  # keep strictly generic OS primitives

    # HITL safety check: batch requires approval, wait/backend_info are read-only
    assert is_high_risk("mcp__cua__execute_batch") is True
    assert is_high_risk("mcp__cua__wait_for_window") is False
    assert is_high_risk("mcp__cua__get_backend_info") is False

    # Run execute_batch (verifies 'mod' resolves to 'cmd' on macOS!)
    res = asyncio.run(srv.call_tool("execute_batch", {"actions": [
        {"action": "wait_for_window", "title": "Preview", "timeout_s": 2},
        {"action": "focus", "title": "Preview"},
        {"action": "maximize"},
        {"action": "drag_path", "points": [[10, 10], [50, 50]]},
        {"action": "set_clipboard_image_base64", "png_base64": base64.b64encode(b"fake-png").decode()},
        {"action": "hotkey", "keys": ["mod", "v"]},
    ]}))
    import json
    content = res[0] if isinstance(res, tuple) else res
    payload = res[1] if isinstance(res, tuple) and isinstance(res[1], dict) else json.loads(content[0].text)
    assert payload["ok"] is True and payload["completed"] == 6
    assert ("hotkey", ["cmd", "v"]) in calls
    assert ("clip_img", 8) in calls


def test_desktop_loop_attach_coords_and_batch_schema():
    from agentoodle.orchestration.desktop_loop import ACTIONS, attach_coords, plan_schema

    tree = '- [25] Button "Fill"\n- (area 112) Group "Canvas"'
    frames = {"25": (356.0, 91.0, 40.0, 40.0), "112": (384.0, 270.0, 1152.0, 648.0)}
    enriched = attach_coords(tree, frames)
    assert '@376,111' in enriched
    assert '@960,594 rect=(384,270,1152x648)' in enriched

    schema = plan_schema(ACTIONS)
    batch_variant = next(
        s for s in schema["properties"]["actions"]["items"]["anyOf"]
        if s["properties"]["action"]["enum"] == ["batch"]
    )
    assert batch_variant["properties"]["args"]["properties"]["actions"]["items"]["type"] == "object"


def test_unreachable_http_server_does_not_break_refresh():
    import asyncio

    from agentoodle.integrations.mcp_bridge import MCPBridge

    async def run():
        bridge = MCPBridge()
        bridge.servers = {"remote": {"transport": "http", "url": "http://127.0.0.1:9/mcp/"}}
        count = await bridge.refresh()
        await bridge.close()
        return count, bridge.external_tools

    count, tools = asyncio.run(run())
    assert count == 0 and "not reachable" in tools["__error__remote"]["error"]
