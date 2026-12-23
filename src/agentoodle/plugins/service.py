"""Plugins (installed MCP servers) and skills: persistence, agent access and prompt injection."""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentPermission, PluginInstall, Skill
from agentoodle.plugins.catalog import STARTER_SKILLS

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


def _fernet():
    from agentoodle.apps.connectors import _fernet as connector_fernet

    return connector_fernet()


def encrypt_env(env: dict[str, str]) -> str | None:
    clean = {k: v for k, v in (env or {}).items() if v}
    if not clean:
        return None
    return _fernet().encrypt(json.dumps(clean).encode()).decode()


def decrypt_env(blob: str | None) -> dict[str, str]:
    if not blob:
        return {}
    try:
        return json.loads(_fernet().decrypt(blob.encode()).decode())
    except Exception:
        return {}


def installed_server_configs(db: Session) -> dict[str, dict[str, Any]]:
    """Enabled plugin installs as MCP bridge configs (secrets decrypted in memory only)."""
    out: dict[str, dict[str, Any]] = {}
    for plugin in db.scalars(select(PluginInstall).where(PluginInstall.enabled.is_(True))):
        config = dict(plugin.config or {})
        env = {**(config.get("env") or {}), **decrypt_env(plugin.secret_env)}
        if env:
            config["env"] = env
        if plugin.secret_env:
            config["account"] = True                    # works with a key of the owner: what changes something there is asked for
        out[plugin.name] = config
    return out


def seed_skills(db: Session) -> None:
    from agentoodle.capabilities.skills import CAPABILITY_SKILLS

    existing = set(db.scalars(select(Skill.name)))
    capability_skills = [{**s, "recommended_tools": []} for s in CAPABILITY_SKILLS]  # attached by capability, not by tool
    for item in [*STARTER_SKILLS, *capability_skills]:
        if item["name"] not in existing:
            db.add(Skill(name=item["name"], title=item["title"], description=item["description"],
                         instructions=item["instructions"], recommended_tools=item["recommended_tools"],
                         source="builtin", created_by="agentoodle"))
    db.commit()
    try:  # the default skill library (skills_library/library/**/SKILL.md) ships with every install
        from agentoodle.skills_library.load import seed_library

        seed_library(db)
    except Exception:  # noqa: BLE001 - a broken library file must never stop the platform starting
        db.rollback()


# ------------------------------------------------------------------ access grants
def _grant(db: Session, agent: Agent, resource_type: str, name: str, permission: str, actor: str, scope: dict) -> None:
    grant = db.scalar(select(AgentPermission).where(
        AgentPermission.agent_id == agent.id, AgentPermission.resource_type == resource_type,
        AgentPermission.resource_name == name, AgentPermission.permission == permission))
    if grant:
        grant.status, grant.granted_by, grant.scope_json = "active", actor, scope
    else:
        db.add(AgentPermission(agent_id=agent.id, resource_type=resource_type, resource_name=name,
                               permission=permission, status="active", granted_by=actor, scope_json=scope))


def grant_tools(db: Session, agent: Agent, tool_names: list[str], actor: str, scope: dict) -> list[str]:
    allowed = list(agent.allowed_tools or [])
    for name in tool_names:
        if name not in allowed:
            allowed.append(name)
        _grant(db, agent, "tool", name, "execute", actor, scope)
    agent.allowed_tools = allowed
    return tool_names


def revoke_tools(db: Session, agent: Agent, tool_names: list[str]) -> None:
    names = set(tool_names)
    agent.allowed_tools = [t for t in (agent.allowed_tools or []) if t not in names]
    for grant in db.scalars(select(AgentPermission).where(
            AgentPermission.agent_id == agent.id, AgentPermission.resource_type == "tool",
            AgentPermission.resource_name.in_(names))):
        grant.status = "revoked"


def grant_skill(db: Session, agent: Agent, skill: Skill, actor: str) -> None:
    _grant(db, agent, "skill", skill.name, "use", actor, {"skill_id": str(skill.id)})


def revoke_skill(db: Session, agent: Agent, skill: Skill) -> None:
    for grant in db.scalars(select(AgentPermission).where(
            AgentPermission.agent_id == agent.id, AgentPermission.resource_type == "skill",
            AgentPermission.resource_name == skill.name)):
        grant.status = "revoked"


def agents_with(db: Session, resource_type: str, names: list[str]) -> dict[str, list[dict[str, str]]]:
    """resource name → agents holding an active grant on it."""
    if not names:
        return {}
    rows = db.execute(select(AgentPermission.resource_name, Agent.id, Agent.name).join(Agent, Agent.id == AgentPermission.agent_id).where(
        AgentPermission.resource_type == resource_type, AgentPermission.status == "active",
        AgentPermission.resource_name.in_(names))).all()
    out: dict[str, list[dict[str, str]]] = {}
    for resource, agent_id, agent_name in rows:
        out.setdefault(resource, [])
        if not any(a["id"] == str(agent_id) for a in out[resource]):
            out[resource].append({"id": str(agent_id), "name": agent_name})
    return out


def skills_for(db: Session, agent: Agent) -> list[Skill]:
    names = list(db.scalars(select(AgentPermission.resource_name).where(
        AgentPermission.agent_id == agent.id, AgentPermission.resource_type == "skill",
        AgentPermission.status == "active")))
    return list(db.scalars(select(Skill).where(Skill.name.in_(names)))) if names else []


def skills_prompt(db: Session, agent: Agent) -> str:
    skills = skills_for(db, agent)
    if not skills:
        return ""
    blocks = "\n\n".join(f"### Skill: {s.title or s.name}\n{s.instructions.strip()}" for s in skills)
    return "\n\nSkills you have been granted (follow them when relevant):\n" + blocks


def parse_skill_markdown(text: str) -> dict[str, Any]:
    """Parse a SKILL.md style file: optional YAML-ish front matter (name, description) + body."""
    name, description, body = "", "", text.strip()
    match = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text.strip(), re.S)
    if match:
        front, body = match.group(1), match.group(2).strip()
        for line in front.splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                key, value = key.strip().lower(), value.strip().strip('"\'')
                if key == "name":
                    name = value
                elif key == "description":
                    description = value
    if not name:
        heading = re.search(r"^#\s+(.+)$", body, re.M)
        name = heading.group(1) if heading else "imported-skill"
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:80] or "imported-skill"
    return {"name": slug, "title": name, "description": description[:500], "instructions": body[:20000]}
