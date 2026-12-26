from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.models import Agent, KnownStep
from agentoodle.schemas import ToolExecute
from agentoodle.security import require_api_key
from agentoodle.tools.gateway import tool_gateway
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/tools", tags=["tools"], dependencies=[Depends(require_api_key)])


@router.get("")
def list_tools():
    local = [
        {"name": name, "description": schema["function"]["description"], "provider": "built-in"}
        for name, schema in tool_gateway._schemas.items()
        if name in tool_gateway._handlers
    ]
    external = [
        {"name": name, "description": item["schema"]["function"]["description"], "provider": "mcp"}
        for name, item in mcp_bridge.external_tools.items() if not name.startswith("__error__")
    ]
    tool_gateway.refresh_custom_tools()
    custom = [
        {"name": name, "description": item["schema"]["function"]["description"], "provider": "custom"}
        for name, item in tool_gateway.custom_tools.items()
    ]
    apps = [{"name": name, "description": item["schema"]["function"]["description"], "provider": "integration"} for name, item in tool_gateway.integration_tools.items()]
    return local + external + custom + apps


@router.get("/known")
def known_steps(db: Session = Depends(get_db)):
    """The first steps the agent does at once, because it has worked them out before (core/known.py)."""
    return [{"id": str(k.id), "words": k.words, "steps": [c.get("function") for c in k.calls], "why": k.why, "used": k.used, "used_at": k.used_at} for k in db.scalars(select(KnownStep).order_by(KnownStep.used_at.desc()))]


@router.delete("/known/{step_id}")
def forget_known_step(step_id: UUID, db: Session = Depends(get_db)):
    step = db.get(KnownStep, step_id)
    if step is None:
        raise HTTPException(status_code=404, detail="This is not known any more")
    db.delete(step)
    record_audit(db, "known_step.forgotten", "known_step", str(step_id), {}, actor_type="user")
    db.commit()
    return {"ok": True}


@router.get("/hand")
def in_hand(db: Session = Depends(get_db)):
    """What the main agent really sees: a few tools, with everything that can be done as actions of them."""
    from agentoodle.config import get_settings
    from agentoodle.core import tools
    from agentoodle.tools import many, ten

    me = db.scalar(select(Agent).where(Agent.is_system.is_(True)).order_by(Agent.created_at).limit(1))
    if me is None:
        return []
    hand = tools.Hand(tool_gateway.available_for(me), room=many.room(me.model_name or get_settings().ollama_model))
    behind = hand.can()
    return [{"name": (fn := s["function"])["name"], "about": ten._first(fn["description"].split(". Choose an action:")[0], 400), "actions": behind.get(fn["name"]) or [], "searched": fn["name"] in hand.searched}
            for s in hand.shown(None)]


@router.post("/execute")
async def execute_tool(payload: ToolExecute, db: Session = Depends(get_db)):
    agent = db.get(Agent, payload.agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    return await tool_gateway.execute(db, agent, payload.tool_name, payload.arguments)


@router.post("/refresh")
async def refresh_mcp_tools():
    """Re-discover tools on configured MCP servers after server configuration changes."""
    count = await tool_gateway.refresh_external_tools()
    return {"discovered_tools": count, "servers": [
        {"name": name, "transport": config.get("transport", "stdio"),
         "status": "error" if mcp_bridge.external_tools.get(f"__error__{name}") else "checked"}
        for name, config in mcp_bridge.servers.items()
    ]}


def save_toggle(db: Session, name: str, enabled: bool, actor: str = "user") -> None:
    """Persist an on/off switch: the worker applies it within ~15 s and it survives restarts."""
    from agentoodle.integrations.mcp_bridge import TOGGLES_KEY
    from agentoodle.models import PlatformSetting

    row = db.get(PlatformSetting, TOGGLES_KEY)
    if row is None:
        row = PlatformSetting(key=TOGGLES_KEY, value={})
        db.add(row)
    row.value = {**(row.value or {}), name: bool(enabled)}
    record_audit(db, "mcp_server.enabled" if enabled else "mcp_server.disabled", "mcp_server", name, {}, actor_type="user", actor_id=actor)
    db.commit()


@router.get("/servers")
def list_mcp_servers():
    from agentoodle.integrations.mcp_bridge import is_enabled, load_toggles

    toggles = load_toggles() or {}
    return [{"name": name, "transport": cfg.get("transport", "stdio"), "enabled": is_enabled(name, toggles),
             "status": "stopped" if name in mcp_bridge.disabled_servers else ("error" if f"__error__{name}" in mcp_bridge.external_tools else "online"),
             "error": (mcp_bridge.external_tools.get(f"__error__{name}") or {}).get("error"),
             "tool_count": sum(1 for item in mcp_bridge.external_tools.values() if item.get("server") == name)}
            for name, cfg in mcp_bridge.servers.items()]


@router.post("/servers/{server_name}/stop")
async def stop_mcp_server(server_name: str, db: Session = Depends(get_db)):
    try:
        result = await mcp_bridge.stop_server(server_name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    save_toggle(db, server_name, False)
    return result


@router.post("/servers/{server_name}/resume")
async def resume_mcp_server(server_name: str, db: Session = Depends(get_db)):
    if server_name not in mcp_bridge.servers:
        raise HTTPException(status_code=400, detail=f"MCP server '{server_name}' is not configured")
    save_toggle(db, server_name, True)  # saved even if it fails to start, so a fixed config starts next time
    try:
        return await mcp_bridge.resume_server(server_name)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/servers/{server_name}")
async def delete_mcp_server_runtime(server_name: str):
    """Remove a configured MCP server from this running process only.

    Persistent configuration remains in MCP_SERVERS_JSON and will be reloaded on restart.
    """
    try:
        result = await mcp_bridge.delete_server(server_name)
        return {**result, "note": "Runtime-only removal; remove the server from MCP_SERVERS_JSON to persist deletion."}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
