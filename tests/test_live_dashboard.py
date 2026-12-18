from datetime import datetime, timezone
from sqlalchemy import select
from agentoodle.api.routes.ops import live_dashboard
from agentoodle.db import SessionLocal
from agentoodle.models import Agent, AgentInstance, ExecutionEvent, Task
from agentoodle.services.agents import seed_default_agents


def test_live_dashboard_returns_real_agent_task_and_event_state():
    with SessionLocal() as db:
        seed_default_agents(db)
        selected = list(db.scalars(select(Agent).order_by(Agent.created_at.asc())))
        assert len(selected) == 1 and selected[0].name == "Main Orchestrator"
        agent = selected[0]
        task = Task(prompt="Inspect current graph-memory approaches", execution_mode="sequential",
                    agent_ids=[str(agent.id)], status="running", started_at=datetime.now(timezone.utc))
        db.add(task); db.flush()
        db.add(AgentInstance(agent_id=agent.id, task_id=task.id, lifecycle_type=agent.lifecycle_type,
                             state="running", started_at=datetime.now(timezone.utc), context_json={}))
        db.add(ExecutionEvent(task_id=task.id, agent_id=agent.id, event_type="agent.started", level="info",
                              message="Main Orchestrator started", details={"model": "qwen2.5:3b"}))
        db.commit()
        payload = live_dashboard(task_id=None, db=db)
        assert payload["metrics"]["total_agents"] == 1
        assert payload["metrics"]["running_tasks"] == 1
        assert payload["selected_task"]["id"] == str(task.id)
        assert payload["selected_task_agents"][0]["state"] == "running"
        assert payload["events"][-1]["event_type"] == "agent.started"
        assert payload["health"]["database"] == "online"


def test_deleting_agent_cancels_queued_tasks_and_disables_schedules():
    from datetime import datetime, timezone
    from agentoodle.api.routes.agents import delete_agent
    from agentoodle.models import AgentSchedule, Task
    from agentoodle.services.agents import create_agent, seed_default_agents
    from agentoodle.schemas import AgentCreate

    with SessionLocal() as db:
        seed_default_agents(db)
        root = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
        child = create_agent(db, AgentCreate(name="Disposable Research Agent", role="researcher", parent_agent_id=root.id))
        task = Task(prompt="Do scheduled research", agent_ids=[str(child.id)], status="queued", execution_mode="dag")
        schedule = AgentSchedule(name="Daily research", cron_expression="0 9 * * *", timezone="Asia/Kolkata",
                                 prompt="Do scheduled research", agent_ids=[str(child.id)], execution_mode="dag",
                                 next_run_at=datetime.now(timezone.utc), enabled=True)
        db.add_all([task, schedule]); db.commit()
        result = delete_agent(child.id, cascade=True, db=db)
        assert result["status"] == "deleted"
        assert db.get(Agent, child.id) is None
        assert db.get(Task, task.id).status == "cancelled"
        assert db.get(AgentSchedule, schedule.id).enabled is False
