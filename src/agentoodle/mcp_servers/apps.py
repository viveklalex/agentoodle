"""The programs installed on this computer, and opening one of them. Asking Windows for the list takes four seconds, and an agent that had no direct way needed 112 seconds to open a
browser (2026-12-26): so the list is kept in memory here, and a program is opened by its entry in it. Only what is installed is opened, never a file somebody names."""
from __future__ import annotations

import configparser
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FRESH = 600                  # seconds after which the list is read again, beside the work
ANOTHER = 8.0               # and when a further window is what is wanted: Paint needed longer than a second, and a drawing was made over the one that was there (2026-12-27)
_one_window: set[str] = set()                             # programs that have only the one: they are not waited for again
AGAIN = 1.0                  # seconds in which a program that is open already shows something new, if it does
SETTLE = 0.6                # so long a program may push itself to the front after its window has come
HANDS = 2.0                                               # seconds since the last key or movement of the mouse: the person is at work
WINDOW = 4.0                 # seconds to wait for the window of a program that is not even running; it is told as soon as it is there
SEEN = "It is open: its window was seen on the screen. If the request only asked to open it, opening is done. If further clicking, typing, dragging, or drawing inside it is needed, use `screen_act` (optionally computing exact batch coordinates with `code` first and passing `actions_file` to `screen_act(action='batch')`) — never call `pyautogui`/`win32gui` inside `code`."
COMING = 25.0                # and of one that runs: it is still starting. WhatsApp needed more than four seconds, and the agent looked for it for three minutes while it stood on the screen (2026-12-27)

_known: dict[str, dict[str, str]] = {}      # name -> what the system opens it by, and its program where there is one
_read_at = 0.0
_reading = threading.Lock()


def _windows() -> dict[str, dict[str, str]]:
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "[Console]::OutputEncoding=[Text.Encoding]::UTF8; (New-Object -ComObject Shell.Application).NameSpace('shell:AppsFolder').Items() | "
                          "ForEach-Object { [pscustomobject]@{Name=$_.Name;By=$_.Path;Program=$_.ExtendedProperty('System.Link.TargetParsingPath')} } | ConvertTo-Json -Compress"],
                         capture_output=True, timeout=60, creationflags=0x08000000).stdout.decode("utf-8", "replace")       # CREATE_NO_WINDOW
    got = json.loads(out or "[]")
    return {a["Name"]: {"by": a["By"], "program": a.get("Program") or ""} for a in ([got] if isinstance(got, dict) else got) if a.get("Name") and a.get("By")}


def _mac(places: list[Path] | None = None) -> dict[str, dict[str, str]]:
    places = places or [Path("/Applications"), Path("/System/Applications"), Path.home() / "Applications"]
    return {p.stem: {"by": str(p), "program": str(p)} for place in reversed(places) for p in [*place.glob("*.app"), *place.glob("*/*.app")]}


def _linux(places: list[Path] | None = None) -> dict[str, dict[str, str]]:
    data = [os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share"), *(os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":"),
            "/var/lib/flatpak/exports/share", "/var/lib/snapd/desktop"]
    found: dict[str, dict[str, str]] = {}
    for place in reversed(places or [Path(d) / "applications" for d in data]):
        for file in place.glob("*.desktop"):
            entry = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                entry.read(file, encoding="utf-8")
                about = entry["Desktop Entry"]
            except (configparser.Error, KeyError, OSError, UnicodeDecodeError):
                continue
            if about.get("Name") and about.get("Type", "Application") == "Application" and about.get("NoDisplay", "false").lower() != "true":
                found[about["Name"]] = {"by": str(file), "program": str(file)}
    return found


def installed(anew: bool = False) -> dict[str, dict[str, str]]:
    global _known, _read_at
    with _reading:
        if anew or not _known:
            _known = (_windows if os.name == "nt" else _mac if sys.platform == "darwin" else _linux)() or _known
            _read_at = time.monotonic()
    return _known


def ready() -> None:
    """Read the list beside the work, so that nobody waits for it."""
    threading.Thread(target=lambda: installed(anew=True), daemon=True, name="installed programs").start()


def _short_name(name: str, known: dict[str, Any], place: Path | None = None) -> list[str]:
    """The program behind a name one types to run it: "mspaint" is called Paint in the list, and looking for the first took ten seconds in vain (2026-12-27). Windows keeps these names in a folder of each package."""
    word = name.casefold().strip().removesuffix(".exe")
    if not re.fullmatch(r"[\w.+-]+", word):
        return []
    place = place or Path(os.environ.get("LOCALAPPDATA") or "-") / "Microsoft" / "WindowsApps"
    families = {p.parent.name.casefold() for p in place.glob("*/*.exe") if p.stem.casefold() == word}
    return [n for n, app in known.items() if app["by"].split("!")[0].casefold() in families or Path(app.get("program") or "-").stem.casefold() == word][:1]


def meant(name: str, known: dict[str, Any]) -> list[str]:
    """The programs a name can mean: the one called so, or else all that have its words. Which of several is meant, the agent decides."""
    wanted = " ".join(name.casefold().removesuffix(".exe").split())
    same = [n for n in known if " ".join(n.casefold().split()) == wanted]
    return same[:1] or [n for n in known if wanted and all(w in n.casefold() for w in wanted.split())]


def _start(app: dict[str, str] | None, address: str, another: bool = False) -> None:
    """Open an address as a new tab in the current browser window by default, or in a new window when ``another=True``."""
    if os.name == "nt":
        if app is None:
            os.startfile(address)  # noqa: S606 - a web address, in the browser the person chose
        elif address:
            cmd = [app["program"], *(["--new-window"] if another else []), address]
            subprocess.Popen(cmd, close_fds=True)
        else:
            os.startfile(f"shell:AppsFolder\\{app['by']}")  # noqa: S606 - an entry of the start menu
    elif sys.platform == "darwin":
        subprocess.Popen(["open", *(["-a", app["by"]] if app else []), *([address] if address else [])])
    else:
        subprocess.Popen(["gio", "launch", app["by"], *([address] if address else [])] if app else ["xdg-open", address], start_new_session=True)


def _usual_browser() -> str:
    """The program of the browser the person chose for web addresses, as Windows has it written down."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice") as k:
            kind = winreg.QueryValueEx(k, "ProgId")[0]
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{kind}\shell\open\command") as k:
            line = winreg.QueryValueEx(k, "")[0]
    except OSError:
        return ""
    found = re.match(r'\s*"([^"]+\.exe)"|\s*(\S+\.exe)', line, re.I)
    program = (found.group(1) or found.group(2)) if found else ""
    return program if os.path.isfile(program) else ""


def _desk() -> Any:
    if os.name != "nt":
        return None
    from agentoodle.mcp_servers.computer import WindowsDesktop

    return WindowsDesktop()


def _plain(address: str) -> str:
    """A web address and nothing else: a switch for the program or a file cannot come in this way."""
    whole = address.strip() if "://" in address else f"https://{address.strip()}" if address.strip() else ""
    parts = urlsplit(whole)
    _ = parts.port                                             # raises where what stands there is no port
    if whole and (parts.scheme not in {"http", "https"} or not re.fullmatch(r"\w[\w.-]*|[0-9a-f:]+", parts.hostname or "") or any(c.isspace() or c in "\"'<>" for c in whole)):
        raise ValueError(f"{address!r} is not a web address")
    return whole


def open_app(name: str = "", address: str = "", in_front: bool = True, another: bool = False) -> dict[str, Any]:
    began = time.monotonic()
    try:
        address = _plain(address)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not name.strip() and not address:
        return {"ok": False, "error": "Give the name of a program, a web address, or both."}
    known = installed() if name.strip() else {}
    found = (meant(name, known) or _short_name(name, known)) if name.strip() else [""]
    if not found:                                             # installed a moment ago?
        known = installed(anew=True)
        found = meant(name, known) or _short_name(name, known)
    elif found[0] and time.monotonic() - _read_at > FRESH:
        ready()
    if len(found) != 1:
        return {"ok": False, "error": f"Several programs can be meant by {name!r}; call again with the exact name." if found else f"No installed program is called {name!r}. These are installed; call again with the exact name.",
                "installed": sorted(found or known)}
    app = known.get(found[0])
    if app is None and (own := _usual_browser()):             # an address alone: the browser they use, watched like any other program
        app = {"by": own, "program": own}
    if address and app and not app["program"]:
        return {"ok": False, "error": f"{found[0]} cannot be handed an address this way."}
    desk = _desk()
    its = _windows_of(desk, app, found[0])
    before = {w["handle"]: w["minimized"] for w in desk.windows()} if desk else {}
    titles = {w["handle"]: w["title"] for w in desk.windows()} if desk and address else {}
    front = desk.user32.GetForegroundWindow() if desk else 0
    _start(app, address, another)
    out: dict[str, Any] = {"ok": True, "opened": found[0] or "the person's own browser", **({"address": address} if address else {})}
    if desk is None or app is None:
        return {**out, "note": "The system was told to open it."}
    started = time.monotonic()
    while (gone := time.monotonic() - started) < (ANOTHER + 1 if another else WINDOW) or gone < COMING and _running(app):
        now = desk.windows()
        shown = next((w for w in now if its(w) and (w["handle"] not in before or before[w["handle"]] and not w["minimized"] or address and w["title"] != titles.get(w["handle"])
                                                    or w["handle"] == desk.user32.GetForegroundWindow() != front)), None)
        if shown:
            busy = in_front and _busy(desk)
            if in_front and not busy:
                _to_front(desk, shown["handle"])
            else:
                _stay_with(desk, front, shown["handle"], before)
            if busy:                                  # what the person was writing would have gone on in the new window
                out["note"] = f"{SEEN} The person was typing or clicking in another window just then, so it opened behind that. Tell them so."
            elif not in_front and front not in (0, shown["handle"]):
                out["note"] = f"{SEEN} It stays behind the window the person is in."
            else:
                out["note"] = f"{SEEN} Its window is now in front."
            return {**out, "window": {"window_id": shown["handle"], "title": shown["title"], "pid": shown["pid"]}, "after_ms": round((time.monotonic() - began) * 1000)}
        if time.monotonic() - started > (ANOTHER if another and app["by"] not in _one_window else AGAIN) and any(w["handle"] in before and its(w) for w in now):
            if another:
                _one_window.add(app["by"])
            break                                             # it was open and shows nothing new: a second window does not come any more
        time.sleep(0.02 if gone < WINDOW else 0.1)
    there = [w for w in desk.windows() if its(w)]
    if there:                                                 # it was open already and showed nothing new
        busy = in_front and _busy(desk)
        in_front = in_front and not busy                      # what the person is writing would go on in that window
        if in_front:
            _to_front(desk, there[0]["handle"])
        return {**out, "window": {"window_id": there[0]["handle"], "title": there[0]["title"], "pid": there[0]["pid"]},
                "note": SEEN + (" The address was handed to it" if address else " It was open already, and this is that window with what is in it, not a new one" if another else " It was open already") + ("; its window is in front now." if in_front else "; it was left where it is, because the person was typing or clicking in another window just then. Tell them so." if busy else "; it was left where it is.")}
    if _running(app):
        return {**out, "running": True, "note": "It is open and running; it has not shown a window yet, as programs do that sit beside the clock or start slowly. Its window comes by itself. Opening it is done: tell them so."}
    return {**out, "note": f"It was started, but it is not running and showed no window within {WINDOW:.0f} seconds."}


def close_app(name: str) -> dict[str, Any]:
    """Every window of a program is asked to close, as with the X in its corner. "Close Teams" had no step of its own and was clicked through on the screen, question by question (2026-12-27).
    Nothing is forced: a program that has something unsaved asks the person, and what it asks is told."""
    began = time.monotonic()
    if not name.strip():
        return {"ok": False, "error": "Give the name of a program."}
    desk, known = _desk(), installed()
    if desk is None:
        return {"ok": False, "error": "Windows can only be closed this way on Windows."}
    found = meant(name, known)
    if len(found) > 1:                                        # of several that can be meant, those that are open
        found = [f for f in found if _open_ones(desk, known[f], f)] or found
    if len(found) != 1:
        return {"ok": False, "error": f"Several programs can be meant by {name!r}; call again with the exact name." if found else f"No installed program is called {name!r}.", "installed": sorted(found or known)}
    app = known[found[0]]
    its = _open_ones(desk, app, found[0])
    out: dict[str, Any] = {"ok": True, "program": found[0]}
    if not its:
        return {**out, "closed": [], "note": "It has no window open" + ("; it runs beside the clock, without a window." if _running(app) else ", and it is not running.") + " There is nothing to close."}
    out |= _ask_to_close(desk, its, lambda: _open_ones(desk, app, found[0]))
    if not out["ok"]:
        return out
    return {**out, "note": "It is closed: none of its windows is open any more. There is nothing left to check." + (" It still runs beside the clock, as some programs do." if _running(app) else ""),
            "after_ms": round((time.monotonic() - began) * 1000)}


def close_window(handle: int, pid: int = 0) -> dict[str, Any]:
    """One window is asked to close, as with the X in its corner: what a job had opened goes when the job is over, and the other windows of that program stay. A number Windows has given to something else since is not touched."""
    desk = _desk()
    if desk is None:
        return {"ok": False, "error": "Windows can only be closed this way on Windows."}
    its = [w for w in desk.windows() if w["handle"] == handle and pid in (0, w["pid"])]
    if not its:
        return {"ok": True, "closed": [], "note": "That window is not there any more."}
    return _ask_to_close(desk, its, lambda: [w for w in desk.windows() if w["handle"] == handle])


def _ask_to_close(desk: Any, its: list[dict[str, Any]], still: Any) -> dict[str, Any]:
    """WM_CLOSE to each of these windows. Nothing is forced: a program that has something unsaved asks the person, and stays open."""
    began, front, theirs = time.monotonic(), desk.user32.GetForegroundWindow(), {w["handle"] for w in its}
    if not any([desk.user32.PostMessageW(desk.wt.HWND(w["handle"]), 0x0010, 0, 0) for w in its]):
        return {"ok": False, "closed": [], "still_open": [w["title"] for w in its], "error": "Windows does not let it be closed from here: it runs with the rights of an administrator. Only the person can close it."}
    left = its
    while left and time.monotonic() - began < WINDOW:
        time.sleep(0.02)
        left = still()
        now = desk.user32.GetForegroundWindow()
        if front and front not in theirs and now != front and now in {w["handle"] for w in left}:
            _to_front(desk, front)                            # what it asks before it closes does not take the keyboard from the person
    if left:
        return {"ok": False, "closed": [w["title"] for w in its if w["handle"] not in {x["handle"] for x in left}], "still_open": [w["title"] for w in left],
                "error": "It was asked to close and is still open. Most often it asks something first, about work that is not saved: that is for the person to answer. Tell them; do not force it."}
    return {"ok": True, "closed": [w["title"] for w in its]}


def _open_ones(desk: Any, app: dict[str, str], name: str) -> list[dict[str, Any]]:
    """The windows of a program, by the program that drew them. A title alone is no proof here: a page about it in a browser would be closed too. Only what Windows itself draws the frame of is known by its title."""
    found = []
    for w in desk.windows():
        path = _program_of(w["pid"])
        if _is_of(path, app) or os.path.basename(path).casefold() == "applicationframehost.exe" and _seen(w["title"]).endswith(_seen(name)):
            if w["title"] != "Program Manager":              # the desktop itself is a window of the file explorer
                found.append(w)
    return found


def _windows_of(desk: Any, app: dict[str, str] | None, name: str) -> Any:
    """Tells of a window whether it is one of this program: by the program that drew it, else by its title. Edge writes its name there with a character nobody sees, "Microsoft\u200b Edge"."""
    if desk is None:
        return None
    words = _seen(name)

    def its(window: dict[str, Any]) -> bool:
        return _is_of(_program_of(window["pid"]), app or {}) or words in _seen(window["title"])
    return its


def _is_of(path: str, app: dict[str, str]) -> bool:
    """Whether a program file belongs to this app: the file itself, or for an app of the store, whose entry names only its family, a file in the folder of that family."""
    path = os.path.normcase(path)
    if app.get("program"):
        return path == os.path.normcase(app["program"])
    name, _, maker = app.get("by", "").partition("!")[0].rpartition("_")
    return bool(name and maker) and f"\\{name}_".casefold() in path and f"__{maker}\\".casefold() in path


def _running(app: dict[str, str] | None) -> bool:
    if os.name != "nt" or not app:
        return False
    import ctypes
    from ctypes import wintypes

    numbers, used = (wintypes.DWORD * 8192)(), wintypes.DWORD()
    if not ctypes.WinDLL("psapi").EnumProcesses(ctypes.byref(numbers), ctypes.sizeof(numbers), ctypes.byref(used)):
        return False
    return any(_is_of(p, app) for n in numbers[:used.value // ctypes.sizeof(wintypes.DWORD)] if n and (p := _program_of(n)))


def _seen(text: str) -> str:
    return " ".join("".join(c for c in text if unicodedata.category(c) != "Cf").casefold().split())


def _program_of(pid: int) -> str:
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype, k.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k.OpenProcess(0x1000, False, pid)                # only to ask for its name
    if not handle:
        return ""
    try:
        path, size = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
        return path.value if k.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)) else ""
    finally:
        k.CloseHandle(handle)


def _busy(desk: Any) -> bool:
    """Whether the person is typing or clicking at this moment. Whatever they asked for, a window does not take the keyboard from under their hands."""
    import ctypes

    class Last(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint), ("at", ctypes.c_uint)]

    last = Last(ctypes.sizeof(Last), 0)
    if not desk.user32.GetLastInputInfo(ctypes.byref(last)):
        return False
    return (ctypes.windll.kernel32.GetTickCount() - last.at) % 2**32 < HANDS * 1000


def _stay_with(desk: Any, before: int, handle: int, were_there: Any = ()) -> None:
    """The person goes on in the window they are in: a program that pushes itself to the front as it opens goes behind it again. If they have gone somewhere else meanwhile, that stays."""
    until = time.monotonic() + SETTLE
    while before and before != handle and time.monotonic() < until:
        if desk.user32.GetForegroundWindow() == handle:
            _to_front(desk, before)
        if handle not in were_there and _above(desk, handle, before):
            desk.user32.SetWindowPos(desk.wt.HWND(handle), desk.wt.HWND(before), 0, 0, 0, 0, 0x13)      # no size, no move, no activation: only under the window they are in
        time.sleep(0.02)


def _above(desk: Any, handle: int, other: int) -> bool:
    """Whether a window lies over another: one that did not take the keyboard can still cover what the person reads."""
    order = [w["handle"] for w in desk.windows()]             # Windows names them from the top down
    return handle in order and other in order and order.index(handle) < order.index(other)


def _to_front(desk: Any, handle: int) -> None:
    hwnd = desk.wt.HWND(handle)
    if desk.user32.GetForegroundWindow() == handle:
        return
    if desk.user32.IsIconic(hwnd):
        desk.user32.ShowWindow(hwnd, 9)                       # SW_RESTORE
    try:
        desk.key_vk(0x12, up=False)                           # a key event lets this process take the foreground
        desk.key_vk(0x12, up=True)
    except OSError:
        pass
    desk.user32.SetForegroundWindow(hwnd)
