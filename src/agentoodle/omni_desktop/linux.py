"""Linux DesktopDriver supporting both X11 (XTest/xdotool/wmctrl/xclip) and Wayland (evdev/ydotool/wtype/grim/wl-clipboard)."""
from __future__ import annotations

import os
import re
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
from agentoodle.omni_desktop.keys import EVDEV_KEY_NAME, X11_KEYSYM, XDOTOOL_MOD, normalize_key, parse_hotkey


def detect_session() -> str:
    xdg = os.environ.get("XDG_SESSION_TYPE", "").strip().lower()
    if xdg in {"wayland", "x11"}:
        return xdg
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "headless"


class LinuxDriver(DesktopDriver):
    platform_name = "Linux"

    def __init__(self) -> None:
        super().__init__()
        self.session = detect_session()
        self._xdotool = shutil.which("xdotool")
        self._wmctrl = shutil.which("wmctrl")
        self._xclip = shutil.which("xclip")
        self._xsel = shutil.which("xsel")
        self._ydotool = shutil.which("ydotool")
        self._wtype = shutil.which("wtype")
        self._grim = shutil.which("grim")
        self._wl_copy = shutil.which("wl-copy")
        self._wl_paste = shutil.which("wl-paste")
        self._gnome_shot = shutil.which("gnome-screenshot")
        self._import = shutil.which("import")
        self._has_mss = False
        try:
            import mss  # noqa: F401

            self._has_mss = True
        except ImportError:
            pass
        self._xdisplay = None
        self._uinput = None
        if self.session == "x11":
            try:
                from Xlib import display as xdisplay  # type: ignore[import-not-found]

                self._xdisplay = xdisplay.Display()
            except Exception:
                self._xdisplay = None

    def info(self) -> dict[str, Any]:
        base = super().info()
        if self.session == "wayland":
            inp = "evdev.UInput" if self._uinput else ("ydotool" if self._ydotool else ("wtype" if self._wtype else "unavailable"))
            cap = "grim" if self._grim else ("mss" if self._has_mss else "gnome-screenshot/import")
        else:
            inp = "Xlib XTest" if self._xdisplay else ("xdotool" if self._xdotool else "unavailable")
            cap = "mss" if self._has_mss else ("gnome-screenshot/import" if (self._gnome_shot or self._import) else "unavailable")
        base.update({
            "session": self.session,
            "input_backend": inp,
            "capture_backend": cap,
            "a11y_backend": "AT-SPI (pyatspi)",
        })
        return base

    # ------------------------------------------------------------------ screen & capture
    def get_screen_bounds(self) -> tuple[int, int, int, int]:
        if self._has_mss:
            import mss

            with mss.mss() as sct:
                m = sct.monitors[0]
                return int(m["left"]), int(m["top"]), int(m["width"]), int(m["height"])
        if self._xdisplay is not None:
            s = self._xdisplay.screen()
            return 0, 0, int(s.width_in_pixels), int(s.height_in_pixels)
        if shutil.which("xrandr"):
            try:
                out = subprocess.run(["xrandr", "--current"], capture_output=True, text=True, timeout=5).stdout
                m = re.search(r"current\s+(\d+)\s*x\s*(\d+)", out)
                if m:
                    return 0, 0, int(m.group(1)), int(m.group(2))
            except Exception:
                pass
        return 0, 0, 1920, 1080

    def get_cursor_position(self) -> tuple[int, int]:
        if self._xdisplay is not None:
            ptr = self._xdisplay.screen().root.query_pointer()
            return int(ptr.root_x), int(ptr.root_y)
        if self._xdotool:
            try:
                out = subprocess.run([self._xdotool, "getmouselocation", "--shell"], capture_output=True, text=True, timeout=5).stdout
                kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
                return int(kv.get("X", 0)), int(kv.get("Y", 0))
            except Exception:
                pass
        return 0, 0

    def capture(
        self,
        region: tuple[int, int, int, int] | None = None,
        window_id: int = 0,
        max_dimension: int = 1600,
    ) -> CaptureResult:
        ox, oy = 0, 0
        if window_id and not region:
            win = self.resolve_window(window_id=window_id)
            if win and win.width > 0 and win.height > 0:
                region = (win.x, win.y, win.width, win.height)
        if self._has_mss and self.session != "wayland":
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
                if self.session == "wayland" and self._grim:
                    cmd = [self._grim]
                    if region and region[2] > 0 and region[3] > 0:
                        ox, oy = int(region[0]), int(region[1])
                        cmd += ["-g", f"{ox},{oy} {int(region[2])}x{int(region[3])}"]
                    cmd.append(tmp_path)
                elif self._gnome_shot and not region:
                    cmd = [self._gnome_shot, "-f", tmp_path]
                elif self._import:
                    cmd = [self._import, "-window", "root"]
                    if region and region[2] > 0 and region[3] > 0:
                        ox, oy = int(region[0]), int(region[1])
                        cmd += ["-crop", f"{int(region[2])}x{int(region[3])}+{ox}+{oy}"]
                    cmd.append(tmp_path)
                else:
                    raise RuntimeError("No Linux screenshot backend available (install mss, grim, gnome-screenshot, or imagemagick).")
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
    def _active_window_id(self) -> int:
        if self._xdotool:
            try:
                raw = subprocess.run([self._xdotool, "getactivewindow"], capture_output=True, text=True, timeout=2).stdout.strip()
                if raw.isdigit():
                    return int(raw)
            except Exception:
                pass
        if shutil.which("xprop"):
            try:
                raw = subprocess.run(["xprop", "-root", "_NET_ACTIVE_WINDOW"], capture_output=True, text=True, timeout=2).stdout
                for tok in raw.split():
                    if tok.startswith("0x"):
                        val = int(tok.rstrip(","), 16)
                        if val > 0:
                            return val
            except Exception:
                pass
        return 0

    def list_windows(self, pid: int = 0) -> list[WindowInfo]:
        ghost_titles = {
            "gnome-shell", "plasmashell", "xfce4-panel", "desktop_window",
            "Desktop", "mutter guard window", "kwin", "ibus-x11",
        }
        active_wid = self._active_window_id()
        out: list[WindowInfo] = []
        if self._wmctrl:
            try:
                raw = subprocess.run([self._wmctrl, "-lpG"], capture_output=True, text=True, timeout=5).stdout
                for i, line in enumerate(raw.splitlines()):
                    parts = line.split(None, 8)
                    if len(parts) < 9:
                        continue
                    wid = int(parts[0], 16)
                    wpid = int(parts[2])
                    if pid and wpid != int(pid):
                        continue
                    x, y, w, h = int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6])
                    title = parts[8].strip()
                    if not title or title in ghost_titles or w <= 1 or h <= 1:
                        continue
                    out.append(
                        WindowInfo(
                            window_id=wid,
                            pid=wpid,
                            title=title,
                            app_name=title,
                            is_foreground=(active_wid != 0 and wid == active_wid),
                            x=x,
                            y=y,
                            width=w,
                            height=h,
                            z_index=i + 1,
                        )
                    )
                return out
            except Exception:
                pass
        if self._xdotool:
            try:
                ids = subprocess.run([self._xdotool, "search", "--onlyvisible", "--name", "."], capture_output=True, text=True, timeout=5).stdout.split()
                for i, raw_id in enumerate(ids):
                    wid = int(raw_id)
                    title = subprocess.run([self._xdotool, "getwindowname", raw_id], capture_output=True, text=True, timeout=3).stdout.strip()
                    if not title or title in ghost_titles:
                        continue
                    wpid_s = subprocess.run([self._xdotool, "getwindowpid", raw_id], capture_output=True, text=True, timeout=3).stdout.strip()
                    wpid = int(wpid_s) if wpid_s.isdigit() else 0
                    if pid and wpid != int(pid):
                        continue
                    gx = gy = gw = gh = 0
                    try:
                        geo = subprocess.run([self._xdotool, "getwindowgeometry", "--shell", raw_id], capture_output=True, text=True, timeout=2).stdout
                        kv = dict(line.split("=", 1) for line in geo.splitlines() if "=" in line)
                        gx = int(kv.get("X", 0))
                        gy = int(kv.get("Y", 0))
                        gw = int(kv.get("WIDTH", 0))
                        gh = int(kv.get("HEIGHT", 0))
                    except Exception:
                        pass
                    out.append(
                        WindowInfo(
                            window_id=wid,
                            pid=wpid,
                            title=title,
                            app_name=title,
                            is_foreground=(active_wid != 0 and wid == active_wid),
                            x=gx,
                            y=gy,
                            width=gw,
                            height=gh,
                            z_index=i + 1,
                        )
                    )
            except Exception:
                pass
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
        if target:
            cmd = [resolve_app(target, system="Linux"), *url_list, *args]
        elif url_list:
            cmd = ["xdg-open", url_list[0]]
        else:
            raise ValueError("Provide an app name, path, or URL")
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return {"ok": True, "launched": " ".join(cmd), "pid": proc.pid}

    def focus_window(self, window_id: int = 0, title: str = "", pid: int = 0) -> WindowInfo:
        win = self.resolve_window(window_id=window_id, title=title, pid=pid)
        if not win:
            raise ValueError(f"Window not found (window_id={window_id}, title={title!r}, pid={pid})")
        # Never disturb input focus if this window is already active.
        if self._active_window_id() == int(win.window_id):
            return win
        if self._xdotool:
            subprocess.run([self._xdotool, "windowactivate", "--sync", str(win.window_id)], capture_output=True, timeout=5)
        elif self._wmctrl:
            subprocess.run([self._wmctrl, "-i", "-a", hex(win.window_id)], capture_output=True, timeout=5)
        time.sleep(0.1)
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
        if st == "minimize" and self._xdotool:
            subprocess.run([self._xdotool, "windowminimize", str(win.window_id)], capture_output=True, timeout=5)
            return self.resolve_window(window_id=win.window_id) or win
        if self._wmctrl:
            if st == "maximize":
                subprocess.run([self._wmctrl, "-i", "-r", hex(win.window_id), "-b", "add,maximized_vert,maximized_horz"], capture_output=True, timeout=5)
            elif st in {"restore", "normal"}:
                subprocess.run([self._wmctrl, "-i", "-r", hex(win.window_id), "-b", "remove,maximized_vert,maximized_horz"], capture_output=True, timeout=5)
            if any(v is not None for v in (x, y, width, height)):
                nx = -1 if x is None else int(x)
                ny = -1 if y is None else int(y)
                nw = -1 if width is None else int(width)
                nh = -1 if height is None else int(height)
                subprocess.run([self._wmctrl, "-i", "-r", hex(win.window_id), "-e", f"0,{nx},{ny},{nw},{nh}"], capture_output=True, timeout=5)
        elif self._xdotool:
            if st in {"restore", "normal"}:
                subprocess.run([self._xdotool, "windowmap", str(win.window_id)], capture_output=True, timeout=5)
                subprocess.run([self._xdotool, "windowactivate", "--sync", str(win.window_id)], capture_output=True, timeout=5)
            if x is not None or y is not None:
                subprocess.run([self._xdotool, "windowmove", str(win.window_id), str(win.x if x is None else int(x)), str(win.y if y is None else int(y))], capture_output=True, timeout=5)
            if width is not None or height is not None:
                subprocess.run([self._xdotool, "windowsize", str(win.window_id), str(win.width if width is None else int(width)), str(win.height if height is None else int(height))], capture_output=True, timeout=5)
        return self.resolve_window(window_id=win.window_id) or win

    def kill_app(self, pid: int = 0, name: str = "") -> dict[str, Any]:
        if pid:
            r = subprocess.run(["kill", "-9", str(int(pid))], capture_output=True, text=True, timeout=10)
            return {"ok": r.returncode == 0, "pid": pid, "output": (r.stdout + r.stderr).strip()}
        if name:
            r = subprocess.run(["pkill", "-f", name], capture_output=True, text=True, timeout=10)
            return {"ok": r.returncode == 0, "name": name, "output": (r.stdout + r.stderr).strip()}
        raise ValueError("Provide pid or name")

    def get_focused_element(self, window_id: int = 0) -> dict[str, Any] | None:
        """Fast best-effort lookup of the focused AT-SPI2 control on Ubuntu/Linux."""
        try:
            import pyatspi  # type: ignore[import-not-found]

            desktop = pyatspi.Registry.getDesktop(0)
            for app in desktop:
                if app is None:
                    continue
                for win in app:
                    if win is None:
                        continue
                    try:
                        state = win.getState()
                        if not state.contains(pyatspi.STATE_ACTIVE):
                            continue
                    except Exception:
                        continue
                    stack = [win]
                    seen = 0
                    while stack and seen < 400:
                        node = stack.pop()
                        seen += 1
                        try:
                            st = node.getState()
                            if st.contains(pyatspi.STATE_FOCUSED):
                                val = ""
                                try:
                                    val = str(node.queryValue().currentValue)
                                except Exception:
                                    pass
                                try:
                                    ext = node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
                                    bounds = {"x": int(ext.x), "y": int(ext.y), "width": int(ext.width), "height": int(ext.height)}
                                except Exception:
                                    bounds = {"x": 0, "y": 0, "width": 0, "height": 0}
                                return {
                                    "role": str(node.getRoleName() or ""),
                                    "name": str(node.name or ""),
                                    "value": val,
                                    "bounds": bounds,
                                }
                            for i in range(node.childCount):
                                stack.append(node.getChildAtIndex(i))
                        except Exception:
                            continue
            return None
        except Exception:
            return None

    # ------------------------------------------------------------------ AT-SPI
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
        try:
            import pyatspi  # type: ignore[import-not-found]
        except ImportError:
            return win, [], True
        desktop = pyatspi.Registry.getDesktop(0)
        elems: list[UIElement] = []
        q_terms = [t.strip().lower() for t in (query or "").split("|") if t.strip()]
        deadline = time.monotonic() + max(1.0, float(timeout_ms) / 1000.0)

        self.more = False

        def walk(node, depth: int) -> None:
            if len(elems) >= max_elements or depth > (max_depth or 200) or time.monotonic() > deadline:
                self.more = True
                return
            if node is None:
                return
            try:
                role = node.getRoleName()
                name = node.name or ""
                if not q_terms or any(t in f"{role} {name}".lower() for t in q_terms):
                    bx = by = bw = bh = 0
                    try:
                        ext = node.queryComponent().getExtents(pyatspi.DESKTOP_COORDS)
                        bx, by, bw, bh = int(ext.x), int(ext.y), int(ext.width), int(ext.height)
                    except Exception:
                        pass
                    elems.append(
                        UIElement(
                            element_index=len(elems) + 1,
                            role=role,
                            name=name,
                            depth=depth,
                            x=bx,
                            y=by,
                            width=bw,
                            height=bh,
                        )
                    )
                for child in node:
                    walk(child, depth + 1)
            except Exception:
                return

        for app in desktop:
            if win and app.name and app.name.lower() not in win.title.lower():
                continue
            walk(app, 0)
        return win, elems, len(elems) <= 2

    # ------------------------------------------------------------------ input
    def _ensure_uinput(self):
        if self._uinput is None:
            from evdev import UInput, ecodes  # type: ignore[import-not-found]

            cap = {
                ecodes.EV_KEY: [c for name, c in ecodes.keys.items() if isinstance(c, int) and name.startswith(("KEY_", "BTN_"))],
                ecodes.EV_REL: [ecodes.REL_X, ecodes.REL_Y, ecodes.REL_WHEEL, ecodes.REL_HWHEEL],
            }
            self._uinput = UInput(cap, name="agentoodle-omni-desktop")
        return self._uinput

    def move_mouse(self, x: int, y: int) -> None:
        if self._xdisplay is not None:
            from Xlib.ext import xtest  # type: ignore[import-not-found]

            xtest.fake_input(self._xdisplay, 6, x=int(x), y=int(y))  # MotionNotify=6
            self._xdisplay.sync()
        elif self._xdotool and self.session != "wayland":
            subprocess.run([self._xdotool, "mousemove", str(int(x)), str(int(y))], check=True, timeout=5)
        elif self._ydotool:
            subprocess.run([self._ydotool, "mousemove", "--absolute", "-x", str(int(x)), "-y", str(int(y))], check=True, timeout=5)
        else:
            raise RuntimeError("No mouse backend available (install python-xlib/xdotool for X11 or ydotool for Wayland).")

    def mouse_down(self, button: str = "left") -> None:
        btn_num = {"left": 1, "middle": 2, "right": 3}[button]
        if self._xdisplay is not None:
            from Xlib.ext import xtest  # type: ignore[import-not-found]

            xtest.fake_input(self._xdisplay, 4, btn_num)  # ButtonPress=4
            self._xdisplay.sync()
        elif self._xdotool and self.session != "wayland":
            subprocess.run([self._xdotool, "mousedown", str(btn_num)], check=True, timeout=5)
        elif self._ydotool:
            code = {"left": "0x40", "right": "0x41", "middle": "0x42"}[button]
            subprocess.run([self._ydotool, "click", code], check=True, timeout=5)

    def mouse_up(self, button: str = "left") -> None:
        btn_num = {"left": 1, "middle": 2, "right": 3}[button]
        if self._xdisplay is not None:
            from Xlib.ext import xtest  # type: ignore[import-not-found]

            xtest.fake_input(self._xdisplay, 5, btn_num)  # ButtonRelease=5
            self._xdisplay.sync()
        elif self._xdotool and self.session != "wayland":
            subprocess.run([self._xdotool, "mouseup", str(btn_num)], check=True, timeout=5)
        elif self._ydotool:
            code = {"left": "0x80", "right": "0x81", "middle": "0x82"}[button]
            subprocess.run([self._ydotool, "click", code], check=True, timeout=5)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        self.check_failsafe()
        self.move_mouse(x, y)
        time.sleep(0.04)
        for _ in range(max(1, min(int(clicks), 3))):
            self.mouse_down(button)
            time.sleep(0.03)
            self.mouse_up(button)
            time.sleep(0.05)

    def scroll(self, amount: int = 3, x: int | None = None, y: int | None = None, horizontal: int = 0) -> None:
        if x is not None and y is not None:
            self.move_mouse(x, y)
        if self._xdisplay is not None and self.session != "wayland" and (amount or horizontal):
            from Xlib.ext import xtest  # type: ignore[import-not-found]

            if amount:
                btn = 5 if amount > 0 else 4
                for _ in range(abs(int(amount))):
                    xtest.fake_input(self._xdisplay, 4, btn)
                    xtest.fake_input(self._xdisplay, 5, btn)
            if horizontal:
                hbtn = 7 if horizontal > 0 else 6
                for _ in range(abs(int(horizontal))):
                    xtest.fake_input(self._xdisplay, 4, hbtn)
                    xtest.fake_input(self._xdisplay, 5, hbtn)
            self._xdisplay.sync()
        elif self._xdotool and self.session != "wayland" and (amount or horizontal):
            if amount:
                btn = "5" if amount > 0 else "4"
                subprocess.run([self._xdotool, "click", "--repeat", str(abs(int(amount))), btn], check=True, timeout=5)
            if horizontal:
                hbtn = "7" if horizontal > 0 else "6"
                subprocess.run([self._xdotool, "click", "--repeat", str(abs(int(horizontal))), hbtn], check=True, timeout=5)
        elif self._ydotool and (amount or horizontal):
            subprocess.run([self._ydotool, "mousemove", "--wheel", "-x", str(int(horizontal)), "-y", str(-int(amount))], check=True, timeout=5)

    def type_text(self, text: str) -> None:
        if self.session == "wayland" and self._wtype:
            subprocess.run([self._wtype, str(text)], check=True, timeout=15)
        elif self._xdotool and self.session != "wayland":
            subprocess.run([self._xdotool, "type", "--delay", "8", str(text)], check=True, timeout=20)
        elif self._ydotool:
            subprocess.run([self._ydotool, "type", str(text)], check=True, timeout=20)
        else:
            raise RuntimeError("No Linux typing backend available (install xdotool for X11 or wtype/ydotool for Wayland).")

    def press_key(self, key: str, modifiers: list[str] | None = None) -> None:
        self.hotkey([*(modifiers or []), key])

    def hotkey(self, keys: list[str]) -> None:
        parsed = parse_hotkey(keys)
        if self._xdisplay is not None:
            from Xlib import XK  # type: ignore[import-not-found]
            from Xlib.ext import xtest  # type: ignore[import-not-found]

            codes = []
            for k in parsed:
                sym = XK.string_to_keysym(X11_KEYSYM.get(k, k))
                codes.append(self._xdisplay.keysym_to_keycode(sym))
            for c in codes:
                xtest.fake_input(self._xdisplay, 2, c)  # KeyPress=2
            for c in reversed(codes):
                xtest.fake_input(self._xdisplay, 3, c)  # KeyRelease=3
            self._xdisplay.sync()
        elif self._xdotool and self.session != "wayland":
            combo = "+".join(XDOTOOL_MOD.get(k, k) for k in parsed)
            subprocess.run([self._xdotool, "key", combo], check=True, timeout=5)
        elif self._ydotool:
            from evdev import ecodes  # type: ignore[import-not-found]

            ui = self._ensure_uinput()
            ev_codes = []
            for k in parsed:
                name = EVDEV_KEY_NAME.get(k, f"KEY_{k.upper()}")
                ev_codes.append(getattr(ecodes, name))
            for c in ev_codes:
                ui.write(ecodes.EV_KEY, c, 1)
            ui.syn()
            for c in reversed(ev_codes):
                ui.write(ecodes.EV_KEY, c, 0)
            ui.syn()
        else:
            raise RuntimeError("No Linux hotkey backend available (install xdotool/python-xlib or ydotool+evdev).")

    # ------------------------------------------------------------------ clipboard
    def clipboard_read(self) -> dict[str, Any]:
        if self.session == "wayland" and self._wl_paste:
            r = subprocess.run([self._wl_paste, "--no-newline"], capture_output=True, text=True, timeout=5)
            return {"ok": True, "text": r.stdout, "has_image": False}
        if self._xclip:
            r = subprocess.run([self._xclip, "-selection", "clipboard", "-o"], capture_output=True, text=True, timeout=5)
            return {"ok": True, "text": r.stdout, "has_image": False}
        if self._xsel:
            r = subprocess.run([self._xsel, "--clipboard", "--output"], capture_output=True, text=True, timeout=5)
            return {"ok": True, "text": r.stdout, "has_image": False}
        raise RuntimeError("Install xclip/xsel (X11) or wl-clipboard (Wayland) for clipboard access.")

    def clipboard_write(self, text: str) -> None:
        if self.session == "wayland" and self._wl_copy:
            subprocess.run([self._wl_copy], input=str(text), text=True, check=True, timeout=5)
        elif self._xclip:
            subprocess.run([self._xclip, "-selection", "clipboard"], input=str(text), text=True, check=True, timeout=5)
        elif self._xsel:
            subprocess.run([self._xsel, "--clipboard", "--input"], input=str(text), text=True, check=True, timeout=5)
        else:
            raise RuntimeError("Install xclip/xsel (X11) or wl-clipboard (Wayland) for clipboard access.")

    def clipboard_write_image(self, png_bytes: bytes) -> None:
        if self.session == "wayland" and self._wl_copy:
            subprocess.run([self._wl_copy, "--type", "image/png"], input=png_bytes, check=True, timeout=10)
        elif self._xclip:
            subprocess.run([self._xclip, "-selection", "clipboard", "-t", "image/png"], input=png_bytes, check=True, timeout=10)
        else:
            raise RuntimeError("Install xclip (X11) or wl-clipboard (Wayland) for image clipboard support.")
