import asyncio
from datetime import datetime, timedelta, timezone

from agentoodle.db import SessionLocal
from agentoodle.jobs import service as jobs
from agentoodle.models import AgentSchedule, Task
from agentoodle.orchestration import execution_manager as em


def _nodes():
    return [
        {"key": "router", "name": "Router", "route_to": ["sql", "py"]},
        {"key": "sql", "name": "SQL agent", "task": "SQL questions"},
        {"key": "py", "name": "Python agent", "task": "Python questions"},
    ]


def test_router_branches_depend_on_router_and_unchosen_are_skipped():
    pol = em.build_policies(_nodes())
    assert pol["sql"].routed_by == "router" and "router" in pol["sql"].depends_on
    states = {"router": "succeeded", "sql": "pending", "py": "pending"}
    outputs = {"router": {"output": "x", "route": ["sql"]}}
    assert em.decide(pol["sql"], states, outputs)[0] == "ready"
    verdict, reason = em.decide(pol["py"], states, outputs)
    assert verdict == "skipped" and "router" in reason


def test_refine_spec_parsing():
    pol = em.build_policies([{"key": "a", "name": "A", "refine": {"until": "tests pass", "max_rounds": 9}}])
    assert pol["a"].refine == {"until": "tests pass", "reviewer": "", "max_rounds": 5}
    assert em.build_policies([{"key": "a", "name": "A", "refine": {}}])["a"].refine is None


def test_refine_loop_reruns_until_judge_passes(monkeypatch):
    verdicts = iter([(False, "add sources"), (True, "")])

    async def fake_judge(node, output, spec, client=None):
        return next(verdicts)
    monkeypatch.setattr(em, "judge", fake_judge)
    calls = []

    class Mgr:
        task = type("T", (), {"id": None})()
        semaphore = asyncio.Semaphore(1)
        def _agent_id(self, k): return None
        def set_state(self, *a, **k): pass
        async def _run_with_deadline(self, node, trimmed, missing, model, t):
            calls.append(node.get("replan_note"))
            return {"output": "v2 with sources"}

    monkeypatch.setattr(em, "add_execution_event", lambda *a, **k: None)
    pol = em.build_policies([{"key": "a", "name": "A", "refine": {"until": "sources"}}])["a"]
    node = {"key": "a", "name": "A"}
    out = asyncio.run(em.AgentExecutionManager._refine(Mgr(), "a", node, pol, {"output": "v1"}, {}, [], None))
    assert out["output"] == "v2 with sources" and len(calls) == 1 and "add sources" in calls[0]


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


def test_subjob_depth_limit():
    with SessionLocal() as db:
        from agentoodle.models import Agent
        agent = Agent(name="Mgr", role="manager", system_prompt=".")
        db.add(agent)
        parent = None
        for i in range(jobs.MAX_SUBJOB_DEPTH + 1):
            t = Task(prompt=f"level {i}", status="running",
                     trigger_json={"parent_task_id": str(parent.id)} if parent else {})
            db.add(t)
            db.flush()
            parent = t
        out = asyncio.run(jobs.create_subjob(db, agent=agent, parent_task_id=str(parent.id), goal="go deeper please"))
        assert not out["ok"] and "limited" in out["error"]
