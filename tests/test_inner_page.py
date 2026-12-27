"""WhatsApp, Teams and others are a frame around a browser part of another process: asked for its controls, the frame said nothing after 18 seconds, at every look (2026-12-27)."""
import asyncio
import json

from agentoodle.mcp_servers.inner import PAGE, Win, choose
from agentoodle.tools import inside

HOST = Win(1, "Frame", 10, (0, 0, 900, 700))
TOP = Win(5, "Chrome_WidgetWin_1", 20, (1, 1, 899, 699))
INNER = Win(6, PAGE, 20, (1, 1, 900, 700), 5)
PARENTS = {20: 15, 15: 10, 10: 1}


def test_the_page_of_a_window_is_the_one_its_own_program_shows_in_its_place():
    assert choose(HOST, [HOST, TOP], [INNER], PARENTS) == INNER
    assert choose(HOST, [HOST, TOP], [INNER], {20: 99}) is None                                       # of another program
    assert choose(HOST, [HOST, TOP._replace(box=(2000, 0, 2900, 700))], [INNER], PARENTS) is None      # of another place
    assert choose(HOST, [HOST, TOP._replace(box=(1, 1, 200, 200))], [INNER], PARENTS) is None          # a small part of it only
    assert choose(HOST, [HOST, TOP], [INNER], {20: 21, 21: 20}) is None
    second = Win(2, "Frame", 10, (0, 0, 900, 700))
    assert choose(HOST, [HOST, second, TOP], [INNER], PARENTS) is None                                 # two windows of the program in one place: whose page it is cannot be told
    assert choose(HOST, [HOST, TOP, TOP._replace(id=7)], [INNER, INNER._replace(id=8, parent=7)], PARENTS) is None


class Driver:
    def __init__(self, page=True, rows=True):
        self.page, self.rows, self.sent = page, rows, []

    async def send(self, name, args):
        self.sent.append((name.rsplit("__", 1)[1], args))
        if name == inside.FIND:
            return {"ok": True, "structured_content": None, "images": [], "content": [json.dumps({"ok": True, "page": 6, "pid": 20, "x": 2, "y": 42, "title": "Chats"} if self.page else {"ok": True}, indent=2)]}
        if not name.endswith("get_window_state"):
            return {"ok": True}
        if args.get("include_accessibility_tree") is False:
            return {"ok": True, "images": [{"data": "img"}], "structured_content": {"screenshot_width": 900}}
        tells = self.rows and args["window_id"] == 6
        return {"ok": True, "structured_content": {"snapshot_id": "s1", "window_id": args["window_id"], "pid": args["pid"], "window_bounds": {"x": 138, "y": 170, "width": 800, "height": 600},
                "tree_markdown": '[0] Pane\n[1] Edit "Type a message"' if tells else "",
                "elements": [{"element_index": 0, "frame": {"x": 138, "y": 170, "w": 800, "h": 600}}, {"element_index": 1, "frame": {"x": 238, "y": 670, "w": 100, "h": 20}}] if tells else []}}


def _ask(d, tool, **args):
    return asyncio.run(inside.call(d.send, {inside.FIND: {}}, "mcp__cua__" + tool, {"pid": 10, "window_id": 1, **args}))


def test_it_is_read_and_used_by_its_rows_where_the_page_really_is():
    d = Driver()
    r = _ask(d, "get_window_state", include_screenshot=True)
    s = r["structured_content"]
    assert (s["window_id"], s["pid"], s["window_title"]) == (1, 10, "Chats") and "Type a message" in s["tree_markdown"]
    assert [(e["frame"]["x"], e["frame"]["y"]) for e in s["elements"]] == [(138, 170), (238, 670)] and (s["window_bounds"]["x"], s["window_bounds"]["y"]) == (136, 128) and r["images"] and s["screenshot_width"] == 900
    d.sent.clear()
    _ask(d, "click", element_token="s1:1")
    _ask(d, "click", element_token="other:1")
    _ask(d, "click", x=5, y=6)
    _ask(d, "press_key", key="return")
    assert [(a["pid"], a["window_id"]) for _, a in d.sent] == [(20, 6), (10, 1), (10, 1), (10, 1)]


def test_every_other_window_is_read_as_before():
    d = Driver(page=False)
    _ask(d, "get_window_state")
    assert [(t, a["window_id"]) for t, a in d.sent] == [("inner_page", 1), ("get_window_state", 1)]
    d = Driver(rows=False)
    _ask(d, "get_window_state")
    assert [a["window_id"] for t, a in d.sent if t == "get_window_state"] == [6, 1]                     # the page told nothing either
    d = Driver()
    _ask(d, "get_window_state", include_accessibility_tree=False)
    assert [(t, a["window_id"]) for t, a in d.sent] == [("get_window_state", 1)]                       # the picture is the one of the whole window
    asyncio.run(inside.call(d.send, {}, "mcp__cua__get_window_state", {"pid": 10, "window_id": 1}))
    assert len(d.sent) == 2                                                                            # a computer without this helper
