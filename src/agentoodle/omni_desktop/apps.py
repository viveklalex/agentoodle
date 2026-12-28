"""Cross-platform canonical app alias and executable resolver for omni_desktop."""
from __future__ import annotations

import os
import platform
import shutil
from pathlib import Path

# Canonical lowercase alias -> per-OS candidates (first found wins)
APP_ALIASES: dict[str, dict[str, list[str]]] = {
    "paint": {
        "Windows": ["mspaint.exe", "mspaint"],
        "Darwin": ["Preview", "Keynote"],
        "Linux": ["kolourpaint", "pinta", "gimp", "mypaint"],
    },
    "microsoft paint": {
        "Windows": ["mspaint.exe", "mspaint"],
        "Darwin": ["Preview"],
        "Linux": ["kolourpaint", "pinta", "gimp"],
    },
    "mspaint": {
        "Windows": ["mspaint.exe", "mspaint"],
        "Darwin": ["Preview"],
        "Linux": ["kolourpaint", "pinta", "gimp"],
    },
    "notepad": {
        "Windows": ["notepad.exe", "notepad"],
        "Darwin": ["TextEdit"],
        "Linux": ["gnome-text-editor", "gedit", "kate", "mousepad", "xdg-open"],
    },
    "text editor": {
        "Windows": ["notepad.exe"],
        "Darwin": ["TextEdit"],
        "Linux": ["gnome-text-editor", "gedit", "kate", "mousepad"],
    },
    "calculator": {
        "Windows": ["calc.exe", "calc"],
        "Darwin": ["Calculator"],
        "Linux": ["gnome-calculator", "kcalc", "galculator", "xcalc"],
    },
    "calc": {
        "Windows": ["calc.exe", "calc"],
        "Darwin": ["Calculator"],
        "Linux": ["gnome-calculator", "kcalc", "galculator"],
    },
    "terminal": {
        "Windows": ["wt.exe", "powershell.exe", "cmd.exe"],
        "Darwin": ["Terminal", "iTerm"],
        "Linux": ["gnome-terminal", "konsole", "xfce4-terminal", "alacritty", "xterm"],
    },
    "files": {
        "Windows": ["explorer.exe"],
        "Darwin": ["Finder"],
        "Linux": ["nautilus", "dolphin", "thunar", "pcmanfm", "xdg-open"],
    },
    "file explorer": {
        "Windows": ["explorer.exe"],
        "Darwin": ["Finder"],
        "Linux": ["nautilus", "dolphin", "thunar"],
    },
    "explorer": {
        "Windows": ["explorer.exe"],
        "Darwin": ["Finder"],
        "Linux": ["nautilus", "dolphin", "thunar"],
    },
    "chrome": {
        "Windows": ["chrome.exe", "chrome"],
        "Darwin": ["Google Chrome"],
        "Linux": ["google-chrome", "chromium", "chromium-browser"],
    },
    "google chrome": {
        "Windows": ["chrome.exe", "chrome"],
        "Darwin": ["Google Chrome"],
        "Linux": ["google-chrome", "chromium", "chromium-browser"],
    },
    "edge": {
        "Windows": ["msedge.exe", "msedge"],
        "Darwin": ["Microsoft Edge"],
        "Linux": ["microsoft-edge", "microsoft-edge-stable"],
    },
    "microsoft edge": {
        "Windows": ["msedge.exe", "msedge"],
        "Darwin": ["Microsoft Edge"],
        "Linux": ["microsoft-edge", "microsoft-edge-stable"],
    },
    "msedge": {
        "Windows": ["msedge.exe", "msedge"],
        "Darwin": ["Microsoft Edge"],
        "Linux": ["microsoft-edge", "microsoft-edge-stable"],
    },
    "firefox": {
        "Windows": ["firefox.exe", "firefox"],
        "Darwin": ["Firefox"],
        "Linux": ["firefox"],
    },
    "brave": {
        "Windows": ["brave.exe", "brave"],
        "Darwin": ["Brave Browser"],
        "Linux": ["brave-browser", "brave"],
    },
    "safari": {
        "Windows": ["msedge.exe"],
        "Darwin": ["Safari"],
        "Linux": ["firefox"],
    },
    "vscode": {
        "Windows": ["code.cmd", "Code.exe", "code"],
        "Darwin": ["Visual Studio Code"],
        "Linux": ["code"],
    },
    "vs code": {
        "Windows": ["code.cmd", "Code.exe", "code"],
        "Darwin": ["Visual Studio Code"],
        "Linux": ["code"],
    },
    "excel": {
        "Windows": ["excel.exe", "EXCEL.EXE"],
        "Darwin": ["Microsoft Excel"],
        "Linux": ["libreoffice"],
    },
    "word": {
        "Windows": ["winword.exe", "WINWORD.EXE"],
        "Darwin": ["Microsoft Word"],
        "Linux": ["libreoffice"],
    },
    "powerpoint": {
        "Windows": ["powerpnt.exe", "POWERPNT.EXE"],
        "Darwin": ["Microsoft PowerPoint"],
        "Linux": ["libreoffice"],
    },
    "settings": {
        "Windows": ["ms-settings:"],
        "Darwin": ["System Settings"],
        "Linux": ["gnome-control-center", "systemsettings5"],
    },
}

_WINDOWS_EXTRA_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Mozilla Firefox\firefox.exe",
    r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
]


def _windows_app_path(exe_name: str) -> str | None:
    """Lookup Windows App Paths registry key for friendly launching."""
    try:
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for key_name in (exe_name, exe_name if exe_name.lower().endswith(".exe") else f"{exe_name}.exe"):
                try:
                    with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{key_name}") as k:
                        val, _ = winreg.QueryValueEx(k, "")
                        if val and Path(str(val).strip('"')).exists():
                            return str(val).strip('"')
                except OSError:
                    continue
    except Exception:
        pass
    local = os.environ.get("LOCALAPPDATA", "")
    for p in [*_WINDOWS_EXTRA_PATHS, os.path.join(local, r"Programs\Microsoft VS Code\Code.exe"),
              os.path.join(local, r"Google\Chrome\Application\chrome.exe")]:
        if p and os.path.basename(p).lower() == exe_name.lower() and Path(p).is_file():
            return p
    return None


def _mac_app_exists(app_name: str) -> bool:
    for root in (Path("/Applications"), Path("/System/Applications"), Path.home() / "Applications"):
        if (root / f"{app_name}.app").exists():
            return True
    return False


def resolve_app(name: str, system: str | None = None) -> str:
    """Resolve a friendly app name (e.g. 'paint', 'calculator', 'browser', 'vscode') to a launchable target."""
    raw = str(name or "").strip()
    if not raw:
        return raw
    # Direct path or URI scheme passes straight through
    if os.sep in raw or "/" in raw or "\\" in raw or ":" in raw and not raw.endswith(":"):
        return raw
    sys_name = system or platform.system()
    key = raw.lower()
    candidates = APP_ALIASES.get(key, {}).get(sys_name, [raw])

    if sys_name == "Windows":
        for cand in candidates:
            if cand.endswith(":"):
                return cand
            found = shutil.which(cand) or _windows_app_path(cand)
            if found:
                return found
        return candidates[0]
    if sys_name == "Darwin":
        for cand in candidates:
            if _mac_app_exists(cand):
                return cand
        return candidates[0]
    # Linux
    for cand in candidates:
        found = shutil.which(cand)
        if found:
            return found
    return candidates[0]
