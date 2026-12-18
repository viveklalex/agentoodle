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
