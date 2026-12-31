"""Capability catalog API: what Agentoodle can do, what is installed, and installing what a job needs.

Python libraries install into the isolated Python sandbox (next to the Python tool). Apps and command-line tools install
on the user's computer: directly when Agentoodle runs natively, or through the desktop host helper in Docker mode.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agentoodle.capabilities import installer
from agentoodle.capabilities.registry import BY_ID, CATALOG, LEVELS, search
from agentoodle.config import get_settings
from agentoodle.db import get_db
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/capabilities", tags=["capabilities"], dependencies=[Depends(require_api_key)])


def sandbox_python() -> str:
    root = Path(os.environ.get("PYTHON_SANDBOX_DIR", ".python-sandbox")).resolve()
    return str(root / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))


_installs: installer.Installs | None = None


def installs() -> installer.Installs:
    global _installs
    if _installs is None:
        _installs = installer.Installs(get_settings().workspace_dir.resolve().parent / "data" / "capability-installs", sandbox_python())
    return _installs


def _on_host(entry: dict[str, Any]) -> bool:
    """Apps and CLIs go to the user's computer; in Docker that means the desktop host helper."""
    return entry["kind"] in {"app", "cli"} and bool(get_settings().desktop_host_url)


_cache: dict[str, Any] = {"at": 0.0, "status": {}}


_looking = threading.Lock()


def _look_again() -> None:
    try:
        statuses(True)
    except Exception:  # noqa: BLE001 - what was seen last stays, the next one who asks starts another look
        logging.getLogger("agentoodle.capabilities").warning("what is installed could not be looked at", exc_info=True)
    finally:
        _looking.release()


def statuses(refresh: bool = False) -> dict[str, dict[str, Any]]:
    """What is there on this computer. Whoever opens the page gets what was seen last at once; when that is older than half a minute it is looked at anew behind it
    (the look takes 4.7 seconds, and the page stood empty for as long, 2026-12-26). After an install `at` is 0: then it is waited for."""
    if not refresh and _cache["at"] and _cache["status"]:
        if time.time() - _cache["at"] > 30 and _looking.acquire(blocking=False):
            threading.Thread(target=_look_again, daemon=True, name="capabilities").start()
        return _cache["status"]
    from agentoodle.api.routes.desktop import host_call

    out = installer.detect(CATALOG, sandbox_python(), where="python" if get_settings().desktop_host_url else "all")
    if get_settings().desktop_host_url:
        host = host_call("GET", "/capabilities/status")
        if "unreachable" in host:
            for e in installer.computer_entries():
                out[e["id"]] = {"status": "unknown", "detail": "Start the desktop host helper to check apps on your computer."}
        else:
            out.update(host.get("status") or {})
    for e in CATALOG:
        out.setdefault(e["id"], {"status": "unknown"})
    _cache.update(at=time.time(), status=out)
    return out


def _view(entry: dict[str, Any], status: dict[str, Any]) -> dict[str, Any]:
    job = installs().status(entry["id"])
    return {**entry, "state": status, "job": job}


@router.get("")
def list_capabilities(q: str = "", level: str = "", category: str = "", refresh: bool = False):
    status = statuses(refresh)
    items = search(q, limit=60) if q.strip() else CATALOG
    items = [e for e in items if (not level or e["level"] == level) and (not category or e["category"] == category)]
    base = [e for e in CATALOG if e["level"] == "base"]
    return {
        "items": [_view(e, status.get(e["id"], {})) for e in items],
        "levels": LEVELS, "categories": sorted({e["category"] for e in CATALOG}),
        "base": {"total": len(base), "installed": sum(1 for e in base if status.get(e["id"], {}).get("status") in {"installed", "builtin"}),
                 "missing": [e["id"] for e in base if status.get(e["id"], {}).get("status") == "missing"]},
        "mode": "desktop host" if get_settings().desktop_host_url else "this computer",
    }


class ResolveIn(BaseModel):
    prompt: str


@router.post("/resolve")
async def resolve_capabilities(payload: ResolveIn, db: Session = Depends(get_db)):
    """The intent-based installation plan for a request: what it needs (chosen by the decision model from the whole
    catalog), what is already here, and what must be installed."""
    import asyncio

    from agentoodle.capabilities.decide import decide_capabilities

    decision = await decide_capabilities(payload.prompt, db)
    status = await asyncio.to_thread(statuses)
    needed = [BY_ID[i] for i in decision["capabilities"] if i in BY_ID]
    plan = []
    for e in needed:
        st = status.get(e["id"], {}).get("status", "unknown")
        action = {"installed": "use", "builtin": "use", "missing": "install (needs your approval)" if e["installation"]["requires_approval"] else "install",
                  "connect": "connect your account", "unsupported": "not possible on this OS", "container": "set up a service",
                  }.get(st, "check")
        plan.append({"id": e["id"], "title": e["title"], "status": st, "action": action, "access": e["access"],
                     "requirements": e["requirements"], "level": e["level"]})
    return {"capabilities": plan, "decision": {k: v for k, v in decision.items() if k != "capabilities"}, "steps": [
        "Check whether the tools are already available.", "Select compatible tools.",
        "Check licensing, dependencies and system requirements.", "Request approval for specialist applications.",
        "Install in an isolated environment.", "Register the new capabilities.", "Execute and verify the result."]}


@router.post("/{cap_id}/install", status_code=202)
def install_capability(cap_id: str, db: Session = Depends(get_db)):
    """Pressing Install is the person's approval (agents ask through the capability_install tool, which waits)."""
    if cap_id == "base":
        return install_base(db)
    entry = BY_ID.get(cap_id)
    if entry is None:
        raise HTTPException(404, f"Unknown capability '{cap_id}'")
    record_audit(db, "capability.install_requested", "capability", cap_id, {"title": entry["title"]}, actor_type="user", actor_id="user")
    db.commit()
    _cache["at"] = 0.0
    if _on_host(entry):
        from agentoodle.api.routes.desktop import host_call

        result = host_call("POST", f"/capabilities/install/{cap_id}")
        if "unreachable" in result:
            raise HTTPException(503, "The desktop host helper is not running, so apps cannot be installed on your computer. "
                                     "Start it with scripts/desktop-host.ps1 (Windows) or scripts/desktop-host.sh.")
        return result
    return installs().start(cap_id)


@router.get("/{cap_id}/install")
def install_status(cap_id: str):
    entry = BY_ID.get(cap_id)
    if entry is None:
        raise HTTPException(404, f"Unknown capability '{cap_id}'")
    if _on_host(entry):
        from agentoodle.api.routes.desktop import host_call

        return host_call("GET", f"/capabilities/install/{cap_id}")
    return installs().status(cap_id) or {"id": cap_id, "state": "idle"}


@router.post("/base/install", status_code=202)
def install_base(db: Session = Depends(get_db)):
    """Install every missing base capability (Python libraries into the sandbox, tools onto the computer)."""
    status = statuses(refresh=True)
    missing = [e for e in CATALOG if e["level"] == "base" and status.get(e["id"], {}).get("status") == "missing"]
    local = [e["id"] for e in missing if not _on_host(e)]
    host = [e["id"] for e in missing if _on_host(e)]
    record_audit(db, "capability.base_install", "capability", "base", {"local": local, "host": host}, actor_type="user", actor_id="user")
    db.commit()
    results = installer.start_many(installs(), local) if local else []
    if host:
        from agentoodle.api.routes.desktop import host_call

        results.append(host_call("POST", "/capabilities/install-many", {"ids": host}))
    _cache["at"] = 0.0
    return {"started": local + host, "results": results}


def auto_install_base() -> None:
    """Base capabilities are installed by default: at startup, install any that are missing (once per base set;
    the result is in MCP & tools → Capabilities and in the audit log). Turn off with CAPABILITIES_AUTO_BASE=false."""
    import hashlib
    import json

    from agentoodle.db import PlatformSession

    if os.environ.get("CAPABILITIES_AUTO_BASE", "true").lower() in {"0", "false", "no"}:
        return
    base_ids = sorted(e["id"] for e in CATALOG if e["level"] == "base")
    marker = get_settings().workspace_dir.resolve().parent / "data" / "base-install.json"
    digest = hashlib.sha1(",".join(base_ids).encode()).hexdigest()[:12]
    try:
        if json.loads(marker.read_text(encoding="utf-8")).get("digest") == digest:
            return
    except (OSError, ValueError):
        pass
    try:
        with PlatformSession() as db:
            result = install_base(db)
        if any(isinstance(r, dict) and "unreachable" in r for r in result.get("results", [])):
            return  # the desktop helper is not up yet: try again at the next start
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"digest": digest, "started": result.get("started"), "at": time.time()}), encoding="utf-8")
    except Exception:  # noqa: BLE001 — never break startup; the UI still offers "Install base set"
        pass
