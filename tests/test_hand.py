"""Mouse and keyboard used freely inside a window, and seeing the window while doing it (2026-12-27)."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle.mcp_servers import hand
from agentoodle.orchestration import desktop_loop as dl


class Desk:
    def __init__(self):
        self.did, self.at = [], (5, 5)

    def cursor(self):
        return self.at

    def move(self, x, y):
        self.at = (x, y)

    def mouse(self, flags, data=0):
        self.did.append({0x2: "down", 0x4: "up", 0x8: "rdown", 0x10: "rup", 0x0800: f"wheel {data}"}[flags])

    def key_vk(self, vk, up):
        self.did.append(f"{'-' if up else '+'}{vk:x}")

    def type_text(self, text):
        self.did.append(f"text {text}")


class Window:
    left, top, width, height = 100, 50, 800, 600

    def __init__(self, covered=False, front=True):
        self.desk, self.covered, self.front, self.way = Desk(), covered, front, []

    def in_front(self):
        return self.front

    def under(self):
        return not self.covered

    def go(self, x, y):
        self.way.append((round(x), round(y)))
        self.desk.at = (round(100 + x), round(50 + y))

    def where(self):
        return self.desk.at[0] - 100, self.desk.at[1] - 50


def test_a_stroke_is_one_press_along_all_its_places_and_the_pointer_goes_home():
    w = Window()
    said = hand.do(["drag 10 10 60 10 60 40"], w)
    assert said["ok"] and w.desk.did == ["down", "up"] and w.way[0] == (10, 10) and w.way[-1] == (60, 40) and (60, 10) in w.way and len(w.way) > 10
    assert w.desk.at == (5, 5)


def test_every_way_of_a_hand():
    w = Window()
    assert hand.do(["move 5 5", "double 20 20", "right 30 30", "hold shift", "click 40 40", "free shift", "wheel 2 50 50", "press ctrl+a", "type  Hi #3"], w)["ok"]
    assert w.desk.did == ["down", "up", "down", "up", "rdown", "rup", "+10", "down", "up", "-10", "wheel -240", "+11", "+41", "-41", "-11", "text  Hi #3"]


@pytest.mark.parametrize("line", ["drag 10 10", "click 900 10", "jump 3 3", "press win+r", "move a b", "wheel", "click 1 2 3 4", "wait"])
def test_nothing_is_done_when_one_line_cannot_be_read(line):
    w = Window()
    said = hand.do(["click 10 10", line], w)
    assert not said["ok"] and said["error"].startswith("Nothing was done") and not w.desk.did and not w.way


def test_nothing_is_pressed_in_another_window_and_nothing_stays_pressed():
    w = Window(covered=True)
    assert "another window" in hand.do(["click 10 10"], w)["error"] and not w.desk.did
    w = Window(front=False)
    assert not hand.do(["type secret"], w)["ok"] and not w.desk.did
    w = Window()
    real, w.go = w.go, lambda x, y: (Window.go(w, x, y), setattr(w.desk, "at", (700, 500)) if len(w.way) > 5 else None)
    said = hand.do(["hold shift", "drag 10 10 300 10"], w)
    assert "moved the mouse themselves" in said["error"] and w.desk.did[-2:] == ["up", "-10"] and w.desk.at == (700, 500)


def test_places_are_read_in_the_picture_and_done_in_the_window():
    w = Window()
    hand.do(["click 100 50"], w, scale=0.5)
    assert w.way == [(200, 100)]


# ------------------------------------------------------------------------------------------------ the loop that uses it
class Screen:
    def __init__(self, blind=False):
        self.calls, self.blind = [], blind

    async def execute(self, db, agent, name, args, task_id=None):
        tool = name.split("__")[-1]
        self.calls.append((tool, args))
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": [{"pid": 7, "window_id": 9, "title": "Sketch", "app_name": "Sketch.exe", "z_index": 3, "bounds": {"width": 1000, "height": 800}}]}}
        if tool == "get_window_state" and args.get("include_screenshot"):
            return {"ok": True, "images": [{"data": "img"}], "structured_content": {"frame_scale": 0.5, "screenshot_width": 500, "screenshot_height": 400}}
        if tool == "get_window_state":
            rows = "" if self.blind else "".join(f'- [{i}] Button "b{i}"\n' for i in range(8)) + '- [8] Pane "Paper"\n'
            return {"ok": True, "structured_content": {"snapshot_id": "s1", "tree_markdown": rows, "window_title": "Sketch", "degraded": self.blind,
                                                       "elements": [] if self.blind else [{"element_index": 3, "frame": {"x": 100, "y": 20, "w": 40, "h": 20}}, {"element_index": 8, "frame": {"x": 0, "y": 200, "w": 1000, "h": 600}}]}}
        if tool == "by_hand":
            return {"ok": True, "structured_content": {"ok": True, "took_ms": 40}}
        return {"ok": True, "structured_content": {}}


def _loop(screen, facts=None, sees=True):
    async def chat(messages, json_mode=False, schema=None, think=False):
        return {"content": json.dumps(facts or {})}

    async def read(images):
        raise AssertionError("whoever sees the picture itself needs nobody to tell about it")

    async def words(images):
        return "(1,2)-(3,4): Anna"

    loop = dl.DesktopLoop(screen, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.sees, loop.words, loop.current, loop.theirs = sees, words, {"pid": 7, "window_id": 9, "title": "Sketch"}, set()
    return loop


def test_the_picture_goes_to_the_one_who_decides_with_the_places_of_its_areas():
    async def go():
        loop = _loop(Screen())
        loop.show = True
        obs = await loop.observe()
        assert loop.shown == ["img"] and "Anna" in obs and "(0,100)-(500,400)" in obs and "500 by 400" in obs
        said = await loop.act("hand", {"lines": ["click #3", "drag 100 200 120 210", "type #3"]})
        args = next(a for t, a in loop.gw.calls if t == "by_hand")
        assert args["lines"] == ["click 60 15", "drag 100 200 120 210", "type #3"] and args["picture_width"] == 500 and "40 ms" in said
        await loop.observe()
        assert loop.shown == ["img"]                 # what a hand did is looked at
        await loop.observe()
        assert loop.shown == []
        assert "read_screen" in await loop.act("hand", {"lines": ["click 5 5"]})
        assert "not in the list" in await loop.act("hand", {"lines": ["click #77"]})
    asyncio.run(go())


def test_in_a_window_of_the_person_each_click_is_looked_at_by_itself():
    async def go(facts, lines):
        loop = _loop(Screen(), facts)
        loop.theirs, loop.pictured = {9}, 9
        said = await loop.act("hand", {"lines": lines})
        return said, [t for t, _ in loop.gw.calls].count("by_hand")
    named = {"action_effect": "changes_what_is_shown", "content_now": "persons_own", "request_names_it": True, "asks_to_look_in_this_program": False}
    assert asyncio.run(go(named, ["click 5 5", "click 9 9"]))[1] == 0
    assert asyncio.run(go(named, ["drag 5 5 9 9", "drag 5 9 9 5"]))[1] == 1
    said, done = asyncio.run(go({**named, "request_names_it": False}, ["drag 5 5 9 9"]))
    assert done == 0 and said.startswith("NOT DONE")
    assert asyncio.run(go({**named, "request_names_it": False}, ["move 5 5"]))[1] == 1


def test_a_window_that_tells_nothing_is_not_waited_for_again():
    async def go():
        screen = Screen(blind=True)
        loop = _loop(screen)
        await loop.observe()
        await loop.observe()
        assert [a["timeout_ms"] for t, a in screen.calls if t == "get_window_state" and "timeout_ms" in a] == [120000, dl.SHORT]
        await loop.act("click", {"x": 5, "y": 5})
        assert [a["lines"] for t, a in screen.calls if t == "by_hand"] == [["click 5 5"]] and not [t for t, _ in screen.calls if t == "click"]
        assert _loop(screen).blind == {9}            # the next job knows it too
        screen.blind = False
        await loop.observe()
        assert not loop.blind and loop.rows and not dl.BLIND
    asyncio.run(go())


def test_the_check_of_a_click_sees_what_the_picture_says():
    async def go():
        loop, asked = _loop(Screen(blind=True)), []
        loop.theirs = {9}

        async def chat(messages, **_):
            asked.append(messages[-1]["content"])
            return {"content": "{}"}
        loop.chat = chat
        await loop.observe()
        assert (await loop.act("click", {"x": 5, "y": 5})).startswith("NOT DONE") and "Anna" in asked[0]
        dl.BLIND.clear()
    asyncio.run(go())


def test_words_are_set_out_as_they_stand():
    from agentoodle.llm import ocr

    piece = lambda text, left, top: {"words": text.split(), "left": left, "top": top, "right": left + 10 * len(text), "bottom": top + 20}  # noqa: E731
    said = ocr._as_it_stands([piece("Chats", 100, 60), piece("Anna", 500, 64), piece("Type a message", 450, 640), piece("Anna", 190, 270)]).splitlines()
    assert said == [" " * 10 + "Chats" + " " * 35 + "Anna", " " * 19 + "Anna", " " * 45 + "Type a message"]


def test_far_words_of_one_line_are_told_apart():
    from agentoodle.llm import ocr

    row = lambda left, text: "\t".join(["5", "1", "1", "1", "1", "1", str(left), "60", "50", "20", "90", text])  # noqa: E731
    assert ocr._lines("\n".join(["head", row(20, "Chats"), row(75, "list"), row(400, "Anna"), row(455, "here")])) == ["(20,60)-(125,80): Chats list", "(400,60)-(505,80): Anna here"]
