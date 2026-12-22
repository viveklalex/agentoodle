"""A switched-on server that is still reconnecting must not look switched off to the planner."""
import pytest

from agentoodle.integrations.mcp_bridge import MCPBridge, MCPBridgeError


def _bridge(monkeypatch, fails: int):
    b = MCPBridge()
    b.servers = {"desk": {}, "off": {}}
    b.disabled_servers = {"off"}
    b.external_tools = {"__error__desk": {"error": "down"}, "__error__off": {"error": "x"}}
    tries = []

    async def resume(name):
        tries.append(name)
        if len(tries) <= fails:
            raise MCPBridgeError("still down")
        b.external_tools.pop(f"__error__{name}")

    async def no_sleep(_):
        return None

    monkeypatch.setattr(b, "resume_server", resume)
    monkeypatch.setattr("agentoodle.integrations.mcp_bridge.asyncio.sleep", no_sleep)
    return b, tries


@pytest.mark.asyncio
async def test_soon_after_start_it_keeps_trying(monkeypatch):
    b, tries = _bridge(monkeypatch, fails=2)
    assert await b.reconnect_failed() == ["desk"] and tries == ["desk"] * 3      # never the switched-off one


@pytest.mark.asyncio
async def test_later_a_dead_server_costs_one_try(monkeypatch):
    b, tries = _bridge(monkeypatch, fails=99)
    b._started -= 1000
    assert await b.reconnect_failed() == [] and tries == ["desk"]
