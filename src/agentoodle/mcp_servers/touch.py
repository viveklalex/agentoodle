"""How long ago somebody last touched the keyboard or the mouse of this computer. Only the time: not which key, not in which program."""
from __future__ import annotations

import ctypes
import sys
from typing import Any


class _Last(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint), ("tick", ctypes.c_uint32)]


def last() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"ok": False, "error": "Only Windows can be asked for this so far."}
    said = _Last(ctypes.sizeof(_Last), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(said)):
        return {"ok": False, "error": "Windows did not say."}
    return {"ok": True, "seconds_ago": ((ctypes.windll.kernel32.GetTickCount() - said.tick) & 0xFFFFFFFF) / 1000}
