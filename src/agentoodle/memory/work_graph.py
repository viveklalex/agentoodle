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


THIS_JOB = "this job"


def jobs_of(db: Session, task_id: uuid.UUID | str | None) -> tuple[set[str], set[str]]:
    """(the tasks of this job, with those it started; the tasks that were earlier runs of the same request)."""
    from agentoodle.taint import _family

    top, family = _family(db, task_id)
    if top is None:
        return set(), set()
    mine = {str(t.id) for t in family}
    same = Task.prompt == top.prompt if top.schedule_id is None else or_(Task.prompt == top.prompt, Task.schedule_id == top.schedule_id)
    runs = [i for i in db.scalars(select(Task.id).where(same).order_by(Task.created_at.desc()).limit(200)) if str(i) not in mine]
    below = db.scalars(select(Task.id).where(Task.trigger_json["parent_task_id"].as_string().in_([str(r) for r in runs]))) if runs else []
    return mine, {str(r) for r in [*runs, *below]}


def where_from(node: MemoryNode, mine: set[str], runs: set[str]) -> str:
    """Which job a remembered thing is from. A new run took the two jobs and resumes of yesterday's run for its own and reported them as today's (2026-12-23)."""
    if node.task_id is not None and str(node.task_id) in mine:
        return THIS_JOB
    day = f" of {node.created_at:%d %b %Y}" if node.created_at else ""
    return f"{'an earlier run of this same request' if str(node.task_id) in runs else 'an earlier job'}{day}: what it found, chose or saved is NOT a result of this job"


def search_work(db: Session, query: str = "", limit: int = 8, task_id: uuid.UUID | str | None = None) -> list[dict[str, Any]]:
    stmt = select(MemoryNode).where(MemoryNode.scope == "shared").order_by(MemoryNode.created_at.desc())
    words = [w for w in query.lower().split() if len(w) > 2][:6]
    if words:
        stmt = stmt.where(or_(*[MemoryNode.label.ilike(f"%{w}%") for w in words]))
    rows = list(db.scalars(stmt.limit(max(1, min(limit, 30)) * 3)))
    if words:
        rows.sort(key=lambda n: -sum(w in (n.label + str(n.content)).lower() for w in words))
    mine, runs = jobs_of(db, task_id)
    if mine:                                            # what this job itself found comes first
        rows.sort(key=lambda n: str(n.task_id) not in mine)
    out = []
    for node in rows[:limit]:
        prov = node.provenance or {}
        out.append({"id": str(node.id), **({"from": where_from(node, mine, runs)} if mine else {}), "kind": node.node_type, "title": node.label,
                    "summary": str((node.content or {}).get("summary") or (node.content or {}).get("prompt") or "")[:1200],
                    "by_agent": prov.get("agent_name"), "job_id": str(node.task_id) if node.task_id else None,
                    "created_at": node.created_at.isoformat() if node.created_at else None})
    return out
