"""An agent goes on while it learns something new, always writes an answer, and a job without one is never called done."""
from __future__ import annotations

import asyncio
import json

import pytest

from agentoodle.db import SessionLocal
from agentoodle.llm import llamacpp
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.orchestration import engine as engine_mod
from agentoodle.orchestration.engine import Orchestrator
from agentoodle.orchestration.execution_manager import WorkflowFailed

HISTORY = [{"role": "user", "content": "What is in the folder?"},
           {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "files", "arguments": {"path": "C:/x"}}}]},
           {"role": "tool", "tool_name": "files", "content": '{"entries": ["a.txt"]}'}]


def test_a_call_without_tools_carries_no_tool_calls_but_all_of_their_results():
    body = llamacpp.to_openai({"messages": HISTORY, "options": {}})
    assert not any(m.get("tool_calls") or m["role"] == "tool" for m in body["messages"])
    assert 'files({"path": "C:/x"})' in body["messages"][-1]["content"] and "a.txt" in body["messages"][-1]["content"]
    tools = [{"type": "function", "function": {"name": "files", "description": "d", "parameters": {"type": "object", "properties": {}}}}]
    kept = llamacpp.to_openai({"messages": HISTORY, "options": {}, "tools": tools})
    assert [m["role"] for m in kept["messages"]] == ["user", "assistant", "tool"]


class Model:
    """Calls a tool `steps` times (each time another place, or always the same), then answers; `closing` answers without tools."""

    def __init__(self, steps, same=False, closing="From what I have: 7 files."):
        self.steps, self.same, self.closing, self.calls, self.asked = steps, same, closing, 0, []

    async def chat(self, messages, model=None, tools=None, response_format=None, **_):
        if isinstance(response_format, dict):
            return {"content": json.dumps({"verdict": "pass", "problems": [], "fix": ""})}
        self.asked = [m["content"] for m in messages if m["role"] == "user" and "You have taken" in str(m["content"])]
        if not tools:
            return {"content": self.closing}
        if self.calls >= self.steps:
            return {"content": "All 7 folders were read."}
        self.calls += 1
        return {"content": "", "tool_calls": [{"function": {"name": "look", "arguments": {"path": "x" if self.same else f"x{self.calls}"}}}]}

    async def supports_vision(self, model):
        return False


@pytest.fixture
def run(monkeypatch):
    async def execute(db, agent, name, arguments, task_id=None):
        return {"ok": True, "found": arguments["path"]}

    monkeypatch.setattr(engine_mod.tool_gateway, "available_for", lambda agent: [{"type": "function", "function": {"name": "look", "parameters": {}}}])
    monkeypatch.setattr(engine_mod.tool_gateway, "execute", execute)
    monkeypatch.setattr("agentoodle.hitl.controller.effective_tool_policy", lambda *a, **k: ("never", ""))

    def go(model, whole=False):
        o = Orchestrator()
        o.ollama = model
        with SessionLocal() as db:
            agent = Agent(name="looker", role="specialist", system_prompt="Look.", status="active")
            db.add(agent)
            db.flush()
            task = Task(prompt="Read all folders", status="running", agent_ids=[str(agent.id)])
            db.add(task)
            db.commit()
            out = asyncio.run(o.execute_task(db, task) if whole else o._run_agent(db, task, agent, task.prompt, None))
            closing = [e for e in db.query(ExecutionEvent).filter(ExecutionEvent.task_id == task.id) if (e.details or {}).get("closing")]
        return out, closing

    return go


def test_it_goes_on_past_the_first_steps_while_it_learns_and_is_asked_whether_it_has_enough(run):
    model = Model(steps=7)
    out, closing = run(model)
    assert model.calls == 7 and out["output"].startswith("All 7") and len(model.asked) == 1 and not closing


def test_steps_that_bring_nothing_new_end_in_an_answer(run):
    model = Model(steps=100, same=True)
    out, closing = run(model)
    assert model.calls == 5 and out["output"].startswith("From what I have") and closing


def test_a_job_in_which_nobody_answered_has_failed(run):
    with pytest.raises(WorkflowFailed) as e:
        run(Model(steps=100, same=True, closing=""), whole=True)
    assert e.value.retryable


def test_a_wrong_path_is_answered_with_where_the_thing_is(tmp_path):
    from agentoodle.mcp_servers import local_files

    (tmp_path / "repo" / "apps" / "api").mkdir(parents=True)
    (tmp_path / "repo" / "apps" / "api" / "main.py").write_text("x = 1")
    config = tmp_path / "scope.json"
    config.write_text(json.dumps({"mode": "folders", "folders": [{"path": str(tmp_path / "repo"), "write": False}, {"path": str(tmp_path / "gone" / "x"), "write": False}]}))
    got = local_files.tool_list_directory(str(tmp_path / "repo" / "api"), config=config)
    assert not got["ok"] and got["found_at"] == [str(tmp_path / "repo" / "apps" / "api")]
    assert "apps/" in local_files.tool_read_file(str(tmp_path / "repo" / "nothing.md"), config=config)["error"]
    outside = local_files.tool_list_directory(str(tmp_path / "gone" / "x" / "y"), config=config)
    assert "scope.json" not in outside["error"] and "found_at" not in outside       # nothing about folders that are not shared


def test_a_report_written_without_the_asked_block_keeps_its_findings():
    from agentoodle.cognition import delegation
    from agentoodle.cognition.models import Investigation

    prose = "# Report\nThe backup script has no test and the last dump is three months old. " * 5
    asked = []

    async def chat(role, messages, schema):
        asked.append(messages[1]["content"])
        return {"content": json.dumps({"summary": "Backups are old.", "findings": [
            {"title": "The last backup is three months old", "severity": 4, "evidence": "backups/", "recommendation": "Run one"}]})}

    with SessionLocal() as db:
        task = Task(prompt="look", status="completed", agent_ids=[], result={"final_output": prose + '```json\n{"follow_ups": [], "workflow": null}\n```'})
        db.add(task)
        db.flush()
        inv = Investigation(specialty="repository", title="Repo look", objective="Look at the backups", capability="read", status="running",
                            trigger_key="t-prose", task_id=str(task.id), scope={}, responsibilities=[])
        db.add(inv)
        db.commit()
        delegation.monitor(db)
        assert db.get(Investigation, inv.id).status == "running"                # not closed before somebody read it
        assert asyncio.run(delegation.read_reports(db, chat)) == 1 and asyncio.run(delegation.read_reports(db, chat)) == 0
        delegation.monitor(db)
        db.refresh(inv)
        assert inv.status == "done" and inv.findings[0]["severity"] == 4 and len(asked) == 1


def test_a_read_only_job_is_refused_a_change_at_once_and_nobody_is_asked(monkeypatch):
    from agentoodle.hitl import controller
    from agentoodle.tools import gateway

    asked = []

    async def ask(**k):
        asked.append(k)
        raise AssertionError("a person was asked")

    monkeypatch.setattr(controller, "request_and_wait", ask)
    with SessionLocal() as db:
        agent = Agent(name="reader", role="specialist", system_prompt="Read.", status="active")
        task = Task(prompt="Research it", status="running", agent_ids=[], trigger_json={"read_only": True})
        free = Task(prompt="Write it", status="running", agent_ids=[])
        db.add_all([agent, task, free])
        db.commit()
        change = {"title": "Report", "markdown": "# x"}
        assert gateway.refused_as_read_only(db, task.id, "document_write", change)
        assert not gateway.refused_as_read_only(db, free.id, "document_write", change)
        assert not gateway.refused_as_read_only(db, task.id, "web_fetch", {"url": "https://example.com"})
    assert not asked


def test_the_core_thinks_while_a_job_waits_for_the_person():
    from agentoodle.cognition.kernel import kernel
    from agentoodle.cognition.models import Cursor
    from agentoodle.models import ApprovalRequest

    with SessionLocal() as db:
        for t in db.query(Task).filter(Task.status == "running"):
            t.status = "completed"
        agent = Agent(name="asker", role="specialist", system_prompt="Ask.", status="active")
        task = Task(prompt="Needs a yes", status="running", agent_ids=[])
        db.add_all([agent, task])
        db.commit()
        c = Cursor(name="t-core", data={})
        assert not kernel._llm_ok(db, c)                      # it works: the model is its own
        db.add(ApprovalRequest(task_id=task.id, agent_id=agent.id, request_type="hitl_tool", resource_name="x", status="pending"))
        db.commit()
        assert kernel._llm_ok(db, c)
        task.status = "completed"
        db.commit()


def test_news_goes_on_only_when_it_touches_what_the_person_does():
    from agentoodle.overseer import significance

    known = ["Files worked on in agentoodle\\orchestration: engine.py", "They asked: How many orders are refunded?"]
    items = [{"title": "A trailer is out"}, {"title": "Agent engine 2.0 released"}, {"title": "A paper maker leaves the exchange"}]
    asked = []

    async def ask(system, user, schema):
        if "items" in schema["properties"]:
            return {"items": [{"n": 1, "touches": "their garden", "changes": "x"}, {"n": 2, "touches": "agentoodle\\orchestration", "changes": "A new engine"},
                              {"n": 3, "touches": "engine.py", "changes": "x"}, {"n": 9, "touches": "engine.py", "changes": "x"}]}
        asked.append(json.loads(user))
        return {"link": "same" if "Agent" in asked[-1]["NEWS"] else "none"}

    kept = asyncio.run(significance.touching(items, known, ask))
    assert [k["title"] for k in kept] == ["Agent engine 2.0 released"] and kept[0]["changes"] == "A new engine"
    assert [a["NEWS"] for a in asked] == ["Agent engine 2.0 released", "A paper maker leaves the exchange"]      # invented links are not even asked about
    assert asyncio.run(significance.touching(items, [], ask)) == []

    async def silent(*a):
        return None
    assert asyncio.run(significance.touching(items, known, silent)) == []                                        # no judgement, no noise


def test_two_lessons_of_one_kind_in_one_round_make_one_skill():
    from agentoodle.models import Skill
    from agentoodle.overseer.learning import write_learned_skill

    with SessionLocal() as db:
        write_learned_skill(db, "odd job", lesson="Look first.")
        write_learned_skill(db, "Odd Job", lesson="Look twice.")
        db.commit()
        assert [s.instructions.endswith("Look twice.") for s in db.query(Skill).filter(Skill.name == "learned-odd-job")] == [True]


def test_a_credential_in_a_report_is_not_kept():
    from agentoodle.cognition.scrub import scrub, scrub_all

    fake = "ab12" * 8
    out = scrub_all({"findings": [{"title": "Key in the source", "evidence": f"index.js has const KEY = '{fake}'; {fake} is used twice"}], "n": 3})
    assert fake not in str(out) and out["findings"][0]["evidence"].startswith("index.js has const KEY = '[REDACTED]") and out["n"] == 3
    plain = "The key is the order number; token = next_token(line); primary_key = customer_id_of_the_order"
    assert scrub(plain) == plain


def test_no_memory_holds_a_credential():
    from agentoodle.memory.manager import memory_manager

    fake = "cd34" * 8
    with SessionLocal() as db:
        node = memory_manager.remember_shared(db, "credential check", {"answer": [f"API_KEY = '{fake}'"]})
        db.commit()
        db.refresh(node)
        assert fake not in str(node.content) and "[REDACTED]" in str(node.content)


def test_a_json_reply_that_did_not_fit_is_asked_for_once_more_with_room(monkeypatch):
    from agentoodle.llm.ollama import OllamaClient

    asked = []

    async def once(self, messages, model, tools, temperature, response_format, max_tokens, *rest):
        asked.append(max_tokens)
        whole = max_tokens >= 2400
        return {"content": '{"verdict": "pass"}' if whole else '{"verdict": "pa', "_done_reason": "stop" if whole else "length",
                "_telemetry": {"completion_tokens": 10}}

    monkeypatch.setattr(OllamaClient, "_chat_once", once)
    r = asyncio.run(OllamaClient().chat([{"role": "user", "content": "x"}], response_format="json", max_tokens=600))
    assert json.loads(r["content"]) == {"verdict": "pass"} and asked == [600, 2400] and r["_telemetry"]["completion_tokens"] == 20

    async def never(self, *a):
        asked.append("again")
        return {"content": '{"a": ', "_done_reason": "length", "_telemetry": {}}

    asked.clear()
    monkeypatch.setattr(OllamaClient, "_chat_once", never)
    asyncio.run(OllamaClient().chat([{"role": "user", "content": "x"}], response_format="json", max_tokens=600))
    assert asked == ["again", "again"]                                          # one more try, never a loop


def test_how_much_an_agent_reads_follows_its_model(monkeypatch):
    from agentoodle.llm import context
    from agentoodle.tools.gateway import tool_gateway

    monkeypatch.setattr(context, "window", lambda model: (65536, True) if model == "big" else (8192, False))
    text = "x" * 20_000
    assert tool_gateway._clip({"content": [text]}, "big")["content"] == [text]
    small = tool_gateway._clip({"content": [text]}, "small")["content"][0]
    assert small.startswith("x" * 6000) and "14000 more characters exist" in small and "again" in small

    talk = [{"role": "user", "content": "q"}] + [{"role": "user", "content": "y" * 15_000} for _ in range(8)]
    assert context.fit(talk, 65536, local=False) == talk                        # 120,000 characters fit this model
    assert sum(len(m["content"]) for m in context.fit(talk, 65536, local=True)) < 60_000    # the local server takes no more
