"""Who reads and changes which memory (owner's rule, 2026-12-25): the orchestrator and the Overseer all of it; an agent its own and that of those its work is tied to."""
import asyncio
import json

import pytest

from agentoodle.db import SessionLocal
from agentoodle.llm import embeddings
from agentoodle.evomind import access, recall
from agentoodle.evomind import work as work_graph
from agentoodle.evomind.storage import EvoAssertion
from agentoodle.core import agents
from agentoodle.jobs import service as jobs
from agentoodle.models import Agent, ExecutionEvent, Task
from memory_rows import row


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
            db.add(row(f"quokka of {n}", {"fact": f"seen by {n}"}, "private", who[n]))
        db.flush()
        yield db, who, job
        db.rollback()


def titles(db, agent, job, query="quokka", **k):
    return {r["title"].split()[-1] for r in work_graph.search_work(db, query, 30, job.id, agent, **k) if r["title"].startswith("quokka of")}


def test_an_agent_reads_its_own_memory_and_that_of_those_it_works_with(world):
    db, who, job = world
    assert titles(db, who["finder"], job) == titles(db, who["judge"], job) == titles(db, who["writer"], job) == {"finder", "judge", "writer"}
    assert titles(db, who["loner"], job) == {"loner"}
    given = {n.label.split()[-1] for n in recall.relevant(db, who["writer"], "quokka", limit=50, task_id=job.id) if n.label.startswith("quokka of")}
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
    assert str(who["judge"].id) in access.circle(db, helper, below.id) and str(helper.id) in access.circle(db, who["judge"], job.id)
    assert str(who["loner"].id) not in access.circle(db, helper, below.id)


def test_a_memory_is_found_by_what_it_says_and_opened_with_its_links(world):
    db, who, job = world
    first = work_graph.record_work(db, who["finder"], job, "Where they live", "On Rottnest " + "x" * 20_000 + " THE END")
    second = work_graph.record_work(db, who["judge"], job, "Which is best", "The one near the lake", related_to=[str(first.assertion_id)])
    found = work_graph.search_work(db, "rottnest", 5, job.id, who["judge"])
    assert [r["id"] for r in found] == [str(first.assertion_id)] and found[0]["linked"] == 2                 # its title does not say so; tied to the job and to the second
    whole = work_graph.open_memory(db, str(first.assertion_id), who["judge"], job.id)
    assert "THE END" in whole["content"] and str(second.assertion_id) in {x["id"] for x in whole["linked"]}
    assert not work_graph.open_memory(db, "nonsense", who["judge"], job.id)["ok"]
    private = next(n for n in db.query(EvoAssertion) if n.label == "quokka of loner")
    assert not work_graph.open_memory(db, str(private.assertion_id), who["judge"], job.id)["ok"] and work_graph.open_memory(db, str(private.assertion_id), who["chief"], job.id)["ok"]


def test_the_newest_of_many_do_not_hide_an_old_one(world, monkeypatch):
    db, who, job = world
    monkeypatch.setattr(embeddings, "model", lambda: "fake-access")
    monkeypatch.setattr(embeddings, "embed_many", lambda texts, **k: [[1.0, 0.0] if "zanzibar" in t.lower() or "spice" in t.lower() else [0.0, 1.0] for t in texts])
    old = work_graph.record_work(db, who["finder"], job, "Zanzibar trip", "cloves")
    for i in range(500):
        db.add(row(f"later {i}", {"summary": "z"}, kind="finding"))
    db.flush()
    monkeypatch.setattr("agentoodle.evomind.recall.save_vectors", lambda *a, **k: None)
    got = []
    for _ in range(8):                                                                # vectors are made some at a time
        got = [n.assertion_id for n in recall.relevant(db, who["finder"], "spice island", limit=5, task_id=job.id)]
    assert old.assertion_id in got


def test_an_agent_puts_right_and_forgets_what_its_job_wrote(world):
    db, who, job = world
    node = work_graph.record_work(db, who["finder"], job, "Price", "10 euro")
    assert work_graph.change_memory(db, str(node.assertion_id), who["judge"], job.id, text="12 euro", why="new price")["ok"]
    assert node.content["summary"] == "12 euro" and node.metadata_json["earlier"][0]["content"]["summary"] == "10 euro"
    assert work_graph.change_memory(db, str(node.assertion_id), who["judge"], job.id, forget=True, why="wrong shop")["ok"]
    assert not work_graph.search_work(db, "euro", 5, job.id, who["chief"]) and not work_graph.open_memory(db, str(node.assertion_id), who["chief"], job.id)["ok"]
    assert work_graph.change_memory(db, str(node.assertion_id), who["finder"], job.id, text="12 euro")["ok"] and node.status == "validated" and node.valid_to is None       # and it comes back


def test_nobody_changes_what_another_job_wrote_but_the_orchestrator(world):
    db, who, job = world
    other = Task(prompt="something else", agent_ids=[])
    db.add(other)
    db.flush()
    node = work_graph.record_work(db, who["loner"], other, "Theirs", "stays")
    said = work_graph.change_memory(db, str(node.assertion_id), who["judge"], job.id, forget=True)
    assert not said["ok"] and node.status == "validated"
    assert work_graph.change_memory(db, str(node.assertion_id), who["chief"], job.id, title="Theirs, put right")["ok"] and node.label == "Theirs, put right"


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

def _led(db, leader, *helpers):
    job = Task(prompt="led work", status="completed", agent_ids=[str(leader.id)], trigger_json={"type": "chat"})
    db.add(job)
    db.flush()
    for h in helpers:
        db.add(ExecutionEvent(task_id=job.id, agent_id=leader.id, event_type="agent.started", message="x", details={"role": "helper", "helper_agent_id": str(h.id), "helper_name": h.name}))
    db.flush()
    return job


def test_a_leader_sees_its_helpers_and_another_leader_only_when_it_may(world):
    """The owner's rule on leaders (2027-01-01). finder leads judge, who was helped by writer; loner leads nobody."""
    db, who, _ = world
    led, below = _led(db, who["finder"], who["judge"]), _led(db, who["judge"], who["writer"])
    mine = _led(db, who["loner"])
    assert titles(db, who["finder"], led) == {"finder", "judge", "writer"}
    assert titles(db, who["judge"], below) == {"judge", "writer"}                     # not its leader's
    assert titles(db, who["loner"], mine) == {"loner"}
    assert not access.sees_job(db, who["loner"], led) and access.sees_job(db, who["finder"], below) and not access.sees_job(db, who["judge"], led)
    agents._let_see(db, who["loner"], [who["finder"]], "user")
    assert titles(db, who["loner"], mine) == {"loner", "finder", "judge", "writer"} and access.sees_job(db, who["loner"], below)
    agents._let_see(db, who["loner"], [], "user")
    assert titles(db, who["loner"], mine) == {"loner"}


def test_a_helper_sees_its_own_work_and_not_that_of_its_leader(world):
    db, who, _ = world
    job = _led(db, who["chief"], who["finder"])
    db.add(row("quokka of everybody", {"fact": "common"}, "project", who["finder"]))
    db.flush()
    assert access.knows_all(who["chief"])
    with access.as_helper("k1", "Reader", itself=False):                              # with the tools of the main agent, not with its sight
        assert titles(db, who["chief"], job) == {"everybody"} and not access.sees_job(db, who["chief"], job)
        assert not work_graph.open_memory(db, str(job.id), who["chief"], job.id)["ok"]
    with access.as_helper("k2", who["finder"].name, itself=True):
        assert titles(db, who["finder"], job) == {"finder", "everybody"} and not access.sees_job(db, who["finder"], job, job.id)
        said = jobs.own_jobs(db, who["finder"], here=job.id)
        assert said["ok"] and str(job.id) not in {j["job_id"] for j in said["jobs"]}
    assert work_graph.open_memory(db, str(job.id), who["chief"], job.id)["ok"]


def test_what_came_of_a_job_is_seen_by_who_may_see_the_job(world):
    """The platform writes down each job and its result for all; an agent read there what another had found, without any access to it (2027-01-01, job 71e1f8d8)."""
    db, who, _ = world
    theirs, mine = _led(db, who["finder"]), _led(db, who["loner"])
    for task, by in ((theirs, "finder"), (mine, "loner")):
        db.add(row(f"quokka of result-{by}", {"fact": "it ended"}, "project", who[by], kind="result", task=task))
        db.add(row(f"quokka of job-{by}", {"fact": "it was asked"}, "project", None, kind="job", task=task))
    db.add(row("quokka of lesson", {"fact": "how it goes"}, "project", who["finder"], kind="lesson", task=theirs))
    db.flush()
    assert titles(db, who["loner"], mine) == {"loner", "result-loner", "job-loner", "lesson"}
    agents._let_see(db, who["loner"], [who["finder"]], "user")
    assert {"result-finder", "job-finder"} <= titles(db, who["loner"], mine)
    agents._let_see(db, who["loner"], [], "user")
    assert not {"result-finder", "job-finder"} & titles(db, who["loner"], mine)
    assert {"result-finder", "job-finder", "result-loner"} <= titles(db, who["chief"], mine)
