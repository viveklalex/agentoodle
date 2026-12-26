"""A tool call whose reply never comes fails after the limit (and drops the session) instead of hanging the job."""
import asyncio
from collections import Counter

from agentoodle.integrations import mcp_bridge
from agentoodle.integrations.mcp_bridge import call_timeout


class _Stuck:
    async def call_tool(self, name, arguments):
        await asyncio.sleep(3600)


def test_stuck_call_times_out(monkeypatch):
    monkeypatch.setenv("MCP_CALL_TIMEOUT_SECONDS", "0.2")
    bridge = mcp_bridge.MCPBridge.__new__(mcp_bridge.MCPBridge)
    bridge.external_tools = {"mcp__x__list": {"server": "x", "remote_name": "list", "config": {}}}
    bridge.disabled_servers = set()
    bridge._sessions, bridge._owners, bridge._asked, bridge._used = {"x": _Stuck()}, {}, Counter(), {}
    out = asyncio.run(bridge.call("mcp__x__list", {}))
    assert out["ok"] is False and "did not answer" in out["error"]
    assert "x" not in bridge._sessions


def test_commands_get_longer(monkeypatch):
    monkeypatch.setenv("MCP_CALL_TIMEOUT_SECONDS", "180")
    assert call_timeout("run_command") > call_timeout("list_windows") == 180
