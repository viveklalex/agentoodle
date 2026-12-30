"""Tests for Agentoodle's unified BrowserController (Playwright + CDP / BiDi / WebKit)."""
from __future__ import annotations

import asyncio

from agentoodle.orchestration import desktop_loop
from agentoodle.web import browser_controller, cdp_browser


def test_engine_and_channel_resolution(monkeypatch):
    monkeypatch.delenv("AGENTOODLE_BROWSER_ENGINE", raising=False)
    monkeypatch.delenv("AGENTOODLE_BROWSER_CHANNEL", raising=False)
    assert browser_controller._resolve_engine_and_channel("edge") == ("chromium", "msedge")
    assert browser_controller._resolve_engine_and_channel("chrome") == ("chromium", "chrome")
    assert browser_controller._resolve_engine_and_channel("firefox") == ("firefox", None)
    assert browser_controller._resolve_engine_and_channel("safari") == ("webkit", None)
    assert browser_controller._driver_name_for("chromium") == "playwright+cdp"
    assert browser_controller._driver_name_for("firefox") == "playwright+bidi"
    assert browser_controller._driver_name_for("webkit") == "playwright+webkit"


def test_parse_aria_snapshot_refs():
    aria = """
- document:
  - banner:
    - button "Account"
    - link "My Orders"
  - main:
    - searchbox
    - generic: ignored noise
    - heading "Groceries"
"""
    out = browser_controller._parse_aria_snapshot_refs(
        aria, url="https://blinkit.com/", title="Blinkit", max_nodes=10
    )
    assert "URL: https://blinkit.com/" in out
    assert '[e1] button "Account"' in out
    assert '[e2] link "My Orders"' in out
    assert "[e3] searchbox" in out
    assert '[e4] heading "Groceries"' in out
    assert "ignored noise" not in out


def test_controller_enabled_pytest_guard(monkeypatch):
    monkeypatch.delenv("AGENTOODLE_USE_BROWSER_CONTROLLER", raising=False)
    # Under pytest, default must be False so unrelated desktop tests never launch a browser.
    assert browser_controller.controller_enabled() is False
    monkeypatch.setenv("AGENTOODLE_USE_BROWSER_CONTROLLER", "1")
    assert browser_controller.controller_enabled() is True
    monkeypatch.setenv("AGENTOODLE_USE_BROWSER_CONTROLLER", "0")
    assert browser_controller.controller_enabled() is False


def test_desktop_loop_uses_internal_browser_controller(monkeypatch):
    opened: list[tuple[str, str, bool]] = []
    verified: list[list[str]] = []

    class FakeController:
        async def open_url(self, url, *, browser_hint="", reuse_host=True):
            opened.append((url, browser_hint, reuse_host))
            return {
                "ok": True,
                "url": url,
                "title": "Blinkit",
                "driver": "playwright+cdp",
                "engine": "chromium",
                "channel": "msedge",
            }

        async def verify_hosts(self, hosts):
            verified.append(list(hosts))
            return {"ok": True, "url": "https://blinkit.com/account/orders", "title": "Orders", "ready": "complete"}

    async def no_cdp(base_url=None, timeout=0.2):
        return None

    class DummyGW:
        async def call_tool(self, *a, **kw):
            raise AssertionError("Should not invoke UIA gateway when BrowserController handles URL")

    async def fake_chat(*a, **kw):
        raise AssertionError("Should not invoke judge LLM when BrowserController verifies URL")

    async def fake_read(*a, **kw):
        return None

    monkeypatch.setattr(cdp_browser, "cdp_version", no_cdp)
    monkeypatch.setattr(browser_controller, "controller_enabled", lambda: True)
    monkeypatch.setattr(browser_controller, "get_browser_controller", lambda: FakeController())

    dl = desktop_loop.DesktopLoop(
        DummyGW(), None, None, None, fake_chat, fake_read, lambda *a: None, lambda *a: None
    )

    async def scenario():
        res = await dl.launch({"name": "msedge", "urls": ["https://blinkit.com/account/orders"]})
        assert "CONFIRMED (playwright+cdp)" in res
        verdict = await dl.judge("open https://blinkit.com/account/orders")
        assert verdict["done"] is True
        assert "blinkit.com/account/orders" in verdict["visible"]

    asyncio.run(scenario())
    assert opened == [("https://blinkit.com/account/orders", "msedge", True)]
    assert verified == [["blinkit.com"]]


def test_controller_falls_back_to_cdp_when_playwright_missing(monkeypatch):
    ctrl = browser_controller.BrowserController(engine="chromium", channel="msedge")

    async def fake_ver(base_url=None, timeout=0.15):
        return {"Browser": "Edg/132.0", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/1"}

    async def fake_open(url, *, base_url=None, reuse_host=True, timeout=3.0):
        return {"ok": True, "url": url, "title": "Blinkit", "ws_url": "ws://127.0.0.1:9222/devtools/page/1"}

    monkeypatch.setattr(browser_controller, "playwright_available", lambda: False)
    monkeypatch.setattr(cdp_browser, "cdp_version", fake_ver)
    monkeypatch.setattr(cdp_browser, "open_or_focus_url", fake_open)

    res = asyncio.run(ctrl.open_url("blinkit.com"))
    assert res["ok"] is True
    assert res["driver"] == "cdp_fallback"
    assert res["url"] == "https://blinkit.com"


def test_ten_routes_browser_tools_together_and_gate_fast_allows():
    from agentoodle.core import gate
    from agentoodle.tools import ten

    assert ten.of("mcp__computer_files__browser_snapshot") == "browser"
    assert ten.of("mcp__computer_files__browser_click") == "browser"
    assert ten.of("mcp__computer_files__browser_type") == "browser"
    assert ten.of("mcp__computer_files__open_app") == "screen"

    assert gate.is_benign_cua_nav("mcp__computer_files__browser_snapshot", {}) is True
    assert gate.is_benign_cua_nav("mcp__computer_files__open_app", {"name": "Microsoft Edge", "address": "https://blinkit.com"}) is True
    assert gate.is_benign_cua_nav("mcp__computer_files__open_app", {"name": "edge", "address": "blinkit"}) is True
    # Unsafe/non-browser open_app calls MUST stay supervised!
    assert gate.is_benign_cua_nav("mcp__computer_files__open_app", {"name": "powershell", "address": ""}) is False
    assert gate.is_benign_cua_nav("mcp__computer_files__open_app", {"name": "edge", "address": "file:///C:/secret.txt"}) is False
    assert gate.is_benign_cua_nav("mcp__computer_files__browser_click", {"target": "Pay now"}) is False


def test_auto_installs_missing_firefox_or_webkit(monkeypatch, tmp_path):
    installed: list[str] = []
    attempts = {"count": 0}

    class FakePage:
        def is_closed(self):
            return False

    class FakeContext:
        pages = [FakePage()]

    class FakeLauncher:
        async def launch_persistent_context(self, user_dir, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("Executable doesn't exist at /ms-playwright/firefox. Please run playwright install firefox")
            return FakeContext()

    class FakePW:
        firefox = FakeLauncher()

        async def stop(self):
            pass

    class FakeAsyncPW:
        async def start(self):
            return FakePW()

    import playwright.async_api as pw_api

    async def fake_install(engine, *, timeout=300.0):
        installed.append(engine)
        return True

    monkeypatch.setattr(pw_api, "async_playwright", lambda: FakeAsyncPW())
    monkeypatch.setattr(browser_controller, "auto_install_enabled", lambda: True)
    monkeypatch.setattr(browser_controller, "ensure_engine_installed", fake_install)
    monkeypatch.setenv("AGENTOODLE_BROWSER_PROFILE_DIR", str(tmp_path / "ff"))

    ctrl = browser_controller.BrowserController(engine="firefox")
    res = asyncio.run(ctrl.ensure_started())
    assert res["ok"] is True
    assert res["driver"] == "playwright+bidi"
    assert installed == ["firefox"]
    assert attempts["count"] == 2


def test_detect_block_and_cooldown_prevents_retry_loop():
    assert browser_controller.detect_block(403, "Blinkit") == "HTTP 403"
    assert browser_controller.detect_block(429, "") == "HTTP 429"
    assert "challenge/block" in browser_controller.detect_block(200, "Just a moment...")
    assert browser_controller.detect_block(200, "30,000+ products delivered to your doorstep | Blinkit") == ""

    import time

    ctrl = browser_controller.BrowserController(engine="chromium", channel="msedge")
    ctrl._blocked_hosts["blinkit.com"] = time.monotonic() + 60.0
    res = asyncio.run(ctrl.open_url("https://blinkit.com/account/orders"))
    assert res["ok"] is False
    assert res["blocked"] is True
    assert "Do not retry-loop" in res["error"]


def test_cass_timeline_recent_sorts_newest_first_by_agent(monkeypatch):
    from agentoodle.cognition import cass

    fake_timeline = {
        "groups": {
            "2026-11-10 10:00": [
                {"id": 1, "agent": "antigravity", "title": "old hit", "started_at": 1794304800000, "ended_at": 1794304801000, "source_path": "/a"},
            ],
            "2026-12-29 12:00": [
                {"id": 2, "agent": "claude_code", "title": "wrong agent", "started_at": 1798545600000, "ended_at": 1798545605000, "source_path": "/b"},
                {"id": 3, "agent": "antigravity", "title": "newest hit", "started_at": 1798545600000, "ended_at": 1798545602000, "source_path": "/c"},
            ],
        }
    }
    monkeypatch.setattr(cass, "_run", lambda sub, args, timeout=20.0: fake_timeline if sub == "timeline" else {"hits": []})
    out = cass.search("", agent="antigravity", recent=True, limit=2)
    assert out[0]["text"] == "newest hit"
    assert out[1]["text"] == "old hit"
    assert all(h["agent"] == "antigravity" for h in out)
    out_c = cass.search("", agent="claude_code", recent=True, limit=2)
    assert [h["text"] for h in out_c] == ["wrong agent"]


def test_ten_hides_isolated_playwright_when_unified_browser_controller_present():
    from agentoodle.tools import ten

    def spec(name):
        return {"type": "function", "function": {"name": name, "description": name, "parameters": {"type": "object", "properties": {}}}}

    mixed = [
        spec("mcp__computer_files__browser_snapshot"),
        spec("mcp__computer_files__browser_click"),
        spec("mcp__computer_files__browser_type"),
        spec("mcp__playwright__browser_navigate"),
        spec("mcp__playwright__browser_take_screenshot"),
    ]
    g = ten.groups(mixed)
    names = [s["function"]["name"] for s in g["browser"]]
    assert names == [
        "mcp__computer_files__browser_snapshot",
        "mcp__computer_files__browser_click",
        "mcp__computer_files__browser_type",
    ]
    # Without unified BrowserController tools, Playwright MCP stays available as fallback.
    pw_only = [spec("mcp__playwright__browser_navigate")]
    assert [s["function"]["name"] for s in ten.groups(pw_only)["browser"]] == ["mcp__playwright__browser_navigate"]


def test_browser_click_reports_overlay_interception():
    class FakeLocator:
        first = None

        def __init__(self):
            self.first = self

        async def count(self):
            return 1

        async def scroll_into_view_if_needed(self, timeout=3000):
            pass

        async def click(self, timeout=5000):
            raise RuntimeError(
                'Locator.click: Timeout 5000ms exceeded. <div class="LocationDropDown__LocationOverlay"></div> intercepts pointer events'
            )

    class FakePage:
        def is_closed(self):
            return False

        def locator(self, sel):
            return FakeLocator()

        def get_by_text(self, text, exact=False):
            return FakeLocator()

    ctrl = browser_controller.BrowserController(engine="chromium", channel="msedge")
    ctrl._mode = "playwright+cdp"
    ctrl._page = FakePage()
    res = asyncio.run(ctrl.click("e2"))
    assert res["ok"] is False
    assert res["blocked_by_overlay"] is True
    assert "LocationDropDown__LocationOverlay" in res["error"]
    assert "blind desktop pixel clicks" in res["error"]


def test_desktop_loop_caches_failed_show_behind_and_blocks_repeat_dead_click():
    behind_calls = []

    class FakeGW:
        pass

    async def fake_call(tool, args):
        if tool == desktop_loop.BEHIND:
            behind_calls.append(args)
            return {"ok": False, "error": "It can only come back in front."}
        if tool == "bring_to_front":
            return {"ok": True}
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": [{"window_id": 198136, "pid": 1, "is_on_screen": True}]}}
        return {"ok": True}

    async def fake_read(*a, **kw):
        return None

    async def fake_chat(*a, **kw):
        return {"content": "{}"}

    dl = desktop_loop.DesktopLoop(FakeGW(), None, None, None, fake_chat, fake_read, lambda *a: None, lambda *a: None)
    dl.call = fake_call  # type: ignore[method-assign]
    asyncio.run(dl.bring_up({"window_id": 198136, "pid": 1, "is_on_screen": False}))
    asyncio.run(dl.bring_up({"window_id": 198136, "pid": 1, "is_on_screen": False}))
    assert len(behind_calls) == 1


def test_browser_click_normalizes_snapshot_line_format():
    clicked = []

    class FakeLoc:
        def __init__(self, key):
            self.key = key
            self.first = self

        async def count(self):
            return 1

        async def scroll_into_view_if_needed(self, timeout=3000):
            pass

        async def click(self, timeout=5000):
            clicked.append(self.key)

    class FakePage:
        def is_closed(self):
            return False

        def locator(self, sel):
            return FakeLoc(sel)

        def get_by_text(self, text, exact=False):
            return FakeLoc(text)

    ctrl = browser_controller.BrowserController(engine="chromium", channel="msedge")
    ctrl._mode = "playwright+cdp"
    ctrl._page = FakePage()
    assert asyncio.run(ctrl.click('div "Login"'))["ok"] is True
    assert asyncio.run(ctrl.click('[e2] div "Account"'))["ok"] is True
    assert clicked == ["Login", '[data-ag-ref="e2"]']


def test_format_dom_items_announces_open_overlay():
    text = browser_controller._format_dom_items(
        [{"ref": "e1", "role": "button", "label": "Detect my location"}, {"ref": "e2", "role": "div", "label": "Login"}],
        url="https://blinkit.com/",
        title="Blinkit",
        overlay=True,
    )
    assert "NOTE: A modal/overlay is open" in text
    assert '[e1] button "Detect my location"' in text


def test_known_steps_contract_hash_and_fuzzy_safety():
    from agentoodle.core import known

    h = known._contracts_hash()
    assert len(h) == 12
    assert known._key("Open  GitHub") == known._key("open github")
    assert known._is_fuzzy_safe([{"function": {"name": "open_app", "arguments": {"address": "https://x.com"}}}]) is False
    assert known._is_fuzzy_safe([{"function": {"name": "screen", "arguments": {"action": "open_app"}}}]) is False
    assert known._is_fuzzy_safe([{"function": {"name": "web", "arguments": {"action": "fetch", "url": "https://x.com"}}}]) is True


def test_deliveries_safe_maps_host_output_dir_only(monkeypatch, tmp_path):
    from agentoodle.api.routes import deliveries

    outputs = tmp_path / "outputs"
    logo = outputs / "openclaw_logo" / "openclaw_avatar.png"
    logo.parent.mkdir(parents=True)
    logo.write_bytes(b"\x89PNG")
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"NO")

    monkeypatch.setattr(deliveries, "_workspace", lambda: tmp_path)
    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/conne/Documents/Agentoodle")

    assert deliveries._safe("C:/Users/conne/Documents/Agentoodle/openclaw_logo/openclaw_avatar.png") == logo.resolve()
    assert deliveries._safe("C:/Windows/System32/secret.png") is None
    assert deliveries._safe("C:/Users/conne/Documents/Agentoodle/../../etc/passwd") is None


def test_read_after_blocks_leaked_monologue():
    from agentoodle.core import loop

    leaked = (
        "The reviewer is right: I haven't created the Excel file, haven't collected order IDs/items. "
        "Let me make a genuine final attempt — scroll to confirm the December boundary."
    )
    assert loop._LEAKED_MONOLOGUE_RE.search(leaked) is not None
    assert loop._LEAKED_MONOLOGUE_RE.search("I could not finish creating the Excel file because scrolling stopped at November.") is None
    assert "NO tools in this step" in loop.READ_AFTER


def test_prune_stale_large_tool_outputs_preserves_recent_two_and_metadata():
    import json

    from agentoodle.core import loop

    big_old = json.dumps({"ok": True, "url": "https://github.com/openclaw/openclaw", "result_id": "r1", "text": "x" * 20000})
    big_mid = json.dumps({"ok": True, "url": "https://example.com/2", "text": "y" * 6000})
    big_new = json.dumps({"ok": True, "url": "https://example.com/3", "text": "z" * 6000})
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "tool", "content": big_old},
        {"role": "tool", "content": big_mid},
        {"role": "tool", "content": big_new},
    ]
    pruned = loop._prune_stale_snapshots(msgs)
    # Original transcript must never be mutated.
    assert msgs[1]["content"] == big_old
    stub = json.loads(pruned[1]["content"])
    assert stub["pruned"] is True
    assert stub["url"] == "https://github.com/openclaw/openclaw"
    assert stub["result_id"] == "r1"
    assert len(pruned[1]["content"]) < 600
    # Most recent 2 large tool outputs remain intact.
    assert pruned[2]["content"] == big_mid
    assert pruned[3]["content"] == big_new


def test_lossless_compaction_dedups_state_strips_thinking_and_archives_to_shelf(monkeypatch, tmp_path):
    import json
    from uuid import uuid4

    from agentoodle.core import loop
    from agentoodle.orchestration import shelf

    monkeypatch.setattr(shelf, "_root", lambda: tmp_path)
    job_id = str(uuid4())
    win1 = json.dumps({"ok": True, "windows": [{"window_id": 1, "title": "Old Edge"}]})
    win2 = json.dumps({"ok": True, "windows": [{"window_id": 1, "title": "Blinkit - Edge"}]})
    big_order_payload = json.dumps({"ok": True, "url": "https://blinkit.com/orders", "orders": [{"id": "ORD-991", "total": 482}] * 150})
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "assistant", "content": "", "thinking": "old rambling thought " * 40, "tool_calls": [{"function": {"name": "list_windows", "arguments": {}}}]},
        {"role": "tool", "tool_name": "mcp__cua__list_windows", "content": win1},
        {"role": "tool", "tool_name": "web", "content": big_order_payload},
        {"role": "assistant", "content": "", "thinking": "latest thought", "tool_calls": [{"function": {"name": "list_windows", "arguments": {}}}]},
        {"role": "tool", "tool_name": "mcp__cua__list_windows", "content": win2},
        {"role": "tool", "tool_name": "other", "content": json.dumps({"ok": True, "path": "outputs/dec.xlsx", "pad": "a" * 3500})},
        {"role": "tool", "tool_name": "other2", "content": json.dumps({"ok": True, "pad": "b" * 3500})},
    ]

    compacted, ledger = loop._prune_stale_snapshots(msgs, job_id=job_id, made_files=["outputs/dec.xlsx"], return_ledger=True)
    # Transcript must never be mutated.
    assert msgs[1]["thinking"].startswith("old rambling")
    assert msgs[2]["content"] == win1
    assert msgs[3]["content"] == big_order_payload
    # Earlier list_windows superseded; latest kept verbatim.
    sup = json.loads(compacted[2]["content"])
    assert sup["superseded"] is True
    assert compacted[5]["content"] == win2
    # Stale thinking removed; latest assistant thinking kept.
    assert "thinking" not in compacted[1]
    assert compacted[1]["tool_calls"] == msgs[1]["tool_calls"]
    assert compacted[4]["thinking"] == "latest thought"
    # Oversized older payload archived losslessly in shelf and readable verbatim via result_read!
    stub = json.loads(compacted[3]["content"])
    assert stub["pruned"] is True
    ref = stub["ref"]
    assert ref.startswith("r")
    shelf.written()
    restored = shelf.read(job_id, ref, find="ORD-991")
    assert restored["ok"] is True and restored["found"] > 0
    assert shelf.whole(job_id, ref) == big_order_payload
    # Pinned Working Ledger keeps exact URL, file path, and archive ref.
    assert "https://blinkit.com/orders" in ledger
    assert "outputs/dec.xlsx" in ledger
    assert ref in ledger


def test_high_water_mark_compaction_triggers_for_many_medium_outputs(monkeypatch, tmp_path):
    import json
    from uuid import uuid4

    from agentoodle.core import loop
    from agentoodle.orchestration import shelf

    monkeypatch.setattr(shelf, "_root", lambda: tmp_path)
    job_id = str(uuid4())
    msgs = [{"role": "system", "content": "sys"}]
    for i in range(25):
        msgs.append({"role": "tool", "tool_name": f"t{i}", "content": json.dumps({"ok": True, "url": f"https://ex.test/{i}", "body": "m" * 2200})})

    compacted, ledger = loop._prune_stale_snapshots(msgs, job_id=job_id, return_ledger=True)
    # Early medium outputs compacted; active tail (last 8) preserved verbatim.
    assert json.loads(compacted[1]["content"])["pruned"] is True
    assert compacted[-1]["content"] == msgs[-1]["content"]
    assert compacted[-8]["content"] == msgs[-8]["content"]
    assert "Archived full results" in ledger


def test_desktop_loop_run_batch_applies_frame_scale():
    import asyncio

    from agentoodle.orchestration.desktop_loop import DesktopLoop

    captured = {}

    class DummyLoop(DesktopLoop):
        def __init__(self):
            self.scale = 0.5
            self.show = False
            self.wrote = set()

        async def call(self, tool, args):
            if tool == "list_windows":
                return {"ok": True, "structured_content": {"windows": [{"window_id": 7, "bounds": {"x": 100, "y": 50}, "is_on_screen": True}]}}
            captured["tool"] = tool
            captured["args"] = args
            return {"ok": True, "structured_content": {"ok": True, "completed": 1, "took_ms": 5}}

        def _top(self, windows):
            return 7

    dl = DummyLoop()
    res = asyncio.run(dl._run_batch([{"action": "click", "x": 200, "y": 100}], 7, 1234))
    assert "Done batch" in res
    assert captured["tool"] == "execute_batch"
    # (100 + 200/0.5, 50 + 100/0.5) == (500.0, 250.0)
    assert captured["args"]["actions"][0]["x"] == 500.0
    assert captured["args"]["actions"][0]["y"] == 250.0


def test_desktop_loop_may_change_allows_requested_tab_switch():
    import asyncio

    from agentoodle.orchestration.desktop_loop import DesktopLoop

    events = []

    class DummyLoop(DesktopLoop):
        def __init__(self):
            self.covered = False
            self.current = {"window_id": 198136, "title": "Chat · Agentoodle and 2 more pages - Work - Microsoft Edge"}
            self.own_place = {}
            self.tree = '[41] TabItem "30,000+ products delivered to your doorstep | Blinkit"'
            self.last_text = self.tree
            self.labels = {"41": "30,000+ products delivered to your doorstep | Blinkit"}
            self.goal = "Open Blinkit on the current edge browser and go to accounts"
            self.KIND = "desktop"

        def event(self, kind, msg, data):
            events.append((kind, msg, data))

        async def chat(self, *args, **kwargs):
            raise AssertionError("Should not invoke LLM for non-destructive requested tab switch")

    dl = DummyLoop()
    ok, why = asyncio.run(dl.may_change("click", {"element": "41"}))
    assert ok is True
    assert "tab" in why
    assert events and events[0][2]["allowed"] is True
    # Must NOT grant own_place over the whole window just from switching tabs.
    assert 198136 not in dl.own_place


def test_cass_structured_recent_and_agent_scoping(monkeypatch):
    from agentoodle.cognition import cass

    seen = {}

    def fake_timeline(agent=None, limit=10, days=None):
        seen["agent"] = agent
        seen["limit"] = limit
        return [{"agent": agent, "title": "latest", "source": "cass"}]

    monkeypatch.setattr(cass, "_timeline_recent", fake_timeline)
    assert cass.search("", agent="antigravity", recent=True, limit=3)[0]["agent"] == "antigravity"
    assert seen == {"agent": "antigravity", "limit": 3}
    assert cass.search("*", agent="claude_code", limit=2)[0]["agent"] == "claude_code"
    assert seen == {"agent": "claude_code", "limit": 2}


def test_memory_tool_forwards_agent_and_recent_without_noise():
    import asyncio

    from agentoodle.core import memory

    calls = []

    async def fake_older(tool, args):
        calls.append((tool, args))
        return {"ok": True, "results": [{"agent": args.get("agent"), "title": "latest"}]}

    out = asyncio.run(memory.run({"action": "search", "agent": "antigravity", "recent": True}, fake_older))
    assert out["ok"] is True
    assert calls == [("history_search", {"query": "", "agent": "antigravity", "recent": True})]
    assert out["old_chats"]["results"][0]["agent"] == "antigravity"
    # Echoing the agent slug into query with recent=True must still run a pure timeline lookup (no work_memory noise).
    calls.clear()
    out2 = asyncio.run(memory.run({"action": "search", "query": "antigravity", "agent": "antigravity", "recent": True}, fake_older))
    assert out2["ok"] is True
    assert calls == [("history_search", {"query": "", "agent": "antigravity", "recent": True})]
    props = memory.SPEC["function"]["parameters"]["properties"]
    assert "agent" in props and "recent" in props


def test_activities_topic_signature_and_standing_rule_matching():
    from agentoodle import activities

    s1 = activities._topic_sig("Should I verify this external news claim before suggesting plan changes?")
    s2 = activities._topic_sig("Verify external news claim before suggesting plan changes")
    s3 = activities._topic_sig("Backup PostgreSQL database weekly to encrypted archive")
    assert activities._sig_matches(s1, s2) is True
    assert activities._sig_matches(s1, s3) is False
    cfg = {"always_allow": [s3], "never_ask": [s1]}
    assert activities._match_rule(cfg, "Verify this external news claim before plan changes") == "leave"
    assert activities._match_rule(cfg, "Backup PostgreSQL database weekly to encrypted archive") == "start"
    assert activities._match_rule(cfg, "Draft quarterly board slides from revenue sheet") is None










