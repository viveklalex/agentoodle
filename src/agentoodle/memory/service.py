from collections import deque
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import String, cast, or_, select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, MemoryEdge, MemoryNode
from agentoodle.permissions import permission_engine
from agentoodle.schemas import MemoryEdgeCreate, MemoryNodeCreate
from agentoodle.services.audit import record_audit


def create_node(
    db: Session,
    agent_id: UUID | None,
    payload: MemoryNodeCreate,
    scope: str = "private",
    provenance: dict[str, Any] | None = None,
) -> MemoryNode:
    if scope not in {"private", "shared"}:
        raise HTTPException(status_code=400, detail="Memory scope must be private or shared")
    if scope == "private" and not agent_id:
        raise HTTPException(status_code=400, detail="Private memory requires an agent_id")
    if scope == "shared" and agent_id is not None:
        raise HTTPException(status_code=400, detail="Shared memory must not belong to one agent")
    if agent_id and not db.get(Agent, agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    memory_type = "shared" if scope == "shared" else payload.memory_type
    node = MemoryNode(
        agent_id=agent_id,
        task_id=payload.task_id,
        scope=scope,
        memory_type=memory_type,
        node_type=payload.node_type,
        label=payload.label,
        content=payload.content,
        provenance=provenance or {},
        confidence=payload.confidence,
        expires_at=payload.expires_at,
    )
    db.add(node)
    db.flush()
    record_audit(
        db,
        "memory.node.created",
        "memory_node",
        str(node.id),
        {"agent_id": str(agent_id) if agent_id else None, "scope": scope, "memory_type": memory_type},
    )
    db.commit()
    db.refresh(node)
    return node


def create_edge(db: Session, payload: MemoryEdgeCreate, actor_agent_id: UUID | None = None) -> MemoryEdge:
    source = db.get(MemoryNode, payload.source_node_id)
    target = db.get(MemoryNode, payload.target_node_id)
    if not source or not target:
        raise HTTPException(status_code=404, detail="Source or target memory node not found")
    # An agent can connect its own private nodes and explicitly shared nodes, never another agent's private nodes.
    for node in (source, target):
        if not permission_engine.can_access_memory(actor_agent_id, node, include_shared=True):
            raise HTTPException(status_code=403, detail="Cannot link another agent's private memory")
    if source.scope == "private" and target.scope == "private" and source.agent_id != target.agent_id:
        raise HTTPException(status_code=403, detail="Cross-agent private memory edges are prohibited")
    edge = MemoryEdge(
        source_node_id=source.id,
        target_node_id=target.id,
        relationship=payload.relationship,
        metadata_json=payload.metadata,
    )
    db.add(edge)
    db.commit()
    db.refresh(edge)
    return edge


def search_nodes(
    db: Session,
    query: str,
    agent_id: UUID | None = None,
    include_shared: bool = True,
    memory_type: str | None = None,
    limit: int = 30,
) -> list[MemoryNode]:
    now = datetime.now(timezone.utc)
    stmt = select(MemoryNode).where(or_(MemoryNode.expires_at.is_(None), MemoryNode.expires_at > now), MemoryNode.scope != "forgotten")
    if agent_id:
        scope_filter = [MemoryNode.agent_id == agent_id]
        if include_shared:
            scope_filter.append(MemoryNode.scope == "shared")
        stmt = stmt.where(or_(*scope_filter))
    else:
        # A caller without an agent identity may only search explicitly shared memory.
        # Never treat a missing identity as permission to enumerate private agent graphs.
        if include_shared:
            stmt = stmt.where(MemoryNode.scope == "shared")
        else:
            stmt = stmt.where(False)
    if memory_type:
        stmt = stmt.where(MemoryNode.memory_type == memory_type)
    if query.strip():
        pattern = f"%{query.strip()}%"
        stmt = stmt.where(or_(MemoryNode.label.ilike(pattern), cast(MemoryNode.content, String).ilike(pattern)))
    return list(db.scalars(stmt.order_by(MemoryNode.created_at.desc()).limit(min(limit, 100))))


def traverse_graph(
    db: Session,
    start_node_id: UUID,
    agent_id: UUID | None,
    depth: int = 2,
    include_shared: bool = True,
) -> dict[str, Any]:
    if depth < 1 or depth > 5:
        raise HTTPException(status_code=400, detail="Depth must be between 1 and 5")
    now = datetime.now(timezone.utc)
    start = db.scalar(select(MemoryNode).where(MemoryNode.id == start_node_id, or_(MemoryNode.expires_at.is_(None), MemoryNode.expires_at > now)))
    if not start:
        raise HTTPException(status_code=404, detail="Memory node not found")
    if not permission_engine.can_access_memory(agent_id, start, include_shared=True):
        raise HTTPException(status_code=403, detail="Cannot traverse another agent's private memory")

    visited: set[UUID] = {start.id}
    nodes: list[MemoryNode] = [start]
    edges: list[MemoryEdge] = []
    queue: deque[tuple[UUID, int]] = deque([(start.id, 0)])
    while queue:
        current, level = queue.popleft()
        if level >= depth:
            continue
        adjacent = db.scalars(
            select(MemoryEdge).where(
                or_(MemoryEdge.source_node_id == current, MemoryEdge.target_node_id == current)
            )
        )
        for edge in adjacent:
            other_id = edge.target_node_id if edge.source_node_id == current else edge.source_node_id
            if other_id in visited:
                continue
            other = db.scalar(select(MemoryNode).where(MemoryNode.id == other_id, or_(MemoryNode.expires_at.is_(None), MemoryNode.expires_at > now)))
            if not other:
                continue
            if not permission_engine.can_access_memory(agent_id, other, include_shared=include_shared):
                continue
            visited.add(other.id)
            nodes.append(other)
            edges.append(edge)
            queue.append((other.id, level + 1))
    return {
        "nodes": [
            {
                "id": str(n.id), "agent_id": str(n.agent_id) if n.agent_id else None,
                "scope": n.scope, "memory_type": n.memory_type, "label": n.label,
                "content": n.content, "confidence": n.confidence,
            }
            for n in nodes
        ],
        "edges": [
            {
                "id": str(e.id), "source_node_id": str(e.source_node_id),
                "target_node_id": str(e.target_node_id), "relationship": e.relationship,
            }
            for e in edges
        ],
    }
