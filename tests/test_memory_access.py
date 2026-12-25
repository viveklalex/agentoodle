"""Who reads and changes which memory (owner's rule, 2026-12-25): the orchestrator and the Overseer all of it; an agent its own and that of those its work is tied to."""
import asyncio
import json

import pytest

from agentoodle.db import SessionLocal
from agentoodle.llm import embeddings
from agentoodle.memory import access, work_graph
from agentoodle.memory.manager import memory_manager
from agentoodle.models import Agent, MemoryNode, Task


@pytest.fixture
def world(monkeypatch):
    """finder -> judge -> writer in one job; a loner has nothing to do with them."""
    monkeypatch.setattr(embeddings, "model", lambda: None)
    with SessionLocal() as db:
        who = {n: Agent(name=f"Access {n}", role="worker", description="x", system_prompt="x") for n in ("finder", "judge", "writer", "loner", "chief")}
        who["chief"].is_system = True
        db.add_all(who.values())
        db.flush()
        nodes = [{"key": n, "agent_id": str(who[n].id), "depends_on": d} for n, d in (("finder", []), ("judge", ["finder"]), ("writer", ["judge"]), ("loner", []))]
        job = Task(prompt="find the quokkas", agent_ids=[], plan_json={"agents": nodes})
        db.add(job)
        db.flush()
        for n in ("finder", "judge", "writer", "loner"):
            db.add(MemoryNode(agent_id=who[n].id, task_id=None, scope="private", memory_type="ltm", node_type="fact", label=f"quokka of {n}", content={"fact": f"seen by {n}"}))
        db.flush()
        yield db, who, job
        db.rollback()


def titles(db, agent, job, query="quokka", **k):
    return {r["title"].split()[-1] for r in work_graph.search_work(db, query, 30, job.id, agent, **k) if r["title"].startswith("quokka of")}


def test_an_agent_reads_its_own_memory_and_that_of_those_it_works_with(world):
    db, who, job = world
    assert titles(db, who["finder"], job) == titles(db, who["judge"], job) == titles(db, who["writer"], job) == {"finder", "judge", "writer"}
    assert titles(db, who["loner"], job) == {"loner"}
    given = {n.label.split()[-1] for n in memory_manager.relevant(db, who["writer"], "quokka", limit=50, only_matches=True, task_id=job.id) if n.label.startswith("quokka of")}
    assert given == {"finder", "judge", "writer"}                                   # what it is given beforehand follows the same rule


def test_the_orchestrator_and_the_overseer_read_everything(world):
    db, who, job = world
    everybody = {"finder", "judge", "writer", "loner"}
    assert titles(db, who["chief"], job) == titles(db, None, job, everything=True) == everybody
    assert titles(db, None, job) == set()                                            # who does not say who it is gets the common memory only


def test_a_sub_job_and_the_agent_that_started_it_know_each_other(world):
    db, who, job = world
    helper = Agent(name="Access helper", role="worker", description="x", system_prompt="x")
    db.add(helper)
    db.flush()
    below = Task(prompt="part", agent_ids=[str(helper.id)], plan_json={"agents": [{"key": "h", "agent_id": str(helper.id)}]},
                 trigger_json={"parent_task_id": str(job.id), "parent_agent_id": str(who["judge"].id)})
    db.add(below)
    db.flush()
    assert who["judge"].id in access.circle(db, helper, below.id) and helper.id in access.circle(db, who["judge"], job.id)
    assert who["loner"].id not in access.circle(db, helper, below.id)


def test_a_memory_is_found_by_what_it_says_and_opened_with_its_links(world):
    db, who, job = world
    first = work_graph.record_work(db, who["finder"], job, "Where they live", "On Rottnest " + "x" * 20_000 + " THE END")
    second = work_graph.record_work(db, who["judge"], job, "Which is best", "The one near the lake", related_to=[str(first.id)])
    found = work_graph.search_work(db, "rottnest", 5, job.id, who["judge"])
    assert [r["id"] for r in found] == [str(first.id)] and found[0]["linked"] == 2                 # its title does not say so; tied to the job and to the second
    whole = work_graph.open_memory(db, str(first.id), who["judge"], job.id)
    assert "THE END" in whole["content"] and str(second.id) in {x["id"] for x in whole["linked"]}
    assert not work_graph.open_memory(db, "nonsense", who["judge"], job.id)["ok"]
    private = db.query(MemoryNode).filter_by(label="quokka of loner").one()
    assert not work_graph.open_memory(db, str(private.id), who["judge"], job.id)["ok"] and work_graph.open_memory(db, str(private.id), who["chief"], job.id)["ok"]


def test_the_newest_of_many_do_not_hide_an_old_one(world, monkeypatch):
    db, who, job = world
    monkeypatch.setattr(embeddings, "model", lambda: "fake-access")
    monkeypatch.setattr(embeddings, "embed_many", lambda texts: [[1.0, 0.0] if "zanzibar" in t.lower() or "spice" in t.lower() else [0.0, 1.0] for t in texts])
    old = work_graph.record_work(db, who["finder"], job, "Zanzibar trip", "cloves")
    for i in range(500):
        db.add(MemoryNode(scope="shared", memory_type="shared", node_type="finding", label=f"later {i}", content={"summary": "z"}))
    db.flush()
    monkeypatch.setattr("agentoodle.memory.manager._save_vectors", lambda *a, **k: None)
    got = []
    for _ in range(8):                                                                # vectors are made some at a time
        got = [n.id for n in memory_manager.relevant(db, who["finder"], "spice island", limit=5, only_matches=True, task_id=job.id)]
    assert old.id in got


def test_an_agent_puts_right_and_forgets_what_its_job_wrote(world):
    db, who, job = world
    node = work_graph.record_work(db, who["finder"], job, "Price", "10 euro")
    assert work_graph.change_memory(db, str(node.id), who["judge"], job.id, text="12 euro", why="new price")["ok"]
    assert node.content["summary"] == "12 euro" and node.provenance["earlier"][0]["content"]["summary"] == "10 euro"
    assert work_graph.change_memory(db, str(node.id), who["judge"], job.id, forget=True, why="wrong shop")["ok"]
    assert not work_graph.search_work(db, "euro", 5, job.id, who["chief"]) and not work_graph.open_memory(db, str(node.id), who["chief"], job.id)["ok"]
    assert work_graph.change_memory(db, str(node.id), who["finder"], job.id, text="12 euro")["ok"] and node.scope == "shared" and node.expires_at is None       # and it comes back


def test_nobody_changes_what_another_job_wrote_but_the_orchestrator(world):
    db, who, job = world
    other = Task(prompt="something else", agent_ids=[])
    db.add(other)
    db.flush()
    node = work_graph.record_work(db, who["loner"], other, "Theirs", "stays")
    said = work_graph.change_memory(db, str(node.id), who["judge"], job.id, forget=True)
    assert not said["ok"] and node.scope == "shared"
    assert work_graph.change_memory(db, str(node.id), who["chief"], job.id, title="Theirs, put right")["ok"] and node.label == "Theirs, put right"


def test_the_tool_does_all_of_it():
    from agentoodle.tools.gateway import ToolGateway

    with SessionLocal() as db:
        agent = Agent(name="Access by tool", role="worker", description="x", system_prompt="x")
        job = Task(prompt="tool test", agent_ids=[])
        db.add_all([agent, job])
        db.commit()
        me = {"_caller_agent_id": str(agent.id), "_caller_task_id": str(job.id)}
    gate = ToolGateway()
    run = lambda name, **a: asyncio.run(gate._handlers[name]({**a, **me}))  # noqa: E731
    made = run("work_memory_record", title="Tool made axolotl", summary="one")
    assert made["ok"] and not run("work_memory_record", title="no text")["ok"]
    assert run("work_memory_record", id=made["id"], summary="two")["ok"]
    assert "two" in json.dumps(run("work_memory_search", id=made["id"]))
    assert made["id"] in json.dumps(run("work_memory_search", query="axolotl"))
    assert run("work_memory_record", id=made["id"], forget=True, why="test")["ok"]
    assert made["id"] not in json.dumps(run("work_memory_search", query="axolotl"))


def test_the_run_of_a_job_is_read_whole_and_only_the_longest_give_way(monkeypatch, tmp_path):
    from agentoodle.orchestration import engine, shelf
    from agentoodle.overseer import playbook
    from agentoodle.services.execution_events import add_execution_event

    monkeypatch.setattr(shelf, "_root", lambda: tmp_path)
    with SessionLocal() as db:
        job = Task(prompt="read all of it", agent_ids=[])
        db.add(job)
        db.flush()
        add_execution_event(db, "tool.completed", "x", task_id=job.id, details={"tool": "web", "ok": True, "arguments": {"q": 1}, **engine._logged({"ok": True, "text": "y" * 9000 + "LAST WORD"}, job.id)})
        add_execution_event(db, "llm.response", "x", task_id=job.id, details=engine._said_whole("said " * 900 + "LAST SAID", "short thought", job.id))
        db.flush()
        run, _ = playbook.run_of(db, job)
        assert "LAST WORD" in run and "LAST SAID" in run
        less, _ = playbook.run_of(db, job, 3000)
        assert len(less) < 3200 and "short thought" in less and playbook._CUT in less
        db.rollback()
