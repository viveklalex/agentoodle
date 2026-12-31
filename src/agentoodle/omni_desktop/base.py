"""Abstract base classes, dataclasses, snapshot caching, and helpers for omni_desktop."""
from __future__ import annotations

import base64
import io
import math
import time
import uuid
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any


class FailsafeError(RuntimeError):
    """Raised when the user moves the pointer into the emergency failsafe corner."""


@dataclass
class WindowInfo:
    window_id: int
    pid: int
    title: str
    app_name: str = ""
    is_on_screen: bool = True
    is_minimized: bool = False
    is_foreground: bool = False
    z_index: int = 0
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0

    def to_cua_dict(self) -> dict[str, Any]:
        return {
            "window_id": self.window_id,
            "pid": self.pid,
            "title": self.title,
            "app_name": self.app_name,
            "app": self.app_name,
            "is_on_screen": self.is_on_screen,
            "is_minimized": self.is_minimized,
            "is_foreground": self.is_foreground,
            "z_index": self.z_index,
            "bounds": {
                "x": self.x,
                "y": self.y,
                "width": self.width,
                "height": self.height,
            },
        }


@dataclass
class UIElement:
    element_index: int
    role: str
    name: str = ""
    value: str = ""
    automation_id: str = ""
    class_name: str = ""
    is_enabled: bool = True
    is_offscreen: bool = False
    depth: int = 0
    x: int = 0
    y: int = 0
    width: int = 0
    height: int = 0
    actions: list[str] = field(default_factory=list)
    runtime_id: str = ""
    state: str = ""          # On / Off, Selected, Expanded / Collapsed

    @property
    def center(self) -> tuple[int, int]:
        return int(self.x + self.width / 2), int(self.y + self.height / 2)

    def to_dict(self) -> dict[str, Any]:
        return {
            "element_index": self.element_index,
            "role": self.role,
            "name": self.name,
            "value": self.value,
            "automation_id": self.automation_id,
            "class_name": self.class_name,
            "is_enabled": self.is_enabled,
            "is_offscreen": self.is_offscreen,
            "depth": self.depth,
            "frame": {"x": self.x, "y": self.y, "w": self.width, "h": self.height},
            "actions": self.actions,
            "runtime_id": self.runtime_id,
            **({"state": self.state} if self.state else {}),
        }


@dataclass
class CaptureResult:
    png_bytes: bytes
    width: int
    height: int
    origin_x: int = 0
    origin_y: int = 0
    source_width: int = 0
    source_height: int = 0

    @property
    def frame_scale(self) -> float:
        if self.source_width > 0:
            return round(self.width / self.source_width, 6)
        return 1.0

    @property
    def base64_png(self) -> str:
        return base64.b64encode(self.png_bytes).decode("ascii")

    def meta(self) -> dict[str, Any]:
        return {
            "screenshot_width": self.width,
            "screenshot_height": self.height,
            "source_width": self.source_width or self.width,
            "source_height": self.source_height or self.height,
            "origin_x": self.origin_x,
            "origin_y": self.origin_y,
            "frame_scale": self.frame_scale,
            "coordinate_frame": "image_pixels",
        }


def downscale_png(png_bytes: bytes, max_dimension: int = 0) -> tuple[bytes, int, int, int, int]:
    """Return ``(png_bytes, out_w, out_h, orig_w, orig_h)`` downscaled to fit ``max_dimension``."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(png_bytes)) as img:
            orig_w, orig_h = img.size
            if max_dimension and max(orig_w, orig_h) > max_dimension:
                ratio = max_dimension / max(orig_w, orig_h)
                new_w = max(1, int(round(orig_w * ratio)))
                new_h = max(1, int(round(orig_h * ratio)))
                img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                return buf.getvalue(), new_w, new_h, orig_w, orig_h
            return png_bytes, orig_w, orig_h, orig_w, orig_h
    except Exception:
        # Fallback: parse PNG IHDR dimensions without Pillow
        import struct

        if len(png_bytes) >= 24 and png_bytes[:8] == b"\x89PNG\r\n\x1a\n":
            orig_w, orig_h = struct.unpack(">II", png_bytes[16:24])
            return png_bytes, orig_w, orig_h, orig_w, orig_h
        return png_bytes, 0, 0, 0, 0


def format_tree_markdown(
    elements: list[UIElement],
    *,
    win_x: int = 0,
    win_y: int = 0,
    win_w: int = 0,
    win_h: int = 0,
    include_coords: bool = False,
) -> str:
    """Format elements into the compact indexed markdown tree expected by Agentoodle's loops.
    When ``include_coords=True``, appends window-relative ``@cx,cy`` (and ``rect=(x,y,wxh)`` for large areas).
    """
    skip_unnamed = {"Group", "Pane", "Image", "ScrollViewer", "Custom", "Separator", "ToolBar"}
    big_threshold = float(win_w * win_h) * 0.08 if win_w > 0 and win_h > 0 else 0.0
    lines: list[str] = []
    for el in elements:
        if not el.name and not el.value and el.role in skip_unnamed and not el.actions:
            continue
        indent = "  " * min(el.depth, 8)
        parts = [f"{indent}- [{el.element_index}] {el.role}"]
        if el.name:
            clean_name = el.name.replace('"', "'").replace("\r", " ").replace("\n", " ").strip()
            parts.append(f'"{clean_name}"')
        if el.value:
            clean_val = el.value.replace('"', "'").replace("\r", " ").replace("\n", " ").strip()
            parts.append(f'value="{clean_val}"')
        if not el.is_enabled:
            parts.append("(disabled)")
        if (said := [x for x in el.state.split(",") if x and x != "LeafNode"]):
            parts.append(f"({', '.join(said).lower()})")
        if include_coords and el.width > 0 and el.height > 0:
            rx = int(el.x - win_x)
            ry = int(el.y - win_y)
            cx = int(round(rx + el.width / 2.0))
            cy = int(round(ry + el.height / 2.0))
            if big_threshold > 0 and float(el.width * el.height) >= big_threshold and not (el.width >= win_w - 4 and el.height >= win_h - 4):
                parts.append(f"rect=({rx},{ry},{el.width}x{el.height})")
            else:
                parts.append(f"@{cx},{cy}")
        lines.append(" ".join(parts))
    return "\n".join(lines)


def interpolate_points(
    points: list[tuple[float, float]],
    step_px: float = 4.0,
) -> list[tuple[int, int]]:
    """Interpolate straight segments between consecutive points for smooth drags/drawing."""
    if not points:
        return []
    out: list[tuple[int, int]] = [(int(round(points[0][0])), int(round(points[0][1])))]
    for (x1, y1), (x2, y2) in zip(points, points[1:]):
        dist = math.hypot(x2 - x1, y2 - y1)
        steps = max(1, int(dist / max(step_px, 1.0)))
        for i in range(1, steps + 1):
            t = i / steps
            px = int(round(x1 + (x2 - x1) * t))
            py = int(round(y1 + (y2 - y1) * t))
            if (px, py) != out[-1]:
                out.append((px, py))
    return out


def _plain(text: str) -> str:
    return " ".join(str(text).split())


class SnapshotStore:
    """Bounded LRU cache mapping ``snapshot_id -> (window_id, pid, {element_index: UIElement})``."""

    def __init__(self, max_snapshots: int = 40) -> None:
        self._max = max_snapshots
        self._data: OrderedDict[str, dict[str, Any]] = OrderedDict()

    def save(self, window_id: int, pid: int, elements: list[UIElement], title: str = "") -> str:
        sid = uuid.uuid4().hex[:10]
        by_idx = {el.element_index: el for el in elements}
        self._data[sid] = {
            "snapshot_id": sid,
            "window_id": window_id,
            "pid": pid,
            "title": title,
            "elements": by_idx,
            "created_at": time.time(),
        }
        self._data.move_to_end(sid)
        while len(self._data) > self._max:
            self._data.popitem(last=False)
        return sid

    def resolve(self, element_token: str) -> tuple[dict[str, Any] | None, UIElement | None]:
        """Resolve ``'<snapshot_id>:<element_index>'`` into ``(snapshot_meta, UIElement)``."""
        if not element_token or ":" not in element_token:
            return None, None
        sid, _, raw_idx = str(element_token).partition(":")
        snap = self._data.get(sid)
        if not snap:
            return None, None
        try:
            idx = int(raw_idx)
        except ValueError:
            return snap, None
        return snap, snap["elements"].get(idx)


class DesktopDriver(ABC):
    """Unified cross-platform desktop automation interface."""

    platform_name: str = "unknown"
    failsafe_enabled: bool = False  # off by default for headless/server safety; configurable via env

    def __init__(self) -> None:
        self.snapshots = SnapshotStore()
        self.more = False        # the last reading of a window ended before its last row

    def check_failsafe(self) -> None:
        if not self.failsafe_enabled:
            return
        x, y = self.get_cursor_position()
        vx, vy, _vw, _vh = self.get_screen_bounds()
        if x <= vx + 1 and y <= vy + 1:
            raise FailsafeError(f"Pointer is in failsafe corner ({x}, {y}); aborting desktop action.")

    def info(self) -> dict[str, Any]:
        vx, vy, vw, vh = self.get_screen_bounds()
        return {
            "platform": self.platform_name,
            "driver": type(self).__name__,
            "screen": {"x": vx, "y": vy, "width": vw, "height": vh},
        }

    # --- Screen & cursor ---
    @abstractmethod
    def get_screen_bounds(self) -> tuple[int, int, int, int]:
        """Return ``(x, y, width, height)`` of the virtual desktop."""

    @abstractmethod
    def get_cursor_position(self) -> tuple[int, int]:
        """Return ``(x, y)`` of the current pointer."""

    @abstractmethod
    def capture(
        self,
        region: tuple[int, int, int, int] | None = None,
        window_id: int = 0,
        max_dimension: int = 1600,
    ) -> CaptureResult:
        """Capture full desktop, region ``(x, y, w, h)``, or a single window."""

    # --- Windows & apps ---
    @abstractmethod
    def list_windows(self, pid: int = 0) -> list[WindowInfo]:
        """List visible top-level windows."""

    @abstractmethod
    def list_apps(self) -> list[dict[str, Any]]:
        """List running applications."""

    @abstractmethod
    def launch_app(
        self,
        name: str = "",
        urls: list[str] | None = None,
        arguments: list[str] | None = None,
    ) -> dict[str, Any]:
        """Launch an app, file, or URL."""

    @abstractmethod
    def focus_window(self, window_id: int = 0, title: str = "", pid: int = 0) -> WindowInfo:
        """Restore (if minimized) and bring a window to the front."""

    @abstractmethod
    def set_window_frame(
        self,
        window_id: int = 0,
        title: str = "",
        pid: int = 0,
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
        state: str = "",
    ) -> WindowInfo:
        """Move/resize/maximize/minimize/restore a window."""

    @abstractmethod
    def kill_app(self, pid: int = 0, name: str = "") -> dict[str, Any]:
        """Terminate an application by PID or name."""

    def get_focused_element(self, window_id: int = 0) -> dict[str, Any] | None:
        """Best-effort fast readout of the currently focused UI element (optional per OS backend)."""
        return None

    def element_at(self, x: int, y: int) -> str:
        """The control at a place on the screen, as `Button "Nine"`; empty where the system does not tell."""
        return ""

    def in_the_way(self, window_id: int, x: int | None = None, y: int | None = None) -> str:
        """Which other window would get a click at this place inside `window_id` (or, without a place, what is typed). Empty: it is the right one, or the system does not tell."""
        return ""

    # --- Accessibility / UI tree ---
    @abstractmethod
    def get_ui_tree(
        self,
        window_id: int = 0,
        pid: int = 0,
        title: str = "",
        max_depth: int = 0,
        max_elements: int = 2500,
        query: str = "",
        timeout_ms: int = 15000,
    ) -> tuple[WindowInfo | None, list[UIElement], bool]:
        """Return ``(window_info, elements, degraded)`` for a window."""

    def read_text(self, window_id: int = 0, timeout_ms: int = 30000) -> list[dict[str, Any]]:
        """The whole text of a window, as its program tells it ([] where the system has no way for that)."""
        return []

    def element_text(self, element: UIElement, window_id: int = 0) -> str | None:
        """What a field holds now; None where the system cannot tell."""
        return None

    def write_into(self, element: UIElement, text: str, window_id: int = 0) -> dict[str, Any]:
        """Write at the cursor of a field, and look whether it stands there. The keyboard goes to the field without a click where it holds text already: a click in its middle put the
        cursor there, and the new words stood inside an old one (2026-12-31)."""
        before = self.element_text(element, window_id)
        if not (before and self.give_keyboard(element, window_id)):
            self.click(*element.center)
        time.sleep(0.05)
        self.type_text(text)
        if before is None:
            return {"ok": True}
        for _ in range(6):
            time.sleep(0.05)
            now = self.element_text(element, window_id) or ""
            if _plain(now).count(_plain(text)) > _plain(before).count(_plain(text)):
                return {"ok": True, "effect": "confirmed"}
        return {"ok": True, "effect": "not_seen_in_the_field"}

    def give_keyboard(self, element: UIElement, window_id: int = 0) -> bool:
        return False

    def invoke_element(self, element: UIElement, window_id: int = 0) -> dict[str, Any]:
        """Try native UIA InvokePattern; fallback to clicking its center. The window is brought up for that: a click on a place hits whatever lies on top there (2026-12-31)."""
        if window_id:
            self.focus_window(window_id=window_id)
        cx, cy = element.center
        self.click(cx, cy, button="left", clicks=1)
        return {"ok": True, "method": "click_center", "x": cx, "y": cy}

    def set_element_value(self, element: UIElement, value: str, window_id: int = 0) -> dict[str, Any]:
        """Try native ValuePattern; fallback to click + select-all + type."""
        if window_id:
            self.focus_window(window_id=window_id)
        cx, cy = element.center
        self.click(cx, cy, button="left", clicks=1)
        time.sleep(0.05)
        self.hotkey(["cmd" if self.platform_name == "Darwin" else "ctrl", "a"])
        time.sleep(0.03)
        self.type_text(value)
        time.sleep(0.1)
        now = self.element_text(element, window_id)
        if now is not None and _plain(now) != _plain(value) and self.platform_name != "Darwin":      # not every field marks all of itself with Ctrl+A
            self.hotkey(["ctrl", "home"])
            self.hotkey(["ctrl", "shift", "end"])
            self.type_text(value)
            time.sleep(0.1)
            now = self.element_text(element, window_id)
        if now is not None and _plain(now) != _plain(value):
            return {"ok": False, "method": "type_fallback", "error": "The field does not hold this value now.", "holds": now}
        return {"ok": True, "method": "type_fallback", **({"effect": "confirmed"} if now is not None else {}), "x": cx, "y": cy}

    # --- Pointer ---
    @abstractmethod
    def move_mouse(self, x: int, y: int) -> None:
        """Move pointer to absolute screen pixel ``(x, y)``."""

    @abstractmethod
    def mouse_down(self, button: str = "left") -> None:
        """Press mouse button down."""

    @abstractmethod
    def mouse_up(self, button: str = "left") -> None:
        """Release mouse button."""

    @abstractmethod
    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        """Click at absolute screen pixel ``(x, y)``."""

    @abstractmethod
    def scroll(self, amount: int = 3, x: int | None = None, y: int | None = None, horizontal: int = 0) -> None:
        """Scroll wheel (positive ``amount`` = down)."""

    def drag_path(
        self,
        points: list[tuple[float, float]],
        duration_ms: int = 300,
        dwell_ms: int = 70,
        button: str = "left",
        step_px: float = 4.0,
    ) -> dict[str, Any]:
        """Smoothly drag along a list of absolute screen coordinates with generous dwell timing."""
        if len(points) < 2:
            raise ValueError("drag_path requires at least 2 points")
        pts = interpolate_points(points, step_px=step_px)
        self.check_failsafe()
        self.move_mouse(*pts[0])
        time.sleep(max(0.02, dwell_ms / 1000.0))
        self.mouse_down(button)
        time.sleep(max(0.02, dwell_ms / 1000.0))
        try:
            per_step = max(0.002, (duration_ms / 1000.0) / max(1, len(pts) - 1))
            for px, py in pts[1:]:
                self.check_failsafe()
                self.move_mouse(px, py)
                time.sleep(per_step)
            time.sleep(max(0.02, dwell_ms / 1000.0))
        finally:
            self.mouse_up(button)
        time.sleep(0.04)
        return {"ok": True, "points": len(pts), "start": pts[0], "end": pts[-1]}

    def drag(
        self,
        from_x: int,
        from_y: int,
        to_x: int,
        to_y: int,
        steps: int = 20,
        dwell_ms: int = 70,
        button: str = "left",
    ) -> dict[str, Any]:
        dist = math.hypot(to_x - from_x, to_y - from_y)
        step_px = max(2.0, dist / max(1, steps))
        duration_ms = max(120, min(2000, int(steps * 12)))
        return self.drag_path(
            [(from_x, from_y), (to_x, to_y)],
            duration_ms=duration_ms,
            dwell_ms=dwell_ms,
            button=button,
            step_px=step_px,
        )

    # --- Keyboard ---
    @abstractmethod
    def type_text(self, text: str) -> None:
        """Type Unicode text into the focused window."""

    @abstractmethod
    def press_key(self, key: str, modifiers: list[str] | None = None) -> None:
        """Press a single key with optional modifiers."""

    @abstractmethod
    def hotkey(self, keys: list[str]) -> None:
        """Press a key chord simultaneously and release in reverse order."""

    # --- Clipboard ---
    @abstractmethod
    def clipboard_read(self) -> dict[str, Any]:
        """Read clipboard text and indicate whether an image is present."""

    @abstractmethod
    def clipboard_write(self, text: str) -> None:
        """Write plain Unicode text to the clipboard."""

    @abstractmethod
    def clipboard_write_image(self, png_bytes: bytes) -> None:
        """Write PNG image bytes to the system clipboard."""

    # --- Shared convenience ---
    def resolve_window(self, window_id: int = 0, title: str = "", pid: int = 0) -> WindowInfo | None:
        wins = self.list_windows()
        if window_id:
            match = next((w for w in wins if w.window_id == int(window_id)), None)
            if match:
                return match
        if title:
            needle = title.strip().lower()
            exact = next((w for w in wins if w.title.lower() == needle), None)
            if exact:
                return exact
            partial = next((w for w in wins if needle in w.title.lower()), None)
            if partial:
                return partial
        if pid:
            by_pid = [w for w in wins if w.pid == int(pid)]
            if by_pid:
                return max(by_pid, key=lambda w: (w.is_on_screen, w.width * w.height))
        return None
