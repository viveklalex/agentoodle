"""One silent helper never holds up the app, and background commands never show a console window."""
import asyncio
import subprocess
import sys
from types import SimpleNamespace

import anyio
import pytest

from agentoodle.integrations.mcp_bridge import MCPBridge


def test_a_silent_server_does_not_hold_up_the_others(monkeypatch):
    monkeypatch.setenv("MCP_CONNECT_TIMEOUT_SECONDS", "0.2")
    bridge = MCPBridge()
    bridge.servers = {"silent": {}, "good": {}}
    bridge.disabled_servers = set()
    monkeypatch.setattr(bridge, "_installed_from_db", lambda: None)
    monkeypatch.setattr(bridge, "_apply_toggle_defaults", lambda: None)

    async def connect(name, config):
        async def list_tools():
            if name == "silent":
                await asyncio.sleep(60)
            return SimpleNamespace(tools=[SimpleNamespace(name="t", description="d", inputSchema=None)])
        bridge._sessions[name] = SimpleNamespace(list_tools=list_tools)
        return bridge._sessions[name]

    monkeypatch.setattr(bridge, "_connect", connect)
    assert asyncio.run(asyncio.wait_for(bridge.refresh(), 5)) == 1
    assert "did not answer" in bridge.external_tools["__error__silent"]["error"]
    assert "silent" not in bridge._sessions and "mcp__good__t" in bridge.external_tools


def test_the_desktop_helper_restarts_a_silent_server(monkeypatch):
    dh = pytest.importorskip("agentoodle.desktop_host")
    monkeypatch.setattr(dh, "ANSWER_SECONDS", 0.2)
    starts = []

    class Session:
        def __init__(self, *a): self.n = len(starts)
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def initialize(self): starts.append(1)
        async def list_tools(self):
            if self.n == 0:
                await anyio.sleep(60)
            return "tools"

    class Client:
        async def __aenter__(self): return None, None
        async def __aexit__(self, *a): return False

    monkeypatch.setattr(dh, "stdio_client", lambda params: Client())
    monkeypatch.setattr(dh, "ClientSession", Session)

    async def go():
        up = dh.Upstream(lambda: None)
        async with anyio.create_task_group() as tg:
            tg.start_soon(up.run)
            with anyio.fail_after(5):
                assert await up.tools() == "tools"
            tg.cancel_scope.cancel()
    anyio.run(go)
    assert len(starts) == 2


def test_an_update_reaches_the_tools_on_the_pc_although_a_call_hangs(monkeypatch):
    """A call that never came back kept yesterday's file tool alive, and every agent read files with its old limit (2026-12-25)."""
    dh = pytest.importorskip("agentoodle.desktop_host")
    starts, ended, free = [], [], anyio.Event

    class Session:
        def __init__(self, *a): self.n = len(starts)
        async def __aenter__(self): return self
        async def __aexit__(self, *a):
            ended.append(self.n)
            return False
        async def initialize(self): starts.append(1)
        async def call_tool(self, tool, args):
            if tool == "hang":
                await let_go.wait()
            return self.n

    class Client:
        async def __aenter__(self): return None, None
        async def __aexit__(self, *a): return False

    monkeypatch.setattr(dh, "stdio_client", lambda params: Client())
    monkeypatch.setattr(dh, "ClientSession", Session)

    async def go():
        global let_go
        let_go, got = free(), []
        up = dh.Upstream(lambda: None, own=True)

        async def hang():
            got.append(await up.call("hang", {}))
        async with anyio.create_task_group() as tg:
            tg.start_soon(up.run)
            with anyio.fail_after(5):
                assert await up.call("read", {}) == 0
                tg.start_soon(hang)
                await anyio.sleep(0.05)
                up.code = 1.0                                     # the code is newer than the running server
                assert await up.call("read", {}) == 1 and not ended        # the new one answers, the old one still works
                let_go.set()
                await anyio.sleep(0.05)
                assert got == [0] and ended == [0]                # it finished its call and went
                assert await up.call("read", {}) == 1 and len(starts) == 2
            tg.cancel_scope.cancel()
    anyio.run(go)


@pytest.mark.skipif(sys.platform != "win32", reason="console windows exist on Windows only")
def test_background_commands_have_no_console_window(monkeypatch):
    seen = []
    real = subprocess._winapi.CreateProcess

    def spy(*args):
        seen.append(args[5])
        return real(*args)

    monkeypatch.setattr(subprocess._winapi, "CreateProcess", spy)
    subprocess.run(["cmd", "/c", "exit 0"], capture_output=True)
    subprocess.Popen(["cmd", "/c", "exit 0"], creationflags=subprocess.CREATE_NEW_PROCESS_GROUP).wait()
    assert len(seen) == 2 and all(f & subprocess.CREATE_NO_WINDOW for f in seen)
    assert seen[1] & subprocess.CREATE_NEW_PROCESS_GROUP


def test_a_broken_connection_never_cancels_the_app(monkeypatch):
    """The MCP client cancels the task that opened a connection when it breaks: that must not be the worker's own task."""
    bridge = MCPBridge()
    broke = {}

    async def enter(stack, name, config):
        me = asyncio.current_task()
        broke["cut"] = me.cancel
        return SimpleNamespace(name="session")

    monkeypatch.setattr(bridge, "_enter", enter)

    async def main():
        await bridge._connect("x", {})
        assert "x" in bridge._sessions
        broke["cut"]()
        await asyncio.sleep(0.05)
        assert "x" not in bridge._sessions and "x" not in bridge._owners      # the next call opens a new one
        await bridge._connect("x", {})
        await bridge.close()
        assert not bridge._owners
        return "still running"

    assert asyncio.run(main()) == "still running"


def test_a_failed_connection_reports_its_reason(monkeypatch):
    bridge = MCPBridge()

    async def enter(stack, name, config):
        raise ValueError("no such server")

    monkeypatch.setattr(bridge, "_enter", enter)
    with pytest.raises(ValueError, match="no such server"):
        asyncio.run(bridge._connect("x", {}))


def test_a_desktop_action_that_hangs_is_noticed_soon():
    from agentoodle.integrations.mcp_bridge import call_timeout
    assert call_timeout("click", "cua") <= 60 < call_timeout("click", "other")


def test_the_embedding_server_comes_back_with_the_helper(monkeypatch):
    from agentoodle import desktop_host

    started = []
    monkeypatch.setattr(desktop_host, "SYSTEM", "Windows")
    monkeypatch.setattr(desktop_host.subprocess, "Popen", lambda args, **kw: started.append(args))
    monkeypatch.setattr(desktop_host, "_env_value", lambda name: "")
    assert not desktop_host.start_embedding_server() and not started              # nothing set up: nothing started
    monkeypatch.setattr(desktop_host, "_env_value", lambda name: "x.gguf")
    monkeypatch.setattr(desktop_host.Path, "is_file", lambda self: True)
    assert desktop_host.start_embedding_server() and started[0][-1].endswith("embed-server.ps1")
