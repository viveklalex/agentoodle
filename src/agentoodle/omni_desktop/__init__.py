"""Cross-platform desktop automation package (Windows, macOS, Linux X11/Wayland).

Provides a unified ``DesktopDriver`` interface combining:
- Accessibility / UI trees (Windows UI Automation, macOS AXUIElement, Linux AT-SPI)
- Native OS input (SendInput, Quartz CGEvent, X11 XTest/xdotool, Wayland evdev/ydotool/wtype)
- Fast screenshots (mss / Win32 PrintWindow+BitBlt / macOS screencapture / Linux grim+import)
- Window management and app launching
- Clipboard text and image (PNG/DIB) support

Existing TryCua ``cua_setup.py`` remains untouched and selectable via ``DESKTOP_BACKEND=cua``.
"""
from __future__ import annotations

import platform
import threading
from typing import Any

from agentoodle.omni_desktop.base import (
    CaptureResult,
    DesktopDriver,
    FailsafeError,
    SnapshotStore,
    UIElement,
    WindowInfo,
)

__all__ = [
    "CaptureResult",
    "DesktopDriver",
    "FailsafeError",
    "SnapshotStore",
    "UIElement",
    "WindowInfo",
    "get_driver",
    "get_platform_name",
]

_driver_lock = threading.Lock()
_driver_instance: DesktopDriver | None = None


def get_platform_name() -> str:
    return platform.system()


def get_driver(*, fresh: bool = False) -> DesktopDriver:
    """Return the singleton platform ``DesktopDriver`` instance."""
    global _driver_instance
    if _driver_instance is not None and not fresh:
        return _driver_instance
    with _driver_lock:
        if _driver_instance is not None and not fresh:
            return _driver_instance
        system = platform.system()
        if system == "Windows":
            from agentoodle.omni_desktop.windows import WindowsDriver

            driver: DesktopDriver = WindowsDriver()
        elif system == "Darwin":
            from agentoodle.omni_desktop.macos import MacDriver

            driver = MacDriver()
        elif system == "Linux":
            from agentoodle.omni_desktop.linux import LinuxDriver

            driver = LinuxDriver()
        else:
            raise NotImplementedError(f"Unsupported operating system: {system}")
        if not fresh:
            _driver_instance = driver
        return driver


def backend_info() -> dict[str, Any]:
    """Return metadata about the active omni_desktop driver without mutating desktop state."""
    return get_driver().info()
