"""What the platform does by itself has a reason, is weighed before it starts, watched while it runs, judged when it is over, and thrown out when it brings nothing."""
import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from agentoodle import activities
from agentoodle.activities import Activity
from agentoodle.cognition import delegation
from agentoodle.cognition.models import Investigation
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
        kind = "weigh" if "WAITING" in said else "watch" if "SO_FAR" in said else "review" if "RUNS" in said else "back"
        chat.asked.append((kind, said))
        got = answers[kind]
        return {"content": json.dumps(got(said) if callable(got) else got)}
    chat.asked = []
    return chat


def _item(n, decision, rank=1, **more):
    return {"n": n, "title": f"Idea {n}", "why": "It helps.", "expects": "Something new.", "benefit": 5, "relevance": 5, "urgency": 1, "improvement": 3, "risk": 0, "decision": decision, "reason": "Because.", "rank": rank, **more}


def _idea(db, objective, **more):
    inv = delegation.spawn(db, "research", objective, trigger_key=objective, **more)
    db.commit()
    return inv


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
async def test_nothing_starts_before_it_was_weighed_and_only_what_is_worth_it_starts(db, monkeypatch):
    sent = []
    monkeypatch.setattr(delegation, "_propose", lambda inv: sent.append(inv.objective) or {"verdict": "ALLOW", "execution": {"status": "executed", "result": {}}})
    a, b, c, d = (_idea(db, o) for o in ("Look at the same code again", "Find why jobs fail", "Compare prices", "Ask about the holiday"))
    assert delegation.dispatch(db) == 0
    chat = _model(weigh={"items": [_item(1, "leave"), _item(2, "start", rank=2), _item(3, "start", rank=1), _item(4, "ask", rank=4, question="Shall I look for flights?")]})
    assert await activities.weigh(db, chat) == {"leave": 1, "start": 2, "ask": 1}
    delegation.dispatch(db)
    assert sent == ["Compare prices", "Find why jobs fail"] and a.status == "cancelled" and d.status == "waiting"
    assert await activities.weigh(db, chat) == {} and len(chat.asked) == 1                # nothing is weighed twice
    ask = db.scalar(select(Activity).where(Activity.status == "needs_you"))
    assert activities.page(db)["needs_you"][0]["question"]["text"] == "Shall I look for flights?"
    activities.answer(db, ask, 0)
    assert activities.may_start(d) and ask.status == "waiting"


@pytest.mark.asyncio
async def test_what_the_person_said_for_good_is_read_by_the_one_that_weighs_and_no_word_or_limit_decides_over_it(db):
    activities.update_settings(db, mode="quiet", daily_token_budget=100_000)
    _run(db, _plan(db), tokens=5_000_000)
    activities.follow(db)
    _idea(db, "Send the weekly report to Anna")
    first = _model(weigh={"items": [_item(1, "ask", question="Shall I send the weekly report to Anna?")]})
    await activities.weigh(db, first)
    activities.answer(db, db.scalar(select(Activity).where(Activity.status == "needs_you")), 1)                       # always
    assert activities.get_settings(db)["always_allow"] == ["Idea 1: Shall I send the weekly report to Anna?"]
    _idea(db, "Send the weekly report to Berta")
    b = _idea(db, "Look at the holiday plan")
    second = _model(weigh={"items": [_item(1, "ask", question="Shall I send the weekly report to Berta?"), _item(2, "start")]})
    assert await activities.weigh(db, second) == {"ask": 1, "start": 1} and activities.may_start(b)
    said = second.asked[0][1]
    assert said["WISHES"]["they said always"] == ["Idea 1: Shall I send the weekly report to Anna?"] and "as little as possible" in said["WISHES"]["how much by itself"]
    assert said["TODAY"]["tokens"] >= 5_000_000 and said["TODAY"]["tokens they reckon with for a day"] == 100_000
    _idea(db, "Something else")
    third = _model(weigh={"items": []})
    await activities.weigh(db, third)
    assert third.asked[0][1]["ASKED_ALREADY"][0]["question"] == "Shall I send the weekly report to Berta?"


@pytest.mark.asyncio
async def test_what_the_owner_ordered_is_not_weighed_and_what_was_put_off_comes_up_again(db):
    mine, later = _idea(db, "Do this for me", created_by="owner"), _idea(db, "Maybe one day")
    chat = _model(weigh={"items": [_item(1, "later")]})
    await activities.weigh(db, chat)
    assert activities.may_start(mine) and not activities.may_start(later) and len(chat.asked[0][1]["WAITING"]) == 1
    later.scope = {**later.scope, "weighed": {**later.scope["weighed"], "at": (now() - timedelta(days=2)).isoformat()}}
    db.commit()
    assert await activities.weigh(db, chat) == {"later": 1}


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
    _idea(db, "Something")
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


@pytest.mark.asyncio
async def test_a_new_idea_is_weighed_beside_those_that_wait_already_but_not_what_the_person_decided(db):
    old = _idea(db, "Measure the web framework")
    yes = _idea(db, "Look for flights")
    chat = _model(weigh={"items": [_item(1, "later"), _item(2, "ask", question="Shall I?")]})
    await activities.weigh(db, chat)
    activities.answer(db, db.scalar(select(Activity).where(Activity.status == "needs_you")), 0)
    new = _idea(db, "Run a benchmark of the web framework")
    chat = _model(weigh={"items": [_item(1, "later"), _item(2, "leave")]})
    assert await activities.weigh(db, chat) == {"later": 1, "leave": 1}
    assert [w["what"] for w in chat.asked[0][1]["WAITING"]] == [old.objective, new.objective]
    assert new.status == "cancelled" and activities.may_start(yes) and yes.status == "waiting"


@pytest.mark.asyncio
async def test_what_it_said_nothing_about_is_asked_about_again_until_everything_has_its_word(db):
    """Of 53 ideas that waited the model had spoken of a few; the others lay there for two days, five of them about the same news (2026-12-31)."""
    for o in ("Read the FastAPI news", "Look into the FastAPI news", "Compare prices"):
        _idea(db, o)
    asked = []

    async def chat(role, messages, schema=None):
        asked.append([dict(m) for m in messages])
        return {"content": json.dumps({"items": [_item(3, "start")] if len(asked) == 1 else [_item(1, "later"), _item(2, "leave")]})}
    assert await activities.weigh(db, chat) == {"start": 1, "later": 1, "leave": 1} and len(asked) == 2
    assert asked[1][:2] == asked[0] and ": 1, 2." in asked[1][-1]["content"]                       # the same talk goes on, and only the missing ones are named
