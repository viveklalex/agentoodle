"""Unified key name normalization and platform keycode tables."""
from __future__ import annotations

ALIASES: dict[str, str] = {
    "control": "ctrl",
    "ctl": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "option": "alt",
    "lalt": "alt",
    "ralt": "alt",
    "lshift": "shift",
    "rshift": "shift",
    "command": "cmd",
    "meta": "super",
    "win": "super",
    "windows": "super",
    "lwin": "super",
    "return": "enter",
    "cr": "enter",
    "escape": "esc",
    "del": "delete",
    "bs": "backspace",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    " ": "space",
    "plus": "=",
    "+": "=",
    "minus": "-",
}


def normalize_key(key: str) -> str:
    k = str(key or "").strip().lower()
    return ALIASES.get(k, k)


def parse_hotkey(keys: str | list[str]) -> list[str]:
    if isinstance(keys, str):
        text = keys.replace(" ", "")
        parts = [p for p in text.split("+") if p] + (["+"] if text.endswith("+") else [])
    else:
        parts = [str(p) for p in keys if str(p).strip()]
    out = [normalize_key(p) for p in parts]
    if not out:
        raise ValueError("No keys supplied")
    return out


# Windows Virtual Key codes
WIN_VK: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "shift": 0x10, "ctrl": 0x11,
    "alt": 0x12, "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "space": 0x20,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "insert": 0x2D, "delete": 0x2E,
    "super": 0x5B, "cmd": 0x5B, "menu": 0x5D, "numlock": 0x90, "scrolllock": 0x91,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF,
    "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
WIN_EXTENDED: set[int] = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D}

# macOS Quartz Virtual Keycodes (ANSI US)
MAC_KEYCODE: dict[str, int] = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26,
    "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35,
    "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43,
    "/": 44, "n": 45, "m": 46, ".": 47, "tab": 48, "space": 49, "`": 50,
    "backspace": 51, "esc": 53, "cmd": 55, "super": 55, "shift": 56, "capslock": 57,
    "alt": 58, "ctrl": 59,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98,
    "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "home": 115, "pageup": 116, "delete": 117, "end": 119, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126,
}

# X11 / xdotool keysym names
X11_KEYSYM: dict[str, str] = {
    "ctrl": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "super": "Super_L", "cmd": "Super_L",
    "enter": "Return", "esc": "Escape", "tab": "Tab", "backspace": "BackSpace",
    "delete": "Delete", "insert": "Insert", "space": "space",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "capslock": "Caps_Lock", "menu": "Menu", "printscreen": "Print",
}

XDOTOOL_MOD: dict[str, str] = {
    "ctrl": "ctrl", "alt": "alt", "shift": "shift", "super": "super", "cmd": "super",
    "enter": "Return", "esc": "Escape", "tab": "Tab", "backspace": "BackSpace",
    "delete": "Delete", "insert": "Insert", "space": "space",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
}

# Linux evdev KEY_* codes (Wayland UInput fallback)
EVDEV_KEY_NAME: dict[str, str] = {
    "ctrl": "KEY_LEFTCTRL", "alt": "KEY_LEFTALT", "shift": "KEY_LEFTSHIFT",
    "super": "KEY_LEFTMETA", "cmd": "KEY_LEFTMETA",
    "enter": "KEY_ENTER", "esc": "KEY_ESC", "tab": "KEY_TAB", "backspace": "KEY_BACKSPACE",
    "delete": "KEY_DELETE", "insert": "KEY_INSERT", "space": "KEY_SPACE",
    "up": "KEY_UP", "down": "KEY_DOWN", "left": "KEY_LEFT", "right": "KEY_RIGHT",
    "home": "KEY_HOME", "end": "KEY_END", "pageup": "KEY_PAGEUP", "pagedown": "KEY_PAGEDOWN",
    "capslock": "KEY_CAPSLOCK",
    "-": "KEY_MINUS", "=": "KEY_EQUAL", "[": "KEY_LEFTBRACE", "]": "KEY_RIGHTBRACE",
    ";": "KEY_SEMICOLON", "'": "KEY_APOSTROPHE", "`": "KEY_GRAVE", "\\": "KEY_BACKSLASH",
    ",": "KEY_COMMA", ".": "KEY_DOT", "/": "KEY_SLASH",
}
