import asyncio
"""The platform finds things out on its own, tells the owner, learns from the answer, and notices when it goes quiet."""
import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from agentoodle.cognition import delegation, explorer, memory as mem, proactive, vitals
from agentoodle.cognition.models import Cursor, Episode, InterestStat, Investigation, Suggestion, utcnow
from agentoodle.db import SessionLocal
from agentoodle.models import Agent, AgentSchedule, ChatMessage, ChatSession, ExecutionEvent, Task
from agentoodle.overseer import models as _ov  # noqa: F401
from agentoodle.overseer.models import OverseerMessage, WatchTopic


def _says(db, text):
    s = ChatSession(title="t")
    db.add(s)
    db.flush()
    db.add(ChatMessage(session_id=s.id, role="user", content=text))
    db.commit()


def _chat(*questions):
    async def chat(role, messages, schema=None):
        if messages[1]["content"].startswith("QUESTION: "):
            return {"content": json.dumps({"answerable": "no" if "our own" in messages[1]["content"] else "yes"})}
        said = json.loads(messages[1]["content"])
        if "SIGNALS" in said:
            chat.signals = said["SIGNALS"]
            return {"content": json.dumps({"doing": [{"signals": [n], "doing": "Builds software that searches documents by meaning", "hard": "speed"}
                                                     for n in range(len(said["SIGNALS"]))]})}
        chat.seen, chat.rounds = said, getattr(chat, "rounds", 0) + 1
        return {"content": json.dumps({"questions": list(questions)})}
    return chat


def _q(question, area="Vector databases", signal=0, **k):
    return {"signal": signal, "relation": "new", "area": area, "question": question, "why": "It makes your search faster.", **k}


@pytest.mark.asyncio
async def test_a_round_sends_one_read_only_specialist_for_a_question_fit_to_ask_in_public(monkeypatch):
    monkeypatch.setattr(explorer, "_private_names", lambda: {"ramesh"})
    with SessionLocal() as db:
        _says(db, "Help me choose an index for my document search in PostgreSQL")
        db.add(Episode(source="workspace", kind="file.changed", summary="x", data={"path": r"C:\work\shop\tests\test_models.py"}, entities=[], severity=1, ts=utcnow()))
        db.commit()
        out = await explorer.step(db, _chat(
            _q("What does Ramesh think about pgvector index types this year?"), _q(r"What is in C:\Users\me\secret\plan.md about pgvector?"),
            _q("How many of our own tests did pass since yesterday?"), _q("Is test_models.py slower than other test files here?"), _q("Which signal does not exist but is asked about anyway?", signal=99), _q("Which pgvector index type is fastest for one million rows?")))
        assert out["exploring"] == "Which pgvector index type is fastest for one million rows?"
        inv = db.scalar(select(Investigation))
        assert inv.capability == "read" and inv.scope["area"] == "Vector databases" and "It makes your search faster." in delegation.prompt_for(inv)
        inv.status = "done"
        again = await explorer.step(db, _chat(_q("Which pgvector index type is the fastest for one million rows?", area="Search")))
        assert "exploring" not in again                                             # never the same again


@pytest.mark.asyncio
async def test_nothing_going_on_asks_no_model():
    async def never(*a):
        raise AssertionError("asked")
    with SessionLocal() as db:
        assert "note" in await explorer.step(db, never)


@pytest.mark.asyncio
async def test_what_the_owner_found_useful_leads_and_new_areas_still_get_turns():
    with SessionLocal() as db:
        _says(db, "Help me choose an index for my document search in PostgreSQL")
        db.add_all([InterestStat(kind=explorer.kind_of("Databases"), accepted=6, dismissed=0), InterestStat(kind=explorer.kind_of("Celebrity news"), accepted=0, dismissed=9)])
        db.commit()
        picked = []
        for i in range(60):
            chat = _chat(_q(f"Which database release {i} matters most now?", area="Databases"), _q(f"Which famous actor {i} was on stage today?", area="Celebrity news"),
                         _q(f"Which soil sensor {i} works without mains power?", area="Farming"))
            monkey = await explorer.step(db, chat)
            picked.append(monkey["area"])
            for inv in db.scalars(select(Investigation)):
                db.delete(inv)
            db.commit()
        assert picked.count("Databases") > picked.count("Farming") > picked.count("Celebrity news")


def _found(db, area="Vector databases", severity=4):
    inv = Investigation(specialty="explorer", title="Vector Explorer", objective="Which index is fastest?", responsibilities=[], capability="read", trigger_key=f"k{utcnow().timestamp()}",
                        created_by="explorer", depth=1, status="done", finished_at=utcnow(), progress=[], scope={"area": area, "why": "You are choosing one."}, outcome="HNSW",
                        findings=[{"title": "HNSW is 5 times faster", "severity": severity, "evidence": "https://example.org/bench", "recommendation": "Use HNSW."}])
    db.add(inv)
    db.commit()
    return inv


def test_a_finding_reaches_the_owner_with_its_source_and_can_be_answered():
    with SessionLocal() as db:
        _found(db)
        assert [s.delivery for s in proactive.run(db, [])] == ["now"]
        db.commit()
        m = db.scalar(select(OverseerMessage).where(OverseerMessage.thread == "discoveries"))
        assert "HNSW is 5 times faster" in m.text and "https://example.org/bench" in m.text and "You are choosing one." in m.text
        assert proactive.run(db, []) == []                                          # said once
        from agentoodle.overseer.chat import _answer_question
        done = asyncio.run(_answer_question(db, "Useful", "discoveries", str(m.id)))
        assert "more of this" in done["reply"] and db.get(InterestStat, explorer.kind_of("Vector databases")).accepted == 1
        assert db.scalar(select(Suggestion)).status == "accepted"


def test_interrupting_costs_more_with_every_message_of_the_day():
    with SessionLocal() as db:
        c = proactive.Candidate("topic.x", "t", "b", 0.6, "k")
        assert proactive.decide(db, c, True, 0, 5)[1] == "now" and proactive.decide(db, c, True, 4, 5)[1] == "briefing"


def test_a_job_stopped_by_hand_is_no_news_and_the_same_failure_is_said_once():
    with SessionLocal() as db:
        eps = [mem.record(db, "jobs", "job.finished", f"Job failed: fetch page {i}", {"ok": False, "status": "failed", "task_id": str(i)}) for i in range(3)]
        eps.append(mem.record(db, "jobs", "job.finished", "Job cancelled: something", {"ok": False, "status": "cancelled"}))
        keys = {c.dedupe_key for c in proactive.candidates(db, [(e, {"relevance": 0}) for e in eps])}
        assert len(keys) == 1


def test_an_area_found_useful_twice_is_offered_an_agent_and_a_yes_makes_it():
    with SessionLocal() as db:
        _found(db)
        db.query(Investigation).update({"finished_at": utcnow() - timedelta(days=5)})
        db.add(InterestStat(kind=explorer.kind_of("Vector databases"), accepted=2, dismissed=0))
        db.commit()
        made = proactive.run(db, [])
        assert [s.kind for s in made] == [explorer.KEEP] and made[0].delivery == "now"
        db.commit()
        from agentoodle.overseer.chat import _answer_question
        m = db.scalar(select(OverseerMessage).where(OverseerMessage.thread == "discoveries"))
        assert db.scalar(select(Agent).where(Agent.name == "Vector databases Watcher")) is None          # not before the yes
        assert "Vector databases Watcher" in asyncio.run(_answer_question(db, "Yes, keep an agent on it", "discoveries", str(m.id)))["reply"]
        s = db.scalar(select(AgentSchedule))
        assert db.scalar(select(Agent).where(Agent.name == "Vector databases Watcher")) and s.plan_json["cognition"]["read_only"] is True
        assert explorer.offers(db) == []


def test_failed_tries_do_not_use_up_the_day(monkeypatch):
    monkeypatch.setattr(delegation, "_propose", lambda inv: {"verdict": "ALLOW", "proposal_id": "p", "execution": {"status": "executed", "result": {"task_id": None}}})
    with SessionLocal() as db:
        def add(status, n, **k):
            for i in range(n):
                db.add(Investigation(specialty="x", title="t", objective="o", responsibilities=[], scope={}, capability="read", trigger_key=f"{status}{i}", created_by="core", depth=1,
                                     status=status, progress=[], **k))
        add("failed", 9, proposal_id="p")
        add("waiting", 1)
        db.commit()
        assert delegation.dispatch(db) == 1
        add("done", 8, proposal_id="p")
        db.query(Investigation).filter(Investigation.status == "running").update({"status": "done"})
        add("waiting", 1)
        db.commit()
        assert delegation.dispatch(db) == 0


def _history(db, silent_beats):
    start = utcnow() - timedelta(hours=200)
    for i in range(100):
        db.add(Episode(source="overseer", kind="heartbeat", summary="h", data={}, entities=[], severity=0, ts=start + timedelta(hours=i)))
        if i % 3 == 0 and i < 100 - silent_beats:
            db.add(Episode(source="rss", kind="news.relevant", summary="n", data={}, entities=[], severity=1, ts=start + timedelta(hours=i, minutes=5)))
    db.commit()


def test_an_ability_that_goes_quiet_is_noticed_repaired_and_the_repair_is_checked():
    with SessionLocal() as db:
        _history(db, 40)
        db.add(WatchTopic(topic="Rail", keywords=["Rail Cargo"], project="auto · Work · L8", sources=["rss"], enabled=False))
        db.commit()
        assert vitals.check(db)["repaired"] == ["news"]
        assert db.scalar(select(WatchTopic)).enabled is True
        assert vitals.check(db) == {"repaired": [], "back": [], "still": []}         # once, then it waits for the result
        db.add(Episode(source="rss", kind="news.relevant", summary="n", data={}, entities=[], severity=1, ts=utcnow() + timedelta(seconds=1)))
        db.commit()
        assert vitals.check(db)["back"] == ["news"]
        assert "works again" in db.scalar(select(Suggestion).where(Suggestion.kind == "self.health")).title


def test_what_cannot_work_is_repaired_without_waiting_for_the_silence():
    with SessionLocal() as db:
        db.add(WatchTopic(topic="Rail", keywords=["Rail Cargo"], project="auto · Work · L8", sources=["rss"], enabled=False))
        db.commit()
        assert vitals.check(db)["repaired"] == ["news"] and db.scalar(select(WatchTopic)).enabled is True


def test_a_computer_that_was_off_is_not_an_ability_that_stopped():
    with SessionLocal() as db:
        _history(db, 2)                                                             # 100 hours without any heartbeat follow
        assert vitals.quiet(db) == []


def test_a_part_that_fails_again_and_again_is_told_once():
    with SessionLocal() as db:
        for _ in range(6):
            vitals.failed(db, "watching a folder", ValueError("integer out of range"))
        assert len(list(db.scalars(select(Suggestion)))) == 1
        vitals.worked(db, "watching a folder")
        assert db.get(Cursor, "vitals").data["parts"] == {}


def test_a_long_job_says_where_it_is_and_less_often_with_time():
    from agentoodle.jobs import updates

    with SessionLocal() as db:
        t = Task(prompt="Compare ten suppliers", agent_ids=[], status="running", plan_json={"agents": [{"key": "find_suppliers"}, {"key": "compare"}, {"key": "report"}]})
        db.add(t)
        db.flush()
        began = utcnow() - timedelta(minutes=12)
        for i, (kind, d) in enumerate((("task.started", {}), ("node.running", {"node": "find_suppliers", "state": "running"}), ("node.succeeded", {"node": "find_suppliers", "state": "succeeded"}),
                        ("node.running", {"node": "compare", "state": "running"}))):
            db.add(ExecutionEvent(event_type=kind, message=kind, task_id=t.id, details=d, created_at=began + timedelta(seconds=i)))
        db.commit()
        assert updates.tell(db) == 1 and updates.tell(db) == 0
        text = db.scalar(select(OverseerMessage)).text
        assert "1 of 3 steps done (last: find suppliers)" in text and "Now: compare" in text
        assert updates.tell(db, utcnow() + timedelta(minutes=9)) == 1                # 20 minutes in


@pytest.mark.asyncio
async def test_a_preference_is_asked_only_before_long_work_with_an_open_choice(monkeypatch):
    from agentoodle.chatcaps import preferences as p

    reply = {"answered": "no", "words": "", "size": "long", "settled": "", "open_choice": "market", "question": "Which market?", "options": ["India", "Europe"]}

    async def ask(system, facts, schema, model, tokens):
        return dict(reply)
    monkeypatch.setattr(p, "_ask", ask)
    asked = await p.question("Compare suppliers", [], "", None)
    assert asked == {"question": "Which market?", "options": ["India", "Europe", p.DECIDE]}
    for change in ({"size": "quick"}, {"open_choice": ""}, {"options": ["India"]}, {"answered": "yes", "words": "Compare"}):
        old = dict(reply)
        reply.update(change)
        assert await p.question("Compare suppliers", [], "", None) is None
        reply.clear()
        reply.update(old)
    reply.update(size="ongoing")                             # it would go wrong again at every run
    assert await p.question("Watch suppliers", [], "", None) == asked
    reply.update(size="long")
    reply.update(answered="yes", words="Compare suppliers")                        # the request itself is not an answer
    assert await p.question("Compare suppliers", [], "", None) == asked
    reply.update(answered="yes", words="in India")                                 # words nobody said settle nothing
    assert await p.question("Compare suppliers", [], "", None) == asked
    assert (await p.answered({**asked, "request": "Compare suppliers"}, "India", None)).startswith("Compare suppliers\n\nWhich market? India")
    reply.clear()
    reply["reply_is"] = "other"
    assert await p.answered({**asked, "request": "Compare suppliers"}, "What time is it?", None) is None


def test_only_names_of_files_are_taken_from_window_titles():
    from agentoodle.cognition.fsscan import files_in_title

    assert files_in_title("budget.xlsx - Excel") == ["budget.xlsx"] and files_in_title("*notes.txt - Notepad") == ["notes.txt"]
    assert files_in_title("My bank - account 1234 - Edge") == [] and files_in_title("https://a.b/c.html - Edge") == []


def test_the_evening_summary_tells_what_was_kept_for_it():
    from agentoodle.overseer import briefing

    with SessionLocal() as db:
        db.add(Suggestion(kind="topic.x", title="A quieter fan exists", body="b", score=0.2, delivery="briefing"))
        db.commit()
        f = briefing.facts(db, utcnow() - timedelta(hours=12), utcnow())
        assert "What I found for you:" in briefing.template(f, "evening") and "A quieter fan exists" in briefing.template(f, "evening")


@pytest.mark.asyncio
async def test_questions_are_asked_from_what_the_person_does_and_once_more_when_none_fits(monkeypatch):
    monkeypatch.setattr(explorer, "_private_names", lambda: set())
    monkeypatch.setattr(explorer, "signals", lambda db: ["Files worked on in secret-project: billing_v2.py"])
    with SessionLocal() as db:
        chat = _chat(_q("How fast is our own billing job compared with yesterday?"))
        got = await explorer.step(db, chat)
        assert "exploring" not in got and chat.rounds == 3                          # tried again, not at once given up for hours
        assert chat.seen["REJECTED"] == ["How fast is our own billing job compared with yesterday?"]
        assert "billing_v2" not in json.dumps(chat.seen) and "searches documents" in chat.seen["DOING"][0]


def test_only_news_that_touches_their_work_is_a_signal():
    from agentoodle.overseer.events import emit

    with SessionLocal() as db:
        emit(db, source="overseer", kind="news.touches", message="m", data={"title": "Agent engine 2.0 released"})
        emit(db, source="rss", kind="news.relevant", message="A tobacco rule", data={"title": "A tobacco rule"})
        news = [s for s in explorer.signals(db) if s.startswith("In the news")]
    assert news == ["In the news: Agent engine 2.0 released"]


def test_a_finding_carries_the_page_that_was_really_read_or_does_not_ask_for_attention():
    result = {"outputs": [{"tools_used": [{"name": "web", "result": {"items": [
        {"title": "Ruff 1.0 released", "url": "https://example.org/ruff", "text": "The Ruff linter checks Python code ten times faster"},
        {"title": "Weather", "url": "https://example.org/rain", "text": "It rains"}]}}]}]}
    pages = delegation._pages(result)
    good = delegation.with_source({"title": "Ruff checks Python faster", "severity": 4, "evidence": "[1] The linter checks code ten times faster [1]"}, pages)
    assert good["severity"] == 4 and good["evidence"].endswith("https://example.org/ruff") and "[1]" not in good["evidence"]
    for made_up in ("https://invented.example/ruff9", "[3]", ""):
        bad = delegation.with_source({"title": "Foobar 9 is out", "severity": 5, "evidence": made_up}, pages)
        assert bad["severity"] == 2 and bad["unproven"] and "http" not in bad["evidence"]


def test_after_a_pause_one_update_not_all_the_missed_ones():
    from datetime import datetime, timedelta, timezone

    from agentoodle.db import SessionLocal
    from agentoodle.jobs import updates
    from agentoodle.models import ExecutionEvent, Task

    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        for t in db.query(Task).filter(Task.status == "running"):
            t.status = "cancelled"
        task = Task(prompt="a long job", status="running")
        db.add(task)
        db.flush()
        db.add(ExecutionEvent(task_id=task.id, event_type="task.started", message="s", created_at=now - timedelta(minutes=97)))
        db.commit()
        assert [updates.tell(db, now + timedelta(minutes=m)) for m in (0, 1, 2, 60)] == [1, 0, 0, 0]
        assert updates.tell(db, now + timedelta(minutes=100)) == 1
        task.status = "completed"
        db.commit()
