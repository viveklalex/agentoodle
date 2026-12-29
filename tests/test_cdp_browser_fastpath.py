"""Tests for the zero-dependency external Edge/Chrome CDP fast path."""
from __future__ import annotations

import asyncio
from pathlib import Path

from agentoodle.config import Settings
from agentoodle.orchestration import desktop_loop
from agentoodle.web import cdp_browser


def test_build_browser_launch_args_persistent_visible(tmp_path: Path):
    args = cdp_browser.build_browser_launch_args(
        "https://blinkit.com/account/orders",
        port=9333,
        profile_dir=str(tmp_path / "EdgeProfile"),
        browser="msedge",
    )
    assert "--remote-debugging-port=9333" in args
    assert f"--user-data-dir={tmp_path / 'EdgeProfile'}" in args
    assert "--no-first-run" in args
    assert "--headless" not in args
    assert args[-1] == "https://blinkit.com/account/orders"
    assert (tmp_path / "EdgeProfile").is_dir()


def test_host_matching_and_simple_nav_goal():
    assert cdp_browser.host_matches("https://www.blinkit.com/account/orders", ["blinkit.com"]) is True
    assert cdp_browser.host_matches("https://sub.blinkit.com/x", ["https://blinkit.com"]) is True
    assert cdp_browser.host_matches("https://notblinkit.com", ["blinkit.com"]) is False

    assert cdp_browser.is_simple_navigation_goal("open blinkit.com") is True
    assert cdp_browser.is_simple_navigation_goal("Please go to https://blinkit.com/account/orders") is True
    assert cdp_browser.is_simple_navigation_goal("open blinkit then click account and my order") is False
    assert cdp_browser.is_simple_navigation_goal("open blinkit and buy milk") is False


def test_format_ax_snapshot_compacts_to_interactive_refs():
    nodes = [
        {"ignored": True, "role": {"value": "button"}, "name": {"value": "Hidden"}},
        {"role": {"value": "generic"}, "name": {"value": "Wrapper"}},
        {"role": {"value": "button"}, "name": {"value": "Account"}, "backendDOMNodeId": 101},
        {"role": {"value": "link"}, "name": {"value": "My Orders"}, "backendDOMNodeId": 202},
        {"role": {"value": "searchbox"}, "name": {"value": ""}, "backendDOMNodeId": 303},
    ]
    text, refs = cdp_browser.format_ax_snapshot(
        nodes, url="https://blinkit.com/", title="Blinkit", max_nodes=10
    )
    assert "URL: https://blinkit.com/" in text
    assert 'Title: Blinkit' in text
    assert '[e1] button "Account"' in text
    assert '[e2] link "My Orders"' in text
    assert "[e3] searchbox" in text
    assert "Hidden" not in text
    assert "Wrapper" not in text
    assert refs == {"e1": 101, "e2": 202, "e3": 303}


def test_desktop_loop_launch_and_judge_use_cdp_fastpath(monkeypatch):
    calls: list[tuple[str, dict]] = []
    chat_calls: list[dict] = []

    class DummyGW:
        async def call_tool(self, *a, **kw):
            raise AssertionError("Should not call UIA gateway on CDP fast path")

    async def fake_chat(messages, json_mode=False, schema=None, think=False):
        chat_calls.append({"think": think})
        return {"content": "{}"}

    async def fake_read_images(*a, **kw):
        return None

    async def fake_cdp_version(base_url=None, timeout=0.2):
        return {"Browser": "Edg/132.0", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/abc"}

    async def fake_open(url, *, base_url=None, reuse_host=True, timeout=3.0):
        calls.append(("open", {"url": url, "reuse_host": reuse_host}))
        return {
            "ok": True,
            "reused": False,
            "target_id": "t1",
            "url": url,
            "title": "Blinkit",
            "ws_url": "ws://127.0.0.1:9222/devtools/page/t1",
        }

    async def fake_verify(hosts, *, base_url=None, target_ws=""):
        calls.append(("verify", {"hosts": hosts, "target_ws": target_ws}))
        return {"ok": True, "url": "https://blinkit.com/account/orders", "title": "My Orders", "ready": "complete"}

    monkeypatch.setattr(cdp_browser, "cdp_version", fake_cdp_version)
    monkeypatch.setattr(cdp_browser, "open_or_focus_url", fake_open)
    monkeypatch.setattr(cdp_browser, "verify_hosts_live", fake_verify)

    dl = desktop_loop.DesktopLoop(
        DummyGW(), None, None, None, fake_chat, fake_read_images, lambda *a: None, lambda *a: None
    )

    async def scenario():
        res = await dl.launch({"name": "msedge", "urls": ["https://blinkit.com/account/orders"]})
        assert "CONFIRMED (CDP fast path)" in res
        verdict = await dl.judge("open https://blinkit.com/account/orders")
        assert verdict["done"] is True
        assert "blinkit.com/account/orders" in verdict["visible"]
        # Judge must NOT invoke vision/chat LLM when CDP proves navigation succeeded.
        assert chat_calls == []
        # Non-simple goal MUST still fall through to full visual judge (not rubber-stamped!).
        complex_called = False

        async def track_obs():
            nonlocal complex_called
            complex_called = True
            return "obs"

        dl.observe = track_obs  # type: ignore[method-assign]
        verdict2 = await dl.judge("open blinkit then click account and my order")
        assert complex_called is True
        assert verdict2["done"] is False

    asyncio.run(scenario())
    assert calls[0] == ("open", {"url": "https://blinkit.com/account/orders", "reuse_host": True})
    assert calls[1] == ("verify", {"hosts": ["blinkit.com"], "target_ws": "ws://127.0.0.1:9222/devtools/page/t1"})


def test_desktop_loop_non_cdp_simple_goal_disables_think(monkeypatch):
    seen_think: list[bool] = []

    class DummyGW:
        pass

    async def fake_chat(messages, json_mode=False, schema=None, think=False):
        seen_think.append(think)
        return {"content": '{"thought":"ok","actions":[{"action":"give_up","args":{"reason":"done"}}]}'}

    async def fake_read_images(*a, **kw):
        return None

    async def fake_obs():
        return "Windows of this task:\n  (none yet)"

    dl = desktop_loop.DesktopLoop(
        DummyGW(), None, None, None, fake_chat, fake_read_images, lambda *a: None, lambda *a: None
    )
    dl.observe = fake_obs  # type: ignore[method-assign]
    asyncio.run(dl.work("open blinkit.com", ""))
    assert seen_think == [False]


def test_worker_poll_seconds_default_is_fast():
    assert Settings.model_fields["worker_poll_seconds"].default <= 0.25
