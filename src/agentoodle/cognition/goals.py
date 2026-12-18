"""Phase 2 — long-term goals: objective -> project -> milestone -> task, with progress measured from OBSERVATIONS.

A goal's criteria are checks the core can evaluate itself, so progress is never self-reported:
  {"type": "fact", "entity": ["project", "C:/code/app"], "predicate": "uncommitted_changes", "at_most": 0}
  {"type": "fact", "entity": [...], "predicate": "exists", "equals": true}
  {"type": "file_exists", "path": "C:/code/app/README.md"}
  {"type": "children_done"}                      every sub-goal is done
  {"type": "manual", "done": false}              the owner ticks it
The goal's `envelope` says what may be done for it without asking ({"may": ["suggest", "research"], "never": [...]});
its entities define the "goal field" that attention uses to judge what is relevant.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition import memory as mem
from agentoodle.cognition.models import Goal, utcnow

LEVELS = ("objective", "project", "milestone", "task")


def _aware(dt: datetime | None) -> datetime | None:
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def create(db: Session, title: str, *, level: str = "project", parent_id: uuid.UUID | None = None, description: str = "",
           criteria: list[dict[str, Any]] | None = None, envelope: dict[str, Any] | None = None,
           entities: list[Any] | None = None, priority: int = 3, due: datetime | None = None, review_hours: int = 24,
           created_by: str = "owner") -> Goal:
    ents = [mem.resolve(db, tuple(e) if isinstance(e, list) else e) for e in (entities or [])]
    g = Goal(title=title[:300], level=level if level in LEVELS else "task", parent_id=parent_id, description=description,
             criteria=list(criteria or []), envelope=dict(envelope or {"may": ["suggest"]}),
             entity_ids=[str(e.id) for e in ents if e is not None], priority=max(1, min(5, int(priority))), due=due,
             review_hours=max(1, int(review_hours)), created_by=created_by)
    db.add(g)
    db.flush()
    node = mem.entity(db, "goal", str(g.id), g.title)
    for e in ents:
        if e is not None:
            mem.assert_fact(db, node, "about", e, source="goals", functional=False)
    if parent_id:
        mem.assert_fact(db, node, "part_of", ("goal", str(parent_id)), source="goals")
    return g


def children(db: Session, goal: Goal) -> list[Goal]:
    return list(db.scalars(select(Goal).where(Goal.parent_id == goal.id)))


def check(db: Session, goal: Goal, c: dict[str, Any]) -> bool | None:
    """True / False for an observable criterion; None when it cannot be evaluated (counts as not met)."""
    t = c.get("type")
    if t == "manual":
        return bool(c.get("done"))
    if t == "children_done":
        kids = children(db, goal)
        return bool(kids) and all(k.status == "done" for k in kids)
    if t == "file_exists":
        return os.path.exists(str(c.get("path") or ""))
    if t == "fact":
        ref = c.get("entity")
        ent = mem.resolve(db, tuple(ref)) if isinstance(ref, (list, tuple)) else mem.resolve(db, ref)
        if ent is None:
            return None
        facts = mem.facts_about(db, ent, predicate=str(c.get("predicate") or ""), both_directions=False)
        if not facts:
            return None
        v = facts[-1].value
        try:
            if "equals" in c:
                return v == c["equals"]
            if "at_least" in c:
                return float(v) >= float(c["at_least"])
            if "at_most" in c:
                return float(v) <= float(c["at_most"])
        except (TypeError, ValueError):
            return None
        return bool(v)
    return None


def evaluate(db: Session, goal: Goal) -> float:
    """Recompute progress from observations; a goal whose criteria are all met is done."""
    crit = list(goal.criteria or [])
    if not crit:
        kids = children(db, goal)
        if kids:
            goal.progress = sum(evaluate(db, k) if k.status != "done" else 1.0 for k in kids) / len(kids)
        return goal.progress
    results = [check(db, goal, c) for c in crit]
    goal.progress = sum(1 for r in results if r) / len(results)
    if goal.status == "active" and all(results):
        goal.status = "done"
        mem.record(db, "core", "goal.done", f"Goal reached: {goal.title}", {"goal_id": str(goal.id)},
                   entities=[("goal", str(goal.id), goal.title)], severity=2)
    return goal.progress


def active(db: Session) -> list[Goal]:
    return list(db.scalars(select(Goal).where(Goal.status == "active").order_by(Goal.priority.desc())))


def review_due(db: Session) -> list[Goal]:
    now = utcnow()
    return [g for g in active(db) if g.last_review is None or _aware(g.last_review) + timedelta(hours=g.review_hours) <= now]


def field(db: Session) -> dict[str, float]:
    """The goal field: how relevant each entity is to the active goals (priority-weighted, spread through the graph)."""
    seeds: dict[uuid.UUID, float] = {}
    for g in active(db):
        w = g.priority / 5.0
        for eid in g.entity_ids or []:
            try:
                u = uuid.UUID(eid)
            except ValueError:
                continue
            seeds[u] = max(seeds.get(u, 0.0), w)
    if not seeds:
        return {}
    spread = mem.spread(db, seeds, hops=2, decay=0.6, cap=400)
    top = max(spread.values()) or 1.0
    return {str(k): min(1.0, v / top) for k, v in spread.items()}


DECOMPOSE = """Break one goal of the person into the next 2-5 concrete sub-goals. Each must be checkable from what a
computer can observe (files, git state, facts already known) or else marked manual. Reply JSON only:
{"subgoals": [{"title": "...", "level": "milestone|task", "description": "...",
  "criteria": [{"type": "file_exists", "path": "..."} | {"type": "manual", "done": false}]}],
 "note": "one line on the plan"}"""


async def decompose(db: Session, goal: Goal, chat) -> list[Goal]:
    """Ask the planning model for the next sub-goals (used on review when a goal has none open)."""
    context = mem.recall_text(db, goal.title + " " + goal.description, limit=8)
    try:
        r = await chat([{"role": "system", "content": DECOMPOSE},
                        {"role": "user", "content": f"GOAL: {goal.title}\n{goal.description}\nWHAT IS KNOWN:\n{context or '(little)'}"}])
        data = json.loads(r.get("content") or "{}")
    except Exception:  # noqa: BLE001
        return []
    made = []
    for s in (data.get("subgoals") or [])[:5]:
        if not isinstance(s, dict) or not str(s.get("title") or "").strip():
            continue
        crit = [c for c in (s.get("criteria") or []) if isinstance(c, dict) and c.get("type") in {"file_exists", "manual", "fact"}]
        made.append(create(db, str(s["title"]), level=str(s.get("level") or "task"), parent_id=goal.id,
                           description=str(s.get("description") or ""), criteria=crit or [{"type": "manual", "done": False}],
                           envelope=goal.envelope, priority=goal.priority, created_by="core",
                           entities=[uuid.UUID(e) for e in goal.entity_ids or []]))
    if data.get("note"):
        goal.notes = list(goal.notes or [])[-19:] + [f"{utcnow():%Y-%m-%d}: {str(data['note'])[:300]}"]
    return made


def as_dict(g: Goal) -> dict[str, Any]:
    return {"id": str(g.id), "parent_id": str(g.parent_id) if g.parent_id else None, "level": g.level, "title": g.title,
            "description": g.description, "criteria": g.criteria, "envelope": g.envelope, "status": g.status,
            "progress": round(g.progress, 2), "priority": g.priority, "due": g.due.isoformat() if g.due else None,
            "review_hours": g.review_hours, "last_review": g.last_review.isoformat() if g.last_review else None,
            "notes": (g.notes or [])[-5:], "created_by": g.created_by}


def tree(db: Session) -> list[dict[str, Any]]:
    rows = list(db.scalars(select(Goal).order_by(Goal.created_at)))
    by_parent: dict[str | None, list[Goal]] = {}
    for g in rows:
        by_parent.setdefault(str(g.parent_id) if g.parent_id else None, []).append(g)

    def build(g: Goal) -> dict[str, Any]:
        return {**as_dict(g), "children": [build(c) for c in by_parent.get(str(g.id), [])]}

    return [build(g) for g in by_parent.get(None, [])]
