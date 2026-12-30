"""Contracts for Browser-First (CDP/Playwright) routing and lean get_window_state defaults."""
from __future__ import annotations

import inspect
from pathlib import Path

from agentoodle.core import loop, tools
from agentoodle.tools import ten
from agentoodle.web import browser_controller


def test_browser_controller_has_no_legacy_cdp_port_default():
    bc = browser_controller.BrowserController()
    assert not hasattr(bc, "cdp_url")
    assert browser_controller.host_matches("https://www.blinkit.com/account", ["blinkit.com"])
    assert browser_controller.is_simple_navigation_goal("open blinkit.com") is True
    assert browser_controller.is_simple_navigation_goal("open blinkit and click account") is False


def test_open_app_prevents_second_browser_window():
    src = Path("src/agentoodle/mcp_servers/local_files.py").read_text(encoding="utf-8")
    assert "second separate browser window" in src
    assert 'screen_act(action=\\"read_text\\")' in src


def test_omni_desktop_window_state_defaults_lean():
    src = Path("src/agentoodle/mcp_servers/omni_desktop.py").read_text(encoding="utf-8")
    assert "include_screenshot: bool = False" in src
    assert "max_elements: int = 400" in src
    assert 'tree_format: str = "markdown"' in src
    assert "ruler: bool = False" in src


def test_loop_and_tools_browser_first_and_lean_window_state():
    assert "browser_navigate" in loop.HOW
    assert "two browsers" in loop.HOW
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
