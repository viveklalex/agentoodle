"""What a model reads is never cut without a word (owner's rule, 2026-12-25): a long text was judged by its beginning, and nobody noticed."""
import asyncio
import json

import pytest

from agentoodle.hitl import supervisor
from agentoodle.llm import ollama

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


def test_the_reason_of_a_refusal_reaches_the_agent_whole(monkeypatch):
    """An agent read "it starts a program, uses localhost HTTP, an." and could not tell what was wrong (2026-12-26)."""
    import asyncio
    import json

    from agentoodle.hitl import supervisor

    reason = "word " * 200 + "the end"

    class Client:
        async def chat(self, *a, **k):
            return {"content": json.dumps({"requested": True, "needed_step": True, "sends": True, "reason": reason})}

    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient", Client)
    allowed, why = asyncio.run(supervisor.review("goal", "tool", {}))
    assert not allowed and why.endswith("the end")
