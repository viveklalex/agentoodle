"""Knowledge & query engine: sources, datasets, ontology graph, and questions answered with evidence."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import PlatformSession, get_db
from agentoodle.knowledge import semantics, service
from agentoodle.knowledge.connectors import category_of, run_sql, DuckStore
from agentoodle.knowledge.planner import engine, serialize
from agentoodle.models import (ConceptMapping, DatasetRelationship, KnowledgeDataset, KnowledgeQuery, KnowledgeSource, OntologyConcept,
                               RetrievalChunk)
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"], dependencies=[Depends(require_api_key)])


def _source(s: KnowledgeSource, db: Session) -> dict[str, Any]:
    datasets = list(db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.source_id == s.id)))
    return {"id": str(s.id), "name": s.name, "kind": s.kind, "path": (s.config or {}).get("path"),
            "reused_from": (s.config or {}).get("reused_from"), "status": s.status, "error": s.error,
            "stats": s.stats or {}, "last_scan_at": s.last_scan_at,
            "tables": sum(1 for d in datasets if d.kind in {"table", "db_table"}), "documents": sum(1 for d in datasets if d.kind == "document"),
            "files": sum(1 for d in datasets if d.kind == "file")}


def _dataset(d: KnowledgeDataset, full: bool = False) -> dict[str, Any]:
    out = {"id": str(d.id), "source_id": str(d.source_id), "kind": d.kind, "name": d.name, "path": d.path, "sheet": d.sheet,
           "format": d.format, "size_bytes": d.size_bytes, "row_count": d.row_count, "entity": d.entity,
           "summary": d.summary, "status": d.status, "error": d.error, "updated_at": d.updated_at,
           "category": category_of(d.kind, d.format), "meta": d.meta or {},
           "columns": [{k: c.get(k) for k in ("name", "type", "semantic")} for c in d.columns or []]}
    if full:
        out["columns"] = d.columns or []
    return out


@router.get("/sources")
def list_sources(db: Session = Depends(get_db)):
    service.ensure_default_sources(db)
    return {"sources": [_source(s, db) for s in db.scalars(select(KnowledgeSource).order_by(KnowledgeSource.created_at))],
            "available_connectors": list(service.CONNECTORS), "planned_connectors": service.PLANNED_CONNECTORS}


class SourceIn(BaseModel):
    name: str
    path: str
    kind: str = "local_folder"
    scan: bool = True


@router.post("/sources", status_code=201)
def add_source(payload: SourceIn, db: Session = Depends(get_db)):
    try:
        source = service.add_source(db, payload.name.strip(), payload.path.strip(), payload.kind)
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    if payload.scan:
        service.scan(db, source)
    return _source(db.get(KnowledgeSource, source.id), db)


@router.post("/sources/{source_id}/scan")
def scan_source(source_id: UUID, db: Session = Depends(get_db)):
    source = db.get(KnowledgeSource, source_id)
    if not source:
        raise HTTPException(404, "Source not found")
    stats = service.scan(db, source)
    return {**_source(db.get(KnowledgeSource, source_id), db), "scan": stats}


@router.delete("/sources/{source_id}")
def delete_source(source_id: UUID, db: Session = Depends(get_db)):
    source = db.get(KnowledgeSource, source_id)
    if not source:
        raise HTTPException(404, "Source not found")
    store = DuckStore()
    for ds in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.source_id == source_id, KnowledgeDataset.kind == "table")):
        store.drop(ds.name)
    db.delete(source)
    db.commit()
    service.rebuild_ontology(db, store)
    return {"ok": True}


@router.get("/datasets")
def list_datasets(db: Session = Depends(get_db)):
    return [_dataset(d) for d in db.scalars(select(KnowledgeDataset).order_by(KnowledgeDataset.kind, KnowledgeDataset.name))]


@router.get("/datasets/{dataset_id}")
def dataset_detail(dataset_id: UUID, db: Session = Depends(get_db)):
    d = db.get(KnowledgeDataset, dataset_id)
    if not d:
        raise HTTPException(404, "Dataset not found")
    out = _dataset(d, full=True)
    concepts = {c.id: c.name for c in db.scalars(select(OntologyConcept))}
    out["concepts"] = [{"concept": concepts.get(m.concept_id), "column": m.column, "confidence": m.confidence, "method": m.method}
                       for m in db.scalars(select(ConceptMapping).where(ConceptMapping.dataset_id == d.id))]
    if d.kind == "table" and d.status == "ready":
        try:
            out["preview"] = run_sql(DuckStore(), f'SELECT * FROM "{d.name}"', 20)
        except Exception as exc:  # noqa: BLE001
            out["preview_error"] = str(exc)[:300]
    else:
        out["chunks"] = [{"ordinal": c.ordinal, "text": c.text[:600], "pointer": c.pointer}
                         for c in db.scalars(select(RetrievalChunk).where(RetrievalChunk.dataset_id == d.id).order_by(RetrievalChunk.ordinal).limit(20))]
    return out


@router.get("/ontology")
def ontology_graph(db: Session = Depends(get_db)):
    return service.graph(db)


class ConceptIn(BaseModel):
    name: str
    kind: str = "attribute"
    description: str = ""
    synonyms: list[str] = []


@router.post("/concepts", status_code=201)
def add_concept(payload: ConceptIn, db: Session = Depends(get_db)):
    """User-defined concept / synonyms (kept across rescans) — e.g. 'Sales' with synonyms turnover, bookings."""
    row = db.scalar(select(OntologyConcept).where(OntologyConcept.name == payload.name.strip()))
    if row is None:
        row = OntologyConcept(name=payload.name.strip()[:140], kind=payload.kind, description=payload.description,
                              synonyms=payload.synonyms, origin="user")
        db.add(row)
    else:
        row.origin, row.description = "user", payload.description or row.description
        if row.kind == "hidden":  # re-adding a removed concept restores it
            row.kind = payload.kind
        row.synonyms = sorted(set(row.synonyms or []) | set(payload.synonyms))
    db.commit()
    service.rebuild_ontology(db)
    return {"ok": True, "id": str(row.id)}


class AskIn(BaseModel):
    question: str


def prepare(db: Session) -> None:
    """First use: register reusable folders and scan anything never scanned."""
    service.ensure_default_sources(db)
    for source in list(db.scalars(select(KnowledgeSource).where(KnowledgeSource.status.in_(["new", "error"]), KnowledgeSource.kind != semantics.KIND))):
        service.scan(db, source)
    semantics.sync(db)


@router.post("/ask")
async def ask(payload: AskIn, db: Session = Depends(get_db)):
    if not payload.question.strip():
        raise HTTPException(400, "Ask a question")
    import asyncio

    await asyncio.to_thread(_prepare_in_thread)
    return serialize(await engine.ask(db, payload.question.strip()))


def _prepare_in_thread() -> None:
    with PlatformSession() as db:
        prepare(db)


@router.get("/queries")
def list_queries(limit: int = 50, db: Session = Depends(get_db)):
    rows = db.scalars(select(KnowledgeQuery).order_by(KnowledgeQuery.created_at.desc()).limit(min(max(limit, 1), 200)))
    return [serialize(q) for q in rows]


@router.get("/queries/{query_id}")
def get_query(query_id: UUID, db: Session = Depends(get_db)):
    q = db.get(KnowledgeQuery, query_id)
    if not q:
        raise HTTPException(404, "Query not found")
    return serialize(q)


# ============================================================================ Knowledge Layer (browse + edit)
SEMANTIC_TYPES = ["identifier", "time", "money", "measure", "percentage", "dimension", "geo", "email", "url", "text"]
DATA_PLACEHOLDERS = [                 # PostgreSQL and MySQL connect for real (/api/v1/data-sources)
    {"group": "Databases", "items": ["SQL Server", "Oracle", "MongoDB"]},
    {"group": "Data lakes & warehouses", "items": ["Snowflake", "BigQuery", "Databricks", "Redshift", "Delta Lake / S3"]},
    {"group": "File stores & cloud", "items": ["Amazon S3", "Azure Blob", "Google Cloud Storage", "Google Drive", "OneDrive / SharePoint"]},
]


@router.get("/layer")
def knowledge_layer(db: Session = Depends(get_db)):
    """Everything the knowledge layer knows, in one call: sources, every file/table with its category, concepts, joins."""
    service.ensure_default_sources(db)
    sources = [_source(s, db) for s in db.scalars(select(KnowledgeSource).order_by(KnowledgeSource.created_at))]
    items = [_dataset(d) for d in db.scalars(select(KnowledgeDataset).order_by(KnowledgeDataset.name))]
    counts: dict[str, int] = {}
    for item in items:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    return {"sources": sources, "items": items, "counts": counts, "semantic_types": SEMANTIC_TYPES,
            "concepts": _concepts(db), "joins": _joins(db), "placeholders": DATA_PLACEHOLDERS}


def _concepts(db: Session) -> list[dict[str, Any]]:
    names = {d.id: d.name for d in db.scalars(select(KnowledgeDataset))}
    maps: dict[Any, list[dict[str, Any]]] = {}
    for m in db.scalars(select(ConceptMapping)):
        maps.setdefault(m.concept_id, []).append({"dataset_id": str(m.dataset_id), "dataset": names.get(m.dataset_id),
                                                  "column": m.column, "confidence": m.confidence, "method": m.method})
    rows = db.scalars(select(OntologyConcept).where(OntologyConcept.kind != "hidden").order_by(OntologyConcept.name))
    return [{"id": str(c.id), "name": c.name, "kind": c.kind, "description": c.description, "synonyms": c.synonyms or [],
             "origin": c.origin, "mappings": maps.get(c.id, [])} for c in rows]


def _joins(db: Session) -> list[dict[str, Any]]:
    names = {d.id: d.name for d in db.scalars(select(KnowledgeDataset))}
    return [{"id": str(r.id), "left": names.get(r.left_dataset_id), "left_id": str(r.left_dataset_id), "left_column": r.left_column,
             "right": names.get(r.right_dataset_id), "right_id": str(r.right_dataset_id), "right_column": r.right_column,
             "overlap": r.overlap, "confidence": r.confidence, "origin": "user" if r.confidence >= 1.0 and r.overlap >= 1.0 else "auto"}
            for r in db.scalars(select(DatasetRelationship))]


class DatasetEdit(BaseModel):
    description: str | None = None
    tags: list[str] | None = None
    entity: str | None = None


@router.patch("/datasets/{dataset_id}")
def edit_dataset(dataset_id: UUID, payload: DatasetEdit, db: Session = Depends(get_db)):
    d = db.get(KnowledgeDataset, dataset_id)
    if not d:
        raise HTTPException(404, "Dataset not found")
    meta = dict(d.meta or {})
    if payload.description is not None:
        meta["description"] = payload.description.strip()[:4000]
    if payload.tags is not None:
        meta["tags"] = sorted({t.strip()[:40] for t in payload.tags if t.strip()})[:20]
    rebuild = False
    if payload.entity is not None:
        meta["entity"] = payload.entity.strip()[:120] or None
        rebuild = d.kind in {"table", "db_table"}
    d.meta = meta
    db.commit()
    if rebuild:
        service.rebuild_ontology(db)
    return _dataset(db.get(KnowledgeDataset, dataset_id), full=True)


class ColumnEdit(BaseModel):
    semantic: str | None = None      # "" = back to automatic
    concept: str | None = None       # "" = back to automatic
    description: str | None = None
    words: list[str] | None = None   # other words people use for it


@router.patch("/datasets/{dataset_id}/columns/{column}")
def edit_column(dataset_id: UUID, column: str, payload: ColumnEdit, db: Session = Depends(get_db)):
    d = db.get(KnowledgeDataset, dataset_id)
    if not d or d.kind not in {"table", "db_table"}:
        raise HTTPException(404, "Table not found")
    cols = [dict(c) for c in d.columns or []]
    col = next((c for c in cols if c.get("name") == column), None)
    if col is None:
        raise HTTPException(404, f"Column '{column}' not found")
    if payload.semantic is not None:
        if payload.semantic and payload.semantic not in SEMANTIC_TYPES:
            raise HTTPException(400, f"semantic must be one of {', '.join(SEMANTIC_TYPES)}")
        col["semantic_user"] = payload.semantic or None
    if payload.concept is not None:
        col["concept_user"] = payload.concept.strip()[:140] or None
    if payload.description is not None:
        col["description"] = payload.description.strip()[:1000] or None
    if payload.words is not None:
        col["words_user"] = list(dict.fromkeys(w.strip().lower()[:60] for w in payload.words if w.strip()))[:20] or None
    d.columns = [{k: v for k, v in c.items() if v is not None} for c in cols]
    db.commit()
    service.rebuild_ontology(db)
    return _dataset(db.get(KnowledgeDataset, dataset_id), full=True)


class JoinIn(BaseModel):
    left_column: str
    right_dataset_id: UUID
    right_column: str


@router.post("/datasets/{dataset_id}/joins", status_code=201)
def add_join(dataset_id: UUID, payload: JoinIn, db: Session = Depends(get_db)):
    left, right = db.get(KnowledgeDataset, dataset_id), db.get(KnowledgeDataset, payload.right_dataset_id)
    if not left or not right or left.kind != right.kind or left.kind not in {"table", "db_table"}:
        raise HTTPException(404, "Both sides of a join must be tables")
    for table, col in ((left, payload.left_column), (right, payload.right_column)):
        if col not in {c.get("name") for c in table.columns or []}:
            raise HTTPException(400, f"{table.name} has no column '{col}'")
    meta = dict(left.meta or {})
    joins = [j for j in meta.get("joins", []) if not (j["right"] == right.name and j["left_column"] == payload.left_column)]
    joins.append({"left_column": payload.left_column, "right": right.name, "right_column": payload.right_column})
    meta["joins"] = joins
    meta["hidden_joins"] = [h for h in meta.get("hidden_joins", []) if h != [left.name, payload.left_column, right.name, payload.right_column]]
    left.meta = meta
    db.commit()
    service.rebuild_ontology(db)
    return {"ok": True, "joins": _joins(db)}


@router.delete("/joins/{join_id}")
def remove_join(join_id: UUID, db: Session = Depends(get_db)):
    r = db.get(DatasetRelationship, join_id)
    if not r:
        raise HTTPException(404, "Join not found")
    left, right = db.get(KnowledgeDataset, r.left_dataset_id), db.get(KnowledgeDataset, r.right_dataset_id)
    meta = dict(left.meta or {})
    meta["joins"] = [j for j in meta.get("joins", []) if not (j["right"] == right.name and j["left_column"] == r.left_column)]
    hidden = [list(h) for h in meta.get("hidden_joins", [])]
    hidden.append([left.name, r.left_column, right.name, r.right_column])
    meta["hidden_joins"] = hidden
    left.meta = meta
    db.commit()
    service.rebuild_ontology(db)
    return {"ok": True, "joins": _joins(db)}


class ConceptEdit(BaseModel):
    name: str | None = None
    kind: str | None = None
    description: str | None = None
    synonyms: list[str] | None = None


@router.patch("/concepts/{concept_id}")
def edit_concept(concept_id: UUID, payload: ConceptEdit, db: Session = Depends(get_db)):
    c = db.get(OntologyConcept, concept_id)
    if not c:
        raise HTTPException(404, "Concept not found")
    synonyms = set(c.synonyms or [])
    if payload.name and payload.name.strip() != c.name:
        new = payload.name.strip()[:140]
        if db.scalar(select(OntologyConcept).where(OntologyConcept.name == new, OntologyConcept.id != c.id)):
            raise HTTPException(409, f"A concept named '{new}' already exists")
        synonyms.add(c.name)  # keeps matching questions and future scans that use the old name
        c.name = new
    if payload.synonyms is not None:
        synonyms = {s.strip()[:80] for s in payload.synonyms if s.strip()} | ({n for n in synonyms if n != c.name} if payload.name else set())
    if payload.kind:
        c.kind = payload.kind[:24]
    if payload.description is not None:
        c.description = payload.description[:2000]
    c.synonyms, c.origin = sorted(synonyms)[:40], "user"
    db.commit()
    service.rebuild_ontology(db)
    return {"ok": True, "concepts": _concepts(db)}


@router.delete("/concepts/{concept_id}")
def remove_concept(concept_id: UUID, db: Session = Depends(get_db)):
    """Hide a concept: it stops being suggested and mapped, even after rescans (re-add it to restore)."""
    c = db.get(OntologyConcept, concept_id)
    if not c:
        raise HTTPException(404, "Concept not found")
    c.kind, c.origin = "hidden", "user"
    db.commit()
    service.rebuild_ontology(db)
    return {"ok": True}


@router.post("/rebuild")
def rebuild(db: Session = Depends(get_db)):
    return service.rebuild_ontology(db)
