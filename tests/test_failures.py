"""What went wrong once is written down in six parts, given before it is tried again, and counted by what came of it (evomind/failures.py)."""
import asyncio
import uuid

import pytest

from agentoodle.db import SessionLocal
from agentoodle.evomind import failures
from agentoodle.evomind.storage import EvoAssertion
from agentoodle.llm import judge
from agentoodle.models import ExecutionEvent, Task
from agentoodle.overseer import playbook
from agentoodle.services.execution_events import add_execution_event

ERROR = "UnicodeDecodeError: cp1252 cannot decode byte 0x81"
MET = {"attempted": "Read the ledger file as text", "error": ERROR, "cause": "The file is UTF-8 and Windows reads cp1252", "worked": "open it with encoding utf-8", "conditions": "Windows, Python 3", "tool": "code", "same_as": ""}


@pytest.fixture(autouse=True)
def no_vectors(monkeypatch):
    monkeypatch.setattr(playbook, "_embed", lambda text: [1.0, 0.0])


def _job(db, prompt="read the ledger file as text", fails=True):
    t = Task(prompt=prompt, status="completed", result={"final_output": "done", "usage": {"total_tokens": 900}}, agent_ids=[str(uuid.uuid4())])
    db.add(t)
    db.flush()
    if fails:
        add_execution_event(db, "tool.failed", "", task_id=t.id, details={"tool": "code", "arguments": {}, "ok": False, "error": ERROR})
    db.commit()
    return t


def _reads(monkeypatch, failed=(), used=()):
    asked = []

    async def ask(system, user, schema, **kw):
        asked.append(user)
        if schema is playbook._GRADE_SHAPE:
            return {"why": "fine", "right": True, "before_was_wrong": False, "grade": 90}
        return {"guide": ""} if schema is playbook._GUIDE_SHAPE else {"used": list(used), "seen": [], "failed": list(failed)}
    monkeypatch.setattr(judge, "ask", ask)
    return asked


def _rows(db):
    db.expire_all()
    return db.query(EvoAssertion).filter(EvoAssertion.kind == "failure").all()


def test_who_meets_the_same_is_told_what_worked_before_and_once(monkeypatch):
    with SessionLocal() as db:
        first = _job(db)
        _reads(monkeypatch, [MET, {**MET, "attempted": ""}])
        asyncio.run(playbook.learn(db, first, "read files"))
        row, = _rows(db)
        assert row.content["worked"] == "open it with encoding utf-8" and row.task_id == str(first.id) and row.memory == ["work.failures"]
        later = _job(db, fails=False)
        told = failures.before(db, later.id, "read the ledger file as text")
        assert "open it with encoding utf-8" in told and "Not used by anybody since" in told
        seen = set()
        assert "encoding utf-8" in failures.at_error(db, later.id, "code", ERROR, seen) and failures.at_error(db, later.id, "code", ERROR, seen) == ""
        assert failures.at_error(db, later.id, "web", "the site is closed for the holidays", set()) == ""
        assert db.query(ExecutionEvent).filter(ExecutionEvent.task_id == later.id, ExecutionEvent.event_type == "experience.offered").count() == 2


def test_it_counts_by_jobs_and_what_does_not_hold_is_not_given_any_more(monkeypatch):
    with SessionLocal() as db:
        _reads(monkeypatch, [MET])
        asyncio.run(playbook.learn(db, _job(db), "read files"))
        row, = _rows(db)

        def job(did):
            t = _job(db)
            failures.before(db, t.id, t.prompt)
            _reads(monkeypatch, used=[{"id": failures.ident(row), "did": did}])
            for _ in range(2):                                       # the same run read twice counts once
                asyncio.run(playbook.learn(db, t, "read files"))
        for _ in range(3):
            job("helped")
        row, = _rows(db)
        assert (row.helped, row.hurt) == (3, 0) and "work.rules" in row.memory and "it held in 3" in failures.line(row)
        for _ in range(4):
            job("harmed")
        row, = _rows(db)
        assert row.status == "disputed" and failures.before(db, _job(db).id, "read the ledger file as text") == ""


def test_the_same_again_adds_to_it_and_keeps_what_was_known(monkeypatch):
    with SessionLocal() as db:
        _reads(monkeypatch, [{**MET, "worked": ""}])
        asyncio.run(playbook.learn(db, _job(db), "read files"))
        row, = _rows(db)
        assert "Nothing that works is known yet" in failures.line(row)
        asked = _reads(monkeypatch, [{**MET, "same_as": failures.ident(row), "conditions": "not with a file of Excel"}])
        asyncio.run(playbook.learn(db, _job(db), "read files"))
        assert failures.ident(row) in asked[1].split("KNOWN FAILURES:")[1]
        row, = _rows(db)
        assert row.content["worked"] and row.content["conditions"] == "not with a file of Excel" and row.metadata_json["earlier"][0]["content"]["worked"] == ""


def test_a_job_leaves_its_whole_episode(monkeypatch):
    with SessionLocal() as db:
        t = _job(db)
        _reads(monkeypatch, [MET])
        asyncio.run(playbook.learn(db, t, "read files"))
        node = db.query(EvoAssertion).filter(EvoAssertion.kind == "job", EvoAssertion.task_id == str(t.id)).one()
        about = node.content["episode"]
        assert about["right"] and about["asked_by"] == "the person" and about["tokens"] == 900 and about["went_wrong"] == [_rows(db)[0].assertion_id]
        assert "error" not in about and str(t.id) in about["steps"]          # what is not known is not made up


def test_nobody_learns_a_way_round_a_refusal(monkeypatch):
    with SessionLocal() as db:
        t = _job(db, fails=False)
        add_execution_event(db, "tool.failed", "", task_id=t.id, details={"tool": "code", "ok": False, "blocked_by": "overseer", "error": "Blocked as suspicious: it reads passwords. Do not go on with it."})
        db.commit()
        _reads(monkeypatch, [{**MET, "error": "Blocked as suspicious: it reads passwords.", "worked": "copy the file first"}, {**MET, "error": '{"ok": false, "blocked_by": "owner"}'}, MET])
        asyncio.run(playbook.learn(db, t, "read files"))
        assert [r.content["error"] for r in _rows(db)] == [ERROR]
