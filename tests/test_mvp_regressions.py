"""Regression tests for MVP-breaking defects found during the focused repair."""
import asyncio
import json

from sqlalchemy import select

from agentoodle.apps.service import app_creation_service
from agentoodle.apps.storage import StorageDecision, app_storage_manager, storage_planner
from agentoodle.apps.workspace import workspace_manager
from agentoodle.apps.generator import app_generator
from agentoodle.db import SessionLocal
from agentoodle.models import Task
from agentoodle.planning.prompt_planner import PromptPlanner, prompt_planner
from agentoodle.planning.service import plan_submission_service
from agentoodle.services.agents import seed_default_agents


def _fake_planner_chat(plan: dict):
    async def fake_chat(messages, model=None, tools=None, temperature=0.2, response_format=None, **_):
        return {"content": json.dumps(plan), "_telemetry": {}}
    return fake_chat


def test_submitted_plan_persists_agent_ids_for_execution(monkeypatch):
    """Every workflow failed with 'Planned agent X is not assigned' because the
    agent_id mapping was written by in-place JSON mutation and never saved."""
    plan = {
        "summary": "Write a note",
        "agents": [{"key": "writer", "name": "Note Writer", "role": "reporter",
                    "system_prompt": "Write a concise note for the user.", "requested_tools": []}],
    }
    monkeypatch.setattr(prompt_planner.ollama, "chat", _fake_planner_chat(plan))
    with SessionLocal() as db:
        seed_default_agents(db)
        task = asyncio.run(plan_submission_service.submit(db, "Write a short note", run_now=True))
        task_id = task.id
    with SessionLocal() as fresh:
        stored = fresh.get(Task, task_id)
        node = stored.plan_json["agents"][0]
        assert node["agent_id"] == stored.agent_ids[0]
        assert stored.plan_json["agent_id_map"] == {"writer": stored.agent_ids[0]}


def test_planner_normalizes_template_echo_roles(monkeypatch):
    plan = {
        "summary": "x",
        "agents": [{"key": "a1", "name": "Agent One",
                    "role": "researcher|analyst|validator|reporter|coordinator|specialist",
                    "lifecycle_type": "persistent|session|task", "system_prompt": "Do the assigned work."},
                   {"key": "a2", "name": "Agent Two", "role": "Senior Researcher",
                    "system_prompt": "Do the assigned work."}],
    }
    monkeypatch.setattr(prompt_planner.ollama, "chat", _fake_planner_chat(plan))
    result = asyncio.run(prompt_planner.plan("Summarize something"))
    by_key = {agent["key"]: agent for agent in result["agents"]}
    assert by_key["a1"]["role"] == "specialist"
    assert by_key["a1"]["lifecycle_type"] == "task"
    assert by_key["a2"]["role"] == "researcher"
    assert PromptPlanner._normalize_choice("reporter", PromptPlanner.ROLES, "specialist") == "reporter"


def test_board_falls_back_to_json_storage_when_mysql_is_unavailable(monkeypatch):
    async def mysql_decision(prompt, *, has_external_sources=False):
        return StorageDecision(backend="managed_mysql", reason="tracker", persistent=True,
                               isolation="dedicated_database_and_user")

    async def blueprint(prompt):
        return {"columns": [{"name": "amount", "type": "number"}, {"name": "category", "type": "text"}]}

    async def generate(prompt, sources, **kwargs):
        return {"title": "Expenses", "description": "Expense tracker", "refresh_seconds": 15, "widgets": []}

    def no_mysql(db, app, bp):
        from agentoodle.apps.storage import AppStorageError
        raise AppStorageError("Could not provision the dedicated MySQL database: connection refused")

    monkeypatch.setattr(storage_planner, "decide", mysql_decision)
    monkeypatch.setattr(workspace_manager, "blueprint_from_prompt", blueprint)
    monkeypatch.setattr(app_generator, "generate", generate)
    monkeypatch.setattr(app_storage_manager, "create_mysql_source", no_mysql)
    with SessionLocal() as db:
        seed_default_agents(db)
        app = asyncio.run(app_creation_service.create(db, prompt="Build an expense tracker"))
        db.commit()
        assert app.status == "active"
        assert app.app_spec["storage"]["backend"] == "local_json"
        assert "MySQL was unavailable" in app.app_spec["storage"]["reason"]


def test_activity_redaction_keeps_numeric_token_counts():
    """Redacting every key containing 'token' broke the live dashboard (int('[REDACTED]'))."""
    from agentoodle.activity.manager import ActivityManager
    redacted = ActivityManager.redact({"prompt_tokens": 12, "total_tokens": 40, "api_token": "abc", "nested": {"password": "x"}})
    assert redacted["prompt_tokens"] == 12 and redacted["total_tokens"] == 40
    assert redacted["api_token"] == "[REDACTED]" and redacted["nested"]["password"] == "[REDACTED]"


def test_live_dashboard_tolerates_previously_redacted_usage():
    from fastapi.testclient import TestClient
    from agentoodle.main import app
    from agentoodle.services.execution_events import add_execution_event
    with SessionLocal() as db:
        seed_default_agents(db)
        add_execution_event(db, "llm.response", "model answered", details={"total_tokens": "[REDACTED]", "latency_ms": 120})
        db.commit()
    with TestClient(app) as client:
        response = client.get("/api/v1/ops/live")
    assert response.status_code == 200


def test_generator_drops_invalid_widgets_and_falls_back(monkeypatch):
    """One widget without SQL used to reject the whole board."""
    from agentoodle.apps.generator import app_generator
    from agentoodle.models import DataSource

    source = DataSource(name="Jobs data", kind="json_file", status="active",
                        config_json={"app_schema": [{"name": "status", "type": "text"}]},
                        schema_json={"columns": [{"name": "status", "type": "text"}]})
    import uuid
    source.id = uuid.uuid4()

    async def partly_bad(messages, **kwargs):
        return {"content": json.dumps({"title": "Jobs", "widgets": [
            {"type": "metric", "title": "Count", "source_id": str(source.id), "query": {"operation": "count"}},
            {"type": "bar", "title": "Bad", "source_id": str(source.id), "query": {"operation": "group_by", "group_by": "nope"}},
        ]})}
    monkeypatch.setattr(app_generator.ollama, "chat", partly_bad)
    spec = asyncio.run(app_generator.generate("jobs", [source]))
    assert [w["title"] for w in spec["widgets"]] == ["Count"]

    async def all_bad(messages, **kwargs):
        return {"content": json.dumps({"title": "Jobs", "widgets": [{"type": "chart3d", "title": "x"}]})}
    monkeypatch.setattr(app_generator.ollama, "chat", all_bad)
    spec = asyncio.run(app_generator.generate("jobs", [source]))
    assert spec["widgets"] and spec["widgets"][0]["id"] == "record-count"


def test_text_tool_calls_are_recovered():
    from agentoodle.llm.ollama import OllamaClient
    names = {"workspace_write"}
    qwen = '<tool_call>{"name": "workspace_write", "arguments": {"path": "a.md", "content": "# Hi"}}</tool_call>'
    fenced = '```json\n{"name": "workspace_write", "arguments": {"path": "a.md", "content": "x"}}\n```'
    assert OllamaClient.parse_text_tool_calls(qwen, names)[0]["function"]["arguments"]["path"] == "a.md"
    assert OllamaClient.parse_text_tool_calls(fenced, names)[0]["function"]["name"] == "workspace_write"
    assert OllamaClient.parse_text_tool_calls('{"name": "rm_rf", "arguments": {}}', names) == []


def test_planner_builds_one_job_leader_with_assistants(monkeypatch):
    plan = {"summary": "Collect news", "agents": [
        {"key": "site_a", "name": "Site A Reader", "role": "researcher", "system_prompt": "Read site A headlines."},
        {"key": "site_b", "name": "Site B Reader", "role": "researcher", "system_prompt": "Read site B headlines."},
        {"key": "b1", "name": "B Helper", "role": "researcher", "parent_key": "site_b", "system_prompt": "Help Site B Reader."},
        {"key": "b2", "name": "B Sub Helper", "role": "researcher", "parent_key": "b1", "system_prompt": "Help the B Helper agent."},
    ]}
    monkeypatch.setattr(prompt_planner.ollama, "chat", _fake_planner_chat(plan))
    result = asyncio.run(prompt_planner.plan("Collect news from two sites"))
    roots = [a for a in result["agents"] if not a["parent_key"]]
    assert len(roots) == 1 and roots[0]["role"] == "coordinator"
    assert result["job"]["leader_key"] == roots[0]["key"]
    by_key = {a["key"]: a for a in result["agents"]}
    assert by_key["site_a"]["parent_key"] == roots[0]["key"]
    # b2 would be depth 4 under the new leader; it is re-attached within the depth limit.
    from agentoodle.agents.subagent_manager import subagent_manager
    subagent_manager.validate_plan(result["agents"])


def test_reminder_schedule_creates_notify_reminder_not_agent_job(monkeypatch):
    """Bug #1: 'drink water every 5 minutes' became a recurring agent job. A schedule of kind=reminder must create a
    notify-only reminder (fired by the scheduler without agents or a model) and no agents."""
    from agentoodle.models import AgentSchedule
    plan = {
        "summary": "Drink water reminder", "run_now": False, "final_output": "", "unmet_requirements": [],
        "schedule": {"kind": "reminder", "message": "Drink water", "cron_expression": "*/5 * * * *",
                     "timezone": "Asia/Kolkata", "description": "Every 5 minutes"},
        "agents": [{"key": "reminder", "name": "Reminder", "role": "reporter", "system_prompt": "Remind the person to drink water.", "requested_tools": []}],
    }
    monkeypatch.setattr(prompt_planner.ollama, "chat", _fake_planner_chat(plan))
    with SessionLocal() as db:
        seed_default_agents(db)
        task = asyncio.run(plan_submission_service.submit(db, "remind me to drink water every 5 minutes"))
        assert task.status == "completed"
        assert task.result["reminder"]["ok"]
        assert task.agent_ids == []
        schedules = list(db.scalars(select(AgentSchedule)))
        assert all(s.execution_mode == "notify" for s in schedules) and schedules


def test_memory_relevance_needs_several_shared_words_and_purge_removes_expired():
    """One common word must not make a memory 'relevant'; expired memories are deleted."""
    from datetime import datetime, timedelta, timezone
    from agentoodle.memory.manager import memory_manager, purge_expired
    from agentoodle.models import MemoryNode
    with SessionLocal() as db:
        memory_manager.remember_shared(db, "Chat: data engineer jobs Chennai", {"user": "find data engineer jobs in Chennai"})
        memory_manager.remember_shared(db, "Chat: data cleaning tips", {"user": "how to clean data"})
        db.add(MemoryNode(agent_id=None, scope="shared", memory_type="wm", node_type="note", label="old", content={},
                          provenance={}, confidence=1.0, expires_at=datetime.now(timezone.utc) - timedelta(hours=1)))
        db.commit()
        hits = memory_manager.relevant(db, None, "list data engineer openings in Chennai this week", only_matches=True)
        labels = [n.label for n in hits]
        assert "Chat: data engineer jobs Chennai" in labels and "Chat: data cleaning tips" not in labels
        assert purge_expired(db) == 1


def test_what_a_person_asked_for_is_taken_before_the_platforms_own_work():
    from datetime import datetime, timedelta, timezone

    from agentoodle.models import Task
    from agentoodle.worker import TaskWorker

    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.query(Task).filter(Task.status == "queued").update({"status": "cancelled"})
        own = Task(prompt="own", status="queued", trigger_json={"type": "overseer"}, available_at=now, created_at=now - timedelta(minutes=20))
        asked = Task(prompt="asked", status="queued", trigger_json={"type": "chat"}, available_at=now, created_at=now - timedelta(minutes=5))
        waited = Task(prompt="waited", status="queued", trigger_json={"type": "overseer"}, available_at=now, created_at=now - timedelta(hours=2))
        db.add_all([own, asked, waited])
        db.commit()
        order = [waited.id, asked.id, own.id]
    with SessionLocal() as db:
        db.query(Task).filter(Task.status == "running").update({"status": "cancelled"})
        db.commit()
    assert [TaskWorker().claim_one() for _ in range(3)] == order


def test_the_platforms_own_work_never_takes_the_last_place():
    from datetime import datetime, timedelta, timezone

    from agentoodle.models import Task
    from agentoodle.worker import CONCURRENCY, TaskWorker

    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.query(Task).filter(Task.status.in_(["queued", "running"])).update({"status": "cancelled"})
        kinds = [{"type": "overseer"}, {"type": "schedule", "investigation_id": "x"}] * CONCURRENCY
        db.add_all([Task(prompt=f"own {i}", status="queued", trigger_json=k, available_at=now, created_at=now - timedelta(hours=3)) for i, k in enumerate(kinds)])
        db.commit()
    taken = [TaskWorker().claim_one() for _ in range(CONCURRENCY)]
    assert sum(t is not None for t in taken) == CONCURRENCY - 1                     # the last one stays free ...
    with SessionLocal() as db:
        mine = Task(prompt="mine", status="queued", trigger_json=None, available_at=now)
        db.add(mine)
        db.commit()
        mine_id = mine.id
    assert TaskWorker().claim_one() == mine_id                                     # ... and is there at once
