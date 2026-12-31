"""One package for a piece of work (evomind/package.py): each memory once, only what may be read, and what it was worth is counted."""
import asyncio
import uuid

from agentoodle.db import SessionLocal
from agentoodle.evomind import failures, package
from agentoodle.llm import embeddings, judge
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.overseer import playbook
from memory_rows import row as _row
from test_memory_recall import fake_embed


def _agent(db, name):
    a = Agent(name=f"{name} {uuid.uuid4().hex[:6]}", role="helper", model_name="m", system_prompt="x")
    db.add(a)
    db.flush()
    return a


def _task(db, prompt="what salary do data engineers in Berlin get"):
    t = Task(prompt=prompt, status="completed", result={"final_output": "done"})
    db.add(t)
    db.commit()
    return t


def _meaning(monkeypatch):
    monkeypatch.setattr(embeddings, "model", lambda: "fake-embed")
    monkeypatch.setattr(embeddings, "embed_many", fake_embed)
    monkeypatch.setattr(playbook, "_embed", lambda text: [1.0, 0.0])


def test_an_agent_that_begins_is_told_what_is_near_and_only_that(monkeypatch):
    _meaning(monkeypatch)
    with SessionLocal() as db:
        one, other = _agent(db, "one"), _agent(db, "other")
        db.add_all([_row("Salary for data engineers in Berlin", {"summary": "about 75,000"}), _row("Weather in Chennai", {"summary": "hot"})])
        db.add(_row("Salary for data engineers in Berlin, my own note", {"summary": "private words"}, scope="private", agent=other))
        db.commit()
        t = _task(db)
        text = package.for_job(db, t.id, t.prompt, one)
        assert "75,000" in text and "Chennai" not in text and "private words" not in text
        assert "private words" in package.for_job(db, _task(db).id, t.prompt, other)
        assert package.for_job(db, _task(db, "weather").id, "tell me a joke", one) == ""
        e = db.query(ExecutionEvent).filter(ExecutionEvent.task_id == t.id, ExecutionEvent.event_type == "experience.offered").one()
        assert len(e.details["memories"]) == 1


def test_the_package_says_where_it_came_from_and_a_long_one_is_named_not_cut(monkeypatch):
    _meaning(monkeypatch)
    with SessionLocal() as db:
        db.add(_row("Salary for data engineers in Berlin", {"summary": "long " * 400}))
        db.commit()
        found = package.gather(db, "salary of data engineers", everything=True)
        rows = [e for s in package.SECTIONS for e in found[s] if e.get("id") in found["confidence"]]
        assert len({e["id"] for e in rows}) == len(rows) and {p["id"] for p in found["provenance"]} == {e["id"] for e in rows}
        big = next(e for e in rows if e["title"] == "Salary for data engineers in Berlin" and "open" in e)
        assert "text" not in big and big["id"] in package.as_text(found)


def test_what_a_memory_was_worth_is_counted_once_for_each_job(monkeypatch):
    _meaning(monkeypatch)
    with SessionLocal() as db:
        row = _row("Salary for data engineers in Berlin, wrong", {"summary": "about 5"})
        db.add(row)
        db.commit()

        def job(did):
            t = _task(db)
            assert "about 5" in package.for_job(db, t.id, t.prompt, None)

            async def ask(system, user, schema, **kw):
                if schema is playbook._GRADE_SHAPE:
                    return {"why": "x", "right": False, "before_was_wrong": False, "grade": 10}
                return {"guide": ""} if schema is playbook._GUIDE_SHAPE else {"used": [{"id": package.ident(row), "did": did}], "seen": [], "failed": []}
            monkeypatch.setattr(judge, "ask", ask)
            asyncio.run(playbook.learn(db, t, "salaries"))
            asyncio.run(playbook.learn(db, t, "salaries"))
        job("harmed")
        db.refresh(row)
        assert (row.helped, row.hurt, row.status) == (0, 1, "validated")
        job("harmed")
        db.refresh(row)
        assert row.hurt == 2 and row.status == "disputed" and "about 5" not in package.for_job(db, _task(db).id, "salary of data engineers in Berlin", None)
        row.told_by = "owner"
        assert failures.weigh(row, "harmed", "another job") and row.hurt == 3
