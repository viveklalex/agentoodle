"""Plugins (MCP servers installed from the UI) and Skills marketplace."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.models import Agent, IntegrationConnection, PluginInstall, Skill
from agentoodle.plugins import check, service
from agentoodle.plugins.catalog import CATALOG, PLACEHOLDERS, requirement_status
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event

router = APIRouter(prefix="/api/v1", tags=["plugins"], dependencies=[Depends(require_api_key)])


class InstallRequest(BaseModel):
    catalog_id: str
    name: str | None = None
    secrets: dict[str, str] = Field(default_factory=dict)
    despite: bool = False               # the person has read what speaks against it and wants it all the same


class CheckRequest(BaseModel):
    catalog_id: str | None = None
    transport: str = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    anew: bool = False


class CustomPluginRequest(BaseModel):
    name: str
    title: str = ""
    description: str = ""
    transport: str = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    secrets: dict[str, str] = Field(default_factory=dict)
    despite: bool = False


class AgentAccess(BaseModel):
    agent_ids: list[UUID]
    actor: str = "user"


class SkillCreate(BaseModel):
    name: str
    title: str = ""
    description: str = ""
    instructions: str
    recommended_tools: list[str] = Field(default_factory=list)


class SkillImport(BaseModel):
    markdown: str


def _server_status(name: str) -> dict[str, Any]:
    tools = [t for t, item in mcp_bridge.external_tools.items() if item.get("server") == name]
    error = (mcp_bridge.external_tools.get(f"__error__{name}") or {}).get("error")
    status = "stopped" if name in mcp_bridge.disabled_servers else ("error" if error else ("online" if tools else "connecting"))
    return {"status": status, "error": error, "tools": sorted(tools)}


def _tool_names(name: str) -> list[str]:
    return sorted(t for t, item in mcp_bridge.external_tools.items() if item.get("server") == name)


# ------------------------------------------------------------------ plugins
@router.get("/plugins/catalog")
def plugin_catalog(db: Session = Depends(get_db)):
    installed = set(db.scalars(select(PluginInstall.catalog_id))) | set(mcp_bridge.env_servers)
    out = []
    for entry in CATALOG:
        reqs = requirement_status(entry.get("requires", []))
        cfg = entry.get("config") or {}
        out.append({**{k: v for k, v in entry.items() if k not in {"config", "signin"}}, "one_click": entry.get("signin") is not None,
                    "key_page": ((entry.get("signin") or {}).get("key_page") or {}).get("open", ""),
                    "implementation": entry.get("implementation") or ("Official MCP (reference)" if entry.get("publisher") in {"Model Context Protocol", "Microsoft"} else "MCP server"),
                    "transport": cfg.get("transport", "stdio"),
                    "command_preview": cfg.get("url") or " ".join([cfg.get("command", "")] + cfg.get("args", [])),
                    "requirements": reqs, "ready": all(reqs.values()),
                    "installed": entry["id"] in installed or entry["name"] in mcp_bridge.servers})
    out.extend({**p, "requirements": {}, "ready": False, "installed": False} for p in PLACEHOLDERS)
    return out


@router.get("/plugins")
def list_plugins(db: Session = Depends(get_db)):
    rows = {p.name: p for p in db.scalars(select(PluginInstall))}
    names = sorted(set(mcp_bridge.servers) | set(rows))
    access = service.agents_with(db, "tool", [t for n in names for t in _tool_names(n)])
    out = []
    for name in names:
        row = rows.get(name)
        cfg = (row.config if row else mcp_bridge.servers.get(name)) or {}
        tools = _tool_names(name)
        agents: dict[str, dict] = {}
        for tool in tools:
            for agent in access.get(tool, []):
                agents[agent["id"]] = agent
        out.append({
            "name": name, "title": (row.title if row else name), "description": row.description if row else "Configured in MCP_SERVERS_JSON (.env)",
            "source": row.source if row else "env", "catalog_id": row.catalog_id if row else None,
            "transport": cfg.get("transport", "stdio"), "command": " ".join([str(cfg.get("command") or cfg.get("url") or "")] + [str(a) for a in cfg.get("args", [])]),
            "has_secrets": bool(row and row.secret_env), "removable": bool(row) and row.source != "signin",
            "installed_at": row.created_at if row else None, "installed_by": row.installed_by if row else "configuration",
            **_server_status(name), "agents": list(agents.values()),
        })
    return out


async def _checked(config: dict[str, Any], despite: bool) -> dict[str, Any]:
    """Nothing is fetched and started unseen. What was looked at is what runs: its version is written down with it."""
    seen = await check.finished(config)
    if seen["verdict"] != check.FINE and not despite:
        raise HTTPException(409, "Held back. " + " ".join(seen["reasons"]))
    return check.pinned(config, check.named(config), (seen.get("facts") or {}).get("version", ""))


@router.post("/plugins/check")
async def check_plugin(payload: CheckRequest):
    """Who made it, how it is used, what is known against it, and what its code does. Asked again while "state" is "reading"."""
    if payload.catalog_id:
        entry = next((e for e in CATALOG if e["id"] == payload.catalog_id), None)
        if not entry:
            raise HTTPException(404, "Unknown catalog plugin")
        config = dict(entry["config"])
    else:
        config = {"transport": payload.transport, "command": payload.command, "args": payload.args, "url": payload.url}
    return await check.look(config, anew=payload.anew)


async def _activate(db: Session, plugin: PluginInstall, actor: str) -> dict[str, Any]:
    db.commit()
    await mcp_bridge.sync_installed()
    from agentoodle.integrations.platform import apps

    apps.adopt(db)                                      # an app of the owner: its news is noticed and remembered from now on
    state = _server_status(plugin.name)
    record_audit(db, "plugin.installed", "plugin", plugin.name, {"source": plugin.source, "status": state["status"], "tools": len(state["tools"])}, actor_type="user", actor_id=actor)
    add_execution_event(db, "plugin.installed", f"Plugin {plugin.title or plugin.name} installed ({state['status']}, {len(state['tools'])} tools)",
                        details={"plugin": plugin.name, "status": state["status"], "error": state["error"]})
    db.commit()
    return {"name": plugin.name, **state}


@router.post("/plugins/install")
async def install_plugin(payload: InstallRequest, db: Session = Depends(get_db)):
    entry = next((e for e in CATALOG if e["id"] == payload.catalog_id), None)
    if not entry:
        raise HTTPException(404, "Unknown catalog plugin")
    name = (payload.name or entry["name"]).lower()
    if not service.NAME_RE.match(name):
        raise HTTPException(400, "Plugin name must be lowercase letters, digits or _ (2–41 chars)")
    if name in mcp_bridge.env_servers or db.scalar(select(PluginInstall).where(PluginInstall.name == name)):
        raise HTTPException(409, f"A plugin named '{name}' is already installed")
    missing = [k for k, ok in requirement_status(entry.get("requires", [])).items() if not ok]
    if missing:
        raise HTTPException(400, f"Missing on this computer: {', '.join(missing)}. " + (entry.get("install_hint", {}).get("note") or "Install it first."))
    if entry.get("managed_in"):
        raise HTTPException(400, f"{entry['title']} is connected from its own page: {entry['managed_in']}")
    keys = [s["key"] for s in entry.get("secrets", [])]
    required = [s["key"] for s in entry.get("secrets", []) if not s.get("optional")]
    if any(not (payload.secrets.get(k) or "").strip() for k in required):
        raise HTTPException(400, f"This plugin needs: {', '.join(required)}")
    groups = entry.get("secrets_any") or []
    if groups and not any(all((payload.secrets.get(k) or "").strip() for k in g) for g in groups):
        raise HTTPException(400, "Provide one of: " + " — or — ".join(" + ".join(g) for g in groups))
    try:
        secret = service.encrypt_env({k: payload.secrets[k].strip() for k in keys if (payload.secrets.get(k) or "").strip()}) if keys else None
    except Exception as exc:
        raise HTTPException(400, f"Cannot store secrets: {exc}") from exc
    config = await _checked(dict(entry["config"]), payload.despite)
    plugin = PluginInstall(name=name, title=entry["title"], description=entry["description"], source="catalog",
                           catalog_id=entry["id"], config=config, secret_env=secret)
    db.add(plugin)
    return await _activate(db, plugin, "user")


@router.post("/plugins/custom")
async def install_custom(payload: CustomPluginRequest, db: Session = Depends(get_db)):
    name = payload.name.lower().strip()
    if not service.NAME_RE.match(name):
        raise HTTPException(400, "Plugin name must be lowercase letters, digits or _ (2–41 chars)")
    if name in mcp_bridge.env_servers or db.scalar(select(PluginInstall).where(PluginInstall.name == name)):
        raise HTTPException(409, f"A plugin named '{name}' is already installed")
    if payload.transport == "stdio":
        if not payload.command:
            raise HTTPException(400, "A stdio plugin needs a command")
        config = {"transport": "stdio", "command": payload.command, "args": payload.args}
    elif payload.transport in {"http", "streamable_http"}:
        if not (payload.url or "").startswith(("http://", "https://")):
            raise HTTPException(400, "An HTTP plugin needs an http(s) URL")
        config = {"transport": "http", "url": payload.url}
        if payload.secrets.get("BEARER_TOKEN"):
            config["auth"] = {"type": "bearer", "token_env": "BEARER_TOKEN"}
    else:
        raise HTTPException(400, "Transport must be stdio or http")
    try:
        secret = service.encrypt_env(payload.secrets) if payload.secrets else None
    except Exception as exc:
        raise HTTPException(400, f"Cannot store secrets: {exc}") from exc
    config = await _checked(config, payload.despite)
    plugin = PluginInstall(name=name, title=payload.title or name, description=payload.description, source="custom",
                           config=config, secret_env=secret)
    db.add(plugin)
    return await _activate(db, plugin, "user")


@router.delete("/plugins/{name}")
async def uninstall_plugin(name: str, db: Session = Depends(get_db)):
    plugin = db.scalar(select(PluginInstall).where(PluginInstall.name == name))
    if not plugin:
        raise HTTPException(404, "Only plugins installed from this page can be uninstalled here")
    if plugin.source == "signin":
        raise HTTPException(400, "This app is connected by signing in. Disconnect it under Integrations, so that its access ends at the app as well.")
    tools = _tool_names(name)
    for agent in db.scalars(select(Agent)):
        if set(agent.allowed_tools or []) & set(tools):
            service.revoke_tools(db, agent, tools)
    db.delete(plugin)
    if (conn := db.scalar(select(IntegrationConnection).where(IntegrationConnection.namespace == name))) is not None:
        conn.status = "disconnected"
    record_audit(db, "plugin.uninstalled", "plugin", name, {"revoked_tools": len(tools)}, actor_type="user")
    add_execution_event(db, "plugin.uninstalled", f"Plugin {name} uninstalled; access revoked from all agents", details={"plugin": name})
    db.commit()
    await mcp_bridge.sync_installed()
    return {"name": name, "status": "uninstalled", "revoked_tools": len(tools)}


@router.post("/plugins/{name}/grant")
def grant_plugin(name: str, payload: AgentAccess, db: Session = Depends(get_db)):
    tools = _tool_names(name)
    if not tools:
        raise HTTPException(400, f"Plugin '{name}' has no tools online — check its status first")
    granted = []
    for agent_id in payload.agent_ids:
        agent = db.get(Agent, agent_id)
        if not agent:
            continue
        service.grant_tools(db, agent, tools, payload.actor, {"plugin": name})
        record_audit(db, "plugin.access.granted", "agent", str(agent.id), {"plugin": name, "tools": tools}, actor_type="user", actor_id=payload.actor)
        add_execution_event(db, "permission.granted", f"{agent.name} granted plugin {name} ({len(tools)} tools)", agent_id=agent.id, details={"plugin": name})
        granted.append(agent.name)
    db.commit()
    return {"plugin": name, "agents": granted, "tools": tools}


@router.post("/plugins/{name}/revoke")
def revoke_plugin(name: str, payload: AgentAccess, db: Session = Depends(get_db)):
    tools = _tool_names(name)
    revoked = []
    for agent_id in payload.agent_ids:
        agent = db.get(Agent, agent_id)
        if not agent:
            continue
        prefix = f"mcp__{name}__"
        names = tools or [t for t in (agent.allowed_tools or []) if t.startswith(prefix)]
        service.revoke_tools(db, agent, names)
        record_audit(db, "plugin.access.revoked", "agent", str(agent.id), {"plugin": name}, actor_type="user", actor_id=payload.actor)
        add_execution_event(db, "permission.revoked", f"{agent.name} lost access to plugin {name}", agent_id=agent.id, details={"plugin": name})
        revoked.append(agent.name)
    db.commit()
    return {"plugin": name, "agents": revoked}


# ------------------------------------------------------------------ skills
def _skill_out(skill: Skill, agents: list[dict]) -> dict[str, Any]:
    return {"id": str(skill.id), "name": skill.name, "title": skill.title or skill.name, "description": skill.description,
            "instructions": skill.instructions, "recommended_tools": skill.recommended_tools or [], "source": skill.source,
            "created_by": skill.created_by, "created_at": skill.created_at, "agents": agents}


@router.get("/skills")
def list_skills(db: Session = Depends(get_db)):
    skills = list(db.scalars(select(Skill).order_by(Skill.source, Skill.name)))
    access = service.agents_with(db, "skill", [s.name for s in skills])
    return [_skill_out(s, access.get(s.name, [])) for s in skills]


def _create_skill(db: Session, data: dict[str, Any], source: str) -> Skill:
    name = (data.get("name") or "").strip().lower()
    name = "".join(c if c.isalnum() or c == "-" else "-" for c in name).strip("-")[:80]
    if not name or not (data.get("instructions") or "").strip():
        raise HTTPException(400, "A skill needs a name and instructions")
    if db.scalar(select(Skill).where(Skill.name == name)):
        raise HTTPException(409, f"A skill named '{name}' already exists")
    skill = Skill(name=name, title=data.get("title") or name, description=data.get("description") or "",
                  instructions=data["instructions"].strip(), recommended_tools=data.get("recommended_tools") or [], source=source)
    db.add(skill)
    record_audit(db, "skill.created", "skill", name, {"source": source}, actor_type="user")
    db.commit()
    return skill


@router.post("/skills")
def create_skill(payload: SkillCreate, db: Session = Depends(get_db)):
    return _skill_out(_create_skill(db, payload.model_dump(), "custom"), [])


@router.get("/plugins/discover")
async def discover_mcp(q: str, limit: int = 8):
    """Search public MCP directories (official MCP Registry + the mcpservers.org community list)."""
    from agentoodle.plugins import discovery

    return await discovery.search_mcp(q, limit)


@router.get("/skills/discover")
async def discover_skills(q: str, limit: int = 8):
    """Search the agentic-awesome-skills directory."""
    from agentoodle.plugins import discovery

    return await discovery.search_skills(q, limit)


class SkillDiscoverImport(BaseModel):
    path: str


@router.post("/skills/discover/import")
async def import_discovered_skill(payload: SkillDiscoverImport, db: Session = Depends(get_db)):
    """Import a skill found by discovery (the person clicked Import)."""
    from agentoodle.plugins import discovery

    try:
        text = await discovery.fetch_skill(payload.path)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"Cannot fetch the skill: {str(exc)[:200]}") from exc
    return _skill_out(_create_skill(db, service.parse_skill_markdown(text), "imported"), [])


@router.post("/skills/import")
def import_skill(payload: SkillImport, db: Session = Depends(get_db)):
    return _skill_out(_create_skill(db, service.parse_skill_markdown(payload.markdown), "imported"), [])


@router.delete("/skills/{skill_id}")
def delete_skill(skill_id: UUID, db: Session = Depends(get_db)):
    skill = db.get(Skill, skill_id)
    if not skill:
        raise HTTPException(404, "Skill not found")
    for agent in db.scalars(select(Agent)):
        service.revoke_skill(db, agent, skill)
    record_audit(db, "skill.deleted", "skill", skill.name, {}, actor_type="user")
    db.delete(skill)
    db.commit()
    return {"deleted": str(skill_id)}


@router.post("/skills/{skill_id}/grant")
def grant_skill(skill_id: UUID, payload: AgentAccess, db: Session = Depends(get_db)):
    skill = db.get(Skill, skill_id)
    if not skill:
        raise HTTPException(404, "Skill not found")
    granted = []
    for agent_id in payload.agent_ids:
        agent = db.get(Agent, agent_id)
        if agent:
            service.grant_skill(db, agent, skill, payload.actor)
            add_execution_event(db, "permission.granted", f"{agent.name} granted skill {skill.title or skill.name}", agent_id=agent.id, details={"skill": skill.name})
            granted.append(agent.name)
    record_audit(db, "skill.granted", "skill", skill.name, {"agents": granted}, actor_type="user", actor_id=payload.actor)
    db.commit()
    return {"skill": skill.name, "agents": granted}


@router.post("/skills/{skill_id}/revoke")
def revoke_skill(skill_id: UUID, payload: AgentAccess, db: Session = Depends(get_db)):
    skill = db.get(Skill, skill_id)
    if not skill:
        raise HTTPException(404, "Skill not found")
    revoked = []
    for agent_id in payload.agent_ids:
        agent = db.get(Agent, agent_id)
        if agent:
            service.revoke_skill(db, agent, skill)
            revoked.append(agent.name)
    record_audit(db, "skill.revoked", "skill", skill.name, {"agents": revoked}, actor_type="user", actor_id=payload.actor)
    db.commit()
    return {"skill": skill.name, "agents": revoked}


# ------------------------------------------------------------------ custom tools (agent- or user-written)
class CustomToolRequest(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    code: str
    timeout_seconds: int = 60
    actor: str = "local-user"


class CustomToolTest(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)


def _custom_out(db: Session, tool) -> dict[str, Any]:
    from agentoodle.tools.custom import PREFIX, risk_notes

    public = PREFIX + tool.name
    return {"id": str(tool.id), "name": public, "short_name": tool.name, "description": tool.description,
            "parameters": tool.parameters, "code": tool.code, "status": tool.status, "version": tool.version,
            "created_by": tool.created_by, "created_by_agent_id": str(tool.created_by_agent_id) if tool.created_by_agent_id else None,
            "task_id": str(tool.task_id) if tool.task_id else None, "reviewed_by": tool.reviewed_by,
            "reviewed_at": tool.reviewed_at, "created_at": tool.created_at, "risk_notes": risk_notes(tool.code),
            "timeout_seconds": tool.timeout_seconds,
            "agents": service.agents_with(db, "tool", [public]).get(public, [])}


def _get_custom(db: Session, tool_id: UUID):
    from agentoodle.models import CustomTool

    tool = db.get(CustomTool, tool_id)
    if not tool:
        raise HTTPException(404, "Custom tool not found")
    return tool


@router.get("/custom-tools")
def list_custom_tools(db: Session = Depends(get_db)):
    from agentoodle.models import CustomTool

    rows = db.scalars(select(CustomTool).order_by(CustomTool.created_at.desc()))
    return [_custom_out(db, row) for row in rows]


@router.post("/custom-tools")
def create_custom_tool(payload: CustomToolRequest, db: Session = Depends(get_db)):
    """A person writing a tool is its own reviewer: it becomes active immediately (agents still need a grant)."""
    from agentoodle.models import CustomTool
    from agentoodle.tools.custom import PREFIX, validate
    from agentoodle.tools.gateway import tool_gateway

    name = payload.name.strip().lower()
    problems = validate(name, payload.description, payload.parameters, payload.code)
    if problems:
        raise HTTPException(400, "; ".join(problems))
    if db.scalar(select(CustomTool).where(CustomTool.name == name)):
        raise HTTPException(409, f"A tool named {PREFIX + name} already exists")
    from datetime import datetime, timezone

    tool = CustomTool(name=name, description=payload.description, parameters=payload.parameters, code=payload.code,
                      status="active", created_by=payload.actor, reviewed_by=payload.actor,
                      reviewed_at=datetime.now(timezone.utc), timeout_seconds=max(1, min(payload.timeout_seconds, 300)))
    db.add(tool)
    db.flush()
    record_audit(db, "custom_tool.created", "custom_tool", str(tool.id), {"name": PREFIX + name}, actor_type="user", actor_id=payload.actor)
    add_execution_event(db, "tool.created", f"{payload.actor} added custom tool {PREFIX + name}", details={"tool": PREFIX + name})
    db.commit()
    tool_gateway.refresh_custom_tools(db)
    return _custom_out(db, tool)


@router.post("/custom-tools/{tool_id}/status")
def set_custom_tool_status(tool_id: UUID, payload: dict[str, Any], db: Session = Depends(get_db)):
    from agentoodle.tools.custom import PREFIX
    from agentoodle.tools.gateway import tool_gateway

    status = str(payload.get("status") or "")
    if status not in {"active", "disabled"}:
        raise HTTPException(400, "status must be active or disabled")
    tool = _get_custom(db, tool_id)
    if tool.status in {"pending_review", "rejected"} and status == "active":
        raise HTTPException(409, "Approve pending tools from the Permissions page so the request is recorded")
    tool.status = status
    actor = str(payload.get("actor") or "local-user")
    record_audit(db, f"custom_tool.{status}", "custom_tool", str(tool.id), {"name": PREFIX + tool.name}, actor_type="user", actor_id=actor)
    add_execution_event(db, f"tool.{status}", f"Custom tool {PREFIX + tool.name} {status}", details={"tool": PREFIX + tool.name})
    db.commit()
    tool_gateway.refresh_custom_tools(db)
    return _custom_out(db, tool)


@router.post("/custom-tools/{tool_id}/test")
async def test_custom_tool(tool_id: UUID, payload: CustomToolTest, db: Session = Depends(get_db)):
    """Run the code in the sandbox with sample arguments (allowed for any status, so reviewers can try before approving)."""
    import asyncio

    from agentoodle.tools.custom import PREFIX, execute

    tool = _get_custom(db, tool_id)
    result = await asyncio.to_thread(execute, tool.code, payload.arguments, tool.timeout_seconds)
    record_audit(db, "custom_tool.tested", "custom_tool", str(tool.id), {"name": PREFIX + tool.name, "ok": result.get("ok")}, actor_type="user")
    db.commit()
    return result


@router.post("/custom-tools/{tool_id}/grant")
def grant_custom_tool(tool_id: UUID, payload: AgentAccess, db: Session = Depends(get_db)):
    from agentoodle.tools.custom import PREFIX

    tool = _get_custom(db, tool_id)
    if tool.status != "active":
        raise HTTPException(409, f"Tool is {tool.status}; only active tools can be granted")
    public = PREFIX + tool.name
    names = []
    for agent_id in payload.agent_ids:
        agent = db.get(Agent, agent_id)
        if not agent:
            continue
        service.grant_tools(db, agent, [public], payload.actor, {"custom_tool_id": str(tool.id)})
        record_audit(db, "custom_tool.access.granted", "agent", str(agent.id), {"tool": public}, actor_type="user", actor_id=payload.actor)
        add_execution_event(db, "permission.granted", f"{agent.name} granted {public}", agent_id=agent.id, details={"tool": public})
        names.append(agent.name)
    db.commit()
    return {"tool": public, "agents": names}


@router.post("/custom-tools/{tool_id}/revoke")
def revoke_custom_tool(tool_id: UUID, payload: AgentAccess, db: Session = Depends(get_db)):
    from agentoodle.tools.custom import PREFIX

    tool = _get_custom(db, tool_id)
    public = PREFIX + tool.name
    names = []
    for agent_id in payload.agent_ids:
        agent = db.get(Agent, agent_id)
        if not agent:
            continue
        service.revoke_tools(db, agent, [public])
        record_audit(db, "custom_tool.access.revoked", "agent", str(agent.id), {"tool": public}, actor_type="user", actor_id=payload.actor)
        add_execution_event(db, "permission.revoked", f"{agent.name} lost access to {public}", agent_id=agent.id, details={"tool": public})
        names.append(agent.name)
    db.commit()
    return {"tool": public, "agents": names}


@router.delete("/custom-tools/{tool_id}")
def delete_custom_tool(tool_id: UUID, db: Session = Depends(get_db)):
    from agentoodle.models import AgentPermission
    from agentoodle.tools.custom import PREFIX
    from agentoodle.tools.gateway import tool_gateway

    tool = _get_custom(db, tool_id)
    public = PREFIX + tool.name
    holders = {g.agent_id for g in db.scalars(select(AgentPermission).where(AgentPermission.resource_name == public))}
    for agent in db.scalars(select(Agent).where(Agent.id.in_(holders))) if holders else []:
        service.revoke_tools(db, agent, [public])
    record_audit(db, "custom_tool.deleted", "custom_tool", str(tool.id), {"name": public}, actor_type="user")
    add_execution_event(db, "tool.deleted", f"Custom tool {public} deleted", details={"tool": public})
    db.delete(tool)
    db.commit()
    tool_gateway.refresh_custom_tools(db)
    return {"deleted": public}
