"""What the platform does by itself has a reason, is weighed before it starts, watched while it runs, judged when it is over, and thrown out when it brings nothing."""
import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from agentoodle import activities, governance
from agentoodle.activities import Activity
from agentoodle.db import SessionLocal
from agentoodle.models import AgentSchedule, ExecutionEvent, Task
from agentoodle.timeutil import now


@pytest.fixture()
def db():
    with SessionLocal() as s:
        yield s


def _model(**answers):
    """Answers each kind of question by what stands in it; keeps what it was asked."""
    async def chat(role, messages, schema=None):
        said = json.loads(messages[1]["content"])
        kind = "weigh" if "NOTICED" in said else "watch" if "SO_FAR" in said else "review" if "RUNS" in said else "back"
        chat.asked.append((kind, said))
        got = answers[kind]
        return {"content": json.dumps(got(said) if callable(got) else got)}
    chat.asked = []
    return chat


def _plan(db, mine=True, cron="0 * * * *"):
    p = AgentSchedule(name="Health check", cron_expression=cron, prompt="Check the servers", agent_ids=[], next_run_at=now(), plan_json={"cognition": {"read_only": True}} if mine else None)
    db.add(p)
    db.commit()
    return p


def _run(db, plan=None, status="completed", tokens=1000, **more):
    t = Task(prompt="Check the servers", agent_ids=[], status=status, schedule_id=plan.id if plan else None, trigger_json={"type": "schedule" if plan else "overseer", "by": "scheduler"}, started_at=now() - timedelta(minutes=2),
             finished_at=now() if status == "completed" else None, result={"final_output": "All servers are well.", "usage": {"total_tokens": tokens}} if status == "completed" else None, **more)
    db.add(t)
    db.commit()
    return t


@pytest.mark.asyncio
async def test_a_finished_run_is_judged_with_its_price_and_a_chat_request_is_not_background_work(db):
    _run(db, _plan(db), tokens=50_000)
    db.add(Task(prompt="Open Google", agent_ids=[], status="completed", trigger_json={"type": "chat"}))
    db.commit()
    assert activities.follow(db) == 1 and activities.follow(db) == 0
    chat = _model(back={"title": "Looked whether the servers run", "why": "So that a fault is seen.", "found": "Nothing new.", "worth": 0, "lesson": "Do it less often.", "tell": True})
    assert await activities.look_back(db, chat) == 1
    a = db.scalar(select(Activity))
    assert (a.status, a.worth, a.tokens, a.lesson) == ("done", 0, 50_000, "Do it less often.") and 100 < a.seconds < 140
    assert "50,000 tokens" in chat.asked[0][1]["COST"] and activities.today(db)["tokens_for_something_useful"] == 0
    assert await activities.look_back(db, chat) == 0


def _judged(db, plan, n=3, worth=0, tokens=1000):
    for _ in range(n):
        db.add(Activity(source="job", schedule_id=plan.id, title="Check", status="done", worth=worth, tokens=tokens, found="All is well.", finished_at=now()))
    db.commit()


STOP = {"decision": "stop", "title": "The hourly check", "reason": "It only ever said that all is well.", "cron": "", "how_often": ""}


@pytest.mark.asyncio
async def test_its_own_useless_repeating_work_is_removed_by_itself_and_can_be_put_back(db):
    plan = _plan(db)
    _judged(db, plan, 2)
    chat = _model(review=STOP)
    assert await activities.review(db, chat) == {}                                      # too few runs to judge
    _judged(db, plan, 1)
    assert await activities.review(db, chat) == {"Health check": "stop"}
    db.refresh(plan)
    assert plan.enabled is False and activities.page(db)["plans"] == []
    assert db.scalar(select(ExecutionEvent).where(ExecutionEvent.event_type == "notify")) is not None
    activities.answer(db, db.scalar(select(Activity).where(Activity.source == "review")), 0)
    db.refresh(plan)
    assert plan.enabled is True and plan.cron_expression == "0 * * * *"
    assert await activities.review(db, chat) == {}                                      # judged again only after new runs


@pytest.mark.asyncio
async def test_the_persons_own_plan_is_only_asked_about(db):
    plan = _plan(db, mine=False)
    _judged(db, plan)
    chat = _model(review={**STOP, "decision": "rarer", "cron": "0 9 * * *", "how_often": "Once a day"})
    assert await activities.review(db, chat) == {"Health check": "rarer"}
    db.refresh(plan)
    assert plan.enabled and plan.cron_expression == "0 * * * *"
    ask = db.scalar(select(Activity).where(Activity.status == "needs_you"))
    assert [o["label"] for o in ask.question["options"]] == ["Once a day", "Leave it as it is"]
    _judged(db, plan)
    assert await activities.review(db, chat) == {}                                      # not asked twice
    activities.answer(db, ask, 0)
    db.refresh(plan)
    assert plan.cron_expression == "0 9 * * *" and ask.status == "done"


@pytest.mark.asyncio
async def test_a_rhythm_that_is_none_changes_nothing(db):
    plan = _plan(db)
    _judged(db, plan)
    assert await activities.review(db, _model(review={**STOP, "decision": "rarer", "cron": "now and then"})) == {"Health check": "keep"}
    db.refresh(plan)
    assert plan.enabled and plan.cron_expression == "0 * * * *"


@pytest.mark.asyncio
async def test_a_run_far_over_its_usual_price_is_looked_at_and_stopped_when_it_goes_round_in_circles(db):
    plan = _plan(db)
    _judged(db, plan, tokens=1000)
    t = _run(db, plan, status="running")
    activities.follow(db)
    chat = _model(watch={"go_on": False, "reason": "It reads the same page again and again."})
    db.add(ExecutionEvent(task_id=t.id, event_type="llm.response", message="x", details={"total_tokens": 1500}))
    db.commit()
    assert await activities.watch(db, chat) == 0 and not chat.asked
    db.add(ExecutionEvent(task_id=t.id, event_type="llm.response", message="x", details={"total_tokens": 1500}))
    db.commit()
    assert await activities.watch(db, chat) == 1
    db.refresh(t)
    assert t.status == "cancel_requested" and "same page" in t.error


@pytest.mark.asyncio
async def test_who_gets_on_goes_on_and_is_looked_at_again_only_when_it_has_doubled(db):
    plan = _plan(db)
    _judged(db, plan, tokens=1000)
    t = _run(db, plan, status="running")
    activities.follow(db)
    db.add(ExecutionEvent(task_id=t.id, event_type="llm.response", message="x", details={"total_tokens": 3000}))
    db.commit()
    chat = _model(watch={"go_on": True, "reason": "It found something new."})
    assert await activities.watch(db, chat) == 0 and await activities.watch(db, chat) == 0
    assert len(chat.asked) == 1 and t.status == "running"


@pytest.mark.asyncio
async def test_the_persons_work_comes_first(db):
    governance.found(db, "thinking", "Something", soon=True)
    db.add(Task(prompt="Mine", agent_ids=[], status="running", trigger_json={"type": "chat"}))
    db.commit()
    chat = _model(weigh={"items": []})
    await activities.step(db, chat)
    assert not chat.asked


def test_the_page_shows_what_runs_and_the_person_can_stop_it(db):
    t = _run(db, status="running")
    activities.follow(db)
    page = activities.page(db)
    assert page["now"][0]["task_id"] == str(t.id) and page["now"][0]["now"] == "Thinking"
    activities.stop(db, db.scalar(select(Activity)))
    db.refresh(t)
    assert t.status == "cancel_requested" and activities.page(db)["now"] == []


@pytest.mark.asyncio
async def test_what_is_over_is_shown_as_over_before_it_is_judged(db):
    t = _run(db, status="running")
    activities.follow(db)
    a = db.scalar(select(activities.Activity).where(activities.Activity.task_id == t.id))
    assert a.status == "running" and a.worth is None
    t.status, t.result = "completed", {"final_output": "x", "usage": {"total_tokens": 500}}
    db.commit()
    activities.follow(db)
    assert a.status == "done" and a.tokens == 500 and a.worth is None


