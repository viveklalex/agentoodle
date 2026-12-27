"""A window that others cover wholly is not drawn: a page in it goes on, but tells the old state, for minutes. An agent clicked, saw no change, and clicked again and again (2026-12-27).
Two pixels of it that nobody covers are enough for the program to draw and to tell what is there now. So for the moment of reading the window comes on top, cut down to these two pixels; nothing else of it is seen,
the keyboard stays where the person is, and then it goes back whole to its place. If nobody takes it back, it goes by itself."""
from __future__ import annotations

import atexit
import ctypes
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

LONGEST = 10.0                       # seconds until it goes back by itself: whoever asked for it is gone
_STAY = 0x0013                       # no move, no size, no focus
_out: dict[int, tuple[list[int], threading.Timer]] = {}
_lock = threading.RLock()


def _api():
    u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    p, i = ctypes.c_void_p, ctypes.c_int
    g.CreateRectRgn.restype, g.CreateRectRgn.argtypes = p, [i] * 4
    g.CombineRgn.argtypes, g.DeleteObject.argtypes = [p, p, p, i], [p]
    u.SetWindowRgn.argtypes, u.SetWindowPos.argtypes = [p, p, ctypes.c_bool], [p, p, i, i, i, i, ctypes.c_uint]
    u.GetWindow.restype, u.GetWindow.argtypes, u.GetForegroundWindow.restype = p, [p, ctypes.c_uint], p
    u.GetWindowRect.argtypes, u.GetWindowLongW.argtypes, u.GetWindowRgn.argtypes = [p, ctypes.POINTER(wintypes.RECT)], [p, i], [p, p]
    for f in (u.IsWindow, u.IsWindowVisible, u.IsIconic):
        f.argtypes = [p]
    return u, g


def _above(u, hwnd: int) -> list[int]:
    """The windows in front of it, the nearest first. While windows move, going from one to the next can lead round in a circle: each counts once. (The list of EnumWindows was wrong at the first look after every change.)"""
    seen: dict[int, bool] = {}
    h = u.GetWindow(hwnd, 3)
    while h and h != hwnd and h not in seen:
        seen[h] = bool(u.IsWindowVisible(h))
        h = u.GetWindow(h, 3)
    return [h for h, shown in seen.items() if shown]


def _opaque(u, h: int) -> bool:
    """One that lets through what is behind it covers nothing. Many programs only carry the mark for it and are as solid as others."""
    style = u.GetWindowLongW(h, -20)
    if style & 0x20 or not style & 0x80000:
        return not style & 0x20
    key, alpha, flags = wintypes.DWORD(), ctypes.c_ubyte(), wintypes.DWORD()
    return bool(u.GetLayeredWindowAttributes(ctypes.c_void_p(h), ctypes.byref(key), ctypes.byref(alpha), ctypes.byref(flags))) and not flags.value & 1 and not (flags.value & 2 and alpha.value < 255)


def _covered(u, g, hwnd: int) -> bool:
    """Whether nothing of it can be seen, because of what lies in front of it."""
    def rect(h: int) -> wintypes.RECT:
        r = wintypes.RECT()
        u.GetWindowRect(h, ctypes.byref(r))
        return r

    mine = rect(hwnd)
    left, top, right, bottom = max(mine.left, x := u.GetSystemMetrics(76)), max(mine.top, y := u.GetSystemMetrics(77)), min(mine.right, x + u.GetSystemMetrics(78)), min(mine.bottom, y + u.GetSystemMetrics(79))
    rest, seen = g.CreateRectRgn(left, top, right, bottom), 2
    try:
        for h in _above(u, hwnd):
            if seen == 1:                                                 # nothing is left
                break
            cloaked = ctypes.c_int()
            ctypes.windll.dwmapi.DwmGetWindowAttribute(ctypes.c_void_p(h), 14, ctypes.byref(cloaked), 4)
            if not u.IsIconic(h) and not cloaked.value and _opaque(u, h):
                r = rect(h)
                part = g.CreateRectRgn(r.left, r.top, r.right, r.bottom)
                seen = g.CombineRgn(rest, rest, part, 4)                  # what is left without it
                g.DeleteObject(part)
        return seen == 1
    finally:
        g.DeleteObject(rest)


def out(window_id: int) -> dict[str, Any]:
    """Two pixels of it on top, when others cover it wholly. "out" says whether that was so."""
    if sys.platform != "win32":
        return {"ok": True, "out": False}
    u, g = _api()
    with _lock:
        if not u.IsWindow(window_id) or not u.IsWindowVisible(window_id) or u.IsIconic(window_id):
            return {"ok": False, "error": "This window is not on the screen."}
        own = g.CreateRectRgn(0, 0, 0, 0)
        shaped = u.GetWindowRgn(window_id, own)                           # 0: it has no shape of its own
        g.DeleteObject(own)
        if window_id in _out or shaped or u.GetWindowLongW(window_id, -20) & 0x8 or u.GetForegroundWindow() == window_id or not _covered(u, g, window_id):
            return {"ok": True, "out": window_id in _out}
        r = wintypes.RECT()
        u.GetWindowRect(window_id, ctypes.byref(r))
        x, y = max(0, -r.left) + 20, max(0, -r.top) + 20                  # a place of it that is on the screen
        before = [h for h in _above(u, window_id) if not u.GetWindowLongW(h, -20) & 0x8 and not u.IsIconic(h) and _opaque(u, h)]      # the layer a driver draws its pointer on goes wherever the window goes
        if not u.SetWindowRgn(window_id, g.CreateRectRgn(x, y, x + 2, y + 2), True):
            return {"ok": False, "error": "Windows did not allow it."}
        timer = threading.Timer(LONGEST, back, [window_id])
        timer.daemon = True
        _out[window_id] = (before, timer)
        timer.start()
        u.SetWindowPos(window_id, -1, 0, 0, 0, 0, _STAY)                  # above all, and then the first of the usual ones
        u.SetWindowPos(window_id, -2, 0, 0, 0, 0, _STAY)
        return {"ok": True, "out": True}


def back(window_id: int) -> dict[str, Any]:
    """Whole again and where it was. When the person has taken it to the front meanwhile, it stays there."""
    with _lock:
        before, timer = _out.pop(window_id, ([], None))
        if timer is None:
            return {"ok": True}
        timer.cancel()
        u, _ = _api()
        near = next((h for h in before if u.IsWindow(h) and u.IsWindowVisible(h)), 0)
        for n in range(20):
            if u.GetForegroundWindow() == window_id or near and near in _above(u, window_id):
                break
            u.SetWindowPos(window_id, near if near and n < 10 else 1, 0, 0, 0, 0, _STAY)       # said to have worked, it stood in front all the same: so it is looked at; 1 is behind all
            if not near:
                break
            time.sleep(0.02)
        u.SetWindowRgn(window_id, None, True)
        return {"ok": True}


@atexit.register
def _all_back() -> None:
    for window_id in list(_out):
        back(window_id)
