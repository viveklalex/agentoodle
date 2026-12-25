from uuid import UUID
from datetime import datetime, timezone
from sqlalchemy import or_

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import String, cast, delete, func, select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.memory.service import create_edge, create_node, search_nodes, traverse_graph
from agentoodle.models import Agent, MemoryEdge, MemoryNode
from agentoodle.schemas import MemoryEdgeCreate, MemoryNodeCreate, MemoryNodeRead
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1", tags=["graph memory"], dependencies=[Depends(require_api_key)])


@router.post("/agents/{agent_id}/memory", response_model=MemoryNodeRead, status_code=201)
def add_agent_memory(agent_id: UUID, payload: MemoryNodeCreate, db: Session = Depends(get_db)):
    return create_node(db, agent_id, payload, scope="private", provenance={"source": "api"})


@router.get("/agents/{agent_id}/memory", response_model=list[MemoryNodeRead])
def list_agent_memory(agent_id: UUID, query: str = "", memory_type: str | None = None, limit: int = 30, db: Session = Depends(get_db)):
    agent = db.get(Agent, agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    if agent.is_system:
        stmt = select(MemoryNode).where(or_(MemoryNode.expires_at.is_(None), MemoryNode.expires_at > datetime.now(timezone.utc)))
        if memory_type:
            stmt = stmt.where(MemoryNode.memory_type == memory_type)
        if query:
            pattern = f"%{query}%"
            stmt = stmt.where(MemoryNode.label.ilike(pattern))
        return list(db.scalars(stmt.order_by(MemoryNode.created_at.desc()).limit(min(max(limit, 1), 100))))
    return search_nodes(db, query, agent_id=agent_id, include_shared=True, memory_type=memory_type, limit=limit)


@router.post("/agents/{agent_id}/memory/edges", status_code=201)
def add_agent_memory_edge(agent_id: UUID, payload: MemoryEdgeCreate, db: Session = Depends(get_db)):
    return create_edge(db, payload, actor_agent_id=agent_id)


@router.get("/agents/{agent_id}/memory/{node_id}/graph")
def get_agent_memory_graph(agent_id: UUID, node_id: UUID, depth: int = 2, db: Session = Depends(get_db)):
    return traverse_graph(db, node_id, agent_id=agent_id, depth=depth)


@router.post("/memory/shared", response_model=MemoryNodeRead, status_code=201)
def add_shared_memory(payload: MemoryNodeCreate, db: Session = Depends(get_db)):
    return create_node(db, None, payload, scope="shared", provenance={"source": "api", "visibility": "explicit_shared"})


@router.get("/memory/shared", response_model=list[MemoryNodeRead])
def list_shared_memory(query: str = "", limit: int = 30, db: Session = Depends(get_db)):
    rows = db.scalars(select(MemoryNode).where(MemoryNode.scope == "shared").order_by(MemoryNode.created_at.desc()).limit(min(limit, 100)))
    if query:
        pattern = f"%{query}%"
        rows = db.scalars(
            select(MemoryNode).where(MemoryNode.scope == "shared", MemoryNode.label.ilike(pattern)).order_by(MemoryNode.created_at.desc()).limit(min(limit, 100))
        )
    return list(rows)


@router.get("/memory/stats")
def memory_stats(db: Session = Depends(get_db)):
    rows = db.execute(select(MemoryNode.scope, MemoryNode.memory_type, func.count()).group_by(MemoryNode.scope, MemoryNode.memory_type)).all()
    totals = {"private": 0, "shared": 0, "stm": 0, "wm": 0, "ltm": 0}
    for scope, memory_type, count in rows:
        totals[scope] = totals.get(scope, 0) + count
        totals[memory_type] = totals.get(memory_type, 0) + count
    totals["total"] = sum(1 for _ in db.scalars(select(MemoryNode.id)))
    return totals


@router.get("/memory/nodes", response_model=list[MemoryNodeRead])
def list_all_memory_nodes(
    query: str = "", scope: str | None = None, memory_type: str | None = None,
    agent_id: UUID | None = None, limit: int = 100, db: Session = Depends(get_db),
):
    """Platform-admin memory inventory for the control-room UI."""
    if scope not in {None, "private", "shared"}:
        raise HTTPException(status_code=400, detail="scope must be private or shared")
    if memory_type not in {None, "stm", "wm", "ltm", "shared"}:
        raise HTTPException(status_code=400, detail="Unsupported memory_type")
    stmt = select(MemoryNode).where(or_(MemoryNode.expires_at.is_(None), MemoryNode.expires_at > datetime.now(timezone.utc)))
    if scope:
        stmt = stmt.where(MemoryNode.scope == scope)
    if memory_type:
        stmt = stmt.where(MemoryNode.memory_type == memory_type)
    if agent_id:
        stmt = stmt.where(MemoryNode.agent_id == agent_id)
    if query.strip():
        pattern = f"%{query.strip()}%"
        stmt = stmt.where(or_(MemoryNode.label.ilike(pattern), cast(MemoryNode.content, String).ilike(pattern)))
    return list(db.scalars(stmt.order_by(MemoryNode.created_at.desc()).limit(min(max(limit, 1), 300))))


@router.post("/memory/nodes/{node_id}/expire")
def expire_memory_node(node_id: UUID, db: Session = Depends(get_db)):
    node = db.get(MemoryNode, node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Memory node not found")
    node.expires_at = datetime.now(timezone.utc)
    record_audit(db, "memory.node.expired", "memory_node", str(node.id), {"label": node.label})
    db.commit()
    return {"ok": True, "id": str(node_id), "status": "expired"}


@router.delete("/memory/nodes/{node_id}")
def delete_memory_node(node_id: UUID, db: Session = Depends(get_db)):
    node = db.get(MemoryNode, node_id)
    if not node:
        raise HTTPException(status_code=404, detail="Memory node not found")
    db.execute(delete(MemoryEdge).where(or_(MemoryEdge.source_node_id == node.id, MemoryEdge.target_node_id == node.id)))
    record_audit(db, "memory.node.deleted", "memory_node", str(node.id), {"label": node.label, "agent_id": str(node.agent_id) if node.agent_id else None})
    db.delete(node)
    db.commit()
    return {"ok": True, "id": str(node_id), "status": "deleted"}


@router.delete("/memory/edges/{edge_id}")
def delete_memory_edge(edge_id: UUID, db: Session = Depends(get_db)):
    edge = db.get(MemoryEdge, edge_id)
    if not edge:
        raise HTTPException(status_code=404, detail="Memory edge not found")
    record_audit(db, "memory.edge.deleted", "memory_edge", str(edge.id), {"relationship": edge.relationship})
    db.delete(edge)
    db.commit()
    return {"ok": True, "id": str(edge_id), "status": "deleted"}


_MEMORY_TYPE_LABELS = {
    "stm": "Short-term (recent messages)", "wm": "Working (current task state)",
    "ltm": "Long-term (retained knowledge)", "shared": "Shared work graph",
}


@router.get("/memory/explorer")
def memory_explorer(query: str = "", scope: str | None = None, memory_type: str | None = None,
                    agent_id: UUID | None = None, task_id: UUID | None = None, limit: int = 150,
                    db: Session = Depends(get_db)):
    """Human-readable memory graph: nodes with agent/job names, provenance and the edges between them."""
    from agentoodle.models import Task

    stmt = select(MemoryNode).where(or_(MemoryNode.expires_at.is_(None), MemoryNode.expires_at > datetime.now(timezone.utc)))
    if scope in {"private", "shared", "integration", "forgotten"}:
        stmt = stmt.where(MemoryNode.scope == scope)
    else:
        stmt = stmt.where(MemoryNode.scope != "forgotten")
    if memory_type in _MEMORY_TYPE_LABELS:
        stmt = stmt.where(MemoryNode.memory_type == memory_type)
    if agent_id:
        stmt = stmt.where(MemoryNode.agent_id == agent_id)
    if task_id:
        stmt = stmt.where(MemoryNode.task_id == task_id)
    if query.strip():
        pattern = f"%{query.strip()}%"
        stmt = stmt.where(or_(MemoryNode.label.ilike(pattern), cast(MemoryNode.content, String).ilike(pattern)))
    nodes = list(db.scalars(stmt.order_by(MemoryNode.created_at.desc()).limit(min(max(limit, 1), 500))))
    ids = [n.id for n in nodes]
    edges = list(db.scalars(select(MemoryEdge).where(MemoryEdge.source_node_id.in_(ids), MemoryEdge.target_node_id.in_(ids)))) if ids else []
    agent_ids = {n.agent_id for n in nodes if n.agent_id}
    for n in nodes:
        raw = (n.provenance or {}).get("agent_id") or (n.provenance or {}).get("shared_from_agent")
        if raw:
            try:
                agent_ids.add(UUID(str(raw)))
            except ValueError:
                pass
    agents = {str(a.id): a for a in db.scalars(select(Agent).where(Agent.id.in_(agent_ids)))} if agent_ids else {}
    task_ids = {n.task_id for n in nodes if n.task_id}
    tasks = {str(t.id): t for t in db.scalars(select(Task).where(Task.id.in_(task_ids)))} if task_ids else {}

    def describe(node: MemoryNode) -> dict:
        prov = node.provenance or {}
        owner_id = str(node.agent_id) if node.agent_id else (prov.get("agent_id") or prov.get("shared_from_agent"))
        owner = agents.get(str(owner_id)) if owner_id else None
        task = tasks.get(str(node.task_id)) if node.task_id else None
        content = node.content or {}
        text = (content.get("summary") or content.get("fact") or content.get("output") or content.get("result")
                or content.get("prompt") or content.get("objective") or content.get("text") or "")
        if node.scope == "integration":
            refs = ", ".join(prov.get("external_ids", [])[:6])
            text = text or f"{content.get('type', node.node_type)} extracted from {prov.get('mentions', 1)} message(s): {refs}"
        return {
            "id": str(node.id), "label": node.label, "kind": node.node_type, "memory_type": node.memory_type,
            "memory_type_label": _MEMORY_TYPE_LABELS.get(node.memory_type, node.memory_type), "scope": node.scope,
            "agent": {"id": str(owner.id), "name": owner.name, "role": owner.role} if owner else None,
            "visibility": ("Let go of by an agent" if node.scope == "forgotten" else "Shared with every agent" if node.scope == "shared" else
                           f"Integration memory {node.namespace} (agents with permission)" if node.scope == "integration" else
                           (f"Private to {owner.name}" if owner else "Private")),
            "namespace": node.namespace,
            "job": {"id": str(task.id), "prompt": task.prompt[:200], "status": task.status} if task else None,
            "preview": str(text)[:600], "content": content, "source": prov.get("source"),
            "confidence": node.confidence, "created_at": node.created_at, "expires_at": node.expires_at,
        }

    counts: dict[str, int] = {}
    for n in nodes:
        counts[n.memory_type] = counts.get(n.memory_type, 0) + 1
    return {
        "nodes": [describe(n) for n in nodes],
        "edges": [{"id": str(e.id), "from": str(e.source_node_id), "to": str(e.target_node_id), "relationship": e.relationship}
                  for e in edges],
        "counts": counts,
        "agents": sorted({(a.name, str(a.id)) for a in agents.values()}),
        "jobs": [{"id": k, "prompt": t.prompt[:120]} for k, t in tasks.items()],
    }
