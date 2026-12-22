"""Background work stays in the background: no console window flashes up on the person's screen.

A Windows process without a console of its own (the desktop helper runs with pythonw) gets a new, visible black window for
every console program it starts. This sets the default for all of them in one place, whichever library starts them. It only
concerns console windows: apps with their own windows (an editor, a browser) open normally, and a caller that asks for a
console window (CREATE_NEW_CONSOLE) or a detached process still gets it.
"""
from __future__ import annotations

import subprocess
import sys


def hide_console_windows() -> None:
    if sys.platform != "win32" or getattr(subprocess.Popen, "_agentoodle_quiet", False):
        return
    asked = subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
    start = subprocess.Popen.__init__

    def quiet(self, *args, **kwargs):
        if len(args) <= 13:                       # creationflags was not given by position
            flags = kwargs.get("creationflags") or 0
            if not flags & asked:
                kwargs["creationflags"] = flags | subprocess.CREATE_NO_WINDOW
        start(self, *args, **kwargs)

    subprocess.Popen.__init__ = quiet
    subprocess.Popen._agentoodle_quiet = True
