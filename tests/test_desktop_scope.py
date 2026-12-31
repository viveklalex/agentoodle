"""Windows the person already had open are theirs: the desktop loop changes them only when the request is about them."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agentoodle.orchestration import desktop_loop as dl


class Desk:
    def __init__(self, windows):
        self.windows, self.calls = windows, []

    async def execute(self, db, agent, name, args, task_id=None):
        tool = name.split("__")[-1]
        self.calls.append((tool, args))
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": list(self.windows)}}
        if tool == "get_window_state":
            return {"ok": True, "structured_content": {"window_bounds": {"x": 0}, "snapshot_id": "s", "window_title": "t",
                                                       "tree_markdown": "\n".join(f'- [{i}] Button "b{i}"' for i in range(9))}}
        return {"ok": True}


def _loop(windows, verdict):
    asked = []

    async def chat(messages, json_mode=False, schema=None, think=False):
        asked.append(messages)
        return {"content": verdict}

    async def read(images):
        return None

    desk = Desk(windows)
    return dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None), desk, asked


MAIL, NOTE = {"pid": 1, "window_id": 11, "title": "Sign in"}, {"pid": 2, "window_id": 22, "title": "Untitled"}


@pytest.mark.parametrize("verdict", [json.dumps({"action_effect": "changes_what_is_shown", "content_now": "persons_own", "request_names_it": False}), "not json", "[]",
                                     json.dumps({"request_names_it": "true"})])
def test_nothing_is_typed_into_the_persons_window_without_a_clear_yes(verdict):
    loop, desk, _ = _loop([MAIL], verdict)
    asyncio.run(loop.observe())
    loop.current = dict(MAIL)
    asyncio.run(loop.observe())
    for action, args in (("type", {"text": "x"}), ("key", {"key": "return"}), ("click", {"element": 3}), ("close_window", {})):
        assert "NOT DONE" in asyncio.run(loop.act(action, args))
    assert not {"type_text", "press_key", "click", "hotkey"} & {c[0] for c in desk.calls}


def test_the_jobs_own_window_needs_no_question():
    loop, desk, asked = _loop([MAIL], "{}")
    asyncio.run(loop.observe())
    desk.windows.append(NOTE)                                 # opened during the job
    asyncio.run(loop.observe())
    loop.current = dict(NOTE)
    asyncio.run(loop.act("key", {"key": "return"}))
    assert "press_key" in {c[0] for c in desk.calls} and not asked


def test_a_window_keeps_its_number_when_the_order_changes():
    loop, desk, _ = _loop([MAIL, NOTE], "{}")
    asyncio.run(loop.observe())
    desk.windows.reverse()                                    # raising a window reorders the list
    seen = asyncio.run(loop.observe())
    assert 'W0: "Sign in"' in seen and 'W1: "Untitled"' in seen
    asyncio.run(loop.act("focus_window", {"window": "W1"}))
    assert loop.current["window_id"] == 22


def test_a_new_tab_opened_for_the_job_is_its_own_until_another_place_shows():
    opens = json.dumps({"shows": "a sign-in page", "action_effect": "opens_new_empty_place", "content_now": "persons_own", "request_names_it": False})
    refuse = json.dumps({"action_effect": "changes_what_is_shown", "content_now": "persons_own", "request_names_it": False})
    window = dict(MAIL)
    loop, desk, asked = _loop([window], "")
    answers = [opens]

    async def chat(messages, json_mode=False, schema=None, think=False):
        asked.append(messages)
        return {"content": answers[0]}

    loop.chat = chat

    async def scenario():
        await loop.observe()
        loop.current = dict(MAIL)
        await loop.act("key", {"key": "t", "modifiers": ["ctrl"]})
        window["title"] = "New tab"
        await loop.follow_place("key")
        answers[0] = refuse
        n = len(asked)
        await loop.observe()
        first = await loop.act("type", {"text": "https://example.com"})
        assert "NOT DONE" not in first and len(asked) == n      # its own new tab: nothing to ask
        assert "NOT DONE" in await loop.act("close_window", {})   # closing would take the person's tabs along
        window["title"] = "Sign in"                              # the person's page shows again
        await loop.observe()
        assert "NOT DONE" in await loop.act("type", {"text": "x"})

    asyncio.run(scenario())


def test_repeating_a_step_that_changes_nothing_ends_early_and_forgets_nothing():
    loop, desk, asked = _loop([MAIL], json.dumps({"action": "read_screen", "args": {}}))
    out = asyncio.run(loop.run("tell me the heading", ""))
    assert out["verified"] is False and "no progress" in out["output"] and len(asked) < 10
    assert "DIFFERENT action" in asked[-1][-2]["content"]
    assert len(asked[-1]) > 5 and "Task: tell me the heading\nStep 1/" in asked[-1][1]["content"]      # wiped, it forgot the shop it had read (2026-12-25)


def test_what_was_open_before_is_told_to_the_check():
    loop, _, asked = _loop([{**NOTE, "title": "*test line - Notes"}], json.dumps({"done": False, "missing": "not typed"}))
    asyncio.run(loop.observe())
    asyncio.run(loop.judge("type the test line in Notes"))
    assert 'window "*test line - Notes" was already open' in asked[-1][-1]["content"]


def test_looking_at_windows_does_not_use_up_the_chances_to_finish():
    desk = Desk([MAIL, NOTE])
    judged = []
    script = iter([{"action": "focus_window", "args": {"window": f"W{i % 2}"}} for i in range(5)]
                  + [{"action": "done", "args": {"summary": "x"}}, {"action": "launch_app", "args": {"name": "Notes"}},
                     {"action": "done", "args": {"summary": "now done"}}])

    async def chat(messages, json_mode=False, schema=None, think=False):
        if schema is dl.READER_SCHEMA:
            judged.append(1)                                          # not done is thought through before the agent is sent back
            return {"content": json.dumps({"done": len(judged) > 2, "missing": "" if len(judged) > 2 else "not written"})}
        return {"content": json.dumps(next(script))}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(loop.run("write a note", ""))
    assert out["verified"] is True and out["output"] == "now done" and len(judged) == 3


@pytest.mark.parametrize("step", [{"action": "launch_app", "args": {"name": "Notes"}}, {"name": "launch_app", "args": {"name": "Notes"}},
                                  {"action": "launch_app", "name": "Notes"}, {"action": "launch_app", "args": {"app_name": "Notes"}},
                                  {"action": "launch_app", "args": {"app": "Notes"}}])
def test_a_plan_is_understood_however_the_model_lays_it_out(step):
    got = dl._parse_many(json.dumps({"thought": "x", "actions": [step, {"action": "wait", "seconds": 1}]}), dl.ACTIONS)
    assert [(g["action"], g["args"]) for g in got] == [("launch_app", {"name": "Notes"}), ("wait", {"seconds": 1})]
    assert dl._parse_many(json.dumps({"actions": [{"action": "format_disk"}]}), dl.ACTIONS) == []


def test_a_field_with_text_is_never_taken_as_empty_and_others_work_is_not_ours():
    claim = json.dumps({"action_effect": "changes_what_is_shown", "content_now": "new_and_empty", "request_names_it": False})
    for verdict in (claim, claim.replace("new_and_empty", "made_by_this_task")):
        loop, _, _ = _loop([NOTE], verdict)
        asyncio.run(loop.observe())
        loop.current, loop.values = dict(NOTE), {"0": "my diary"}
        assert asyncio.run(loop.may_change("type", {"text": "x", "element": "0"}))[0] is False


def test_a_plan_runs_without_asking_the_model_between_steps():
    desk = Desk([NOTE])
    calls = []

    async def chat(messages, json_mode=False, schema=None, think=False):
        if schema is dl.READER_SCHEMA:
            return {"content": json.dumps({"done": True})}
        calls.append(1)
        return {"content": json.dumps({"actions": [{"action": "focus_window", "window": "W0"}, {"action": "wait", "seconds": 1},
                                                   {"action": "done", "summary": "ok"}]})}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    assert asyncio.run(loop.run("look at the note", ""))["verified"] is True and len(calls) == 1


def test_a_launch_finds_the_window_another_process_opened(monkeypatch):
    """Browsers and store apps hand the window to a running process: waiting for the returned pid took a full minute."""
    import time

    from agentoodle.tools.gateway import tool_gateway

    windows = [{"window_id": 1, "pid": 5, "title": "Start - Web"}]

    async def mcp(agent, name, args, db):
        now = [w for w in windows if not args.get("pid") or w["pid"] == args["pid"]]
        return {"ok": True, "structured_content": {"windows": [dict(w) for w in now if "app" not in args]}}

    monkeypatch.setattr(tool_gateway, "_call_mcp", mcp)
    before = asyncio.run(tool_gateway._window_titles(None, None))
    launched = {"ok": True, "structured_content": {"pid": 99}}
    windows[0]["title"] = "Some page - Web"                                     # the address opened as a tab of the running browser
    t = time.time()
    out = asyncio.run(tool_gateway._launch_and_wait(None, {"name": "Web", "urls": ["https://x.test"]}, dict(launched), None, before))
    assert out["ready_window"]["window_id"] == 1
    windows.append({"window_id": 2, "pid": 6, "title": "Notes"})
    out = asyncio.run(tool_gateway._launch_and_wait(None, {"name": "Notes"}, dict(launched), None, before))
    assert out["ready_window"]["window_id"] == 2 and time.time() - t < 3


def test_the_plan_format_is_made_from_the_action_list():
    for actions in (dl.ACTIONS,):
        steps = {s["properties"]["action"]["enum"][0]: s["properties"]["args"]["properties"]
                 for s in dl.plan_schema(actions)["properties"]["actions"]["items"]["anyOf"]}
        assert set(steps) == set(actions) and {"element", "text"} <= set(steps["type"]) and not steps["read_screen"]
    kinds = {s["properties"]["action"]["enum"][0]: s["properties"]["args"]["properties"]
             for s in dl.plan_schema(dl.ACTIONS)["properties"]["actions"]["items"]["anyOf"]}
    assert kinds["type"] == {"text": {"type": "string"}, "element": {"type": "integer"}, "on": {"type": "string"}, "at_cursor": {"type": "boolean"}}
    assert kinds["launch_app"]["urls"]["type"] == "array" and kinds["wait"]["seconds"]["type"] == "integer"


def test_foreground_is_used_when_the_driver_advises_it_in_words_only():
    s, calls = dl.DesktopLoop.__new__(dl.DesktopLoop), []
    s.current, s.blind = None, set()

    async def call(tool, args):
        calls.append(args)
        return {"ok": True} if args.get("delivery_mode") == "foreground" else {
            "ok": False, "content": ['Not available in the background. Retry this action with delivery_mode:"foreground"; it is restored afterward.']}
    s.call = call
    assert asyncio.run(s.input("type_text", {"text": "x"})) == {"ok": True} and len(calls) == 2


def test_a_step_that_keeps_failing_is_not_tried_forever():
    loop, _, _ = _loop([MAIL], "")
    turn, tried = [0], []

    async def chat(messages, json_mode=False, schema=None, think=False):
        turn[0] += 1                       # the same failing step, with a harmless one in between each time
        step = {"action": "click", "args": {"element": 1}} if turn[0] % 2 else {"action": "wait", "args": {"seconds": 1}}
        return {"content": json.dumps({"thought": "", "actions": [step]})}

    async def act(action, args):
        tried.append(action)
        loop.last_sig = str(len(tried))     # the screen looks different every time
        return "waited" if action == "wait" else "NOT possible: the control is locked"
    loop.chat, loop.act = chat, act
    out = asyncio.run(loop.run("press it", ""))
    assert tried.count("click") == 2 and out["verified"] is False and "the control is locked" in out["output"]


class MinimizedBrowser:
    """The person's browser, minimized: as in life it opens the address there and draws the page only once it is on screen."""

    def __init__(self):
        self.window, self.calls = {"pid": 7, "window_id": 77, "title": "Speed Dial", "app_name": "Browser", "is_on_screen": False}, []

    async def __call__(self, tool, args):
        self.calls.append(tool)
        if tool == "bring_to_front":
            self.window = {**self.window, "is_on_screen": True}
        if tool == "launch_app":
            return {"ok": True, "structured_content": {}, "ready_window": {"pid": 7, "window_id": 77}}
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": [dict(self.window)]}}
        page = "- [1] Edit \"https://shop.example/pi\"" if self.window["is_on_screen"] else ""
        return {"ok": True, "structured_content": {"tree_markdown": page, "snapshot_id": "s"}}


@pytest.mark.parametrize("action, args", [("launch_app", {"name": "Browser", "urls": ["https://shop.example/pi"]}), ("focus_window", {"window": "W0"})])
def test_a_minimized_window_is_put_on_the_screen_before_it_is_read(action, args):
    loop, _, _ = _loop([], "{}")
    desk = loop.call = MinimizedBrowser()
    asyncio.run(loop.observe())
    said = asyncio.run(loop.act(action, args))
    assert desk.calls.count("bring_to_front") == 1 and "CONFIRMED" in said and "and on screen" in said
    assert loop.current["window_id"] == 77 and "shop.example" in asyncio.run(loop.observe())


class Browser:
    """The person's browser: asked for a new window it opens one, otherwise a tab in the window that is there."""

    def __init__(self):
        self.windows, self.calls = [{"pid": 7, "window_id": 1, "title": "My mail", "app_name": "Browser"}], []

    async def __call__(self, tool, args):
        self.calls.append((tool, args))
        if tool == "launch_app" and args.get("additional_arguments"):
            self.windows.append({"pid": 7, "window_id": 2, "title": "Pi 5", "app_name": "Browser"})
        elif tool == "launch_app":
            self.windows[0]["title"] = "Pi 5"
        if tool == "hotkey" and args["keys"] == ["alt", "f4"]:
            self.windows = [w for w in self.windows if w["window_id"] != args["window_id"]]
        if tool == "hotkey" and args["keys"] == ["ctrl", "w"]:
            self.windows[0]["title"] = "My mail"
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": [dict(w) for w in self.windows]}}
        return {"ok": True, "structured_content": {"tree_markdown": '- [1] Edit "shop.example"', "snapshot_id": "s"}}


@pytest.mark.parametrize("args, keys", [({"name": "Browser", "arguments": ["--new", "https://shop.example/pi"]}, ["alt", "f4"]),
                                        ({"name": "Browser", "urls": ["https://shop.example/pi"]}, ["ctrl", "w"])])
@pytest.mark.parametrize("close", [True, False])
def test_what_the_job_opened_is_closed_when_nobody_needs_it_and_the_persons_window_never(args, keys, close, monkeypatch):
    loop, _, asked = _loop([], json.dumps({"places": [{"n": 1, "why": "only read", "close": close}, {"n": 9, "why": "", "close": True}]}))
    desk = loop.call = Browser()

    async def now(_):
        return None
    monkeypatch.setattr(dl.asyncio, "sleep", now)
    asyncio.run(loop.observe())
    assert "CONFIRMED" in asyncio.run(loop.act("launch_app", args))
    asyncio.run(loop.tidy("price of the Pi", {"output": "5,000"}))
    assert [a["keys"] for t, a in desk.calls if t == "hotkey"] == ([keys] if close else [])
    assert desk.windows[0]["window_id"] == 1 and "price of the Pi" in str(asked[-1])
    asyncio.run(loop.observe())
    assert 1 in loop.theirs


def test_a_tab_is_left_alone_when_the_person_went_on_in_that_window():
    loop, _, _ = _loop([], json.dumps({"places": [{"n": 1, "why": "", "close": True}]}))
    desk = loop.call = Browser()
    asyncio.run(loop.observe())
    asyncio.run(loop.act("launch_app", {"name": "Browser", "urls": ["https://shop.example/pi"]}))
    desk.windows[0]["title"] = "My bank"
    asyncio.run(loop.tidy("x", {}))
    assert not [t for t, _ in desk.calls if t == "hotkey"]


def test_looking_again_puts_the_window_in_front_and_reads_it_as_a_picture_when_nothing_new_shows():
    """Behind other windows a browser gave its frame and not the page; "read_screen" read the same frame again, 17 times (2026-12-25)."""
    steps = iter([{"action": "launch_app", "args": {"name": "Browser"}}, {"action": "read_screen", "args": {}}, {"action": "give_up", "args": {"reason": "seen"}}])
    asked, pictures, front = [], [], []

    async def chat(messages, json_mode=False, schema=None, think=False):
        asked.append(str(messages[-1]["content"]))
        return {"content": json.dumps(next(steps, {}))}

    async def read(images):
        pictures.append(images)
        return "Price 20,049"
    windows: list = [{"pid": 2, "window_id": 12, "title": "Letter", "is_on_screen": True, "z_index": 9}]          # what the person has in front of it

    async def call(tool, args):
        if tool == "launch_app":
            windows.append({"pid": 1, "window_id": 11, "title": "Shop", "is_on_screen": True, "z_index": 1})
            return {"ok": True, "structured_content": {}, "ready_window": {"pid": 1, "window_id": 11}}
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": list(windows)}}
        front.append(tool == "bring_to_front")
        frame = "\n".join(f'- [{i}] Button "b{i}"' for i in range(24))
        return {"ok": True, "images": [{"data": "QUJD"}] if args.get("include_screenshot") else [], "structured_content": {"snapshot_id": "s", "window_title": "Shop", "tree_markdown": frame}}
    loop, _, _ = _loop([], "{}")
    loop.chat, loop.read_images, loop.call = chat, read, call
    asyncio.run(loop.run("the price", ""))
    assert front.count(True) == 1 and len(pictures) == 1
    assert "20,049" not in asked[1] and "20,049" in asked[2]


@pytest.mark.parametrize("stopped", [True, False])
def test_a_job_the_person_stops_closes_its_windows_and_an_interrupted_one_keeps_them(stopped):
    loop, _, _ = _loop([MAIL], json.dumps({"places": [{"n": 1, "why": "not needed", "close": True}]}))
    loop.stopped, ended = lambda: stopped, []

    async def work(*_):
        raise asyncio.CancelledError

    async def tidy(goal, result):
        ended.append((loop.ending, result["output"]))
    loop.work, loop.tidy = work, tidy

    async def go():
        with pytest.raises(asyncio.CancelledError):
            await loop.run("x", "")
    asyncio.run(go())
    assert ended == ([(True, "The person stopped the job before it was done.")] if stopped else [])


def test_looking_around_in_the_program_the_person_asked_about_is_allowed_and_nothing_else():
    """Asked for somebody's last message, the agent could not choose the chat, because another one was open (2026-12-26)."""
    look = {"action_effect": "only_looks", "content_now": "persons_own", "request_names_it": False, "asks_to_look_in_this_program": True}
    for facts, allowed in ((look, True), ({**look, "asks_to_look_in_this_program": False}, False), ({**look, "action_effect": "changes_what_is_shown"}, False)):
        loop, desk, asked = _loop([MAIL], json.dumps(facts))
        loop.asked = "what did they write last?"
        asyncio.run(loop.observe())
        loop.current = dict(MAIL)
        asyncio.run(loop.observe())
        said = asyncio.run(loop.act("click", {"element": 3}))
        assert ("click" in {c[0] for c in desk.calls}) is allowed and ("NOT DONE" in said) is not allowed
        assert not loop.own_place and "what did they write last?" in asked[0][1]["content"]       # the place stays theirs: the next step is asked about again
        assert "NOT DONE" in asyncio.run(loop.act("close_window", {}))


def test_each_line_of_the_screen_stands_in_the_talk_once_and_what_is_gone_from_it_stays():
    talk = [{"role": "system", "content": "x"}]
    for look in ('- [1] Text "one long line of the page"\n- [2] Text "two long line of the page"', '- [7] Text "two long line of the page"\n- [8] Text "three long line of the page"'):
        dl.once(talk, look)
        talk.append({"role": "user", "content": f"Task: t\nStep 1.\n\n{look}"})
    whole = "\n".join(m["content"] for m in talk)
    assert [whole.count(w) for w in ("one long", "two long", "three long")] == [1, 1, 1] and "[7]" in whole and "Task: t" in talk[1]["content"]


def test_what_a_window_tells_is_kept_whole_without_its_empty_room():
    tree = '- [1] Window "w" id=a1\n    - (area 2) Pane\n            - [3] Text "first\n   second line"\n            - [4] Button "ok" actions=[invoke]\n    - [5] Text "end"'
    assert dl.readable(tree) == '- [1] Window "w"\n - [3] Text "first\nsecond line"\n - [4] Button "ok"\n - [5] Text "end"'


class Chats:
    """A chat program of the person: a menu, a list of names, and a field that comes only when a chat is open. The names stand in the list all the time."""
    def __init__(self, opens=None):
        self.title, self.opens, self.sent, self.calls, self.wrote = "Chatter", opens or {}, [], [], ""

    def rows(self):
        rows = ['Edit "Address and search bar"', 'Document "Chatter"', 'Hyperlink "Messages"']
        if self.title != "Chatter":
            rows += ['Hyperlink "Anita Berger"', 'Hyperlink "Anita Bergmann"', 'Hyperlink "Theo Lind"']
        if self.title.startswith("Chat with"):
            rows += [f'Edit "Message {self.title[10:]}"', 'Button "Send"']
        return rows + ['Button "Like"'] * (0 if self.title != "Chatter" else 4)

    async def execute(self, db, agent, name, args, task_id=None):
        tool = name.split("__")[-1]
        self.calls.append(tool)
        if tool == "list_windows":
            return {"ok": True, "structured_content": {"windows": [{"pid": 1, "window_id": 11, "title": self.title}]}}
        if tool == "get_window_state":
            tree = "\n".join(f"- [{i}] {r}" for i, r in enumerate(self.rows()))
            return {"ok": True, "structured_content": {"window_bounds": {"x": 0}, "snapshot_id": "s", "window_title": self.title, "tree_markdown": tree}}
        if tool == "click":
            what = self.rows()[int(args["element_token"].split(":")[1])].split('"')[1]
            self.title = "Messages" if what == "Messages" else f"Chat with {self.opens.get(what, what)}" if what in {"Anita Berger", "Anita Bergmann", "Theo Lind"} else self.title
        if tool == "type_text":
            self.wrote = args["text"]
            return {"ok": True, "structured_content": {"effect": "confirmed"}}
        if tool == "press_key":
            self.sent.append((self.title, self.wrote))
        return {"ok": True}


def _message(desk, whole=None, right=lambda window: window == "Chat with Anita Berger", name="Anita Berger", plan=None):
    kinds = []
    plan = plan or [{"action": "click", "args": {"element": 2}}, {"action": "click", "args": {"on": name}}, {"action": "type", "args": {"on": "message field", "text": "See you at nine."}},
            {"action": "key", "args": {"key": "return"}}, {"action": "done", "args": {"summary": "Sent."}}]

    async def chat(messages, json_mode=False, schema=None, think=False):
        kind = {dl.PLAN_FACTS: "plan", dl.RIGHT_PLACE: "place", dl.PLACE_FACTS: "step", dl.READER: "reader", dl.TIDY: "tidy"}.get(messages[0]["content"], "agent")
        kinds.append(kind)
        if kind == "agent":
            said = {"thought": "", "actions": plan} if kinds.count("agent") == 1 else {"thought": "", "actions": [{"action": "give_up", "args": {"reason": messages[-1]["content"][:900]}}]}
        else:
            said = {"plan": {"does": "writes to Anita", "wanted_here": True, "goes_to": name, "same_one": True, "same_words": True, "beyond": "", **(whole or {})},
                    "step": {"action_effect": "changes_what_is_shown", "content_now": "persons_own", "request_names_it": False}, "reader": {"done": True, "missing": ""}, "tidy": {"places": []},
                    "place": {"open_here": desk.title, "right": right(desk.title)}}[kind]
        return {"content": json.dumps(said)}

    async def read(images):
        return None
    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    loop.offered, loop.begin_at, loop.asked = lambda: dl.ACTIONS, 11, "Tell Anita Berger: See you at nine."
    return asyncio.run(loop.run("Tell Anita Berger: See you at nine.", "", None)), kinds


def test_a_plan_that_was_looked_at_as_a_whole_goes_through_pages_not_seen_yet():
    desk = Chats()
    done, kinds = _message(desk)
    assert done["verified"] and desk.sent == [("Chat with Anita Berger", "See you at nine.")]
    assert kinds[:4] == ["agent", "plan", "place", "reader"] and "step" not in kinds


@pytest.mark.parametrize("fact", [{"wanted_here": False}, {"same_one": False}, {"same_words": False}, {"beyond": "it deletes the chat"}])
def test_a_plan_that_does_not_pass_is_looked_at_step_by_step(fact):
    desk = Chats()
    done, kinds = _message(desk, fact)
    assert not desk.sent and "step" in kinds and "click" not in desk.calls and "NOT DONE" in done["output"]


def test_nothing_is_written_when_another_chat_is_open_than_the_one_that_was_clicked():
    desk = Chats(opens={"Anita Berger": "Theo Lind"})
    done, kinds = _message(desk)
    assert not desk.sent and not desk.wrote and "Open here: Chat with Theo Lind" in done["output"] and "press_key" not in desk.calls


def test_words_that_several_controls_carry_are_given_back_to_the_agent():
    desk = Chats()
    done, _ = _message(desk, name="Anita")
    assert not desk.wrote and "several controls carry" in done["output"] and "Anita Bergmann" in done["output"]


def test_a_control_that_does_not_come_is_not_waited_for_without_end(monkeypatch):
    async def at_once(_):
        return None
    monkeypatch.setattr(dl.asyncio, "sleep", at_once)
    desk = Chats()
    done, _ = _message(desk, name="Clara Voss")
    assert not desk.wrote and "no control in this window carries" in done["output"]


@pytest.mark.parametrize("covered", [True, False])
def test_a_covered_window_comes_out_only_while_it_is_read(covered, monkeypatch):
    monkeypatch.setattr(dl, "DRAWS", 0)
    loop, desk, _ = _loop([MAIL, NOTE], "{}")
    plain = desk.execute

    async def execute(db, agent, name, args, task_id=None):
        r = await plain(db, agent, name, args, task_id)
        return {"ok": True, "structured_content": {"ok": True, "out": covered}} if name == dl.PEEK else r
    desk.execute = execute
    loop.begin_at = 22                                        # the one behind
    asyncio.run(loop.observe())
    did = [(t, a.get("out")) for t, a in desk.calls if t in {"peek", "get_window_state"}]
    assert did[:2] == [("peek", True), ("get_window_state", None)] and (("peek", False) in did) is covered
    desk.calls.clear()
    loop.current = dict(MAIL)                                 # the one in front is drawn anyway
    asyncio.run(loop.observe())
    assert "peek" not in {t for t, _ in desk.calls}


def test_by_row_the_same_button_needs_no_second_look_but_the_field_of_another_chat_does():
    desk = Chats()
    desk.title = "Chat with Theo Lind"
    steps = lambda *rows: [{"action": a, "args": args} for a, args in rows] + [{"action": "done", "args": {"summary": "Sent."}}]
    done, kinds = _message(desk, plan=steps(("type", {"element": 6, "text": "Hello."}), ("click", {"element": 7})))
    assert done["verified"] and desk.wrote == "Hello." and "step" not in kinds
    desk = Chats()
    desk.title = "Chat with Theo Lind"
    done, kinds = _message(desk, plan=steps(("click", {"element": 4}), ("type", {"element": 6, "text": "Hello."})))
    assert desk.title == "Chat with Anita Bergmann" and not desk.wrote and "step" in kinds
