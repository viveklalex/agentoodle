"""Agents of a job write to each other (communication/mail.py), also hundreds at once."""
import asyncio
import time
import uuid

from sqlalchemy import func, select

import agentoodle.overseer.models  # noqa: F401 - its tables
from agentoodle.communication import mail
from agentoodle.db import SessionLocal
from agentoodle.models import Agent, AgentMessage, ExecutionCheckpoint, Task
from agentoodle.orchestration.execution_manager import AgentExecutionManager


class Answers:
    def __init__(self):
        self.asked = []

    async def chat(self, messages, **_):
        self.asked.append(messages[1]["content"])
        return {"content": "The second one costs 7."}


def job(db, *plan):
    """plan: (key, depends_on, state, output)"""
    agents = {k: Agent(name=k.title(), role="worker", description=k, system_prompt="Do your part well", status="active") for k, *_ in plan}
    db.add_all(agents.values())
    db.flush()
    nodes = [{"key": k, "name": k.title(), "description": f"does {k}", "depends_on": deps, "agent_id": str(agents[k].id)} for k, deps, *_ in plan]
    task = Task(prompt="Do it", status="running", agent_ids=[n["agent_id"] for n in nodes], plan_json={"agents": nodes})
    db.add(task)
    db.flush()
    for k, _, state, output in plan:
        db.add(ExecutionCheckpoint(task_id=task.id, node_key=k, agent_id=agents[k].id, state=state, output=output))
    db.commit()
    return task.id, {k: a.id for k, a in agents.items()}, nodes


def test_a_finished_agent_answers_from_its_work_a_running_one_finds_the_question():
    client = Answers()
    with SessionLocal() as db:
        task, ids, nodes = job(db, ("reader", [], "succeeded", {"output": "Two things found", "files_read": [{"path": "a.txt", "text": "one costs 5\ntwo costs 7 " + "x " * 120}]}),
                               ("writer", ["reader"], "running", None), ("helper", [], "running", None))
    said = asyncio.run(mail.send(SessionLocal, task, ids["writer"], "Reader", "What does the second one cost?", True, client))
    assert said["answer"] == "The second one costs 7." and "two costs 7" in client.asked[0]          # it has what it read, not only what it wrote
    assert "message from Reader" in mail.received(SessionLocal, task, ids["writer"])

    assert "before its next step" in asyncio.run(mail.send(SessionLocal, task, ids["writer"], "helper", "Which form?", True, client))["note"]
    got = mail.new(SessionLocal, task, ids["helper"])
    assert [(m["from"], m["text"], m["question"]) for m in got] == [("Writer", "Which form?", True)] and mail.new(SessionLocal, task, ids["helper"]) == []
    asyncio.run(mail.send(SessionLocal, task, ids["helper"], "Writer", "A table", False, client))
    back = asyncio.run(mail.outstanding(SessionLocal, task, ids["writer"], patience=0, client=client))
    assert [(m["from"], m["text"], m["answer"]) for m in back] == [("Helper", "A table", True)]
    assert asyncio.run(mail.outstanding(SessionLocal, task, ids["writer"], patience=5, client=client)) == []         # nothing is open: no waiting
    assert "Reader" in mail.team(nodes[1], nodes).split("Helper")[0]                                                 # whose work it uses comes first


def test_limits_strangers_and_two_that_wait_for_each_other():
    with SessionLocal() as db:
        task, ids, _ = job(db, ("a", [], "running", None), ("b", [], "running", None), ("gone", [], "failed", None))
        other, theirs, _ = job(db, ("stranger", [], "running", None))
    send = lambda who, to, text, q=True: asyncio.run(mail.send(SessionLocal, task, ids[who], to, text, q))  # noqa: E731
    assert not send("a", "Stranger", "hello")["ok"] and not send("a", "A", "hello")["ok"] and not send("a", "b", " ")["ok"]
    assert "ended without a result" in send("a", "gone", "What did you find?")["answer"]
    assert send("a", "b", "x?")["ok"] and not send("a", "b", "x?")["ok"]
    assert send("b", "a", "y?")["ok"]
    began = time.monotonic()
    assert [m["text"] for m in asyncio.run(mail.outstanding(SessionLocal, task, ids["a"], patience=0.2))] == ["y?"]
    asyncio.run(mail.outstanding(SessionLocal, task, ids["a"], patience=0.2))
    assert time.monotonic() - began < 3
    sent = [send("a", "b", f"note {i}", False)["ok"] for i in range(mail.MOST + 3)]
    assert sent.count(True) == mail.MOST - 2 and not sent[-1]


def test_three_hundred_agents_fan_out_ask_each_other_and_fan_in():
    n = 300
    with SessionLocal() as db:
        agents = [Agent(name=f"Worker {i}", role="worker", description="w", system_prompt="Do your part well", status="active") for i in range(n)]
        first, last = (Agent(name=x, role="worker", description="w", system_prompt="Do your part well", status="active") for x in ("First", "Last"))
        db.add_all([first, last, *agents])
        db.flush()
        nodes = [{"key": "first", "name": "First", "agent_id": str(first.id), "depends_on": []},
                 *({"key": f"w{i}", "name": f"Worker {i}", "agent_id": str(a.id), "depends_on": ["first"], "max_attempts": 1} for i, a in enumerate(agents)),
                 {"key": "last", "name": "Last", "agent_id": str(last.id), "depends_on": [f"w{i}" for i in range(n)]}]
        task = Task(prompt="Do it", status="running", agent_ids=[x["agent_id"] for x in nodes], plan_json={"agents": nodes})
        db.add(task)
        db.commit()
        client, heard, gathered = Answers(), {}, {}

        async def run_once(node, deps, missing, model):
            me = uuid.UUID(node["agent_id"])
            mail.STEP.set(node["key"])
            if node["key"].startswith("w"):
                i = int(node["key"][1:])
                assert (await mail.send(SessionLocal, task.id, me, "First", f"What is mine? {i}", True, client))["answer"]          # finished: answers at once
                await mail.send(SessionLocal, task.id, me, f"Worker {(i + 1) % n}", f"from {i}", False)
                await asyncio.sleep(0)
                heard[i] = [m["text"] for m in mail.new(SessionLocal, task.id, me)]
            if node["key"] == "last":
                gathered.update(deps)
            return {"output": f"result of {node['key']}", "tools_used": []}
        began = time.monotonic()
        summary = asyncio.run(AgentExecutionManager(db, task, nodes, run_once, lambda: None, 50).run())
        took = time.monotonic() - began
        assert all(x["state"] == "succeeded" for x in summary["nodes"].values()) and len(gathered) == n
        assert len(client.asked) == n
        assert db.scalar(select(func.count()).select_from(AgentMessage).where(AgentMessage.task_id == task.id)) == 3 * n          # question, answer, note
        wrong = {i: h for i, h in heard.items() if h and h != [f"from {(i - 1) % n}"]}
        assert not wrong                                                                                                          # nobody got another's mail
        print(f"{n} agents, {3 * n} messages: {took:.1f} s")


def test_a_message_goes_through_the_gateway_and_asks_no_person():
    from agentoodle.hitl import controller as hitl
    from agentoodle.tools.gateway import tool_gateway

    with SessionLocal() as db:
        task, ids, nodes = job(db, ("writer", [], "running", None), ("helper", ["writer"], "running", None))
        agent, arguments = db.get(Agent, ids["writer"]), {"to": "Helper", "text": "Use the second table", "question": False}
        assert any(t["function"]["name"] == "agent_message" for t in tool_gateway.available_for(agent))
        assert hitl.effective_tool_policy(db, hitl.hitl_config(db, agent.id), "agent_message", arguments)[0] == "never"
        assert asyncio.run(tool_gateway.execute(db, agent, "agent_message", arguments, task_id=task))["ok"]
    assert [m["text"] for m in mail.new(SessionLocal, task, ids["helper"])] == ["Use the second table"]
    assert "goes to the next agent by itself" in mail.team(nodes[0], nodes) and "by itself" not in mail.team(nodes[1], nodes)
