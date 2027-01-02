"""What the desktop helper does for the voice: starts and ends the process that hears and speaks, opens the small window that floats over the others, and keeps the little that must be known before the platform is there."""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

DATA = Path(os.environ.get("DESKTOP_HOST_DATA") or Path.home() / ".agentoodle-desktop-host")
MODELS, NOTE, AUDIO = DATA / "voice-models", DATA / "voice.json", DATA / "voice-records"
NEEDS = {"speaking": "kokoro/model.int8.onnx", "hearing along": "zipformer-en/tokens.txt", "hearing whole sentences": "whisper-base.en/model.bin", "noticing speech": "silero/onnx/model.onnx"}
PAGE = os.environ.get("AGENTOODLE_PAGE") or "http://localhost:8001"
TITLE, ASKS = "Agentoodle voice", "may it use the microphone?"
PORT = 8767
# Measured 2027-01-01: numpy sets aside 480 MB for threads nobody here uses; whisper needs 190 MB instead of 1160 without MKL, understands the same and takes 0.08 s longer for a sentence
SPARING = {"OPENBLAS_NUM_THREADS": "1", "CT2_USE_MKL": "0"}
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_lock = threading.Lock()


def _note(**new: Any) -> dict[str, Any]:
    try:
        now = json.loads(NOTE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        now = {}
    if new:
        now.update(new)
        DATA.mkdir(parents=True, exist_ok=True)
        NOTE.write_text(json.dumps(now), encoding="utf-8")
    return now


def _code() -> float:
    return max(p.stat().st_mtime for p in Path(__file__).parent.glob("*.py"))


def _answers() -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def missing() -> list[str]:
    return [what for what, file in NEEDS.items() if not (MODELS / file).is_file()]


def _ours(pid: int) -> bool:
    """Whether this number still is the process we started, and not one that got the number later."""
    if os.name != "nt" or not pid:
        return False
    said = subprocess.run(["powershell", "-NoProfile", "-Command", f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"], capture_output=True, text=True, creationflags=HIDDEN)
    return "agentoodle.voice.server" in (said.stdout or "")


def stop() -> bool:
    pid = int(_note().get("pid") or 0)
    if not _ours(pid):
        return False
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=HIDDEN)
    _note(pid=0)
    return True


def start(token: str) -> dict[str, Any]:
    if gone := missing():
        return {"ok": False, "error": f"The speech models are not on this computer: {', '.join(gone)}."}
    with _lock:
        if _answers():
            if _note().get("code") == _code():
                return {"ok": True, "port": PORT}
            stop()                                              # it runs with what was written before an update
            time.sleep(0.5)
        exe = Path(sys.executable).with_name("pythonw.exe")
        made = subprocess.Popen([str(exe if exe.exists() else sys.executable), "-m", "agentoodle.voice.server", "--port", str(PORT)], cwd=str(Path(__file__).resolve().parents[2]),
                                env={**os.environ, **SPARING, "DESKTOP_HOST_TOKEN": token, "PYTHONPATH": str(Path(__file__).resolve().parents[2])}, creationflags=HIDDEN)
        _note(pid=made.pid, code=_code())
        for _ in range(60):
            if _answers():
                return {"ok": True, "port": PORT}
            if made.poll() is not None:
                break
            time.sleep(0.1)
    return {"ok": False, "error": "The speech service did not start. What it said stands in voice.log in the folder of the desktop helper."}


# ------------------------------------------------------------------ the window that floats
def _edge() -> str:
    for p in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        if Path(p).is_file():
            return p
    return shutil.which("msedge") or shutil.which("chrome") or ""


def _window() -> int:
    if os.name != "nt":
        return 0
    user, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(h, _):
        text = ctypes.create_unicode_buffer(200)
        user.GetWindowTextW(ctypes.c_void_p(h), text, 200)
        if text.value.startswith(TITLE) and user.IsWindowVisible(ctypes.c_void_p(h)):
            found.append(h)
        return True
    user.EnumWindows(each, None)
    return found[0] if found else 0


def _title(h: int) -> str:
    text = ctypes.create_unicode_buffer(200)
    ctypes.windll.user32.GetWindowTextW(ctypes.c_void_p(h), text, 200)
    return text.value


def _out_of_sight(h: int) -> None:
    """The page that holds the microphone lies beside the screen and not in the task bar: what one sees of it is the round (orb.py). Only while the browser asks for the microphone it is shown. Ends with the window."""
    user, seen = ctypes.windll.user32, None
    window = ctypes.c_void_p(h)
    user.GetWindowLongPtrW.restype, user.GetWindowLongPtrW.argtypes, user.SetWindowLongPtrW.argtypes = ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int], [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    while user.IsWindow(window):
        asks = ASKS in _title(h)
        if asks != seen:
            user.ShowWindow(window, 0)
            style = user.GetWindowLongPtrW(window, -20)
            user.SetWindowLongPtrW(window, -20, style & ~0x80 if asks else style | 0x80)
            user.SetWindowPos(window, None, *((200, 160) if asks else (-4000, -4000)), 520, 360, 0x0014)
            user.ShowWindow(window, 5 if asks else 8)
            seen = asks
        time.sleep(0.3)


def _give_back(was: int) -> None:
    """A browser that starts takes the front for itself: what the person was at comes back."""
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = ctypes.c_void_p
    for _ in range(4):
        if not was or user.GetForegroundWindow() == was:
            break
        user.keybd_event(0x87, 0, 0, 0)                                          # F24, a key no keyboard has: who gave the last input may bring a window to the front
        user.keybd_event(0x87, 0, 2, 0)
        user.SetForegroundWindow(ctypes.c_void_p(was))
        time.sleep(0.15)


def _strays() -> int:
    """Windows opens the page again after a restart of the computer, without its round: then it is a window nobody asked for, and no new one comes beside it. Ends those of our own profile whose round does not answer."""
    import re
    import socket

    said = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' or Name='chrome.exe'\" | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"], capture_output=True, text=True, errors="replace", creationflags=HIDDEN).stdout or ""
    ended = 0
    for line in said.splitlines():
        round_ = re.search(r"voice\.html#orb=(\d+)\.", line)
        if not round_ or str(DATA / "voice-window").lower() not in line.lower() or " --type=" in line:
            continue
        with socket.socket() as s:
            s.settimeout(0.5)
            if s.connect_ex(("127.0.0.1", int(round_[1]))) == 0:
                continue
        subprocess.run(["taskkill", "/PID", line.split()[0], "/T", "/F"], capture_output=True, creationflags=HIDDEN)
        ended += 1
    return ended


def _round() -> str:
    """Starts the round and gives back what the page needs to find it."""
    import secrets
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    key, exe, src = secrets.token_urlsafe(24), Path(sys.executable).with_name("pythonw.exe"), str(Path(__file__).resolve().parents[2])
    subprocess.Popen([str(exe if exe.exists() else sys.executable), "-m", "agentoodle.voice.orb"], cwd=src, env={**{k: v for k, v in os.environ.items() if k != "DESKTOP_HOST_TOKEN"}, **SPARING, "AGENTOODLE_ORB_PORT": str(port), "AGENTOODLE_ORB_KEY": key, "PYTHONPATH": src}, creationflags=HIDDEN)
    return f"{port}.{key}"


def _tuck(pid: int) -> bool:
    """The browser's window as soon as it is there, before its page has a name: for a few seconds it stood in the task bar (owner, 2027-01-02)."""
    user, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(h, _):
        owner, kind, text = ctypes.c_ulong(), ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(8)
        user.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(owner))
        user.GetClassNameW(ctypes.c_void_p(h), kind, 64)
        user.GetWindowTextW(ctypes.c_void_p(h), text, 8)
        if owner.value == pid and kind.value.startswith("Chrome_WidgetWin") and text.value:
            found.append(h)
        return True
    user.EnumWindows(each, None)
    user.GetWindowLongPtrW.restype, user.GetWindowLongPtrW.argtypes, user.SetWindowLongPtrW.argtypes = ctypes.c_ssize_t, [ctypes.c_void_p, ctypes.c_int], [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
    for h in found:
        user.ShowWindow(ctypes.c_void_p(h), 0)
        user.SetWindowLongPtrW(ctypes.c_void_p(h), -20, user.GetWindowLongPtrW(ctypes.c_void_p(h), -20) & ~0x40000 | 0x80)
        user.SetWindowPos(ctypes.c_void_p(h), None, -4000, -4000, 520, 360, 0x0014)
        user.ShowWindow(ctypes.c_void_p(h), 8)
    return bool(found)


def _no_ball() -> int:
    """Ends every round whose page is gone: one that was shut before its page had found it stood there for a minute, and the next one beside it."""
    user, found = ctypes.windll.user32, set()

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def each(h, _):
        owner, kind = ctypes.c_ulong(), ctypes.create_unicode_buffer(64)
        user.GetClassNameW(ctypes.c_void_p(h), kind, 64)
        if kind.value == "AgentoodleOrb":
            user.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(owner))
            found.add(owner.value)
        return True
    user.EnumWindows(each, None)
    for pid in found:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=HIDDEN)
    return len(found)


_ONE = threading.Lock()                 # pressed twice, the second press waits and finds the window the first one opened: two balls stood there (2027-01-02)


def widget(what: str) -> dict[str, Any]:
    with _ONE:
        return _widget(what)


def _widget(what: str) -> dict[str, Any]:
    h = _window()
    was = ctypes.windll.user32.GetForegroundWindow() if what == "open" and not h else 0        # before the new window takes the front for itself
    if what == "close":
        if h:
            ctypes.windll.user32.PostMessageW(ctypes.c_void_p(h), 0x0010, 0, 0)
        _no_ball()
        return {"ok": True, "open": False}
    if what == "open" and not h:
        if not (edge := _edge()):
            return {"ok": False, "error": "Neither Edge nor Chrome is installed here; the small window needs one of them."}
        _strays()
        _no_ball()
        quiet = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)           # its first window comes hidden, and is shown once it is out of the task bar
        browser = subprocess.Popen([edge, f"--app={PAGE}/static/voice.html#orb={_round()}", f"--user-data-dir={DATA / 'voice-window'}", "--window-size=520,360", "--window-position=-4000,-4000", "--no-first-run", "--no-default-browser-check", "--disable-sync",
                          "--autoplay-policy=no-user-gesture-required", "--disable-background-timer-throttling", "--disable-renderer-backgrounding", "--disable-backgrounding-occluded-windows",
                          "--disable-features=msEdgeSidebarV2,Translate,CalculateNativeWinOcclusion", *([os.environ["AGENTOODLE_WIDGET_ARGS"]] if os.environ.get("AGENTOODLE_WIDGET_ARGS") else [])], startupinfo=quiet)
        tucked, until = False, time.monotonic() + 30             # the first time after a start the browser takes long
        while time.monotonic() < until and not (h := _window()):
            tucked = tucked or _tuck(browser.pid)
            time.sleep(0.1 if tucked else 0.01)
        if not h:
            _no_ball()
            return {"ok": False, "error": "The small window did not open."}
        threading.Thread(target=_out_of_sight, args=(h,), daemon=True, name="voice page").start()
        time.sleep(0.5)
        if ASKS not in _title(h):
            _give_back(was)
    return {"ok": True, "open": bool(h)}


def show(where: str) -> dict[str, Any]:
    """A page of the platform in the person's usual browser."""
    import webbrowser

    if not where.startswith("#/") or any(c in where for c in " \"'<>\\&|"):
        return {"ok": False, "error": "Only pages of the platform are opened here."}
    return {"ok": bool(webbrowser.open(f"{PAGE}/{where}"))}


def at_start() -> None:
    """Called when the helper begins. Only after the person switched it on, and only when the computer has just been started."""
    if os.name == "nt" and ctypes.windll.kernel32.GetTickCount64() < 15 * 60 * 1000:
        def soon() -> None:
            import urllib.request

            for _ in range(120):                                # the platform needs a while after a start
                try:
                    with urllib.request.urlopen(PAGE, timeout=3):
                        break
                except OSError:
                    time.sleep(5)
            if _note().get("widget_at_start"):
                widget("open")
            else:
                _strays()
        threading.Thread(target=soon, daemon=True, name="voice window").start()


# ------------------------------------------------------------------ recorded sound, when the person wants any
def audio(delete: bool = False) -> dict[str, Any]:
    files = sorted(AUDIO.glob("*.wav")) if AUDIO.is_dir() else []
    if delete:
        for f in files:
            f.unlink(missing_ok=True)
        files = []
    return {"ok": True, "files": len(files), "bytes": sum(f.stat().st_size for f in files)}


def run(op: str, body: dict[str, Any], token: str) -> dict[str, Any]:
    if op == "status":
        return {"ok": True, "runs": _answers(), "missing": missing(), "window": bool(_window()), "widget_at_start": bool(_note().get("widget_at_start")), "audio": audio()}
    if op == "start":
        return start(token)
    if op == "stop":
        return {"ok": True, "stopped": stop()}
    if op == "widget":
        return widget(str(body.get("what") or "open"))
    if op == "at_start":
        return {"ok": True, "widget_at_start": _note(widget_at_start=bool(body.get("on")))["widget_at_start"]}
    if op == "show":
        return show(str(body.get("open") or ""))
    if op == "models":
        from agentoodle.voice import store

        return store.run(body)
    if op == "delete_audio":
        return audio(delete=True)
    return {"ok": False, "error": "There is no such thing to do."}
