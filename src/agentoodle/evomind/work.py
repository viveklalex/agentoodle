"""EvoMind-native work graph, shared facts, namespace permissions, edge links, and lifecycle helpers.

Single authoritative engine replacing legacy `memory/service.py`, `memory/work_graph.py`,
`memory/manager.py`, `memory/warm.py`, and `memory/access.py`.
"""
from __future__ import annotations

import json
import re
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from agentoodle.evomind.contracts import EvoEvent, Scope, TaintLevel, new_id, utcnow
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoEdge,
    EvoEntity,
    EvoEvidence,
    EvoNamespace,
    EvoNamespacePermission,
    emit_event,
    ensure_schema,
)
from agentoodle.evomind.utils import scrub_secrets

WORK_KINDS = ("finding", "decision", "artifact", "result", "dataset", "note", "file")
PLAYBOOK_KIND = "playbook"
_STOP = frozenset(
    """a an and are as at be been but by can could did do does for from had has have he her his how i if in into is it its
    me my of on or our please she so tell than that the their them then there these they this to was we were what when where which
    who why will with would you your yours about again also any just like make more most much need now only over same some such
    want what's whats give show find get let know think ask asked before previous previously remember current currently""".split()
)


def keywords(text: str, limit: int = 8) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9][a-z0-9+#._-]{2,}", (text or "").lower()) if w not in _STOP]
    return sorted(dict.fromkeys(words), key=len, reverse=True)[:limit]


def warm_begin(*, after_a_job: bool = False) -> None:  # noqa: ARG001
    """Ensure EvoMind schema is initialized on worker boot."""
    try:
        ensure_schema()
    except Exception:
        pass


def _get_or_create_entity(
    db: Session,
    *,
    name: str,
    entity_type: str = "note",
    scope: Scope = "project",
    cell_id: str = "default",
) -> EvoEntity:
    clean_name = scrub_secrets(str(name or "untitled")).strip()[:200] or "untitled"
    clean_type = str(entity_type or "note").strip().lower()[:64] or "note"
    ent = db.scalar(
        select(EvoEntity).where(
            EvoEntity.cell_id == cell_id,
            EvoEntity.scope == scope,
            EvoEntity.entity_type == clean_type,
            EvoEntity.canonical_name == clean_name,
        )
    )
    if ent is not None:
        return ent
    ent = EvoEntity(
        entity_id=new_id(),
        cell_id=cell_id,
        scope=scope,
        entity_type=clean_type,
        canonical_name=clean_name,
        aliases_json=[],
        attributes_json={},
    )
    db.add(ent)
    db.flush()
    return ent


def _scrub_obj(val: Any, *, max_str: int = 4000, depth: int = 0) -> Any:
    if depth > 6:
        return scrub_secrets(str(val))[:max_str]
    if isinstance(val, str):
        return scrub_secrets(val)[:max_str]
    if isinstance(val, dict):
        return {str(k)[:120]: _scrub_obj(v, max_str=max_str, depth=depth + 1) for k, v in list(val.items())[:80]}
    if isinstance(val, list):
        return [_scrub_obj(v, max_str=max_str, depth=depth + 1) for v in val[:80]]
    return val


def link_edge(
    db: Session,
    source_id: str,
    target_id: str,
    relationship: str,
    metadata: dict[str, Any] | None = None,
    *,
    cell_id: str = "default",
) -> EvoEdge | None:
    if not source_id or not target_id or source_id == target_id:
        return None
    rel = str(relationship or "related_to")[:100]
    existing = db.scalar(
        select(EvoEdge).where(
            EvoEdge.cell_id == cell_id,
            EvoEdge.source_id == source_id,
            EvoEdge.target_id == target_id,
            EvoEdge.relationship == rel,
        ).limit(1)
    )
    if existing is not None:
        return existing
    edge = EvoEdge(
        edge_id=new_id(),
        cell_id=cell_id,
        source_id=source_id,
        target_id=target_id,
        relationship=rel,
        metadata_json=dict(metadata or {}),
    )
    db.add(edge)
    db.flush()
    return edge


def _job_anchor(db: Session, task: Any, *, cell_id: str = "default") -> EvoAssertion:
    tid = str(task.id)
    existing = db.scalar(
        select(EvoAssertion).where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.task_id == tid,
            EvoAssertion.kind == "job",
            EvoAssertion.scope == "project",
        ).limit(1)
    )
    if existing is not None:
        return existing
    label = f"Job: {str(getattr(task, 'prompt', '') or '')[:190]}"
    ent = _get_or_create_entity(db, name=label, entity_type="job", scope="project", cell_id=cell_id)
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=f"work_graph:job:{tid}",
        source_kind="work_graph:job",
        verifier="api_receipt",
        reliability=1.0,
        taint="internal",
        summary=label[:240],
    )
    db.add(ev)
    db.flush()
    anchor = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope="project",
        taint="internal",
        entity_id=ent.entity_id,
        predicate="work:job",
        value_json={"prompt": scrub_secrets(str(getattr(task, "prompt", "") or ""))[:2000]},
        source_id=f"work_graph:job:{tid}",
        evidence_ids_json=[ev.evidence_id],
        confidence=1.0,
        version=1,
        status="validated",
        task_id=tid,
        namespace="general",
        kind="job",
        memory_tier="work",
        metadata_json={"source": "work_graph", "label": label},
    )
    db.add(anchor)
    db.flush()
    return anchor


def record_work(
    db: Session,
    agent: Any,
    task: Any | None,
    title: str,
    summary: str,
    kind: str = "finding",
    data: dict[str, Any] | None = None,
    related_to: list[str] | None = None,
    source: str = "agent_tool",
    *,
    cell_id: str = "default",
) -> EvoAssertion:
    """Write a work finding/result/decision directly into EvoMind WEM with optional `part_of` & `builds_on` edges."""
    clean_kind = kind if kind in WORK_KINDS else "note"
    label = scrub_secrets(str(title or "Untitled work")).strip()[:200] or "Untitled work"
    aid = str(agent.id) if agent is not None and getattr(agent, "id", None) is not None else None
    aname = str(getattr(agent, "name", "") or "Agentoodle")
    tid = str(task.id) if task is not None and getattr(task, "id", None) is not None else None
    ent = _get_or_create_entity(db, name=label, entity_type=clean_kind, scope="project", cell_id=cell_id)
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=f"work_graph:{source}",
        source_kind=f"work_graph:{clean_kind}",
        verifier="api_receipt",
        reliability=0.9,
        taint="internal",
        summary=label[:240],
    )
    db.add(ev)
    db.flush()
    row = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope="project",
        taint="internal",
        entity_id=ent.entity_id,
        predicate=f"work:{clean_kind}",
        value_json={"summary": scrub_secrets(str(summary or ""))[:4000], "data": _scrub_obj(data or {})},
        source_id=f"work_graph:{new_id()[:12]}",
        evidence_ids_json=[ev.evidence_id],
        confidence=0.9,
        version=1,
        status="validated",
        agent_id=aid,
        task_id=tid,
        namespace="general",
        kind=clean_kind,
        memory_tier="work",
        metadata_json={"source": source, "agent_name": aname, "label": label},
    )
    db.add(row)
    db.flush()
    if task is not None:
        anchor = _job_anchor(db, task, cell_id=cell_id)
        link_edge(db, row.assertion_id, anchor.assertion_id, "part_of", {"agent": aname}, cell_id=cell_id)
    for raw in related_to or []:
        tgt = db.get(EvoAssertion, str(raw))
        if tgt is not None and tgt.scope in {"project", "collective"}:
            link_edge(db, row.assertion_id, tgt.assertion_id, "builds_on", {"agent": aname}, cell_id=cell_id)
    emit_event(
        db,
        EvoEvent(
            event_type="work.recorded",
            cell_id=cell_id,
            scope="project",
            agent_id=aid or "",
            task_id=tid or "",
            refs={"assertion_id": row.assertion_id, "entity_id": ent.entity_id},
            payload={"kind": clean_kind, "label": label},
        ),
    )
    return row


def done(used: list[dict[str, Any]] | Any) -> str:
    """Short human-readable summary of tools invoked during a job (compatible with loop result metadata)."""
    if not isinstance(used, list) or not used:
        return "nothing: no tool was used, this is only what was written"
    names = [str(u.get("name") or "") for u in used if isinstance(u, dict) and u.get("name")]
    uniq = list(dict.fromkeys(names))
    return f"{len(used)} tool call(s): {', '.join(uniq[:8])}" if uniq else f"{len(used)} tool call(s)"


def _format_row(a: EvoAssertion, ent_name: str, full: bool = False) -> dict[str, Any]:
    val = a.value_json if isinstance(a.value_json, dict) else {"text": str(a.value_json or "")}
    text = str(val.get("summary") or val.get("fact") or val.get("value") or val.get("text") or val.get("prompt") or "")
    meta = a.metadata_json or {}
    return {
        "id": a.assertion_id,
        "title": meta.get("label") or ent_name,
        "kind": a.kind,
        "summary": text if full else text[:500],
        "scope": a.scope,
        "taint": a.taint,
        "confidence": a.confidence,
        "agent_name": meta.get("agent_name"),
        "task_id": a.task_id,
        "created_at": a.recorded_at.isoformat() if a.recorded_at else None,
        **({"data": val.get("data")} if full and val.get("data") else {}),
    }


def search_work(
    db: Session,
    query: str,
    limit: int = 8,
    task_id: Any = None,  # noqa: ARG001
    agent: Any = None,
    start: int = 0,
    everything: bool = False,
    *,
    cell_id: str = "default",
) -> list[dict[str, Any]]:
    """Lexical search over EvoMind work & shared assertions."""
    lim = min(max(int(limit or 8), 1), 30)
    off = max(0, int(start or 0))
    now_dt = utcnow()
    stmt = (
        select(EvoAssertion, EvoEntity.canonical_name)
        .join(EvoEntity, EvoEntity.entity_id == EvoAssertion.entity_id)
        .where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.status == "validated",
            or_(EvoAssertion.valid_to.is_(None), EvoAssertion.valid_to > now_dt),
        )
    )
    if not everything:
        allowed = ["project", "collective", "owner_private"]
        stmt = stmt.where(
            or_(
                EvoAssertion.scope.in_(allowed),
                EvoAssertion.agent_id == (str(agent.id) if agent is not None and getattr(agent, "id", None) else "__none__"),
            )
        )
    kws = keywords(query, limit=6)
    if kws:
        clauses = [
            or_(
                EvoEntity.canonical_name.ilike(f"%{kw}%"),
                EvoAssertion.predicate.ilike(f"%{kw}%"),
                cast(EvoAssertion.value_json, String).ilike(f"%{kw}%"),
            )
            for kw in kws
        ]
        stmt = stmt.where(or_(*clauses))
    rows = db.execute(stmt.order_by(EvoAssertion.recorded_at.desc()).offset(off).limit(lim)).all()
    return [_format_row(a, name) for a, name in rows]


def open_memory(
    db: Session,
    memory_id: str,
    agent: Any = None,  # noqa: ARG001
    task_id: Any = None,  # noqa: ARG001
) -> dict[str, Any]:
    row = db.get(EvoAssertion, str(memory_id))
    if row is None or row.status == "revoked":
        return {"ok": False, "error": f"No active memory with id {memory_id}."}
    ent = db.get(EvoEntity, row.entity_id)
    return {"ok": True, **_format_row(row, ent.canonical_name if ent else "memory", full=True)}


def change_memory(
    db: Session,
    memory_id: str,
    agent: Any,  # noqa: ARG001
    task_id: Any,  # noqa: ARG001
    title: str = "",
    summary: str = "",
    forget: bool = False,
    why: str = "",
) -> dict[str, Any]:
    row = db.get(EvoAssertion, str(memory_id))
    if row is None:
        return {"ok": False, "error": f"No memory with id {memory_id}."}
    now_dt = utcnow()
    if forget:
        row.status = "revoked"
        row.valid_to = now_dt
        row.metadata_json = {**(row.metadata_json or {}), "revoked_why": why[:200]}
        db.flush()
        return {"ok": True, "id": row.assertion_id, "status": "revoked"}
    new_val = dict(row.value_json) if isinstance(row.value_json, dict) else {"summary": str(row.value_json or "")}
    if summary.strip():
        new_val["summary"] = scrub_secrets(summary.strip())[:4000]
    row.value_json = new_val
    row.recorded_at = now_dt
    row.version = int(row.version or 1) + 1
    if title.strip():
        row.metadata_json = {**(row.metadata_json or {}), "label": scrub_secrets(title.strip())[:200]}
    db.flush()
    return {"ok": True, "id": row.assertion_id, "version": row.version}


def remember_shared(
    db: Session,
    label: str,
    content: dict[str, Any],
    node_type: str = "fact",
    memory_type: str = "wem",
    days: int | None = None,
    provenance: dict[str, Any] | None = None,
    *,
    cell_id: str = "default",
) -> EvoAssertion:
    """Upsert a shared EvoMind assertion (used for playbooks, profile facts, etc.)."""
    clean_label = scrub_secrets(str(label or "note")).strip()[:200] or "note"
    ent = _get_or_create_entity(db, name=clean_label, entity_type=node_type, scope="project", cell_id=cell_id)
    now_dt = utcnow()
    expires = now_dt + timedelta(days=days) if days else None
    existing = db.scalar(
        select(EvoAssertion).where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.entity_id == ent.entity_id,
            EvoAssertion.kind == node_type[:64],
            EvoAssertion.status == "validated",
        ).limit(1)
    )
    clean_val = _scrub_obj(content, max_str=6000)
    if existing is not None:
        existing.value_json = clean_val
        existing.valid_to = expires
        existing.recorded_at = now_dt
        existing.version = int(existing.version or 1) + 1
        existing.metadata_json = {**(existing.metadata_json or {}), "label": clean_label, **(provenance or {})}
        db.flush()
        return existing
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=str((provenance or {}).get("source") or f"shared:{node_type}"),
        source_kind=f"shared:{node_type}",
        verifier="api_receipt",
        reliability=0.95,
        taint="internal",
        summary=clean_label[:240],
    )
    db.add(ev)
    db.flush()
    row = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope="project",
        taint="internal",
        entity_id=ent.entity_id,
        predicate=f"{memory_type}:{node_type}"[:120],
        value_json=clean_val,
        source_id=str((provenance or {}).get("source") or f"shared:{node_type}")[:160],
        evidence_ids_json=[ev.evidence_id],
        confidence=1.0,
        version=1,
        status="validated",
        namespace="general",
        kind=node_type[:64],
        memory_tier=memory_type[:24],
        valid_from=now_dt,
        valid_to=expires,
        metadata_json={"label": clean_label, **(provenance or {})},
    )
    db.add(row)
    db.flush()
    return row


def create_assertion_node(
    db: Session,
    agent_id: UUID | None,
    payload: Any,
    scope: str = "private",
    provenance: dict[str, Any] | None = None,
    *,
    cell_id: str = "default",
) -> dict[str, Any]:
    """Create an EvoMind assertion backing the `/agents/{id}/memory` and `/memory/shared` APIs."""
    evo_scope: Scope = "project" if scope == "shared" else "agent_private"
    label = scrub_secrets(str(getattr(payload, "label", "") or "memory")).strip()[:200] or "memory"
    kind = str(getattr(payload, "node_type", "") or "note")[:64]
    mt = "work" if scope == "shared" else str(getattr(payload, "memory_type", "") or "wem")[:24]
    ent = _get_or_create_entity(db, name=label, entity_type=kind, scope=evo_scope, cell_id=cell_id)
    ev = EvoEvidence(
        evidence_id=new_id(),
        cell_id=cell_id,
        source_id=str((provenance or {}).get("source") or "api"),
        source_kind="api",
        verifier="api_receipt",
        reliability=float(getattr(payload, "confidence", 0.8) or 0.8),
        taint="internal",
        summary=label[:240],
    )
    db.add(ev)
    db.flush()
    row = EvoAssertion(
        assertion_id=new_id(),
        cell_id=cell_id,
        scope=evo_scope,
        taint="internal",
        entity_id=ent.entity_id,
        predicate=f"{mt}:{kind}"[:120],
        value_json=_scrub_obj(getattr(payload, "content", {}) or {}),
        source_id=str((provenance or {}).get("source") or "api")[:160],
        evidence_ids_json=[ev.evidence_id],
        confidence=max(0.0, min(1.0, float(getattr(payload, "confidence", 0.8) or 0.8))),
        version=1,
        status="validated",
        agent_id=str(agent_id) if agent_id else None,
        task_id=str(payload.task_id) if getattr(payload, "task_id", None) else None,
        namespace="general",
        kind=kind,
        memory_tier=mt,
        valid_to=getattr(payload, "expires_at", None),
        metadata_json={"label": label, **(provenance or {})},
    )
    db.add(row)
    db.commit()
    return {
        "id": row.assertion_id,
        "agent_id": row.agent_id,
        "task_id": row.task_id,
        "scope": scope,
        "memory_type": mt,
        "node_type": kind,
        "label": label,
        "content": row.value_json or {},
        "provenance": row.metadata_json or {},
        "confidence": row.confidence,
        "created_at": row.created_at,
        "expires_at": row.valid_to,
    }


def traverse_graph(db: Session, start_id: str, depth: int = 2) -> dict[str, Any]:
    depth = max(1, min(depth, 5))
    start = db.get(EvoAssertion, str(start_id))
    if start is None:
        return {"nodes": [], "edges": []}
    seen = {start.assertion_id}
    edges_out: list[dict[str, Any]] = []
    q = deque([(start.assertion_id, 0)])
    while q:
        cur, d = q.popleft()
        if d >= depth:
            continue
        for e in db.scalars(select(EvoEdge).where(or_(EvoEdge.source_id == cur, EvoEdge.target_id == cur))):
            edges_out.append({"id": e.edge_id, "from": e.source_id, "to": e.target_id, "relationship": e.relationship})
            nxt = e.target_id if e.source_id == cur else e.source_id
            if nxt not in seen:
                seen.add(nxt)
                q.append((nxt, d + 1))
    nodes = list(db.scalars(select(EvoAssertion).where(EvoAssertion.assertion_id.in_(seen))))
    ents = {e.entity_id: e.canonical_name for e in db.scalars(select(EvoEntity).where(EvoEntity.entity_id.in_([n.entity_id for n in nodes])))} if nodes else {}
    return {
        "nodes": [_format_row(n, ents.get(n.entity_id, "memory")) for n in nodes],
        "edges": edges_out,
    }


def ensure_namespace(
    db: Session,
    name: str,
    *,
    kind: str = "integration",
    connection_id: Any = None,
    description: str = "",
    cell_id: str = "default",
) -> EvoNamespace:
    existing = db.get(EvoNamespace, name)
    if existing is not None:
        return existing
    ns = EvoNamespace(
        name=name,
        cell_id=cell_id,
        kind=kind,
        connection_id=str(connection_id) if connection_id else None,
        description=description,
    )
    db.add(ns)
    db.flush()
    return ns


def purge_expired(db: Session, *, cell_id: str = "default") -> int:
    """Run EvoMind consolidation sweep (expires stale assertions/patches & archives cold rows)."""
    from agentoodle.evomind import consolidate

    ensure_schema(db.get_bind())
    res = consolidate.run_consolidation(db, cell_id=cell_id)
    return int(res.get("expired_assertions") or 0) + int(res.get("expired_patches") or 0)


def version_of(db: Session):
    """Cheap fingerprint column expression for `listed()` over EvoMind assertions."""
    return func.coalesce(cast(EvoAssertion.recorded_at, String), "")
