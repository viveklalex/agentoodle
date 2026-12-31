"""What is noticed is no work yet: it is decided on in one place, against what the person wants, and nothing gets past that place."""
import json
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete, func, select

from agentoodle import activities, governance
from agentoodle.activities import Activity
from agentoodle.cognition import delegation, goals, memory as mem
from agentoodle.cognition.models import Episode, Goal, Investigation
from agentoodle.db import SessionLocal
from agentoodle.governance import Discovery
from agentoodle.models import AgentSchedule, ExecutionEvent, PlatformSetting, Task
from agentoodle.timeutil import now
from agentoodle.worker import TaskWorker


@pytest.fixture()
def db():
    def clean(s):
        s.rollback()
        for t in (Discovery, Activity, Investigation, Goal, AgentSchedule, ExecutionEvent, Task):
            s.execute(delete(t))
        s.execute(delete(PlatformSetting).where(PlatformSetting.key == activities.SETTINGS_KEY))
        s.commit()
    with SessionLocal() as s:
        clean(s)
        yield s
        clean(s)


def says(judge, few=None):
    """A model that judges each item by `judge(what, intents)`; `few`: it speaks of so many only in one answer."""
    async def chat(role, messages, schema=None):
        said = json.loads(messages[1]["content"])
        chat.asked.append(said)
        done = {i["n"] for m in messages if m["role"] == "assistant" for i in json.loads(m["content"])["items"]}
        items = [{"n": x["n"], "serves": 0, "changes": "", "known": False, "decision": "ignore", "reason": "Not theirs.", **judge(x["what"], said["INTENTS"])} for x in said["NOTICED"] if x["n"] not in done]
        return {"content": json.dumps({"items": items[:few]})}
    chat.asked = []
    return chat


def look(what, serves=1, **more):
    return {"decision": "look", "serves": serves, "changes": "They update it.", "reason": "It is in what they build.", "title": what[:60], "objective": f"Find out: {what}", "outcome": "Whether they must act.", "done_when": ["Are they affected?"], "agents": 1, "minutes": 10, **more}


def goal(db, title="Ship the shop with library Foo 2.1"):
    g = goals.create(db, title)
    db.commit()
    return g


def waiting_jobs(db):
    return db.scalar(select(func.count()).select_from(Task)) + db.scalar(select(func.count()).select_from(Investigation))


@pytest.mark.asyncio
@pytest.mark.parametrize("model_says", ["ignore", "save", "look"])
async def test_a_hundred_things_that_serve_nothing_start_nobody(db, model_says):
    """The owner's test: a hundred unrelated articles, events and discoveries. Also a model that wants to look into every one of them gets nobody."""
    goal(db)
    for i in range(100):
        governance.found(db, ("world", "thinking", "report", "overseer")[i % 4], f"Unrelated thing number {i} has happened", soon=True, start={"kind": "task"} if i % 2 else {})
    db.commit()
    chat = says(lambda what, wants: look(what, serves=0) if model_says == "look" else {"decision": model_says}, few=30)
    out = await governance.classify(db, chat)
    assert out == {"ignored" if model_says == "ignore" else "saved": 100} and len(chat.asked) == 4
    assert waiting_jobs(db) == 0 and delegation.dispatch(db) == 0 and TaskWorker().claim_one() is None
    assert db.scalar(select(func.count()).select_from(Discovery).where(Discovery.status == "new")) == 0
    assert await governance.classify(db, chat) == {}                                                    # nobody asks the model again


@pytest.mark.asyncio
async def test_what_touches_a_goal_is_looked_into_under_a_contract(db, monkeypatch):
    goal(db)
    for i in range(20):
        governance.found(db, "world", f"A company nobody knows has news {i}")
    governance.found(db, "world", "A serious hole in library Foo 2.1 was published", soon=True)
    db.commit()
    out = await governance.classify(db, says(lambda what, wants: look(what) if "Foo" in what else {}))
    assert out == {"ignored": 20, "looked into": 1}
    d = db.scalar(select(Discovery).where(Discovery.status == "authorized"))
    c = d.contract
    assert d.level == governance.LOOK and c["related_goal"].startswith("Ship the shop") and c["category"] == "world" and c["authorization"] == "policy_approved"
    assert {"investigation_id", "objective", "reason", "trigger_source", "related_goal", "expected_outcome", "success_criteria", "max_agents", "max_duration_minutes", "max_token_budget", "authorization"} <= c.keys()
    inv = db.scalar(select(Investigation))
    assert "Are they affected?" in delegation.prompt_for(inv) and "at most 10 minutes" in delegation.prompt_for(inv) and "you work alone" in delegation.prompt_for(inv)
    sent = []

    def propose(**kw):
        with SessionLocal() as s:
            t = Task(prompt=kw["params"]["prompt"], agent_ids=[], status="queued", trigger_json={**kw["params"]["context"], "type": "overseer"})
            s.add(t)
            s.commit()
            sent.append(t.id)
            return {"verdict": "ALLOW", "execution": {"status": "executed", "result": {"task_id": str(t.id)}}}
    monkeypatch.setattr("agentoodle.overseer.clients.propose_and_execute", propose)
    assert delegation.dispatch(db) == 1
    db.commit()
    assert TaskWorker().claim_one() == sent[0]


@pytest.mark.asyncio
async def test_each_condition_is_checked_whatever_the_model_wants(db):
    g = goal(db)
    kept = {"changes": {"changes": ""}, "known": {"known": True}, "objective": {"objective": ""}, "serves": {"serves": 99}}
    for k in kept:
        governance.found(db, "thinking", k, soon=True)
    db.commit()
    assert await governance.classify(db, says(lambda what, wants: look(what, **kept[what]))) == {"saved": 4}
    reasons = dict(db.execute(select(Discovery.what, Discovery.reason)).all())
    assert reasons["known"] == "It is known already." and "serves nothing" in reasons["serves"] and len(set(reasons.values())) == 4
    g.status = "done"
    governance.found(db, "thinking", "It served what is done", soon=True)
    db.commit()
    assert await governance.classify(db, says(lambda what, wants: look(what))) == {"saved": 1}


@pytest.mark.asyncio
async def test_the_day_has_room_for_so_much_and_the_rest_is_kept(db):
    goal(db)
    activities.update_settings(db, attention={"goal": 2})
    for i in range(5):
        governance.found(db, "thinking", f"Question {i} about Foo", soon=True)
    db.commit()
    assert await governance.classify(db, says(lambda what, wants: look(what))) == {"looked into": 2, "saved": 3}
    assert activities.page(db)["attention"]["budgets"]["goal"] == {"used": 2, "limit": 2}
    assert "used up" in db.scalar(select(Discovery.reason).where(Discovery.status == "saved").limit(1))
    assert db.scalar(select(func.count()).select_from(Episode).where(Episode.kind == "discovery")) >= 3   # and in memory


def test_the_same_thing_noticed_again_is_no_discovery(db):
    assert governance.found(db, "world", "Foo 3 is out") is not None and governance.found(db, "thinking", "foo 3  is OUT") is None
    assert db.scalar(select(Discovery.seen)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("start, more", [({"recurring": "0 7 * * *"}, {}), ({"capability": "change"}, {}), ({"kind": "task"}, {"agents": 5})])
async def test_what_repeats_changes_things_or_takes_many_is_for_the_person_to_allow(db, start, more):
    goal(db)
    governance.found(db, "report", "Watch Foo every day", start=start, soon=True)
    db.commit()
    assert await governance.classify(db, says(lambda what, wants: look(what, question="Shall I?", **more))) == {"asked": 1}
    d, ask = db.scalar(select(Discovery)), db.scalar(select(Activity).where(Activity.status == "needs_you"))
    assert d.level == governance.TEAM and not d.contract["authorization"] and ask.question["text"].startswith("Shall I?")
    assert governance.supervise(db) == {} and delegation.dispatch(db) == 0 and TaskWorker().claim_one() is None      # it waits, and is not thrown away meanwhile
    it = db.scalar(select(Task)) or db.scalar(select(Investigation))
    activities.answer(db, ask, 1)                                                                       # always
    assert d.status == "authorized" and d.contract["authorization"] == "owner_approved" and (activities.may_start(it) if isinstance(it, Investigation) else TaskWorker().claim_one() == it.id)
    governance.found(db, "report", "Watch Bar every day", start=start, soon=True)
    db.commit()
    assert await governance.classify(db, says(lambda what, wants: look(what, always=1, **more))) == {"looked into": 1}  # they said yes for good


@pytest.mark.asyncio
async def test_a_no_of_the_person_ends_it(db):
    goal(db)
    governance.found(db, "report", "Watch Foo every day", start={"recurring": "0 7 * * *"}, soon=True)
    db.commit()
    await governance.classify(db, says(lambda what, wants: look(what)))
    activities.answer(db, db.scalar(select(Activity).where(Activity.status == "needs_you")), 2)
    assert db.scalar(select(Discovery.status)) == "saved" and db.scalar(select(Investigation.status)) == "cancelled"


def _job(db, **trigger):
    t = Task(prompt="Look at it", agent_ids=[], status="queued", trigger_json={"type": "overseer", **trigger})
    db.add(t)
    db.commit()
    return t


def test_whoever_puts_work_into_the_line_nothing_runs_without_a_contract(db, monkeypatch):
    monkeypatch.setattr("agentoodle.capacity.parallel", lambda: 10)
    bad = [_job(db), _job(db, by="together", read_only=True), _job(db, contract=str(uuid.uuid4())), _job(db, investigation_id=str(uuid.uuid4()))]
    d = governance.grant(db, "plan", "x")
    changed = Investigation(specialty="x", title="t", objective="Something else", responsibilities=[], scope={"contract": str(d.id)}, trigger_key="k", created_by="report", depth=1, status="running", progress=[])
    db.add(changed)
    db.commit()
    bad.append(_job(db, contract=str(d.id), investigation_id=str(changed.id)))
    good = [_job(db, contract=str(d.id)), _job(db, by="owner"), Task(prompt="Mine", agent_ids=[], status="queued", trigger_json={"type": "chat"})]
    db.add(good[2])
    db.commit()
    taken = {TaskWorker().claim_one() for _ in good}
    db.expire_all()
    assert taken <= {t.id for t in good} and {t.status for t in bad} == {"cancelled"}
    assert "objective" in bad[4].error and "no contract" in bad[0].error


def _running(db, minutes=0, tokens=0, **limits):
    d = governance.grant(db, "test", "Look at it")
    d.contract = {**d.contract, "max_agents": 2, "max_duration_minutes": 10, "max_token_budget": 1000, "authorization": "policy_approved", **limits}
    t = Task(prompt="Look at it", agent_ids=[], status="running", trigger_json={"type": "overseer", "contract": str(d.id)}, started_at=now() - timedelta(minutes=minutes))
    db.add(t)
    db.flush()
    db.add(ExecutionEvent(task_id=t.id, event_type="llm.response", message="x", details={"total_tokens": tokens}))
    db.commit()
    return t


def test_who_has_used_up_what_it_got_is_told_to_answer_and_is_stopped_when_it_goes_on(db):
    fine, long, dear = _running(db, 5, 500), _running(db, 20), _running(db, 1, 1100)
    assert governance.supervise(db) == {"told to finish": 2} and governance.supervise(db) == {}
    assert {e.task_id for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == "job.told"))} == {long.id, dear.id}
    db.query(ExecutionEvent).filter(ExecutionEvent.event_type == "job.told").update({"created_at": now() - timedelta(minutes=6)})
    db.commit()
    assert governance.supervise(db) == {"stopped": 1}
    db.expire_all()
    assert (fine.status, long.status, dear.status) == ("running", "cancel_requested", "running")          # the dear one has not gone far beyond: it may be writing its answer
    assert db.scalar(select(func.count()).select_from(Task).where(Task.status == "cancel_requested")) == 1


def test_the_time_it_stood_aside_for_the_person_is_not_its_own(db):
    """Two jobs waited twenty minutes for the person's own job and were then told that their twenty minutes were used up, before their first step (2026-12-31)."""
    from agentoodle import activities
    from agentoodle.jobs import updates

    aside, back = _running(db, 20), _running(db, 20)
    db.query(ExecutionEvent).update({"created_at": now() - timedelta(minutes=20)})
    for t, kind, ago in ((aside, "task.started", 20), (aside, "agent.waiting", 19), (back, "task.started", 20), (back, "agent.waiting", 19), (back, "agent.goes_on", 4)):
        db.add(ExecutionEvent(task_id=t.id, event_type=kind, message="x", details={}, created_at=now() - timedelta(minutes=ago)))
    db.commit()
    waited, waits = activities.aside(db, aside.id)
    assert waits and 18.9 < waited / 60 < 19.1
    waited, waits = activities.aside(db, back.id)
    assert not waits and 14.9 < waited / 60 < 15.1
    assert governance.supervise(db) == {} and updates.tell(db) == 0


def test_only_so_many_agents_join_and_the_persons_own_work_has_no_number(db):
    t, mine = _running(db), Task(prompt="Mine", agent_ids=[], status="running", trigger_json={"type": "chat"})
    db.add(mine)
    db.commit()
    assert governance.helpers_left(db, t.id) == 1 and governance.helpers_left(db, mine.id) is None
    db.add(ExecutionEvent(task_id=t.id, event_type="agent.started", message="x", details={"role": "helper", "helper_name": "A"}))
    db.commit()
    assert governance.helpers_left(db, t.id) == 0


def test_work_ends_when_the_goal_it_served_is_reached_and_when_nobody_allowed_it(db):
    g, t, loose, mine = goal(db), _running(db), _job(db), Task(prompt="Mine", agent_ids=[], status="queued", trigger_json={"type": "chat"})
    d = db.get(Discovery, uuid.UUID(t.trigger_json["contract"]))
    d.intent = {"kind": "goal", "ref": str(g.id), "text": "x"}
    plan = AgentSchedule(name="Self-made check", cron_expression="0 7 * * *", prompt="Check it", agent_ids=[], next_run_at=now(), plan_json={"cognition": {"read_only": True}})
    theirs = AgentSchedule(name="Theirs", cron_expression="0 7 * * *", prompt="Check it", agent_ids=[], next_run_at=now())
    old = Investigation(specialty="x", title="t", objective="An old idea", responsibilities=[], scope={}, trigger_key="k", created_by="core", depth=1, status="waiting", progress=[])
    ordered = Investigation(specialty="x", title="t", objective="They ordered it", responsibilities=[], scope={}, trigger_key="k2", created_by="owner", depth=1, status="waiting", progress=[])
    db.add_all([mine, plan, theirs, old, ordered])
    db.flush()
    db.add(Activity(source="idea", title="An old idea", status="waiting", investigation_id=old.id))
    db.commit()
    out = governance.supervise(db)
    assert out == {"stopped": 1, "plans switched off": 1, "investigations ended": 1, "ideas put away": 1} and t.status == "running"
    assert (loose.status, plan.enabled, theirs.enabled, old.status, ordered.status, mine.status) == ("cancelled", False, True, "cancelled", "waiting", "queued")
    assert {"An old idea", "Look at it"} <= set(db.scalars(select(Discovery.what).where(Discovery.status == "saved")))     # the ideas are kept
    g.status = "done"
    db.commit()
    assert governance.supervise(db) == {"stopped": 1} and "goal it served" in t.error


def test_an_idea_of_the_overseer_is_noticed_and_a_step_of_the_persons_plan_runs(db):
    from agentoodle.models import Agent
    from agentoodle.overseer import gateway
    from agentoodle.overseer.models import OverseerProposal

    if db.scalar(select(Agent).where(Agent.is_system.is_(True))) is None:
        db.add(Agent(name=f"Lead {uuid.uuid4()}", role="lead", is_system=True, status="active"))
        db.commit()
    p = lambda corr, action="web_research", **prm: OverseerProposal(proposer="overseer", action=action, target="", params={"prompt": "What does the new Foo change?", **prm}, action_hash="h", reason="r", correlation_id=corr)  # noqa: E731
    assert "task_id" not in gateway._create_task(db, p("abc", context={"about": "world"})) and "schedule_id" not in gateway._create_monitor(db, p("abc", "create_monitor_workflow", prompt="Check", cron="0 * * * *"))
    db.commit()
    assert db.scalar(select(func.count()).select_from(Task)) == 0 and set(db.scalars(select(Discovery.source))) == {"world", "overseer"}
    made = gateway._create_task(db, p("plan:1"))
    db.commit()
    assert TaskWorker().claim_one() == uuid.UUID(made["task_id"])


def test_what_is_over_allows_nothing_more(db):
    t = _running(db)
    activities.follow(db)
    t.status, t.finished_at, t.result = "completed", now(), {"final_output": "x"}
    db.commit()
    activities.follow(db)
    assert db.scalar(select(Discovery.status)) == "over" and "does not hold" in governance.refused(db, t)


def test_the_thinking_only_notes_what_could_be_looked_into(db):
    import asyncio

    from agentoodle.cognition.kernel import Kernel

    k, ep = Kernel(), mem.record(db, "rss", "news.item", "Foo 2.1 has a hole", {})

    async def chat(role, messages, schema="json"):
        return {"content": json.dumps({"items": [{"index": 0, "assessment": "a", "suggest": None, "hypotheses": [], "look_into": "Does the shop use Foo 2.1?"}]})}
    k._chat = chat
    asyncio.run(k.think(db, [(ep, {"relevance": 0})]))
    db.commit()
    assert db.scalar(select(Discovery.source)) == "world" and waiting_jobs(db) == 0


def test_the_numbers_are_the_persons(db):
    said = activities.update_settings(db, attention={"world": 1, "nonsense": 5}, contract={"max_agents": 0})
    assert said["attention"] == {"goal": 10, "project": 10, "world": 1, "opportunistic": 0} and said["contract"]["max_agents"] == 1
    assert activities.get_settings(db)["attention"]["world"] == 1
