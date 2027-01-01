"""Every kind of agent is four choices (core/agents.py): how long it lives, what starts it, what it remembers, how freely it acts."""
import json

from fastapi.testclient import TestClient
from sqlalchemy import select

from agentoodle.core import agents, gate
from agentoodle.db import PlatformSession, SessionLocal
from agentoodle.evomind.storage import EvoAssertion
from agentoodle.hitl import controller as hitl
from agentoodle.lifecycle.manager import lifecycle_manager
from agentoodle.main import app
from agentoodle.models import Agent, AgentInstance, AgentSchedule, ChatSession, Task
from agentoodle.tools.gateway import refused_as_read_only
from test_one_loop import Model, ask, go, last, world  # noqa: F401

client = TestClient(app)


class Team(Model):
    """What a helper was told is kept, and it answers with its task."""
    def __init__(self, *script):
        super().__init__(*script)
        self.heard = []

    async def chat(self, messages, **k):
        if "You are a helper" in messages[0]["content"]:
            self.heard.append([dict(m) for m in messages])
            self.held = [t["function"]["name"] for t in k.get("tools") or []]
            return {"content": f"did {messages[-1]['content']}"}
        return await super().chat(messages, **k)


def _agent(name):
    with SessionLocal() as db:
        return db.scalar(select(Agent).where(Agent.name == name))


def _make(name, **more):
    return ("agents", {"action": "create", "name": name, "instructions": f"Work as {name}.", **more})


def _give(name, task):
    return [("helpers", {"tasks": [{"name": "x", "task": task, "agent": name}]})]


def test_one_made_for_a_job_goes_on_where_it_was_and_is_gone_with_the_job(world):
    model = Team([_make("Tab keeper", lives="job")], _give("Tab keeper", "first"), _give("Tab keeper", "second"), "Done.")
    go(ask("two parts"), model)
    assert [m["content"] for m in model.heard[1][1:]] == ["first", "did first", "second"]                 # temporary stateful
    a = _agent("Tab keeper")
    assert a.status == "retired" and a.allowed_tools and agents.kinds(a, [])[0] == "Ephemeral"            # it had the tools of its leader
    with PlatformSession() as db:
        assert not db.scalar(select(EvoAssertion.assertion_id).where(EvoAssertion.agent_id == str(a.id)))  # and nothing stays of what it did
    go(ask("again"), Team([_make("Tab keeper", lives="job")], "Made."))                                    # its name is free again


def test_one_that_will_be_needed_again_is_kept_and_remembers(world):
    model = Team([_make("Keeper of it", lives="job")], [("agents", {"action": "change", "name": "Keeper of it", "lives": "kept", "remembers": "always"})], _give("Keeper of it", "count the boats"), "Done.")
    go(ask("keep it"), model)
    a = _agent("Keeper of it")
    assert a.status == "active" and a.lifecycle_type == "persistent" and agents.kinds(a, []) == ["Persistent", "On-demand"]
    with PlatformSession() as db:
        said = db.scalars(select(EvoAssertion).where(EvoAssertion.agent_id == str(a.id))).all()
    assert any("count the boats" in m.label for m in said)


def test_one_without_memory_begins_empty_each_time(world):
    model = Team([_make("Blank", remembers="never")], _give("Blank", "first"), _give("Blank", "second"), "Done.")
    go(ask("two empty parts"), model)
    assert [len(h) for h in model.heard] == [2, 2] and "WHAT YOU REMEMBER" not in model.heard[1][0]["content"] and "memory" not in model.held
    assert "Stateless" in agents.kinds(_agent("Blank"), [])
    with PlatformSession() as db:
        assert not db.scalar(select(EvoAssertion.assertion_id).where(EvoAssertion.agent_id == str(_agent("Blank").id)))


def test_one_made_for_a_chat_is_there_in_its_next_message_and_gone_with_it(world):
    with SessionLocal() as db:
        chat, other = ChatSession(title="a"), ChatSession(title="b")
        db.add_all([chat, other])
        db.commit()
        chat, other = chat.id, other.id
    here = lambda c: {"trigger_json": {"type": "chat", "session_id": str(c)}}  # noqa: E731
    go(ask("make", **here(chat)), Team([_make("Chat friend", lives="chat")], "Made."))
    model = Team(_give("Chat friend", "help"), "Done.")
    go(ask("use", **here(chat)), model)
    assert "You are Chat friend" in model.heard[0][0]["content"]
    with SessionLocal() as db:
        t = Task(prompt="x", trigger_json={"session_id": str(other)})
        assert agents.named(db, "Chat friend", t) is None and agents.named(db, "Chat friend") is None
    client.delete(f"/api/v1/chat/sessions/{chat}")
    assert _agent("Chat friend").status == "retired"
    model = Team([_make("Homeless", lives="chat")], "No.")
    go(ask("no chat"), model)
    assert "belongs to no chat" in last(model)[-1] and _agent("Homeless") is None


def test_a_plan_starts_an_agent_by_its_name(world):
    model = Team([_make("Morning reader")], [("schedule", {"action": "create", "name": "Mornings", "task": "read the news", "cron": "0 7 * * *", "agent": "morning reader"})],
                 [("schedule", {"action": "create", "name": "x", "task": "y", "cron": "0 7 * * *", "agent": "nobody"})], "Planned.")
    go(ask("plan it"), model)
    assert "keeps no agent nobody" in last(model)[-1]
    a = _agent("Morning reader")
    with SessionLocal() as db:
        plan = db.scalar(select(AgentSchedule).where(AgentSchedule.name == "Mornings"))
        assert plan.agent_ids == [str(a.id)] and agents.kinds(a, [plan]) == ["Persistent", "Recurring"]
        for kind, word in (("watch", "Event-triggered"), ("continuous", "Long-running")):
            assert word in agents.kinds(a, [AgentSchedule(enabled=True, agent_ids=[str(a.id)], cron_expression="", trigger_json={"kind": kind})])
        plan.enabled = False
        db.commit()
    for rows in (client.get("/api/v1/agents").json(), client.get("/api/v1/ops/live").json()["agents"]):          # the second is what the Agents page is drawn from
        assert {x["name"]: x["kinds"] for x in rows}["Morning reader"] == ["Persistent", "On-demand"]


def test_how_freely_one_acts_holds_for_those_who_help_it():
    write, read = ("workspace_write", {"path": "a.txt", "content": "x"}), ("workspace_read", {"path": "a.txt"})
    with SessionLocal() as db:
        t, a = Task(prompt="x"), Agent(name="acts", role="r", system_prompt="x")
        db.add_all([t, a])
        db.flush()
        policy = lambda call: gate._policy(db, t, hitl.hitl_config(db, a.id), *call, [])  # noqa: E731
        with gate.acting("asks"):
            assert policy(write) == ("always", "this agent asks before it changes anything") and policy(read)[0] == "never"
        with gate.acting("reads"), gate.acting("freely"):
            assert gate.ACTS.get() == "reads" and refused_as_read_only(db, t.id, *write) and not refused_as_read_only(db, t.id, *read)
        assert not refused_as_read_only(db, t.id, *write)
        db.rollback()


def test_no_clock_ends_an_agent_at_work():
    with SessionLocal() as db:
        a = Agent(name="long one", role="r", system_prompt="x", lifecycle_type="task")
        on, over = Task(prompt="on", status="running"), Task(prompt="over", status="completed")
        db.add_all([a, on, over])
        db.flush()
        for t in (on, over):
            lifecycle_manager.create_instances(db, [a], t.id)
        lifecycle_manager.clean_up(db)
        state = {t: db.scalar(select(AgentInstance).where(AgentInstance.task_id == t)) for t in (on.id, over.id)}
        assert state[on.id].state == "created" and state[on.id].expires_at is None and state[over.id].state == "terminated"
        db.rollback()


def test_wrong_choices_are_said_and_make_nobody(world):
    model = Team([_make("Odd", remembers="sometimes")], "No.")
    go(ask("odd"), model)
    assert json.loads(last(model)[-1])["ok"] is False and _agent("Odd") is None


def test_who_makes_an_agent_twice_hears_how_to_give_it_work(world):
    """Told only that it was there already, a leader did the work itself in the name of an agent that has to ask first (2027-01-01, job e69bca59)."""
    again = {"action": "create", "name": "Twice made", "instructions": "Write.", "tools": [], "acts": "asks"}
    model = Model([("agents", again)], [("agents", again)], "Ok.")
    go(ask("make it"), model)
    first, second = (json.loads(x) for x in last(model)[-2:])
    assert first["ok"] and not second["ok"] and "helpers" in second["error"] and '"agent": "Twice made"' in second["error"]


def test_an_agent_that_asks_knows_that_the_platform_asks_for_it(world):
    """It asked in words, and after the yes the platform would have asked once more at the change itself (2027-01-01)."""
    with SessionLocal() as db:
        words = {acts: agents.own_words(db, Agent(name="A", role="r", system_prompt="Write.", lifecycle_type="persistent", metadata_json={"acts": acts})) for acts in agents.ACTS}
    assert "asked twice" in words["asks"] and "only look" in words["reads"] and words["freely"].endswith("Write.")
