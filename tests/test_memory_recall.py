"""Recall by meaning: a differently worded request finds the memory; unrelated memories stay out; duplicates collapse."""
from agentoodle.db import SessionLocal
from agentoodle.llm import embeddings
from agentoodle.memory import manager as mm
from agentoodle.models import MemoryNode

TOPICS = {"salary": [1.0, 0.0, 0.0], "pay": [0.95, 0.31, 0.0], "berlin": [0.9, 0.0, 0.43], "weather": [0.0, 0.0, 1.0]}


def fake_embed(texts):
    out = []
    for t in texts:
        t = t.lower()
        out.append(next((v for k, v in TOPICS.items() if k in t), [0.0, 1.0, 0.0]))
    return out


def test_recall_by_meaning(monkeypatch):
    monkeypatch.setattr(embeddings, "model", lambda: "fake-embed")
    monkeypatch.setattr(embeddings, "embed_many", fake_embed)
    with SessionLocal() as db:
        for label in ["Salary for data engineers in Berlin", "Salary for data engineers in Berlin", "Weather in Chennai"]:
            db.add(MemoryNode(scope="shared", memory_type="ltm", node_type="fact", label=label, content={"v": label}))
        db.commit()
        got = [n.label for n in mm.memory_manager.relevant(db, None, "what pay can I expect", only_matches=True)]
        assert got == ["Salary for data engineers in Berlin"]          # found without a shared word, once, no weather


def test_recall_falls_back_to_words_without_embeddings(monkeypatch):
    monkeypatch.setattr(embeddings, "model", lambda: None)
    with SessionLocal() as db:
        db.add(MemoryNode(scope="shared", memory_type="ltm", node_type="fact", label="Weather in Chennai", content={}))
        db.commit()
        got = [n.label for n in mm.memory_manager.relevant(db, None, "Chennai weather", only_matches=True)]
        assert got == ["Weather in Chennai"]
