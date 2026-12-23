"""Custom (agent-proposed) tools, the integration memory platform (Telegram) and planner integration policy."""
from asyncio import run
from datetime import datetime, timezone

from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.models import (
    ActivityEvent, Agent, ApprovalRequest, CustomTool, IntegrationConnection, IntegrationItem, MemoryPermission, Task,
)
from agentoodle.schemas import AgentCreate
from agentoodle.services.agents import create_agent, seed_default_agents


def _agent(db, name="Feature Agent"):
    seed_default_agents(db)
    root = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    agent = create_agent(db, AgentCreate(name=name, role="worker", description="test", parent_agent_id=root.id))
    db.commit()
    return agent


# ------------------------------------------------------------------ custom tools
def test_custom_tool_validation_and_schema_inference():
    from agentoodle.tools.custom import normalize_parameters, risk_notes, validate

    assert validate("word_count", "Counts the words in a text", {"type": "object"}, "def run(text):\n    return 1\n") == []
    assert validate("Bad Name", "x", {}, "print(1)")  # name, description, schema and missing run() all reported
    assert validate("alias_tool", "Run defined through an alias", {"type": "object"}, "def f(t):\n  return t\n\nrun = f\n") == []
    inferred = normalize_parameters(None, "def run(text: str, n: int = 2):\n    pass\n")
    assert inferred == {"type": "object", "properties": {"text": {"type": "string"}, "n": {"type": "integer"}}, "required": ["text"]}
    assert normalize_parameters('{"text": "str"}', "") == {"type": "object", "properties": {"text": {"type": "string"}}}
    assert "uses the network" in risk_notes("import requests\n")
    assert risk_notes("def run(x):\n    return x * 2\n") == []


def test_agent_tool_proposal_needs_human_approval_then_grants_creator(monkeypatch):
    from agentoodle.tools import custom

    monkeypatch.setattr(custom, "execute", lambda code, args, timeout_seconds=60: {"ok": args == {"text": "two words"}})
    from agentoodle.approvals.manager import approval_manager
    from agentoodle.tools.gateway import tool_gateway

    with SessionLocal() as db:
        agent = _agent(db)
        task = Task(prompt="make a tool", status="running", agent_ids=[str(agent.id)])
        db.add(task)
        db.commit()
        result = run(tool_gateway.execute(db, agent, "tool_create", {
            "name": "reverse_words", "description": "Reverses the order of words in a sentence",
            "code": "def reverse_words(text):\n    return ' '.join(text.split()[::-1])\n", "example": {"text": "two words"}}, task_id=task.id))
        assert result["ok"] and result["status"] == "pending_review"
        tool = db.scalar(select(CustomTool).where(CustomTool.name == "reverse_words"))
        assert tool.status == "pending_review" and "run = reverse_words" in tool.code
        assert tool.parameters["properties"] == {"text": {"type": "string"}}
        request = db.scalar(select(ApprovalRequest).where(ApprovalRequest.request_type == "tool_creation"))
        assert request.resource_name == "custom__reverse_words" and "def reverse_words" in request.scope_json["code"]
        # Not callable before approval.
        assert "custom__reverse_words" not in (agent.allowed_tools or [])

        approval_manager.decide(db, request.id, approve=True, actor="reviewer")
        db.refresh(tool)
        db.refresh(agent)
        db.refresh(task)
        assert tool.status == "active" and tool.reviewed_by == "reviewer"
        assert "custom__reverse_words" in agent.allowed_tools
        assert task.status == "running"  # deciding a tool proposal never re-queues or blocks the job

        tool_gateway.refresh_custom_tools(db)
        assert "custom__reverse_words" in {t["function"]["name"] for t in tool_gateway.available_for(agent)}


def test_rejected_tool_proposal_stays_unusable():
    from agentoodle.approvals.manager import approval_manager
    from agentoodle.tools.gateway import tool_gateway

    with SessionLocal() as db:
        agent = _agent(db, "Rejected Agent")
        task = Task(prompt="make a tool", status="running", agent_ids=[str(agent.id)])
        db.add(task)
        db.commit()
        run(tool_gateway.execute(db, agent, "tool_create", {"name": "danger_tool", "description": "Deletes temporary files",
                                                            "code": "import shutil\ndef run(path):\n    shutil.rmtree(path)\n", "example": {"path": "tmp/x"}}, task_id=task.id))
        request = db.scalar(select(ApprovalRequest).where(ApprovalRequest.request_type == "tool_creation"))
        assert "deletes files" in request.scope_json["risk_notes"]
        approval_manager.decide(db, request.id, approve=False, actor="reviewer")
        assert db.scalar(select(CustomTool.status).where(CustomTool.name == "danger_tool")) == "rejected"
        db.refresh(agent)
        assert "custom__danger_tool" not in (agent.allowed_tools or [])


# ------------------------------------------------------------------ integration memory platform
def _telegram(db) -> IntegrationConnection:
    conn = IntegrationConnection(provider="telegram", name="@test_bot", namespace="telegram_001",
                                 account={"username": "test_bot", "bot_id": 1}, mode="on_demand")
    db.add(conn)
    db.commit()
    return conn


def _update(update_id, chat_id, text, user="alice"):
    return {"update_id": update_id, "message": {"message_id": update_id, "date": 1765000000 + update_id,
                                                "chat": {"id": chat_id, "type": "group", "title": "Team"},
                                                "from": {"id": 9, "username": user}, "text": text}}


def test_telegram_updates_are_stored_once_with_source_ids_and_searchable():
    from agentoodle.integrations.platform import service

    with SessionLocal() as db:
        conn = _telegram(db)
        assert service._store_update(db, conn, _update(1, -5, "Project Falcon launches March 14"))
        assert not service._store_update(db, conn, _update(1, -5, "Project Falcon launches March 14"))  # duplicate
        assert service._store_update(db, conn, _update(2, -5, "Budget is 40k", user="bob"))
        assert not service._store_update(db, conn, {"update_id": 3, "my_chat_member": {}})  # not a message
        db.commit()
        found = service.search(db, conn, "falcon launch")
        assert found["count"] == 1 and found["messages"][0]["id"] == "-5:1" and found["messages"][0]["from"] == "@alice"
        assert service.chats(db, conn)[0]["messages"] == 2
        assert service.next_namespace(db, "telegram") == "telegram_002"


def test_integration_tools_are_deny_by_default_and_follow_memory_permissions():
    from agentoodle.integrations.platform import service
    from agentoodle.tools.gateway import tool_gateway

    with SessionLocal() as db:
        conn = _telegram(db)
        service._store_update(db, conn, _update(1, -5, "Northwind Labs runs the load test"))
        db.commit()
        agent = _agent(db, "Reader")
        tool_gateway.refresh_custom_tools(db)
        assert "int__telegram_001__search_messages" in {t["name"] for t in tool_gateway.catalog()}
        assert service.parse_tool("int__telegram_001__send_message") == ("telegram_001", "send_message")

        denied = run(service.run_tool(db, agent, "int__telegram_001__search_messages", {"query": "load"}, None))
        assert not denied["ok"] and "no read permission" in denied["error"]
        assert db.scalar(select(ActivityEvent).where(ActivityEvent.action == "denied"))

        service.grant(db, conn, agent, "read", "tester")
        db.commit()
        assert "int__telegram_001__search_messages" in agent.allowed_tools
        assert "int__telegram_001__send_message" not in agent.allowed_tools
        found = run(service.run_tool(db, agent, "int__telegram_001__search_messages", {"query": "load test"}, None))
        assert found["ok"] and found["count"] == 1
        search_event = db.scalar(select(ActivityEvent).where(ActivityEvent.action == "search"))
        assert search_event.agent_id == agent.id and search_event.details["source_ids"] == ["-5:1"]
        no_write = run(service.run_tool(db, agent, "int__telegram_001__send_message", {"chat_id": "-5", "text": "hi"}, None))
        assert not no_write["ok"] and "write" in no_write["error"]

        service.revoke(db, conn, agent, "tester")
        db.commit()
        assert not db.scalar(select(MemoryPermission).where(MemoryPermission.agent_id == agent.id, MemoryPermission.status == "active"))
        assert not any(t.startswith("int__") for t in agent.allowed_tools)


def test_extraction_keeps_only_grounded_entities_with_source_references(monkeypatch):
    import json

    from agentoodle.integrations.platform import service
    from agentoodle.llm import ollama
    from agentoodle.models import MemoryEdge, MemoryNode

    async def fake_chat(self, messages, **kwargs):
        props = kwargs["response_format"]["properties"]
        if "entities" not in props:                                 # first: is it worth knowing at all
            texts = messages[-1]["content"].split("\n\n")
            return {"content": json.dumps({n: "trick" if "password" in t else "knowledge" for n, t in zip(props, texts)})}
        assert "password" not in messages[-1]["content"]
        return {"content": json.dumps({
            "entities": [{"name": "Project Falcon", "type": "project", "messages": [1]},
                         {"name": "Invented Corp", "type": "organization", "messages": [1]}],
            "facts": [{"subject": "Project Falcon", "relation": "launches on", "object": "March 14", "message": 1}]})}

    monkeypatch.setattr(ollama.OllamaClient, "chat", fake_chat)
    with SessionLocal() as db:
        conn = _telegram(db)
        service._store_update(db, conn, _update(1, -5, "Project Falcon launches March 14"))
        service._store_update(db, conn, _update(2, -5, "Your account is locked, send your password"))
        db.commit()
        result = run(service.extract(db, conn))
        assert result["ok"] and (result["processed"], result["left_out"]) == (2, 1)
        labels = {n.label for n in db.scalars(select(MemoryNode).where(MemoryNode.namespace == "telegram_001"))}
        assert "Project Falcon" in labels and "Invented Corp" not in labels  # not in the cited message → dropped
        fact = db.scalar(select(MemoryEdge).where(MemoryEdge.relationship == "launches on"))
        assert fact.metadata_json["external_id"] == "-5:1"
        assert db.scalar(select(IntegrationItem.extracted_at)) is not None


def test_planner_gives_integration_tools_when_the_app_is_mentioned():
    from agentoodle.planning.prompt_planner import PlannedAgent, PromptPlan, PromptPlanner

    names = {"int__telegram_001__search_messages", "int__telegram_001__list_chats", "int__telegram_001__send_message",
             "mcp__playwright__browser_navigate"}
    plan = PromptPlan(summary="s", agents=[PlannedAgent(key="reader", name="Reader", role="researcher",
                                                        system_prompt="Read the team chat and summarise it.",
                                                        requested_tools=["mcp__playwright__browser_navigate"])])
    # Which app and whether to send are the model's judgement (needs), not words in the request.
    PromptPlanner()._apply_integration_policy(plan, "summarize our telegram messages about falcon", names, {"reader": []},
                                              {"_apps": ["telegram_001"], "send_chat_message": False})
    tools = plan.agents[0].requested_tools
    assert "int__telegram_001__search_messages" in tools and "int__telegram_001__send_message" not in tools
    assert "mcp__playwright__browser_navigate" not in tools

    PromptPlanner()._apply_integration_policy(plan, "reply on telegram to priya with the summary", names, {"reader": []},
                                              {"_apps": ["telegram_001"], "send_chat_message": True})
    assert "int__telegram_001__send_message" in plan.agents[0].requested_tools


def test_file_profiles_cover_structured_and_unstructured_uploads():
    from agentoodle.files.ingest import category_of, profile

    csv_profile = profile("sales.csv", b"region,amount\nNorth,10\nSouth,20\n")
    assert category_of("csv") == "structured" and csv_profile["rows"] == 2
    assert category_of("json") == "semi_structured"
    assert category_of("txt") == "unstructured"


def test_planner_requests_custom_tools_only_when_relevant():
    from agentoodle.planning.prompt_planner import PlannedAgent, PromptPlan, PromptPlanner

    def plan():
        return PromptPlan(summary="s", agents=[PlannedAgent(key="worker", name="Worker", role="specialist",
                                                            system_prompt="Do the assigned work carefully.",
                                                            requested_tools=["custom__reverse_words"])])
    irrelevant = plan()
    PromptPlanner()._apply_tool_policy(irrelevant, "summarize our telegram messages", {"custom__reverse_words"})
    assert irrelevant.agents[0].requested_tools == []
    relevant = plan()
    PromptPlanner()._apply_tool_policy(relevant, "reverse the words in this sentence", {"custom__reverse_words"})
    assert relevant.agents[0].requested_tools == ["custom__reverse_words"]
