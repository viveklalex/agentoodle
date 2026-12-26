"""The names of all files in the home folder, kept in memory. Walking 75,000 folders for one name takes over a minute; looking through their names takes milliseconds (2026-12-26).
Windows tells of every new, renamed and deleted file; elsewhere a folder whose time changed is read again before a search. Until the names are complete the folders are walked as before."""
from __future__ import annotations

import fnmatch
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

logger = logging.getLogger("agentoodle.names")
AGAIN = 60                   # seconds before the names are gathered anew after something was missed


class Names:
    def __init__(self, home: str, walk: Callable[[str], Iterator[tuple[str | None, str]]], left_out: Callable[[Any], bool]) -> None:
        self.home, self.walk, self.left_out = home, walk, left_out
        self.folders: dict[str, str] = {}                # folder -> the names of its files in small letters, a line each
        self.times: dict[str, int] = {}                  # only where nobody tells of changes
        self.changed: set[str] = set()
        self.ready, self.watched = False, False
        self._lock = threading.RLock()

    def begin(self) -> None:
        if os.name == "nt":
            threading.Thread(target=self._watch, daemon=True, name="changed names").start()
        threading.Thread(target=self._gather, daemon=True, name="gather names").start()

    def _gather(self) -> None:
        time.sleep(0.2)                                  # the watch comes first, so that nothing falls between
        while True:
            try:
                self.folders = {}
                self._take(self.home, gently=True)
                self.ready = os.name != "nt" or self.watched
                if self.ready:
                    return
            except Exception:  # noqa: BLE001 - without the names the folders are walked as before
                logger.exception("the names of the files could not be gathered")
            time.sleep(AGAIN)

    def _take(self, top: str, gently: bool = False) -> None:
        here, names, n = None, [], 0
        for file, folder in self.walk(top):
            if file is not None:
                names.append(os.path.basename(file))
                continue
            if here is not None:
                self._put(here, names)
            here, names, n = folder, [], n + 1
            if gently and n % 50 == 0:
                time.sleep(0.002)                        # whoever asks for a file meanwhile comes first
        if here is not None:
            self._put(here, names)

    def _put(self, folder: str, names: list[str]) -> None:
        self.folders[folder] = "\n".join(names).lower()
        if os.name != "nt":
            try:
                self.times[folder] = os.stat(folder).st_mtime_ns
            except OSError:
                self.times[folder] = 0

    def _anew(self, folder: str) -> None:
        if folder not in self.folders:
            return                                       # hidden, or left out on purpose
        try:
            items = list(os.scandir(folder))
        except OSError:
            self.folders.pop(folder, None)
            return
        names = []
        for item in items:
            try:
                if not item.is_dir():
                    names.append(item.name)
                elif item.path not in self.folders and not item.name.startswith(".") and not self.left_out(item):
                    self._take(item.path)
            except OSError:
                continue
        self._put(folder, names)

    def _settle(self) -> None:
        if os.name == "nt":
            time.sleep(0.01)                             # what was made just now is told in this time
            while self.changed:
                self._anew(self.changed.pop())
            return
        for folder, was in list(self.times.items()):
            try:
                if os.stat(folder).st_mtime_ns != was:
                    self._anew(folder)
            except OSError:
                self.folders.pop(folder, None)
                self.times.pop(folder, None)

    def has(self, folder: str) -> bool:
        return self.ready and folder in self.folders

    def find(self, folder: str, wanted: str) -> Iterator[tuple[str | None, Any]]:
        """As walking the folder does it, but only what fits: (file, folder) for each file, (None, how many folders were looked through) in between. A folder with a fitting name is
        looked into on the disk: so the name is written as it is there, and what is gone is not told."""
        with self._lock:
            self._settle()
            inside = folder.rstrip("\\/") + os.sep
            all_ = list(self.folders.items()) if folder == self.home else [(f, n) for f, n in self.folders.items() if f == folder or f.startswith(inside)]
        fits = re.compile(fnmatch.translate(wanted)).match
        sure = max(re.split(r"[*?]|\[.*?\]", wanted), key=len)      # letters every fitting name has: most folders are done with after one look
        told = 0
        for n, (here, names) in enumerate(all_, 1):
            if names and sure in names and any(map(fits, names.split("\n"))):
                yield None, n - told
                told = n
                try:
                    there = [item.path for item in os.scandir(here) if fits(item.name.lower()) and not item.is_dir()]
                except OSError:
                    continue
                for path in there:
                    yield path, here
        yield None, len(all_) - told

    def _watch(self) -> None:
        import ctypes
        from ctypes import wintypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype, k.CreateFileW.argtypes = wintypes.HANDLE, [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k.ReadDirectoryChangesW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, ctypes.c_void_p]
        handle = k.CreateFileW(self.home, 1, 7, None, 3, 0x02000000, None)      # list the folder, shared with everybody, as a folder
        if handle in (None, wintypes.HANDLE(-1).value):
            logger.warning("the home folder cannot be watched: error %s", ctypes.get_last_error())
            return
        told, size = ctypes.create_string_buffer(1 << 20), wintypes.DWORD()
        self.watched = True
        while k.ReadDirectoryChangesW(handle, told, len(told), True, 3, ctypes.byref(size), None, None):      # names of files and of folders
            if not size.value:                           # too much at once: some of it is lost
                if self.ready:
                    self.ready = False
                    threading.Thread(target=self._gather, daemon=True, name="gather names").start()
                continue
            raw, at = told.raw[:size.value], 0
            while True:
                step, length = int.from_bytes(raw[at:at + 4], "little"), int.from_bytes(raw[at + 8:at + 12], "little")
                name = raw[at + 12:at + 12 + length].decode("utf-16-le", "replace")
                self.changed.add(os.path.dirname(os.path.join(self.home, name)))
                if not step:
                    break
                at += step
        self.watched = self.ready = False
        logger.warning("the home folder is not watched any more: error %s", ctypes.get_last_error())
