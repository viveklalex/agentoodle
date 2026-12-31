"""Granting several tools of one app in one session must give ONE permission row each — it used to crash the planner
with UniqueViolation on uq_memory_permission ("Could not plan this request")."""
from sqlalchemy import select

from agentoodle.db import SessionLocal
from agentoodle.integrations.platform import service
from agentoodle.evomind.storage import EvoNamespacePermission
from agentoodle.models import Agent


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
        rows = db.scalars(select(EvoNamespacePermission).where(EvoNamespacePermission.agent_id == str(agent.id))).all()
        assert sorted(r.permission for r in rows) == ["read", "write"]
        assert all(r.status == "active" for r in rows)


def test_revoked_permission_is_reactivated_not_duplicated():
    with SessionLocal() as db:
        agent = Agent(name="Reader", role="specialist", system_prompt="Read.")
        db.add(agent)
        db.flush()
        db.add(EvoNamespacePermission(namespace="telegram_001", agent_id=str(agent.id), permission="read", granted_by="x", status="revoked"))
        db.commit()
        service.sync_grant_from_tool_approval(db, agent, service.TOOL_PREFIX + "telegram_001__list_chats", "owner")
        db.commit()
        rows = db.scalars(select(EvoNamespacePermission).where(EvoNamespacePermission.agent_id == str(agent.id))).all()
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


def test_the_platforms_agent_may_use_the_chat_unless_the_person_took_it_away():
    with SessionLocal() as db:
        name = service.TOOL_PREFIX + "telegram_001__send_file"
        main = Agent(name="Main for this test", role="orchestrator", system_prompt="x", is_system=True)
        other = Agent(name="Somebody's own agent", role="specialist", system_prompt="x")
        denied = Agent(name="Main without the chat", role="orchestrator", system_prompt="x", is_system=True)
        reader = Agent(name="Main that may only read", role="orchestrator", system_prompt="x", is_system=True)
        db.add_all([main, other, denied, reader])
        db.flush()
        db.add(EvoNamespacePermission(namespace="telegram_001", agent_id=str(denied.id), permission="write", granted_by="policy:auto-grant", status="revoked"))
        db.add(EvoNamespacePermission(namespace="telegram_001", agent_id=str(reader.id), permission="read", granted_by="owner", status="active"))
        db.commit()
        for agent in (main, other, denied, reader):
            service._given_with_the_work(db, agent, name)
        assert [service.has_memory_permission(db, a, "telegram_001", "write") for a in (main, other, denied, reader)] == [True, False, False, False]


def test_a_file_is_sent_by_the_name_the_person_knows(monkeypatch, tmp_path):
    import asyncio
    from types import SimpleNamespace

    import agentoodle.tools.gateway  # noqa: F401 - it is made with the real settings, before they are changed here
    from agentoodle import config

    (tmp_path / "outputs").mkdir()
    (tmp_path / "outputs" / "plan.pdf").write_bytes(b"x")
    monkeypatch.setenv("AGENTOODLE_OUTPUT_DIR", "C:/Users/me/Documents/Agentoodle")
    monkeypatch.setattr(config, "get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr("agentoodle.tools.gateway.get_settings", lambda: SimpleNamespace(workspace_dir=tmp_path))
    monkeypatch.setattr(service, "default_chat", lambda db, conn: "")                 # found: the next thing asked is the chat
    send = lambda p: asyncio.run(service.send_file(None, None, p))["error"]
    assert send("C:/Users/me/Documents/Agentoodle/plan.pdf").startswith("No chat id")
    assert "outside the Agentoodle folder" in send("C:/Users/me/secret.txt")
