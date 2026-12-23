"""The critic stops unsupported answers: an agent that claims work it did not do is sent back until the evidence agrees."""
from __future__ import annotations

import asyncio
import json

from agentoodle.db import SessionLocal
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.orchestration import critic
from agentoodle.orchestration.engine import Orchestrator


def test_evidence_marks_partial_and_failed_results():
    text = critic.evidence([
        {"name": "files", "arguments": {"action": "list", "path": "C:/x"}, "result": {"ok": True, "entries": [1] * 3, "truncated": True}},
        {"name": "run_python", "arguments": {"code": "open('C:\\\\a')"}, "result": {"ok": False, "error": "SyntaxError"}},
    ])
    assert "truncated=true" in text and "FAILED" in text and "SyntaxError" in text


class ScriptedOllama:
    """Agent turns and critic turns, in order. The critic is recognised by its JSON schema request."""

    def __init__(self, agent_turns, critic_turns):
        self.agent_turns, self.critic_turns, self.critic_calls = list(agent_turns), list(critic_turns), 0

    async def chat(self, messages, model=None, tools=None, temperature=0.2, response_format=None, max_tokens=None, think=None):
        if isinstance(response_format, dict) and "verdict" in json.dumps(response_format):
            self.critic_calls += 1
            return {"content": json.dumps(self.critic_turns.pop(0))}
        return {"content": self.agent_turns.pop(0)}

    async def supports_vision(self, model):
        return False


def test_false_claim_is_sent_back_and_corrected():
    engine = Orchestrator()
    engine.ollama = ScriptedOllama(
        agent_turns=["A folder named 'vivek' has been successfully created on your desktop.",
                     "I could not create the folder: I have no tool for it in this job. Please allow the files tool."],
        critic_turns=[{"verdict": "revise", "problems": ["Claims the folder was created but no tool call confirms it."],
                       "fix": "Create it with the files tool (action mkdir) or say it was not done."},
                      {"verdict": "pass", "problems": [], "fix": ""}])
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


def test_a_review_that_broke_off_is_asked_for_once_more_and_shorter():
    asked = []

    class Model:
        async def chat(self, messages, **k):
            asked.append(messages[-1]["content"])
            return {"content": '{"parts": [' if len(asked) == 1 else '{"parts": [], "verdict": "revise", "problems": ["x"], "fix": "y"}'}

    got = asyncio.run(critic.review(Model(), "goal", "answer", [{"name": "t", "result": {"ok": True}}]))
    assert got["verdict"] == "revise" and "at most 8 parts" in asked[1]


def test_unverified_parts_are_flagged_after_retries():
    from agentoodle.orchestration import critic
    note = critic.unverified_note({"verdict": "revise", "parts": [
        {"part": "find 5 jobs", "evidence": "search results", "status": "done"},
        {"part": "save them to a file", "evidence": "none", "status": "not_done"}]})
    assert "save them to a file" in note and "find 5 jobs" not in note


def test_procedure_summary_keeps_reusable_steps_only():
    from agentoodle.orchestration.desktop_loop import procedure_summary
    text = procedure_summary("top stories on hacker news", [
        {"name": "web", "arguments": {"action": "fetch", "url": "https://news.ycombinator.com", "query": "secret words"}},
        {"name": "mcp__playwright__browser_snapshot", "arguments": {}}])
    assert '"url": "https://news.ycombinator.com"' in text and "secret words" not in text and "snapshot" not in text


# ---------------------------------------------------------------- work that is thinking over what others brought (2026-12-23)
class Reviewer:
    def __init__(self, **said):
        self.said, self.seen = {"parts": [], "verdict": "pass", "problems": [], "fix": "", **said}, []

    async def chat(self, messages, **k):
        self.seen.append(messages[-1]["content"])
        return {"content": json.dumps(self.said)}


def test_what_earlier_steps_brought_is_evidence_and_needs_no_tool():
    model = Reviewer()
    asyncio.run(critic.review(model, "shortlist the jobs", "GitLab fits.", [], handed={"checker": "1. GitLab, Bengaluru"}, has_tools=False))
    assert "1. GitLab, Bengaluru" in model.seen[0] and "EVIDENCE like a tool result" in model.seen[0] and "GIVEN NO TOOLS" in model.seen[0]
    back = critic.feedback({"problems": ["job 2 is missing"], "fix": ""}, 1, 2, has_tools=False)
    assert "job 2 is missing" in back and "Continue the work with your tools" not in back


def test_an_earlier_answer_that_holds_the_result_is_kept():
    versions = [("1. GitLab fits: Python, SQL", {"n": 1}), ("Let me check the file first.", {"n": 2})]
    pick = lambda **v: asyncio.run(critic.best_of(Reviewer(**{k: {"gives_result": x} for k, x in v.items()}), None, "shortlist", versions))  # noqa: E731
    assert pick(v0=True, v1=False) == (0, True)
    assert pick(v0=True, v1=True) == (1, True)                 # the corrected one
    assert pick(v0=False, v1=False) == (1, False)


def test_the_kept_answer_reaches_the_next_step():
    engine = Orchestrator()
    bad = {"verdict": "revise", "problems": ["no tool calls"], "fix": "x", "parts": [{"part": "shortlist", "evidence": "", "status": "not_done"}]}

    class Model(ScriptedOllama):
        async def chat(self, messages, response_format=None, **k):
            if isinstance(response_format, dict) and "gives_result" in json.dumps(response_format):
                return {"content": json.dumps({"v0": {"gives_result": True}, "v1": {"gives_result": False}, "v2": {"gives_result": False}})}
            return await super().chat(messages, response_format=response_format)

    engine.ollama = Model(["1. GitLab fits.", "Let me check.", "I will look at the file."], [bad, {**bad, "problems": ["nothing there"]}, bad])
    with SessionLocal() as db:
        agent, task = Agent(name="shortlister-x", role="analyst", system_prompt="Shortlist."), Task(prompt="shortlist the jobs", status="running", agent_ids=[])
        db.add_all([agent, task])
        db.commit()
        out = asyncio.run(engine._run_agent(db, task, agent, task.prompt, None))
    assert out["output"].startswith("1. GitLab fits.") and out["unverified"] and not out.get("no_result")


def test_only_what_happens_outside_the_answer_needs_a_call(monkeypatch):
    from agentoodle.llm import judge
    from agentoodle.orchestration import proof

    async def which(question, kinds, texts, *, client=None):
        return [{"keep the relevant ones": "answer", "send it": "outside"}.get(t) for t in texts]
    monkeypatch.setattr(judge, "which", which)
    assert asyncio.run(proof.outside_the_answer(None, ["keep the relevant ones", "send it", "not judged"])) == ["send it", "not judged"]


def test_what_others_do_is_no_fault_and_an_invented_link_is(monkeypatch):
    from agentoodle.llm import judge
    from agentoodle.orchestration import handoff

    async def which(question, kinds, texts, client=None):
        return [None if "others" not in kinds else "others" if "PDF" in t else "own" for t in texts]
    monkeypatch.setattr(judge, "which", which)
    seen = []

    class Client:
        async def chat(self, messages, **_):
            seen.append(messages[1]["content"])
            return {"content": json.dumps({"parts": [{"part": "Make the PDF", "evidence": "none", "status": "not_done"}], "verdict": "revise", "problems": ["There is no PDF"], "fix": "Make it"})}
    rows = [{"url": f"https://j.test/{i}", "title": f"Position number {i}", "text": "x" * 4000} for i in range(6)]
    handed = {"finder": "Found six." + handoff.written(rows, 60000)}
    run = lambda answer: asyncio.run(critic.review(Client(), "Choose the best", answer, [], part="Choose the best", handed=handed, has_tools=False, rest=["Writer: makes a PDF"]))  # noqa: E731
    assert run("Position number 5, https://j.test/5")["verdict"] == "pass"
    assert "Position number 5 | https://j.test/5" in seen[0] and "never a fault" in seen[0]
    out = run("Position number 5, https://j.test/5 and https://made.test/up")
    assert out["verdict"] == "revise" and "made.test/up" in out["problems"][0] and len(out["problems"]) == 1
