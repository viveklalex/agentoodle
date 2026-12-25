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


def test_no_code_puts_the_agents_of_a_plan_together():
    """The person asked for three agents, the model planned three, and one did all of it and spoke of three (2026-12-25)."""
    from agentoodle.planning.prompt_planner import PlannedAgent, PromptPlan, prompt_planner
    steps = [("write", []), ("correct", ["write"]), ("read", ["correct"])]
    chain = PromptPlan(summary="s", run_now=True, agents=[
        PlannedAgent(key="lead", name="Leader", role="coordinator", system_prompt="Lead the job well.", depends_on=["read"]),
        *(PlannedAgent(key=k, name=k.title(), parent_key="lead", depends_on=d, system_prompt=f"You {k} the memories.") for k, d in steps)])
    prompt_planner._enforce_job_structure(chain)
    assert [a.key for a in chain.agents] == ["lead", "write", "correct", "read"] and not hasattr(prompt_planner, "_merge_sequential_chain")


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
