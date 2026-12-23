"""Automatic ontology: from profiled tables to concepts, source mappings and join paths.

Deterministic first (names, types, value patterns, value overlap) so the result is explainable and stable;
the planner later uses the ontology to pick the right tables and columns for a question.

* each table becomes an **entity** concept (orders.csv -> Order)
* each column gets a **semantic type** (identifier, time, measure, money, dimension, email, url, geo, text)
* columns that mean the same thing across tables map to one concept (cust_id / customer_id -> Customer ID),
  helped by a synonym lexicon (revenue ~ sales ~ amount)
* join paths are proposed from names (customer_id -> customers.id) and kept only when the values overlap
"""
from __future__ import annotations

import re
from typing import Any

from agentoodle.knowledge.connectors import DuckStore

# Concept -> words that express it. Matching is on normalised column-name tokens.
_ABBREV = {"cust": "customer", "qty": "quantity", "amt": "amount", "dt": "date", "emp": "employee", "dept": "department",
           "prod": "product", "num": "number", "no": "number", "desc": "description", "addr": "address"}
# What the model says a column is (semantics.py), and the names used for that everywhere else.
IS = {"identifier": "identifier", "date_or_time": "time", "money": "money", "percentage": "percentage", "amount": "measure", "group": "dimension", "place": "geo",
      "email": "email", "link": "url", "text": "text"}


def words(name: str) -> list[str]:
    """customerID / Customer_Id / cust-id -> ['customer', 'id']"""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if p]
    return [_ABBREV.get(p, p) for p in parts]


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith(("ses", "xes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def title(ws: list[str]) -> str:
    return " ".join(w if w in {"id"} else w.capitalize() for w in ws).replace(" Id", " ID")


def entity_of(table: str) -> str:
    ws = [singular(w) for w in words(table) if w not in {"data", "export", "table", "sheet", "list", "dataset", "final", "v1", "v2"}]
    return title(ws[-2:] if len(ws) > 2 else ws) or "Record"


def entity_for(table: dict[str, Any]) -> str:
    """What one row is: the person's word, else the one read from the data, else the table's name."""
    read = " ".join(str(table.get("row") or "").split())
    return (table.get("entity") or (title(words(read)) if read else "") or entity_of(table.get("own") or table["name"]))[:120]


def semantic_type(col: dict[str, Any], rows: int) -> str:
    """What a column is: by its technical type and values, and by what the model read in it. Until it was read, a number is a measure and nothing more."""
    t = (col.get("type") or "").upper()
    sample_text = " ".join(str(s) for s in col.get("samples") or [] if s not in (None, ""))
    if any(k in t for k in ("DATE", "TIME")):
        return "time"
    if re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", sample_text):
        return "email"
    if re.search(r"https?://", sample_text):
        return "url"
    if col.get("is") in IS:
        return IS[col["is"]]
    if "id" in words(col["name"]):                              # the usual way to name a key, in every database
        return "identifier"
    distinct = col.get("distinct", 0)
    if any(k in t for k in ("INT", "DOUBLE", "DECIMAL", "FLOAT", "REAL", "NUMERIC", "HUGEINT")):
        return "dimension" if distinct <= 12 and rows > 50 else "measure"
    return "dimension" if distinct and (distinct <= 50 or (rows and distinct / max(rows, 1) < 0.2)) else "text"


def concept_for(col: dict[str, Any], sem: str, entity: str) -> tuple[str, str, list[str], float]:
    """(concept name, concept kind, synonyms, confidence) for one column."""
    ws = [w for w in words(col["name"]) if w not in {"the", "of", "in"}]
    if col.get("called") and sem != "identifier":              # the name read from the data (semantics.py)
        kind = {"time": "time", "money": "measure", "measure": "measure", "percentage": "measure", "dimension": "dimension", "geo": "dimension"}.get(sem, "attribute")
        return title(words(col["called"])) or col["name"], kind, [*(col.get("words_user") or []), *(col.get("also") or [])], 0.85
    if sem == "identifier":
        owner = [w for w in ws if w not in {"id", "number", "key", "uuid", "guid"}]
        base = singular(owner[-1]) if owner else singular(words(entity)[-1] if words(entity) else "record")
        return f"{base.capitalize()} ID", "identifier", [col["name"]], 0.9
    kind = {"time": "time", "money": "measure", "measure": "measure", "percentage": "measure", "dimension": "dimension",
            "geo": "dimension"}.get(sem, "attribute")
    return title(ws) or col["name"], kind, [col["name"]], 0.6


def infer_relationships(store: DuckStore, tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Candidate joins from names, verified by value overlap (share of left values present on the right)."""
    candidates = []
    by_name = {t["name"]: t for t in tables}
    for left in tables:
        for col in left["columns"]:
            lw = words(col["name"])
            if "id" not in lw and not col["name"].lower().endswith("_id"):
                continue
            owner = singular(lw[-2]) if len(lw) >= 2 and lw[-1] == "id" else None
            for right in tables:
                if right["name"] == left["name"]:
                    continue
                right_entity = singular(words(right["name"])[-1]) if words(right["name"]) else ""
                for rcol in right["columns"]:
                    rw = words(rcol["name"])
                    same_name = rw == lw
                    owner_match = owner and owner == right_entity and rw in (["id"], [owner, "id"])
                    if same_name or owner_match:
                        candidates.append((left["name"], col["name"], right["name"], rcol["name"], 0.9 if owner_match else 0.7))
    out, seen = [], set()
    with store.read() as con:
        for lt, lc, rt, rc, base in candidates:
            key = tuple(sorted([(lt, lc), (rt, rc)]))
            if key in seen or lt not in by_name or rt not in by_name:
                continue
            seen.add(key)
            try:
                total, hit = con.execute(
                    f'SELECT COUNT(DISTINCT l."{lc}"), COUNT(DISTINCT CASE WHEN r."{rc}" IS NOT NULL THEN l."{lc}" END) '
                    f'FROM "{lt}" l LEFT JOIN (SELECT DISTINCT CAST("{rc}" AS VARCHAR) AS "{rc}" FROM "{rt}") r '
                    f'ON CAST(l."{lc}" AS VARCHAR) = r."{rc}"').fetchone()
            except Exception:  # noqa: BLE001 — incomparable types: not a join path
                continue
            overlap = (hit or 0) / total if total else 0.0
            if overlap >= 0.3:
                out.append({"left": lt, "left_column": lc, "right": rt, "right_column": rc, "overlap": round(overlap, 3),
                            "confidence": round(min(0.99, base * (0.5 + overlap / 2)), 3)})
    return out


def build(store: DuckStore, tables: list[dict[str, Any]], documents: list[dict[str, Any]]) -> dict[str, Any]:
    """tables: [{"id", "name", "row_count", "columns"}] -> concepts, mappings (+ per-column semantic types), relationships."""
    concepts: dict[str, dict[str, Any]] = {}
    mappings: list[dict[str, Any]] = []
    semantics: dict[str, dict[str, str]] = {}

    def concept(name: str, kind: str, synonyms: list[str], description: str = "") -> None:
        c = concepts.setdefault(name, {"name": name, "kind": kind, "synonyms": set(), "description": description})
        c["synonyms"].update(s for s in synonyms if s)
        if description and not c["description"]:
            c["description"] = description

    for table in tables:
        entity = entity_for(table)
        concept(entity, "entity", [table.get("own") or table["name"], singular(table.get("own") or table["name"])], f"Records in {table['name']} ({table['row_count']:,} rows)")
        mappings.append({"concept": entity, "dataset_id": table["id"], "column": "", "confidence": 0.85, "method": "table_name"})
        semantics[table["name"]] = {}
        for col in table["columns"]:
            sem = col.get("semantic_user") or semantic_type(col, table["row_count"])  # user edits win
            col["semantic"] = sem
            semantics[table["name"]][col["name"]] = sem
            name, kind, syns, conf = concept_for(col, sem, entity)
            method = "read" if conf == 0.85 else "lexicon" if conf >= 0.8 else "name"
            if col.get("concept_user"):
                name, conf, method, syns = col["concept_user"], 1.0, "user", []
            concept(name, kind, syns + [col["name"]], col.get("description") or col.get("holds") or "")
            mappings.append({"concept": name, "dataset_id": table["id"], "column": col["name"], "confidence": conf,
                             "method": method})
    for doc in documents:
        entity = "Document"
        concept(entity, "entity", ["document", "policy", "notes"], "Unstructured documents (retrieval index)")
        mappings.append({"concept": entity, "dataset_id": doc["id"], "column": "", "confidence": 0.6, "method": "document"})
    relationships = infer_relationships(store, [t for t in tables if not t.get("own")])       # connected databases know their own links
    return {"concepts": [{**c, "synonyms": sorted(c["synonyms"])[:20]} for c in concepts.values()],
            "mappings": mappings, "relationships": relationships, "semantics": semantics}
