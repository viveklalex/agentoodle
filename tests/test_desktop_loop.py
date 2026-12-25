"""The general desktop observe → act loop: one action per step, restore minimized windows, judge before success."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle.orchestration import desktop_loop as dl


class FakeDesktop:
    def __init__(self):
        self.calls, self.minimized, self.text = [], True, ""

    async def execute(self, db, agent, name, args, task_id=None):
        tool = name.split("__")[-1]
        self.calls.append((tool, args))
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": [{"pid": 7, "window_id": 9, "title": "Notes", "app_name": "Notes.exe"}]}}
        if tool == "launch_app":
            return {"ok": True, "ready_window": {"pid": 7, "window_id": 9, "title": "Notes"}}
        if tool == "bring_to_front":
            self.minimized = False
            return {"ok": True}
        if tool == "get_window_state":
            x = -32000 if self.minimized else 0
            tree = f'- [0] Button "New page"\n- [1] Document "Body" value="{self.text}"\n' + "".join(f"- [{i}] Button \"b{i}\"\n" for i in range(2, 9))
            return {"ok": True, "structured_content": {"window_bounds": {"x": x, "width": 900}, "snapshot_id": "s1",
                                                       "tree_markdown": tree, "window_title": "Notes"}}
        if tool == "type_text":
            self.text += args["text"]
        return {"ok": True}


def test_loop_restores_acts_and_judges():
    desk = FakeDesktop()
    script = iter([
        {"action": "launch_app", "args": {"name": "Notes"}},
        {"action": "click", "args": {"element": 0}},
        {"action": "type", "args": {"text": "Hello from the loop"}},
        {"action": "done", "args": {"summary": "Typed the sentence."}},
    ])

    async def chat(messages, json_mode=False, schema=None, think=False):
        if schema is dl.READER_SCHEMA:
            seen = "Hello from the loop" in messages[-1]["content"]
            return {"content": json.dumps({"done": seen, "missing": "" if seen else "text not visible"})}
        if schema is dl.PLACE_SCHEMA:                    # "is this place part of the request?": in these tests it is
            return {"content": json.dumps({"request_names_it": True})}
        return {"content": json.dumps(next(script))}

    async def read(images):
        return None

    task = SimpleNamespace(id=None)
    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), task, chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(loop.run("open Notes and write a sentence", ""))
    assert out["verified"] is True and out["output"] == "Typed the sentence.", out          # its own words, as it wrote them
    tools = [c[0] for c in desk.calls]
    assert "bring_to_front" not in tools                               # a readable window is never raised just to look
    assert tools.index("click") < tools.index("type_text")
    assert ("click", {"element_token": "s1:0"}) in desk.calls
    assert 'click {"control": "Button' in dl.procedure_summary("x", out["tools_used"]) and "New page" in dl.procedure_summary("x", out["tools_used"])


def test_done_without_evidence_is_not_accepted():
    desk = FakeDesktop()

    async def chat(messages, json_mode=False, schema=None, think=False):
        if schema is dl.READER_SCHEMA:
            return {"content": json.dumps({"done": False, "missing": "nothing was typed"})}
        if schema is dl.PLACE_SCHEMA:                    # "is this place part of the request?": in these tests it is
            return {"content": json.dumps({"request_names_it": True})}
        return {"content": json.dumps({"action": "done", "args": {"summary": "All done!"}})}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(loop.run("write a sentence", ""))
    assert out["verified"] is False and "nothing was typed" in out["output"]


def test_area_rows_are_not_click_targets():
    desk = FakeDesktop()
    desk.minimized = False

    async def chat(messages, json_mode=False, schema=None, think=False):
        if schema is dl.PLACE_SCHEMA:                    # "is this place part of the request?": in these tests it is
            return {"content": json.dumps({"request_names_it": True})}
        return {"content": "{}"}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.current = {"pid": 7, "window_id": 9, "title": "Notes"}
    real = desk.execute

    async def with_pane(db, agent, name, args, task_id=None):
        r = await real(db, agent, name, args, task_id)
        if name.endswith("get_window_state"):
            r["structured_content"]["tree_markdown"] = r["structured_content"]["tree_markdown"].replace("Document", "Pane")
        return r

    desk.execute = with_pane
    obs = asyncio.run(loop.observe())
    assert "(area 1) Pane" in obs
    out = asyncio.run(loop.act("click", {"element": 1}))
    assert "whole area" in out and not any(c[0] == "click" for c in desk.calls)


def test_text_already_present_is_not_proof():
    desk = FakeDesktop()
    desk.minimized = False
    desk.text = "Hello there friend"

    async def chat(messages, json_mode=False, schema=None, think=False):
        if schema is dl.PLACE_SCHEMA:                    # "is this place part of the request?": in these tests it is
            return {"content": json.dumps({"request_names_it": True})}
        return {"content": "{}"}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.current = {"pid": 7, "window_id": 9, "title": "Notes"}
    real = desk.execute

    async def swallow(db, agent, name, args, task_id=None):   # typing goes nowhere
        if name.endswith("type_text"):
            desk.calls.append(("type_text", args))
            return {"ok": True}
        return await real(db, agent, name, args, task_id)
    desk.execute = swallow
    out = asyncio.run(loop.act("type", {"text": "Hello there friend"}))
    assert "NOT CONFIRMED" in out and "already" in out
    desk.execute = real
    out = asyncio.run(loop.act("type", {"text": "Second line here"}))
    assert "CONFIRMED" in out and "NOT" not in out


def test_click_that_changes_nothing_is_reported_and_apps_are_recorded():
    desk = FakeDesktop()
    desk.minimized = False
    script = iter([
        {"action": "launch_app", "args": {"name": "Notes"}},
        {"action": "click", "args": {"element": 3}},          # the fake window does not change on click
        {"action": "give_up", "args": {"reason": "stop"}},
    ])
    seen = []

    async def chat(messages, json_mode=False, schema=None, think=False):
        if schema is dl.READER_SCHEMA:
            return {"content": json.dumps({"done": False, "missing": "b3 not pressed"})}
        if schema is dl.PLACE_SCHEMA:                    # "is this place part of the request?": in these tests it is
            return {"content": json.dumps({"request_names_it": True})}
        seen.append(messages[-1]["content"])
        return {"content": json.dumps(next(script))}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(loop.run("press b3", ""))
    assert "probably had no effect" in seen[-1]
    assert "Apps: Notes" in dl.procedure_summary("press b3", out["tools_used"])


def test_vision_reading_is_reused_while_window_unchanged():
    class FewControls(FakeDesktop):
        async def execute(self, db, agent, name, args, task_id=None):
            r = await super().execute(db, agent, name, args, task_id)
            if name.endswith("get_window_state") and not args.get("include_screenshot"):
                r["structured_content"]["tree_markdown"] = '- [0] Button "OK"\n'
            if args.get("include_screenshot"):
                r["images"] = [{"data": "img"}]
            return r
    desk = FewControls()
    desk.minimized = False
    reads = []

    async def read(images):
        reads.append(1)
        return "a canvas"

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), None, read, lambda *a: None, lambda *a: None)
    loop.current = {"pid": 7, "window_id": 9, "title": "Notes"}
    asyncio.run(loop.observe())
    obs = asyncio.run(loop.observe())
    assert len(reads) == 1 and "window unchanged" in obs


@pytest.mark.parametrize("getting_on, steps", [([True, True, False], 72), ([False], 24)])
def test_a_long_task_goes_on_until_the_agent_only_repeats_itself(monkeypatch, getting_on, steps):
    said, looks = {"steps": 0}, iter(getting_on)

    async def chat(messages, json_mode=False, schema=None, think=False):
        said["steps"] += 1
        return {"content": json.dumps({"thought": "t", "actions": [{"action": "key", "args": {"key": f"f{said['steps']}"}}]})}

    async def nothing(*a, **k):
        return ""

    async def judge(goal, said=""):
        return {"done": False, "missing": "the rest", "getting_on": next(looks)}

    async def act(action, args):
        return "pressed"
    loop = dl.DesktopLoop(None, None, SimpleNamespace(), SimpleNamespace(id=None), chat, nothing, lambda *a: None, lambda *a: None)
    monkeypatch.setattr(loop, "offered", lambda: {"key": "press a key"})
    for name, fn in (("observe", nothing), ("judge", judge), ("act", act), ("follow_place", nothing)):
        monkeypatch.setattr(loop, name, fn)
    out = asyncio.run(loop.run("do four things", ""))
    assert out["verified"] is False and "the rest" in out["output"] and said["steps"] == steps


def test_the_reader_sees_every_window_the_agent_saw_and_its_answer():
    """Two shops were read one after the other; the first page was gone when the check looked, and a right answer was refused four times (2026-12-25)."""
    asked = []

    async def chat(messages, json_mode=False, schema=None, think=False):
        asked.append((messages[-1]["content"], think))
        return {"content": json.dumps({"done": True, "missing": "", "getting_on": True})}

    async def observe(read=False):
        return "Shop B 20,045"
    loop = dl.DesktopLoop(None, None, SimpleNamespace(), SimpleNamespace(id=None), chat, None, lambda *a: None, lambda *a: None)
    loop.observe, loop.seen, loop.actions = observe, {"Shop A": "Price 20,049", "Shop B": "Price 20,045"}, ["click Shop A → ok"]
    assert asyncio.run(loop.judge("two prices", "A 20,049 and B 20,045"))["done"] is True
    assert "Price 20,049" in asked[0][0] and "A 20,049 and B 20,045" in asked[0][0] and "click Shop A" in asked[0][0] and asked[0][1] is True


def test_a_picture_of_the_screen_is_a_file_the_agent_can_name():
    """Asked to send a picture of the screen, the agent had taken two and was told of neither (2026-12-25)."""
    class Desk(FakeDesktop):
        async def execute(self, db, agent, name, args, task_id=None):
            if name.endswith("get_desktop_state"):
                self.calls.append(("get_desktop_state", args))
                return {"ok": True, "images": [{"data": "aGk=", "mime_type": "image/png"}], "saved_images": ["screenshots/desk-1.png"]}
            return await super().execute(db, agent, name, args, task_id)
    desk, told = Desk(), []

    async def chat(messages, json_mode=False, schema=None, think=False):
        told.append(messages[-1]["content"])
        if schema is dl.READER_SCHEMA:
            return {"content": json.dumps({"done": True, "missing": ""})}
        kept = any("screenshots/desk-1.png" in str(m["content"]) for m in messages)
        return {"content": json.dumps({"action": "done", "args": {"summary": "The picture is screenshots/desk-1.png."}} if kept else {"action": "picture", "args": {"of": "screen"}})}

    async def read(images):
        return "a desktop with two windows"
    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(asyncio.wait_for(loop.run("take a picture of my desktop", ""), 20))
    assert out["output"] == "The picture is screenshots/desk-1.png." and [c[0] for c in desk.calls].count("get_desktop_state") == 1
    assert any("a desktop with two windows" in t for t in told)


def test_a_wrong_value_is_replaced_not_added_to():
    desk = FakeDesktop()
    desk.minimized, desk.text = False, "TiruppurTiruppur"
    real = desk.execute

    async def execute(db, agent, name, args, task_id=None):
        if name.endswith("set_value"):
            desk.calls.append(("set_value", args))
            desk.text = args["value"]
            return {"ok": True, "content": ["Value set."]}
        return await real(db, agent, name, args, task_id)
    desk.execute = execute

    async def chat(messages, json_mode=False, schema=None, think=False):
        return {"content": json.dumps({"request_names_it": True})}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.current = {"pid": 7, "window_id": 9, "title": "Notes"}
    asyncio.run(loop.observe())
    assert "set" in loop.offered()
    assert asyncio.run(loop.act("set", {"element": 1, "value": "Tiruppur"})) == "Value set."
    assert ("set_value", {"element_token": "s1:1", "value": "Tiruppur"}) in desk.calls and desk.text == "Tiruppur"
    assert "not in the current" in asyncio.run(loop.act("set", {"element": 99, "value": "x"}))
