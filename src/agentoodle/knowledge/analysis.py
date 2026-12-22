"""In-chat analysis: one question -> answer + chart + table + evidence; a dashboard request -> several panels.

The orchestrator uses this when the decision engine says *analyze* / *dashboard*: no agents or workflow are
created — the query engine answers directly from the local data and documents it already knows.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.knowledge.planner import engine, serialize
from agentoodle.llm.ollama import OllamaClient
from agentoodle.models import DatasetRelationship, KnowledgeDataset

DASHBOARD_WORDS = re.compile(r"\b(dashboard|overview|kpis?|charts|report on|summary of|summari[sz]e (my|our|the) data)\b", re.I)


def catalog_text(db: Session, limit: int = 12) -> str:
    rows = []
    for d in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.status == "ready").limit(limit)):
        if d.kind == "table":
            cols = ", ".join(f"{c['name']}:{c.get('semantic') or ''}" for c in (d.columns or [])[:14])
            rows.append(f"- table {d.name} ({d.row_count} rows): {cols}")
        elif d.kind != "db_table":                              # connected databases are listed with the data sources
            rows.append(f"- document {d.name}")
    return "\n".join(rows) or "(no data sources scanned yet)"


def _dashboard_plan(db: Session, topic: str) -> tuple[list[str], str | None]:
    """Questions built from the ontology, focused on the table the request is about and the facets it names
    ("by region, top products, monthly trend, customer segment"). Never invents filters or periods."""
    tables = [d for d in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.kind == "table", KnowledgeDataset.status == "ready"))]
    if not tables:
        return [], None
    by_id = {t.id: t for t in tables}
    fact = None
    try:  # the table the request is about, preferring one that carries money
        ranked = [r["dataset"] for r in engine.understand(db, topic)["tables"]]
        fact = next((t for t in ranked if any(c.get("semantic") == "money" for c in t.columns or [])), ranked[0] if ranked else None)
    except Exception:  # noqa: BLE001
        pass
    if fact is None or fact.id not in by_id:
        facts = [t for t in tables if any(c.get("semantic") == "money" for c in t.columns or [])] or tables
        fact = max(facts, key=lambda t: t.row_count)
    cols = fact.columns or []
    money = [c["name"] for c in cols if c.get("semantic") == "money" and "target" not in c["name"]]
    prompt_words = set(re.findall(r"[a-z]+", topic.lower()))
    rank = lambda n: (not (set(n.lower().split("_")) & prompt_words),
                      not re.search(r"revenue|amount|sales|total|value", n, re.I), bool(re.search(r"unit|price|cost|discount", n, re.I)))
    measure = sorted(money, key=rank)[0] if money else next((c["name"] for c in cols if c.get("semantic") == "measure"), None)
    timecol = next((c["name"] for c in cols if c.get("semantic") == "time"), None)
    rels = list(db.scalars(select(DatasetRelationship)))
    joined = [by_id[i] for i in {r.right_dataset_id if r.left_dataset_id == fact.id else r.left_dataset_id for r in rels
                                 if fact.id in (r.left_dataset_id, r.right_dataset_id)} if i in by_id]
    scope = [fact, *joined]
    dims = [c["name"] for t in scope for c in t.columns or [] if c.get("semantic") in {"dimension", "geo"}]
    names = {t.name: next((c["name"] for c in t.columns or [] if c["name"].endswith("_name") or c["name"] == "name"), None) for t in joined}
    label = measure.replace("_", " ") if measure else "records"
    total = f"What is the total {label}?" if measure else f"How many rows are in {fact.name.replace('_', ' ')}?"
    low = topic.lower()
    word = lambda w: re.sub(r"(ies)$", "y", re.sub(r"(?<!s)s$", "", w))
    asked: list[str] = []
    if re.search(r"\b(trend|monthly|over time|by month|per month|weekly|daily)\b", low) and timecol and measure:
        asked.append(f"What is the monthly {label} trend?")
    for m in re.finditer(r"\btop\s+(\d+\s+)?([a-z_]+)", low):
        thing = word(m.group(2))
        for t in joined:
            if names.get(t.name) and (thing in t.name or thing in names[t.name]):
                asked.append(f"Which {(m.group(1) or '5 ').strip()} {thing.replace('_', ' ')}s have the highest {label}?")
                break
    for dim in dims:
        dim_words = dim.lower().split("_")
        if dim in names.values() and any(q.startswith("Which ") for q in asked):
            continue  # "top products" already covers the product-name breakdown
        if any(re.search(rf"\b{re.escape(w)}s?\b", low) for w in dim_words if len(w) > 2 and w != "name") and dim not in {"status"}:
            q = f"What is the total {label} by {dim.replace('_', ' ')}?"
            if q not in asked:
                asked.append(q)
    if len(asked) >= 2:
        return [total, *asked][:6], fact.name
    qs = [total]
    if timecol and measure:
        qs.append(f"What is the monthly {label} trend?")
    for dim in [d for d in dims if d not in {"status", "quarter"}][:2]:
        qs.append(f"What is the total {label} by {dim.replace('_', ' ')}?")
    name_t = next((t for t in joined if names.get(t.name)), None)
    if name_t and measure:
        qs.append(f"Which 5 {name_t.name.rstrip('s').replace('_', ' ')}s have the highest {label}?")
    return qs[:5], fact.name


def _deterministic_questions(db: Session, topic: str) -> list[str]:
    return _dashboard_plan(db, topic)[0]


async def dashboard_questions(db: Session, prompt: str) -> tuple[list[str], str | None]:
    """Up to 6 focused questions for a dashboard. Ontology first (grounded, never invents periods or filters);
    the model is asked only when the ontology can't produce enough."""
    qs, focus = _dashboard_plan(db, prompt)
    if len(qs) >= 3:
        return qs, focus
    schema = {"type": "object", "properties": {"title": {"type": "string"},
                                               "questions": {"type": "array", "items": {"type": "string"}}},
              "required": ["questions"]}
    try:
        response = await OllamaClient().chat(
            [{"role": "system", "content": "You design analytics dashboards. Given the user's request and the available data, "
              "return 4 or 5 short questions (one chart each) answerable with SQL over these tables: one headline total, one "
              "trend over time if dates exist, and breakdowns by useful dimensions. Use only the column vocabulary; do not "
              "invent dates, periods or filter values. JSON: {\"title\": \"...\", \"questions\": [\"...\"]}"},
             {"role": "user", "content": f"REQUEST: {prompt}\nDATA:\n{catalog_text(db)}"}],
            temperature=0.2, response_format=schema, max_tokens=500)
        data = json.loads(response.get("content") or "{}")
        llm = [str(q).strip() for q in data.get("questions") or [] if str(q).strip()][:5]
        if len(llm) >= 3:
            return llm, focus
    except Exception:  # noqa: BLE001
        pass
    return qs, focus


async def analyze(db: Session, prompt: str) -> dict[str, Any]:
    q = serialize(await engine.ask(db, prompt, asked_by="orchestrator"))
    return {"kind": "analysis", "message": q["answer"], "analysis": q}


async def dashboard(db: Session, prompt: str) -> dict[str, Any]:
    questions, focus = await dashboard_questions(db, prompt)
    if not questions:
        return {"kind": "answer", "message": "There is no scanned data to build a dashboard from yet. Add a folder under Knowledge → Sources."}
    panels = []
    for question in questions:  # sequential: one local model, and each panel is stored with its own evidence
        panels.append(serialize(await engine.ask(db, question, asked_by="orchestrator", focus=focus)))
    ok = [p for p in panels if p["status"] == "answered"]
    title = re.sub(r"^(please\s+)?(create|build|make|show|give)\s+(me\s+)?(a|an|the)?\s*", "", prompt, flags=re.I).strip(" .?") or "Dashboard"
    summary = " ".join(p["answer"].split(". ")[0].rstrip(".") + "." for p in ok[:3])
    return {"kind": "dashboard", "message": f"**{title[:1].upper() + title[1:80]}** — {len(ok)} of {len(panels)} panels answered from your data. {summary}",
            "dashboard": {"title": title[:120], "panels": panels}}


async def ask_many(db: Session, questions: list[str]) -> list[dict[str, Any]]:
    return [serialize(await engine.ask(db, q, asked_by="orchestrator")) for q in questions]


def matches_data(db: Session, prompt: str) -> dict[str, Any]:
    """Cheap, deterministic signal for the decision engine: does this prompt hit known tables/documents?"""
    try:
        und = engine.understand(db, prompt)
    except Exception:  # noqa: BLE001
        return {"route": "none", "tables": [], "score": 0}
    return {"route": und["route"], "tables": [r["dataset"].name for r in und["tables"][:3]],
            "score": und["tables"][0]["score"] if und["tables"] else 0,
            "doc_score": und["passages"][0]["score"] if und["passages"] else 0,
            "dashboard": bool(DASHBOARD_WORDS.search(prompt))}


__all__ = ["analyze", "dashboard", "matches_data", "catalog_text", "ask_many", "asyncio"]
