"""In-chat analysis: one question -> answer + chart + table + evidence; a dashboard request -> several panels.

The orchestrator uses this when the decision engine says *analyze* / *dashboard*: no agents or workflow are
created — the query engine answers directly from the local data and documents it already knows.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.knowledge.planner import engine, serialize
from agentoodle.models import KnowledgeDataset



def catalog_text(db: Session, limit: int = 12) -> str:
    rows = []
    for d in db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.status == "ready").limit(limit)):
        if d.kind == "table":
            cols = ", ".join(f"{c['name']}:{c.get('semantic') or ''}" for c in (d.columns or [])[:14])
            rows.append(f"- table {d.name} ({d.row_count} rows): {cols}")
        elif d.kind != "db_table":                              # connected databases are listed with the data sources
            rows.append(f"- document {d.name}")
    return "\n".join(rows) or "(no data sources scanned yet)"


def _plain_questions(fact: KnowledgeDataset) -> list[str]:
    """Without the model: the total, the trend and two breakdowns that the kinds of this table's columns allow."""
    kinds: dict[str, list[str]] = {}
    for c in fact.columns or []:
        kinds.setdefault(c.get("semantic") or "", []).append(str(c.get("called") or c["name"]).replace("_", " "))
    figure = next(iter(kinds.get("money", []) + kinds.get("measure", [])), None)
    label = f"total {figure}" if figure else "number of rows"
    return [f"What is the {label} in {fact.name.replace('_', ' ')}?", *([f"What is the monthly trend of the {label}?"] if kinds.get("time") else []),
            *(f"What is the {label} by {d}?" for d in (kinds.get("dimension", []) + kinds.get("geo", []))[:2])]


async def dashboard_questions(db: Session, prompt: str) -> tuple[list[str], str | None]:
    """Up to 6 questions for a dashboard, one chart each: the model reads which table the request is about and what it wants to see of it."""
    from agentoodle.llm.judge import ask

    tables = list(db.scalars(select(KnowledgeDataset).where(KnowledgeDataset.kind == "table", KnowledgeDataset.status == "ready")))
    if not tables:
        return [], None
    picked = (await engine.read(db, prompt)).get("tables") or [r["dataset"].name for r in engine.understand(db, prompt)["tables"]]
    fact = next((t for name in picked for t in tables if t.name == name), None) or max(tables, key=lambda t: t.row_count)
    said = await ask("You design analytics dashboards. Given REQUEST and DATA, return 4 to 6 short questions, one chart each, answerable with SQL over these tables: one headline "
                     "total, one trend over time if there are dates, and breakdowns. What REQUEST names comes first (a trend, a top 5, a breakdown). Use only what the columns hold; "
                     "never invent dates, periods or filter values. The main table is MAIN. JSON {\"questions\": [\"...\"]}",
                     f"REQUEST: {prompt[:1500]}\nMAIN: {fact.name}\nDATA:\n{catalog_text(db)}",
                     {"type": "object", "properties": {"questions": {"type": "array", "maxItems": 6, "items": {"type": "string"}}}, "required": ["questions"]}, max_tokens=500) or {}
    asked = list(dict.fromkeys(q.strip() for q in said.get("questions") or [] if isinstance(q, str) and q.strip()))
    return (asked if len(asked) >= 3 else _plain_questions(fact)), fact.name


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
            "doc_score": und["passages"][0]["score"] if und["passages"] else 0}


__all__ = ["analyze", "dashboard", "matches_data", "catalog_text", "ask_many", "asyncio"]
