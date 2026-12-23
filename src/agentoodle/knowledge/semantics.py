"""One permanent place for what data means: files, JSON, connected databases and APIs, all in the same ontology graph.

The graph (sources, tables, concepts, column mappings, joins) used to hold files only, and boards guessed the meaning of a connected database
from its column names each time. Now every connected source is a part of the graph as well: its tables with a light profile, its declared and
found links, and for each column one sentence on what it holds and the other words people use for it. The model writes those once, when a table
is new or changed; a person's own words and corrections always win and survive every rescan. Boards and database questions read them here.
Rows stay where they are: only shapes, counts and a few sample values are kept.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.knowledge import ontology
from agentoodle.models import DataSource, KnowledgeDataset, KnowledgeSource

logger = logging.getLogger("agentoodle.knowledge.semantics")
KIND = "connected"                   # KnowledgeSource.kind: its tables are asked in the source itself, not in the DuckDB store
TABLE = "db_table"                   # KnowledgeDataset.kind of such a table
SAMPLE = 200

_READ = """You write the dictionary of a database or file for people who never saw it. For the TABLE below, JSON
"row": the kind of thing one row is, 1 or 2 words, singular, like "invoice"
"columns": for each column
 "column": its name, copied
 "holds": one short plain sentence on what the value says, with its unit when known; do not guess more than names, types and samples show
 "called": the usual name for it, 1 to 3 words, exact enough to tell it from the other columns
 "is": what it is: "identifier" (a key or code of a thing), "date_or_time", "money", "percentage", "amount" (a count or measured figure that can be added up or averaged),
  "group" (a sort, status or class many rows share), "place", "email", "link", "text" (names, notes)
 "also": up to 5 other words people use for exactly this. Never a word for something merely related: a city is not a country, an order date is not a delivery date, a price is not a profit"""


def _one(**p: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(p), "properties": p}


def belongs(source: DataSource) -> bool:
    """Data the person connected. A board's own store and the platform's activity have their own descriptions."""
    return source.status == "active" and source.kind != "platform" and not (source.config_json or {}).get("managed_app_data") and bool((source.schema_json or {}).get("tables"))


def _profile(source: DataSource, table: dict[str, Any]) -> tuple[int, list[dict[str, Any]]]:
    """Row count and a few values per column, read once and read-only. A source that cannot be asked now keeps names and types."""
    from agentoodle.apps.connectors import data_connector_manager as connectors

    cols = [{"name": c["name"], "type": str(c.get("type") or ""), "samples": [], "distinct": 0, **({"description": c["description"]} if c.get("description") else {})} for c in table.get("columns") or []]
    if source.kind not in {"postgresql", "mysql", "sqlite_file"}:
        return 0, cols
    q = "`" if source.kind == "mysql" else '"'
    name = table["name"].replace(q, "")
    try:
        count = int(next(iter(connectors.query_sql(source, f"SELECT COUNT(*) AS n FROM {q}{name}{q}")[0].values())))
        rows = connectors.query_sql(source, f"SELECT * FROM {q}{name}{q} LIMIT {SAMPLE}")
    except Exception as exc:  # noqa: BLE001 - e.g. no right to read this table
        logger.info("%s.%s not profiled: %s", source.name, name, type(exc).__name__)
        return 0, cols
    for c in cols:
        values = [str(r.get(c["name"])) for r in rows if r.get(c["name"]) is not None]
        seen = list(dict.fromkeys(values))
        c["distinct"], c["samples"] = len(seen), [v[:80] for v in seen[:5]]
    return count, cols


def _links(source: DataSource, tables: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    """How tables hang together: declared keys, else a column named after another table whose values are found there."""
    from agentoodle.apps.connectors import data_connector_manager as connectors

    out: dict[str, list[dict[str, str]]] = {}
    for t in tables:
        found = [{"left_column": a, "right": k["references_table"], "right_column": b} for k in t.get("foreign_keys") or [] for a, b in zip(k["columns"], k["references_columns"])]
        have = {f["left_column"] for f in found}
        for c in t.get("columns") or []:
            ws = ontology.words(c["name"])
            if c["name"] in have or len(ws) < 2 or ws[-1] != "id" or source.kind not in {"postgresql", "mysql", "sqlite_file"}:
                continue
            for other in tables:
                target = next((x["name"] for x in other.get("columns") or [] if ontology.words(x["name"]) in (["id"], ws)), None)
                if other is t or not target or ontology.singular((ontology.words(other["name"]) or [""])[-1]) != ontology.singular(ws[-2]):
                    continue
                q = "`" if source.kind == "mysql" else '"'
                try:
                    hit = connectors.query_sql(source, f'SELECT l.{q}{c["name"]}{q} AS v FROM {q}{t["name"]}{q} l JOIN {q}{other["name"]}{q} r ON l.{q}{c["name"]}{q} = r.{q}{target}{q} LIMIT 1')
                except Exception:  # noqa: BLE001 - incomparable types: no link
                    hit = []
                if hit:
                    found.append({"left_column": c["name"], "right": other["name"], "right_column": target})
        out[t["name"]] = found
    return out


def sync(db: Session, only: UUID | None = None) -> int:
    """Bring the connected sources into the graph; returns how many tables are new or changed. Unchanged ones cost nothing."""
    from agentoodle.knowledge.service import merge_user_columns, rebuild_ontology

    live = {str(s.id): s for s in db.scalars(select(DataSource)) if belongs(s)}
    mine = {(k.config or {}).get("data_source_id"): k for k in db.scalars(select(KnowledgeSource).where(KnowledgeSource.kind == KIND))}
    changed = 0
    for sid, k in mine.items():
        if sid not in live:                                     # disconnected: its meanings go with it
            for ds in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.source_id == k.id)):
                db.delete(ds)
            db.flush()
            db.delete(k)
            changed += 1
    names = {n for n in db.scalars(select(KnowledgeSource.name))}
    for sid, s in live.items():
        if only and s.id != only:
            continue
        k = mine.get(sid)
        if k is None:
            k = KnowledgeSource(name=(s.name if s.name not in names else f"{s.name} ({s.kind}, {sid[:8]})")[:140], kind=KIND, config={"data_source_id": sid, "kind": s.kind})
            db.add(k)
            db.flush()
        tables = (s.schema_json or {})["tables"]
        old = {ds.sheet: ds for ds in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.source_id == k.id))}
        todo = []
        for t in tables:
            shape = hashlib.sha1(json.dumps([[c["name"], str(c.get("type"))] for c in t.get("columns") or []] + [t.get("foreign_keys") or []], default=str).encode()).hexdigest()
            if (ds := old.pop(t["name"][:120], None)) is None or ds.fingerprint != shape:
                todo.append((t, ds, shape))
        for ds in old.values():
            db.delete(ds)
            changed += 1
        links = _links(s, tables) if todo else {}
        for t, ds, shape in todo:
            if ds is None:
                ds = KnowledgeDataset(source_id=k.id, kind=TABLE, name=f"{s.name}.{t['name']}"[:160], path=f"{s.name} / {t['name']}", sheet=t["name"][:120], format=s.kind[:16])
                db.add(ds)
            ds.row_count, cols = _profile(s, t)
            ds.columns, ds.fingerprint, ds.status, ds.error = merge_user_columns(ds.columns, cols), shape, "ready", None
            ds.meta = {**(ds.meta or {}), "links": links.get(t["name"]) or []}
            ds.summary = f"Table {t['name']} in {s.name}: {ds.row_count:,} rows, {len(cols)} columns. Asked where it is, nothing is copied."
            changed += 1
        k.status, k.stats = "ready", {"tables": len(tables)}
        db.commit()
    if changed:
        rebuild_ontology(db)
    return changed


def _unread(ds: KnowledgeDataset) -> bool:
    return any(not c.get("holds") or "is" not in c for c in ds.columns or [])


async def read(db: Session, datasets: list[KnowledgeDataset]) -> int:
    """The model writes the dictionary of the tables that have none yet. Returns how many tables were read."""
    from agentoodle.knowledge.service import rebuild_ontology
    from agentoodle.llm.ollama import OllamaClient

    todo = [ds for ds in datasets if ds.kind in {"table", TABLE} and _unread(ds)][:12]

    async def one(ds: KnowledgeDataset) -> dict[str, Any]:
        cols = [{"column": c["name"], "type": c.get("type"), **({"about": c["description"]} if c.get("description") else {}),
                 # only days, and values that come back again and again (a status, a region); never people's names, mails or free text
                 **({"samples": (c.get("samples") or [])[:4]} if (kind := ontology.semantic_type(c, ds.row_count)) == "time"
                    or kind in {"dimension", "geo"} and 0 < (c.get("distinct") or 0) * 3 <= min(ds.row_count, SAMPLE) else {})} for c in (ds.columns or [])[:60]]
        text = {"type": "string"}
        r = await OllamaClient().chat([{"role": "system", "content": _READ}, {"role": "user", "content": json.dumps({"FROM": ds.path if ds.kind == TABLE else ds.name, "TABLE": ds.sheet or ds.name, "COLUMNS": cols}, ensure_ascii=False, default=str)}],
                                      temperature=0.0, max_tokens=min(4000, 200 + 120 * len(cols)), response_format=_one(row=text, columns={"type": "array", "items": _one(
                                          column={"type": "string", "enum": [c["column"] for c in cols]}, holds=text, called=text, **{"is": {"type": "string", "enum": list(ontology.IS)}}, also={"type": "array", "maxItems": 5, "items": text})}))
        return json.loads(r.get("content") or "{}")

    done = 0
    for ds, got in zip(todo, await asyncio.gather(*(one(ds) for ds in todo), return_exceptions=True)):
        if isinstance(got, BaseException):
            logger.warning("%s: no dictionary written: %s", ds.name, type(got).__name__)
            continue
        said = {c.get("column"): c for c in got.get("columns") or []}
        clean = lambda v, n: " ".join(str(v or "").split())[:n]  # noqa: E731
        ds.columns = [{**c, **({"holds": clean(w["holds"], 200) or c["name"], "called": clean(w["called"], 60), "is": w.get("is") if w.get("is") in ontology.IS else "", "also": [x for x in dict.fromkeys(clean(a, 40).lower() for a in w.get("also") or []) if x][:5]}
                               if (w := said.get(c["name"])) else {"holds": c["name"].replace("_", " "), "is": ""})} for c in ds.columns or []]
        ds.meta = {**(ds.meta or {}), "row": clean(got.get("row"), 60)}
        done += 1
    if done:
        db.commit()
        rebuild_ontology(db)
    return done


def view(db: Session, tables: list[KnowledgeDataset]) -> list[Any]:
    """The tables as a reader needs them, with the names a person gave to concepts on the ontology page."""
    from types import SimpleNamespace

    from agentoodle.models import ConceptMapping, OntologyConcept

    named: dict[tuple[Any, str], list[str]] = {}
    for m, c in db.execute(select(ConceptMapping, OntologyConcept).join(OntologyConcept, OntologyConcept.id == ConceptMapping.concept_id)
                           .where(ConceptMapping.dataset_id.in_([t.id for t in tables]), OntologyConcept.origin == "user", OntologyConcept.kind != "hidden")):
        named.setdefault((m.dataset_id, m.column), []).extend([c.name.lower(), *(str(s).lower() for s in c.synonyms or [])])
    return [SimpleNamespace(id=t.id, sheet=t.sheet, entity=t.entity, meta=t.meta or {}, row_count=t.row_count,
                            columns=[{**c, **({"words_user": list(dict.fromkeys([*(c.get("words_user") or []), *extra]))} if (extra := named.get((t.id, c["name"]))) else {})} for c in t.columns or []]) for t in tables]


def tables_of(db: Session, source: DataSource) -> list[KnowledgeDataset]:
    k = next((k for k in db.scalars(select(KnowledgeSource).where(KnowledgeSource.kind == KIND)) if (k.config or {}).get("data_source_id") == str(source.id)), None)
    return list(db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.source_id == k.id).order_by(KnowledgeDataset.name))) if k else []


async def of(db: Session, source: DataSource) -> list[Any]:
    """A connected source's tables with their meanings, read now when nobody has read them yet."""
    if not belongs(source):
        return []
    await asyncio.to_thread(_sync_own, source.id)
    db.expire_all()
    tables = tables_of(db, source)
    if any(_unread(t) for t in tables):
        await read(db, tables)
        tables = tables_of(db, source)
    return view(db, tables)


def _sync_own(source_id: UUID) -> None:
    from agentoodle.db import SessionLocal

    with SessionLocal() as own:
        sync(own, source_id)


async def keep(db: Session, may_read: bool) -> int:
    """The regular round: files and connected sources that changed, then the dictionary of what has none yet."""
    await asyncio.to_thread(_refresh)
    db.expire_all()
    waiting = [ds for ds in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.status == "ready", KnowledgeDataset.kind.in_(["table", TABLE]))) if _unread(ds)]
    return await read(db, waiting[:6]) if waiting and may_read else 0


def _refresh() -> None:
    from agentoodle.db import SessionLocal
    from agentoodle.knowledge import service

    with SessionLocal() as own:
        service.ensure_default_sources(own)
        for source in list(own.scalars(select(KnowledgeSource).where(KnowledgeSource.kind != KIND, KnowledgeSource.status != "scanning"))):
            service.scan(own, source)
        sync(own)


def words_for(column: dict[str, Any]) -> list[str]:
    """Every word this column answers to: the person's own first."""
    return [w for w in dict.fromkeys([*(column.get("words_user") or []), column.get("concept_user"), column.get("called"), *(column.get("also") or [])]) if w]


def dictionary(tables: list[Any]) -> list[str]:
    """What the data holds, one line per column, for a model that writes a query or judges a word."""
    out = []
    for t in tables:
        out.append(f"TABLE {t.sheet}: one row is: {(t.meta or {}).get('entity') or (t.meta or {}).get('row') or t.entity or 'record'}")
        for c in t.columns or []:
            also = ", ".join(words_for(c))
            out.append(f"  {t.sheet}.{c['name']} ({str(c.get('type') or '').split('(')[0]}): {c.get('description') or c.get('holds') or c['name'].replace('_', ' ')}{f' = {also}' if also else ''}")
    return out


def add_word(db: Session, source: DataSource, column: str, word: str) -> bool:
    """The person said what a word means in their data. Kept in the graph, for every question after this one."""
    from agentoodle.knowledge.service import rebuild_ontology

    table, _, name = column.partition(".")
    ds = next((t for t in tables_of(db, source) if t.sheet == table), None)
    if ds is None or not any(c["name"] == name for c in ds.columns or []):
        return False
    word = " ".join(re.sub(r"[^\w\s-]", " ", word.lower()).split())[:60]
    ds.columns = [{**c, "words_user": list(dict.fromkeys([word, *(c.get("words_user") or [])]))} if c["name"] == name else c for c in ds.columns]
    db.commit()
    rebuild_ontology(db)
    return True
