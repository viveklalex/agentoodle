"""What worked stands in front of what failed, and the next agent is told how it was done (evomind/ways.py; seen live 2026-12-31)."""
import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

from agentoodle.db import SessionLocal, init_db
from agentoodle.evomind import failures, package, ways
from agentoodle.llm import embeddings
from agentoodle.llm import judge as playbook_judge
from agentoodle.models import Agent, ExecutionEvent, Task
from agentoodle.orchestration import shelf
from agentoodle.overseer import learning, playbook
from agentoodle.overseer.models import OverseerCursor
from agentoodle.services.execution_events import add_execution_event
from memory_rows import row as _row
from test_memory_recall import fake_embed
from test_package import _agent, _meaning
from test_playbook import _says, db  # noqa: F401


def _ran(db, agent, goal, calls, grade=None, right=False, minutes=0):
    end = datetime.now(timezone.utc) - timedelta(hours=1) + timedelta(minutes=minutes)
    t = Task(prompt=goal, status="completed", result={"final_output": "done"}, agent_ids=[str(agent.id)], started_at=end - timedelta(minutes=5), finished_at=end)
    db.add(t)
    db.flush()
    for tool, args, ok in calls:
        add_execution_event(db, "tool.completed" if ok else "tool.failed", "", task_id=t.id, details={"tool": tool, "arguments": {**args, "agent_id": f"{t.id}:1"}, "ok": ok, **({} if ok else {"error": "nothing matched"})})
        db.flush()
    if grade is not None:
        add_execution_event(db, "experience.learned", "", task_id=t.id, details={"kind": "web data extraction", "grade": grade, "right": right, "why": "one number was missing"})
    db.commit()
    return t


def test_the_run_that_worked_is_told_with_its_steps_and_not_the_newer_one_that_failed(monkeypatch):
    init_db()
    _meaning(monkeypatch)
    goal = f"open the shop {uuid.uuid4().hex[:6]} and write the orders of December down"
    with SessionLocal() as db:
        me, other = _agent(db, "me"), _agent(db, "other")
        good = _ran(db, me, goal, [("collect", {"selector": "x", "mode": "all"}, False), ("collect", {"selector": "div.order", "mode": "detail"}, True), ("collect", {"selector": "div.order", "mode": "detail"}, True)], 75)
        bad = _ran(db, me, goal, [("snapshot", {}, True)], 10, minutes=5)
        _ran(db, other, goal, [("secret_way", {}, True)], 100, True, minutes=6)
        for t in (good, bad):
            db.add(_row(f"Agentoodle: {goal}", {"summary": "all 18 orders" if t is good else "the orders cannot be read"}, kind="result", task=t))
        now = Task(prompt=goal, status="running", agent_ids=[str(me.id)])
        db.add(now)
        db.commit()
        text = package.for_job(db, now.id, goal, me)
        assert "all 18 orders" in text and "cannot be read" not in text
        assert "you decide yourself" in text and f"Job {good.id}" in text and "graded 75 of 100" in text and "one number was missing" in text and "took 5.0 minutes" in text and "went best of the 2 graded jobs" in text
        assert text.count("div.order") == 1 and "DID NOT WORK: nothing matched" in text and "agent_id" not in text and "secret_way" not in text
        assert [e.details for e in db.query(ExecutionEvent).filter(ExecutionEvent.task_id == now.id) if "way_of" in e.details] == [{"way_of": str(good.id)}]
        assert ways.kind(db, goal) == "web data extraction"
        fresh = _ran(db, me, goal, [("snapshot", {}, True)], minutes=9)                       # not judged yet: what it says is not told while there is one that did well
        db.add(_row(f"Agentoodle: {goal}", {"summary": "the names are only pictures"}, kind="result", task=fresh))
        db.commit()
        text = package.for_job(db, now.id, goal, me)
        assert "all 18 orders" in text and "only pictures" not in text and "cannot be read" not in text and f"Job {good.id}" in text
        add_execution_event(db, "experience.learned", "", task_id=good.id, details={"kind": "k", "grade": 20, "right": False})                     # it turned out badly: then both
        db.commit()
        assert "only pictures" in package.for_job(db, now.id, goal, me)


def test_a_long_step_is_kept_whole_and_a_refused_one_is_not_told(monkeypatch):
    init_db()
    goal = f"add it all up {uuid.uuid4().hex[:6]}"
    with SessionLocal() as db:
        me = _agent(db, "me")
        done = _ran(db, me, goal, [("python", {"code": "x = 1\n" * 900}, False)], 90, True)
        add_execution_event(db, "tool.failed", "", task_id=done.id, details={"tool": "pay", "arguments": {}, "ok": False, "blocked_by": "owner"})
        now = Task(prompt=goal, status="running", agent_ids=[str(me.id)])
        db.add(now)
        db.commit()
        text, of = ways.told(db, now.id, goal, me)
        assert of == str(done.id) and len(text) < 2500 and "result_read" in text and "pay" not in text
        assert ways.told(db, now.id, "something nobody ever asked for", me) == ("", "")


def test_of_a_program_that_was_written_anew_the_version_that_worked_is_told_whole():
    """The beginning of a draft with a mistake in it was copied, mistake and all (2027-01-01)."""
    init_db()
    goal = f"write the items down {uuid.uuid4().hex[:6]}"
    lines = [f"value_{i} = read('{uuid.uuid4().hex}')" for i in range(120)]
    draft, final = "\n".join([*lines, "name = line_before_the_price"]), "\n".join([*lines, "name = two_lines_before_the_price"])
    with SessionLocal() as db:
        me = _agent(db, "me")
        done = _ran(db, me, goal, [("python", {"code": draft}, True), ("python", {"code": "print(1)"}, True), ("python", {"code": "\n".join(uuid.uuid4().hex for _ in range(40))}, True)], 90, True)
        ref = shelf.keep(json.dumps({"code": final}), str(done.id))                            # the log holds only its beginning
        add_execution_event(db, "tool.completed", "", task_id=done.id, details={"tool": "python", "arguments": {"code": final[:4000]}, "arguments_ref": ref, "ok": True})
        db.commit()
        text = ways.told(db, uuid.uuid4(), goal, me)[0]
    assert "1. python: a draft, written anew in step 4" in text and "name = line_before_the_price" not in text and "name = two_lines_before_the_price" in text
    assert "2. python {" in text and "3. python {" in text and "result_read" not in text


def test_a_way_that_went_badly_is_not_shown_and_an_ungraded_one_comes_with_what_was_found_wrong():
    init_db()
    goal = f"count the boxes {uuid.uuid4().hex[:6]}"
    with SessionLocal() as db:
        me = _agent(db, "me")
        _ran(db, me, goal, [("guess", {}, True)], 15)
        now = Task(prompt=goal, status="running", agent_ids=[str(me.id)])
        db.add(now)
        db.commit()
        assert ways.told(db, now.id, goal, me) == ("", "")
        t = _ran(db, me, goal, [("look", {}, True)], minutes=5)
        add_execution_event(db, "answer.read_over", "", task_id=t.id, details={"found": "two boxes are missing"})
        db.commit()
        text, of = ways.told(db, now.id, goal, me)
        assert of == str(t.id) and "not graded yet" in text and "two boxes are missing" in text and "guess" not in text


def test_a_wrong_path_says_that_the_tool_has_worked_since_and_is_put_right_by_the_run_that_shows_it(monkeypatch):
    init_db()
    _meaning(monkeypatch)
    tool = f"collect_{uuid.uuid4().hex[:6]}"
    with SessionLocal() as db:
        me = _agent(db, "me")
        r = _row(f"read the order list with {tool}", {"attempted": f"read the order list with {tool}", "error": "no hits", "worked": "take snapshots", "tool": tool}, kind="failure")
        r.recorded_at = datetime.now(timezone.utc) - timedelta(hours=2)
        db.add(r)
        now = Task(prompt="x", status="running", agent_ids=[str(me.id)])
        db.add(now)
        db.commit()
        goal = f"read the order list with {tool}"
        assert "Since this was written" not in failures.before(db, now.id, goal)
        t = _ran(db, me, goal, [(tool, {}, True)])
        assert "did its work in 1 job(s)" in failures.before(db, now.id, goal)
        failures.learned(db, t, [], [r], {}, outdated=[{"id": failures.ident(r), "now": "one call with mode detail"}, {"id": "f-unknown", "now": "x"}, "no entry"])
        assert "What worked: one call with mode detail" in failures.line(r) and r.metadata_json["earlier"][0]["content"]["worked"] == "take snapshots"
        db.rollback()


def test_a_job_is_learned_from_as_what_it_was_and_not_as_what_it_was_taken_for(db, monkeypatch):  # noqa: F811
    charts = playbook._blank("charts")
    playbook.add(charts, "Label the axes.")
    playbook._save(db, charts)
    note = charts["notes"][0]["id"]
    t = Task(prompt="fetch the orders", status="completed", result={"final_output": "x"})
    db.add(t)
    db.flush()
    add_execution_event(db, "experience.offered", "", task_id=t.id, details={"kind": "charts", "version": 0, "notes": [note]})
    db.commit()
    _says(monkeypatch, 80, {"used": [{"id": note, "did": "harmed", "unless": ""}], "seen": [{"note": "Read the list in one call.", "tool": ""}], "guide": ""})
    assert asyncio.run(playbook.learn(db, t, "web data extraction"))["kind"] == "web data extraction"
    assert [n["text"] for n in playbook.of_kind(db, "web data extraction")["notes"]] == ["Read the list in one call."]
    assert [(n["text"], n["hurt"]) for n in playbook.of_kind(db, "charts")["notes"]] == [("Label the axes.", 1)] and not playbook.of_kind(db, "charts")["guide"]["grades"]
    said, _ = playbook.offer(db, str(t.id), "fetch the orders")
    assert "Read the list in one call." in said and "axes" not in said


def test_two_answers_to_the_same_request_are_held_against_each_other(db, monkeypatch):  # noqa: F811
    """13 orders of 18 had been graded 95 by itself, all 18 with one number missing 80."""
    me, goal, seen = _agent(db, "me"), f"list the orders {uuid.uuid4().hex[:6]}", []
    few, all_, none = (_ran(db, me, goal, [(way, {}, True)], minutes=i) for i, way in enumerate(("few", "all", "none")))
    for t, said in ((few, "13 orders"), (all_, "18 orders"), (none, "no orders")):
        t.result = {"final_output": said}
    db.commit()
    marks = {"13 orders": (95, True, False), "18 orders": (80, False, True), "no orders": (70, False, False)}

    async def ask(system, user, schema, **kw):
        if schema is not playbook._GRADE_SHAPE:
            return {"guide": ""} if schema is playbook._GUIDE_SHAPE else {"used": [], "seen": [], "failed": [], "outdated": []}
        seen.append(user)
        grade, right, better = marks[next(k for k in marks if f"(completed):\n{k}" in user)]
        return {"why": "", "right": right, "before_was_wrong": False, "better": better, "grade": grade}
    monkeypatch.setattr(playbook_judge, "ask", ask)
    out = [asyncio.run(playbook.learn(db, t, "k")) for t in (few, all_, none)]
    assert [o["best"] for o in out] == [str(few.id), str(all_.id), str(all_.id)]
    assert "THE SAME REQUEST BEFORE" not in seen[0] and "BEFORE:\n13 orders" in seen[1] and "BEFORE:\n18 orders" in seen[2]
    assert ways.told(db, uuid.uuid4(), goal, me)[1] == str(all_.id)
    add_execution_event(db, "experience.learned", "", task_id=all_.id, details={"kind": "k", "grade": 10, "right": False, "best": str(all_.id)})             # the person says it was wrong after all
    db.commit()
    assert ways.told(db, uuid.uuid4(), goal, me)[1] == str(few.id)


def test_whoever_grades_a_job_sees_what_stands_in_its_tables(db):  # noqa: F811
    """A file with pack sizes in place of the names was called right in the answer, and nothing in the log showed what was in it (2027-01-01)."""
    t = _ran(db, _agent(db, "me"), f"write it down {uuid.uuid4().hex[:6]}", [("python", {"code": "x"}, True)])
    add_execution_event(db, "table.stands", "", task_id=t.id, details={"text": "cut", "text_ref": shelf.keep("o.xlsx\n2: 1 ltr x 1 | 99", str(t.id))})
    db.commit()
    assert "LEFT THESE TABLES, as they stood then: \no.xlsx\n2: 1 ltr x 1 | 99" in playbook.run_of(db, t)[0]


def test_the_guide_of_a_fitting_tool_is_told_before_it_is_chosen(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(embeddings, "embed_many", lambda texts, **k: [[1.0, 0.0] if "list" in t else [0.0, 1.0] for t in texts])
    for tool, text in (("collect", "Reads a whole list."), ("weather", "Tells the weather."), ("gone", "A list too, but nobody has it.")):
        playbook._save(db, {**playbook._blank(tool=tool), "guide": {"text": text, "version": 1, "grades": []}})
    db.commit()
    text, names = playbook.about_fitting_tools(db, "get the list", lambda n: n != "gone")
    assert names == ["collect"] and "Reads a whole list." in text and "weather" not in text
    assert playbook.about_fitting_tools(db, "get the list", lambda n: False) == ("", [])


def test_nothing_is_passed_over_when_the_model_is_away_and_the_person_goes_first(db, monkeypatch):  # noqa: F811
    from agentoodle import activities

    now = datetime.now(timezone.utc) + timedelta(hours=3)                    # after everything other tests left
    db.query(OverseerCursor).filter(OverseerCursor.name == "learning").delete()
    db.add(OverseerCursor(name="learning", position=now.isoformat()))
    t = Task(prompt="fetch", status="completed", result={}, finished_at=now + timedelta(minutes=1))
    db.add(t)
    db.commit()
    answers, asked = [{}, {str(t.id): "k"}, {str(t.id): "k"}], []

    async def kinds(_db, tasks):
        return answers.pop(0)

    async def one(_db, task, kind):
        asked.append(kind)
        return {} if len(asked) == 1 else {"kind": kind, "new_notes": 1, "guide": ""}
    monkeypatch.setattr(learning, "_kinds", kinds)
    monkeypatch.setattr(learning, "_embed", lambda text: None)
    monkeypatch.setattr(playbook, "learn", one)
    monkeypatch.setattr(activities, "nobody_waits", lambda _db: False)
    assert asyncio.run(learning.soon(db)) == {"learned": 0} and len(answers) == 3
    monkeypatch.setattr(activities, "nobody_waits", lambda _db: True)
    assert asyncio.run(learning.soon(db))["waiting"] == 1 and asyncio.run(learning.soon(db))["waiting"] == 1
    assert asyncio.run(learning.soon(db))["learned"] == 1 and asked == ["k", "k"] and asyncio.run(learning.soon(db))["learned"] == 0
