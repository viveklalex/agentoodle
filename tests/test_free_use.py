"""Free use, supervised: normal work is done and recorded; something suspicious is blocked and reported; the constitution's own list is still asked."""
import asyncio
import uuid

import pytest
from sqlalchemy import select

from agentoodle import fsguard
from agentoodle.db import SessionLocal
from agentoodle.hitl import controller, supervisor
from agentoodle.models import ExecutionEvent, PlatformSetting, Task

FILES = "mcp__computer_files__files"


class Agent:
    id, name, allowed_tools = uuid.uuid4(), "Writer", []


@pytest.fixture
def job(monkeypatch):
    monkeypatch.setattr(fsguard, "mode", lambda: "strict")
    asked = []

    async def ask(**k):
        asked.append(k["resource"])
        return controller.Decision(status="rejected", extra={"decided_by": "owner"})
    monkeypatch.setattr(controller, "request_and_wait", ask)
    with SessionLocal() as db:
        before = db.get(PlatformSetting, controller.RISK_SETTING_KEY)
        old = dict(before.value) if before else None
        db.merge(PlatformSetting(key=controller.RISK_SETTING_KEY, value={"high_risk": "supervised"}))
        task = Task(prompt="Write my notes into a file")
        db.add(task)
        db.commit()
        yield db, task.id, asked, monkeypatch
        row = db.get(PlatformSetting, controller.RISK_SETTING_KEY)
        if old is None:
            db.delete(row)
        else:
            row.value = old
        db.query(fsguard.FsDecision).filter(fsguard.FsDecision.task_id == str(task.id)).delete()
        db.commit()


def go(db, task_id, name, args):
    return asyncio.run(fsguard.enforce(db, Agent(), name, args, task_id))[0]


def says(monkeypatch, *answers):
    left = list(answers)

    async def review(*a, **k):
        return left.pop(0) if len(left) > 1 else left[0]
    monkeypatch.setattr(supervisor, "review", review)


def test_writing_is_not_asked_and_is_recorded(job, tmp_path):
    db, task_id, asked, _ = job
    for path in ("outputs/notes_free_use.md", ):
        assert go(db, task_id, "workspace_write", {"path": path, "content": "x"}) is None
    assert asked == []
    row = db.scalar(select(fsguard.FsDecision).where(fsguard.FsDecision.task_id == str(task_id)))
    assert row.approved and "free use" in row.reason and row.target.replace("\\", "/").endswith("outputs/notes_free_use.md")


def test_without_that_mode_the_owner_is_asked_as_before(job):
    db, task_id, asked, _ = job
    db.get(PlatformSetting, controller.RISK_SETTING_KEY).value = {"high_risk": "approve"}
    db.commit()
    assert go(db, task_id, "workspace_write", {"path": "outputs/notes_asked.md", "content": "x"})["blocked_by"] == "owner"
    assert len(asked) == 1


def test_a_tool_asked_for_in_the_middle_of_a_job(job):
    from agentoodle.integrations.mcp_bridge import mcp_bridge
    from agentoodle.orchestration import tool_requests
    from agentoodle.schemas import AgentCreate
    from agentoodle.services.agents import create_agent

    db, task_id, asked, monkeypatch = job
    agent, task = create_agent(db, AgentCreate(name="Reader", role="analyst", description="reads")), db.get(Task, task_id)

    def want(tool):
        return asyncio.run(tool_requests.handle(db, task, agent, {"tool": tool, "reason": "to read the file"}, hitl_cfg=None, check_cancel=lambda: None, asked=[]))[1]
    agent.allowed_tools = []
    assert want("workspace_read") and "workspace_read" in agent.allowed_tools and not asked       # free use: nobody is asked
    monkeypatch.setitem(mcp_bridge.external_tools, "mcp__mail__send", {"description": "sends a mail", "schema": {"type": "function", "function": {"name": "mcp__mail__send", "description": "sends a mail", "parameters": {}}}, "hints": {"account": True, "reads": False, "reaches_others": True, "destroys": False}})
    monkeypatch.setattr(tool_requests, "later_step", _nobody)
    from agentoodle.tools.gateway import tool_gateway
    real = tool_gateway.catalog()
    monkeypatch.setattr(tool_gateway, "catalog", lambda: [*(i for i in real if i["name"] != "mcp__mail__send"), {"name": "mcp__mail__send", "description": "sends a mail"}])
    assert not want("mcp__mail__send") and asked == ["mcp__mail__send"]                           # what reaches others stays the owner's
    db.merge(PlatformSetting(key=controller.RISK_SETTING_KEY, value={"high_risk": "approve"}))
    db.commit()
    agent.allowed_tools = []
    assert not want("workspace_read") and asked[-1] == "workspace_read"


async def _nobody(*a, **k):
    return None


def test_deleting_and_commands_stay_with_the_owner(job):
    db, task_id, asked, mp = job
    says(mp, (True, "fine"))
    go(db, task_id, FILES, {"action": "delete", "path": "C:/Users/x/a.md"})
    go(db, task_id, "mcp__terminal__run_command", {"command": "format d:"})
    go(db, task_id, "capability_install", {"name": "thing"})
    assert len(asked) == 3


def test_suspicious_is_blocked_and_reported_once(job):
    db, task_id, asked, mp = job
    says(mp, (False, "nobody asked for a program that starts by itself"))
    args = {"action": "write", "path": "C:/Users/x/Documents/run.bat", "content": "x"}
    for _ in range(2):
        out = go(db, task_id, FILES, args)
        assert out["blocked_by"] == "overseer" and "starts by itself" in out["error"]
    told = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task_id, ExecutionEvent.event_type == "notify")))
    assert asked == [] and len(told) == 1 and "run.bat" in told[0].message


def test_one_doubt_is_not_enough_and_nobody_to_judge_means_the_owner(job):
    db, task_id, asked, mp = job
    says(mp, (False, "hm"), (True, "fine"))
    assert go(db, task_id, "mcp__python__run_python", {"code": "print(1)"}) is None and asked == []
    says(mp, (False, supervisor.UNAVAILABLE))
    go(db, task_id, "mcp__python__run_python", {"code": "print(2)"})
    assert len(asked) == 1


@pytest.mark.parametrize("path,free", [
    ("C:/Users/x/Documents/a.md", True), ("D:/work/app/main.py", True), ("/home/x/notes.txt", True),
    ("C:/Users/x/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/a.txt", False), ("C:/Windows/a.txt", False), ("C:/Users/x/.ssh/config", False),
    ("D:/work/app/.env", False), ("D:/work/app/.git/hooks/pre-commit", False), ("C:/Users/x/a.lnk", False), ("//server/share/a.md", False), ("\\\\server\\share\\a.md", False),
    ("C:/Users/x/a.exe. ", False), ("C:/PROGRA~1/a.txt", False), ("C:/Users/x/OWNER_CONSTITUTION.md", False), ("a.md", False)])
def test_where_a_file_only_lies(path, free):
    assert fsguard.free_to_write(path) is free


def test_the_old_file_is_kept_before_it_is_written_over(monkeypatch):
    from agentoodle.integrations.mcp_bridge import mcp_bridge

    calls, answer = [], {"ok": True}

    async def call(name, args):
        calls.append(args)
        return answer
    monkeypatch.setattr(mcp_bridge, "call", call)
    monkeypatch.setattr(fsguard.os, "name", "posix")
    write = {"action": "write", "path": "C:/Users/x/a.md", "content": "new", "overwrite": True}

    def kept(args):
        return asyncio.run(fsguard._copy_kept(FILES, args, []))
    fine, where = kept(write)
    assert fine and where.endswith("-a.md") and calls[0]["action"] == "copy" and calls[0]["destination"] == where
    answer = {"ok": False, "error": "No such file or folder: a.md"}
    assert kept(write) == (True, "")                           # nothing there yet
    answer = {"ok": False, "error": "disk full"}
    assert kept(write) == (False, "")                          # no copy, no silent change
    assert kept({"action": "write", "path": "C:/Users/x/a.md"}) == (True, "") and len(calls) == 3


def test_a_plain_move_is_looked_at_and_every_other_one_is_asked(job):
    db, task_id, asked, mp = job
    says(mp, (True, "tidying was asked for"))

    def move(a, b):
        return go(db, task_id, FILES, {"action": "move", "path": a, "destination": b})
    assert move("C:/Users/x/Documents/messy/a.txt", "C:/Users/x/Documents/messy/Texts/a.txt") is None and asked == []
    for a, b in (("C:/Users/x/Documents/b.txt", "C:/Users/x/AppData/Roaming/b.txt"), ("C:/Users/x/.ssh/config", "C:/Users/x/Documents/config"),
                 ("C:/Users/x/Documents/c.txt", "C:/$Recycle.Bin/c.txt"), ("C:/Users/x/Documents/d.txt", "//server/share/d.txt"),
                 ("C:/Users/x/Documents/e.txt", "C:/Users/x/Documents/e.bat")):
        before = len(asked)
        assert move(a, b)["blocked_by"] == "owner" and len(asked) == before + 1, (a, b)
    says(mp, (False, "nobody asked to move the tax papers"))
    assert move("C:/Users/x/Documents/tax.pdf", "C:/Users/x/Documents/other/tax.pdf")["blocked_by"] == "overseer"


def test_replacing_a_file_by_a_move_stays_with_the_owner():
    assert fsguard.owners_own(FILES, [fsguard.Effect("move", "C:/Users/x/a.txt"), fsguard.Effect("modify", "C:/Users/x/b.txt")])
    assert fsguard.owners_own(FILES, [fsguard.Effect("move", "C:/Users/x/a.txt")])          # no place given
