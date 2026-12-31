"""What the owner waits for happens at once: thoughts are seen while they are thought, an answer goes out before it is read over, a program opens by its name,
and a file is found by its name without walking the disk (2026-12-26)."""
import asyncio
import os
import time
from pathlib import Path

import pytest

from agentoodle import live
from agentoodle.core import loop, tools
from agentoodle.db import SessionLocal
from agentoodle.hitl.controller import is_high_risk
from agentoodle.mcp_servers import apps, local_files
from agentoodle.mcp_servers.names import Names
from agentoodle.models import ExecutionEvent, Task
from agentoodle.services.execution_events import add_execution_event
from agentoodle.tools import ten
from test_one_loop import Model, ask, world  # noqa: F401 - the same small world

CHAT = "7c1f3c52-0a55-4f0e-9d5e-2f4c6d8a9b10"


@pytest.fixture(autouse=True)
def nothing_heard():
    live.ear.jobs.clear()
    yield
    live.ear.jobs.clear()


# ------------------------------------------------------------------ thinking is seen
def test_thoughts_steps_and_words_are_told_in_order():
    job = ask()
    voice = live.Voice(job, "")
    voice(1, "think", "The owner ")
    voice(1, "think", "wants a file.")
    with SessionLocal() as db:
        add_execution_event(db, "tool.started", "x", task_id=job, details={"tool": "files", "arguments": {"path": "C:/a.txt"}})
        db.commit()
    voice.through()
    voice(2, "say", "Here it is.")
    assert [(i["k"], i["t"]) for i in live.ear.jobs[str(job)]] == [("think", "The owner wants a file."), ("step", "Working with files: C:/a.txt"), ("say", "Here it is.")]
    with SessionLocal() as db:
        add_execution_event(db, "task.completed", "done", task_id=job)
        db.commit()
    assert str(job) not in live.ear.jobs


def test_only_one_line_to_the_model_is_told_and_a_dead_one_is_forgotten(monkeypatch):
    voice = live.Voice("j", "")
    voice(1, "think", "first ")
    voice(2, "think", "SECOND ")
    voice(1, "think", "goes on")
    assert [i["t"] for i in live.ear.jobs["j"]] == ["first goes on"]
    monkeypatch.setattr(live, "QUIET", 0.0)
    voice(2, "think", "second alone")
    assert [i["t"] for i in live.ear.jobs["j"]] == ["second alone"]


def test_a_page_that_opens_later_gets_what_was_said_before():
    async def page():
        live.Voice("j", "Helper")(1, "think", "so far")
        told = live.ear.follow()
        first = await anext(told)
        live.Voice("j", "Helper")(1, "think", " and on")
        then = await asyncio.wait_for(anext(told), 2)
        await told.aclose()
        return first, then
    first, then = asyncio.run(page())
    assert first["jobs"]["j"] == [{"w": "Helper", "k": "think", "t": "so far"}] and then["t"] == " and on" and not live.ear.pages


# ------------------------------------------------------------------ the answer does not wait
def _run(task_id, model):
    async def go():
        with SessionLocal() as db:
            got = await loop.execute(db, db.get(Task, task_id), client=model)
            task = db.get(Task, task_id)
            task.result, task.status = got, "completed"
            db.commit()
            read = len(model.read)
        await asyncio.gather(*list(loop.AFTER))
        return got, read
    return asyncio.run(go())


LOOK = [("files", {"action": "read", "path": "C:/a"})]


def test_who_sits_in_the_chat_gets_the_answer_before_it_is_read_over(world):  # noqa: F811
    model = Model(LOOK, "Four files.")
    got, read = _run(job := ask(trigger_json={"session_id": CHAT}), model)
    assert got["final_output"] == "Four files." and read == 0 and len(model.read) == 1
    with SessionLocal() as db:
        assert db.get(Task, job).result["final_output"] == "Four files."


def test_a_fault_found_afterwards_is_put_right_where_the_person_sees_it(world):  # noqa: F811
    model = Model(LOOK, "Four files.", "ANSWER:\nFive files.")
    model.reader = "SURE: 20\nFAULTS: There are five files, not four."
    got, _ = _run(job := ask(trigger_json={"session_id": CHAT}), model)
    assert got["final_output"] == "Four files."
    with SessionLocal() as db:
        kept = db.get(Task, job).result
        assert kept["final_output"] == "Five files." and kept["put_right"]
        assert db.query(ExecutionEvent).filter_by(task_id=job, event_type="answer.put_right").count() == 1


def test_an_answer_that_stands_is_left_as_it_is(world):  # noqa: F811
    model = Model(LOOK, "Four files.", "STANDS.")
    model.reader = "SURE: 50\nFAULTS: Perhaps five."
    _run(job := ask(trigger_json={"session_id": CHAT}), model)
    with SessionLocal() as db:
        assert db.get(Task, job).result["final_output"] == "Four files."


# ------------------------------------------------------------------ programs open by their name
KNOWN = {"Brave": {"by": "Brave", "program": "C:/brave.exe"}, "Notepad": {"by": "N!App", "program": ""}, "Notepad++": {"by": "npp", "program": "C:/npp.exe"},
         "Visual Studio Code": {"by": "code", "program": "C:/code.exe"}, "Visual Studio Installer": {"by": "vsi", "program": "C:/vsi.exe"}}


@pytest.fixture
def started(monkeypatch):
    done = []
    monkeypatch.setattr(apps, "installed", lambda anew=False: KNOWN)
    monkeypatch.setattr(apps, "ready", lambda: None)
    monkeypatch.setattr(apps, "_desk", lambda: None)
    monkeypatch.setattr(apps, "_start", lambda app, address, another=False: done.append((app and app["by"], address)))
    return done


def test_a_program_opens_by_its_name_and_a_page_in_the_browser_that_was_named(started, monkeypatch):
    monkeypatch.setattr(apps, "_usual_browser", lambda: "")
    assert apps.open_app("brave")["opened"] == "Brave" and apps.open_app("notepad")["opened"] == "Notepad" and apps.open_app("studio code")["ok"]
    assert apps.open_app("Brave", "google.com")["address"] == "https://google.com" and apps.open_app(address="https://a.example/x?y=1")["ok"]
    assert started == [("Brave", ""), ("N!App", ""), ("code", ""), ("Brave", "https://google.com"), (None, "https://a.example/x?y=1")]


def test_nothing_is_opened_that_is_not_installed_or_not_clear(started):
    two = apps.open_app("visual studio")
    assert not two["ok"] and two["installed"] == ["Visual Studio Code", "Visual Studio Installer"]
    assert apps.open_app("zork")["installed"] == sorted(KNOWN)
    for wrong in ("file:///C:/a.exe", "--load-extension=C:/x", "javascript:alert(1)", "https://a.example --flag", 'https://a.example" x'):
        assert not apps.open_app("Brave", wrong)["ok"], wrong
    assert not apps.open_app()["ok"] and started == []


def test_the_programs_of_a_mac_and_of_linux(tmp_path):
    (tmp_path / "Safari.app").mkdir()
    (tmp_path / "firefox.desktop").write_text("[Desktop Entry]\nName=Firefox\nType=Application\nExec=firefox %u\n[Desktop Action new]\nName=New\n", encoding="utf-8")
    (tmp_path / "hidden.desktop").write_text("[Desktop Entry]\nName=Hidden\nNoDisplay=true\n", encoding="utf-8")
    assert list(apps._mac([tmp_path])) == ["Safari"] and list(apps._linux([tmp_path])) == ["Firefox"]


def test_opening_is_an_action_of_the_screen_and_is_looked_at_like_every_other_act_there():
    name = "mcp__computer_files__open_app"
    assert ten.of(name) == "screen" and is_high_risk(name) and is_high_risk("mcp__cua__launch_app")
    hand = tools.Hand([{"type": "function", "function": {"name": name, "description": "open", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}}}])
    assert hand.groups == {"screen": [hand.groups["screen"][0]]}


# ------------------------------------------------------------------ files are found by their name
def _names(home):
    n = Names(str(home), lambda top: local_files._walk(Path(top)), local_files._elsewhere)
    n.begin()
    until = time.monotonic() + 20
    while not n.ready and time.monotonic() < until:
        time.sleep(0.05)
    assert n.ready
    return n


def _found(n, folder, wanted):
    return sorted(os.path.basename(f) for f, _ in n.find(str(folder), wanted) if f)


def test_names_are_known_without_walking_and_follow_every_change(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Docs" / "deep").mkdir(parents=True)
    (home / "Docs" / "deep" / "My Résumé.PDF").write_text("x")
    (home / "a.txt").write_text("x")
    monkeypatch.setattr(Path, "home", lambda: home)
    n = _names(home)
    monkeypatch.setattr(local_files, "NAMES", n)
    assert _found(n, home, "*résumé*") == ["My Résumé.PDF"] and _found(n, home / "Docs", "*.txt") == [] and _found(n, home, "*") == ["My Résumé.PDF", "a.txt"]
    (home / "new" / "in").mkdir(parents=True)
    (home / "new" / "in" / "b.TXT").write_text("x")
    (home / "a.txt").rename(home / "c.txt")
    time.sleep(0.3)
    assert _found(n, home, "*.txt") == ["b.TXT", "c.txt"]
    (home / "c.txt").unlink()
    assert _found(n, home, "*.txt") == ["b.TXT"]
    assert not n.has(str(tmp_path)) and n.has(str(home / "Docs"))
    monkeypatch.setattr(local_files, "resolve", lambda p, **_: Path(p))
    got = local_files.tool_search_files(str(home), "*.txt")
    assert [os.path.basename(m["name"]) for m in got["matches"]] == ["b.TXT"] and got["finished"] and got["folders_searched"] == 5
