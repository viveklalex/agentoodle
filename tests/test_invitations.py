"""Agents ask the person to a meeting, and meet among themselves (src/agentoodle/overseer/invitations.py, meeting.among)."""
import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from agentoodle.db import PlatformSession
from agentoodle.main import app
from agentoodle.models import Agent, ExecutionEvent, IntegrationConnection
from agentoodle.overseer import at_once, aware, calendar, invitations, meeting
from agentoodle.overseer import telegram_channel as tc
from agentoodle.voice.models import Meeting, PlannedMeeting
from agentoodle.whereabouts import here, zone

API = "/api/v1/calendar"


@pytest.fixture
def client():
    from agentoodle.services.agents import seed_default_agents

    with PlatformSession() as db:
        seed_default_agents(db)
        db.execute(delete(PlannedMeeting))
        db.execute(delete(ExecutionEvent).where(ExecutionEvent.event_type == "notify"))
        for name in ("inv_finance", "inv_it"):
            if db.scalar(select(Agent).where(Agent.name == name)) is None:
                db.add(Agent(name=name, role=name, description="works", system_prompt="x", lifecycle_type="persistent"))
        db.commit()
    return TestClient(app)


def _at(days=1, hour=15):
    return (datetime.now(ZoneInfo(zone())) + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


def _text(t):
    return t.strftime("%Y-%m-%dT%H:%M")


def _ask(client, **more):
    return client.post(f"{API}/invitations", json={"by": "inv_finance", "title": "Budget", "why": "The budget is over by half.", "decide": ["Stop the ads?"], "when": _text(_at()), **more})


def _notes():
    with PlatformSession() as db:
        return [e.details for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == "notify").order_by(ExecutionEvent.created_at))]


def test_an_agent_asks_and_the_person_answers_on_the_page(client):
    got = _ask(client, people=["inv_it"]).json()
    inv = got["meeting"]["invitation"]
    assert got["ok"] and inv["by"] == "inv_finance" and inv["decide"] == ["Stop the ads?"] and inv["answer"] == "open" and not inv["sent"]
    assert {p["name"] for p in got["meeting"]["people"]} == {"inv finance", "inv it"} or {p["name"] for p in got["meeting"]["people"]} == {"inv_finance", "inv_it"}
    assert "do not say that it was sent" in got["told"] and "asks you to a meeting" in _notes()[-1]["title"]
    number = got["meeting"]["id"]
    with PlatformSession() as db:
        seen = next(m for m in aware.going_on(db)["calendar"] if m["number"] == number)
        assert seen["called_by"] == "inv_finance" and seen["their_answer"] == "not given yet"
        agent = db.scalar(select(Agent).where(Agent.name == "inv_finance"))
        assert "not answered yet" in invitations.of(db, agent)
    assert client.post(f"{API}/meetings/{number}/answer", json={"answer": "yes"}).json()["invitation"]["answer"] == "yes"
    with PlatformSession() as db:
        assert "they come" in invitations.of(db, db.scalar(select(Agent).where(Agent.name == "inv_finance"))) and not invitations.open_ones(db)


def test_never_two_things_at_one_time(client, monkeypatch):
    at = _at()
    client.post(f"{API}/meetings", json={"title": "Own plan", "starts_at": _text(at), "minutes": 60})
    monkeypatch.setattr(invitations, "_elsewhere", lambda db: [(at + timedelta(hours=1), at + timedelta(hours=2), "Dentist")])
    got = _ask(client).json()
    assert datetime.fromisoformat(got["meeting"]["start"]) == at + timedelta(hours=2) and "Own plan" in got["moved"]
    other = client.patch(f"{API}/meetings/{got['meeting']['id']}", json={"starts_at": _text(at + timedelta(hours=1)), "by": "inv_finance"})
    assert other.status_code in (409, 422) and "Dentist" in other.text                          # an agent does not move it onto something else
    with PlatformSession() as db:
        days = invitations.free(db, at, 30, how_many=30, like=at)
    assert all(abs(t.astimezone(ZoneInfo(zone())).hour - 15) <= 3 for t in days) and len(days) == 30            # none at night


def test_the_same_matter_is_one_meeting_and_another_one_gets_its_own_time(client):
    first = _ask(client).json()["meeting"]["id"]
    asked = _ask(client, by="inv_it", title="Costs", why="The servers cost too much.", decide=["Cancel the big server?"]).json()
    assert not asked["ok"] and asked["open"][0]["number"] == first
    one = _ask(client, by="inv_it", title="Costs", why="The servers cost too much.", decide=["Cancel the big server?"], join=first).json()["joined"]
    assert one["id"] == first and one["invitation"]["decide"] == ["Stop the ads?", "Cancel the big server?"] and len(one["people"]) == 2 and "servers" in one["invitation"]["why"]
    two = _ask(client, by="inv_it", title="Break-in", why="Somebody tried to get in.", another=True).json()["meeting"]
    assert two["id"] != first and two["start"] != one["start"]


def test_who_calls_and_why_has_to_be_said(client):
    assert "no agent Zoe" in _ask(client, by="Zoe").text and _ask(client, why=" ").status_code in (409, 422)
    assert _ask(client, when="2020-01-01T10:00").status_code in (409, 422) and _ask(client, by="overseer").json()["ok"]


def test_declined_another_time_and_moved_by_the_agent(client):
    number = _ask(client).json()["meeting"]["id"]
    moved = client.post(f"{API}/meetings/{number}/answer", json={"answer": "another time", "when": _text(_at(2, 11)), "note": "not tomorrow"}).json()
    assert datetime.fromisoformat(moved["start"]) == _at(2, 11) and moved["invitation"]["answer"] == "yes"
    assert client.patch(f"{API}/meetings/{number}", json={"starts_at": _text(_at(2, 12)), "by": "inv_finance"}).json()["invitation"]["answer"] == "open"          # asked anew
    assert client.patch(f"{API}/meetings/{number}", json={"starts_at": _text(_at(2, 13))}).json()["invitation"]["answer"] == "yes"                               # the person's own
    assert client.post(f"{API}/meetings/{number}/answer", json={"answer": "another time"}).status_code in (409, 422)
    assert client.post(f"{API}/meetings/{number}/answer", json={"answer": "no"}).json()["status"] == "cancelled"
    with PlatformSession() as db:
        assert "declined" in invitations.of(db, db.scalar(select(Agent).where(Agent.name == "inv_finance")))
    own = client.post(f"{API}/meetings", json={"title": "Own", "starts_at": _text(_at(3))}).json()
    assert own["invitation"] is None and client.post(f"{API}/meetings/{own['id']}/answer", json={"answer": "yes"}).status_code in (409, 422)


def test_by_voice_it_is_accepted_moved_and_declined(client):
    do = lambda **w: asyncio.run(at_once.carry_out([{"which": "", "could_also_be": [], **w}], PlatformSession))[0]  # noqa: E731
    answer = lambda n: client.get(f"{API}/meetings/{n}").json()["invitation"]["answer"]                            # noqa: E731
    number = _ask(client).json()["meeting"]["id"]
    assert do(what="accept_invitation", which=number)["ok"] and answer(number) == "yes"
    other = _ask(client, title="B", another=True).json()["meeting"]["id"]
    assert do(what="move_meeting", which=other, when=_text(_at(2, 10)))["ok"] and answer(other) == "yes"
    third = _ask(client, title="C", another=True).json()["meeting"]["id"]
    assert do(what="decline_invitation", which=third)["ok"] and answer(third) == "no"


class Telegram:
    down = False

    def __init__(self):
        self.sent, self.inbox = [], []

    async def call(self, method, params=None, files=None):
        if self.down:
            raise ConnectionError("ConnectError")
        if method == "getUpdates":
            return [u for u in self.inbox if u["update_id"] >= int(params.get("offset") or 0)], 1.0
        if method == "sendMessage":
            self.sent.append(params)
        return {"message_id": 1}, 1.0

    def press(self, data, chat=77):
        n = len(self.inbox) + 1
        self.inbox.append({"update_id": n, "callback_query": {"id": str(n), "data": data, "message": {"chat": {"id": chat}}}})


def test_on_telegram_it_arrives_once_is_answered_there_and_is_tried_again_when_the_line_is_down(client):
    tg = Telegram()
    with PlatformSession() as db:
        conn = IntegrationConnection(provider="telegram", name="@bot", namespace=f"telegram_{uuid.uuid4().hex[:6]}", account={"username": "bot"})
        db.add(conn)
        db.commit()
        tc.enable(db, conn, True)
        tc._save(db, conn, chat_id=77, pair_code=None)
        db.commit()
        number = _ask(client).json()["meeting"]["id"]
        invitation = lambda: client.get(f"{API}/meetings/{number}").json()["invitation"]  # noqa: E731
        step = lambda: asyncio.run(tc.step(db, conn, tg))                                 # noqa: E731
        mine = lambda: [s for s in tg.sent if "Budget" in s["text"]]                      # noqa: E731

        tg.down = True
        with pytest.raises(ConnectionError):
            step()
        db.rollback()
        invitations.stuck(db, "ConnectError")
        db.commit()
        assert invitation()["not_sent"] and not invitation()["sent"] and "has not reached" in _notes()[-1]["title"]

        tg.down = False
        step()
        step()
        db.expire_all()
        assert len(mine()) == 1 and "Stop the ads?" in mine()[0]["text"] and invitation()["sent"] and not invitation()["not_sent"]
        assert [b["callback_data"].rsplit(":", 1)[1] for b in mine()[0]["reply_markup"]["inline_keyboard"][0]] == ["1", "t", "0"]

        tg.press(f"i:{number}:1", chat=5)                              # a stranger
        step()
        assert invitation()["answer"] == "open"
        tg.press(f"i:{number}:t")
        step()
        choose = tg.sent[-1]["reply_markup"]["inline_keyboard"]
        assert len(choose) == 3
        tg.press(choose[1][0]["callback_data"])
        step()
        db.expire_all()
        assert invitation()["answer"] == "yes" and here(db.get(PlannedMeeting, uuid.UUID(number)).starts_at) == choose[1][0]["text"]

        p = db.get(PlannedMeeting, uuid.UUID(number))
        calendar.change(db, p, starts_at=_text(_at(4, 9)))
        invitations.moved(db, p, "inv_finance")
        db.commit()
        step()
        assert "Moved:" in mine()[-1]["text"]
        calendar.cancel(db, p)
        db.commit()
        step()
        step()
        assert "Called off" in mine()[-1]["text"] and sum("Called off" in s["text"] for s in mine()) == 1
        db.delete(conn)
        db.commit()


def _model(**got):
    seen = []

    async def ask(role, messages, schema="json", on_text=None):
        seen.append(json.loads(messages[1]["content"]))
        return {"content": json.dumps({"said": [], "summary": "", "agreed": [], "open": [], "for_the_person": [], "worth_telling": "", **got})}
    return ask, seen


def test_agents_meet_among_themselves_and_the_person_hears_what_matters(client):
    ask, seen = _model(said=[{"who": "inv finance", "text": "We are over."}, {"who": "inv_it", "text": "I can save 20."}, {"who": "nobody", "text": "So be it."}], summary="Costs were settled.", agreed=["IT saves 20"], for_the_person=["Cancel the big server? IT advises it"])
    got = asyncio.run(meeting.among("inv_finance", "Costs", ["inv_it"], ["Who saves?"], ask))
    assert got["agreed"] == ["IT saves 20"] and seen[0]["points"] == ["Who saves?"] and len(seen[0]["here"]) == 2
    with PlatformSession() as db:
        m = db.get(Meeting, uuid.UUID(got["meeting"]))
        assert m.ended_at and m.minutes["called_by"] and len(m.people) == 2
    assert client.get("/api/v1/meetings/now").json()["meeting"] is None                          # it is over, nobody is drawn into it
    assert "big server" in _notes()[-1]["message"] and _notes()[-1]["urgency"] == "high"
    told = len(_notes())
    asyncio.run(meeting.among("inv_finance", "Costs", ["inv_it"], [], _model(said=[{"who": "inv_it", "text": "Done."}])[0]))
    assert len(_notes()) == told                                                                 # nothing that matters: nobody is disturbed


def test_a_meeting_needs_somebody_else_and_an_answer(client):
    with pytest.raises(ValueError, match="somebody else"):
        asyncio.run(meeting.among("inv_finance", "Alone", [], [], _model()[0]))
    with pytest.raises(RuntimeError, match="no answer"):
        asyncio.run(meeting.among("inv_finance", "Costs", ["inv_it"], [], _model()[0]))
    assert client.post("/api/v1/meetings/among-agents", json={"by": "Zoe", "topic": "x", "with": ["inv_it"]}).status_code == 422


def test_an_answered_invitation_is_no_news_and_who_asked_keeps_it_under_another_name():



    from agentoodle.overseer import unasked
    from agentoodle.voice import identity

    async def never(*a, **k):
        raise AssertionError("nothing is left to weigh")
    with PlatformSession() as db:
        who = db.scalar(select(Agent).where(Agent.is_system.is_(False), Agent.status == "active")) or Agent(name="Asker", role="x", description="x", system_prompt="x", lifecycle_type="persistent")
        db.add(who)
        db.flush()
        got = invitations.invite(db, who.name, "The budget", "It is used up.", ["More money?"], (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT11:00"))
        p = db.get(PlannedMeeting, uuid.UUID(got["meeting"]["id"]))
        told = next(e for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == "notify")) if (e.details or {}).get("planned") == str(p.id))
        assert not invitations.settled(db, told)
        identity.change(db, str(who.id), {"name": "Rosalind"})
        assert invitations.shown(p)["by"] == "Rosalind" and "The budget" in invitations.of(db, who)
        invitations.answer(db, p, invitations.NO)
        assert invitations.settled(db, told)
        db.commit()
        number = told.id
    assert asyncio.run(unasked.weigh([number], None, never)) == ""
