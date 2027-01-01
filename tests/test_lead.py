"""The Overseer leads the leaders (overseer/lead.py): what is under way, the standup, and a word to one who does not get on."""
import asyncio
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentoodle.core import MODE
from agentoodle.db import SessionLocal
from agentoodle.main import app
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.orchestration import working_state
from agentoodle.overseer import lead
from agentoodle.overseer.models import OverseerMessage
from agentoodle.timeutil import now
from test_one_loop import Model, ask, go, last, task, world  # noqa: F401

client = TestClient(app)


@pytest.fixture(autouse=True)
def nothing_else():
    with SessionLocal() as db:
        for t in db.scalars(select(Task).where(Task.status.in_(lead.UNDER_WAY))):
            t.status = "cancelled"
        db.commit()


def _job(prompt, minutes, *events, **more):
    with SessionLocal() as db:
        t = Task(prompt=prompt, status="running", execution_mode=MODE, trigger_json=more.pop("trigger", {"type": "chat", "by": "user"}), **more)
        db.add(t)
        db.flush()
        db.add(ExecutionEvent(task_id=t.id, event_type="task.started", message="s", created_at=now() - timedelta(minutes=minutes)))
        for n, (kind, d) in enumerate(events):
            db.add(ExecutionEvent(task_id=t.id, event_type=kind, message=kind, details=d, created_at=now() - timedelta(seconds=60 - n)))
        db.commit()
        number = t.id
    working_state.save(number, f"{MODE}:main", {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": prompt}, {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]}]})
    return number


class Said:
    """The leaders and the Overseer, as a model."""
    def __init__(self, say=None, leader=None):
        self.say, self.leader, self.asked, self.given, self.not_so = say or [], leader, [], None, []

    async def __call__(self, role, messages, schema="json"):
        if schema is lead._OVERSEER:
            self.given = json.loads(messages[1]["content"])["jobs"]
            return {"content": json.dumps({"not_so": self.not_so, "summary": "All goes well.", "say": self.say})}
        self.asked.append(messages)
        if self.leader:
            raise self.leader
        return {"content": json.dumps({"done": f"read for {messages[1]['content']}", "next": "write", "blocked": "", "needs": "the address", "found": ""})}


def _look(said, **k):
    with SessionLocal() as db:
        return asyncio.run(lead.look(db, said, **k))


def _events(job, kind):
    with SessionLocal() as db:
        return [e.details for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == job, ExecutionEvent.event_type == kind).order_by(ExecutionEvent.created_at))]


def test_a_short_job_is_left_alone_and_a_long_one_says_where_it_is():
    said = Said()
    job = _job("count boats", 4)
    assert _look(said) == {"standup": 0, "said": 0} and not said.asked
    assert _look(said, now=now() + timedelta(minutes=7)) == {"standup": 1, "said": 0}
    assert said.asked[0][-1]["content"].startswith("STANDUP") and not any(m.get("tool_calls") for m in said.asked[0])          # without the call it is in the middle of
    assert _events(job, "job.update")[0]["standup"]["needs"] == "the address"
    with SessionLocal() as db:
        m = db.scalars(select(OverseerMessage).where(OverseerMessage.thread == "job-updates").order_by(OverseerMessage.created_at.desc())).first()
        assert m.text == "All goes well." and m.refs["open"].endswith(str(job))
    shown = client.get(f"/api/v1/jobs/card/run:{job}").json()["standup"]
    assert shown["done"] == "read for count boats" and "blocked" not in shown
    assert _look(said) == {"standup": 0, "said": 0}


def test_several_jobs_stand_up_together_sooner_and_the_person_hears_one_word():
    one, two, own = _job("boats", 6), _job("ships", 1), _job("idea", 2, trigger={"type": "overseer"})
    said = Said(say=[{"job": "", "what": "x"}])
    said.say = [{"job": str(two)[:8], "what": "The other job has counted the ships already."}, {"job": "00000000", "what": "nobody"}]
    before = len(_messages())
    assert _look(said) == {"standup": 2, "said": 1} and len(_messages()) == before + 1
    assert {j["id"] for j in said.given} == {str(one), str(two)} and not _events(own, "job.looked_at")
    assert _events(two, "job.told") == [{"text": "The other job has counted the ships already.", "by": "overseer"}] and not _events(one, "job.told")


def _messages():
    with SessionLocal() as db:
        return list(db.scalars(select(OverseerMessage.id).where(OverseerMessage.thread == "job-updates")))


def test_one_that_goes_round_in_circles_is_looked_at_at_once_and_the_person_is_not_bothered():
    fails = [("tool.failed", {"tool": "web", "arguments": {"url": "x"}})] * lead.CIRCLES
    job = _job("read x", 2, *fails)
    said, before = Said(say=[{"job": str(job), "what": "Take the other page."}]), len(_messages())
    assert _look(said) == {"standup": 0, "said": 1} and len(_messages()) == before
    assert "goes_round" in said.given[0]["record"] and _events(job, "job.looked_at")
    assert _look(said) == {"standup": 0, "said": 0}                                     # looked at once, until it happens again


def test_without_the_model_the_record_speaks():
    _job("count boats", 12, ("tool.started", {"tool": "web", "arguments": {"query": "boats"}}))

    class Away(Said):
        async def __call__(self, *a, **k):
            raise RuntimeError("away")
    assert _look(Away())["standup"] == 1
    with SessionLocal() as db:
        text = db.scalars(select(OverseerMessage).where(OverseerMessage.thread == "job-updates").order_by(OverseerMessage.created_at.desc())).first().text
    assert "count boats" in text and "1 step taken" in text


def test_the_person_asks_for_a_standup_and_has_a_word_passed_on(world, monkeypatch):
    other = _job("count the boats", 1)
    said = Said()
    monkeypatch.setattr("agentoodle.activities.ask", said)
    model = Model([("schedule", {"action": "jobs"})], [("schedule", {"action": "standup"})], [("schedule", {"action": "tell", "id": str(other), "task": "also the red ones"})], "Told.")
    mine = ask("how far are they")
    assert go(mine, model)["final_output"] == "Told."
    there, stood, told = (json.loads(x) for x in last(model)[-3:])
    assert [j["id"] for j in there["jobs"]] == [str(other)] and there["jobs"][0]["leader"] == "Leader of count the boats"          # not its own
    assert stood["leaders"][0]["says"]["next"] == "write" and told["ok"] and _events(other, "job.told")[0]["text"] == "also the red ones"


def test_a_leader_has_no_say_in_the_job_of_another(world):
    other = _job("count the boats", 1)
    with SessionLocal() as db:
        a = Agent(name="Small leader", role="r", system_prompt="x", lifecycle_type="persistent")
        db.add(a)
        db.commit()
        number = str(a.id)
    model = Model([("schedule", {"action": "jobs"})], [("schedule", {"action": "end", "id": str(other)})], [("schedule", {"action": "tell", "id": str(other), "task": "stop"})], "No.")
    go(ask("end them", agent_ids=[number]), model)
    there, ended, told = (json.loads(x) for x in last(model)[-3:])
    assert there["jobs"] == [] and not ended["ok"] and not told["ok"] and task(other)[0] == "running"


def test_what_still_runs_is_not_done_whatever_the_leader_says():
    """Its only program still ran, and it reported four finished runs, the last with a time to come (2027-01-01, job ef074048)."""
    call = {"by": "Agentoodle", "tool": "code", "arguments": {"code": "wait"}}
    job = _job("note four times", 11, ("tool.started", {**call, "arguments": {"code": "first"}}), ("tool.completed", {**call, "arguments": {"code": "first"}, "result_preview": "08:50:37"}), ("tool.started", call))
    said = Said()
    said.not_so = [{"job": str(job), "what": "One of four is done; the second runs."}]
    assert _look(said)["standup"] == 1
    record = said.given[0]["record"]
    assert [f["result"] for f in record["finished"]] == ["08:50:37"] and [r["with"] for r in record["running"]] == [{"code": "wait"}]
    assert '"running"' in said.asked[0][-1]["content"] and "not done" in said.asked[0][-1]["content"]
    kept = _events(job, "job.update")[0]["standup"]
    assert kept["done"] == "One of four is done; the second runs." and kept["next"] == "write"
