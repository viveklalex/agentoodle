"""A job whose agents were deleted or never activated keeps running with the closest active agent; a stop is respected."""
import asyncio
import uuid

import pytest
from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import Agent, AgentSchedule, ExecutionEvent, Task
from agentoodle.orchestration import agent_resolution
from agentoodle.orchestration.agent_resolution import AgentsUnavailable, resolve_task_agents
from agentoodle.orchestration.engine import orchestrator
from agentoodle.schemas import AgentCreate
from agentoodle.services.agents import create_agent, seed_default_agents


def _agents(db):
    seed_default_agents(db)
    root = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    research = create_agent(db, AgentCreate(name="Web Researcher", role="researcher",
                                            description="finds and summarises sources on the web", parent_agent_id=root.id))
    finance = create_agent(db, AgentCreate(name="Budget Analyst", role="analyst",
                                           description="personal finance, budgets and runway", parent_agent_id=root.id))
    return root, research, finance


def _by_meaning(monkeypatch, best: str):
    """Stand-in for the embedding ranking: `best` is closest in meaning, everything else is far."""
    from agentoodle.tools import semantic

    def rank(text, items):
        return sorted(((i, 0.9 if i["name"] == best else 0.1) for i in items), key=lambda p: p[1], reverse=True)
    monkeypatch.setattr(semantic, "rank", rank)


def test_deleted_agent_is_replaced_by_closest_in_meaning_and_schedule_is_repointed(monkeypatch):
    _by_meaning(monkeypatch, "Budget Analyst")
    with SessionLocal() as db:
        _, research, finance = _agents(db)
        gone = str(uuid.uuid4())  # an agent that was deleted after the job was planned
        plan = {"agents": [{"key": "r", "name": "Research", "description": "collect sources", "agent_id": str(research.id)},
                           {"key": "f", "name": "Runway maths", "description": "how long savings last", "agent_id": gone,
                            "depends_on": ["r"]}],
                "agent_id_map": {"r": str(research.id), "f": gone}}
        schedule = AgentSchedule(name="weekly", cron_expression="0 9 * * 1", timezone="UTC", prompt="p",
                                 agent_ids=[str(research.id), gone], execution_mode="dag", retain_memory=False,
                                 enabled=True, next_run_at=__import__("datetime").datetime.now(), plan_json=plan)
        db.add(schedule); db.flush()
        task = Task(prompt="How long will my savings last?", agent_ids=[str(research.id), gone], execution_mode="dag",
                    retain_memory=False, status="running", plan_json=plan, schedule_id=schedule.id)
        db.add(task); db.commit()

        ordered = resolve_task_agents(db, task)
        db.commit()
        assert [a.name for a in ordered] == ["Web Researcher", "Budget Analyst"]
        assert task.plan_json["agents"][1]["agent_id"] == str(finance.id)
        assert task.plan_json["agent_id_map"]["f"] == str(finance.id)
        db.refresh(schedule)
        assert schedule.agent_ids == [str(research.id), str(finance.id)]   # later runs start from working agents
        event = db.scalar(select(ExecutionEvent).where(ExecutionEvent.event_type == "agent.substituted"))
        assert event.details["missing_status"] == "deleted"


def test_pending_agent_is_replaced_but_permissions_are_not_transferred(monkeypatch):
    _by_meaning(monkeypatch, "Web Researcher")
    with SessionLocal() as db:
        _, research, _ = _agents(db)
        pending = Agent(name="Unapproved Scout", role="researcher", description="scouting", status="pending_approval",
                        allowed_tools=["shell_exec"])
        db.add(pending); db.commit()
        task = Task(prompt="research", agent_ids=[str(pending.id)], execution_mode="sequential", status="running")
        db.add(task); db.commit()
        [agent] = resolve_task_agents(db, task)
        assert agent.id == research.id
        assert "shell_exec" not in (agent.allowed_tools or [])
        assert pending.status == "pending_approval"   # the owner's decision on it is untouched


def test_stopped_agent_is_never_worked_around(monkeypatch):
    _by_meaning(monkeypatch, "Budget Analyst")
    with SessionLocal() as db:
        _, research, finance = _agents(db)
        research.status = "paused"
        task = Task(prompt="p", agent_ids=[str(research.id), str(finance.id)], execution_mode="sequential", status="running")
        db.add(task); db.commit()
        with pytest.raises(AgentsUnavailable) as info:
            resolve_task_agents(db, task)
        assert "stopped" in str(info.value) and info.value.retryable is False


def test_without_embeddings_the_generalist_takes_the_step():
    with SessionLocal() as db:
        root, _, _ = _agents(db)
        task = Task(prompt="anything", agent_ids=[str(uuid.uuid4())], execution_mode="sequential", status="running")
        db.add(task); db.commit()
        [agent] = resolve_task_agents(db, task)
        assert agent.id == root.id


def test_job_with_deleted_agent_completes_end_to_end(monkeypatch):
    async def fake_chat(messages, model=None, tools=None, temperature=0.2, response_format=None, **_):
        if isinstance(response_format, dict) and "verdict" in (response_format.get("properties") or {}):
            return {"content": '{"parts": [], "verdict": "pass", "problems": [], "fix": ""}'}
        return {"content": "Done by the replacement."}

    async def no_facts(task, answer):
        return {"content": '{"facts": [], "relationships": []}'}
    from agentoodle.memory.manager import memory_manager
    monkeypatch.setattr(orchestrator.ollama, "chat", fake_chat)
    monkeypatch.setattr(memory_manager, "_extract_async", no_facts)
    _by_meaning(monkeypatch, "Budget Analyst")
    with SessionLocal() as db:
        _agents(db)
        task = Task(prompt="runway", agent_ids=[str(uuid.uuid4())], execution_mode="sequential",
                    retain_memory=False, status="running")
        db.add(task); db.commit(); db.refresh(task)
        result = asyncio.run(orchestrator.execute_task(db, task))
        assert task.status == "completed"
        assert result["final_output"].startswith("Done by the replacement.")


def test_module_flags_stop_statuses():
    assert {"paused", "quarantined"} <= agent_resolution.STOPPED_STATUSES
