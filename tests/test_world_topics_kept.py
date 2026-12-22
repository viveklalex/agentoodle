"""When the model gives no usable topics, the watch topics already followed stay switched on."""
import pytest

from agentoodle.db import Base, SessionLocal, engine
from agentoodle.overseer import world_intel as wi
from agentoodle.overseer.models import WatchTopic


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [None, {}, {"topics": []}, {"topics": [{"topic": "x", "keywords": []}]}])
async def test_no_answer_keeps_the_current_topics(monkeypatch, answer):
    Base.metadata.create_all(engine)
    from agentoodle.overseer.vault import memory_engine

    async def silent(*a, **k):
        return answer

    monkeypatch.setattr(memory_engine, "_llm", silent)
    monkeypatch.setattr(wi, "_safe_context", lambda vdb: ({"domains": ["Work"], "entities": [], "areas": []}, set()))
    with SessionLocal() as db:
        t = WatchTopic(topic="Rail freight", keywords=["FreightLane"], project=f"{wi.AUTO} · Work · L8", sources=["gdelt"], enabled=True)
        db.add(t)
        db.commit()
        await wi.derive_topics(db, None)
        db.refresh(t)
        assert t.enabled is True
        db.delete(t)
        db.commit()
