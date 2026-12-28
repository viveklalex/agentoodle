"""End-to-end contract tests for the Living Interactive Table Mini-App (chat.js + loop.py + index.html)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHAT_JS = ROOT / "src" / "agentoodle" / "static" / "chat.js"
STYLE_CSS = ROOT / "src" / "agentoodle" / "static" / "style.css"
INDEX_HTML = ROOT / "src" / "agentoodle" / "static" / "index.html"
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def _run_chat_js(expr: str):
    if not shutil.which("node"):
        pytest.skip("node not installed")
    harness = r"""
const fs = require('fs');
const vm = require('vm');
const src = fs.readFileSync(process.argv[1], 'utf8');
const noop = () => {};
const el = () => ({
  addEventListener: noop, focus: noop, querySelector: () => null, querySelectorAll: () => [],
  classList: { add: noop, remove: noop, toggle: noop }, innerHTML: '', value: '', style: {},
});
const ctx = {
  console, Intl, Map, Set, JSON, Math, Date, Number, String, Boolean, Array, RegExp, Object, Error,
  Promise, setTimeout: noop, setInterval: noop, clearTimeout: noop, clearInterval: noop,
  encodeURIComponent, decodeURIComponent, parseInt, parseFloat,
  localStorage: { getItem: () => null, setItem: noop, removeItem: noop },
  location: { hash: '', origin: 'http://localhost:8001' },
  document: { getElementById: el, querySelector: () => null, querySelectorAll: () => [], addEventListener: noop, createElement: el, body: el() },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  navigator: { clipboard: { writeText: async () => {} } },
  URL: { createObjectURL: () => 'blob:x', revokeObjectURL: noop },
  MutationObserver: function () { this.observe = noop; this.disconnect = noop; },
  CSS: { escape: s => String(s) },
  escapeHtml: s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;'),
  api: async () => [],
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(src, ctx, { filename: 'chat.js' });
const result = vm.runInContext(process.argv[2], ctx);
process.stdout.write(JSON.stringify(result));
"""
    proc = subprocess.run(["node", "-e", harness, str(CHAT_JS), expr], capture_output=True, text=True, check=True, timeout=15)
    return json.loads(proc.stdout)


def test_chat_js_syntax_valid():
    if not shutil.which("node"):
        pytest.skip("node not installed")
    proc = subprocess.run(["node", "--check", str(CHAT_JS)], capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0, proc.stderr


def test_gfm_table_renders_living_mini_app_with_filter_pills():
    md = "\n".join([
        "| Scenario ID | Name | Active |",
        "| --- | --- | --- |",
        "| HghRskCtBM1 | Business Medium | Yes |",
        "| HghRskCtBH | Business High | Yes |",
        "| HstRskCtWrB | Wire Business | No |",
    ])
    html = _run_chat_js(f"window.renderMarkdown({json.dumps(md)})")
    assert 'class="lt-card"' in html
    assert 'data-lt-pill="Yes"' in html and "Yes (2)" in html
    assert 'data-lt-pill="No"' in html and "No (1)" in html
    assert "Copy TSV" in html and "Export CSV" in html
    assert "Verified Table" in html
    assert "lt-chk-all" in html and "lt-sort" in html


def test_outer_pipe_optional_gfm_table():
    md = "\n".join([
        "Col A | Col B | Status",
        "--- | --- | ---",
        "1 | Alpha | Open",
        "2 | Beta | Open",
        "3 | Gamma | Closed",
    ])
    html = _run_chat_js(f"window.renderMarkdown({json.dumps(md)})")
    assert 'class="lt-card"' in html
    assert 'data-lt-pill="Open"' in html
    assert 'data-lt-pill="Closed"' in html


def test_rescues_excel_numbered_pipe_list_automatically():
    md = "\n".join([
        'Typology: "High-risk country (corridor)" — 3 scenarios.',
        "",
        "List (Scenario ID | Name | Description | Active):",
        "1. HghRskCtBM1 | High Risk Business Medium | Monthly high risk txns. | Yes",
        "2. HghRskCtBH | High Risk Business High | Monthly high risk txns. | Yes",
        "3. HstRskCtWrB | Highest Risk Wire Business | Wires >= $15,600. | No",
    ])
    html = _run_chat_js(f"window.renderMarkdown({json.dumps(md)})")
    assert 'class="lt-card"' in html
    assert "Auto-structured" in html
    assert "Scenario ID" in html and "Description" in html
    assert 'data-lt-pill="Yes"' in html and "Yes (2)" in html
    assert 'data-lt-pill="No"' in html and "No (1)" in html


def test_xss_escaped_and_csv_formula_injection_neutralized():
    md = "\n".join([
        "| ID | Note |",
        "| --- | --- |",
        '| 1 | <img src=x onerror=alert(1)> |',
        "| 2 | ok |",
    ])
    html = _run_chat_js(f"window.renderMarkdown({json.dumps(md)})")
    assert "<img src=x onerror=" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html

    assert _run_chat_js("window.AgentoodleTables.csvCell('=CMD|calc')") == "'=CMD|calc"
    assert _run_chat_js("window.AgentoodleTables.csvCell('+1+2')") == "'+1+2"
    assert _run_chat_js("window.AgentoodleTables.csvCell('@SUM(A1)')") == "'@SUM(A1)"
    assert _run_chat_js("window.AgentoodleTables.csvCell('-42.5')") == "-42.5"
    assert _run_chat_js("window.AgentoodleTables.csvCell('a, \"b\"')") == '"a, ""b"""'


def test_prompt_mandates_gfm_tables_and_assets_cache_busted():
    from agentoodle.core import loop as core_loop

    assert "GitHub-Flavored Markdown table" in core_loop.HOW
    assert "never as a numbered pipe list" in core_loop.HOW

    import re

    html = INDEX_HTML.read_text(encoding="utf-8")
    assert re.search(r"style\.css\?v=\d+", html)
    assert re.search(r"chat\.js\?v=\d+", html)
    assert ".lt-card" in STYLE_CSS.read_text(encoding="utf-8")
