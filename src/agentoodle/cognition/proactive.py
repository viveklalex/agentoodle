"""Phase 2 — proactive intelligence as a decision, not a stream of notifications.

Candidates come from the workspace and from the state of the graph and goals (a file that no longer parses, a job
that failed, a goal due for review or overdue, work left uncommitted, an insight from the thinking step). Each is
scored:
    expected value = P(the owner finds this kind useful) x value  -  cost of interrupting now
P(useful) is learned from the owner's own answers (accepted / dismissed per kind, a Beta posterior); interrupting
costs more while the owner is active; "now" deliveries have a daily budget. Below the bar a suggestion waits for the
briefing, or is only stored. Every suggestion is also a calibration judgement (was it useful?).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.cognition import attention, goals as goals_mod, memory as mem
from agentoodle.cognition.models import Episode, Fact, Goal, InterestStat, Suggestion, utcnow


@dataclass
class Candidate:
    kind: str
    title: str
    body: str
    value: float                              # 0..1: how much it matters if useful
    dedupe_key: str
    goal_id: Any = None
    episode_ids: list[str] = field(default_factory=list)


def owner_active(db: Session, minutes: int = 15) -> bool:
    since = utcnow() - timedelta(minutes=minutes)
    return bool(db.scalar(select(Episode.id).where(Episode.ts > since, Episode.source.in_(["chat", "owner", "workspace"]),
                                                   Episode.kind.in_(["chat.message", "file.changed", "file.created", "git.commit"])).limit(1)))


def p_useful(db: Session, kind: str) -> float:
    row = db.get(InterestStat, kind)
    a, b = (row.accepted, row.dismissed) if row else (0.0, 0.0)
    return (1.0 + a) / (2.0 + a + b)


def candidates(db: Session, workspace: list[tuple[Episode, dict[str, float]]]) -> list[Candidate]:
    out: list[Candidate] = []
    for ep, parts in workspace:
        d = ep.data or {}
        if ep.kind in {"file.changed", "file.created"} and d.get("problems"):
            out.append(Candidate("code.problem", f"Problem in {os.path.basename(str(d.get('path')))}",
                                 "; ".join(map(str, d["problems"]))[:600], 0.5 + 0.5 * parts["relevance"],
                                 f"problem:{d.get('path')}:{ep.content_hash}", episode_ids=[str(ep.id)]))
        elif ep.kind == "job.finished" and d.get("ok") is False:
            out.append(Candidate("job.failed", "A job did not finish cleanly", ep.summary[:600],
                                 0.6, f"job:{d.get('task_id')}", episode_ids=[str(ep.id)]))
        elif ep.kind == "insight":
            out.append(Candidate(str(d.get("suggestion_kind") or "insight"), str(d.get("title") or "Insight")[:300],
                                 ep.summary[:1500], float(d.get("value") or 0.5), f"insight:{ep.content_hash or ep.id}",
                                 goal_id=d.get("goal_id"), episode_ids=[str(ep.id)]))
    now = utcnow()
    for g in goals_mod.active(db):
        due = goals_mod._aware(g.due)
        if due and due < now + timedelta(days=2) and g.progress < 1.0:
            out.append(Candidate("goal.deadline", f"Due soon: {g.title}",
                                 f"{g.progress:.0%} done, due {due:%Y-%m-%d %H:%M}.", 0.4 + g.priority / 10,
                                 f"deadline:{g.id}:{due:%Y%m%d}", goal_id=g.id))
    for f in db.scalars(select(Fact).where(Fact.predicate == "uncommitted_changes", Fact.valid_to.is_(None))):
        try:
            n = int(f.value or 0)
        except (TypeError, ValueError):
            continue
        age = now - goals_mod._aware(f.valid_from)
        if n >= 15 and age > timedelta(hours=12):
            proj = db.get(mem.Entity, f.subject_id)
            out.append(Candidate("git.uncommitted", f"{n} uncommitted changes in {proj.name if proj else 'a project'}",
                                 f"They have been uncommitted for {age.total_seconds() / 3600:.0f} hours.", 0.35,
                                 f"uncommitted:{f.subject_id}:{now:%Y%m%d}"))
    return out


def decide(db: Session, c: Candidate, active_now: bool, sent_today: int, daily_budget: int) -> tuple[float, str]:
    p = p_useful(db, c.kind)
    cost = 0.15 + (0.25 if active_now else 0.0)
    value = p * c.value - cost * (1.0 - c.value)
    if value >= 0.25 and sent_today < daily_budget:
        return value, "now"
    if value >= 0.05:
        return value, "briefing"
    return value, "silent"


def run(db: Session, workspace: list[tuple[Episode, dict[str, float]]]) -> list[Suggestion]:
    budget = int(os.environ.get("COGNITION_DAILY_INTERRUPTS", "5") or 5)
    since_day = utcnow() - timedelta(days=1)
    sent = db.scalar(select(func.count()).select_from(Suggestion).where(Suggestion.delivery == "now",
                                                                         Suggestion.created_at > since_day)) or 0
    active_now = owner_active(db)
    made: list[Suggestion] = []
    for c in candidates(db, workspace):
        recent = utcnow() - timedelta(days=3)
        if db.scalar(select(Suggestion.id).where(Suggestion.dedupe_key == c.dedupe_key[:200], Suggestion.created_at > recent).limit(1)):
            continue
        value, delivery = decide(db, c, active_now, sent, budget)
        s = Suggestion(kind=c.kind[:60], title=c.title[:300], body=c.body, goal_id=c.goal_id if c.goal_id else None,
                       episode_ids=c.episode_ids, score=round(value, 3), delivery=delivery, dedupe_key=c.dedupe_key[:200])
        db.add(s)
        db.flush()
        from agentoodle.cognition import reasoning
        reasoning.judge(db, "suggestion." + c.kind, f"'{c.title}' will be useful", p_useful(db, c.kind), ref=f"suggestion:{s.id}")
        if delivery == "now":
            sent += 1
            _notify(db, s)
        made.append(s)
    return made


def _notify(db: Session, s: Suggestion) -> None:
    try:
        from agentoodle.services.execution_events import add_execution_event

        add_execution_event(db, "notify", f"{s.title}: {s.body[:400]}", level="info",
                            details={"title": s.title[:80], "message": s.body[:900], "urgency": "normal",
                                     "suggestion_id": str(s.id), "source": "cognition"})
    except Exception:  # noqa: BLE001 — the suggestion is stored either way
        pass


def feedback(db: Session, suggestion_id, accepted: bool) -> Suggestion | None:
    """The owner's answer teaches the core what is worth raising (per kind) and settles the calibration judgement."""
    s = db.get(Suggestion, suggestion_id)
    if s is None or s.status != "open":
        return s
    s.status, s.answered_at = ("accepted" if accepted else "dismissed"), utcnow()
    row = db.get(InterestStat, s.kind) or InterestStat(kind=s.kind, accepted=0.0, dismissed=0.0)
    if accepted:
        row.accepted += 1
    else:
        row.dismissed += 1
    db.add(row)
    cat = db.get(InterestStat, s.kind.split(".")[0]) or InterestStat(kind=s.kind.split(".")[0], accepted=0.0, dismissed=0.0)
    if cat.kind != row.kind:
        if accepted:
            cat.accepted += 1
        else:
            cat.dismissed += 1
        db.add(cat)
    from agentoodle.cognition import autonomy, reasoning
    reasoning.settle(db, f"suggestion:{s.id}", accepted)
    autonomy.record(db, "suggest." + s.kind.split(".")[0], accepted)
    mem.record(db, "owner", "suggestion.answered", f"Owner {'accepted' if accepted else 'dismissed'}: {s.title}",
               {"suggestion_id": str(s.id), "kind": s.kind, "accepted": accepted}, entities=[("person", "owner")])
    try:
        from agentoodle.overseer.behaviour import on_suggestion
        on_suggestion(s.title, accepted)
    except Exception:  # noqa: BLE001
        pass
    return s


def as_dict(s: Suggestion) -> dict[str, Any]:
    return {"id": str(s.id), "kind": s.kind, "title": s.title, "body": s.body, "score": s.score, "delivery": s.delivery,
            "status": s.status, "goal_id": str(s.goal_id) if s.goal_id else None, "created_at": s.created_at.isoformat()}


def open_suggestions(db: Session, limit: int = 50) -> list[dict[str, Any]]:
    rows = db.scalars(select(Suggestion).where(Suggestion.status == "open", Suggestion.delivery != "silent")
                      .order_by(Suggestion.score.desc()).limit(limit))
    return [as_dict(s) for s in rows]
