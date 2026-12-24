"""What an earlier job found is not what this one found: a daily job reported yesterday's jobs and resumes as today's (2026-12-23)."""
import json

from agentoodle.db import SessionLocal
from agentoodle.memory import work_graph
from agentoodle.models import Agent, Task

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


class Checker:
    def __init__(self, wants):
        self.wants = wants

    async def chat(self, messages, **k):
        props = k["response_format"]["properties"]
        if "t0" in props:
            return {"content": json.dumps({"t0": self.wants})}
        return {"content": json.dumps({"parts": [], "verdict": "revise", "problems": [], "fix": ""})}


