"""Tool results must tell the truth: computer paths never land in the container, and inner failures are failures."""
from __future__ import annotations

import asyncio
from pathlib import Path

from agentoodle.integrations import mcp_bridge as bridge_module
from agentoodle.integrations.mcp_bridge import _inner_failure
from agentoodle.tools.gateway import tool_gateway


def test_inner_failure_is_detected():
    assert _inner_failure(['{"ok": false, "error": "not a table"}']) == "not a table"
    assert "Traceback" in _inner_failure(['{"exit_code": 1, "stderr": "Traceback: SyntaxError"}'])
    assert _inner_failure(['{"ok": true, "entries": []}']) == ""
    assert _inner_failure(["plain text"]) == ""


def test_windows_path_is_not_folded_into_workspace(monkeypatch, tmp_path):
    seen = {}

    async def fake_call(name, arguments):
        seen.update(arguments)
        return {"ok": True, "content": []}

    monkeypatch.setitem(bridge_module.mcp_bridge.external_tools, "mcp__filesystem__create_directory",
                        {"server": "filesystem", "remote_name": "create_directory"})
    monkeypatch.setattr(bridge_module.mcp_bridge, "call", fake_call)
    monkeypatch.setattr(tool_gateway, "_mcp_server_root", lambda server: Path(tmp_path))
    asyncio.run(tool_gateway._call_mcp(None, "mcp__filesystem__create_directory", {"path": "C:/Users/me/Desktop/x"}))
    assert seen["path"] == "C:/Users/me/Desktop/x"  # left as-is so the bridge refuses it with guidance
    asyncio.run(tool_gateway._call_mcp(None, "mcp__filesystem__create_directory", {"path": "reports/x"}))
    assert seen["path"] == str((Path(tmp_path) / "reports/x").resolve())


def test_double_escaped_text_arguments_are_unescaped():
    from agentoodle.tools.gateway import _fix_escaped_text
    fixed = _fix_escaped_text({"path": "a.md", "content": "# T\\n\\n- one\\n- two"})
    assert fixed["content"] == "# T\n\n- one\n- two"
    kept = _fix_escaped_text({"content": "real\nbreak and a literal \\n"})
    assert kept["content"] == "real\nbreak and a literal \\n"


def test_answer_stopped_by_length_is_continued():
    import asyncio
    from agentoodle.llm.ollama import OllamaClient

    class Fake(OllamaClient):
        def __init__(self):
            self.calls = 0

        async def _chat_once(self, messages, *a, **k):
            self.calls += 1
            if self.calls == 1:
                return {"content": "The answer starts", "_done_reason": "length", "_telemetry": {"completion_tokens": 5}}
            return {"content": " and ends here.", "_done_reason": "stop", "_telemetry": {"completion_tokens": 4}}

    fake = Fake()
    out = asyncio.run(fake.chat([{"role": "user", "content": "q"}]))
    assert out["content"] == "The answer starts and ends here." and out["_telemetry"]["continuations"] == 1
    json_reply = Fake()
    asyncio.run(json_reply.chat([{"role": "user", "content": "q"}], response_format="json"))
    assert json_reply.calls == 2          # asked for once more with room to finish, never glued together


def test_discovery_matches_whole_words_and_joined_names():
    from agentoodle.plugins.discovery import _compounds, _score, _words
    q = "open-meteo weather"
    words, comp = _words(q), _compounds(q)
    assert "openmeteo" in comp
    meteo = _score(words, "Open-Meteo Weather", "Current weather and forecasts", comp)
    openai = _score(words, "OpenAI Tools MCP Server", "image/audio generation", comp)
    assert meteo > 10 and openai == 0


def test_an_empty_list_of_programs_is_a_failed_look_and_not_nothing_installed(monkeypatch):
    from agentoodle.tools import gateway

    name, empty, full = "mcp__cua__list_apps", {"ok": True, "structured_content": {"apps": []}}, {"ok": True, "structured_content": {"apps": [{"name": "Excel"}]}}
    answers = [empty, full, empty, empty]

    async def call(tool, arguments):
        return dict(answers.pop(0))
    monkeypatch.setitem(gateway.mcp_bridge.external_tools, name, {"server": "cua", "remote_name": "list_apps"})
    monkeypatch.setattr(gateway.mcp_bridge, "call", call)
    look = lambda: asyncio.run(gateway.tool_gateway._call_mcp(None, name, {}))  # noqa: E731
    assert look()["structured_content"]["apps"] == [{"name": "Excel"}]
    failed = look()
    assert not failed["ok"] and "nothing about what is installed" in failed["error"] and not answers
