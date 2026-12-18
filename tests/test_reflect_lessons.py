"""Failures become reusable lessons in shared memory (self-improvement without retraining)."""
import asyncio

from agentoodle.db import SessionLocal
from agentoodle.models import MemoryNode, Task
from agentoodle.overseer import learning


def test_failed_job_writes_and_merges_a_lesson(monkeypatch):
    seen = []

    class Fake:
        async def chat(self, messages, **kw):
            seen.append(messages[-1]["content"])
            return {"content": "<think>x</think>Check the file exists before reading it."}
    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient", Fake)
    with SessionLocal() as db:
        t = Task(prompt="summarise report.pdf", status="failed", error="file not found")
        db.add(t); db.flush()
        out = asyncio.run(learning.reflect(db, t, "analyse a local PDF", [], ["read_file failed"]))
        db.flush()
        assert out == "Check the file exists before reading it."
        asyncio.run(learning.reflect(db, t, "analyse a local PDF", [], []))
        db.flush()
        node = db.query(MemoryNode).filter(MemoryNode.node_type == "lesson").one()
        assert node.scope == "shared" and node.content["failures_seen"] == 2
        assert "Check the file exists" in seen[-1]          # the earlier lesson is merged, not lost


def test_lesson_rewrites_learned_skill_but_never_owner_skill(monkeypatch):
    from agentoodle.models import Skill

    class Fake:
        async def chat(self, messages, **kw):
            return {"content": "Verify the URL loads before extracting."}
    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient", Fake)
    with SessionLocal() as db:
        t = Task(prompt="scrape prices", status="failed", error="timeout")
        db.add(t); db.flush()
        asyncio.run(learning.reflect(db, t, "web price scrape", [], []))
        db.flush()
        sk = db.query(Skill).filter(Skill.name == "learned-web-price-scrape").one()
        assert sk.source == "learned" and "Verify the URL" in sk.instructions
        sk.source, sk.instructions = "custom", "owner text"
        db.flush()
        asyncio.run(learning.reflect(db, t, "web price scrape", [], []))
        db.flush()
        assert db.query(Skill).filter(Skill.name == "learned-web-price-scrape").one().instructions == "owner text"
