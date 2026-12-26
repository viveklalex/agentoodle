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
        got = [n.label for n in mm.memory_manager.relevant(db, None, "what pay can I expect", limit=1000, only_matches=True)]
        assert got[0] == "Salary for data engineers in Berlin" and got.count(got[0]) == 1 and "Weather in Chennai" in got[1:]      # found without a shared word, first and once; what is far off comes after it


def test_names_are_found_beside_what_is_only_near_in_meaning():
    near = {n: 1 - n / 100 for n in range(50)}
    assert mm._mixed(near, {40: 1.0, 41: 0.3}, 8) == [0, 1, 2, 40, 3, 4, 5, 41] and mm._mixed(near, {}, 3) == [0, 1, 2] and mm._mixed({}, {7: 0.5}, 8) == [7]


def test_recall_falls_back_to_words_without_embeddings(monkeypatch):
    monkeypatch.setattr(embeddings, "model", lambda: None)
    with SessionLocal() as db:
        db.add(MemoryNode(scope="shared", memory_type="ltm", node_type="fact", label="Weather in Chennai", content={}))
        db.commit()
        got = [n.label for n in mm.memory_manager.relevant(db, None, "Chennai weather", only_matches=True)]
        assert got == ["Weather in Chennai"]
