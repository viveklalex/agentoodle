"""A window whose page belongs to another process is read, and used by its rows, where the page really is (mcp_servers/inner.py). Nobody above has to know: the answer looks as if
the window itself had told it. What goes by a place or by the keyboard stays with the window."""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

FIND = "mcp__computer_files__inner_page"
CUA = "mcp__cua__"
_read: dict[str, dict[str, Any]] = {}      # snapshot -> the page it was read from; rows are used where they were read


def _said(result: Any) -> dict[str, Any]:
    from agentoodle.orchestration.desktop_loop import _sc

    return _sc(result)


async def call(send: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]], known: Any, name: str, args: dict[str, Any]) -> dict[str, Any]:
    window, looks = args.get("window_id"), name == CUA + "get_window_state"
    if not name.startswith(CUA) or not window or FIND not in known:
        return await send(name, args)
    if not looks:
        token = str(args.get("element_token") or "")
        page = _read.get(token.split(":")[0]) if token else None
        return await send(name, {**args, "pid": page["pid"], "window_id": page["page"]} if page and page["window"] == int(window) else args)
    if args.get("include_accessibility_tree") is False:
        return await send(name, args)
    page = _said(await send(FIND, {"window_id": int(window)}))
    if not page.get("page"):
        return await send(name, args)
    result = await send(name, {**args, "pid": page["pid"], "window_id": page["page"], "include_screenshot": False})
    state = _said(result)
    if not result.get("ok") or not re.search(r"\[\d+\]", str(state.get("tree_markdown") or "")):
        return await send(name, args)                                     # it tells nothing either: as before
    snapshot, bounds = str(state.get("snapshot_id") or ""), state.get("window_bounds") or {}
    page["window"] = int(window)
    if {"x", "y", "width", "height"} <= set(bounds):
        state["window_bounds"] = {**bounds, "x": bounds["x"] - page["x"], "y": bounds["y"] - page["y"]}
    state.update({"window_id": int(window), "pid": args.get("pid"), "window_title": page["title"] or state.get("window_title")})       # its places count from the corner of the screen: they are right as they are
    if snapshot:
        _read[snapshot] = page
        for old in list(_read)[:-200]:
            _read.pop(old, None)
    if args.get("include_screenshot", True):                             # the picture is the one of the whole window
        shot = await send(name, {**args, "include_accessibility_tree": False})
        result.update({k: v for k, v in shot.items() if k in {"images", "saved_images"}})
        state.update({k: v for k, v in _said(shot).items() if k.startswith("screenshot") or k in {"frame_scale", "coordinate_frame"}})
    return result
