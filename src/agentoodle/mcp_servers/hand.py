"""Mouse and keyboard as a person's hand uses them: go somewhere, press, hold, move along any way, let go, turn the wheel, hold a key meanwhile, type. The lines are read as a whole before
the first one is done, and then done without a pause, so that a gesture takes as long as the hand and not as long as a talk about it. An agent that could only click and type gave up before
a drawing program, and nothing could be moved, marked or pulled anywhere (2026-12-27)."""
from __future__ import annotations

import math
import time
from typing import Any

HOW = ("move X Y [X Y ...]: go there, along these points (to point at something shows what opens then); down / up [left|right|middle]: press a button of the mouse and keep it, let it go; "
       "click X Y, double X Y, right X Y, middle X Y; drag X Y X Y [X Y ...]: press at the first point, move along the others with the button held, let go at the last one (moves things, marks, pulls a slider, "
       "draws one stroke with straight parts); curve X Y X Y X Y [...]: the same, but bending smoothly through all the points; oval X Y W H: a round stroke with its middle at X Y; write X Y H TEXT: letters drawn with the pen or brush, "
       "H pixels high, from the upper left corner X Y (for a drawing; into a field of text one types); wheel N [X Y]: N notches down, -N up; press ctrl+s: keys together; hold shift / free shift: a key that stays down meanwhile; type TEXT; wait MS")
BUTTONS = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}
STEP = 6                      # pixels between two places of a movement with the button held: a program sees the way, not only its end
SLIP = 4                      # pixels the pointer may be off before it is the person who moves it


class Unreadable(ValueError):
    pass


def _points(words: list[str], line: str, width: float, height: float) -> list[tuple[float, float]]:
    try:
        n = [float(w.strip(",;()")) for w in words]
    except ValueError:
        raise Unreadable(f"\"{line}\": places are numbers, X Y") from None
    if len(n) % 2:
        raise Unreadable(f"\"{line}\": a place needs X and Y")
    at = list(zip(n[::2], n[1::2]))
    if out := [p for p in at if not (0 <= p[0] < width and 0 <= p[1] < height)]:
        raise Unreadable(f"\"{line}\": {out[0][0]:g} {out[0][1]:g} is not in the window, which is {width:g} by {height:g}")
    return at


def _bent(at: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """A smooth way through all the places (Catmull-Rom)."""
    if len(at) < 3:
        return at
    p, way = [at[0], *at, at[-1]], [at[0]]
    for a, b, c, d in zip(p, p[1:], p[2:], p[3:]):
        n = max(2, int(math.dist(b, c) // STEP))
        for k in range(1, n + 1):
            t = k / n
            way.append(tuple(0.5 * (2 * b[i] + (c[i] - a[i]) * t + (2 * a[i] - 5 * b[i] + 4 * c[i] - d[i]) * t * t + (3 * b[i] - a[i] - 3 * c[i] + d[i]) * t ** 3) for i in (0, 1)))
    return way


def letters(text: str, high: float) -> list[list[tuple[float, float]]]:
    """The strokes of a text, from its upper left corner, in the thin letters of the system, whatever the language. Put together from places in numbers, a name was no name (2026-12-27)."""
    import ctypes as ct
    from ctypes import wintypes as wt

    g = ct.WinDLL("gdi32")
    g.CreateCompatibleDC.restype, g.CreateCompatibleDC.argtypes = wt.HDC, [wt.HDC]
    g.CreateFontW.restype, g.CreateFontW.argtypes = wt.HANDLE, [ct.c_int] * 5 + [wt.DWORD] * 8 + [wt.LPCWSTR]
    g.SelectObject.restype, g.SelectObject.argtypes = wt.HANDLE, [wt.HDC, wt.HANDLE]
    for name in ("BeginPath", "EndPath", "FlattenPath", "DeleteDC"):
        getattr(g, name).argtypes = [wt.HDC]
    g.DeleteObject.argtypes, g.SetBkMode.argtypes = [wt.HANDLE], [wt.HDC, ct.c_int]
    g.TextOutW.argtypes = [wt.HDC, ct.c_int, ct.c_int, wt.LPCWSTR, ct.c_int]
    g.GetPath.argtypes = [wt.HDC, ct.c_void_p, ct.c_void_p, ct.c_int]
    fine, dc = 16, g.CreateCompatibleDC(None)               # drawn larger, so that small letters keep their shape
    font = g.CreateFontW(-round(high * fine), 0, 0, 0, 300, 0, 0, 0, 1, 0, 0, 0, 0, "Segoe UI Light")
    old = g.SelectObject(dc, font)
    try:
        g.SetBkMode(dc, 1)
        g.BeginPath(dc)
        g.TextOutW(dc, 0, 0, text, len(text.encode("utf-16-le")) // 2)
        g.EndPath(dc)
        g.FlattenPath(dc)
        n = g.GetPath(dc, None, None, 0)
        if n <= 0:
            return []
        at, kinds = (wt.POINT * n)(), (ct.c_ubyte * n)()
        g.GetPath(dc, at, kinds, n)
    finally:
        g.SelectObject(dc, old)
        g.DeleteObject(font)
        g.DeleteDC(dc)
    strokes: list[list[tuple[float, float]]] = []
    for p, kind in zip(at, kinds):
        if kind & 6 == 6 or not strokes:
            strokes.append([])
        here = (p.x / fine, p.y / fine)
        if not strokes[-1] or math.dist(here, strokes[-1][-1]) >= 1 or kind & 1:
            strokes[-1].append(here)
        if kind & 1:
            strokes[-1].append(strokes[-1][0])
    left, top = min(x for s in strokes for x, _ in s), min(y for s in strokes for _, y in s)
    return [[(x - left, y - top) for x, y in s] for s in strokes if len(s) > 1]


def _keys(text: str, line: str) -> list[str]:
    from agentoodle.mcp_servers.computer import parse_combo

    try:
        keys = parse_combo(text)
        if set(keys) & {"win", "windows", "cmd", "super"}:
            raise ValueError("this key is for the whole computer and not for the window")
        return keys
    except ValueError as exc:
        raise Unreadable(f"\"{line}\": {exc}") from None


def read(lines: list[str], width: float, height: float) -> list[tuple[int, str, Any]]:
    """What the lines ask for, as single movements: (number of the line, movement, with what). Nothing has been done yet when a line cannot be read."""
    does: list[tuple[int, str, Any]] = []
    for i, line in enumerate(lines, 1):
        word, _, rest = str(line).strip().partition(" ")
        word, rest = word.lower(), rest if word.lower() == "type" else rest.strip()
        words = rest.split()
        add = lambda *steps: does.extend((i, *s) for s in steps)  # noqa: B023, E731

        def stroke(at: list[tuple[float, float]], line: str = line) -> None:
            _points([str(v) for p in at for v in p], line, width, height)          # all of it lies in the window
            add(("move", at[0]), ("wait", 20), ("down", "left"), ("wait", 20), *(("move", p) for p in at[1:]), ("wait", 20), ("up", "left"))
        if word in {"down", "up"}:
            button = (words[0].lower() if words else "left")
            if button not in BUTTONS:
                raise Unreadable(f"\"{line}\": the buttons are left, right and middle")
            add((word, button))
        elif word == "move":
            if not (at := _points(words, line, width, height)):
                raise Unreadable(f"\"{line}\": where to? X Y")
            add(*(("move", p) for p in at))
        elif word in {"click", "double", "right", "middle"}:
            at, button = _points(words, line, width, height), word if word in {"right", "middle"} else "left"
            if len(at) > 1:
                raise Unreadable(f"\"{line}\": one place, X Y")
            add(*(("move", p) for p in at), *([("down", button), ("up", button)] * (2 if word == "double" else 1)))
        elif word == "drag":
            at = _points(words, line, width, height)
            if len(at) < 2:
                raise Unreadable(f"\"{line}\": from X Y to X Y, with as many places between as the way needs")
            stroke(at)
        elif word == "curve":
            at = _points(words, line, width, height)
            if len(at) < 3:
                raise Unreadable(f"\"{line}\": a curve needs three places or more")
            stroke([(min(max(x, 0), width - 1), min(max(y, 0), height - 1)) for x, y in _bent(at)])
        elif word == "oval":
            at = _points(words[:2], line, width, height)
            try:
                w, h = (float(v.strip(",;()")) for v in words[2:])
            except ValueError:
                raise Unreadable(f"\"{line}\": its middle, then how wide and how high: X Y W H") from None
            if not at or w <= 0 or h <= 0:
                raise Unreadable(f"\"{line}\": its middle, then how wide and how high: X Y W H")
            n = max(12, int(math.pi * (w + h) / 2 // STEP))
            stroke([(at[0][0] + w / 2 * math.sin(2 * math.pi * k / n), at[0][1] - h / 2 * math.cos(2 * math.pi * k / n)) for k in range(n + 1)])
        elif word == "write":
            at, text = _points(words[:2], line, width, height), " ".join(words[3:])
            try:
                high = float(words[2])
            except (IndexError, ValueError):
                raise Unreadable(f"\"{line}\": where, how high, and what: X Y H TEXT") from None
            if not at or high <= 0 or not text:
                raise Unreadable(f"\"{line}\": where, how high, and what: X Y H TEXT")
            if not (strokes := letters(text, high)):
                raise Unreadable(f"\"{line}\": these letters cannot be drawn")
            for s in strokes:
                stroke([(at[0][0] + x, at[0][1] + y) for x, y in s])
        elif word == "wheel":
            try:
                n = int(float(words[0]))
            except (IndexError, ValueError):
                raise Unreadable(f"\"{line}\": how many notches?") from None
            add(*(("move", p) for p in _points(words[1:], line, width, height)), ("wheel", n))
        elif word == "press":
            keys = _keys(rest, line)
            add(*(("key", k) for k in keys), *(("free", k) for k in reversed(keys)))
        elif word in {"hold", "free"}:
            add(*(("key" if word == "hold" else "free", k) for k in _keys(rest, line)))
        elif word == "type":
            add(("type", rest))
        elif word == "wait":
            try:
                add(("wait", max(0.0, float(words[0]))))
            except (IndexError, ValueError):
                raise Unreadable(f"\"{line}\": how many milliseconds?") from None
        else:
            raise Unreadable(f"\"{line}\" is none of these: {HOW}")
    return does


class Hand:
    """The real mouse and keyboard, kept inside one window."""

    def __init__(self, desk: Any, window: int) -> None:
        self.desk, self.window = desk, window
        ct, wt, u = desk.ctypes, desk.wt, desk.user32
        u.GetAncestor.restype, u.GetAncestor.argtypes = wt.HWND, [wt.HWND, wt.UINT]
        u.WindowFromPoint.restype, u.WindowFromPoint.argtypes = wt.HWND, [wt.POINT]
        u.GetForegroundWindow.restype = wt.HWND
        self.pid = self._pid(window)
        rect = wt.RECT()
        dwm = ct.WinDLL("dwmapi")
        dwm.DwmGetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD]
        if dwm.DwmGetWindowAttribute(wt.HWND(window), 9, ct.byref(rect), ct.sizeof(rect)):      # the frame as it is seen, and as it is in the picture
            u.GetWindowRect(wt.HWND(window), ct.byref(rect))
        self.left, self.top, self.width, self.height = rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top

    def _pid(self, hwnd: int) -> int:
        pid = self.desk.wt.DWORD()
        self.desk.user32.GetWindowThreadProcessId(self.desk.wt.HWND(hwnd), self.desk.ctypes.byref(pid))
        return pid.value

    def _ours(self, hwnd: int | None) -> bool:
        root = self.desk.user32.GetAncestor(self.desk.wt.HWND(hwnd), 2) if hwnd else None
        return bool(root) and (int(root) == self.window or self._pid(int(root)) == self.pid)      # its menus and lists are windows of their own

    def in_front(self) -> bool:
        return self._ours(self.desk.user32.GetForegroundWindow())

    def under(self) -> bool:
        x, y = self.desk.cursor()
        return self._ours(self.desk.user32.WindowFromPoint(self.desk.wt.POINT(x, y)))

    def go(self, x: float, y: float) -> None:
        left, top, w, h = self.desk.virtual_screen()
        put = lambda v, start, size: int((v - start) * 65536 / size + 0.5 * 65536 / size)  # noqa: E731
        px, py = round(self.left + x), round(self.top + y)
        U = type(self.desk.INPUT().u)
        self.desk._send(self.desk.INPUT(type=0, u=U(mi=self.desk.MOUSEINPUT(dx=put(px, left, w), dy=put(py, top, h), mouseData=0, dwFlags=0xC001))))      # MOVE | ABSOLUTE | VIRTUALDESK

    def where(self) -> tuple[float, float]:
        x, y = self.desk.cursor()
        return x - self.left, y - self.top


def do(lines: list[str], hand: Any, scale: float = 1.0) -> dict[str, Any]:
    """Does the lines. `scale`: how much smaller than the window the picture is in which the places were read."""
    from agentoodle.mcp_servers.computer import VK

    started = time.monotonic()
    try:
        steps = read(lines, hand.width * scale, hand.height * scale)
    except Unreadable as exc:
        return {"ok": False, "error": f"Nothing was done. {exc}"}
    if not steps:
        return {"ok": False, "error": f"Nothing was done: no line was given. {HOW}"}
    desk, home, buttons, keys, last, line = hand.desk, hand.desk.cursor(), [], [], None, 0

    def stop(why: str) -> dict[str, Any]:
        return {"ok": False, "lines_done": line - 1, "error": f"Stopped in line {line} (\"{str(lines[line - 1])[:80]}\"): {why} What came before it was done."}

    try:
        for line, what, on in steps:
            if last and (abs(hand.where()[0] - last[0]) > SLIP or abs(hand.where()[1] - last[1]) > SLIP):
                return stop("the person moved the mouse themselves, so it was left to them.")
            if what == "move":
                to = (on[0] / scale, on[1] / scale)
                if buttons and last:
                    far = max(abs(to[0] - last[0]), abs(to[1] - last[1]))
                    for n in range(1, int(far // STEP) + 1):
                        hand.go(last[0] + (to[0] - last[0]) * n * STEP / far, last[1] + (to[1] - last[1]) * n * STEP / far)
                        time.sleep(0.001)
                hand.go(*to)
                last = to
                time.sleep(0.002 if buttons else 0.004)
            elif what == "down":
                if not hand.under():
                    return stop("another window lies over this place, so nothing was pressed there.")
                desk.mouse(BUTTONS[on][0])
                buttons.append(on)
                time.sleep(0.01)
            elif what == "up":
                desk.mouse(BUTTONS[on][1])
                buttons = [b for b in buttons if b != on]
                time.sleep(0.02)
            elif what == "wheel":
                if not hand.under():
                    return stop("another window lies over this place.")
                desk.mouse(0x0800, -120 * on)
                time.sleep(0.02)
            elif what in {"key", "type"}:
                if not hand.in_front():
                    return stop("the window is not in front any more, and the keys would have gone somewhere else.")
                if what == "type":
                    desk.type_text(on)
                else:
                    desk.key_vk(VK[on], up=False)
                    keys.append(on)
                time.sleep(0.01)
            elif what == "free":
                desk.key_vk(VK[on], up=True)
                keys = [k for k in keys if k != on]
                time.sleep(0.01)
            else:
                time.sleep(on / 1000)
        return {"ok": True, "lines_done": len(lines), "took_ms": round((time.monotonic() - started) * 1000)}
    except OSError as exc:
        return stop(f"{exc}.")
    finally:                                          # whatever happened: nothing stays pressed, and the pointer is where the person left it
        for b in buttons:
            desk.mouse(BUTTONS[b][1])
        for k in reversed(keys):
            desk.key_vk(VK[k], up=True)
        if last and abs(hand.where()[0] - last[0]) <= SLIP and abs(hand.where()[1] - last[1]) <= SLIP:
            desk.move(*home)


def by_hand(window_id: int, lines: list[str], picture_width: float = 0) -> dict[str, Any]:
    from agentoodle.mcp_servers import computer

    desk = computer.WindowsDesktop()
    if not desk.user32.IsWindow(desk.wt.HWND(window_id)) or desk.user32.IsIconic(desk.wt.HWND(window_id)):
        return {"ok": False, "error": "Nothing was done: the window is closed or lies in the taskbar."}
    hand = Hand(desk, window_id)
    return do(lines, hand, picture_width / hand.width if picture_width and hand.width else 1.0)
