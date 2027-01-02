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
import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.cognition import goals as goals_mod, memory as mem
from agentoodle.cognition.models import Episode, Fact, InterestStat, Investigation, Suggestion, utcnow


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
            out.append(Candidate("code.problem", "Problem in " + re.split(r"[\\/]", str(d.get("path")))[-1],
                                 "; ".join(map(str, d["problems"]))[:600], 0.5 + 0.5 * parts["relevance"],
                                 f"problem:{d.get('path')}:{ep.content_hash}", episode_ids=[str(ep.id)]))
        elif ep.kind == "job.finished" and d.get("ok") is False and d.get("status") != "cancelled":   # stopped by hand: they know
            out.append(Candidate("job.failed", "A job did not finish cleanly", ep.summary[:600],     # the same job again: said once
                                 0.6, "job:" + mem.content_hash(re.sub(r"[\W\d]+", " ", ep.summary.lower()))[:60], episode_ids=[str(ep.id)]))
        elif ep.kind == "insight":
            out.append(Candidate(str(d.get("suggestion_kind") or "insight"), str(d.get("title") or "Insight")[:300],
                                 ep.summary, float(d.get("value") or 0.5), f"insight:{ep.content_hash or ep.id}",
                                 goal_id=d.get("goal_id"), episode_ids=[str(ep.id)]))
    out += discoveries(db)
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


def discoveries(db: Session) -> list[Candidate]:
    """What investigations found. One candidate per finished investigation: a finding nobody hears about was not worth finding."""
    from agentoodle.cognition import explorer

    out = []
    for inv in db.scalars(select(Investigation).where(Investigation.finished_at > utcnow() - timedelta(days=2), Investigation.status == "done")):
        found = sorted((f for f in inv.findings or [] if isinstance(f, dict) and f.get("title")), key=lambda f: -_severity(f))[:4]
        if not found or _severity(found[0]) < 2:
            continue
        sc = inv.scope or {}
        lines = [f"- **{f['title']}** {f.get('recommendation') or ''} {_proof(f)}".strip() for f in found]
        if inv.specialty == explorer.SPECIALTY:
            title, kind = f"{str(sc.get('area') or 'Something new')}: {found[0]['title']}", explorer.kind_of(str(sc.get("area") or "new"))
            body = "\n".join([f"I looked into this on my own: {inv.objective}", "", *lines, "", f"Why I looked: {sc.get('why') or sc.get('signal')}"])
        else:
            title, kind, body = f"{inv.title}: {found[0]['title']}", f"finding.{inv.specialty}", "\n".join([str(inv.outcome or "")[:500], "", *lines])
        out.append(Candidate(kind, title, body[:3000], _severity(found[0]) / 5, f"inv:{inv.id}"))
    for o in explorer.offers(db):
        out.append(Candidate(explorer.KEEP, f"Keep an agent on {o['area']}?", f"You found {o['useful']} of my discoveries about {o['area']} useful. Shall I make a permanent agent "
                             "that looks every week for what is new there and tells you only when something is? It only reads.", 0.9, o["key"]))
    return out


def _severity(f: dict[str, Any]) -> int:
    try:
        return max(1, min(5, int(f.get("severity") or 2)))
    except (TypeError, ValueError):
        return 2


def _proof(f: dict[str, Any]) -> str:
    links = list(dict.fromkeys(re.findall(r"https?://[^\s)\]>\"',]+", str(f.get("evidence") or ""))))[:3]
    return " ".join(f"[{u.split('/')[2]}]({u})" for u in links)


def decide(db: Session, c: Candidate, active_now: bool, sent_today: int, daily_budget: int) -> tuple[float, str]:
    p = p_useful(db, c.kind)
    # The first word of a day costs little: a companion that is never heard is not being considerate. Each further one costs more.
    cost = (0.15 + (0.25 if active_now else 0.0)) * (0.3 + 0.7 * min(1.0, sent_today / max(1, daily_budget - 1)))
    value = p * c.value - cost * (1.0 - c.value)
    if value >= 0.25 and sent_today < daily_budget:
        return value, "now"
    if value >= 0.05:
        return value, "briefing"
    return value, "silent"


def offer(db: Session, c: Candidate) -> Suggestion | None:
    """One candidate from elsewhere on the platform, weighed like all others."""
    made = _weigh(db, [c])
    return made[0] if made else None


def run(db: Session, workspace: list[tuple[Episode, dict[str, float]]]) -> list[Suggestion]:
    for old in db.scalars(select(Suggestion).where(Suggestion.status == "open", Suggestion.created_at < utcnow() - timedelta(days=14)).limit(500)):
        old.status = "expired"                               # not answered in two weeks: neither useful nor useless
    return _weigh(db, candidates(db, workspace))


def _weigh(db: Session, found: list[Candidate]) -> list[Suggestion]:
    budget = int(os.environ.get("COGNITION_DAILY_INTERRUPTS", "5") or 5)
    since_day = utcnow() - timedelta(days=1)
    sent = db.scalar(select(func.count()).select_from(Suggestion).where(Suggestion.delivery == "now",
                                                                         Suggestion.created_at > since_day)) or 0
    active_now = owner_active(db)
    made: list[Suggestion] = []
    for c in found:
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
    """Said in the Overseer chat, where it can be answered and discussed, and shown by the bell (and Telegram, when connected)."""
    try:
        from agentoodle.cognition.explorer import KEEP
        from agentoodle.cognition.teams import KIND as TEAMS
        from agentoodle.overseer.models import OverseerMessage
        from agentoodle.services.execution_events import add_execution_event

        answers = ([{"label": "Yes, keep an agent on it", "means": "useful"}, {"label": "No", "means": "not_useful"}] if s.kind == KEEP else
                   [{"label": "Yes, make it", "means": "useful"}, {"label": "No", "means": "not_useful"}] if s.kind == TEAMS else
                   [{"label": "Useful", "means": "useful"}, {"label": "Not useful", "means": "not_useful"}])
        m = OverseerMessage(thread="discoveries", role="overseer", text=f"**{s.title}**\n\n{s.body}", initiated=True,
                            refs={"suggestion": str(s.id), "answers": answers, "title": s.title[:80]})
        db.add(m)
        db.flush()
        add_execution_event(db, "notify", f"{s.title}: {s.body[:400]}", level="info",
                            details={"title": s.title[:80], "message": s.body[:900], "urgency": "normal", "thread": "discoveries",
                                     "suggestion_id": str(s.id), "message_id": str(m.id), "source": "cognition"})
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
