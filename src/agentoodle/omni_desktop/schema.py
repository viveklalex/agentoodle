"""Canonical cross-platform batch action contract and pre-flight validator for omni_desktop.

Every OS backend (Windows, macOS, Linux X11/Wayland) executes actions normalized by this
module, ensuring atomic pre-flight validation before step 1 touches the user's desktop and
returning actionable contract errors instead of raw KeyError/ValueError exceptions.
"""
from __future__ import annotations

import re
from typing import Any

OP_SPECS: dict[str, str] = {
    "launch_app": "{name, urls?, arguments?}",
    "wait_for_window": "{title, timeout_s?}",
    "focus": "{window_id?, title?, pid?}",
    "bring_to_front": "{window_id?, title?, pid?}",
    "maximize": "{window_id?, title?, pid?}",
    "minimize": "{window_id?, title?, pid?}",
    "restore": "{window_id?, title?, pid?}",
    "normal": "{window_id?, title?, pid?}",
    "move_window": "{window_id?, title?, x?, y?, width?, height?}",
    "resize_window": "{window_id?, title?, width?, height?, state?}",
    "set_window_frame": "{window_id?, title?, x?, y?, width?, height?, state?}",
    "click": "{x, y, button?, clicks?}",
    "double_click": "{x, y}",
    "right_click": "{x, y}",
    "click_element": "{name, window_title?, window_id?, control_type?}",
    "move": "{x, y}",
    "drag": "{from_x, from_y, to_x, to_y, steps?, dwell_ms?, button?}",
    "drag_path": "{points: [[x,y], ...], duration_ms?, dwell_ms?, button?, step_px?}",
    "scroll": "{direction?, amount?, x?, y?}",
    "type_text": "{text}",
    "press_key": "{key, modifiers?}",
    "hotkey": "{keys: ['mod', 'c']}",
    "clipboard_write": "{text}",
    "set_clipboard_image_base64": "{png_base64}",
    "sleep": "{seconds}",
}

_MOD_ALIASES = {"control": "ctrl", "command": "cmd", "meta": "cmd", "super": "win", "option": "alt"}


def _num(val: Any, field: str, op: str) -> float:
    try:
        return float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{op}: '{field}' must be a number (got {val!r}). Expected: {OP_SPECS.get(op, op)}") from exc


def _split_combo(text: str) -> list[str]:
    """"ctrl+shift+s" and "ctrl-s", and the keys + and - themselves: "ctrl+-" makes the page smaller, "ctrl++" bigger."""
    text = text.strip().lower()
    last = text[-1:] if text[-1:] in {"+", "-"} else ""
    parts = [p.strip() for p in re.split(r"[+-]", text[:-1] if last else text) if p.strip()] + ([last] if last else [])
    return [_MOD_ALIASES.get(p, p) for p in parts]


def normalize_op(raw: Any, index: int = 0) -> dict[str, Any]:
    """Validate and normalize a single batch action dict into canonical form.

    Raises ValueError with an actionable contract message when invalid.
    """
    if not isinstance(raw, dict):
        raise ValueError(f"Step {index + 1}: action must be an object, got {type(raw).__name__}.")
    entry = dict(raw)
    op = str(entry.get("action") or entry.get("op") or "").strip().lower()
    if not op:
        raise ValueError(f"Step {index + 1}: missing 'action' field. Valid ops: {', '.join(sorted(OP_SPECS))}.")
    if op not in OP_SPECS:
        raise ValueError(f"Step {index + 1}: unknown action '{op}'. Valid ops: {', '.join(sorted(OP_SPECS))}.")
    entry["action"] = op

    if op in {"click", "double_click", "right_click", "move"}:
        cx = entry["x"] if "x" in entry else entry.get("from_x")
        cy = entry["y"] if "y" in entry else entry.get("from_y")
        if cx is None or cy is None:
            raise ValueError(f"Step {index + 1} ({op}): requires 'x' and 'y'. Expected: {OP_SPECS[op]}")
        entry["x"] = _num(cx, "x", op)
        entry["y"] = _num(cy, "y", op)
        entry.pop("from_x", None)
        entry.pop("from_y", None)
        return entry

    if op == "click_element":
        name = str(entry.get("name") or "").strip()
        if not name:
            raise ValueError(f"Step {index + 1} (click_element): requires non-empty 'name'. Expected: {OP_SPECS[op]}")
        entry["name"] = name
        return entry

    if op == "drag":
        pts = entry.get("points")
        if ("from_x" not in entry or "to_x" not in entry) and isinstance(pts, list) and len(pts) >= 2:
            p0, p1 = pts[0], pts[-1]
            entry["from_x"], entry["from_y"] = p0[0], p0[1]
            entry["to_x"], entry["to_y"] = p1[0], p1[1]
            entry.pop("points", None)
        for k in ("from_x", "from_y", "to_x", "to_y"):
            if k not in entry:
                raise ValueError(f"Step {index + 1} (drag): missing '{k}'. Expected: {OP_SPECS[op]}")
            entry[k] = _num(entry[k], k, op)
        return entry

    if op == "drag_path":
        raw_pts = entry.get("points")
        if not raw_pts and all(k in entry for k in ("from_x", "from_y", "to_x", "to_y")):
            raw_pts = [[entry.pop("from_x"), entry.pop("from_y")], [entry.pop("to_x"), entry.pop("to_y")]]
        if not isinstance(raw_pts, list) or len(raw_pts) < 2:
            raise ValueError(f"Step {index + 1} (drag_path): requires 'points' with >= 2 [x, y] pairs. Expected: {OP_SPECS[op]}")
        pts_out: list[list[float]] = []
        for p in raw_pts:
            if not isinstance(p, (list, tuple)) or len(p) < 2:
                raise ValueError(f"Step {index + 1} (drag_path): invalid point {p!r}; expected [x, y].")
            pts_out.append([_num(p[0], "points.x", op), _num(p[1], "points.y", op)])
        entry["points"] = pts_out
        return entry

    if op == "hotkey":
        keys = entry.get("keys")
        if isinstance(keys, str):
            keys = _split_combo(keys)
        elif not keys and entry.get("key"):
            mods = entry.get("modifiers") or []
            if isinstance(mods, str):
                mods = _split_combo(mods)
            key_val = str(entry["key"]).strip().lower()
            parts = _split_combo(key_val) if len(key_val) > 1 and ("+" in key_val or "-" in key_val) else [key_val]
            keys = [*(_MOD_ALIASES.get(str(m).strip().lower(), str(m).strip().lower()) for m in mods), *parts]
        elif isinstance(keys, list):
            keys = [_MOD_ALIASES.get(str(k).strip().lower(), str(k).strip().lower()) for k in keys if str(k).strip()]
        if not isinstance(keys, list) or not keys:
            raise ValueError(f"Step {index + 1} (hotkey): requires non-empty 'keys' list (or 'modifiers' + 'key'). Expected: {OP_SPECS[op]}")
        entry["keys"] = keys
        entry.pop("modifiers", None)
        entry.pop("key", None)
        return entry

    if op == "press_key":
        key = str(entry.get("key") or "").strip()
        if not key:
            raise ValueError(f"Step {index + 1} (press_key): requires 'key'. Expected: {OP_SPECS[op]}")
        entry["key"] = key
        return entry

    if op == "sleep":
        if "seconds" in entry:
            sec = _num(entry["seconds"], "seconds", op)
        elif "amount" in entry:
            sec = _num(entry.pop("amount"), "amount", op)
        elif "ms" in entry:
            sec = _num(entry.pop("ms"), "ms", op) / 1000.0
        else:
            sec = 0.1
        entry["seconds"] = max(0.0, sec)
        return entry

    if op == "set_clipboard_image_base64" and not str(entry.get("png_base64") or "").strip():
        raise ValueError(f"Step {index + 1} (set_clipboard_image_base64): requires 'png_base64'.")

    if op == "wait_for_window" and not str(entry.get("title") or "").strip():
        raise ValueError(f"Step {index + 1} (wait_for_window): requires 'title'.")

    return entry


def validate_batch(actions: Any) -> list[dict[str, Any]]:
    """Pre-flight validate and normalize an entire batch atomically before executing step 1."""
    if not isinstance(actions, list) or not actions:
        raise ValueError("Batch requires a non-empty list of action objects.")
    return [normalize_op(item, i) for i, item in enumerate(actions)]
