from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.models import Agent, AgentInstance, AgentPermission, AgentSchedule, Task
from agentoodle.schemas import AgentCreate, AgentRead
from agentoodle.security import require_api_key
from agentoodle.services.agents import create_agent, set_agent_status
from agentoodle.services.execution_events import add_execution_event
from agentoodle.agents.subagent_manager import subagent_manager

router = APIRouter(prefix="/api/v1/agents", tags=["agents"], dependencies=[Depends(require_api_key)])


@router.get("", response_model=list[AgentRead])
def list_agents(db: Session = Depends(get_db)):
    from agentoodle.core import agents

    rows, plans = list(db.scalars(select(Agent).order_by(Agent.created_at.asc()))), list(db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True))))
    for a in rows:
        a.kinds = agents.kinds(a, plans)
    return rows


@router.post("", response_model=AgentRead, status_code=201)
def register_agent(payload: AgentCreate, db: Session = Depends(get_db)):
    payload.metadata = {"named_by": "person", **(payload.metadata or {})}          # it stands there as they wrote it
    return create_agent(db, payload)


@router.get("/{agent_id}", response_model=AgentRead)
def get_agent(agent_id: UUID, db: Session = Depends(get_db)):
    agent = db.get(Agent, agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent


@router.post("/{agent_id}/activate", response_model=AgentRead)
def activate_agent(agent_id: UUID, db: Session = Depends(get_db)):
    return set_agent_status(db, agent_id, "active")


@router.post("/{agent_id}/pause", response_model=AgentRead)
def pause_agent(agent_id: UUID, db: Session = Depends(get_db)):
    return set_agent_status(db, agent_id, "paused")


@router.post("/{agent_id}/retire", response_model=AgentRead)
def retire_agent(agent_id: UUID, db: Session = Depends(get_db)):
    return set_agent_status(db, agent_id, "retired")


@router.get("/{agent_id}/instances")
def list_instances(agent_id: UUID, db: Session = Depends(get_db)):
    if not db.get(Agent, agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    rows = db.scalars(
        select(AgentInstance).where(AgentInstance.agent_id == agent_id).order_by(AgentInstance.started_at.desc()).limit(100)
    )
    return [
        {
            "id": str(row.id), "task_id": str(row.task_id) if row.task_id else None,
            "lifecycle_type": row.lifecycle_type, "state": row.state,
            "started_at": row.started_at, "finished_at": row.finished_at, "expires_at": row.expires_at,
        }
        for row in rows
    ]


@router.get("/{agent_id}/children")
def list_children(agent_id: UUID, db: Session = Depends(get_db)):
    if not db.get(Agent, agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    return subagent_manager.children(db, agent_id)


@router.get("/{agent_id}/permissions")
def list_permissions(agent_id: UUID, db: Session = Depends(get_db)):
    if not db.get(Agent, agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    rows = db.scalars(select(AgentPermission).where(AgentPermission.agent_id == agent_id).order_by(AgentPermission.created_at.desc()))
    return [{"id": str(row.id), "resource_type": row.resource_type, "resource_name": row.resource_name,
             "permission": row.permission, "status": row.status, "granted_by": row.granted_by,
             "scope": row.scope_json or {}, "expires_at": row.expires_at} for row in rows]


@router.delete("/{agent_id}")
def delete_agent(agent_id: UUID, cascade: bool = False, db: Session = Depends(get_db)):
    agent = db.get(Agent, agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    if agent.is_system:
        raise HTTPException(status_code=403, detail="The main agent cannot be deleted")
    # Delete descendants from leaves upward. The default is intentionally safe:
    # users must explicitly request cascade when an agent owns subagents.
    descendants: list[Agent] = []
    frontier = [agent]
    seen: set[UUID] = {agent.id}
    while frontier:
        parent = frontier.pop(0)
        children = list(db.scalars(select(Agent).where(Agent.parent_agent_id == parent.id)))
        for child in children:
            if child.id not in seen:
                seen.add(child.id)
                descendants.append(child)
                frontier.append(child)
    if descendants and not cascade:
        raise HTTPException(status_code=409, detail=f"Agent has {len(descendants)} subagent(s). Retry with cascade=true to delete the full hierarchy.")
    targets = [agent, *descendants]
    target_ids = [item.id for item in targets]
    target_strings = {str(value) for value in target_ids}
    running = db.scalar(select(AgentInstance.id).where(AgentInstance.agent_id.in_(target_ids), AgentInstance.state == "running").limit(1))
    if running:
        raise HTTPException(status_code=409, detail="Stop the agent hierarchy and wait for active runtimes to finish before deleting it")
    from agentoodle.services.audit import record_audit
    # Prevent scheduled or queued workflows from retaining references to deleted agents.
    for schedule in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True))):
        if target_strings.intersection(str(value) for value in (schedule.agent_ids or [])):
            schedule.enabled = False
            schedule.agent_ids = [value for value in (schedule.agent_ids or []) if str(value) not in target_strings]
            record_audit(db, "schedule.disabled_after_agent_delete", "schedule", str(schedule.id),
                         {"deleted_agent_ids": sorted(target_strings)})
    terminal_before_run = {"queued", "awaiting_approval", "scheduled", "blocked", "needs_configuration", "planning"}
    for task in db.scalars(select(Task)):
        if target_strings.intersection(str(value) for value in (task.agent_ids or [])) and task.status in terminal_before_run:
            task.status = "cancelled"
            task.finished_at = datetime.now(timezone.utc)
            task.error = "Cancelled because an assigned agent was deleted."
            add_execution_event(db, "task.cancelled", "Workflow cancelled because an assigned agent was deleted",
                                task_id=task.id, level="warning", details={"deleted_agent_ids": sorted(target_strings)})
            record_audit(db, "task.cancelled_after_agent_delete", "task", str(task.id),
                         {"deleted_agent_ids": sorted(target_strings)})
    # SQLAlchemy relationship constraints may leave parent references unless
    # children are deleted first; reverse breadth-first order handles this.
    for item in reversed(targets):
        record_audit(db, "agent.deleted", "agent", str(item.id), {"name": item.name, "cascade_root": str(agent.id)})
        db.delete(item)
    db.commit()
    return {"ok": True, "id": str(agent_id), "deleted_count": len(targets), "status": "deleted"}


@router.get("/{agent_id}/trace")
def agent_trace(agent_id: UUID, limit: int = 300, db: Session = Depends(get_db)):
    """End-to-end story of one agent: who created it, every activation, tool call, MCP use,
    permission request/decision, delegation, memory write and audit record — newest last."""
    from sqlalchemy import or_

    from agentoodle.evomind.storage import EvoAssertion
    from agentoodle.models import (AgentDelegation, ApprovalRequest, AuditLog, ExecutionEvent)

    agent = db.get(Agent, agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    limit = min(max(limit, 20), 2000)
    aid = str(agent.id)
    events = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.agent_id == agent.id)
                             .order_by(ExecutionEvent.created_at.desc()).limit(limit)))[::-1]
    approvals = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.agent_id == agent.id)
                                .order_by(ApprovalRequest.created_at.asc())))
    grants = list(db.scalars(select(AgentPermission).where(AgentPermission.agent_id == agent.id)
                             .order_by(AgentPermission.created_at.asc())))
    delegations = list(db.scalars(select(AgentDelegation).where(or_(AgentDelegation.parent_agent_id == agent.id,
                                                                     AgentDelegation.child_agent_id == agent.id))))
    instances = list(db.scalars(select(AgentInstance).where(AgentInstance.agent_id == agent.id)
                                .order_by(AgentInstance.started_at.desc()).limit(50)))
    audits = list(db.scalars(select(AuditLog).where(AuditLog.resource_id == aid).order_by(AuditLog.created_at.asc()).limit(200)))
    memory_counts: dict[str, int] = {}
    for row in db.scalars(select(EvoAssertion).where(EvoAssertion.agent_id == aid, EvoAssertion.status == "validated").limit(2000)):
        mt = row.memory_tier or "wem"
        memory_counts[mt] = memory_counts.get(mt, 0) + 1
    task_ids = {str(e.task_id) for e in events if e.task_id} | {str(i.task_id) for i in instances if i.task_id}
    tasks = {str(t.id): t for t in db.scalars(select(Task).where(Task.id.in_([UUID(x) for x in task_ids])))} if task_ids else {}
    parent = db.get(Agent, agent.parent_agent_id) if agent.parent_agent_id else None
    meta = agent.metadata_json or {}
    origin_task_id = meta.get("created_by_task_id") or meta.get("task_id")
    created_task = None
    if origin_task_id:
        try:
            created_task = tasks.get(str(origin_task_id)) or db.get(Task, UUID(str(origin_task_id)))
        except ValueError:
            created_task = None

    def server(name: str) -> str:
        if name.startswith("mcp__"):
            parts = name.split("__")
            return parts[1] if len(parts) > 2 else "mcp"
        return "built-in"

    tools: dict[str, dict] = {}
    for name in agent.allowed_tools or []:
        tools.setdefault(name, {"name": name, "server": server(name), "allowed": True, "granted": False,
                                "pending": False, "calls": 0, "failed": 0, "last_used": None})
    for grant in grants:
        entry = tools.setdefault(grant.resource_name, {"name": grant.resource_name, "server": server(grant.resource_name),
                                                       "allowed": False, "granted": False, "pending": False,
                                                       "calls": 0, "failed": 0, "last_used": None})
        entry["granted"] = entry["granted"] or grant.status == "active"
    for item in approvals:
        entry = tools.setdefault(item.resource_name, {"name": item.resource_name, "server": server(item.resource_name),
                                                      "allowed": False, "granted": False, "pending": False,
                                                      "calls": 0, "failed": 0, "last_used": None})
        entry["pending"] = entry["pending"] or item.status == "pending"

    timeline: list[dict] = []
    tokens = 0
    latency = 0.0
    for event in events:
        details = event.details or {}
        if event.event_type in {"tool.started", "tool.completed", "tool.failed"} and details.get("tool"):
            name = str(details["tool"])
            entry = tools.setdefault(name, {"name": name, "server": server(name), "allowed": False, "granted": False,
                                            "pending": False, "calls": 0, "failed": 0, "last_used": None})
            if event.event_type == "tool.started":
                entry["calls"] += 1
                entry["last_used"] = event.created_at
            elif event.event_type == "tool.failed":
                entry["failed"] += 1
        if event.event_type == "llm.response":
            try:
                tokens += int(float(details.get("total_tokens") or 0))
                latency += float(details.get("latency_ms") or 0)
            except (TypeError, ValueError):
                pass
        kind = event.event_type.split(".")[0]
        timeline.append({"at": event.created_at, "kind": kind, "type": event.event_type, "level": event.level,
                         "message": event.message, "task_id": str(event.task_id) if event.task_id else None,
                         "details": details})
    for item in approvals:
        timeline.append({"at": item.created_at, "kind": "permission", "type": "permission.requested", "level": "info",
                         "message": f"Requested {item.permission} on {item.resource_name}", "task_id": str(item.task_id),
                         "details": {"description": item.description, "status": item.status}})
        if item.decided_at:
            timeline.append({"at": item.decided_at, "kind": "permission", "type": f"permission.{item.status}",
                             "level": "info" if item.status == "approved" else "warning",
                             "message": f"{item.resource_name} {item.status} by {item.decided_by or 'user'}",
                             "task_id": str(item.task_id), "details": {"reason": item.decision_reason}})
    for audit in audits:
        timeline.append({"at": audit.created_at, "kind": "audit", "type": audit.action, "level": "info",
                         "message": f"{audit.action} by {audit.actor_type}{(' ' + audit.actor_id) if audit.actor_id else ''}",
                         "task_id": None, "details": audit.details or {}})
    timeline.append({"at": agent.created_at, "kind": "lifecycle", "type": "agent.created", "level": "info",
                     "message": f"Created by {'the platform installer' if agent.is_system else (parent.name if parent else 'Agentoodle')}",
                     "task_id": str(created_task.id) if created_task else None, "details": {"lifecycle": agent.lifecycle_type}})
    timeline.sort(key=lambda item: (item["at"] is None, item["at"] or datetime.min.replace(tzinfo=timezone.utc)))

    def _aware(value):
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    for item in timeline:
        item["at"] = _aware(item["at"])

    children = list(db.scalars(select(Agent).where(Agent.parent_agent_id == agent.id)))
    names = {str(a.id): a.name for a in db.scalars(select(Agent).where(Agent.id.in_(
        [d.parent_agent_id for d in delegations] + [d.child_agent_id for d in delegations])))} if delegations else {}
    return {
        "agent": {"id": aid, "name": agent.name, "role": agent.role, "description": agent.description,
                  "lifecycle": agent.lifecycle_type, "status": agent.status, "model": agent.model_name,
                  "system_prompt": agent.system_prompt, "is_system": agent.is_system,
                  "created_at": agent.created_at, "updated_at": agent.updated_at, "memory_policy": agent.memory_policy},
        "origin": {"created_by": "platform installer" if agent.is_system else (parent.name if parent else "Agentoodle"),
                   "parent": {"id": str(parent.id), "name": parent.name} if parent else None,
                   "job": {"id": str(created_task.id), "prompt": created_task.prompt[:300], "status": created_task.status} if created_task else None},
        "children": [{"id": str(c.id), "name": c.name, "role": c.role, "status": c.status} for c in children],
        "delegations": [{"parent": names.get(str(d.parent_agent_id), str(d.parent_agent_id)),
                         "child": names.get(str(d.child_agent_id), str(d.child_agent_id)), "depth": d.depth,
                         "capabilities": d.capabilities_json, "status": d.status, "task_id": str(d.task_id),
                         "at": d.created_at} for d in delegations],
        "activations": [{"id": str(i.id), "task_id": str(i.task_id) if i.task_id else None, "state": i.state,
                         "lifecycle": i.lifecycle_type, "started_at": i.started_at, "finished_at": i.finished_at,
                         "job": tasks[str(i.task_id)].prompt[:160] if i.task_id and str(i.task_id) in tasks else None}
                        for i in instances],
        "tools": sorted(tools.values(), key=lambda t: (-t["calls"], t["name"])),
        "mcp_servers": sorted({t["server"] for t in tools.values()} - {"built-in"}),
        "permissions": [{"id": str(g.id), "resource": g.resource_name, "type": g.resource_type, "permission": g.permission,
                         "status": g.status, "granted_by": g.granted_by, "expires_at": g.expires_at, "at": g.created_at}
                        for g in grants],
        "approvals": [{"id": str(a.id), "resource": a.resource_name, "permission": a.permission, "status": a.status,
                       "requested_by": a.requested_by, "decided_by": a.decided_by, "at": a.created_at,
                       "decided_at": a.decided_at} for a in approvals],
        "memory": memory_counts,
        "usage": {"total_tokens": tokens, "latency_ms": round(latency), "runs": len(instances),
                  "tool_calls": sum(t["calls"] for t in tools.values())},
        "timeline": timeline[-limit:],
    }
