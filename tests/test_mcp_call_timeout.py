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


def test_a_program_is_given_the_time_it_was_promised():
    assert call_timeout("run_python", "python", {"timeout_seconds": 500}) > 500 and call_timeout("run_python", "python", {}) == 180


def test_two_programs_run_beside_each_other_and_each_knows_its_own_files(tmp_path, monkeypatch):
    """Helpers that calculated at the same time had waited for one another (2027-01-01)."""
    import asyncio
    import json
    import sys
    import time
    from pathlib import Path

    from agentoodle.mcp_servers import python_sandbox

    monkeypatch.setattr(python_sandbox, "ensure_sandbox", lambda root, packages: Path(sys.executable))
    server = python_sandbox.build_server(tmp_path / "w", tmp_path / "s", "")

    async def both():
        calls = [server.call_tool("run_python", {"code": f"import time; time.sleep(3); open('{n}.txt', 'w').write('x')"}) for n in ("one", "two")]
        return await asyncio.gather(*calls)
    began = time.monotonic()
    said = asyncio.run(both())
    assert time.monotonic() - began < 5.5
    text = [json.dumps(s, default=str) for s in said]
    assert all('\\"ok\\": true' in t for t in text) and "one.txt" in text[0] and "two.txt" not in text[0] and "one.txt" not in text[1]
