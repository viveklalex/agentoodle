"""Talking as one talks (src/agentoodle/overseer/conversation.py): what was not meant for it is not kept, a question is no job, and what goes on is at hand."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from agentoodle import activities
from agentoodle.db import PlatformSession
from agentoodle.main import app
from agentoodle.models import ChatMessage, Task
from agentoodle.overseer import aware


@pytest.fixture
def client():
    from agentoodle.services.agents import seed_default_agents

    with PlatformSession() as db:
        seed_default_agents(db)
        db.commit()
    return TestClient(app)


@pytest.fixture
def model(monkeypatch):
    asked, replies = [], []

    async def ask(role, messages, schema="json", on_text=None):
        asked.append(json.loads(messages[1]["content"]))
        return {"content": json.dumps(replies.pop(0))}
    monkeypatch.setattr(activities, "ask", ask)
    return asked, replies


def _count(what):
    with PlatformSession() as db:
        return db.scalar(select(func.count()).select_from(what))


def _job(prompt, status="completed", **trigger):
    with PlatformSession() as db:
        t = Task(prompt=prompt, status=status, agent_ids=[], trigger_json={"type": "chat", **trigger}, finished_at=datetime.now(timezone.utc) if status == "completed" else None, result={"final_output": "42"})
        db.add(t)
        db.commit()
        return str(t.id)


def test_talk_in_the_room_is_not_answered_and_not_kept(client, model):
    model[1].append({"for_me": False, "do": "", "say": ""})
    before = _count(ChatMessage), _count(Task)
    assert client.post("/api/v1/voice/talk", json={"text": "Mum, the rice is ready."}).json() == {"for_me": False}
    assert (_count(ChatMessage), _count(Task)) == before


def test_a_question_is_answered_without_a_job_and_the_talk_goes_on(client, model):
    asked, replies = model
    jobs = _count(Task)
    replies += [{"for_me": True, "do": "", "say": "An index is like the one in a book. Which table of yours is slow?"}, {"for_me": True, "do": "", "say": "Then begin there."}]
    first = client.post("/api/v1/voice/talk", json={"text": "What is an index?"}).json()
    client.post("/api/v1/voice/spoken", json={"who": "Overseer", "text": "An index is like", "how": "interrupted", "message_id": first["message_id"]})
    second = client.post("/api/v1/voice/talk", json={"text": "The orders.", "session_id": first["session_id"]}).json()
    assert second["session_id"] == first["session_id"] and _count(Task) == jobs
    said = asked[1]["what_you_two_said"]
    assert [s["said"] for s in said] == ["What is an index?", "An index is like the one in a book. Which table of yours is slow?"] and said[1]["they_broke_in_after"] == "An index is like"


def test_what_has_to_be_looked_up_begins_work_and_called_by_name_is_always_meant_for_it(client, model):
    model[1].append({"for_me": False, "do": "Look up the weather in Kochi tomorrow.", "say": "Let me look."})
    got = client.post("/api/v1/voice/talk", json={"text": "And tomorrow?", "called": True}).json()
    with PlatformSession() as db:
        t = db.get(Task, __import__("uuid").UUID(got["task"]["id"]))
        assert got["say"] == "Let me look." and aware.aloud(t) and "weather in Kochi" in t.prompt
        assert [m.content for m in db.scalars(select(ChatMessage).where(ChatMessage.role == "user", ChatMessage.session_id == __import__("uuid").UUID(got["session_id"])))] == ["And tomorrow?"]


def test_what_goes_on_holds_work_and_not_the_talk_itself(client):
    runs, looked, mine = _job("Compare phones", "running"), _job("What time is it", "running", spoken=True), _job("How are things", "running")
    with PlatformSession() as db:
        from uuid import UUID

        db.add(ChatMessage(session_id=_session(db), role="user", content="hello", created_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
        db.commit()
    done = _job("Count the files")
    with PlatformSession() as db:
        got = aware.going_on(db, UUID(mine))
    assert [j["id"] for j in got["jobs_under_way"]] == [runs] and looked
    assert [(j["job"], j["what_came_of_it"]) for j in got["jobs_over_in_the_last_24_hours"]] == [(done[:8], "42")]


def _session(db):
    from agentoodle.models import ChatSession

    s = ChatSession(title="x")
    db.add(s)
    db.flush()
    return s.id


def test_a_mail_that_was_answered_waits_for_nobody_and_an_offer_is_not_a_confirmation(client):
    from agentoodle.models import IntegrationConnection, IntegrationItem
    from agentoodle.overseer import commitments

    now = datetime.now(timezone.utc)
    with PlatformSession() as db:
        conn = IntegrationConnection(provider="google", name="Gmail", namespace="mail_x")
        db.add(conn)
        db.flush()
        for n, (way, text, judged) in enumerate([("in", "Application 518\nWhen can you come?", {"asks": True, "why": "They ask for a day."}), ("out", "RE: Application 518\nThursday after 4.", {"promises": True, "what": "come on Thursday"})]):
            db.add(IntegrationItem(connection_id=conn.id, namespace="mail_x", external_id=str(n), container_id="mail_x", container_name="Gmail", direction=way, text=text, occurred_at=now - timedelta(days=3 - n), raw={"judged": judged}))
        db.commit()
        mine = [p for p in commitments.collect(db)["waiting_on_me"] if p.get("where") == "mail_x" or p["who"] == "Gmail"]
        assert [(p["kind"], p.get("answered")) for p in mine] == [("you promised", False)]
        for row in db.query(IntegrationItem).filter_by(namespace="mail_x"):
            db.delete(row)
        db.delete(conn)
        db.commit()


def test_what_came_of_it_is_told_and_not_read_out(client, model):
    asked, replies = model
    t = _job("What is the weather", spoken=True)
    replies.append({"say": "It stays dry, so go."})
    assert client.get(f"/api/v1/voice/talk/{t}").json() == {"say": "It stays dry, so go."} and asked[0]["result"] == "42"


def test_a_removed_agent_gets_no_work_and_its_plans_stop_and_only_the_person_removes(client, model):
    from agentoodle.core import agents
    from agentoodle.models import Agent, AgentSchedule

    with PlatformSession() as db:
        a = Agent(name="ai_news_x", role="news", description="news", system_prompt="x", lifecycle_type="persistent")
        db.add(a)
        db.flush()
        plan = AgentSchedule(name="Daily news", cron_expression="0 8 * * *", prompt="news", agent_ids=[str(a.id)], next_run_at=datetime.now(timezone.utc) + timedelta(days=1))
        db.add(plan)
        db.commit()
        number = plan.id
        own = Task(prompt="x", agent_ids=[], trigger_json={"type": "watch"})
        assert not agents.run(db, {"action": "remove", "name": "ai_news_x"}, {}, "x", own)["ok"]
    model[1].append({"for_me": True, "thought": "", "at_once": [{"what": "remove_agent", "which": "AI news X"}], "can_say_it_now": True, "do": "", "say": "It is gone."})
    got = client.post("/api/v1/voice/talk", json={"text": "Delete the AI news X agent."}).json()
    with PlatformSession() as db:
        assert got["say"] == "It is gone." and "task" not in got and agents.find(db, "ai_news_x") is None and not db.get(AgentSchedule, number).enabled
        mine = Task(prompt="x", agent_ids=[], trigger_json={"type": "chat", "by": "user"})
        assert agents.run(db, {"action": "back", "name": "ai_news_x"}, {}, "x", mine)["ok"] and agents.find(db, "ai_news_x") is not None


def test_who_is_asked_which_one_they_mean_has_begun_nothing(client, model):
    """"Which agent should I remove?" it asked, and a job went and removed one meanwhile (2027-01-02)."""
    _, replies = model
    deed = {"what": "remove_agent", "which": "Tulip", "could_also_be": ["Sofia"]}
    replies += [{"for_me": True, "at_once": [deed], "do": "", "say": "Removed."}, {"for_me": True, "at_once": [], "do": "Remove the agent they mean", "say": "I am removing it."}, {"for_me": True, "do": "", "say": "Which one, Tulip or Sofia?"}]
    before = _count(Task)
    got = client.post("/api/v1/voice/talk", json={"text": "remove the agent tool up", "called": True}).json()
    assert got["say"] == "Which one, Tulip or Sofia?" and _count(Task) == before and "task" not in got


def test_what_is_more_than_a_deed_goes_to_work_and_is_not_only_said(client, model):
    """"Creating the HR department now", it said, and nobody did (2027-01-02): what its hands could not do it had given away as work, and that was dropped."""
    _, replies = model
    deed = {"what": "arrange", "which": "HR", "could_also_be": [], "departments": []}
    replies += [{"for_me": True, "at_once": [deed], "do": "", "say": "It is there."}, {"for_me": True, "at_once": [], "do": "Create a department HR with a manager and two workers", "say": "I begin with it now."}]
    got = client.post("/api/v1/voice/talk", json={"text": "make a department HR with a manager and two workers", "called": True}).json()
    assert got["say"] == "I begin with it now." and got["task"]


def test_it_never_goes_to_work_in_silence(client, model):
    _, replies = model
    replies += [{"for_me": True, "at_once": [], "do": "Look up the newest Python", "say": ""}, {"for_me": True, "do": "", "say": "I'll look that up."}]
    got = client.post("/api/v1/voice/talk", json={"text": "Which Python is the newest?", "called": True}).json()
    assert got["say"] == "I'll look that up." and got["task"]


def test_what_can_be_heard_of_an_answer_that_is_still_written():
    from agentoodle.overseer.conversation import begun

    head = '{"for_me": true, "thought": "they asked \\"say\\": \\"x. \\"", "at_once": [], "can_say_it_now": true, "do": "", "claimed": [], "say": "'
    assert begun(head[:60], True) == "" and begun(head + "Good morning", True) == ""
    assert begun(head + "Good morning. You have tw", True) == "Good morning."
    assert begun(head + 'He said \\"go\\". Then \\u09', True) == 'He said "go".' and begun(head + "नमस्ते। आज", True) == "नमस्ते।"
    assert begun(head + 'Good morning."}', True) == "Good morning."
    assert begun(head.replace("true", "false", 1) + "Not for you. Or", False) == ""                 # talk of others
    assert begun(head.replace('"at_once": []', '"at_once": [{"what": "remove_agent"}]') + "She is gone. Now", True) == ""          # first the deed, then the word
    assert begun(head.replace('"claimed": []', '"claimed": ["remind"]') + "I will remind you. So", True) == ""


def test_it_thinks_while_the_person_is_silent_and_does_nothing_until_the_sentence_is_there(client, monkeypatch):
    """The sentence that comes takes the thought that is on its way; another sentence drops it. The answer is given while it is written."""
    import asyncio

    from agentoodle.overseer import conversation as c

    asked, begun_, go = [], [], asyncio.Event()

    async def ask(role, messages, schema="json", on_text=None):
        heard = json.loads(messages[1]["content"])["just_heard"]
        asked.append(heard)
        said = json.dumps({"for_me": True, "thought": "t", "at_once": [], "can_say_it_now": True, "do": "", "claimed": [], "say": f"First {heard}. Second."})
        on_text(said[:-9])
        await go.wait()
        on_text(said)
        return {"content": said}

    async def run():
        before, told = _count(ChatMessage), []
        c.ahead("one", True, None, "UTC", ask)
        c.ahead("one", True, None, "UTC", ask)
        await asyncio.sleep(0.05)
        assert asked == ["one"] and _count(ChatMessage) == before
        talk = asyncio.create_task(c.turn("one", True, None, "UTC", ask, None, told.append))
        await asyncio.sleep(0.05)
        assert told == ["First one."] and asked == ["one"]
        go.set()
        got = await talk
        assert got["say"] == "First one. Second." == told[-1] and _count(ChatMessage) == before + 2
        go.clear()
        c.ahead("two", True, None, "UTC", ask)
        await asyncio.sleep(0.05)
        dropped = c._next
        go.set()
        assert (await c.turn("two and more", True, None, "UTC", ask, None))["say"].startswith("First two and more") and dropped.run.cancelled()
    asyncio.run(run())


def test_the_answer_comes_in_lines_and_in_the_language_that_was_chosen(client, model, monkeypatch):
    seen = []
    ask = activities.ask

    async def look(role, messages, schema="json", on_text=None):
        seen.append(messages[0]["content"])
        return await ask(role, messages, schema, on_text)
    monkeypatch.setattr(activities, "ask", look)
    assert client.put("/api/v1/voice/settings", json={"language": "xx"}).status_code == 422
    assert client.put("/api/v1/voice/settings", json={"language": "hi"}).json()["language"] == "hi" and client.get("/api/v1/voice/who").json()["language"] == "hi"
    model[1].append({"for_me": True, "at_once": [], "do": "", "say": "ठीक है।"})
    lines = [json.loads(x) for x in client.post("/api/v1/voice/talk", json={"text": "कैसे हो?", "called": True, "flow": True}).text.splitlines()]
    assert lines[-1]["done"]["say"] == "ठीक है।" and "Devanagari" in seen[0]
    client.put("/api/v1/voice/settings", json={"language": "en-IN"})
    assert "hi-en" in [x["code"] for x in client.get("/api/v1/voice").json()["languages"]]


def test_when_the_model_hangs_it_is_asked_once_more_and_the_first_that_speaks_counts(client, monkeypatch):
    import asyncio

    from agentoodle.overseer import conversation as c

    monkeypatch.setattr(c, "SILENT", 0.1)
    calls = []

    async def ask(role, messages, schema="json", on_text=None):
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(30)
        said = json.dumps({"for_me": True, "thought": "t", "at_once": [], "can_say_it_now": True, "do": "", "claimed": [], "say": "I am here. Go on."})
        on_text(said)
        return {"content": said}
    told = []
    assert asyncio.run(asyncio.wait_for(c.turn("hello", True, None, "UTC", ask, None, told.append), 5))["say"] == "I am here. Go on." == told[-1] and len(calls) == 2
