import asyncio
from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import Agent, Task
from agentoodle.orchestration.engine import orchestrator, combine_parallel_outputs
from agentoodle.schemas import AgentCreate
from agentoodle.services.agents import create_agent, seed_default_agents


def _workers(db):
    root = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    one = create_agent(db, AgentCreate(name="Research Test Agent", role="researcher", description="test research", parent_agent_id=root.id))
    two = create_agent(db, AgentCreate(name="Analysis Test Agent", role="analyst", description="test analysis", parent_agent_id=root.id))
    return [one, two]


def test_sequential_workflow_uses_ollama_adapter_and_writes_memory(monkeypatch):
    async def fake_chat(messages, model=None, tools=None, temperature=0.2, response_format=None, **_):
        if isinstance(response_format, dict) and "verdict" in (response_format.get("properties") or {}):
            # The independent check confirms the answer (a broken check would now label it "Not verified").
            return {"content": '{"parts": [], "verdict": "pass", "problems": [], "fix": ""}'}
        return {"content": "A checked result."}
    async def no_facts(task, answer):
        # Keep the test hermetic: never call a real local Ollama for fact extraction.
        return {"content": '{"facts": [], "relationships": []}'}
    from agentoodle.memory.manager import memory_manager
    monkeypatch.setattr(orchestrator.ollama, "chat", fake_chat)
    monkeypatch.setattr(memory_manager, "_extract_async", no_facts)
    with SessionLocal() as db:
        seed_default_agents(db)
        agents = _workers(db)
        task = Task(prompt="Analyze a sample company", agent_ids=[str(a.id) for a in agents], execution_mode="sequential", retain_memory=True, status="running")
        db.add(task); db.commit(); db.refresh(task)
        result = asyncio.run(orchestrator.execute_task(db, task))
        assert task.status == "completed"
        assert result["final_output"].startswith("A checked result.")
        from agentoodle.models import MemoryNode, ExecutionEvent
        assert len(list(db.scalars(select(MemoryNode).where(MemoryNode.memory_type == "ltm")))) == 2
        event_types = {event.event_type for event in db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id))}
        assert {"task.started", "agent.started", "agent.completed", "task.completed"}.issubset(event_types)


def test_communication_gateway_only_allows_task_members():
    from agentoodle.communication.gateway import communication_gateway
    from fastapi import HTTPException
    import pytest
    with SessionLocal() as db:
        seed_default_agents(db); agents = _workers(db)
        task = Task(prompt="scope test", agent_ids=[str(agents[0].id)], status="running")
        db.add(task); db.commit()
        with pytest.raises(HTTPException) as exc:
            communication_gateway.authorize_handoff(db, task, str(agents[0].id), str(agents[1].id), "hello")
        assert exc.value.status_code == 403


def test_parallel_outputs_are_combined_without_losing_agents():
    value = combine_parallel_outputs([
        {"agent_id": "1", "agent_name": "Research", "output": "Finding A"},
        {"agent_id": "2", "agent_name": "Analysis", "output": "Finding B"},
    ])
    assert "[Research]\nFinding A" in value
    assert "[Analysis]\nFinding B" in value


def test_parallel_workflow_uses_independent_sessions_and_keeps_each_result(monkeypatch):
    async def fake_chat(messages, model=None, tools=None, temperature=0.2, **_):
        return {"content": "Parallel finding."}
    monkeypatch.setattr(orchestrator.ollama, "chat", fake_chat)
    with SessionLocal() as db:
        seed_default_agents(db); agents = _workers(db)
        task = Task(prompt="Run parallel analysis", agent_ids=[str(agent.id) for agent in agents],
                    execution_mode="parallel", retain_memory=False, status="running")
        db.add(task); db.commit(); db.refresh(task)
        result = asyncio.run(orchestrator.execute_task(db, task))
        assert len(result["outputs"]) == 2
        for output in result["outputs"]:
            assert f"[{output['agent_name']}]" in result["final_output"]
        assert result["final_output"].count("Parallel finding.") == 2
