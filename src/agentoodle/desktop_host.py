"""Desktop host helper: lets a Docker install of Agentoodle use the CUA Driver on the real desktop.

Containers have no screen, so the CUA Driver must run on the host, in the logged-in desktop session. Start this helper
there (``scripts/desktop-host.ps1`` on Windows, ``scripts/desktop-host.sh`` on macOS/Linux). It:

* installs the CUA Driver on the host when the CUA switch in MCP & tools is turned on (CUA's official installer),
* serves the driver's MCP tools over streamable HTTP at ``/mcp`` (one ``cua-driver mcp`` process, started on demand),
* serves Agentoodle's Terminal Execution tools at ``/terminal/mcp``, so commands run on this computer (its shells, git,
  package managers, files) and not inside a container, in the project's ``workspace`` folder (the one the containers mount),
* reports status at ``/status``.

Every request needs ``Authorization: Bearer <DESKTOP_HOST_TOKEN>``; the containers get the same token from ``.env``.
Needs only ``mcp``, ``starlette`` and ``uvicorn`` (no database).
"""
from __future__ import annotations

import argparse
import contextlib
import sys
import hmac
import json
import os
import platform
import subprocess
from pathlib import Path
from typing import Any

import anyio
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

if "OPENBLAS_NUM_THREADS" not in os.environ:          # numpy sets aside 480 MB for threads that this helper never uses; only for itself, what it starts for an agent may use them all
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    with contextlib.suppress(ImportError):
        import numpy  # noqa: F401
    del os.environ["OPENBLAS_NUM_THREADS"]

from agentoodle import speed
from agentoodle.cua_setup import DOCS, INSTALL_SOURCES, SYSTEM, InstallJob, desktop_session, locate_driver

DATA = Path(os.environ.get("DESKTOP_HOST_DATA") or Path.home() / ".agentoodle-desktop-host")
WORKSPACE = Path(os.environ.get("DESKTOP_HOST_WORKSPACE") or Path(__file__).resolve().parents[2] / "workspace")
job = InstallJob(DATA / "cua-install.log")


ANSWER_SECONDS = 10.0          # how long a server may stay silent when asked for its tool list


class Line:
    """One running server process: its session, the calls it still works on, and whether it is to go."""

    def __init__(self) -> None:
        self.session: ClientSession | None = None
        self.calls, self.retired = 0, False
        self.closed, self.idle = anyio.Event(), anyio.Event()       # go now; replaced: go when the last call is answered


class Upstream:
    """One long-lived ``cua-driver mcp`` session, opened on first use and reopened after it dies."""

    def __init__(self, params, own: bool = False) -> None:
        self.params = params  # () -> StdioServerParameters; raises RuntimeError when the server can't be started
        self.line: Line | None = None
        self.error: str | None = None
        self.want = anyio.Event()
        self.ready = anyio.Event()
        self.lock = anyio.Lock()
        self.own, self.code = own, 0.0

    @property
    def session(self) -> ClientSession | None:
        return self.line.session if self.line else None

    async def run(self) -> None:
        self.want = anyio.Event()
        self.ready = anyio.Event()
        self.lock = anyio.Lock()
        async with anyio.create_task_group() as tg:
            while True:
                await self.want.wait()
                self.want = anyio.Event()
                tg.start_soon(self._serve, self.ready)

    async def _serve(self, ready: anyio.Event) -> None:
        line = Line()
        try:
            async with stdio_client(self.params()) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    line.session, self.line, self.error = session, line, None
                    ready.set()
                    async with anyio.create_task_group() as tg:
                        async def until(event: anyio.Event) -> None:
                            await event.wait()
                            tg.cancel_scope.cancel()
                        tg.start_soon(until, line.closed)
                        tg.start_soon(until, line.idle)
        except Exception as exc:  # noqa: BLE001 — reported to the caller and in /status
            self.error = f"{type(exc).__name__}: {exc}"[:800]
        finally:
            if self.line is line:
                self.line = None
            ready.set()

    def _renew(self) -> None:
        """An update of the platform reaches this helper's own servers at their next call, not only at the next logon. The old one finishes what it
        works on: a call that never came back once kept the old version for a day, and agents read files with a limit that was long gone."""
        newest = max((p.stat().st_mtime for folder in ("mcp_servers", "files", "omni_desktop") for p in (Path(__file__).parent / folder).glob("*.py")), default=0.0)
        if self.line is not None and self.own and newest > self.code:
            old, self.line = self.line, None
            old.retired = True
            if not old.calls:
                old.idle.set()
        if self.line is None:
            self.code = newest

    async def get(self) -> ClientSession:
        async with self.lock:
            self._renew()
            if self.line is None:
                self.ready = anyio.Event()
                self.want.set()
                await self.ready.wait()
            if self.line is None or self.line.session is None:
                raise RuntimeError(self.error or "the MCP server could not start")
            return self.line.session

    async def call(self, tool: str, arguments: dict[str, Any]) -> types.CallToolResult:
        session = await self.get()
        line = self.line
        if line is None or line.session is not session:                # it went away between two lines of code: once more
            return await self.call(tool, arguments)
        line.calls += 1
        try:
            return await session.call_tool(tool, arguments)
        except Exception:
            self.reset(line)  # the server process went away: start a fresh one next time
            raise
        finally:
            line.calls -= 1
            if line.retired and not line.calls:
                line.idle.set()

    def reset(self, line: Line | None = None) -> None:
        line = line or self.line
        if line is not None:
            line.closed.set()
            if self.line is line:
                self.line = None

    async def tools(self) -> types.ListToolsResult:
        """The tool list, which any healthy server gives at once. One that stays silent (its process died or hangs) is
        started again and asked once more, so the helper heals itself instead of leaving every caller waiting."""
        for last in (False, True):
            session = await self.get()
            line = self.line
            try:
                with anyio.fail_after(ANSWER_SECONDS):
                    return await session.list_tools()
            except Exception:
                self.reset(line)
                if last:
                    raise
        raise RuntimeError("the MCP server does not answer")


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _env_value(key: str) -> str:
    """From the environment, else from the project's .env (so the helper can start on its own, with no script)."""
    if os.environ.get(key, "").strip():
        return os.environ[key].strip()
    env = PROJECT_ROOT / ".env"
    if env.is_file():
        for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() == key:
                return v.strip().strip('"').strip("'")
    return ""


def active_backend() -> str:
    """Return 'omni' (default cross-platform module) or 'cua' (legacy TryCua driver)."""
    return (os.environ.get("DESKTOP_BACKEND") or _env_value("DESKTOP_BACKEND") or "omni").strip().lower()


def omni_desktop_params() -> StdioServerParameters:
    return StdioServerParameters(command=sys.executable, args=["-m", "agentoodle.mcp_servers.omni_desktop"], env=dict(os.environ))


def cua_params() -> StdioServerParameters:
    driver = locate_driver()
    if not driver:
        raise RuntimeError("cua-driver is not installed on this computer: switch CUA on in MCP & tools to install it")
    return StdioServerParameters(command=driver, args=["mcp"], env=dict(os.environ))


def terminal_params() -> StdioServerParameters:
    WORKSPACE.mkdir(parents=True, exist_ok=True)
    return StdioServerParameters(command=sys.executable, args=[
        "-m", "agentoodle.mcp_servers.terminal", "--workspace", str(WORKSPACE),
        "--max-seconds", os.environ.get("TERMINAL_MAX_SECONDS", "600")], env=dict(os.environ))


def make_proxy(name: str, upstream: Upstream) -> Server:
    server = Server(name)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return (await upstream.tools()).tools

    @server.call_tool(validate_input=False)
    async def call_tool(tool: str, arguments: dict[str, Any]) -> Any:
        result = await upstream.call(tool, arguments or {})
        if result.isError:
            text = " ".join(c.text for c in result.content if isinstance(c, types.TextContent))
            raise RuntimeError(text or f"{tool} failed")
        if result.structuredContent is not None:
            return result.content, result.structuredContent
        return result.content

    return server


FILES_CONFIG = DATA / "computer_files.json"


def files_params() -> StdioServerParameters:
    return StdioServerParameters(command=sys.executable, args=[
        "-m", "agentoodle.mcp_servers.local_files", "--config", str(FILES_CONFIG)], env=dict(os.environ))


def ai_browser_server():
    from agentoodle.ai_browser.manager import get_browser_manager
    from agentoodle.ai_browser.server import build_server

    mcp = build_server(get_browser_manager())
    return mcp._mcp_server


omni_upstream = Upstream(omni_desktop_params, own=True)
cua_upstream = Upstream(cua_params)
upstream = omni_upstream if active_backend() != "cua" else cua_upstream
SERVICES = {"terminal": Upstream(terminal_params), "files": Upstream(files_params, own=True)}
terminal_upstream = SERVICES["terminal"]


def _ai_browser_health() -> dict[str, Any]:
    try:
        from agentoodle.ai_browser.manager import get_browser_manager

        return get_browser_manager().health()
    except Exception as exc:  # noqa: BLE001
        return {"running": False, "error": str(exc)}


def status() -> dict[str, Any]:
    backend = active_backend()
    driver = locate_driver()
    has_desktop, note = desktop_session()
    return {
        "os": SYSTEM, "host": platform.node(), "home": str(Path.home()), "desktop_session": has_desktop, "desktop_note": note,
        "backend": backend,
        "omni_desktop": {
            "installed": True,
            "path": "agentoodle.mcp_servers.omni_desktop",
            "running": omni_upstream.session is not None,
            "error": omni_upstream.error,
        },
        "cua": {"installed": bool(driver), "path": driver, "running": cua_upstream.session is not None, "error": cua_upstream.error,
                "install_command": INSTALL_SOURCES.get(SYSTEM), "docs": DOCS, "needs_permissions": SYSTEM == "Darwin"},
        "services": {name: {"running": up.session is not None, "error": up.error} for name, up in SERVICES.items()},
        "ai_browser": _ai_browser_health(),
        "terminal": {"workspace": str(WORKSPACE), "running": terminal_upstream.session is not None, "error": terminal_upstream.error},
        "installer": {"state": job.state, "started_at": job.started_at, "finished_at": job.finished_at,
                      "exit_code": job.exit_code, "error": job.error, "log": job.tail()},
    }


def build_app(token: str) -> Starlette:
    active_up = omni_upstream if active_backend() != "cua" else cua_upstream
    manager = StreamableHTTPSessionManager(app=make_proxy("omni-desktop-host" if active_backend() != "cua" else "cua-desktop-host", active_up), stateless=True, json_response=True)
    ai_browser_mgr = StreamableHTTPSessionManager(app=ai_browser_server(), stateless=True, json_response=True)
    managers = {name: StreamableHTTPSessionManager(app=make_proxy(f"{name}-desktop-host", up), stateless=True, json_response=True)
                for name, up in SERVICES.items()}

    def authorized(scope_headers: list[tuple[bytes, bytes]]) -> bool:
        given = dict(scope_headers).get(b"authorization", b"").decode()
        return hmac.compare_digest(given, f"Bearer {token}")

    def guarded_asgi(mgr):
        async def app(scope, receive, send):
            if not authorized(scope.get("headers", [])):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
            await mgr.handle_request(scope, receive, send)
        return app

    async def get_status(request: Request):
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(status())

    async def install(request: Request):
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if locate_driver():
            return JSONResponse(status())
        try:
            job.start()
        except (RuntimeError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse(status(), status_code=202)

    async def stop(request: Request):
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        upstream.reset()
        return JSONResponse(status())

    async def files_config(request: Request):
        """GET: the computer-files scope. PUT: replace it (Agentoodle pushes it when you change it in MCP & tools)."""
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        if request.method == "PUT":
            data = await request.json()
            DATA.mkdir(parents=True, exist_ok=True)
            FILES_CONFIG.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            current = json.loads(FILES_CONFIG.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current = {"mode": "computer", "write": True, "folders": []}
        folders = [{**f, "exists": Path(os.path.expandvars(os.path.expanduser(str(f.get("path", ""))))).is_dir()}
                   for f in current.get("folders", [])]
        return JSONResponse({**current, "folders": folders, "home": str(Path.home())})

    from agentoodle.capabilities import installer as cap_installer

    cap_jobs = cap_installer.Installs(DATA / "capability-installs")

    async def caps_status(request: Request):
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        status = await anyio.to_thread.run_sync(lambda: cap_installer.detect(cap_installer.computer_entries(), where="computer"))
        return JSONResponse({"os": SYSTEM, "status": status})

    async def caps_install(request: Request):
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        cap_id = request.path_params["cap_id"]
        if request.method == "GET":
            return JSONResponse(cap_jobs.status(cap_id) or {"id": cap_id, "state": "idle"})
        try:
            return JSONResponse(cap_jobs.start(cap_id), status_code=202)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=404)

    async def caps_install_many(request: Request):
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        ids = [i for i in (await request.json()).get("ids", []) if i in cap_installer.BY_ID]
        return JSONResponse({"results": cap_installer.start_many(cap_jobs, ids)}, status_code=202)

    async def history(request: Request):
        """Coding-agent histories and CASS live in the person's home folder, which containers cannot see: the helper
        reads them (read-only) for Agentoodle. Cursors stay in Agentoodle's database; the helper keeps no state."""
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from agentoodle.cognition import cass, histories

        op = request.path_params["op"]
        body = await request.json() if request.method == "POST" else {}
        try:
            if op == "discover":
                return JSONResponse({"agents": histories.discover()})
            if op == "sources":
                c = histories.CONNECTORS[str(body.get("agent"))]
                return JSONResponse({"sources": await anyio.to_thread.run_sync(histories.source_meta, c)})
            if op == "read":
                c = histories.CONNECTORS[str(body.get("agent"))]
                path = Path(str(body.get("path")))
                if path not in set(await anyio.to_thread.run_sync(c.sources)):
                    return JSONResponse({"error": "not a history source"}, status_code=403)   # no arbitrary reads
                convs, state = await anyio.to_thread.run_sync(c.read, path, dict(body.get("state") or {}))
                return JSONResponse({"conversations": [histories.to_json(x) for x in convs], "state": state,
                                     "changed": histories._changed(path, dict(body.get("state") or {}))})
            if op == "cass_health":
                return JSONResponse(await anyio.to_thread.run_sync(cass.health))
            if op == "cass_info":
                caps = await anyio.to_thread.run_sync(lambda: cass._run("capabilities", [], timeout=20))
                stats = await anyio.to_thread.run_sync(lambda: cass._run("stats", [], timeout=cass.COUNTING))
                return JSONResponse({"capabilities": {"connectors": (caps or {}).get("connectors")}, "stats": stats})
            if op == "cass_index":
                from agentoodle.cognition.sources import start_index_thread

                return JSONResponse(start_index_thread())
            if op == "cass_search":
                hits = await anyio.to_thread.run_sync(lambda: cass.search(
                    str(body.get("query") or ""), limit=int(body.get("limit") or 10), agent=body.get("agent"),
                    workspace=body.get("workspace"), days=body.get("days"), agents=body.get("agents")))
                return JSONResponse({"hits": hits})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)[:300]}, status_code=500)
        return JSONResponse({"error": "unknown"}, status_code=404)

    def _in_scope(path: str) -> bool:
        """Folders the computer-files tool may read (MCP & tools scope) are the folders Agentoodle may study."""
        from agentoodle.mcp_servers.local_files import load_folders

        p = os.path.normcase(os.path.abspath(path))
        return any(p == os.path.normcase(os.path.abspath(f["path"])) or
                   p.startswith(os.path.normcase(os.path.abspath(f["path"])).rstrip("\\/") + os.sep)
                   for f in load_folders(FILES_CONFIG))

    async def folders(request: Request):
        """Read-only understanding of the person's folders for Agentoodle in a container: walk, hash and describe
        changed files, git state, which folders exist. Nothing is written; the database stays in Agentoodle."""
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from agentoodle.cognition import fsscan

        op = request.path_params["op"]
        body = await request.json() if request.method == "POST" else {}
        try:
            if op == "dirs":
                paths = [str(x) for x in body.get("paths") or [] if _in_scope(str(x))]
                return JSONResponse({"dirs": await anyio.to_thread.run_sync(fsscan.usable_dirs, paths)})
            if op == "open":                                  # names of files in window titles, nothing else of the titles
                return JSONResponse({"files": await anyio.to_thread.run_sync(fsscan.open_files)})
            root = str(body.get("root") or "")
            if not root or not _in_scope(root):
                return JSONResponse({"error": "outside the computer-files scope set in MCP & tools"}, status_code=403)
            if op == "scan":
                res = await anyio.to_thread.run_sync(lambda: fsscan.plan(
                    root, dict(body.get("known") or {}), int(body.get("max_index") or 300), float(body.get("budget") or 20)))
                return JSONResponse(res)
            if op == "git":
                return JSONResponse({"repos": await anyio.to_thread.run_sync(fsscan.git_info, root, int(body.get("limit") or 20))})
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": str(exc)[:300]}, status_code=500)
        return JSONResponse({"error": "unknown"}, status_code=404)

    async def voice(request: Request):
        """The process that hears and speaks, and the small window (voice/host.py)."""
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from agentoodle.voice import host

        return JSONResponse(await anyio.to_thread.run_sync(host.run, request.path_params["op"], await request.json(), token))

    async def teach(request: Request):
        """Cross-OS semantic workflow recorder (`Show Me Once`) — no audio, no video, no passwords."""
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from agentoodle.omni_desktop.recorder import get_recorder

        op = request.path_params["op"]
        body = await request.json() if request.method == "POST" else {}
        rec = get_recorder()
        try:
            if op == "status":
                return JSONResponse(rec.status())
            if op == "start" and request.method == "POST":
                return JSONResponse(rec.start(label=str(body.get("label") or "")))
            if op == "stop" and request.method == "POST":
                return JSONResponse(rec.stop())
            if op == "mark" and request.method == "POST":
                return JSONResponse(rec.mark_step(note=str(body.get("note") or ""), kind=str(body.get("kind") or "note")))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": str(exc)[:300]}, status_code=500)
        return JSONResponse({"error": "unknown teach op"}, status_code=404)

    async def ai_browser_control(request: Request):
        """Dedicated AI Browser lifecycle endpoints (start / restart / stop / status)."""
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from agentoodle.ai_browser.manager import get_browser_manager

        mgr = get_browser_manager()
        op = request.path_params["op"]
        try:
            body = await request.json() if request.method == "POST" else {}
        except Exception:
            body = {}
        try:
            if op == "status":
                return JSONResponse(mgr.health())
            if op == "monitor":
                return JSONResponse(mgr.monitor())
            if op == "acquire" and request.method == "POST":
                return JSONResponse(mgr.acquire_job(str((body or {}).get("job_id") or "")))
            if op == "release" and request.method == "POST":
                return JSONResponse(await mgr.release_job(
                    str((body or {}).get("job_id") or ""),
                    close_when_idle=bool((body or {}).get("close_when_idle", True)),
                ))
            if op == "open" and request.method == "POST":
                from agentoodle.ai_browser.operations import AIBrowserOperations

                url = str((body or {}).get("url") or "").strip()
                return JSONResponse(await AIBrowserOperations(mgr).open_for_person(url))
            if op == "handover" and request.method == "POST":
                return JSONResponse(await mgr.handover_to_user(
                    str((body or {}).get("reason") or "Manual user input needed"),
                    tab_id=str((body or {}).get("tab_id") or ""),
                    waiting_agent_id=str((body or {}).get("waiting_agent_id") or ""),
                    wait_for_takeover=bool((body or {}).get("wait_for_takeover", False)),
                ))
            if op == "take-over" and request.method == "POST":
                return JSONResponse(await mgr.release_user_hold(close_when_idle=False))
            if op == "release-hold" and request.method == "POST":
                return JSONResponse(await mgr.release_user_hold(
                    close_when_idle=bool((body or {}).get("close_when_idle", True)),
                ))
            if op == "start" and request.method == "POST":
                return JSONResponse(await mgr.ensure_started())
            if op == "restart" and request.method == "POST":
                return JSONResponse(await mgr.restart())
            if op == "stop" and request.method == "POST":
                return JSONResponse(await mgr.shutdown())
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": str(exc)[:400]}, status_code=500)
        return JSONResponse({"error": "unknown ai-browser op"}, status_code=404)

    async def ai_browser_vault(request: Request):
        """Zero-knowledge Credential Vault management (owner UI only — NEVER returns raw passwords)."""
        if not authorized(request.scope["headers"]):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        from agentoodle.ai_browser.credential_vault import generate_password, get_credential_vault

        vault = get_credential_vault()
        op = request.path_params["op"]
        try:
            body = await request.json() if request.method == "POST" else {}
        except Exception:
            body = {}
        try:
            if op == "status":
                return JSONResponse({"ok": True, **vault.status()})
            if op == "list":
                domain = request.query_params.get("domain", "")
                return JSONResponse({"ok": True, "credentials": vault.list_metadata(domain=domain), "vault": vault.status()})
            if op == "generate" and request.method == "POST":
                return JSONResponse({"ok": True, "password": generate_password(int((body or {}).get("length") or 24))})
            if op == "save" and request.method == "POST":
                saved = vault.save(
                    domain=str((body or {}).get("domain") or ""),
                    username=str((body or {}).get("username") or ""),
                    password=str((body or {}).get("password") or ""),
                    label=str((body or {}).get("label") or ""),
                    totp_secret=str((body or {}).get("totp_secret") or ""),
                    credential_id=str((body or {}).get("credential_id") or ""),
                )
                return JSONResponse({"ok": True, "credential": saved})
            if op == "delete" and request.method == "POST":
                deleted = vault.delete(str((body or {}).get("credential_id") or ""))
                return JSONResponse({"ok": deleted})
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": str(exc)[:300]}, status_code=500)
        return JSONResponse({"error": "unknown vault op"}, status_code=404)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        start_embedding_server()
        try:
            from agentoodle.cognition.cass_install import ensure_background

            ensure_background()               # CASS install + first index on the host, in the background
        except Exception:  # noqa: BLE001
            pass
        async with anyio.create_task_group() as tg:
            tg.start_soon(active_up.run)
            for up in SERVICES.values():
                tg.start_soon(up.run)
            async with contextlib.AsyncExitStack() as stack:
                await stack.enter_async_context(manager.run())
                await stack.enter_async_context(ai_browser_mgr.run())
                for mgr in managers.values():
                    await stack.enter_async_context(mgr.run())
                yield
            from agentoodle.ai_browser.manager import get_browser_manager

            await get_browser_manager().shutdown()
            tg.cancel_scope.cancel()

    return Starlette(routes=[Route("/status", get_status), Route("/cua/install", install, methods=["POST"]),
                             Route("/cua/stop", stop, methods=["POST"]),
                             Route("/files/config", files_config, methods=["GET", "PUT"]),
                             Route("/history/{op}", history, methods=["GET", "POST"]),
                             Route("/fs/{op}", folders, methods=["POST"]),
                             Route("/voice/{op}", voice, methods=["POST"]),
                             Route("/teach/{op}", teach, methods=["GET", "POST"]),
                             Route("/ai-browser/vault/{op}", ai_browser_vault, methods=["GET", "POST"]),
                             Route("/ai-browser/{op}", ai_browser_control, methods=["GET", "POST"]),
                             Route("/capabilities/status", caps_status),
                             Route("/capabilities/install-many", caps_install_many, methods=["POST"]),
                             Route("/capabilities/install/{cap_id}", caps_install, methods=["GET", "POST"]),
                             Mount("/ai-browser/mcp", app=guarded_asgi(ai_browser_mgr)),
                             *[Mount(f"/{name}/mcp", app=guarded_asgi(mgr)) for name, mgr in managers.items()],
                             Mount("/mcp", app=guarded_asgi(manager))],
                     lifespan=lifespan)


def _port_in_use(port: int) -> bool:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


TASK_NAME = "Agentoodle Desktop Host"


def autostart(action: str) -> str:
    """The platform runs its own helper: a per-user Windows logon task starts it with no window (pythonw) and checks
    every 5 minutes, starting it again if it stopped (a second copy exits at once: see _port_in_use)."""
    import subprocess
    if platform.system() != "Windows":
        return "Autostart is set up by the platform on Windows only."
    ps = lambda cmd: subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],  # noqa: E731
                                    capture_output=True, text=True)
    if action == "status":
        r = ps(f"(Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue).State")
        return f"{TASK_NAME}: {r.stdout.strip() or 'not installed'}"
    if action == "remove":
        ps(f"Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false -ErrorAction SilentlyContinue")
        return f"{TASK_NAME}: removed"
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
    src = PROJECT_ROOT / "src"
    q = lambda v: str(v).replace("'", "''")  # noqa: E731
    cmd = (
        f"$a = New-ScheduledTaskAction -Execute '{q(pyw)}' -Argument '-m agentoodle.desktop_host' -WorkingDirectory '{q(src)}';"
        f"$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME;"
        f"$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5);"
        f"$s = New-ScheduledTaskSettingsSet -Hidden -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable "
        f"-MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -Priority 5;"
        f"$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited;"
        f"$task = New-ScheduledTask -Action $a -Trigger @($t1,$t2) -Settings $s -Principal $p "
        f"-Description 'Agentoodle desktop host helper: lets the Agentoodle containers use this desktop (CUA, files, browser, terminal).';"
        f"Register-ScheduledTask -TaskName '{TASK_NAME}' -InputObject $task -Force | Out-Null;"
        f"Start-ScheduledTask -TaskName '{TASK_NAME}'"
    )
    r = ps(cmd)
    if r.returncode:
        return f"{TASK_NAME}: install failed: {(r.stderr or r.stdout).strip()[:500]}"
    return f"{TASK_NAME}: installed and started (hidden; at logon and checked every 5 minutes)"


def start_embedding_server() -> bool:
    """After a restart of the computer the containers and this helper come back by themselves; the small embedding server did not,
    and memory and tool search fell back to comparing words. The project's own script starts it, when a model is set up for it."""
    return any([_start_model("embed-server.ps1", "EMBED_MODEL_PATH"), _start_model("vision-server.ps1", "VISION_MODEL_PATH")])


def _start_model(name: str, setting: str) -> bool:
    script = Path(__file__).resolve().parents[2] / "scripts" / name
    if SYSTEM != "Windows" or not script.is_file() or not _env_value(setting):
        return False
    try:
        subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], cwd=str(script.parents[1]),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        print(f"{name} not started: {exc}")
        return False
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--host", default=os.environ.get("DESKTOP_HOST_BIND", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(_env_value("DESKTOP_HOST_PORT") or "8765"))
    parser.add_argument("--autostart", choices=["install", "remove", "status"],
                        help="Windows: run this helper hidden at logon and restart it if it stops (current user, no admin)")
    args = parser.parse_args()
    if args.autostart:
        print(autostart(args.autostart))
        return
    speed.normal()
    DATA.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        # Started without a window (pythonw, by the Windows logon task): write output to a log file instead.
        log = open(DATA / "desktop-host.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log
    if _port_in_use(args.port):
        print(f"Desktop host already running on port {args.port}; not starting a second copy.")
        return
    token = _env_value("DESKTOP_HOST_TOKEN")
    if len(token) < 16:
        raise SystemExit("Set DESKTOP_HOST_TOKEN (16+ characters, the same value as in Agentoodle's .env) before starting.")
    import uvicorn

    from agentoodle.voice import host as voice_host

    voice_host.at_start()
    print(f"Agentoodle desktop host on {args.host}:{args.port} ({SYSTEM}); backend: {active_backend()} (omni_desktop ready; legacy CUA Driver: {locate_driver() or 'not installed'})")
    uvicorn.run(build_app(token), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
