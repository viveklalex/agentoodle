"""Built-in computer control MCP server (official MCP Python SDK, stdio transport).

Gives agents eyes and hands on the machine the worker runs on, with no installer and no extra packages:

* ``screenshot``: the whole desktop, one window, or a region, saved as PNG in the workspace
* ``list_windows`` / ``focus_window``: what is open, and bring one to the front
* ``open_app``: an application, a file, or a URL (optionally in a named browser: chrome, edge, firefox, brave…)
* ``click`` / ``move_mouse`` / ``drag`` / ``scroll``: mouse
* ``type_text`` / ``press_keys``: keyboard (unicode text; shortcuts such as ``ctrl+s``, ``alt+tab``, ``enter``)
* ``screen_info``: screen size and cursor position

Windows uses the operating system's own APIs (user32/gdi32 through ctypes). macOS and Linux support screenshots and
opening apps/URLs with the system tools (``screencapture``/``open``, ``gnome-screenshot``/``import``/``xdg-open``);
mouse and keyboard on Linux use ``xdotool`` when it is installed. For richer control (accessibility trees, background
windows) the optional TryCua CUA Driver can still be added as another MCP server.

The worker must run in the logged-in desktop session (not as a service, not in a container). Every tool still needs
an approved grant in Agentoodle; clicks, typing, key presses and opening apps count as high-risk actions.

Run: python -m agentoodle.mcp_servers.computer --workspace ./workspace
"""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import struct
import subprocess
import sys
import time
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any

SYSTEM = platform.system()  # "Windows", "Darwin", "Linux"


# ----------------------------------------------------------------------------- PNG (no Pillow needed)
def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """Encode 8-bit RGB pixels (row-major, top-down) as PNG."""
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def bgra_to_rgb(bgra: bytes) -> bytes:
    out = bytearray(len(bgra) // 4 * 3)
    out[0::3] = bgra[2::4]
    out[1::3] = bgra[1::4]
    out[2::3] = bgra[0::4]
    return bytes(out)


def downscale_rgb(width: int, height: int, rgb: bytes, max_width: int) -> tuple[int, int, bytes]:
    """Nearest-neighbour shrink (keeps files small enough to send to chat apps)."""
    if not max_width or width <= max_width:
        return width, height, rgb
    step = width / max_width
    new_w, new_h = max_width, max(1, int(height / step))
    cols = [int(x * step) * 3 for x in range(new_w)]
    out = bytearray(new_w * new_h * 3)
    o = 0
    for y in range(new_h):
        row = int(y * step) * width * 3
        for c in cols:
            out[o:o + 3] = rgb[row + c:row + c + 3]
            o += 3
    return new_w, new_h, bytes(out)


# ----------------------------------------------------------------------------- key names
VK = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D, "shift": 0x10, "ctrl": 0x11, "control": 0x11,
    "alt": 0x12, "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20, "pageup": 0x21,
    "pagedown": 0x22, "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E, "del": 0x2E, "win": 0x5B, "windows": 0x5B, "cmd": 0x5B,
    "super": 0x5B, "menu": 0x5D, "numlock": 0x90, "scrolllock": 0x91,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
EXTENDED = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D}
XDOTOOL_KEYS = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift", "win": "super", "cmd": "super",
                "enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "tab": "Tab",
                "backspace": "BackSpace", "delete": "Delete", "del": "Delete", "space": "space", "up": "Up",
                "down": "Down", "left": "Left", "right": "Right", "home": "Home", "end": "End", "pageup": "Prior",
                "pagedown": "Next"}


def parse_combo(combo: str) -> list[str]:
    keys = [k.strip().lower() for k in str(combo).replace(" ", "").split("+") if k.strip()]
    if not keys:
        raise ValueError("Give a key or a combination such as 'ctrl+s', 'alt+tab' or 'enter'")
    unknown = [k for k in keys if k not in VK]
    if unknown:
        raise ValueError(f"Unknown key(s): {', '.join(unknown)}")
    return keys


BROWSERS = {"chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "msedge": "msedge", "microsoft edge": "msedge",
            "firefox": "firefox", "brave": "brave", "opera": "opera", "vivaldi": "vivaldi"}
MAC_BROWSERS = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "msedge": "Microsoft Edge", "firefox": "Firefox",
                "brave": "Brave Browser", "safari": "Safari", "opera": "Opera", "vivaldi": "Vivaldi"}


# ----------------------------------------------------------------------------- Windows backend
class WindowsDesktop:
    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self.ctypes, self.wt = ctypes, wintypes
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        try:  # real pixels on scaled (125%/150%) displays
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001
            try:
                self.user32.SetProcessDPIAware()
            except Exception:  # noqa: BLE001
                pass
        ULONG_PTR = ctypes.c_size_t

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _U)]

        self.MOUSEINPUT, self.KEYBDINPUT, self.INPUT = MOUSEINPUT, KEYBDINPUT, INPUT
        self.user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        self.user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        self.user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        self.user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.user32.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user32.IsIconic.argtypes = [wintypes.HWND]
        self.user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        self.user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.user32.GetDC.restype = wintypes.HDC
        self.user32.GetDC.argtypes = [wintypes.HWND]
        self.user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        self.gdi32.CreateCompatibleDC.restype = wintypes.HDC
        self.gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        self.gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        self.gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        self.gdi32.SelectObject.restype = wintypes.HGDIOBJ
        self.gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        self.gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        self.gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p,
                                         ctypes.c_void_p, wintypes.UINT]
        self.gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        self.gdi32.DeleteDC.argtypes = [wintypes.HDC]

    # screen ---------------------------------------------------------------
    def virtual_screen(self) -> tuple[int, int, int, int]:
        m = self.user32.GetSystemMetrics
        return m(76), m(77), m(78), m(79)  # x, y, width, height of all monitors

    def cursor(self) -> tuple[int, int]:
        pt = self.wt.POINT()
        self.user32.GetCursorPos(self.ctypes.byref(pt))
        return pt.x, pt.y

    def capture(self, x: int, y: int, w: int, h: int) -> bytes:
        ct = self.ctypes
        screen = self.user32.GetDC(None)
        mem = self.gdi32.CreateCompatibleDC(screen)
        bmp = self.gdi32.CreateCompatibleBitmap(screen, w, h)
        old = self.gdi32.SelectObject(mem, bmp)
        try:
            if not self.gdi32.BitBlt(mem, 0, 0, w, h, screen, x, y, 0x00CC0020 | 0x40000000):  # SRCCOPY | CAPTUREBLT
                raise OSError("Screen capture failed (is the worker running in the logged-in desktop session?)")
            header = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)  # BITMAPINFOHEADER, top-down
            info = ct.create_string_buffer(header + b"\x00" * 16)
            buf = ct.create_string_buffer(w * h * 4)
            if not self.gdi32.GetDIBits(mem, bmp, 0, h, buf, info, 0):
                raise OSError("Reading the captured pixels failed")
            return bgra_to_rgb(buf.raw)
        finally:
            self.gdi32.SelectObject(mem, old)
            self.gdi32.DeleteObject(bmp)
            self.gdi32.DeleteDC(mem)
            self.user32.ReleaseDC(None, screen)

    # windows --------------------------------------------------------------
    def windows(self) -> list[dict[str, Any]]:
        ct, wt = self.ctypes, self.wt
        found: list[dict[str, Any]] = []
        proto = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def visit(hwnd, _lparam):
            if not self.user32.IsWindowVisible(hwnd):
                return True
            n = self.user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            title = ct.create_unicode_buffer(n + 1)
            self.user32.GetWindowTextW(hwnd, title, n + 1)
            rect = wt.RECT()
            self.user32.GetWindowRect(hwnd, ct.byref(rect))
            pid = wt.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ct.byref(pid))
            if rect.right - rect.left > 1 and rect.bottom - rect.top > 1:
                found.append({"handle": int(hwnd or 0), "title": title.value, "pid": pid.value,
                              "minimized": bool(self.user32.IsIconic(hwnd)),
                              "rect": {"x": rect.left, "y": rect.top, "width": rect.right - rect.left,
                                       "height": rect.bottom - rect.top}})
            return True

        self.user32.EnumWindows(proto(visit), 0)
        return found

    def find_window(self, title: str) -> dict[str, Any]:
        wanted = title.strip().lower()
        wins = self.windows()
        match = next((w for w in wins if w["title"].lower() == wanted), None) or \
            next((w for w in wins if wanted in w["title"].lower()), None)
        if not match:
            raise ValueError(f"No open window title contains '{title}'. Use list_windows to see what is open.")
        return match

    def focus(self, title: str) -> dict[str, Any]:
        win = self.find_window(title)
        hwnd = self.wt.HWND(win["handle"])
        if self.user32.IsIconic(hwnd):
            self.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        self.key_vk(0x12, up=False)  # a key event lets this process take the foreground
        self.key_vk(0x12, up=True)
        self.user32.SetForegroundWindow(hwnd)
        time.sleep(0.2)
        return next((w for w in self.windows() if w["handle"] == win["handle"]), win)      # where it is now: a minimized one was somewhere off the screen before

    # input ------------------------------------------------------------------
    def _send(self, *inputs) -> None:
        arr = (self.INPUT * len(inputs))(*inputs)
        if self.user32.SendInput(len(inputs), arr, self.ctypes.sizeof(self.INPUT)) != len(inputs):
            raise OSError("Input was blocked (a window running as administrator, or the secure desktop, is in front)")

    def key_vk(self, vk: int, up: bool) -> None:
        flags = (0x0002 if up else 0) | (0x0001 if vk in EXTENDED else 0)
        self._send(self.INPUT(type=1, u=type(self.INPUT().u)(ki=self.KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags))))

    def mouse(self, flags: int, data: int = 0) -> None:
        self._send(self.INPUT(type=0, u=type(self.INPUT().u)(mi=self.MOUSEINPUT(dx=0, dy=0, mouseData=data & 0xFFFFFFFF,
                                                                                    dwFlags=flags))))

    def move(self, x: int, y: int) -> None:
        self.user32.SetCursorPos(int(x), int(y))

    def click(self, x: int, y: int, button: str, count: int) -> None:
        down, up = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}[button]
        self.move(x, y)
        time.sleep(0.05)
        for _ in range(count):
            self.mouse(down)
            self.mouse(up)
            time.sleep(0.06)

    def drag(self, x1: int, y1: int, x2: int, y2: int) -> None:
        self.move(x1, y1)
        self.mouse(0x2)
        steps = 12
        for i in range(1, steps + 1):
            self.move(x1 + (x2 - x1) * i // steps, y1 + (y2 - y1) * i // steps)
            time.sleep(0.02)
        self.mouse(0x4)

    def scroll(self, x: int | None, y: int | None, dy: int, dx: int) -> None:
        if x is not None and y is not None:
            self.move(x, y)
        if dy:
            self.mouse(0x0800, -120 * dy)  # positive dy = scroll down
        if dx:
            self.mouse(0x01000, 120 * dx)

    def type_text(self, text: str) -> None:
        U = type(self.INPUT().u)
        for ch in text:
            if ch == "\n":
                self.key_vk(0x0D, False)
                self.key_vk(0x0D, True)
                continue
            for unit in struct.unpack(f"<{len(ch.encode('utf-16-le')) // 2}H", ch.encode("utf-16-le")):
                self._send(self.INPUT(type=1, u=U(ki=self.KEYBDINPUT(wVk=0, wScan=unit, dwFlags=0x0004))),
                           self.INPUT(type=1, u=U(ki=self.KEYBDINPUT(wVk=0, wScan=unit, dwFlags=0x0004 | 0x0002))))
            time.sleep(0.005)

    def press(self, keys: list[str]) -> None:
        codes = [VK[k] for k in keys]
        for c in codes:
            self.key_vk(c, up=False)
        for c in reversed(codes):
            self.key_vk(c, up=True)

    def open(self, target: str, browser: str | None, args: list[str]) -> str:
        if browser:
            exe = BROWSERS.get(browser.strip().lower(), browser)
            os.startfile(exe, arguments=subprocess.list2cmdline([target, *args]) if target else subprocess.list2cmdline(args))  # type: ignore[attr-defined]
            return f"{exe} {target}".strip()
        if args:
            os.startfile(target, arguments=subprocess.list2cmdline(args))  # type: ignore[attr-defined]
        else:
            os.startfile(target)  # type: ignore[attr-defined]
        return target


# ----------------------------------------------------------------------------- macOS / Linux backend (subset)
class PosixDesktop:
    def __init__(self) -> None:
        self.xdotool = shutil.which("xdotool") if SYSTEM == "Linux" else None

    def _need_xdotool(self) -> str:
        if not self.xdotool:
            raise NotImplementedError(
                "Mouse and keyboard control here needs xdotool on Linux (sudo apt install xdotool); on macOS it is not "
                "built in yet. Screenshots and open_app work; add the CUA Driver MCP for full control.")
        return self.xdotool

    def screenshot_file(self, path: Path, region: tuple[int, int, int, int] | None) -> None:
        if SYSTEM == "Darwin":
            cmd = ["screencapture", "-x"] + (["-R", ",".join(map(str, region))] if region else []) + [str(path)]
        elif shutil.which("gnome-screenshot") and not region:
            cmd = ["gnome-screenshot", "-f", str(path)]
        elif shutil.which("import"):
            cmd = ["import", "-window", "root"] + (["-crop", f"{region[2]}x{region[3]}+{region[0]}+{region[1]}"] if region else []) + [str(path)]
        else:
            raise NotImplementedError("No screenshot tool found (install gnome-screenshot or ImageMagick)")
        subprocess.run(cmd, check=True, timeout=30, capture_output=True)

    def open(self, target: str, browser: str | None, args: list[str]) -> str:
        if SYSTEM == "Darwin":
            cmd = ["open"] + (["-a", MAC_BROWSERS.get(browser.lower(), browser)] if browser else []) + [target] + (["--args", *args] if args else [])
        else:
            cmd = ([BROWSERS.get(browser.lower(), browser)] if browser else ["xdg-open"]) + [target, *args]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        return " ".join(cmd)

    def run(self, *args: str) -> str:
        return subprocess.run([self._need_xdotool(), *args], check=True, timeout=30, capture_output=True, text=True).stdout


# ----------------------------------------------------------------------------- MCP server
def build_server(workspace: Path):
    from mcp.server.fastmcp import FastMCP

    workspace = workspace.resolve()
    shots = workspace / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    desk: Any = WindowsDesktop() if SYSTEM == "Windows" else PosixDesktop()
    server = FastMCP("computer")

    def fail(exc: Exception) -> dict:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]}

    @server.tool()
    def screen_info() -> dict:
        """Screen size (all monitors), cursor position and operating system. Coordinates for click/move use these pixels."""
        try:
            if SYSTEM == "Windows":
                x, y, w, h = desk.virtual_screen()
                cx, cy = desk.cursor()
                return {"ok": True, "os": SYSTEM, "screen": {"x": x, "y": y, "width": w, "height": h}, "cursor": {"x": cx, "y": cy}}
            return {"ok": True, "os": SYSTEM, "mouse_keyboard": bool(getattr(desk, "xdotool", None))}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def screenshot(window: str = "", x: int = 0, y: int = 0, width: int = 0, height: int = 0, max_width: int = 1600,
                   name: str = "") -> dict:
        """Take a screenshot and save it as a PNG in the workspace (screenshots/). Default: the whole desktop.
        window = part of a window title to capture just that window; or give x, y, width, height for a region.
        Returns the file path (send it with a chat/Telegram file tool, or show it in the job output)."""
        try:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            safe = "".join(c for c in name if c.isalnum() or c in "-_")[:40]
            path = shots / f"{safe or 'screen'}-{stamp}.png"
            region = (x, y, width, height) if width > 0 and height > 0 else None
            if SYSTEM == "Windows":
                if window:
                    r = desk.focus(window)["rect"]
                    region = (r["x"], r["y"], r["width"], r["height"])
                vx, vy, vw, vh = desk.virtual_screen()
                rx, ry, rw, rh = region or (vx, vy, vw, vh)
                rgb = desk.capture(rx, ry, rw, rh)
                fw, fh, rgb = downscale_rgb(rw, rh, rgb, max_width)
                path.write_bytes(encode_png(fw, fh, rgb))
                size = {"width": fw, "height": fh, "captured_width": rw, "captured_height": rh}
            else:
                if window:
                    raise NotImplementedError("Capturing one window by title is Windows-only for now; capture a region instead")
                desk.screenshot_file(path, region)
                size = {}
            return {"ok": True, "path": str(path.relative_to(workspace)).replace("\\", "/"), "absolute_path": str(path),
                    "bytes": path.stat().st_size, **size}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def list_windows() -> dict:
        """List open windows: title, process id, position and size (Windows)."""
        try:
            if SYSTEM == "Windows":
                wins = desk.windows()
                return {"ok": True, "count": len(wins), "windows": wins[:80]}
            out = desk.run("search", "--onlyvisible", "--name", ".")
            return {"ok": True, "windows": [{"handle": h} for h in out.split()][:80]}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def focus_window(title: str) -> dict:
        """Bring the window whose title contains `title` to the front (restores it if minimized)."""
        try:
            if SYSTEM == "Windows":
                return {"ok": True, "focused": desk.focus(title)}
            desk.run("search", "--name", title, "windowactivate")
            return {"ok": True, "focused": title}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def open_app(target: str, browser: str = "", args: list[str] | None = None, wait_seconds: float = 2.0) -> dict:
        """Open an application (e.g. 'notepad', 'calc', 'excel', or a full .exe path), a file, a folder, or a URL.
        browser = open the URL in a specific browser: chrome, edge, firefox, brave, opera, vivaldi (or a browser .exe path).
        args = extra command-line arguments."""
        try:
            if not target and not browser:
                raise ValueError("Give an app name, a file path or a URL")
            opened = desk.open(target, browser or None, list(args or []))
            time.sleep(max(0.0, min(float(wait_seconds or 0), 15.0)))
            return {"ok": True, "opened": opened}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def click(x: int, y: int, button: str = "left", clicks: int = 1) -> dict:
        """Click at screen pixel (x, y). button: left, right or middle. clicks: 2 for a double-click."""
        try:
            button = button.lower()
            if button not in {"left", "right", "middle"}:
                raise ValueError("button must be left, right or middle")
            clicks = max(1, min(int(clicks or 1), 3))
            if SYSTEM == "Windows":
                desk.click(x, y, button, clicks)
            else:
                desk.run("mousemove", str(x), str(y), "click", "--repeat", str(clicks), {"left": "1", "middle": "2", "right": "3"}[button])
            return {"ok": True, "clicked": {"x": x, "y": y, "button": button, "clicks": clicks}}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def move_mouse(x: int, y: int) -> dict:
        """Move the mouse pointer to screen pixel (x, y) without clicking (e.g. to show a hover menu)."""
        try:
            desk.move(x, y) if SYSTEM == "Windows" else desk.run("mousemove", str(x), str(y))
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def drag(from_x: int, from_y: int, to_x: int, to_y: int) -> dict:
        """Press the left button at (from_x, from_y), move to (to_x, to_y) and release."""
        try:
            if SYSTEM == "Windows":
                desk.drag(from_x, from_y, to_x, to_y)
            else:
                desk.run("mousemove", str(from_x), str(from_y), "mousedown", "1", "mousemove", str(to_x), str(to_y), "mouseup", "1")
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def scroll(amount: int = 3, x: int | None = None, y: int | None = None, horizontal: int = 0) -> dict:
        """Scroll the mouse wheel: amount > 0 scrolls down, < 0 up (in notches). Optionally at (x, y) first."""
        try:
            amount = max(-50, min(int(amount or 0), 50))
            if SYSTEM == "Windows":
                desk.scroll(x, y, amount, int(horizontal or 0))
            else:
                if x is not None and y is not None:
                    desk.run("mousemove", str(x), str(y))
                if amount:
                    desk.run("click", "--repeat", str(abs(amount)), "5" if amount > 0 else "4")
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def type_text(text: str) -> dict:
        """Type text into the focused window (any language; '\\n' presses Enter). Focus the right window first."""
        try:
            text = str(text)
            desk.type_text(text) if SYSTEM == "Windows" else desk.run("type", "--delay", "8", text)
            return {"ok": True, "typed_chars": len(text)}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def press_keys(keys: str) -> dict:
        """Press a key or shortcut in the focused window, e.g. 'enter', 'ctrl+s', 'alt+tab', 'ctrl+shift+t', 'win+d', 'f5'."""
        try:
            parsed = parse_combo(keys)
            if SYSTEM == "Windows":
                desk.press(parsed)
            else:
                desk.run("key", "+".join(XDOTOOL_KEYS.get(k, k) for k in parsed))
            return {"ok": True, "pressed": "+".join(parsed)}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def wait(seconds: float = 1.0) -> dict:
        """Pause (max 30 s), e.g. for a page or app to finish loading before the next screenshot."""
        seconds = max(0.0, min(float(seconds or 0), 30.0))
        time.sleep(seconds)
        return {"ok": True, "waited": seconds}

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Agentoodle built-in computer control MCP server")
    parser.add_argument("--workspace", default=os.environ.get("WORKSPACE_DIR", "./workspace"))
    args = parser.parse_args()
    from agentoodle.mcp_servers import own_input

    own_input.keep()
    build_server(Path(args.workspace)).run()


if __name__ == "__main__":
    sys.exit(main())
