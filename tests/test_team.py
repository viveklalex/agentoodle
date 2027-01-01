"""Who works on a job (jobs/team.py): the Overseer, one leader for each job, its helpers and theirs, as the job wrote it down."""
import uuid
from datetime import timedelta

from fastapi.testclient import TestClient

from agentoodle.core.loop import MODE
from agentoodle.db import SessionLocal
from agentoodle.jobs import team
from agentoodle.main import app
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.timeutil import now

client = TestClient(app)


def _job(agent=None, status="running", events=(), **trigger):
    with SessionLocal() as db:
        t = Task(prompt="Compare the three newest phones and write a table of them for me", status=status, execution_mode=MODE, agent_ids=[str(agent)] if agent else [], trigger_json={"type": "chat", "by": "user", **trigger})
        db.add(t)
        db.flush()
        for n, (kind, d) in enumerate(events):
            db.add(ExecutionEvent(task_id=t.id, event_type=kind, message="x", details=d, created_at=now() + timedelta(milliseconds=n)))
        db.commit()
        return t.id


def _begins(key, name, leader="main"):
    return ("agent.started", {"role": "helper", "helper_name": name, "by": name, "key": key, "leader": leader, "task": f"{name} does its part\nand more"})


def _is(key, name, state):
    return ("job.board", {"by": name, "key": key, "state": state, "leader": "main"})


def _of(job):
    with SessionLocal() as db:
        return team.of(db, [db.get(Task, job)])[job]


def test_a_job_has_a_leader_and_helpers_who_may_lead_others():
    job = _job(events=[_begins("a", "Reader"), _begins("c", "Checker"), _begins("b", "Under reader", "a"), _is("b", "Under reader", "done"), _is("c", "Checker", "failed")])
    t = _of(job)
    assert t["leader"]["name"].startswith("Leader of Compare the three newest phones") and t["leader"]["for_the_overseer"] and t["leader"]["state"] == "at work"
    assert [(h["name"], h["level"], h["under"], h["state"]) for h in t["helpers"]] == [
        ("Reader", 1, t["leader"]["name"], "at work"), ("Under reader", 2, "Reader", "done"), ("Checker", 1, t["leader"]["name"], "failed")]
    shown = client.get(f"/api/v1/jobs/card/run:{job}").json()["team"]
    assert [(w["name"], w["level"]) for w in shown] == [("Overseer", 0), (t["leader"]["name"], 1), ("Reader", 2), ("Under reader", 3), ("Checker", 2)]
    assert shown[2]["note"] == "Reader does its part" and client.get(f"/api/v1/executions/{job}").json()["leader"]["name"] == t["leader"]["name"]


def test_nobody_is_at_work_on_a_job_that_is_over():
    assert _of(_job(status="cancelled", events=[_begins("a", "Reader")]))["helpers"][0]["state"] == "stopped"


def test_the_leader_says_what_it_leads_and_a_kept_agent_has_its_own_name():
    job = _job()
    with SessionLocal() as db:
        team.name_it(db, job, "  Newest   phones ")
        a = Agent(name=f"phones_{uuid.uuid4().hex[:6]}", role="researcher", system_prompt="x")
        db.add(a)
        db.commit()
        kept, name = a.id, a.name
    assert _of(job)["leader"]["name"] == "Leader of Newest phones"
    lead = _of(_job(agent=kept))["leader"]
    assert lead["name"] == name and not lead["for_the_overseer"]
