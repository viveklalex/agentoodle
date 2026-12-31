"""macOS DesktopDriver using Quartz CGEvent, AXUIElement/osascript, NSPasteboard, and screencapture/mss."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from agentoodle.omni_desktop.apps import resolve_app
from agentoodle.omni_desktop.base import (
    CaptureResult,
    DesktopDriver,
    UIElement,
    WindowInfo,
    downscale_png,
)
from agentoodle.omni_desktop.keys import MAC_KEYCODE, normalize_key, parse_hotkey

MAC_BROWSERS = {
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "edge": "Microsoft Edge",
    "msedge": "Microsoft Edge",
    "firefox": "Firefox",
    "brave": "Brave Browser",
    "safari": "Safari",
    "opera": "Opera",
    "vivaldi": "Vivaldi",
}


class MacDriver(DesktopDriver):
    platform_name = "Darwin"

    def __init__(self) -> None:
        super().__init__()
        self._quartz = None
        self._has_mss = False
        self._cliclick = shutil.which("cliclick")
        try:
            import Quartz  # type: ignore[import-not-found]

            self._quartz = Quartz
        except ImportError:
            pass
        try:
            import mss  # noqa: F401

            self._has_mss = True
        except ImportError:
            pass

    def info(self) -> dict[str, Any]:
        base = super().info()
        base.update({
            "session": "quartz",
            "input_backend": "Quartz CGEvent" if self._quartz else ("cliclick" if self._cliclick else "osascript"),
            "capture_backend": "mss" if self._has_mss else "screencapture",
            "ax_backend": "ApplicationServices AXUIElement / osascript",
        })
        return base

    # ------------------------------------------------------------------ screen & capture
    def get_screen_bounds(self) -> tuple[int, int, int, int]:
        if self._quartz is not None:
            q = self._quartz
            bounds = q.CGDisplayBounds(q.CGMainDisplayID())
            return int(bounds.origin.x), int(bounds.origin.y), int(bounds.size.width), int(bounds.size.height)
        try:
            out = subprocess.run(
                ["osascript", "-e", 'tell application "Finder" to get bounds of window of desktop'],
                capture_output=True, text=True, timeout=5, check=True,
            ).stdout.strip()
            parts = [int(p.strip()) for p in out.split(",")]
            return parts[0], parts[1], parts[2] - parts[0], parts[3] - parts[1]
        except Exception:
            return 0, 0, 1440, 900

    def get_cursor_position(self) -> tuple[int, int]:
        if self._quartz is not None:
            q = self._quartz
            loc = q.CGEventGetLocation(q.CGEventCreate(None))
            return int(loc.x), int(loc.y)
        return 0, 0

    def capture(
        self,
        region: tuple[int, int, int, int] | None = None,
        window_id: int = 0,
        max_dimension: int = 1600,
    ) -> CaptureResult:
        ox, oy = 0, 0
        if self._has_mss and not window_id:
            import io
            import mss
            from PIL import Image

            vx, vy, vw, vh = self.get_screen_bounds()
            rx, ry, rw, rh = region if region and region[2] > 0 and region[3] > 0 else (vx, vy, vw, vh)
            ox, oy = int(rx), int(ry)
            with mss.mss() as sct:
                shot = sct.grab({"left": ox, "top": oy, "width": int(rw), "height": int(rh)})
                img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                png = buf.getvalue()
        else:
            fd, tmp_path = tempfile.mkstemp(suffix=".png")
            os.close(fd)
            try:
                cmd = ["screencapture", "-x"]
                if window_id:
                    cmd += ["-l", str(int(window_id))]
                elif region and region[2] > 0 and region[3] > 0:
                    ox, oy = int(region[0]), int(region[1])
                    cmd += ["-R", f"{ox},{oy},{int(region[2])},{int(region[3])}"]
                cmd.append(tmp_path)
                subprocess.run(cmd, check=True, timeout=20, capture_output=True)
                png = Path(tmp_path).read_bytes()
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        out_png, out_w, out_h, orig_w, orig_h = downscale_png(png, max_dimension=max_dimension)
        return CaptureResult(
            png_bytes=out_png, width=out_w, height=out_h,
            origin_x=ox, origin_y=oy, source_width=orig_w, source_height=orig_h,
        )

    # ------------------------------------------------------------------ windows & apps
    def list_windows(self, pid: int = 0) -> list[WindowInfo]:
        if self._quartz is None:
            return []
        q = self._quartz
        ghost_owners = {
            "Window Server", "Dock", "Control Center", "Notification Center",
            "WindowManager", "Spotlight", "SystemUIServer", "Wallpaper", "screencaptureui",
        }
        opts = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
        raw = q.CGWindowListCopyWindowInfo(opts, q.kCGNullWindowID) or []
        out: list[WindowInfo] = []
        total = len(raw)
        first_normal_seen = False
        for i, item in enumerate(raw):
            layer = int(item.get("kCGWindowLayer") or 0)
            if layer != 0:
                continue
            wpid = int(item.get("kCGWindowOwnerPID") or 0)
            if pid and wpid != int(pid):
                continue
            title = str(item.get("kCGWindowName") or "").strip()
            owner = str(item.get("kCGWindowOwnerName") or "").strip()
            if owner in ghost_owners or (not title and not owner):
                continue
            b = item.get("kCGWindowBounds") or {}
            w, h = int(b.get("Width") or 0), int(b.get("Height") or 0)
            if w <= 1 or h <= 1:
                continue
            is_fg = not first_normal_seen
            first_normal_seen = True
            out.append(
                WindowInfo(
                    window_id=int(item.get("kCGWindowNumber") or 0),
                    pid=wpid,
                    title=title or owner,
                    app_name=owner,
                    is_on_screen=True,
                    is_minimized=False,
                    is_foreground=is_fg,
                    z_index=total - i,
                    x=int(b.get("X") or 0),
                    y=int(b.get("Y") or 0),
                    width=w,
                    height=h,
                )
            )
        return out

    def list_apps(self) -> list[dict[str, Any]]:
        seen: dict[int, dict[str, Any]] = {}
        for w in self.list_windows():
            if w.pid not in seen:
                seen[w.pid] = {"pid": w.pid, "name": w.app_name or w.title, "title": w.title, "window_id": w.window_id}
        return list(seen.values())

    def launch_app(
        self,
        name: str = "",
        urls: list[str] | None = None,
        arguments: list[str] | None = None,
    ) -> dict[str, Any]:
        target = str(name or "").strip()
        url_list = [str(u) for u in (urls or [])]
        args = [str(a) for a in (arguments or [])]
        cmd = ["open"]
        if target and url_list:
            app = resolve_app(target, system="Darwin")
            cmd += ["-a", app, *url_list]
        elif target:
            cmd += ["-a", resolve_app(target, system="Darwin")]
        elif url_list:
            cmd += url_list
        else:
            raise ValueError("Provide an app name, path, or URL")
        if args:
            cmd += ["--args", *args]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "launched": " ".join(cmd)}

    def focus_window(self, window_id: int = 0, title: str = "", pid: int = 0) -> WindowInfo:
        win = self.resolve_window(window_id=window_id, title=title, pid=pid)
        if not win:
            raise ValueError(f"Window not found (window_id={window_id}, title={title!r}, pid={pid})")
        # Never disturb input focus when the target window is already frontmost.
        if win.is_foreground:
            return win
        script = f'tell application "System Events" to set frontmost of (first process whose unix id is {win.pid}) to true'
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
        time.sleep(0.15)
        return self.resolve_window(window_id=win.window_id) or win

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
        win = self.resolve_window(window_id=window_id, title=title, pid=pid)
        if not win:
            raise ValueError(f"Window not found (window_id={window_id}, title={title!r}, pid={pid})")
        st = state.strip().lower()
        if st == "maximize":
            _vx, _vy, vw, vh = self.get_screen_bounds()
            x, y, width, height = 0, 25, vw, vh - 25
        elif st == "minimize":
            script = f'tell application "System Events" to tell (first process whose unix id is {win.pid}) to set value of attribute "AXMinimized" of window 1 to true'
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
            return self.resolve_window(window_id=win.window_id) or win
        elif st in {"restore", "normal"}:
            script = f'tell application "System Events" to tell (first process whose unix id is {win.pid}) to set value of attribute "AXMinimized" of window 1 to false'
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
        if any(v is not None for v in (x, y, width, height)):
            nx = int(win.x if x is None else x)
            ny = int(win.y if y is None else y)
            nw = int(win.width if width is None else width)
            nh = int(win.height if height is None else height)
            script = (
                f'tell application "System Events" to tell (first process whose unix id is {win.pid}) to '
                f'tell window 1 to set {{position, size}} to {{{{{nx}, {ny}}}, {{{nw}, {nh}}}}}'
            )
            subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
        return self.resolve_window(window_id=win.window_id) or win

    def kill_app(self, pid: int = 0, name: str = "") -> dict[str, Any]:
        if pid:
            r = subprocess.run(["kill", "-9", str(int(pid))], capture_output=True, text=True, timeout=10)
            return {"ok": r.returncode == 0, "pid": pid, "output": (r.stdout + r.stderr).strip()}
        if name:
            r = subprocess.run(["pkill", "-f", name], capture_output=True, text=True, timeout=10)
            return {"ok": r.returncode == 0, "name": name, "output": (r.stdout + r.stderr).strip()}
        raise ValueError("Provide pid or name")

    @staticmethod
    def _ax_bounds(AS: Any, el: Any) -> tuple[int, int, int, int]:
        """Extract ``(x, y, width, height)`` from a macOS AXUIElement (best-effort)."""
        try:
            ep, pos_val = AS.AXUIElementCopyAttributeValue(el, "AXPosition", None)
            es, size_val = AS.AXUIElementCopyAttributeValue(el, "AXSize", None)
            if ep != 0 or es != 0 or pos_val is None or size_val is None:
                return 0, 0, 0, 0
            ok_p, pt = AS.AXValueGetValue(pos_val, AS.kAXValueCGPointType, None)
            ok_s, sz = AS.AXValueGetValue(size_val, AS.kAXValueCGSizeType, None)
            if not ok_p or not ok_s:
                return 0, 0, 0, 0
            return int(pt.x), int(pt.y), int(sz.width), int(sz.height)
        except Exception:
            return 0, 0, 0, 0

    def get_focused_element(self, window_id: int = 0) -> dict[str, Any] | None:
        """Fast readout of the currently focused macOS AXUIElement (best-effort)."""
        try:
            import ApplicationServices as AS  # type: ignore[import-not-found]

            sys_el = AS.AXUIElementCreateSystemWide()
            err, focused = AS.AXUIElementCopyAttributeValue(sys_el, "AXFocusedUIElement", None)
            if err != 0 or focused is None:
                return None

            def _attr(name: str, default: Any = "") -> Any:
                e, v = AS.AXUIElementCopyAttributeValue(focused, name, None)
                return v if e == 0 and v is not None else default

            role = str(_attr("AXRole", "")).removeprefix("AX")
            title = str(_attr("AXTitle", "") or _attr("AXDescription", ""))
            val = str(_attr("AXValue", ""))
            bx, by, bw, bh = self._ax_bounds(AS, focused)
            return {"role": role, "name": title, "value": val, "bounds": {"x": bx, "y": by, "width": bw, "height": bh}}
        except Exception:
            return None

    # ------------------------------------------------------------------ Accessibility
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
        win = self.resolve_window(window_id=window_id, title=title, pid=pid)
        if not win:
            return None, [], True
        try:
            import ApplicationServices as AS  # type: ignore[import-not-found]
            from ApplicationServices import (  # type: ignore[import-not-found]
                AXUIElementCopyAttributeValue,
                AXUIElementCreateApplication,
            )
        except ImportError:
            return win, [], True

        elems: list[UIElement] = []
        q_terms = [t.strip().lower() for t in (query or "").split("|") if t.strip()]
        deadline = time.monotonic() + max(1.0, float(timeout_ms) / 1000.0)

        def attr(el, name):
            err, val = AXUIElementCopyAttributeValue(el, name, None)
            return val if err == 0 else None

        self.more = False

        def walk(el, depth: int) -> None:
            if len(elems) >= max_elements or depth > (max_depth or 200) or time.monotonic() > deadline:
                self.more = True
                return
            role = str(attr(el, "AXRole") or "AXUnknown")
            name = str(attr(el, "AXTitle") or attr(el, "AXDescription") or "")
            value = str(attr(el, "AXValue") or "")
            if not q_terms or any(t in f"{role} {name} {value}".lower() for t in q_terms):
                bx, by, bw, bh = self._ax_bounds(AS, el)
                elems.append(
                    UIElement(
                        element_index=len(elems) + 1,
                        role=role.removeprefix("AX"),
                        name=name,
                        value=value,
                        depth=depth,
                        x=bx,
                        y=by,
                        width=bw,
                        height=bh,
                    )
                )
            for child in attr(el, "AXChildren") or []:
                walk(child, depth + 1)

        app_ref = AXUIElementCreateApplication(win.pid)
        walk(app_ref, 0)
        return win, elems, len(elems) <= 2

    # ------------------------------------------------------------------ input
    def _need_quartz(self):
        if self._quartz is None:
            raise RuntimeError("Install pyobjc-framework-Quartz on macOS for Quartz CGEvent input (or install cliclick).")
        return self._quartz

    def move_mouse(self, x: int, y: int) -> None:
        if self._quartz is not None:
            q = self._quartz
            ev = q.CGEventCreateMouseEvent(None, q.kCGEventMouseMoved, (float(x), float(y)), q.kCGMouseButtonLeft)
            q.CGEventPost(q.kCGHIDEventTap, ev)
        elif self._cliclick:
            subprocess.run([self._cliclick, f"m:{int(x)},{int(y)}"], check=True, timeout=5)
        else:
            self._need_quartz()

    def mouse_down(self, button: str = "left") -> None:
        q = self._need_quartz()
        x, y = self.get_cursor_position()
        ev_type, btn = {
            "left": (q.kCGEventLeftMouseDown, q.kCGMouseButtonLeft),
            "right": (q.kCGEventRightMouseDown, q.kCGMouseButtonRight),
            "middle": (q.kCGEventOtherMouseDown, q.kCGMouseButtonCenter),
        }[button]
        ev = q.CGEventCreateMouseEvent(None, ev_type, (float(x), float(y)), btn)
        q.CGEventPost(q.kCGHIDEventTap, ev)

    def mouse_up(self, button: str = "left") -> None:
        q = self._need_quartz()
        x, y = self.get_cursor_position()
        ev_type, btn = {
            "left": (q.kCGEventLeftMouseUp, q.kCGMouseButtonLeft),
            "right": (q.kCGEventRightMouseUp, q.kCGMouseButtonRight),
            "middle": (q.kCGEventOtherMouseUp, q.kCGMouseButtonCenter),
        }[button]
        ev = q.CGEventCreateMouseEvent(None, ev_type, (float(x), float(y)), btn)
        q.CGEventPost(q.kCGHIDEventTap, ev)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        self.check_failsafe()
        if self._quartz is None and self._cliclick:
            op = {"left": "c", "right": "rc"}.get(button, "c")
            if clicks == 2 and button == "left":
                op = "dc"
            subprocess.run([self._cliclick, f"{op}:{int(x)},{int(y)}"], check=True, timeout=5)
            return
        self.move_mouse(x, y)
        time.sleep(0.04)
        for _ in range(max(1, min(int(clicks), 3))):
            self.mouse_down(button)
            time.sleep(0.03)
            self.mouse_up(button)
            time.sleep(0.05)

    def scroll(self, amount: int = 3, x: int | None = None, y: int | None = None, horizontal: int = 0) -> None:
        q = self._need_quartz()
        if x is not None and y is not None:
            self.move_mouse(x, y)
        ev = q.CGEventCreateScrollWheelEvent(None, q.kCGScrollEventUnitLine, 2, -int(amount), int(horizontal))
        q.CGEventPost(q.kCGHIDEventTap, ev)

    def type_text(self, text: str) -> None:
        if self._quartz is not None:
            q = self._quartz
            for ch in str(text):
                ev_down = q.CGEventCreateKeyboardEvent(None, 0, True)
                q.CGEventKeyboardSetUnicodeString(ev_down, len(ch), ch)
                q.CGEventPost(q.kCGHIDEventTap, ev_down)
                ev_up = q.CGEventCreateKeyboardEvent(None, 0, False)
                q.CGEventKeyboardSetUnicodeString(ev_up, len(ch), ch)
                q.CGEventPost(q.kCGHIDEventTap, ev_up)
                time.sleep(0.005)
        elif self._cliclick:
            subprocess.run([self._cliclick, f"t:{text}"], check=True, timeout=15)
        else:
            escaped = str(text).replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(["osascript", "-e", f'tell application "System Events" to keystroke "{escaped}"'], check=True)

    def press_key(self, key: str, modifiers: list[str] | None = None) -> None:
        self.hotkey([*(modifiers or []), key])

    def hotkey(self, keys: list[str]) -> None:
        parsed = parse_hotkey(keys)
        q = self._need_quartz()
        codes = [MAC_KEYCODE[normalize_key(k)] for k in parsed if normalize_key(k) in MAC_KEYCODE]
        if len(codes) != len(parsed):
            raise ValueError(f"Unsupported macOS key(s): {parsed}")
        for code in codes:
            q.CGEventPost(q.kCGHIDEventTap, q.CGEventCreateKeyboardEvent(None, code, True))
            time.sleep(0.015)
        for code in reversed(codes):
            q.CGEventPost(q.kCGHIDEventTap, q.CGEventCreateKeyboardEvent(None, code, False))
            time.sleep(0.015)

    # ------------------------------------------------------------------ clipboard
    def clipboard_read(self) -> dict[str, Any]:
        out = subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=5)
        return {"ok": True, "text": out.stdout, "has_image": False}

    def clipboard_write(self, text: str) -> None:
        subprocess.run(["pbcopy"], input=str(text), text=True, check=True, timeout=5)

    def clipboard_write_image(self, png_bytes: bytes) -> None:
        fd, tmp_path = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            Path(tmp_path).write_bytes(png_bytes)
            subprocess.run(
                ["osascript", "-e", f'set the clipboard to (read (POSIX file "{tmp_path}") as «class PNGf»)'],
                check=True, timeout=10,
            )
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
