"""Phase 2 — attention: which few things deserve thought now (a global workspace), computed without the model.

Every new episode gets a salience score
    relevance to active goals (goal field)  x0.35
  + urgency (severity reported by the sensor) x0.25
  + novelty (not seen like this recently)    x0.20
  + learned interest of the owner in its kind x0.10
  + uncertainty (problems, failures, conflicts) x0.10
The top few enter the workspace (status "attended") and may get model time; the rest are "filed" — kept in memory
and consolidated later, never queued for thought. This is what keeps the event stream from becoming a backlog.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.cognition.models import Episode, InterestStat, utcnow

WEIGHTS = {"relevance": 0.35, "urgency": 0.25, "novelty": 0.20, "interest": 0.10, "uncertainty": 0.10}


def interest(db: Session, kind: str) -> float:
    """Posterior mean that the owner cares about this kind of thing (Beta(1,1) prior)."""
    row = db.get(InterestStat, kind.split(".")[0])
    a, b = (row.accepted, row.dismissed) if row else (0.0, 0.0)
    return (1.0 + a) / (2.0 + a + b)


Seen = dict[tuple[str, str | None], int]


def seen_lately(db: Session, kinds: set[str]) -> Seen:
    """How often each kind of thing happened to each subject in the last week: (kind, the first it is about) -> times, (kind, None) -> all of the kind. One question for a whole
    batch; asked for every event by itself it read up to 500 others each time."""
    about = Episode.entities[0].as_string()
    out: Seen = {}
    for kind, first, n in db.execute(select(Episode.kind, about, func.count()).where(Episode.kind.in_(kinds), Episode.ts > utcnow() - timedelta(days=7)).group_by(Episode.kind, about)):
        out[(kind, None)] = out.get((kind, None), 0) + n
        if first:
            out[(kind, first)] = n
    return out


def novelty(ep: Episode, seen: Seen) -> float:
    return 1.0 / max(1.0, seen.get((ep.kind, (ep.entities or [None])[0]), 1))          # the event itself is counted too


def uncertainty(ep: Episode) -> float:
    d = ep.data or {}
    if d.get("problems") or d.get("ok") is False or d.get("conflict"):
        return 1.0
    if d.get("needs"):
        return 0.4
    return 0.0


def score(db: Session, ep: Episode, goal_field: dict[str, float], seen: Seen | None = None) -> dict[str, float]:
    parts = {
        "relevance": max((goal_field.get(e, 0.0) for e in ep.entities or []), default=0.0),
        "urgency": max(0, min(5, ep.severity)) / 5.0,
        "novelty": novelty(ep, seen_lately(db, {ep.kind}) if seen is None else seen),
        "interest": interest(db, ep.kind),
        "uncertainty": uncertainty(ep),
    }
    parts["salience"] = round(sum(WEIGHTS[k] * v for k, v in parts.items()), 4)
    return parts


def select_workspace(db: Session, goal_field: dict[str, float], size: int = 8, threshold: float = 0.3,
                     batch: int = 500) -> list[tuple[Episode, dict[str, float]]]:
    """Score new episodes; the best `size` above `threshold` are attended, everything else is filed."""
    new = list(db.scalars(select(Episode).where(Episode.status == "new").order_by(Episode.ts.desc()).limit(batch)))
    scored = []
    seen = seen_lately(db, {ep.kind for ep in new}) if new else {}
    for ep in new:
        parts = score(db, ep, goal_field, seen)
        ep.salience = parts["salience"]
        scored.append((ep, parts))
    scored.sort(key=lambda x: -x[1]["salience"])
    workspace = [(ep, p) for ep, p in scored[:size] if p["salience"] >= threshold]
    chosen = {ep.id for ep, _ in workspace}
    for ep, _ in scored:
        ep.status = "attended" if ep.id in chosen else "filed"
    db.flush()
    return workspace


def workspace_view(db: Session, limit: int = 20) -> list[dict[str, Any]]:
    rows = db.scalars(select(Episode).where(Episode.status == "attended").order_by(Episode.ts.desc()).limit(limit))
    return [{"id": str(e.id), "ts": e.ts.isoformat(), "kind": e.kind, "summary": e.summary[:300],
             "salience": e.salience, "severity": e.severity} for e in rows]
