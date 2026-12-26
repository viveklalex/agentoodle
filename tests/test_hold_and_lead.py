"""A job can be held where it is and goes on from there; a helper can lead helpers of its own; the person can be asked in the middle (the owner's points 1, 2, 7 and 8 of 2026-12-26)."""
import asyncio
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentoodle import capacity
from agentoodle.core import loop, tools
from agentoodle.db import SessionLocal
from agentoodle.hitl import controller as hitl
from agentoodle.jobs import service as jobs
from agentoodle.main import app
from agentoodle.models import ApprovalRequest, Task
from agentoodle.worker import TaskWorker
from test_one_loop import Model, ask, go, last, task, world  # noqa: F401


def state(job, status, **more):
    with SessionLocal.begin() as db:
        t = db.get(Task, job)
        t.status = status
        for k, v in more.items():
            setattr(t, k, v)


def work(job, model, monkeypatch):
    """As the worker runs a job it has taken."""
    monkeypatch.setattr(loop, "OllamaClient", lambda: model)
    w = TaskWorker()
    state(job, "running", locked_by=w.worker_id, locked_at=datetime.now(timezone.utc))
    asyncio.run(w.run_claimed(job))


def hold(job, what="pause"):
    return TestClient(app).post(f"/api/v1/tasks/{job}/{what}")


def test_a_job_is_held_before_its_next_step_and_goes_on_from_there(world, monkeypatch):
    calls, answers = world
    job = ask("write two files")
    write = [("files", {"action": "write", "path": f"C:/{n}.txt", "content": n}) for n in "ab"]

    def first(args):
        if args["path"].endswith("a.txt"):
            assert hold(job).status_code == 200
        return {"ok": True}
    answers[tools.FILES] = first
    work(job, Model(write, "never said"), monkeypatch)
    assert task(job)[0] == "blocked" and [a["path"] for _, a in calls] == ["C:/a.txt"]
    with SessionLocal() as db:
        assert db.get(Task, job).locked_by is None
    assert hold(job).status_code == 409 and hold(job, "resume").json()["status"] == "queued"
    after = Model("Read again: fine.", "Both are written.", "Both are written.")
    work(job, after, monkeypatch)
    assert task(job)[0] == "completed" and [a["path"] for _, a in calls] == ["C:/a.txt", "C:/b.txt"]      # none twice, none left out
    assert not any("not known whether" in m for m in last(after))                                        # the second had not been begun


def test_one_that_is_resumed_before_it_was_let_go_simply_goes_on():
    with SessionLocal.begin() as db:
        db.add(t := Task(prompt="p", status="running", locked_by="w"))
        db.flush()
        assert jobs.pause(db, t) and t.status == "blocked" and jobs.resume(db, t) and t.status == "running"
        t.status, t.locked_by = "blocked", None
        assert jobs.resume(db, t) and t.status == "queued" and jobs.end(db, t) and t.status == "cancelled" and not jobs.pause(db, t)


def test_the_agent_can_hold_other_jobs_and_let_them_go_on(world):
    other = ask("something long")
    model = Model([("schedule", {"action": "jobs"})], [("schedule", {"action": "pause", "id": str(other)})], "Paused.")
    go(ask("pause the long one"), model)
    assert task(other)[0] == "blocked" and str(other) in last(model)[0]


def test_a_helper_leads_helpers_of_its_own_and_places_do_not_run_out(world, monkeypatch):
    monkeypatch.setattr(capacity, "parallel", lambda: 1)       # one place in all: it is given on while a leader waits
    shown = {}

    class Team(Model):
        async def chat(self, messages, model=None, tools=None, **k):
            asked, done = str(messages[1]["content"]), any(m["role"] == "tool" for m in messages)
            if messages[0]["content"].startswith(loop.READER):
                return {"content": "FAULTS: none"}
            shown[asked[:4]] = {t["function"]["name"] for t in tools or []}
            await asyncio.sleep(0)
            if asked.startswith(("boss", "lead")) and not done:
                part = "lead" if asked.startswith("boss") else "leaf"
                return {"content": "", "tool_calls": [{"function": {"name": "helpers", "arguments": {"tasks": [{"name": f"{part}{n}", "task": f"{part} {n} of {asked}", "leads": True} for n in range(3)]}}}]}
            return {"content": f"done: {asked}"}

    async def soon():
        with SessionLocal() as db:
            return await asyncio.wait_for(loop.execute(db, db.get(Task, job), client=Team()), 60)

    job = ask("boss")
    assert asyncio.run(soon())["final_output"].startswith("done: boss")
    assert "helpers" in shown["boss"] and "helpers" in shown["lead"] and "helpers" not in shown["leaf"] and "schedule" not in shown["lead"]


@pytest.mark.parametrize("status, modified, wanted", [("approved", None, '"answer": "yes"'), ("modified", {"show": "1. only read"}, "only read"), ("rejected", None, "did not say yes")])
def test_the_person_is_asked_in_the_middle_and_the_work_goes_on_from_what_they_said(world, monkeypatch, status, modified, wanted):
    seen = []

    async def answer(request_id, check_cancel, poll_seconds):
        with SessionLocal() as db:
            row = db.scalar(select(ApprovalRequest).where(ApprovalRequest.id == request_id))
            seen.append((row.request_type, row.payload["arguments"]))
        return hitl.Decision(status=status, modified=modified, reason=None, on_timeout="reject", request_id=str(request_id), extra={})
    monkeypatch.setattr(hitl, "_answer", answer)
    model = Model([("ask_first", {"show": "1. read 2. write", "question": "Fine?"})], "Good.", "Good.")
    go(ask("show me the plan first"), model)
    assert seen == [("hitl_tool", {"show": "1. read 2. write"})] and wanted in last(model)[0]


def test_a_window_is_read_in_one_step_and_a_picture_only_when_asked_for(world, monkeypatch):
    calls, answers = world
    there = [{"title": "Chat", "app_name": "Any.exe", "pid": 1, "window_id": 5, "is_on_screen": False}, {"title": "Other", "app_name": "x", "pid": 2, "window_id": 6}]
    answers["mcp__cua__list_windows"] = lambda a: {"ok": True, "structured_content": {"windows": there}}
    answers["mcp__cua__get_window_state"] = lambda a: {"ok": True, "structured_content": {"tree_markdown": '- [1] Text "see you at five" id=abc actions=[x]\n- (area 2) Pane'}, **({"images": [{"data": "aGk="}]} if a["include_screenshot"] else {})}
    lp = loop.Loop.__new__(loop.Loop)
    lp._small = lambda name, args: _later(answers[name](args), calls, name, args)
    read = lambda a: asyncio.run(loop.Loop._window_text(lp, a))  # noqa: E731
    got = read({"window": "any"})
    assert got["windows"] == [{"window": "Chat", "program": "Any.exe", "says": '- [1] Text "see you at five"'}] and "images" not in got
    assert read({"window": "any", "picture": True})["images"] and read({})["open_windows"][0] == "Chat (Any.exe), minimized" and read({"window": "zzz"})["ok"] is False
    assert not any("front" in n for n, _ in calls)


async def _later(result, calls, name, args):
    calls.append((name, args))
    return result


def test_there_is_one_way_to_read_a_window_and_a_plain_request_finds_it():
    spec = lambda n: tools._spec(n, n, {}, [])  # noqa: E731
    hand = tools.Hand([spec("mcp__cua__click"), *(spec(n) for n in tools.READ_BY_WINDOW_TEXT), spec(tools.FILES)])
    names = {t["function"]["name"] for t in hand.shown(None)}
    assert {"window_text", "screen_work"} <= names and "get_window_state" not in str(hand.shown(None))
    assert tools.WINDOW_TEXT in hand.closest("what does the window show", 12) and hand.real("window_text", {"window": "x"}) == ("window_text", {"window": "x"}, "")
