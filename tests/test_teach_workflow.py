"""Comprehensive tests for Bet #2: Show Me Once (omni_desktop.recorder + core.macro_compiler)."""
from __future__ import annotations

import io
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.core import macro_compiler
from agentoodle.evomind import cdm
from agentoodle.omni_desktop.base import CaptureResult, WindowInfo
from agentoodle.omni_desktop.recorder import WorkflowRecorder


def _png(color=(255, 255, 255)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (80, 60), color).save(buf, format="PNG")
    return buf.getvalue()


def test_recorder_captures_semantic_events_masks_secrets_and_ignores_agentoodle():
    step = {"i": 0}
    wins_seq = [
        [WindowInfo(window_id=1, pid=10, title="Chat · Agentoodle - Edge", app_name="msedge.exe", is_foreground=True)],
        [WindowInfo(window_id=2, pid=20, title="PRIME_Scenarios_by_Typology (1).xlsx - Excel", app_name="EXCEL.EXE", is_foreground=True)],
        [WindowInfo(window_id=2, pid=20, title="PRIME_Scenarios_by_Typology (1).xlsx - Excel", app_name="EXCEL.EXE", is_foreground=True)],
    ]
    focus_seq = [
        None,
        {"role": "Edit", "name": "Find", "value": "corridor token=sk-supersecret123456"},
        {"role": "PasswordBox", "name": "Password", "value": "MyRealPassword!"},
    ]
    pngs = [_png((255, 255, 255)), _png((20, 120, 240))]

    class _FakeDriver:
        def list_windows(self):
            idx = min(step["i"], len(wins_seq) - 1)
            return wins_seq[idx]

        def get_focused_element(self, window_id=0):
            idx = min(step["i"], len(focus_seq) - 1)
            return focus_seq[idx]

        def get_cursor_position(self):
            return (100, 120)

        def capture(self, window_id=0, max_dimension=480):
            p = pngs[min(step["i"], len(pngs) - 1)]
            return CaptureResult(png_bytes=p, width=80, height=60, source_width=800, source_height=600)

    rec = WorkflowRecorder(driver_factory=_FakeDriver)
    rec._sample_once(_FakeDriver())  # Agentoodle window -> ignored!
    assert len(rec._events) == 0

    step["i"] = 1
    rec._started_at = time.monotonic()
    rec._sample_once(_FakeDriver())
    step["i"] = 2
    rec._sample_once(_FakeDriver())

    trace = rec.stop()
    assert trace["ok"] is True
    assert trace["event_count"] >= 3
    joined = str(trace["events"])
    assert "Agentoodle" not in joined
    assert "sk-supersecret123456" not in joined
    assert "MyRealPassword!" not in joined
    assert "[REDACTED_PASSWORD]" in joined
    assert rec._last_png is None  # no raw image bytes retained after stop


@pytest.fixture
def kept(monkeypatch):
    """What is written down of a taught workflow."""
    rows = []
    monkeypatch.setattr(cdm, "record_episode", lambda **k: rows.append(k) or {"ok": True})
    return rows


def test_compile_trace_upgrades_excel_to_python_and_locks_send(kept):
    trace = {
        "os_family": "windows",
        "label": "",
        "events": [
            {"kind": "window_switch", "app": "EXCEL.EXE", "title": "PRIME_Scenarios_by_Typology (1).xlsx - Excel", "scope": "app:excel"},
            {"kind": "control_focus", "app": "EXCEL.EXE", "title": "PRIME_Scenarios_by_Typology (1).xlsx - Excel", "role": "Edit", "name": "Find", "value": "corridor", "scope": "app:excel", "delta": {"screen_changed": True, "change_pct": 12.4}},
            {"kind": "click", "app": "OUTLOOK.EXE", "title": "New Email - Outlook", "role": "Button", "name": "Send", "scope": "app:outlook"},
        ],
    }
    recipe = macro_compiler.compile_trace(trace, persist=True)
    assert "code_read_table" in recipe["modalities"]
    assert recipe["params"]["file_path"] == "PRIME_Scenarios_by_Typology (1).xlsx"
    assert recipe["params"]["search_term"] == "corridor"
    assert len(recipe["approval_locks"]) == 1
    assert "Send" in recipe["approval_locks"][0]
    assert "STOP & ASK BEFORE EXECUTING" in recipe["prompt"]
    assert "GitHub-Flavored Markdown table" in recipe["prompt"]
    assert recipe["suggested_cron"] == "0 9 * * 5"

    assert kept and kept[0]["scope"] == "app:excel" and "PRIME_Scenarios_by_Typology" in kept[0]["summary"]


def test_a_long_demonstration_is_kept_whole_and_every_filter_with_it(kept):
    url = "https://shop.example.com/list?category=shoes&size=42&max_price=80"
    pages = [{"kind": "window_switch", "app": "Google Chrome", "title": "Shop", "url": url, "scope": "domain:shop.example.com"}]
    for n in range(30):
        pages += [{"kind": "click", "app": "Google Chrome", "title": "Shop", "role": "Link", "name": f"Shoe {n}", "scope": "domain:shop.example.com"},
                  {"kind": "click", "app": "Google Chrome", "title": "Shop", "role": "Button", "name": "Next", "scope": "domain:shop.example.com"}]
    pages.append({**pages[-1]})
    recipe = macro_compiler.compile_trace({"os_family": "windows", "events": pages}, persist=True)
    assert recipe["step_count"] == 61                          # it had ended after 24 steps, and "Next" was kept once
    assert recipe["steps"][-1]["times"] == 2 and "(2 times)" in recipe["prompt"]
    assert recipe["params"]["category"] == "shoes" and recipe["params"]["max_price"] == "80"
    assert len(kept[0]["steps"]) == 61


def test_compile_trace_upgrades_linkedin_job_search_and_extracts_filters(kept):
    url = "https://www.linkedin.com/jobs/search/?keywords=Data%20Engineer&location=India&f_TPR=r86400"
    trace = {
        "os_family": "macos",
        "label": "Daily LinkedIn DE Search",
        "events": [
            {"kind": "window_switch", "app": "Google Chrome", "title": f"LinkedIn Jobs - {url}", "url": url, "scope": "domain:linkedin.com"},
            {"kind": "click", "app": "Google Chrome", "title": f"LinkedIn Jobs - {url}", "url": url, "role": "Button", "name": "Apply Now", "scope": "domain:linkedin.com"},
        ],
    }
    recipe = macro_compiler.compile_trace(trace, persist=True)
    assert "browser_semantic" in recipe["modalities"]
    assert recipe["params"]["keywords"] == "Data Engineer"
    assert recipe["params"]["location"] == "India"
    assert recipe["params"]["f_TPR"] == "r86400"
    assert recipe["suggested_cron"] == "30 8 * * *"
    assert "Deduplicate" in recipe["prompt"]
    assert "CAPTCHA" in recipe["prompt"]
    assert "Never click final Send / Submit / Apply" in recipe["prompt"]


def test_ui_and_routes_wired_cleanly():
    index_html = (ROOT / "src" / "agentoodle" / "static" / "index.html").read_text(encoding="utf-8")
    style_css = (ROOT / "src" / "agentoodle" / "static" / "style.css").read_text(encoding="utf-8")
    chat_js = (ROOT / "src" / "agentoodle" / "static" / "chat.js").read_text(encoding="utf-8")
    desktop_route = (ROOT / "src" / "agentoodle" / "api" / "routes" / "desktop.py").read_text(encoding="utf-8")
    desktop_host = (ROOT / "src" / "agentoodle" / "desktop_host.py").read_text(encoding="utf-8")

    import re

    assert 'id="chatTeachBtn"' in index_html
    assert re.search(r"style\.css\?v=\d+", index_html) and re.search(r"chat\.js\?v=\d+", index_html)
    assert ".teach-card" in style_css and ".teach-btn" in style_css
    assert "initTeachMode" in chat_js
    assert "/teach/status" in desktop_route and "/teach/stop" in desktop_route and "/teach/schedule" in desktop_route
    assert 'Route("/teach/{op}"' in desktop_host

    if shutil.which("node"):
        proc = subprocess.run(["node", "--check", str(ROOT / "src" / "agentoodle" / "static" / "chat.js")], capture_output=True, text=True, timeout=10)
        assert proc.returncode == 0, proc.stderr
