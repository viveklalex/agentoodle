"""Tests for the default @playwright/cli browser engine (`agentoodle.web.pw_cli`)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

from agentoodle.tools import ten
from agentoodle.web import pw_cli


def test_build_command_and_channel_resolution(monkeypatch):
    monkeypatch.delenv("DESKTOP_HOST_BROWSER", raising=False)
    monkeypatch.delenv("AGENTOODLE_BROWSER_CHANNEL", raising=False)
    assert pw_cli.resolve_channel("edge") == "msedge"
    assert pw_cli.resolve_channel("Microsoft Edge") == "msedge"
    assert pw_cli.resolve_channel("chrome") == "chrome"
    assert pw_cli.resolve_channel("firefox") == "firefox"
    assert pw_cli.resolve_channel("safari") == "webkit"

    cmd = pw_cli._build_command("playwright-cli", ["attach", "--extension=msedge"], session="agentoodle", as_json=True)
    assert cmd == ["playwright-cli", "-s=agentoodle", "attach", "--extension=msedge", "--json"]
    assert pw_cli._normalize_ref_target('[e12] button "Account"') == "e12"


def test_extension_mode_refuses_silent_fallback_when_extension_missing(monkeypatch):
    monkeypatch.setenv("DESKTOP_HOST_BROWSER_EXTENSION", "true")
    cli = pw_cli.PlaywrightCLI(session="test-sess")
    cli.list_all = AsyncMock(
        return_value={
            "ok": True,
            "browsers": [],
            "channelSessions": [
                {"channel": "msedge", "profiles": [{"dirName": "Default", "name": "User", "extensionInstalled": False}]},
            ],
        }
    )
    cli._exec = AsyncMock()
    res = asyncio.run(cli.ensure_session(browser_hint="edge"))
    assert res["ok"] is False
    assert res["needs_extension"] is True
    assert "Microsoft Edge" in res["error"]
    assert "Playwright Extension" in res["error"]
    cli._exec.assert_not_awaited()


def test_extension_mode_attaches_with_extension_flag_when_installed(monkeypatch):
    monkeypatch.setenv("DESKTOP_HOST_BROWSER_EXTENSION", "true")
    cli = pw_cli.PlaywrightCLI(session="test-sess")
    cli.list_all = AsyncMock(
        return_value={
            "ok": True,
            "browsers": [],
            "channelSessions": [
                {"channel": "msedge", "profiles": [{"dirName": "Default", "name": "User", "extensionInstalled": True}]},
            ],
        }
    )
    cli._exec = AsyncMock(return_value={"ok": True, "stdout": "attached"})
    res = asyncio.run(cli.ensure_session(browser_hint="edge"))
    assert res["ok"] is True
    assert res["mode"] == "extension"
    assert res["driver"] == "playwright-cli+extension"
    cli._exec.assert_awaited_once()
    call_args = cli._exec.await_args.args[0]
    assert call_args == ["attach", "--extension=msedge", "--session-color=blue"]


def test_composite_run_steps_supports_find_and_eval(monkeypatch):
    monkeypatch.setenv("DESKTOP_HOST_BROWSER_EXTENSION", "true")
    cli = pw_cli.PlaywrightCLI(session="test-sess")
    cli.goto = AsyncMock(return_value={"ok": True, "url": "https://blinkit.com", "title": "Blinkit"})
    cli.find = AsyncMock(return_value={"ok": True, "matches": '- button "Account" [ref=e5]'})
    cli.click = AsyncMock(return_value={"ok": True, "url": "https://blinkit.com/account", "title": "Account"})
    cli.eval_js = AsyncMock(return_value={"ok": True, "result": "Order #123 - ₹482"})

    res = asyncio.run(
        cli.run_steps(
            [
                {"op": "goto", "url": "https://blinkit.com"},
                {"op": "find", "text": "Account"},
                {"op": "click", "target": "e5"},
                {"op": "eval", "js": "() => document.body.innerText"},
            ],
            browser_hint="edge",
        )
    )
    assert res["ok"] is True
    assert len(res["steps"]) == 4
    assert "Account" in res["matches"]
    assert "₹482" in res["text"]


def test_isolated_mode_opens_persistent_browser(monkeypatch):
    monkeypatch.setenv("DESKTOP_HOST_BROWSER_EXTENSION", "false")
    monkeypatch.delenv("PLAYWRIGHT_MCP_EXTENSION_TOKEN", raising=False)
    cli = pw_cli.PlaywrightCLI(session="test-iso")
    cli.list_all = AsyncMock(return_value={"ok": True, "browsers": [], "channelSessions": []})
    cli._exec = AsyncMock(return_value={"ok": True, "stdout": "Page URL: https://example.com\nPage Title: Example"})
    res = asyncio.run(cli.ensure_session(browser_hint="chrome", initial_url="https://example.com"))
    assert res["ok"] is True
    assert res["mode"] == "isolated"
    assert res["url"] == "https://example.com"
    assert cli._exec.await_args.args[0][:4] == ["open", "https://example.com", "--browser", "chrome"]


def test_tools_exposed_and_no_legacy_cdp_in_src():
    assert ten.of("mcp__computer_files__browser_find") == "browser"
    assert ten.of("mcp__computer_files__browser_eval") == "browser"
    lf = Path("src/agentoodle/mcp_servers/local_files.py").read_text(encoding="utf-8")
    assert "async def browser_find(" in lf
    assert "async def browser_eval(" in lf
    bc = Path("src/agentoodle/web/browser_controller.py").read_text(encoding="utf-8")
    assert "cdp_fallback" not in bc
    assert "9222" not in bc
