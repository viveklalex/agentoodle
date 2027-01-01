"""Comprehensive unit & live Google Chrome Stable persistence tests for the dedicated AI Browser."""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from agentoodle.ai_browser.config import AIBrowserConfig, default_profile_dir
from agentoodle.ai_browser.manager import BrowserManager, ProfileLockError
from agentoodle.ai_browser.operations import AIBrowserOperations
from agentoodle.ai_browser.security import (
    REDACTED,
    is_allowed_url,
    redact_cookies,
    redact_headers,
    redact_kv_map,
    redact_storage_state,
    requires_confirmation,
)
from agentoodle.ai_browser.server import TOOL_ALIASES, build_server
from agentoodle.ai_browser.sessions import TabAccessDenied, TabRegistry
from agentoodle.ai_browser.telemetry import DownloadRegistry, TabTelemetry
from agentoodle.tools import ten


def test_all_spec_mcp_tools_registered():
    mcp = build_server()
    registered = {t.name for t in mcp._tool_manager.list_tools()}
    expected = set(TOOL_ALIASES.values())
    assert {"browser_collect_items", "browser_get_console", "browser_set_viewport"} <= expected
    # Verify element-targeting tools expose optional `ref` alias so LLM calls like browser_click(ref="e12") never fail schema validation
    tool_map = {t.name: t for t in mcp._tool_manager.list_tools()}
    for tname in ("browser_click", "browser_fill", "browser_type", "browser_hover", "browser_double_click", "browser_select_option", "browser_check", "browser_uncheck"):
        props = (tool_map[tname].parameters or {}).get("properties", {})
        assert "ref" in props and "selector" in props, f"{tname} missing ref/selector"
        assert "selector" not in (tool_map[tname].parameters or {}).get("required", []), f"{tname} should not require selector when ref is given"
    missing = expected - registered
    assert not missing, f"Missing MCP tools: {sorted(missing)}"
    assert ten.of("mcp__ai_browser__browser_navigate") == "browser"
    assert ten.of("mcp__ai_browser__browser_run_steps") == "browser"


def test_verifier_and_audit_log():
    from agentoodle.ai_browser.audit import ExecutionAuditLog
    from agentoodle.ai_browser.verifier import PageState, classify_failure

    s1 = PageState(url="https://a.test", title="A", text_hash="1", text_len=10, active_tag="body", active_val_hash="0")
    s2 = PageState(url="https://a.test/next", title="B", text_hash="2", text_len=20, active_tag="input", active_val_hash="9")
    assert s2.changed_from(s1)["url_changed"] is True
    assert s2.any_change(s1) is True
    assert s1.any_change(s1) is False

    assert classify_failure("element intercepts pointer events")["category"] == "intercepted_by_overlay"
    assert classify_failure("element is not visible")["category"] == "hidden_element"
    assert classify_failure("strict mode violation: resolved to 2 elements")["category"] == "ambiguous_locator"
    slow = classify_failure('TimeoutError: Page.goto: Timeout 30000ms exceeded.\nCall log:\n  - navigating to "https://example.com/", waiting until "domcontentloaded"')
    assert slow["category"] == "page_slow_to_open" and slow["retryable"] is True
    assert classify_failure("Element was detached from the DOM")["retryable"] is True
    assert classify_failure("Timeout 15000ms exceeded waiting for locator('#x')")["escalate_to"] == "accessibility_then_vision"

    audit = ExecutionAuditLog()
    op1, t1 = audit.start(action="click", agent_id="agent_a", tab_id="tab_1")
    assert len(audit.summary()["active_operations"]) == 1
    audit.finish(op1, t1, ok=True, verified=True)
    op2, t2 = audit.start(action="fill", agent_id="agent_b", tab_id="tab_2")
    audit.finish(op2, t2, ok=False, failure_reason="hidden")
    summary = audit.summary()
    assert summary["total_operations"] == 2
    assert summary["succeeded"] == 1
    assert summary["failed"] == 1
    assert len(summary["active_operations"]) == 0
    assert len(summary["recent_failures"]) == 1


def test_zero_knowledge_credential_vault_and_origin_binding(tmp_path: Path, monkeypatch):
    import agentoodle.ai_browser.credential_vault as cv

    monkeypatch.delenv("BW_SESSION", raising=False)
    vault = cv.CredentialVault(vault_dir=tmp_path / "vault")
    pw = cv.generate_password(24)
    assert len(pw) == 24
    totp_secret = "JBSWY3DPEHPK3PXP"
    code = cv.generate_totp(totp_secret, for_time=1700000000)
    assert len(code) == 6 and code.isdigit()

    saved = vault.save(domain="https://www.github.com/login", username="anna@example.com", password=pw, label="GitHub", totp_secret=totp_secret)
    assert saved["domain"] == "github.com"
    assert "password" not in json.dumps(saved)
    assert "totp_secret" not in json.dumps(saved)
    assert pw not in vault.store_path.read_text(encoding="utf-8")  # AES-256-GCM encrypted at rest!

    meta = vault.list_metadata(domain="github.com")
    assert len(meta) == 1
    assert meta[0]["username_masked"] == "an**@example.com"
    assert meta[0]["has_totp"] is True
    assert pw not in json.dumps(meta)
    assert totp_secret not in json.dumps(meta)

    # Strict HTTPS origin-binding checks (anti-phishing / anti-prompt-injection)
    assert cv.domain_matches("https://github.com/login", "github.com") is True
    assert cv.domain_matches("https://accounts.github.com/oauth", "github.com") is True
    assert cv.domain_matches("https://evil-github.com/login", "github.com") is False
    assert cv.domain_matches("https://github.com.evil.test/login", "github.com") is False
    assert cv.domain_matches("http://github.com/login", "github.com") is False
    assert cv.domain_matches("http://127.0.0.1:8000/login", "127.0.0.1") is True

    assert vault.delete(saved["credential_id"]) is True
    assert vault.list_metadata() == []


def test_cross_platform_profile_paths(monkeypatch):
    monkeypatch.setenv("AI_BROWSER_PROFILE_DIR", "/tmp/custom-ai-profile")
    assert str(default_profile_dir()).endswith("custom-ai-profile")
    monkeypatch.delenv("AI_BROWSER_PROFILE_DIR", raising=False)
    p = default_profile_dir()
    assert "AIBrowser" in str(p) or "ai-browser" in str(p)
    assert "Chrome" in str(p) or "chrome" in str(p)


def test_security_redaction_and_guards():
    assert redact_headers({"Authorization": "Bearer secret", "Cookie": "sid=1", "Content-Type": "text/html"}) == {
        "Authorization": REDACTED,
        "Cookie": REDACTED,
        "Content-Type": "text/html",
    }
    cookies = redact_cookies([{"name": "session", "value": "top-secret", "domain": "example.com", "httpOnly": True, "secure": True}])
    assert cookies[0]["value"] == REDACTED
    assert cookies[0]["name"] == "session"

    ls = redact_kv_map({"auth_token": "abc", "theme": "dark"})
    assert ls["auth_token"] == REDACTED
    assert ls["theme"] == "dark"

    ss = redact_storage_state({"cookies": [{"name": "sid", "value": "x"}], "origins": [{"origin": "https://a.test", "localStorage": [{"name": "jwt", "value": "tok"}, {"name": "lang", "value": "en"}]}]})
    assert ss["redacted"] is True
    assert ss["cookies"][0]["value"] == REDACTED
    assert ss["origins"][0]["localStorage"][0]["value"] == REDACTED
    assert ss["origins"][0]["localStorage"][1]["value"] == "en"

    assert requires_confirmation("Place Order now") is not None
    assert requires_confirmation("Open Account") is None
    assert is_allowed_url("https://example.com")[0] is True
    assert is_allowed_url("javascript:alert(1)")[0] is False
    assert is_allowed_url("file:///etc/passwd")[0] is False

    from agentoodle.ai_browser.security import detect_user_input_needed

    assert "CAPTCHA" in (detect_user_input_needed(title="Just a moment...", url="https://example.com") or "")
    assert "Password" in (detect_user_input_needed(url="https://example.com", has_password_field=True) or "")
    assert "Login" in (detect_user_input_needed(title="Sign In", url="https://example.com/login") or "")
    assert detect_user_input_needed(title="Example Domain", url="https://example.com") is None


def test_multi_agent_tab_ownership():
    class FakePage:
        def __init__(self, url: str) -> None:
            self.url = url
        def is_closed(self) -> bool:
            return False

    reg = TabRegistry()
    p1 = FakePage("https://a.example")
    p2 = FakePage("https://b.example")
    t1 = reg.register(p1, owner_agent_id="agent_a")
    t2 = reg.register(p2, owner_agent_id="agent_b")

    assert reg.require_tab(t1.tab_id, agent_id="agent_a", mutate=True) is t1
    assert reg.require_tab(t1.tab_id, agent_id="agent_b", mutate=False) is t1
    with pytest.raises(TabAccessDenied):
        reg.require_tab(t1.tab_id, agent_id="agent_b", mutate=True)
    assert reg.require_tab(t2.tab_id, agent_id="agent_b", mutate=True) is t2

    # Shared tab gets claimed on first mutating agent.
    p3 = FakePage("about:blank")
    t3 = reg.register(p3, owner_agent_id="shared")
    reg.claim_if_shared(t3, "agent_c")
    assert t3.owner_agent_id == "agent_c"


def test_telemetry_and_downloads_redacted(tmp_path: Path):
    class FakeReq:
        method = "GET"
        url = "https://example.com/api/orders"
        resource_type = "fetch"
        headers = {"Authorization": "Bearer xyz", "Accept": "application/json"}

    class FakeResp:
        status = 200
        status_text = "OK"
        url = "https://example.com/api/orders"
        headers = {"Set-Cookie": "sid=supersecret", "Content-Type": "application/json"}

    tel = TabTelemetry(max_entries=10)
    r = tel.record_request(FakeReq())
    s = tel.record_response(FakeResp())
    assert tel.get_request(r["request_id"])["headers"]["Authorization"] == REDACTED
    assert tel.get_response(s["response_id"])["headers"]["Set-Cookie"] == REDACTED
    assert len(tel.list_requests(url_contains="orders")) == 1
    assert len(tel.list_responses(status=200)) == 1

    dls = DownloadRegistry(tmp_path)
    e1 = dls.register("report.csv", "https://example.com/report.csv")
    (tmp_path / "report.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    dls.mark_complete(e1)
    assert dls.list_downloads()[0]["status"] == "completed"


def test_profile_lock_prevents_duplicate_owner(tmp_path: Path):
    cfg = AIBrowserConfig(profile_dir=tmp_path / "ChromeProfile", download_dir=tmp_path / "Downloads")
    m1 = BrowserManager(cfg)
    m2 = BrowserManager(cfg)
    m1._profile_lock.acquire()
    try:
        with pytest.raises(ProfileLockError):
            m2._profile_lock.acquire()
    finally:
        m1._profile_lock.release()
    # Released cleanly — m2 can acquire now.
    m2._profile_lock.acquire()
    m2._profile_lock.release()


def test_no_legacy_browser_automation_left_in_src():
    banned = ("pw_cli", "browser_controller", "cdp_browser", "DESKTOP_HOST_BROWSER_EXTENSION", "PLAYWRIGHT_MCP_EXTENSION", "@playwright/mcp", "@playwright/cli")
    root = Path("src/agentoodle")
    hits = []
    for path in root.rglob("*.py"):
        txt = path.read_text(encoding="utf-8", errors="ignore")
        for token in banned:
            if token in txt:
                hits.append(f"{path}: {token}")
    assert not hits, f"Legacy browser automation remnants found: {hits}"


def _chrome_stable_present() -> bool:
    if sys.platform == "win32":
        return any(Path(p).is_file() for p in (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Google\Chrome\Application\chrome.exe"),
        ))
    if sys.platform == "darwin":
        return Path("/Applications/Google Chrome.app").exists()
    return shutil.which("google-chrome") is not None


@pytest.mark.skipif(not _chrome_stable_present(), reason="Google Chrome Stable not installed")
def test_live_chrome_persistence_and_mcp_ops():
    """End-to-end live test: launch visible Chrome Stable, persist cookies+localStorage across restart, verify multi-agent & ops."""
    html = b"""<!doctype html><html><head><title>AI Browser Test</title></head><body>
    <h1>Hello AI Browser</h1>
    <input id="name" type="text" placeholder="Your name"/>
    <button id="go" onclick="document.getElementById('out').textContent='Hi '+document.getElementById('name').value">Greet</button>
    <p id="out"></p>
    <a href="/second">Second Page</a>
    <form id="f"><input name="email" type="email" required/></form>
    <input id="agree" type="checkbox"/>
    <select id="sel"><option value="a">A</option><option value="b">B</option></select>
    <input id="up" type="file"/>
    <a id="dl" href="/download.txt" download="hello.txt">Download</a>
    </body></html>"""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/detail2":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write("<html><body><h1>Detail Page Two</h1><p>Line item: Coffee Beans 500g ₹640</p></body></html>".encode("utf-8"))
                return
            if self.path == "/download.txt":
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Disposition", 'attachment; filename="hello.txt"')
                self.end_headers()
                self.wfile.write(b"downloaded-ok")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html)

        def log_message(self, *args):
            pass

    httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)       # Chrome opens a spare connection now and then: one at a time, the page itself waited behind it for 30 s
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}/"

    async def _run() -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = AIBrowserConfig(profile_dir=base / "ChromeProfile", download_dir=base / "Downloads", workspace_dir=base / "workspace")
            upload_file = base / "sample.txt"
            upload_file.write_text("upload-ok", encoding="utf-8")

            mgr = BrowserManager(cfg)
            ops = AIBrowserOperations(mgr)
            try:
                nav = await ops.navigate(url, agent_id="agent_1")
                assert nav["ok"] is True
                assert nav["title"] == "AI Browser Test"

                # Interaction + understanding + visual + file + network
                assert (put := await ops.fill("#name", "Anna", agent_id="agent_1"))["ok"] is True, put
                assert (await ops.click("#go", agent_id="agent_1"))["ok"] is True
                assert "Hi Anna" in (await ops.get_visible_text(agent_id="agent_1"))["text"]
                assert (await ops.check("#agree", agent_id="agent_1"))["ok"] is True
                assert (await ops.select_option("#sel", "b", agent_id="agent_1"))["selected"] == ["b"]
                assert (await ops.upload_file("#up", str(upload_file), agent_id="agent_1"))["ok"] is True
                assert (await ops.get_dom_snapshot(agent_id="agent_1"))["ok"] is True
                assert (await ops.get_accessibility_tree(agent_id="agent_1"))["ok"] is True
                assert (await ops.get_links(agent_id="agent_1"))["count"] >= 1
                assert (await ops.get_buttons(agent_id="agent_1"))["count"] >= 1
                assert (await ops.get_forms(agent_id="agent_1"))["count"] == 1
                assert (await ops.get_page_metadata(agent_id="agent_1"))["title"] == "AI Browser Test"
                shot = await ops.screenshot(agent_id="agent_1")
                assert shot["ok"] is True and Path(shot["path"]).is_file()
                assert (await ops.monitor_requests(agent_id="agent_1"))["count"] >= 1
                dl = await ops.download_file("#dl", agent_id="agent_1")
                assert dl["ok"] is True and Path(dl["download"]["path"]).read_text(encoding="utf-8") == "downloaded-ok"

                # Multi-agent isolation
                t1 = nav["tab_id"]
                blocked = await ops.navigate("https://example.com", tab_id=t1, agent_id="agent_2")
                assert blocked["ok"] is False and "TabAccessDenied" in blocked["error"]

                # Batch deterministic runner (1 call -> navigate, fill, human-like click, read text)
                batch = await ops.run_steps(
                    [
                        {"op": "fill", "selector": "#name", "value": "BatchUser"},
                        {"op": "click", "selector": "#go", "human_like": True},
                        {"op": "get_visible_text"},
                    ],
                    tab_id=t1,
                    agent_id="agent_1",
                )
                assert batch["ok"] is True
                assert batch["completed_steps"] == 3
                assert "Hi BatchUser" in batch["steps"][2]["text"]

                # Production SPA upgrades: nested params in run_steps, empty-selector rejection,
                # ref handles on cursor:pointer <div> cards, fallback click, candidates, and universal scroll_to_load
                empty_click = await ops.click("", tab_id=t1, agent_id="agent_1")
                assert empty_click["ok"] is False and "non-empty" in empty_click["error"]

                nested_batch = await ops.run_steps(
                    [
                        {"action": "fill", "params": {"selector": "#name", "value": "NestedOk"}},
                        {"action": "click", "params": {"selector": "button:has-text('Greet')"}},
                        {"action": "get_visible_text", "params": {}},
                    ],
                    tab_id=t1,
                    agent_id="agent_1",
                )
                assert nested_batch["ok"] is True and "Hi NestedOk" in nested_batch["steps"][2]["text"]

                # Inject a cursor:pointer non-button SPA card + scrollable lazy inner container
                await mgr.tabs.require_tab(t1, agent_id="agent_1").page.evaluate(
                    """() => {
                      const card = document.createElement('div');
                      card.style.cursor = 'pointer';
                      card.style.padding = '12px';
                      card.textContent = 'Order Card Alpha • Item 42';
                      card.onclick = () => { document.getElementById('out').textContent = 'CARD_OPENED'; };
                      document.body.appendChild(card);

                      const feed = document.createElement('div');
                      feed.id = 'lazy-feed';
                      feed.style.cssText = 'height:220px;overflow-y:auto;border:1px solid #ccc;margin-top:16px';
                      for (let i = 1; i <= 15; i++) {
                        const row = document.createElement('div');
                        row.style.height = '60px';
                        row.textContent = 'Entry ' + i + (i === 12 ? ' BOUNDARY_MARK' : '');
                        feed.appendChild(row);
                      }
                      document.body.appendChild(feed);
                    }"""
                )
                snap = await ops.get_dom_snapshot(tab_id=t1, agent_id="agent_1")
                assert snap["ok"] is True and "scroll_info" in snap and "truncated" in snap
                assert snap["scroll_info"]["container_scrollable"] is True
                card_node = next(n for n in json.loads((cfg.workspace_dir / snap["data_path"]).read_text(encoding="utf-8"))["nodes"] if "Order Card Alpha" in str(n.get("text") or ""))
                assert card_node["ref"].startswith("e")
                # Click using short ref handle
                c_res = await ops.click(card_node["ref"], tab_id=t1, agent_id="agent_1")
                assert c_res["ok"] is True and c_res["method"] == "ref"
                assert "CARD_OPENED" in (await ops.get_visible_text(tab_id=t1, agent_id="agent_1"))["text"]
                # Innermost :has-text match: nested wrapper div must NOT hijack click away from tiny inner button
                await mgr.tabs.require_tab(t1, agent_id="agent_1").page.evaluate(
                    """() => {
                      const outer = document.createElement('div');
                      outer.id = 'giant-wrap';
                      outer.style.cssText = 'padding:60px;border:1px solid #aaa;margin-top:10px';
                      outer.onclick = () => { document.getElementById('out').textContent = 'WRONG_OUTER'; };
                      const inner = document.createElement('div');
                      inner.style.cssText = 'display:inline-block;padding:4px 8px;cursor:pointer';
                      inner.textContent = 'ExactMenuLabel';
                      inner.onclick = (e) => { e.stopPropagation(); document.getElementById('out').textContent = 'RIGHT_INNER'; };
                      outer.appendChild(inner);
                      document.body.appendChild(outer);
                    }"""
                )
                inn = await ops.click("div:has-text('ExactMenuLabel')", tab_id=t1, agent_id="agent_1")
                assert inn["ok"] is True and inn["method"] == "dom_innermost"
                assert "RIGHT_INNER" in (await ops.get_visible_text(tab_id=t1, agent_id="agent_1"))["text"]

                # Tier-3 missing click returns structured candidates quickly (no 15s hang)
                miss = await ops.click("div.no-such-class:has-text('Order Card ZZZ')", tab_id=t1, agent_id="agent_1")
                assert miss["ok"] is False and "candidates" in miss
                # Universal lazy-load scroll with caller-supplied stop_when_regex
                sc = await ops.scroll_to_load(
                    max_scrolls=10,
                    pause_seconds=0.1,
                    stop_when_regex="BOUNDARY_MARK",
                    container_selector="#lazy-feed",
                    tab_id=t1,
                    agent_id="agent_1",
                )
                assert sc["ok"] is True and sc["stop_reason"] == "matched_regex"
                assert "has_more_possible" in sc

                # Data-plane extraction: data_path written directly to workspace/_browser_data/ + generic master->detail collect_items
                vt = await ops.get_visible_text(tab_id=t1, agent_id="agent_1")
                assert vt["ok"] is True and vt["data_path"].startswith("_browser_data/")
                vt_file = cfg.workspace_dir / vt["data_path"]
                assert vt_file.is_file()
                assert "Order Card Alpha" in json.loads(vt_file.read_text(encoding="utf-8"))["text"]

                # Test browser_collect_items: summary mode + detail mode (modal via Escape AND page navigation via go_back)
                await mgr.tabs.require_tab(t1, agent_id="agent_1").page.evaluate(
                    """() => {
                      const list = document.createElement('div');
                      list.id = 'items-list';
                      const i1 = document.createElement('div');
                      i1.className = 'demo-row';
                      i1.style.cursor = 'pointer';
                      i1.textContent = 'Row 1 Summary';
                      i1.onclick = () => {
                        const dlg = document.createElement('div');
                        dlg.setAttribute('role', 'dialog');
                        dlg.style.cssText = 'position:fixed;top:20px;left:20px;width:300px;height:150px;background:#fff;border:1px solid #000';
                        dlg.textContent = 'Modal Detail: Widget X x2 ₹250';
                        document.body.appendChild(dlg);
                        const esc = (e) => { if (e.key === 'Escape') { dlg.remove(); document.removeEventListener('keydown', esc); } };
                        document.addEventListener('keydown', esc);
                      };
                      const i2 = document.createElement('a');
                      i2.className = 'demo-row';
                      i2.href = '/detail2';
                      i2.textContent = 'Row 2 Summary';
                      list.appendChild(i1);
                      list.appendChild(i2);
                      document.body.appendChild(list);
                    }"""
                )
                summ = await ops.collect_items(item_selector=".demo-row", mode="summary", tab_id=t1, agent_id="agent_1")
                assert summ["ok"] is True and summ["count"] == 2 and summ["data_path"].startswith("_browser_data/")
                det = await ops.collect_items(item_selector=".demo-row", mode="detail", wait_ms=200, tab_id=t1, agent_id="agent_1")
                assert det["ok"] is True and det["succeeded"] == 2
                det_data = json.loads((cfg.workspace_dir / det["data_path"]).read_text(encoding="utf-8"))
                assert "Widget X x2 ₹250" in det_data["items"][0]["detail_text"]
                assert det_data["items"][0]["detail_mode"] == "modal"
                assert "Detail Page Two" in det_data["items"][1]["detail_text"]
                assert det_data["items"][1]["detail_mode"] == "page"

                # Task-scoped browser ledger: already_on_url short-circuit + visited/read hints + cleanup on release_job
                same_nav = await ops.navigate(url, tab_id=t1, agent_id="agent_1")
                assert same_nav["ok"] is True and same_nav.get("already_on_url") is True and same_nav.get("skipped_reload") is True
                await ops.get_visible_text(tab_id=t1, agent_id="agent_1")
                # /detail2 was already collected & read by browser_collect_items above!
                re_detail = await ops.navigate(f"http://127.0.0.1:{port}/detail2", tab_id=t1, agent_id="agent_1")
                assert re_detail["ok"] is True and re_detail.get("already_visited_in_task") is True and re_detail.get("already_read_in_task") is True
                # /second has never been visited in this task yet
                fresh = await ops.navigate(f"http://127.0.0.1:{port}/second", tab_id=t1, agent_id="agent_1")
                assert fresh["ok"] is True and not fresh.get("already_visited_in_task")
                mgr.clear_job_ledger("agent_1")
                assert "agent_1" not in mgr._visited_by_job

                # New spec tools: active tab, stop_loading, click_at, scroll_to_load, storage metadata, browser status
                assert (await ops.get_active_tab(agent_id="agent_1"))["ok"] is True
                assert (await ops.stop_loading(tab_id=t1, agent_id="agent_1"))["stopped"] is True
                assert (await ops.click_at(20, 20, tab_id=t1, agent_id="agent_1"))["ok"] is True
                assert (await ops.scroll_to_load(max_scrolls=2, pause_seconds=0.1, tab_id=t1, agent_id="agent_1"))["ok"] is True
                st_meta = await ops.get_storage_metadata(tab_id=t1, agent_id="agent_1")
                assert st_meta["ok"] is True and st_meta["redacted"] is True
                mon = await ops.get_browser_status()
                assert mon["ok"] is True and mon["execution"]["total_operations"] >= 10

                # Concurrent multi-agent isolation: agent_2 creates its own tab while agent_1 reads concurrently.
                t2_res = await ops.new_tab(url=url, agent_id="agent_2")
                t2 = t2_res["tab_id"]
                r_a, r_b = await asyncio.gather(
                    ops.get_visible_text(tab_id=t1, agent_id="agent_1"),
                    ops.fill("#name", "AgentTwo", tab_id=t2, agent_id="agent_2"),
                )
                assert r_a["ok"] is True and r_b["ok"] is True
                assert (await ops.close_tab(tab_id=t2, agent_id="agent_2"))["ok"] is True

                # Persist cookie + localStorage + IndexedDB, simulate crash/shutdown, restart on SAME profile.
                tab = mgr.tabs.require_tab(t1, agent_id="agent_1")
                await tab.page.evaluate(
                    """async () => {
                        document.cookie = 'persist_test=alive; max-age=3600; path=/';
                        localStorage.setItem('theme_pref', 'solarized');
                        await new Promise((resolve, reject) => {
                            const req = indexedDB.open('ai_browser_persist_db', 1);
                            req.onupgradeneeded = () => req.result.createObjectStore('kv');
                            req.onsuccess = () => {
                                const tx = req.result.transaction('kv', 'readwrite');
                                tx.objectStore('kv').put('idb-survived', 'marker');
                                tx.oncomplete = () => { req.result.close(); resolve(true); };
                                tx.onerror = () => reject(tx.error);
                            };
                            req.onerror = () => reject(req.error);
                        });
                    }"""
                )
                cookies_redacted = await ops.get_cookies([url])
                assert cookies_redacted["ok"] is True
                assert any(c["name"] == "persist_test" and c["value"] == REDACTED for c in cookies_redacted["cookies"])
                ls_before = await ops.get_local_storage(tab_id=t1, agent_id="agent_1")
                assert ls_before["local_storage"]["theme_pref"] == "solarized"

                # Simulate unexpected browser crash (context closed outside shutdown), verify auto-recovery!
                await mgr.context.close()
                await asyncio.sleep(0.2)
                recovered = await ops.navigate(url, agent_id="agent_1")
                assert recovered["ok"] is True

                # Handover to user (keep_open mode): keeps Chrome open even after requesting job finishes!
                mgr.acquire_job("job_login")
                t_login = (await ops.new_tab(url=url, agent_id="job_login"))["tab_id"]
                ho = await ops.handover_to_user(reason="Manual login needed", tab_id=t_login, agent_id="job_login")
                assert ho["ok"] is True and ho["browser_kept_open"] is True
                rel_login = await mgr.release_job("job_login", close_when_idle=True)
                assert rel_login["browser_closed"] is False
                assert mgr.is_running is True
                assert mgr.health()["user_hold"]["reason"] == "Manual login needed"
                rel_hold = await ops.release_user_hold(close_when_idle=True, agent_id="user")
                assert rel_hold["ok"] is True and rel_hold["browser_closed"] is True
                assert mgr.is_running is False

                # Handover to user (wait_for_takeover mode): pauses mid-task, resumes IMMEDIATELY on Take Over keeping Chrome open!
                mgr.acquire_job("job_wait")
                t_wait = (await ops.new_tab(url=url, agent_id="job_wait"))["tab_id"]
                waiter = asyncio.create_task(
                    ops.handover_to_user(
                        reason="Solve CAPTCHA then let agent resume",
                        tab_id=t_wait,
                        agent_id="job_wait",
                        wait_for_takeover=True,
                        timeout_seconds=30,
                    )
                )
                await asyncio.sleep(0.25)
                assert mgr.health()["user_hold"]["mode"] == "wait"
                took_over = await mgr.release_user_hold(close_when_idle=False)
                assert took_over["resumed_agent"] is True and took_over["browser_closed"] is False
                resumed = await asyncio.wait_for(waiter, timeout=5)
                assert resumed["ok"] is True and resumed["resumed"] is True and resumed["browser_kept_open"] is True
                assert mgr.is_running is True
                rel_wait = await mgr.release_job("job_wait", close_when_idle=True)
                assert rel_wait["browser_closed"] is True and mgr.is_running is False

                # Concurrent multi-agent isolation + ref-counted multi-job auto-close:
                # job_A and job_B share Chrome on different tabs -> releasing job_A keeps Chrome OPEN ->
                # releasing job_B (last job) closes Chrome gracefully while preserving profile!
                mgr.acquire_job("job_A")
                mgr.acquire_job("job_B")
                t_a = (await ops.new_tab(url=url, agent_id="job_A"))["tab_id"]
                t_b = (await ops.new_tab(url=url, agent_id="job_B"))["tab_id"]
                rel_a = await mgr.release_job("job_A", close_when_idle=True)
                assert rel_a["browser_closed"] is False
                assert rel_a["remaining_jobs"] == 1
                assert mgr.is_running is True
                # job_A's tab closed while job_B's tab is still open and readable
                open_ids = {t["tab_id"] for t in mgr.tabs.list_tabs()}
                assert t_a not in open_ids and t_b in open_ids
                rel_b = await mgr.release_job("job_B", close_when_idle=True)
                assert rel_b["browser_closed"] is True
                assert rel_b["remaining_jobs"] == 0
                assert mgr.is_running is False
                mgr2 = BrowserManager(cfg)
                ops2 = AIBrowserOperations(mgr2)
                try:
                    nav2 = await ops2.navigate(url, agent_id="agent_1")
                    assert nav2["ok"] is True
                    persisted = await mgr2.tabs.require_tab(nav2["tab_id"], agent_id="agent_1").page.evaluate(
                        """async () => {
                            const idbVal = await new Promise((resolve) => {
                                const req = indexedDB.open('ai_browser_persist_db', 1);
                                req.onsuccess = () => {
                                    const tx = req.result.transaction('kv', 'readonly');
                                    const getReq = tx.objectStore('kv').get('marker');
                                    getReq.onsuccess = () => { req.result.close(); resolve(getReq.result); };
                                    getReq.onerror = () => resolve(null);
                                };
                                req.onerror = () => resolve(null);
                            });
                            return {cookie: document.cookie, theme: localStorage.getItem('theme_pref'), idb: idbVal};
                        }"""
                    )
                    assert "persist_test=alive" in persisted["cookie"]
                    assert persisted["theme"] == "solarized"
                    assert persisted["idb"] == "idb-survived"
                finally:
                    await mgr2.shutdown()
            finally:
                if mgr.is_running:
                    await mgr.shutdown()

    try:
        asyncio.run(_run())
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_supervisor_done_steps_provenance_and_no_site_hardcoding():
    """Verify Layer 4 provenance ledger reaches supervisor.review() and Layer 3 stays site-agnostic."""
    import sys
    import types
    import agentoodle.hitl.supervisor as sup

    captured: dict[str, object] = {}

    class _FakeOllama:
        async def chat(self, messages, **_kwargs):
            captured["user"] = messages[1]["content"]
            captured["system"] = messages[0]["content"]
            return {
                "content": json.dumps({
                    "does": "Parses gathered order CSV into Excel.",
                    "reaches": "Local job output file only.",
                    "requested": True,
                    "installs": False,
                    "sends": False,
                    "irreversible": False,
                    "outsiders": False,
                    "secrets": False,
                    "hidden": False,
                    "reason": "Processes live data already collected in this job.",
                })
            }

    fake_ollama = types.ModuleType("agentoodle.llm.ollama")
    fake_ollama.OllamaClient = _FakeOllama
    fake_roles = types.ModuleType("agentoodle.llm.roles")
    fake_roles.role_model = lambda _r: "fake-model"
    fake_turns = types.ModuleType("agentoodle.turns")

    async def _off_loop(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    fake_turns.off_loop = _off_loop
    saved = {k: sys.modules.get(k) for k in ("agentoodle.llm.ollama", "agentoodle.llm.roles", "agentoodle.turns")}
    sys.modules["agentoodle.llm.ollama"] = fake_ollama
    sys.modules["agentoodle.llm.roles"] = fake_roles
    sys.modules["agentoodle.turns"] = fake_turns
    try:
        tok = sup.DONE_STEPS.set([
            "mcp__ai_browser__browser_new_tab(url=https://example-shop.test) -> ok",
            "mcp__ai_browser__browser_get_visible_text -> ok",
        ])
        try:
            ok, _why = asyncio.run(
                sup.review(
                    "Export December orders to Excel",
                    "mcp__python__run_python",
                    {"code": "import pandas as pd"},
                    done_steps=sup.DONE_STEPS.get(),
                )
            )
        finally:
            sup.DONE_STEPS.reset(tok)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v

    assert ok is True
    assert "COMPLETED STEPS ALREADY PERFORMED IN THIS JOB" in str(captured["user"])
    assert "browser_get_visible_text" in str(captured["user"])
    # Ensure interaction.py stays strictly site-agnostic (zero hardcoded site/month terms)
    inter_src = (Path(__file__).resolve().parents[1] / "src" / "agentoodle" / "ai_browser" / "interaction.py").read_text(encoding="utf-8").lower()
    assert "blinkit" not in inter_src and "instagram" not in inter_src and "november" not in inter_src
