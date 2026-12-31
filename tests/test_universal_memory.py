"""Universal memory: coding-agent histories, CASS, repository intelligence, graph, delegation, filesystem protection."""
import asyncio
import json
import os
import sqlite3
import sys
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select

from agentoodle import fsguard
from agentoodle import governance
from agentoodle.evomind import package
from agentoodle.cognition import cass, delegation, histories, memory as mem, perception, repo
from agentoodle.cognition.models import Cursor, Entity, Episode, Fact, Investigation
from agentoodle.db import SessionLocal
from agentoodle.overseer import models as _overseer_models  # noqa: F401

OLD = time.time() - 7200          # files older than the idle window count as finished sessions


def _jl(path: Path, rows: list[dict], mode: str = "w") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open(mode, encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    os.utime(path, (OLD, OLD))


def _claude_turns(ws: str, n0: int, err: bool) -> list[dict]:
    rows = [{"type": "user", "sessionId": "s1", "cwd": ws, "timestamp": "2026-12-01T10:00:00Z",
             "message": {"role": "user", "content": f"step {n0}: fix the parser crash"}},
            {"type": "assistant", "sessionId": "s1", "cwd": ws, "timestamp": "2026-12-01T10:00:05Z",
             "message": {"content": [{"type": "tool_use", "id": f"t{n0}", "name": "Edit",
                                      "input": {"file_path": f"{ws}/parser.py", "old_string": "a", "new_string": "b"}},
                                     {"type": "text", "text": f"Edited parser.py (step {n0})"}]}},
            {"type": "user", "sessionId": "s1", "cwd": ws, "message": {"content": [
                {"type": "tool_result", "tool_use_id": f"t{n0}", "is_error": err,
                 "content": "Traceback (most recent call last):\nValueError: bad token 'x' at 12" if err else "ok"}]}}]
    return rows


def _homes(tmp: Path, ws: str) -> None:
    """One fake history per supported agent."""
    _jl(tmp / ".claude/projects/p/s1.jsonl", _claude_turns(ws, 1, True) + _claude_turns(ws, 2, False) +
        [{"type": "user", "sessionId": "s1", "message": {"content": "my key is sk-abcdefghijklmnopqrstuvwxyz123456"}},
         {"type": "assistant", "sessionId": "s1", "message": {"content": [
             {"type": "tool_use", "id": "p1", "name": "ExitPlanMode", "input": {"plan": "Use SQLite for the cache layer\n- reasons"}},
             {"type": "text", "text": "Planned."}]}}])
    _jl(tmp / ".codex/sessions/2026/12/01/rollout.jsonl", [
        {"type": "session_meta", "payload": {"id": "cx1", "cwd": ws, "instructions": ""}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "add retry to the zebra uploader"}]}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "apply_patch", "call_id": "c1",
                                              "arguments": {"input": f"*** Update File: {ws}/upload.py\n"}}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Retry added."}]}}])
    g = tmp / ".gemini/tmp/h/chats/c.json"
    g.parent.mkdir(parents=True)
    g.write_text(json.dumps({"sessionId": "g1", "messages": [
        {"type": "user", "content": "explain the walrus cache"}, {"type": "gemini", "content": "It caches walruses."}]}), encoding="utf-8")
    b = tmp / ".gemini/antigravity/brain/ab1"
    b.mkdir(parents=True)
    (b / "implementation_plan.md").write_text(f"# Move auth to tokens\nTouch file:///{ws}/auth.py", encoding="utf-8")
    for place, brain, words in (("antigravity-cli", "cli1", "sort the flamingo mail"), ("antigravity-ide", "ide1", "repair the hedgehog importer")):
        _jl(tmp / f".gemini/{place}/brain/{brain}/.system_generated/logs/transcript_full.jsonl", [
            {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-12-01T10:00:00Z", "content": f"<USER_REQUEST>\n{words}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>clock</ADDITIONAL_METADATA>"},
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "created_at": "2026-12-01T10:00:01Z", "content": "not from the person"},
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "created_at": "2026-12-01T10:00:02Z", "tool_calls": [{"name": "replace_file_content", "args": {"TargetFile": f"{ws}/{brain}.py", "Cwd": ws}}]},
            {"type": "GENERIC", "source": "MODEL", "created_at": "2026-12-01T10:00:03Z", "exit_code": 1, "content": "it did not go"},
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "created_at": "2026-12-01T10:00:04Z", "content": "Done now."}])
    cl = tmp / "AppData/Roaming/Code/User/globalStorage/saoudrizwan.claude-dev/tasks/1700000000000"
    cl.mkdir(parents=True)
    (cl / "api_conversation_history.json").write_text(json.dumps([
        {"role": "user", "content": [{"type": "text", "text": "<task>rename the octopus module</task>"}]},
        {"role": "assistant", "content": [{"type": "text", "text": "Renamed."}]}]), encoding="utf-8")
    st = tmp / ".local/share/opencode/storage"
    (st / "message/ses1").mkdir(parents=True)
    (st / "part/m1").mkdir(parents=True)
    (st / "part/m2").mkdir(parents=True)
    (st / "message/ses1/m1.json").write_text(json.dumps({"id": "m1", "role": "user", "time": {"created": 1}}), encoding="utf-8")
    (st / "message/ses1/m2.json").write_text(json.dumps({"id": "m2", "role": "assistant", "time": {"created": 2}}), encoding="utf-8")
    (st / "part/m1/a.json").write_text(json.dumps({"type": "text", "text": "tune the giraffe scheduler"}), encoding="utf-8")
    (st / "part/m2/a.json").write_text(json.dumps({"type": "text", "text": "Tuned."}), encoding="utf-8")
    cur = tmp / "AppData/Roaming/Cursor/User/globalStorage"
    cur.mkdir(parents=True)
    con = sqlite3.connect(cur / "state.vscdb")
    con.execute("create table cursorDiskKV (key text primary key, value blob)")
    con.execute("insert into cursorDiskKV values (?, ?)", ("composerData:k1", json.dumps(
        {"composerId": "k1", "lastUpdatedAt": 5, "name": "Pelican refactor", "conversation": [
            {"type": 1, "text": "refactor the pelican service"}, {"type": 2, "text": "Done.", "relevantFiles": [f"{ws}/pelican.py"]}]})))
    con.commit()
    con.close()
    exp = tmp / "export/conversations.json"
    exp.parent.mkdir(parents=True)
    exp.write_text(json.dumps([{"id": "gpt1", "title": "Llama farm", "mapping": {
        "a": {"message": {"author": {"role": "user"}, "create_time": 1, "content": {"parts": ["how to feed a llama farm"]}}},
        "b": {"message": {"author": {"role": "assistant"}, "create_time": 2, "content": {"parts": ["Hay."]}}}}}]), encoding="utf-8")
    for p in tmp.rglob("*"):                                       # finished sessions, not live ones
        if p.is_file():
            os.utime(p, (OLD, OLD))


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    ws = str(tmp_path / "ws").replace("\\", "/")
    _homes(h, ws)
    monkeypatch.setenv("COGNITION_HISTORY_HOME", str(h))
    monkeypatch.setenv("COGNITION_HISTORY_IMPORTS", str(h / "export/conversations.json"))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("OPENCODE_DATA", raising=False)
    return h, ws


# ------------------------------------------------------------------------------------------------ histories
def test_what_was_said_in_every_antigravity_program_is_read(home):
    c = histories.CONNECTORS["antigravity"]
    logs = {p.parents[2].name: p for p in c.sources() if p.suffix == ".jsonl"}
    assert set(logs) == {"cli1", "ide1"}
    [conv], state = c.read(logs["ide1"], {})
    assert (conv.id, conv.title, conv.workspace) == ("ide1", "repair the hedgehog importer", home[1])
    assert [(t.role, t.text) for t in conv.turns] == [("user", "repair the hedgehog importer"), ("assistant", "Done now.")]
    call = conv.turns[1].tools[0]
    assert call.error and call.output == "it did not go" and histories._paths_in(call, conv.workspace) == [os.path.normpath(f"{home[1]}/ide1.py")]
    assert c.read(logs["ide1"], state)[0] == []                         # nothing is read twice


def test_every_connector_ingests_and_history_is_searchable_across_agents(home):
    h, ws = home
    found = {d["agent"]: d["sources"] for d in histories.discover()}
    assert all(found[a] >= 1 for a in ("claude_code", "codex", "gemini_cli", "antigravity", "cline", "opencode", "cursor", "chatgpt"))
    with SessionLocal() as db:
        rep = histories.sync(db, budget_seconds=60)
        db.commit()
        assert all(rep[a]["turns"] >= 1 for a in found), rep
        # cross-agent recall: each agent's conversation is found by its own words
        for word, agent in [("zebra", "codex"), ("walrus", "gemini_cli"), ("octopus", "cline"), ("giraffe", "opencode"),
                            ("pelican", "cursor"), ("llama", "chatgpt"), ("parser", "claude_code")]:
            hits = histories.search(db, word, limit=5)
            assert any(x["agent"] == agent for x in hits), (word, hits)
        # graph: Claude edited parser.py, the error was resolved by later work, the plan became a decision
        parser = db.scalar(select(Entity).where(Entity.kind == "file", Entity.key == mem.norm_key("file", os.path.normpath(f"{ws}/parser.py"))))
        assert parser is not None
        preds = {f.predicate for f in mem.facts_about(db, parser)}
        assert {"MODIFIES", "IMPLEMENTED_BY"} <= preds
        err = db.scalar(select(Entity).where(Entity.kind == "error"))
        assert err is not None and any(f.predicate == "RESOLVED_BY" for f in mem.facts_about(db, err))
        assert db.scalar(select(Entity).where(Entity.kind == "decision", Entity.name.like("Use SQLite%"))) is not None
        assert db.scalar(select(Entity).where(Entity.kind == "decision", Entity.name.like("Move auth%"))) is not None
        # secrets never enter memory
        assert not db.scalar(select(func.count()).select_from(Episode).where(Episode.summary.like("%sk-abcdefghij%")))
        # multi-hop: project -> conversation -> agent
        proj = db.scalar(select(Entity).where(Entity.kind == "project", Entity.key == mem.norm_key("project", os.path.normpath(ws))))
        g = mem.traverse(db, proj, hops=2)
        assert any(n["kind"] == "ai_agent" for n in g["nodes"]) and all("source" in e for e in g["edges"])


def test_history_sync_is_incremental_and_resumes_after_restart(home):
    h, ws = home
    log = h / ".claude/projects/p/s1.jsonl"
    with SessionLocal() as db:
        first = histories.sync(db, agents=["claude_code"])["claude_code"]["turns"]
        db.commit()
    with SessionLocal() as db:                                    # a new process: cursors come from the database
        assert histories.sync(db, agents=["claude_code"])["claude_code"]["read"] == 0
        _jl(log, _claude_turns(ws, 3, False), mode="a")
        again = histories.sync(db, agents=["claude_code"])["claude_code"]
        db.commit()
        assert first >= 3 and again["turns"] == 1                  # only the appended turn
        n = db.scalar(select(func.count()).select_from(Episode).where(Episode.kind == "conversation.turn"))
        histories.sync(db, agents=["claude_code"])
        assert db.scalar(select(func.count()).select_from(Episode).where(Episode.kind == "conversation.turn")) == n


def test_live_session_waits_for_the_open_turn(home):
    h, ws = home
    log = h / ".claude/projects/p/live.jsonl"
    _jl(log, _claude_turns(ws, 7, False) + _claude_turns(ws, 8, False))
    os.utime(log, None)                                          # still being written
    with SessionLocal() as db:
        r = histories.sync(db, agents=["claude_code"])
        texts = [e.summary for e in db.scalars(select(Episode).where(Episode.kind == "conversation.turn"))]
        assert any("step 7" in t for t in texts) and not any("step 8" in t for t in texts)


# ------------------------------------------------------------------------------------------------ CASS
@pytest.fixture
def fake_cass(tmp_path, monkeypatch):
    calls = tmp_path / "calls.jsonl"
    script = tmp_path / "fake_cass.py"
    script.write_text(
        "import json, sys\n"
        f"open({str(calls)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], 'stdin': sys.stdin.read() if sys.stdin else ''}}) + '\\n')\n"
        "a = sys.argv[1:]\n"
        "if not a: print('TUI'); sys.exit(9)\n"
        "if a[0] == 'health': print(json.dumps({'status': 'healthy', 'healthy': True}))\n"
        "elif a[0] == 'search' and '--mode' in a and a[a.index('--mode') + 1] == 'hybrid':\n"
        "    print(json.dumps({'error': {'kind': 'semantic-unavailable', 'message': 'mode hybrid needs semantic'}})); sys.exit(3)\n"
        "elif a[0] == 'search':\n"
        "    print(json.dumps({'hits': [{'agent': 'codex', 'conversation_id': 'q9', 'workspace': 'C:/w/kiwi', 'title': 'Kiwi fix',\n"
        "        'source_path': 'C:/h/q9.jsonl', 'line_number': 4, 'snippet': 'set **token** ghp_abcdefghijklmnopqrstuvwxyz0123456789', 'score': 3.1, 'created_at': 1765000000000}]}))\n"
        "else: print(json.dumps({'ok': True}))\n", encoding="utf-8")
    if os.name == "nt":
        launcher = tmp_path / "cass.bat"
        launcher.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
    else:
        launcher = tmp_path / "cass"
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)
    monkeypatch.setenv("CASS_BIN", str(launcher))
    return calls


def test_cass_is_driven_only_through_robot_commands_and_feeds_memory(fake_cass, home):
    assert cass.health()["healthy"] is True
    with pytest.raises(ValueError):
        cass._run("tui", [])                                     # the interactive TUI can never be launched
    from agentoodle.cognition import sources

    with SessionLocal() as db:
        off = cass.history_search(db, "kiwi token", limit=5)
        assert off["cass"]["ok"] is False and not off["results"]                       # default: everything off
        sources.save(db, cass=True, agents={"codex": True})
        out = cass.history_search(db, "kiwi token", limit=5)
        db.commit()
        assert out["cass"]["ok"] and out["results"][0]["agent"] == "codex"
        hit = out["results"][0]
        assert "ghp_" not in hit["text"] and "**" not in hit["text"] and hit["when"].startswith("2025")
        conv = db.scalar(select(Entity).where(Entity.kind == "conversation", Entity.key.like("%q9%")))
        assert conv is not None
        assert db.scalar(select(Entity).where(Entity.kind == "project", Entity.name == "kiwi")) is not None
    calls = [json.loads(x) for x in fake_cass.read_text(encoding="utf-8").splitlines()]
    assert all(c["argv"] and c["argv"][0] in cass.ALLOWED for c in calls)            # never bare
    assert all(c["stdin"] == "" for c in calls)                                     # stdin closed: nothing to wait on
    searches = [c["argv"] for c in calls if c["argv"][0] == "search"]
    assert any("lexical" in a for a in searches)                                      # fell back when hybrid failed
    assert all("--robot-format" in a and "--no-maintenance" in a for a in searches)
    assert all(a[a.index("--agent") + 1] == "codex" for a in searches)                # only switched-on agents


def test_cass_absent_falls_back_to_own_memory(home, monkeypatch, tmp_path):
    monkeypatch.setenv("CASS_BIN", str(tmp_path / "nope"))
    monkeypatch.setattr("agentoodle.cognition.cass_install.installed_binary", lambda: None)
    monkeypatch.setattr("shutil.which", lambda *_a, **_k: None)
    with SessionLocal() as db:
        histories.sync(db)
        out = cass.history_search(db, "walrus")
        assert out["cass"]["ok"] is False and any(r["agent"] == "gemini_cli" for r in out["results"])


# ------------------------------------------------------------------------------------------------ repositories
def _repo(tmp: Path) -> Path:
    r = tmp / "shop"
    (r / ".git").mkdir(parents=True)
    (r / "src/shop/api").mkdir(parents=True)
    (r / "README.md").write_text("# Shop\nA tiny web shop for testing.\n", encoding="utf-8")
    (r / "requirements.txt").write_text("fastapi==0.110\nrequests>=2\n", encoding="utf-8")
    (r / "src/shop/__init__.py").write_text("", encoding="utf-8")
    (r / "src/shop/db.py").write_text('"""Database access."""\nclass Store:\n    def get(self, k):\n        return k\n', encoding="utf-8")
    (r / "src/shop/api/routes.py").write_text(
        "from fastapi import APIRouter\nfrom shop.db import Store\nrouter = APIRouter()\n\n"
        "@router.get('/items')\ndef items():\n    return Store().get(1)\n", encoding="utf-8")
    return r


def test_repository_intelligence_builds_l0_l1_l2_deps_and_apis_and_follows_changes(tmp_path):
    r = _repo(tmp_path)
    routes = r / "src/shop/api/routes.py"
    with SessionLocal() as db:
        perception.scan(db, str(r))
        repo.refresh(db)
        s = repo.summary(db, str(r))
        text = json.dumps(s)
        assert "Shop" in text and "/items" in text and "fastapi" in text.lower()
        f = mem.entity(db, "file", str(routes), touch=False)
        deps = [x for x in mem.facts_about(db, f, both_directions=False) if x.predicate == "DEPENDS_ON"]
        assert any("db.py" in (db.get(Entity, d.object_id).key or "") for d in deps if d.object_id)   # resolved internal import
        api = db.scalar(select(Entity).where(Entity.kind == "api"))
        assert api is not None and "/items" in api.name
        assert repo.summary(db, str(r / "src/shop"))                 # L1 of a directory
        # change: the import goes away -> the stale DEPENDS_ON is closed, history kept
        time.sleep(0.01)
        routes.write_text("def items():\n    return []\n", encoding="utf-8")
        os.utime(routes, (time.time() + 5, time.time() + 5))
        perception.scan(db, str(r))
        live = [x for x in mem.facts_about(db, f, both_directions=False) if x.predicate == "DEPENDS_ON"]
        assert not any("db.py" in (db.get(Entity, d.object_id).key or "") for d in live if d.object_id)
        assert db.scalar(select(func.count()).select_from(Fact).where(Fact.subject_id == f.id, Fact.predicate == "DEPENDS_ON",
                                                                       Fact.valid_to.is_not(None))) >= 1
        # deletion closes the file's facts
        routes.unlink()
        perception.scan(db, str(r))
        assert not [x for x in mem.facts_about(db, f, both_directions=False) if x.predicate != "exists"]
        found = package.gather(db, f"add a new endpoint to {r}", everything=True, project_path=str(r))
        assert "Shop" in package.as_text(found) and found["project"]["path"] == mem.norm_key("project", str(r))


def test_contradicting_sources_are_flagged(tmp_path):
    with SessionLocal() as db:
        p = mem.entity(db, "project", str(tmp_path / "x"), "x")
        mem.assert_fact(db, p, "database", value="postgres", source="history:codex", confidence=0.9)
        mem.assert_fact(db, p, "database", value="sqlite", source="history:cursor", confidence=0.9)
        assert db.scalar(select(Episode).where(Episode.kind == "fact.conflict")) is not None
        now = [f.value for f in mem.facts_about(db, p, predicate="database")]
        assert now == ["sqlite"]


def test_indexing_and_traversal_scale(tmp_path):
    r = tmp_path / "big"
    (r / ".git").mkdir(parents=True)
    for d in range(30):
        (r / f"m{d}").mkdir()
        for i in range(50):
            (r / f"m{d}" / f"f{i}.py").write_text(f"import os\nfrom m{(d + 1) % 30} import f{i}\n\ndef fn_{i}():\n    return {i}\n",
                                                encoding="utf-8")
    with SessionLocal() as db:
        t = time.monotonic()
        res = perception.scan(db, str(r), max_index=4000, budget_seconds=600)
        took = time.monotonic() - t
        assert res["indexed"] >= 1000, res
        proj = mem.entity(db, "project", str(r), touch=False)
        t = time.monotonic()
        g = mem.traverse(db, proj, hops=3, limit=2000)
        assert len(g["nodes"]) > 500 and time.monotonic() - t < 10
    print(f"indexed {res['indexed']} files in {took:.1f}s")


# ------------------------------------------------------------------------------------------------ filesystem protection
def _agent_and_task(db):
    from agentoodle.models import Agent, Task

    a = Agent(name=f"fs-{uuid.uuid4().hex[:6]}", role="worker", lifecycle_type="persistent", status="active",
              allowed_tools=["workspace_write", "workspace_read", "mcp__computer_files__files", "mcp__terminal__run_command"])
    db.add(a)
    db.flush()
    t = Task(prompt="x", agent_ids=[str(a.id)], status="running")
    db.add(t)
    db.commit()
    return a, t


def test_effects_are_classified_by_what_they_really_do(tmp_path):
    existing = tmp_path / "a.txt"
    existing.write_text("x", encoding="utf-8")
    E = fsguard.effects
    assert E("mcp__computer_files__files", {"action": "read", "path": str(existing)}) == []
    assert E("mcp__computer_files__files", {"action": "write", "path": str(existing)})[0].op == "modify"
    assert E("mcp__computer_files__files", {"action": "write", "path": str(tmp_path / "new.txt")})[0].op == "create"
    assert E("mcp__computer_files__files", {"action": "delete", "path": str(existing)})[0].op == "delete"
    assert [e.op for e in E("mcp__computer_files__files", {"action": "move", "path": str(existing), "destination": str(tmp_path / "b")})] == ["move", "create"]
    for cmd in ("git status", "dir C:\\", "Get-ChildItem . | Select-Object Name", "python --version", "cass search x --json"):
        assert fsguard.command_effects(cmd) == [], cmd
    for cmd in ("del a.txt", "echo hi > a.txt", "git commit -m x", "rm -rf /", "python script.py", "cass", "git branch newb",
                "Remove-Item x", "sed -i s/a/b/ f", "find . -delete", "pip install x", "npm install", "curl -X POST http://x"):
        assert fsguard.command_effects(cmd), cmd


def test_the_owner_is_not_asked_about_a_write_that_changes_nothing(monkeypatch):
    from agentoodle.cognition.models import Snapshot
    from agentoodle.hitl import controller as hitl
    from agentoodle.tools.gateway import tool_gateway

    asked = []

    async def allow(**kw):
        asked.append(kw["resource"])
        return hitl.Decision(status="approved")

    monkeypatch.setattr(hitl, "request_and_wait", allow)
    monkeypatch.setattr("agentoodle.tools.gateway.permission_engine.can_use_tool", lambda *a, **k: True)
    title = f"Report {uuid.uuid4().hex[:8]}"
    file = Path(tool_gateway.workspace) / f"outputs/{title}.md"
    with SessionLocal() as db:
        a, t = _agent_and_task(db)

        def write(**args):
            return asyncio.run(tool_gateway.execute(db, a, "document_write", {"title": title, **args}, task_id=t.id))

        assert write(markdown="first")["ok"] and len(asked) == 1
        again = write(markdown="first", path=f"outputs/{file.name}")
        assert again["ok"] and again["unchanged"] and len(asked) == 1                                # the same text: no question, no error
        other = write(markdown="second")
        assert not other["ok"] and "overwrite" in other["error"] and len(asked) == 1 and "first" in file.read_text(encoding="utf-8")
        assert write(markdown="second", overwrite=True)["ok"] and len(asked) == 2 and "change" in asked[1]       # a real change: asked, and it works
        assert "second" in file.read_text(encoding="utf-8")
        kept = [s for s in db.scalars(select(Snapshot)) if s.stored_at and Path(s.path).resolve() == file.resolve()]
        assert len(kept) == 1 and "first" in Path(kept[0].stored_at).read_text(encoding="utf-8")                 # and can be undone


def test_guard_asks_the_owner_and_a_refusal_binds_every_route(tmp_path, monkeypatch):
    from agentoodle.hitl import controller as hitl
    from agentoodle.tools.gateway import tool_gateway

    target = tmp_path / "notes.txt"
    target.write_text("keep me", encoding="utf-8")
    asked = []

    async def deny(**kw):
        asked.append(kw)
        return hitl.Decision(status="rejected", reason="no")

    monkeypatch.setattr(hitl, "request_and_wait", deny)
    monkeypatch.setattr("agentoodle.tools.gateway.permission_engine.can_use_tool", lambda *a, **k: True)
    with SessionLocal() as db:
        a, t = _agent_and_task(db)
        # through the real tool gateway: a write into the workspace is held for the owner, nothing is written
        r0 = asyncio.run(tool_gateway.execute(db, a, "workspace_write", {"path": "outputs/new-report.md", "content": "x"}, task_id=t.id))
        assert r0["ok"] is False and r0["fs_protection"] and len(asked) == 1
        assert not (Path(tool_gateway.workspace) / "outputs/new-report.md").exists()
        r = asyncio.run(tool_gateway.execute(db, a, "mcp__computer_files__files", {"action": "delete", "path": str(target)}, task_id=t.id))
        assert r["ok"] is False and r["fs_protection"] and target.exists()
        assert len(asked) == 2 and str(target) in asked[1]["description"]
        # the same target through the terminal is refused without asking again (no bypass)
        r2 = asyncio.run(tool_gateway.execute(db, a, "mcp__terminal__run_command", {"command": f'del "{target}"'}, task_id=t.id))
        assert r2["ok"] is False and r2["fs_protection"] and len(asked) == 2
        # another agent's job (a child agent, a workflow run) is bound by the same refusal
        b, t2 = _agent_and_task(db)
        r3 = asyncio.run(tool_gateway.execute(db, b, "mcp__computer_files__files", {"action": "write", "path": str(target), "content": "x"}, task_id=t2.id))
        assert r3["ok"] is False and len(asked) == 2 and target.read_text(encoding="utf-8") == "keep me"
        # reading is always free
        assert fsguard.effects("mcp__computer_files__files", {"action": "read", "path": str(target)}) == []
        assert fsguard.effects("workspace_read", {"path": "outputs/x"}) == []


def test_guard_approval_is_for_that_exact_call_only(tmp_path, monkeypatch):
    from agentoodle.hitl import controller as hitl

    asked = []

    async def approve(**kw):
        asked.append(kw)
        return hitl.Decision(status="approved")

    monkeypatch.setattr(hitl, "request_and_wait", approve)
    with SessionLocal() as db:
        a, t = _agent_and_task(db)
        args = {"action": "write", "path": str(tmp_path / "out.md"), "content": "hello"}
        refused, _ = asyncio.run(fsguard.enforce(db, a, "mcp__computer_files__files", args, t.id))
        assert refused is None and len(asked) == 1
        other = {"action": "write", "path": str(tmp_path / "other.md"), "content": "x"}
        asyncio.run(fsguard.enforce(db, a, "mcp__computer_files__files", other, t.id))
        assert len(asked) == 2                                      # a different file: asked again
        # outside a job nobody can be asked: refused
        refused, _ = asyncio.run(fsguard.enforce(db, a, "mcp__computer_files__files", other, None))
        assert refused is not None
        # the engine's own per-call approval counts once, without a second question
        third = {"action": "delete", "path": str(tmp_path / "z")}
        fsguard.note_approved(t.id, "mcp__computer_files__files", third)
        refused, _ = asyncio.run(fsguard.enforce(db, a, "mcp__computer_files__files", third, t.id))
        assert refused is None and len(asked) == 2


def test_owner_grants_allow_a_folder_and_only_the_owner_api_makes_them(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from agentoodle.hitl import controller as hitl
    from agentoodle.main import app

    async def never(**kw):
        raise AssertionError("should not ask")

    monkeypatch.setattr(hitl, "request_and_wait", never)
    with TestClient(app) as c:
        g = c.post("/api/v1/cognition/fs/grants", json={"path": str(tmp_path / "reports"), "ops": ["create"]}).json()
        assert g["ops"] == ["create"]
        assert c.get("/api/v1/cognition/fs").json()["mode"] == "strict"
    with SessionLocal() as db:
        a, t = _agent_and_task(db)
        ok, _ = asyncio.run(fsguard.enforce(db, a, "mcp__computer_files__files",
                                            {"action": "write", "path": str(tmp_path / "reports" / "r.md")}, t.id))
        assert ok is None
    from agentoodle.tools.gateway import tool_gateway
    assert not any("grant" in item["name"] or item["name"].startswith("fs_") for item in tool_gateway.catalog())  # no agent tool grants


# ------------------------------------------------------------------------------------------------ delegation
def test_one_the_person_ordered_and_all_below_it_can_be_stopped(monkeypatch):
    monkeypatch.setenv("COGNITION_DELEGATION", "true")
    with SessionLocal() as db:
        root = delegation.spawn(db, "repository", "Understand repo X")
        assert root.status == "waiting" and root.created_by == "owner"
        db.add(Investigation(specialty="x", title="t", objective="Look at diff", responsibilities=[], scope={}, trigger_key="d", created_by="report", parent_id=root.id, depth=2, status="waiting", progress=[]))
        db.flush()
        assert delegation.terminate(db, root.id) == 2


def test_investigation_runs_read_only_through_the_guardian_and_reports_findings(monkeypatch, tmp_path):
    from agentoodle.models import Task

    monkeypatch.setenv("COGNITION_DELEGATION", "true")
    calls = []

    def fake_propose(action, target, params, reason, proposer):
        calls.append(action)
        if action == "spawn_change_agent":
            return {"verdict": "APPROVAL", "proposal_id": str(uuid.uuid4()), "reasons": ["class C"]}
        with SessionLocal() as s:
            t = Task(prompt=params["prompt"], agent_ids=[], status="queued",
                     trigger_json={**params["context"], "read_only": True, "type": "overseer"})
            s.add(t)
            s.commit()
            return {"verdict": "ALLOW", "proposal_id": str(uuid.uuid4()), "execution": {"status": "executed", "result": {"task_id": str(t.id)}}}

    monkeypatch.setattr("agentoodle.overseer.clients.propose_and_execute", fake_propose)
    with SessionLocal() as db:
        read = delegation.spawn(db, "architecture", "Check layering")
        change = delegation.spawn(db, "testing", "Add tests", capability="change")
        db.commit()
        assert delegation.dispatch(db) == 2
        db.refresh(read), db.refresh(change)
        assert read.status == "running" and change.status == "awaiting_approval"
        assert set(calls) == {"spawn_investigation", "spawn_change_agent"}
        task = db.get(Task, uuid.UUID(read.task_id))
        # read-only is enforced in the tool gateway for the investigation's job
        from agentoodle.tools.gateway import _read_only_task
        assert _read_only_task(db, task.id)
        # the job finishes with a report -> findings become memory, follow-ups are only noticed
        task.status = "completed"
        task.result = {"final_output": "Done.\n```json\n" + json.dumps({"summary": "ok", "findings": [
            {"title": "Cycle between api and db", "severity": 3, "evidence": "imports", "recommendation": "split"}],
            "follow_ups": [{"specialty": "code_review", "objective": "Review db.py", "why": "cycle"}], "workflow": None}) + "\n```"}
        db.commit()
        monkeypatch.setattr("agentoodle.overseer.learning.task_succeeded", lambda t: True)
        delegation.monitor(db)
        db.refresh(read)
        assert read.status == "done"
        assert db.scalar(select(Episode).where(Episode.kind == "investigation.finding")) is not None
        assert db.scalar(select(Investigation).where(Investigation.parent_id == read.id)) is None
        assert db.scalar(select(governance.Discovery).where(governance.Discovery.source == "report")).what == "Review db.py"


def test_history_switches_default_off_and_live_sync_reads_only_switched_on_agents(home):
    from fastapi.testclient import TestClient

    from agentoodle.cognition import sources
    from agentoodle.main import app

    with TestClient(app) as c:
        lst = c.get("/api/v1/cognition/history/agents").json()
        assert lst["live"] is False and lst["cass"]["enabled"] is False
        assert lst["agents"] and not any(a["enabled"] for a in lst["agents"])
        assert {"claude_code", "antigravity", "cursor", "codex"} <= {a["agent"] for a in lst["agents"]}
        r = c.post("/api/v1/cognition/history/sync-now").json()
        assert r["agents"] == []                                                         # nothing is read while off
        c.put("/api/v1/cognition/history/agents/gemini", json={"enabled": True})
        c.put("/api/v1/cognition/history/settings", json={"live": True})
    with SessionLocal() as db:
        assert sources.enabled_connectors(db) == ["gemini_cli"]
    rep = sources._live_step()                                  # what the Overseer's live-sync loop runs every minute
    with SessionLocal() as db:
        assert set(k for k in rep if k not in {"via", "cass_index", "embedded"}) == {"gemini_cli"} and rep["gemini_cli"]["turns"] == 1
        agents = {e.data.get("agent") for e in db.scalars(select(Episode).where(Episode.kind == "conversation.turn"))}
        assert agents == {"gemini_cli"}


def test_folders_on_the_host_are_understood_through_the_helper(tmp_path, monkeypatch):
    """Agentoodle in a container cannot see the person's folders: the helper scans them and returns plain data."""
    from agentoodle.cognition import fsscan
    from agentoodle.db import SessionLocal

    proj = tmp_path / "hostproj"
    (proj / "app").mkdir(parents=True)
    (proj / "README.md").write_text("# HostProj\nTracks parcels for couriers.\n", encoding="utf-8")
    (proj / "requirements.txt").write_text("fastapi>=0.110\n", encoding="utf-8")
    (proj / "app" / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n@app.get('/parcels')\ndef parcels():\n    return []\n", encoding="utf-8")
    calls = []

    class Helper:   # what the desktop host route does, with the same JSON round trip
        def fs(self, op, body, timeout=120):
            calls.append(op)
            res = {"scan": lambda: fsscan.plan(body["root"], body["known"], body["max_index"], body["budget"]),
                   "git": lambda: {"repos": fsscan.git_info(body["root"])},
                   "dirs": lambda: {"dirs": fsscan.usable_dirs(body["paths"])}}[op]()
            return json.loads(json.dumps(res))

    monkeypatch.setattr(perception, "_helper_for", lambda root: Helper())
    with SessionLocal() as db:
        rep = perception.scan(db, str(proj))
        assert rep["via"] == "host helper" and rep["indexed"] == 3
        perception.scan_git(db, str(proj))
        repo.refresh(db)
        db.commit()
        p = db.scalar(select(mem.Entity).where(mem.Entity.kind == "project", mem.Entity.key == mem.norm_key("project", str(proj))))
        summary = repo.summary(db, str(proj))
        text = json.dumps(summary)
        assert "Tracks parcels" in text and "/parcels" in text, text[:600]
        (proj / "app" / "main.py").unlink()                      # deletion travels back too
        assert perception.scan(db, str(proj))["deleted"] == 1
        assert p is not None and calls.count("scan") == 2


def test_the_latest_changed_project_is_described_first_and_only_once():
    import asyncio
    import json

    from agentoodle.cognition import memory as mem, repo
    from agentoodle.db import SessionLocal

    asked = []

    async def chat(messages, schema):
        asked.append(messages[-1]["content"])
        return {"content": json.dumps({"purpose": "sells things", "architecture": "api and worker", "key_components": [], "risks": [], "open_questions": []})}

    with SessionLocal() as db:
        for name in ("narrate-old", "narrate-new"):
            e = mem.entity(db, "project", f"c:/{name}", name)
            mem.assert_fact(db, e, "summary_l0", value=f"Project {name}", source="test")
        db.flush()
        assert asyncio.run(repo.narrate(db, chat, limit=1)) == 1 and "narrate-new" in asked[0]
        assert repo.summary(db, "c:/narrate-new")["narrative"]["purpose"] == "sells things"
        asyncio.run(repo.narrate(db, chat, limit=1))
        assert "narrate-new" not in asked[1]                    # described already, and unchanged since
        db.rollback()
