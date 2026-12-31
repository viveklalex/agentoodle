"""Terminal Execution MCP server (official MCP Python SDK, stdio transport).

Lets agents run shell commands on the machine the worker runs on:

* ``run_command``: run one command to completion (PowerShell, cmd, bash or sh) and return exit code, stdout, stderr
* ``start_process`` / ``read_process_output`` / ``send_process_input`` / ``stop_process`` / ``list_processes``:
  long-running programs (dev servers, watchers, builds) in the background, read their output as it arrives
* ``shell_info``: which shells exist, the default working folder and the time limit

Guard rails (this is not a sandbox: commands run with the user account's rights):

* the environment passed to commands is scrubbed of Agentoodle's own secrets (database URLs, API keys, tokens…)
* the working folder defaults to the Agentoodle workspace; any other existing folder can be given explicitly
* wall-clock timeout, capped output, at most 8 background processes, all of them killed when the server stops
* Agentoodle treats run_command, start_process, send_process_input and stop_process as high-risk tools: under the
  risk policy each call waits for a person's approval, and every call is recorded in the execution trace

Run: python -m agentoodle.mcp_servers.terminal --workspace ./workspace
"""
from __future__ import annotations

import argparse
import atexit
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from agentoodle import speed

SYSTEM = platform.system()
OUTPUT_LIMIT = 20_000_000          # only against a program that prints without end: the platform keeps the whole and shows what the model can read
MAX_BACKGROUND = 8
SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "DATABASE_URL", "CREDENTIAL", "MYSQL", "POSTGRES",
                  "FERNET", "BOT_", "AUTH")
KEEP = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "TEMP", "TMP", "HOME", "USERPROFILE",
        "USERNAME", "USER", "LOGNAME", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "PROGRAMW6432", "COMMONPROGRAMFILES", "HOMEDRIVE", "HOMEPATH", "LANG", "LC_ALL", "TERM", "SHELL", "DISPLAY",
        "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS", "PSMODULEPATH",
        "PUBLIC", "ALLUSERSPROFILE", "COMPUTERNAME", "SESSIONNAME"}


def scrubbed_env() -> dict[str, str]:
    """Only ordinary system variables reach commands: Agentoodle's secrets (and anything secret-looking) stay out."""
    env = {k: v for k, v in os.environ.items() if k.upper() in KEEP and not any(m in k.upper() for m in SECRET_MARKERS)}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def clip(text: str, limit: int = OUTPUT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n…[{len(text) - limit} characters cut]…\n" + text[-half:]


def shells() -> dict[str, str | None]:
    return {"powershell": shutil.which("pwsh") or shutil.which("powershell"), "cmd": shutil.which("cmd") if SYSTEM == "Windows" else None,
            "bash": shutil.which("bash"), "sh": shutil.which("sh")}


def default_shell() -> str:
    return "powershell" if SYSTEM == "Windows" else ("bash" if shutil.which("bash") else "sh")


def argv_for(shell: str, command: str) -> list[str]:
    shell = (shell or default_shell()).lower()
    exe = shells().get(shell)
    if not exe:
        raise ValueError(f"Shell '{shell}' is not available here. Available: {', '.join(k for k, v in shells().items() if v)}")
    if shell == "powershell":
        return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", command]
    if shell == "cmd":
        return [exe, "/d", "/s", "/c", command]
    return [exe, "-c", command]


def resolve_cwd(workspace: Path, cwd: str) -> Path:
    if not cwd:
        return workspace
    target = Path(cwd).expanduser()
    target = (target if target.is_absolute() else workspace / target).resolve()
    if not target.is_dir():
        raise ValueError(f"Working folder does not exist: {target}")
    return target


class Background:
    """A process started with start_process; output is collected by reader threads."""

    def __init__(self, command: str, shell: str, cwd: Path, env: dict[str, str]) -> None:
        self.id = uuid.uuid4().hex[:8]
        self.command, self.shell, self.cwd = command, shell, cwd
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if SYSTEM == "Windows" else 0
        self.proc = subprocess.Popen(argv_for(shell, command), cwd=str(cwd), env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                     errors="replace", bufsize=1, creationflags=flags,
                                     start_new_session=SYSTEM != "Windows")
        self.started = time.time()
        self.lines: list[str] = []
        self.read_upto = 0
        self.lock = threading.Lock()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            with self.lock:
                self.lines.append(line)
                if len(self.lines) > 5000:  # keep memory bounded on chatty processes
                    drop = len(self.lines) - 4000
                    self.lines = self.lines[drop:]
                    self.read_upto = max(0, self.read_upto - drop)

    def status(self) -> dict[str, Any]:
        code = self.proc.poll()
        return {"id": self.id, "pid": self.proc.pid, "command": self.command[:300], "shell": self.shell, "cwd": str(self.cwd),
                "running": code is None, "exit_code": code, "seconds": round(time.time() - self.started, 1)}

    def stop(self) -> None:
        if self.proc.poll() is not None:
            return
        if SYSTEM == "Windows":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True, timeout=20)
        else:
            import signal

            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except Exception:  # noqa: BLE001
                self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def build_server(workspace: Path, max_seconds: int = 600):
    from mcp.server.fastmcp import FastMCP

    workspace = workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    env = scrubbed_env()
    procs: dict[str, Background] = {}
    atexit.register(lambda: [p.stop() for p in procs.values()])
    server = FastMCP("terminal")

    def fail(exc: Exception) -> dict:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:800]}

    @server.tool()
    def shell_info() -> dict:
        """Available shells, the default shell and working folder, and the time limit for run_command."""
        return {"ok": True, "os": SYSTEM, "shells": {k: bool(v) for k, v in shells().items()}, "default_shell": default_shell(),
                "default_cwd": str(workspace), "max_seconds": max_seconds}

    @server.tool()
    def run_command(command: str, shell: str = "", cwd: str = "", timeout_seconds: int = 120, stdin: str = "") -> dict:
        """Run one shell command to completion and return exit_code, stdout and stderr.
        shell: powershell (default on Windows), cmd, bash or sh. cwd: working folder (default: the Agentoodle workspace;
        a relative path is inside the workspace, an absolute path may be any existing folder).
        For servers or anything that keeps running, use start_process instead."""
        try:
            if not str(command or "").strip():
                raise ValueError("command is empty")
            folder = resolve_cwd(workspace, cwd)
            limit = max(1, min(int(timeout_seconds or 120), max_seconds))
            started = time.perf_counter()
            try:
                proc = subprocess.run(argv_for(shell, command), cwd=str(folder), env=env, input=stdin or None,
                                      capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=limit,
                                      stdin=None if stdin else subprocess.DEVNULL)
                code, out, err, timed_out = proc.returncode, proc.stdout, proc.stderr, False
            except subprocess.TimeoutExpired as exc:
                code, timed_out = -1, True
                out = exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
                err = (exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")) + \
                    f"\nTimed out after {limit}s (use start_process for long-running commands)."
            return {"ok": code == 0, "exit_code": code, "timed_out": timed_out, "stdout": clip(out), "stderr": clip(err),
                    "cwd": str(folder), "shell": (shell or default_shell()).lower(),
                    "seconds": round(time.perf_counter() - started, 2)}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def start_process(command: str, shell: str = "", cwd: str = "") -> dict:
        """Start a long-running command in the background (dev server, watcher, build, download) and return its id.
        Read its output with read_process_output; stop it with stop_process."""
        try:
            running = [p for p in procs.values() if p.proc.poll() is None]
            if len(running) >= MAX_BACKGROUND:
                raise RuntimeError(f"{MAX_BACKGROUND} background processes are already running; stop one first")
            if not str(command or "").strip():
                raise ValueError("command is empty")
            bg = Background(command, (shell or default_shell()).lower(), resolve_cwd(workspace, cwd), env)
            procs[bg.id] = bg
            time.sleep(0.5)
            return {"ok": True, **bg.status()}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def read_process_output(process_id: str, wait_seconds: float = 1.0, all_output: bool = False) -> dict:
        """New output of a background process since the last read (all_output=true: everything kept so far).
        wait_seconds: wait up to this long (max 60) for output to arrive."""
        try:
            bg = procs.get(process_id)
            if not bg:
                raise ValueError(f"No background process with id {process_id}; see list_processes")
            deadline = time.time() + max(0.0, min(float(wait_seconds or 0), 60.0))
            while time.time() < deadline and bg.proc.poll() is None:
                with bg.lock:
                    if len(bg.lines) > bg.read_upto:
                        break
                time.sleep(0.2)
            with bg.lock:
                chunk = bg.lines if all_output else bg.lines[bg.read_upto:]
                bg.read_upto = len(bg.lines)
                text = "".join(chunk)
            return {"ok": True, **bg.status(), "output": clip(text)}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def send_process_input(process_id: str, text: str) -> dict:
        """Write a line of input to a background process (for programs that prompt for input)."""
        try:
            bg = procs.get(process_id)
            if not bg or bg.proc.poll() is not None or bg.proc.stdin is None:
                raise ValueError("That process is not running")
            bg.proc.stdin.write(str(text) + ("" if str(text).endswith("\n") else "\n"))
            bg.proc.stdin.flush()
            return {"ok": True}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def stop_process(process_id: str) -> dict:
        """Stop a background process (and its child processes)."""
        try:
            bg = procs.get(process_id)
            if not bg:
                raise ValueError(f"No background process with id {process_id}")
            bg.stop()
            return {"ok": True, **bg.status()}
        except Exception as exc:  # noqa: BLE001
            return fail(exc)

    @server.tool()
    def list_processes() -> dict:
        """Background processes started in this session, running or finished."""
        return {"ok": True, "processes": [p.status() for p in procs.values()]}

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Agentoodle Terminal Execution MCP server")
    parser.add_argument("--workspace", default=os.environ.get("WORKSPACE_DIR", "./workspace"))
    parser.add_argument("--max-seconds", type=int, default=600)
    args = parser.parse_args()
    speed.normal()
    from agentoodle.mcp_servers import own_input

    own_input.keep()
    build_server(Path(args.workspace), args.max_seconds).run()


if __name__ == "__main__":
    sys.exit(main())
