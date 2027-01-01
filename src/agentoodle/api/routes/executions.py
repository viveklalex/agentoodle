"""Executions: every job run with who triggered it, its leader, agents, tools and a step-by-step audit trail."""
from __future__ import annotations

from collections import defaultdict
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from agentoodle.api.routes.lineage import _job_summary, _tool_server, helpers_of
from agentoodle.jobs import team as job_team
from agentoodle.api.routes.ops import _as_number
from agentoodle.db import get_db
from agentoodle.models import Agent, AgentSchedule, ApprovalRequest, AuditLog, ChatSession, ExecutionCheckpoint, ExecutionEvent, Task
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/executions", tags=["executions"], dependencies=[Depends(require_api_key)])

TRIGGER_LABELS = {"chat": "Chat", "workflow": "New workflow", "api": "API", "mcp": "MCP client", "schedule": "Schedule", "watch": "Watch",
                  "cli": "CLI", "run_now": "Run now", "integration": "Integration", "overseer": "By itself", "agent": "An agent", "subjob": "Part of a job"}


def _trigger(db: Session, task: Task) -> dict[str, Any]:
    t = dict(task.trigger_json or {})
    if not t:
        t = {"type": "schedule" if task.schedule_id else ("workflow" if task.plan_json else "api"), "inferred": True}
    if t.get("type") == "workflow" and t.get("client") == "cli":
        t["type"] = "cli"
    label = TRIGGER_LABELS.get(t.get("type"), t.get("type", "unknown"))
    detail = ""
    if t.get("type") == "chat" and t.get("session_id"):
        try:
            session = db.get(ChatSession, UUID(t["session_id"]))
            detail = f"session “{session.title}”" if session else ""
        except ValueError:
            pass
    elif t.get("type") in {"schedule", "watch"}:
        schedule = db.get(AgentSchedule, task.schedule_id) if task.schedule_id else None
        detail = f"{t.get('schedule_name') or (schedule.name if schedule else '')} · {t.get('cron') or (schedule.cron_expression if schedule else '')}".strip(" ·")
    elif t.get("client"):
        detail = f"via {t['client']}"
    if t.get("inferred"):
        detail = "inferred — run before trigger tracking"
    return {**t, "label": label, "detail": detail, "by": "Agentoodle" if t.get("by") == "overseer" else t.get("by") or ("scheduler" if t.get("type") == "schedule" else "user")}


def _agents_for(db: Session, tasks: list[Task]) -> dict[str, list[Agent]]:
    ids = {UUID(str(a)) for task in tasks for a in (task.agent_ids or []) if a}
    by_id = {a.id: a for a in db.scalars(select(Agent).where(Agent.id.in_(ids)))} if ids else {}
    return {str(t.id): [by_id[UUID(str(a))] for a in (t.agent_ids or []) if a and UUID(str(a)) in by_id] for t in tasks}


def _leader(task: Task, agents: list[Agent]) -> Agent | None:
    plan = task.plan_json or {}
    key = (plan.get("job") or {}).get("leader_key") or next((n.get("key") for n in plan.get("agents") or [] if not n.get("parent_key")), None)
    return next((a for a in agents if (a.metadata_json or {}).get("agent_key") == key), None) or next(
        (a for a in agents if a.role in {"coordinator", "leader"}), None)


@router.get("")
def list_executions(limit: int = 60, status: str | None = None, trigger: str | None = None, q: str = "",
                    db: Session = Depends(get_db)):
    stmt = select(Task).order_by(Task.created_at.desc()).limit(min(max(limit, 1), 300))
    if status:
        stmt = stmt.where(Task.status == status)
    if q.strip():
        stmt = stmt.where(Task.prompt.ilike(f"%{q.strip()}%"))
    tasks = list(db.scalars(stmt))
    ids = [t.id for t in tasks]
    agents, helpers = _agents_for(db, tasks), helpers_of(db, tasks)
    stats: dict[str, dict[str, Any]] = defaultdict(lambda: {"tools": set(), "tool_calls": 0, "tool_failures": 0, "tokens": 0, "llm_calls": 0})
    if ids:
        for task_id, event_type, details in db.execute(select(ExecutionEvent.task_id, ExecutionEvent.event_type, ExecutionEvent.details).where(
                ExecutionEvent.task_id.in_(ids), ExecutionEvent.event_type.in_(["tool.completed", "tool.failed", "llm.response"]))):
            s = stats[str(task_id)]
            details = details or {}
            if event_type == "llm.response":
                s["llm_calls"] += 1
                s["tokens"] += int(_as_number(details.get("total_tokens")))
            else:
                s["tool_calls"] += 1
                s["tools"].add(str(details.get("tool") or ""))
                if event_type == "tool.failed":
                    s["tool_failures"] += 1
    pending = defaultdict(int)
    if ids:
        for (task_id,) in db.execute(select(ApprovalRequest.task_id).where(ApprovalRequest.task_id.in_(ids), ApprovalRequest.status == "pending")):
            pending[str(task_id)] += 1
    rows = []
    for task in tasks:
        info = _trigger(db, task)
        if trigger and info["type"] != trigger:
            continue
        team = agents.get(str(task.id), [])
        leader = _leader(task, team)
        s = stats[str(task.id)]
        summary = _job_summary(task, helpers) if task.plan_json else {"title": task.prompt[:120], "schedule": None}
        rows.append({
            "id": str(task.id), "title": summary["title"], "prompt": task.prompt, "status": task.status,
            "trigger": info, "leader": {"id": str(leader.id), "name": leader.name} if leader else None,
            "agents": [{"id": str(a.id), "name": a.name, "role": a.role, "status": a.status} for a in team],
            "tools_used": sorted(t for t in s["tools"] if t), "tool_calls": s["tool_calls"], "tool_failures": s["tool_failures"],
            "llm_calls": s["llm_calls"], "tokens": s["tokens"], "pending_approvals": pending[str(task.id)],
            "created_at": task.created_at, "started_at": task.started_at, "finished_at": task.finished_at,
            "attempts": task.attempts, "error": (task.error or "")[:400] or None, "schedule": summary.get("schedule"),
        })
    return rows


def _kind(event_type: str) -> str:
    head = event_type.split(".")[0]
    return {"llm": "model", "tool": "tool", "approval": "permission", "permission": "permission", "decision": "decision",
            "plan": "plan", "agent": "agent", "node": "agent", "task": "job", "workflow": "job", "memory": "memory", "skill": "agent",
            "prompt": "job", "delegation": "agent", "schedule": "job", "app": "board", "plugin": "tool"}.get(head, "other")


@router.get("/{task_id}")
def execution_detail(task_id: UUID, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Execution not found")
    team = _agents_for(db, [task]).get(str(task.id), [])
    names = {a.id: a.name for a in team}
    events = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id).order_by(ExecutionEvent.created_at)))
    missing = {e.agent_id for e in events if e.agent_id and e.agent_id not in names}
    if missing:
        names.update({a.id: a.name for a in db.scalars(select(Agent).where(Agent.id.in_(missing)))})
    steps: list[dict[str, Any]] = []
    # The routing decision happened in chat before the job existed: include it as step 0.
    trig = _trigger(db, task)
    if trig.get("decision"):
        d = trig["decision"]
        steps.append({"at": task.created_at, "kind": "decision", "type": "decision.intent", "level": "info", "agent": "Decision model",
                      "title": f"Routed as {d.get('intent')} ({round(float(d.get('confidence') or 0) * 100)}%) by {d.get('model')}",
                      "details": d})
    started = task.started_at or task.created_at
    for e in events:
        d = dict(e.details or {})
        step = {"at": e.created_at, "kind": _kind(e.event_type), "type": e.event_type, "level": e.level,
                "agent": names.get(e.agent_id) if e.agent_id else None, "agent_id": str(e.agent_id) if e.agent_id else None,
                "title": e.message, "details": d, "trace_id": d.get("trace_id"),
                "offset_s": round((e.created_at - started).total_seconds(), 2) if (e.created_at and started) else None}
        if e.event_type == "llm.response":
            step["thinking"] = d.get("thinking_preview") or None
            step["output"] = d.get("assistant_text_preview") or None
            step["metrics"] = {k: d.get(k) for k in ("model", "prompt_tokens", "completion_tokens", "total_tokens", "latency_ms")}
        if e.event_type.startswith("tool."):
            step["tool"] = d.get("tool")
            step["server"] = _tool_server(str(d.get("tool") or ""))
            step["input"] = d.get("arguments")
            step["output"] = d.get("result_preview")
        steps.append(step)
    audits = list(db.scalars(select(AuditLog).where(or_(AuditLog.resource_id == str(task.id),
                                                         AuditLog.resource_id.in_([str(a.id) for a in team] or ["-"])))
                            .order_by(AuditLog.created_at).limit(800)))
    approvals = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id)))
    leader, led = _leader(task, team), job_team.of(db, [task])[task.id]["leader"]
    traces = sorted({s["trace_id"] for s in steps if s.get("trace_id")})
    return {
        "id": str(task.id), "prompt": task.prompt, "status": task.status, "error": task.error, "trigger": trig,
        "title": (_job_summary(task) if task.plan_json else {"title": task.prompt[:120]})["title"],
        "leader": {"id": str(leader.id), "name": leader.name} if leader else {"id": led["agent_id"], "name": led["name"]},
        "agents": [{"id": str(a.id), "name": a.name, "role": a.role, "status": a.status, "lifecycle": a.lifecycle_type,
                    "parent": names.get(a.parent_agent_id) if a.parent_agent_id else "Agentoodle"} for a in team],
        "created_at": task.created_at, "started_at": task.started_at, "finished_at": task.finished_at, "attempts": task.attempts,
        "steps": steps, "trace_ids": traces,
        "approvals": [{"tool": a.resource_name, "agent": names.get(a.agent_id), "status": a.status, "requested_by": a.requested_by,
                       "decided_by": a.decided_by, "created_at": a.created_at, "decided_at": a.decided_at} for a in approvals],
        "audit": [{"at": a.created_at, "actor": f"{a.actor_type}{':' + a.actor_id if a.actor_id else ''}", "action": a.action,
                   "resource": f"{a.resource_type}:{(a.resource_id or '')[:8]}", "details": a.details} for a in audits],
        "final_output": ((task.result or {}).get("final_output") if isinstance(task.result, dict) else None),
        "execution": ((task.result or {}).get("execution") if isinstance(task.result, dict) else None),
        "nodes": _nodes(db, task),
    }


def _nodes(db: Session, task: Task) -> list[dict[str, Any]]:
    """State Manager view: one row per planned agent with its execution state, attempts and dependency policy."""
    plan_nodes = (task.plan_json or {}).get("agents") or []
    rows = {c.node_key: c for c in db.scalars(select(ExecutionCheckpoint).where(ExecutionCheckpoint.task_id == task.id))}
    out = []
    for node in plan_nodes:
        c = rows.get(node["key"])
        out.append({
            "key": node["key"], "name": node.get("name"), "parent": node.get("parent_key"),
            "depends_on": node.get("depends_on") or [], "optional": node.get("optional_dependencies") or [],
            "mode": node.get("dependency_mode"), "condition": node.get("condition"), "required_outputs": node.get("required_outputs") or [],
            "state": c.state if c else "pending", "attempts": c.attempts if c else 0, "model": c.model if c else None,
            "error": c.error if c else None, "error_class": c.error_class if c else None, "reason": c.reason if c else None,
            "cancel_requested": bool(c and c.cancel_requested),
            "started_at": c.started_at if c else None, "finished_at": c.finished_at if c else None,
            "output_preview": (str((c.output or {}).get("output") or "")[:400] if c and c.output else None),
        })
    return out


@router.get("/{task_id}/nodes")
def execution_nodes(task_id: UUID, db: Session = Depends(get_db)):
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Execution not found")
    return {"status": task.status, "execution": (task.result or {}).get("execution") if isinstance(task.result, dict) else None,
            "nodes": _nodes(db, task)}


@router.post("/{task_id}/nodes/{node_key}/cancel")
def cancel_node(task_id: UUID, node_key: str, db: Session = Depends(get_db)):
    """Cancellation Manager: stop one agent (and the agents that hard-depend on it) without stopping the job."""
    from agentoodle.services.audit import record_audit
    from agentoodle.services.execution_events import add_execution_event

    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Execution not found")
    if node_key not in {n["key"] for n in (task.plan_json or {}).get("agents") or []}:
        raise HTTPException(404, "No such agent in this job")
    if task.status not in {"running", "queued"}:
        raise HTTPException(409, f"The job is {task.status}; only a queued or running job's agents can be cancelled")
    row = db.scalar(select(ExecutionCheckpoint).where(ExecutionCheckpoint.task_id == task.id, ExecutionCheckpoint.node_key == node_key))
    if row is None:
        row = ExecutionCheckpoint(task_id=task.id, node_key=node_key, state="pending")
        db.add(row)
    if row.state in {"succeeded", "failed", "timed_out", "blocked", "skipped", "cancelled"}:
        raise HTTPException(409, f"That agent already finished ({row.state})")
    row.cancel_requested = True
    record_audit(db, "node.cancel_requested", "task", str(task.id), {"node": node_key})
    add_execution_event(db, "node.cancel_requested", f"Cancellation requested for {node_key}", task_id=task.id, level="warning",
                        details={"node": node_key})
    db.commit()
    return {"ok": True, "node": node_key}


@router.post("/{task_id}/resume")
def resume_execution(task_id: UUID, db: Session = Depends(get_db)):
    """Recovery Manager: re-queue a failed, stopped or partial job; agents that already succeeded are restored
    from their checkpoints and only the rest run again."""
    from datetime import datetime, timezone

    from agentoodle.services.audit import record_audit
    from agentoodle.services.execution_events import add_execution_event

    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(404, "Execution not found")
    partial = task.status == "completed" and isinstance(task.result, dict) and (task.result.get("execution") or {}).get("outcome") == "partial"
    if task.status not in {"failed", "cancelled", "blocked"} and not partial:
        raise HTTPException(409, "Only a failed, stopped or partially completed job can be resumed")
    done = db.scalars(select(ExecutionCheckpoint.node_key).where(ExecutionCheckpoint.task_id == task.id,
                                                                 ExecutionCheckpoint.state.in_(["succeeded", "skipped"]))).all()
    task.status, task.error, task.attempts = "queued", None, 0
    task.available_at = datetime.now(timezone.utc)
    task.finished_at = task.locked_by = task.locked_at = None
    record_audit(db, "task.resumed", "task", str(task.id), {"restored": len(done)})
    add_execution_event(db, "task.resumed", f"Job resumed — {len(done)} agent(s) restored from checkpoints", task_id=task.id,
                        details={"restored": list(done)})
    db.commit()
    return {"ok": True, "restored": len(done), "to_run": len((task.plan_json or {}).get("agents") or []) - len(done)}
