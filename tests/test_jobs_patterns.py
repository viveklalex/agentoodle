import asyncio
from datetime import datetime, timedelta, timezone


from agentoodle.db import SessionLocal
from agentoodle.jobs import service as jobs
from agentoodle.models import AgentSchedule, Task


def _nodes():
    return [
        {"key": "router", "name": "Router", "route_to": ["sql", "py"]},
        {"key": "sql", "name": "SQL agent", "task": "SQL questions"},
        {"key": "py", "name": "Python agent", "task": "Python questions"},
    ]


def test_continuous_job_restarts_after_gap():
    with SessionLocal() as db:
        job = jobs.define(db, name="watch", prompt="watch prices", kind="continuous", gap_seconds=60)
        assert jobs.poll_event_driven(db) == 1              # first run starts right away
        assert jobs.poll_event_driven(db) == 0              # in flight: no second copy
        run = db.scalar(jobs.select(Task).where(Task.schedule_id == job.id))
        run.status, run.finished_at = "completed", datetime.now(timezone.utc)
        db.flush()
        assert jobs.poll_event_driven(db) == 0              # gap not over yet
        run.finished_at = datetime.now(timezone.utc) - timedelta(seconds=61)
        db.flush()
        assert jobs.poll_event_driven(db) == 1


def test_after_job_waits_for_all_upstreams_and_gets_their_results():
    with SessionLocal() as db:
        a = jobs.define(db, name="research A", prompt="A", kind="manual")
        b = jobs.define(db, name="research B", prompt="B", kind="manual")
        c = jobs.define(db, name="combine", prompt="Combine", kind="after", after=[str(a.id), str(b.id)])
        c.last_run_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        ta = jobs.enqueue(db, a, reason="manual")
        ta.status, ta.finished_at, ta.result = "completed", datetime.now(timezone.utc), {"final_output": "A-result"}
        db.flush()
        assert jobs.poll_event_driven(db) == 0               # B not done
        tb = jobs.enqueue(db, b, reason="manual")
        tb.status, tb.finished_at, tb.result = "completed", datetime.now(timezone.utc), {"final_output": "B-result"}
        db.flush()
        assert jobs.poll_event_driven(db) == 1
        run = db.scalar(jobs.select(Task).where(Task.schedule_id == c.id))
        assert "A-result" in run.prompt and "B-result" in run.prompt


def test_event_driven_jobs_stay_out_of_cron_poll():
    with SessionLocal() as db:
        job = jobs.define(db, name="m", prompt="p", kind="manual")
        assert job.next_run_at.year == 9999 and job.cron_expression == "@manual"
        assert isinstance(job, AgentSchedule)


def test_capacity_gate_follows_machine(monkeypatch):
    from agentoodle import capacity
    monkeypatch.setattr(capacity, "parallel", lambda: 3)
    live, peak = [0], [0]
    gate = capacity.AdaptiveGate()

    async def work():
        async with gate:
            live[0] += 1; peak[0] = max(peak[0], live[0]); await asyncio.sleep(0.01); live[0] -= 1

    async def main():
        await asyncio.gather(*(work() for _ in range(30)))
    asyncio.run(main())
    assert peak[0] == 3
    s = capacity.snapshot(fresh=True)
    assert s["parallel"] >= 1 and s["limited_by"] in {"memory", "cpu", "model"}


def test_who_waits_is_called_in_turn_and_a_growing_machine_lets_more_in(monkeypatch):
    from agentoodle import capacity

    size, order = [2], []
    monkeypatch.setattr(capacity, "parallel", lambda *a, **k: size[0])
    monkeypatch.setattr(capacity.AdaptiveGate, "LOOK", 0.01)

    async def main():
        gate, leave = capacity.AdaptiveGate(), asyncio.Event()

        async def one(n):
            async with gate:
                order.append(n)
                await leave.wait()
        runs = [asyncio.create_task(one(n)) for n in range(6)]
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert order == [0, 1]
        runs[2].cancel()                                     # one that waits is stopped: it takes nobody's place
        size[0] = 4
        await asyncio.sleep(0.1)
        assert order == [0, 1, 3, 4] and gate.active == 4
        leave.set()
        await asyncio.gather(*runs, return_exceptions=True)
        assert order == [0, 1, 3, 4, 5] and gate.active == 0 and not gate._line
    asyncio.run(main())
