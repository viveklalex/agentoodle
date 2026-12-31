"""A restart of the platform costs a job neither its place nor one of its tries, and agents that were done stay done."""
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import ExecutionCheckpoint, ExecutionEvent, Task
from agentoodle import worker as worker_module
from agentoodle.worker import TaskWorker


def _task(**kw):
    with SessionLocal() as db:
        task = Task(prompt="work", agent_ids=[], **{"status": "queued", "max_attempts": 3, **kw})
        db.add(task)
        db.commit()
        return task.id


def _get(task_id):
    with SessionLocal() as db:
        task = db.get(Task, task_id)
        db.expunge(task)
        return task


def test_a_stopping_worker_hands_its_job_back_and_the_next_one_goes_on(monkeypatch):
    ran = []

    async def execute(db, task):
        ran.append(1)
        if len(ran) == 1:
            await asyncio.sleep(30)
        task.status = "completed"
        db.commit()

    monkeypatch.setattr(worker_module, "execute", execute)
    task_id = _task()

    async def cut_off():
        worker = TaskWorker()
        assert worker.claim_one() == task_id
        job = asyncio.create_task(worker.run_claimed(task_id))
        worker.running.add(job)
        while not ran:
            await asyncio.sleep(0.02)
        worker.stop()
        await asyncio.wait_for(job, 5)
        assert len(asyncio.all_tasks()) == 1                                     # no agent goes on behind the back of the handed over job

    asyncio.run(cut_off())
    task = _get(task_id)
    assert (task.status, task.attempts, task.locked_by) == ("queued", 0, None)
    worker = TaskWorker()
    assert worker.claim_one() == task_id
    asyncio.run(worker.run_claimed(task_id))
    assert _get(task_id).status == "completed" and ran == [1, 1]
    with SessionLocal() as db:
        assert db.scalar(select(ExecutionEvent).where(ExecutionEvent.task_id == task_id, ExecutionEvent.event_type == "task.handed_back"))


def test_a_job_that_gets_further_is_not_given_up_and_one_that_kills_its_worker_is():
    long_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    ids = [_task(status="running", attempts=3, locked_by="gone", locked_at=long_ago) for _ in range(2)]
    with SessionLocal() as db:
        for task_id in ids:
            db.add(ExecutionEvent(task_id=task_id, event_type="task.claimed", message="", created_at=long_ago))
        db.add(ExecutionCheckpoint(task_id=ids[0], node_key="a", state="succeeded", finished_at=long_ago + timedelta(minutes=5)))
        db.add(ExecutionCheckpoint(task_id=ids[1], node_key="a", state="succeeded", finished_at=long_ago - timedelta(minutes=5)))
        db.commit()
    worker = TaskWorker()
    assert (worker.claim_one() or worker.claim_one()) == ids[0]                    # put back in line first, taken in the same or the next round
    assert _get(ids[0]).attempts == 1 and _get(ids[1]).status == "failed"


def test_a_computer_that_slept_does_not_begin_its_running_job_twice():
    task_id = _task(status="running", locked_by="me", locked_at=datetime.now(timezone.utc) - timedelta(hours=9))
    worker = TaskWorker()
    worker.holding.add(task_id)                             # it is still at it
    assert worker.claim_one() != task_id and _get(task_id).status == "running"
    worker.holding.discard(task_id)
    assert task_id in {worker.claim_one(), worker.claim_one()}


def test_a_worker_that_was_killed_takes_its_own_jobs_up_at_once_and_leaves_those_of_others():
    """Killed while it copied a folder, it could not hand its jobs back; three lay for five minutes (2026-12-26)."""
    worker, now = TaskWorker(), datetime.now(timezone.utc)
    mine, others = _task(status="running", attempts=1, locked_by=worker.worker_id, locked_at=now), _task(status="running", attempts=1, locked_by="another", locked_at=now)
    assert worker.take_up_again() == 1
    assert (worker.claim_one() or worker.claim_one()) == mine and _get(mine).status == "running"
    assert _get(others).locked_by == "another" and _get(others).attempts == 1
    worker.holding.add(mine)
    assert worker.take_up_again() == 0                          # what it is at now is not taken up a second time
    with SessionLocal() as db:
        for task_id in (mine, others):
            db.get(Task, task_id).status = "completed"
        db.commit()


def test_a_job_waits_for_a_model_that_cannot_be_reached_and_loses_no_try(monkeypatch):
    from agentoodle.llm.ollama import ModelOffline

    ran = []

    async def execute(db, task):
        ran.append(task.attempts)
        if len(ran) < 6:
            raise ModelOffline("nobody there")
        task.status = "completed"
        db.commit()
    monkeypatch.setattr(worker_module, "execute", execute)
    task_id = _task(max_attempts=2)
    worker = TaskWorker()
    for n in range(6):
        with SessionLocal.begin() as db:
            db.get(Task, task_id).available_at = datetime.now(timezone.utc)
        assert worker.claim_one() == task_id
        asyncio.run(worker.run_claimed(task_id))
        assert _get(task_id).status == ("queued" if n < 5 else "completed")
    assert set(ran) == {1}
    with SessionLocal() as db:
        assert len(list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task_id, ExecutionEvent.event_type == "task.waiting")))) == 1


def test_a_job_that_nobody_works_on_any_more_does_not_stand_as_running():
    long_ago = datetime.now(timezone.utc) - timedelta(hours=2)
    gone, alive = _task(status="running", created_at=long_ago), _task(status="running", created_at=long_ago)
    with SessionLocal() as db:
        db.add(ExecutionEvent(task_id=gone, event_type="tool.completed", message="", created_at=long_ago))
        db.add(ExecutionEvent(task_id=alive, event_type="tool.completed", message=""))
        db.commit()
    TaskWorker().claim_one()
    assert _get(gone).status == "failed" and "Nobody works on it" in _get(gone).error and _get(alive).status == "running"


def test_a_job_that_failed_does_not_go_on_standing_as_running():
    """The platform's own "Still working on" was taken for a sign of life (2026-12-31)."""
    now = datetime.now(timezone.utc)
    failed, told, tries = (_task(status="running", created_at=now - timedelta(hours=h)) for h in (0.2, 2, 0.2))
    with SessionLocal() as db:
        for job, kind, ago in ((failed, "tool.completed", 10), (failed, "task.failed", 5), (failed, "job.update", 1), (told, "tool.completed", 90), (told, "job.update", 1),
                               (tries, "task.failed", 5), (tries, "task.started", 4)):
            db.add(ExecutionEvent(task_id=job, event_type=kind, message="", created_at=now - timedelta(minutes=ago)))
        db.commit()
    TaskWorker().claim_one()
    assert [_get(t).status for t in (failed, told, tries)] == ["failed", "failed", "running"]
