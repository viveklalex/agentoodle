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

    def start(app, address, another=False):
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
    said = apps.open_app("Brave", "https://a.example/search?q=norway+flag", in_front=False)
    assert said["window"]["window_id"] == 2 and desk.front == 1 and started == ["https://a.example/search?q=norway+flag"] and "behind" in said["note"]          # where it is, and that this is no mistake
    assert [w["handle"] for w in desk.all] == [1, 2]          # it does not cover the window they are in either
    desk.all.pop()
    apps.open_app("Brave", "https://a.example", in_front=True)
    assert desk.front == 2 and started[-1] == "https://a.example"


def test_an_address_is_a_new_tab_and_a_window_of_its_own_where_that_is_wanted(monkeypatch):
    ran = []
    monkeypatch.setattr(apps.os, "name", "nt")
    monkeypatch.setattr(apps.subprocess, "Popen", lambda line, **k: ran.append(line))
    apps._start({"by": "Brave", "program": "C:/brave.exe"}, "https://a.example")
    apps._start({"by": "Brave", "program": "C:/brave.exe"}, "https://a.example", another=True)
    assert ran == [["C:/brave.exe", "https://a.example"], ["C:/brave.exe", "--new-window", "https://a.example"]]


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
    monkeypatch.setattr(apps, "_start", lambda app, address, another=False: None)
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


# ------------------------------------------------------------------ closing a program is one step too (2026-12-27)
def _closing(desk, monkeypatch, asks=(), deaf=()):
    """Windows that go when they are asked to, but for those in `asks`, which ask something first and push themselves to the front."""
    from types import SimpleNamespace

    asked = []

    def post(hwnd, message, *_):
        asked.append((hwnd, message))
        if hwnd in deaf:
            return 0
        if hwnd in asks:
            desk.front = hwnd
        else:
            desk.all = [w for w in desk.all if w["handle"] != hwnd]
        return 1
    desk.user32, desk.wt = SimpleNamespace(GetForegroundWindow=lambda: desk.front, PostMessageW=post), SimpleNamespace(HWND=lambda h: h)
    desk.all += [{"handle": 2, "pid": 2, "title": "One - Brave", "minimized": False}, {"handle": 3, "pid": 2, "title": "Two", "minimized": True},
                 {"handle": 4, "pid": 9, "title": "All about Brave", "minimized": False}]
    monkeypatch.setattr(apps, "_running", lambda app: False)
    monkeypatch.setattr(apps, "WINDOW", 0.1)
    return asked


def test_closing_a_program_closes_all_its_windows_and_nobody_elses(pc, monkeypatch):
    desk, _ = pc
    asked = _closing(desk, monkeypatch)
    said = apps.close_app("brave")
    assert said["ok"] and said["closed"] == ["One - Brave", "Two"] and asked == [(2, 0x10), (3, 0x10)] and [w["handle"] for w in desk.all] == [1, 4] and desk.front == 1
    assert apps.close_app("Brave")["closed"] == [] and len(asked) == 2 and not apps.close_app("nobody")["ok"] and not apps.close_app("")["ok"]


def test_what_is_not_saved_is_asked_by_the_program_and_never_forced(pc, monkeypatch):
    desk, _ = pc
    asked = _closing(desk, monkeypatch, asks=(3,))
    said = apps.close_app("Brave")
    assert said["ok"] is False and said["closed"] == ["One - Brave"] and said["still_open"] == ["Two"] and "not saved" in said["error"] and len(asked) == 2 and desk.front == 1


def test_a_program_of_the_administrator_is_told_as_such(pc, monkeypatch):
    desk, _ = pc
    _closing(desk, monkeypatch, deaf=(2, 3))
    said = apps.close_app("Brave")
    assert said["ok"] is False and "administrator" in said["error"] and len(said["still_open"]) == 2


def test_closing_is_offered_with_the_screen_and_looked_at_like_opening():
    from agentoodle.hitl import controller
    from agentoodle.tools import ten

    name = "mcp__computer_files__close_app"
    assert ten.of(name) == "screen" and controller.is_high_risk(name)
