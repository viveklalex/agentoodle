"""Detect and install catalog capabilities on Windows, macOS and Linux (and servers).

No database here: the desktop host helper imports this too, so in Docker mode apps are installed on the user's computer
(where they are used), while Python libraries go into the isolated Python sandbox next to the Python tool.

Installers used: winget (Windows), Homebrew (macOS), apt-get with non-interactive sudo (Debian/Ubuntu servers), and pip
into the sandbox. Anything else (Xcode, container services, accounts) gets clear manual steps instead of a guess.
"""
from __future__ import annotations

import glob
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentoodle.capabilities.registry import BY_ID, CATALOG
from agentoodle.cua_setup import fresh_path

SYSTEM = platform.system()

# Where Windows installers put programs that do not add themselves to PATH.
_WIN_GLOBS = {
    "7z": [r"C:\Program Files\7-Zip\7z.exe"],
    "tesseract": [r"C:\Program Files\Tesseract-OCR\tesseract.exe"],
    "ffmpeg": [r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe", r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffmpeg.exe"],
    "ffprobe": [r"%LOCALAPPDATA%\Microsoft\WinGet\Links\ffprobe.exe", r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin\ffprobe.exe"],
    "pandoc": [r"%LOCALAPPDATA%\Pandoc\pandoc.exe", r"C:\Program Files\Pandoc\pandoc.exe"],
    "soffice": [r"C:\Program Files\LibreOffice\program\soffice.exe"],
    "gimp": [r"C:\Program Files\GIMP*\bin\gimp*.exe"],
    "inkscape": [r"C:\Program Files\Inkscape\bin\inkscape.exe"],
    "krita": [r"C:\Program Files\Krita*\bin\krita.exe"],
    "blender": [r"C:\Program Files\Blender Foundation\Blender*\blender.exe"],
    "audacity": [r"C:\Program Files\Audacity\Audacity.exe"],
    "kdenlive": [r"C:\Program Files\kdenlive\bin\kdenlive.exe"],
    "freecad": [r"C:\Program Files\FreeCAD*\bin\freecad.exe", r"%LOCALAPPDATA%\Programs\FreeCAD*\bin\freecad.exe"],
    "openscad": [r"C:\Program Files\OpenSCAD\openscad.exe"],
    "kicad": [r"C:\Program Files\KiCad\*\bin\kicad.exe"],
    "qgis": [r"C:\Program Files\QGIS*\bin\qgis-bin.exe"],
    "paraview": [r"C:\Program Files\ParaView*\bin\paraview.exe"],
    "zotero": [r"C:\Program Files\Zotero\zotero.exe", r"%LOCALAPPDATA%\Zotero\zotero.exe"],
    "scribus": [r"C:\Program Files\Scribus*\Scribus.exe"],
    "dbeaver": [r"C:\Program Files\DBeaver\dbeaver.exe", r"%LOCALAPPDATA%\DBeaver\dbeaver.exe"],
    "quarto": [r"C:\Program Files\Quarto\bin\quarto.exe"],
    "git": [r"C:\Program Files\Git\cmd\git.exe"],
    "gh": [r"C:\Program Files\GitHub CLI\gh.exe"],
    "nmap": [r"C:\Program Files (x86)\Nmap\nmap.exe"],
    "node": [r"C:\Program Files\nodejs\node.exe"],
    "npm": [r"C:\Program Files\nodejs\npm.cmd"],
    "npx": [r"C:\Program Files\nodejs\npx.cmd"],
    "docker": [r"C:\Program Files\Docker\Docker\resources\bin\docker.exe"],
}
_MAC_APPS = {"gimp": "GIMP*.app", "inkscape": "Inkscape.app", "krita": "krita.app", "blender": "Blender.app",
             "audacity": "Audacity.app", "kdenlive": "kdenlive.app", "soffice": "LibreOffice.app", "freecad": "FreeCAD.app",
             "openscad": "OpenSCAD*.app", "kicad": "KiCad", "qgis": "QGIS*.app", "paraview": "ParaView*.app",
             "zotero": "Zotero.app", "scribus": "Scribus.app", "dbeaver": "DBeaver.app", "docker": "Docker.app"}


def find_binary(name: str) -> str | None:
    found = shutil.which(name, path=fresh_path())
    if found:
        return found
    if SYSTEM == "Windows":
        for pattern in _WIN_GLOBS.get(name, []):
            hits = sorted(glob.glob(os.path.expandvars(pattern)))
            if hits:
                return hits[-1]
    if SYSTEM == "Darwin" and name in _MAC_APPS:
        for root in ("/Applications", str(Path.home() / "Applications")):
            hits = glob.glob(os.path.join(root, _MAC_APPS[name]))
            if hits:
                return hits[0]
    return None


# ----------------------------------------------------------------------------- detection
def python_modules_present(python: str | None, modules: list[str]) -> dict[str, bool]:
    """Which modules import in the sandbox interpreter (checked in one subprocess, without importing heavy code)."""
    if not modules:
        return {}
    exe = python if python and Path(python).exists() else sys.executable
    code = ("import importlib.util, json, sys; mods = json.loads(sys.argv[1]); "
            "print(json.dumps({m: importlib.util.find_spec(m) is not None for m in mods}))")
    try:
        out = subprocess.run([exe, "-c", code, json.dumps(modules)], capture_output=True, text=True, timeout=60)
        return json.loads(out.stdout.strip().splitlines()[-1])
    except Exception:  # noqa: BLE001 — unknown means "not detected"
        return {m: False for m in modules}


def detect(entries: list[dict[str, Any]], sandbox_python: str | None = None, where: str = "all") -> dict[str, dict[str, Any]]:
    """Status of each entry: installed / missing / unsupported / connect / container / builtin.

    ``where`` limits which kinds this process checks: "python" (the sandbox), "computer" (apps and CLIs), or "all".
    """
    modules = sorted({m for e in entries if e["kind"] in {"python", "model"} for m in e["check"]["py"]})
    present = python_modules_present(sandbox_python, modules) if where in {"all", "python"} else {}
    out: dict[str, dict[str, Any]] = {}
    for e in entries:
        if SYSTEM not in e["os"]:
            out[e["id"]] = {"status": "unsupported", "detail": f"Not available on {SYSTEM} (runs on {', '.join(e['os'])})."}
        elif e["kind"] == "integration":
            out[e["id"]] = {"status": "connect", "detail": f"Connect your account: {e.get('integration') or 'Integrations'}."}
        elif e["kind"] == "service":
            out[e["id"]] = {"status": "container", "detail": "Runs as a separate service (container); Agentoodle sets it up on request."}
        elif e["kind"] == "mcp":
            out[e["id"]] = {"status": "builtin", "detail": "Built-in tool server (see MCP & tools → Built-in tools)."}
        elif e["kind"] in {"python", "model"}:
            if where == "computer":
                continue
            mods = e["check"]["py"]
            ok = bool(mods) and all(present.get(m) for m in mods) if mods else False
            out[e["id"]] = {"status": "installed" if ok else "missing", "where": "python sandbox"}
        else:
            if where == "python":
                continue
            path = next((p for p in (find_binary(b) for b in e["check"]["bins"]) if p), None)
            out[e["id"]] = {"status": "installed" if path else "missing", "path": path, "where": "this computer"}
    return out


# ----------------------------------------------------------------------------- install plans
def _sudo_ok() -> bool:
    if os.geteuid() == 0 if hasattr(os, "geteuid") else False:
        return True
    try:
        return subprocess.run(["sudo", "-n", "true"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def install_plan(entry: dict[str, Any], sandbox_python: str | None = None) -> dict[str, Any]:
    """{"argv": [...]} to run, or {"manual": "..."} when only the person can do it (with the exact steps)."""
    inst = entry["install"]
    if SYSTEM not in entry["os"]:
        return {"manual": f"{entry['title']} does not run on {SYSTEM}."}
    if entry["kind"] == "integration":
        return {"manual": f"Connect it under {entry.get('integration') or 'Integrations'} — you sign in, Agentoodle never sees the password."}
    if entry["kind"] == "service":
        return {"manual": f"{entry['title']} runs as a container service. Ask in chat to set it up (Docker needed); docs: {entry.get('url') or 'project website'}."}
    if entry["kind"] in {"python", "model"} and inst.get("pip"):
        exe = sandbox_python if sandbox_python and Path(sandbox_python).exists() else sys.executable
        return {"argv": [exe, "-m", "pip", "install", "--disable-pip-version-check", *inst["pip"]], "where": "python sandbox"}
    if SYSTEM == "Windows" and inst.get("winget"):
        winget = find_binary("winget") or "winget"
        return {"argv": [winget, "install", "--id", inst["winget"], "--exact", "--silent", "--disable-interactivity",
                         "--accept-source-agreements", "--accept-package-agreements"], "where": "this computer",
                "note": "winget accepts the package's license for you when you press Install."}
    if SYSTEM == "Darwin" and inst.get("brew"):
        brew = find_binary("brew") or ("/opt/homebrew/bin/brew" if Path("/opt/homebrew/bin/brew").exists() else None)
        if not brew:
            return {"manual": 'Install Homebrew first (https://brew.sh), then press Install again.'}
        return {"argv": [brew, "install", *(["--cask"] if inst.get("cask") else []), *inst["brew"].split()], "where": "this computer"}
    if SYSTEM == "Linux" and inst.get("apt"):
        if not find_binary("apt-get"):
            return {"manual": f"Install with your package manager: {' '.join(inst['apt'])}."}
        prefix = [] if (hasattr(os, "geteuid") and os.geteuid() == 0) else (["sudo", "-n"] if _sudo_ok() else None)
        if prefix is None:
            return {"manual": f"Needs administrator rights. Run: sudo apt-get install -y {' '.join(inst['apt'])}"}
        return {"argv": [*prefix, "apt-get", "install", "-y", "--no-install-recommends", *inst["apt"]], "where": "this computer",
                "env": {"DEBIAN_FRONTEND": "noninteractive"}}
    if entry["id"] == "xcode":
        return {"manual": "Install Xcode from the Mac App Store, then run: xcode-select --install"}
    if entry["id"] == "pptxgenjs":
        npm = find_binary("npm")
        return {"argv": [npm, "install", "-g", "pptxgenjs"], "where": "this computer"} if npm else {"manual": "Install Node.js first."}
    if entry["id"] == "node-red":
        npm = find_binary("npm")
        return {"argv": [npm, "install", "-g", "node-red"], "where": "this computer"} if npm else {"manual": "Install Node.js first."}
    return {"manual": f"No automatic installer for {entry['title']} on {SYSTEM}." + (f" See {entry['url']}." if entry.get("url") else "")}


# ----------------------------------------------------------------------------- background installs
class Installs:
    """Runs one install at a time per capability in the background, with a log the UI can show."""

    def __init__(self, log_dir: Path, sandbox_python: str | None = None) -> None:
        self.log_dir = log_dir
        self.sandbox_python = sandbox_python
        self.jobs: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def status(self, cap_id: str) -> dict[str, Any] | None:
        job = self.jobs.get(cap_id)
        if not job:
            return None
        try:
            log = "".join(Path(job["log"]).read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-60:])
        except OSError:
            log = ""
        return {k: v for k, v in job.items() if k != "log"} | {"log": log}

    def start(self, cap_id: str) -> dict[str, Any]:
        entry = BY_ID.get(cap_id)
        if entry is None:
            raise ValueError(f"Unknown capability '{cap_id}'")
        plan = install_plan(entry, self.sandbox_python)
        if "argv" not in plan:
            return {"id": cap_id, "state": "manual", "message": plan["manual"]}
        with self.lock:
            if self.jobs.get(cap_id, {}).get("state") == "running":
                return self.status(cap_id) or {}
            log = self.log_dir / f"install-{cap_id}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(f"$ {' '.join(plan['argv'])}\n", encoding="utf-8")
            self.jobs[cap_id] = {"id": cap_id, "title": entry["title"], "state": "running", "where": plan.get("where"),
                                 "started_at": datetime.now(timezone.utc).isoformat(), "finished_at": None,
                                 "exit_code": None, "log": str(log), "note": plan.get("note")}
        threading.Thread(target=self._run, args=(cap_id, plan), daemon=True).start()
        return self.status(cap_id) or {}

    def _run(self, cap_id: str, plan: dict[str, Any]) -> None:
        job = self.jobs[cap_id]
        env = {**os.environ, "PATH": fresh_path(), **(plan.get("env") or {})}
        try:
            proc = subprocess.Popen(plan["argv"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", errors="replace", env=env)
            assert proc.stdout is not None
            deadline = time.time() + 3600
            with open(job["log"], "a", encoding="utf-8") as handle:
                for line in proc.stdout:
                    handle.write(line)
                    handle.flush()
                    if time.time() > deadline:
                        proc.kill()
                        handle.write("\nStopped: the install ran longer than an hour.\n")
                        break
            job["exit_code"] = proc.wait(timeout=60)
            check = detect([BY_ID[cap_id]], self.sandbox_python).get(cap_id, {})
            job["state"] = "succeeded" if check.get("status") == "installed" else "failed"
            with open(job["log"], "a", encoding="utf-8") as handle:
                handle.write(f"\nExit code {job['exit_code']}. Verification: {check.get('status')} {check.get('path') or ''}\n")
        except Exception as exc:  # noqa: BLE001 — reported in the job
            job["state"] = "failed"
            with open(job["log"], "a", encoding="utf-8") as handle:
                handle.write(f"\n{type(exc).__name__}: {exc}\n")
        finally:
            job["finished_at"] = datetime.now(timezone.utc).isoformat()


def computer_entries() -> list[dict[str, Any]]:
    return [e for e in CATALOG if e["kind"] in {"app", "cli"}]


def start_many(installs: Installs, cap_ids: list[str]) -> list[dict[str, Any]]:
    """Install several capabilities one after another (package managers do not like running in parallel)."""
    queued, manual = [], []
    for cap_id in cap_ids:
        plan = install_plan(BY_ID[cap_id], installs.sandbox_python)
        if "argv" in plan:
            queued.append(cap_id)
            log = installs.log_dir / f"install-{cap_id}.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(f"Queued: $ {' '.join(plan['argv'])}\n", encoding="utf-8")
            installs.jobs[cap_id] = {"id": cap_id, "title": BY_ID[cap_id]["title"], "state": "queued", "where": plan.get("where"),
                                     "started_at": None, "finished_at": None, "exit_code": None, "log": str(log)}
        else:
            manual.append({"id": cap_id, "state": "manual", "message": plan["manual"]})

    def run_all() -> None:
        for cap_id in queued:
            plan = install_plan(BY_ID[cap_id], installs.sandbox_python)
            installs.jobs[cap_id].update(state="running", started_at=datetime.now(timezone.utc).isoformat())
            Path(installs.jobs[cap_id]["log"]).write_text(f"$ {' '.join(plan['argv'])}\n", encoding="utf-8")
            installs._run(cap_id, plan)

    if queued:
        threading.Thread(target=run_all, daemon=True).start()
    return [installs.status(c) or {} for c in queued] + manual
