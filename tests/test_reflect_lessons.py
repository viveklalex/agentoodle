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
