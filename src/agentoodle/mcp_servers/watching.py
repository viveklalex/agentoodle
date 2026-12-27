"""Files and folders of this computer that somebody watches: what changed is known the moment it happens, and what changed while nobody looked is found by comparing.

The operating system tells of every change (Windows; elsewhere the folder is compared every second). What was there is kept on the drive, so that nothing is lost when the computer
sleeps or the platform is updated. Whoever asks gets everything that changed since what they had before; only when they ask again, saying what they got, it counts as told."""
from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

QUIET = 0.4                  # seconds without a further change: a file that is being written is told once, when it is there
LONGEST = 15.0               # a file that is written all the time (a log) is told after this all the same
UNUSED = 900.0               # seconds nobody asked: it stops listening. What it had known lies on the drive
Mark = tuple[int, int]       # when it was changed, and how big it is


def _mark(path: str) -> Mark | None:
    try:
        s = os.stat(path)
    except OSError:
        return None
    return s.st_mtime_ns, s.st_size


class Watched:
    def __init__(self, path: Path, kept: Path, files: Callable[[Path], Iterable[str]], seen_as: Callable[[str], bool]) -> None:
        """`files`: every file under a folder that counts; `seen_as`: does this path count?"""
        self.path, self.kept, self.files, self.counts = path, kept, files, seen_as
        self.lock, self.more, self.ended = threading.Condition(), int(time.time() * 100), False      # a number of an earlier start never covers a change of this one
        self.asked = time.monotonic()
        self.new = not kept.is_file()
        self.had: dict[str, Mark] = {} if self.new else {k: (v[0], v[1]) for k, v in json.loads(kept.read_text(encoding="utf-8")).items()}
        self.changed: dict[str, tuple[int, Mark | None]] = {}          # path -> (number of the change, what it is now)
        self.first = self.last = 0.0
        self.told = threading.Event()
        self.folder = path if path.is_dir() else path.parent
        self.alone = None if path.is_dir() else os.path.normcase(str(path))
        threading.Thread(target=self._listen, daemon=True, name=f"watch {path.name}").start()
        self.told.wait(5)                                              # first listen, then compare: nothing falls between
        self.compare()
        if self.new:
            with self.lock:
                self.had, self.changed = {**self.had, **{p: m for p, (_, m) in self.changed.items() if m}}, {}
                self._save()

    def _is_mine(self, path: str) -> bool:
        return os.path.normcase(path) == self.alone if self.alone else self.counts(path)

    def _all(self) -> Iterable[str]:
        return [str(self.path)] if self.alone else self.files(self.path)

    def compare(self) -> None:
        now = {p: m for p in self._all() if (m := _mark(p))}
        for p in {*now, *self.had}:
            self._note(p, now.get(p))

    def _note(self, path: str, mark: Mark | None) -> None:
        with self.lock:
            before = self.changed[path][1] if path in self.changed else self.had.get(path)
            if mark == before:
                return
            self.more += 1
            if mark == self.had.get(path):
                self.changed.pop(path, None)                           # it came and went, or is again what it was
            else:
                self.changed[path] = (self.more, mark)
            self.last = time.monotonic()
            self.first = self.first or self.last
            self.lock.notify_all()

    def _save(self) -> None:
        self.kept.parent.mkdir(parents=True, exist_ok=True)
        beside = self.kept.with_suffix(".new")
        beside.write_text(json.dumps(self.had), encoding="utf-8")
        os.replace(beside, self.kept)

    def ask(self, seen: int, wait: float) -> dict[str, Any]:
        """Everything that changed and was not told yet; waits up to `wait` seconds for it. `seen`: the number the last answer had, whose changes are done with."""
        self.asked, until = time.monotonic(), time.monotonic() + wait
        with self.lock:
            done = {p: m for p, (n, m) in self.changed.items() if n <= seen}
            if done:
                for p, m in done.items():
                    self.changed.pop(p)
                    self.had.pop(p, None)
                    if m:
                        self.had[p] = m
                self.first = self.last if self.changed else 0.0
                self._save()
            while True:
                now = time.monotonic()
                if self.changed and (now - self.last >= QUIET or now - self.first >= LONGEST):
                    break
                left = (QUIET - (now - self.last)) if self.changed else until - now
                if left <= 0:
                    return {"ok": True, "seen": self.more, "files": len(self.had), "changes": []}
                self.lock.wait(left)
            return {"ok": True, "seen": self.more, "files": len(self.had), "changes": [
                {"path": p, "what": "deleted" if m is None else "changed" if p in self.had else "new", **({"bytes": m[1], "at": m[0] / 1e9} if m else {})} for p, (_, m) in sorted(self.changed.items())]}

    # ------------------------------------------------------------------ hearing of it
    def _over(self) -> bool:
        if time.monotonic() - self.asked > UNUSED:
            self.ended = True
        return self.ended

    def _listen(self) -> None:
        if os.name == "nt":
            try:
                return self._windows()
            except Exception:  # noqa: BLE001 - a network drive that does not tell, a folder that was moved away: then it is compared
                pass
        self.told.set()
        while not self._over():
            time.sleep(1)
            self.compare()

    def _windows(self) -> None:
        import pywintypes
        import win32con
        import win32event
        import win32file

        inside = win32file.CreateFile(str(self.folder), 0x0001, win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE, None, win32con.OPEN_EXISTING,
                                      win32con.FILE_FLAG_BACKUP_SEMANTICS | win32con.FILE_FLAG_OVERLAPPED, None)
        try:
            buffer, asked = win32file.AllocateReadBuffer(64 * 1024), pywintypes.OVERLAPPED()
            asked.hEvent = win32event.CreateEvent(None, True, False, None)
            what = win32con.FILE_NOTIFY_CHANGE_FILE_NAME | win32con.FILE_NOTIFY_CHANGE_DIR_NAME | win32con.FILE_NOTIFY_CHANGE_SIZE | win32con.FILE_NOTIFY_CHANGE_LAST_WRITE
            while not self.ended:
                win32file.ReadDirectoryChangesW(inside, buffer, self.alone is None, what, asked)
                self.told.set()
                while win32event.WaitForSingleObject(asked.hEvent, 5000) == win32con.WAIT_TIMEOUT:
                    if self._over():
                        win32file.CancelIo(inside)
                        return
                size = win32file.GetOverlappedResult(inside, asked, True)
                win32event.ResetEvent(asked.hEvent)
                told = win32file.FILE_NOTIFY_INFORMATION(buffer, size) if size else []
                if not told:                                           # more happened at once than fits
                    self.compare()
                for _, name in told:
                    path = str(self.folder / name)
                    if os.path.isdir(path) or self.alone is None and not os.path.exists(path) and any(p.startswith(path + os.sep) for p in self.had):
                        self.compare()                                 # a whole folder came or went
                        break
                    if self._is_mine(path):
                        self._note(path if self.alone is None else str(self.path), _mark(path))
        finally:
            win32file.CloseHandle(inside)


_all: dict[str, Watched] = {}
_making = threading.Lock()


def ask(path: Path, number: str, kept: Path, files: Callable[[Path], Iterable[str]], counts: Callable[[str], bool], seen: int = 0, wait: float = 0.0) -> dict[str, Any]:
    if not path.exists() and not (kept / f"{number}.json").is_file():
        return {"ok": False, "error": f"There is nothing at {path}"}
    with _making:
        w = _all.get(number)
        if w is None or w.ended or w.path != path:
            if w is not None:
                w.ended = True
                if w.path != path:
                    (kept / f"{number}.json").unlink(missing_ok=True)
            w, seen = Watched(path, kept / f"{number}.json", files, counts), 0          # the numbers begin anew
            _all[number] = w
    return w.ask(seen, max(0.0, min(wait, 50.0)))


def forget(number: str, kept: Path) -> dict[str, Any]:
    if (w := _all.pop(number, None)) is not None:
        w.ended = True
    (kept / f"{number}.json").unlink(missing_ok=True)
    return {"ok": True}


# ------------------------------------------------------------------------------------------------ staying awake
_awake = 0.0
_holds: threading.Thread | None = None
LOW = 30                     # percent: below it, without a cable, the computer may sleep


def _power() -> tuple[bool, int]:
    """(does it get power from the wall, how full is the battery)"""
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [("line", ctypes.c_byte), ("flag", ctypes.c_byte), ("percent", ctypes.c_ubyte), ("saver", ctypes.c_byte), ("left", ctypes.c_ulong), ("full", ctypes.c_ulong)]

    s = Status()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return True, 100
    return s.line != 0, 100 if s.percent > 100 else s.percent


def _hold() -> None:
    import ctypes

    state = ctypes.windll.kernel32.SetThreadExecutionState             # holds for as long as this thread lives; the screen may go dark
    try:
        while time.monotonic() < _awake:
            cable, full = _power()
            state(0x80000001 if cable or full > LOW else 0x80000000)
            time.sleep(5)
    finally:
        state(0x80000000)


def stay_awake(seconds: float) -> dict[str, Any]:
    """The computer does not fall asleep by itself for this long. Closing the lid or pressing the button still does it: that is the person's own wish."""
    global _awake, _holds
    if os.name != "nt":
        import shutil
        import subprocess
        import sys

        with _making:
            if time.monotonic() >= _awake:
                way = ["caffeinate", "-i", "-t", str(int(seconds))] if sys.platform == "darwin" else ["systemd-inhibit", "--what=idle:sleep", "--why=Agentoodle watches something", "sleep", str(int(seconds))]
                if not shutil.which(way[0]):
                    return {"ok": False, "error": f"{way[0]} is not there"}
                subprocess.Popen(way, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _awake = time.monotonic() + seconds - 5
        return {"ok": True, "awake": True}
    with _making:
        _awake = max(_awake, time.monotonic() + seconds)
        if _holds is None or not _holds.is_alive():
            _holds = threading.Thread(target=_hold, daemon=True, name="awake")
            _holds.start()
    cable, full = _power()
    return {"ok": True, "awake": cable or full > LOW, "on_cable": cable, "battery": full}
