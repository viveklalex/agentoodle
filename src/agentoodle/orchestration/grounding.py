"""Grounded arguments: a numeric id an agent passes to a tool must come from something it actually observed.

Small models fill required ids with placeholders (window_id=12345) when they have not looked the value up yet; the
call then fails with an obscure error and the agent loops. A process id, window id or handle can only be known from an
earlier tool result (or the person's own words), so an id that appears in neither is refused BEFORE the call, with a
message that says how to get the real value. Nothing here knows any particular app or tool.
"""
from __future__ import annotations

import re
from typing import Any

_ID_KEY = re.compile(r"(^pid$|_id$|^id$|^handle$|^hwnd$)", re.I)


def _numeric(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value.strip().isdigit():
        return value.strip()
    return None


def ungrounded_ids(arguments: dict[str, Any] | None, seen: list[str]) -> list[str]:
    """Names of id arguments (pid, *_id, handle) whose value appears in none of the `seen` texts (earlier tool
    results, the request and the instructions). Numbers and opaque text ids (tab_id, target_id) both count; 0 and 1
    are allowed (common defaults such as a first screen or tab)."""
    out = []
    for key, value in (arguments or {}).items():
        if not _ID_KEY.search(str(key)):
            continue
        num = _numeric(value)
        if num is not None:
            if num in {"0", "1"}:
                continue
            pattern = re.compile(rf"(?<!\d){re.escape(num)}(?!\d)")
        elif isinstance(value, str) and 2 < len(value.strip()) <= 200 and " " not in value.strip():
            pattern = re.compile(rf"(?<![\w-]){re.escape(value.strip())}(?![\w-])")
        else:
            continue
        if not any(pattern.search(text or "") for text in seen):
            out.append(f"{key}={value}")
    return out


def refusal(tool_name: str, bad: list[str]) -> dict[str, Any]:
    return {"ok": False, "grounding": bad,
            "error": (f"Not called: {', '.join(bad)} for {tool_name} does not appear in any earlier result. Ids must "
                      "come from what you observed: first call a tool that lists or describes them (for example one "
                      "that lists windows, apps, tabs or elements), then use a real value from its result.")}


def error_text(result: Any) -> str:
    """The failure reason of a tool result: its 'error', else its text content (many tools put the reason there)."""
    if isinstance(result, dict):
        err = result.get("error")
        if err:
            return str(err)
        content = result.get("content")
        if isinstance(content, list):
            return " ".join(str(c) for c in content)[:300]
        if content:
            return str(content)[:300]
    return str(result)[:300]
