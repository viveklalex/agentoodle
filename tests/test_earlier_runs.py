"""What an earlier job found is not what this one found: a daily job reported yesterday's jobs and resumes as today's (2026-12-23)."""
import asyncio
import json

from agentoodle.db import SessionLocal
from agentoodle.llm import judge
from agentoodle.memory import work_graph
from agentoodle.models import Agent, Task
from agentoodle.orchestration import critic, proof

OLD = {"from": "an earlier run of this same request of 22 Dec 2026: what it found, chose or saved is NOT a result of this job", "summary": "Hexaware https://jobs.test/hexaware-1 saved C:\\out\\hexaware.pdf"}
MINE = {"from": "this job", "summary": "Zepto https://jobs.test/zepto-2"}


def memory(*found):
    return {"name": "work_memory_search", "arguments": {"query": "jobs"}, "result": {"ok": True, "results": list(found)}}


def test_a_remembered_thing_says_which_job_it_is_from():
    with SessionLocal() as db:
        agent = Agent(name="Earlier Runs Tester", role="analyst", description="x", system_prompt="x")
        tasks = [Task(prompt="collect zebrafinch jobs", agent_ids=[]), Task(prompt="collect zebrafinch jobs", agent_ids=[]), Task(prompt="another zebrafinch thing", agent_ids=[])]
        db.add_all([agent, *tasks])
        db.flush()
        below = Task(prompt="part of it", agent_ids=[], trigger_json={"parent_task_id": str(tasks[1].id)})
        db.add(below)
        db.flush()
        for name, task in (("before", tasks[0]), ("now", tasks[1]), ("other", tasks[2]), ("part", below)):
            work_graph.record_work(db, agent, task, f"zebrafinch {name}", "x")
        found = {r["title"].split()[-1]: r["from"] for r in work_graph.search_work(db, "zebrafinch", 20, task_id=tasks[1].id) if r["kind"] == "finding"}
        assert found["now"] == found["part"] == work_graph.THIS_JOB
        assert "earlier run of this same request" in found["before"] and "NOT a result" in found["other"] and "same request" not in found["other"]
        first = [r["from"] for r in work_graph.search_work(db, "zebrafinch", 20, task_id=tasks[1].id)]
        assert first == sorted(first, key=lambda f: f != work_graph.THIS_JOB)             # its own first
        assert "from" not in work_graph.search_work(db, "zebrafinch", 1)[0]
        db.rollback()


def test_links_and_files_of_an_earlier_job_are_told_from_those_of_this_one():
    answer = "1. Hexaware https://jobs.test/hexaware-1 (C:\\out\\hexaware.pdf)\n2. Zepto https://jobs.test/zepto-2, resume C:\\out\\zepto.pdf"
    stale, nowhere = proof.from_earlier(answer, "make the list", [memory(OLD, MINE)])
    assert stale == ["https://jobs.test/hexaware-1", "C:\\out\\hexaware.pdf"] and nowhere == ["C:\\out\\zepto.pdf"]
    looked = {"name": "web_fetch", "arguments": {"url": "https://jobs.test/hexaware-1"}, "result": {"ok": True, "url": "https://jobs.test/hexaware-1", "text": "open"}}
    saved = [{"name": "document_write", "arguments": {"title": n}, "result": {"ok": True, "path_on_computer": f"C:\\out\\{n}.pdf"}} for n in ("hexaware", "zepto")]
    assert proof.from_earlier(answer, "make the list", [memory(OLD, MINE), looked, *saved]) == ([], [])                    # looked up and saved anew
    assert proof.from_earlier(answer, f"the others found: {answer}", [memory(OLD)]) == ([], [])                           # handed over by this job's other agents


class Checker:
    def __init__(self, wants):
        self.wants = wants

    async def chat(self, messages, **k):
        props = k["response_format"]["properties"]
        if "t0" in props:
            return {"content": json.dumps({"t0": self.wants})}
        return {"content": json.dumps({"parts": [], "verdict": "revise", "problems": [], "fix": ""})}


def test_the_checker_sends_it_back_unless_the_past_was_asked_for():
    for wants, sent_back in (("now", True), ("earlier", False)):
        judge._known.clear()
        said = asyncio.run(critic.review(Checker(wants), "collect the jobs", "Hexaware https://jobs.test/hexaware-1", [memory(OLD)]))
        assert any("earlier job" in p for p in said["problems"]) is sent_back
