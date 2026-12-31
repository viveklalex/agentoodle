"""Cognitive core API: memory graph, watched folders, goals, suggestions, reasoning, skills, undo, autonomy."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition import attention, autonomy, goals, kernel, memory as mem, perception, proactive, reasoning, skills, undo
from agentoodle.cognition.models import Entity, Goal, Skill
from agentoodle.db import get_db

router = APIRouter(prefix="/api/v1/cognition", tags=["cognition"])


def _uuid(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc


@router.get("/status")
def status(db: Session = Depends(get_db)) -> dict[str, Any]:
    return kernel.status(db)


@router.post("/step")
async def step(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Run one kernel step now (normally the Overseer runs it every minute)."""
    return await kernel.kernel.step(db)


# ---------------------------------------------------------------------------------------------- memory graph
@router.get("/recall")
def recall(q: str, limit: int = 12, db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"items": mem.recall(db, q, limit=max(1, min(50, limit)))}


@router.get("/entities")
def entities(kind: str | None = None, q: str | None = None, limit: int = 50, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    stmt = select(Entity).where(Entity.merged_into.is_(None))
    if kind:
        stmt = stmt.where(Entity.kind == kind)
    if q:
        stmt = stmt.where(Entity.name.ilike(f"%{q}%"))
    rows = db.scalars(stmt.order_by(Entity.activation.desc()).limit(max(1, min(200, limit))))
    return [{"id": str(e.id), "kind": e.kind, "key": e.key, "name": e.name, "activation": round(e.activation or 0, 3),
             "last_seen": e.last_seen.isoformat() if e.last_seen else None} for e in rows]


@router.get("/entities/{entity_id}")
def entity(entity_id: str, as_of: datetime | None = None, db: Session = Depends(get_db)) -> dict[str, Any]:
    e = db.get(Entity, _uuid(entity_id))
    if e is None:
        raise HTTPException(status_code=404, detail="not found")
    facts = mem.facts_about(db, e, as_of=as_of)
    return {"id": str(e.id), "kind": e.kind, "key": e.key, "name": e.name, "aliases": e.aliases or [],
            "facts": [{"id": str(f.id), "text": mem.describe(db, f), "predicate": f.predicate, "confidence": f.confidence,
                       "valid_from": f.valid_from.isoformat() if f.valid_from else None,
                       "valid_to": f.valid_to.isoformat() if f.valid_to else None, "source": f.source} for f in facts]}


@router.get("/workspace")
def workspace(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return attention.workspace_view(db)


class Roots(BaseModel):
    paths: list[str] = Field(default_factory=list)


@router.get("/watch")
def watch(db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"roots": perception.roots(db)}


@router.put("/watch")
def set_watch(body: Roots, db: Session = Depends(get_db)) -> dict[str, Any]:
    roots = perception.set_roots(db, body.paths)
    db.commit()
    return {"roots": roots}


# ---------------------------------------------------------------------------------------------- goals
class GoalIn(BaseModel):
    title: str
    level: str = "project"
    parent_id: str | None = None
    description: str = ""
    criteria: list[dict[str, Any]] = Field(default_factory=list)
    envelope: dict[str, Any] | None = None
    entities: list[Any] = Field(default_factory=list)
    priority: int = 3
    due: datetime | None = None
    review_hours: int = 24


class GoalPatch(BaseModel):
    status: str | None = None
    priority: int | None = None
    criteria: list[dict[str, Any]] | None = None
    envelope: dict[str, Any] | None = None
    due: datetime | None = None


@router.get("/goals")
def goal_tree(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return goals.tree(db)


@router.post("/goals")
def create_goal(body: GoalIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    g = goals.create(db, body.title, level=body.level, parent_id=_uuid(body.parent_id) if body.parent_id else None,
                     description=body.description, criteria=body.criteria, envelope=body.envelope, entities=body.entities,
                     priority=body.priority, due=body.due, review_hours=body.review_hours)
    goals.evaluate(db, g)
    db.commit()
    return goals.as_dict(g)


@router.patch("/goals/{goal_id}")
def patch_goal(goal_id: str, body: GoalPatch, db: Session = Depends(get_db)) -> dict[str, Any]:
    g = db.get(Goal, _uuid(goal_id))
    if g is None:
        raise HTTPException(status_code=404, detail="not found")
    if body.status in {"active", "paused", "done", "dropped"}:
        g.status = body.status
    if body.priority is not None:
        g.priority = max(1, min(5, body.priority))
    if body.criteria is not None:
        g.criteria = body.criteria
    if body.envelope is not None:
        g.envelope = body.envelope
    if body.due is not None:
        g.due = body.due
    goals.evaluate(db, g)
    db.commit()
    return goals.as_dict(g)


# ---------------------------------------------------------------------------------------------- suggestions
@router.get("/suggestions")
def suggestions(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return proactive.open_suggestions(db)


class Answer(BaseModel):
    accepted: bool


@router.post("/suggestions/{suggestion_id}/feedback")
def answer(suggestion_id: str, body: Answer, db: Session = Depends(get_db)) -> dict[str, Any]:
    s = proactive.feedback(db, _uuid(suggestion_id), body.accepted)
    if s is None:
        raise HTTPException(status_code=404, detail="not found")
    db.commit()
    return proactive.as_dict(s)


# ---------------------------------------------------------------------------------------------- reasoning
class Question(BaseModel):
    question: str
    domain: str = "general"
    hypotheses: list[dict[str, Any]]


class Evidence(BaseModel):
    supports: bool
    weight: float = 2.0
    text: str
    source: str = ""


@router.post("/hypotheses")
def open_question(body: Question, db: Session = Depends(get_db)) -> dict[str, Any]:
    gid = reasoning.open_question(db, body.question, body.hypotheses, body.domain)
    db.commit()
    return {"group_id": str(gid), "hypotheses": [reasoning.as_dict(h) for h in reasoning.group(db, gid)],
            "next_test": reasoning.next_test(db, gid)}


@router.get("/hypotheses/{group_id}")
def hypotheses(group_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    gid = _uuid(group_id)
    return {"hypotheses": [reasoning.as_dict(h) for h in reasoning.group(db, gid)], "next_test": reasoning.next_test(db, gid)}


@router.post("/hypotheses/item/{hyp_id}/evidence")
def evidence(hyp_id: str, body: Evidence, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        h = reasoning.add_evidence(db, _uuid(hyp_id), body.supports, body.weight, body.text, body.source)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    db.commit()
    return reasoning.as_dict(h)


@router.post("/hypotheses/item/{hyp_id}/resolve")
def resolve(hyp_id: str, true: bool, db: Session = Depends(get_db)) -> dict[str, Any]:
    reasoning.resolve(db, _uuid(hyp_id), true)
    db.commit()
    return {"ok": True}


@router.get("/scoreboard")
def scoreboard(db: Session = Depends(get_db)) -> dict[str, Any]:
    return reasoning.scoreboard(db)


# ---------------------------------------------------------------------------------------------- skills, undo, autonomy
@router.get("/skills")
def skill_list(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return [{"id": str(s.id), "name": s.name, "kind": s.kind, "params": s.params, "steps": s.steps, "runs": s.runs,
             "successes": s.successes, "status": s.status} for s in db.scalars(select(Skill).order_by(Skill.runs.desc()))]


@router.post("/skills/{skill_id}/retire")
def retire_skill(skill_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    s = db.get(Skill, _uuid(skill_id))
    if s is None:
        raise HTTPException(status_code=404, detail="not found")
    s.status = "retired"
    db.commit()
    return {"ok": True}


@router.get("/snapshots")
def snapshots(task_id: str | None = None, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return undo.recent(db, task_id=task_id)


@router.post("/snapshots/{snapshot_id}/restore")
def restore(snapshot_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    result = undo.restore(db, _uuid(snapshot_id))
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("error"))
    db.commit()
    return result


@router.get("/autonomy")
def autonomy_table(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    return autonomy.table(db)


class Ceiling(BaseModel):
    ceiling: int


@router.put("/autonomy/{action}")
def set_ceiling(action: str, body: Ceiling, db: Session = Depends(get_db)) -> dict[str, Any]:
    row = autonomy.set_ceiling(db, action, body.ceiling)
    db.commit()
    return {"action": row.action, "level": row.level, "ceiling": row.ceiling}


# ---------------------------------------------------------------------------------------------- coding-agent histories, CASS
@router.get("/history/sources")
def history_sources() -> dict[str, Any]:
    from agentoodle.cognition import cass, cass_install, histories

    rem = histories.remote()
    return {"agents": rem.discover() if rem else histories.discover(), "cass": cass.health() if cass.available() else
            {"available": False}, "cass_install": cass_install.status()}


class HistorySync(BaseModel):
    agents: list[str] | None = None
    budget_seconds: float = Field(default=60, ge=1, le=900)


@router.post("/history/sync")
def history_sync(body: HistorySync, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import histories

    from agentoodle.cognition import sources

    on = sources.enabled_connectors(db)                     # only what the owner switched on
    out = histories.sync(db, agents=[a for a in (body.agents or on) if a in on] or ["__none__"],
                         budget_seconds=body.budget_seconds, max_turns=5000)
    db.commit()
    return out


@router.get("/history/search")
def history_search(q: str, limit: int = 10, agent: str | None = None, workspace: str | None = None, days: int | None = None,
                   db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import cass

    out = cass.history_search(db, q, limit=limit, agent=agent, workspace=workspace, days=days)
    db.commit()
    return out


@router.post("/cass/install")
def cass_install_now() -> dict[str, Any]:
    from agentoodle.cognition import cass_install

    return cass_install.ensure_background()


# ---------------------------------------------------------------------------------------------- repositories and graph
@router.get("/repo/summary")
def repo_summary(path: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import repo

    return repo.summary(db, path)


@router.get("/graph/traverse")
def graph_traverse(start: str, hops: int = 2, predicates: str | None = None, limit: int = 300,
                   db: Session = Depends(get_db)) -> dict[str, Any]:
    """start: an entity id, or kind:key (e.g. file:C:/x/y.py, project:C:/x)."""
    ref: Any = start
    try:
        ref = uuid.UUID(start)
    except ValueError:
        if ":" in start:
            kind, key = start.split(":", 1)
            ent = db.scalar(select(Entity).where(Entity.kind == kind, Entity.key == mem.norm_key(kind, key)))
            if ent is None:
                raise HTTPException(status_code=404, detail="no such entity")
            ref = ent
    return mem.traverse(db, ref, hops=max(1, min(hops, 4)), limit=max(1, min(limit, 2000)),
                        predicates=[p.strip() for p in predicates.split(",")] if predicates else None)


@router.get("/graph/connect")
def graph_connect(one: str, other: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    """How are these two connected? For the person, so with what is personal."""
    from agentoodle.cognition import graph

    return graph.connect(db, one, other, for_the_person=True)


@router.get("/graph/changes")
def graph_changes(about: str = "", days: int = 30, limit: int = 60, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    from datetime import timedelta

    from agentoodle.cognition import graph
    from agentoodle.cognition.models import utcnow

    return graph.changes(db, about, utcnow() - timedelta(days=days), limit)


@router.get("/graph/merges")
def graph_merges(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    from agentoodle.cognition import graph

    return graph.merges(db)


@router.post("/graph/merges/{entity_id}/undo")
def graph_split(entity_id: uuid.UUID, db: Session = Depends(get_db)) -> dict[str, Any]:
    """These are two things after all. They are not put together again."""
    from agentoodle.cognition import graph

    gone = db.get(Entity, entity_id)
    if gone is None or not graph.split(db, gone):
        raise HTTPException(status_code=404, detail="nothing was merged here")
    db.commit()
    return {"ok": True}


@router.get("/context")
def context_for(q: str, budget: int = 3500, cass: bool = True, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import context

    ctx = context.for_task(db, q, budget=budget, use_cass=cass)
    db.commit()
    return {**ctx, "text": context.as_text(ctx, budget)}


# ---------------------------------------------------------------------------------------------- investigations (child agents)
@router.get("/investigations")
def investigations(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    from agentoodle.cognition import delegation

    return delegation.tree(db)


class Spawn(BaseModel):
    specialty: str
    objective: str
    scope: dict[str, Any] | None = None
    capability: str = Field(default="read", pattern="^(read|change)$")
    recurring: str | None = None


@router.post("/investigations")
def spawn_investigation(body: Spawn, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import delegation

    inv = delegation.spawn(db, body.specialty, body.objective, trigger_key=f"owner:{uuid.uuid4()}", scope=body.scope,
                           capability=body.capability, recurring=body.recurring)
    if inv is None:
        raise HTTPException(status_code=409, detail="refused: delegation is off, or nothing was said to look into")
    db.commit()
    return delegation.as_dict(inv)


@router.post("/investigations/{inv_id}/terminate")
def terminate_investigation(inv_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import delegation

    n = delegation.terminate(db, _uuid(inv_id))
    db.commit()
    return {"terminated": n}


# ---------------------------------------------------------------------------------------------- filesystem protection (owner)
@router.get("/fs")
def fs_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle import fsguard

    return fsguard.status(db)


class Grant(BaseModel):
    path: str
    ops: list[str] = Field(default_factory=lambda: ["create"])
    note: str = ""
    hours: float | None = Field(default=None, gt=0, le=24 * 365)


@router.post("/fs/grants")
def fs_grant(body: Grant, db: Session = Depends(get_db)) -> dict[str, Any]:
    """The owner allows these operations under this folder (agents cannot call this: it is not a tool)."""
    from agentoodle import fsguard

    g = fsguard.add_grant(db, body.path, body.ops, body.note, body.hours)
    return {"id": str(g.id), "path": g.path, "ops": g.ops}


@router.delete("/fs/grants/{grant_id}")
def fs_revoke(grant_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle import fsguard

    g = db.get(fsguard.FsGrant, _uuid(grant_id))
    if g is None:
        raise HTTPException(status_code=404, detail="not found")
    g.revoked = True
    db.commit()
    return {"revoked": True}


# ---------------------------------------------------------------------------------------------- per-agent history switches
@router.get("/history/agents")
def history_agents(db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import sources

    return sources.listing(db)


class HistorySwitch(BaseModel):
    enabled: bool


@router.put("/history/agents/{agent}")
def history_agent_switch(agent: str, body: HistorySwitch, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import sources

    cfg = sources.save(db, agents={agent[:60]: body.enabled})
    db.commit()
    return cfg


class HistorySettings(BaseModel):
    cass: bool | None = None
    live: bool | None = None


@router.put("/history/settings")
def history_settings(body: HistorySettings, db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import sources

    cfg = sources.save(db, **{k: v for k, v in body.model_dump().items() if v is not None})
    db.commit()
    return cfg


@router.post("/history/sync-now")
def history_sync_now(db: Session = Depends(get_db)) -> dict[str, Any]:
    from agentoodle.cognition import sources

    out = sources.sync_now(db)
    db.commit()
    return out
