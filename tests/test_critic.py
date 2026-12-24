"""The critic stops unsupported answers: an agent that claims work it did not do is sent back until the evidence agrees."""
from __future__ import annotations

import asyncio
import json

from agentoodle.db import SessionLocal
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.orchestration import reviewer
from agentoodle.orchestration.engine import Orchestrator


def test_evidence_marks_partial_and_failed_results():
    text = reviewer.evidence([
        {"name": "files", "arguments": {"action": "list", "path": "C:/x"}, "result": {"ok": True, "entries": [1] * 3, "truncated": True}},
        {"name": "run_python", "arguments": {"code": "open('C:\\\\a')"}, "result": {"ok": False, "error": "SyntaxError"}},
    ])
    assert "truncated=true" in text and "FAILED" in text and "SyntaxError" in text


class ScriptedOllama:
    """Agent turns and reviewer turns, in order. The reviewer is recognised by its JSON schema request."""

    def __init__(self, agent_turns, critic_turns):
        self.agent_turns, self.critic_turns, self.critic_calls = list(agent_turns), list(critic_turns), 0

    async def chat(self, messages, model=None, tools=None, temperature=0.2, response_format=None, max_tokens=None, think=None):
        if isinstance(response_format, dict) and "demands" in json.dumps(response_format):
            self.critic_calls += 1
            return {"content": json.dumps({"demands": [], "lost": [], "unfounded": [], "stray": [], "fix": "", "refused": False, **self.critic_turns.pop(0)})}
        return {"content": self.agent_turns.pop(0)}

    async def supports_vision(self, model):
        return False


def test_false_claim_is_sent_back_and_corrected():
    engine = Orchestrator()
    engine.ollama = ScriptedOllama(
        agent_turns=["A folder named 'vivek' has been successfully created on your desktop.",
                     "I could not create the folder: I have no tool for it in this job. Please allow the files tool."],
        critic_turns=[{"unfounded": ["has been successfully created on your desktop"], "fix": "Create it with the files tool or say it was not done."}, {}])
    with SessionLocal() as db:
        agent = Agent(name="folder-maker", role="specialist", system_prompt="Do the task.")
        task = Task(prompt="Create a folder named vivek on my desktop", status="running", agent_ids=[])
        db.add_all([agent, task])
        db.commit()
        out = asyncio.run(engine._run_agent(db, task, agent, task.prompt, None))
        events = [e.event_type for e in db.query(ExecutionEvent).filter(ExecutionEvent.task_id == task.id)]
    assert "could not create" in out["output"]
    assert "successfully created" not in out["output"]
    # The agent had tools, so its corrected answer is reviewed too (no word test decides that a review is unneeded).
    assert engine.ollama.critic_calls == 2
    assert "critic.revise" in events and "critic.pass" in events


def test_procedure_summary_keeps_reusable_steps_only():
    from agentoodle.orchestration.desktop_loop import procedure_summary
    text = procedure_summary("top stories on hacker news", [
        {"name": "web", "arguments": {"action": "fetch", "url": "https://news.ycombinator.com", "query": "secret words"}},
        {"name": "mcp__playwright__browser_snapshot", "arguments": {}}])
    assert '"url": "https://news.ycombinator.com"' in text and "secret words" not in text and "snapshot" not in text


# ---------------------------------------------------------------- work that is thinking over what others brought (2026-12-23)


def test_the_better_answer_reaches_the_next_step():
    engine = Orchestrator()
    engine.ollama = ScriptedOllama(["1. GitLab fits.", "Let me check."], [{"lost": ["shortlist the jobs"]}, {"lost": ["shortlist the jobs"], "stray": ["check"]}])
    with SessionLocal() as db:
        agent, task = Agent(name="shortlister-x", role="analyst", system_prompt="Shortlist."), Task(prompt="shortlist the jobs", status="running", agent_ids=[])
        db.add_all([agent, task])
        db.commit()
        out = asyncio.run(engine._run_agent(db, task, agent, task.prompt, None))
    assert out["output"].startswith("1. GitLab fits.") and "Not confirmed" in out["output"] and not out.get("unverified")
