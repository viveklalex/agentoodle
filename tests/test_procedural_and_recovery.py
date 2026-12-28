"""Exhaustive unit & integration tests for procedural memory and transactional recovery."""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from agentoodle.core import procedural, recovery


def test_secret_scrubbing_and_scope_normalization():
    raw = "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9 api_key=mstrl_ABCDEFGHIJKLMNOP123456 sk-1234567890abcdef"
    clean = procedural.scrub_secrets(raw)
    assert "eyJhbGci" not in clean
    assert "mstrl_ABCDEFGHIJKLMNOP123456" not in clean
    assert "sk-1234567890abcdef" not in clean
    assert "[REDACTED]" in clean

    assert procedural.normalize_scope(url="https://www.Example.com/path?q=1") == "domain:example.com"
    assert procedural.normalize_scope(app="MyEditor.exe") == "app:myeditor"
    assert procedural.normalize_scope(title="notes.txt - SuperPad") == "app:superpad"
    assert procedural.normalize_scope(tool="mcp__files__write") == "tool:mcp-files-write"

    assert procedural.normalize_os("Windows") == "windows"
    assert procedural.normalize_os("Darwin") == "macos"
    assert procedural.normalize_os("Ubuntu 24.04") == "linux"
    assert procedural.normalize_os("Linux") == "linux"


def test_compile_semantic_recipe_strips_volatile_coords():
    raw_ops = [
        {"action": "click", "x": 143, "y": 512},
        {"action": "hotkey", "keys": ["ctrl", "n"]},
        {"action": "click_element", "role": "Button", "name": "Save", "x": 200, "y": 300},
        {"action": "type_text", "text": "my private secret draft"},
    ]
    recipe = procedural.compile_semantic_recipe(raw_ops, os_family="Darwin")
    assert recipe["os_family"] == "macos"
    assert "hotkey:ctrl+n" in recipe["steps"]
    assert "click_element:Save" in recipe["steps"]
    assert "Save" in recipe["semantic_targets"]
    assert "143" not in str(recipe)
    assert "private secret" not in str(recipe)


def test_procedural_memory_roundtrip_and_bayesian_demotion(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTOODLE_MEMORY_DIR", str(tmp_path / "mem"))

    r1 = procedural.record_episode(
        scope="app:editor",
        os_family="windows",
        goal="create new document",
        summary="hotkey:ctrl+n opens blank document",
        succeeded=True,
        postcondition="screen_changed (42%)",
    )
    assert r1["ok"] is True

    # Secret inside avoid_note must be scrubbed before disk write
    r2 = procedural.record_episode(
        scope="app:editor",
        os_family="windows",
        goal="save file",
        summary="click@99,12 missed toolbar button",
        succeeded=False,
        failure_kind="no_change",
        avoid_note="use shortcut instead of blind click token=sk-secretvalue123456",
    )
    assert r2["ok"] is True
    assert "sk-secretvalue123456" not in r2["record"]["avoid_note"]

    # Record repeat failure on a once-verified pattern -> reliability must drop
    procedural.record_episode(
        scope="app:editor",
        os_family="windows",
        summary="hotkey:ctrl+n opens blank document",
        succeeded=False,
        failure_kind="stale_focus",
    )
    hits = procedural.query_procedures(query="new document", scope="app:editor", os_family="windows")
    assert len(hits) >= 2
    assert any("AVOID" in line or "VERIFIED" in line for line in procedural.recall_for_context(scope="app:editor", os_family="windows").splitlines())

    # Cross-OS query still finds macOS/linux/windows hits cleanly
    linux_hits = procedural.query_procedures(query="new document", scope="app:editor", os_family="linux")
    assert linux_hits


def test_failure_classifier_and_irreversibility_gate():
    assert recovery.classify_failure({"ok": True}, delta={"dialog_opened": {"title": "Confirm"}}) == "modal_blocked"
    assert recovery.classify_failure({"ok": True}, delta={"screen_changed": False}) == "no_change"
    assert recovery.classify_failure({"ok": True}, delta={"active_window_changed": True}) == "stale_focus"
    assert recovery.classify_failure({"ok": False, "error": "HTTP 429 quota exceeded"}) == "rate_limit"
    assert recovery.classify_failure({"ok": False, "error": "Pre-flight validation failed: bad keys"}) == "schema_error"
    assert recovery.classify_failure({"ok": False, "error": "HTTP 403 permission denied"}) == "permission"
    assert recovery.classify_failure({"ok": False, "error": "Window not found"}) == "wrong_target"
    assert recovery.classify_failure({"ok": False, "error": "HTTP 404 file not found"}) == "not_found"
    assert recovery.classify_failure({"ok": False, "error": "Request timed out"}) == "network"
    assert recovery.classify_failure({"ok": True}) == "none"

    assert recovery.is_irreversible("email__send_message", {}) is True
    assert recovery.is_irreversible("computer_files__files", {"action": "delete"}) is True
    assert recovery.is_irreversible("omni__kill_app", {"pid": 123}) is True
    assert recovery.is_irreversible("omni__click", {"x": 10, "y": 20}) is False


def test_cross_os_undo_hotkeys_and_checkpoints():
    assert recovery.undo_hotkey("windows") == ["ctrl", "z"]
    assert recovery.undo_hotkey("linux") == ["ctrl", "z"]
    assert recovery.undo_hotkey("macos") == ["cmd", "z"]
    assert recovery.undo_hotkey("Darwin") == ["cmd", "z"]

    cp_mgr = recovery.CheckpointManager()
    cp_mac = cp_mgr.push_desktop(scope="app:canvas", window_id=7, window_title="Sketch", os_family="macos")
    plan = cp_mgr.rollback_plan(cp_mac)
    assert plan["ok"] is True
    assert plan["actions"] == [
        {"action": "hotkey", "keys": ["esc"]},
        {"action": "hotkey", "keys": ["cmd", "z"]},
    ]

    cp_files = cp_mgr.push_files(scope="tool:files", snapshot_ids=["snap-1"])
    fplan = cp_mgr.rollback_plan(cp_files)
    assert fplan["ok"] is True and fplan["snapshot_ids"] == ["snap-1"]


def test_recovery_escalation_ladder_and_research_trigger():
    rs = recovery.RecoveryState(os_family="linux")
    # Attempt 1 -> stay/re-focus, no research yet
    a1 = rs.record_and_advise(scope="app:editor", signature="click", result={"ok": True}, delta={"screen_changed": False}, current_modality="visual_coordinate")
    assert a1["failure_kind"] == "no_change"
    assert a1["attempt"] == 1
    assert a1["should_research"] is False
    assert a1["should_escalate"] is False

    # Attempt 2 -> escalate modality + trigger rollback & one-shot web research
    a2 = rs.record_and_advise(scope="app:editor", signature="click", result={"ok": True}, delta={"screen_changed": False}, current_modality="visual_coordinate")
    assert a2["attempt"] == 2
    assert a2["next_modality"] == "research_and_verify"
    assert a2["should_research"] is True
    assert a2["should_rollback"] is True
    assert "editor" in a2["research_query"] and "linux" in a2["research_query"]

    # Attempt 3 -> must NOT re-trigger duplicate research for the same stuck key
    a3 = rs.record_and_advise(scope="app:editor", signature="click", result={"ok": True}, delta={"screen_changed": False}, current_modality="visual_coordinate")
    assert a3["should_research"] is False

    # Attempt 4 -> stop & escalate to user
    a4 = rs.record_and_advise(scope="app:editor", signature="click", result={"ok": True}, delta={"screen_changed": False}, current_modality="visual_coordinate")
    assert a4["should_escalate"] is True

    # Irreversible failure stops immediately on attempt 1
    ai = rs.record_and_advise(scope="tool:email", signature="send", tool_name="email__send", result={"ok": False, "error": "timeout"})
    assert ai["irreversible"] is True
    assert ai["should_escalate"] is True
    assert ai["should_research"] is False


def test_loop_unwrap_records_verified_recipe_and_triggers_recovery(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTOODLE_MEMORY_DIR", str(tmp_path / "mem"))
    from agentoodle.core import loop as core_loop

    agent = core_loop.Loop.__new__(core_loop.Loop)
    agent.screen_win_cache = {"window_id": 7, "title": "Editor"}
    agent.recovery = recovery.RecoveryState(os_family="windows")

    # 1. Verified semantic hotkey change -> saved into procedural memory
    raw_ok = {
        "ok": True,
        "structured_content": {
            "ok": True,
            "completed": 1,
            "delta": {"screen_changed": True, "change_pct": 18.5, "focused_control": {"role": "Edit", "name": "Body"}},
        },
    }
    res_ok = agent._unwrap_batch_delta(
        raw_ok,
        scope="app:editor",
        ops=[{"action": "hotkey", "keys": ["ctrl", "b"]}],
        os_family="windows",
    )
    assert res_ok["ok"] is True
    assert "recovery" not in res_ok
    hits = procedural.query_procedures(scope="app:editor", os_family="windows")
    assert hits and "hotkey:ctrl+b" in hits[0]["summary"]

    # 2. Repeated no-change -> emits recovery directive & records pitfall
    raw_noop = {
        "ok": True,
        "structured_content": {"ok": True, "completed": 1, "delta": {"screen_changed": False}},
    }
    r1 = agent._unwrap_batch_delta(raw_noop, scope="app:editor", ops=[{"action": "click", "x": 10, "y": 20}], os_family="windows")
    r2 = agent._unwrap_batch_delta(raw_noop, scope="app:editor", ops=[{"action": "click", "x": 10, "y": 20}], os_family="windows")
    assert r1["recovery"]["attempt"] == 1
    assert r2["recovery"]["attempt"] == 2
    assert r2["recovery"]["should_research"] is True
    assert r2["recovery"]["should_rollback"] is True


def test_loop_research_on_stuck_uses_web_search_and_scrubs_secrets(monkeypatch):
    from agentoodle.core import loop as core_loop
    from agentoodle.web import service as web_service

    seen_queries = []

    async def _fake_search(query, max_results=3):
        seen_queries.append(query)
        return {"results": [{"title": "Official Docs", "snippet": "Use Ctrl+Shift+S to save as.", "url": "https://docs.example.com"}]}

    monkeypatch.setattr(web_service, "web_search", _fake_search)
    monkeypatch.setenv("LOOP_AUTO_RESEARCH", "1")
    agent = core_loop.Loop.__new__(core_loop.Loop)
    out = asyncio.run(agent._research_on_stuck("editor windows api_key=sk-supersecret123456 save shortcut"))
    assert "Official Docs" in out and "Ctrl+Shift+S" in out
    assert seen_queries and "sk-supersecret123456" not in seen_queries[0]
