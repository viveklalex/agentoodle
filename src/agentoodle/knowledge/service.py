"""Knowledge sources: scan with a connector, profile into DuckDB / the retrieval index, rebuild the ontology graph."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentoodle.knowledge import ontology
from agentoodle.knowledge.connectors import DuckStore, LocalFilesConnector, table_name
from agentoodle.models import (ConceptMapping, DatasetRelationship, KnowledgeDataset, KnowledgeSource, OntologyConcept,
                               RetrievalChunk)
from agentoodle.services.audit import record_audit

CONNECTORS = {"local_folder": LocalFilesConnector}
# Placeholders shown in the UI; they share the same interface once implemented.
PLANNED_CONNECTORS = ["postgresql", "mysql", "sql_server", "mongodb", "s3", "azure_blob", "gcs", "google_drive", "onedrive"]


def connector_for(source: KnowledgeSource, store: DuckStore | None = None):
    cls = CONNECTORS.get(source.kind)
    if cls is None:
        raise ValueError(f"Connector '{source.kind}' is not available yet")
    return cls((source.config or {}).get("path", ""), store)


def add_source(db: Session, name: str, path: str, kind: str = "local_folder") -> KnowledgeSource:
    if kind not in CONNECTORS:
        raise ValueError(f"Connector '{kind}' is a placeholder — available now: {', '.join(CONNECTORS)}")
    root = Path(path).expanduser()
    if not root.is_dir():
        raise ValueError(f"Folder not found: {root}")
    if db.scalar(select(KnowledgeSource).where(KnowledgeSource.name == name)):
        raise ValueError("A source with this name already exists")
    source = KnowledgeSource(name=name[:140], kind=kind, config={"path": str(root.resolve())})
    db.add(source)
    db.flush()
    record_audit(db, "knowledge.source_added", "kg_source", str(source.id), {"kind": kind, "path": str(root.resolve())})
    return source


def scan(db: Session, source: KnowledgeSource, store: DuckStore | None = None) -> dict[str, Any]:
    store = store or DuckStore()
    connector = connector_for(source, store)
    source.status, source.error = "scanning", None
    db.commit()
    stats = {"tables": 0, "documents": 0, "files": 0, "profiled": 0, "unchanged": 0, "removed": 0, "errors": []}
    try:
        items = connector.discover()
        existing = {(ds.path, ds.sheet): ds for ds in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.source_id == source.id))}
        if existing and not items:
            # Everything gone at once: this process does not see the folder (the Overseer's container has an empty one of the same name). It cleared the whole
            # index 36 times an hour, and only a second fault undid it (2026-12-25). Nothing is forgotten because of that.
            source.status = "ready"
            db.commit()
            return {**stats, "unchanged": len(existing), "errors": ["The folder is empty here; what is known of it stays."]}
        taken = {ds.name for ds in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.kind == "table"))}
        seen, loaded = set(), store.names()
        for item in items:
            meta = connector.get_metadata(item)
            key = (str(item.path), item.sheet)
            seen.add(key)
            ds = existing.get(key)
            stats[{"table": "tables", "document": "documents"}.get(item.kind, "files")] += 1
            if ds and ds.fingerprint == meta["fingerprint"] and ds.status == "ready" and (ds.kind != "table" or ds.name in loaded):
                stats["unchanged"] += 1
                continue
            stem = Path(meta["relative"]).with_suffix("").as_posix().replace("/", "_") + (f"_{item.sheet}" if item.sheet and item.sheet.lower() not in {"sheet1", "sheet"} else "")
            if ds is None:
                ds = KnowledgeDataset(source_id=source.id, path=str(item.path), sheet=item.sheet, kind=item.kind,
                                      name=table_name(stem, taken) if item.kind == "table" else Path(meta["relative"]).as_posix())
                db.add(ds)
                db.flush()
            ds.format, ds.size_bytes, ds.fingerprint = item.format, meta["size_bytes"], meta["fingerprint"]
            try:
                profile = connector.profile(item, ds.name)
                ds.row_count, ds.columns, ds.summary = profile["row_count"], merge_user_columns(ds.columns, profile["columns"]), profile["summary"]
                ds.status, ds.error = "ready", None
                if item.kind == "document":
                    db.execute(delete(RetrievalChunk).where(RetrievalChunk.dataset_id == ds.id))
                    for chunk in profile["chunks"]:
                        db.add(RetrievalChunk(dataset_id=ds.id, ordinal=chunk["ordinal"], text=chunk["text"],
                                              pointer=chunk["pointer"], terms=chunk["terms"]))
                stats["profiled"] += 1
            except Exception as exc:  # noqa: BLE001 — one unreadable file must not stop the scan
                ds.status, ds.error = "error", str(exc)[:500]
                stats["errors"].append(f"{meta['relative']}: {str(exc)[:160]}")
            db.commit()
        for key, ds in existing.items():
            if key not in seen:
                if ds.kind == "table":
                    store.drop(ds.name)
                db.delete(ds)
                stats["removed"] += 1
        db.commit()
        if stats["profiled"] or stats["removed"] or not source.last_scan_at:
            graph = rebuild_ontology(db, store)
            stats.update({"concepts": graph["concepts"], "relationships": graph["relationships"]})
        else:                                                  # nothing changed: the graph stays as it is
            stats.update({k: v for k, v in (source.stats or {}).items() if k in {"concepts", "relationships"}})
        source.status, source.stats, source.last_scan_at = "ready", stats, datetime.now(timezone.utc)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        source = db.get(KnowledgeSource, source.id)
        source.status, source.error = "error", str(exc)[:500]
        stats["errors"].append(str(exc)[:300])
        source.stats = stats
    record_audit(db, "knowledge.scanned", "kg_source", str(source.id), {k: v for k, v in stats.items() if k != "errors"})
    db.commit()
    return stats


USER_COLUMN_KEYS = ("semantic_user", "concept_user", "description", "words_user", "holds", "called", "is", "also")      # also the dictionary, see semantics.py


def merge_user_columns(old: list[dict[str, Any]] | None, new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A re-profile replaces the statistics but keeps what a person set on each column."""
    edits = {c.get("name"): {k: c[k] for k in USER_COLUMN_KEYS if c.get(k)} for c in old or []}
    return [{**c, **edits.get(c.get("name"), {})} for c in new]


def rebuild_ontology(db: Session, store: DuckStore | None = None) -> dict[str, int]:
    store = store or DuckStore()
    datasets = list(db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.status == "ready")))
    tables = [{"id": ds.id, "name": ds.name, "row_count": ds.row_count, "columns": [dict(c) for c in ds.columns or []],
               "entity": (ds.meta or {}).get("entity"), "row": (ds.meta or {}).get("row"), "own": ds.sheet if ds.kind == "db_table" else ""} for ds in datasets if ds.kind in {"table", "db_table"}]
    documents = [{"id": ds.id, "name": ds.name} for ds in datasets if ds.kind == "document"]
    graph = ontology.build(store, tables, documents)
    by_name = {ds.name: ds for ds in datasets}
    for table in tables:  # store the semantic types on the dataset profile
        ds = by_name[table["name"]]
        ds.columns = table["columns"]
        ds.entity = ontology.entity_for(table)
    db.execute(delete(ConceptMapping))
    db.execute(delete(DatasetRelationship))
    db.execute(delete(OntologyConcept).where(OntologyConcept.origin == "auto"))
    db.flush()
    user_concepts: dict[str, OntologyConcept] = {}
    for c in db.scalars(select(OntologyConcept)):  # a renamed concept keeps answering to its old names
        for alias in [*(c.synonyms or []), c.name]:
            user_concepts.setdefault(alias, c)
        user_concepts[c.name] = c
    hidden = {c.id for c in set(user_concepts.values()) if c.kind == "hidden"}
    ids = {}
    for c in graph["concepts"]:
        row = user_concepts.get(c["name"])
        if row is None:
            row = OntologyConcept(name=c["name"][:140], kind=c["kind"], description=c["description"], synonyms=c["synonyms"])
            db.add(row)
            db.flush()
        else:
            row.synonyms = sorted(set(row.synonyms or []) | set(c["synonyms"]))[:30]
        ids[c["name"]] = row.id
    for m in graph["mappings"]:
        if ids[m["concept"]] in hidden:  # a person removed this concept from the ontology
            continue
        db.add(ConceptMapping(concept_id=ids[m["concept"]], dataset_id=m["dataset_id"], column=m["column"],
                              confidence=m["confidence"], method=m["method"]))
    hidden_joins = {tuple(j) for ds in datasets for j in (ds.meta or {}).get("hidden_joins", [])}
    have: set[frozenset] = set()  # a join is the same whichever side it was declared from
    for r in graph["relationships"]:
        if (r["left"], r["left_column"], r["right"], r["right_column"]) in hidden_joins:
            continue
        have.add(frozenset({(r["left"], r["left_column"]), (r["right"], r["right_column"])}))
        db.add(DatasetRelationship(left_dataset_id=by_name[r["left"]].id, left_column=r["left_column"],
                                   right_dataset_id=by_name[r["right"]].id, right_column=r["right_column"],
                                   overlap=r["overlap"], confidence=r["confidence"]))
    own = {(ds.source_id, ds.sheet): ds for ds in datasets if ds.kind == "db_table"}
    for ds in own.values():  # links inside a connected database (semantics.py)
        for j in (ds.meta or {}).get("links", []):
            right = own.get((ds.source_id, j["right"]))
            if right is None or (ds.name, j["left_column"], right.name, j["right_column"]) in hidden_joins:
                continue
            have.add(frozenset({(ds.name, j["left_column"]), (right.name, j["right_column"])}))
            db.add(DatasetRelationship(left_dataset_id=ds.id, left_column=j["left_column"], right_dataset_id=right.id, right_column=j["right_column"], overlap=1.0, confidence=0.95))
    for ds in datasets:  # joins a person declared (e.g. different column names the inference cannot pair)
        for j in (ds.meta or {}).get("joins", []):
            right = by_name.get(j.get("right"))
            key = frozenset({(ds.name, j["left_column"]), (j.get("right"), j["right_column"])})
            if right is not None and key not in have:
                have.add(key)
                db.add(DatasetRelationship(left_dataset_id=ds.id, left_column=j["left_column"], right_dataset_id=right.id,
                                           right_column=j["right_column"], overlap=1.0, confidence=1.0))
    db.commit()
    return {"concepts": len(graph["concepts"]), "relationships": len(graph["relationships"])}


def local_folders() -> list[tuple[str, Path]]:
    """Folders the platform can already read: the agent workspace and every filesystem MCP server's allowed
    directories (from MCP_SERVERS_JSON and installed plugins). The query engine reuses them — no extra connector."""
    import json

    from agentoodle.config import get_settings
    from agentoodle.db import SessionLocal
    from agentoodle.models import PluginInstall

    found: list[tuple[str, Path]] = [("Workspace files", Path(get_settings().workspace_dir))]
    configs: list[tuple[str, dict]] = []
    try:
        configs += list((json.loads(get_settings().mcp_servers_json or "{}") or {}).items())
    except ValueError:
        pass
    with SessionLocal() as db:
        configs += [(p.name, p.config or {}) for p in db.scalars(select(PluginInstall).where(PluginInstall.enabled.is_(True)))]
    for name, cfg in configs:
        args = [str(a) for a in (cfg.get("args") or [])]
        if not any("server-filesystem" in a or "filesystem" in name.lower() for a in args + [name]):
            continue
        for arg in args:
            if arg.startswith("-") or "server-filesystem" in arg or arg in {"/c", "npx", "-y"}:
                continue
            path = Path(arg).expanduser()
            if path.is_dir():
                found.append((f"Filesystem MCP: {path.name or path}", path))
    out, seen = [], set()
    for label, path in found:
        key = str(path.resolve()).lower()
        if key not in seen and path.is_dir():
            seen.add(key)
            out.append((label, path.resolve()))
    return out


def ensure_default_sources(db: Session) -> list[KnowledgeSource]:
    """Register (once) every folder the agents can already read as a knowledge source."""
    known = {str((s.config or {}).get("path", "")).lower() for s in db.scalars(select(KnowledgeSource))}
    names = {s.name for s in db.scalars(select(KnowledgeSource))}
    added = []
    for label, path in local_folders():
        if str(path).lower() in known:
            continue
        name = label if label not in names else f"{label} ({path})"[:140]
        source = KnowledgeSource(name=name[:140], kind="local_folder", config={"path": str(path), "reused_from": label})
        db.add(source)
        names.add(name)
        added.append(source)
    if added:
        db.commit()
    return added


def graph(db: Session) -> dict[str, Any]:
    """Ontology graph for the UI: sources, datasets, concepts as nodes; mappings and joins as edges."""
    nodes, edges = [], []
    for s in db.scalars(select(KnowledgeSource)):
        nodes.append({"id": f"s:{s.id}", "type": "source", "label": s.name, "detail": (s.config or {}).get("path")})
    datasets = {ds.id: ds for ds in db.scalars(select(KnowledgeDataset))}
    for ds in datasets.values():
        nodes.append({"id": f"d:{ds.id}", "type": ds.kind, "label": ds.name, "detail": ds.summary, "rows": ds.row_count,
                      "status": ds.status})
        edges.append({"source": f"s:{ds.source_id}", "target": f"d:{ds.id}", "kind": "contains"})
    for c in db.scalars(select(OntologyConcept)):
        nodes.append({"id": f"c:{c.id}", "type": "concept", "kind": c.kind, "label": c.name, "detail": c.description,
                      "synonyms": c.synonyms})
    for m in db.scalars(select(ConceptMapping)):
        edges.append({"source": f"c:{m.concept_id}", "target": f"d:{m.dataset_id}", "kind": "maps_to",
                      "label": m.column or "entity", "confidence": m.confidence})
    for r in db.scalars(select(DatasetRelationship)):
        edges.append({"source": f"d:{r.left_dataset_id}", "target": f"d:{r.right_dataset_id}", "kind": "joins",
                      "label": f"{r.left_column} = {r.right_column}", "confidence": r.confidence, "overlap": r.overlap})
    return {"nodes": nodes, "edges": edges}
