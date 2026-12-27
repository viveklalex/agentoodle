"""Mouse and keyboard as a person's hand uses them: go somewhere, press, hold, move along any way, let go, turn the wheel, hold a key meanwhile, type. The lines are read as a whole before
the first one is done, and then done without a pause, so that a gesture takes as long as the hand and not as long as a talk about it. An agent that could only click and type gave up before
a drawing program, and nothing could be moved, marked or pulled anywhere (2026-12-27)."""
from __future__ import annotations

import time
from typing import Any

HOW = ("move X Y [X Y ...]: go there, along these points (to point at something shows what opens then); down / up [left|right|middle]: press a button of the mouse and keep it, let it go; "
       "click X Y, double X Y, right X Y, middle X Y; drag X Y X Y [X Y ...]: press at the first point, move along the others with the button held, let go at the last one (moves things, marks, pulls a slider, "
       "draws one stroke: many points make a curve); wheel N [X Y]: N notches down, -N up; press ctrl+s: keys together; hold shift / free shift: a key that stays down meanwhile; type TEXT; wait MS")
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
            add(("move", at[0]), ("wait", 20), ("down", "left"), ("wait", 20), *(("move", p) for p in at[1:]), ("wait", 20), ("up", "left"))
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
                time.sleep(0.004)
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
