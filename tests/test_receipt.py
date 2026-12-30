"""What stands behind an answer, and the way back (receipt.py, cognition/undo.py)."""
import asyncio
import json
import uuid

import pytest

from agentoodle import fsguard, receipt
from agentoodle.cognition import undo
from agentoodle.db import SessionLocal
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.models import Task
from agentoodle.services.execution_events import add_execution_event


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


def _task(db, answer="", prompt="How much did we sell?"):
    t = Task(prompt=prompt, agent_ids=[], status="completed", result={"final_output": answer, "usage": {"total_tokens": 1200}})
    db.add(t)
    db.commit()
    return t


def _step(db, task, tool, args, came_back, ok=True):
    add_execution_event(db, "tool.completed" if ok else "tool.failed", "x", task_id=task.id, details={"tool": tool, "arguments": args, "result_preview": came_back})
    db.commit()


class Computer:
    """The disk of the person's computer, as its files tool shows it."""
    def __init__(self, files):
        self.files = dict(files)

    async def call(self, name, args):
        a, path, to = args["action"], args.get("path"), args.get("destination")
        if a == "list":
            return {"ok": path in self.files, "is_file": path in self.files, **({} if path in self.files else {"error": f"No such file: {path}"})}
        if path not in self.files:
            return {"ok": False, "error": f"No such file: {path}"}
        if to in self.files:
            return {"ok": False, "error": f"{to} already exists."}
        self.files[to] = self.files[path]
        if a == "move":
            del self.files[path]
        return {"ok": True, "content": [json.dumps({"ok": True, "from": path, "to": to})]}


@pytest.fixture
def container(monkeypatch):
    """As in the container: the person's disk is only reached through the tool."""
    class Os:
        name = "posix"

        def __getattr__(self, what):
            import os
            return getattr(os, what)
    monkeypatch.setattr(fsguard, "os", Os())
    monkeypatch.setattr(undo, "os", Os())


def test_what_a_job_did_on_the_computer_is_taken_back_and_nothing_is_lost(db, container, monkeypatch):
    task = _task(db)
    pc = Computer({"C:/a/new.txt": "made", "C:/a/list.txt": "after", "~/.agentoodle-undo/1-list.txt": "before", "C:/b/moved.txt": "m", "~/.agentoodle-undo/2-old.txt": "deleted one"})
    monkeypatch.setattr(mcp_bridge, "call", pc.call)
    ok = {"ok": True}
    undo.after_files({"action": "write", "path": "C:/a/new.txt"}, {**ok, "path": "C:/a/new.txt"}, None, [], task.id)
    undo.after_files({"action": "write", "path": "C:/a/list.txt", "overwrite": True}, {**ok, "path": "C:/a/list.txt"}, "~/.agentoodle-undo/1-list.txt", [], task.id)
    undo.after_files({"action": "move", "path": "C:/a/moved.txt", "destination": "C:/b"}, {**ok, "content": [json.dumps({"ok": True, "from": "C:/a/moved.txt", "to": "C:/b/moved.txt"})]}, None, [], task.id)
    undo.after_files({"action": "delete", "path": "C:/a/old.txt"}, {**ok, "deleted": "C:/a/old.txt", "old_file_kept_at": "~/.agentoodle-undo/2-old.txt"}, None, [], task.id)
    undo.after_files({"action": "read", "path": "C:/a/list.txt"}, ok, None, [], task.id)
    undo.after_files({"action": "write", "path": "C:/a/x.txt"}, {"ok": False, "error": "no"}, None, [], task.id)
    assert [(c["did"], c["can_undo"]) for c in receipt.of(db, task)["changes"]] == [("made", True), ("changed", True), ("moved", True), ("deleted", True)]
    said = asyncio.run(undo.take_back(db, task.id))
    assert said["ok"] and len(said["undone"]) == 4
    assert pc.files["C:/a/list.txt"] == "before" and pc.files["C:/a/moved.txt"] == "m" and pc.files["C:/a/old.txt"] == "deleted one"
    assert "C:/a/new.txt" not in pc.files and {"made", "after"} <= set(pc.files.values())                       # set aside, not thrown away
    assert not receipt.of(db, task)["can_undo"] and asyncio.run(undo.take_back(db, task.id))["undone"] == []


def test_an_earlier_version_that_nobody_kept_is_not_promised(db, container):
    task = _task(db)
    undo.after_files({"action": "write", "path": "C:/a/list.txt", "overwrite": True}, {"ok": True, "path": "C:/a/list.txt"}, None, [], task.id)
    undo.after_files({"action": "delete", "path": "C:/a/empty"}, {"ok": True, "deleted": "C:/a/empty"}, None, [], task.id)
    assert [c["can_undo"] for c in receipt.of(db, task)["changes"]] == [False, False]
    assert undo._before_tool(db, "mcp__computer_files__files", {"action": "write", "path": "C:/a/list.txt"}, task.id) == []        # no false note that there was no such file


def test_deleting_on_the_computer_sets_aside(container):
    pc = Computer({"C:/a/old.txt": "text"})
    said = asyncio.run(fsguard.delete_kept({"action": "delete", "path": "C:/a/old.txt"}, pc.call))
    assert said["ok"] and "C:/a/old.txt" not in pc.files and pc.files[said["old_file_kept_at"]] == "text"


def test_what_a_program_made_and_changed_is_taken_back(db, tmp_path, monkeypatch):
    from agentoodle.config import get_settings

    monkeypatch.setattr(get_settings(), "workspace_dir", str(tmp_path), raising=False)
    monkeypatch.setenv("COGNITION_SNAPSHOT_DIR", str(tmp_path / "kept"))
    task, out = _task(db), tmp_path / "outputs"
    out.mkdir()
    (out / "old.csv").write_text("before")
    undo.before_code("mcp__python__run_python", {"code": "open('outputs/old.csv')"})
    there = undo.files_there()
    (out / "old.csv").write_text("after")
    (out / "new.csv").write_text("new")
    undo.after_code(there, {"ok": True, "content": [json.dumps({"files_changed": ["outputs/old.csv", "outputs\\new.csv", "outputs/_work/7/copy.csv"]})]}, task.id)
    assert [c["did"] for c in undo.changes_of(db, task.id)] == ["changed", "made"]
    assert asyncio.run(undo.take_back(db, task.id))["ok"]
    assert (out / "old.csv").read_text() == "before" and not (out / "new.csv").exists()


def test_what_was_deleted_goes_for_good_after_two_weeks_and_nothing_else(db, container, monkeypatch):
    from datetime import timedelta

    from agentoodle.cognition.models import Undo, utcnow

    task, asked = _task(db), []

    async def call(name, args):
        asked.append(args)
        return {"ok": True}
    monkeypatch.setattr(mcp_bridge, "call", call)
    for path, kept in (("C:/a/old.txt", "~/.agentoodle-undo/1-old.txt"), ("C:/a/odd.txt", "C:/Users/x/odd.txt"), ("C:/a/up.txt", "~/.agentoodle-undo/../x")):
        undo.after_files({"action": "delete", "path": path}, {"ok": True, "deleted": path, "old_file_kept_at": kept}, None, [], task.id)
    undo.after_files({"action": "delete", "path": "C:/a/new.txt"}, {"ok": True, "deleted": "C:/a/new.txt", "old_file_kept_at": "~/.agentoodle-undo/9-new.txt"}, None, [], task.id)
    for r in db.query(Undo).filter(Undo.task_id == str(task.id), Undo.path != "C:/a/new.txt"):
        r.created_at = utcnow() - timedelta(days=15)
    db.commit()
    assert asyncio.run(undo.forget_deleted(db)) == 1 and [a["path"] for a in asked] == ["~/.agentoodle-undo/1-old.txt"]
    assert [c["can_undo"] for c in undo.changes_of(db, task.id)] == [False, True, True, True]


def test_proof_is_only_what_really_stands_in_the_record(db):
    task = _task(db, "We sold 412 pumps in November, 12 % more than in October. I sent you the list.")
    _step(db, task, "files", {"path": "C:/sales.csv"}, "Month;Pumps\nOctober;368\n**November**;412")
    _step(db, task, "web", {"url": "https://example.com/a"}, "blocked", ok=False)
    asked = []

    async def chat(messages, schema):
        asked.append(messages)
        return {"content": json.dumps({"statements": [
            {"statement": "412 pumps in November", "rests_on": "step", "step": 1, "words": "november;412"},
            {"statement": "12 % more", "rests_on": "own_work", "step": 0, "words": "412 / 368"},
            {"statement": "The list was sent", "rests_on": "step", "step": 2, "words": "message sent"},
            {"statement": "The question", "rests_on": "step", "step": 9, "words": "x"}]})}
    said = asyncio.run(receipt.prove(db, task, chat))
    assert [s["rests_on"] for s in said] == ["step", "own_work", "nothing", "nothing"] and said[0]["step"] == 1
    assert "STEP 2: web" in asked[0][1]["content"] and "FAILED" in asked[0][1]["content"]
    assert asyncio.run(receipt.prove(db, task, chat)) == said and len(asked) == 1                               # kept
    got = receipt.of(db, task)
    assert got["proof"] == said and got["failed"] == 1 and got["pages"] == [] and got["tokens"] == 1200 and got["checked"] is None


def test_the_routes(db):
    from fastapi.testclient import TestClient

    from agentoodle.main import app

    task = _task(db, "Done.")
    running = Task(prompt="x", agent_ids=[], status="running")
    db.add(running)
    db.commit()
    client = TestClient(app)
    assert client.get(f"/api/v1/tasks/{task.id}/receipt").json()["steps"] == []
    assert client.post(f"/api/v1/tasks/{task.id}/undo", json={}).json() == {"ok": True, "undone": [], "failed": []}
    assert client.post(f"/api/v1/tasks/{running.id}/undo", json={}).status_code == 409 and client.get(f"/api/v1/tasks/{uuid.uuid4()}/receipt").status_code == 404
    assert client.post(f"/api/v1/tasks/{running.id}/rate", json={"right": True}).status_code == 409


def test_the_persons_word_is_kept_and_what_was_learned_already_is_read_again_with_it(db, monkeypatch):
    from fastapi.testclient import TestClient

    from agentoodle.agents import owner_model
    from agentoodle.main import app
    from agentoodle.overseer import learning, playbook
    from agentoodle.timeutil import now

    began, client, read = now(), TestClient(app), []
    task = _task(db, "Twelve.")

    async def learn(db, t, kind, client=None):
        read.append((t.id, kind, playbook.run_of(db, t)[0]))
        add_execution_event(db, "experience.learned", "x", task_id=t.id, details={"kind": kind, "grade": 20})
        db.commit()
        return {"kind": kind, "new_notes": 1}
    monkeypatch.setattr(playbook, "learn", learn)
    assert client.post(f"/api/v1/tasks/{task.id}/rate", json={"right": True}).json() == {"ok": True}
    assert client.post(f"/api/v1/tasks/{task.id}/rate", json={"right": False, "words": "prices always in rupees"}).json() == {"ok": True}
    assert client.get(f"/api/v1/tasks/{task.id}/receipt").json()["rated"] == {"right": False, "words": "prices always in rupees"}
    assert [s["text"] for s in owner_model.signals(db, began) if s["where"] == "rating"] == ["prices always in rupees"]
    assert asyncio.run(learning._told_since(db)) == {} and not read                       # it was not learned from yet: its turn comes, and the word stands in the run
    add_execution_event(db, "answer.rated", "The person says this answer was NOT right", task_id=task.id, details={"right": False, "words": ""})
    db.commit()
    add_execution_event(db, "experience.learned", "x", task_id=task.id, details={"kind": "sales", "grade": 90}).created_at = began
    db.commit()
    assert asyncio.run(learning._told_since(db)) == {"read_again": 1, "new_notes": 1} and read[0][1] == "sales" and "NOT right: prices always in rupees" in read[0][2]
    assert asyncio.run(learning._told_since(db)) == {}


def test_compounding_receipt_and_keep_team(db):
    from datetime import timedelta

    from fastapi.testclient import TestClient

    from agentoodle.main import app
    from agentoodle.models import Agent
    from agentoodle.timeutil import now

    t0 = now() - timedelta(minutes=10)
    run1 = Task(
        prompt="Research top competitor pricing strategies and summarize",
        agent_ids=[],
        status="completed",
        created_at=t0,
        started_at=t0,
        finished_at=t0 + timedelta(seconds=100),
        result={"final_output": "ok", "usage": {"total_tokens": 2000}},
    )
    run2 = Task(
        prompt="Research top competitor pricing strategies and summarize",
        agent_ids=[],
        status="completed",
        created_at=t0 + timedelta(minutes=5),
        started_at=t0 + timedelta(minutes=5),
        finished_at=t0 + timedelta(minutes=5, seconds=25),
        result={"final_output": "ok", "usage": {"total_tokens": 600}},
    )
    db.add_all([run1, run2])
    db.commit()
    add_execution_event(
        db, "agent.started", "helper", task_id=run2.id,
        details={"role": "helper", "helper_name": "Pricing Analyst", "by": "Pricing Analyst", "task": "Analyze pricing", "model": "fast"},
    )
    add_execution_event(
        db, "agent.started", "helper", task_id=run2.id,
        details={"role": "helper", "helper_name": "Market Scout", "by": "Market Scout", "task": "Scout market", "model": "fast"},
    )
    db.commit()

    client = TestClient(app)
    r1 = client.get(f"/api/v1/tasks/{run1.id}/receipt").json()
    assert r1["compounding"] is None
    r2 = client.get(f"/api/v1/tasks/{run2.id}/receipt").json()
    assert r2["compounding"]["run_number"] == 2
    assert r2["compounding"]["speedup"] == 4.0
    assert r2["compounding"]["token_saved_pct"] == 70
    assert len(r2["helpers"]) == 2 and all(not h["kept"] for h in r2["helpers"])

    kept = client.post(f"/api/v1/tasks/{run2.id}/keep-team").json()
    assert len(kept["created"]) == 2 and kept["reused"] == []
    # Idempotent: calling again reuses existing persistent Agent rows.
    kept2 = client.post(f"/api/v1/tasks/{run2.id}/keep-team").json()
    assert kept2["created"] == [] and len(kept2["reused"]) == 2
    assert db.query(Agent).filter(Agent.name == "Pricing Analyst").count() == 1
