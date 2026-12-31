"""What lies ahead stands in one list, whoever keeps it; and every guess has its day (plan of the memory, 4.2 and 4.3)."""
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from agentoodle import ahead, governance, together
from agentoodle.agents import owner_model
from agentoodle.cognition import goals, reasoning
from agentoodle.cognition.models import Episode, Goal, Hypothesis, Judgement
from agentoodle.db import SessionLocal
from agentoodle.evomind import personal
from agentoodle.llm import judge
from agentoodle.models import AgentSchedule, ChatMessage, ChatSession
from agentoodle.overseer.models import OverseerPlan
from agentoodle.timeutil import now


class Model:
    """Reads what was written; the test says what it finds."""
    def __init__(self, new=(), changed=()):
        self.new, self.changed, self.asked = list(new), list(changed), []

    async def chat(self, messages, **k):
        self.asked.append(messages[1]["content"])
        return {"content": json.dumps({"new": [{**dict.fromkeys(("for_whom", "due", "upon", "done_when"), ""), "private": False, **n} for n in self.new], "changed": self.changed})}


@pytest.fixture
def db():
    judge._known.clear()
    tables = (ChatMessage, ChatSession, Goal, AgentSchedule, OverseerPlan, Hypothesis, Judgement, Episode)
    with SessionLocal() as s:
        for t in tables:
            s.execute(delete(t))
        personal.held(s, ahead.KEY).value = {"at": (now() - timedelta(hours=1)).isoformat()}
        s.commit()
        yield s
        s.rollback()
        for t in tables:
            s.execute(delete(t))
        personal.held(s, ahead.KEY).value = {}
        s.commit()


def says(db, text, ago=10):
    session = ChatSession(title="t")
    db.add(session)
    db.flush()
    db.add(ChatMessage(session_id=session.id, role="user", content=text, created_at=now() - timedelta(minutes=ago)))
    db.commit()


BANK = {"words": "I must call the bank next week", "what": "Call the bank", "due": "2027-01-08"}


@pytest.mark.asyncio
async def test_what_they_mean_to_do_is_read_out_of_what_they_write(db):
    says(db, "What is the weather? By the way, I must call the bank next week.")
    model = Model([BANK, {"words": "I want a yacht", "what": "Buy a yacht"}])                    # the second was never written
    assert await ahead.learn(db, model) == {"read": 1, "new": 1}
    [i] = ahead.intentions(db)
    assert i["what"] == "Call the bank" and i["sentence"] == BANK["words"] and i["due"].startswith("2027-01-08") and i["state"] == "open"
    assert await ahead.learn(db, model) == {"read": 0, "new": 0} and len(model.asked) == 1       # nothing new was written: no model is asked
    [e] = [e for e in ahead.everything(db) if e["kind"] == "intention"]
    assert e["due"].startswith("2027-01-08T23:59") and e["sentence"] == BANK["words"]
    assert any(g["text"] == "They mean to: Call the bank" for g in governance.intents(db))       # work for it is work they want
    assert ahead.for_the_thought(db)[0]["they mean to"] == "Call the bank"


@pytest.mark.asyncio
async def test_done_goes_into_the_log_and_given_up_keeps_why(db):
    says(db, "I must call the bank next week. When the new model is out I want to try it.", ago=30)
    await ahead.learn(db, Model([BANK, {"words": "When the new model is out I want to try it", "what": "Try the new model", "upon": "the new model is out"}]))
    a, b = ahead.intentions(db)
    says(db, "I called the bank. And forget the model, too expensive.")
    await ahead.learn(db, Model(changed=[{"id": a["id"], "state": "done", "due": "", "why": "I called the bank"}, {"id": f"[{b['id']}]", "state": "abandoned", "due": "", "why": "too expensive"}]))
    a, b = ahead.intentions(db)
    assert (a["state"], b["state"], b["history"][-1]["why"]) == ("done", "abandoned", "too expensive")
    e = db.scalar(select(Episode).where(Episode.kind == "intention.done"))
    assert e is not None and "bank" not in f"{e.summary}{e.data}"                                # the words are the person's and stay in their vault
    assert not [x for x in ahead.everything(db) if x["kind"] == "intention"]


@pytest.mark.asyncio
async def test_a_model_that_cannot_be_reached_is_asked_again(db):
    says(db, "I must call the bank next week.")

    class Gone:
        async def chat(self, *a, **k):
            raise RuntimeError("no connection")
    assert await ahead.learn(db, Gone()) == {"read": 0, "new": 0}
    assert (await ahead.learn(db, Model([BANK])))["new"] == 1


@pytest.mark.asyncio
async def test_one_list_and_what_is_next(db):
    says(db, "I must call the bank next week.")
    await ahead.learn(db, Model([{**BANK, "due": f"{now() + timedelta(days=2):%Y-%m-%d}"}]))
    db.add(Goal(title="Learn Dutch", due=now() - timedelta(days=1)))
    db.add(AgentSchedule(name="Tea", cron_expression="0 9 * * *", prompt="x", enabled=True, next_run_at=now() + timedelta(hours=1), plan_json={"action": "notify", "message": "Drink tea"}))
    db.add(OverseerPlan(goal="Follow up", steps=[{"status": "waiting", "when": (now() + timedelta(days=20)).isoformat()}], status="active"))
    db.commit()
    assert goals.active(db)
    assert {e["kind"] for e in ahead.everything(db)} == {"intention", "goal", "reminder", "plan"}
    seen = ahead.next_for_you(db)
    assert [e["what"] for e in seen["items"]] == ["Learn Dutch", "Call the bank"] and seen["items"][0]["late"] and seen["elsewhere"] == 2
    # not now: it rests, for the thought as well; never: it does not come back
    ident = seen["items"][1]["id"]
    assert ahead.answer(db, ident, "later")["ok"]
    assert [e["what"] for e in ahead.next_for_you(db)["items"]] == ["Learn Dutch"] and ahead.for_the_thought(db) == []
    assert ahead.answer(db, ident, "do")["ask"] == "Call the bank"
    assert ahead.answer(db, ident, "never")["state"] == "never"
    says(db, "I must call the bank next week.", ago=5)
    assert (await ahead.learn(db, Model([BANK])))["new"] == 0
    assert not ahead.answer(db, "goal:1", "never")["ok"]


def test_the_page_can_ask_for_it(db):
    from agentoodle.main import app

    with personal.vault_session() as _:
        pass
    personal.held(db, ahead.KEY).value = {"at": now().isoformat(), "items": [{"id": "abc", "what": "Water the plants", "state": "open", "at": now().isoformat(), "history": []}]}
    db.commit()
    with TestClient(app) as c:
        assert c.get("/api/v1/together/next").json()["items"][0]["what"] == "Water the plants"
        assert c.post("/api/v1/together/ahead/intention:abc", json={"answer": "done"}).json() == {"ok": True, "state": "done"}
        assert c.get("/api/v1/together/ahead").json() == []
        assert c.post("/api/v1/together/ahead/intention:nothing", json={"answer": "done"}).status_code == 404


@pytest.mark.asyncio
async def test_the_memory_tool_tells_it(db):
    from agentoodle.core import memory

    personal.held(db, ahead.KEY).value = {"at": now().isoformat(), "items": [{"id": "abc", "what": "Water the plants", "state": "open", "at": now().isoformat(), "history": []}]}
    db.commit()
    assert (await memory.run({"action": "ahead"}, None))["ahead"][0]["what"] == "Water the plants"


def test_the_thought_sees_it_and_wakes_for_it(db):
    before = together._mark(together.picture(db))
    personal.held(db, ahead.KEY).value = {"at": now().isoformat(), "items": [{"id": "abc", "what": "Water the plants", "sentence": "s", "state": "open", "at": now().isoformat(), "history": []}]}
    db.commit()
    seen = together.picture(db)
    assert seen["THEY_MEAN_TO"][0]["they mean to"] == "Water the plants" and together._mark(seen) != before


# ------------------------------------------------------------------------------------------------ every guess has its day
def guesses(db, question, old):
    g = reasoning.open_question(db, question, [{"statement": "The disk is full"}, {"statement": "The network is down"}], "job")
    for h in reasoning.group(db, g):
        h.created_at = now() - old
    db.commit()
    return g


@pytest.mark.asyncio
async def test_a_guess_is_looked_at_on_its_day_once(db):
    young, due = guesses(db, "Why did the backup stop?", timedelta(days=1)), guesses(db, "Why was the upload slow?", timedelta(days=6))
    asked = []

    async def ask(role, messages, schema=None):
        asked.append(messages[1]["content"])
        n = [h.statement for h in sorted(reasoning.group(db, due), key=lambda h: str(h.id))].index("The disk is full") + 1
        return {"content": json.dumps({"verdicts": [{"q": 1, "n": n, "true": True, "evidence": "0 bytes free was reported"}]})}
    assert await reasoning.settle_due(db, ask) == {"looked_at": 1, "settled": 1}
    assert "upload" in asked[0] and "backup" not in asked[0]
    assert {h.statement: h.status for h in reasoning.group(db, due)} == {"The disk is full": "supported", "The network is down": "refuted"}
    assert {h.status for h in reasoning.group(db, young)} == {"open"}
    assert db.scalars(select(Judgement.outcome)).all().count(True) == 1                          # how often such a guess is right is counted
    assert await reasoning.settle_due(db, ask) == {} and len(asked) == 1


@pytest.mark.asyncio
async def test_nothing_shown_stays_open_until_it_is_let_go(db):
    g = guesses(db, "Why was the upload slow?", timedelta(days=6))

    async def ask(role, messages, schema=None):
        return {"content": json.dumps({"verdicts": [{"q": 1, "n": 1, "true": True, "evidence": ""}]})}                   # without what shows it a verdict does not count
    assert await reasoning.settle_due(db, ask) == {"looked_at": 1, "settled": 0}
    assert {h.status for h in reasoning.group(db, g)} == {"open"} and await reasoning.settle_due(db, ask) == {}
    assert reasoning.let_go(db, now() - timedelta(days=5)) == 2


def test_owner_model_still_reads_the_same_messages(db):
    says(db, "I must call the bank next week.")
    assert [s["text"] for s in owner_model.signals(db, now() - timedelta(hours=1))] == ["I must call the bank next week."]
