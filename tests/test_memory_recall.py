"""Recall by meaning: a differently worded request finds the memory; unrelated memories stay out; duplicates collapse."""
from agentoodle.db import SessionLocal
from agentoodle.llm import embeddings
from agentoodle.evomind import recall
from memory_rows import row

TOPICS = {"salary": [1.0, 0.0, 0.0], "pay": [0.95, 0.31, 0.0], "berlin": [0.9, 0.0, 0.43], "weather": [0.0, 0.0, 1.0]}


def fake_embed(texts, **k):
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
            db.add(row(label, {"v": label}))
        db.commit()
        got = [n.label for n in recall.relevant(db, None, "what pay can I expect", limit=1000)]
        assert got[0] == "Salary for data engineers in Berlin" and got.count(got[0]) == 1 and "Weather in Chennai" in got[1:]      # found without a shared word, first and once; what is far off comes after it


def test_names_are_found_beside_what_is_only_near_in_meaning():
    near = {n: 1 - n / 100 for n in range(50)}
    assert recall.merged(near, {40: 1.0, 41: 0.3}, 4) == [40, 41, 0, 1] and recall.merged(near, {}, 3) == [0, 1, 2] and recall.merged({}, {7: 0.5}, 8) == [7]
    assert recall.merged({1: .9, 2: .8}, {2: .5}, 2) == [2, 1]                     # found by both stands before found by one


def test_recall_falls_back_to_words_without_embeddings(monkeypatch):
    monkeypatch.setattr(embeddings, "model", lambda: None)
    with SessionLocal() as db:
        db.add(row("Weather in Chennai", {}))
        db.commit()
        got = [n.label for n in recall.relevant(db, None, "Chennai weather")]
        assert got == ["Weather in Chennai"]
