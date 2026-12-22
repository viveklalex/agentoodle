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
        if "check whether a computer task" in messages[0]["content"]:
            seen = "Hello from the loop" in messages[-1]["content"]
            return {"content": json.dumps({"done": seen, "missing": "" if seen else "text not visible"})}
        if schema is dl.PLACE_SCHEMA:                    # "is this place part of the request?": in these tests it is
            return {"content": json.dumps({"request_names_it": True})}
        if "Write the final report" in messages[0]["content"]:
            return {"content": "Everything was done."}
        if "List the parts of a request" in messages[0]["content"]:
            return {"content": "{}"}
        return {"content": json.dumps(next(script))}

    async def read(images):
        return None

    task = SimpleNamespace(id=None)
    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), task, chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(loop.run("open Notes and write a sentence", ""))
    assert out["verified"] is True, out
    tools = [c[0] for c in desk.calls]
    assert "bring_to_front" not in tools                               # a readable window is never raised just to look
    assert tools.index("click") < tools.index("type_text")
    assert ("click", {"element_token": "s1:0"}) in desk.calls
    assert 'click {"control": "Button' in dl.procedure_summary("x", out["tools_used"]) and "New page" in dl.procedure_summary("x", out["tools_used"])


def test_done_without_evidence_is_not_accepted():
    desk = FakeDesktop()

    async def chat(messages, json_mode=False, schema=None, think=False):
        if "check whether a computer task" in messages[0]["content"]:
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
        if "check whether a computer task" in messages[0]["content"]:
            return {"content": json.dumps({"done": False, "missing": "b3 not pressed"})}
        if schema is dl.PLACE_SCHEMA:                    # "is this place part of the request?": in these tests it is
            return {"content": json.dumps({"request_names_it": True})}
        seen.append(messages[-1]["content"])
        if "Write the final report" in messages[0]["content"]:
            return {"content": "Everything was done."}
        if "List the parts of a request" in messages[0]["content"]:
            return {"content": "{}"}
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


def test_loop_finishes_once_a_confirmed_action_meets_the_goal():
    """The model never says done and keeps acting: the loop checks the goal after each confirmed action and stops."""
    desk = FakeDesktop()
    desk.minimized = False
    actions = []

    async def chat(messages, json_mode=False, schema=None, think=False):
        if "check whether a computer task" in messages[0]["content"]:
            screen = messages[-1]["content"].split("Screen now:")[-1]          # judge the screen, not the request
            seen = "Agentoodle desktop test OK" in screen
            return {"content": json.dumps({"done": seen, "missing": "" if seen else "text not typed"})}
        if schema is dl.PLACE_SCHEMA:                    # "is this place part of the request?": in these tests it is
            return {"content": json.dumps({"request_names_it": True})}
        step = ({"action": "launch_app", "args": {"name": "Notes"}} if not actions
                else {"action": "type", "args": {"text": "Agentoodle desktop test OK"}})
        if "Write the final report" in messages[0]["content"]:
            return {"content": "Everything was done."}
        actions.append(step["action"])
        return {"content": json.dumps(step)}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(loop.run("open Notes and type: Agentoodle desktop test OK", ""))
    assert out["verified"] is True, out
    assert [c[0] for c in desk.calls].count("type_text") == 1          # typed once, never repeated
    assert desk.text == "Agentoodle desktop test OK"


@pytest.mark.parametrize("still_open,steps,verified", [([3, 2, 0], 72, True), ([4], 24, False), ([3, 3], 48, False), ([3, 2, 1, 1], 96, False)])
def test_a_long_task_goes_on_only_while_more_of_it_is_proven_done(monkeypatch, still_open, steps, verified):
    from agentoodle.orchestration import desktop_loop as dl

    done = {"steps": 0}

    async def chat(messages, json_mode=False, schema=None, think=False):
        done["steps"] += 1
        return {"content": json.dumps({"thought": "t", "actions": [{"action": "key", "args": {"key": f"f{done['steps']}"}}]})}

    async def nothing(*a, **k):
        return ""

    loop = dl.DesktopLoop(None, None, SimpleNamespace(), SimpleNamespace(id=None), chat, nothing, lambda *a: None, lambda *a: None)
    counts = iter(still_open)

    async def judge(goal):
        loop.open_parts = next(counts)
        return loop.open_parts == 0, "the rest"

    async def split(goal):
        return [{"kind": "do", "part": str(n)} for n in range(4)] + [{"kind": "limit", "part": "do not save"}]

    async def act(action, args):
        return "pressed"

    async def report(goal):
        return "All done."

    monkeypatch.setattr(loop, "offered", lambda: {"key": "press a key"})
    for name, fn in (("observe", nothing), ("judge", judge), ("split", split), ("act", act), ("report", report), ("follow_place", nothing)):
        monkeypatch.setattr(loop, name, fn)
    out = asyncio.run(loop.run("do four things", ""))
    assert out["verified"] is verified and done["steps"] == steps
    assert verified or "the rest" in out["output"] or "within 96" in out["output"]

