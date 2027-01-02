"""Leaders with a name, and talking to one beside its work (src/agentoodle/overseer/leaders.py)."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentoodle.db import PlatformSession
from agentoodle.jobs import team
from agentoodle.main import app
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.overseer import leaders
from agentoodle.services.execution_events import add_execution_event


@pytest.fixture
def client():
    from agentoodle.services.agents import seed_default_agents

    with PlatformSession() as db:
        seed_default_agents(db)
        db.commit()
    return TestClient(app)


@pytest.fixture
def job(client):
    def made(prompt="Compare the three newest phones", ago=90, status="running", **trigger):
        with PlatformSession() as db:
            main = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
            t = Task(prompt=prompt, status=status, agent_ids=[str(main.id)], trigger_json={"type": "chat", **trigger})
            db.add(t)
            db.flush()
            e = add_execution_event(db, "task.started", "The agent begins", task_id=t.id)
            db.flush()
            e.created_at = datetime.now(timezone.utc) - timedelta(seconds=ago)
            db.commit()
            return t.id
    return made


def _says(*replies, asked=None):
    left = list(replies)

    async def ask(role, messages, schema="json"):
        if asked is not None:
            asked.append(messages)
        return {"content": json.dumps(left.pop(0))}
    return ask


NEW = {"take": "", "name": "Mira", "voice": "woman", "role": "research lead", "description": "Leads comparisons.", "personality": "Dry and quick.", "title": "Newest phones"}


def _appoint(task_id, ask):
    with PlatformSession() as db:
        who = asyncio.run(leaders.appoint(db, db.get(Task, task_id), ask))
        return who and who.name


def test_only_work_that_takes_longer_gets_a_leader(job):
    long, _, _ = job(), job(ago=5), job(type="overseer")
    with PlatformSession() as db:
        assert [t.id for t in leaders.waiting(db)] == [long]


def test_a_leader_stays_for_later_work_and_leads_one_job_at_a_time(job):
    first, second = job(), job("Compare laptops")
    assert _appoint(first, _says(NEW)) == "Mira"
    with PlatformSession() as db:
        t = db.get(Task, first)
        assert team.of(db, [t])[first]["leader"]["name"] == "Mira" and team.title(t) == "Newest phones"
        mira = db.scalar(select(Agent).where(Agent.name == "Mira"))
        assert mira.lifecycle_type == "persistent" and mira.metadata_json["identity"]["voice"] and mira.metadata_json["identity"]["personality"] == "Dry and quick."
    asked = []
    assert _appoint(second, _says({**NEW, "name": "Otto", "title": "Laptops"}, asked=asked)) == "Otto"
    assert json.loads(asked[0][1]["content"])["free"] == []          # Mira has work
    with PlatformSession() as db:
        db.get(Task, first).status = "completed"
        db.commit()
    assert _appoint(job("Compare cameras"), _says({**NEW, "take": "Mira", "name": "", "title": "Cameras"})) == "Mira"
    from agentoodle.voice import identity
    with PlatformSession() as db:
        mira = db.scalar(select(Agent).where(Agent.name == "Mira"))
        assert next(iter(identity.sound(db, identity.of(db, mira))["mix"]))[1] == "f"      # a voice as the name makes one expect


def test_two_leaders_never_have_the_same_name_and_without_a_model_somebody_free_leads(job):
    assert _appoint(job(), _says(NEW)) == "Mira"
    assert _appoint(job("b"), _says(NEW)) is None                  # asked again at the next look

    async def away(*_a, **_k):
        raise RuntimeError("offline")
    assert _appoint(job("c"), away) is None
    with PlatformSession() as db:
        for t in db.scalars(select(Task)):
            t.status = "completed"
        db.commit()
    assert _appoint(job("d"), away) == "Mira"


ASIDE = {"answer": "I have two of the three.", "change": "", "plan": "", "affected": [], "stays": [], "void": [], "helpers": [], "control": "", "others": []}


def _talk(task_id, text, reply, **more):
    return asyncio.run(leaders.talk(task_id, text, more.pop("spoken", False), _says(reply, **more)))


def test_a_question_to_a_leader_changes_nothing_in_its_work(job):
    t = job()
    _appoint(t, _says(NEW))
    asked = []
    got = _talk(t, "How far are you?", ASIDE, asked=asked, spoken=True)
    assert got["answer"] == "I have two of the three." and got["who"] == "Mira" and got["did"] == {} and got["voice"]["mix"]
    assert "You are Mira" in asked[0][-1]["content"] and "read out" in asked[0][-1]["content"]
    with PlatformSession() as db:
        assert not list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type.in_(("job.told", "job.plan")))))
        assert [(w["who"], w["spoken"]) for w in leaders.words(db, t)] == [("person", True), ("leader", True)]


def test_a_change_makes_a_new_version_of_the_plan_and_reaches_the_work_and_its_helpers(client, job):
    t, other = job(), job("Write the report on phones")
    _appoint(t, _says(NEW))
    with PlatformSession() as db:
        add_execution_event(db, "agent.notes", "wrote", task_id=t, details={"notes": "1 find\n2 compare", "lead": True})
        add_execution_event(db, "agent.notes", "wrote", task_id=t, details={"notes": "my own", "lead": False})
        add_execution_event(db, "agent.started", "s", task_id=t, details={"role": "helper", "helper_name": "Reader", "key": "k1", "leader": "main", "task": "read"})
        db.commit()
    got = _talk(t, "Leave out Apple and add prices", {**ASIDE, "answer": "I add prices.", "change": "Without Apple, with prices", "plan": "1 find (done)\n2 compare with prices", "affected": ["2"], "stays": ["1"], "void": ["the Apple part"],
                                                     "helpers": [{"name": "Reader", "what": "stop"}, {"name": "Nobody", "what": "x"}], "others": [{"job": str(other), "what": "Prices come from Mira"}]})
    assert got["did"]["version"] == 2 and got["did"]["helpers"] == [{"name": "Reader", "what": "stop"}] and got["did"]["passed_on"] == 1
    w = client.get(f"/api/v1/leaders/{t}").json()
    assert [(v["version"], v["plan"].split("\n")[0]) for v in w["plan"]] == [(1, "1 find"), (2, "1 find (done)")] and w["plan"][1]["void"] == ["the Apple part"]
    assert w["who"]["name"] == "Mira" and [s["who"] for s in w["said"]] == ["person", "leader"]
    with PlatformSession() as db:
        told = {(e.task_id, (e.details or {}).get("by")) for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == "job.told"))}
        assert told == {(t, "person"), (other, "overseer")}


def test_a_leader_holds_goes_on_and_ends_its_job_only_when_asked_for_just_that(job):
    t = job()
    assert _talk(t, "Wait a moment", {**ASIDE, "control": "pause"})["did"]["control"] == "pause"
    with PlatformSession() as db:
        assert db.get(Task, t).status == "blocked"
    assert _talk(t, "Go on", {**ASIDE, "control": "resume"})["did"]["control"] == "resume"
    _talk(t, "Stop it for good", {**ASIDE, "control": "stop"})
    with PlatformSession() as db:
        assert db.get(Task, t).status in ("cancelled", "cancel_requested")


def test_after_the_work_the_leader_still_answers_and_takes_new_work(job):
    t = job(status="completed")
    got = _talk(t, "Do the same for tablets", {"answer": "I begin with tablets.", "new_job": "Compare the three newest tablets"})
    with PlatformSession() as db:
        new = db.scalar(select(Task).where(Task.prompt == "Compare the three newest tablets"))
        assert str(new.id) == got["did"]["new_job"] and new.trigger_json["after_job"] == str(t)


def test_the_meeting_shows_who_leads_what_and_who_is_free(client, job):
    t = job()
    _appoint(t, _says(NEW))
    m = client.get("/api/v1/leaders").json()
    assert m["overseer"]["name"] == "Overseer" and [(c["title"], c["who"]["name"]) for c in m["leaders"]] == [("Newest phones", "Mira")] and m["free"] == []
    with PlatformSession() as db:
        db.get(Task, t).status = "completed"
        db.commit()
    m = client.get("/api/v1/leaders").json()
    assert m["leaders"] == [] and m["free"][0]["name"] == "Mira" and m["free"][0]["last"]["task_id"] == str(t)


def test_news_of_a_job_is_told_by_its_leader_and_an_awaited_answer_is_no_news(client, job):
    t, waited = job(), job("What is the time", spoken=True)
    _appoint(t, _says(NEW))
    with PlatformSession() as db:
        for n in (t, waited):
            add_execution_event(db, "task.completed", "Done", task_id=n)
        db.commit()
    items = [i for i in client.get("/api/v1/voice/news").json()["items"]]
    assert [(i["who"], i["rank"], i["text"]) for i in items] == [("Mira", "important", "Newest phones is done.")]


def test_what_was_said_is_kept_as_long_as_the_person_wants(client, job):
    from uuid import uuid4

    from agentoodle.voice import identity
    from agentoodle.voice.models import LeaderWord

    number = uuid4()
    with PlatformSession() as db:
        for days in (1, 9):
            db.add(LeaderWord(task_id=number, who="person", text=f"{days} days ago", created_at=datetime.now(timezone.utc) - timedelta(days=days)))
        db.commit()
        assert leaders.forget_old(db) == 0                    # for good, unless the person says otherwise
        identity.settings(db, {"keep_words_days": 7})
        assert leaders.forget_old(db) == 1
        assert [w["text"] for w in leaders.words(db, number)] == ["1 days ago"]


def test_the_manager_of_the_department_leads_its_jobs_and_work_on_the_platform_needs_nobody(job):
    """A job through Finance got a new "Priya, Finance Manager" over it beside the one there was (2027-01-02)."""
    from agentoodle.core import structure

    with PlatformSession() as db:
        for n in ("Ines", "Paul"):
            db.add(Agent(name=n, role="worker", description="Money", system_prompt="x", lifecycle_type="persistent"))
        db.flush()
        structure.arrange(db, [{"name": "Finance", "people": [{"name": "Ines", "position": "Finance Manager"}, {"name": "Paul", "reports_to": "Ines"}]}], "user")
        db.commit()
    asked, take = [], {**NEW, "take": "Ines", "name": ""}
    assert _appoint(job("Work out the budget"), _says(take, asked=asked)) == "Ines" == _appoint(job("And the next one"), _says(take))          # several at a time
    assert '"place": "Finance Manager in Finance"' in asked[0][1]["content"] and "Paul" not in json.dumps(json.loads(asked[0][1]["content"])["free"])
    own = job("Make a department HR")
    assert _appoint(own, _says({**NEW, "take": "nobody", "name": ""})) is None
    with PlatformSession() as db:
        assert own not in [t.id for t in leaders.waiting(db)]
