"""Desktop automation (TryCua CUA Driver) and terminal execution: status, one-click CUA install, connect.

Switching CUA on in MCP & tools is the whole setup: if the driver is missing, CUA's official driver installer runs
(install.ps1 on Windows, install.sh on macOS/Linux; only the cua-driver binary, no VM or Python), with the flags that
stop it from wiring other agent apps (``connect``), registering an elevated auto-start task, or running its demo test.
The log streams to the CUA row. Afterwards the driver is located, checked, and connected as MCP server "cua"
(a plugin row the worker picks up within ~15 s), even if the browser tab was closed meanwhile.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.config import get_settings
from agentoodle.db import get_db
from agentoodle.cua_setup import DOCS, INSTALL_SOURCES, SYSTEM, InstallJob, desktop_session, install_argv, locate_driver  # noqa: F401
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.models import PluginInstall
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event

router = APIRouter(prefix="/api/v1/desktop", tags=["desktop"], dependencies=[Depends(require_api_key)])

job = InstallJob(get_settings().workspace_dir.resolve().parent / "data" / "cua-install.log")
job.on_installed = lambda driver: register_driver(driver)


def register_driver(driver: str) -> None:
    """Record the driver as MCP server "cua" and switch it on. Works from the installer thread (plain DB writes);
    the worker and the API pick it up through sync_installed."""
    from agentoodle.db import PlatformSession
    from agentoodle.integrations.mcp_bridge import TOGGLES_KEY
    from agentoodle.models import PlatformSetting

    config = {"transport": "stdio", "command": driver, "args": ["mcp"]}
    with PlatformSession() as db:
        if "cua" not in mcp_bridge.env_servers:
            plugin = db.scalar(select(PluginInstall).where(PluginInstall.name == "cua"))
            if plugin is None:
                db.add(PluginInstall(name="cua", title="CUA Driver — desktop automation", source="catalog", catalog_id="cua",
                                     description="TryCua CUA Driver: screenshots, windows, apps, mouse, keyboard, accessibility trees.",
                                     config=config, installed_by="user"))
            else:
                plugin.config, plugin.enabled = config, True
        row = db.get(PlatformSetting, TOGGLES_KEY)
        if row is None:
            row = PlatformSetting(key=TOGGLES_KEY, value={})
            db.add(row)
        row.value = {**(row.value or {}), "cua": True}
        add_execution_event(db, "cua.connected", f"CUA Driver connected ({driver})")
        db.commit()


# ----------------------------------------------------------------------------- status / actions
def host_call(method: str, path: str, body: Any = None, timeout: float = 10) -> dict[str, Any]:
    """Docker installs: ask the desktop host helper (runs on the real desktop) about or to install the CUA Driver."""
    import httpx

    settings = get_settings()
    try:
        response = httpx.request(method, settings.desktop_host_url.rstrip("/") + path, timeout=timeout, json=body,
                                 headers={"Authorization": f"Bearer {settings.desktop_host_token}"})
    except httpx.HTTPError as exc:
        return {"unreachable": f"The desktop host helper is not reachable at {settings.desktop_host_url} ({type(exc).__name__}). "
                               "Start it on the computer whose desktop agents should use: scripts/desktop-host.ps1 (Windows) "
                               "or scripts/desktop-host.sh (macOS/Linux)."}
    if response.status_code == 401:
        return {"unreachable": "The desktop host helper refused the token: DESKTOP_HOST_TOKEN must match in .env and on the host."}
    try:
        return response.json()
    except ValueError:
        # An older helper does not know this endpoint (404 page) or answered with plain text: say so instead of crashing.
        return {"unreachable": f"The desktop host helper answered {response.status_code} for {path} — it is probably an older "
                               "version. Restart it (scripts/desktop-host.ps1 on Windows, scripts/desktop-host.sh on macOS/Linux)."}


def cua_enabled() -> bool:
    from agentoodle.integrations.mcp_bridge import is_enabled, load_toggles

    return is_enabled("cua", load_toggles() or {})


def register_omni_desktop() -> None:
    """Record the built-in Omni Desktop MCP server under 'cua' and switch it on."""
    from agentoodle.db import PlatformSession
    from agentoodle.integrations.mcp_bridge import TOGGLES_KEY
    from agentoodle.models import PlatformSetting

    config = {"transport": "stdio", "command": "${PYTHON}", "args": ["-m", "agentoodle.mcp_servers.omni_desktop"]}
    with PlatformSession() as db:
        if "cua" not in mcp_bridge.env_servers:
            plugin = db.scalar(select(PluginInstall).where(PluginInstall.name == "cua"))
            if plugin is None:
                db.add(PluginInstall(name="cua", title="Omni Desktop — cross-platform automation", source="catalog", catalog_id="cua",
                                     description="Cross-platform desktop automation (Windows UIA/SendInput, macOS AX/CGEvent, Linux X11/Wayland).",
                                     config=config, installed_by="user"))
            else:
                plugin.config, plugin.enabled = config, True
        row = db.get(PlatformSetting, TOGGLES_KEY)
        if row is None:
            row = PlatformSetting(key=TOGGLES_KEY, value={})
            db.add(row)
        row.value = {**(row.value or {}), "cua": True}
        add_execution_event(db, "omni_desktop.connected", "Omni Desktop MCP server connected")
        db.commit()


def _status(db: Session) -> dict[str, Any]:
    settings = get_settings()
    backend = (settings.desktop_backend or "omni").strip().lower()
    driver = locate_driver()
    plugin = db.scalar(select(PluginInstall).where(PluginInstall.name == "cua"))
    cua_tools = sorted(n for n in mcp_bridge.external_tools if n.startswith("mcp__cua__"))
    term_tools = sorted(n for n in mcp_bridge.external_tools if n.startswith("mcp__terminal__"))
    cua_error = (mcp_bridge.external_tools.get("__error__cua") or {}).get("error")
    configured = "cua" in mcp_bridge.servers or plugin is not None
    has_desktop, desktop_note = desktop_session()
    host = None
    omni_info: dict[str, Any] = {"installed": True, "path": "agentoodle.mcp_servers.omni_desktop", "running": bool(cua_tools) if backend != "cua" else False, "error": None}
    if settings.desktop_host_url:
        host = host_call("GET", "/status")
        if "unreachable" in host:
            has_desktop, desktop_note, driver = False, host["unreachable"], None
        else:
            backend = str(host.get("backend") or backend).lower()
            has_desktop, desktop_note = host["desktop_session"], f"{host['os']} desktop on {host['host']} (desktop host helper)"
            driver = host["cua"]["path"] if host["cua"]["installed"] else None
            if host.get("omni_desktop"):
                omni_info = host["omni_desktop"]
            if backend != "cua":
                cua_error = cua_error or omni_info.get("error")
            else:
                cua_error = cua_error or host["cua"]["error"]
    installed = bool(omni_info.get("installed", True)) if backend != "cua" else bool(driver)
    active_path = omni_info.get("path", "agentoodle.mcp_servers.omni_desktop") if backend != "cua" else driver
    out = {
        "os": SYSTEM, "desktop_session": has_desktop, "desktop_note": desktop_note,
        "backend": backend,
        "omni_desktop": omni_info,
        "cua": {
            "installed": installed, "path": active_path, "legacy_driver_installed": bool(driver), "legacy_driver_path": driver,
            "configured": configured, "connected": bool(cua_tools),
            "tools": len(cua_tools), "error": cua_error, "auto_detect": settings.cua_auto,
            "install_command": INSTALL_SOURCES.get(SYSTEM), "docs": DOCS, "enabled": cua_enabled(),
            "next_steps": (["Allow Accessibility and Screen Recording permissions in System Settings"] if SYSTEM == "Darwin" else []),
            "needs_permissions": SYSTEM == "Darwin",
        },
        "installer": {"state": job.state, "started_at": job.started_at, "finished_at": job.finished_at,
                      "exit_code": job.exit_code, "error": job.error, "log": job.tail()},
        "terminal": {"enabled": settings.terminal_exec, "connected": bool(term_tools), "tools": len(term_tools),
                     "max_seconds": settings.terminal_max_seconds,
                     "error": (mcp_bridge.external_tools.get("__error__terminal") or {}).get("error")},
        "builtin_computer": {"enabled": settings.computer_use},
    }
    out["mode"] = "desktop_host" if settings.desktop_host_url else "native"
    if host and "unreachable" not in host:
        out["installer"] = host["installer"]
        out["os"] = host["os"]
        out["cua"]["install_command"] = host["cua"]["install_command"]
    return out


@router.get("/status")
async def status(db: Session = Depends(get_db)):
    if job.state == "succeeded" and "cua" not in mcp_bridge.servers:
        await mcp_bridge.sync_installed()  # the installer thread registered it; load it in this process too
    return _status(db)


class InstallRequest(BaseModel):
    confirm: bool = False
    actor: str = "user"


@router.post("/cua/install", status_code=202)
def install_cua(payload: InstallRequest, db: Session = Depends(get_db)):
    if not payload.confirm:
        raise HTTPException(400, "Confirm first: this downloads and runs CUA's official installer on this computer")
    try:
        job.start()
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from None
    record_audit(db, "cua.install_started", "system", "cua", {"command": INSTALL_SOURCES.get(SYSTEM)}, actor_type="user", actor_id=payload.actor)
    add_execution_event(db, "cua.install_started", f"{payload.actor} started the CUA Driver installer")
    db.commit()
    return _status(db)


@router.post("/cua/connect")
async def connect_cua(db: Session = Depends(get_db)):
    """Connect an installed driver as MCP server "cua" and switch it on, for the API and the worker (~15 s)."""
    driver = locate_driver()
    if not driver:
        raise HTTPException(404, "cua-driver is not installed (or not found). Install it first, or set CUA_DRIVER_PATH.")
    register_driver(driver)
    await _load_cua()
    return _status(db)


async def _load_cua() -> None:
    await mcp_bridge.sync_installed()
    if "cua" in mcp_bridge.servers and "cua" in mcp_bridge.disabled_servers:
        try:
            await mcp_bridge.resume_server("cua")
        except Exception:  # noqa: BLE001 — shown as the server's error
            pass


@router.post("/cua/enable", status_code=202)
async def enable_cua(db: Session = Depends(get_db)):
    """Switch desktop automation on: uses Omni Desktop by default (no installer needed), or legacy CUA Driver when DESKTOP_BACKEND=cua."""
    settings = get_settings()
    backend = (settings.desktop_backend or "omni").strip().lower()
    if settings.desktop_host_url:
        from agentoodle.api.routes.tools import save_toggle

        host = host_call("GET", "/status")
        if "unreachable" in host:
            raise HTTPException(503, host["unreachable"])
        host_backend = str(host.get("backend") or backend).lower()
        if host_backend == "cua" and not host["cua"]["installed"] and host["installer"]["state"] != "running":
            started = host_call("POST", "/cua/install")
            if "error" in started or "unreachable" in started:
                raise HTTPException(409, started.get("error") or started.get("unreachable"))
            record_audit(db, "cua.install_started", "system", "cua", {"on": "desktop host"}, actor_type="user", actor_id="user")
            add_execution_event(db, "cua.install_started", "CUA switched on: installing the CUA Driver on the desktop host")
        save_toggle(db, "cua", True)  # the worker connects as soon as the driver answers (retried every 30 s)
        if host_backend != "cua" or host["cua"]["installed"]:
            await _load_cua()
        return _status(db)
    if backend != "cua":
        register_omni_desktop()
        await _load_cua()
        return _status(db)
    driver = locate_driver()
    if driver:
        register_driver(driver)
        await _load_cua()
        return _status(db)
    if job.state != "running":
        try:
            job.start(auto_connect=True)
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(409, str(exc)) from None
        record_audit(db, "cua.install_started", "system", "cua", {"command": INSTALL_SOURCES.get(SYSTEM)}, actor_type="user", actor_id="user")
        add_execution_event(db, "cua.install_started", "CUA switched on: installing the CUA Driver")
        db.commit()
    return _status(db)


@router.post("/cua/disable")
async def disable_cua(db: Session = Depends(get_db)):
    from agentoodle.api.routes.tools import save_toggle

    job.auto_connect = False  # an install still running finishes, but does not switch CUA on
    if "cua" in mcp_bridge.servers and "cua" not in mcp_bridge.disabled_servers:
        await mcp_bridge.stop_server("cua")
    save_toggle(db, "cua", False)
    return _status(db)


# ----------------------------------------------------------------------------- computer files scope
FILES_KEY = "computer_files"
FILES_DEFAULT = {"mode": "computer", "write": True, "folders": []}


class FolderIn(BaseModel):
    path: str
    write: bool = False
    enabled: bool = True


class FilesScope(BaseModel):
    mode: str = "computer"  # computer | folders
    write: bool = True      # computer mode: allow writes at all (each write still needs approval)
    folders: list[FolderIn] = []


def files_scope(db: Session) -> dict[str, Any]:
    from agentoodle.models import PlatformSetting

    row = db.get(PlatformSetting, FILES_KEY)
    return {**FILES_DEFAULT, **(row.value if row and row.value else {})}


def sync_files_scope(scope: dict[str, Any]) -> str | None:
    """Write the scope where the files server reads it: locally (native) and on the desktop host (Docker)."""
    from agentoodle.integrations.mcp_bridge import computer_files_config

    path = computer_files_config()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(scope, indent=2), encoding="utf-8")
    if get_settings().desktop_host_url:
        result = host_call("PUT", "/files/config", scope)
        return result.get("unreachable")
    return None


def _files_view(db: Session) -> dict[str, Any]:
    scope = files_scope(db)
    if get_settings().desktop_host_url:
        host = host_call("GET", "/files/config")
        if "unreachable" not in host:
            return {**scope, "folders": host.get("folders", scope["folders"]), "home": host.get("home"), "where": "desktop host"}
        return {**scope, "home": None, "where": "desktop host", "error": host["unreachable"]}
    folders = [{**f, "exists": Path(os.path.expanduser(f["path"])).is_dir()} for f in scope["folders"]]
    return {**scope, "folders": folders, "home": str(Path.home()), "where": "this computer"}


@router.get("/files")
def get_files_scope(db: Session = Depends(get_db)):
    return _files_view(db)


@router.put("/files")
def put_files_scope(payload: FilesScope, db: Session = Depends(get_db)):
    from agentoodle.models import PlatformSetting

    if payload.mode not in {"computer", "folders"}:
        raise HTTPException(400, "mode must be 'computer' or 'folders'")
    scope = {"mode": payload.mode, "write": payload.write,
             "folders": [f.model_dump() for f in payload.folders if f.path.strip()]}
    row = db.get(PlatformSetting, FILES_KEY)
    if row is None:
        db.add(PlatformSetting(key=FILES_KEY, value=scope))
    else:
        row.value = scope
    record_audit(db, "computer_files.scope_changed", "system", "computer_files", scope, actor_type="user", actor_id="user")
    db.commit()
    error = sync_files_scope(scope)
    return {**_files_view(db), **({"error": error} if error else {})}


@router.post("/cua/permissions")
def grant_cua_permissions(db: Session = Depends(get_db)):
    """macOS: start "cua-driver permissions grant", which opens the system prompts for Accessibility and Screen
    Recording. The person approves them in System Settings; nothing is granted silently."""
    if SYSTEM != "Darwin":
        raise HTTPException(400, "Only macOS needs this step")
    driver = locate_driver()
    if not driver:
        raise HTTPException(404, "cua-driver is not installed")
    try:
        result = subprocess.run([driver, "permissions", "grant"], capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "Waiting for you in System Settings → Privacy & Security; run it again when done."}
    add_execution_event(db, "cua.permissions", "cua-driver permissions grant was run")
    db.commit()
    return {"ok": result.returncode == 0, "output": (result.stdout + result.stderr)[-4000:]}


class TeachStartRequest(BaseModel):
    label: str = ""


class TeachStopRequest(BaseModel):
    name: str = ""
    persist: bool = True


class TeachScheduleRequest(BaseModel):
    recipe: dict[str, Any]
    cron: str = ""
    timezone_name: str = "UTC"


def _teach_host_or_local(method: str, op: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Route semantic recording to `desktop_host` (Docker mode) or local `omni_desktop.recorder` (native mode)."""
    settings = get_settings()
    if settings.desktop_host_url:
        res = host_call(method, f"/teach/{op}", body if method == "POST" else None)
        if "unreachable" in res:
            raise HTTPException(503, res["unreachable"])
        return res
    from agentoodle.omni_desktop.recorder import get_recorder

    rec = get_recorder()
    if op == "status":
        return rec.status()
    if op == "start":
        return rec.start(label=str((body or {}).get("label") or ""))
    if op == "stop":
        return rec.stop()
    raise HTTPException(404, f"Unknown teach op: {op}")


@router.get("/teach/status")
def teach_status():
    return _teach_host_or_local("GET", "status")


@router.post("/teach/start")
def teach_start(payload: TeachStartRequest):
    return _teach_host_or_local("POST", "start", {"label": payload.label})


@router.post("/teach/stop")
def teach_stop(payload: TeachStopRequest):
    from agentoodle.core.macro_compiler import compile_trace

    trace = _teach_host_or_local("POST", "stop")
    recipe = compile_trace(trace, name=payload.name, persist=payload.persist)
    return {"ok": True, "trace_summary": {k: v for k, v in trace.items() if k != "events"}, "recipe": recipe}


@router.post("/teach/schedule")
def teach_schedule(payload: TeachScheduleRequest, db: Session = Depends(get_db)):
    from agentoodle.core.macro_compiler import schedule_compiled_recipe

    res = schedule_compiled_recipe(db, payload.recipe, cron=payload.cron, timezone_name=payload.timezone_name)
    if not res.get("ok"):
        raise HTTPException(400, res.get("error") or "Could not schedule workflow")
    return res


@router.get("/ai-browser/monitor")
def ai_browser_monitor():
    """Live Browser Monitoring payload (Chrome status, tabs, ownership, active/failed ops, latency)."""
    settings = get_settings()
    if settings.desktop_host_url:
        res = host_call("GET", "/ai-browser/monitor")
        if "unreachable" in res:
            return {"unreachable": res["unreachable"], "health": {"running": False, "channel": "chrome"}, "tabs": [], "execution": {}}
        return res
    from agentoodle.ai_browser.manager import get_browser_manager

    return get_browser_manager().monitor()


@router.get("/ai-browser/vault/{op}")
def ai_browser_vault_get(op: str, domain: str = ""):
    if op not in {"status", "list"}:
        raise HTTPException(404, f"Unknown vault op: {op}")
    settings = get_settings()
    if settings.desktop_host_url:
        q = f"?domain={domain}" if (op == "list" and domain) else ""
        res = host_call("GET", f"/ai-browser/vault/{op}{q}")
        if "unreachable" in res:
            raise HTTPException(503, res["unreachable"])
        return res
    from agentoodle.ai_browser.credential_vault import get_credential_vault

    vault = get_credential_vault()
    if op == "status":
        return {"ok": True, **vault.status()}
    return {"ok": True, "credentials": vault.list_metadata(domain=domain), "vault": vault.status()}


@router.post("/ai-browser/vault/{op}")
def ai_browser_vault_post(op: str, payload: dict[str, Any] | None = None):
    if op not in {"save", "delete", "generate"}:
        raise HTTPException(404, f"Unknown vault op: {op}")
    settings = get_settings()
    body = dict(payload or {})
    if settings.desktop_host_url:
        res = host_call("POST", f"/ai-browser/vault/{op}", body)
        if "unreachable" in res:
            raise HTTPException(503, res["unreachable"])
        return res
    from agentoodle.ai_browser.credential_vault import generate_password, get_credential_vault

    vault = get_credential_vault()
    if op == "generate":
        return {"ok": True, "password": generate_password(int(body.get("length") or 24))}
    if op == "save":
        saved = vault.save(
            domain=str(body.get("domain") or ""),
            username=str(body.get("username") or ""),
            password=str(body.get("password") or ""),
            label=str(body.get("label") or ""),
            totp_secret=str(body.get("totp_secret") or ""),
            credential_id=str(body.get("credential_id") or ""),
        )
        return {"ok": True, "credential": saved}
    return {"ok": vault.delete(str(body.get("credential_id") or ""))}


@router.post("/ai-browser/{op}")
async def ai_browser_action(op: str):
    if op not in {"start", "restart", "stop", "release-hold", "take-over"}:
        raise HTTPException(404, f"Unknown ai-browser op: {op}")
    settings = get_settings()
    if settings.desktop_host_url:
        res = host_call("POST", f"/ai-browser/{op}")
        if "unreachable" in res:
            raise HTTPException(503, res["unreachable"])
        return res
    from agentoodle.ai_browser.manager import get_browser_manager

    mgr = get_browser_manager()
    if op == "start":
        return await mgr.ensure_started()
    if op == "restart":
        return await mgr.restart()
    if op == "take-over":
        return await mgr.release_user_hold(close_when_idle=False)
    if op == "release-hold":
        return await mgr.release_user_hold(close_when_idle=True)
    return await mgr.shutdown()
