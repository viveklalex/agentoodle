"""What a search needs is in memory before somebody searches: also the memories only one agent may read."""
from agentoodle.db import SessionLocal
from agentoodle.llm import embeddings
from agentoodle.evomind import work
from agentoodle.models import Agent
from memory_rows import row


def test_all_memories_are_read_ahead_and_the_new_ones_after_a_job(monkeypatch):
    made = []

    def embed_many(texts):
        made.extend(texts)
        return [[1.0, 0.5] for _ in texts]

    monkeypatch.setattr(embeddings, "model", lambda: "ahead-test")
    monkeypatch.setattr(embeddings, "embed_many", embed_many)
    monkeypatch.setattr(embeddings, "_kept", {})

    def note(text):
        with SessionLocal() as db:
            agent = Agent(name=f"keeper of {text}", role="r")
            db.add(agent)
            db.flush()
            db.add(row(text, {"summary": text}, "private", agent, "finding"))
            db.commit()

    note("only one agent knows this")
    work.read_ahead()
    assert any("only one agent knows this" in t for t in made)
    made.clear()
    note("written in the job that just ended")
    work.read_ahead(after_a_job=True)
    assert any("written in the job that just ended" in t for t in made) and not any("only one agent knows this" in t for t in made)
