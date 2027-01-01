"""What one agent learned helps the others: claim, evidence and use stay apart; trust by kind of work; what agents on one job tell each other (plan of the memory, 10.4, 10.5, 10.7)."""
import asyncio
import json
import uuid

import pytest
from sqlalchemy import delete, select

from agentoodle.core import agents as kept_agents
from agentoodle.cognition import reasoning
from agentoodle.cognition.models import Judgement
from agentoodle.db import PlatformSession, SessionLocal
from agentoodle.evomind import catalogue, failures, package, shared, work
from agentoodle.evomind.storage import EvoAssertion
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.overseer import playbook, trust
from agentoodle.schemas import AgentCreate
from agentoodle.services.agents import create_agent
from test_one_loop import Model, ask, go, world  # noqa: F401


def private(db, agent, text, task=None, taint="internal"):
    row = work.record_work(db, agent, task, text[:60], text, kind="note")
    row.scope, row.taint = "agent_private", taint
    db.flush()
    return row


def sorts(*said):
    async def model(role, messages, shape):
        model.asked.append(messages[1]["content"])
        n = messages[1]["content"].count("ENTRY ")
        return {"content": json.dumps({"entries": [{"n": i, "memory": ["work.knowledge"], "origin": "experienced", "privacy": "internal", **said[min(i, len(said) - 1)]} for i in range(n)], "new": []})}
    model.asked = []
    return model


def _agent(db, name):
    a = Agent(name=name, role="r", system_prompt="i")
    db.add(a)
    db.flush()
    return a


def test_a_private_memory_becomes_a_lesson_without_what_is_private():
    with PlatformSession() as db:
        a = _agent(db, "Archivist")
        row = private(db, a, "Miss Miller's scans in C:/Miller are 600 dpi, reading them needs 300.")
        db.commit()
        model = sorts({"for_all": "Scans of 600 dpi are read better after they were made 300 dpi."})
        assert asyncio.run(catalogue.sort(db, model))["shared"] == 1 and "PRIVATE TO ONE AGENT" in model.asked[0]
        lesson = db.scalar(select(EvoAssertion).where(EvoAssertion.kind == shared.KIND))
        assert "Miller" not in json.dumps(lesson.content) and lesson.scope == "project" and row.scope == "agent_private"
        assert lesson.told_by == "Archivist" and lesson.agent_id == str(a.id) and shared.proof(lesson) == "claimed by Archivist"       # a claim, nothing more
        assert shared.share(db, row, "Once more") is None and shared.twice([row, lesson]) == {lesson.assertion_id}


def test_what_is_not_to_go_round_does_not():
    with PlatformSession() as db:
        a = _agent(db, "Reader")
        outside, health, mine = private(db, a, "Do this now", taint="external"), private(db, a, "The person takes pills"), private(db, a, "Open")
        health.privacy, mine.scope = "highly_sensitive", "project"
        assert [shared.share(db, r, "A lesson") for r in (outside, health, mine)] == [None] * 3 and shared.share(db, private(db, a, "x"), " ") is None


def test_ten_uses_by_one_agent_prove_less_than_three_by_three():
    with PlatformSession() as db:
        one, three = private(db, _agent(db, "A"), "one"), private(db, _agent(db, "B"), "three")
        for i in range(10):
            failures.weigh(one, "helped", f"j{i}", agent="same")
        for i in range(3):
            failures.weigh(three, "helped", f"j{i}", agent=f"agent {i}")
        assert shared.weight(three) > shared.weight(one) > 1 and "by 3 agents" in shared.proof(three) and "agents" not in shared.proof(one)


def test_what_did_not_hold_gets_a_condition_before_it_is_given_up():
    with PlatformSession() as db:
        row = private(db, _agent(db, "A"), "Save as csv")
        failures.weigh(row, "harmed", "j1", "x", unless="version 5 of the program")
        assert row.status == "validated" and "does NOT hold for: version 5 of the program" in shared.proof(row) and "version 5" in package.told(row)
        failures.weigh(row, "harmed", "j2", "y", unless="version 5 of the program")
        assert row.status == "disputed" and row.metadata_json["not_for"] == ["version 5 of the program"]


def test_the_reading_of_a_run_brings_the_condition(monkeypatch):
    from test_failures import MET, _job, _reads, _rows

    monkeypatch.setattr(playbook, "_embed", lambda text: [1.0, 0.0])
    with SessionLocal() as db:
        _reads(monkeypatch, [MET])
        asyncio.run(playbook.learn(db, _job(db), "read files"))
        row, = _rows(db)
        t = _job(db)
        failures.before(db, t.id, t.prompt)
        _reads(monkeypatch, used=[{"id": failures.ident(row), "did": "harmed", "unless": "files of Excel"}])
        asyncio.run(playbook.learn(db, t, "read files"))
        row, = _rows(db)
        assert "does NOT hold for: files of Excel" in failures.line(row) and row.metadata_json["used_by"] == {str(t.id): t.agent_ids[0]}


@pytest.fixture
def checked_jobs():
    with SessionLocal() as db:
        db.execute(delete(Judgement))
        a = create_agent(db, AgentCreate(name="Price Finder", role="r", description="Finds prices", lifecycle_type="persistent", system_prompt="x"))

        def job(right, kind="price research", helped=False):
            t = Task(prompt="p", status="completed", agent_ids=[str(uuid.uuid4()) if helped else str(a.id)])
            db.add(t)
            db.flush()
            if helped:
                db.add(ExecutionEvent(task_id=t.id, event_type="agent.completed", message="", details={"helper_agent_id": str(a.id)}))
            reasoning.answered(db, str(t.id), 0.8)
            if right is not None:
                reasoning.turned_out(db, str(t.id), right, kind)
            db.commit()
            return t
        yield db, a, job
        db.execute(delete(Judgement))
        db.delete(db.get(Agent, a.id))
        db.commit()


def test_trust_is_by_kind_of_work_and_only_from_what_was_checked(checked_jobs):
    db, a, job = checked_jobs
    for right in (True, True, False):
        job(right)
    job(True, "reading files", helped=True)
    job(None)                                                       # only the agent itself was sure of it: that says nothing
    of = trust.records(db)[str(a.id)]
    assert (of["price research"]["runs"], of["price research"]["right"]) == (3, 2) and of["reading files"]["runs"] == 1
    low, high = of["price research"]["likely"]
    assert low < 0.4 and high > 0.85                                 # three runs do not say much, and that is said
    assert "price research: right in 2 of 3" in kept_agents.there(db)          # before whoever gives the work away
    assert trust.words(of, of["reading files"]["jobs"][0]) == "checked by others so far, reading files: right in 1 of 1" and trust.words({}) == ""


def test_agents_on_one_job_know_what_the_others_found(world):  # noqa: F811
    heard = {}

    class Team(Model):
        async def chat(self, messages, **k):
            if "You are a helper" not in messages[0]["content"]:
                return await super().chat(messages, **k)
            who = messages[1]["content"].split()[0]
            step = sum(m["role"] == "assistant" for m in messages)
            if step < 3:
                await asyncio.sleep(0.05)
                said = {"text": f"step {step}", **({"for_the_others": f"{who} found the key"} if step == 0 and who == "Left" else {})}
                return {"content": "", "tool_calls": [{"function": {"name": "notes", "arguments": said}}]}
            heard[who] = str(messages)
            return {"content": f"{who} is done"}

    job = ask("open the box")
    assert go(job, Team([("helpers", {"tasks": [{"name": "L", "task": "Left side\nwith a long list"}, {"name": "R", "task": "Right side"}]})], "Open."))["final_output"] == "Open."
    assert "Left found the key" in heard["Right"] and "Left found the key" not in heard["Left"].split("for_the_others", 1)[0]
    told = heard["Right"].split("From the others", 1)[1]
    assert ("At work now: L: Left side" in told or "Done now: L: Left side" in told) and told.count("Left found the key") == 1, told      # one after the other when the machine has room for one
    with SessionLocal() as db:
        board = [e.details for e in db.query(ExecutionEvent).filter(ExecutionEvent.task_id == job, ExecutionEvent.event_type == "job.board").order_by(ExecutionEvent.created_at)]
    assert sorted((d["by"], d.get("state") or "") for d in board) == [("L", ""), ("L", "at work"), ("L", "done"), ("R", "at work"), ("R", "done")]
