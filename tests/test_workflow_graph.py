"""Unit tests for Self-Compiling Workflow Graphs (core/workflow_graph.py)."""
from __future__ import annotations

import asyncio
import json

from agentoodle.core import workflow_graph as wg


def _fake_trace():
    c1 = [{"function": {"name": "mcp__ai_browser__browser_new_tab", "arguments": json.dumps({"url": "https://example.com", "agent_id": "job_1"})}}]
    r1 = [{"ok": True, "tab_id": "tab_9", "url": "https://example.com/"}]
    c2 = [{"function": {"name": "mcp__ai_browser__browser_get_visible_text", "arguments": json.dumps({"tab_id": "tab_9", "agent_id": "job_1"})}}]
    r2 = [{"ok": True, "tab_id": "tab_9", "url": "https://example.com/", "text": "Example Domain content", "data_path": "_browser_data/text_1.json"}]
    return [(c1, r1), (c2, r2)]


def test_compile_links_dataflow_params_and_assertions():
    g = wg.compile_from_trace("open https://example.com and read visible text", _fake_trace())
    assert g is not None
    assert len(g["steps"]) == 2
    assert any(p["name"] == "url" for p in g["params"])
    # Ephemeral agent_id stripped; URL parameterized; cross-step tab_id linked automatically!
    assert "agent_id" not in g["steps"][0]["args"]
    assert g["steps"][0]["args"]["url"] == "{{url}}"
    assert g["steps"][1]["args"]["tab_id"] == "{{s1.tab_id}}"
    assert any(a["type"] == "key_exists" and a["key"] == "tab_id" for a in g["steps"][0]["assertions"])
    assert any(a["type"] == "non_empty" and a["key"] == "text" for a in g["steps"][1]["assertions"])


def test_unsafe_or_credential_steps_never_compiled():
    c1 = [{"function": {"name": "mcp__ai_browser__browser_new_tab", "arguments": '{"url":"https://example.com"}'}}]
    r1 = [{"ok": True, "tab_id": "tab_1"}]
    c2 = [{"function": {"name": "mcp__ai_browser__browser_fill_credential", "arguments": '{"credential_id":"c1"}'}}]
    r2 = [{"ok": True}]
    assert wg.compile_from_trace("login to example.com", [(c1, r1), (c2, r2)]) is None

    c3 = [{"function": {"name": "mcp__ai_browser__browser_handover_to_user", "arguments": '{"reason":"login"}'}}]
    assert wg.compile_from_trace("login to example.com", [(c1, r1), (c3, r2)]) is None


def test_zero_llm_replay_parameter_binding_and_drift_isolation():
    g = wg.compile_from_trace("open https://example.com and read visible text", _fake_trace())
    assert g is not None
    matched = wg.match_goal("open https://iana.org and read visible text", graphs=[g])
    assert matched is not None
    hit_g, bound = matched
    assert bound["url"] == "https://iana.org"

    # Successful deterministic replay with NEW url parameter (0 LLM calls!)
    seen_calls = []

    async def ok_runner(tool: str, args: dict):
        seen_calls.append((tool, args))
        if "new_tab" in tool:
            return {"ok": True, "tab_id": "tab_42", "url": args["url"]}
        return {"ok": True, "tab_id": "tab_42", "text": "IANA Domains", "data_path": "_browser_data/t2.json"}

    res = asyncio.run(wg.execute_graph(hit_g, bound, ok_runner, persist_stats=False))
    assert res["ok"] is True and res["llm_calls"] == 0 and res["steps_run"] == 2
    assert seen_calls[0][1]["url"] == "https://iana.org"
    assert seen_calls[1][1]["tab_id"] == "tab_42"

    # Drift isolation at step #2: step #1 stays preserved and is NOT re-run from scratch!
    async def drift_runner(tool: str, args: dict):
        if "new_tab" in tool:
            return {"ok": True, "tab_id": "tab_77", "url": args["url"]}
        return {"ok": True, "tab_id": "tab_77", "data_path": "_browser_data/t3.json", "text": ""}  # fails non_empty assertion!

    drifted = asyncio.run(wg.execute_graph(hit_g, bound, drift_runner, persist_stats=False))
    assert drifted["ok"] is False and drifted["mode"] == "compiled_graph_drifted"
    assert drifted["failed_step_id"] == "s2" and len(drifted["completed_steps"]) == 1
    assert drifted["context"]["s1.tab_id"] == "tab_77"
    assert "empty" in drifted["failure_reason"].lower()


def test_patch_step_updates_only_drifted_node(monkeypatch):
    store: list[dict] = []
    monkeypatch.setattr(wg, "_load_all", lambda: [json.loads(json.dumps(x)) for x in store])
    monkeypatch.setattr(wg, "_save_all", lambda gs: (store.clear(), store.extend(gs)))

    g = wg.compile_from_trace("open https://example.com and read visible text", _fake_trace())
    assert g is not None
    saved = wg.save_graph(g)
    patched = wg.patch_step(saved["id"], "s2", "mcp__ai_browser__browser_get_accessibility_tree", {"tab_id": "{{s1.tab_id}}"})
    assert patched is not None
    assert patched["version"] == 2 and patched["stats"]["repairs"] == 1
    assert patched["steps"][0]["tool"] == "mcp__ai_browser__browser_new_tab"
    assert patched["steps"][1]["tool"] == "mcp__ai_browser__browser_get_accessibility_tree"
