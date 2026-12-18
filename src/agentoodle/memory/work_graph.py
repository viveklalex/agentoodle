"""Shared work-memory graph.

Every job gets an anchor node; every agent's findings, decisions, artifacts and
results become shared nodes linked to that anchor (``part_of``) and to each
other (``related_to`` / ``builds_on``). Any agent can search it, so later jobs
and other agents build on earlier work instead of starting from scratch.
Stored in PostgreSQL as relational nodes and edges (memory_nodes / memory_edges).
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, MemoryEdge, MemoryNode, Task

WORK_KINDS = ("finding", "decision", "artifact", "result", "dataset", "note", "file")


def _job_anchor(db: Session, task: Task) -> MemoryNode:
    anchor = db.scalar(select(MemoryNode).where(MemoryNode.task_id == task.id, MemoryNode.node_type == "job",
                                                MemoryNode.scope == "shared").limit(1))
    if anchor:
        return anchor
    anchor = MemoryNode(agent_id=None, task_id=task.id, scope="shared", memory_type="shared", node_type="job",
                        label=f"Job: {task.prompt[:200]}", content={"prompt": task.prompt[:4000]},
                        provenance={"task_id": str(task.id), "source": "work_graph"}, confidence=1.0)
    db.add(anchor)
    db.flush()
    return anchor


def record_work(db: Session, agent: Agent, task: Task | None, title: str, summary: str, kind: str = "finding",
                data: dict[str, Any] | None = None, related_to: list[str] | None = None,
                source: str = "agent_tool") -> MemoryNode:
    kind = kind if kind in WORK_KINDS else "note"
    node = MemoryNode(agent_id=None, task_id=task.id if task else None, scope="shared", memory_type="shared",
                      node_type=kind, label=title.strip()[:240] or "Untitled work",
                      content={"summary": summary[:8000], "data": data or {}},
                      provenance={"agent_id": str(agent.id), "agent_name": agent.name,
                                  "task_id": str(task.id) if task else None, "source": source},
                      confidence=0.9)
    db.add(node)
    db.flush()
    if task:
        db.add(MemoryEdge(source_node_id=node.id, target_node_id=_job_anchor(db, task).id, relationship="part_of",
                          metadata_json={"agent": agent.name}))
    for raw in (related_to or [])[:10]:
        try:
            target = db.get(MemoryNode, uuid.UUID(str(raw)))
        except ValueError:
            target = None
        if target and target.scope == "shared":
            db.add(MemoryEdge(source_node_id=node.id, target_node_id=target.id, relationship="builds_on",
                              metadata_json={"agent": agent.name}))
    db.flush()
    return node


def search_work(db: Session, query: str = "", limit: int = 8) -> list[dict[str, Any]]:
    stmt = select(MemoryNode).where(MemoryNode.scope == "shared").order_by(MemoryNode.created_at.desc())
    words = [w for w in query.lower().split() if len(w) > 2][:6]
    if words:
        stmt = stmt.where(or_(*[MemoryNode.label.ilike(f"%{w}%") for w in words]))
    rows = list(db.scalars(stmt.limit(max(1, min(limit, 30)) * 3)))
    if words:
        rows.sort(key=lambda n: -sum(w in (n.label + str(n.content)).lower() for w in words))
    out = []
    for node in rows[:limit]:
        prov = node.provenance or {}
        out.append({"id": str(node.id), "kind": node.node_type, "title": node.label,
                    "summary": str((node.content or {}).get("summary") or (node.content or {}).get("prompt") or "")[:1200],
                    "by_agent": prov.get("agent_name"), "job_id": str(node.task_id) if node.task_id else None,
                    "created_at": node.created_at.isoformat() if node.created_at else None})
    return out
