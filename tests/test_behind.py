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


def test_a_program_that_starts_slowly_is_waited_for_and_never_looked_for_by_the_agent(pc, monkeypatch):
    """WhatsApp stood on the screen while the agent asked for it again and again, for three minutes (2026-12-27)."""
    desk, _ = pc
    calls = []
    monkeypatch.setattr(apps, "_start", lambda app, address: None)
    monkeypatch.setattr(apps, "WINDOW", 0.05)

    def running(app):
        calls.append(1)
        if len(calls) == 3:
            desk.all.append({"handle": 2, "pid": 2, "title": "", "minimized": False})
        return True
    monkeypatch.setattr(apps, "_running", running)
    assert apps.open_app("Brave")["window"]["window_id"] == 2 and len(calls) >= 3
    desk.all.pop()
    monkeypatch.setattr(apps, "COMING", 0.1)
    said = apps.open_app("Brave")
    assert said["running"] and "is done" in said["note"]          # it sits beside the clock: open all the same
    monkeypatch.setattr(apps, "_running", lambda app: False)
    assert "not running" in apps.open_app("Brave")["note"]


def test_an_app_of_the_store_is_known_by_its_family():
    app = {"by": "527A.WhatsAppDesktop_cv1g1gv!App", "program": ""}
    assert apps._is_of(r"C:\Program Files\WindowsApps\527A.WhatsAppDesktop_2.26.1.0_x64__cv1g1gv\WhatsApp.Root.exe", app)
    assert not apps._is_of(r"C:\Program Files\WindowsApps\527A.WhatsAppDesktop_2.26.1.0_x64__other\WhatsApp.exe", app) and not apps._is_of("", app) and not apps._is_of(r"C:\a.exe", {"by": "a", "program": ""})


def test_a_session_of_the_screen_that_ran_out_is_begun_again_without_the_agent():
    from agentoodle.integrations.mcp_bridge import OWN_UPKEEP, MCPBridge

    asked, over = [], [True]

    async def call_tool(name, arguments):
        asked.append((name, arguments.get("session")))
        ended = name == "list_apps" and over[0]
        over[0] = over[0] and name != "start_session"
        return SimpleNamespace(isError=ended, structuredContent=None, content=[SimpleNamespace(text="session has ended\nNext: start it again" if ended else "two apps")])
    b = MCPBridge()
    b.external_tools["mcp__cua__list_apps"] = {"server": "cua", "remote_name": "list_apps", "config": {"not_offered": OWN_UPKEEP}}
    b._sessions["cua"] = SimpleNamespace(call_tool=call_tool)
    said = asyncio.run(b.call("mcp__cua__list_apps", {"session": "one"}))
    assert said["ok"] and said["content"] == ["two apps"] and asked == [("list_apps", "one"), ("start_session", "one"), ("list_apps", "one")]
