"""The person and Agentoodle: signs of life, one thought over everything, and the diary both write."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from agentoodle import activities, governance, together
from agentoodle.db import SessionLocal
from agentoodle.models import ChatMessage, ChatSession, ExecutionEvent, PlatformSetting, Task
from agentoodle.overseer.models import OverseerMessage
from agentoodle.timeutil import aware, now
from agentoodle.together import DiaryEntry, LifeHour, Thought


@pytest.fixture(autouse=True)
def db(monkeypatch):
    def clean(s):
        s.rollback()
        for t in (governance.Discovery, activities.Activity, LifeHour, Thought, DiaryEntry, OverseerMessage, ChatMessage, ExecutionEvent, Task):
            s.execute(delete(t))
        s.execute(delete(PlatformSetting).where(PlatformSetting.key == together.KEY))
        s.commit()
    monkeypatch.setattr(together, "_touched", lambda: None)
    monkeypatch.setattr(activities, "nobody_waits", lambda db: True)
    with SessionLocal() as s:
        clean(s)
        yield s
        clean(s)


def model(**answer):
    async def ask(role, messages, schema=None):
        ask.asked.append(json.loads(messages[1]["content"]))
        return {"content": json.dumps(answer)}
    ask.asked = []
    return ask


def look(do=(), at=None, **more):
    zone = together._zone()
    return {"thinking": "", "do": list(do), "why_quiet": "All as usual.", "look_again_at": f"{(at or now() + timedelta(hours=6)).astimezone(zone):%Y-%m-%d %H:%M}", "look_again_for": "the evening", **more}


def wrote(db, text, at=None):
    s = ChatSession(title="x")
    db.add(s)
    db.flush()
    db.add(ChatMessage(session_id=s.id, role="user", content=text, created_at=at or now()))
    db.commit()


def test_the_last_sign_is_the_newest_and_the_hours_stay(db, monkeypatch):
    wrote(db, "hello", now() - timedelta(days=2))
    together._note()
    assert together.last_sign(db).by == "chat"                                     # what they wrote before this existed counts already
    monkeypatch.setattr(together, "_touched", lambda: now() - timedelta(seconds=5))
    together._note()
    assert together.last_sign(db).by == "computer" and len(together.rhythm(db)) >= 2
    page = together.page(db)
    assert set(page["rhythm"][0]) == {"day", "there", "ran"}                       # the time, and nothing of what they did


def test_what_an_agent_did_with_the_mouse_is_no_sign(db, monkeypatch):
    db.add(ExecutionEvent(event_type="tool.started", message="", details={"tool": "mcp__cua__click"}, created_at=now()))
    db.commit()
    monkeypatch.setattr(together, "_touched", lambda: now())
    together._note()
    assert together.last_sign(db) is None


def test_switched_off_the_signs_go_and_none_is_noted(db):
    wrote(db, "hello")
    together._note()
    together.switch(db, False)
    wrote(db, "again")
    together._note()
    together.opened()
    assert db.scalar(select(LifeHour)) is None and not together.on(db)
    together.switch(db, True)
    together._note()
    assert together.last_sign(db) is not None


@pytest.mark.asyncio
async def test_it_looks_when_there_is_reason_and_not_between(db):
    ask = model(**look())
    assert [t.did for t in await together.think(db, ask)] == ["quiet"]
    assert await together.think(db, ask) == [] and len(ask.asked) == 1             # nothing new, and its time has not come
    wrote(db, "I have an interview tomorrow at 10")
    assert await together.think(db, ask) == []                                     # new, but it looked a moment ago
    db.scalar(select(Thought)).at = now() - timedelta(hours=1)
    db.commit()
    assert await together.think(db, ask) and "interview" in str(ask.asked[-1]["THEY_ASKED_LATELY"])
    together._keep(db, next_at=(now() - timedelta(minutes=1)).isoformat())
    assert await together.think(db, ask) and len(ask.asked) == 3                   # the time it had wanted


@pytest.mark.asyncio
async def test_what_it_says_reaches_the_person_and_their_word_is_heard(db):
    ask = model(**look([{"kind": "say", "text": "Are you all right?", "why": "No sign for two days."}]))
    [t] = await together.think(db, ask)
    m = db.scalar(select(OverseerMessage).where(OverseerMessage.thread == "together"))
    assert m.text == "Are you all right?" and m.refs["thought"] == str(t.id)
    from agentoodle.overseer.telegram_channel import _decide

    _decide(db, f"w:{m.id}:0", 1)
    db.refresh(t)
    assert t.feedback == -1
    await together.think(db, ask, must=True)
    assert ask.asked[-1]["BEFORE"][0]["the person"] == "did not want this"


@pytest.mark.asyncio
async def test_an_agent_finds_out_first_and_it_decides_with_the_answer(db, monkeypatch):
    [t] = await together.think(db, model(**look([{"kind": "find_out", "text": "How long is the way?", "why": "The interview."}])))
    assert t.task_id is None and db.scalar(select(Task)) is None                     # nobody goes before it was decided
    wants = json.dumps({"items": [{"n": 1, "serves": 1, "changes": "They leave in time.", "known": False, "decision": "look", "reason": "They have an interview.", "title": "The way", "objective": "How long is the way?", "agents": 1, "minutes": 5}]})

    async def gate(role, messages, schema=None):
        return {"content": wants}
    monkeypatch.setattr(governance, "intents", lambda db: [{"kind": "commitment", "ref": "", "text": "The interview tomorrow"}])
    assert await governance.classify(db, gate) == {"looked into": 1}
    db.refresh(t)
    job = db.get(Task, t.task_id)
    assert not governance.refused(db, job)
    assert job.trigger_json["read_only"] and job.trigger_json["quiet"]             # it looks, changes nothing, and tells nobody but the thought
    ask = model(**look([{"kind": "say", "text": "Leave at 9:20.", "why": "25 minutes of way."}]))
    assert await together.think(db, ask) == []
    job.status, job.result, job.finished_at = "completed", {"final_output": "25 minutes"}, now()
    db.commit()
    assert [x.text for x in await together.think(db, ask)] == ["Leave at 9:20."]
    assert ask.asked[-1]["FOUND_OUT"] == [{"asked": "How long is the way?", "answer": "25 minutes"}]
    assert not together._results(db)


@pytest.mark.asyncio
async def test_no_answer_of_the_model_says_nothing_and_comes_again(db):
    async def none(role, messages, schema=None):
        return {"content": "sorry"}
    assert await together.think(db, none) == [] and db.scalar(select(Thought)) is None
    assert datetime.fromisoformat(together._kept(db).value["next_at"]) > now()


def test_the_next_look_stays_within_a_day():
    assert together._when("2001-01-01 10:00") > now() and together._when("2999-01-01 10:00") <= now() + together.DAY
    assert now() < together._when("whenever") < now() + together.DAY


@pytest.mark.asyncio
async def test_the_diary_answers_and_writes_yesterday_once(db):
    remembered = []

    async def remember(day, text):
        remembered.append(text)
    wrote(db, "Draw a face", now() - timedelta(days=1))
    db.add(DiaryEntry(day=now().astimezone(together._zone()).date(), by="you", text="A good day."))
    db.commit()
    ask = model(entry="That face was only a circle.")
    assert await together.diary(db, ask, remember) == 2 and remembered == ["A good day."]
    assert "Draw a face" in str(ask.asked[-1]["THEY_ASKED"])
    assert await together.diary(db, ask, remember) == 0
    mine = list(db.scalars(select(DiaryEntry).where(DiaryEntry.by == "me")))
    assert len(mine) == 2 and sum(e.about is not None for e in mine) == 1


@pytest.mark.asyncio
async def test_it_writes_during_the_day_when_it_feels_like_it_and_keeps_what_stands_there(db):
    today = now().astimezone(together._zone()).date()
    wrote(db, "Draw a face", now())
    db.add(DiaryEntry(day=today, by="me", text="We began early.", read=True))
    db.commit()
    asked = []

    async def ask(role, messages, schema=None):
        asked.append(json.loads(messages[1]["content"]))
        return {"content": json.dumps({"entry": "The face was a circle."} if "DAY" in asked[-1] else {
            "thinking": "", "do": [{"kind": "write", "text": "the face", "why": "it was funny"}], "why_quiet": "Nothing to tell.", "look_again_at": "", "look_again_for": ""})}
    out = await together.think(db, ask, must=True)
    assert [t.did for t in out] == ["quiet"] and asked[0]["YOU_WROTE_TODAY"] == ["We began early."]
    assert asked[1]["ALREADY"] == ["We began early."] and asked[1]["MOVED_BY"] == "the face"
    assert together._mine(db, today) == ["We began early.", "The face was a circle."]


@pytest.mark.asyncio
async def test_a_day_without_them_is_not_invented(db):
    ask = model(entry="x")
    assert await together.diary(db, ask) == 0 and not ask.asked


def test_the_page(db):
    from agentoodle.main import app

    at = "/api/v1/together"
    with TestClient(app) as c:
        e = c.post(f"{at}/diary", json={"text": " We drew a face. "}).json()["diary"][0]
        assert e["by"] == "you" and e["text"] == "We drew a face." and not e["answered"]
        assert c.post(f"{at}/diary", json={"text": "  "}).status_code == 422
        assert c.post(f"{at}/diary", json={"text": "x", "day": "2999-01-01"}).status_code == 422
        db.add(DiaryEntry(day=now().date(), by="me", text="It looked at me.", about=__import__("uuid").UUID(e["id"]), read=True))
        db.commit()
        mine = next(x for x in c.get(at).json()["diary"] if x["by"] == "me")
        assert c.put(f"{at}/diary/{mine['id']}", json={"text": "y"}).status_code == 409
        assert c.put(f"{at}/diary/{e['id']}", json={"text": "We drew two."}).json()["diary"]
        assert c.delete(f"{at}/diary/{e['id']}").json()["diary"] == []             # the answer goes with it
        assert c.put(at, json={"on": False}).json()["on"] is False
        assert '#/together' in c.get("/").text
        assert 'briefings.js' not in c.get("/").text
        assert 'data-route="briefings"' not in c.get("/").text
        assert 'palette.js' in c.get("/").text


def test_chat_prune_only_removes_old_read_passive_messages(db):
    from agentoodle.main import app

    old = now() - timedelta(days=45)
    recent = now() - timedelta(days=2)
    db.add_all([
        OverseerMessage(thread="job-updates", role="assistant", text="old read job", initiated=False, read=True, refs={}, created_at=old),
        OverseerMessage(thread="digest", role="assistant", text="old read digest", initiated=False, read=True, refs={}, created_at=old),
        OverseerMessage(thread="n-abc12345", role="assistant", text="old read notif", initiated=False, read=True, refs={}, created_at=old),
        OverseerMessage(thread="job-updates", role="assistant", text="old unread job", initiated=False, read=False, refs={}, created_at=old),
        OverseerMessage(thread="job-updates", role="assistant", text="recent read job", initiated=False, read=True, refs={}, created_at=recent),
        OverseerMessage(thread="together", role="assistant", text="old diary msg", initiated=False, read=True, refs={}, created_at=old),
        OverseerMessage(thread="main", role="owner", text="old user chat", initiated=False, read=True, refs={}, created_at=old),
    ])
    db.commit()

    with TestClient(app) as c:
        res = c.post("/api/v1/overseer/chat/prune", json={"days": 30})
        assert res.status_code == 200 and res.json() == {"pruned": 3, "days": 30}
        remaining = {m.text for m in db.scalars(select(OverseerMessage))}
        assert remaining == {"old unread job", "recent read job", "old diary msg", "old user chat"}


def test_chat_recent_unread_badge_and_archive_stale(db):
    from agentoodle.main import app

    stale = now() - timedelta(days=12)
    fresh = now() - timedelta(hours=3)
    db.add_all([
        OverseerMessage(thread="overseer-initiated", role="overseer", text="stale q", initiated=True, read=False, refs={}, created_at=stale),
        OverseerMessage(thread="overseer-initiated", role="overseer", text="fresh q", initiated=True, read=False, refs={}, created_at=fresh),
    ])
    db.commit()

    with TestClient(app) as c:
        t = next(x for x in c.get("/api/v1/overseer/chat/threads").json() if x["thread"] == "overseer-initiated")
        assert t["unread"] == 2 and t["unread_recent"] == 1 and t["unread_stale"] == 1
        assert c.post("/api/v1/overseer/chat/archive-stale", json={"days": 7}).json() == {"archived": 1, "days": 7}
        t = next(x for x in c.get("/api/v1/overseer/chat/threads").json() if x["thread"] == "overseer-initiated")
        assert t["unread"] == 1 and t["unread_recent"] == 1 and t["unread_stale"] == 0


def test_overseer_log_prune_and_install_status_graceful(db):
    from agentoodle.main import app
    from agentoodle.overseer.models import OverseerAudit, OverseerEvent, WorldItem

    old = now() - timedelta(days=40)
    fresh = now() - timedelta(hours=1)
    db.add_all([
        OverseerEvent(source="overseer", stream="observation", kind="heartbeat", actor="test", message="old", ts=old),
        OverseerEvent(source="overseer", stream="observation", kind="heartbeat", actor="test", message="new", ts=fresh),
        WorldItem(source="rss", url="https://example.com/old", title="old", summary="", seen_at=old),
        WorldItem(source="rss", url="https://example.com/new", title="new", summary="", seen_at=fresh),
        OverseerAudit(actor="owner", action="test.keep", target="audit", prev_hash="0", row_hash="1", ts=old),
    ])
    db.commit()

    with TestClient(app) as c:
        res = c.post("/api/v1/overseer/maintenance/prune", json={"event_days": 14, "world_days": 30})
        assert res.status_code == 200
        assert res.json()["events_pruned"] == 1 and res.json()["world_items_pruned"] == 1
        assert db.query(OverseerEvent).count() == 1
        assert db.query(WorldItem).count() == 1
        assert db.query(OverseerAudit).count() == 1  # audit chain NEVER touched
        inst = c.get("/api/v1/overseer/computer/install")
        assert inst.status_code == 200 and "host_agent_online" in inst.json()


def test_chat_mark_all_read_long_thread_and_delete(db):
    from agentoodle.main import app

    base = now() - timedelta(hours=3)
    for i in range(120):
        db.add(OverseerMessage(thread="bulk-test", role="assistant", text=f"msg {i}", initiated=True, read=False, refs={}, created_at=base + timedelta(seconds=i)))
    db.add(OverseerMessage(thread="other-test", role="assistant", text="hello", initiated=True, read=False, refs={}, created_at=now()))
    db.commit()

    with TestClient(app) as c:
        threads = {t["thread"]: t for t in c.get("/api/v1/overseer/chat/threads").json()}
        assert threads["bulk-test"]["unread"] == 120
        assert threads["other-test"]["unread"] == 1
        # Opening a thread with >100 unread rows marks ALL of them read, not just the latest limit window.
        assert len(c.get("/api/v1/overseer/chat/bulk-test?limit=50").json()) == 50
        threads = {t["thread"]: t for t in c.get("/api/v1/overseer/chat/threads").json()}
        assert threads["bulk-test"]["unread"] == 0
        assert threads["other-test"]["unread"] == 1
        # Mark all read clears remaining threads cleanly.
        assert c.post("/api/v1/overseer/chat/mark-all-read", json={}).json()["marked"] == 1
        assert all(t["unread"] == 0 for t in c.get("/api/v1/overseer/chat/threads").json())
        # Delete thread removes all rows cleanly.
        assert c.delete("/api/v1/overseer/chat/other-test").json()["deleted"] == 1
        assert c.delete("/api/v1/overseer/chat/other-test").status_code == 404
        assert "other-test" not in {t["thread"] for t in c.get("/api/v1/overseer/chat/threads").json()}
