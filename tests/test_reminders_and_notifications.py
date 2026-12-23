"""Reminders are ordinary jobs: a one-time schedule fires once and switches off; agents notify through one tool."""
from __future__ import annotations

import pytest

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from agentoodle.db import SessionLocal
from agentoodle.main import app
from agentoodle.models import Agent, AgentSchedule, Task
from agentoodle.scheduling.natural_language import ONCE, natural_language_scheduler


def test_one_time_schedule_runs_once_then_switches_off():
    when = natural_language_scheduler.next_run(ONCE, "Asia/Kolkata", "2099-01-01T17:00")
    assert when == datetime(2099, 1, 1, 11, 30, tzinfo=timezone.utc)
    from agentoodle import scheduler

    with SessionLocal() as db:
        sched = AgentSchedule(name="Remind me to call Priya", cron_expression=ONCE, timezone="Asia/Kolkata",
                              prompt="remind me at 5pm to call Priya", agent_ids=[], enabled=True,
                              next_run_at=datetime.now(timezone.utc) - timedelta(seconds=5))
        db.add(sched)
        db.commit()
        sid = sched.id
    assert scheduler.poll_due_schedules() == 1
    assert scheduler.poll_due_schedules() == 0  # never twice
    with SessionLocal() as db:
        assert db.get(AgentSchedule, sid).enabled is False
        assert db.query(Task).filter(Task.schedule_id == sid).count() == 1


def test_agents_notify_and_the_ui_feed_shows_it():
    from agentoodle.tools.gateway import tool_gateway

    with SessionLocal() as db:
        agent = Agent(name="reminder-bot", role="specialist", system_prompt="x", allowed_tools=["notify"])
        db.add(agent)
        db.commit()
        result = asyncio.run(tool_gateway._handlers["notify"]({"title": "Reminder", "message": "Call Priya", "_caller_agent_id": str(agent.id)}))
    assert result["ok"]
    client = TestClient(app)
    items = client.get("/api/v1/notifications").json()["items"]
    assert any(i["title"] == "Reminder" and i["body"] == "Call Priya" and i["kind"] == "notify" for i in items)
    later = client.get("/api/v1/notifications", params={"since": datetime.now(timezone.utc).isoformat()}).json()["items"]
    assert later == []


def test_planner_turns_a_reminder_into_a_one_time_job_with_notify():
    # Whether a request needs a reminder or a notification is the model's judgement (NEEDS), never a word list.
    from agentoodle.planning import prompt_planner

    assert {"reminder", "notify"} <= set(prompt_planner.NEEDS)
    assert not any(name.endswith("_WORDS") for name in vars(prompt_planner))


def test_reminder_fires_without_an_llm_and_respects_the_linked_task():
    from agentoodle import scheduler
    from agentoodle.models import ExecutionEvent, WorkspaceDataset, WorkspaceRecord
    from agentoodle.scheduling import reminders

    with SessionLocal() as db:
        ds = WorkspaceDataset(name="My to-dos", schema_json={"columns": []})
        db.add(ds); db.flush()
        open_task = WorkspaceRecord(dataset_id=ds.id, data_json={"title": "Call Priya", "status": "open"})
        done_task = WorkspaceRecord(dataset_id=ds.id, data_json={"title": "Pay rent", "status": "done"})
        db.add_all([open_task, done_task]); db.flush()
        a = reminders.create(db, "Call Priya", "2099-01-01T17:00", None, "Asia/Kolkata", linked={"record_id": str(open_task.id)})
        b = reminders.create(db, "Pay rent", "2099-01-01T17:00", None, "Asia/Kolkata", linked={"record_id": str(done_task.id)})
        past = reminders.create(db, "Too late", "2000-01-01T09:00", None, "Asia/Kolkata")
        assert a["ok"] and b["ok"] and not past["ok"] and "past" in past["error"]
        assert a["due_local"] == "Thu 01 Jan 2099, 17:00"
        for rid in (a["reminder_id"], b["reminder_id"]):  # make them due now
            db.get(AgentSchedule, __import__("uuid").UUID(rid)).next_run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert scheduler.poll_due_schedules() == 2
    with SessionLocal() as db:
        notes = [e.details.get("message") for e in db.query(ExecutionEvent).filter(ExecutionEvent.event_type == "notify")]
        skipped = db.query(ExecutionEvent).filter(ExecutionEvent.event_type == "reminder.skipped").count()
        assert notes == ["Call Priya"] and skipped == 1
        assert db.query(Task).count() == 0  # no job, no LLM
        assert reminders.list_all(db) == []  # one-time reminders switch off
        assert {r["status"] for r in reminders.list_all(db, include_done=True)} == {"sent", "skipped"}


def test_recurring_reminder_and_cancel():
    from agentoodle.scheduling import reminders

    with SessionLocal() as db:
        r = reminders.create(db, "Stand-up", None, "0 9 * * 1-5", "Asia/Kolkata")
        assert r["ok"] and r["repeats"] == "0 9 * * 1-5"
        assert reminders.cancel(db, r["reminder_id"])["status"] == "cancelled"
        assert reminders.list_all(db) == []


def test_files_view_returns_the_picture(tmp_path):
    from agentoodle.mcp_servers import local_files as lf

    png = tmp_path / "a.png"
    png.write_bytes(bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                                  "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"))
    cfg = tmp_path / "scope.json"
    cfg.write_text('{"mode": "folders", "folders": [{"path": "%s"}]}' % str(tmp_path).replace("\\", "\\\\"))
    out = lf.files_action("view", path=str(png), config=cfg)
    assert out["ok"] and out["_image"][:4] == b"\x89PNG"
    assert "not an image" in lf.files_action("view", path=str(cfg), config=cfg)["error"]


def test_weekday_numbers_mean_what_everybody_means():
    from datetime import datetime, timedelta, timezone

    from agentoodle.scheduling.cron import trigger

    def days(expression):
        t, now, out = trigger(expression, timezone.utc), datetime(2026, 12, 20, tzinfo=timezone.utc), []      # a Sunday, 00:00
        while (fire := t.get_next_fire_time(None, now)) and fire < datetime(2026, 12, 27, tzinfo=timezone.utc):
            out.append(fire.strftime("%a"))
            now = fire + timedelta(minutes=1)
        return " ".join(out)

    assert days("0 9 * * 1") == "Mon" and days("0 9 * * 0") == days("0 9 * * 7") == "Sun"
    assert days("0 9 * * 1-5") == days("0 9 * * mon-fri") == "Mon Tue Wed Thu Fri"
    assert days("0 9 * * 5-1") == "Sun Mon Fri Sat" and days("0 9 * * 2,4") == "Tue Thu" and days("0 9 * * */3") == "Sun Wed Sat"
    assert len(days("0 9 * * *").split()) == 7
    with pytest.raises(ValueError):
        trigger("0 9 * * 9", timezone.utc)


def test_the_same_daily_job_runs_once_a_day():
    from uuid import uuid4

    from agentoodle.db import SessionLocal
    from agentoodle.models import AgentSchedule, Task
    from agentoodle.scheduling import reminders

    now, prompt = datetime.now(timezone.utc), f"Water report {uuid4()} every day at 9"
    make = lambda p: AgentSchedule(name="x", cron_expression="0 9 * * *", timezone="UTC", prompt=p, agent_ids=[], execution_mode="dag", enabled=True, next_run_at=now, plan_json={})  # noqa: E731
    with SessionLocal() as db:
        old, other, new = make(prompt), make(prompt + " for the garden"), make(prompt.replace(" every", "  every"))
        db.add_all([old, other, new])
        db.flush()
        assert reminders.replace_same(db, new) == [str(old.id)] and not old.enabled and other.enabled and new.enabled
        task = Task(prompt=prompt, status="running", schedule_id=new.id)
        db.add(task)
        db.flush()
        said = reminders.create(db, "Run the water report", repeat_cron="0 9 * * *", tz="UTC", task_id=str(task.id))
        assert said["status"] == "not_needed" and "reminder_id" not in said
        assert reminders.create(db, "Drink", repeat_cron="0 11 * * *", tz="UTC", task_id=str(task.id))["reminder_id"]
        db.rollback()
