"""Cognitive core: world graph, perception, attention, goals, proactivity, reasoning, skills, undo, autonomy, kernel."""
import asyncio
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from agentoodle.cognition import (attention, autonomy, goals, memory as mem, perception, proactive, reasoning, skills, undo)
from agentoodle.cognition.models import Episode, Fact, InterestStat, Judgement, Suggestion, utcnow
from agentoodle.db import SessionLocal
from agentoodle.overseer import models as _overseer_models  # noqa: F401  (tables the kernel reads)


def test_facts_are_bitemporal_and_a_new_value_closes_the_old():
    with SessionLocal() as db:
        app = mem.entity(db, "project", "C:/code/app", "app")
        before = utcnow() - timedelta(seconds=1)
        first = mem.assert_fact(db, app, "language", value="python", valid_from=before - timedelta(days=1))
        again = mem.assert_fact(db, app, "language", value="python")
        assert again.id == first.id and again.confidence > 0.8          # same value only reinforces
        mem.assert_fact(db, app, "language", value="rust")
        now = [f.value for f in mem.facts_about(db, app, predicate="language")]
        then = [f.value for f in mem.facts_about(db, app, predicate="language", as_of=before)]
        assert now == ["rust"] and then == ["python"]                     # history kept, current is current
        assert db.get(Fact, first.id).superseded_by is not None


def test_entities_dedupe_by_key_and_recall_follows_the_graph():
    with SessionLocal() as db:
        a = mem.entity(db, "project", "C:/Code/App/", "App")
        b = mem.entity(db, "project", "c:/code/app", "App")
        assert a.id == b.id
        f = mem.entity(db, "file", "C:/code/app/main.py", "main.py")
        mem.assert_fact(db, a, "contains", f, functional=False)
        mem.record(db, "workspace", "file.changed", "main.py changed: new function load_config", entities=[f])
        items = mem.recall(db, "App", limit=10)
        by_name = {i["name"]: i for i in items}
        assert "App" in by_name and "main.py" in by_name                   # the neighbour comes through spreading
        assert by_name["main.py"]["episodes"] and by_name["App"]["facts"]


def test_perception_indexes_code_finds_problems_and_tracks_changes(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    good = tmp_path / "util.py"
    good.write_text("import os\n\ndef load(path):\n    # TODO handle missing\n    return os.path.exists(path)\n", encoding="utf-8")
    bad = tmp_path / "broken.py"
    bad.write_text("def oops(:\n    pass\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")
    with SessionLocal() as db:
        r = perception.scan(db, str(tmp_path))
        assert r["indexed"] >= 2
        f = mem.entity(db, "file", str(good), touch=False)
        preds = {x.predicate: x for x in mem.facts_about(db, f, both_directions=False)}
        assert preds["todo_count"].value == 1 and "CONTAINS" in preds
        problems = db.scalars(select(Episode).where(Episode.kind.in_(["file.created", "file.changed"]))).all()
        assert any((e.data or {}).get("problems") for e in problems)       # the syntax error is noticed
        assert not any(".env" in (e.summary or "") for e in problems)      # secrets are never read
        assert perception.scan(db, str(tmp_path))["indexed"] == 0          # unchanged files are not re-read
        bad.unlink()
        perception.scan(db, str(tmp_path))
        assert db.scalar(select(Episode).where(Episode.kind == "file.deleted"))


def test_goal_progress_comes_from_observations(tmp_path: Path):
    readme = tmp_path / "README.md"
    with SessionLocal() as db:
        proj = mem.entity(db, "project", str(tmp_path), "proj")
        g = goals.create(db, "Ship v1", entities=[proj], criteria=[
            {"type": "file_exists", "path": str(readme)},
            {"type": "fact", "entity": ["project", str(tmp_path)], "predicate": "uncommitted_changes", "at_most": 0}])
        assert goals.evaluate(db, g) == 0.0
        readme.write_text("hi", encoding="utf-8")
        mem.assert_fact(db, proj, "uncommitted_changes", value=0)
        assert goals.evaluate(db, g) == 1.0 and g.status == "done"
        assert db.scalar(select(Episode).where(Episode.kind == "goal.done"))


def test_attention_files_noise_and_proactivity_learns_from_answers(monkeypatch):
    monkeypatch.setenv("COGNITION_DAILY_INTERRUPTS", "5")
    with SessionLocal() as db:
        proj = mem.entity(db, "project", "C:/code/app", "app")
        f = mem.entity(db, "file", "C:/code/app/main.py", "main.py")
        mem.assert_fact(db, proj, "contains", f, functional=False)
        goals.create(db, "Keep app healthy", entities=[proj], priority=5)
        for i in range(30):
            mem.record(db, "world", "news.item", f"Unrelated headline {i}", severity=0)
        mem.record(db, "workspace", "file.changed", "main.py changed", {"path": "C:/code/app/main.py",
                   "problems": ["line 3: invalid syntax"]}, entities=[f], severity=3)
        ws = attention.select_workspace(db, goals.field(db), size=3)
        assert ws and ws[0][0].kind == "file.changed"                     # the relevant problem wins attention
        assert db.scalar(select(Episode).where(Episode.status == "filed"))  # noise is filed, not queued
        made = proactive.run(db, ws)
        assert len(made) == 1 and made[0].kind == "code.problem"
        assert proactive.run(db, ws) == []                                # deduplicated
        proactive.feedback(db, made[0].id, accepted=False)
        assert db.get(InterestStat, "code.problem").dismissed == 1
        assert proactive.p_useful(db, "code.problem") < 0.5
        j = db.scalar(select(Judgement).where(Judgement.ref == f"suggestion:{made[0].id}"))
        assert j.outcome is False                                         # the suggestion was a judgement, now settled


def test_hypotheses_update_with_evidence_and_calibration_is_measured():
    with SessionLocal() as db:
        gid = reasoning.open_question(db, "Why did the build fail?", [
            {"statement": "missing dependency", "prior": 1, "test": "pip check"},
            {"statement": "syntax error", "prior": 1, "test": "python -m py_compile"}])
        hs = reasoning.group(db, gid)
        assert abs(sum(h.confidence for h in hs) - 1.0) < 1e-6
        dep = next(h for h in hs if h.statement == "missing dependency")
        reasoning.add_evidence(db, dep.id, True, 4.0, "ImportError in the log")
        assert dep.confidence > 0.75
        reasoning.resolve(db, dep.id, True)
        assert all(h.status != "open" for h in reasoning.group(db, gid))
        for i in range(12):
            reasoning.judge(db, "forecast", f"claim {i}", 0.9, ref=f"r{i}")
            reasoning.settle(db, f"r{i}", i % 2 == 0)
        cal = reasoning.calibration(db)["forecast"]
        assert cal["n"] == 12 and cal["overconfidence"] > 0.3
        assert reasoning.rate(db, "forecast") == 0.5                      # how such claims really came out
        assert "forecast" in reasoning.self_model(db)["overconfident_in"]


def test_skill_compilation_turns_varying_arguments_into_parameters():
    runs = [[{"tool": "web_search", "args": {"query": "acme news", "limit": 5}},
             {"tool": "workspace_write", "args": {"path": "out/acme.md", "content": "x"}}],
            [{"tool": "web_search", "args": {"query": "globex news", "limit": 5}},
             {"tool": "workspace_write", "args": {"path": "out/globex.md", "content": "y"}}]]
    steps, params = skills.compile_runs(runs)
    assert steps[0]["args"]["limit"] == 5                                 # constant stays constant
    assert steps[0]["args"]["query"].startswith("{") and len(params) == 3
    assert skills._fill(steps[0]["args"], {params[0]: "initech news"})["query"] == "initech news"
    assert skills.compile_runs(runs[:1]) is None                          # one run is not a pattern


def test_undo_restores_a_changed_and_a_created_file(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("COGNITION_SNAPSHOT_DIR", str(tmp_path / "snaps"))
    target = tmp_path / "notes.txt"
    target.write_text("original", encoding="utf-8")
    new_file = tmp_path / "new.txt"
    with SessionLocal() as db:
        s1 = undo.snapshot(db, target, reason="before write")
        s2 = undo.snapshot(db, new_file, reason="before create")
        target.write_text("changed", encoding="utf-8")
        new_file.write_text("made by an agent", encoding="utf-8")
        assert undo.restore(db, s1.id)["ok"] and target.read_text(encoding="utf-8") == "original"
        undo.restore(db, s2.id)
        assert not new_file.exists()


def test_autonomy_is_earned_and_capped():
    with SessionLocal() as db:
        for _ in range(5):
            autonomy.record(db, "research.job", True)
        assert autonomy.get(db, "research.job").level == 1
        for _ in range(20):
            autonomy.record(db, "research.job", True)
        assert autonomy.get(db, "research.job").level == 1                # the owner's ceiling holds
        for _ in range(10):
            autonomy.record(db, "research.job", False)
        assert autonomy.get(db, "research.job").level == 0                # failures cost trust
        assert not autonomy.allowed(db, "research.job", 1)


def test_kernel_step_runs_without_a_model(tmp_path: Path, monkeypatch):
    from agentoodle.cognition import kernel

    monkeypatch.setenv("COGNITION_LLM_CALLS_PER_HOUR", "0")             # no background model calls in tests
    monkeypatch.setenv("COGNITION_HISTORY_HOME", str(tmp_path / "nohome"))
    monkeypatch.setenv("COGNITION_DELEGATION", "false")
    (tmp_path / "app.py").write_text("def f(:\n", encoding="utf-8")
    with SessionLocal() as db:
        perception.set_roots(db, [str(tmp_path)])
        report = asyncio.run(kernel.kernel.step(db))
        assert report["perceive"][str(tmp_path)]["indexed"] == 1
        assert report["workspace"] >= 1
        st = kernel.status(db)
        assert st["watched"] == [str(tmp_path)] and st["memory"]
        assert db.scalars(select(Suggestion)).first() is not None         # the broken file became a suggestion


def test_a_folder_inside_another_watched_folder_does_not_break_the_scan(tmp_path: Path):
    inner = tmp_path / "inner"
    inner.mkdir()
    (inner / "a.py").write_text("x = 1\n", encoding="utf-8")
    with SessionLocal() as db:
        perception.scan(db, str(tmp_path))
        db.commit()
        perception.scan(db, str(inner))      # same file seen through the second root
        db.commit()


def test_the_mark_of_a_round_stays_when_the_session_is_rolled_back():
    from agentoodle.cognition.kernel import Kernel
    from agentoodle.db import SessionLocal

    kernel = Kernel()
    with SessionLocal() as db:
        c = kernel._state(db)
        kernel._mark(c, "a round for the test")
        db.expire_all()
        db.rollback()
        assert not kernel._due(c, "a round for the test", 60)
        c.data = {k: v for k, v in c.data.items() if k != "a round for the test"}
        db.commit()


def test_an_idea_is_put_to_the_test_and_what_is_found_out_is_kept(monkeypatch):
    """1,265 explanations had been written down and none ever looked into."""
    import asyncio

    from agentoodle.cognition import delegation, reasoning
    from agentoodle.cognition.models import Investigation

    with SessionLocal() as db:
        db.query(Investigation).filter(Investigation.specialty == delegation.TESTER).delete()
        gid = reasoning.open_question(db, "Why is the disk full?", [{"statement": "Old logs", "prior": 0.5}, {"statement": "A big download", "prior": 0.5}])
        db.commit()
        sent = {}
        monkeypatch.setattr(delegation, "spawn", lambda db, kind, question, **kw: sent.update(kind=kind, question=question, **kw) or sent)

        async def chat(role, messages, shape):
            asked = __import__("json").loads(messages[1]["content"])["OPEN"]
            return {"content": __import__("json").dumps({"why": "w", "n": next(o["n"] for o in asked if o["question"] == "Why is the disk full?")})}
        asyncio.run(delegation.test_an_idea(db, chat))
        assert sent["question"] == "Why is the disk full?" and sent["scope"]["explains"] == str(gid) and "Old logs" in sent["scope"]["context"]
        hs = sorted(reasoning.group(db, gid), key=lambda h: str(h.id))
        reasoning.looked_into(db, gid, [{"n": 1, "true": True}, {"n": 2, "true": False}], "job x")
        assert [h.status for h in hs] == ["supported", "refuted"] and hs[0].evidence[-1]["source"] == "job x"
        assert gid not in [g for g, *_ in reasoning.untested(db, reasoning.utcnow())]
        db.rollback()
