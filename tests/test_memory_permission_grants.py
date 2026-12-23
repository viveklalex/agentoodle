"""Granting several tools of one app in one session must give ONE permission row each — it used to crash the planner
with UniqueViolation on uq_memory_permission ("Could not plan this request")."""
from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.integrations.platform import service
from agentoodle.models import Agent, MemoryPermission


def test_several_tools_of_one_app_grant_once():
    with SessionLocal() as db:
        agent = Agent(name="Telegram Messenger", role="specialist", system_prompt="Send messages.")
        db.add(agent)
        db.flush()
        p = service.TOOL_PREFIX + "telegram_001__"
        for action in ["search_messages", "list_chats", "sync_now", "send_message", "send_file"]:   # one plan, all in one session
            service.sync_grant_from_tool_approval(db, agent, p + action, "policy:auto-grant")
        db.commit()                                                                                 # crashed here before the fix
        for action in ["search_messages", "send_message"]:                                         # a later plan grants again
            service.sync_grant_from_tool_approval(db, agent, p + action, "policy:auto-grant")
        db.commit()
        rows = db.scalars(select(MemoryPermission).where(MemoryPermission.agent_id == agent.id)).all()
        assert sorted(r.permission for r in rows) == ["read", "write"]
        assert all(r.status == "active" for r in rows)


def test_revoked_permission_is_reactivated_not_duplicated():
    with SessionLocal() as db:
        agent = Agent(name="Reader", role="specialist", system_prompt="Read.")
        db.add(agent)
        db.flush()
        db.add(MemoryPermission(namespace="telegram_001", agent_id=agent.id, permission="read", granted_by="x", status="revoked"))
        db.commit()
        service.sync_grant_from_tool_approval(db, agent, service.TOOL_PREFIX + "telegram_001__list_chats", "owner")
        db.commit()
        rows = db.scalars(select(MemoryPermission).where(MemoryPermission.agent_id == agent.id)).all()
        assert [(r.permission, r.status) for r in rows] == [("read", "active")]


def test_send_message_defaults_to_last_chat(monkeypatch):
    """Plain text must be sendable without looking up a chat id (agents otherwise reach for send_file)."""
    import asyncio
    from types import SimpleNamespace

    sent = {}

    async def fake_api(db, conn, method, params, **kw):
        sent.update(method=method, **params)
        return {"message_id": 7, "chat": {"id": 42, "title": "Owner"}}

    monkeypatch.setattr(service, "_api", fake_api)
    monkeypatch.setattr(service, "default_chat", lambda db, conn: "42")
    monkeypatch.setattr(service, "log_activity", lambda *a, **k: None)
    conn = SimpleNamespace(id=None, namespace="telegram_001", account={"username": "bot"})

    class DB:
        def add(self, _): pass
        def commit(self): pass

    out = asyncio.run(service.send(DB(), conn, "", "Agentoodle is connected."))
    assert out["ok"] and sent == {"method": "sendMessage", "chat_id": "42", "text": "Agentoodle is connected."}
    assert "chat_id" not in service.tool_schemas(SimpleNamespace(namespace="telegram_001", name="b", account={}, config={}))[
        "int__telegram_001__send_message"]["function"]["parameters"]["required"]


def test_send_intent_comes_from_the_model_judgement_not_words():
    from agentoodle.planning.prompt_planner import PlannedAgent, PromptPlan, PromptPlanner

    names = {"int__telegram_001__search_messages", "int__telegram_001__list_chats", "int__telegram_001__send_message"}

    def plan():
        return PromptPlan(summary="s", agents=[PlannedAgent(key="worker", name="Worker", role="specialist", system_prompt="Do the task.", requested_tools=[])])

    no_send_word = "give me message to our telegram bot that you are connected"         # no "send" in it
    p = plan()
    PromptPlanner()._apply_integration_policy(p, no_send_word, names, {"worker": []}, {"send_chat_message": True, "_apps": ["telegram_001"]})
    assert "int__telegram_001__send_message" in p.agents[0].requested_tools
    p = plan()                                                                            # model says: only reading
    PromptPlanner()._apply_integration_policy(p, "send me a summary of our telegram chats", names, {"worker": []},
                                              {"send_chat_message": False, "send_file_to_chat": False, "_apps": ["telegram_001"]})
    assert "int__telegram_001__send_message" not in p.agents[0].requested_tools
    p = plan()                                                                            # model unavailable: nothing is guessed
    PromptPlanner()._apply_integration_policy(p, no_send_word, names, {"worker": []}, None)
    assert "int__telegram_001__send_message" not in p.agents[0].requested_tools
