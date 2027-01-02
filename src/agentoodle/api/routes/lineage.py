from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.core import MODE
from agentoodle.db import get_db
from agentoodle.models import Agent, AppLineage, DataSource, GeneratedApp, Task
from agentoodle.security import require_api_key
from agentoodle.services import held

router = APIRouter(prefix="/api/v1/lineage", tags=["global lineage"], dependencies=[Depends(require_api_key)])


@router.get("")
def global_lineage(db: Session = Depends(get_db)):
    """Return a compact graph connecting agents, tasks, boards and source datasets."""
    nodes: dict[str, dict] = {}
    edges: list[dict] = []

    def add_node(key: str, kind: str, label: str, status: str | None = None, **extra):
        nodes[key] = {"id": key, "type": kind, "label": label, "status": status, **extra}

    agents = list(db.scalars(select(Agent).order_by(Agent.created_at.asc()).limit(200)))
    tasks = list(db.scalars(select(Task).order_by(Task.created_at.desc()).limit(100)))
    apps = list(db.scalars(select(GeneratedApp).order_by(GeneratedApp.updated_at.desc()).limit(100)))
    sources = list(db.scalars(select(DataSource).where(DataSource.status != "deleted").order_by(DataSource.created_at.desc()).limit(100)))

    for agent in agents:
        aid = f"agent:{agent.id}"
        add_node(aid, "agent", agent.name, agent.status, role=agent.role, lifecycle=agent.lifecycle_type,
                 system=bool(agent.is_system))
        if agent.parent_agent_id:
            edges.append({"from": f"agent:{agent.parent_agent_id}", "to": aid, "label": "parent / delegates"})

    for task in tasks:
        tid = f"task:{task.id}"
        add_node(tid, "task", task.prompt[:72], task.status)
        for agent_id in (task.agent_ids or [])[:30]:
            key = f"agent:{agent_id}"
            if key in nodes:
                edges.append({"from": tid, "to": key, "label": "executes"})

    for source in sources:
        sid = f"source:{source.id}"
        add_node(sid, "source", source.name, source.status, source_kind=source.kind)

    for app in apps:
        app_key = f"app:{app.id}"
        add_node(app_key, "app", app.name, app.status, widgets=len((app.app_spec or {}).get("widgets", [])))
        for source_id in (app.source_ids or []):
            source_key = f"source:{source_id}"
            if source_key in nodes:
                edges.append({"from": app_key, "to": source_key, "label": "reads from"})
        if app.created_by_agent_id:
            agent_key = f"agent:{app.created_by_agent_id}"
            if agent_key in nodes:
                edges.append({"from": agent_key, "to": app_key, "label": "created"})
        if app.created_by_task_id:
            task_key = f"task:{app.created_by_task_id}"
            if task_key in nodes:
                edges.append({"from": task_key, "to": app_key, "label": "generated"})

    for row in db.scalars(select(AppLineage).order_by(AppLineage.created_at.desc()).limit(500)):
        app_key = f"app:{row.app_id}"
        if app_key not in nodes:
            continue
        if row.agent_id and f"agent:{row.agent_id}" in nodes:
            edges.append({"from": f"agent:{row.agent_id}", "to": app_key, "label": row.relation_type.replace("_", " ")})
        if row.source_id and f"source:{row.source_id}" in nodes:
            edges.append({"from": app_key, "to": f"source:{row.source_id}", "label": row.relation_type.replace("_", " ")})
        if row.task_id and f"task:{row.task_id}" in nodes:
            edges.append({"from": f"task:{row.task_id}", "to": app_key, "label": row.relation_type.replace("_", " ")})

    unique_edges = {}
    for edge in edges:
        unique_edges[(edge["from"], edge["to"], edge["label"])] = edge
    return {"nodes": list(nodes.values()), "edges": list(unique_edges.values()),
            "counts": {"agents": len(agents), "tasks": len(tasks), "apps": len(apps), "sources": len(sources)}}


# ---------------------------------------------------------------------------
# Job lineage: Agentoodle → job → helpers → their helpers → tools / MCP
# ---------------------------------------------------------------------------
from uuid import UUID  # noqa: E402

from fastapi import HTTPException  # noqa: E402

from agentoodle.models import AgentPermission, AgentSchedule, ApprovalRequest, ExecutionEvent  # noqa: E402

_ACTIVE_TASK_STATES = {"running", "queued", "cancel_requested"}


WEB_TOOLS = {"web", "web_search", "web_fetch", "web_crawl", "wikipedia_search"}


HELPER = "helper:"


def _tool_server(tool_name: str) -> str:
    """MCP tools are named mcp__<server>__<tool>; everything else is a built-in gateway tool."""
    if tool_name.startswith("mcp__"):
        parts = tool_name.split("__")
        return parts[1] if len(parts) > 2 else "mcp"
    if tool_name in WEB_TOOLS:
        return "web-search"
    return "built-in"


def _helper_name_from_row(details: dict, message: str = "") -> str:
    """Resolve the actual helper name (new events set `helper_name`; legacy events wrote parent name into `by`)."""
    hn = str(details.get("helper_name") or "").strip()
    if hn:
        return hn
    msg = str(message or "").strip()
    if msg.endswith(" started"):
        parsed = msg[: -len(" started")].strip()
        if parsed:
            return parsed
    return str(details.get("by") or "").strip()


def helpers_of(db: Session, tasks: list[Task]) -> dict[UUID, list[dict]]:
    """What was written down when each helper of these jobs began, asked for all of them together."""
    out: dict[UUID, list[dict]] = {t.id: [] for t in tasks if t.execution_mode == MODE and t.agent_ids}
    ids = list(out)
    for i in range(0, len(ids), 1000):
        for job, msg, d in db.execute(
            select(ExecutionEvent.task_id, ExecutionEvent.message, ExecutionEvent.details)
            .where(ExecutionEvent.task_id.in_(ids[i:i + 1000]), ExecutionEvent.event_type == "agent.started")
            .order_by(ExecutionEvent.created_at)
        ):
            payload = dict(d or {})
            payload.setdefault("_message", msg or "")
            out[job].append(payload)
    return out


def plan_of(task: Task, helpers: dict[UUID, list[dict]] | None = None) -> dict:
    """Who worked on a job: the agent it was given to and the helpers it called. A job of earlier days has the plan it was drawn with.
    `helpers`: from helpers_of, where many jobs are shown."""
    plan = task.plan_json or {}
    if task.execution_mode == MODE:
        from sqlalchemy.orm import object_session

        lead = [str(a) for a in task.agent_ids or []][:1]
        rows = (helpers if helpers is not None else helpers_of(object_session(task), [task])).get(task.id, [])
        named: dict[str, dict] = {}
        for d in rows:
            if d.get("role") != "helper":
                continue
            hname = _helper_name_from_row(d, str(d.get("_message") or ""))
            if hname:
                named[hname] = d
        helper_nodes = []
        keys = {d.get("key"): n for n, d in named.items() if d.get("key")}
        for n, d in named.items():
            real_id = str(d.get("helper_agent_id") or "").strip()
            aid = real_id if real_id and real_id not in lead else (HELPER + n)
            helper_nodes.append({
                "key": n,
                "agent_id": aid,
                "name": n,
                "role": "helper",
                "position": d.get("position") or "",
                "parent_key": keys.get(d.get("leader")) or (lead[0] if lead else None),
                "lifecycle_type": "persistent" if real_id else "helper",
                "description": d.get("task") or "",
            })
        return {"summary": plan.get("summary"), "agents": [*({"key": a, "agent_id": a} for a in lead), *helper_nodes]}
    return plan if plan.get("agents") else {**plan, "agents": [{"key": str(a), "agent_id": str(a)} for a in task.agent_ids or []]}


def _job_summary(task: Task, helpers: dict[UUID, list[dict]] | None = None) -> dict:
    plan = plan_of(task, helpers)
    nodes = plan.get("agents") or []
    leader_key = (plan.get("job") or {}).get("leader_key") or next((n.get("key") for n in nodes if not n.get("parent_key")), None)
    leader = next((n for n in nodes if n.get("key") == leader_key), None)
    return {
        "id": str(task.id), "title": (plan.get("job") or {}).get("title") or plan.get("summary") or task.prompt[:120],
        "prompt": task.prompt, "status": task.status, "created_at": task.created_at,
        "agent_count": len(nodes), "leader": leader.get("name") if leader else None,
        "scheduled": bool(task.schedule_id), "started_at": task.started_at, "finished_at": task.finished_at,
        "schedule": _schedule_info(task),
    }


def _given_by(db: Session, task: Task) -> str:
    """Who gave the work: the person, a plan, an agent or the Overseer."""
    begun = task.trigger_json or {}
    try:
        above = db.get(Agent, UUID(str(begun["parent_agent_id"]))) if begun.get("parent_agent_id") else None
    except ValueError:
        above = None
    if above is not None:
        return above.name
    if task.schedule_id and (plan := db.get(AgentSchedule, task.schedule_id)) is not None:
        return f"the plan {plan.name}"
    return {"user": "you", "overseer": "the Overseer"}.get(str(begun.get("by") or ""), str(begun.get("by") or "the platform"))


def _checked(events: list[ExecutionEvent]) -> list[dict]:
    """Who held the work against what was asked: a second reader, the one who had given a part, the person."""
    out = []
    for e in events:
        d = e.details or {}
        if e.event_type == "answer.read_over":
            out.append({"by": "a second reader", "what": str(d.get("found") or "") or "it holds together", "at": e.created_at})
        elif e.event_type == "answer.rated":
            out.append({"by": "you", "what": e.message, "at": e.created_at})
    return out


def _schedule_info(task: Task) -> dict | None:
    from sqlalchemy.orm import object_session

    plan_schedule = (task.plan_json or {}).get("schedule")
    db = object_session(task)
    schedule = db.get(AgentSchedule, task.schedule_id) if (db is not None and task.schedule_id) else None
    if schedule:
        return {"cron": schedule.cron_expression, "timezone": schedule.timezone, "enabled": schedule.enabled,
                "next_run_at": schedule.next_run_at, "last_run_at": schedule.last_run_at, "name": schedule.name,
                "description": (plan_schedule or {}).get("description")}
    if plan_schedule:
        return {"cron": plan_schedule.get("cron_expression"), "timezone": plan_schedule.get("timezone"),
                "enabled": None, "next_run_at": None, "last_run_at": None, "description": plan_schedule.get("description")}
    return None


@router.get("/jobs")
def list_jobs(limit: int = 40, db: Session = Depends(get_db)):
    """Every job, newest first."""
    return held.answer(db, ("jobs", limit), lambda: _list_jobs(limit, db))


def _list_jobs(limit: int, db: Session) -> dict:
    tasks = list(db.scalars(select(Task)
                            .order_by(Task.created_at.desc()).limit(min(max(limit, 1), 200))))
    orchestrator = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    helpers = helpers_of(db, tasks)
    return {
        "orchestrator": {"id": str(orchestrator.id) if orchestrator else None,
                         "name": orchestrator.name if orchestrator else "Agentoodle"},
        "jobs": [_job_summary(task, helpers) for task in tasks],
    }


@router.get("/jobs/{task_id}")
def job_graph(task_id: UUID, db: Session = Depends(get_db)):
    """Full live graph for one job, including what each agent is doing right now."""
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Job not found")
    if task.finished_at and (task.trigger_json or {}).get("session_id") and not task.trigger_json.get("read"):
        task.trigger_json = {**task.trigger_json, "read": True}                # it stands in front of the person: no second message about it elsewhere
        db.commit()
    plan = plan_of(task)
    plan_nodes = plan.get("agents") or []
    id_map = plan.get("agent_id_map") or {}
    agent_ids = [str(n.get("agent_id") or id_map.get(n.get("key"), "")) for n in plan_nodes]
    agents = {str(a.id): a for a in db.scalars(select(Agent).where(Agent.id.in_([UUID(x) for x in agent_ids if x and not x.startswith(HELPER)])))}
    plan_nodes = [n if n.get("name") or a not in agents else {**n, "name": agents[a].name, "role": agents[a].role} for n, a in zip(plan_nodes, agent_ids)]
    events = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.task_id == task.id).order_by(ExecutionEvent.created_at.asc())))
    approvals = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id)))
    grants = list(db.scalars(select(AgentPermission).where(
        AgentPermission.agent_id.in_([UUID(x) for x in agents]), AgentPermission.status == "active")))
    orchestrator = db.scalar(select(Agent).where(Agent.is_system.is_(True)))
    schedule = db.get(AgentSchedule, task.schedule_id) if task.schedule_id else None
    from sqlalchemy import func

    from agentoodle.evomind.storage import EvoAssertion
    memory_by_agent: dict[str, dict[str, int]] = {}
    if agents:
        for agent_key, memory_type, count in db.execute(
                select(EvoAssertion.agent_id, EvoAssertion.memory_tier, func.count())
                .where(EvoAssertion.agent_id.in_(list(agents)), EvoAssertion.status == "validated")
                .group_by(EvoAssertion.agent_id, EvoAssertion.memory_tier)):
            memory_by_agent.setdefault(str(agent_key), {})[memory_type or "wem"] = count
    shared_work = db.scalar(select(func.count()).select_from(EvoAssertion).where(
        EvoAssertion.task_id == str(task.id), EvoAssertion.scope == "project", EvoAssertion.status == "validated")) or 0

    # Per-agent runtime picture from the event stream.
    runtime: dict[str, dict] = {aid: {"state": "idle", "activity": None, "activity_at": None, "tools_used": {},
                                      "tokens": 0, "latency_ms": 0.0, "output": None, "events": []} for aid in [*agents, *(x for x in agent_ids if x.startswith(HELPER))]}
    for event in events:
        aid = str(event.agent_id) if event.agent_id else None
        ev_details = event.details or {}
        hkey = _helper_name_from_row(ev_details, event.message) if event.event_type in {"agent.started", "agent.completed", "agent.failed"} else str(ev_details.get("helper_name") or ev_details.get("by") or "")
        if HELPER + hkey in runtime:
            aid = HELPER + hkey
        if aid not in runtime:
            continue
        info = runtime[aid]
        details = event.details or {}
        if not event.event_type.startswith(("agent.lifecycle", "agent.instance", "memory.")):
            # Housekeeping events (instance teardown, memory writes) are not "what the agent is doing".
            info["activity"], info["activity_at"] = _doing(event), event.created_at
        info["events"].append({"type": event.event_type, "message": event.message, "at": event.created_at, "level": event.level})
        if event.event_type == "agent.started":
            info["state"] = "running"
        elif event.event_type == "agent.completed":
            info["state"] = "completed"
            info["output"] = str(details.get("output_preview") or "")[:1200]
        elif event.event_type in {"agent.failed", "agent.lifecycle.failed"}:
            info["state"] = "failed"
        elif event.event_type.startswith("node.") and details.get("state"):
            # Agent Execution Manager states are authoritative for planned jobs.
            node_state = str(details["state"])
            info["state"] = {"succeeded": "completed", "pending": "idle"}.get(node_state, node_state)
            info["reason"] = details.get("reason") if node_state not in {"running", "succeeded"} else None
            if details.get("attempt"):
                info["attempt"] = details["attempt"]
        elif event.event_type == "tool.started":
            name = str(details.get("tool") or "")
            entry = info["tools_used"].setdefault(name, {"name": name, "calls": 0, "ok": 0, "failed": 0, "running": False})
            entry["calls"] += 1
            entry["running"] = True
        elif event.event_type in {"tool.completed", "tool.failed"}:
            name = str(details.get("tool") or "")
            entry = info["tools_used"].setdefault(name, {"name": name, "calls": 0, "ok": 0, "failed": 0, "running": False})
            entry["running"] = False
            entry["ok" if event.event_type == "tool.completed" else "failed"] += 1
        elif event.event_type == "llm.response":
            try:
                info["tokens"] += int(float(details.get("total_tokens") or 0))
            except (TypeError, ValueError):
                pass
            try:
                info["latency_ms"] += float(details.get("latency_ms") or 0)
            except (TypeError, ValueError):
                pass

    pending_by_agent: dict[str, list[str]] = {}
    for item in approvals:
        if item.status == "pending":
            pending_by_agent.setdefault(str(item.agent_id), []).append(item.resource_name)
    granted_by_agent: dict[str, set[str]] = {}
    for grant in grants:
        granted_by_agent.setdefault(str(grant.agent_id), set()).add(grant.resource_name)

    leader_key = (plan.get("job") or {}).get("leader_key") or next((n.get("key") for n in plan_nodes if not n.get("parent_key")), None)
    depth_of: dict[str, int] = {}

    def depth(key: str, seen: frozenset = frozenset()) -> int:
        if key in depth_of:
            return depth_of[key]
        node = next((n for n in plan_nodes if n.get("key") == key), None)
        parent = node.get("parent_key") if node else None
        value = 1 if not parent or parent in seen else depth(parent, seen | {key}) + 1
        depth_of[key] = value
        return value

    nodes: list[dict] = [{
        "id": "orchestrator", "type": "orchestrator", "label": orchestrator.name if orchestrator else "Agentoodle",
        "status": "active", "depth": 0, "parent": None,
        "detail": "Supervises every job and can inspect all agents, activity and memory.",
    }]
    job_node_id = f"job:{task.id}"
    nodes.append({"id": job_node_id, "type": "job", "label": (plan.get("job") or {}).get("title") or plan.get("summary") or task.prompt[:90],
                  "status": task.status, "parent": "orchestrator", "depth": 0, "prompt": task.prompt,
                  "schedule": {"cron": schedule.cron_expression, "enabled": schedule.enabled, "name": schedule.name} if schedule else None})
    edges: list[dict] = [{"from": "orchestrator", "to": job_node_id, "kind": "assigns",
                          "active": task.status in _ACTIVE_TASK_STATES}]
    key_to_node: dict[str, str] = {}
    for plan_node, agent_id in zip(plan_nodes, agent_ids):
        key_to_node[plan_node.get("key")] = f"agent:{agent_id}"
    for plan_node, agent_id in zip(plan_nodes, agent_ids):
        agent = agents.get(agent_id)
        info = runtime.get(agent_id, {})
        key = plan_node.get("key")
        level = depth(key)
        kind = "leader" if key == leader_key else ("assistant" if level <= 2 else "sub_assistant")
        state = info.get("state", "idle")
        if pending_by_agent.get(agent_id):
            state = "awaiting_approval" if state == "idle" else state
        if state in {"idle", "running"}:                       # how it ended, or that it works: "idle" beside a finished answer said nothing
            state = task.status if task.status not in _ACTIVE_TASK_STATES else "running" if task.status == "running" and info.get("activity") else state
        requested = list(plan_node.get("requested_tools") or [])
        granted = sorted(granted_by_agent.get(agent_id, set()))
        used = list((info.get("tools_used") or {}).values())
        node_id = f"agent:{agent_id}"
        parent_id = key_to_node.get(plan_node.get("parent_key")) or job_node_id
        nodes.append({
            "id": node_id, "type": kind, "label": agent.name if agent else plan_node.get("name"), "key": key,
            "role": plan_node.get("role"), "lifecycle": plan_node.get("lifecycle_type") or (agent.lifecycle_type if agent else None),
            "agent_status": agent.status if agent else "deleted", "status": state, "depth": level, "parent": parent_id,
            "description": plan_node.get("description") or (agent.description if agent else ""),
            "activity": info.get("activity"), "activity_at": info.get("activity_at"),
            "recent_events": info.get("events", [])[-6:], "output": info.get("output"),
            "tokens": info.get("tokens", 0), "latency_ms": round(info.get("latency_ms", 0.0)),
            "tools_requested": requested, "tools_granted": granted, "tools_pending": pending_by_agent.get(agent_id, []),
            "system_prompt": (agent.system_prompt if agent else plan_node.get("system_prompt") or "")[:4000],
            "memory": memory_by_agent.get(agent_id, {}), "agent_id": agent_id,
            "parent_label": None,
            "tools_used": used, "mcp_servers": sorted({_tool_server(t) for t in [*requested, *granted]} - {"built-in"}),
            "depends_on": [key_to_node.get(dep) for dep in plan_node.get("depends_on", []) if key_to_node.get(dep)],
            "dependency_mode": plan_node.get("dependency_mode"), "condition": plan_node.get("condition"),
            "optional_dependencies": [key_to_node.get(dep) for dep in plan_node.get("optional_dependencies") or [] if key_to_node.get(dep)],
            "state_reason": info.get("reason"), "attempt": info.get("attempt"),
        })
        edges.append({"from": parent_id, "to": node_id, "kind": "delegates" if parent_id != job_node_id else "leads",
                      "active": state == "running"})
        for dep in plan_node.get("depends_on", []):
            if key_to_node.get(dep) and key_to_node.get(dep) != parent_id:
                edges.append({"from": key_to_node[dep], "to": node_id, "kind": "handoff", "active": state == "running"})
        for dep in plan_node.get("optional_dependencies") or []:
            if key_to_node.get(dep):
                edges.append({"from": key_to_node[dep], "to": node_id, "kind": "optional", "active": state == "running"})
        cond_node = (plan_node.get("condition") or {}).get("node")
        if cond_node and key_to_node.get(cond_node) and cond_node not in (plan_node.get("depends_on") or []):
            edges.append({"from": key_to_node[cond_node], "to": node_id, "kind": "condition", "active": state == "running"})
        for tool_name in dict.fromkeys([*requested, *granted, *[u["name"] for u in used]]):
            usage = (info.get("tools_used") or {}).get(tool_name)
            tool_state = ("running" if usage and usage.get("running") else "used" if usage
                          else "granted" if tool_name in granted else "pending" if tool_name in pending_by_agent.get(agent_id, [])
                          else "requested")
            tool_id = f"tool:{agent_id}:{tool_name}"
            nodes.append({"id": tool_id, "type": "tool", "label": tool_name, "server": _tool_server(tool_name),
                          "status": tool_state, "parent": node_id, "depth": level + 1,
                          "calls": usage.get("calls", 0) if usage else 0, "failed": usage.get("failed", 0) if usage else 0})
            edges.append({"from": node_id, "to": tool_id, "kind": "uses_tool", "active": tool_state == "running"})

    names = {aid: a.name for aid, a in agents.items()}
    console = [{"at": e.created_at, "type": e.event_type, "level": e.level, "message": e.message,
                "agent": names.get(str(e.agent_id)) if e.agent_id else None,
                "agent_id": str(e.agent_id) if e.agent_id else None} for e in events[-200:]]
    from agentoodle.core import structure

    see = structure._Picture(db)
    for n in nodes:
        if (a := agents.get(str(n.get("agent_id") or ""))) is not None:
            n["place"] = structure.words(see.place(a.id), see.department(a.id))
    agent_nodes = [n for n in nodes if n["type"] in {"leader", "assistant", "sub_assistant"}]
    label_of = {n["id"]: n["label"] for n in nodes}
    for n in agent_nodes:
        n["parent_label"] = label_of.get(n["parent"])
        n["children"] = [c["label"] for c in agent_nodes if c["parent"] == n["id"]]
    totals = {
        "agents": len(agent_nodes),
        "running": sum(1 for n in agent_nodes if n["status"] == "running"),
        "completed": sum(1 for n in agent_nodes if n["status"] == "completed"),
        "failed": sum(1 for n in agent_nodes if n["status"] in {"failed", "timed_out"}),
        "blocked": sum(1 for n in agent_nodes if n["status"] == "blocked"),
        "skipped": sum(1 for n in agent_nodes if n["status"] == "skipped"),
        "waiting": sum(1 for n in agent_nodes if n["status"] in {"waiting", "retrying"}),
        "tokens": sum(n.get("tokens", 0) for n in agent_nodes),
        "tool_calls": sum(sum(t["calls"] for t in n.get("tools_used", [])) for n in agent_nodes),
        "tool_failures": sum(sum(t["failed"] for t in n.get("tools_used", [])) for n in agent_nodes),
        "pending_approvals": sum(len(n.get("tools_pending", [])) for n in agent_nodes),
        "mcp_servers": sorted({srv for n in agent_nodes for srv in n.get("mcp_servers", [])}),
        "shared_work_nodes": shared_work,
    }
    return {"job": {**_job_summary(task), "given_by": _given_by(db, task), "checked": _checked(events)}, "nodes": nodes, "edges": edges, "events": console, "totals": totals,
            # The job's answer, first page. Nothing is ever dropped: a longer answer is fetched page by
            # page from /jobs/{id}/result (the chat card's "Load more").
            "result_preview": _final_output(task)[:RESULT_PAGE] if isinstance(task.result, dict) else None,
            "result_total": len(_final_output(task)),
            "draft": _draft(task, events), "put_right": bool((task.result or {}).get("put_right")) if isinstance(task.result, dict) else False,
            "shown": (task.result or {}).get("shown") or [] if isinstance(task.result, dict) else [],
            "error": task.error,
            "execution": (task.result or {}).get("execution") if isinstance(task.result, dict) else None}


RESULT_PAGE = 100_000


def _doing(event: ExecutionEvent) -> str:
    from agentoodle.live import doing

    return doing(event.event_type, event.message, event.details)


def _draft(task: Task, events: list[ExecutionEvent]) -> str | None:
    """The answer while somebody else still reads it over. None when there is none, when a fault was found in it, and when the job is over."""
    last = next((e for e in reversed(events) if e.event_type in {"answer.drafted", "answer.read_over"}), None)
    if task.status != "running" or last is None or last.event_type != "answer.drafted":
        return None
    from agentoodle.orchestration import shelf

    d = last.details or {}
    return shelf.whole(task.id, d.get("text_ref")) or d.get("text")


@router.get("/jobs/{task_id}/result")
def job_result_page(task_id: UUID, offset: int = 0, limit: int = RESULT_PAGE, db: Session = Depends(get_db)):
    """One page of a job's final answer, so an answer of any size can be read in full."""
    task = db.get(Task, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Job not found")
    text = _final_output(task)
    offset = max(0, offset)
    limit = max(1, min(limit, 1_000_000))
    page = text[offset:offset + limit]
    end = offset + len(page)
    return {"text": page, "offset": offset, "total": len(text), "next_offset": end if end < len(text) else None}


def _final_output(task) -> str:
    return str((task.result or {}).get("final_output") or "") if isinstance(task.result, dict) else ""
