"""The same question asked in two chats is worked on once, and both get the answer."""
import uuid
from types import SimpleNamespace

import pytest

from agentoodle.db import SessionLocal
from agentoodle.jobs.service import settle_merged
from agentoodle.models import Task
from agentoodle.overseer import gateway
from agentoodle.worker import TaskWorker


def _two(db, second="queued"):
    a, b = (Task(prompt="what is new", agent_ids=[], status=s) for s in ("running", second))
    db.add_all([a, b])
    db.commit()
    gateway._run(db, SimpleNamespace(action="merge_tasks", target=str(a.id), params={"duplicates": [str(b.id)]}))
    db.commit()
    return a, b


@pytest.fixture
def db():
    with SessionLocal() as s:
        yield s


def test_the_second_one_waits_and_gets_the_answer(db):
    a, b = _two(db)
    assert b.status == "queued" and b.trigger_json["merged_into"] == str(a.id) and b.error is None
    assert settle_merged(db) == 0 and TaskWorker().claim_one() is None                       # not begun while the other one works
    a.status, a.result = "completed", {"task_id": str(a.id), "final_output": "this", "usage": {"total_tokens": 5}}
    db.commit()
    assert TaskWorker().claim_one() is None
    db.refresh(b)
    assert (b.status, b.result["final_output"], b.result["task_id"], b.result["answered_by"]) == ("completed", "this", str(b.id), str(a.id)) and b.finished_at


def test_when_the_first_one_comes_to_nothing_the_second_runs_itself(db):
    a, b = _two(db)
    a.status = "cancelled"
    db.commit()
    assert TaskWorker().claim_one() == b.id


def test_two_never_wait_for_each_other(db):
    a, b = _two(db)
    gateway._run(db, SimpleNamespace(action="merge_tasks", target=str(b.id), params={"duplicates": [str(a.id)]}))
    assert a.status == "running" and "merged_into" not in (a.trigger_json or {})


def test_one_that_was_already_running_stops_and_waits_too(db, monkeypatch):
    import asyncio

    from agentoodle.core import loop
    from agentoodle.services.agents import seed_default_agents

    seed_default_agents(db)
    a, b = _two(db, "running")
    assert b.status == "cancel_requested"

    class Halted:
        def __init__(self, *_, **__):
            pass

        async def run(self):
            raise loop.Stopped(loop.stop_reason(b.error))
    monkeypatch.setattr(loop, "Loop", Halted)
    asyncio.run(loop.execute(db, b))
    db.refresh(b)
    assert b.status == "queued" and b.trigger_json["merged_into"] == str(a.id) and b.error is None


def test_who_has_begun_to_act_is_not_stopped_and_nobody_waits_for_a_job_that_waits_for_the_person(db):
    """"Open google in edge" was asked again because the first try stood still at a question; the second had just done it when it was stopped for the first (2026-12-26)."""
    from agentoodle.overseer import detectors
    from agentoodle.services.execution_events import add_execution_event

    def pairs():
        return [f.data for f in detectors.run_all(db, []) if f.detector == "duplicate_work"]
    a, b = (Task(prompt="open google in the edge browser", agent_ids=[], status="running") for _ in range(2))
    db.add_all([a, b])
    db.commit()
    assert len(pairs()) == 1
    add_execution_event(db, "tool.started", "x", task_id=b.id)
    db.commit()
    assert [(p["keep"], p["duplicates"]) for p in pairs()] == [(str(b.id), [str(a.id)])]
    add_execution_event(db, "hitl.requested", "may I?", task_id=b.id)
    db.commit()
    assert pairs() == []
    add_execution_event(db, "tool.started", "x", task_id=b.id)
    add_execution_event(db, "tool.started", "x", task_id=a.id)
    db.commit()
    assert pairs() == []


def test_nobody_goes_on_waiting_for_a_job_that_now_waits_for_the_person(db):
    from agentoodle.models import ApprovalRequest

    a, b = _two(db)
    assert settle_merged(db) == 0
    db.add(ApprovalRequest(task_id=a.id, agent_id=uuid.uuid4(), resource_name="shell", status="pending", request_type="hitl_tool"))
    db.commit()
    assert settle_merged(db) == 1 and "merged_into" not in b.trigger_json and b.status == "queued"
