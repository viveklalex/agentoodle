"""A desktop job that a restart cut off goes on where it was, and does nothing twice."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from agentoodle.orchestration import desktop_loop as dl
from test_desktop_loop import FakeDesktop
import pytest
from agentoodle.llm.ollama import ModelAway


def _run(kind, tools, script, proof, kept=None, cut_at=None):
    """-> (result or None when cut off, what was kept last, what the model was told)"""
    script, told, saved = iter(script), [], []

    async def chat(messages, json_mode=False, schema=None, think=False):
        first, last = messages[0]["content"], messages[-1]["content"]
        if schema is dl.READER_SCHEMA:
            return {"content": json.dumps({"done": proof in last, "missing": "" if proof in last else "not there"})}
        if schema is dl.PLACE_SCHEMA:
            return {"content": json.dumps({"request_names_it": True})}
        told.append(last)
        return {"content": json.dumps(next(script))}

    async def read(_images):
        return None

    real = tools.execute

    async def execute(db, agent, name, args, task_id=None):
        got = await real(db, agent, name, args)
        if cut_at and name.endswith(cut_at):
            raise asyncio.CancelledError                       # it was done, but nobody heard of it any more
        return got

    loop = kind(SimpleNamespace(execute=execute), None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.keep = lambda state: saved.append(json.dumps(state))
    try:
        out = asyncio.run(loop.run("do it on search.test", "", kept))
    except asyncio.CancelledError:
        out = None
    return out, json.loads(saved[-1]), told


def test_the_desktop_goes_on_and_is_told_what_was_running():
    desk = FakeDesktop()
    out, kept, _ = _run(dl.DesktopLoop, desk, [{"action": "launch_app", "args": {"name": "Notes"}}, {"action": "type", "args": {"text": "Hello there"}}], "never", cut_at="type_text")
    assert out is None and "Hello there" in kept["doing"] and any(a.startswith("launch_app") for a in kept["actions"])
    out, _, told = _run(dl.DesktopLoop, desk, [{"action": "done", "args": {"summary": "x"}}], 'value="Hello there"', kept=kept)
    assert out["verified"] and "Hello there" in told[0] and "look first" in told[0]
    assert [c for c, _ in desk.calls].count("type_text") == 1 and [c for c, _ in desk.calls].count("launch_app") == 1


def test_the_state_survives_json_and_stays_small():
    loop = dl.DesktopLoop(None, None, None, None, None, None, None, None)
    loop.numbers, loop.theirs, loop.wrote, loop.own_place, loop.failed = {9: 0}, {9}, {4}, {4: "Doc"}, {"k": (2, "why")}
    loop.used = [{"name": "x", "arguments": {}, "result": {"ok": True, "structured_content": {"tree_markdown": "y" * 90000}}}] * 50
    text = json.dumps(loop.state(messages=[]))
    again = dl.DesktopLoop(None, None, None, None, None, None, None, None)
    again.restore(json.loads(text))
    assert len(text) < 40000 and all(getattr(again, k) == getattr(loop, k) for k in loop.KEEP) and len(again.used) == 50


@pytest.mark.parametrize("cut", [asyncio.CancelledError, ModelAway])       # the platform was restarted, or the model service was away (2026-12-25)
def test_the_engine_hands_a_cut_off_loop_its_state(monkeypatch, cut):

    from agentoodle.db import SessionLocal
    from agentoodle.models import Agent
    from agentoodle.orchestration.engine import orchestrator
    from agentoodle.services.agents import seed_default_agents
    from test_worker_restart import _task

    got = []

    class Loop(dl.DesktopLoop):
        async def run(self, goal, context, kept=None):
            got.append(kept)
            if kept is None:
                self.actions.append("click {} → CONFIRMED")
                self.keep(self.state(messages=[], step=3))
                raise cut("away")
            return {"verified": True, "output": "done", "tools_used": []}

    monkeypatch.setattr(dl, "DesktopLoop", Loop)
    monkeypatch.setattr(dl, "wants", lambda _a: True)
    with SessionLocal() as db:
        seed_default_agents(db)
        db.commit()
        agent_id = db.query(Agent.id).filter(Agent.is_system.is_(True)).scalar()
    task_id = _task(status="running")

    async def go():
        from agentoodle.models import Task

        with SessionLocal() as db:
            return await orchestrator._run_agent(db, db.get(Task, task_id), db.get(Agent, agent_id), "do it", None, step="a")

    with pytest.raises(cut):
        asyncio.run(go())
    assert "done" in asyncio.run(go())["output"] and got[0] is None and got[1]["step"] == 3 and got[1]["actions"]
    with pytest.raises(cut):
        asyncio.run(go())
    assert got[2] is None                                        # it ended: the next run begins anew


@pytest.mark.parametrize("refused", [False, True])
def test_who_gets_nowhere_on_the_screen_goes_on_with_other_tools_unless_it_was_refused(monkeypatch, refused):
    from agentoodle.db import SessionLocal
    from agentoodle.models import Agent, Task
    from agentoodle.orchestration import reviewer
    from agentoodle.orchestration.engine import orchestrator
    from agentoodle.orchestration.execution_manager import ToolsFailed
    from agentoodle.services.agents import seed_default_agents
    from agentoodle.tools.gateway import tool_gateway
    from test_worker_restart import _task

    screens, talks, ran = [], [], []

    class Loop(dl.DesktopLoop):
        async def run(self, goal, context, kept=None):
            screens.append(goal)
            self.actions.append("key {\"key\": \"end\"} → nothing to be seen")
            return {"verified": False, "output": "Stopped: the window cannot be read.",
                    "tools_used": [{"name": dl.CUA + "press_key", "arguments": {}, "result": {"ok": False, "blocked_by": "overseer"} if refused else {"ok": True}}]}

    async def chat(messages, tools=None, **_):
        talks.append(([m["content"] for m in messages], [t["function"]["name"] for t in tools or []]))
        call = {1: dl.CUA + "press_key", 2: "request_tool", 3: "work_memory_search"}.get(len(talks))
        return {"content": "" if call else "Done with a file instead.", "tool_calls": [{"function": {"name": call, "arguments": {"tool": dl.CUA + "press_key", "need": "keys"} if call == "request_tool" else {"query": "x"}}}] if call else []}

    async def fine(*_a, **_k):
        return {"verdict": "pass", "problems": [], "fix": "", "parts": []}

    async def execute(_db, _agent, name, _args, task_id=None):
        ran.append(name)
        return {"ok": True, "found": []}

    monkeypatch.setattr(dl, "DesktopLoop", Loop)
    monkeypatch.setattr(dl, "wants", lambda _a: True)
    monkeypatch.setattr(orchestrator.ollama, "chat", chat)
    monkeypatch.setattr(reviewer, "review", fine)
    monkeypatch.setattr(tool_gateway, "execute", execute)
    monkeypatch.setattr("agentoodle.hitl.controller.effective_tool_policy", lambda *a: ("never", ""))
    with SessionLocal() as db:
        seed_default_agents(db)
        db.commit()
        agent_id = db.query(Agent.id).filter(Agent.is_system.is_(True)).scalar()
        task = db.get(Task, _task(status="running"))
        go = lambda: asyncio.run(orchestrator._run_agent(db, task, db.get(Agent, agent_id), "do it", None, step="a"))  # noqa: E731
        if refused:
            with pytest.raises(ToolsFailed):
                go()
            assert not talks
            return
        assert "file instead" in go()["output"]
    first, tools = talks[0]
    assert "nothing to be seen" in first[-1] and "cannot be read" in first[-1] and not any(t.startswith(dl.CUA) for t in tools)
    assert len(screens) == 1 and ran == ["work_memory_search"], ran                        # a screen tool called all the same is not run
    assert "Use another way" in talks[2][0][-1] and "already have" not in talks[2][0][-1]    # nor is it said to be there when asked for


def test_only_a_program_that_shows_nothing_but_the_jobs_own_windows_may_be_closed():
    there = [{"pid": 5, "window_id": 1, "title": "test book"}, {"pid": 6, "window_id": 3, "title": "mine"}]

    async def look():
        return {"structured_content": {"windows": there}}

    ours = lambda pid: asyncio.run(dl.holds_only(look, pid, [1]))  # noqa: E731
    assert ours(5) and ours("5") and not ours(6) and not ours(7) and not ours(None)
    there.append({"pid": 5, "window_id": 2, "title": "a book the person opened meanwhile"})
    assert not ours(5)
    assert dl.acts(dl.CUA + "click") and not dl.acts(dl.CUA + "list_windows") and not dl.acts("web")
