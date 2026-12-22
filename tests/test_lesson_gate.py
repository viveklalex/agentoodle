"""Self-written lessons are changes the platform makes to itself: each is kept only if jobs do at least as well with it."""
import asyncio
import uuid

from agentoodle.db import SessionLocal
from agentoodle.models import MemoryNode, Skill, Task
from agentoodle.overseer import learning


def _write(db, monkeypatch, text, kind):
    class Fake:
        async def chat(self, messages, **kw):
            return {"content": text}
    monkeypatch.setattr("agentoodle.llm.ollama.OllamaClient", Fake)
    t = Task(prompt="scrape prices", status="failed", error="timeout")
    db.add(t); db.flush()
    asyncio.run(learning.reflect(db, t, kind, [], []))
    db.flush()


def _node(db, kind):
    return db.query(MemoryNode).filter(MemoryNode.node_type == "lesson", MemoryNode.label == f"Lesson: {kind}").one()


def _jobs(db, kind, monkeypatch, results):
    monkeypatch.setattr(learning, "_embed", lambda text: [1.0, 0.0])
    n = _node(db, kind)
    for ok in results:
        n.content = {**n.content, "embedding": [1.0, 0.0]}
        t = Task(prompt="scrape prices", status="completed" if ok else "failed")
        db.add(t); db.flush()
        learning.lessons_for(db, "scrape prices", [1.0, 0.0], task_id=str(t.id))
        learning._judge_hints(db, t, ok)
        db.flush()


def test_a_worse_rewrite_is_taken_back_and_a_better_one_kept(monkeypatch):
    kind = f"price scrape {uuid.uuid4().hex[:6]}"
    with SessionLocal() as db:
        db.query(MemoryNode).filter(MemoryNode.node_type == "lesson").delete()
        _write(db, monkeypatch, "Good rule.", kind)
        _jobs(db, kind, monkeypatch, [True, True, False])
        assert _node(db, kind).content["standing"] == "kept"            # nothing to compare with yet: 2 of 3 is its record
        _write(db, monkeypatch, "Bad rule.", kind)
        assert _node(db, kind).content["lesson"] == "Bad rule." and _node(db, kind).content["standing"] == "trial"
        _jobs(db, kind, monkeypatch, [False, False])
        assert _node(db, kind).content["lesson"] == "Bad rule."         # still on trial
        _jobs(db, kind, monkeypatch, [False])
        c = _node(db, kind).content
        assert c["lesson"] == "Good rule." and c["gate"]["result"] == "reverted" and c["gate"]["rejected"] == "Bad rule."
        sk = db.query(Skill).filter(Skill.name == f"learned-{learning._slug(kind)}").one()
        assert "Good rule." in sk.instructions and "Bad rule." not in sk.instructions
        _write(db, monkeypatch, "Better rule.", kind)
        _jobs(db, kind, monkeypatch, [True, True, True])
        c = _node(db, kind).content
        assert c["lesson"] == "Better rule." and c["gate"]["result"] == "kept" and c["version"] >= 3
        db.rollback()


def test_a_first_lesson_that_does_worse_than_no_lesson_is_dropped():
    out, result = learning.gate_lesson({"lesson": "x", "helped": 0, "hurt": 3, "version": 1}, baseline=0.5)
    assert result == "reverted" and out["lesson"] == ""
    assert learning.gate_lesson({"lesson": "x", "helped": 2, "hurt": 1, "version": 1}, baseline=0.5)[1] == "kept"


def test_a_repeated_job_counts_as_the_same_procedure_even_with_other_looks_in_between(monkeypatch):
    """Seen live: one job done three times became three procedures with one success each, so nothing was ever trusted."""
    from agentoodle.db import SessionLocal, init_db
    from agentoodle.overseer import learning
    from agentoodle.overseer.models import OverseerProcedure

    init_db()
    monkeypatch.setattr(learning, "_embed", lambda text: None)
    steps = lambda *tools: [{"tool": t, "action": "", "args": [], "ok": True} for t in tools]  # noqa: E731
    shape = lambda *tools: [(t, "") for t in tools]  # noqa: E731
    with SessionLocal() as db:
        p = OverseerProcedure(kind="k", signature="first-run", goal="Do the weekly thing 7319", steps=steps("look", "open", "write"),
                              pitfalls=[], successes=1, failures=0, uses=0, task_ids=[], status="candidate")
        db.add(p)
        db.flush()
        same = learning.same_procedure
        assert same(db, "x", "do the weekly  thing 7319", shape("look", "look", "open", "look", "write", "key")) is p
        assert same(db, "x", "Do the weekly thing 7319", shape("search", "read")) is None        # another way of doing it
        assert same(db, "x", "Something else 7319", shape("look", "open", "write")) is None      # another job
        db.rollback()


def test_a_kept_lesson_is_withdrawn_when_it_goes_with_failures():
    kept = {"lesson": "x", "standing": "kept", "version": 1}
    assert learning.gate_lesson({**kept, "helped": 2, "hurt": 2})[1] == "kept"
    out, result = learning.gate_lesson({**kept, "helped": 2, "hurt": 3})
    assert result == "reverted" and out["lesson"] == "" and out["gate"]["rejected"] == "x"


def test_a_job_the_owner_or_the_computer_stopped_teaches_nothing():
    from agentoodle.models import Task

    ended = lambda state, **ex: Task(prompt="p", status=state, result={"execution": ex} if ex else None)  # noqa: E731
    assert learning.taught_nothing(ended("failed"))                                                           # paused, restarted, model server away
    assert learning.taught_nothing(ended("failed", outcome="failed", nodes={"a": {"state": "blocked"}}))      # the owner said no
    assert not learning.taught_nothing(ended("failed", outcome="failed", nodes={"a": {"state": "failed"}}))
    assert not learning.taught_nothing(ended("completed"))
