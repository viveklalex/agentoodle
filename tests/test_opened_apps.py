"""What a job opened is closed when the job is over, and what was open before is not touched (the owner, 2026-12-31)."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle import worker as worker_module
from agentoodle.core import gate, opened, tools
from agentoodle.db import SessionLocal
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.mcp_servers import apps
from agentoodle.models import Agent, Task
from agentoodle.services.execution_events import add_execution_event
from agentoodle.worker import TaskWorker
from test_behind import _closing, pc  # noqa: F401 - the same small desk

LETTER = {"window_id": 1, "pid": 1, "title": "Letter", "app_name": "winword.exe"}
SUMS = {"window_id": 2, "pid": 2, "title": "Calculator", "app_name": "ApplicationFrameHost.exe"}
LAUNCH = {"actions": [{"action": "launch_app", "name": "Calculator"}]}


class Computer:
    """The windows of a computer, and a model that says of each place whether it can go."""
    def __init__(self, *there):
        self.there, self.closed, self.asked, self.keeps, self.stubborn = list(there), [], [], (), ()

    async def call(self, name, args):
        if name == opened.LIST:
            return {"ok": True, "structured_content": {"windows": [dict(w) for w in self.there]}}
        assert name == opened.CLOSE
        if args["window_id"] in self.stubborn:
            return {"ok": True, "structured_content": {"ok": False, "error": "It is still open: something is not saved."}}
        self.closed.append(args["window_id"])
        self.there = [w for w in self.there if w["window_id"] != args["window_id"]]
        return {"ok": True, "structured_content": {"ok": True}}

    async def chat(self, messages, **_):
        said = json.loads(messages[1]["content"])
        self.asked.append(said)
        return {"content": json.dumps({"places": [{"n": p["n"], "why": "seen", "close": p["title"] not in self.keeps, "front_asked_with": ""} for p in said["PLACES"]]})}


@pytest.fixture
def pc2(monkeypatch):
    computer = Computer(LETTER)
    monkeypatch.setattr(mcp_bridge, "call", computer.call)
    monkeypatch.setitem(mcp_bridge.external_tools, opened.CLOSE, {"schema": {}, "server": "computer_files"})
    monkeypatch.setattr(opened, "LOOK_EVERY", 0.01)
    monkeypatch.setattr(opened, "COMING", 0.3)
    return computer


def _job(prompt="What is 48 times 27? Use the calculator."):
    with SessionLocal() as db:
        agent = Agent(name="Agentoodle", role="main", system_prompt="help", is_system=True, status="active", model_name="m")
        db.add(agent)
        db.flush()
        task = Task(prompt=prompt, agent_ids=[str(agent.id)], status="completed", result={"final_output": "1,296"})
        db.add(task)
        db.commit()
        return task.id, agent.id


def test_the_program_a_job_opened_is_closed_and_the_persons_own_is_not(pc2):
    task, agent = _job()

    async def run():
        before = await opened.windows()
        pc2.there.append(SUMS)
        await opened.note(task, agent, opened.opens("mcp__cua__execute_batch", LAUNCH), before, {"ok": True})
        return await opened.put_away(task, pc2)
    became = asyncio.run(run())
    assert pc2.closed == [2] and pc2.there == [LETTER] and became == [{"title": "Calculator", "closed": True, "why": "seen"}]
    place, = pc2.asked[0]["PLACES"]
    assert "Calculator" in place["opened_with"] and pc2.asked[0]["THE PERSON ASKED"].startswith("What is 48") and pc2.asked[0]["HOW_IT_ENDED"]["answer"] == "1,296"
    assert asyncio.run(opened.put_away(task, pc2)) == [] and len(pc2.asked) == 1                 # looked at once


def test_a_program_that_was_open_stays_and_nobody_is_asked(pc2):
    task, agent = _job()
    pc2.there.append(SUMS)

    async def run():
        before = await opened.windows()
        await opened.note(task, agent, "Calculator", before, {"ok": True, "ready_window": {"window_id": 2}})       # the step names the window that was there
        await opened.note(task, agent, "Calculator", before, {"ok": True})                                          # or nothing new comes
        return await opened.put_away(task, pc2)
    assert asyncio.run(run()) == [] and not pc2.closed and not pc2.asked


def test_what_the_person_wanted_open_or_has_not_saved_stays(pc2):
    task, agent = _job("Open the calculator")

    async def run():
        before = await opened.windows()
        pc2.there += [SUMS, {"window_id": 3, "pid": 3, "title": "*Notes", "app_name": "notepad.exe"}]
        for asked, one in (("Calculator", 2), ("Notepad", 3)):
            await opened.note(task, agent, asked, before, {"ok": True, "ready_window": {"window_id": one}})
        pc2.keeps, pc2.stubborn = ("Calculator",), (3,)
        return await opened.put_away(task, pc2)
    became = sorted(asyncio.run(run()), key=lambda b: b["title"] != "Calculator")               # two notes of the same moment come in any order
    assert not pc2.closed and [b["closed"] for b in became] == [False, False] and "not saved" in became[1]["why"]


def test_a_window_that_comes_late_or_after_a_first_picture_counts_too(pc2):
    task, agent = _job()

    async def run():
        before = await opened.windows()
        await opened.note(task, agent, "Excel", before, {"ok": True})
        await asyncio.sleep(0.03)
        pc2.there.append({"window_id": 5, "pid": 7, "title": "Starting", "app_name": "excel.exe"})
        await asyncio.sleep(0.05)
        pc2.there[-1:] = [{"window_id": 6, "pid": 7, "title": "Book1", "app_name": "excel.exe"}, {"window_id": 8, "pid": 9, "title": "Mail", "app_name": "mail.exe"}]
        return await opened.put_away(task, pc2)
    asyncio.run(run())
    assert pc2.closed == [6]                               # the mail the person opened meanwhile is not the job's


def test_when_nobody_knows_whose_a_window_is_it_stays(pc2):
    task, agent = _job()

    async def run():
        before = await opened.windows()
        pc2.there += [SUMS, {"window_id": 9, "pid": 9, "title": "News", "app_name": "chrome.exe"}]
        await opened.note(task, agent, "calc", before, {"ok": True})
        return await opened.put_away(task, pc2)
    assert asyncio.run(run()) == [] and not pc2.closed and not pc2.asked


def test_a_number_windows_gave_to_something_else_is_left_alone(pc2):
    task, agent = _job()

    async def run():
        before = await opened.windows()
        pc2.there.append(SUMS)
        await opened.note(task, agent, "Calculator", before, {"ok": True})
        pc2.there[-1] = {**SUMS, "pid": 99, "title": "Bank"}
        return await opened.put_away(task, pc2)
    assert asyncio.run(run()) == [] and not pc2.closed


def test_only_steps_that_open_something_look_at_the_windows():
    assert opened.opens("mcp__computer_files__open_app", {"name": "Paint"}) and opened.opens("mcp__cua__launch_app", {"name": "Paint"}) and opened.opens("mcp__computer_files__files", {"action": "open", "path": "C:/a.xlsx"})
    assert not opened.opens("mcp__cua__execute_batch", {"actions": [{"action": "click", "x": 1, "y": 2}]}) and not opened.opens("mcp__computer_files__files", {"action": "read", "path": "C:/a.xlsx"}) and not opened.opens("web", {})


def test_the_gate_writes_down_what_a_step_opened(pc2, monkeypatch):
    task, agent = _job()

    async def execute(db, who, name, args, task_id=None):
        pc2.there.append(SUMS)
        return {"ok": True}
    monkeypatch.setattr(gate.tool_gateway, "execute", execute)
    with SessionLocal() as db:
        asyncio.run(gate._run(db, db.get(Task, task), db.get(Agent, agent), None, "mcp__computer_files__open_app", {"name": "Calculator"}, None, None, None))
    (o,), _ = opened._record(task)
    assert (o["window_id"], o["title"], o["before"]) == (2, "Calculator", [1])


@pytest.mark.parametrize("ending,times", [("completed", 1), ("cancelled", 1), ("queued", 0)])
def test_the_worker_puts_away_when_a_job_has_ended_and_not_when_it_goes_on(monkeypatch, ending, times):
    left = []
    monkeypatch.setattr(opened, "leave", left.append)

    async def execute(db, task):
        task.status = ending
        db.commit()
    monkeypatch.setattr(worker_module, "execute", execute)
    with SessionLocal() as db:
        db.add(Task(prompt="work", agent_ids=[], status="queued", max_attempts=3))
        db.commit()
    w = TaskWorker()
    job = w.claim_one()
    asyncio.run(w.run_claimed(job))
    assert left == [job] * times


def test_one_window_is_closed_and_the_others_of_that_program_stay(pc, monkeypatch):
    desk, _ = pc
    asked = _closing(desk, monkeypatch, asks=(3,))
    assert apps.close_window(2, 2)["closed"] == ["One - Brave"] and asked == [(2, 0x10)] and [w["handle"] for w in desk.all] == [1, 3, 4]
    assert apps.close_window(3, 77)["closed"] == [] and len(asked) == 1                          # the number belongs to something else now
    said = apps.close_window(3)
    assert said["ok"] is False and said["still_open"] == ["Two"] and "not saved" in said["error"]


def test_closing_a_window_by_its_number_is_the_platforms_own():
    spec = {"type": "function", "function": {"name": opened.CLOSE, "description": "x", "parameters": {"type": "object", "properties": {}}}}
    assert not tools.Hand([spec]).groups


def test_screen_act_opens_a_program_and_brings_what_stands_in_it(monkeypatch):
    """The tool did not say how a program is opened: an agent guessed twice, half a minute each, before the calculator was there (2026-12-31)."""
    from agentoodle.core import loop

    assert "open_app" in tools.SCREEN_ACT["function"]["parameters"]["properties"]["action"]["enum"] and "open_app" in tools.SCREEN_ACT["function"]["description"] and 'action="open_app"' in loop.HOW
    monkeypatch.setitem(mcp_bridge.external_tools, opened.screen.OPENER, {"schema": {}, "server": "computer_files"})
    agent, calls, there = loop.Loop.__new__(loop.Loop), [], [LETTER]
    agent.screen_win_cache, agent.recalled_scopes = {}, {"app:applicationframehost.exe", "x"}

    async def small(name, args):
        calls.append((name, args))
        if name == opened.screen.OPENER:
            there.append(SUMS)
            return {"ok": True, "structured_content": {"ok": True, "window": {"window_id": 2}}}
        if name.endswith("list_windows"):
            return {"ok": True, "structured_content": {"windows": there}}
        return {"ok": True, "structured_content": {"tree_markdown": '- Button "Seven" @10,20'}}
    agent._small = small
    lost = asyncio.run(agent._screen_act({"action": "window_state", "window": "Calculator"}))
    assert lost["ok"] is False and "open_app" in lost["error"]
    said = asyncio.run(agent._screen_act({"action": "open_app", "name": "Calculator"}))
    assert said["ok"] and said["window_state"]["window_id"] == 2 and "Seven" in str(said["window_state"]["controls"])
    assert (opened.screen.OPENER, {"name": "Calculator"}) in calls


@pytest.mark.parametrize("late", [False, True])
def test_only_the_window_the_step_named_is_its_own(pc2, late):
    """A browser window that came in the same moment had been written down with the calculator, because that one was not in the list at the first look (2026-12-31)."""
    task, agent = _job()
    other = {"window_id": 9, "pid": 9, "title": "News", "app_name": "chrome.exe"}

    async def run():
        before = await opened.windows()
        pc2.there += [other] if late else [other, SUMS]
        await opened.note(task, agent, "Calculator", before, {"ok": True, "content": [json.dumps({"ok": True, "window": {"window_id": 2, "pid": 2}})], "structured_content": None})
        if late:
            await asyncio.sleep(0.03)
            pc2.there.append(SUMS)
        return await opened.put_away(task, pc2)
    assert [b["title"] for b in asyncio.run(run())] == ["Calculator"] and pc2.closed == [2] and other in pc2.there
