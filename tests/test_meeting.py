"""A meeting of the person with their agents (src/agentoodle/overseer/meeting.py)."""
import asyncio
import json
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentoodle.db import PlatformSession
from agentoodle.main import app
from agentoodle.models import Agent, Task
from agentoodle.overseer import meeting
from agentoodle.voice.models import MeetingWord


@pytest.fixture
def client():
    from agentoodle.services.agents import seed_default_agents

    with PlatformSession() as db:
        seed_default_agents(db)
        for name in ("Kiran", "Priya"):
            db.add(Agent(name=name, role=f"{name} role", description=f"{name} writes", system_prompt="You write.", metadata_json={"leads": name == "Kiran"}))
        db.commit()
    return TestClient(app)


def _key(name):
    with PlatformSession() as db:
        return str(db.scalar(select(Agent.id).where(Agent.name == name)))


def _job(name, status="completed", **more):
    with PlatformSession() as db:
        db.add(Task(prompt="Compare phones", status=status, agent_ids=[_key(name)], trigger_json={"type": "chat"}, result={"final_output": "The Pixel won."}, **more))
        db.commit()


def _says(*replies, asked=None):
    left = list(replies)

    async def ask(role, messages, schema="json", on_text=None):
        if asked is not None:
            asked.append(messages)
        got = left.pop(0)
        return {"content": json.dumps(got() if callable(got) else got)}
    return ask


def turn(who="Overseer", text="", waits=False, ends="nothing", work=()):
    return {"who": who, "text": text, "waits": waits, "ends": ends, "work": list(work)}


def test_who_is_at_work_sits_there_and_others_can_be_called(client):
    got = client.get("/api/v1/meetings/now").json()
    assert got["meeting"] is None and set(got["invited"]) == {_key("Kiran"), _key("Priya")}             # nobody did anything yet: everybody
    _job("Priya")
    got = client.get("/api/v1/meetings/now").json()
    assert got["invited"] == [_key("Priya")] and next(p for p in got["people"] if p["name"] == "Priya")["last"]["state"]
    _job("Kiran", "running")
    assert client.get("/api/v1/meetings/now").json()["invited"] == [_key("Kiran")]
    m = client.post("/api/v1/meetings", json={"page": "a"}).json()
    assert [p["name"] for p in m["people"]] == ["Kiran"]
    m = client.post(f"/api/v1/meetings/{m['id']}/with", json={"call": [_key("Priya")], "let_go": [_key("Kiran")]}).json()
    assert [p["name"] for p in m["people"]] == ["Priya"]
    asyncio.run(meeting.next_(UUID(m["id"]), "a", _says(turn(text="Hello."))))
    assert [p["name"] for p in client.get(f"/api/v1/meetings/{m['id']}").json()["people"]] == ["Priya"]  # who was let go does not come back by itself


def test_the_one_who_has_the_word_speaks_from_its_own_record(client):
    _job("Priya")
    m, asked = client.post("/api/v1/meetings", json={"topic": "phones", "page": "a"}).json(), []
    w = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says(turn("Priya", "The Pixel won."), asked=asked)))
    assert (w["name"], w["text"], w["waits"]) == ("Priya", "The Pixel won.", False) and w["sound"]["mix"]
    assert json.loads(asked[0][1]["content"])["here"][0]["record"]["last"][0]["what_came_of_it"] == "The Pixel won."
    assert client.get(f"/api/v1/meetings/{m['id']}").json()["words"] == []                              # not heard yet
    client.post(f"/api/v1/meetings/{m['id']}/words/{w['id']}", json={"how": "interrupted", "text": "The Pixel"})
    assert [(x["text"], x["how"]) for x in client.get(f"/api/v1/meetings/{m['id']}").json()["words"]] == [("The Pixel", "interrupted")]


def test_one_whose_work_is_over_can_be_called_in(client):
    _job("Priya")
    with PlatformSession() as db:
        db.scalar(select(Agent).where(Agent.name == "Priya")).status = "retired"
        db.commit()
    gone = client.get("/api/v1/meetings/finished").json()
    assert [(p["name"], p["over"], p["did"]) for p in gone] == [("Priya", True, 1)] and _key("Priya") not in [p["key"] for p in client.get("/api/v1/meetings/now").json()["people"]]
    m, asked = client.post("/api/v1/meetings", json={"with": [_key("Priya")], "page": "a"}).json(), []
    w = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says(turn("Priya", "The Pixel won."), asked=asked)))
    assert w["name"] == "Priya" and w["sound"]["mix"] and json.loads(asked[0][1]["content"])["here"][0]["over"] is True


def test_the_person_comes_first(client):
    m = client.post("/api/v1/meetings", json={"page": "a"}).json()

    def meanwhile():
        client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": "Wait a moment.", "spoken": True})
        return turn(text="And another thing.")
    assert asyncio.run(meeting.next_(UUID(m["id"]), "a", _says(meanwhile))) is None
    w = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says(turn(text="Yes?", waits=True))))
    client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": "Never mind."})
    with PlatformSession() as db:
        assert db.get(MeetingWord, UUID(w["id"])).how == "dropped"
    assert client.post(f"/api/v1/meetings/{m['id']}/next", json={"page": "another"}).status_code == 409


def test_what_the_person_asks_for_becomes_a_job_and_the_minutes_stay(client):
    m = client.post("/api/v1/meetings", json={"with": [_key("Priya")], "page": "a"}).json()
    client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": "Priya, compare laptops."})
    w = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says(turn(text="Priya begins now.", waits=True, work=[{"task": "Compare laptops under 800 euros", "by": "Priya"}]))))
    with PlatformSession() as db:
        t = db.get(Task, UUID(w["begun"][0]["task_id"]))
        assert t.prompt == "Compare laptops under 800 euros" and t.agent_ids == [_key("Priya")] and t.trigger_json["meeting"] == m["id"]
    client.post(f"/api/v1/meetings/{m['id']}/words/{w['id']}", json={"how": "heard"})
    got = asyncio.run(meeting.end(UUID(m["id"]), _says({"title": "Laptops", "summary": "Laptops are compared.", "agreed": ["Priya compares."], "open": []})))
    assert got["title"] == "Laptops" and client.get("/api/v1/meetings/now").json()["earlier"][0]["title"] == "Laptops"
    assert client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": "One more."}).status_code == 409
    assert client.delete(f"/api/v1/meetings/{m['id']}").json()["deleted"] == 2


def test_the_overseer_sends_out_and_removes_itself_and_says_so_only_when_it_is_so(client):
    from agentoodle.core import agents

    m, asked = client.post("/api/v1/meetings", json={"page": "a", "with": [_key("Kiran"), _key("Priya")]}).json(), []
    number, here = UUID(m["id"]), lambda: [p["name"] for p in client.get(f"/api/v1/meetings/{m['id']}").json()["people"]]
    say = lambda text: client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": text})  # noqa: E731
    own = {**turn(text="Hello."), "at_once": [{"what": "send_out", "which": "Kiran"}]}
    assert not asyncio.run(meeting.next_(number, "a", _says(own)))["changed"] and here() == ["Kiran", "Priya"]        # nobody asked for that (2027-01-02: it read "standup" in the matter and began one meeting after the other)
    say("Send Kiran out.")
    w = asyncio.run(meeting.next_(number, "a", _says({**turn(text="Kiran has left us."), "at_once": [{"what": "send_out", "which": "kiran"}]})))
    assert w["changed"] and here() == ["Priya"] and _key("Kiran") in {p["key"] for p in client.get("/api/v1/meetings/now").json()["people"]}
    say("Remove both.")
    wrong = {**turn(text="Both are gone."), "at_once": [{"what": "remove_agent", "which": "Priya"}, {"what": "remove_agent", "which": "Nobody"}]}
    w = asyncio.run(meeting.next_(number, "a", _says(wrong, turn(text="Priya is gone; there is no Nobody."), asked=asked)))
    tried = json.loads(asked[1][1]["content"])["just_tried"]
    assert w["text"] == "Priya is gone; there is no Nobody." and [t["ok"] for t in tried] == [True, False] and "Kiran" in tried[1]["error"] and here() == []
    with PlatformSession() as db:
        assert [a.name for a in agents.kept(db) if a.name in ("Kiran", "Priya")] == ["Kiran"]
    say("Remove that one.")
    unsure = {**turn(text="Gone."), "at_once": [{"what": "remove_agent", "which": "Kiran", "could_also_be": ["Priya"]}]}
    w = asyncio.run(meeting.next_(number, "a", _says(unsure, turn(text="Kiran, or Priya?"))))
    with PlatformSession() as db:
        assert w["text"] == "Kiran, or Priya?" and agents.find(db, "Kiran") is not None
    say("Bring Priya back.")
    asyncio.run(meeting.next_(number, "a", _says({**turn(text="Priya is back."), "at_once": [{"what": "bring_back_agent", "which": "Priya"}]}, turn(), asked=asked)))
    with PlatformSession() as db:
        assert "Priya" in [a.name for a in agents.kept(db)]


def test_it_waits_when_the_window_is_gone_and_its_minutes_are_written_all_the_same(client):
    from datetime import datetime, timedelta, timezone

    from agentoodle.voice.models import Meeting

    on, asked = lambda: client.get("/api/v1/meetings/on").json()["on"], []
    m = client.post("/api/v1/meetings", json={"topic": "Laptops", "with": [_key("Priya")]}).json()
    number = UUID(m["id"])
    assert not on()                                                                       # nobody sits in it yet: the ball still listens
    client.post(f"/api/v1/meetings/{number}/join", json={"page": "a"})
    client.post(f"/api/v1/meetings/{number}/say", json={"text": "We take the blue one."})
    assert on() and client.post(f"/api/v1/meetings/{number}/away", json={"page": "b"}) and on()
    client.post(f"/api/v1/meetings/{number}/away", json={"page": "a"})
    assert not on() and client.get("/api/v1/meetings/now").json()["meeting"]["id"] == m["id"]      # loaded again: it goes on
    client.post(f"/api/v1/meetings/{number}/join", json={"page": "c"})

    def since(field, minutes):
        with PlatformSession() as db:
            setattr(db.get(Meeting, number), field, datetime.now(timezone.utc) - timedelta(minutes=minutes))
            db.commit()
    since("seen_at", 5)
    assert client.get("/api/v1/meetings/now?page=x").json()["meeting"]["page"] == ""          # the program was ended hard: after three minutes it is free
    since("seen_at", 40)
    assert client.get("/api/v1/meetings/now").json()["meeting"] is None
    asyncio.run(meeting.tidy(_says({"title": "Laptops", "summary": "The blue one is taken.", "agreed": ["Blue"], "open": ["The price"]})))
    asyncio.run(meeting.tidy(_says()))                                                    # once
    with PlatformSession() as db:
        assert meeting.held(db)[0]["open"] == ["The price"]
    n = client.post("/api/v1/meetings", json={"with": [_key("Priya")], "page": "a"}).json()
    asyncio.run(meeting.next_(UUID(n["id"]), "a", _says(turn(text="What did the price come to?"), asked=asked)))
    assert json.loads(asked[0][1]["content"])["earlier_meetings"][0]["agreed"] == ["Blue"]


def test_what_the_words_claim_has_really_happened(client):
    """"The writer has left the meeting" was said, and the writer still sat there (2027-01-02)."""
    asked, sofia = [], _key("Priya")
    m = client.post("/api/v1/meetings", json={"with": [sofia, _key("Kiran")], "page": "a"}).json()
    client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": "Priya can go now."})
    out = {"what": "send_out", "which": "Priya", "could_also_be": []}
    asyncio.run(meeting.next_(UUID(m["id"]), "a", _says({**turn(text="Priya has left."), "claimed": ["send_out"]}, {**turn(text="Priya has left the meeting."), "at_once": [out], "claimed": ["send_out"]}, asked=asked)))
    with PlatformSession() as db:
        from agentoodle.voice.models import Meeting

        assert sofia not in db.get(Meeting, UUID(m["id"])).people
    assert len(asked) == 2 and "send_out" in json.loads(asked[1][1]["content"])["note"]


def test_a_question_about_a_job_begins_no_second_one(client):
    m = client.post("/api/v1/meetings", json={"with": [_key("Priya")], "page": "a"}).json()
    job = {"task": "Compare three apps and write a page", "by": "Priya"}
    begun = []
    for words in ("Priya, compare three apps.", "How far is that?"):
        client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": words})
        asked = []
        word = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says(turn(who="Priya", text="I am on it.", work=[job]), asked=asked)))
        begun.append(word.get("begun"))
        assert json.loads(asked[0][1]["content"])["new_words"] == [words]
        client.post(f"/api/v1/meetings/{m['id']}/words/{word['id']}", json={"how": "heard"})
    assert len(begun[0]) == 1 and not begun[1]


def test_others_come_in_by_themselves_before_it_is_the_persons_turn(client):
    m, asked = client.post("/api/v1/meetings", json={"page": "a", "with": [_key("Kiran"), _key("Priya")]}).json(), []
    client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": "What does it cost?"})
    w = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says({**turn("Kiran", "300.", waits=True), "comes_in": [{"who": "priya", "what": "350, the fee is missing"}]})))
    assert w["waits"] is False                                                                          # Priya has something to it: the person need not ask for it
    client.post(f"/api/v1/meetings/{m['id']}/words/{w['id']}", json={"how": "heard"})
    w = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says({**turn("Priya", "No, 350.", waits=True), "comes_in": [{"who": "Priya", "what": "myself"}, {"who": "Nobody", "what": "x"}]}, asked=asked)))
    assert "the fee is missing" in asked[0][1]["content"] and w["name"] == "Priya" and w["waits"] is True        # whoever just spoke, or is not here, does not hold it up
    client.post(f"/api/v1/meetings/{m['id']}/words/{w['id']}", json={"how": "heard"})
    got = asyncio.run(meeting.end(UUID(m["id"]), _says({"title": "Cost", "summary": "350.", "agreed": ["350"], "open": [], "differing": ["Kiran holds to 300, without the fee"]})))
    assert got["minutes"]["differing"] == ["Kiran holds to 300, without the fee"]


def test_what_was_said_is_not_said_again(client):
    m = client.post("/api/v1/meetings", json={"page": "a", "with": [_key("Kiran"), _key("Priya")]}).json()
    client.post(f"/api/v1/meetings/{m['id']}/say", json={"text": "Why was it down?"})
    more = {"comes_in": [{"who": "Priya", "what": "looks for it"}]}
    w = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says({**turn("Kiran", "I look at it now."), **more})))
    client.post(f"/api/v1/meetings/{m['id']}/words/{w['id']}", json={"how": "heard"})
    w = asyncio.run(meeting.next_(UUID(m["id"]), "a", _says({**turn("Kiran", "I look at it now."), **more}, {**turn(text="Nobody knows why. Shall somebody look?", waits=True), "comes_in": []})))
    assert w["text"] == "Nobody knows why. Shall somebody look?" and w["waits"]
    client.post(f"/api/v1/meetings/{m['id']}/words/{w['id']}", json={"how": "heard"})
    assert asyncio.run(meeting.next_(UUID(m["id"]), "a", _says(turn("Kiran", "i look at it now"), turn("Kiran", "I look at it now.")))) is None        # then it is the person's turn
