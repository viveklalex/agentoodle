"""Retrieval-first, ontology-guided query planner.

understand -> plan -> retrieve -> execute -> validate -> answer (with evidence)

1. **Understand**: match the question's words against the ontology (concepts + synonyms), table/column names and
   profiled sample values; detect aggregation intent (total, average, top, by, trend, count…).
2. **Plan**: pick the few tables that carry those concepts, plus the join paths between them; or route to the
   document retrieval index when the question is about text.
3. **Retrieve**: only the chosen schema (columns, semantic types, sample values, joins) goes to the model —
   never the whole catalogue, never the data itself.
4. **Execute**: the model writes one DuckDB SELECT; it is validated (read-only, known tables only) and run on a
   read-only connection with external access disabled. Errors go back to the model for a repair (max 2).
5. **Validate**: empty results and failures are reported, never papered over; a deterministic fallback query
   covers simple aggregations when the model cannot produce valid SQL.
6. **Answer**: a short answer whose numbers come only from the result rows, plus evidence (tables, files, SQL,
   rows, concepts, joins, document passages) and a chart suggestion.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.config import get_settings
from agentoodle.knowledge.connectors import DuckStore, bm25, run_sql, tokens, validate_sql
from agentoodle.knowledge.ontology import words
from agentoodle.llm.ollama import OllamaClient
from agentoodle.models import (ConceptMapping, DatasetRelationship, KnowledgeDataset, KnowledgeQuery, OntologyConcept,
                               RetrievalChunk)

AGG_WORDS = {"total", "sum", "average", "avg", "mean", "count", "how", "many", "much", "top", "most", "least", "highest",
             "lowest", "max", "maximum", "min", "minimum", "per", "by", "trend", "growth", "compare", "share", "percent",
             "percentage", "distribution", "breakdown", "median", "rank", "best", "worst", "monthly", "yearly", "weekly"}
DOC_WORDS = {"policy", "explain", "why", "describe", "says", "document", "documents", "notes", "guideline", "procedure",
             "summary", "summarize", "according", "mention", "mentions", "meeting", "report"}


_SALE = {"sale", "sales", "order", "quantity"}
VERB_CONCEPTS: dict[str, set[str]] = {
    "sold": _SALE, "sell": _SALE, "sells": _SALE, "selling": _SALE, "seller": _SALE, "bestseller": _SALE,
    "bought": _SALE, "buy": _SALE, "buys": _SALE, "purchased": _SALE, "purchase": _SALE, "ordered": _SALE,
    "earned": {"revenue", "sale"}, "earn": {"revenue", "sale"}, "spent": {"revenue", "order"}, "spend": {"revenue", "order"},
    "returned": {"return", "status"},
}


class QueryEngine:
    def __init__(self) -> None:
        self.ollama = OllamaClient()
        self.settings = get_settings()

    # ----------------------------------------------------------------- 1. understand + 2. plan
    def understand(self, db: Session, question: str, focus: str | None = None, kind: str | None = None) -> dict[str, Any]:
        q_tokens = set(tokens(question)) | {w.rstrip("s") for w in tokens(question)}
        # Verbs name the facts behind them: "sold the most" is about sales and quantities, not the products list.
        for word in list(q_tokens):
            q_tokens |= VERB_CONCEPTS.get(word, set())
        datasets =[d for d in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.status == "ready"))]
        tables = [d for d in datasets if d.kind == "table"]
        concepts = {c.id: c for c in db.scalars(select(OntologyConcept))}
        mappings = list(db.scalars(select(ConceptMapping)))
        matched_concepts: dict[str, float] = {}
        for c in concepts.values():
            names = {w.rstrip("s") for w in words(c.name)} | {w.rstrip("s") for s in (c.synonyms or []) for w in words(s)}
            hit = q_tokens & names
            if hit:
                matched_concepts[c.name] = len(hit) / max(len(set(words(c.name))), 1)
        scores: dict[str, dict[str, Any]] = {}
        for t in tables:
            score, why, cols = 0.0, [], set()
            name_words = {w.rstrip("s") for w in words(t.name)} | {w.rstrip("s") for w in words(t.entity or "")}
            if q_tokens & name_words:
                score += 3
                why.append(f"table name ~ {', '.join(sorted(q_tokens & name_words))}")
            for col in t.columns or []:
                cw = {w.rstrip("s") for w in words(col["name"])}
                if q_tokens & cw:
                    score += 1.5 if cw <= q_tokens else 0.75  # whole column name asked for vs. a partial word
                    cols.add(col["name"])
                vals = {str(v).lower() for v in col.get("samples") or [] if isinstance(v, str)}
                hit_vals = {v for v in vals if v and v in question.lower() and len(v) > 2}
                if hit_vals:
                    score += 2
                    cols.add(col["name"])
                    why.append(f"{col['name']} has value {', '.join(sorted(hit_vals))[:60]}")
            for m in mappings:
                if m.dataset_id == t.id and concepts.get(m.concept_id) and concepts[m.concept_id].name in matched_concepts:
                    score += 1.0 * m.confidence
                    if m.column:
                        cols.add(m.column)
            if score:
                scores[t.name] = {"dataset": t, "score": round(score, 2), "columns": sorted(cols), "why": why}
        if focus:  # a caller (e.g. a dashboard) already chose the subject table: stay on it and its join partners
            ftable = next((t for t in tables if t.name == focus), None)
            if ftable is not None:
                rel_ids = {r.right_dataset_id if r.left_dataset_id == ftable.id else r.left_dataset_id
                           for r in db.scalars(select(DatasetRelationship))
                           if ftable.id in (r.left_dataset_id, r.right_dataset_id)}
                for name, entry in list(scores.items()):
                    if entry["dataset"].id != ftable.id and entry["dataset"].id not in rel_ids:
                        entry["score"] = round(entry["score"] * 0.2, 2)
                entry = scores.setdefault(ftable.name, {"dataset": ftable, "score": 0.0, "columns": [], "why": []})
                entry["score"] += 6
                entry["why"].append("dashboard subject table")
        ranked = sorted(scores.values(), key=lambda x: x["score"], reverse=True)
        chunks = [{"id": c.id, "dataset_id": c.dataset_id, "ordinal": c.ordinal, "text": c.text, "pointer": c.pointer, "terms": c.terms}
                  for c in db.scalars(select(RetrievalChunk))]
        passages = bm25(question, chunks, k=5)
        if kind in {"numbers", "text"}:       # judged by the model (see judge_kind): numbers from tables, or what text says
            doc_intent, agg_intent = kind == "text", kind == "numbers"
        else:                                 # fallback only (no model judgement): word sets
            doc_intent = bool(q_tokens & DOC_WORDS)
            agg_intent = bool(q_tokens & AGG_WORDS)
        # A question that names a document ("the pipeline yaml", "the Q4 plan", "the escalation email") is answered
        # from that document only — not from a table that happens to share a word.
        named = self.named_documents(datasets, q_tokens)
        if named:
            ids = {d.id for d in named}
            own = [c for c in chunks if c["dataset_id"] in ids]
            hits = bm25(question, own, k=5)
            seen = {(h["dataset_id"], h["ordinal"]) for h in hits}
            # Short files: keep their opening chunks too, so "what is X about" sees the start of the file.
            extra = [{**c, "score": 0.5} for c in sorted(own, key=lambda c: c["ordinal"]) if (c["dataset_id"], c["ordinal"]) not in seen]
            passages = (hits + extra)[:6]
            if passages:
                return {"route": "documents", "tables": ranked[:4], "all_tables": tables, "concepts": matched_concepts,
                        "tokens": q_tokens, "passages": [{**p, "score": max(p["score"], 5.0)} for p in passages],
                        "aggregation": agg_intent, "named_documents": [d.name for d in named]}
        top_doc = passages[0]["score"] if passages else 0
        if not ranked and passages:
            route = "documents"
        elif ranked and passages and doc_intent and not agg_intent and top_doc >= 2:
            route = "documents"
        elif ranked:
            route = "analytics"
        else:
            route = "none"
        return {"route": route, "tables": ranked[:4], "all_tables": tables, "concepts": matched_concepts, "tokens": q_tokens,
                "passages": passages, "aggregation": agg_intent}

    GENERIC_NAME_WORDS = {"file", "files", "data", "doc", "document", "documents", "sample", "new", "final", "copy", "v1", "v2",
                          "the", "our", "my", "a", "an", "of", "and", "more", "format", "formats"}
    EXT_WORDS = {"eml": {"email", "mail", "eml"}, "yaml": {"yaml", "yml"}, "yml": {"yaml", "yml"}, "xml": {"xml"},
                 "rtf": {"rtf"}, "odt": {"odt"}, "pptx": {"pptx", "deck", "slide", "presentation"}, "docx": {"docx", "word"},
                 "md": {"md", "markdown"}, "pdf": {"pdf"}, "txt": {"txt", "text"}, "json": {"json"}, "html": {"html", "page"}}

    def named_documents(self, datasets: list[KnowledgeDataset], q_tokens: set[str]) -> list[KnowledgeDataset]:
        """Documents whose file name the question mentions (all distinctive name words, or one plus its type)."""
        out = []
        for d in datasets:
            if d.kind in {"table", "db_table"}:
                continue
            base = d.name.replace("\\", "/").rsplit("/", 1)[-1]
            stem, _, ext = base.rpartition(".") if "." in base else (base, "", "")
            name_words = {w.rstrip("s") for w in words(stem)} - self.GENERIC_NAME_WORDS
            if not name_words:
                continue
            hit = q_tokens & name_words
            type_hit = bool(q_tokens & self.EXT_WORDS.get(ext.lower(), {ext.lower()}))
            distinctive = len(hit) >= 2 or any(len(w) >= 5 for w in hit)  # "make" (make_sample.py) is too common alone
            if hit and (type_hit or (distinctive and (hit == name_words or len(hit) >= 2))):
                out.append((len(hit) + type_hit, d))
        if not out:
            return []
        best = max(s for s, _ in out)
        return [d for s, d in out if s == best]

    # Quoted terms, or a run of capitalised words/numbers ("Laptop Pro 14", "Acme Corp") not starting the sentence.
    _NAME = re.compile(r"\"([^\"]{2,60})\"|'([^']{2,60})'|(?<!^)(?<![.?!]\s)\b([A-Z][a-zA-Z0-9&-]{2,}(?:\s+(?:[A-Z][a-zA-Z0-9&-]*|\d+)\b)*)")
    _NOT_NAMES = {"What", "Which", "Who", "How", "When", "Where", "Why", "Show", "Give", "List", "Tell", "Total", "Top", "The",
                  "Please", "Can", "Could", "Is", "Are", "Does", "Did", "Our", "My", "And", "Or", "For", "In", "Of", "By", "Q1", "Q2",
                  "Q3", "Q4", "January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
                  "November", "December", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "USD", "EUR"}

    def name_check(self, question: str, und: dict[str, Any], store: DuckStore) -> tuple[list[str], set[str]]:
        """Proper names / quoted terms in the question: (those no table contains, tables that contain the others)."""
        tables = und.get("all_tables") or []
        if not tables:
            return [], set()
        vocab = {w.rstrip("s") for t in tables for w in words(t.name) + words(t.entity or "")}
        vocab |= {w.rstrip("s") for t in tables for c in (t.columns or []) for w in words(c["name"])}
        vocab |= {w.rstrip("s") for w in und.get("concepts", {})}
        names = []
        for m in self._NAME.finditer(question.strip()):
            term = next(g for g in m.groups() if g)
            if term in self._NOT_NAMES or {w.rstrip("s") for w in words(term)} <= vocab:
                continue
            names.append(term)
        missing, found_in = [], {}
        for term in dict.fromkeys(names):
            found = False
            pattern = "%" + term.replace("'", "''").replace("%", "") + "%"
            for t in tables[:25]:
                cols = [c["name"] for c in (t.columns or [])][:60]
                if not cols:
                    continue
                cond = " OR ".join(f"CAST(\"{c}\" AS VARCHAR) ILIKE '{pattern}'" for c in cols)
                try:
                    if run_sql(store, f"SELECT 1 FROM \"{t.name}\" WHERE {cond}", limit=1)["rows"]:
                        found = True
                        found_in.setdefault(t.name, set()).add(term)
                        for c in cols:  # remember the exact column so SQL filters it instead of guessing ids
                            if run_sql(store, f"SELECT 1 FROM \"{t.name}\" WHERE CAST(\"{c}\" AS VARCHAR) ILIKE '{pattern}'", limit=1)["rows"]:
                                und.setdefault("value_locations", {}).setdefault(t.name, {})[term] = c
                                break
                except Exception:  # noqa: BLE001 — an unreadable table must not block the answer
                    found = True
            if not found:
                missing.append(term)
        return missing, found_in

    @staticmethod
    def prefer_tables(db: Session, und: dict[str, Any], found: dict[str, set[str]]) -> None:
        """Rank by how many of the named values a table can reach (itself + join partners): for "Laptop Pro 14 in
        the South", sales_orders (joins products and customers) beats a look-alike table that only has "South"."""
        tables = {t.id: t for t in und["all_tables"]}
        terms_of = {t.id: set(found.get(t.name, set())) for t in tables.values()}
        neighbours: dict[Any, set] = {tid: set() for tid in tables}
        for r in db.scalars(select(DatasetRelationship)):
            if r.left_dataset_id in tables and r.right_dataset_id in tables:
                neighbours[r.left_dataset_id].add(r.right_dataset_id)
                neighbours[r.right_dataset_id].add(r.left_dataset_id)
        cover = {tid: terms_of[tid].union(*(terms_of[n] for n in neighbours[tid])) for tid in tables}
        best = max((len(c) for c in cover.values()), default=0)
        if not best:
            return
        winners = {tid for tid, c in cover.items() if len(c) == best}
        # Tables that hold a named value and join to a winner are needed for the filter (products for "Laptop Pro 14").
        helpers = {n for w in winners for n in neighbours[w] if terms_of[n]} - winners
        ranked = {e["dataset"].id: e for e in und["tables"]}
        for tid in winners | helpers:
            if tid not in ranked:
                ranked[tid] = {"dataset": tables[tid], "score": 0.0, "columns": [], "why": []}
        for tid, e in ranked.items():
            c = cover.get(tid, set())
            if tid in helpers:
                e["score"] = round(e["score"] + 3, 2)
                e["why"].append(f"holds the named value(s) {', '.join(sorted(terms_of[tid]))}")
            elif len(c) == best:
                e["score"] = round(e["score"] + 3 * len(c) + (1 if terms_of.get(tid) else 0), 2)
                e["why"].append(f"reaches the named value(s) {', '.join(sorted(c))}")
            else:
                e["score"] = round(e["score"] * 0.3, 2)
        top = max((ranked[w]["score"] for w in winners if w in ranked), default=0)
        for tid in helpers:  # keep them above the planner's join threshold (45% of the top score)
            ranked[tid]["score"] = max(ranked[tid]["score"], round(top * 0.6, 2))
        und["tables"] = sorted(ranked.values(), key=lambda x: x["score"], reverse=True)[:4]

    def plan(self, db: Session, understanding: dict[str, Any]) -> dict[str, Any]:
        """Primary table first (the one holding the asked-for measure), then only tables joined to it by a
        verified relationship: a table that merely shares a word but cannot be joined would give a wrong answer."""
        ranked = understanding["tables"]
        if not ranked:
            return {"tables": [], "joins": []}
        by_id = {d.id: d for d in understanding["all_tables"]}
        q_tokens = understanding.get("tokens") or set()
        rels = list(db.scalars(select(DatasetRelationship)))

        def col_words(c) -> set[str]:
            return {w.rstrip("s") for w in words(c["name"])}

        def covers(table, token_set) -> set[str]:
            have = set()
            for c in table.columns or []:
                have |= col_words(c)
            return token_set & have

        def exact_measure(table) -> bool:
            return any(c.get("semantic") in {"money", "measure", "percentage"} and col_words(c) <= q_tokens
                       for c in table.columns or [])

        def neighbours(table_id):
            for r in rels:
                if r.left_dataset_id == table_id:
                    yield r.right_dataset_id
                elif r.right_dataset_id == table_id:
                    yield r.left_dataset_id

        top = ranked[0]["score"]
        primary = next((r["dataset"] for r in ranked if exact_measure(r["dataset"]) and r["score"] >= top * 0.5),
                       ranked[0]["dataset"])
        chosen, ids = [primary], {primary.id}
        # Ranked tables that join to what we have (e.g. products for "top products by revenue").
        for r in ranked:
            t = r["dataset"]
            if t.id not in ids and r["score"] >= max(1.5, top * 0.45) and any(n in ids for n in neighbours(t.id)) and len(chosen) < 4:
                chosen.append(t)
                ids.add(t.id)
        # Columns still missing (e.g. "region") come from a one- or two-hop join partner that has them.
        for _ in range(2):
            missing = q_tokens - set().union(*(covers(t, q_tokens) for t in chosen))
            if not missing:
                break
            for table in list(chosen):
                for nb in neighbours(table.id):
                    if nb not in ids and nb in by_id and len(chosen) < 4 and covers(by_id[nb], missing):
                        chosen.append(by_id[nb])
                        ids.add(nb)
        joins = [{"left": by_id[r.left_dataset_id].name, "left_column": r.left_column, "right": by_id[r.right_dataset_id].name,
                  "right_column": r.right_column, "overlap": r.overlap}
                 for r in rels if r.left_dataset_id in ids and r.right_dataset_id in ids
                 and r.left_dataset_id in by_id and r.right_dataset_id in by_id]
        return {"tables": chosen, "joins": joins}

    # ----------------------------------------------------------------- 3. retrieve (schema context)
    @staticmethod
    def schema_context(tables: list[KnowledgeDataset], joins: list[dict[str, Any]]) -> str:
        parts = []
        for t in tables:
            cols = []
            for c in (t.columns or [])[:60]:
                extra = []
                if c.get("semantic"):
                    extra.append(c["semantic"])
                if "min" in c and c.get("min") is not None:
                    extra.append(f"range {c.get('min')}..{c.get('max')}")
                if c.get("samples") and c.get("semantic") in {"dimension", "geo", "text", "identifier", "time", None}:
                    extra.append("e.g. " + ", ".join(repr(s) for s in c["samples"][:4]))
                cols.append(f'  "{c["name"]}" {c["type"]}' + (f"  -- {'; '.join(str(e) for e in extra)}" if extra else ""))
            parts.append(f'TABLE "{t.name}"  -- {t.entity or ""}, {t.row_count} rows, from {t.path}\n' + "\n".join(cols))
        if joins:
            parts.append("JOINS:\n" + "\n".join(f'  "{j["left"]}"."{j["left_column"]}" = "{j["right"]}"."{j["right_column"]}"' for j in joins))
        return "\n\n".join(parts)

    # ----------------------------------------------------------------- 4. execute (SQL generation + repair)
    async def generate_sql(self, question: str, schema: str, previous: str | None = None, error: str | None = None, dialect: str = "DuckDB") -> dict[str, Any]:
        system = (f"You translate a business question into ONE {dialect} SQL SELECT statement. Use only the tables and columns "
                  "listed in SCHEMA, quoting identifiers with double quotes exactly as written. Never modify data, never read "
                  "files. Prefer aggregates (SUM, AVG, COUNT) with GROUP BY and ORDER BY for 'top/by/per' questions, add "
                  "LIMIT 50 for lists, " + ("use date_trunc('month', col) for monthly trends, " if dialect in {"DuckDB", "PostgreSQL"} else "group monthly trends by year and month, ") + "and give result columns clear aliases. "
                  "Answer EVERY part of the question with its own column: 'how many X' is COUNT(*) (or COUNT(DISTINCT x_id)) "
                  "over the X rows, and an alias must name exactly what its expression computes. "
                  'Reply as JSON: {"sql": "...", "explanation": "one sentence on how the query answers the question"}')
        user = f"SCHEMA:\n{schema}\n\nQUESTION: {question}"
        if previous and error:
            user += f"\n\nYour previous SQL failed:\n{previous}\nError: {error}\nReturn corrected SQL."
        response = await self.ollama.chat([{"role": "system", "content": system}, {"role": "user", "content": user}],
                                          temperature=0.0, response_format="json")
        raw = response.get("content") or ""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"(?is)(select|with)\b.+", raw)
            data = {"sql": match.group(0) if match else "", "explanation": ""}
        return {"sql": str(data.get("sql") or "").strip(), "explanation": str(data.get("explanation") or "")[:400]}

    _COUNT_ALIAS = re.compile(r"count\(\s*distinct\s+\"?([a-z_][a-z0-9_]*)\"?\s*\)\s+as\s+\"?([a-z_][a-z0-9_]*)", re.I)

    @classmethod
    def alias_mismatch(cls, sql: str) -> str | None:
        """COUNT(DISTINCT category) AS product_count answers a different question than it claims: send it back."""
        for col, alias in cls._COUNT_ALIAS.findall(sql or ""):
            col_words = {w.rstrip("s") for w in words(col)} - {"id", "key", "code"}
            alias_words = {w.rstrip("s") for w in words(alias)} - {"count", "num", "number", "total", "of", "distinct", "unique", "n"}
            if alias_words and col_words and not (alias_words & col_words):
                return (f"The column {alias} counts distinct {col}, which is not a count of {' '.join(sorted(alias_words))}. "
                        f"Compute each requested value separately (e.g. COUNT(*) for the number of rows) and alias it by what it is.")
        return None

    @staticmethod
    def fallback_sql(question: str, understanding: dict[str, Any], tables: list[KnowledgeDataset]) -> str | None:
        """Deterministic SQL for simple aggregations: <agg>(measure) by <dimension> on the best table."""
        if not tables:
            return None
        t = tables[0]
        q = set(tokens(question))
        cols = t.columns or []
        measures = [c for c in cols if c.get("semantic") in {"money", "measure"}]
        dims = [c for c in cols if c.get("semantic") in {"dimension", "geo"}]
        times = [c for c in cols if c.get("semantic") == "time"]

        def mentioned(cs):
            return [c for c in cs if q & {w.rstrip("s") for w in words(c["name"])} | set(words(c["name"]))]

        measure = (mentioned(measures) or measures or [None])[0]
        dim = (mentioned(dims) or ([] if not q & {"by", "per", "each", "top"} else dims) or [None])[0]
        agg = "AVG" if q & {"average", "avg", "mean"} else "COUNT" if (q & {"count", "many"} and not measure) else "SUM"
        if dim is None and times and q & {"trend", "monthly", "month", "over"}:
            dim_expr, alias = f"date_trunc('month', \"{times[0]['name']}\")", "month"
        elif dim is not None:
            dim_expr, alias = f'"{dim["name"]}"', dim["name"]
        else:
            dim_expr = alias = None
        value = f'{agg}("{measure["name"]}")' if measure and agg != "COUNT" else "COUNT(*)"
        value_alias = f'{agg.lower()}_{measure["name"]}' if measure and agg != "COUNT" else "count"
        if dim_expr:
            order = "1" if alias == "month" else "2 DESC"
            return f'SELECT {dim_expr} AS "{alias}", {value} AS "{value_alias}" FROM "{t.name}" GROUP BY 1 ORDER BY {order} LIMIT 50'
        return f'SELECT {value} AS "{value_alias}" FROM "{t.name}"'

    # ----------------------------------------------------------------- 6. answer
    @staticmethod
    def chart_for(result: dict[str, Any]) -> dict[str, Any] | None:
        cols, rows = result.get("columns") or [], result.get("rows") or []
        if len(cols) < 2 or not rows or len(rows) > 200:
            return None
        num_idx = [i for i in range(len(cols)) if all(isinstance(r[i], (int, float)) or r[i] is None for r in rows)]
        cat_idx = [i for i in range(len(cols)) if i not in num_idx]
        if not num_idx or not cat_idx:
            return None
        x, y = cat_idx[0], num_idx[0]
        is_time = bool(re.search(r"date|month|year|week|day|time|period", cols[x], re.I)) or all(
            re.match(r"\d{4}-\d{2}", str(r[x] or "")) for r in rows[:5])
        kind = "line" if is_time else ("pie" if len(rows) <= 6 and not any((r[y] or 0) < 0 for r in rows) and "share" in " ".join(cols).lower() else "bar")
        return {"type": kind, "x": cols[x], "y": [cols[i] for i in num_idx[:3]], "title": f"{cols[num_idx[0]]} by {cols[x]}"}

    async def summarise(self, question: str, result: dict[str, Any], explanation: str) -> str:
        rows = result.get("rows") or []
        if not rows:
            return "The query ran but returned no rows — the data does not contain matching records."
        preview = [dict(zip(result["columns"], r)) for r in rows[:30]]
        simple = self._simple_summary(result, question)
        if simple:
            return simple
        system = ("You are a data analyst. Answer the question in 2-4 plain-English sentences using ONLY the numbers and "
                  "names in RESULT_ROWS (format numbers with thousands separators, at most 2 decimals). Every comparison you make "
                  "(highest, lowest, leads, most, only, more than, rises with) must be one that FACTS states; when FACTS does not say it, "
                  "leave it out. Do not show arithmetic or formulas, do not invent values, "
                  "no preamble.")
        try:
            response = await self.ollama.chat([{"role": "system", "content": system},
                                               {"role": "user", "content": f"QUESTION: {question}\nHOW: {explanation}\nFACTS (worked out from all rows):\n{self.facts(result)}\nRESULT_ROWS ({result['row_count']} rows{', truncated' if result.get('truncated') else ''}):\n{json.dumps(preview, default=str)[:6000]}"}],
                                              temperature=0.1)
            text = re.sub(r"<think>.*?</think>", "", response.get("content") or "", flags=re.S).strip()
            if text and self.grounded(text, result):
                return text
        except Exception:  # noqa: BLE001 — fall back to a deterministic summary
            pass
        return self._table_summary(result)

    @staticmethod
    def facts(result: dict[str, Any]) -> str:
        """What a reader would compare in these rows, calculated: a small model reads a table badly but repeats a fact well."""
        cols, rows = result.get("columns") or [], result.get("rows") or []
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)  # noqa: E731
        fmt = lambda v: f"{v:,.0f}" if abs(v) >= 100 or float(v).is_integer() else f"{v:,.2f}"  # noqa: E731
        nums = [i for i in range(len(cols)) if any(num(r[i]) for r in rows) and all(num(r[i]) or r[i] is None for r in rows)]
        texts = [i for i in range(len(cols)) if i not in nums]
        lines = []
        for i in nums[:6]:
            have = [r for r in rows if r[i] is not None]
            who = lambda r: ", ".join(str(r[t]) for t in texts[:3]) or "; ".join(f"{cols[k]} {fmt(r[k])}" for k in nums if k != i and r[k] is not None)  # noqa: E731,B023
            hi, lo = max(have, key=lambda r: r[i]), min(have, key=lambda r: r[i])  # noqa: B023
            at = lambda best: " and ".join(dict.fromkeys(who(r) for r in have if r[i] == best[i])) if sum(r[i] == best[i] for r in have) <= 3 else "several rows"  # noqa: E731,B023
            lines.append(f"- {cols[i]}: highest {fmt(hi[i])}" + (f" ({at(hi)})" if at(hi) else "") + f", lowest {fmt(lo[i])}" + (f" ({at(lo)})" if at(lo) else "")
                         + f", average {fmt(sum(r[i] for r in have) / len(have))}")
        pairs = [(r[nums[0]], r[nums[1]]) for r in rows if r[nums[0]] is not None and r[nums[1]] is not None] if len(nums) == 2 else []
        if len(pairs) >= 5:
            mx, my = (sum(p[k] for p in pairs) / len(pairs) for k in (0, 1))
            sx, sy = (sum((p[k] - m) ** 2 for p in pairs) ** 0.5 for k, m in ((0, mx), (1, my)))
            if sx and sy:
                c = sum((a - mx) * (b - my) for a, b in pairs) / (sx * sy)
                lines.append(f"- {cols[nums[0]]} and {cols[nums[1]]}: " + (f"{'rise together' if c > 0 else 'one rises while the other falls'}" if abs(c) >= 0.5
                             else "only a weak relation" if abs(c) >= 0.3 else "no clear relation") + f" (correlation {c:.2f})")
        return "\n".join(lines) or "- none"

    @staticmethod
    def grounded(text: str, result: dict[str, Any]) -> bool:
        """Every sizeable number in the model's answer must come from the result (a cell, a column total or the
        row count). A small model sometimes invents a figure; then the deterministic summary is used instead."""
        rows = result.get("rows") or []
        cells = [v for r in rows for v in r if isinstance(v, (int, float)) and not isinstance(v, bool)]
        cols = len(result.get("columns") or [])
        totals = [sum(r[i] for r in rows if isinstance(r[i], (int, float)) and not isinstance(r[i], bool))
                  for i in range(cols)]
        allowed = cells + totals + [len(rows), result.get("row_count") or 0]
        for raw in re.findall(r"\d[\d,]*(?:\.\d+)?", text):
            try:
                value = float(raw.replace(",", ""))
            except ValueError:
                continue
            if value < 100 and float(value).is_integer():
                continue  # small counts, ranks, years-in-text are not checked
            if not any(abs(value - a) <= max(0.51, abs(a) * 0.005) for a in allowed):
                return False
        return True

    @staticmethod
    def _table_summary(result: dict[str, Any]) -> str:
        """Plain listing of the rows in the order the query returned them (the query's ORDER BY is the ranking)."""
        cols, rows = result.get("columns") or [], result.get("rows") or []
        fmt = lambda v: (f"{v:,.0f}" if abs(v) >= 100 or float(v).is_integer() else f"{v:,.2f}") \
            if isinstance(v, (int, float)) and not isinstance(v, bool) else str(v)
        label_i = next((i for i, c in enumerate(cols) if rows and not isinstance(rows[0][i], (int, float))), None)
        lines = []
        for r in rows[:5]:
            parts = [f"{cols[i].replace('_', ' ')} {fmt(v)}" for i, v in enumerate(r) if i != label_i]
            lines.append((f"{r[label_i]}: " if label_i is not None else "") + ", ".join(parts))
        more = f" ({len(rows) - 5} more in the table)" if len(rows) > 5 else ""
        return f"{result.get('row_count', len(rows))} row(s){more}:\n" + "\n".join(f"- {x}" for x in lines)

    @staticmethod
    def _simple_summary(result: dict[str, Any], question: str = "") -> str | None:
        """Label + number results are summarised exactly, without the model (no rounding slips, instant)."""
        cols, rows = result.get("columns") or [], result.get("rows") or []
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
        fmt = lambda v: f"{v:,.0f}" if abs(v) >= 100 or float(v).is_integer() else f"{v:,.2f}"
        name = lambda c: c.replace("_", " ")
        if len(cols) == 1 and len(rows) == 1 and num(rows[0][0]):
            return f"{name(cols[0]).capitalize()}: {fmt(rows[0][0])}."
        if len(rows) == 1 and all(v is None for v in rows[0]):
            return "No rows match this question in the data, so there is no value to report."
        if len(rows) == 1 and len(cols) > 1 and all(num(v) or v is None for v in rows[0]):
            # One row of several figures ("how many products and categories"): report each by its name.
            return "; ".join(f"{name(c).capitalize()}: {fmt(v) if v is not None else 'none'}" for c, v in zip(cols, rows[0])) + "."
        if len(cols) != 2 or not rows or not all(num(r[1]) for r in rows):
            return None
        dates = [str(r[0]) for r in rows if re.match(r"^\d{4}-\d{2}-\d{2}", str(r[0]))]
        cut = 7 if dates and all(d[8:10] == "01" for d in dates) else 10          # first days only: these are months
        label = lambda v: str(v)[:cut] if str(v) in dates else str(v)
        measure = name(cols[1])
        if re.search(r"date|month|week|day|period|time|year", cols[0], re.I) or re.match(r"^\d{4}-\d{2}", str(rows[0][0])):
            ordered = sorted(rows, key=lambda r: str(r[0]))
            hi, lo = max(ordered, key=lambda r: r[1]), min(ordered, key=lambda r: r[1])
            first, last = ordered[0], ordered[-1]
            change = (last[1] - first[1]) / first[1] * 100 if first[1] else 0
            return (f"{measure.capitalize()} across {len(ordered)} periods ({label(first[0])} to {label(last[0])}): highest in "
                    f"{label(hi[0])} at {fmt(hi[1])}, lowest in {label(lo[0])} at {fmt(lo[1])}. The latest period, "
                    f"{label(last[0])}, is {fmt(last[1])} ({change:+.0f}% vs. the first).")
        ranked = sorted(rows, key=lambda r: r[1], reverse=True)
        total = sum(r[1] for r in rows)
        lead = ranked[0]
        partial = bool(result.get("truncated")) or bool(re.search(r"\b(top|bottom|highest|lowest|best|worst|first|last|most|least|\d+)\b", question, re.I))
        share = ((f" ({lead[1] / total * 100:.0f}% of the {len(rows)} listed, which sum to {fmt(total)})" if partial
                  else f" ({lead[1] / total * 100:.0f}% of the total {fmt(total)})") if total and len(rows) > 1 else "")
        others = ", ".join(f"{label(r[0])} ({fmt(r[1])})" for r in ranked[1:4])
        return (f"{label(lead[0])} leads {measure} with {fmt(lead[1])}{share}"
                + (f", followed by {others}." if others else ".")
                + (f" {len(rows) - 4} more in the table." if len(rows) > 4 else ""))

    async def answer_documents(self, question: str, passages: list[dict[str, Any]]) -> str:
        context = "\n\n".join(f"[{i + 1}] {p['text'][:1200]}" for i, p in enumerate(passages[:4]))
        system = ("Answer from the numbered PASSAGES only and cite them like [1]. If they do not contain the answer, say so. "
                  "2-5 sentences.")
        response = await self.ollama.chat([{"role": "system", "content": system},
                                           {"role": "user", "content": f"QUESTION: {question}\n\nPASSAGES:\n{context}"}], temperature=0.1)
        answer = re.sub(r"<think>.*?</think>", "", response.get("content") or "", flags=re.S).strip()
        # Small models sometimes claim "not in the passages" when it is: if most of the question's key terms are in a
        # passage, ask once more and make the model quote the sentence that answers.
        if re.search(r"\b(no information|not (contain|provide|mention|include|specif)\w*|do(es)? not (contain|say|mention)|cannot be determined)\b",
                     answer, re.I):
            key = set(tokens(question))
            if key and any(len(key & set(tokens(p["text"]))) >= max(1, len(key) // 2) for p in passages[:4]):
                retry = await self.ollama.chat([
                    {"role": "system", "content": "The answer is very likely in the PASSAGES. Find the sentence that answers the "
                                                  "QUESTION, quote it, then answer in 1-3 sentences with a citation like [1]. Only "
                                                  "if no sentence is relevant, say the passages do not contain it."},
                    {"role": "user", "content": f"QUESTION: {question}\n\nPASSAGES:\n{context}"}], temperature=0.0)
                answer = re.sub(r"<think>.*?</think>", "", retry.get("content") or "", flags=re.S).strip() or answer
                if re.search(r"\b(no information|not (contain|provide|mention|include|specif)\w*|do(es)? not (contain|say|mention)|cannot be determined)\b",
                             answer, re.I):
                    quote = self.best_sentence(question, passages[:4])
                    if quote:
                        answer = f"The closest statement in the documents is: “{quote[1]}” [{quote[0]}]"
        return answer or "No answer could be drawn from the documents."

    @staticmethod
    def best_sentence(question: str, passages: list[dict[str, Any]]) -> tuple[int, str] | None:
        """Deterministic extraction: the passage sentence sharing the most key terms with the question."""
        key = {t.rstrip("s") for t in tokens(question)} - {"is", "in", "our", "what", "the", "of", "a", "an", "do", "does"}
        best: tuple[float, int, str] | None = None
        for i, p in enumerate(passages):
            for sent in re.split(r"(?<=[.!?])\s+|\n+", p["text"]):
                sent = sent.strip(" #*-`")
                if len(sent) < 12:
                    continue
                overlap = len(key & {t.rstrip("s") for t in tokens(sent)})
                score = overlap + (0.5 if re.search(r"\d", sent) else 0) - (0.4 if len(sent) < 30 else 0)
                if overlap and (best is None or score > best[0]):
                    best = (score, i + 1, sent[:400])
        return (best[1], best[2]) if best and best[0] >= 1.5 else None

    # ----------------------------------------------------------------- orchestration
    _SPLIT = re.compile(r"(?:[,;]\s*(?:and\s+)?|\s+and\s+|\?\s+)(?=(?:which|what|who|how|where|when|list|show|give)\b)", re.I)

    @classmethod
    def split_question(cls, question: str) -> list[str] | None:
        """'What is our total revenue, and which 3 products sold the most?' asks two things with different shapes
        (one number, a ranking). One SQL query cannot answer both correctly, so each part is answered on its own."""
        pieces = [p.strip(" ,;?") for p in cls._SPLIT.split(question) if p and p.strip(" ,;?")]
        if len(pieces) < 2 or len(pieces) > 3 or any(len(p.split()) < 3 for p in pieces):
            return None
        # "...and how did it change" refers back to the first part: not independent, keep it whole.
        if any(re.search(r"\b(it|its|they|them|their|those|these|that|this)\b", " ".join(p.split()[:4]), re.I) for p in pieces[1:]):
            return None
        return [p + "?" for p in pieces]

    async def ask_parts(self, db: Session, question: str, parts: list[str], asked_by: str, task_id, store: DuckStore,
                        focus: str | None, started: float) -> KnowledgeQuery:
        subs = [await self.ask(db, p, asked_by=asked_by, task_id=task_id, store=store, focus=focus, _part=True) for p in parts]
        if any(s.status != "answered" for s in subs):
            # A part that cannot stand alone ("...and what categories exist?" loses "products") — answer it whole.
            return await self.ask(db, question, asked_by=asked_by, task_id=task_id, store=store, focus=focus, _part=True)
        record =KnowledgeQuery(question=question[:4000], asked_by=asked_by[:120], task_id=task_id)
        record.answer = "\n\n".join(f"**{p.rstrip('?')}**: {s.answer}" for p, s in zip(parts, subs))
        record.status = "answered" if any(s.status == "answered" for s in subs) else subs[0].status
        record.sql = ";\n".join(s.sql for s in subs if s.sql) or None
        # The richest result (most rows) carries the chart and table; the others stay in their own query records.
        best = max((s for s in subs if s.result), key=lambda s: (s.result or {}).get("row_count", 0), default=None)
        record.result = best.result if best else None
        record.plan = {"route": "split", "steps": [{"step": "split", "parts": parts, "queries": [str(s.id) for s in subs]}]}
        ev: dict[str, Any] = {"parts": [{"question": p, "answer": s.answer, "sql": s.sql, "query_id": str(s.id)} for p, s in zip(parts, subs)]}
        for s in subs:
            for k, v in (s.evidence or {}).items():
                if isinstance(v, list):
                    ev.setdefault(k, [])
                    ev[k] += [x for x in v if x not in ev[k]]
        ev["sql"] = record.sql
        ev["rows_returned"] = sum((s.result or {}).get("row_count", 0) for s in subs)
        record.evidence = ev
        record.latency_ms = round((time.perf_counter() - started) * 1000, 1)
        db.add(record)
        db.commit()
        db.refresh(record)
        return record

    async def judge_kind(self, question: str) -> str | None:
        """'numbers' (computed from table rows: totals, counts, rankings, trends, comparisons) or 'text' (what a
        document, policy, note or email says). None when the model cannot answer."""
        schema = {"type": "object", "properties": {"kind": {"type": "string", "enum": ["numbers", "text"]}}, "required": ["kind"]}
        try:
            from agentoodle.llm.decider import configured_decision_model
            r = await self.ollama.chat(
                [{"role": "system", "content": "The person's own data has tables and documents. Does this question need "
                                               "NUMBERS computed from table rows (totals, counts, averages, rankings, trends, "
                                               "comparisons) or what some TEXT says (a policy, procedure, notes, an email, "
                                               "an explanation)? Reply JSON {\"kind\": \"numbers\"|\"text\"}."},
                 {"role": "user", "content": question[:1500]}],
                model=configured_decision_model(), temperature=0.0, response_format=schema, max_tokens=60)
            kind = json.loads(r.get("content") or "{}").get("kind")
            return kind if kind in {"numbers", "text"} else None
        except Exception:  # noqa: BLE001
            return None

    async def ask(self, db: Session, question: str, asked_by: str = "user", task_id=None, store: DuckStore | None = None,
                  focus: str | None = None, _part: bool = False) -> KnowledgeQuery:
        started = time.perf_counter()
        store = store or DuckStore()
        if not _part and (parts := self.split_question(question)):
            return await self.ask_parts(db, question, parts, asked_by, task_id, store, focus, started)
        steps: list[dict[str, Any]] = []
        und = self.understand(db, question, focus=focus)
        if und["tables"] and und["passages"] and not und.get("named_documents"):
            # Both tables and documents could answer: the model judges what the question asks for.
            kind = await self.judge_kind(question)
            if kind:
                und = self.understand(db, question, focus=focus, kind=kind)
                und["kind"] = kind
        steps.append({"step": "understand", "route": und["route"], "concepts": und["concepts"],
                      "candidate_tables": [{"table": r["dataset"].name, "score": r["score"], "columns": r["columns"], "why": r["why"]} for r in und["tables"]],
                      "aggregation": und["aggregation"]})
        record = KnowledgeQuery(question=question[:4000], asked_by=asked_by[:120], task_id=task_id)
        evidence: dict[str, Any] = {"concepts": sorted(und["concepts"])}
        if und["route"] == "none":
            record.status = "no_data"
            record.answer = ("I could not find data or documents related to this question in the connected knowledge sources. "
                             "Add the folder that holds the files under Knowledge → Sources and scan it.")
        elif und["route"] == "documents":
            passages = und["passages"]
            steps.append({"step": "retrieve", "passages": len(passages)})
            ds = {d.id: d for d in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.id.in_([p["dataset_id"] for p in passages])))}
            record.answer = await self.answer_documents(question, passages)
            evidence["passages"] = [{"n": i + 1, "document": ds[p["dataset_id"]].name if p["dataset_id"] in ds else "", "score": p["score"],
                                     "pointer": p["pointer"], "text": p["text"][:700]} for i, p in enumerate(passages[:4])]
            record.status = "answered"
        elif (names := self.name_check(question, und, store))[0]:
            missing = names[0]
            # The question names something (a place, product, customer…) that no table contains: answering from other rows
            # would be a made-up number, so say what is missing instead.
            steps.append({"step": "check_names", "missing": missing})
            record.status = "no_data"
            record.answer = (f"Your connected data has no record of {', '.join(repr(m) for m in missing)} — I searched every table "
                             f"({', '.join(t.name for t in und['all_tables'][:8])}). I won't estimate it from unrelated rows. "
                             "Add a file that contains it under Knowledge Layer, or ask me to research it on the web.")
        else:
            if names[1]:
                self.prefer_tables(db, und, names[1])
                steps.append({"step": "check_names", "found_in": sorted(names[1])})
            plan = self.plan(db, und)
            tables = plan["tables"]
            schema = self.schema_context(tables, plan["joins"])
            locs = und.get("value_locations") or {}
            hints = [f"'{term}' is a value of \"{t.name}\".\"{col}\"" for t in tables for term, col in (locs.get(t.name) or {}).items()]
            if hints:
                schema += ("\nVALUES NAMED IN THE QUESTION (filter on exactly these columns, joining to their tables; never guess ids "
                           "or codes, and add no filters the question does not ask for):\n- " + "\n- ".join(hints))
            steps.append({"step": "plan", "tables": [t.name for t in tables], "joins": plan["joins"]})
            known = {t.name for t in und["all_tables"]}
            sql, explanation, result, error = None, "", None, None
            attempt_sql, attempt_error = None, None
            for attempt in range(3):
                try:
                    generated = await self.generate_sql(question, schema, attempt_sql, attempt_error)
                    attempt_sql = generated["sql"]
                    explanation = generated["explanation"]
                    candidate = validate_sql(attempt_sql, known)
                    mismatch = self.alias_mismatch(candidate)
                    if mismatch and attempt < 2:
                        raise ValueError(mismatch)
                    result = run_sql(store, candidate)
                    sql = candidate
                    steps.append({"step": "execute", "attempt": attempt + 1, "ok": True, "rows": result["row_count"]})
                    break
                except Exception as exc:  # noqa: BLE001 — feed the error back for a repair
                    attempt_error = str(exc)[:500]
                    steps.append({"step": "execute", "attempt": attempt + 1, "ok": False, "error": attempt_error, "sql": attempt_sql})
            if result is None:
                fallback = self.fallback_sql(question, und, tables)
                if fallback:
                    try:
                        sql = validate_sql(fallback, known)
                        result = run_sql(store, sql)
                        explanation = "Deterministic aggregation chosen from the ontology (the model could not produce valid SQL)."
                        steps.append({"step": "fallback", "ok": True, "rows": result["row_count"]})
                    except Exception as exc:  # noqa: BLE001
                        error = str(exc)[:500]
                        steps.append({"step": "fallback", "ok": False, "error": error})
            if result is None:
                record.status = "failed"
                record.answer = f"I could not build a valid query for this question. Last error: {attempt_error or error}"
                record.sql = attempt_sql
            else:
                steps.append({"step": "validate", "rows": result["row_count"], "empty": result["row_count"] == 0,
                              "truncated": result["truncated"]})
                record.sql = sql
                record.result = {**result, "rows": result["rows"][:500]}
                record.answer = await self.summarise(question, result, explanation)
                record.status = "answered" if result["row_count"] else "empty"
                chart = self.chart_for(result)
                if chart:
                    record.result["chart"] = chart
            evidence.update({
                "tables": [{"table": t.name, "entity": t.entity, "file": t.path, "sheet": t.sheet, "rows": t.row_count} for t in tables],
                "joins": plan["joins"], "explanation": explanation, "sql": record.sql,
                "rows_returned": (record.result or {}).get("row_count", 0),
            })
            if und["passages"] and und["passages"][0]["score"] >= 3:
                ds = {d.id: d for d in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.id.in_([p["dataset_id"] for p in und["passages"][:2]])))}
                evidence["related_passages"] = [{"document": ds[p["dataset_id"]].name if p["dataset_id"] in ds else "", "pointer": p["pointer"],
                                                 "text": p["text"][:400]} for p in und["passages"][:2]]
        record.plan = {"route": und["route"], "steps": steps}
        record.evidence = evidence
        record.latency_ms = round((time.perf_counter() - started) * 1000, 1)
        db.add(record)
        db.commit()
        db.refresh(record)
        return record


engine = QueryEngine()


def serialize(q: KnowledgeQuery) -> dict[str, Any]:
    return {"id": str(q.id), "question": q.question, "status": q.status, "answer": q.answer, "sql": q.sql,
            "result": q.result or {}, "evidence": q.evidence or {}, "plan": q.plan or {}, "asked_by": q.asked_by,
            "task_id": str(q.task_id) if q.task_id else None, "latency_ms": q.latency_ms, "created_at": q.created_at}
