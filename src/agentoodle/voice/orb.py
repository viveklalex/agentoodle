"""The round that floats over the other windows while one talks: a small ball of light with a soft edge, and around it, when the pointer is on it, a ring of what one may press (docs/ball-wheel.png). Drawn here and not by the browser, whose windows
have no soft edge. The microphone and the loudspeaker stay with the page (static/voice.html), which is kept out of sight and tells through a door of its own what goes on; what is pressed here it is told."""
from __future__ import annotations

import asyncio
import ctypes
import json
import math
import os
import re
import sys
import threading
import time
from functools import lru_cache
from typing import Any

import numpy as np

ROUND, ROOM = 60, 13                                             # the ball, and the room around it for its shadow and glow, at 100 %
RING, HOLE, GLOW = 112, 47, 9                                    # the ring of options around it: how far it reaches from the middle, where it begins, and its glow
WIDE, HIGH = 220, 64                                             # of a sentence beside it
ORIGIN = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$")
RESTS = {"idle", "paused", "error", "gone", "meeting"}
PINK, BLUE = np.array([1, .36, .86], dtype=np.float32), np.array([.20, .74, 1], dtype=np.float32)        # its light, from left to right
# how fast it flows, how far it opens by itself, how much colour (below 0: red), how fast it turns
HOW = {"listening": (1.0, .34, 1.0, .15), "speaking": (1.7, .42, 1.0, .3), "processing": (2.3, .44, 1.0, 1.9), "loading": (1.5, .26, .7, 1.3), "asleep": (.4, .2, .6, .05), "muted": (0, .16, 0, 0), "error": (.4, .24, -1.0, .05)}
REST = (0, .13, 0, 0)


@lru_cache(4)
def _ground(px: int, room: int) -> tuple[np.ndarray, ...]:
    side, r = px + 2 * room, px / 2
    y, x = np.mgrid[0:side, 0:side].astype(np.float32) + .5
    x, y = (x - side / 2) / r, (y - side / 2) / r
    far = np.sqrt(x * x + y * y)
    ball = np.clip((1 - far) * r + .5, 0, 1)                     # an edge one pixel wide: smooth on any ground
    shade = .34 * np.exp(-np.clip(np.sqrt(x * x + (y - .07) ** 2) - .94, 0, None) ** 2 * 60) * (far < 1 + 1.9 * room / px)
    rim = np.exp(-((far - 1 + 1.1 / r) * r / 1.0) ** 2) * (.42 - .26 * np.clip(y, -1, 1))          # the light on the edge, more of it above
    return x, y, far, ball, shade * np.clip((room / r + 1 - far) * 6, 0, 1), rim


def picture(px: int, room: int, t: float, turn: float, opened: float, colour: float, loud: float) -> np.ndarray:
    """The ball as red, green, blue and cover, each 0 to 1 and the colours already multiplied with the cover."""
    x, y, far, ball, shade, _ = _ground(px, room)

    def toned(rgb: np.ndarray) -> np.ndarray:                    # grey while it rests, red when something is wrong
        grey = rgb.mean(-1, keepdims=True)
        return grey + (rgb - grey) * colour if colour >= 0 else grey * (1 + colour) + np.array([1, .22, .3], dtype=np.float32) * -colour * (.4 + .6 * grey)
    way = np.clip(x * .46 - y * .24 + .5, 0, 1)[..., None]       # from pink on the left to light blue on the right
    edge = toned(PINK * (1 - way) + BLUE * way) * (.6 + .4 * abs(colour))
    lit = toned(np.array([.20, .06, .42], dtype=np.float32) * (1 - way) + np.array([.03, .15, .46], dtype=np.float32) * way) * (.5 + .85 * far ** 2)[..., None]
    lit = 1 - (1 - lit) * (1 - edge * (np.exp(-(far / .62) ** 2) * (.16 + loud * .3))[..., None])
    ends = np.clip(1 - (x / .82) ** 2, 0, 1) ** 1.8              # the wave: thin at both ends, swelling in the middle
    high, soft = .05 + opened * .62 + loud * .34, 2.2 / px
    for n in range(3):
        go, own = t * (1.5 + .3 * n) + turn * 1.6, (1.0, .78, .6)[n]
        middle = ends * (.05 + high * .32) * np.sin(x * (3.9 + n) - go + n * 2.1)
        half = ends * high * own * (.24 + .76 * np.abs(np.sin(x * (3.0 + .7 * n) - go * .62 + n * 1.3 + .9)) ** 1.5) + .006 * (ends > 0)
        off = np.abs(y - middle) - half
        fill, glow = np.clip(.5 - off / (soft * 2), 0, 1), np.exp(-np.clip(off, 0, None) / .07) * ends
        shine = edge + (1 - edge) * (.3 * np.exp(-(x / .3) ** 2) * (.4 + .6 * np.clip(.5 - (y - middle) / (half * 2 + .02), 0, 1)))[..., None]
        lit = 1 - (1 - lit) * (1 - np.clip(shine * (fill * (.72 - .12 * n) + glow * .26)[..., None], 0, 1))
    lit = 1 - (1 - lit) * (1 - np.clip(edge * (np.exp(-((far - .955) * px / 2 / 1.5) ** 2) + .55 * np.exp(-((far - .95) / .1) ** 2))[..., None], 0, 1))        # the glowing edge
    out = np.zeros((*x.shape, 4), dtype=np.float32)
    out[..., :3] = np.clip(lit, 0, 1) * ball[..., None]
    out[..., 3] = ball + (1 - ball) * shade
    if colour > 0:                                               # it shines a little beyond its edge while somebody speaks
        glow = np.exp(-np.clip(far - 1, 0, None) * 7) * (1 - ball) * min(1, loud * 1.4) * .5 * np.clip((room / (px / 2) + 1 - far) * 5, 0, 1)
        out[..., :3] += glow[..., None] * edge
        out[..., 3] = np.maximum(out[..., 3], glow)
    return out


def buttons(look: dict[str, Any]) -> list[tuple[str, str, str]]:
    first = ("meeting", "\ue716", "Meeting") if look["state"] == "meeting" else ("start", "\ue768", "Start") if look["state"] in RESTS else ("mute", "\uf781", "Unmute") if look.get("muted") else ("mute", "\ue720", "Mute")
    return [first, ("chat", "\ue8bd", "Chat"), ("open", "\ue8a7", "Open"), ("off", "\ue8bb", "Close")]


def _font(name: str, size: float) -> Any:
    from PIL import ImageFont

    for file in {"icons": ("SegoeIcons.ttf", "segmdl2.ttf"), "bold": ("seguisb.ttf", "segoeui.ttf")}.get(name, ("segoeui.ttf",)):
        try:
            return ImageFont.truetype(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", file), max(6, round(size)))
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(8)
def sentence(scale: float, text: str) -> np.ndarray:
    """What does not work, beside the ball, without the pointer having to be there."""
    from PIL import Image, ImageDraw

    wide, high, k = round(WIDE * scale), round(HIGH * scale), 3
    big = Image.new("L", (wide * k, high * k))
    ImageDraw.Draw(big).rounded_rectangle((0, 0, wide * k - 1, high * k - 1), radius=17 * scale * k, fill=255)
    inner, edge = Image.new("L", (wide * k, high * k)), round(scale * k)
    ImageDraw.Draw(inner).rounded_rectangle((edge, edge, wide * k - 1 - edge, high * k - 1 - edge), radius=16 * scale * k, fill=255)
    face = Image.composite(Image.new("RGB", (wide, high), (17, 18, 50)), Image.new("RGB", (wide, high), (112, 92, 220)), inner.resize((wide, high), Image.LANCZOS))
    d, font, lines, line = ImageDraw.Draw(face), _font("text", 11.5 * scale), [], ""
    for word in text.split():
        if d.textlength(f"{line} {word}".strip(), font=font) > wide - 24 * scale and line:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    lines = [*lines, line]
    if len(lines) > 3:
        lines = [*lines[:2], lines[2] + " …"]
    for n, one in enumerate(lines):
        d.text((wide / 2, high / 2 + (n - (len(lines) - 1) / 2) * 15 * scale), one, font=font, fill=(236, 236, 248), anchor="mm")
    cover = np.asarray(big.resize((wide, high), Image.LANCZOS), dtype=np.float32)[..., None] / 255 * .97
    return np.concatenate([np.asarray(face, dtype=np.float32) / 255 * cover, cover], axis=2)


@lru_cache(24)
def ring(side: int, scale: float, parts: tuple[tuple[str, str, str], ...], over: str, red: bool, says: str) -> np.ndarray:
    """The options around the ball in equal parts, the first one on top, each a sign and a word: dark blue, with an edge that glows from violet on the left to blue on the right."""
    from PIL import Image, ImageDraw

    y, x = np.mgrid[0:side, 0:side].astype(np.float32) + .5 - side / 2
    far, out, hole, each = np.sqrt(x * x + y * y), RING * scale, HOLE * scale, 2 * math.pi / len(parts)
    way = np.clip((x * .9 + y * .3) / out * .5 + .5, 0, 1)[..., None]
    edge = np.array([178, 74, 255], np.float32) / 255 * (1 - way) + np.array([58, 128, 255], np.float32) / 255 * way
    low = np.clip((far - hole) / (out - hole), 0, 1)[..., None]
    face = np.array([13, 14, 44], np.float32) / 255 * (1 - low) + (np.array([27, 24, 82], np.float32) / 255 * (1 - way) + np.array([17, 34, 92], np.float32) / 255 * way) * low
    turn = np.mod(np.arctan2(x, -y) + each / 2, 2 * math.pi)                                   # 0 where the first part begins, then like the clock
    if over in [p[0] for p in parts]:
        n = [p[0] for p in parts].index(over)
        face += edge * (np.clip(far - hole, 0, 1) * (np.floor(turn / each) == n) * (.16 + .34 * low[..., 0]))[..., None]
    beside = np.abs(np.mod(turn + each / 2, each) - each / 2) * far                             # how far from the next line between two parts
    line = np.clip(1.1 - beside / (.75 * scale), 0, 1) * np.clip((far - hole) / (4 * scale), 0, 1) if len(parts) > 1 else 0 * far
    face += (edge * .55 + .1) * (line * .55)[..., None]
    for at, thick, bright in ((out - 1.2 * scale, 1.3 * scale, 1.0), (out - 1.2 * scale, 6 * scale, .5), (hole, 1.0 * scale, .35)):
        face += (edge * .9 + .1) * (np.exp(-((far - at) / thick) ** 2) * bright)[..., None]
    picture_ = Image.fromarray((np.clip(face, 0, 1) * 255).astype(np.uint8))
    d, mid = ImageDraw.Draw(picture_), side / 2
    for n, (what, icon, name) in enumerate(parts):
        px, py = mid + math.sin(n * each) * (out + hole) / 2, mid - math.cos(n * each) * (out + hole) / 2
        d.text((px, py - 8 * scale), icon, font=_font("icons", 18 * scale), fill=(255, 86, 108) if what == "off" or red and what == "mute" else (246, 246, 255), anchor="mm")
        d.text((px, py + 12 * scale), name, font=_font("bold", 10.5 * scale), fill=(240, 240, 255), anchor="mm")
    font = _font("text", 8.5 * scale)
    if says and d.textlength(says, font=font) < 1.7 * math.sqrt(max(0, HOLE ** 2 - 41 ** 2)) * scale:       # what it does just now, where there is room for it
        d.text((mid, mid + 39 * scale), says, font=font, fill=(170, 176, 220), anchor="mm")
    cover = np.clip(out - far + .5, 0, 1) * .97
    glow = np.exp(-np.clip(far - out, 0, None) / (3.2 * scale)) * (1 - np.clip(out - far + .5, 0, 1)) * .5 * np.clip((side / 2 - far) / (3 * scale), 0, 1)
    return np.concatenate([np.asarray(picture_, dtype=np.float32) / 255 * cover[..., None] + edge * glow[..., None], (cover + glow)[..., None]], axis=2)


class Orb:
    """What it shows follows `look`; what is pressed goes to `press`. `draw` makes the whole picture, the window only shows it."""

    def __init__(self, scale: float = 1.0) -> None:
        self.look: dict[str, Any] = {"state": "loading", "level": 0.0, "muted": False, "name": "", "says": "", "text": ""}
        self.scale, self.t, self.turn, self.loud, self.shown, self.is_ = scale, 0.0, 0.0, 0.0, 0.0, list(REST)
        self.over, self.left, self.inside, self.last, self.still, self.bare, self.kind = "", True, False, 0.0, None, True, "ring"

    def sizes(self) -> tuple[int, int, int]:
        px, room = round(ROUND * self.scale), round(ROOM * self.scale)
        return px, room, px + 2 * room

    def around(self) -> tuple[int, int]:
        """How much the window is wider and higher than the ball alone, on each side."""
        side = self.sizes()[2]
        return (0, 0) if self.bare else (round(WIDE * self.scale), 0) if self.kind == "text" else (round((RING + GLOW) * self.scale - side / 2),) * 2

    def whole(self) -> tuple[int, int]:
        side, (wide, high) = self.sizes()[2], self.around()
        return side + 2 * wide, side + 2 * high

    def hit(self, x: float, y: float) -> str:
        """What lies at this place of the window."""
        wide, high = self.whole()
        x, y = x - wide / 2, y - high / 2
        far = math.hypot(x, y) / self.scale
        if far <= ROUND / 2:
            return "ball"
        if self.bare or self.kind == "text" or self.shown <= .3 or far > RING:
            return ""
        parts = buttons(self.look)
        each = 2 * math.pi / len(parts)
        return "ring" if far < HOLE else parts[int(((math.atan2(x, -y) + each / 2) % (2 * math.pi)) // each) % len(parts)][0]

    def _text(self) -> str:
        return "" if self.inside else str(self.look.get("text") or "")

    def draw(self, now: float) -> np.ndarray | None:
        gone, self.last = min(.15, max(0.0, now - self.last)), now
        state = "muted" if self.look.get("muted") and self.look["state"] not in RESTS and self.look["state"] != "speaking" else self.look["state"]
        to = HOW.get(state) or REST
        self.is_ = [a + (b - a) * min(1, gone * 5) for a, b in zip(self.is_, to, strict=True)]
        level = min(1.0, float(self.look.get("level") or 0))
        self.loud += (level - self.loud) * min(1, gone * (16 if level > self.loud else 5))
        wants = 1.0 if self.inside or self._text() else 0.0
        self.shown = min(wants, self.shown + gone * 7) if wants > self.shown else max(wants, self.shown - gone * 7)
        self.t, self.turn = self.t + gone * self.is_[0], self.turn + gone * self.is_[3]
        seen = (state, self.over, wants, self._text(), self.left, self.scale, self.look.get("says"))
        if not to[0] and seen == self.still and self.shown == wants and self.loud < .01 and all(abs(a - b) < .004 for a, b in zip(self.is_, to, strict=True)):
            return None                                          # nothing moves: nothing is drawn
        self.still = seen
        px, room, side = self.sizes()
        if wants:
            self.kind = "text" if self._text() else "ring"
        ball = picture(px, room, self.t, self.turn, self.is_[1], self.is_[2], self.loud) * (.45 if state == "meeting" else 1)         # in a meeting it is only a shadow of itself
        self.bare = self.shown <= .01
        if self.bare:
            return ball                                          # most of the time: the window is no larger than the ball then
        wide, high = self.whole()
        out, soft = np.zeros((high, wide, 4), dtype=np.float32), 1 - (1 - self.shown) ** 2
        if self.kind == "text":
            self.words = self._text() or getattr(self, "words", "")
            one, slide, gap = sentence(self.scale, self.words), round((1 - self.shown) * 14 * self.scale), round(6 * self.scale)
            x, y = room - gap + slide if self.left else wide - room - one.shape[1] + gap - slide, (high - one.shape[0]) // 2
            out[y:y + one.shape[0], x:x + one.shape[1]] = one * soft
        else:
            out = ring(wide, self.scale, tuple(buttons(self.look)), self.over, bool(self.look.get("muted")), str(self.look.get("says") or "")) * soft
            if self.shown < 1:                                   # it opens from the ball outwards
                y, x = np.mgrid[0:high, 0:wide].astype(np.float32) + .5 - wide / 2
                out = out * np.clip(((ROUND / 2 + (RING + GLOW - ROUND / 2) * soft) * self.scale - np.sqrt(x * x + y * y)) / (6 * self.scale), 0, 1)[..., None]
        x, y = (wide - side) // 2, (high - side) // 2
        under = out[y:y + side, x:x + side]
        out[y:y + side, x:x + side] = ball + under * (1 - ball[..., 3:])
        return out

    def pace(self) -> float:
        """Seconds until the next picture: smooth while somebody speaks or the pointer is there, slower while it is quiet, because hearing needs the processor more."""
        if self.inside or 0 < self.shown < 1 or self.look["state"] in ("speaking", "processing", "loading") or self.loud > .05:
            return .033
        return (.1 if self.look["state"] == "asleep" else .066) if (HOW.get(self.look["state"]) or REST)[0] and not self.look.get("muted") else .2


# ------------------------------------------------------------------ the door for the page
class Door:
    def __init__(self, orb: Orb, port: int, key: str) -> None:
        self.orb, self.port, self.key = orb, port, key
        self.pages: set[Any] = set()
        self.loop = asyncio.new_event_loop()
        self.gone_since, self.came = time.monotonic(), False
        threading.Thread(target=lambda: self.loop.run_until_complete(self.run()), daemon=True, name="door of the page").start()

    async def page(self, door: Any) -> None:
        import hmac

        if not ORIGIN.match(door.request.headers.get("Origin") or "") or not hmac.compare_digest(door.request.path.partition("?")[2].encode(), self.key.encode()):
            await door.close(4401, "not the page")
            return
        self.pages.add(door)
        self.came = True
        try:
            async for m in door:
                said = json.loads(m)
                self.orb.look.update({k: said[k] for k in ("state", "level", "muted", "name", "says", "text") if k in said})
        except Exception:  # noqa: BLE001 - it went
            pass
        finally:
            self.pages.discard(door)
            self.gone_since = time.monotonic()

    async def run(self) -> None:
        from websockets.asyncio.server import serve

        async with serve(self.page, "127.0.0.1", self.port, max_size=2**16):
            await asyncio.Event().wait()

    def press(self, what: str) -> None:
        for p in list(self.pages):
            asyncio.run_coroutine_threadsafe(p.send(json.dumps({"do": what})), self.loop)

    def over(self) -> bool:
        """The page is gone, or never came: then there is nothing to show."""
        return not self.pages and time.monotonic() - self.gone_since > (3 if self.came else 60)


# ------------------------------------------------------------------ the window
def window(orb: Orb, door: Door) -> None:
    from ctypes import wintypes as w

    user, draw, kernel = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32"), ctypes.WinDLL("kernel32")
    user.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    result, proc = ctypes.c_ssize_t, ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

    class Kind(ctypes.Structure):
        _fields_ = [("style", w.UINT), ("proc", proc), ("a", ctypes.c_int), ("b", ctypes.c_int), ("instance", w.HINSTANCE), ("icon", w.HICON), ("cursor", w.HANDLE), ("back", w.HBRUSH), ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]

    class Blend(ctypes.Structure):
        _fields_ = [("op", ctypes.c_byte), ("flags", ctypes.c_byte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_byte)]

    class Track(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("flags", w.DWORD), ("window", w.HWND), ("time", w.DWORD)]

    class Screen(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("all", w.RECT), ("free", w.RECT), ("flags", w.DWORD)]

    kernel.GetModuleHandleW.restype, kernel.GetModuleHandleW.argtypes = w.HMODULE, [w.LPCWSTR]
    user.DefWindowProcW.restype, user.DefWindowProcW.argtypes = result, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    user.CreateWindowExW.restype, user.CreateWindowExW.argtypes = w.HWND, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
    user.LoadCursorW.restype, user.LoadCursorW.argtypes = w.HANDLE, [w.HINSTANCE, ctypes.c_void_p]
    user.SetCursor.argtypes, user.SetCapture.argtypes, user.GetDC.restype, user.GetDC.argtypes = [w.HANDLE], [w.HWND], w.HDC, [w.HWND]
    user.MonitorFromPoint.restype, user.MonitorFromPoint.argtypes, user.GetMonitorInfoW.argtypes = w.HMONITOR, [w.POINT, w.DWORD], [w.HMONITOR, ctypes.POINTER(Screen)]
    user.UpdateLayeredWindow.argtypes = [w.HWND, w.HDC, ctypes.POINTER(w.POINT), ctypes.POINTER(w.SIZE), w.HDC, ctypes.POINTER(w.POINT), w.COLORREF, ctypes.POINTER(Blend), w.DWORD]
    user.SetWindowPos.argtypes, user.GetDpiForWindow.argtypes, user.ShowWindow.argtypes = [w.HWND, w.HWND, *[ctypes.c_int] * 4, w.UINT], [w.HWND], [w.HWND, ctypes.c_int]
    draw.CreateCompatibleDC.restype, draw.CreateCompatibleDC.argtypes, draw.SelectObject.argtypes, draw.DeleteObject.argtypes = w.HDC, [w.HDC], [w.HDC, w.HGDIOBJ], [w.HGDIOBJ]
    draw.SelectObject.restype, draw.CreateDIBSection.restype, draw.CreateDIBSection.argtypes = w.HGDIOBJ, w.HBITMAP, [w.HDC, ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]
    user.ClientToScreen.argtypes = [w.HWND, ctypes.POINTER(w.POINT)]
    hand, arrow = user.LoadCursorW(None, 32649), user.LoadCursorW(None, 32512)
    at = {"x": 0, "y": 0, "held": None, "moved": False, "left": 0.0, "ends": False, "came": 0.0}             # where the middle of the ball is on the screen

    def screen() -> w.RECT:
        s = Screen(size=ctypes.sizeof(Screen))
        user.GetMonitorInfoW(user.MonitorFromPoint(w.POINT(int(at["x"]), int(at["y"])), 2), ctypes.byref(s))
        return s.free

    def onto_screen() -> None:
        s, half = screen(), round((ROUND / 2 + 4) * orb.scale)
        at["x"], at["y"] = min(max(at["x"], s.left + half), s.right - half), min(max(at["y"], s.top + half), s.bottom - half)
        orb.left = at["x"] > (s.left + s.right) / 2                                             # a sentence stands on the side that has room

    def middle() -> tuple[float, float]:
        """Where the ball is drawn: near an edge it makes room for the whole ring while that is open, and goes back after it."""
        if orb.bare or orb.kind != "ring":
            return at["x"], at["y"]
        s, half, far = screen(), (RING + GLOW) * orb.scale, 1 - (1 - orb.shown) ** 2
        x, y = min(max(at["x"], s.left + half), s.right - half), min(max(at["y"], s.top + half), s.bottom - half)
        return at["x"] + (x - at["x"]) * far, at["y"] + (y - at["y"]) * far

    def place() -> w.POINT:
        (wide, high), (x, y) = orb.whole(), middle()
        return w.POINT(round(x - wide / 2), round(y - high / 2))

    def on_ball(h: int, x: int, y: int) -> bool:
        """On the ball, or where it just was: who goes to the ball and presses at once means the ball, also when it made room for the ring meanwhile."""
        p = w.POINT(x, y)
        user.ClientToScreen(h, ctypes.byref(p))
        return orb.hit(x, y) == "ball" or time.monotonic() - at["came"] < .6 and math.hypot(p.x - at["x"], p.y - at["y"]) <= ROUND / 2 * orb.scale

    def happens(h: int, what: int, a: int, b: int) -> int:
        x, y = ctypes.c_short(b & 0xFFFF).value, ctypes.c_short((b >> 16) & 0xFFFF).value
        if what == 0x0200:                                                                      # the pointer moves
            user.TrackMouseEvent(ctypes.byref(Track(ctypes.sizeof(Track), 2, h, 0)))
            if at["held"]:
                p = w.POINT(x, y)
                user.ClientToScreen(h, ctypes.byref(p))
                if at["moved"] or abs(p.x - at["held"][2]) + abs(p.y - at["held"][3]) > 5:
                    at["x"], at["y"], at["moved"], orb.inside = p.x - at["held"][0], p.y - at["held"][1], True, False      # the ring closes while it is moved
                    spot = place()
                    user.SetWindowPos(h, None, spot.x, spot.y, 0, 0, 0x0015)
                return 0
            on = orb.hit(x, y)
            if not on:                                                                          # in the soft light around it: that is beside it
                at["left"], orb.over = at["left"] or time.monotonic(), ""
                return 0
            if not orb.inside:
                onto_screen()
                at["came"] = time.monotonic()
            orb.inside, at["left"], orb.over = True, 0.0, "" if on == "ring" else on
        elif what == 0x02A3 and not at["held"]:                                                 # it left
            at["left"], orb.over = time.monotonic(), ""
        elif what == 0x0201 and on_ball(h, x, y):
            p = w.POINT(x, y)
            user.ClientToScreen(h, ctypes.byref(p))
            at["held"], at["moved"] = (p.x - middle()[0], p.y - middle()[1], p.x, p.y), False
            user.SetCapture(h)
        elif what == 0x0202:
            if at["held"]:
                was, at["held"] = at["moved"], None
                user.ReleaseCapture()
                onto_screen()
                if not was and orb.look["state"] in RESTS:
                    door.press("meeting" if orb.look["state"] == "meeting" else "start")
            elif (on := orb.hit(x, y)) not in ("", "ball", "ring"):
                door.press(on)
        elif what == 0x0020:
            user.SetCursor(hand if orb.over else arrow)
            return 1
        elif what == 0x0021:
            return 3                                                                            # it never takes the keyboard from the program one works in
        elif what == 0x02E0:
            orb.scale = (a & 0xFFFF) / 96
        elif what in (0x0010, 0x0002):
            at["ends"] = True
        else:
            return user.DefWindowProcW(h, what, a, b)
        return 0

    me, kept = kernel.GetModuleHandleW(None), proc(happens)
    user.RegisterClassW(ctypes.byref(Kind(0, kept, 0, 0, me, None, arrow, None, None, "AgentoodleOrb")))
    h = user.CreateWindowExW(0x08080088, "AgentoodleOrb", "Agentoodle orb", 0x80000000, 0, 0, 1, 1, None, None, me, None)          # layered, on top, without a place in the task bar, never in front for the keyboard
    orb.scale = (user.GetDpiForWindow(h) or 96) / 96
    s = screen()
    at["x"], at["y"] = s.right - round((ROUND / 2 + 22) * orb.scale), s.bottom - round((ROUND / 2 + 22) * orb.scale)
    onto_screen()
    glass = user.GetDC(None)
    paper, size, bits, sheet, message = draw.CreateCompatibleDC(glass), (0, 0), ctypes.c_void_p(), None, w.MSG()
    user.ShowWindow(h, 8)
    raised = 0.0
    while not at["ends"] and not door.over():
        began = time.monotonic()
        while user.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
            user.TranslateMessage(ctypes.byref(message))
            user.DispatchMessageW(ctypes.byref(message))
        if at["left"] and began - at["left"] > .35:
            orb.inside, at["left"] = False, 0.0
        if (seen := orb.draw(began)) is not None:
            high, wide = seen.shape[:2]
            if (wide, high) != size:
                head = (ctypes.c_uint32 * 10)(40, wide, ctypes.c_uint32(-high).value, 1 | 32 << 16, 0, 0, 0, 0, 0, 0)
                fresh = draw.CreateDIBSection(glass, head, 0, ctypes.byref(bits), None, 0)
                draw.SelectObject(paper, fresh)
                if sheet:
                    draw.DeleteObject(sheet)
                sheet, size = fresh, (wide, high)
            dots = (np.clip(seen[..., [2, 1, 0, 3]], 0, 1) * 255 + .5).astype(np.uint8)
            np.minimum(dots[..., :3], dots[..., 3:], out=dots[..., :3])
            ctypes.memmove(bits, dots.tobytes(), wide * high * 4)
            user.UpdateLayeredWindow(h, glass, ctypes.byref(place()), ctypes.byref(w.SIZE(wide, high)), paper, ctypes.byref(w.POINT(0, 0)), 0, ctypes.byref(Blend(0, 0, 255, 1)), 2)
        if began - raised > 5 and not at["held"]:                                               # another window that lies on top may have come over it
            user.SetWindowPos(h, w.HWND(-1), 0, 0, 0, 0, 0x0013)
            raised = began
        user.MsgWaitForMultipleObjects(0, None, False, max(1, int((orb.pace() - (time.monotonic() - began)) * 1000)), 0x04FF)
    user.DestroyWindow(h)


def main() -> None:
    from agentoodle import speed

    speed.normal()
    if sys.stderr is None:
        sys.stdout = sys.stderr = open(os.devnull, "w")  # noqa: SIM115
    orb = Orb()
    window(orb, Door(orb, int(os.environ["AGENTOODLE_ORB_PORT"]), os.environ["AGENTOODLE_ORB_KEY"]))


if __name__ == "__main__":
    main()
