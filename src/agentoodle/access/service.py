"""One access model for the whole platform.

A grant = (agent, resource_type, resource_name, permission, scope, expiry, granted_by, parent_grant).
  resource_type: tool | integration | memory | folder
Rules:
  * Delegation never widens access: a parent agent can hand a child only grants the parent itself holds (active,
    unexpired). The child's grant records parent_grant_id.
  * Revoking a grant revokes every grant delegated from it, down the whole chain, at once. Revoking an agent's
    access revokes all its grants (and so its children's).
  * The system orchestrator holds every tool implicitly; grants it delegates are roots (parent_grant_id None).
  * Folder rules (allow/deny per folder, optionally per agent) live in fsguard.FsGrant and are enforced at the tool
    gateway for every call.
Every check that can block a call names itself (blocked_by): overseer, grant, folder_rule, fs_protection, opa.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentPermission, ApprovalRequest, ExecutionEvent


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _live(g: AgentPermission) -> bool:
    if g.status != "active" or g.revoked_at is not None:
        return False
    if g.expires_at is None:
        return True
    exp = g.expires_at if g.expires_at.tzinfo else g.expires_at.replace(tzinfo=timezone.utc)
    return exp > _now()


def active_grants(db: Session, agent_id: uuid.UUID, resource_type: str | None = None) -> list[AgentPermission]:
    q = select(AgentPermission).where(AgentPermission.agent_id == agent_id, AgentPermission.status == "active")
    if resource_type:
        q = q.where(AgentPermission.resource_type == resource_type)
    return [g for g in db.scalars(q) if _live(g)]


def holds(db: Session, agent: Agent, resource_type: str, name: str, permission: str = "execute") -> AgentPermission | None:
    for g in active_grants(db, agent.id, resource_type):
        if g.resource_name == name and g.permission == permission:
            return g
    return None


def grant(db: Session, agent: Agent, resource_type: str, name: str, permission: str = "execute", *,
          by: str = "owner", scope: dict | None = None, expires_at: datetime | None = None,
          parent_grant: AgentPermission | None = None, task_id: uuid.UUID | None = None) -> AgentPermission:
    existing = holds(db, agent, resource_type, name, permission)
    if existing is not None:
        return existing
    g = AgentPermission(agent_id=agent.id, resource_type=resource_type, resource_name=name, permission=permission,
                        status="active", granted_by=by, scope_json=scope or {}, expires_at=expires_at,
                        parent_grant_id=parent_grant.id if parent_grant else None, task_id=task_id)
    db.add(g)
    if resource_type == "tool":
        agent.allowed_tools = list(dict.fromkeys([*(agent.allowed_tools or []), name]))
    db.flush()
    return g


class DelegationRefused(PermissionError):
    pass


def delegate(db: Session, parent: Agent, child: Agent, resource_type: str, name: str, permission: str = "execute", *,
             task_id: uuid.UUID | None = None, scope: dict | None = None, by: str | None = None) -> AgentPermission:
    """Give the child one grant the parent holds. Raises DelegationRefused if the parent does not hold it."""
    if parent.is_system:
        parent_grant = None                      # the orchestrator holds everything implicitly; this is a root grant
    else:
        parent_grant = holds(db, parent, resource_type, name, permission)
        if parent_grant is None:
            raise DelegationRefused(f"{parent.name} does not hold {resource_type} '{name}' ({permission}), so it cannot give it to {child.name}")
        # A child's grant never outlives the parent's.
    return grant(db, child, resource_type, name, permission, by=by or f"agent:{parent.name}", scope=scope,
                 expires_at=parent_grant.expires_at if parent_grant else None, parent_grant=parent_grant, task_id=task_id)


def delegate_many(db: Session, parent: Agent, child: Agent, tools: list[str], *, task_id=None, scope_for=None,
                  by: str | None = None) -> tuple[list[str], list[str]]:
    """Delegate the tools the parent can give; returns (given, refused)."""
    given, refused = [], []
    for tool in tools:
        try:
            delegate(db, parent, child, "tool", tool, task_id=task_id, scope=(scope_for or {}).get(tool), by=by)
            given.append(tool)
        except DelegationRefused:
            refused.append(tool)
    return given, refused


def revoke(db: Session, grant_id: uuid.UUID, by: str = "owner", reason: str = "") -> list[AgentPermission]:
    """Revoke a grant and, recursively, every grant delegated from it. Returns all revoked grants."""
    root = db.get(AgentPermission, grant_id)
    if root is None:
        return []
    out: list[AgentPermission] = []
    stack = [root]
    seen: set[uuid.UUID] = set()
    while stack:
        g = stack.pop()
        if g.id in seen:
            continue
        seen.add(g.id)
        if g.revoked_at is None:
            g.status, g.revoked_at, g.revoked_by = "revoked", _now(), by
            out.append(g)
            agent = db.get(Agent, g.agent_id)
            if agent is not None and g.resource_type == "tool" and not any(
                    o.resource_name == g.resource_name and o.id != g.id for o in active_grants(db, agent.id, "tool")):
                agent.allowed_tools = [t for t in (agent.allowed_tools or []) if t != g.resource_name]
        stack.extend(db.scalars(select(AgentPermission).where(AgentPermission.parent_grant_id == g.id)))
    _event(db, "access.revoked", f"{len(out)} grant(s) revoked by {by}" + (f": {reason}" if reason else ""),
           {"root": str(grant_id), "revoked": [str(g.id) for g in out]})
    db.flush()
    return out


def revoke_agent(db: Session, agent_id: uuid.UUID, by: str = "owner", reason: str = "", cascade_children: bool = True) -> int:
    """Take every grant away from an agent (and, through the chains, from what it delegated)."""
    n = 0
    for g in active_grants(db, agent_id):
        n += len(revoke(db, g.id, by, reason))
    if cascade_children:
        for child in db.scalars(select(Agent).where(Agent.parent_agent_id == agent_id)):
            n += revoke_agent(db, child.id, by, reason)
    return n


def stop_agent(db: Session, agent_id: uuid.UUID, by: str = "owner", reason: str = "") -> dict[str, Any]:
    """Pause the agent and its descendants and revoke their access. Running tool loops see status=paused at the gateway."""
    agent = db.get(Agent, agent_id)
    if agent is None or agent.is_system:
        raise DelegationRefused("the system orchestrator cannot be stopped this way")
    stopped = []
    stack = [agent]
    while stack:
        a = stack.pop()
        if a.status != "paused":
            a.status = "paused"
            stopped.append(a.name)
        stack.extend(db.scalars(select(Agent).where(Agent.parent_agent_id == a.id)))
    revoked = revoke_agent(db, agent_id, by, reason)
    _event(db, "access.agent_stopped", f"{agent.name} stopped by {by}", {"stopped": stopped, "revoked": revoked})
    db.flush()
    return {"stopped": stopped, "revoked": revoked}


def chain(db: Session, g: AgentPermission) -> list[dict[str, Any]]:
    """Where a grant came from: child -> parent -> … -> root."""
    out = []
    cur: AgentPermission | None = g
    while cur is not None and len(out) < 10:
        agent = db.get(Agent, cur.agent_id)
        out.append({"grant_id": str(cur.id), "agent": agent.name if agent else "?", "granted_by": cur.granted_by})
        cur = db.get(AgentPermission, cur.parent_grant_id) if cur.parent_grant_id else None
    return out


def _event(db: Session, kind: str, message: str, details: dict) -> None:
    try:
        from agentoodle.services.audit import record_audit

        record_audit(db, kind, "access", details.get("root") or "", {"message": message, **details})
    except Exception:  # noqa: BLE001 — auditing must never block a revoke
        pass


# ---------------------------------------------------------------------------------------------- overview
def overview(db: Session, agent_limit: int = 200) -> dict[str, Any]:
    """Everything that decides what agents may do, in one place."""
    from agentoodle import fsguard

    agents = list(db.scalars(select(Agent).where(Agent.status != "retired").order_by(Agent.created_at.desc()).limit(agent_limit)))
    grants_by_agent: dict[str, list] = {}
    for a in agents:
        rows = active_grants(db, a.id)
        if not rows and not a.is_system:
            continue
        grants_by_agent[str(a.id)] = [{
            "id": str(g.id), "type": g.resource_type, "name": g.resource_name, "permission": g.permission,
            "granted_by": g.granted_by, "delegated_from": str(g.parent_grant_id) if g.parent_grant_id else None,
            "task_id": str(g.task_id) if g.task_id else None,
            "expires_at": g.expires_at.isoformat() if g.expires_at else None} for g in rows]
    pending = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.status == "pending")
                              .order_by(ApprovalRequest.created_at.desc()).limit(200)))
    return {
        "agents": [{"id": str(a.id), "name": a.name, "role": a.role, "status": a.status, "is_system": a.is_system,
                    "parent_agent_id": str(a.parent_agent_id) if a.parent_agent_id else None,
                    "grants": grants_by_agent.get(str(a.id), [])} for a in agents
                   if a.is_system or str(a.id) in grants_by_agent],
        "folders": fsguard.status(db),
        "pending_approvals": [{"id": str(p.id), "agent_id": str(p.agent_id), "type": p.request_type,
                               "resource": p.resource_name, "description": p.description[:500],
                               "created_at": p.created_at.isoformat() if p.created_at else None} for p in pending],
        "checks": checks_status(db),
    }


def checks_status(db: Session) -> list[dict[str, Any]]:
    """The checks a call passes through, in order, and whether each one is healthy."""
    out = []
    try:
        from agentoodle.overseer.killswitch import is_engaged  # type: ignore[attr-defined]

        ks = bool(is_engaged(db))
    except Exception:  # noqa: BLE001
        ks = None
    out.append({"check": "overseer", "what": "Kill switch, suspended agents, constitution classes C/D", "kill_switch": ks})
    out.append({"check": "grant", "what": "The agent holds an active grant for the tool (delegated grants cascade)"})
    out.append({"check": "folder_rule", "what": "Owner's allow/deny rules per folder (deny always wins)"})
    out.append({"check": "fs_protection", "what": "Changes to files, commands, desktop control and installs ask the owner",
                "mode": __import__("agentoodle.fsguard", fromlist=["mode"]).mode()})
    opa = {"check": "opa", "what": "Policy engine for Overseer actions (fails closed when down)"}
    try:
        import os

        import httpx

        url = os.environ.get("OVERSEER_OPA_URL") or os.environ.get("OPA_URL")
        if url:
            opa["reachable"] = httpx.get(url.rstrip("/") + "/health", timeout=2).status_code == 200
            if not opa["reachable"]:
                opa["note"] = "OPA is down: Overseer actions are denied until it is back (an outage, not a missing permission)"
    except Exception:  # noqa: BLE001
        opa["reachable"] = False
        opa["note"] = "OPA is down: Overseer actions are denied until it is back (an outage, not a missing permission)"
    out.append(opa)
    return out


def live_activity(db: Session, limit: int = 100) -> list[dict[str, Any]]:
    """What agents are touching right now: the latest tool calls with their target paths."""
    from agentoodle import fsguard

    rows = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type.in_(("tool.started", "tool.completed", "tool.failed")))
                           .order_by(ExecutionEvent.created_at.desc()).limit(limit)))
    names = {a.id: a.name for a in db.scalars(select(Agent).where(Agent.id.in_({r.agent_id for r in rows if r.agent_id})))}
    out = []
    for r in rows:
        d = r.details or {}
        args = d.get("arguments") if isinstance(d.get("arguments"), dict) else {}
        tool = str(d.get("tool") or d.get("tool_name") or "")
        try:
            paths = fsguard.call_paths(tool, args) if tool else []
        except Exception:  # noqa: BLE001
            paths = []
        out.append({"at": r.created_at.isoformat() if r.created_at else None, "event": r.event_type,
                    "agent": names.get(r.agent_id, ""), "agent_id": str(r.agent_id) if r.agent_id else None,
                    "task_id": str(r.task_id) if r.task_id else None, "tool": tool, "paths": paths,
                    "message": (r.message or "")[:200]})
    return out
