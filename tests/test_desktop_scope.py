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


def test_repeating_a_step_that_changes_nothing_ends_early_and_clears_the_history():
    loop, desk, asked = _loop([MAIL], json.dumps({"action": "read_screen", "args": {}}))
    out = asyncio.run(loop.run("tell me the heading", ""))
    assert out["verified"] is False and "no progress" in out["output"] and len(asked) < 10
    assert "DIFFERENT action" in asked[-1][1]["content"] and len(asked[-1]) == 3   # system, this turn, its reply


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
        if "check whether a computer task" in messages[0]["content"]:
            judged.append(1)
            return {"content": json.dumps({"done": len(judged) > 1, "missing": "" if len(judged) > 1 else "not written"})}
        if "Write the final report" in messages[0]["content"]:
            return {"content": "Everything was done."}
        if "List the parts of a request" in messages[0]["content"]:
            return {"content": "{}"}
        return {"content": json.dumps(next(script))}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(loop.run("write a note", ""))
    assert out["verified"] is True and out["output"].startswith("Everything was done") and len(judged) == 2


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
        if "check whether a computer task" in messages[0]["content"]:
            return {"content": json.dumps({"done": True})}
        if "List the parts of a request" in messages[0]["content"] or "Write the final report" in messages[0]["content"]:
            return {"content": "Done."}
        calls.append(1)
        return {"content": json.dumps({"actions": [{"action": "focus_window", "window": "W0"}, {"action": "wait", "seconds": 1},
                                                   {"action": "done", "summary": "ok"}]})}

    async def read(images):
        return None

    loop = dl.DesktopLoop(desk, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    assert asyncio.run(loop.run("look at the note", ""))["verified"] is True and len(calls) == 1


def test_a_part_counts_only_with_proof_that_is_really_there():
    log = ["launch_app Notes → CONFIRMED (Notes is open)", "type hi → NOT DONE: the person's own window"]
    done = lambda kind, **p: dl.DesktopLoop._part_done(kind, p, log, 'Document "Example Domain"')
    assert done("do", log_line="L1", shows_it=True) and done("do", log_line=1, shows_it=True)
    assert not done("do", log_line=0, shows_it=True)             # claimed, but nothing in the log did it
    assert not done("do", log_line=2, shows_it=True)             # that step failed
    assert not done("do", log_line=9, shows_it=True)             # no such line
    assert not done("do", log_line=1, shows_it=False)
    assert done("limit", log_line=1, shows_it=True, broken=False) and not done("limit", log_line=1, broken=True)
    assert done("tell", log_line=0, quote="example domain", shows_it=True)      # the information is there
    assert not dl.DesktopLoop._part_done("tell", {"quote": "Example Domain", "shows_it": True}, log, 'Document "Example Domain"', "find the example domain")
    assert not done("tell", log_line=0, quote="Welcome", shows_it=True)     # made-up words are not


def test_parts_are_the_requests_own_text_and_nothing_is_lost():
    def split(parts, goal):
        async def chat(messages, json_mode=False, schema=None, think=False):
            return {"content": json.dumps({"parts": [dict(zip(("first_words", "kind", "to_know"), p)) for p in parts]})}

        loop = dl.DesktopLoop(None, None, SimpleNamespace(), SimpleNamespace(id=None), chat, None, lambda *a: None, lambda *a: None)
        return [(p["kind"], p["part"]) for p in asyncio.run(loop.split(goal))]

    # reworded ends, invented parts and a forgotten beginning do no harm
    assert split([("open Notes app", "do", ""), ("close Notes", "do", ""), ("write hi", "do", "")], "Please open Notes and write hi") == [
        ("do", "Please open Notes and"), ("do", "write hi")]
    # carrying out and learning something needs both proofs; words that ask for nothing stay with their part
    assert split([("On my PC", "context", ""), ("compute 2 x 3", "do", "the result")], "On my PC, compute 2 x 3") == [("do+tell", "On my PC compute 2 x 3")]
    assert split([], "Open Notes") == [("do", "Open Notes")]


def test_doing_and_telling_needs_both_proofs():
    log = ["click {} → clicked"]
    done = lambda **p: dl.DesktopLoop._part_done("do+tell", {"shows_it": True, **p}, log, "Display is 6", "compute 2 x 3")  # noqa: E731
    assert done(log_line="L1", quote="display is 6") and not done(log_line="L1", quote="") and not done(log_line="", quote="display is 6")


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
    from agentoodle.orchestration import browser_loop as bl

    for actions in (dl.ACTIONS, bl.ACTIONS):
        steps = {s["properties"]["action"]["enum"][0]: s["properties"]["args"]["properties"]
                 for s in dl.plan_schema(actions)["properties"]["actions"]["items"]["anyOf"]}
        assert set(steps) == set(actions) and {"element", "text"} <= set(steps["type"]) and not steps["read_screen"]
    kinds = {s["properties"]["action"]["enum"][0]: s["properties"]["args"]["properties"]
             for s in dl.plan_schema(dl.ACTIONS)["properties"]["actions"]["items"]["anyOf"]}
    assert kinds["type"] == {"text": {"type": "string"}, "element": {"type": "integer"}}
    assert kinds["launch_app"]["urls"]["type"] == "array" and kinds["wait"]["seconds"]["type"] == "integer"


def test_finished_work_is_not_closed_or_saved_unless_asked():
    def loop(goal_effects):
        s = dl.DesktopLoop.__new__(dl.DesktopLoop)
        s.goal, s.asked, s.current, s.labels, seen = "g", None, {"title": "T"}, {"3": "Button Close"}, []
        s.parts = [{"kind": "do", "part": str(e)} for e in goal_effects]
        s.event = lambda *a: seen.append(a)

        async def chat(messages, json_mode=False, schema=None, think=False):
            assert schema is dl.EFFECT_SCHEMA
            lines = messages[1]["content"].splitlines()
            effect = lambda t: "closes_or_discards" if "lose" in t or "F4" in t else "goes_on"  # noqa: E731
            return {"content": json.dumps({"items": [{"n": i, "effect": effect(t)} for i, t in enumerate(lines, 1)]})}
        s.chat = chat
        return s
    for act, args in (("key", {"key": "f4", "modifiers": ["alt"]}), ("click", {"element": 3}), ("close_window", {})):
        assert asyncio.run(loop(["open it", "write it"]).would_undo(act, args)) == "closes_or_discards"
        assert asyncio.run(loop(["open it", "close it"]).would_undo(act, args)) == ""
    assert asyncio.run(loop(["open it"]).would_undo("key", {"key": "n", "modifiers": ["ctrl"]})) == ""


def test_foreground_is_used_when_the_driver_advises_it_in_words_only():
    s, calls = dl.DesktopLoop.__new__(dl.DesktopLoop), []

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
