"""The talk of a job: what makes room and stays reachable, the call that failed twice, the answer read over afterwards, and a button that may pay or send."""
from __future__ import annotations

import asyncio
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from agentoodle.core import gate, loop, room
from agentoodle.evomind import utils
from agentoodle.hitl import supervisor
from agentoodle.integrations import mcp_bridge
from agentoodle.orchestration import shelf
from agentoodle.tools.gateway import BROWSER_CONFIRMED


def _step(n: int, content: str, name: str = "web", **args) -> list[dict]:
    return [{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": args or {"n": n}}}]}, {"role": "tool", "content": content}]


@pytest.fixture
def kept(monkeypatch):
    wholes: dict[str, str] = {}

    def keep(text, job):
        ref = "r" + hashlib.sha1(text.encode()).hexdigest()[:10]
        wholes[ref] = text
        return ref

    monkeypatch.setattr(shelf, "keep", keep)
    return wholes


# ---------------------------------------------------------------- room in the talk
def test_a_talk_that_fits_is_sent_as_it_is(kept):
    talk = [{"role": "system", "content": "s"}, *_step(1, "a" * 50_000), *_step(2, "b" * 50_000)]
    assert room.made(talk, "job", set()) is talk and not kept


def test_the_oldest_makes_room_and_is_kept_whole(kept):
    talk = [{"role": "system", "content": "s" * 9000}, *[m for n in range(10) for m in _step(n, f"{n}" * 30_000)]]
    before, away = json.dumps(talk), set()
    sent = room.made(talk, "job", away)
    assert json.dumps(talk) == before                                                  # the talk itself is not changed
    assert sum(len(m["content"]) for m in sent) <= room.LEAST
    assert sent[0] == talk[0] and sent[-1] == talk[-1]                                 # the order and what just came stay whole
    assert "result_read" in sent[2]["content"] and "0" * 30_000 in kept.values()       # the way to the whole
    more = [*talk, *_step(11, "x" * 5000)]
    assert room.made(more, "job", away)[: len(sent) - 1] == sent[:-1]                  # the beginning stays the same until it is full again


def test_the_older_answer_to_the_very_same_call_makes_room(kept):
    talk = [{"role": "system", "content": "s"}, *_step(1, "old " * 1000, page="list"), *_step(2, "other " * 1000, page="one"), *_step(3, "new " * 1000, page="list")]
    sent = room.made(talk, "job", set())
    assert len(sent[2]["content"]) < 1000 and "same call again" in sent[2]["content"]
    assert sent[4] == talk[4] and sent[6] == talk[6] and "old " * 1000 in kept.values()


def test_only_the_newest_pictures_stay_in_sight(kept):
    talk = [{"role": "system", "content": "s"}, *[{"role": "user", "content": f"shot {n}", "images": ["AAAA"]} for n in range(5)]]
    sent = room.made(talk, "job", set())
    assert [bool(m.get("images")) for m in sent[1:]] == [False, False, True, True, True]


def test_what_cannot_be_kept_is_not_cut(monkeypatch):
    monkeypatch.setattr(shelf, "keep", lambda text, job: "")
    talk = [{"role": "system", "content": "s"}, *[m for n in range(8) for m in _step(n, f"{n}" * 30_000)]]
    assert room.made(talk, "job", set()) == talk


# ---------------------------------------------------------------- a call that failed twice
def _loop(results):
    one = loop.Loop.__new__(loop.Loop)
    one.failed, one.changed, ran = {}, 0, []
    one._log = lambda *a: None
    one._changes = lambda name, args, _: name == "files"

    async def run(name, args):
        ran.append(name)
        return results.pop(0) if results else {"ok": True}

    one._run = run
    return one, ran


def test_a_call_that_failed_twice_alike_waits_until_something_changed():
    one, ran = _loop([{"ok": False, "error": "no such page"}] * 2)
    call = lambda name="web": asyncio.run(one._one(name, {"url": "x"}, ""))      # noqa: E731
    call(), call()
    third = call()
    assert third["not_run"] and "no such page" in third["error"] and len(ran) == 2
    assert call("files")["ok"] and call()["ok"] and ran[-1] == "web"                   # something was changed: it may be tried again


def test_a_call_that_failed_twice_may_be_tried_again_after_a_while(monkeypatch):
    one, ran = _loop([{"ok": False, "error": "not there yet"}] * 2)
    clock = [100.0]
    monkeypatch.setattr(loop, "perf_counter", lambda: clock[0])
    for _ in range(2):
        asyncio.run(one._one("web", {}, ""))
    clock[0] += loop.A_WHILE + 1
    assert asyncio.run(one._one("web", {}, ""))["ok"]


def test_a_call_that_works_is_never_held_back():
    one, ran = _loop([])
    for _ in range(12):
        assert asyncio.run(one._one("web", {"page": 1}, ""))["ok"]
    assert len(ran) == 12


# ---------------------------------------------------------------- the answer read over afterwards
@pytest.mark.parametrize("said, better", [
    ("STANDS", ""), ("I looked again and the reviewer is wrong about the date.", ""),
    ("The total was wrong.\nANSWER:\nThe total is 41.", "The total is 41."), ("<think>ANSWER: no</think>STANDS", "")])
def test_only_a_whole_new_answer_takes_the_place_of_the_old_one(said, better):
    one = loop.Loop.__new__(loop.Loop)

    async def reader(_):
        return "The total is wrong", True

    async def chat(**_):
        return {"content": said}

    one._second_reader, one.messages, one._count = reader, [], lambda r: None
    one.job = SimpleNamespace(client=SimpleNamespace(chat=chat), model="m")
    assert asyncio.run(one.read_after("The total is 40.")) == better


# ---------------------------------------------------------------- a button that may pay, send or delete
ASK = {"ok": False, "requires_confirmation": True, "what": "Pay now", "url": "https://shop.example.com/pay"}


def _gate(monkeypatch, answers, mode="supervised", fine=True, proceed=True):
    calls, asked = [], []

    async def execute(db, agent, name, arguments, task_id=None):
        calls.append((arguments, BROWSER_CONFIRMED.get()))
        said = answers.pop(0)
        return {"ok": said.get("ok"), "structured_content": said, "content": [json.dumps(said)]}

    async def judged(request, name, arguments, about, **_):
        asked.append(("supervisor", supervisor.WINDOW.get()))
        return fine, "because"

    async def person(**k):
        asked.append(("owner", k["description"]))
        return SimpleNamespace(proceed=proceed, status="approved" if proceed else "denied", reason="")

    monkeypatch.setattr(gate.tool_gateway, "execute", execute)
    monkeypatch.setattr(supervisor, "judged", judged)
    monkeypatch.setattr(gate.hitl, "request_and_wait", person)
    monkeypatch.setattr(gate.hitl, "risk_mode", lambda db: mode)
    monkeypatch.setattr(gate.talk, "request", lambda db, task: "Buy the shoes")
    monkeypatch.setattr(gate.activity_manager, "record", lambda *a, **k: None)
    import agentoodle.agents.fundamentals as f
    monkeypatch.setattr(f, "load_profile", lambda db: {})
    monkeypatch.setattr(f, "profile_text", lambda p: "")
    db, task, agent = SimpleNamespace(commit=lambda: None), SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4(), name="A")
    return calls, asked, lambda name, args: asyncio.run(gate._run(db, task, agent, None, name, args, None, None, None))


def test_an_agent_cannot_say_yes_to_its_own_payment(monkeypatch):
    calls, asked, run = _gate(monkeypatch, [dict(ASK)], fine=None, proceed=False)
    out = run("mcp__ai_browser__browser_click", {"selector": "e4", "confirm_sensitive": True})
    assert "confirm_sensitive" not in calls[0][0] and not calls[0][1] and len(calls) == 1
    assert [a[0] for a in asked] == ["supervisor", "owner"] and "Pay now" in asked[0][1]
    assert out["blocked_by"] == "owner" and out["not_pressed"] == "Pay now"


def test_the_supervisor_lets_it_through(monkeypatch):
    calls, asked, run = _gate(monkeypatch, [dict(ASK), {"ok": True}])
    assert run("mcp__ai_browser__browser_click", {"selector": "e4"})["ok"]
    assert calls[1] == ({"selector": "e4", "confirm_sensitive": True}, True) and [a[0] for a in asked] == ["supervisor"]
    assert not BROWSER_CONFIRMED.get()


def test_the_owner_who_allows_everything_is_not_asked(monkeypatch):
    calls, asked, run = _gate(monkeypatch, [dict(ASK), {"ok": True}], mode="allow")
    assert run("mcp__ai_browser__browser_click", {"selector": "e4"})["ok"] and not asked


def test_several_steps_go_on_from_the_button(monkeypatch):
    steps = [{"op": "fill", "selector": "e1", "text": "a"}, {"op": "click", "selector": "e2"}, {"op": "wait_for", "text": "Thanks"}]
    calls, asked, run = _gate(monkeypatch, [
        {"ok": False, "tab_id": "t1", "steps": [{"ok": True, "step": 1}, {**ASK, "step": 2}], "total_steps": 3},
        {"ok": True, "tab_id": "t1", "steps": [{"ok": True, "step": 1}, {"ok": True, "step": 2}], "total_steps": 2}])
    out = run("mcp__ai_browser__browser_run_steps", {"steps": steps})["structured_content"]
    assert [s["op"] for s in calls[1][0]["steps"]] == ["click", "wait_for"] and calls[1][0]["steps"][0]["confirm_sensitive"] and calls[1][0]["tab_id"] == "t1"
    assert [s["step"] for s in out["steps"]] == [1, 2, 3] and out["completed_steps"] == 3 and out["total_steps"] == 3      # nothing filled twice


def test_a_step_that_fails_after_the_button_is_named_by_its_own_number(monkeypatch):
    steps = [{"op": "fill", "selector": "e1", "text": "a"}, {"op": "click", "selector": "e2"}, {"op": "click", "selector": "e3"}, {"op": "wait"}]
    _, _, run = _gate(monkeypatch, [
        {"ok": False, "tab_id": "t1", "steps": [{"ok": True, "step": 1}, {**ASK, "step": 2}], "total_steps": 4, "error": "Step 2 did not work: asks"},
        {"ok": False, "tab_id": "t1", "steps": [{"ok": True, "step": 1}, {"ok": False, "step": 2}], "total_steps": 3, "error": "Step 2 did not work: gone. The 1 after it were not done."}])
    out = run("mcp__ai_browser__browser_run_steps", {"steps": steps})["structured_content"]
    assert out["error"] == "Step 3 did not work: gone. The 1 after it were not done." and [s["ok"] for s in out["steps"]] == [True, True, False]


def test_a_long_browser_step_is_waited_for():
    short = mcp_bridge.call_timeout("browser_click", "ai_browser", {})
    assert mcp_bridge.call_timeout("browser_collect_items", "ai_browser", {"max_seconds": 600}) > 600 > short


# ---------------------------------------------------------------- where something belongs
def test_scopes_and_systems():
    assert utils.normalize_scope(url="https://www.Example.com/path?q=1") == "domain:example.com"
    assert utils.normalize_scope(app="MyEditor.exe") == "app:myeditor"
    assert [utils.normalize_os(x) for x in ("Windows", "Darwin", "Ubuntu 24.04")] == ["windows", "macos", "linux"]
    clean = utils.scrub_secrets("Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9 sk-1234567890abcdef")
    assert "eyJhbGci" not in clean and "sk-1234567890abcdef" not in clean
