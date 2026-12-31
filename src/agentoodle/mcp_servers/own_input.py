"""The calls of a tool program come in through its standard input. On Windows whoever else looks at that input waits until the next call has come: a library that is loaded
(numpy, for a spreadsheet) and a program that is started both look at it. The first workbook after every start of the files tool was therefore never answered (2026-12-31).
So the program keeps the line the calls come in by for itself, and everybody else finds an empty input."""
from __future__ import annotations

import os
import sys


def keep() -> None:
    """Called once, before the server runs."""
    if os.name != "nt" or sys.stdin is None:
        return
    import ctypes
    import msvcrt

    line, nothing = os.dup(0), os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0, inheritable=True)
    os.close(nothing)
    ctypes.windll.kernel32.SetStdHandle(-10, ctypes.c_void_p(msvcrt.get_osfhandle(0)))      # a program without a window does not do this by itself
    sys.stdin = open(line, encoding="utf-8")  # noqa: SIM115 - open as long as the program runs
