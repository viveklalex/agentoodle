"""Contracts for Browser-First (CDP/Playwright) routing and lean get_window_state defaults."""
from __future__ import annotations

import inspect
from pathlib import Path

from agentoodle.core import loop, tools
from agentoodle.tools import ten
from agentoodle.web import browser_controller, cdp_browser


def test_browser_controller_defaults_to_cdp_auto_attach(monkeypatch):
    monkeypatch.delenv("AGENTOODLE_CDP_URL", raising=False)
    bc = browser_controller.BrowserController()
    assert bc.cdp_url == cdp_browser.cdp_base_url()
    assert "9222" in bc.cdp_url


def test_open_app_no_longer_blocks_browser_navigate():
    src = Path("src/agentoodle/mcp_servers/local_files.py").read_text(encoding="utf-8")
    assert "Do NOT also call browser_navigate" not in src
    assert "browser_snapshot" in src
    assert "Playwright/CDP" in src


def test_omni_desktop_window_state_defaults_lean():
    src = Path("src/agentoodle/mcp_servers/omni_desktop.py").read_text(encoding="utf-8")
    assert "include_screenshot: bool = False" in src
    assert "max_elements: int = 400" in src
    assert 'tree_format: str = "markdown"' in src
    assert "ruler: bool = False" in src


def test_loop_and_tools_browser_first_and_lean_window_state():
    assert "browser_navigate" in loop.HOW
    assert "Playwright/CDP" in loop.HOW
    assert "include_screenshot=false" in loop.HOW
    assert "FIRST" in ten.TEN["browser"]
    fn = tools.SCREEN_ACT["function"]
    props = fn["parameters"]["properties"]
    assert "max_elements" in props
    assert "tree_format" in props
    assert "default false" in props["include_screenshot"]["description"]
    assert "default false" in props["ruler"]["description"]
    src = inspect.getsource(loop.Loop)
    assert 'args.get("include_screenshot", False)' in src
    assert 'args.get("ruler", False)' in src
