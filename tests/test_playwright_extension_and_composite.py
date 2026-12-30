"""Tests for official Playwright MCP --extension mode, browser_hint on browser_navigate, and composite browser_run."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from agentoodle import desktop_host
from agentoodle.core import loop
from agentoodle.tools import ten
from agentoodle.web.browser_controller import BrowserController


def _spec(name: str):
    return {"type": "function", "function": {"name": name, "description": name, "parameters": {"type": "object", "properties": {}}}}


def test_desktop_host_browser_extension_mode(monkeypatch):
    monkeypatch.setenv("DESKTOP_HOST_BROWSER_EXTENSION", "true")
    assert desktop_host.browser_extension_mode() is True
    params = desktop_host.browser_params()
    assert "--extension" in params.args
    assert "--isolated" not in params.args
    assert "--headless" not in params.args

    monkeypatch.setenv("DESKTOP_HOST_BROWSER_EXTENSION", "")
    monkeypatch.setenv("PLAYWRIGHT_MCP_EXTENSION_TOKEN", "dummy-test-token")
    monkeypatch.setattr(desktop_host, "_env_value", lambda _k: "")
    assert desktop_host.browser_extension_mode() is True

    monkeypatch.setenv("PLAYWRIGHT_MCP_EXTENSION_TOKEN", "")
    assert desktop_host.browser_extension_mode() is False
    params_iso = desktop_host.browser_params()
    assert "--isolated" in params_iso.args


def test_ten_groups_prefers_cli_by_default_and_mcp_when_selected(monkeypatch):
    specs = [
        _spec("mcp__playwright__browser_navigate"),
        _spec("mcp__playwright__browser_snapshot"),
        _spec("mcp__computer_files__browser_navigate"),
        _spec("mcp__computer_files__browser_snapshot"),
        _spec("mcp__computer_files__browser_find"),
        _spec("mcp__computer_files__browser_eval"),
        _spec("mcp__computer_files__browser_run"),
    ]
    # Default backend is unified @playwright/cli (even in extension mode).
    monkeypatch.delenv("AGENTOODLE_BROWSER_BACKEND", raising=False)
    monkeypatch.setenv("DESKTOP_HOST_BROWSER_EXTENSION", "true")
    names_cli = [s["function"]["name"] for s in ten.groups(specs)["browser"]]
    assert "mcp__computer_files__browser_navigate" in names_cli
    assert "mcp__computer_files__browser_find" in names_cli
    assert "mcp__computer_files__browser_eval" in names_cli
    assert "mcp__computer_files__browser_run" in names_cli
    assert "mcp__playwright__browser_navigate" not in names_cli

    # Explicit AGENTOODLE_BROWSER_BACKEND=mcp keeps mcp__playwright__* + composite browser_run.
    monkeypatch.setenv("AGENTOODLE_BROWSER_BACKEND", "mcp")
    names_mcp = [s["function"]["name"] for s in ten.groups(specs)["browser"]]
    assert "mcp__playwright__browser_navigate" in names_mcp
    assert "mcp__computer_files__browser_run" in names_mcp
    assert "mcp__computer_files__browser_navigate" not in names_mcp


def test_browser_run_composite_executes_multiple_steps_in_one_call():
    bc = BrowserController(engine="chromium", channel="msedge")
    bc.open_url = AsyncMock(return_value={"ok": True, "url": "https://example.com", "title": "Example"})
    bc.type_text = AsyncMock(return_value={"ok": True})
    bc.click = AsyncMock(return_value={"ok": True})
    bc.snapshot = AsyncMock(return_value={"ok": True, "snapshot": '[e1] button "Search"'})
    bc.page_info = AsyncMock(return_value={"ok": True, "url": "https://example.com/results", "title": "Results"})

    res = asyncio.run(
        bc.run_steps(
            [
                {"op": "goto", "url": "https://example.com"},
                {"op": "fill", "target": "search", "text": "blinkit", "submit": True},
                {"op": "click", "target": "e1"},
                {"op": "snapshot", "max_nodes": 50},
            ],
            browser_hint="edge",
        )
    )
    assert res["ok"] is True
    assert len(res["steps"]) == 4
    bc.open_url.assert_awaited_once_with("https://example.com", browser_hint="edge")
    assert '[e1] button "Search"' in res["snapshot"]


def test_browser_run_and_browser_param_exposed():
    lf = Path("src/agentoodle/mcp_servers/local_files.py").read_text(encoding="utf-8")
    assert 'async def browser_navigate(url: str, browser: str = "")' in lf
    assert "async def browser_run(" in lf
    assert "browser_run" in loop.HOW
    assert "--extension" in Path("src/agentoodle/plugins/catalog.py").read_text(encoding="utf-8")
