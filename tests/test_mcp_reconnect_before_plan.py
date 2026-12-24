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


@pytest.mark.asyncio
async def test_a_step_waits_for_the_apps_it_works_with(monkeypatch):
    b, _ = _bridge(monkeypatch, fails=0)
    now = {"t": 1000.0}

    async def pause(seconds):
        now["t"] += seconds
        if now["t"] >= 1060:
            b.external_tools.pop("__error__desk", None)                 # the helper answers after a minute

    monkeypatch.setattr("agentoodle.integrations.mcp_bridge.asyncio.sleep", pause)
    monkeypatch.setattr("agentoodle.integrations.mcp_bridge.time.monotonic", lambda: now["t"])
    assert b.offline(["mcp__desk__files", "web"]) == ["desk"] and b.offline(["web", "mcp__off__x"]) == []
    assert await b.wait_for(["web", "mcp__off__x"]) == [] and now["t"] == 1000      # nothing to wait for, also not for one switched off
    assert await b.wait_for(["mcp__desk__files"]) == [] and 1060 <= now["t"] < 1070


@pytest.mark.asyncio
async def test_an_app_that_stays_away_holds_up_only_once(monkeypatch):
    b, _ = _bridge(monkeypatch, fails=0)
    now = {"t": 1000.0}

    async def pause(seconds):
        now["t"] += seconds

    monkeypatch.setattr("agentoodle.integrations.mcp_bridge.asyncio.sleep", pause)
    monkeypatch.setattr("agentoodle.integrations.mcp_bridge.time.monotonic", lambda: now["t"])
    assert await b.wait_for(["mcp__desk__files"]) == ["desk"] and 1240 <= now["t"] < 1250
    before = now["t"]
    assert await b.wait_for(["mcp__desk__files"]) == ["desk"] and now["t"] == before
