"""The memory for the person: what is in it, whose it is, and taking things out of it."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.evomind import access, assurance
from agentoodle.evomind.seal import STRICT_CLASSES
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoContradiction,
    EvoDecisionPatch,
    EvoEdge,
    EvoEntity,
    EvoOutcome,
    EvoOutboxEvent,
    EvoRule,
    ensure_schema,
    has_pgvector,
    pgvector_installed,
)
from agentoodle.evomind.work import create_assertion_node, link_edge, remove, traverse_graph
from agentoodle.models import Agent, Task
from agentoodle.overseer.owner_auth import signed_in
from agentoodle.schemas import MemoryEdgeCreate, MemoryNodeCreate
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1", tags=["evomind memory"], dependencies=[Depends(require_api_key)])

_TYPE_LABELS = {
    "wem": "EvoMind WEM (bi-temporal assertion)",
    "cdm": "EvoMind CDM (decision patch)",
    "work": "EvoMind Work Graph (shared job memory)",
    "app": "EvoMind App Memory (external integration)",
}


def _evomind_summary(db: Session, cell_id: str = "default") -> dict:
    info = ensure_schema(db.get_bind())
    return {
        "engine": "evomind",
        "primary": True,
        "dialect": info["dialect"],
        "pgvector_available": has_pgvector(db.get_bind()),
        "pgvector_enabled": pgvector_installed(db.get_bind()),
        "entities": int(db.scalar(select(func.count()).select_from(EvoEntity).where(EvoEntity.cell_id == cell_id)) or 0),
        "assertions_active": int(db.scalar(select(func.count()).select_from(EvoAssertion).where(EvoAssertion.cell_id == cell_id, EvoAssertion.status == "validated", EvoAssertion.valid_to.is_(None))) or 0),
        "assertions_total": int(db.scalar(select(func.count()).select_from(EvoAssertion).where(EvoAssertion.cell_id == cell_id)) or 0),
        "edges": int(db.scalar(select(func.count()).select_from(EvoEdge).where(EvoEdge.cell_id == cell_id)) or 0),
        "patches": int(db.scalar(select(func.count()).select_from(EvoDecisionPatch).where(EvoDecisionPatch.cell_id == cell_id)) or 0),
        "patches_validated": int(db.scalar(select(func.count()).select_from(EvoDecisionPatch).where(EvoDecisionPatch.cell_id == cell_id, EvoDecisionPatch.status == "validated")) or 0),
        "outcomes": int(db.scalar(select(func.count()).select_from(EvoOutcome).where(EvoOutcome.cell_id == cell_id)) or 0),
        "contradictions_open": int(db.scalar(select(func.count()).select_from(EvoContradiction).where(EvoContradiction.cell_id == cell_id, EvoContradiction.status == "unresolved")) or 0),
        "rules_active": int(db.scalar(select(func.count()).select_from(EvoRule).where(EvoRule.cell_id == cell_id, EvoRule.status == "active")) or 0),
        "rules_total": int(db.scalar(select(func.count()).select_from(EvoRule).where(EvoRule.cell_id == cell_id)) or 0),
        "outbox_pending": int(db.scalar(select(func.count()).select_from(EvoOutboxEvent).where(EvoOutboxEvent.cell_id == cell_id, EvoOutboxEvent.published.is_(False))) or 0),
        "assurance": assurance.latest_assurance(db, cell_id=cell_id),
    }


def _node_dict(a: EvoAssertion, ent_name: str, agents: dict[str, Agent], tasks: dict[str, Task], signed_in: bool = False) -> dict:
    meta = a.metadata_json or {}
    val = a.value_json if isinstance(a.value_json, dict) else {"text": str(a.value_json or "")}
    text = str(val.get("summary") or val.get("fact") or val.get("output") or val.get("result") or val.get("prompt") or val.get("text") or "")
    owner = agents.get(str(a.agent_id)) if a.agent_id else None
    task = tasks.get(str(a.task_id)) if a.task_id else None
    locked = a.privacy in STRICT_CLASSES and not signed_in
    if locked:
        val, text = {}, ""
    tier = a.memory_tier or ("app" if a.namespace not in {"", "general"} else ("work" if a.scope == "project" else "wem"))
    return {
        "id": a.assertion_id,
        "locked": locked,
        "label": "Private: sign in as the owner to read it" if locked else meta.get("label") or f"{ent_name} · {a.predicate}",
        "kind": a.kind or "assertion",
        "memory_type": tier,
        "memory_type_label": _TYPE_LABELS.get(tier, tier),
        "scope": a.scope,
        "agent": ({"id": str(owner.id), "name": owner.name, "role": owner.role} if owner else {"id": "evomind-wem", "name": "EvoMind WEM", "role": "Bi-temporal memory"}),
        "visibility": f"{a.scope} (taint: {a.taint}, v{a.version})",
        "namespace": a.namespace,
        "job": {"id": str(task.id), "prompt": task.prompt[:200], "status": task.status} if task else None,
        "preview": text[:600],
        "content": val,
        "source": a.source_id,
        "confidence": a.confidence,
        "created_at": a.recorded_at,
        "expires_at": a.valid_to,
    }


def _matching(db: Session, stmt: Any, query: str, most: int) -> list[Any]:
    """The newest memories in which this stands. What is locked in the database is opened and looked through here."""
    newest, said = stmt.order_by(EvoAssertion.recorded_at.desc()), query.strip()
    if not said:
        return list(db.execute(newest.limit(most)).all())
    pat = f"%{said}%"
    locked = EvoAssertion.privacy.in_(STRICT_CLASSES)
    found = list(db.execute(newest.where(~locked, or_(EvoEntity.canonical_name.ilike(pat), EvoAssertion.predicate.ilike(pat), cast(EvoAssertion.value_json, String).ilike(pat))).limit(most)).all())
    found += [r for r in db.execute(newest.where(locked)).all() if said.lower() in f"{r[1]} {json.dumps(r[0].value_json, ensure_ascii=False, default=str)}".lower()]
    return sorted(found, key=lambda r: r[0].recorded_at, reverse=True)[:most]


def _agent(db: Session, agent_id: UUID) -> Agent:
    if agent := db.get(Agent, agent_id):
        return agent
    raise HTTPException(status_code=404, detail="Agent not found")


@router.post("/agents/{agent_id}/memory", status_code=201)
def add_agent_memory(agent_id: UUID, payload: MemoryNodeCreate, db: Session = Depends(get_db)):
    if not db.get(Agent, agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    return create_assertion_node(db, agent_id, payload, scope="private", provenance={"source": "api"})


@router.get("/agents/{agent_id}/memory")
def list_agent_memory(agent_id: UUID, query: str = "", limit: int = 30, owner: bool = Depends(signed_in), db: Session = Depends(get_db)):
    agent = db.get(Agent, agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    stmt = (
        select(EvoAssertion, EvoEntity.canonical_name)
        .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
        .where(EvoAssertion.status == "validated", EvoAssertion.valid_to.is_(None))
    )
    if not agent.is_system:
        stmt = stmt.where(or_(EvoAssertion.agent_id == str(agent_id), EvoAssertion.scope.in_(["project", "collective"])))
    rows = _matching(db, stmt, query, min(max(limit, 1), 100))
    return [_node_dict(a, n, {str(agent.id): agent}, {}, owner) for a, n in rows]


@router.post("/agents/{agent_id}/memory/edges", status_code=201)
def add_agent_memory_edge(agent_id: UUID, payload: MemoryEdgeCreate, db: Session = Depends(get_db)):
    ends = {str(payload.source_node_id), str(payload.target_node_id)}
    if len(set(db.scalars(select(EvoAssertion.assertion_id).where(EvoAssertion.assertion_id.in_(ends))))) < len(ends):
        raise HTTPException(status_code=404, detail="Source or target memory not found")
    if len(set(db.scalars(select(EvoAssertion.assertion_id).where(EvoAssertion.assertion_id.in_(ends), access.readable(db, _agent(db, agent_id)))))) < len(ends):
        raise HTTPException(status_code=403, detail="Cannot link another agent's private memory")
    edge = link_edge(db, str(payload.source_node_id), str(payload.target_node_id), payload.relationship, payload.metadata)
    if edge is None:
        raise HTTPException(status_code=400, detail="Invalid edge")
    db.commit()
    return {"id": edge.edge_id, "source": edge.source_id, "target": edge.target_id, "relationship": edge.relationship}


@router.get("/agents/{agent_id}/memory/{node_id}/graph")
def get_agent_memory_graph(agent_id: UUID, node_id: str, depth: int = 2, db: Session = Depends(get_db)):
    agent = _agent(db, agent_id)
    if db.get(EvoAssertion, node_id) is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    graph = traverse_graph(db, node_id, depth=depth, agent=agent)
    if not graph["nodes"]:
        raise HTTPException(status_code=403, detail="This agent may not read that memory")
    return graph


@router.post("/memory/shared", status_code=201)
def add_shared_memory(payload: MemoryNodeCreate, db: Session = Depends(get_db)):
    return create_assertion_node(db, None, payload, scope="shared", provenance={"source": "api"})


@router.get("/memory/shared")
def list_shared_memory(query: str = "", limit: int = 30, owner: bool = Depends(signed_in), db: Session = Depends(get_db)):
    stmt = (
        select(EvoAssertion, EvoEntity.canonical_name)
        .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
        .where(EvoAssertion.scope == "project", EvoAssertion.status == "validated")
    )
    rows = _matching(db, stmt, query, min(limit, 100))
    return [_node_dict(a, n, {}, {}, owner) for a, n in rows]


@router.get("/memory/stats")
def memory_stats(db: Session = Depends(get_db)):
    summary = _evomind_summary(db)
    by_tier = {
        (t or "wem"): int(c)
        for t, c in db.execute(
            select(EvoAssertion.memory_tier, func.count()).where(EvoAssertion.status == "validated").group_by(EvoAssertion.memory_tier)
        ).all()
    }
    return {
        "engine": "evomind",
        "total": summary["assertions_active"],
        **by_tier,
        "evomind": summary,
    }


@router.get("/memory/nodes")
def list_all_memory_nodes(
    query: str = "", scope: str | None = None, memory_type: str | None = None,
    agent_id: UUID | None = None, limit: int = 100, owner: bool = Depends(signed_in), db: Session = Depends(get_db),
):
    stmt = (
        select(EvoAssertion, EvoEntity.canonical_name)
        .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
        .where(EvoAssertion.status == "validated", EvoAssertion.valid_to.is_(None))
    )
    if scope:
        stmt = stmt.where(EvoAssertion.scope == scope)
    if memory_type:
        stmt = stmt.where(EvoAssertion.memory_tier == memory_type)
    if agent_id:
        stmt = stmt.where(EvoAssertion.agent_id == str(agent_id))
    rows = _matching(db, stmt, query, min(max(limit, 1), 300))
    return [_node_dict(a, n, {}, {}, owner) for a, n in rows]


@router.post("/memory/nodes/{node_id}/expire")
def expire_memory_node(node_id: str, db: Session = Depends(get_db)):
    row = db.get(EvoAssertion, node_id)
    if not row:
        raise HTTPException(status_code=404, detail="EvoMind assertion not found")
    row.status = "revoked"
    row.valid_to = datetime.now(timezone.utc)
    record_audit(db, "evomind.assertion.revoked", "evomind_assertion", row.assertion_id, {"source_id": row.source_id})
    db.commit()
    return {"ok": True, "id": row.assertion_id, "status": "revoked"}


@router.get("/memory/shelves")
def memory_shelves(domain: str = "work", db: Session = Depends(get_db)):
    """The drawers of one part of the memory, with how many lie in each."""
    from agentoodle.evomind import catalogue, pages

    if domain not in catalogue.DOMAINS:
        raise HTTPException(status_code=404, detail="There is no such part of the memory")
    return pages.shelves(db, domain)


@router.get("/memory/entries")
def memory_entries(drawer: str = "", domain: str = "", agent: str = "", ten: str = "", query: str = "", before: datetime | None = None, owner: bool = Depends(signed_in), db: Session = Depends(get_db)):
    from agentoodle.evomind import pages

    return pages.entries(db, drawer=drawer, domain=domain, agent_id=agent, of_the_ten=ten, query=query, before=before, signed_in=owner)


@router.get("/memory/context")
def memory_context(owner: bool = Depends(signed_in), db: Session = Depends(get_db)):
    """All sources there are with their sign of life, and what was understood and connected out of what they brought."""
    from agentoodle.evomind import personal
    from agentoodle.overseer.sensors.personal import CALENDARS
    from agentoodle.perception import connect, register

    links = len(personal.read(CALENDARS, db).get("links") or [])
    out = {"signed_in": owner, "groups": register.GROUPS, "sources": register.listing(db), "calendar_links": links, "reading": register.is_on(db, "connect"), **connect.overview(db), "connected": connect.shown(db, owner)}
    db.commit()
    return out


@router.get("/memory/agents")
def memory_of_agents(agent: str = "", db: Session = Depends(get_db)):
    """The ten memories of every agent: how many of each, and when the last one came."""
    from agentoodle.evomind import pages

    return pages.agents(db, agent)


@router.get("/memory/reads")
def memory_reads(before: datetime | None = None, db: Session = Depends(get_db)):
    """Who read what."""
    from agentoodle.evomind import pages

    return pages.reads(db, before)


@router.get("/memory/connected")
def memory_connected(one: str, other: str = "", owner: bool = Depends(signed_in), db: Session = Depends(get_db)):
    """How two things are connected, with the proof of every link; with one thing only: what changed about it."""
    from agentoodle.cognition import graph

    return graph.connect(db, one, other, for_the_person=owner) if other.strip() else {"changes": graph.changes(db, one)}


@router.get("/memory/changes")
def memory_changes(db: Session = Depends(get_db)):
    """What changed of late, and which nodes were put together as one real thing."""
    from agentoodle.cognition import graph

    return {"changes": graph.changes(db), "merges": graph.merges(db)}


@router.post("/memory/merges/{entity_id}/undo")
def undo_merge(entity_id: UUID, db: Session = Depends(get_db)):
    from agentoodle.cognition import graph
    from agentoodle.cognition.models import Entity

    gone = db.get(Entity, entity_id)
    if gone is None or not graph.split(db, gone):
        raise HTTPException(status_code=404, detail="These two are not put together")
    record_audit(db, "memory.merge.undone", "entity", str(entity_id), {"name": gone.name})
    db.commit()
    return {"ok": True}


@router.get("/memory/nodes/{node_id}/trace")
def trace_memory(node_id: str, owner: bool = Depends(signed_in), db: Session = Depends(get_db)):
    """Where it came from and all that happened to it since."""
    from agentoodle.evomind import lifecycle

    row = db.get(EvoAssertion, node_id)
    if not row:
        raise HTTPException(status_code=404, detail="Memory not found")
    if row.privacy in STRICT_CLASSES and not owner:
        raise HTTPException(status_code=401, detail="Private: owner sign-in required")
    return lifecycle.trace(db, row)


@router.post("/memory/nodes/{node_id}/restore")
def restore_memory(node_id: str, db: Session = Depends(get_db)):
    """Brought back, whatever took it out of use."""
    from agentoodle.evomind import lifecycle

    row = db.get(EvoAssertion, node_id)
    if not row:
        raise HTTPException(status_code=404, detail="Memory not found")
    changed = lifecycle.restore(db, row)
    record_audit(db, "memory.node.restored", "memory_node", node_id, {"changed": changed})
    db.commit()
    return {"ok": True, "id": node_id, "changed": changed}


@router.get("/memory/health")
def memory_health(db: Session = Depends(get_db)):
    from agentoodle.evomind import lifecycle
    from agentoodle.models import PlatformSetting

    kept = db.get(PlatformSetting, lifecycle.HEALTH)
    return {"now": lifecycle.numbers(db), "days": (kept.value or {}).get("days", {}) if kept else {}}


@router.get("/memory/questions")
def memory_questions(db: Session = Depends(get_db)):
    """What contradicts and only the person can say."""
    from agentoodle.evomind import lifecycle

    return lifecycle.open_questions(db)


class Verdict(BaseModel):
    right: str | None = None                       # the id of the one that is right; none: both are, each in its own case


@router.post("/memory/questions/{question_id}")
def answer_memory_question(question_id: str, body: Verdict, db: Session = Depends(get_db)):
    from agentoodle.evomind import lifecycle
    from agentoodle.evomind.storage import EvoContradiction

    c = db.get(EvoContradiction, question_id)
    if c is None or body.right not in (None, c.assertion_a_id, c.assertion_b_id):
        raise HTTPException(status_code=404, detail="No such question")
    lifecycle.settle(db, c, body.right, "owner")
    db.commit()
    return {"ok": True}


@router.delete("/memory/nodes/{node_id}")
def delete_memory_node(node_id: str, db: Session = Depends(get_db)):
    """Taken out for good, with its ties: what the person deletes is not kept as "revoked"."""
    row = db.get(EvoAssertion, node_id)
    if not row:
        raise HTTPException(status_code=404, detail="Memory not found")
    record_audit(db, "memory.node.deleted", "memory_node", node_id, {"label": row.label, "agent_id": row.agent_id})
    remove(db, [node_id])
    db.commit()
    return {"ok": True, "id": node_id, "status": "deleted"}


@router.delete("/memory/edges/{edge_id}")
def delete_memory_edge(edge_id: str, db: Session = Depends(get_db)):
    edge = db.get(EvoEdge, edge_id)
    if not edge:
        raise HTTPException(status_code=404, detail="Memory edge not found")
    record_audit(db, "memory.edge.deleted", "memory_edge", edge_id, {"relationship": edge.relationship})
    db.delete(edge)
    db.commit()
    return {"ok": True, "id": edge_id, "status": "deleted"}


@router.get("/memory/explorer")
def memory_explorer(
    query: str = "", scope: str | None = None, memory_type: str | None = None,
    agent_id: UUID | None = None, task_id: UUID | None = None, limit: int = 150,
    owner: bool = Depends(signed_in), db: Session = Depends(get_db),
):
    """EvoMind-only memory explorer: WEM assertions, CDM decision patches, work graph, and edges."""
    ensure_schema(db.get_bind())
    out_nodes: list[dict] = []
    edges_out: list[dict] = []
    agents: dict[str, Agent] = {}
    tasks: dict[str, Task] = {}

    if memory_type in {None, "", "wem", "work", "app"}:
        stmt = (
            select(EvoAssertion, EvoEntity.canonical_name)
            .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
            .where(EvoAssertion.cell_id == "default", EvoAssertion.status == "validated", EvoAssertion.valid_to.is_(None))
        )
        if scope == "owner_private":
            stmt = stmt.where(EvoAssertion.scope == "owner_private")
        elif scope == "project":
            stmt = stmt.where(EvoAssertion.scope == "project")
        elif scope == "agent_private":
            stmt = stmt.where(EvoAssertion.scope == "agent_private")
        elif scope == "collective":
            stmt = stmt.where(EvoAssertion.scope == "collective")
        elif scope == "app":
            stmt = stmt.where(EvoAssertion.namespace != "general")
        elif scope == "evomind":
            stmt = stmt.where(EvoAssertion.scope == "owner_private", ~EvoAssertion.source_id.like("work_graph:%"))
        if memory_type in {"wem", "work", "app"}:
            stmt = stmt.where(EvoAssertion.memory_tier == memory_type)
        if agent_id:
            stmt = stmt.where(EvoAssertion.agent_id == str(agent_id))
        if task_id:
            stmt = stmt.where(EvoAssertion.task_id == str(task_id))
        rows = _matching(db, stmt, query, min(max(limit, 1), 300))
        ids = {a.assertion_id for a, _ in rows}
        if ids:
            edges = list(db.scalars(select(EvoEdge).where(EvoEdge.source_id.in_(ids), EvoEdge.target_id.in_(ids))))
            edges_out = [{"id": e.edge_id, "from": e.source_id, "to": e.target_id, "relationship": e.relationship} for e in edges]
        a_uuids = []
        for a, _ in rows:
            if a.agent_id:
                try:
                    a_uuids.append(UUID(str(a.agent_id)))
                except ValueError:
                    pass
        t_uuids = []
        for a, _ in rows:
            if a.task_id:
                try:
                    t_uuids.append(UUID(str(a.task_id)))
                except ValueError:
                    pass
        if a_uuids:
            agents = {str(x.id): x for x in db.scalars(select(Agent).where(Agent.id.in_(set(a_uuids))))}
        if t_uuids:
            tasks = {str(x.id): x for x in db.scalars(select(Task).where(Task.id.in_(set(t_uuids))))}
        for a, n in rows:
            out_nodes.append(_node_dict(a, n, agents, tasks, owner))

    if not agent_id and not task_id and memory_type in {None, "", "cdm"} and scope in {None, "", "evomind", "agent_private", "collective"}:
        pstmt = select(EvoDecisionPatch).where(EvoDecisionPatch.cell_id == "default", EvoDecisionPatch.status.in_(["candidate", "shadow", "validated", "quarantined"]))
        if query.strip():
            pat = f"%{query.strip()}%"
            pstmt = pstmt.where(or_(EvoDecisionPatch.situation.ilike(pat), EvoDecisionPatch.intervention.ilike(pat), EvoDecisionPatch.scope_key.ilike(pat)))
        for p in db.scalars(pstmt.order_by(EvoDecisionPatch.recorded_at.desc()).limit(30)).all():
            out_nodes.append({
                "id": p.patch_id,
                "label": f"Patch: {p.scope_key} ({p.os_family})",
                "kind": "patch",
                "memory_type": "cdm",
                "memory_type_label": _TYPE_LABELS["cdm"],
                "scope": p.scope,
                "agent": {"id": "evomind-cdm", "name": "EvoMind CDM", "role": "Causal decision patches"},
                "visibility": f"{p.status} · {p.blast_radius} ({p.success_count}✓ / {p.fail_count}✗)",
                "namespace": p.scope_key,
                "job": None,
                "preview": f"Situation: {p.situation}\nIntervention: {p.intervention}"[:600],
                "content": {"situation": p.situation, "intervention": p.intervention, "os_family": p.os_family, "status": p.status, "success_count": p.success_count, "fail_count": p.fail_count},
                "source": p.source_id,
                "confidence": p.confidence,
                "created_at": p.recorded_at,
                "expires_at": None,
            })

    counts: dict[str, int] = {}
    for n in out_nodes:
        mt = n["memory_type"]
        counts[mt] = counts.get(mt, 0) + 1
    return {
        "nodes": out_nodes,
        "edges": edges_out,
        "counts": counts,
        "evomind": _evomind_summary(db),
        "agents": sorted({(a.name, str(a.id)) for a in agents.values()}),
        "jobs": [{"id": k, "prompt": t.prompt[:120]} for k, t in tasks.items()],
    }
