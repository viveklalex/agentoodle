"""What the platform asks its database all day in the background is asked once for all, and finds nothing at once when there is nothing."""
from datetime import datetime, timezone

from sqlalchemy import event

from agentoodle.db import Base, SessionLocal, engine
from agentoodle.overseer.sensors import world


def test_a_feed_is_compared_with_what_is_known_in_one_question():
    from agentoodle.overseer.models import WorldItem

    Base.metadata.create_all(engine)
    items = [{"url": f"https://feed.example/{n}", "title": f"News {n}", "summary": "", "data": {}} for n in (*range(20), 3)]       # one stands in it twice
    asked = []

    def seen(conn, cursor, statement, *a):
        if statement.startswith("SELECT") and "overseer_world_items" in statement:
            asked.append(statement)
    with SessionLocal() as db:
        event.listen(engine, "before_cursor_execute", seen)
        try:
            world._store(db, "rss", items, None)
            world._store(db, "rss", items, None)
        finally:
            event.remove(engine, "before_cursor_execute", seen)
        there = [w.url for w in db.query(WorldItem).filter(WorldItem.url.like("https://feed.example/%"))]
        assert len(there) == len(set(there)) == 20
        assert len(asked) == 2
        db.rollback()


def test_only_turns_without_a_vector_get_one(monkeypatch):
    from agentoodle.cognition import histories
    from agentoodle.cognition.models import Episode
    from agentoodle.llm import embeddings

    Base.metadata.create_all(engine)
    monkeypatch.setattr(embeddings, "model", lambda: "m")
    given = []
    monkeypatch.setattr(embeddings, "embed_many", lambda texts: given.extend(texts) or [[1.0, 0.0] for _ in texts])
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.add_all([Episode(ts=now, source="chat", kind="conversation.turn", summary="new turn xq", entities=[]),
                    Episode(ts=now, source="chat", kind="conversation.turn", summary="old turn xq", entities=[], embedding=[0.0, 1.0]),
                    Episode(ts=now, source="chat", kind="file.created", summary="a file xq", entities=[])])
        db.flush()
        histories.embed_pending(db, rounds=50)
        assert [t for t in given if t.endswith("xq")] == ["new turn xq"]
        given.clear()
        assert histories.embed_pending(db) == 0 and not given
        db.rollback()
