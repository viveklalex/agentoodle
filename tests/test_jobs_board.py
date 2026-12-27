"""The Jobs page (jobs/board.py): every piece of work in the column its state says, its definition on a click, and each move told when it is saved."""
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from agentoodle.activities import Activity
from agentoodle.db import SessionLocal
from agentoodle.jobs import board
from agentoodle.jobs import service as jobs
from agentoodle.jobs import watch
from agentoodle.live import ear
from agentoodle.main import app
from agentoodle.models import Agent, AgentSchedule, ApprovalRequest, ChatMessage, ChatSession, ExecutionEvent, Task, WorkflowTemplate
from agentoodle.timeutil import now

client = TestClient(app)


def _task(prompt="Do it", status="queued", **more):
    with SessionLocal() as db:
        t = Task(prompt=prompt, status=status, trigger_json=more.pop("trigger", {"type": "chat", "by": "user"}), **more)
        db.add(t)
        db.commit()
        return t.id


def _cards(hours=24):
    return {c["id"]: c for c in client.get(f"/api/v1/jobs/board?hours={hours}").json()["cards"]}


@pytest.mark.parametrize("status,column,state", [("queued", "todo", "queued"), ("planning", "doing", "running"), ("running", "doing", "running"), ("awaiting_approval", "input", "needs_you"),
                                                 ("needs_configuration", "input", "needs_you"), ("blocked", "input", "paused"), ("completed", "done", "finished"), ("cancelled", "done", "stopped"), ("failed", "error", "failed")])
def test_the_state_of_a_job_says_its_column(status, column, state):
    t = _task(status=status, finished_at=now() if status in board.OVER else None, error="It went wrong" if status == "failed" else None)
    card = _cards()[f"run:{t}"]
    assert (card["column"], card["state"], card["who"]) == (column, state, "You")
    if status == "failed":
        assert card["words"] == "It went wrong"


def test_a_job_that_asks_for_permission_needs_the_person_although_it_runs():
    t = _task(status="running")
    with SessionLocal() as db:
        a = Agent(name="one", role="helper", system_prompt="x")
        db.add(a)
        db.flush()
        db.add(ApprovalRequest(task_id=t, agent_id=a.id, resource_name="mail", status="pending"))
        db.commit()
    assert _cards()[f"run:{t}"]["column"] == "input"


def test_parts_belong_to_the_card_of_their_job_and_steps_are_counted():
    t = _task(status="running")
    _task("a part", "completed", trigger={"type": "subjob", "parent_task_id": str(t)}, finished_at=now())
    _task("another part", "running", trigger={"type": "subjob", "parent_task_id": str(t)})
    with SessionLocal() as db:
        db.add_all([ExecutionEvent(task_id=t, event_type="tool.started", message="web_search", details={"tool": "web_search", "arguments": {"query": "spark jobs"}}) for _ in range(3)])
        db.commit()
    cards = _cards()
    assert len([c for c in cards if c.startswith("run:")]) == 1
    card = cards[f"run:{t}"]
    assert (card["parts"], card["parts_done"], card["steps"]) == (2, 1, 3) and "spark jobs" in card["now"]


def test_plans_watches_workflows_and_ideas_stand_beside_the_runs():
    with SessionLocal() as db:
        daily = jobs.define(db, name="Daily news", prompt="Read the news", kind="schedule", cron="0 7 * * 1-5", timezone_name="Asia/Kolkata")
        looks = jobs.define(db, name="New commits", prompt="Tell me", kind="watch", watch={"repository": "https://github.com/a/b"})
        off = jobs.define(db, name="Old one", prompt="x", kind="schedule", cron="0 9 * * *")
        off.enabled = False
        flow = WorkflowTemplate(name="Report", objective="Write it")
        asks = Activity(source="idea", title="Read your bills?", why="They come each month", status="needs_you", question={"text": "Shall I?", "options": [{"label": "Yes"}, {"label": "No"}]})
        later = Activity(source="idea", title="Tidy the notes", status="later")
        db.add_all([flow, asks, later, watch.WatchState(schedule_id=looks.id, mark="1", seen="1", looks=12, changes=1)])
        db.commit()
        ids = [str(x.id) for x in (daily, looks, off, flow, asks, later)]
    c = _cards()
    daily, looks, off, flow, asks, later = c[f"plan:{ids[0]}"], c[f"plan:{ids[1]}"], c[f"plan:{ids[2]}"], c[f"flow:{ids[3]}"], c[f"idea:{ids[4]}"], c[f"idea:{ids[5]}"]
    assert (daily["column"], daily["when"]) == ("todo", "weekdays at 07:00") and daily["next"]
    assert (looks["column"], looks["state"], looks["words"]) == ("doing", "watching", "12 looks, 1 change")
    assert (off["column"], off["state"]) == ("todo", "off") and flow["state"] == "ready"
    assert (asks["column"], asks["options"]) == ("input", ["Yes", "No"]) and later["column"] == "todo"


def test_a_watch_that_cannot_see_its_place_says_so():
    with SessionLocal() as db:
        job = jobs.define(db, name="New commits", prompt="Tell me", kind="watch", watch={"repository": "https://github.com/a/b"})
        db.add(watch.WatchState(schedule_id=job.id, mark="", seen="", looks=3, error="The repository is not there"))
        db.commit()
        number = job.id
    card = _cards()[f"plan:{number}"]
    assert card["state"] == "failing" and "not there" in card["words"]


def test_only_the_time_asked_for_is_shown_but_what_is_not_over_always_is():
    old, open_ = _task(status="completed", created_at=now() - timedelta(days=3), finished_at=now() - timedelta(days=3)), _task(status="blocked", created_at=now() - timedelta(days=40))
    assert f"run:{old}" not in _cards() and f"run:{open_}" in _cards()
    assert f"run:{old}" in _cards(168)


@pytest.mark.parametrize("cron,said", [("0 7 * * *", "every day at 07:00"), ("30 9 * * 1-5", "weekdays at 09:30"), ("0 9,18 * * *", "every day at 09:00 and 18:00"), ("0 8 * * 1", "every Monday at 08:00"),
                                       ("*/15 * * * *", "every 15 minutes"), ("5 * * * *", "every hour at :05"), ("0 6 1 * *", "on day 1 of the month at 06:00"), ("0 0 1 1 *", "0 0 1 1 *"), ("@once", "once")])
def test_times_are_said_in_words(cron, said):
    assert board.times(cron) == said


def test_a_click_shows_what_the_job_is_and_its_runs():
    with SessionLocal() as db:
        job = jobs.define(db, name="New commits", prompt="Tell me who and why", kind="watch", watch={"repository": "https://github.com/a/b"}, once=True)
        db.add(watch.WatchState(schedule_id=job.id, mark="1", seen="1", looks=4, changes=1))
        run = jobs.enqueue(db, job, reason="watch")
        db.commit()
        job, run = job.id, run.id
    plan = client.get(f"/api/v1/jobs/card/plan:{job}").json()
    assert plan["task"] == "Tell me who and why" and plan["plan"]["watch"] == {"repository": "https://github.com/a/b"} and plan["plan"]["standing"]["looked"] == 4
    assert [r["id"] for r in plan["plan"]["runs"]] == [str(run)] and "once" in plan["plan"]["when"]
    one = client.get(f"/api/v1/jobs/card/run:{run}").json()
    assert one["run"] == str(run) and one["plan"]["name"] == "New commits"
    assert client.get(f"/api/v1/jobs/card/run:{uuid.uuid4()}").status_code == 404 and client.get("/api/v1/jobs/card/nonsense").status_code == 404


def test_the_search_finds_jobs_of_any_time():
    old = _task("Find Spark jobs in Kochi", "completed", created_at=now() - timedelta(days=90), finished_at=now() - timedelta(days=90))
    assert [c["id"] for c in client.get("/api/v1/jobs/search?q=spark jobs").json()] == [f"run:{old}"]


def test_each_move_is_told_when_it_is_saved(monkeypatch):
    heard = []
    monkeypatch.setattr(ear, "heard", heard.append)
    t = _task()
    with SessionLocal() as db:
        db.get(Task, t).status = "running"
        db.commit()
        db.get(Task, t).attempts = 2                          # nothing anybody sees
        db.commit()
        chat = ChatSession(title="c")
        db.add(chat)
        db.flush()
        db.add_all([ChatMessage(session_id=chat.id, role="user", content="hi"), ChatMessage(session_id=chat.id, role="assistant", content="news", payload={"from_task": str(t)})])
        db.commit()
        chat = str(chat.id)
    assert heard == [{"k": "board", "j": str(t), "s": "queued"}, {"k": "board", "j": str(t), "s": "running"}, {"k": "chat", "j": chat}]


def test_older_links_still_lead_to_the_job():
    page = client.get("/static/app.js").text
    assert "route === 'executions' || route === 'deliveries'" in page and "#/jobs?open=run:" in page
    html = client.get("/").text
    assert 'data-page="executions"' not in html and 'data-page="deliveries"' not in html and 'id="jbRoot"' in html and 'data-page="schedules"' in html
