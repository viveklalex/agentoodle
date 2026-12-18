from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.config import get_settings
from agentoodle.db import get_db
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.models import (
    Agent,
    AgentInstance,
    AgentSchedule,
    AuditLog,
    ExecutionEvent,
    MemoryNode,
    Task,
)
from agentoodle.security import require_api_key
from agentoodle.tools.gateway import tool_gateway
from agentoodle.observability import system_metrics, tracing_status

router = APIRouter(prefix="/api/v1/ops", tags=["operations"], dependencies=[Depends(require_api_key)])


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _task_usage(task: Task) -> dict[str, int | float]:
    totals: dict[str, int | float] = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "latency_ms": 0.0,
    }
    result = task.result or {}
    for output in result.get("outputs", []) if isinstance(result, dict) else []:
        usage = output.get("usage") or {}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            totals[key] += int(_as_number(usage.get(key)))
        totals["latency_ms"] += float(usage.get("latency_ms") or 0.0)
    return totals



def _as_number(value) -> float:
    """Event details are free-form JSON; tolerate missing or non-numeric (e.g. redacted) values."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0

@router.get("/overview")
def operations_overview(db: Session = Depends(get_db)):
    task_counts = {status: count for status, count in db.execute(select(Task.status, func.count()).group_by(Task.status)).all()}
    agent_counts = {status: count for status, count in db.execute(select(Agent.status, func.count()).group_by(Agent.status)).all()}
    memory_counts = {
        f"{scope}_{memory_type}": count
        for scope, memory_type, count in db.execute(
            select(MemoryNode.scope, MemoryNode.memory_type, func.count()).group_by(MemoryNode.scope, MemoryNode.memory_type)
        ).all()
    }
    return {
        "tasks": task_counts,
        "agents": agent_counts,
        "enabled_schedules": db.scalar(select(func.count()).select_from(AgentSchedule).where(AgentSchedule.enabled.is_(True))) or 0,
        "memory": memory_counts,
        "recent_failures": [
            {"id": str(task.id), "prompt": task.prompt[:180], "error": task.error, "attempts": task.attempts}
            for task in db.scalars(select(Task).where(Task.status == "failed").order_by(Task.finished_at.desc()).limit(10))
        ],
    }


@router.get("/live")
def live_dashboard(task_id: UUID | None = None, db: Session = Depends(get_db)):
    """Dashboard snapshot. The browser polls this endpoint every two seconds."""
    now = datetime.now(timezone.utc)
    agents = list(db.scalars(select(Agent).order_by(Agent.created_at.asc())))
    tasks = list(db.scalars(select(Task).order_by(Task.created_at.desc()).limit(40)))
    running_tasks = [task for task in tasks if task.status == "running"]
    queued_tasks = [task for task in tasks if task.status == "queued"]

    selected = next((task for task in tasks if task.id == task_id), None) if task_id else None
    if selected is None:
        selected = running_tasks[0] if running_tasks else (tasks[0] if tasks else None)

    completed_or_failed = list(
        db.scalars(
            select(Task)
            .where(Task.status.in_(["completed", "failed"]), Task.finished_at.is_not(None))
            .order_by(Task.finished_at.desc())
            .limit(100)
        )
    )
    finished_count = len(completed_or_failed)
    success_count = sum(1 for item in completed_or_failed if item.status == "completed")
    success_rate = round((success_count / finished_count) * 100, 1) if finished_count else None

    since = now - timedelta(hours=24)
    usage_24h: dict[str, int | float] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "latency_ms": 0.0}
    llm_events_24h = list(db.scalars(
        select(ExecutionEvent).where(ExecutionEvent.event_type == "llm.response", ExecutionEvent.created_at >= since)
    ))
    for event in llm_events_24h:
        details = event.details or {}
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            usage_24h[key] += _as_number(details.get(key))
        usage_24h["latency_ms"] += _as_number(details.get("latency_ms"))
    latency_samples = [_as_number((event.details or {}).get("latency_ms")) for event in llm_events_24h if (event.details or {}).get("latency_ms") is not None]
    avg_model_latency = round(sum(latency_samples) / len(latency_samples) / 1000, 2) if latency_samples else None
    task_status_counts = {status: count for status, count in db.execute(select(Task.status, func.count()).group_by(Task.status)).all()}
    memory_breakdown = {kind: count for kind, count in db.execute(select(MemoryNode.memory_type, func.count()).group_by(MemoryNode.memory_type)).all()}
    instance_counts = {state: count for state, count in db.execute(select(AgentInstance.state, func.count()).group_by(AgentInstance.state)).all()}

    tools = [
        {"name": name, "description": schema["function"]["description"], "provider": "built-in"}
        for name, schema in tool_gateway._schemas.items()
        if name in tool_gateway._handlers
    ]
    tools.extend(
        {"name": name, "description": item["schema"]["function"]["description"], "provider": "mcp", "server": item.get("server")}
        for name, item in mcp_bridge.external_tools.items()
        if not name.startswith("__error__")
    )

    mcp_servers = []
    for server_name, config in mcp_bridge.servers.items():
        error_key = f"__error__{server_name}"
        error = mcp_bridge.external_tools.get(error_key, {}).get("error")
        server_tools = [tool for tool in tools if tool.get("server") == server_name]
        mcp_servers.append({
            "name": server_name,
            "transport": config.get("transport", "stdio"),
            "status": "stopped" if server_name in mcp_bridge.disabled_servers else ("error" if error else ("online" if server_tools else "configured")),
            "tool_count": len(server_tools),
            "error": error,
        })

    task_events: list[ExecutionEvent] = []
    selected_agents: list[dict] = []
    selected_task = None
    if selected:
        task_events = list(
            db.scalars(
                select(ExecutionEvent)
                .where(ExecutionEvent.task_id == selected.id)
                .order_by(ExecutionEvent.created_at.asc())
                .limit(250)
            )
        )
        selected_task = {
            "id": str(selected.id),
            "prompt": selected.prompt,
            "status": selected.status,
            "execution_mode": selected.execution_mode,
            "agent_ids": selected.agent_ids or [],
            "created_at": _iso(selected.created_at),
            "started_at": _iso(selected.started_at),
            "finished_at": _iso(selected.finished_at),
            "attempts": selected.attempts,
            "result": selected.result,
            "error": selected.error,
        }
        instances = list(db.scalars(select(AgentInstance).where(AgentInstance.task_id == selected.id)))
        instance_by_agent = {str(instance.agent_id): instance for instance in instances}
        result_outputs = (selected.result or {}).get("outputs", []) if isinstance(selected.result, dict) else []
        output_by_agent = {str(item.get("agent_id")): item for item in result_outputs}
        event_by_agent: dict[str, list[ExecutionEvent]] = {}
        for event in task_events:
            if event.agent_id:
                event_by_agent.setdefault(str(event.agent_id), []).append(event)
        agent_by_id = {str(agent.id): agent for agent in agents}
        for index, agent_id in enumerate(selected.agent_ids or []):
            agent = agent_by_id.get(str(agent_id))
            if not agent:
                continue
            instance = instance_by_agent.get(str(agent_id))
            output = output_by_agent.get(str(agent_id), {})
            agent_events = event_by_agent.get(str(agent_id), [])
            latest_event = agent_events[-1] if agent_events else None
            tool_names = list(dict.fromkeys(
                str(event.details.get("tool"))
                for event in agent_events
                if event.event_type in {"tool.started", "tool.completed", "tool.failed"} and event.details.get("tool")
            ))
            usage = output.get("usage") or {}
            if not usage and agent_events:
                usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "latency_ms": 0.0}
                for item in agent_events:
                    if item.event_type == "llm.response":
                        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                            usage[key] += int(_as_number((item.details or {}).get(key)))
                        usage["latency_ms"] += float((item.details or {}).get("latency_ms") or 0.0)
            state = instance.state if instance else ("queued" if selected.status == "queued" else "pending")
            if latest_event and latest_event.event_type == "agent.failed":
                state = "failed"
            selected_agents.append({
                "id": str(agent.id),
                "name": agent.name,
                "role": agent.role,
                "lifecycle_type": agent.lifecycle_type,
                "status": agent.status,
                "state": state,
                "model": output.get("model") or agent.model_name or get_settings().ollama_model,
                "tools": tool_names,
                "usage": usage,
                "output_preview": (output.get("output") or "")[:500],
                "started_at": _iso(instance.started_at) if instance else None,
                "finished_at": _iso(instance.finished_at) if instance else None,
                "last_event": latest_event.message if latest_event else None,
                "progress": 100 if state == "completed" else (65 if state == "running" else (0 if state in {"queued", "pending", "created"} else 100)),
                "order": index,
            })

    # If the selected task is old and has no events, still show global live activity.
    if selected and not task_events:
        task_events = list(
            db.scalars(select(ExecutionEvent).order_by(ExecutionEvent.created_at.desc()).limit(40))
        )[::-1]

    events_payload = [
        {
            "id": str(event.id),
            "task_id": str(event.task_id) if event.task_id else None,
            "agent_id": str(event.agent_id) if event.agent_id else None,
            "event_type": event.event_type,
            "level": event.level,
            "message": event.message,
            "details": event.details or {},
            "created_at": _iso(event.created_at),
        }
        for event in task_events[-80:]
    ]

    all_memory_nodes = db.scalar(select(func.count()).select_from(MemoryNode)) or 0
    mcp_online = sum(1 for server in mcp_servers if server["status"] == "online")
    return {
        "updated_at": now.isoformat(),
        "metrics": {
            "total_agents": len(agents),
            "active_agents": sum(1 for agent in agents if agent.status == "active"),
            "mcp_servers": len(mcp_servers),
            "mcp_online": mcp_online,
            "mcp_tools": sum(1 for tool in tools if tool["provider"] == "mcp"),
            "total_tools": len(tools),
            "running_tasks": len(running_tasks),
            "queued_tasks": len(queued_tasks),
            "success_rate": success_rate,
            "avg_latency_seconds": avg_model_latency,
            "tokens_24h": int(usage_24h["total_tokens"]),
            "memory_nodes": all_memory_nodes,
            "enabled_schedules": db.scalar(select(func.count()).select_from(AgentSchedule).where(AgentSchedule.enabled.is_(True))) or 0,
            "task_status_counts": task_status_counts,
            "memory_breakdown": memory_breakdown,
            "agent_instance_counts": instance_counts,
        },
        "selected_task": selected_task,
        "agents": [
            {"id": str(agent.id), "name": agent.name, "role": agent.role, "lifecycle_type": agent.lifecycle_type, "status": agent.status, "is_system": agent.is_system}
            for agent in agents
        ],
        "selected_task_agents": selected_agents,
        "tasks": [
            {"id": str(task.id), "prompt": task.prompt, "status": task.status, "execution_mode": task.execution_mode,
             "created_at": _iso(task.created_at), "started_at": _iso(task.started_at), "finished_at": _iso(task.finished_at),
             "error": task.error, "usage": _task_usage(task)}
            for task in tasks[:20]
        ],
        "events": events_payload,
        "tools": tools,
        "mcp_servers": mcp_servers,
        "health": {
            "database": "online",
            "ollama_model": get_settings().ollama_model,
            "ollama_base_url": get_settings().ollama_base_url,
            "queue": "busy" if running_tasks else ("pending" if queued_tasks else "idle"),
            "system": system_metrics(),
            "tracing": tracing_status(),
        },
    }


@router.get("/audit")
def audit_events(limit: int = 100, db: Session = Depends(get_db)):
    events = db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(min(max(limit, 1), 300)))
    return [
        {
            "id": str(event.id), "actor_type": event.actor_type, "actor_id": event.actor_id,
            "action": event.action, "resource_type": event.resource_type,
            "resource_id": event.resource_id, "details": event.details, "created_at": event.created_at,
        }
        for event in events
    ]
