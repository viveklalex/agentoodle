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


@pytest.mark.parametrize("line", ["drag 10 10", "click 900 10", "jump 3 3", "press win+r", "move a b", "curve 1 1 2 2", "oval 5 5", "oval 10 10 200 10", "write 1 1 x Hi", "write 1 1 20", "wheel", "click 1 2 3 4", "wait"])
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
            told = {} if args.get("include_accessibility_tree") is False else (await self.execute(db, agent, name, {**args, "include_screenshot": False}))["structured_content"]
            return {"ok": True, "images": [{"data": "img"}], "structured_content": {**told, "frame_scale": 0.5, "screenshot_width": 500, "screenshot_height": 400}}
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
        obs = await loop.observe()
        assert loop.shown == [] and "1000 by 800" in obs and "(0,200)-(1000,800)" in obs                    # the large area is told without a picture, and can be worked in
        assert "Done by hand" in await loop.act("hand", {"lines": ["drag 100 300 120 310"]})
        assert [a for t, a in loop.gw.calls if t == "by_hand"][-1]["picture_width"] == 1000
        loop.pictured = loop.measured = 0
        loop.show = False
        assert "It comes now" in await loop.act("hand", {"lines": ["click 5 5"]}) and loop.show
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


def test_something_without_a_word_is_looked_for_and_its_place_can_be_used():
    async def go():
        loop = _loop(Screen())
        assert "look_for" not in loop.offered()
        await loop.observe()

        async def find(image, what):
            assert image == "img" and what == "the red dot"
            return [("red dot", (0.1, 0.5, 0.2, 0.6))]
        loop.find = find
        assert "look_for" in loop.offered()
        said = await loop.act("look_for", {"what": "the red dot"})
        assert "(50,200)-(100,240), its middle 75 220" in said
        await loop.observe()
        assert loop.pictured == 9 and (await loop.act("hand", {"lines": ["click 75 220"]})).startswith("Done by hand")
    asyncio.run(go())


@pytest.mark.parametrize("said, there", [('[{"label": "dot", "bbox": [100, 500, 200, 600]}]', [("dot", (0.1, 0.5, 0.2, 0.6))]), ("[]", []), ('[{"label": "x", "bbox": [5, 5, 1, 9]}]', []), ("I see none", []),
                                         ('[{"label": "white canvas", "bbox": [196, 251, 806, 916], "label": "red"}]', [("white canvas", (0.196, 0.251, 0.806, 0.916))])])
def test_places_told_by_the_model_that_sees(monkeypatch, said, there):
    from agentoodle.llm.ollama import OllamaClient

    client = OllamaClient()

    async def name():
        return "eyes"

    async def chat(**_):
        return {"content": said}
    monkeypatch.setattr(client, "vision_model", name)
    monkeypatch.setattr(client, "chat", chat)
    assert asyncio.run(client.find_in("QUJD", "a dot")) == there


def test_the_model_chosen_for_looking_looks_and_not_the_one_that_thinks(monkeypatch):
    from agentoodle.llm import registry
    from agentoodle.llm.ollama import OllamaClient

    client = OllamaClient()

    async def can(*_):
        return True
    monkeypatch.setattr(client, "supports", can)
    monkeypatch.setattr(registry, "load", lambda *a, **k: {"roles": {"vision": {"provider": "e", "model": "eyes"}}})
    assert not asyncio.run(client.looks_itself("main"))
    monkeypatch.setattr(registry, "load", lambda *a, **k: {"roles": {}})
    assert asyncio.run(client.looks_itself("main"))


def test_a_planned_step_does_not_wait_for_a_description_of_the_picture():
    async def go():
        loop, told = _loop(Screen(blind=True), sees=False), []

        async def read(images):
            told.append(1)
            return "a chat is open"
        loop.read_images, loop.hurried = read, True
        assert "Anna" in await loop.observe() and not told and loop.unseen
        loop.hurried = False
        assert "a chat is open" in await loop.observe() and told and not loop.unseen            # who decides is told all of it
        said = await loop.act("type", {"text": "hello", "at_cursor": True})
        assert [a["lines"] for t, a in loop.gw.calls if t == "by_hand"] == [["type hello"]] and not said.startswith("failed")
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


def test_places_count_from_the_corner_of_the_window_wherever_it_stands():
    class Moved(Screen):
        async def execute(self, db, agent, name, args, task_id=None):
            r = await super().execute(db, agent, name, args, task_id)
            s = r["structured_content"]
            if name.endswith("get_window_state") and s.get("elements"):
                s["window_bounds"] = {"x": 199, "y": 107, "width": 1000, "height": 800}
                for e in s["elements"]:
                    e["frame"] = {**e["frame"], "x": e["frame"]["x"] + 199, "y": e["frame"]["y"] + 107}          # as the driver tells them: from the corner of the screen
            return r

    async def go():
        loop = _loop(Moved())
        assert "(0,200)-(1000,800)" in await loop.observe()
        await loop.act("hand", {"lines": ["click #3"]})
        assert [a["lines"] for t, a in loop.gw.calls if t == "by_hand"] == [["click 120 30"]]
    asyncio.run(go())


def test_what_a_server_on_the_computer_answers_as_text_is_understood():
    assert dl._sc({"ok": True, "structured_content": None, "content": ['{\n "took_ms": 40\n}']}) == {"took_ms": 40}
    assert dl._sc({"content": ["{ not so"]}) == dl._sc({"content": []}) == dl._sc({"content": ["[1]"]}) == dl._sc("x") == {}


def test_a_program_is_found_by_the_name_one_types_to_run_it(tmp_path):
    from agentoodle.mcp_servers import apps

    (tmp_path / "Some.Sketch_abc").mkdir()
    (tmp_path / "Some.Sketch_abc" / "skt.exe").write_bytes(b"")
    known = {"Sketch": {"by": "Some.Sketch_abc!App", "program": ""}, "Editor": {"by": "ed.1", "program": r"C:/tools/edit64.exe"}}
    assert apps._short_name("skt", known, tmp_path) == ["Sketch"] and apps._short_name("edit64.exe", known, tmp_path) == ["Editor"]
    assert apps._short_name("other", known, tmp_path) == apps._short_name("../skt", known, tmp_path) == []


def test_curves_ovals_and_letters_are_strokes_of_the_pen(monkeypatch):
    w = Window()
    assert hand.do(["curve 100 100 150 140 200 100", "oval 300 300 100 60"], w)["ok"] and w.desk.did == ["down", "up", "down", "up"]
    first, second = [p for p in w.way if p[0] <= 200], [p for p in w.way if p[0] > 200]
    assert {(100, 100), (150, 140), (200, 100)} <= set(first) and len(first) > 15
    assert (min(x for x, _ in second), max(x for x, _ in second), min(y for _, y in second), max(y for _, y in second)) == (250, 350, 270, 330)
    monkeypatch.setattr(hand, "letters", lambda text, high: [[(0, 0), (5, high)], [(10, 0), (10, high)]] if text == "V i" else [])
    w = Window()
    assert hand.do(["write 20 30 50 V i"], w)["ok"] and w.desk.did == ["down", "up"] * 2 and w.way[0] == (20, 30) and w.way[-1] == (30, 80)
    assert "cannot be drawn" in hand.do(["write 20 30 50 ?"], Window())["error"]
    assert "not in the window" in hand.do(["write 20 580 50 V i"], Window())["error"]


@pytest.mark.skipif(__import__("os").name != "nt", reason="the letters come from Windows")
def test_the_letters_of_any_language_have_a_shape_and_a_size():
    for text in ("Anita", "അനിത", "नाम"):
        s = hand.letters(text, 100)
        xs, ys = [x for k in s for x, _ in k], [y for k in s for _, y in k]
        assert len(s) >= 3 and min(xs) == min(ys) == 0 and max(ys) <= 130 and max(xs) > 40


def test_the_eyes_are_not_told_what_is_hoped_for():
    import inspect

    from agentoodle.core import loop
    assert "{goal}" not in inspect.getsource(loop.Loop._screen).split("async def read(")[1].split("def ended")[0]


def test_whoever_checks_a_step_knows_the_window_and_what_was_done_in_it():
    from agentoodle.hitl import supervisor

    heard = []

    class Told(Screen):
        async def execute(self, db, agent, name, args, task_id=None):
            heard.append((name.split("__")[-1], supervisor.WINDOW.get()))
            return await super().execute(db, agent, name, args, task_id)

    async def go():
        loop = _loop(Told())
        await loop.observe()
        loop.actions_in[9] = ['hand {"lines": ["drag 1 1 2 2"]}']
        await loop.act("key", {"key": "a", "modifiers": ["ctrl"]})
        said = next(t for n, t in heard if n == "press_key")
        assert '"Sketch" of the program Sketch.exe' in said and "This job opened it" in said and "drag 1 1 2 2" in said and supervisor.WINDOW.get() == ""
        loop.theirs = {9}
        assert "open before this job began" in loop._about(9) and loop._about(0) == loop._about(77) == ""
    asyncio.run(go())


def test_a_further_window_is_waited_for_when_one_is_wanted(monkeypatch):
    from agentoodle.mcp_servers import apps

    clock = [100.0]
    sketch = {"by": "Some.Sketch!App", "program": ""}

    class Desk2:
        user32 = SimpleNamespace(GetForegroundWindow=lambda: 5)
        new_at = 103.0

        def windows(self):
            one = {"handle": 1, "title": "Sketch", "pid": 7, "minimized": False}
            return [one, {**one, "handle": 2}] if clock[0] >= self.new_at else [one]
    desk = Desk2()
    monkeypatch.setattr(apps, "_desk", lambda: desk)
    monkeypatch.setattr(apps, "installed", lambda anew=False: {"Sketch": sketch})
    monkeypatch.setattr(apps, "ready", lambda: None)
    monkeypatch.setattr(apps, "_start", lambda app, address, another=False: None)
    monkeypatch.setattr(apps, "_running", lambda app: True)
    monkeypatch.setattr(apps, "_program_of", lambda pid: "")
    monkeypatch.setattr(apps, "_stay_with", lambda *a: None)
    monkeypatch.setattr(apps, "_one_window", set())
    monkeypatch.setattr(apps, "_busy", lambda desk: True)
    monkeypatch.setattr(apps, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda s: clock.__setitem__(0, clock[0] + max(s, 0.05))))
    assert apps.open_app("Sketch", another=True)["window"]["window_id"] == 2
    clock[0] = 100.0
    said = apps.open_app("Sketch")
    assert said["window"]["window_id"] == 1 and "open already" in said["note"] and clock[0] < 102                    # only opened: the one that is there will do, at once
    clock[0], desk.new_at = 100.0, 1e9
    said = apps.open_app("Sketch", another=True)
    assert said["window"]["window_id"] == 1 and "not a new one" in said["note"] and clock[0] > 107
    clock[0] = 200.0
    apps.open_app("Sketch", another=True)
    assert clock[0] < 202                                                                                            # it has only the one: known now


def test_a_plan_may_end_with_done_and_the_result_is_looked_at_before_it_counts():
    looked, asked = [], []

    async def go():
        loop = _loop(Screen(), sees=False)

        async def chat(messages, json_mode=False, schema=None, think=False):
            asked.append(messages[-1]["content"])
            if schema is dl.READER_SCHEMA:
                assert looked and "a name in the middle" in messages[-1]["content"]
                return {"content": json.dumps({"shown": "a name", "done": True, "missing": "", "getting_on": True})}
            return {"content": json.dumps({"thought": "", "actions": [{"action": "hand", "args": {"lines": ["write 100 300 50 Anna"]}}, {"action": "done", "args": {"summary": "It is written."}}]})}

        async def read(images):
            looked.append(1)
            return "a name in the middle"
        loop.chat, loop.read_images = chat, read
        done = await loop.work("write Anna", "")
        assert done["verified"] and done["output"] == "It is written." and len(asked) == 2 and len(looked) == 1         # one thought for the work, one for the check
        dl.BLIND.clear()
    asyncio.run(go())
