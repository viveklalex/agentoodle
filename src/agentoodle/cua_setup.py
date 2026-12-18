"""CUA Driver setup without database or web dependencies: find the driver, run CUA's official driver installer,
check for a desktop session. Used by the Agentoodle API (native install) and by the desktop host helper
(``python -m agentoodle.desktop_host``) that installs and serves the driver on the host for Docker installs."""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


def find_cua_driver(explicit: str = "") -> str | None:
    """The installed TryCua CUA Driver binary: CUA_DRIVER_PATH, PATH, or the installer's usual folders."""
    import os
    import shutil
    from pathlib import Path

    if explicit:
        return explicit if Path(explicit).is_file() else None
    found = shutil.which("cua-driver")
    if found:
        return found
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    exe = "cua-driver.exe" if os.name == "nt" else "cua-driver"
    for folder in (local / "Programs" / "Cua" / "cua-driver" / "bin", local / "cua-driver", local / "cua-driver" / "bin", local / "Programs" / "cua-driver", local / "cua" / "bin",
                   home / ".cua" / "bin", home / ".cua-driver" / "bin", home / ".local" / "bin", Path("/usr/local/bin"),
                   Path("/opt/homebrew/bin")):
        if (folder / exe).is_file():
            return str(folder / exe)
    return None


SYSTEM = platform.system()
# Agentoodle connects the driver itself, so the installer must not edit Claude Code/Codex/Cursor configs ("connect"),
# register an elevated auto-start task (UAC prompt), or run its interactive self-test.
INSTALL_SOURCES = {
    "Windows": "& ([scriptblock]::Create((irm https://cua.ai/driver/install.ps1))) -NoConnect -NoAutoStart -NoTest",
    "Darwin": "curl -fsSL https://cua.ai/driver/install.sh | bash -s -- --no-connect",
    "Linux": "curl -fsSL https://cua.ai/driver/install.sh | bash -s -- --no-connect",
}
DOCS = "https://cua.ai/docs/cua-driver/guide/getting-started/installation"


def install_argv() -> list[str]:
    """The official installer command for this OS. CUA_INSTALL_COMMAND (a JSON list) overrides it, e.g. for a pinned
    or mirrored installer in an offline company network."""
    override = os.environ.get("CUA_INSTALL_COMMAND", "").strip()
    if override:
        argv = json.loads(override)
        if not isinstance(argv, list) or not argv:
            raise ValueError("CUA_INSTALL_COMMAND must be a JSON list such as [\"powershell\", \"-File\", \"install.ps1\"]")
        return [str(a) for a in argv]
    if SYSTEM == "Windows":
        return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", INSTALL_SOURCES["Windows"]]
    if SYSTEM in INSTALL_SOURCES:
        return ["/bin/bash", "-c", INSTALL_SOURCES[SYSTEM]]
    raise ValueError(f"No CUA installer for {SYSTEM}")


def fresh_path() -> str:
    """PATH as a newly opened terminal would see it: an installer updates the registry, not this running process."""
    if SYSTEM != "Windows":
        return os.environ.get("PATH", "") + os.pathsep + str(Path.home() / ".local" / "bin")
    parts = [os.environ.get("PATH", "")]
    try:
        import winreg

        for hive, key in ((winreg.HKEY_CURRENT_USER, "Environment"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(hive, key) as handle:
                    parts.append(os.path.expandvars(str(winreg.QueryValueEx(handle, "Path")[0])))
            except OSError:
                pass
    except ImportError:
        pass
    return os.pathsep.join(p for p in parts if p)


def locate_driver() -> str | None:
    return find_cua_driver(os.environ.get("CUA_DRIVER_PATH", "")) or shutil.which("cua-driver", path=fresh_path())


class InstallJob:
    def __init__(self, log_path: Path) -> None:
        self.lock = threading.Lock()
        self.state = "idle"  # idle | running | succeeded | failed
        self.started_at: str | None = None
        self.finished_at: str | None = None
        self.exit_code: int | None = None
        self.driver: str | None = None
        self.error: str | None = None
        self.log_path = log_path
        self.auto_connect = False
        self.on_installed: Callable[[str], None] | None = None  # called with the driver path when auto_connect

    def log(self, line: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line if line.endswith("\n") else line + "\n")

    def tail(self, lines: int = 80) -> str:
        try:
            return "".join(self.log_path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-lines:])
        except OSError:
            return ""

    def start(self, auto_connect: bool = False) -> None:
        with self.lock:
            if self.state == "running":
                raise RuntimeError("The CUA installer is already running")
            argv = install_argv()
            self.state, self.exit_code, self.driver, self.error = "running", None, None, None
            self.auto_connect = auto_connect
            self.started_at, self.finished_at = datetime.now(timezone.utc).isoformat(), None
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text(f"$ {' '.join(argv)}\n", encoding="utf-8")
        threading.Thread(target=self._run, args=(argv,), daemon=True).start()

    def _run(self, argv: list[str]) -> None:
        try:
            env = {**os.environ, "PATH": fresh_path()}
            proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", errors="replace", env=env)
            assert proc.stdout is not None
            deadline = time.time() + 900
            for line in proc.stdout:
                self.log(line.rstrip("\n"))
                if time.time() > deadline:
                    proc.kill()
                    self.log("Stopped: the installer ran longer than 15 minutes.")
                    break
            self.exit_code = proc.wait(timeout=30)
            self.driver = locate_driver()
            if self.driver:
                self.log(f"\nFound cua-driver at {self.driver}\n$ cua-driver doctor")
                try:
                    doctor = subprocess.run([self.driver, "doctor"], capture_output=True, text=True, encoding="utf-8",
                                            errors="replace", timeout=120, env=env)
                    self.log((doctor.stdout or "") + (doctor.stderr or ""))
                except Exception as exc:  # noqa: BLE001 — doctor is advisory
                    self.log(f"cua-driver doctor could not run: {exc}")
            if self.exit_code == 0 and self.driver:
                if self.auto_connect and self.on_installed:
                    self.on_installed(self.driver)
                    self.log("Installed and connected to Agentoodle. Agents can use it within ~15 seconds.")
                else:
                    self.log("Installed.")
                self.state = "succeeded"
            else:
                self.state = "failed"
                self.error = ("The installer finished but cua-driver was not found; open a new terminal and run "
                              "'cua-driver doctor', or set CUA_DRIVER_PATH") if self.exit_code == 0 else f"Installer exit code {self.exit_code}"
                self.log(self.error)
        except Exception as exc:  # noqa: BLE001
            self.state, self.error = "failed", f"{type(exc).__name__}: {exc}"
            self.log(self.error)
        finally:
            self.finished_at = datetime.now(timezone.utc).isoformat()



def desktop_session() -> tuple[bool, str]:
    """Whether there is a desktop for CUA to see and drive. Headless servers still get the terminal."""
    if SYSTEM == "Linux":
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            return True, "X11" if os.environ.get("DISPLAY") else "Wayland (background windows cannot be targeted)"
        return False, ("No desktop session (DISPLAY/WAYLAND_DISPLAY unset): this looks like a headless server. Run the "
                       "worker inside a desktop session, or a virtual display such as Xvfb, for CUA.")
    if SYSTEM == "Windows" and os.environ.get("SESSIONNAME", "").lower() == "services":
        return False, "Running as a Windows service (session 0): run the worker in the logged-in desktop session."
    return True, SYSTEM
