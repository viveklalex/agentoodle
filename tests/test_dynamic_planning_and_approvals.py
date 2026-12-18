import asyncio
import json
import sys
import types

# The execution sandbox used for these unit tests may not include the optional
# APScheduler dependency; provide a tiny cron-construction stub only in that case.
try:
    import apscheduler  # noqa: F401
except ModuleNotFoundError:
    apscheduler_module = types.ModuleType("apscheduler")
    triggers_module = types.ModuleType("apscheduler.triggers")
    cron_module = types.ModuleType("apscheduler.triggers.cron")

    class _CronTriggerStub:
        @classmethod
        def from_crontab(cls, expression, timezone=None):
            if len(expression.split()) != 5:
                raise ValueError("Expected a five-field cron expression")
            return cls()

    cron_module.CronTrigger = _CronTriggerStub
    sys.modules["apscheduler"] = apscheduler_module
    sys.modules["apscheduler.triggers"] = triggers_module
    sys.modules["apscheduler.triggers.cron"] = cron_module

from sqlalchemy import select

from agentoodle.agents.factory import agent_factory
from agentoodle.agents.subagent_manager import subagent_manager
from agentoodle.approvals.manager import approval_manager
from agentoodle.db import SessionLocal
from agentoodle.models import Agent, AgentDelegation, AgentPermission, ApprovalRequest, Task
from agentoodle.permission_manager import permission_manager
from agentoodle.planning.prompt_planner import prompt_planner
from agentoodle.scheduling.natural_language import natural_language_scheduler
from agentoodle.services.agents import seed_default_agents


def test_factory_materializes_parent_child_tree_under_system_orchestrator():
    with SessionLocal() as db:
        seed_default_agents(db)
        task = Task(prompt="Create an agent team", status="planning", agent_ids=[])
        db.add(task)
        db.flush()
        plan = {
            "agents": [
                {"key": "research_manager", "name": "Research Manager", "role": "coordinator",
                 "lifecycle_type": "persistent", "requested_tools": [], "parent_key": None},
                {"key": "web_researcher", "name": "Web Researcher", "role": "researcher",
                 "lifecycle_type": "ephemeral", "requested_tools": ["mcp__playwright__browser_navigate"],
                 "parent_key": "research_manager"},
            ],
            "tool_descriptions": {"mcp__playwright__browser_navigate": "Navigate to a web page"},
        }
        subagent_manager.validate_plan(plan["agents"])
        ids = agent_factory.materialize(db, task.id, plan)
        db.commit()
        system = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
        manager = db.get(Agent, ids["research_manager"])
        researcher = db.get(Agent, ids["web_researcher"])
        assert manager.parent_agent_id == system.id
        assert researcher.parent_agent_id == manager.id
        delegations = list(db.scalars(select(AgentDelegation).where(AgentDelegation.task_id == task.id)))
        assert {row.depth for row in delegations} == {1, 2}
        assert {row.status for row in delegations} == {"active"}
        # No separate permission step: the tool is granted with the job and the grant is on record.
        grants = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id)))
        assert len(grants) == 1 and grants[0].status == "approved" and grants[0].decided_by == "policy:auto-grant"
        assert researcher.allowed_tools == ["mcp__playwright__browser_navigate"]
        assert manager.allowed_tools == []


def test_each_agent_gets_only_its_own_tools():
    with SessionLocal() as db:
        seed_default_agents(db)
        task = Task(prompt="Research and save", status="planning", agent_ids=[])
        db.add(task)
        db.flush()
        plan = {
            "agents": [
                {"key": "research", "name": "Research Worker", "role": "researcher",
                 "lifecycle_type": "task", "requested_tools": ["mcp__playwright__browser_navigate"], "parent_key": None},
                {"key": "writer", "name": "Report Writer", "role": "reporter",
                 "lifecycle_type": "task", "requested_tools": ["mcp__filesystem__write_file"], "parent_key": None},
            ],
            "tool_descriptions": {},
        }
        ids = agent_factory.materialize(db, task.id, plan)
        db.commit()
        research, writer = db.get(Agent, ids["research"]), db.get(Agent, ids["writer"])
        assert permission_manager.can_execute_tool(db, research, "mcp__playwright__browser_navigate")
        assert not permission_manager.can_execute_tool(db, research, "mcp__filesystem__write_file")
        assert permission_manager.can_execute_tool(db, writer, "mcp__filesystem__write_file")
        assert not permission_manager.can_execute_tool(db, writer, "mcp__playwright__browser_navigate")
        # Granted with the job, so the agents can run right away (the engine refuses inactive agents).
        assert research.status == "active" and writer.status == "active"


def test_risky_actions_still_wait_for_a_person_at_run_time():
    from agentoodle.hitl import controller as hitl

    with SessionLocal() as db:
        assert hitl.effective_tool_policy(db, None, "mcp__terminal__run_command")[0] == "always"
        assert hitl.effective_tool_policy(db, None, "mcp__cua__click")[0] == "always"
        assert hitl.effective_tool_policy(db, None, "mcp__cua__screenshot")[0] == "never"
        files = "mcp__computer_files__files"
        assert hitl.effective_tool_policy(db, None, files, {"action": "read", "path": "~/a.txt"})[0] == "never"
        assert hitl.effective_tool_policy(db, None, files, {"action": "list"})[0] == "never"
        for action in ("write", "delete", "move", "open"):
            assert hitl.effective_tool_policy(db, None, files, {"action": action, "path": "~/a.txt"})[0] == "always"


def test_natural_schedule_supports_daily_weekday_and_rejects_unsupported_intervals():
    daily = natural_language_scheduler.parse("Run this workflow every day at 9 AM", "Asia/Kolkata")
    weekdays = natural_language_scheduler.parse("Every weekday at 08:30", "Asia/Kolkata")
    unsupported = natural_language_scheduler.parse("Every 2 days at 9 AM", "Asia/Kolkata")
    assert daily and daily.cron_expression == "0 9 * * *"
    assert weekdays and weekdays.cron_expression == "30 8 * * mon-fri"
    assert unsupported is None


def test_prompt_planner_flags_missing_browser_provider_and_uses_exact_catalog(monkeypatch):
    async def fake_chat(messages, model=None, tools=None, temperature=0.2, response_format=None, **_):
        plan = {
            "summary": "Research latest Bloomberg stories",
            "execution_mode": "dag",
            "run_now": True,
            "schedule": None,
            "agents": [{
                "key": "research", "name": "Research Agent", "role": "researcher",
                "description": "Find the latest stories", "system_prompt": "Research current stories and cite sources.",
                "lifecycle_type": "task", "parent_key": None, "depends_on": [],
                "requested_tools": ["mcp__playwright__browser_navigate"], "memory_policy": {},
            }],
            "final_output": "Return a source-backed report.",
            "unmet_requirements": [],
        }
        return {"content": json.dumps(plan), "_telemetry": {}}

    monkeypatch.setattr(prompt_planner.ollama, "chat", fake_chat)
    monkeypatch.setattr("agentoodle.planning.prompt_planner.tool_gateway.catalog", lambda: [])
    result = asyncio.run(prompt_planner.plan("Research Bloomberg and Google News"))
    assert result["unmet_requirements"]
    assert any("Playwright MCP" in item for item in result["unmet_requirements"])
    assert result["agents"][0]["requested_tools"] == []
