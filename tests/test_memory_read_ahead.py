"""What a search needs is in memory before somebody searches: also the memories only one agent may read."""
from agentoodle.db import SessionLocal
from agentoodle.llm import embeddings
from agentoodle.memory import warm
from agentoodle.models import Agent, MemoryNode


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
            db.add(MemoryNode(agent_id=agent.id, scope="private", memory_type="ltm", node_type="finding", label=text, content={"summary": text}))
            db.commit()

    note("only one agent knows this")
    warm._read()
    assert any("only one agent knows this" in t for t in made)
    made.clear()
    note("written in the job that just ended")
    warm._catch_up()
    assert any("written in the job that just ended" in t for t in made) and not any("only one agent knows this" in t for t in made)
