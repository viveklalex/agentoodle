"""What a fact, a name or a relation is, the model judges once; without its answer the careful choice holds."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from agentoodle.overseer.vault import labels, quality
from agentoodle.overseer.vault.store import MemoryEntity, MemoryMention, OwnerMemory, VaultBase, encrypt


@pytest.fixture
def vault(monkeypatch):
    monkeypatch.setenv("OVERSEER_VAULT_KEK", "A" * 43)
    engine = create_engine("sqlite://")
    VaultBase.metadata.create_all(engine)
    with Session(engine) as db:
        yield db


def fact(db, text, days=0):
    m = OwnerMemory(category="x", memory_type="explicit", statement_enc=encrypt(db, text), source="owner",
                    first_observed=datetime.now(timezone.utc) - timedelta(days=days))
    db.add(m)
    db.flush()
    return m


def name(db, text, kind, *memories):
    e = MemoryEntity(name_enc=encrypt(db, text), name_key=text, kind=kind)
    db.add(e)
    db.flush()
    db.add_all(MemoryMention(memory_id=m.id, entity_id=e.id) for m in memories)
    db.flush()
    return e


class Says:
    """Answers every text by the first of its rules whose words stand in it."""
    def __init__(self, **rules):
        self.rules, self.calls = rules, 0

    async def chat(self, messages, **kw):
        self.calls += 1
        names = kw["response_format"]["required"]
        texts = dict(p.split(": ", 1) for p in messages[-1]["content"].split("\n\n"))
        allowed = kw["response_format"]["properties"][names[0]]["enum"]
        return {"content": json.dumps({n: next((k for k, w in self.rules.items() if w in texts[n] and k in allowed), allowed[-1]) for n in names})}


def test_facts_are_judged_once_and_reviewed_by_what_they_are(vault, monkeypatch):
    moving, born = fact(vault, "zieht gerade nach Pune um", 40), fact(vault, "was born in Kochi", 40)
    monkeypatch.setattr(quality, "_usable_memories", lambda db: [(moving, "zieht gerade nach Pune um"), (born, "was born in Kochi")])
    assert quality.shelf_life(vault, moving.id)[0] == "stable"                 # not judged yet: nobody is bothered
    model = Says(changing="gerade")
    assert asyncio.run(labels.refresh(vault, model)) == 2
    calls = model.calls
    assert asyncio.run(labels.refresh(vault, model)) == 0 and model.calls == calls
    out = quality.freshness(vault)
    assert [q["statement"] for q in out["asked"]] == ["zieht gerade nach Pune um"] and out["asked"][0]["kind"] == "changing"


def test_only_names_are_followed_and_only_news_about_them_is_linked(vault, monkeypatch):
    m = fact(vault, "uses Kestrel and has a morning report with Anil")
    for text, kind in (("Kestrel", "software"), ("morning report", "document"), ("Anil", "manager")):
        name(vault, text, kind, m)
    monkeypatch.setattr(quality, "_usable_memories", lambda db: [(m, "uses Kestrel and has a morning report with Anil")])
    monkeypatch.setattr(quality, "_vec_cache", lambda db, key, items: {})
    asyncio.run(labels.refresh(vault, Says(named="Kestrel", person="Anil")))
    assert set(quality._named_things(vault, {m.id})) == {"kestrel"}
    world = [("news", "n1", "Kestrel drops its free plan. More"), ("news", "n2", "Ten tools like Kestrel you should try. More"), ("news", "n3", "Anil wins a prize. More")]
    monkeypatch.setattr(quality, "_world_texts", lambda db, main: world)
    new = asyncio.run(quality.link_world(vault, None, Says(news="drops", mention="Ten")))
    assert [x["a"]["id"] for x in new] == ["n1"] and new[0]["named"]


def test_without_an_answer_nothing_is_labelled(vault, monkeypatch):
    m = fact(vault, "likes tea", 200)
    monkeypatch.setattr(quality, "_usable_memories", lambda db: [(m, "likes tea")])

    class Away:
        async def chat(self, *a, **k):
            raise ConnectionError

    assert asyncio.run(labels.refresh(vault, Away())) == 0 and labels.kinds(vault, "fact") == {}
    assert quality.freshness(vault)["asked"] == []


def test_the_owner_is_told_of_news_only_when_it_matters_and_once():
    """A beauty routine, two courses and one outage four times were reported and researched (2026-12-23)."""
    class Judge:
        async def chat(self, messages, response_format=None, **k):
            text, props = messages[-1]["content"], response_format["properties"]
            if "same_event" in props:
                return {"content": json.dumps({"event_a": "", "event_b": "", "same_event": text.count("outage") == 2})}
            return {"content": json.dumps({"event": "it broke", "same_thing": True, "happened": True, "affects": True, "promotion": "course" in text})}

    ask = lambda news, earlier=(): asyncio.run(quality.worth_telling(news, "uses Kestrel", list(earlier), Judge()))  # noqa: E731
    assert ask("Kestrel has a hole", ["Kestrel outage"]) and not ask("Kestrel course") and not ask("Kestrel outage is over", ["Kestrel outage"])

    class Away:
        async def chat(self, *a, **k):
            raise ConnectionError
    assert not asyncio.run(quality.worth_telling("Kestrel has a hole", "uses Kestrel", [], Away()))


def test_a_no_can_be_taken_back(vault):
    from agentoodle.overseer.vault import service
    m = fact(vault, "likes tea")
    service.confirm(vault, m.id, False)
    assert [r["statement"] for r in service.rejected(vault)] == ["likes tea"] and not any(service.profile(vault).values())
    service.confirm(vault, m.id, True)
    assert service.rejected(vault) == [] and m.status == "active"


def test_what_is_known_is_shown_with_names_and_relations(vault, monkeypatch):
    """The page "Understanding" broke on a name used twice as soon as there was one relation to count (2026-12-26)."""
    from agentoodle.overseer.vault import coverage, memory_engine
    from agentoodle.overseer.vault.store import MemoryRelation
    m = fact(vault, "works at Acme")
    a, b = name(vault, "Mira", "person", m), name(vault, "Acme", "company", m)
    vault.add(MemoryRelation(src_entity=a.id, dst_entity=b.id, relation_enc=encrypt(vault, "works at")))
    vault.flush()

    async def away(*a, **k):
        return None
    monkeypatch.setattr(memory_engine, "_llm", away)
    got = asyncio.run(coverage.coverage(vault))
    assert got["models"]["world_model"]["kinds"] == {"person": 1, "company": 1} and got["models"]["intelligence_model"]["relations"] == 1
