"""The person goes on with their work while a job uses a program or a page (the owner, 2026-12-26: "why does it need a live tab, then I have to be there until it finishes")."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle.mcp_servers import apps
from agentoodle.orchestration import desktop_loop as dl
from test_windows_put_back import Desk, _job, quick  # noqa: F401 - the same small desk


class Handles:
    """Windows as the opener sees them; what opens pushes itself to the front."""
    def __init__(self):
        self.front, self.all = 1, [{"handle": 1, "pid": 1, "title": "Letter", "minimized": False}]
        self.user32 = SimpleNamespace(GetForegroundWindow=lambda: self.front, SetWindowPos=self.under)
        self.wt = SimpleNamespace(HWND=lambda h: h)

    def under(self, handle, other, *_):
        moved = next(w for w in self.all if w["handle"] == handle)
        self.all.remove(moved)
        self.all.insert([w["handle"] for w in self.all].index(other) + 1, moved)

    def windows(self):
        return [dict(w) for w in self.all]


@pytest.fixture
def pc(monkeypatch):
    desk, started = Handles(), []

    def start(app, address):
        started.append(address)
        desk.all.insert(0, {"handle": 2, "pid": 2, "title": "Results - Brave", "minimized": False})
        desk.front = 2
    monkeypatch.setattr(apps, "installed", lambda anew=False: {"Brave": {"by": "Brave", "program": "C:/brave.exe"}})
    monkeypatch.setattr(apps, "_desk", lambda: desk)
    monkeypatch.setattr(apps, "_program_of", lambda pid: "C:/brave.exe" if pid == 2 else "C:/letter.exe")
    monkeypatch.setattr(apps, "_start", start)
    monkeypatch.setattr(apps, "_to_front", lambda d, handle: setattr(d, "front", handle))
    monkeypatch.setattr(apps, "SETTLE", 0.1)
    monkeypatch.setattr(apps, "_busy", lambda d: False)
    return desk, started


def test_a_page_opens_behind_or_in_front_as_it_is_wanted(pc):
    desk, started = pc
    said = apps.open_app("Brave", "https://a.example/search?q=norway+flag")
    assert said["window"]["window_id"] == 2 and desk.front == 1 and started == ["https://a.example/search?q=norway+flag"] and "behind" in said["note"]
    assert [w["handle"] for w in desk.all] == [1, 2]          # it does not cover the window they are in either
    desk.all.pop()
    apps.open_app("Brave", "https://a.example", in_front=True)
    assert desk.front == 2 and started[-1] == "https://a.example"


def test_an_address_never_becomes_a_tab_in_the_window_the_person_reads(monkeypatch):
    ran = []
    monkeypatch.setattr(apps.os, "name", "nt")
    monkeypatch.setattr(apps.subprocess, "Popen", lambda line, **k: ran.append(line))
    apps._start({"by": "Brave", "program": "C:/brave.exe"}, "https://a.example")
    assert ran == [["C:/brave.exe", "--new-window", "https://a.example"]]


def test_an_address_alone_opens_in_the_browser_they_use_and_behind_as_well(pc, monkeypatch):
    desk, _ = pc
    monkeypatch.setattr(apps, "_usual_browser", lambda: "C:/brave.exe")
    said = apps.open_app("", "https://a.example", in_front=False)
    assert said["window"]["window_id"] == 2 and desk.front == 1


def test_a_window_does_not_come_to_the_front_while_the_person_types(pc, monkeypatch):
    desk, _ = pc
    monkeypatch.setattr(apps, "_busy", lambda d: True)
    said = apps.open_app("Brave", "https://a.example", in_front=True)
    assert desk.front == 1 and "behind" in said["note"]


def test_a_person_who_went_somewhere_else_meanwhile_stays_there(pc):
    desk, _ = pc
    desk.front = 7
    apps._stay_with(desk, 1, 2)
    assert desk.front == 7


def _top(desk):
    return max((w for w in desk.w.values() if w["is_on_screen"]), key=lambda w: w["z_index"])["window_id"]


def test_the_front_is_the_persons_again_before_the_agent_thinks(monkeypatch):
    desk = Desk("behind")
    fronts = []
    loop, _ = _job(desk, [{"action": "focus_window", "args": {"window": "Chat"}}, {"action": "read_screen", "args": {}}, {"action": "done", "args": {"summary": "read"}}])
    real = loop.chat

    async def chat(*a, **k):
        fronts.append(_top(desk))
        return await real(*a, **k)
    loop.chat = chat
    asyncio.run(loop.run("what is new in the chat app", ""))
    assert "bring_to_front" in [t for t, _ in desk.calls] and set(fronts) == {1}               # it had to come up to be read, and nobody waited behind it


def test_a_window_out_of_the_taskbar_comes_back_behind_the_others():
    desk = Desk("minimized")
    loop, asked = _job(desk, [{"action": "focus_window", "args": {"window": "Chat"}}, {"action": "done", "args": {"summary": "seen"}}])
    asyncio.run(loop.run("what is new in the chat app", ""))
    tools = [t for t, _ in desk.calls]
    assert "show_behind" in tools and "bring_to_front" not in tools and "it was minimized" in asked[0] and desk.w[2]["is_on_screen"] is False


def test_what_is_plainly_done_is_not_thought_about_and_what_is_not_is():
    looks = []

    async def chat(messages, json_mode=False, schema=None, think=False):
        looks.append(think)
        return {"content": json.dumps({"shown": "", "done": answers.pop(0), "missing": "", "getting_on": True})}
    loop, _ = _job(Desk("behind"), [])
    loop.chat = chat
    for answers, wanted in (([True], [False]), ([False, True], [False, True]), ([False, False], [False, True])):
        looks.clear()
        done = answers[-1]
        assert asyncio.run(loop.judge("open the chat"))["done"] is done and looks == wanted
