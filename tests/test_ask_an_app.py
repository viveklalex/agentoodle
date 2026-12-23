"""A question about something in a connected app is answered from the app itself, whichever it is, and never by "there is none" when nobody looked."""
import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agentoodle.db import SessionLocal
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.integrations.platform import ask
from agentoodle.integrations.platform.apps import overview
from agentoodle.llm.facts import clock_line
from agentoodle.models import IntegrationConnection
from agentoodle.services.agents import seed_default_agents
from agentoodle.tools.gateway import tool_gateway


class Model:
    """First the judge's facts, then the turns of the one that looks."""
    def __init__(self, facts, *turns):
        self.facts, self.turns, self.seen, self.tools = facts, list(turns), [], []

    async def chat(self, messages, **k):
        if k.get("response_format"):
            return {"content": json.dumps(self.facts)}
        self.seen.append(json.dumps(messages, ensure_ascii=False))
        self.tools.append([t["function"]["name"] for t in k.get("tools") or []])
        return self.turns.pop(0)


def call(name, **args):
    return {"content": "", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


@pytest.fixture
def app(monkeypatch):
    space = f"anyapp_{uuid4().hex[:6]}"
    with SessionLocal() as db:
        seed_default_agents(db)
        for old in db.query(IntegrationConnection).all():
            old.status = "disconnected"
        db.add(IntegrationConnection(provider="anyapp", name="Any App", namespace=space, account={"email": "me@home.test"}, status="connected", created_by="t", config={"url": "https://app.test"}))
        db.commit()
    tools = {f"mcp__{space}__{n}": {"server": space, "remote_name": n, "hints": {"account": True, "reads": reads},
                                    "schema": {"type": "function", "function": {"name": f"mcp__{space}__{n}", "description": n, "parameters": {"type": "object", "properties": {"query": {"type": "string"}}}}}}
             for n, reads in (("find", True), ("open", True), ("send", False))}
    monkeypatch.setattr(mcp_bridge, "external_tools", {**mcp_bridge.external_tools, **tools})
    made = []

    async def execute(db, agent, name, args, task_id=None):
        made.append((name.split("__")[-1], args))
        return app_says(name, args)

    app_says = lambda name, args: box.reply  # noqa: E731
    box = SimpleNamespace(space=space, made=made, reply={"ok": True, "content": ["Rita, 22 Dec: the report"]}, title="Any App (me@home.test)", tool=lambda n: f"mcp__{space}__{n}")
    monkeypatch.setattr(tool_gateway, "execute", execute)
    return box


def run(model, question="did Rita write?", history=()):
    with SessionLocal() as db:
        return asyncio.run(ask.answer(db, question, list(history), clock="now", client=model))


def yes(app, **k):
    return {"apps": [app.title], "wants_to_know": True, "wants_done": False, **k}


def test_the_app_is_searched_and_the_answer_says_where_it_looked(app):
    model = Model(yes(app), call(app.tool("find"), query="Rita"), {"content": "Yes, on 22 December."})
    out = run(model)
    assert app.made == [("find", {"query": "Rita"})] and "Yes, on 22 December." in out["message"] and "Looked in Any App (me@home.test)" in out["message"] and "Rita" in out["message"]
    assert "the report" in model.seen[-1]


def test_only_what_reads_is_within_reach(app):
    model = Model(yes(app), call(app.tool("send"), query="x"), call(app.tool("find"), query="x"), {"content": "Done."})
    run(model)
    assert app.tool("send") not in model.tools[0] and app.made == [("find", {"query": "x"})]


def test_an_answer_without_a_look_is_not_taken(app):
    model = Model(yes(app), {"content": "No, there is none."}, call(app.tool("find"), query="Rita"), {"content": "Yes."})
    assert "Yes." in run(model)["message"] and len(app.made) == 1


def test_an_app_that_fails_is_never_reported_as_empty(app):
    app.reply = {"ok": False, "error": "The service is currently unavailable."}
    out = run(Model(yes(app), call(app.tool("find"), query="Rita"), {"content": "There are no mails from Rita."}))
    assert "could not look" in out["message"] and "no mails" not in out["message"]


def test_what_is_to_be_done_or_about_something_else_takes_its_usual_way(app):
    assert run(Model(yes(app, wants_done=True))) is None and run(Model(yes(app, apps=[]))) is None and not app.made


def test_a_paused_app_is_said_to_be_paused(app):
    with SessionLocal() as db:
        db.query(IntegrationConnection).filter(IntegrationConnection.namespace == app.space).one().status = "paused"
        db.commit()
    assert "paused" in run(Model(yes(app)))["message"] and not app.made


def test_pictures_from_a_mail_are_not_loaded(app):
    out = run(Model(yes(app), call(app.tool("find"), query="x"), {"content": "See ![logo](https://spy.test/p.gif?me=1) here"}))
    assert "spy.test" not in out["message"] and "logo" in out["message"]


def test_the_copy_does_not_claim_to_be_everything(app):
    with SessionLocal() as db:
        text = overview(db, newest=0)
    assert "the app itself has more" in text and "me@home.test" in text


def test_the_clock_is_the_owners():
    from agentoodle import whereabouts

    assert whereabouts.zone() in clock_line(None)


def test_what_the_platform_copied_itself_is_read_as_the_owner(app, monkeypatch):
    from agentoodle.integrations.platform import service

    space = f"chat_{uuid4().hex[:6]}"
    with SessionLocal() as db:
        conn = IntegrationConnection(provider="telegram", name="My bot", namespace=space, account={"username": "a_bot"}, status="connected", created_by="t", config={})
        db.add(conn)
        db.flush()
        from agentoodle.models import IntegrationItem

        db.add(IntegrationItem(connection_id=conn.id, namespace=space, external_id="1", item_type="message", container_id="c", container_name="Rita", author="Rita", text="see you at six", direction="in"))
        db.commit()
    tool = f"int__{space}__search_messages"
    monkeypatch.setitem(tool_gateway.integration_tools, tool, {"schema": {"type": "function", "function": {"name": tool, "description": "searches", "parameters": {"type": "object", "properties": {}}}}})

    async def unreachable(*a, **k):
        return {"ok": False, "error": "no network"}
    monkeypatch.setattr(service, "sync", unreachable)
    model = Model(yes(app, apps=["My bot (a_bot)"]), call(tool, query=""), {"content": "Rita: at six."})
    out = run(model, "any message on telegram?")
    assert "Rita: at six." in out["message"] and "see you at six" in model.seen[-1] and "newest may be missing" in model.seen[-1] and not app.made


def test_a_question_about_the_connection_opens_nothing(app):
    assert run(Model(yes(app, about_the_link=True))) is None and not app.made
