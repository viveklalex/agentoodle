import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from agentoodle import __version__
from agentoodle.api.routes import access as access_routes
from agentoodle.api.routes import jobs as jobs_routes
from agentoodle.api.routes import agents, approvals, activity, memory, ops, plans, schedules, system, tasks, tools, apps, data_sources, chat, lineage, lineage_dashboard, events, plugins, executions, settings as settings_routes, integrations as integrations_routes, workflows as workflows_routes, web_search as web_search_routes, hitl as hitl_routes, knowledge as knowledge_routes, deliveries as deliveries_routes, desktop as desktop_routes, capabilities as capabilities_routes, profile as profile_routes, notifications as notifications_routes, activities as activities_routes, receipt as receipt_routes, versions as versions_routes, together as together_routes, calendar as calendar_routes, structure as structure_routes, evomind as evomind_routes
from agentoodle.api.routes import overseer as overseer_routes
from agentoodle.api.routes import signin as signin_routes
from agentoodle.api.routes import faces as faces_routes, leaders as leaders_routes, meetings as meetings_routes, rooms as rooms_routes, voice as voice_routes
from agentoodle.api.routes import cognition as cognition_routes
from agentoodle.api.routes import model_registry as model_registry_routes
from agentoodle.config import get_settings
from agentoodle.security import OwnPageOnly
from agentoodle.db import PlatformSession, init_db
from agentoodle.apps.service import repair_board_ids
from agentoodle.services.agents import seed_default_agents
from agentoodle.plugins.service import seed_skills
from agentoodle.tools.gateway import tool_gateway
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.mcp_server import Served
from agentoodle.observability import configure_logging, configure_tracing

configure_logging("api")


def _platform_as_tool() -> None:
    """What the platform can do is found by meaning (itself.py, /mcp). What an update brought has no vector yet, and the first who asked did not find it: the calendar was missing (2027-01-02)."""
    from agentoodle import itself
    from agentoodle.tools import semantic

    semantic.rank("calendar", [{"name": o["name"], "description": o["description"]} for o in itself.read(app.openapi()).values()], True)


def _read_ahead() -> None:
    """What the first look at a page would have to read for seconds after a start (all recorded events, what is installed on the computer) is read before anybody looks."""
    from agentoodle.db import engine
    from agentoodle.services import event_rows

    if engine.dialect.name != "postgresql":
        return
    with PlatformSession() as db:
        for read in (lambda: event_rows.since(db, None), capabilities_routes.statuses, _platform_as_tool):
            try:
                read()
            except Exception as exc:  # noqa: BLE001 - then the first look reads it, as before
                logging.getLogger("agentoodle.main").warning("not read ahead: %s", type(exc).__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    from agentoodle.llm.ollama_resolve import resolve_ollama

    resolve_ollama()
    init_db()
    try:
        from agentoodle.evomind.storage import ensure_schema as _ensure_evomind

        _ensure_evomind()
    except Exception:  # noqa: BLE001 - optional extension must never block API startup
        pass
    with PlatformSession() as db:
        seed_default_agents(db)
        repair_board_ids(db)
        seed_skills(db)
        try:
            from agentoodle.tools.replaced import move_grants
            move_grants(db)
        except Exception:  # noqa: BLE001 — never block startup on this
            db.rollback()
        try:
            from agentoodle.jobs.self_improve import ensure as ensure_self_improve
            ensure_self_improve(db)
        except Exception:  # noqa: BLE001 — never block startup on this
            db.rollback()
    try:  # make sure the computer-files server sees the saved scope (also after the helper restarted)
        from agentoodle.api.routes.desktop import files_scope, sync_files_scope

        with PlatformSession() as db:
            sync_files_scope(files_scope(db))
    except Exception:  # noqa: BLE001 — never block startup on this
        pass
    import threading

    from agentoodle.api.routes.capabilities import auto_install_base

    threading.Thread(target=auto_install_base, name="base-capabilities", daemon=True).start()
    from agentoodle.cognition.cass_install import ensure_background as ensure_cass

    threading.Thread(target=_read_ahead, name="pages-ahead", daemon=True).start()
    ensure_cass()                         # CASS install + first index in the background (host only)
    await tool_gateway.refresh_external_tools()

    async def keep_servers_connected() -> None:
        # The UI's server status comes from THIS process: reconnect servers that were unreachable (e.g. the desktop
        # host helper started after the API) and pick up switch changes, like the worker does.
        while True:
            await asyncio.sleep(30)
            try:
                await mcp_bridge.sync_toggles()
            except Exception:  # noqa: BLE001 — retried on the next round
                logging.getLogger("agentoodle.main").warning("Reconnecting or resuming waiting jobs failed", exc_info=True)

    from agentoodle.live import ear

    ear.listen()
    reconnect = asyncio.create_task(keep_servers_connected())
    try:
        async with contextlib.AsyncExitStack() as stack:
            try:
                await stack.enter_async_context(served.made())
            except Exception:  # noqa: BLE001 - the pages do not need it
                logging.getLogger("agentoodle.main").warning("the MCP server of the platform could not be started", exc_info=True)
            yield
    finally:
        reconnect.cancel()
        await mcp_bridge.close()


app = FastAPI(
    title="Agentoodle API",
    description="A lightweight, PostgreSQL-first agent operating system with a Model registry (local or remote models).",
    version=__version__,
    lifespan=lifespan,
)

app.add_middleware(OwnPageOnly)

static_dir = Path(__file__).parent / "static"


class PageFiles(StaticFiles):
    """What the page asks for with its version in the address (?v=) never changes under that address: the browser keeps it and asks no more."""
    async def get_response(self, path, scope):
        answer = await super().get_response(path, scope)
        answer.headers["Cache-Control"] = "public, max-age=31536000, immutable" if scope.get("query_string", b"").startswith(b"v=") else "no-cache"
        return answer


served = Served()
app.mount("/mcp", served, name="mcp")
app.mount("/static", PageFiles(directory=static_dir), name="static")
app.include_router(system.router)
app.include_router(signin_routes.router)
app.include_router(agents.router)
app.include_router(tasks.router)
app.include_router(voice_routes.router)
app.include_router(leaders_routes.router)
app.include_router(meetings_routes.router)
app.include_router(receipt_routes.router)
app.include_router(versions_routes.router)
app.include_router(plans.router)
app.include_router(approvals.router)
app.include_router(access_routes.router)
app.include_router(jobs_routes.router)
app.include_router(activity.router)
app.include_router(memory.router)
app.include_router(schedules.router)
app.include_router(tools.router)
app.include_router(data_sources.router)
app.include_router(chat.router)
app.include_router(lineage_dashboard.router)
app.include_router(lineage.router)
app.include_router(apps.router)
app.include_router(ops.router)
app.include_router(events.router)
app.include_router(plugins.router)
app.include_router(executions.router)
app.include_router(settings_routes.router)
app.include_router(integrations_routes.router)
app.include_router(workflows_routes.router)
app.include_router(web_search_routes.router)
app.include_router(hitl_routes.router)
app.include_router(knowledge_routes.router)
app.include_router(deliveries_routes.router)
app.include_router(desktop_routes.router)
app.include_router(capabilities_routes.router)
app.include_router(profile_routes.router)
app.include_router(notifications_routes.router)
app.include_router(activities_routes.router)
app.include_router(together_routes.router)
app.include_router(calendar_routes.router)
app.include_router(structure_routes.router)
app.include_router(rooms_routes.router)
app.include_router(faces_routes.router)
app.include_router(overseer_routes.router)
app.include_router(cognition_routes.router)
app.include_router(evomind_routes.router)
app.include_router(model_registry_routes.router)
configure_tracing(app)


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-cache"})


def run() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run("agentoodle.main:app", host="0.0.0.0", port=8000, reload=settings.environment == "development")


if __name__ == "__main__":
    run()
