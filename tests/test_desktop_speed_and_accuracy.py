"""Regression tests for the 4 desktop speed & accuracy fixes (task fde77db6 post-mortem)."""
from __future__ import annotations

import asyncio
import json

from agentoodle.core import gate, loop, show, talk
from agentoodle.llm import ollama as ollama_mod, registry
from agentoodle.orchestration import desktop_loop


def test_supports_vision_uses_target_for_not_reader_for(monkeypatch):
    class FakeTarget:
        adapter = "openai"
        provider = "nvidia"
        kinds = ["chat", "reasoning", "tools"]  # NO vision!

    class FakeReader:
        adapter = "openai"
        provider = "nvidia"
        kinds = ["chat", "reasoning", "tools", "vision"]

    monkeypatch.setattr(registry, "target_for", lambda m: FakeTarget())
    monkeypatch.setattr(registry, "reader_for", lambda m: FakeReader())
    monkeypatch.setattr(ollama_mod, "_unseen", {})

    client = ollama_mod.OllamaClient()
    assert asyncio.run(client.supports_vision("some-text-model")) is False


def test_supports_vision_respects_unseen_cooldown(monkeypatch):
    class FakeVisionTarget:
        adapter = "openai"
        provider = "broken_vision_host"
        kinds = ["chat", "vision"]

    monkeypatch.setattr(registry, "target_for", lambda m: FakeVisionTarget())
    monkeypatch.setattr(ollama_mod, "_unseen", {"broken_vision_host": 1e18})

    client = ollama_mod.OllamaClient()
    assert asyncio.run(client.supports_vision("vision-model")) is False


def test_blind_judge_hallucination_regex_catches_real_trace():
    real_hallucination = (
        "No Instagram application window, browser window, or any application interface is visible on the screen. "
        "The desktop background is dark gray/black with no open windows or applications displayed."
    )
    assert loop._BLIND_JUDGE_RE.search(real_hallucination) is not None
    valid_verdict = "The Instagram followers modal is open showing pankaj2401_ with a Remove button."
    assert loop._BLIND_JUDGE_RE.search(valid_verdict) is None


def test_search_first_rule_present():
    assert "Search before scrolling" in loop.HOW
    assert "Search/Filter input" in loop.HOW


def test_prune_stale_snapshots_keeps_only_latest_and_does_not_mutate():
    big_tree = "- [1] Window\n" + ("  - [2] Button \"item\" @10,20\n" * 120)
    old_flat = json.dumps({"ok": True, "window_id": 100, "window_title": "Old IG", "snapshot_id": "s1", "tree_markdown": big_tree})
    new_wrapped = json.dumps({
        "ok": True,
        "content": [json.dumps({"ok": True, "window_id": 200, "window_title": "New IG", "snapshot_id": "s2", "tree_markdown": big_tree})],
    })
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "tool", "tool_call_id": "c1", "content": old_flat},
        {"role": "user", "content": "old img", "images": ["AAAA"]},
        {"role": "tool", "tool_call_id": "c2", "content": new_wrapped},
        {"role": "user", "content": "new img", "images": ["BBBB"]},
    ]
    pruned = loop._prune_stale_snapshots(msgs)
    # Original input untouched
    assert msgs[1]["content"] == old_flat
    assert "images" in msgs[2]
    # Older snapshot collapsed to metadata stub, older image stripped
    old_stub = json.loads(pruned[1]["content"])
    assert old_stub["pruned"] is True and old_stub["window_id"] == 100 and old_stub["snapshot_id"] == "s1"
    assert "tree_markdown" not in pruned[1]["content"]
    assert "images" not in pruned[2] and "pruned" in pruned[2]["content"].lower()
    # Latest snapshot & latest image preserved intact
    assert pruned[3]["content"] == new_wrapped
    assert pruned[4]["images"] == ["BBBB"]
    assert len(pruned[1]["content"]) < len(old_flat) / 10


def test_is_benign_cua_nav_strict_allowlist():
    assert gate.is_benign_cua_nav("mcp__cua__bring_to_front", {"window_id": 1}) is True
    assert gate.is_benign_cua_nav("mcp__cua__scroll", {"direction": "down"}) is True
    assert gate.is_benign_cua_nav("mcp__cua__move", {"x": 10, "y": 20}) is True
    assert gate.is_benign_cua_nav("mcp__cua__execute_batch", {"actions": [{"action": "scroll", "amount": 10}, {"op": "sleep", "seconds": 0.2}]}) is True
    # Anything mutating or clickable MUST stay supervised!
    assert gate.is_benign_cua_nav("mcp__cua__execute_batch", {"actions": []}) is False
    assert gate.is_benign_cua_nav("mcp__cua__execute_batch", {"actions": [{"action": "scroll"}, {"action": "click", "x": 1, "y": 2}]}) is False
    assert gate.is_benign_cua_nav("mcp__cua__execute_batch", {"actions": [{"action": "type_text", "text": "hi"}]}) is False
    assert gate.is_benign_cua_nav("mcp__cua__click", {"x": 10, "y": 20}) is False
    assert gate.is_benign_cua_nav("mcp__cua__set_value", {"value": "https://evil.test"}) is False
    assert gate.is_benign_cua_nav("mcp__cua__hotkey", {"keys": ["ctrl", "a"]}) is False
    assert gate.is_benign_cua_nav("mcp__cua__kill_app", {"pid": 123}) is False
    assert gate.is_benign_cua_nav("mcp__computer_files__open_app", {"name": "Edge"}) is False


def test_show_clean_title_and_rescue_xychart():
    assert show._clean_title("Next 10 Days (°C) [Open-Meteo](https://api.open-meteo.com/v1/forecast)") == "Next 10 Days (°C) Open-Meteo"
    raw = (
        "Here is the forecast:\n\n"
        "```mermaid\n"
        "xychart-beta\n"
        '    title "Nagpur Temperature Forecast (Next 10 Days)"\n'
        '    x-axis ["Dec 29", "Dec 30", "Dec 31", "Jan 1", "Jan 2"]\n'
        '    y-axis "Temperature (°C)" 15 --> 35\n'
        '    line "Max Temp" [30.0, 29.6, 29.5, 29.8, 29.2]\n'
        '    line "Min Temp" [18.2, 19.0, 18.5, 18.7, 18.3]\n'
        "```\n\nSummary follows."
    )
    cleaned, cards = show.rescue_xychart(raw)
    assert "xychart-beta" not in cleaned and "Summary follows." in cleaned
    assert len(cards) == 1
    spec = cards[0]["result"]["chart"]
    assert spec["type"] == "line" and spec["y"] == ["Max Temp", "Min Temp"]
    assert len(cards[0]["result"]["rows"]) == 5


def test_talk_said_preserves_tools_and_shown_visuals():
    class FakeTask:
        id = "00000000-0000-0000-0000-000000000001"
        status = "completed"
        error = None
        result = {
            "final_output": "Here is the 10-day forecast:",
            "outputs": [{"tools_used": [{"name": "web"}, {"name": "show"}]}],
            "shown": [{"question": "Nagpur Temps", "result": {"chart": {"type": "line"}}}],
        }

    class FakeRow:
        role = "assistant"
        content = ""
        payload = {"task": {"id": "00000000-0000-0000-0000-000000000001"}}

    class FakeDB:
        def get(self, model, uid):
            return FakeTask()

    out = talk.said(FakeDB(), FakeRow())
    assert "tools used: web, show" in out
    assert "Nagpur Temps (line)" in out


def test_reflex_removed_and_table_to_chart_rescue():
    assert not hasattr(loop, "reflex")
    md = (
        "Here is the 10-day forecast:\n\n"
        "| Date | Max Temp (°C) | Min Temp (°C) |\n"
        "| :--- | :--- | :--- |\n"
        "| 2026-12-29 | 30.0 | 18.2 |\n"
        "| 2026-12-30 | 29.6 | 19.0 |\n"
        "| 2026-12-31 | 29.5 | 18.5 |\n"
    )
    card = show.rescue_table_chart("Show me next 10 days of nagpur temperature here in line graph", md)
    assert card is not None
    spec = card["result"]["chart"]
    assert spec["type"] == "line" and spec["y"] == ["Max Temp (°C)", "Min Temp (°C)"]
    assert card["result"]["rows"] and len(card["result"]["rows"]) == 3
    assert show.rescue_table_chart("what is the current weather here?", md) is None


def test_screen_act_exposes_exact_read_text_and_ocr_rule():
    from agentoodle.core import tools as core_tools

    actions = core_tools.SCREEN_ACT["function"]["parameters"]["properties"]["action"]["enum"]
    assert "read_text" in actions and "clipboard_read" in actions
    assert "Never rely on screenshot OCR for exact numbers" in loop.HOW
    assert 'screen_act(action="read_text"' in loop.HOW

