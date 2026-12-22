"""An agent that waits holds no database connection, and nothing unsaved or locked is ever given away."""
import asyncio

import pytest
from sqlalchemy import select, text, update

from agentoodle.db import SessionLocal, released
from agentoodle.jobs.service import stopped_above
from agentoodle.models import Task


def _task(**kw):
    with SessionLocal() as db:
        task = Task(prompt="wait", agent_ids=[], status="running", **kw)
        db.add(task)
        db.commit()
        return task.id


def _held_while_waiting(work):
    """Does the session still hold its transaction while `work` waits?"""
    held = []

    async def main():
        with SessionLocal() as db:
            going = asyncio.create_task(_run(db))
            await asyncio.sleep(0.02)
            held.append(db.in_transaction())
            await going
            db.rollback()

    async def _run(db):
        async def inner():
            work(db)
            await asyncio.sleep(0.05)
            return "done"
        assert await released(inner(), db) == "done"

    asyncio.run(main())
    return held[0]


def test_reading_gives_the_connection_back_and_changes_or_locks_keep_it():
    tid = _task()
    assert not _held_while_waiting(lambda db: db.scalar(select(Task).where(Task.id == tid)))
    assert not _held_while_waiting(lambda db: db.execute(text("select 1")))
    assert _held_while_waiting(lambda db: db.execute(update(Task).where(Task.id == tid).values(error="x")))
    assert _held_while_waiting(lambda db: db.scalar(select(Task).where(Task.id == tid).with_for_update()))

    def unsaved(db):
        db.get(Task, tid).error = "not saved yet"

    assert _held_while_waiting(unsaved)

    def saved(db):
        unsaved(db)
        db.commit()
        db.get(Task, tid)

    assert not _held_while_waiting(saved)
    with SessionLocal() as db:
        assert db.get(Task, tid).error == "not saved yet"               # only what was committed; the update above was rolled back


def test_a_stop_and_an_error_reach_the_work():
    seen = []

    async def work():
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            seen.append("stopped")
            raise

    async def fails():
        await asyncio.sleep(0)
        raise ValueError("broken")

    async def main():
        with SessionLocal() as db:
            with pytest.raises(ValueError, match="broken"):
                await released(fails(), db)
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(_as_task(work(), db), 0.02)

    async def _as_task(w, db):
        return await released(w, db)

    asyncio.run(main())
    assert seen == ["stopped"]


def test_a_job_hears_that_the_one_above_it_was_stopped():
    top = _task()
    middle = _task(trigger_json={"parent_task_id": str(top)})
    with SessionLocal() as db:
        assert not stopped_above(db, {"parent_task_id": str(middle)}) and not stopped_above(db, None)
        db.execute(update(Task).where(Task.id == top).values(status="cancelled"))
        db.commit()
        assert stopped_above(db, {"parent_task_id": str(middle)})
