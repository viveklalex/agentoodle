"""A restart of the platform costs a job neither its place nor one of its tries, and agents that were done stay done."""
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import ExecutionCheckpoint, ExecutionEvent, Task
from agentoodle.orchestration.engine import orchestrator
from agentoodle.orchestration.execution_manager import AgentExecutionManager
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

    async def once(node, deps, missing, model):
        ran.append(node["key"])
        if node["key"] == "b" and ran.count("b") == 1:
            await asyncio.sleep(30)
        return {"output": node["key"]}

    async def execute(db, task):
        nodes = [{"key": "a", "name": "A", "depends_on": []}, {"key": "b", "name": "B", "depends_on": ["a"]}]
        await AgentExecutionManager(db, task, nodes, once, lambda: None, max_parallel=2).run()
        task.status = "completed"
        db.commit()

    monkeypatch.setattr(orchestrator, "execute_task", execute)
    task_id = _task()

    async def cut_off():
        worker = TaskWorker()
        assert worker.claim_one() == task_id
        job = asyncio.create_task(worker.run_claimed(task_id))
        worker.running.add(job)
        while "b" not in ran:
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
    assert _get(task_id).status == "completed" and ran == ["a", "b", "b"]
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


def _cut_off_during(monkeypatch, tool, arguments, asking=False):
    """An agent looks something up, then calls `tool` and is cut off in it; then the job goes on. -> (calls made, what the model saw last, answer)"""
    import json

    from agentoodle.models import Agent, ApprovalRequest
    from agentoodle.orchestration import reviewer
    from agentoodle.services.agents import seed_default_agents
    from agentoodle.tools.gateway import tool_gateway

    made, seen = [], []

    async def chat(messages, model=None, tools=None, **_):
        seen.append(json.dumps(messages))
        done = sum(m["role"] == "tool" for m in messages)
        call = [("time_now", {}), (tool, arguments)]
        return {"content": "all done"} if done == 2 else {"content": "", "tool_calls": [{"function": {"name": call[done][0], "arguments": call[done][1]}}]}

    async def execute(db, agent, name, args, task_id=None):
        made.append(name)
        if made.count(tool) == 1 and name == tool:
            await asyncio.sleep(30)
        return {"ok": True, "found": f"result {len(made)}"}

    async def fine(*_a, **_k):
        return {"verdict": "pass", "problems": [], "fix": "", "parts": []}

    monkeypatch.setattr(orchestrator.ollama, "chat", chat)
    monkeypatch.setattr(tool_gateway, "execute", execute)
    monkeypatch.setattr(reviewer, "review", fine)
    monkeypatch.setattr("agentoodle.hitl.controller.effective_tool_policy", lambda *a: ("never", ""))
    monkeypatch.setattr("agentoodle.taint.needs_owner", lambda *a: "")
    with SessionLocal() as db:
        seed_default_agents(db)
        db.commit()
        agent_id = db.scalar(select(Agent.id).where(Agent.is_system.is_(True)))
    task_id = _task(status="running")

    async def go():
        with SessionLocal() as db:
            return await orchestrator._run_agent(db, db.get(Task, task_id), db.get(Agent, agent_id), "do it", None, step="a")

    async def cut():
        going = asyncio.create_task(go())
        while tool not in made and not going.done():
            await asyncio.sleep(0.02)
        going.cancel()
        await asyncio.wait([going])

    asyncio.run(cut())
    if asking:
        with SessionLocal() as db:
            key = (db.get(Agent, agent_id).metadata_json or {}).get("agent_key")
            db.add(ApprovalRequest(task_id=task_id, agent_id=agent_id, request_type="hitl_tool", resource_name="x", node_key=key))
            db.commit()
    result = asyncio.run(go())
    from agentoodle.orchestration import working_state

    with SessionLocal() as db:
        assert not db.scalar(select(working_state.AgentWorkingState.step))              # nothing is left when the step is done
    return made, seen[-1], result["output"]


def test_an_agent_goes_on_with_the_call_it_was_at(monkeypatch):
    made, saw, answer = _cut_off_during(monkeypatch, "history_search", {"query": "y"})
    assert made == ["time_now", "history_search", "history_search"] and "result 1" in saw and "result 3" in saw and "restarted" in saw and answer == "all done"


def test_what_changes_something_is_not_done_twice(monkeypatch):
    made, saw, _ = _cut_off_during(monkeypatch, "mcp__mail__send_email", {"to": "a@x"})
    assert made == ["time_now", "mcp__mail__send_email"] and "not known whether it took effect" in saw


def test_a_call_that_still_waited_for_the_person_is_simply_made(monkeypatch):
    made, saw, _ = _cut_off_during(monkeypatch, "mcp__mail__send_email", {"to": "a@x"}, asking=True)
    assert made.count("mcp__mail__send_email") == 2 and "outcome_unknown" not in saw


def test_a_step_that_is_done_again_goes_on_in_the_same_talk(monkeypatch):
    """A search that was finished was sent back, began from nothing and searched four times more (2026-12-24)."""
    import json

    from agentoodle.models import Agent
    from agentoodle.orchestration import reviewer, working_state
    from agentoodle.services.agents import seed_default_agents
    from agentoodle.tools.gateway import tool_gateway

    made, seen = [], []

    async def chat(messages, model=None, tools=None, **_):
        seen.append(json.dumps(messages))
        found = any(m["role"] == "tool" for m in messages)
        return {"content": "the list"} if found else {"content": "", "tool_calls": [{"function": {"name": "history_search", "arguments": {"query": "x"}}}]}

    async def execute(db, agent, name, args, task_id=None):
        made.append(name)
        return {"ok": True, "found": "58 things"}

    async def fine(*_a, **_k):
        return {"verdict": "pass", "problems": [], "fix": "", "parts": []}

    monkeypatch.setattr(orchestrator.ollama, "chat", chat)
    monkeypatch.setattr(tool_gateway, "execute", execute)
    monkeypatch.setattr(reviewer, "review", fine)
    monkeypatch.setattr("agentoodle.hitl.controller.effective_tool_policy", lambda *a: ("never", ""))
    monkeypatch.setattr("agentoodle.taint.needs_owner", lambda *a: "")
    with SessionLocal() as db:
        seed_default_agents(db)
        db.commit()
        agent_id = db.scalar(select(Agent.id).where(Agent.is_system.is_(True)))
    task_id = _task(status="running")

    async def go(**k):
        with SessionLocal() as db:
            return await orchestrator._run_agent(db, db.get(Task, task_id), db.get(Agent, agent_id), "collect", None, strict_output=True, step="a|", **k)

    asyncio.run(go())
    asyncio.run(go(note="Two of them have no link."))
    assert made == ["history_search"] and "58 things" in seen[-1] and "Two of them have no link." in seen[-1] and "restarted" not in seen[-1]
    working_state.clear(task_id, working_state.step_key(agent_id, "a|"))
    asyncio.run(go())
    assert made == ["history_search"] * 2                       # the manager was done with it: a later run begins anew


def test_a_computer_that_slept_does_not_begin_its_running_job_twice():
    task_id = _task(status="running", locked_by="me", locked_at=datetime.now(timezone.utc) - timedelta(hours=9))
    worker = TaskWorker()
    worker.holding.add(task_id)                             # it is still at it
    assert worker.claim_one() != task_id and _get(task_id).status == "running"
    worker.holding.discard(task_id)
    assert task_id in {worker.claim_one(), worker.claim_one()}
