"""An app that is closed, minimized or behind others is brought up by the agent itself, pictured alone, and put back as it was (the owner, 2026-12-26)."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle.core import talk, tools
from agentoodle.orchestration import desktop_loop as dl


class Desk:
    """Two windows of the person: an editor in front, and a chat that is minimized, behind, or not running at all."""

    def __init__(self, how, exact=True):
        self.calls, self.exact = [], exact
        self.w = {1: {"pid": 1, "window_id": 1, "title": "Editor", "app_name": "Editor", "is_on_screen": True, "z_index": 9}}
        if how != "closed":
            self.w[2] = {"pid": 2, "window_id": 2, "title": "Chat", "app_name": "Chat", "is_on_screen": how != "minimized", "z_index": 1}

    async def execute(self, db, agent, name, args, task_id=None):
        tool, wid = name.split("__")[-1], int(args.get("window_id") or 0)
        self.calls.append((tool, args))
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": [dict(w) for w in self.w.values()]}}
        if tool == "launch_app":
            self.w.setdefault(2, {"pid": 2, "window_id": 2, "title": "Chat", "app_name": "Chat", "is_on_screen": True, "z_index": 10})
            return {"ok": True, "structured_content": {"pid": 2}}
        if tool == "bring_to_front":
            self.w[wid].update(is_on_screen=True, z_index=max(w["z_index"] for w in self.w.values()) + 1)
        if tool == "show_behind":
            if not self.exact:
                return {"ok": False, "error": "no such tool"}
            self.w[wid].update(is_on_screen=True, z_index=0)
        if tool == "minimize_window":
            if not self.exact:
                return {"ok": False, "error": "no such tool"}
            self.w[wid]["is_on_screen"] = False
        if tool == "hotkey" and args["keys"] == ["win", "down"]:
            self.w[wid]["is_on_screen"] = False
        if tool == "hotkey" and args["keys"] == ["alt", "f4"]:
            del self.w[wid]
        if tool == "get_window_state" and args.get("include_screenshot"):
            return {"ok": True, "images": [{"data": "x"}], "saved_images": ["screenshots/chat.png"]} if self.w[wid]["is_on_screen"] else {"ok": True}
        return {"ok": True, "structured_content": {"tree_markdown": "".join(f'- [{i}] Button "b{i}"\n' for i in range(8)), "snapshot_id": "s"}}


def _job(desk, steps, close=True, show=""):
    script, asked = iter(steps), []

    async def chat(messages, json_mode=False, schema=None, think=False):
        if schema is dl.READER_SCHEMA:
            return {"content": json.dumps({"done": True, "missing": ""})}
        if schema is dl.TIDY_SCHEMA:
            asked.append(messages[-1]["content"])
            return {"content": json.dumps({"places": [{"n": n, "why": "", "close": close, "front_asked_with": show} for n in (1, 2)]})}
        return {"content": json.dumps(next(script))}

    async def read(images):
        return "the chat with its messages"
    return dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None), asked


PICTURE = [{"action": "picture", "args": {"of": "window"}}, {"action": "done", "args": {"summary": "taken"}}]


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    real = asyncio.sleep
    monkeypatch.setattr(dl.asyncio, "sleep", lambda s: real(0))


@pytest.mark.parametrize("way", [{"action": "focus_window", "args": {"window": "Chat"}}, {"action": "launch_app", "args": {"name": "Chat"}}])
@pytest.mark.parametrize("exact", [True, False])
def test_a_minimized_app_is_brought_up_pictured_and_minimized_again(way, exact):
    desk = Desk("minimized", exact)
    loop, asked = _job(desk, [way, *PICTURE])
    assert asyncio.run(loop.run("a picture of the chat app", ""))["verified"]
    assert loop.pictures == [{"file": "screenshots/chat.png", "of": 'the window "Chat"', "shows": "the chat with its messages"}]
    assert "it was minimized" in asked[0] and desk.w[2]["is_on_screen"] is False and desk.w[1]["is_on_screen"]
    assert (["win", "down"] in [a.get("keys") for _, a in desk.calls]) is not exact          # the keyboard only where the exact way is missing
    assert 2 in desk.w                                                                        # put away, never ended


def test_a_window_the_person_wants_in_front_stays_there():
    desk = Desk("minimized")
    loop, _ = _job(desk, [{"action": "focus_window", "args": {"window": "Chat"}}, {"action": "done", "args": {"summary": "open"}}], close=False, show="bring it to the front")
    asyncio.run(loop.run("open the chat app and bring it to the front", ""))
    assert desk.w[2]["is_on_screen"] and desk.w[2]["z_index"] > desk.w[1]["z_index"]


def test_what_becomes_of_a_window_is_decided_by_the_persons_own_words():
    """The work order said "open the app so that it is visible", and the window stayed open although only a picture was asked for (2026-12-26)."""
    loop, asked = _job(Desk("minimized"), [{"action": "focus_window", "args": {"window": "Chat"}}, *PICTURE])
    loop.asked = "send me a picture of the chat app"
    asyncio.run(loop.run("open the chat app so that it is visible, and take a picture", ""))
    said = json.loads(asked[0])
    assert said["THE PERSON ASKED"] == "send me a picture of the chat app" and said["THE WORK ORDER"].startswith("open the chat app")


def test_an_app_that_was_closed_is_started_and_closed_again():
    desk = Desk("closed")
    loop, _ = _job(desk, [{"action": "launch_app", "args": {"name": "Chat"}}, *PICTURE])
    asyncio.run(loop.run("a picture of the chat app", ""))
    assert loop.pictures and list(desk.w) == [1]


def test_what_was_in_front_comes_to_the_front_again():
    desk = Desk("behind")
    loop, asked = _job(desk, [{"action": "focus_window", "args": {"window": "Chat"}}, {"action": "read_screen", "args": {}}, *PICTURE])
    asyncio.run(loop.run("a picture of the chat app", ""))
    assert "it was behind others" in asked[0] and desk.w[1]["z_index"] > desk.w[2]["z_index"] and desk.w[2]["is_on_screen"]


def test_the_agent_is_told_that_it_opens_things_itself_and_does_not_get_the_inner_tool():
    assert "never has to open anything" in tools.SCREEN_WORK["function"]["description"] and "Never ask the person to open" in dl.DesktopLoop.GUIDANCE
    spec = lambda n: {"type": "function", "function": {"name": n, "description": "", "parameters": {"type": "object", "properties": {}}}}  # noqa: E731
    hand = tools.Hand([spec("mcp__cua__click"), spec(dl.MINIMIZE), spec("mcp__terminal__run_command")])
    assert dl.MINIMIZE not in str(hand.can()) and "run_command" in str(hand.can())


def test_a_step_is_judged_by_the_whole_conversation_and_only_the_person_asks(monkeypatch):
    task = SimpleNamespace(prompt="opened", trigger_json={"session_id": "s", "message_id": "m"})
    monkeypatch.setattr(talk, "before", lambda db, s, m: [{"role": "user", "content": "a screenshot of the chat app"}, {"role": "assistant", "content": "Please open it."}])
    text = talk.request(None, task)
    assert text.startswith("opened") and "THE PERSON: a screenshot of the chat app" in text and "THE AGENT: Please open it." in text and "Only what THE PERSON wrote" in text
    assert talk.request(None, SimpleNamespace(prompt="hello", trigger_json=None)) == "hello"


def test_only_words_the_person_really_said_bring_a_window_to_the_front():
    loop, _ = _job(None, [])
    loop.asked = "Open Paint and draw a face,  and put it in FRONT of everything"
    assert loop._said_so("put it in front of everything.", "") and not loop._said_so("", "") and not loop._said_so(None, "")
    assert not loop._said_so("The drawing is unsaved work the person wants to keep in front of them", "")
    loop.asked = "draw a face"
    assert not loop._said_so("put it in front", "put it in front")          # the order of another agent is no word of the person
