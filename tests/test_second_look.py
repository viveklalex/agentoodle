"""A job that failed for good gets one second look; a file is never too big to read; a job is found by its short number."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from agentoodle.db import SessionLocal, init_db
from agentoodle.jobs import second_look, service
from agentoodle.mcp_servers import local_files
from agentoodle.models import ApprovalRequest, Agent, ExecutionEvent, Task

NOW = datetime.now(timezone.utc)
BROKEN = "The model server returned HTTP 400: missing field at line 1 column 87472"


@pytest.fixture()
def db():
    init_db()
    with SessionLocal() as s:
        yield s


def _job(db, error=BROKEN, minutes=30, **more):
    t = Task(prompt="Summarise the report", agent_ids=[], status=more.pop("status", "failed"), error=error, attempts=3, **more)
    db.add(t)
    db.flush()
    db.add(ExecutionEvent(event_type="task.failed", level="error", message=error, task_id=t.id, details={}, created_at=NOW - timedelta(minutes=minutes)))
    db.commit()
    return t


def _chat(cause, **more):
    async def chat(role, messages, schema):
        return {"content": json.dumps({"what_happened": "It broke.", "cause": cause, "other_way": "", "needed_from_person": "", **more})}
    return chat


def _run(db, chat):
    return list(asyncio.run(second_look.run(db, chat, NOW - timedelta(hours=5))).values())


def test_a_platform_fault_is_tried_again_only_once_it_is_over_and_only_once(db):
    t = _job(db)
    assert _run(db, _chat("platform_fault")) == ["wait"] and t.status == "failed"          # nothing has worked since
    assert _run(db, _chat("platform_fault")) == []                                         # not asked again every few minutes
    t.trigger_json = None
    db.add(ExecutionEvent(event_type="llm.response", message="ok", details={}, created_at=NOW))
    db.commit()
    assert _run(db, _chat("platform_fault")) == ["again"] and (t.status, t.attempts, t.error) == ("queued", 0, None)
    t.status = "failed"
    db.commit()
    assert _run(db, _chat("platform_fault")) == []


def test_another_way_is_written_down_for_the_agents(db):
    t = _job(db, "File exceeds the limit")
    assert _run(db, _chat("wrong_approach", other_way="Read it in parts with offset.")) == ["other_way"]
    assert t.status == "queued" and "Read it in parts with offset." in second_look.note(t)


def test_what_was_refused_stopped_or_already_changed_something_is_not_repeated(db):
    a = Agent(name="A", role="x", lifecycle_type="task")
    db.add(a)
    db.flush()
    refused = _job(db)
    db.add(ApprovalRequest(task_id=refused.id, agent_id=a.id, resource_name="x", status="rejected"))
    held = Task(prompt="held back by the owner", agent_ids=[], status="blocked", error="paused by overseer")
    db.add(held)
    db.commit()
    assert _run(db, _chat("wrong_approach", other_way="again")) == [] and refused.status == "failed" and held.status == "blocked"
    sent = _job(db, "the last step failed")
    db.add(ExecutionEvent(event_type="tool.completed", message="", task_id=sent.id, details={"tool": "mcp__computer_files__files", "arguments": {"action": "delete", "path": "x"}}))
    db.commit()
    assert _run(db, _chat("wrong_approach", other_way="again")) == ["person"] and sent.status == "failed"


def test_a_file_of_any_size_is_read_in_parts_or_by_what_it_speaks_of(tmp_path, monkeypatch):
    big = tmp_path / "log.txt"
    big.write_text("".join(f"line {i} nothing here\n" for i in range(60000)) + "the PUMP failed at noon\n" + "tail\n" * 2000, encoding="utf-8")
    for limit in (local_files.HUGE, 100_000):                                              # loaded whole, and read where it is
        monkeypatch.setattr(local_files, "HUGE", limit)
        first = local_files.read_part(big)
        assert first["ok"] and first["text"].startswith("line 0") and first["next_offset"]
        assert local_files.read_part(big, offset=first["next_offset"])["text"]
        found = local_files.read_part(big, contains="pump")
        assert "failed at noon" in found["passages"][0]["text"] and "next_offset" not in found
        assert not local_files.read_part(big, contains="no such thing")["passages"]
        text, at = "", 0
        while at is not None:
            part = local_files.read_part(big, 40_000, at)
            text, at = text + part["text"], part.get("next_offset")
        assert text.splitlines() == big.read_text(encoding="utf-8").splitlines()           # nothing lost, nothing twice


def test_a_job_is_found_by_the_short_number_the_platform_shows(db):
    t = _job(db)
    assert service.job_status(db, str(t.id)[:8])["job_id"] == service.job_status(db, "#" + str(t.id)[:8].upper())["job_id"] == str(t.id)
    lost = service.job_status(db, "ffffffff")
    assert lost["ok"] is False and str(t.id) in {j["job_id"] for j in lost["latest_jobs"]}


def test_a_missing_reader_or_a_locked_file_is_never_called_a_problem_in_the_persons_work(tmp_path, monkeypatch):
    import sys

    from agentoodle.cognition import fsscan

    sheet, bad = tmp_path / "a.xlsx", tmp_path / "b.py"
    sheet.write_bytes(b"not a real workbook")
    bad.write_text("def x(:\n")
    assert fsscan.index_file(str(sheet), "sheet")["problems"] == []
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    got = fsscan.index_file(str(sheet), "sheet")
    assert got["problems"] == [] and got["needs"] == ["reader:openpyxl"] and got["summary"]
    assert "syntax error" in fsscan.index_file(str(bad), "code")["problems"][0]
