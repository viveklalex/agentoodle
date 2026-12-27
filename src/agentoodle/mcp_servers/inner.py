"""Where the page of a window really is. Many programs are a frame of their own around a browser part that belongs to another process (WhatsApp, Teams, the new Outlook). Asked for its
controls, the frame told nothing after 18 seconds, at every look, and the work went on by pictures; the window of the browser part tells all of them in a third of a second (2026-12-27)."""
from __future__ import annotations

import time
from typing import Any, NamedTuple

PAGE = "Chrome_RenderWidgetHostHWND"      # the class every such browser part gives the window that holds its page
FRAME = "Chrome_WidgetWin"                # and of the mark, of no size, that it leaves in the window it is shown in
COMING = 4.0                              # seconds a page that is still loading is waited for, once for each window
_waited: set[int] = set()


class Win(NamedTuple):
    id: int
    kind: str
    pid: int
    box: tuple[int, int, int, int]          # left, top, right, bottom on the screen
    parent: int = 0


def _area(b: tuple[int, int, int, int]) -> int:
    return max(0, b[2] - b[0]) * max(0, b[3] - b[1])


def _within(a: tuple[int, int, int, int], b: tuple[int, int, int, int], slack: int = 12) -> bool:
    return a[0] >= b[0] - slack and a[1] >= b[1] - slack and a[2] <= b[2] + slack and a[3] <= b[3] + slack


def choose(host: Win, tops: list[Win], pages: list[Win], parents: dict[int, int]) -> Win | None:
    """The page shown in this window: held by a process this program started, in its place, and most of what it shows. None when it could just as well be that of another window."""
    def started_by(pid: int) -> bool:
        seen: set[int] = set()
        while pid and pid not in seen:
            if pid == host.pid:
                return True
            seen.add(pid)
            pid = parents.get(pid, 0)
        return False
    holders = {t.id: t for t in tops if t.pid != host.pid and _within(t.box, host.box) and _area(t.box) * 2 > _area(host.box)}
    fit = [p for p in pages if p.parent in holders and started_by(p.pid)]
    if len({p.parent for p in fit}) != 1 or any(t.id != host.id and t.pid == host.pid and _area(t.box) and _within(holders[fit[0].parent].box, t.box) for t in tops):
        return None
    return max(fit, key=lambda p: _area(p.box))


def _parents() -> dict[int, int]:
    import ctypes
    from ctypes import wintypes as wt

    class Entry(ctypes.Structure):
        _fields_ = [("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD), ("heap", ctypes.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD), ("parent", wt.DWORD), ("priority", wt.LONG),
                    ("flags", wt.DWORD), ("name", wt.WCHAR * 260)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(Entry)]
    k.CloseHandle.argtypes = [wt.HANDLE]
    snap, e, found = k.CreateToolhelp32Snapshot(2, 0), Entry(), {}
    e.size = ctypes.sizeof(Entry)
    try:
        more = k.Process32FirstW(snap, ctypes.byref(e))
        while more:
            found[e.pid] = e.parent
            more = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return found


def of(window_id: int) -> dict[str, Any]:
    """The window that holds the page of this one, and by how much its corner lies inside; without `page` there is none."""
    end = time.monotonic() + (0 if window_id in _waited else COMING)
    while True:
        found, coming = _look(window_id)
        if found.get("page") or not coming or time.monotonic() > end:
            _waited.add(window_id)
            return found
        time.sleep(0.05)


def _look(window_id: int) -> tuple[dict[str, Any], bool]:
    """What is there now, and whether a page is still to come."""
    import ctypes
    from ctypes import wintypes as wt

    u = ctypes.WinDLL("user32", use_last_error=True)
    visit_type = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    u.EnumWindows.argtypes, u.EnumChildWindows.argtypes = [visit_type, wt.LPARAM], [wt.HWND, visit_type, wt.LPARAM]
    u.GetWindowRect.argtypes, u.GetClassNameW.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)], [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.GetWindowThreadProcessId.argtypes, u.GetWindowTextW.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)], [wt.HWND, wt.LPWSTR, ctypes.c_int]
    u.IsWindowVisible.argtypes = u.IsWindow.argtypes = u.IsIconic.argtypes = [wt.HWND]
    if not u.IsWindow(window_id) or u.IsIconic(window_id):
        return {"ok": True}, False

    def told(h: int, parent: int = 0) -> Win:
        name, pid, r = ctypes.create_unicode_buffer(120), wt.DWORD(), wt.RECT()
        u.GetClassNameW(h, name, 120)
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        u.GetWindowRect(h, ctypes.byref(r))
        return Win(int(h), name.value, pid.value, (r.left, r.top, r.right, r.bottom), parent)
    tops: list[Win] = []

    def top(h, _):
        if u.IsWindowVisible(h) and not u.IsIconic(h):
            tops.append(told(h))
        return True
    u.EnumWindows(visit_type(top), 0)
    host, pages, marks = told(window_id), [], []

    def mark(h, _):
        w = told(h)
        if w.kind.startswith(FRAME) and _area(w.box) <= 4:
            marks.append(w)
        return True
    u.EnumChildWindows(window_id, visit_type(mark), 0)
    if not marks:                          # an ordinary window: nothing to look for
        return {"ok": True}, False
    for t in tops:
        if t.pid != host.pid and _within(t.box, host.box):
            def child(h, _, t=t):
                w = told(h, t.id)
                if w.kind == PAGE and u.IsWindowVisible(h):
                    pages.append(w)
                return True
            u.EnumChildWindows(t.id, visit_type(child), 0)
    page = choose(host, tops, pages, _parents()) if pages else None
    if page is None:
        return {"ok": True}, not pages
    seen, title = wt.RECT(), ctypes.create_unicode_buffer(500)
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(wt.HWND(window_id), 9, ctypes.byref(seen), ctypes.sizeof(seen)):     # without the unseen border, as its picture shows it
        seen = wt.RECT(*host.box)
    u.GetWindowTextW(window_id, title, 500)
    return {"ok": True, "page": page.id, "pid": page.pid, "x": page.box[0] - seen.left, "y": page.box[1] - seen.top, "title": title.value}, False
