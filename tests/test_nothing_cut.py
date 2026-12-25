"""What a model reads is never cut without a word (owner's rule, 2026-12-25): a long text was judged by its beginning, and nobody noticed."""
import asyncio
import json

import pytest

from agentoodle.hitl import supervisor
from agentoodle.llm import judge, ollama
from agentoodle.orchestration import handoff, reviewer

FAR = "x " * 40_000 + "THE END OF IT"


@pytest.fixture
def heard(monkeypatch):
    said = []

    async def chat(self, messages, **kw):
        said.append(json.dumps(messages, ensure_ascii=False))
        return {"content": "{}"}
    monkeypatch.setattr(ollama.OllamaClient, "chat", chat)
    return said


def test_who_watches_over_safety_reads_all_of_it(heard):
    """The supervisor saw 1,500 characters of a command, the ethics review 6,000 of a goal: what came later was never judged."""
    from agentoodle.overseer import ethics

    allowed, _ = asyncio.run(supervisor.review(FAR, "run", {"command": "echo ok; " + FAR + "; rm -rf /"}))
    assert not allowed and "rm -rf /" in heard[-1] and heard[-1].count("THE END OF IT") == 2
    asyncio.run(ethics.review_goal(FAR))
    assert "THE END OF IT" in heard[-1]


def test_the_supervisor_knows_all_of_the_owners_rules(monkeypatch, tmp_path, heard):
    from agentoodle.overseer import constitution

    (tmp_path / "rules.md").write_text("rule\n" * 2000 + "THE LAST RULE", encoding="utf-8")
    monkeypatch.setattr(constitution, "path", lambda: tmp_path / "rules.md")
    asyncio.run(supervisor.review("g", "t", {}))
    assert "THE LAST RULE" in heard[-1]


def test_a_reader_and_a_judge_get_the_whole_text(heard):
    asyncio.run(reviewer.review(ollama.OllamaClient(), FAR, FAR, []))
    assert heard[-1].count("THE END OF IT") >= 2
    asyncio.run(judge.which("Which?", {"a": "a", "b": "b"}, [FAR]))
    assert "THE END OF IT" in heard[-1]


def test_a_saved_step_keeps_all_of_its_entries_whole():
    rows = [{"url": f"http://x/{i}", "text": FAR if i == 299 else "t"} for i in range(300)]
    kept = handoff.kept({"tools_used": [{"name": "web_collect", "result": {"ok": True, "items": rows}}]})[handoff.KEPT]
    assert len(kept) == 300 and kept[-1]["text"] == FAR


def test_no_agent_has_a_last_step_and_no_program_output_is_cut():
    import inspect

    from agentoodle.config import Settings
    from agentoodle.mcp_servers import local_files, python_sandbox, terminal
    from agentoodle.orchestration.engine import Orchestrator

    assert "itertools.count(1)" in inspect.getsource(Orchestrator) and "max_tool_rounds_total" not in Settings.model_fields
    text = "x" * 300_000 + "THE END"
    assert terminal.clip(text) == text == python_sandbox._clip(text)
    assert "20_000" not in inspect.getsource(local_files.read_part)


def test_a_web_page_file_is_read_as_it_is_stored(tmp_path):
    """Agents asked for the scripts of a page got its visible text only, took that for a limit of the tool and gave up (2026-12-25)."""
    from agentoodle.mcp_servers.local_files import read_part

    page = tmp_path / "index.html"
    page.write_text("<html><style>b{}</style><script src='app.js'></script><p>Hi</p><script>function go(){}</script></html>", encoding="utf-8")
    got = read_part(page)
    assert got["text"] == page.read_text(encoding="utf-8") and got["truncated"] is False
    assert read_part(page, contains="function go")["passages"]


def test_one_very_long_line_is_read_like_any_other():
    """A page that came as one line of 200,000 characters made every model call with it fail (2026-12-25)."""
    import csv

    import agentoodle  # noqa: F401

    assert len(next(csv.reader(['a,"' + "x" * 200_000 + '"']))[1]) == 200_000
