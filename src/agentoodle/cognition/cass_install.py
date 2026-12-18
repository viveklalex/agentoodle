"""Background installer for CASS (owner-enabled with CASS_AUTO_INSTALL, on by default).

Downloads the official release binary for this platform from the project's GitHub releases, verifies it against BOTH
the SHA-256 digest GitHub publishes for the asset and the release's own .sha256 file (any mismatch = nothing is
installed), unpacks it into Agentoodle's own tools folder (AGENTOODLE_TOOLS_DIR, default ~/.agentoodle/tools) and
points CASS_BIN at it. It never runs an install script, never touches PATH or other programs, and never starts the
CASS TUI. Then a first `cass index` runs in the background so search has data.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import shutil
import tarfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentoodle.cass")
REPO = "Dicklesworthstone/coding_agent_session_search"
_lock = threading.Lock()
_state: dict[str, Any] = {"status": "idle"}


def tools_dir() -> Path:
    return Path(os.environ.get("AGENTOODLE_TOOLS_DIR") or Path.home() / ".agentoodle" / "tools")


def asset_name() -> str | None:
    system, machine = platform.system().lower(), platform.machine().lower()
    arch = "arm64" if machine in {"arm64", "aarch64"} else "amd64" if machine in {"x86_64", "amd64"} else None
    if arch is None:
        return None
    if system == "windows":
        return f"cass-windows-{arch}.zip"
    if system == "darwin":
        return f"cass-darwin-{arch}.tar.gz"
    if system == "linux":
        return f"cass-linux-{arch}.tar.gz"
    return None


def installed_binary() -> Path | None:
    exe = "cass.exe" if platform.system() == "Windows" else "cass"
    found = sorted(tools_dir().glob(f"cass/*/**/{exe}"))
    return found[-1] if found else None


def _get(url: str, timeout: float = 60) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "agentoodle-cass-installer", "Accept": "application/octet-stream, application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def install(force: bool = False) -> dict[str, Any]:
    """Install (or find) CASS. Returns {ok, binary, version} or {ok: False, error}."""
    if not force:
        existing = os.environ.get("CASS_BIN") or shutil.which("cass") or (str(installed_binary()) if installed_binary() else None)
        if existing:
            os.environ["CASS_BIN"] = existing
            return {"ok": True, "binary": existing, "already": True}
    name = asset_name()
    if name is None:
        return {"ok": False, "error": f"no CASS build for {platform.system()} {platform.machine()}"}
    rel = json.loads(_get(f"https://api.github.com/repos/{REPO}/releases/latest", 30))
    assets = {a["name"]: a for a in rel.get("assets") or []}
    if name not in assets or f"{name}.sha256" not in assets:
        return {"ok": False, "error": f"release {rel.get('tag_name')} has no {name} with a checksum"}
    a = assets[name]
    data = _get(a["browser_download_url"], 600)
    digest = hashlib.sha256(data).hexdigest()
    published = str(a.get("digest") or "").removeprefix("sha256:")
    listed = _get(assets[f"{name}.sha256"]["browser_download_url"], 30).decode().split()[0].strip().lower()
    if digest != listed or (published and digest != published):
        return {"ok": False, "error": "checksum mismatch: nothing installed"}
    version = str(rel.get("tag_name") or "latest").lstrip("v")
    dest = tools_dir() / "cass" / version
    tmp = dest.with_name(dest.name + ".part")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    archive = tmp / name
    archive.write_bytes(data)
    root = tmp.resolve()
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for m in z.namelist():                                   # no path escapes from the archive
                if not (root / m).resolve().is_relative_to(root):
                    return {"ok": False, "error": "unsafe archive"}
            z.extractall(tmp)
    else:
        with tarfile.open(archive) as t:
            t.extractall(tmp, filter="data")
    archive.unlink()
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    exe = installed_binary()
    if exe is None:
        return {"ok": False, "error": "the release did not contain a cass binary"}
    if platform.system() != "Windows":
        exe.chmod(0o755)
    os.environ["CASS_BIN"] = str(exe)
    return {"ok": True, "binary": str(exe), "version": version, "sha256": digest}


def _background(index: bool) -> None:
    with _lock:
        _state.update(status="installing")
        try:
            res = install()
            _state.update(res, status="installed" if res.get("ok") else "failed")
            if res.get("ok") and index:
                from agentoodle.cognition import cass

                _state["status"] = "indexing"
                try:
                    _state["index"] = cass.index(timeout=3600)
                    _state["status"] = "ready"
                except Exception as exc:  # noqa: BLE001 — search still works on what is indexed
                    _state.update(status="installed", index_error=str(exc)[:300])
        except Exception as exc:  # noqa: BLE001 — offline etc.: try again next start
            _state.update(status="failed", error=str(exc)[:300])
            logger.warning("CASS install failed: %s", exc)


def ensure_background(index: bool = True) -> dict[str, Any]:
    """Start the install + first index in a background thread (once per process)."""
    mode = os.environ.get("CASS_AUTO_INSTALL", "true").lower()
    if mode in {"0", "false", "no", "off"}:
        return {"status": "disabled"}
    if Path("/.dockerenv").exists() and mode != "force":
        # a container cannot see the person's agent histories: CASS belongs on the host (desktop helper / host run)
        return {"status": "skipped", "reason": "running in a container"}
    if _state.get("status") in {"installing", "indexing", "ready"}:
        return dict(_state)
    found = installed_binary()
    if found and not os.environ.get("CASS_BIN"):
        os.environ["CASS_BIN"] = str(found)
    threading.Thread(target=_background, args=(index,), daemon=True, name="cass-install").start()
    return {"status": "started"}


def status() -> dict[str, Any]:
    return dict(_state)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    r = install()
    print(json.dumps(r, indent=2))
