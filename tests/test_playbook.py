"""The agents learn from every run, in their own words (overseer/playbook.py)."""
import asyncio
import uuid

import pytest

from agentoodle.db import SessionLocal, init_db
from agentoodle.llm import judge
from agentoodle.evomind.storage import EvoAssertion
from agentoodle.models import Task
from agentoodle.overseer import learning, playbook
from agentoodle.services.execution_events import add_execution_event


@pytest.fixture
def db(monkeypatch):
    init_db()
    monkeypatch.setattr(playbook, "_embed", lambda text: [1.0, 0.0])
    with SessionLocal() as s:
        s.query(EvoAssertion).filter(EvoAssertion.kind == playbook.NODE).delete()
        s.commit()
        yield s
        s.rollback()
        s.query(EvoAssertion).filter(EvoAssertion.kind == playbook.NODE).delete()
        s.commit()


def _job(db, prompt="find jobs"):
    t = Task(prompt=prompt, status="completed", result={"final_output": "7 jobs"})
    db.add(t)
    db.flush()
    add_execution_event(db, "llm.response", "", task_id=t.id, details={"thinking_preview": "57 have no time, I drop them", "assistant_text_preview": ""})
    add_execution_event(db, "tool.completed", "", task_id=t.id, details={"tool": "web_collect", "arguments": {"query": "x"}, "ok": True, "result_preview": "64 found"})
    db.commit()
    return t


def _says(monkeypatch, grade, learned, wrong=False):
    seen = []

    async def ask(system, user, schema, **kw):
        seen.append(user)
        if schema is playbook._GRADE_SHAPE:
            return {"why": "57 lost", "right": grade >= 50, "before_was_wrong": wrong, "grade": grade}
        return {"guide": learned["guide"]} if schema is playbook._GUIDE_SHAPE else learned
    monkeypatch.setattr(judge, "ask", ask)
    return seen


def test_a_job_that_counts_as_done_teaches_too_and_the_next_one_reads_it(db, monkeypatch):
    seen = _says(monkeypatch, 40, {"used": [], "seen": [{"note": "Say what you leave out and why.", "tool": ""}, {"note": "Its hits are already of the last day.", "tool": "web_collect"},
                                                      {"note": "For a tool nobody used.", "tool": "nonsense"}], "guide": "Hand on all of them."})
    out = asyncio.run(playbook.learn(db, _job(db), "job search"))
    assert "57 have no time" in seen[0] and "64 found" in seen[0] and "7 jobs" in seen[0]                # thought, tool result and answer were read
    assert out["grade"] == 40 and out["new_notes"] == 3
    assert len(seen) == 4 and "find jobs" not in seen[2] + seen[3] and "Say what you leave out" in seen[2]           # the guide is written without the request in sight
    nxt = Task(prompt="find jobs again", status="running")
    db.add(nxt)
    db.commit()
    said, _ = playbook.offer(db, str(nxt.id), nxt.prompt)
    assert "Hand on all of them." in said and "Say what you leave out" in said and "of the last day" not in said          # what is known about a tool comes with its first result
    assert playbook.about_tools(db, ["web_collect"]) == "Hand on all of them." and playbook.about_tools(db, ["file_read"]) == ""
    book = playbook.of_kind(db, "job search")
    _, offered = playbook.run_of(db, nxt)
    assert offered["version"] == book["guide"]["version"] == 1 and set(offered["notes"]) >= {n["id"] for n in book["notes"]}


def test_a_worse_guide_is_taken_back_and_not_written_again(db, monkeypatch):
    book = playbook._blank("k")
    playbook.graded(book, 0, 70)
    assert playbook.rewrite(book, "new way") and book["guide"]["version"] == 1
    assert not playbook.rewrite(book, "another") and playbook.graded(book, 1, 50) == ""                  # one at a time; one run says little
    assert playbook.graded(book, 1, 60) == "taken back" and book["guide"]["version"] == 0 and book["worse"] == ["new way"]
    assert not playbook.rewrite(book, "new way") and playbook.rewrite(book, "better way") and book["guide"]["version"] == 2
    playbook.graded(book, 2, 70)
    assert playbook.graded(book, 2, 90) == "kept" and book["guide"]["text"] == "better way" and book["before"] is None


def test_notes_are_counted_one_by_one_and_a_harmful_one_goes(db, monkeypatch):
    book = playbook._blank("k")
    assert playbook.add(book, "good") and playbook.add(book, "bad") and not playbook.add(book, "Good ")
    good, bad = (n["id"] for n in book["notes"])
    for _ in range(2):
        playbook.count(book, {good: "helped", bad: "harmed"})
    assert [(n["text"], n["helped"]) for n in book["notes"]] == [("good", 2)]


def test_only_notes_that_were_offered_are_counted_and_no_answer_changes_nothing(db, monkeypatch):
    _says(monkeypatch, 80, {"used": [], "seen": [{"note": "first", "tool": ""}], "guide": ""})
    asyncio.run(playbook.learn(db, _job(db), "k"))
    note = playbook.of_kind(db, "k")["notes"][0]["id"]
    _says(monkeypatch, 80, {"used": [{"id": note, "did": "harmed"}], "seen": [], "guide": ""})
    asyncio.run(playbook.learn(db, _job(db), "k"))
    assert playbook.of_kind(db, "k")["notes"][0]["hurt"] == 0

    async def silent(*a, **k):
        return None
    monkeypatch.setattr(judge, "ask", silent)
    assert asyncio.run(playbook.learn(db, _job(db), "k")) == {} and len(playbook.of_kind(db, "k")["notes"]) == 1


def test_a_book_keeps_all_of_its_vector_and_the_guide_of_a_tool_is_told(db):
    """After the move to EvoMind the vectors were cut to 80 numbers and no book was ever found again, and what was learned about the tools was told to nobody (2026-12-29)."""
    playbook._save(db, {**playbook._blank("k"), "embedding": [1.0] + [0.0] * 1023, "notes": [{"id": f"n{i}", "text": "x" * 9000, "helped": 0, "hurt": 0} for i in range(120)]})
    playbook._save(db, {**playbook._blank(tool="web"), "guide": {"text": "Read the page itself.", "version": 1, "grades": []}})
    db.commit()
    book = playbook.of_kind(db, "k")
    assert len(book["embedding"]) == 1024 and len(book["notes"]) == 120 and len(book["notes"][-1]["text"]) == 9000
    assert playbook.about_tools(db, ["web", "unknown"]) == "Read the page itself."


def test_a_repeated_job_counts_as_the_same_procedure_even_with_other_looks_in_between(monkeypatch):
    """Seen live: one job done three times became three procedures with one success each, so nothing was ever trusted."""
    from agentoodle.overseer.models import OverseerProcedure

    init_db()
    monkeypatch.setattr(learning, "_embed", lambda text: None)
    shape = lambda *tools: [(t, "") for t in tools]  # noqa: E731
    with SessionLocal() as s:
        p = OverseerProcedure(kind="k", signature="first-run", goal="Do the weekly thing 7319", steps=[{"tool": t, "action": "", "args": [], "ok": True} for t in ("look", "open", "write")],
                              pitfalls=[], successes=1, failures=0, uses=0, task_ids=[], status="candidate")
        s.add(p)
        s.flush()
        same = learning.same_procedure
        assert same(s, "x", "do the weekly  thing 7319", shape("look", "look", "open", "look", "write", "key")) is p
        assert same(s, "x", "Do the weekly thing 7319", shape("search", "read")) is None
        assert same(s, "x", "Something else 7319", shape("look", "open", "write")) is None
        s.rollback()


def test_a_job_the_owner_or_the_computer_stopped_teaches_nothing():
    ended = lambda state, **ex: Task(id=uuid.uuid4(), prompt="p", status=state, result={"execution": ex} if ex else None)  # noqa: E731
    assert learning.taught_nothing(ended("failed"))
    assert learning.taught_nothing(ended("failed", outcome="failed", nodes={"a": {"state": "blocked"}}))
    assert not learning.taught_nothing(ended("failed", outcome="failed", nodes={"a": {"state": "failed"}}))
    assert not learning.taught_nothing(ended("completed"))


def test_each_job_is_learned_from_once_even_when_the_model_breaks_off(db, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from agentoodle.overseer.models import OverseerCursor

    now, seen = datetime.now(timezone.utc) + timedelta(hours=1), []
    db.query(OverseerCursor).filter(OverseerCursor.name == "learning").delete()
    db.add(OverseerCursor(name="learning", position=now.isoformat()))
    jobs = [_job(db, f"job {i}") for i in range(3)]
    for i, t in enumerate(jobs):
        t.finished_at = now + timedelta(minutes=i + 1)
    db.commit()

    async def kinds(_db, tasks):
        return {str(t.id): "k" for t in tasks}

    async def one(_db, t, kind):
        assert not _db.new and not _db.dirty                                    # nothing is held while the model thinks
        seen.append(t.prompt)
        if len(seen) == 2:
            raise RuntimeError("model away")
        return {"kind": kind, "new_notes": 2, "guide": ""}
    monkeypatch.setattr(learning, "_kinds", kinds)
    monkeypatch.setattr(learning, "_embed", lambda text: None)
    monkeypatch.setattr(playbook, "learn", one)
    out = asyncio.run(learning.learn(db))
    assert seen == ["job 0", "job 1", "job 2"] and out["learned"] == 3 and out["new_notes"] == 4
    assert asyncio.run(learning.learn(db)) == {"learned": 0}


def test_a_tool_gets_a_guide_from_its_notes_and_the_agents_read_that_instead_of_all_of_them(db, monkeypatch):
    _says(monkeypatch, 80, {"used": [], "seen": [{"note": "Its hits are already of the last day.", "tool": "web_collect"}], "guide": "One look is enough."})
    asyncio.run(playbook.learn(db, _job(db), "k"))
    book = playbook._node(db, tool="web_collect").content
    assert book["guide"]["text"] == "One look is enough." and book["told_of"] == 1
    assert playbook.about_tools(db, ["web_collect"]) == "One look is enough."


def test_the_one_loop_gives_along_what_was_learned(db, monkeypatch):
    """After the change to one loop it was still written after every job, and nobody read it."""
    from types import SimpleNamespace

    from agentoodle.core.loop import Loop
    from agentoodle.core.tools import Hand

    t = _job(db)
    _says(monkeypatch, 60, {"used": [], "seen": [{"note": "Say what you leave out.", "tool": ""}], "guide": ""})
    asyncio.run(playbook.learn(db, t, "k"))
    loop = Loop(SimpleNamespace(task_id=t.id), "x", "a", [{"role": "system", "content": "s"}, {"role": "user", "content": "find jobs"}])
    loop.hand = Hand([])
    assert "Say what you leave out." in loop._learned()
    monkeypatch.setattr(playbook, "about_tools", lambda db, names: "world_recall and history_search know it." if "world_recall" in names else "")
    first = loop._about("memory", "memory")
    assert "memory and memory know it." in first and loop._about("memory", "memory") == "" and loop._about("web", "web") == ""         # once, with the names the agent has for its tools


def test_the_persons_word_about_an_answer_counts_more_than_any_grade(db, monkeypatch):
    """What an answer was worth is held against how sure the team had been, and the person putting it right with their next words has the last word."""
    from agentoodle.cognition import reasoning
    from agentoodle.cognition.models import Judgement

    chat = {"type": "chat", "session_id": "s-" + str(id(db))}
    first = _job(db)
    first.trigger_json = chat
    reasoning.answered(db, str(first.id), 0.9)
    _says(monkeypatch, 80, {"used": [], "seen": [], "guide": ""})
    asyncio.run(playbook.learn(db, first, "sums"))
    of = lambda t: db.query(Judgement).filter(Judgement.ref == f"answer:{t.id}").one()  # noqa: E731
    assert of(first).outcome is True and of(first).domain == "answer.sums"
    second = _job(db, "No, the total is wrong")
    second.trigger_json = chat
    db.commit()
    seen = _says(monkeypatch, 80, {"used": [], "seen": [], "guide": ""}, wrong=True)
    out = asyncio.run(playbook.learn(db, second, "sums"))
    assert "THE ANSWER: 7 jobs" in seen[0] and out["put_right_by_the_person"] and of(first).outcome is False
    assert "of the last 1 answers" in reasoning.own_record(db, "sums") and "0 were right" in reasoning.own_record(db, "sums")
    db.query(Judgement).filter(Judgement.domain == "answer.sums").delete()
    db.commit()
