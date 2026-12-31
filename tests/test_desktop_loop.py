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
    assert "no effect here, or what you wanted was so already" in seen[-1]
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
    assert "Price 20,049" in asked[0][0] and "A 20,049 and B 20,045" in asked[0][0] and "click Shop A" in asked[0][0] and [think for _, think in asked] == [False]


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


def test_a_window_that_shows_only_a_picture_is_read_again_when_the_picture_changed_and_can_be_clicked_by_place():
    """Excel told no controls: whatever the agent did, it was shown the first picture and heard that nothing had changed (2026-12-26)."""
    shows, clicks = ["empty sheet"], []

    async def call(tool, args):
        if tool == "click":
            clicks.append(args)
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": [{"pid": 7, "window_id": 9, "title": "Book"}]}}
        return {"ok": True, "images": [{"data": shows[0]}] if args.get("include_screenshot") else [], "structured_content": {"snapshot_id": "s", "window_title": "Book", "tree_markdown": "", "effect": "confirmed"}}

    async def read(images):
        return images[0]
    loop = dl.DesktopLoop(None, None, SimpleNamespace(), SimpleNamespace(id=None), None, read, lambda *a: None, lambda *a: None)
    loop.call, loop.current, loop.used = call, {"pid": 7, "window_id": 9, "title": "Book"}, [{}]
    loop.theirs = set()

    async def go():
        await loop.act("click", {"x": 5, "y": 6})
        assert not clicks                                    # no picture was read yet: the place would mean nothing
        await loop.observe()
        before = loop.last_sig
        assert "window unchanged" in await loop.observe() and loop.last_sig == before
        shows[0] = "Nila Textiles in row 62"
        seen = await loop.observe()
        assert "Nila Textiles" in seen and "unchanged" not in seen and loop.last_sig != before
        await loop.act("click", {"x": 430, "y": 86})
    asyncio.run(go())
    assert clicks == [{"pid": 7, "window_id": 9, "x": 430.0, "y": 86.0}]


def test_a_file_opened_by_its_path_and_the_windows_of_the_job_stay_its_own_in_the_next_piece_of_work():
    """Excel, opened by the agent itself one step before, stood among the person's own windows, and a file given as a start option was not opened (2026-12-26)."""
    windows = [{"pid": 1, "window_id": 1, "title": "Notes"}]

    async def call(tool, args):
        if tool == "launch_app" and args["name"] == "Excel":
            windows.append({"pid": 7, "window_id": 9, "title": "Excel"})
        elif tool == "launch_app":
            windows[-1]["title"] = "sales - Excel"               # shown in the empty window that is there
        return {"ok": True, "structured_content": {"windows": [dict(w) for w in windows]}}

    def screen(known=None):
        loop = dl.DesktopLoop(None, None, SimpleNamespace(), SimpleNamespace(id=None), None, None, lambda *a: None, lambda *a: None)
        loop.call = call
        if known:
            loop.restore(known)
        return loop

    async def go():
        first = screen()
        await first.observe()
        await first.launch({"name": "Excel"})
        known = json.loads(json.dumps(first.windows_known()))
        second = screen(known)
        await second.observe()
        assert second.theirs == {1} and second.opened == {9: ""}
        assert "is open" in await second.launch({"name": "C:/x/sales.xlsx"}) and second.current["window_id"] == 9 and second.opened == {9: ""}
        stranger = screen()                                       # another job: the window is the person's, the document it opens there is its own place
        windows[-1]["title"] = "Excel"
        await stranger.observe()
        await stranger.launch({"name": "C:\\x\\sales.xlsx"})
        assert stranger.theirs == {1, 9} and stranger.own_place == {9: "sales - Excel"}
        again = screen()
        await again.observe()
        await again.launch({"name": "C:/x/sales.xlsx"})          # it was open before this job: shown, but not the job's own
        assert again.current["window_id"] == 9 and not again.own_place and not again.opened
    asyncio.run(go())


def test_a_whole_row_is_typed_where_the_cursor_is():
    """The cells of a sheet are no field to write in: an agent sent every cell by itself, in the background, and it landed behind what another cell held (2026-12-26)."""
    desk = FakeDesktop()
    desk.minimized = False

    async def chat(messages, json_mode=False, schema=None, think=False):
        return {"content": json.dumps({"request_names_it": True}) if schema is dl.PLACE_SCHEMA else "{}"}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.current = {"pid": 7, "window_id": 9, "title": "Notes"}
    asyncio.run(loop.observe())
    out = asyncio.run(loop.act("type", {"text": "61\tNila Textiles\tTiruppur\n", "at_cursor": True}))
    typed = next(a for t, a in desk.calls if t == "type_text")
    assert typed["delivery_mode"] == "foreground" and "element_token" not in typed and "CONFIRMED: every piece" in out and not out.startswith("NOT")

    asyncio.run(loop.observe())
    real = desk.execute

    async def lost(db, agent, name, args, task_id=None):
        return {"ok": True} if name.endswith("type_text") else await real(db, agent, name, args, task_id)

    desk.execute = lost
    out = asyncio.run(loop.act("type", {"text": "Priya\tTiruppur", "at_cursor": True}))         # Tiruppur stands there already: no proof
    assert "NOT CONFIRMED" in out and "Priya; Tiruppur" in out

    desk.calls.clear()
    turns = iter([{"ok": False, "content": ["foreground_unavailable: Windows refused the foreground change; no input was sent. Retry"]}, {"ok": True}])

    async def held(db, agent, name, args, task_id=None):
        desk.calls.append((name.split("__")[-1], args))
        return next(turns) if name.endswith("press_key") else await real(db, agent, name, args, task_id)

    desk.execute = held
    asyncio.run(loop.act("key", {"key": "tab"}))
    assert [t for t, _ in desk.calls if t in {"press_key", "bring_to_front"}] in (["press_key", "bring_to_front", "press_key"], ["press_key", "bring_to_front", "bring_to_front", "press_key"])


def test_the_agent_goes_with_the_window_in_front():
    """Excel's "Go To": the text went to the sheet behind it, and when it had closed the agent went on reading a window that was gone (2026-12-26)."""
    desk = FakeDesktop()
    desk.minimized = False
    sheet, dialog, other = ({"pid": 7, "window_id": 9, "title": "Sheet"}, {"pid": 7, "window_id": 12, "title": "Go To"}, {"pid": 3, "window_id": 4, "title": "Mail"})
    shown, real = [[other]], desk.execute

    async def execute(db, agent, name, args, task_id=None):
        return {"ok": True, "structured_content": {"windows": shown[0]}} if name.endswith("list_windows") else await real(db, agent, name, args, task_id)

    async def chat(messages, json_mode=False, schema=None, think=False):
        return {"content": json.dumps({"request_names_it": True}) if schema is dl.PLACE_SCHEMA else "{}"}

    async def read(images):
        return None

    desk.execute = execute
    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    look = lambda *w: (shown.__setitem__(0, [other, *w]), asyncio.run(loop.observe()))[1]  # noqa: E731
    look()
    loop.current = dict(sheet)
    assert "opened in front" not in look(sheet) and loop.current["window_id"] == 9
    assert "opened in front" in look(sheet, dialog) and loop.current["window_id"] == 12
    assert "opened in front" not in look(sheet, dialog) and loop.current["window_id"] == 12
    assert "is closed" in look(sheet) and loop.current["window_id"] == 9
    assert "Choose the window" in look() and loop.current is None                        # never the person's own window by itself


def test_the_agent_is_told_the_size_of_its_window_and_can_change_it():
    """Excel opened 183 by 39 pixels small: no cell was drawn, and an agent typed over a record it could not see (2026-12-26)."""
    desk = FakeDesktop()
    desk.minimized, sent, real = False, [], desk.execute
    own = {"pid": 7, "window_id": 9, "title": "Sheet", "bounds": {"width": 183, "height": 39, "x": 5, "y": 5}}

    async def execute(db, agent, name, args, task_id=None):
        if name.endswith("list_windows"):
            return {"ok": True, "structured_content": {"windows": [own]}}
        if name.endswith("get_screen_size"):
            return {"ok": True, "structured_content": {"width": 1920, "height": 1080, "scale_factor": 1.25}}
        if name.endswith("set_window_frame"):
            sent.append(args)
            return {"ok": True, "content": ["Set."]}
        return await real(db, agent, name, args, task_id)

    async def chat(messages, json_mode=False, schema=None, think=False):
        return {"content": "{}"}

    async def read(images):
        return None

    desk.execute = execute
    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.current = dict(own)
    assert "183 by 39 pixels on a screen of 1920 by 1080" in asyncio.run(loop.observe())
    asyncio.run(loop.act("resize_window", {}))
    asyncio.run(loop.act("resize_window", {"width": 900, "height": 700}))
    assert [(a["window_id"], a.get("state"), a.get("width"), a.get("height")) for a in sent] == [(9, "maximize", None, None), (9, None, 900, 700)]


def _asked_in(asked, desk, dones, places):
    """A model that plans `dones` rounds, says for each whether it is done, and which windows can go."""
    async def chat(messages, json_mode=False, schema=None, think=False):
        asked.append((schema, messages[-1]["content"], [c[0] for c in desk.calls]))
        await asyncio.sleep(0.05)
        if schema is dl.READER_SCHEMA:
            return {"content": json.dumps({"shown": "", "done": dones[0] if len(dones) == 1 else dones.pop(0), "missing": "a part", "getting_on": True})}
        if schema is dl.TIDY_SCHEMA:
            return {"content": json.dumps({"places": places})}
        if schema is dl.PLACE_SCHEMA:
            return {"content": json.dumps({"request_names_it": True})}
        return {"content": json.dumps({"action": "done", "args": {"summary": "It says hello."}})}
    return chat


async def _no_picture(images):
    return None


def test_the_window_that_was_just_read_is_selected_from_the_start():
    desk, asked = FakeDesktop(), []
    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), _asked_in(asked, desk, [True], []), _no_picture, lambda *a: None, lambda *a: None)
    loop.begin_at = 9
    assert asyncio.run(loop.run("read the note", ""))["verified"] is True
    first = asked[0][1]
    assert "W0 is selected already" in first and 'Button "New page"' in first and "bring_to_front" not in [c[0] for c in desk.calls]
    gone, asked = FakeDesktop(), []                      # closed meanwhile: it begins as always
    loop = dl.DesktopLoop(gone, None, SimpleNamespace(), SimpleNamespace(id=None), _asked_in(asked, gone, [True], []), _no_picture, lambda *a: None, lambda *a: None)
    loop.begin_at = 77
    asyncio.run(loop.run("read the note", ""))
    assert "No window is selected right now." in asked[0][1]


def test_which_windows_can_go_is_asked_beside_the_check_and_nothing_goes_before_it_says_yes():
    desk, asked, told = FakeDesktop(), [], []
    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), _asked_in(asked, desk, [False, False, True], [{"n": 1, "why": "only read", "close": True, "front_asked_with": ""}]),
                          _no_picture, lambda *a: None, lambda kind, message, details: told.append((kind, len(asked))))
    loop.opened = {9: ""}
    loop.theirs = set()
    assert asyncio.run(loop.run("read the note", ""))["verified"] is True
    kinds = [s for s, *_ in asked]
    last_check = max(i for i, s in enumerate(kinds) if s is dl.READER_SCHEMA)
    assert kinds.count(dl.TIDY_SCHEMA) == 2 and kinds[-1] is dl.TIDY_SCHEMA and last_check >= len(kinds) - 2            # beside each check, never once more after it
    assert not any("hotkey" in calls for _, _, calls in asked)                                                          # nothing was closed while anybody was still asked
    assert [k for k, _ in told].count("desktop.tidy") == 1
