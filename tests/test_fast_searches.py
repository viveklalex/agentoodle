"""Searches in milliseconds find the same as before (2026-12-26)."""
from __future__ import annotations

import json
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from agentoodle.cognition import cass
from agentoodle.cognition import memory as mem
from agentoodle.db import SessionLocal
from agentoodle.llm import embeddings
from agentoodle.evomind.texts import Texts


def test_the_turns_are_searched_for_whole_and_part_words_and_new_ones_are_read_once():
    said = {1: "The Docker image was built", 2: "docker docker docker", 3: "nothing of it", 4: "", 5: "Prüfung: Bildgröße ändern"}
    asked: list[list[int]] = []

    def load(missing):
        asked.append(missing)
        return [(i, said[i]) for i in missing]
    turns = Texts()
    assert turns.covers([1, 2, 3, 4], {"docker", "image"}, "docker image", load) == {1: 1.5, 2: 0.5}
    assert turns.covers([1, 2, 3, 4, 5], {"größe", "ändern"}, "bildgröße ändern", load) == {5: 1.5}
    assert asked == [[1, 2, 3, 4], [5]]
    assert turns.covers([2, 3], {"docker"}, "docker", load) == {2: 1.5}                       # only among those that were asked for
    assert turns.covers([2, 3], set(), "", load) == {2: 0.5, 3: 0.5}


def test_one_question_gets_its_vector_once_also_when_several_ask_at_the_same_time(monkeypatch):
    made, gate = [], threading.Event()

    def embed(texts, **k):
        made.append(texts)
        gate.wait(2)
        return [[1.0, 0.0] for _ in texts]
    monkeypatch.setattr(embeddings, "model", lambda: "m-once")
    monkeypatch.setattr(embeddings, "embed_many", embed)
    got: list = []
    several = [threading.Thread(target=lambda: got.append(embeddings.question("where is it"))) for _ in range(5)]
    [t.start() for t in several]
    gate.set()
    [t.join() for t in several]
    assert got == [[[1.0, 0.0]]] * 5 and made == [["where is it"]]


def test_who_asks_while_another_vector_is_made_is_not_told_that_there_are_none(monkeypatch):
    from types import SimpleNamespace

    from agentoodle import net
    from agentoodle.llm import registry

    inside = []

    def post(url, **about):
        if not inside:
            inside.append(1)
            inside.append(embeddings.embed_many(["the second, at the same moment"]))
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": [{"index": 0, "embedding": [1.0]}]})
    target = SimpleNamespace(adapter="openai", base_url="http://localhost:1", model="m-two", extra={}, url=lambda x: x, headers=dict)
    monkeypatch.setattr(embeddings, "_target", lambda: target)
    monkeypatch.setattr(registry, "take_sync", lambda *a, **k: None)
    monkeypatch.setattr(net, "post", post)
    assert embeddings.embed_many(["the first"]) == [[1.0]] and inside[1] == [[1.0]]

    def broken(url, **about):
        raise OSError("gone")
    monkeypatch.setattr(net, "post", broken)
    assert embeddings.embed_many(["a"]) is None and embeddings._down_until["m-two"] > 0         # one that is really gone rests for a minute
    embeddings._down_until.pop("m-two")


def test_the_first_facts_of_each_thing_are_those_that_hold_now():
    with SessionLocal() as db:
        name = uuid.uuid4().hex
        hub, other, lone = (mem.entity(db, "topic", f"{name}{n}", f"{name}{n}") for n in ("hub", "other", "lone"))
        for n in range(12):
            mem.assert_fact(db, hub, "seen", value=n, source="test", functional=False)
        mem.assert_fact(db, other, "belongs_to", hub, source="test", functional=False)
        db.flush()
        old = next(f for f in mem.facts_about(db, hub) if f.value == 3)
        old.valid_to = mem.utcnow() - timedelta(minutes=1)
        db.flush()
        got = mem.first_facts(db, [hub.id, other.id, lone.id])
        now = mem.facts_about(db, hub)
        assert got[hub.id][1] == len(now) == 12 and len(got[hub.id][0]) == 8 and {f.id for f in got[hub.id][0]} <= {f.id for f in now} and old not in got[hub.id][0]
        assert [f.predicate for f in got[other.id][0]] == ["belongs_to"] and lone.id not in got
        db.rollback()


@pytest.fixture
def serving(tmp_path, monkeypatch):
    """A CASS that stays open and answers line by line, as `cass serve --stdio` does."""
    (tmp_path / "data" / "index").mkdir(parents=True)
    (tmp_path / "data" / "index" / "one").write_text("1")
    script = tmp_path / "serve.py"
    script.write_text("import json, sys\nfor line in sys.stdin:\n    w = json.loads(line)\n    if w['query'] == 'die': sys.exit(1)\n"
                      "    print(json.dumps({'ok': True, 'result': {'hits': [{'agent': 'codex', 'conversation_id': 7, 'source_path': 'a.jsonl', 'message_index': 0, 'snippet': 'it&#x27;s **' + json.dumps(w['filters']).replace('*', '') + '**' if w.get('filters') else 'x'}]}}), flush=True)\n", encoding="utf-8")
    real, starts = cass.subprocess.Popen, []

    def popen(cmd, **about):
        starts.append(cmd)
        return real([sys.executable, str(script)], **about)
    monkeypatch.setattr(cass.subprocess, "Popen", popen)
    monkeypatch.setattr(cass, "binary", lambda: "cass")
    monkeypatch.delenv("CASS_BIN", raising=False)
    asked = []
    monkeypatch.setattr(cass, "_run", lambda sub, args, timeout=0: asked.append(sub) or ({"data_dir": str(tmp_path / "data")} if sub == "status" else {"hits": [{"agent": "codex", "snippet": "the slow way"}]}))
    monkeypatch.setattr(cass, "_reader", None)
    monkeypatch.setattr(cass, "_not_before", 0.0)
    yield starts, asked, tmp_path
    if cass._reader:
        cass._reader.close()


def test_cass_stays_open_between_questions_and_the_filters_go_along(serving):
    starts, asked, _ = serving
    hits = [cass.search(q, agents=["codex", "cursor"], workspace="C:/w") for q in ("one", "two")]
    assert len(starts) == 1 and starts[0][1:3] == ["serve", "--stdio"] and asked == ["status"]
    assert hits[0][0]["line"] == 0 and hits[0][0]["text"].startswith("it's ")
    assert json.loads(hits[0][0]["text"][5:]) == {"agents": ["codex", "cursor"], "workspaces": ["C:/w"]}


def test_a_newer_index_is_opened_beside_the_old_one(serving, monkeypatch):
    starts, _, place = serving
    cass.search("one")
    first = cass._reader
    monkeypatch.setattr(first, "mark", -1)
    assert cass.search("two")                                                 # answered by the old one, nobody waits
    for _ in range(100):
        if cass._reader is not first:
            break
        threading.Event().wait(0.05)
    assert cass._reader is not first and len(starts) == 2


def test_when_the_open_one_fails_the_old_way_answers(serving):
    starts, asked, _ = serving
    assert cass.search("die")[0]["text"] == "the slow way" and cass.search("one")[0]["text"] == "the slow way"
    assert asked == ["status", "search", "search"] and len(starts) == 1            # and it is not tried again at every question


def test_the_recorded_events_are_read_once_and_new_late_and_removed_ones_are_noticed(monkeypatch):
    from datetime import datetime, timezone

    from sqlalchemy import delete

    from agentoodle.models import ExecutionEvent as E
    from agentoodle.services import event_rows

    monkeypatch.setattr(event_rows, "_held", event_rows._Held())
    read, sizes = event_rows.read, []
    monkeypatch.setattr(event_rows, "read", lambda *a: sizes.append(len(out := read(*a))) or out)
    now, mark = datetime.now(timezone.utc), uuid.uuid4().hex

    def add(db, minutes, latency="5"):
        db.add(E(event_type="llm.response", message=mark, details={"latency_ms": latency, "tool": mark, "total_tokens": 7}, created_at=now - timedelta(minutes=minutes)))
        db.commit()

    def mine(db, hours=5):
        return [round((now - r.created_at).total_seconds() / 60) for r in event_rows.since(db, now - timedelta(hours=hours)) if r.tool == mark]
    with SessionLocal() as db:
        for m in (200, 100, 50):
            add(db, m)
        assert mine(db) == [200, 100, 50] and mine(db, 2) == [100, 50] and event_rows.since(db, now - timedelta(hours=5))[-1].latency == 5.0
        whole = sizes[0]
        add(db, 1, "not a number")
        assert mine(db) == [200, 100, 50, 1] and sizes[-1] < whole                              # only the last minutes were read
        add(db, 70)                                                                           # written down late, by a job that had begun long ago
        assert mine(db) == [200, 100, 70, 50, 1]
        db.execute(delete(E).where(E.message == mark, E.created_at < now - timedelta(minutes=150)))
        db.commit()
        assert mine(db) == [100, 70, 50, 1]
        db.execute(delete(E).where(E.message == mark))
        db.commit()


def test_a_finished_job_is_read_again_only_when_it_was_changed():
    from sqlalchemy import event

    from agentoodle.db import engine
    from agentoodle.models import Task
    from agentoodle.services import job_rows

    with SessionLocal() as db:
        over, going = Task(prompt="over", status="completed", plan_json={"summary": "one"}), Task(prompt="going", status="running")
        db.add_all([over, going])
        db.commit()
        ids = [over.id, going.id]
    asked: list[str] = []
    listen = lambda c, cur, sql, *more: asked.append(sql)  # noqa: E731
    event.listen(engine, "before_cursor_execute", listen)
    try:
        def look():
            asked.clear()
            with SessionLocal() as db:
                return {t.prompt: ((t.plan_json or {}).get("summary"), t.status) for t in job_rows.jobs(db, Task.id.in_(ids))}
        assert look() == look() == {"over": ("one", "completed"), "going": (None, "running")}
        with SessionLocal() as db:
            db.get(Task, ids[0]).plan_json = {"summary": "two"}
            db.get(Task, ids[0]).status = "failed"
            db.commit()
        assert look()["over"] == ("two", "failed")
        with SessionLocal() as db:
            db.get(Task, ids[1]).status = "completed"
            db.commit()
        look()
        assert look()["going"][1] == "completed" and len(asked) == 1                            # both are over: only the list of them is asked for
    finally:
        event.remove(engine, "before_cursor_execute", listen)
        with SessionLocal() as db:
            for i in ids:
                db.delete(db.get(Task, i))
            db.commit()


def test_an_earlier_memory_is_found_by_its_words_also_after_it_was_changed():
    from agentoodle.evomind.work import search_work
    from memory_rows import row

    a, b = (f"zq{uuid.uuid4().hex[:10]}" for _ in range(2))
    with SessionLocal() as db:
        nodes = [row(label, {"summary": said}, kind="finding") for label, said in ((f"{a} one", "first"), ("two", f"both {a.upper()} and {b}"), ("three", "nothing"))]
        db.add_all(nodes)
        db.flush()
        mine = {n.assertion_id: n.label for n in nodes}

        def found(q):
            return [mine[r["id"]] for r in search_work(db, q, limit=5) if r["id"] in mine]
        assert found(f"{a} {b}") == ["two", f"{a} one"] and found(b) == ["two"]                # the one with more of the words comes first
        nodes[2].value_json = {"summary": f"now {b}"}
        nodes[1].value_json = {"summary": "empty"}
        db.flush()
        assert found(b) == ["three"]
        db.rollback()


def test_the_slices_of_the_overview_hold_every_row_once():
    from types import SimpleNamespace

    from agentoodle.api.routes import lineage_dashboard as page

    start = datetime(2026, 12, 20, tzinfo=timezone.utc)
    row = lambda hours, kind, latency=None: SimpleNamespace(created_at=start + timedelta(hours=hours), event_type=kind, latency=latency)  # noqa: E731
    rows = [row(-1, "tool.completed"), row(0, "tool.failed"), row(1, "llm.response", 2000.0), row(1, "llm.response", 4000.0), row(1.5, "agent.started"), row(23, "tool.completed"),
            row(25, "tool.completed"), row(25, "llm.response")]
    points = page._series(rows, start, start + timedelta(hours=24))["points"]
    assert len(points) == 24 and [p["tasks"] for p in points] == [2, *[0] * 22, 2]          # before and after the period: with the first and the last
    assert points[1]["latency"] == 3.0 and points[23]["latency"] is None


def test_what_says_nothing_about_who_works_for_whom_changes_no_agent():
    from types import SimpleNamespace

    from agentoodle.api.routes import lineage_dashboard as page

    row = lambda kind, agent, child=None: SimpleNamespace(event_type=kind, agent_id=agent, task_id="t", child=child, sender=None, recipient=None)  # noqa: E731
    names = {"a": "A", "b": "B", "c": "C"}
    assert page._agents([row("agent.started", "a"), row("agent.delegated", None, "b"), row("tool.completed", "c"), row("llm.response", "c")], names) == {"a", "b"}


def test_things_light_up_along_the_strongest_way(monkeypatch):
    import uuid
    from types import SimpleNamespace

    from agentoodle.cognition import memory

    a, b, c = (uuid.uuid4() for _ in range(3))
    db = SimpleNamespace(get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="other")), execute=lambda q: [(a, b, 0.4), (b, a, 1.0), (b, c, 1.0), (a, None, 1.0)])
    assert memory.spread(db, {a: 1.0}, hops=1) == {a: 1.0, b: 0.5}
    assert memory.spread(db, {a: 1.0}, hops=2) == {a: 1.0, b: 0.5, c: 0.25}
    asked = []

    class Postgres:
        get_bind = staticmethod(lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")))

        def execute(self, q, given):
            asked.append(given["most"])
            return SimpleNamespace(all=lambda: [(b, 0.5)] if len(asked) == 1 else [(c, 0.25)])
    assert memory.spread(Postgres(), {a: 1.0}, hops=2, cap=7) == {a: 1.0, b: 0.5, c: 0.25}
    assert asked == [None, 7]                             # only the last step may leave the weakest out: before it they are the way to others


def test_the_list_of_words_finds_the_same_texts_as_looking_through_them():
    import random

    from agentoodle.evomind.texts import Texts, _Words

    rnd, parts = random.Random(3), ["dock", "docker", "image", "größe", "c++", "node.js", "e-mail", "foo_bar", "हिन्दी", "résumé", "a", "--", "x1"]
    texts = Texts()
    said = {n: " ".join(rnd.choice(parts) + rnd.choice(["", "er", ".", "s-"]) for _ in range(6)) for n in range(80)}
    texts.points(list(said), [], lambda missing: [(n, said[n]) for n in missing])
    words = _Words(texts.text, texts.starts)
    said.update({n: "docker later " + rnd.choice(parts) for n in range(80, 90)})                          # what came after the list was made is found too
    texts.points(list(said), [], lambda missing: [(n, said[n]) for n in missing])
    for w in [*parts, "docker image", "ocke", "er", "nowhere", "", "image dock", "\n"]:
        assert texts._which(w, texts.text, texts.starts, words) == texts._which(w, texts.text, texts.starts, None) == [n for n, t in said.items() if w and w.lower() in t.lower()], w


def test_a_list_of_ids_is_kept_until_it_is_another_one_and_what_was_worked_out_for_it_too():
    import uuid

    from sqlalchemy import select

    from agentoodle.db import SessionLocal
    from agentoodle.llm import embeddings
    from agentoodle.evomind.listed import listed
    from agentoodle.evomind.storage import EvoAssertion
    from memory_rows import row

    kind = f"listed-{uuid.uuid4().hex[:6]}"
    asked = select(EvoAssertion.assertion_id).where(EvoAssertion.kind == kind).order_by(EvoAssertion.source_id)
    with SessionLocal() as db:
        one, two = (row(n, {}, kind=kind) for n in ("b", "a"))
        one.source_id, two.source_id = "b", "a"
        db.add(one)
        db.flush()
        first = listed(db, kind, asked)
        assert first == (str(one.assertion_id),) and listed(db, kind, asked) is first
        embeddings._kept.pop((kind, 2), None)
        vectors, loads = {str(one.assertion_id): [1.0, 0.0]}, []

        def load(missing):
            loads.append(missing)
            return [(k, vectors.get(k)) for k in missing]
        assert [embeddings.nearness(kind, [1.0, 0.0], first, load).tolist() for _ in range(2)] == [[1.0]] * 2 and len(loads) == 1
        db.add(two)
        db.flush()
        both = listed(db, kind, asked)
        assert both == (str(two.assertion_id), str(one.assertion_id))
        assert str(embeddings.nearness(kind, [1.0, 0.0], both, load).tolist()) == "[nan, 1.0]"
        vectors[str(two.assertion_id)] = [0.0, 2.0]                                                                   # it gets its vector later: seen at the next question
        assert embeddings.nearness(kind, [1.0, 0.0], both, load).tolist() == [0.0, 1.0]
        db.rollback()
