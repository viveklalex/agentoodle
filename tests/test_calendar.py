"""Meetings with agents in the calendar (src/agentoodle/overseer/calendar.py)."""
import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from agentoodle import itself
from agentoodle.db import PlatformSession
from agentoodle.main import app
from agentoodle.models import Agent, AgentSchedule, ExecutionEvent
from agentoodle.overseer import at_once, aware, calendar
from agentoodle.voice.models import Meeting, PlannedMeeting
from agentoodle.whereabouts import zone


@pytest.fixture
def client():
    from agentoodle.services.agents import seed_default_agents

    with PlatformSession() as db:
        seed_default_agents(db)
        db.execute(delete(PlannedMeeting))
        db.execute(delete(ExecutionEvent).where(ExecutionEvent.event_type == "notify"))
        for m in db.scalars(select(Meeting).where(Meeting.ended_at.is_(None))):
            m.ended_at = m.created_at
        if db.scalar(select(Agent).where(Agent.name == "cal_writer")) is None:
            db.add(Agent(name="cal_writer", role="writer", description="writes", system_prompt="x", lifecycle_type="persistent"))
        db.commit()
    return TestClient(app)


def _in(**more):
    return (datetime.now(ZoneInfo(zone())) + timedelta(**more)).replace(second=0, microsecond=0)


def _told():
    with PlatformSession() as db:
        return [e.details["title"] for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == "notify").order_by(ExecutionEvent.created_at)) if e.details.get("source") == "calendar"]


def _tell(at):
    with PlatformSession() as db:
        calendar.tell(db, at.astimezone(timezone.utc))
        db.commit()


def test_one_is_planned_told_of_moved_held_and_cancelled(client):
    at = _in(hours=3)
    p = client.post("/api/v1/calendar/meetings", json={"title": "Standup", "starts_at": at.strftime("%Y-%m-%dT%H:%M"), "agenda": ["What is done", " "]}).json()
    assert p["everybody"] and p["agenda"] == ["What is done"] and datetime.fromisoformat(p["start"]) == at
    _tell(at - timedelta(minutes=16)); _tell(at - timedelta(minutes=15)); _tell(at - timedelta(minutes=10)); _tell(at); _tell(at + timedelta(minutes=1))      # noqa: E702
    assert _told() == ["Meeting in 15 minutes", "Your meeting begins now"]
    later = at + timedelta(hours=1)
    assert client.patch(f"/api/v1/calendar/meetings/{p['id']}", json={"starts_at": later.isoformat()}).json()["end"] == (later + timedelta(minutes=30)).astimezone(timezone.utc).isoformat()
    _tell(later - timedelta(minutes=15))
    assert _told()[-1] == "Meeting in 15 minutes" and len(_told()) == 3                        # moved: told of anew
    m = client.post(f"/api/v1/calendar/meetings/{p['id']}/begin", json={"page": "a"}).json()
    assert m["agenda"] == ["What is done"] and m["topic"] == "Standup" and m["people"]
    other = client.post("/api/v1/calendar/meetings", json={"title": "X", "starts_at": at.isoformat()}).json()
    client.post(f"/api/v1/calendar/meetings/{other['id']}/cancel", json={})
    _tell(at)
    assert len(_told()) == 3 and client.get("/api/v1/calendar/soon").json() == []
    assert client.post("/api/v1/calendar/meetings", json={"title": "X", "starts_at": "2020-01-01T10:00"}).status_code == 422


def test_one_that_repeats_stands_on_its_days_and_one_day_can_be_moved_or_left_out(client):
    at = _in(days=1)
    p = client.post("/api/v1/calendar/meetings", json={"title": "Daily", "starts_at": at.isoformat(), "repeats": f"{at.minute} {at.hour} * * *"}).json()

    def there():
        got = client.get("/api/v1/calendar", params={"first": _in().isoformat(), "last": _in(days=5).isoformat()}).json()["items"]
        return [datetime.fromisoformat(i["start"]) for i in got if i["kind"] == "meeting"]
    assert len(there()) == 4 and there()[0] == at
    second = at + timedelta(days=1)
    client.post(f"/api/v1/calendar/meetings/{p['id']}/cancel", json={"only": second.isoformat()})
    assert second not in there() and len(there()) == 3
    third, moved = at + timedelta(days=2), at + timedelta(days=2, hours=1)
    client.patch(f"/api/v1/calendar/meetings/{p['id']}", json={"only": third.isoformat(), "starts_at": moved.isoformat()})
    assert third not in there() and moved in there() and len(there()) == 3
    _tell(at + timedelta(minutes=61))                                                     # nobody came: it goes on with the next time that is held
    with PlatformSession() as db:
        from uuid import UUID

        assert calendar.shown(db, db.get(PlannedMeeting, UUID(p["id"])))["start"] == (at + timedelta(days=3)).astimezone(timezone.utc).isoformat()


def test_jobs_and_reminders_stand_beside_them_and_what_runs_often_stands_once(client):
    with PlatformSession() as db:
        rows = [AgentSchedule(name="Every two minutes", cron_expression="*/2 * * * *", prompt="x", timezone="UTC", next_run_at=datetime.now(timezone.utc)),
                AgentSchedule(name="r", cron_expression="@once", prompt="x", execution_mode="notify", plan_json={"action": "notify", "message": "Call mum"}, next_run_at=_in(hours=2).astimezone(timezone.utc))]
        db.add_all(rows)
        db.commit()
        ids = [r.id for r in rows]
    got = client.get("/api/v1/calendar", params={"first": _in().isoformat(), "last": _in(hours=30).isoformat()}).json()["items"]
    with PlatformSession() as db:
        for i in ids:
            db.delete(db.get(AgentSchedule, i))
        db.commit()
    often = [i for i in got if i["title"] == "Every two minutes"]
    assert 1 <= len(often) <= 3 and max(i.get("times", 0) for i in often) > 100 and [i["kind"] for i in got if i["title"] == "Call mum"] == ["reminder"]


def test_the_overseer_plans_moves_and_cancels_with_its_own_hands(client, monkeypatch):
    opened = []

    async def show(page="", job=""):
        opened.append(page)
        return {"ok": True}
    monkeypatch.setattr(itself, "show", show)
    do = lambda **w: asyncio.run(at_once.carry_out([{"which": "", "could_also_be": [], **w}], PlatformSession))[0]  # noqa: E731
    when = _in(days=1).replace(hour=16, minute=0)
    assert do(what="plan_meeting", title="Standup", when=when.strftime("%Y-%m-%dT%H:%M"), **{"with": ["CAL writer"]}, agenda=["Done", "Next"])["ok"]
    with PlatformSession() as db:
        one = aware.going_on(db)["calendar"][0]
    assert one["with"] == ["cal writer"] and one["begins"].endswith("16:00")
    assert "same time" in do(what="plan_meeting", title="Other", when=when.strftime("%Y-%m-%dT%H:%M"))["mind"]
    assert do(what="move_meeting", which=one["number"], when=(when + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))["ok"]
    assert do(what="cancel_meeting", which=one["number"])["ok"] and not do(what="cancel_meeting", which="nothing")["ok"]
    assert "Ask" in do(what="plan_meeting", title="X")["error"] and "no agent Zoe" in do(what="plan_meeting", title="X", when=when.isoformat(), **{"with": ["Zoe"]})["error"]
    assert do(what="meet_now", title="Standup", **{"with": ["cal writer"]})["ok"] and opened == ["agents"]
    assert [p["name"] for p in client.get("/api/v1/meetings/now").json()["meeting"]["people"]] == ["cal writer"]


def test_what_did_not_work_is_put_right_and_done_before_it_is_spoken_of(client):
    seen, when = [], _in(days=2).strftime("%Y-%m-%dT%H:%M")
    w = {"what": "plan_meeting", "which": "", "could_also_be": [], "title": "Review", "with": ["everybody"]}

    async def think(more):
        seen.append(more["just_tried"][-1]["ok"])
        return {"say": "It is in the calendar.", "at_once": [{**w, "when": when}]} if len(seen) == 1 else {"say": "no"}
    got, did = asyncio.run(at_once.by_hand({"say": "Done", "at_once": [w]}, think, PlatformSession))
    assert got["say"] == "It is in the calendar." and [d["ok"] for d in did] == [False, True] and seen == [False]

    async def stubborn(more):
        return {"say": "It is not done." if more["note"] == at_once.WORDS else "Done", "at_once": [w]}
    got, did = asyncio.run(at_once.by_hand({"say": "Done", "at_once": [w]}, stubborn, PlatformSession))
    assert got["say"] == "It is not done." and len(did) == 1


def test_reminders_jobs_and_quiet_by_hand_and_by_click(client):
    from uuid import uuid4

    from agentoodle.models import Task
    from agentoodle.voice import identity

    do = lambda **w: asyncio.run(at_once.carry_out([{"which": "", "could_also_be": [], **w}], PlatformSession))[0]  # noqa: E731
    with PlatformSession() as db:
        for s in db.scalars(select(AgentSchedule).where(AgentSchedule.execution_mode == "notify")):
            s.enabled = False
        db.commit()
    at = _in(hours=5)
    assert do(what="remind", title="Call Ravi", when=at.strftime("%Y-%m-%dT%H:%M"))["ok"] and "Ask" in do(what="remind", title="Call")["error"]
    got = client.post("/api/v1/calendar/reminders", json={"message": "Water", "when": at.strftime("%Y-%m-%dT%H:%M"), "repeats": f"{at.minute} {at.hour} * * *"}).json()
    with PlatformSession() as db:
        there = {p["what"]: p for p in aware.going_on(db)["planned"] if p["kind"] == "reminder"}
    assert len(there) == 2 and client.put(f"/api/v1/calendar/reminders/{got['reminder_id']}", json={"message": "Water the plants", "when": at.strftime("%Y-%m-%dT%H:%M")}).status_code == 200
    assert do(what="cancel_reminder", which="Water the plants")["ok"] and do(what="cancel_reminder", which="Call Ravi")["ok"] and not do(what="cancel_reminder", which="Call Ravi")["ok"]
    assert client.post("/api/v1/calendar/reminders", json={"message": "x", "when": "2020-01-01T10:00"}).status_code == 422
    number = uuid4()
    with PlatformSession() as db:
        db.add(Task(id=number, prompt="Look at laptops", status="queued"))
        db.commit()
    assert do(what="stop_job", which=str(number))["ok"] and not do(what="stop_job", which=str(number))["ok"]
    assert do(what="be_quiet", minutes=30)["ok"]
    with PlatformSession() as db:
        assert identity.quiet(db) and aware.going_on(db)["you_keep_quiet_until"]
    with PlatformSession() as db:
        db.add(ExecutionEvent(event_type="notify", message="m", details={"title": "A thing", "message": "m"}))
        db.commit()
    assert {n["rank"] for n in client.get("/api/v1/voice/news").json()["items"]} == {"informational"}
    assert do(what="be_quiet", minutes=0)["ok"]
    with PlatformSession() as db:
        assert identity.quiet(db) is None


def test_who_was_removed_does_not_come(client):
    from agentoodle.services import agents as staff

    with PlatformSession() as db:
        a = Agent(name="cal_gone", role="r", description="d", system_prompt="x", lifecycle_type="persistent")
        db.add(a)
        db.flush()
        key, writer = str(a.id), str(db.scalar(select(Agent.id).where(Agent.name == "cal_writer")))
        db.commit()
    p = client.post("/api/v1/calendar/meetings", json={"title": "Two", "starts_at": _in(hours=1).isoformat(), "people": [key, writer]}).json()
    with PlatformSession() as db:
        from uuid import UUID

        staff.remove(db, db.get(Agent, UUID(key)))
        db.commit()
    assert [x["key"] for x in client.post(f"/api/v1/calendar/meetings/{p['id']}/begin", json={}).json()["people"]] == [writer]


def test_changing_a_whole_row_keeps_what_was_cancelled_and_the_days_before(client):
    at = _in(days=3)
    at += timedelta(days=(7 - at.weekday()) % 7)                                           # a Monday
    day = lambda n, h: (at + timedelta(days=n)).strftime(f"%Y-%m-%dT{h}")  # noqa: E731
    p = client.post("/api/v1/calendar/meetings", json={"title": "Row", "starts_at": day(0, "09:00"), "repeats": "0 9 * * 1-5"}).json()
    see = lambda: [calendar.local(i["start"]).astimezone(ZoneInfo(calendar.zone())).strftime("%Y-%m-%dT%H:%M") for i in client.get("/api/v1/calendar", params={"first": (at - timedelta(days=1)).isoformat(), "last": (at + timedelta(days=12)).isoformat()}).json()["items"] if i["id"] == p["id"]]  # noqa: E731
    friday = calendar.iso(calendar.local(day(4, "09:00")))
    client.post(f"/api/v1/calendar/meetings/{p['id']}/cancel", json={"only": friday})
    client.patch(f"/api/v1/calendar/meetings/{p['id']}", json={"starts_at": day(3, "08:30"), "repeats": "30 8 * * 1-5"})       # told at Thursday's
    assert see() == [day(n, "08:30") for n in (0, 1, 2, 3, 7, 8, 9, 10, 11)]
    w = client.post("/api/v1/calendar/meetings", json={"title": "Weekend start", "starts_at": day(-2, "09:00"), "repeats": "0 9 * * 1-5"}).json()
    assert w["start"] == calendar.iso(calendar.local(day(0, "09:00")))                       # begins with the first time there really is one
    for x in (p, w):
        client.post(f"/api/v1/calendar/meetings/{x['id']}/cancel", json={})


def test_agents_are_invited_by_name_too_and_an_unknown_one_is_said(client):
    """"A meeting with Sofia" was one with everybody: the name was passed over in silence (2027-01-02)."""
    at, post = _in(hours=3).strftime("%Y-%m-%dT%H:%M"), lambda path, **b: client.post(f"/api/v1/{path}", json=b)
    p = post("calendar/meetings", title="Lamp", starts_at=at, people=["Cal Writer"]).json()
    assert [x["name"] for x in p["people"]] == ["cal writer"] and not p["everybody"]
    unknown = post("calendar/meetings", title="Lamp", starts_at=at, people=["Nobody Such"])
    assert unknown.status_code == 422 and "cal writer" in unknown.json()["detail"]
    assert client.patch(f"/api/v1/calendar/meetings/{p['id']}", json={"people": ["Nobody Such"]}).status_code == 422
    m = post("meetings", topic="Lamp", **{"with": ["cal_writer", "Overseer"]}).json()
    assert [x["name"] for x in m["people"]] == ["cal writer"]
    m = post(f"meetings/{m['id']}/with", let_go=["cal writer"]).json()
    assert m["people"] == [] and post("meetings", topic="Lamp", **{"with": ["Nobody Such"]}).status_code == 422
