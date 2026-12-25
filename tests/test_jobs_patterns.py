import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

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
    assert pol["a"].refine == {"until": "tests pass", "reviewer": "", "max_rounds": 9}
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
        def _forget_talk(self, *a): pass
        def set_state(self, *a, **k): pass
        async def _run_with_deadline(self, node, trimmed, missing, model, t, whole=False):
            calls.append(node.get("replan_note"))
            return {"output": "v2 with sources"}

    monkeypatch.setattr(em, "add_execution_event", lambda *a, **k: None)
    pol = em.build_policies([{"key": "a", "name": "A", "refine": {"until": "sources"}}])["a"]
    node = {"key": "a", "name": "A"}
    out = asyncio.run(em.AgentExecutionManager._refine(Mgr(), "a", node, pol, {"output": "v1"}, {}, [], None))
    assert out["output"] == "v2 with sources" and len(calls) == 1 and "add sources" in calls[0]
    # work on the computer that was already checked is never done a second time for a reviewer
    done = {"output": "typed the line", "acted_and_checked": True}
    assert asyncio.run(em.AgentExecutionManager._refine(Mgr(), "a", node, pol, done, {}, [], None)) is done and len(calls) == 1


def test_what_an_earlier_round_found_is_not_lost_in_the_next(monkeypatch):
    from agentoodle.orchestration import handoff
    verdicts = iter([(False, "one city is wrong"), (True, "")])

    async def fake_judge(node, output, spec, client=None):
        return next(verdicts)
    monkeypatch.setattr(em, "judge", fake_judge)
    monkeypatch.setattr(em, "add_execution_event", lambda *a, **k: None)
    entry = lambda n, city: {"what": f"Job {n}, {city}", "url": f"https://jobs.example/{n}", "text": "the advertisement"}  # noqa: E731

    class Mgr:
        task = type("T", (), {"id": None})()
        semaphore = asyncio.Semaphore(1)
        def _agent_id(self, k): return None
        def _forget_talk(self, *a): pass
        def set_state(self, *a, **k): pass
        async def _run_with_deadline(self, *a, whole=False):
            return {"output": "again", handoff.KEPT: [entry(2, "Bengaluru"), entry(3, "Pune")]}

    pol = em.build_policies([{"key": "a", "name": "A", "refine": {"until": "right"}}])["a"]
    first = {"output": "first", handoff.KEPT: [entry(1, "Delhi"), entry(2, "Pune")]}
    out = asyncio.run(em.AgentExecutionManager._refine(Mgr(), "a", {"key": "a", "name": "A"}, pol, first, {}, [], None))
    assert [e["what"] for e in out[handoff.KEPT]] == ["Job 1, Delhi", "Job 2, Bengaluru", "Job 3, Pune"]      # all of them, the corrected one as corrected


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


def test_a_subjob_may_do_no_more_than_its_parent_and_stops_with_it(monkeypatch):
    from agentoodle import capacity
    from agentoodle.models import Agent
    from agentoodle.orchestration.engine import Orchestrator, WorkflowCancelled
    from agentoodle.planning.service import plan_submission_service

    async def submit(db, goal, run_now, trigger):
        t = Task(prompt=goal, status="running", trigger_json=trigger)
        db.add(t)
        db.commit()
        return t
    monkeypatch.setattr(plan_submission_service, "submit", submit)
    monkeypatch.setattr(capacity, "can_start_more", lambda: True)
    with SessionLocal() as db:
        agent = Agent(name="Reader", role="researcher", system_prompt=".")
        top = Task(prompt="look into it", status="running", trigger_json={"read_only": True})
        db.add_all([agent, top])
        db.commit()
        out = asyncio.run(jobs.create_subjob(db, agent=agent, parent_task_id=str(top.id), goal="run the tests"))
        child = db.get(Task, __import__("uuid").UUID(out["job_id"]))
        assert child.trigger_json["read_only"] is True
        Orchestrator._check_cancel_requested(child.id)
        top.status = "cancelled"
        db.commit()
        with pytest.raises(WorkflowCancelled):
            Orchestrator._check_cancel_requested(child.id)


def test_subjob_loop_is_refused_not_depth():
    with SessionLocal() as db:
        from agentoodle.models import Agent
        agent = Agent(name="Mgr", role="manager", system_prompt=".")
        db.add(agent)
        parent = None
        for i in range(10):                                   # deep nesting itself is fine
            t = Task(prompt="go deeper please" if i == 0 else f"level {i}", status="running",
                     trigger_json={"parent_task_id": str(parent.id)} if parent else {})
            db.add(t)
            db.flush()
            parent = t
        out = asyncio.run(jobs.create_subjob(db, agent=agent, parent_task_id=str(parent.id), goal="go deeper please"))
        assert not out["ok"] and "loop" in out["error"]


def test_map_runs_one_subagent_per_item_with_bounded_concurrency(monkeypatch):
    live, peak, seen = [0], [0], []

    class Mgr:
        task = type("T", (), {"id": None, "prompt": "review all"})()
        outputs = {"src": {"output": __import__("json").dumps([f"item-{i}" for i in range(2000)])}}
        def _agent_id(self, k): return None
        def _forget_talk(self, *a): pass
        async def _run_with_deadline(self, node, trimmed, missing, model, t, whole=False):
            live[0] += 1; peak[0] = max(peak[0], live[0])
            await asyncio.sleep(0.001)
            live[0] -= 1
            seen.append(node["map_item"])
            if node["map_item"] == "item-7":
                raise RuntimeError("boom")
            return {"output": f"ok {node['map_item']}"}

    async def away(self, *a, **k):
        raise RuntimeError("no model here")

    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient.chat", away)
    monkeypatch.setattr(em, "add_execution_event", lambda *a, **k: None)
    pol = em.build_policies([{"key": "m", "name": "M", "map": {"from": "src", "max_items": 5000, "concurrency": 16}}])["m"]
    out = asyncio.run(em.AgentExecutionManager._run_map(Mgr(), "m", {"key": "m", "name": "M"}, pol,
                                                         Mgr.outputs, [], None))
    assert len(seen) == 2001 and seen.count("item-7") == 2 and peak[0] <= 16          # the one that failed gets a second try at the end
    assert out["map"] == {"items": 2000, "done": 1999, "failed": 1} and out["unverified"]


def test_a_long_list_goes_on_where_it_was_cut_off(monkeypatch):
    from agentoodle.models import Task
    from agentoodle.orchestration import working_state

    with SessionLocal() as db:
        row = Task(prompt="review all", status="running")
        db.add(row)
        db.commit()
        task_id = row.id
    items, ran, stop = [f"item-{i}" for i in range(40)] + ["item-0"], [], {"after": 15}

    class Mgr:
        task = type("T", (), {"id": task_id, "prompt": "review all"})()
        outputs = {"src": {"output": json.dumps(items), "one_by_one": {"items": items}}}
        def _agent_id(self, k): return None
        def _forget_talk(self, *a): pass
        async def _run_with_deadline(self, node, trimmed, missing, model, t, whole=False):
            if len(ran) == stop["after"]:
                raise asyncio.CancelledError                                    # the platform goes down in the middle
            ran.append(node["map_item"])
            doubt = {"unverified": ["not sure"]} if node["map_item"] == "item-3" and stop["after"] != 999 else {}
            return {"output": f"did {node['map_item']}", **doubt}

    monkeypatch.setattr(em, "add_execution_event", lambda *a, **k: None)
    pol = em.build_policies([{"key": "m", "name": "M", "map": {"from": "src", "max_items": 5000, "concurrency": 1}}])["m"]
    go = lambda **k: asyncio.run(em.AgentExecutionManager._run_map(Mgr(), "m", {"key": "m", "name": "M"}, pol, Mgr.outputs, [], None, **k))  # noqa: E731
    with pytest.raises(asyncio.CancelledError):
        go()
    assert len(ran) == 15
    working_state.clear(task_id, items_too=False)                               # stopped, but it can be resumed
    stop["after"] = -1
    assert go()["map"] == {"items": 41, "done": 41, "failed": 0} and len(ran) == 41 and ran.count("item-0") == 2     # none twice, none left out
    stop["after"] = 999
    assert go(again=True)["map"]["done"] == 41 and ran[41:] == ["item-3"]       # the check was not content: only the doubtful one anew
    working_state.clear(task_id)
    assert working_state.items_done(task_id, working_state.item_keys("m", items)) == {}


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
