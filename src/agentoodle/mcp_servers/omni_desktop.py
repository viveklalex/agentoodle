"""Cross-platform Omni Desktop MCP server (official MCP Python SDK, stdio transport).

Replaces TryCua ``cua-driver mcp`` by default while keeping 100% tool-name and response-shape
compatibility with Agentoodle's DesktopLoop, gateway safety guards, and HITL policies.
Legacy TryCua CUA Driver remains intact in ``agentoodle.cua_setup`` (select via ``DESKTOP_BACKEND=cua``).

Run: python -m agentoodle.mcp_servers.omni_desktop
"""
from __future__ import annotations

import base64
import json
import sys
import time
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent

from agentoodle.omni_desktop import get_driver
from agentoodle.omni_desktop.base import format_tree_markdown


def _json_text(payload: dict[str, Any]) -> TextContent:
    return TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))


def _resolve_target(driver, pid: int = 0, window_id: int = 0, target: dict[str, Any] | None = None) -> tuple[int, int]:
    t = target if isinstance(target, dict) else {}
    return int(pid or t.get("pid") or 0), int(window_id or t.get("window_id") or 0)


def _mod_key(drv) -> str:
    """Primary shortcut modifier for the active OS ('cmd' on macOS, 'ctrl' on Windows/Linux)."""
    return "cmd" if getattr(drv, "platform_name", "") == "Darwin" else "ctrl"


def _normalize_keys(drv, keys: list[str]) -> list[str]:
    mod = _mod_key(drv)
    return [mod if str(k).strip().lower() == "mod" else str(k) for k in keys]


def _rest(drv, told: int) -> str:
    """Whether there is more than was read, and the way to it: a list that ends early looks like a window that has no more."""
    return f"\n(There is more in this window than these {told} rows: ask with a higher max_elements, or with query=\"word|other word\" for the rows that carry a word.)" if getattr(drv, "more", False) else ""


def _ensure_focused_if_foreground(driver, pid: int = 0, window_id: int = 0, delivery_mode: str = "") -> None:
    if delivery_mode == "foreground" and (window_id or pid):
        try:
            driver.focus_window(window_id=window_id, pid=pid)
        except Exception:
            pass


MOUSE = {"click", "double_click", "right_click", "drag", "drag_path", "scroll"}
KEYS = {"type_text", "press_key", "hotkey"}
ELSEWHERE = {"launch_app", "wait_for_window", "focus", "bring_to_front", "minimize"}       # after these another window is meant to be in front


def _start(step: dict[str, Any]) -> tuple[int, int] | None:
    """Where on the screen this step presses first."""
    at = (step.get("points") or [None])[0] or (step.get("x", step.get("from_x")), step.get("y", step.get("from_y")))
    return (int(round(float(at[0]))), int(round(float(at[1])))) if at[0] is not None and at[1] is not None else None


def _blocked(drv: Any, window_id: int, step: dict[str, Any]) -> str:
    """Said in place of a step that would land in a window of the person's. Seven clicks for a calculator had gone into another program, which came to the front meanwhile (2026-12-31)."""
    op, at = step["action"], _start(step) if step["action"] in MOUSE else None
    if not window_id or op not in MOUSE | KEYS:
        return ""
    other = drv.in_the_way(window_id, *(at or ()))
    return other and (f"{op} was not done, nor what comes after it: it would have gone to '{other}' and not to the window it was meant for. "
                      "The person may be working there. Look at the window again (window_state), and go on from what is really done.")


def build_server() -> FastMCP:
    mcp = FastMCP("omni-desktop")

    # ------------------------------------------------------------------ inspection / CUA-compatible reads
    @mcp.tool()
    def get_backend_info() -> dict[str, Any]:
        """Report OS, active driver class, session type (Win32/Quartz/X11/Wayland), and backends."""
        try:
            return {"ok": True, **get_driver().info()}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def get_screen_size() -> dict[str, Any]:
        """Return the virtual desktop origin and pixel dimensions."""
        try:
            x, y, w, h = get_driver().get_screen_bounds()
            return {"ok": True, "x": x, "y": y, "width": w, "height": h}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def get_cursor_position() -> dict[str, Any]:
        """Return the current pointer coordinates in screen pixels."""
        try:
            x, y = get_driver().get_cursor_position()
            return {"ok": True, "x": x, "y": y}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def list_windows(pid: int = 0) -> dict[str, Any]:
        """List visible top-level windows (window_id, pid, title, app_name, bounds, z_index)."""
        try:
            wins = [w.to_cua_dict() for w in get_driver().list_windows(pid=int(pid or 0))]
            return {"ok": True, "count": len(wins), "windows": wins}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def list_apps() -> dict[str, Any]:
        """List running GUI applications."""
        try:
            apps = get_driver().list_apps()
            return {"ok": True, "count": len(apps), "apps": apps}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def get_desktop_state(max_image_dimension: int = 1600) -> list[Any]:
        """Capture the full desktop screenshot along with screen geometry."""
        try:
            drv = get_driver()
            vx, vy, vw, vh = drv.get_screen_bounds()
            cap = drv.capture(max_dimension=int(max_image_dimension or 1600))
            meta = {"ok": True, "screen": {"x": vx, "y": vy, "width": vw, "height": vh}, **cap.meta()}
            return [_json_text(meta), ImageContent(type="image", data=cap.base64_png, mimeType="image/png")]
        except Exception as exc:
            return [_json_text({"ok": False, "error": f"{type(exc).__name__}: {exc}"})]

    @mcp.tool()
    def get_window_state(
        pid: int = 0,
        window_id: int = 0,
        title: str = "",
        include_screenshot: bool = False,
        include_accessibility_tree: bool = True,
        max_elements: int = 400,
        max_image_dimension: int = 1280,
        query: str = "",
        tree_format: str = "markdown",
        timeout_ms: int = 15000,
        ruler: bool = False,
    ) -> list[Any]:
        """Read a window's accessibility tree (indexed elements + snapshot_id) and optionally capture its screenshot.
        Defaults to a fast, low-token compact markdown tree (`include_screenshot=False`, `max_elements=400`).
        Set `include_screenshot=True` (and `ruler=True` for pixel-coordinate planning) only when visual inspection is needed.
        """
        try:
            drv = get_driver()
            win = drv.resolve_window(window_id=int(window_id or 0), title=title, pid=int(pid or 0))
            if not win:
                return [_json_text({"ok": False, "error": "Window not found"})]
            payload: dict[str, Any] = {
                "ok": True,
                "window_id": win.window_id,
                "pid": win.pid,
                "window_title": win.title,
                "app_name": win.app_name,
                "window_bounds": {"x": win.x, "y": win.y, "width": win.width, "height": win.height},
                "degraded": False,
                "snapshot_id": "",
                "tree_markdown": "",
                "elements": [],
            }
            if include_accessibility_tree:
                _w, elems, degraded = drv.get_ui_tree(
                    window_id=win.window_id,
                    pid=win.pid,
                    max_elements=int(max_elements or 2500),
                    query=query,
                    timeout_ms=int(timeout_ms or 15000),
                )
                sid = drv.snapshots.save(win.window_id, win.pid, elems, title=win.title)
                payload["snapshot_id"] = sid
                payload["degraded"] = degraded
                if tree_format in {"both", "markdown"}:
                    payload["tree_markdown"] = format_tree_markdown(
                        elems, win_x=win.x, win_y=win.y, win_w=win.width, win_h=win.height, include_coords=True
                    ) + _rest(drv, len(elems))
                if tree_format in {"both", "json", "elements"}:
                    payload["elements"] = [e.to_dict() for e in elems]
                try:
                    from agentoodle.omni_desktop.annotate import extract_large_areas

                    areas = extract_large_areas(elems, win.x, win.y, win.width, win.height)
                    if areas:
                        payload["areas"] = areas
                except Exception:
                    pass
            items: list[Any] = []
            if include_screenshot:
                cap = drv.capture(window_id=win.window_id, max_dimension=int(max_image_dimension or 1400))
                payload.update(cap.meta())
                img_b64 = cap.base64_png
                if ruler:
                    try:
                        from agentoodle.omni_desktop.annotate import draw_coordinate_ruler

                        annotated = draw_coordinate_ruler(
                            cap.png_bytes,
                            source_width=cap.source_width or win.width,
                            source_height=cap.source_height or win.height,
                            scale=cap.frame_scale,
                        )
                        img_b64 = base64.b64encode(annotated).decode("ascii")
                        payload["ruler"] = True
                    except Exception:
                        payload["ruler"] = False
                items.append(_json_text(payload))
                items.append(ImageContent(type="image", data=img_b64, mimeType="image/png"))
            else:
                items.append(_json_text(payload))
            return items
        except Exception as exc:
            return [_json_text({"ok": False, "error": f"{type(exc).__name__}: {exc}"})]

    @mcp.tool()
    def zoom(
        x: int,
        y: int,
        width: int,
        height: int,
        window_id: int = 0,
        max_image_dimension: int = 1400,
    ) -> list[Any]:
        """Capture a zoomed-in region of the screen or relative to a window."""
        try:
            drv = get_driver()
            ox, oy = int(x), int(y)
            if window_id:
                win = drv.resolve_window(window_id=int(window_id))
                if win:
                    ox += win.x
                    oy += win.y
            cap = drv.capture(region=(ox, oy, int(width), int(height)), max_dimension=int(max_image_dimension or 1400))
            return [_json_text({"ok": True, **cap.meta()}), ImageContent(type="image", data=cap.base64_png, mimeType="image/png")]
        except Exception as exc:
            return [_json_text({"ok": False, "error": f"{type(exc).__name__}: {exc}"})]

    @mcp.tool()
    def screenshot(
        region_x: int = 0,
        region_y: int = 0,
        region_w: int = 0,
        region_h: int = 0,
        window_id: int = 0,
        max_image_dimension: int = 1600,
    ) -> list[Any]:
        """Capture full desktop, region, or specific window as PNG image content."""
        try:
            drv = get_driver()
            region = (int(region_x), int(region_y), int(region_w), int(region_h)) if region_w > 0 and region_h > 0 else None
            cap = drv.capture(region=region, window_id=int(window_id or 0), max_dimension=int(max_image_dimension or 1600))
            return [_json_text({"ok": True, **cap.meta()}), ImageContent(type="image", data=cap.base64_png, mimeType="image/png")]
        except Exception as exc:
            return [_json_text({"ok": False, "error": f"{type(exc).__name__}: {exc}"})]

    @mcp.tool()
    def get_ui_tree(
        window_title: str = "",
        window_id: int = 0,
        max_depth: int = 0,
        max_elements: int = 250,
    ) -> dict[str, Any]:
        """Return structured UI automation / accessibility elements for a window."""
        try:
            drv = get_driver()
            win, elems, degraded = drv.get_ui_tree(
                window_id=int(window_id or 0),
                title=window_title,
                max_depth=int(max_depth or 0),
                max_elements=int(max_elements or 250),
            )
            if not win:
                return {"ok": False, "error": "Window not found"}
            sid = drv.snapshots.save(win.window_id, win.pid, elems, title=win.title)
            return {
                "ok": True,
                "snapshot_id": sid,
                "window": win.to_cua_dict(),
                "degraded": degraded,
                "count": len(elems),
                "elements": [e.to_dict() for e in elems],
                "tree_markdown": format_tree_markdown(
                    elems, win_x=win.x, win_y=win.y, win_w=win.width, win_h=win.height, include_coords=True
                ) + _rest(drv, len(elems)),
            }
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def read_text(window_id: int = 0, title: str = "", timeout_ms: int = 30000) -> dict[str, Any]:
        """The whole text of the documents and text fields of a window, exactly as its program holds it. Nothing is selected, copied or brought to the front."""
        try:
            drv = get_driver()
            win = drv.resolve_window(window_id=int(window_id or 0), title=title)
            if not win:
                return {"ok": False, "error": "Window not found"}
            return {"ok": True, "window": win.title, "parts": drv.read_text(window_id=win.window_id, timeout_ms=int(timeout_ms or 30000))}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def clipboard_read() -> dict[str, Any]:
        """Read plain text from the system clipboard and report whether an image is present."""
        try:
            return get_driver().clipboard_read()
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------------ actions (CUA-compatible + omni)
    @mcp.tool()
    def click(
        pid: int = 0,
        window_id: int = 0,
        element_token: str = "",
        x: float | None = None,
        y: float | None = None,
        button: str = "left",
        clicks: int = 1,
        delivery_mode: str = "",
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Click an accessibility element by element_token, or screen/window coordinates (x, y)."""
        try:
            drv = get_driver()
            rpid, rwid = _resolve_target(drv, pid, window_id, target)
            if element_token:
                snap, el = drv.snapshots.resolve(element_token)
                if not el:
                    return {"ok": False, "error": f"Unknown element_token: {element_token}"}
                swid = int((snap or {}).get("window_id") or rwid)
                _ensure_focused_if_foreground(drv, rpid, swid, delivery_mode)
                return drv.invoke_element(el, window_id=swid)
            if x is None or y is None:
                return {"ok": False, "error": "Provide element_token or (x, y)"}
            _ensure_focused_if_foreground(drv, rpid, rwid, delivery_mode)
            cx, cy = int(round(x)), int(round(y))
            if why := _blocked(drv, rwid, {"action": "click", "x": cx, "y": cy}):
                return {"ok": False, "error": why}
            hit = drv.element_at(cx, cy)
            drv.click(cx, cy, button=button, clicks=int(clicks or 1))
            return {"ok": True, "x": cx, "y": cy, "button": button, "clicks": clicks, **({"hit": hit} if hit else {})}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def double_click(
        pid: int = 0,
        window_id: int = 0,
        element_token: str = "",
        x: float | None = None,
        y: float | None = None,
        delivery_mode: str = "",
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Double-click an element or coordinates."""
        return click(pid=pid, window_id=window_id, element_token=element_token, x=x, y=y, button="left", clicks=2, delivery_mode=delivery_mode, target=target)

    @mcp.tool()
    def right_click(
        pid: int = 0,
        window_id: int = 0,
        element_token: str = "",
        x: float | None = None,
        y: float | None = None,
        delivery_mode: str = "",
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Right-click an element or coordinates."""
        return click(pid=pid, window_id=window_id, element_token=element_token, x=x, y=y, button="right", clicks=1, delivery_mode=delivery_mode, target=target)

    @mcp.tool()
    def click_element(
        name: str,
        window_title: str = "",
        window_id: int = 0,
        control_type: str = "",
    ) -> dict[str, Any]:
        """Find a UI element by name (and optional control_type) in a window and invoke/click it."""
        try:
            drv = get_driver()
            win, elems, _deg = drv.get_ui_tree(window_id=int(window_id or 0), title=window_title, max_elements=500, query=name)
            if not win:
                return {"ok": False, "error": "Window not found"}
            needle = name.strip().lower()
            ctype = control_type.strip().lower()
            candidates = [
                e for e in elems
                if needle in e.name.lower() and (not ctype or ctype in e.role.lower())
            ]
            fits = [e for e in candidates if e.name.strip().lower() == needle] or candidates
            fits = [e for e in fits if e.is_enabled and not e.is_offscreen] or fits
            fits = [e for e in fits if e.actions or e.role != "Text"] or fits           # the button, not the words that stand on it
            if not fits:
                return {"ok": False, "error": f"Element '{name}' not found in '{win.title}'"}
            if len({e.center for e in fits}) > 1:                                      # the first of them was pressed, whichever that was (2026-12-31)
                return {"ok": False, "error": f"{len(fits)} elements in '{win.title}' carry '{name}': nothing was clicked. Name the one you mean by its full name or control_type, or click its place.",
                        "candidates": [{"name": e.name, "control_type": e.role, "x": e.center[0], "y": e.center[1]} for e in fits]}
            match = fits[0]
            res = drv.invoke_element(match, window_id=win.window_id)
            return {**res, "element": match.to_dict()}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def move(
        x: float,
        y: float,
        pid: int = 0,
        window_id: int = 0,
        delivery_mode: str = "",
    ) -> dict[str, Any]:
        """Move the mouse pointer to absolute screen pixel (x, y)."""
        try:
            drv = get_driver()
            drv.move_mouse(int(round(x)), int(round(y)))
            return {"ok": True, "x": int(round(x)), "y": int(round(y))}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def drag(
        from_x: float,
        from_y: float,
        to_x: float,
        to_y: float,
        pid: int = 0,
        window_id: int = 0,
        steps: int = 20,
        dwell_ms: int = 70,
        button: str = "left",
        delivery_mode: str = "",
    ) -> dict[str, Any]:
        """Smoothly drag from (from_x, from_y) to (to_x, to_y) with generous dwell timing."""
        try:
            drv = get_driver()
            _ensure_focused_if_foreground(drv, pid, window_id, delivery_mode)
            return drv.drag(
                int(round(from_x)), int(round(from_y)),
                int(round(to_x)), int(round(to_y)),
                steps=int(steps or 20),
                dwell_ms=int(dwell_ms or 70),
                button=button,
            )
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def drag_path(
        points: list[list[float]],
        duration_ms: int = 350,
        dwell_ms: int = 70,
        button: str = "left",
        window_id: int = 0,
        step_px: float = 4.0,
    ) -> dict[str, Any]:
        """Drag smoothly through a sequence of [[x, y], ...] coordinates (great for drawing/sliders)."""
        try:
            drv = get_driver()
            if window_id:
                try:
                    drv.focus_window(window_id=int(window_id))
                except Exception:
                    pass
            pts = [(float(p[0]), float(p[1])) for p in points if len(p) >= 2]
            return drv.drag_path(pts, duration_ms=int(duration_ms or 350), dwell_ms=int(dwell_ms or 70), button=button, step_px=float(step_px or 4.0))
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def scroll(
        direction: str = "down",
        amount: int = 3,
        pid: int = 0,
        window_id: int = 0,
        x: int | None = None,
        y: int | None = None,
        delivery_mode: str = "",
    ) -> dict[str, Any]:
        """Scroll up, down, left, or right by N notches."""
        try:
            drv = get_driver()
            _ensure_focused_if_foreground(drv, pid, window_id, delivery_mode)
            d = str(direction or "down").lower()
            n = max(1, min(abs(int(amount or 3)), 50))
            if d == "up":
                drv.scroll(-n, x=x, y=y)
            elif d == "left":
                drv.scroll(0, x=x, y=y, horizontal=-n)
            elif d == "right":
                drv.scroll(0, x=x, y=y, horizontal=n)
            else:
                drv.scroll(n, x=x, y=y)
            return {"ok": True, "direction": d, "amount": n}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def type_text(
        text: str,
        pid: int = 0,
        window_id: int = 0,
        element_token: str = "",
        delivery_mode: str = "",
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Type Unicode text into the specified element or focused window."""
        try:
            drv = get_driver()
            rpid, rwid = _resolve_target(drv, pid, window_id, target)
            if element_token:
                snap, el = drv.snapshots.resolve(element_token)
                if not el:
                    return {"ok": False, "error": f"Unknown element_token: {element_token}"}
                swid = int((snap or {}).get("window_id") or rwid)
                _ensure_focused_if_foreground(drv, rpid, swid, delivery_mode or "foreground")
                return {**drv.write_into(el, text, window_id=swid), "typed_chars": len(text), "element_token": element_token}
            _ensure_focused_if_foreground(drv, rpid, rwid, delivery_mode)
            drv.type_text(text)
            return {"ok": True, "typed_chars": len(text)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def set_value(
        element_token: str,
        value: str,
        pid: int = 0,
        window_id: int = 0,
        delivery_mode: str = "",
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Set an accessibility element's value via ValuePattern (or select-all + type fallback)."""
        try:
            drv = get_driver()
            rpid, rwid = _resolve_target(drv, pid, window_id, target)
            snap, el = drv.snapshots.resolve(element_token)
            if not el:
                return {"ok": False, "error": f"Unknown element_token: {element_token}"}
            swid = int((snap or {}).get("window_id") or rwid)
            _ensure_focused_if_foreground(drv, rpid, swid, delivery_mode)
            return drv.set_element_value(el, str(value), window_id=swid)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def press_key(
        key: str,
        modifiers: list[str] | None = None,
        pid: int = 0,
        window_id: int = 0,
        delivery_mode: str = "",
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Press a single key (with optional modifiers like ['ctrl', 'shift'])."""
        try:
            drv = get_driver()
            rpid, rwid = _resolve_target(drv, pid, window_id, target)
            _ensure_focused_if_foreground(drv, rpid, rwid, delivery_mode)
            drv.press_key(key, modifiers=list(modifiers or []))
            return {"ok": True, "key": key, "modifiers": list(modifiers or [])}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def hotkey(
        keys: list[str],
        pid: int = 0,
        window_id: int = 0,
        delivery_mode: str = "",
        target: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Press a keyboard shortcut chord (e.g. ['ctrl', 's'], ['alt', 'f4'])."""
        try:
            drv = get_driver()
            rpid, rwid = _resolve_target(drv, pid, window_id, target)
            _ensure_focused_if_foreground(drv, rpid, rwid, delivery_mode)
            drv.hotkey(list(keys))
            return {"ok": True, "keys": list(keys)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def clipboard_write(text: str) -> dict[str, Any]:
        """Write plain Unicode text to the system clipboard."""
        try:
            get_driver().clipboard_write(text)
            return {"ok": True, "chars": len(text)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def set_clipboard_image_base64(png_base64: str) -> dict[str, Any]:
        """Write a base64-encoded PNG image onto the system clipboard (CF_DIB / PNGf / image/png)."""
        try:
            raw = base64.b64decode(png_base64)
            get_driver().clipboard_write_image(raw)
            return {"ok": True, "bytes": len(raw)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def launch_app(
        name: str = "",
        urls: list[str] | None = None,
        additional_arguments: list[str] | None = None,
    ) -> dict[str, Any]:
        """Launch an application, file, or URL."""
        try:
            return get_driver().launch_app(name=name, urls=urls, arguments=additional_arguments)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def bring_to_front(pid: int = 0, window_id: int = 0, title: str = "") -> dict[str, Any]:
        """Restore (if minimized) and focus a window."""
        try:
            win = get_driver().focus_window(window_id=int(window_id or 0), title=title, pid=int(pid or 0))
            return {"ok": True, "window": win.to_cua_dict()}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def set_window_frame(
        pid: int = 0,
        window_id: int = 0,
        title: str = "",
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
        state: str = "",
    ) -> dict[str, Any]:
        """Move, resize, maximize, minimize, or restore a window."""
        try:
            win = get_driver().set_window_frame(
                window_id=int(window_id or 0), title=title, pid=int(pid or 0),
                x=x, y=y, width=width, height=height, state=state,
            )
            return {"ok": True, "window": win.to_cua_dict()}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def window_action(
        title: str = "",
        window_id: int = 0,
        action: str = "focus",
        x: int = 0,
        y: int = 0,
        width: int = 0,
        height: int = 0,
    ) -> dict[str, Any]:
        """Unified window control: focus, maximize, minimize, restore, move, resize."""
        try:
            drv = get_driver()
            act = action.strip().lower()
            if act == "focus":
                win = drv.focus_window(window_id=int(window_id or 0), title=title)
            elif act in {"maximize", "minimize", "restore", "normal"}:
                win = drv.set_window_frame(window_id=int(window_id or 0), title=title, state=act)
            elif act == "move":
                win = drv.set_window_frame(window_id=int(window_id or 0), title=title, x=x, y=y)
            elif act == "resize":
                win = drv.set_window_frame(window_id=int(window_id or 0), title=title, width=width, height=height)
            else:
                return {"ok": False, "error": f"Unknown window action: {action}"}
            return {"ok": True, "window": win.to_cua_dict()}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def kill_app(pid: int = 0, name: str = "") -> dict[str, Any]:
        """Terminate an application by PID or executable name."""
        try:
            return get_driver().kill_app(pid=int(pid or 0), name=name)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def wait_for_window(title: str, timeout_s: float = 10.0, poll_s: float = 0.25) -> dict[str, Any]:
        """Poll until a visible window whose title or app name matches `title` appears."""
        try:
            drv = get_driver()
            needle = str(title or "").strip().lower()
            if not needle:
                return {"ok": False, "error": "Provide a non-empty window title or app name"}
            deadline = time.monotonic() + max(0.5, min(float(timeout_s or 10.0), 30.0))
            step = max(0.1, min(float(poll_s or 0.25), 1.0))
            while True:
                wins = drv.list_windows()
                hit = next(
                    (w for w in wins if needle in w.title.lower() or needle in (w.app_name or "").lower()),
                    None,
                )
                if hit:
                    return {"ok": True, "window": hit.to_cua_dict()}
                if time.monotonic() >= deadline:
                    return {"ok": False, "error": f"No window matching '{title}' appeared within {timeout_s:.1f}s"}
                time.sleep(step)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool()
    def execute_batch(
        actions: list[dict[str, Any]],
        stop_on_error: bool = True,
        include_delta: bool = False,
        target_window_id: int = 0,
        return_crop: bool = True,
    ) -> dict[str, Any]:
        """Execute a sequence of generic desktop actions in ONE MCP round-trip for maximum speed & accuracy.
        Each item is a dict with 'action' (or 'op') plus its arguments:
          - launch_app: {name, urls?, arguments?}
          - wait_for_window: {title, timeout_s?}
          - focus / bring_to_front: {window_id?, title?, pid?}
          - maximize / minimize / restore: {window_id?, title?, pid?}
          - move_window / resize_window: {window_id?, title?, x?, y?, width?, height?}
          - click / double_click / right_click: {x, y, button?, clicks?}
          - click_element: {name, window_title?, window_id?, control_type?}
          - move: {x, y}
          - drag: {from_x, from_y, to_x, to_y, steps?, dwell_ms?, button?}
          - drag_path: {points: [[x,y],...], duration_ms?, dwell_ms?, button?, step_px?}
          - scroll: {direction?, amount?, x?, y?}
          - type_text: {text}
          - press_key: {key, modifiers?}
          - hotkey: {keys: ['mod', 'v']}  ('mod' maps to 'cmd' on macOS, 'ctrl' on Win/Linux)
          - clipboard_write: {text}
          - set_clipboard_image_base64: {png_base64}
          - sleep: {ms? | seconds?}
        """
        drv = get_driver()
        from agentoodle.omni_desktop.schema import validate_batch

        try:
            validated = validate_batch(actions)
        except ValueError as exc:
            return {"ok": False, "completed": 0, "total": len(actions or []), "took_ms": 0, "error": f"Pre-flight validation failed: {exc}", "results": []}
        results: list[dict[str, Any]] = []
        started = time.monotonic()
        delta_before_wins: list[Any] = []
        delta_before_cap: Any = None
        delta_wid = meant = int(target_window_id or 0)
        delta_pid = 0
        if meant and any(s["action"] in MOUSE | KEYS for s in validated) and drv.in_the_way(meant):
            try:
                drv.focus_window(window_id=meant)       # it was in front when the agent looked; checking the step took a while
            except Exception:  # noqa: BLE001, S110 - then the step itself says what lies in the way
                pass
        if include_delta:
            try:
                delta_before_wins = drv.list_windows()
                if not delta_wid:
                    fg = next((w for w in delta_before_wins if getattr(w, "is_foreground", False)), None)
                    if fg:
                        delta_wid = int(fg.window_id)
                        delta_pid = int(fg.pid)
                else:
                    match = next((w for w in delta_before_wins if int(w.window_id) == delta_wid), None)
                    if match:
                        delta_pid = int(match.pid)
                if delta_wid:
                    delta_before_cap = drv.capture(window_id=delta_wid, max_dimension=1000)
            except Exception:
                delta_before_cap = None
        told = True                                     # which control each click hits
        for idx, step in enumerate(validated):
            if not isinstance(step, dict):
                res = {"ok": False, "error": "action entry must be a dict"}
            else:
                op = step["action"]
                try:
                    if op in ELSEWHERE:
                        meant = 0
                    if why := _blocked(drv, meant, step):
                        res = {"ok": False, "error": why}
                    elif op == "launch_app":
                        res = drv.launch_app(name=str(step.get("name") or ""), urls=step.get("urls"), arguments=step.get("arguments") or step.get("additional_arguments"))
                    elif op == "wait_for_window":
                        res = wait_for_window(title=str(step.get("title") or ""), timeout_s=float(step.get("timeout_s") or 10.0))
                    elif op in {"focus", "bring_to_front"}:
                        w = drv.focus_window(window_id=int(step.get("window_id") or 0), title=str(step.get("title") or ""), pid=int(step.get("pid") or 0))
                        res = {"ok": True, "window": w.to_cua_dict()}
                    elif op in {"maximize", "minimize", "restore", "normal"}:
                        w = drv.set_window_frame(window_id=int(step.get("window_id") or 0), title=str(step.get("title") or ""), pid=int(step.get("pid") or 0), state=op)
                        res = {"ok": True, "window": w.to_cua_dict()}
                    elif op in {"move_window", "resize_window", "set_window_frame"}:
                        w = drv.set_window_frame(
                            window_id=int(step.get("window_id") or 0), title=str(step.get("title") or ""), pid=int(step.get("pid") or 0),
                            x=step.get("x"), y=step.get("y"), width=step.get("width"), height=step.get("height"), state=str(step.get("state") or ""),
                        )
                        res = {"ok": True, "window": w.to_cua_dict()}
                    elif op in {"click", "double_click", "right_click"}:
                        btn = "right" if op == "right_click" else str(step.get("button") or "left")
                        cnt = 2 if op == "double_click" else int(step.get("clicks") or 1)
                        cx = step["x"] if "x" in step else step.get("from_x")
                        cy = step["y"] if "y" in step else step.get("from_y")
                        if cx is None or cy is None:
                            raise ValueError(f"{op} requires x and y coordinates")
                        px, py, asked, hit = int(round(float(cx))), int(round(float(cy))), time.monotonic(), ""
                        if told:                        # asked before the click: afterwards something else may stand there. It takes 2 ms; a program that is slow to tell is not asked again
                            hit = drv.element_at(px, py)
                            told = time.monotonic() - asked < 1.5
                        drv.click(px, py, button=btn, clicks=cnt)
                        # Only "ok" had been said: 9 was pressed in place of 8, and the agent looked in vain for why the sum was wrong (2026-12-31).
                        res = {"ok": True, "x": cx, "y": cy, "button": btn, "clicks": cnt, **({"hit": hit} if hit else {})}
                    elif op == "click_element":
                        res = click_element(
                            name=str(step["name"]), window_title=str(step.get("window_title") or ""),
                            window_id=int(step.get("window_id") or 0), control_type=str(step.get("control_type") or ""),
                        )
                    elif op == "move":
                        mx = step["x"] if "x" in step else step.get("from_x")
                        my = step["y"] if "y" in step else step.get("from_y")
                        if mx is None or my is None:
                            raise ValueError("move requires x and y coordinates")
                        drv.move_mouse(int(round(float(mx))), int(round(float(my))))
                        res = {"ok": True}
                    elif op == "drag":
                        pts = step.get("points")
                        if "from_x" not in step and isinstance(pts, list) and len(pts) >= 2:
                            fx, fy = float(pts[0][0]), float(pts[0][1])
                            tx, ty = float(pts[-1][0]), float(pts[-1][1])
                        else:
                            fx, fy = float(step["from_x"]), float(step["from_y"])
                            tx, ty = float(step["to_x"]), float(step["to_y"])
                        res = drv.drag(
                            int(round(fx)), int(round(fy)),
                            int(round(tx)), int(round(ty)),
                            steps=int(step.get("steps") or 20), dwell_ms=int(step.get("dwell_ms") or 70),
                            button=str(step.get("button") or "left"),
                        )
                    elif op == "drag_path":
                        pts = [(float(p[0]), float(p[1])) for p in step.get("points") or [] if len(p) >= 2]
                        if not pts and all(k in step for k in ("from_x", "from_y", "to_x", "to_y")):
                            pts = [(float(step["from_x"]), float(step["from_y"])), (float(step["to_x"]), float(step["to_y"]))]
                        if len(pts) < 2:
                            raise ValueError("drag_path requires at least 2 points (or from_x/from_y/to_x/to_y)")
                        res = drv.drag_path(
                            pts, duration_ms=int(step.get("duration_ms") or 250), dwell_ms=int(step.get("dwell_ms") or 70),
                            button=str(step.get("button") or "left"), step_px=float(step.get("step_px") or 4.0),
                        )
                    elif op == "scroll":
                        res = scroll(direction=str(step.get("direction") or "down"), amount=int(step.get("amount") or 3), x=step.get("x"), y=step.get("y"))
                    elif op == "type_text":
                        drv.type_text(str(step.get("text") or ""))
                        res = {"ok": True, "chars": len(str(step.get("text") or ""))}
                    elif op == "press_key":
                        mods = _normalize_keys(drv, list(step.get("modifiers") or []))
                        drv.press_key(str(step["key"]), modifiers=mods)
                        res = {"ok": True, "key": step["key"], "modifiers": mods}
                    elif op == "hotkey":
                        keys = _normalize_keys(drv, list(step["keys"]))
                        drv.hotkey(keys)
                        if {str(k).lower() for k in keys} & {"win", "cmd", "super", "meta", "tab"}:
                            meant = 0                   # the start menu, another window
                        res = {"ok": True, "keys": keys}
                    elif op == "clipboard_write":
                        drv.clipboard_write(str(step.get("text") or ""))
                        res = {"ok": True}
                    elif op == "set_clipboard_image_base64":
                        raw = base64.b64decode(str(step["png_base64"]))
                        drv.clipboard_write_image(raw)
                        res = {"ok": True, "bytes": len(raw)}
                    elif op == "sleep":
                        if "seconds" in step:
                            sec = float(step["seconds"])
                        elif "amount" in step:
                            sec = float(step["amount"])
                        else:
                            sec = float(step.get("ms") or 100) / 1000.0
                        time.sleep(max(0.0, sec))
                        res = {"ok": True, "slept_s": sec}
                    else:
                        res = {"ok": False, "error": f"Unknown batch action: {op}"}
                except Exception as exc:
                    res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            results.append({"step": idx + 1, "action": step.get("action") or step.get("op") if isinstance(step, dict) else None, **res})
            if not res.get("ok", True) and stop_on_error:
                err_out: dict[str, Any] = {
                    "ok": False,
                    "completed": idx,
                    "total": len(actions or []),
                    "took_ms": round((time.monotonic() - started) * 1000),
                    "error": res.get("error"),
                    "results": results,
                }
                if include_delta and idx > 0:
                    _attach_delta(drv, err_out, delta_before_wins, delta_before_cap, delta_wid, delta_pid, return_crop=bool(return_crop))
                return err_out
        out: dict[str, Any] = {
            "ok": True,
            "completed": len(results),
            "total": len(actions or []),
            "took_ms": round((time.monotonic() - started) * 1000),
            "results": results,
        }
        if include_delta:
            _attach_delta(drv, out, delta_before_wins, delta_before_cap, delta_wid, delta_pid, return_crop=bool(return_crop))
        return out

    def _attach_delta(
        drv: Any,
        out: dict[str, Any],
        before_wins: list[Any],
        before_cap: Any,
        target_wid: int,
        target_pid: int,
        return_crop: bool = True,
    ) -> None:
        t0 = time.monotonic()
        try:
            from agentoodle.omni_desktop.delta import compute_visual_delta, compute_window_delta, encode_png_b64

            # Allow brief repaint settle so dialogs/typed glyphs/strokes appear in the after-frame
            time.sleep(0.08)
            after_wins = drv.list_windows()
            popup_id = 0
            if target_wid and hasattr(drv, "_active_popup"):
                try:
                    popup_id = int(drv._active_popup(target_wid) or 0)
                except Exception:
                    popup_id = 0
            win_delta = compute_window_delta(
                before_wins, after_wins, target_pid=target_pid, active_popup_id=popup_id, target_window_id=target_wid
            )
            vis_delta: dict[str, Any] = {"screen_changed": None, "change_pct": 0.0, "changed_region": None}
            crop_b64 = ""
            if before_cap is not None and target_wid:
                try:
                    after_cap = drv.capture(window_id=target_wid, max_dimension=1000)
                    vd = compute_visual_delta(
                        before_cap.png_bytes,
                        after_cap.png_bytes,
                        source_width=after_cap.source_width or before_cap.source_width,
                        source_height=after_cap.source_height or before_cap.source_height,
                        scale=after_cap.frame_scale,
                        include_crop=return_crop,
                    )
                    crop_bytes = vd.pop("crop_png_bytes", None)
                    vis_delta = vd
                    if crop_bytes:
                        crop_b64 = encode_png_b64(crop_bytes)
                except Exception:
                    pass
            focused = None
            try:
                focused = drv.get_focused_element(window_id=target_wid)
            except Exception:
                focused = None
            out["delta"] = {
                **vis_delta,
                **win_delta,
                "focused_control": focused,
                "delta_ms": round((time.monotonic() - t0) * 1000),
            }
            if crop_b64:
                out["delta_image_base64"] = crop_b64
        except Exception as exc:
            out["delta"] = {"error": f"{type(exc).__name__}: {exc}"}

    return mcp


def main() -> None:
    from agentoodle.mcp_servers import own_input

    own_input.keep()
    build_server().run()


if __name__ == "__main__":
    sys.exit(main())
