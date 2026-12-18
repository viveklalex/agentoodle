"""Phase 4 — reasoning you can inspect, and knowing how reliable it is.

Hypotheses: a question gets competing explanations, each with a prior, evidence for and against (a likelihood
ratio), and the cheapest test that would decide it. Evidence updates the odds (Bayes); the group stays normalised
because the explanations compete. Root-cause analysis = open hypotheses -> run the most informative test -> update.

Judgements: every claim the system makes with a confidence (a suggestion will be useful, an agent's answer is
correct, a forecast) is recorded and later settled. Calibration per domain (Brier score, over/under-confidence) is the
self-model: the core knows where it is reliable, and corrects its own probabilities where it is not.
"""
from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.cognition.models import Cursor, Hypothesis, Judgement, utcnow


# ------------------------------------------------------------------------------------------------ hypotheses
def open_question(db: Session, question: str, hypotheses: list[dict[str, Any]], domain: str = "general") -> uuid.UUID:
    group = uuid.uuid4()
    hs = [h for h in hypotheses if str(h.get("statement") or "").strip()]
    total = sum(float(h.get("prior") or 1.0) for h in hs) or 1.0
    for h in hs:
        p = float(h.get("prior") or 1.0) / total
        db.add(Hypothesis(question=question, statement=str(h["statement"])[:2000], domain=domain[:60], prior=p,
                          confidence=p, test=str(h.get("test") or "")[:1000], group_id=group, evidence=[]))
    db.flush()
    return group


def group(db: Session, group_id: uuid.UUID) -> list[Hypothesis]:
    return list(db.scalars(select(Hypothesis).where(Hypothesis.group_id == group_id).order_by(Hypothesis.confidence.desc())))


def _normalise(hs: list[Hypothesis]) -> None:
    live = [h for h in hs if h.status == "open"]
    total = sum(h.confidence for h in live)
    if total > 0:
        for h in live:
            h.confidence = h.confidence / total


def add_evidence(db: Session, hyp_id: uuid.UUID, supports: bool, weight: float, text: str, source: str = "") -> Hypothesis:
    """weight = how much more likely this evidence is if the hypothesis is true (>1); applied as a likelihood ratio."""
    h = db.get(Hypothesis, hyp_id)
    if h is None:
        raise ValueError("unknown hypothesis")
    lr = max(1.0001, float(weight))
    p = min(0.999, max(0.001, h.confidence))
    h.evidence = list(h.evidence or []) + [{"for": supports, "weight": lr, "text": text[:600], "source": source[:120],
                                            "at": utcnow().isoformat()}]
    if h.group_id:
        # Competing explanations: the evidence is lr times as likely under this one as under the others, so scale its
        # weight against theirs and renormalise (posterior ∝ prior × likelihood).
        h.confidence = p * (lr if supports else 1.0 / lr)
        _normalise(group(db, h.group_id))
    else:
        logit = math.log(p / (1 - p)) + (math.log(lr) if supports else -math.log(lr))
        h.confidence = 1 / (1 + math.exp(-logit))
    return h


def next_test(db: Session, group_id: uuid.UUID) -> dict[str, Any] | None:
    """The test that is most informative now: of the hypothesis whose truth is most uncertain (closest to even odds)."""
    live = [h for h in group(db, group_id) if h.status == "open" and h.test]
    if not live:
        return None
    best = min(live, key=lambda h: abs(h.confidence - 0.5))
    return {"hypothesis_id": str(best.id), "statement": best.statement, "test": best.test, "confidence": round(best.confidence, 3)}


def resolve(db: Session, hyp_id: uuid.UUID, true: bool) -> None:
    h = db.get(Hypothesis, hyp_id)
    if h is None:
        return
    h.status, h.resolved_at = ("supported" if true else "refuted"), utcnow()
    settle(db, f"hypothesis:{h.id}", true)
    if true and h.group_id:
        for other in group(db, h.group_id):
            if other.id != h.id and other.status == "open":
                other.status, other.resolved_at = "refuted", utcnow()
                settle(db, f"hypothesis:{other.id}", False)


def as_dict(h: Hypothesis) -> dict[str, Any]:
    return {"id": str(h.id), "group_id": str(h.group_id) if h.group_id else None, "question": h.question,
            "statement": h.statement, "domain": h.domain, "confidence": round(h.confidence, 3), "status": h.status,
            "test": h.test, "evidence": (h.evidence or [])[-6:]}


# ------------------------------------------------------------------------------------------------ calibration
def judge(db: Session, domain: str, claim: str, confidence: float, ref: str | None = None) -> Judgement:
    j = Judgement(domain=domain[:60], claim=claim[:2000], confidence=max(0.0, min(1.0, float(confidence))), ref=ref)
    db.add(j)
    db.flush()
    return j


def settle(db: Session, ref: str, outcome: bool) -> int:
    n = 0
    for j in db.scalars(select(Judgement).where(Judgement.ref == ref, Judgement.outcome.is_(None))):
        j.outcome, j.settled_at = bool(outcome), utcnow()
        n += 1
    db.flush()
    return n


def calibration(db: Session, domain: str | None = None, days: int = 180) -> dict[str, dict[str, Any]]:
    since = utcnow() - timedelta(days=days)
    stmt = select(Judgement).where(Judgement.outcome.is_not(None), Judgement.created_at > since)
    if domain:
        stmt = stmt.where(Judgement.domain == domain)
    by: dict[str, list[Judgement]] = {}
    for j in db.scalars(stmt):
        by.setdefault(j.domain, []).append(j)
    out = {}
    for d, js in by.items():
        n = len(js)
        acc = sum(1 for j in js if j.outcome) / n
        conf = sum(j.confidence for j in js) / n
        brier = sum((j.confidence - (1.0 if j.outcome else 0.0)) ** 2 for j in js) / n
        out[d] = {"n": n, "accuracy": round(acc, 3), "mean_confidence": round(conf, 3), "brier": round(brier, 3),
                  "overconfidence": round(conf - acc, 3)}
    return out


def adjust(db: Session, domain: str, p: float, min_n: int = 10) -> float:
    """A probability corrected by this domain's track record (shrinks toward what actually happened)."""
    c = calibration(db, domain).get(domain)
    if not c or c["n"] < min_n:
        return p
    w = min(0.8, c["n"] / 100)
    return max(0.01, min(0.99, p - w * c["overconfidence"]))


def self_model(db: Session) -> dict[str, Any]:
    cal = calibration(db)
    strong = sorted([d for d, c in cal.items() if c["n"] >= 10 and c["brier"] < 0.15], key=lambda d: cal[d]["brier"])
    weak = sorted([d for d, c in cal.items() if c["n"] >= 10 and c["brier"] >= 0.25], key=lambda d: -cal[d]["brier"])
    over = [d for d, c in cal.items() if c["n"] >= 10 and c["overconfidence"] > 0.1]
    return {"calibration": cal, "reliable_in": strong, "unreliable_in": weak, "overconfident_in": over}


def sync_judgements(db: Session, limit: int = 500) -> int:
    """Agents' answers become judgements settled by the independent check (critic pass/revise events)."""
    from agentoodle.models import ExecutionEvent

    c = db.get(Cursor, "sync.critic") or Cursor(name="sync.critic", position="", data={})
    db.add(c)
    try:
        since = datetime.fromisoformat(c.position) if c.position else utcnow() - timedelta(days=30)
    except ValueError:
        since = utcnow() - timedelta(days=30)
    since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
    n, last = 0, since
    for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type.in_(["critic.pass", "critic.revise"]),
                                                     ExecutionEvent.created_at > since).order_by(ExecutionEvent.created_at).limit(limit)):
        ref = f"critic:{e.id}"
        j = judge(db, "agent.answer", "the agent's answer is correct and complete", 0.9, ref=ref)
        j.outcome, j.settled_at = e.event_type == "critic.pass", utcnow()
        ts = e.created_at if e.created_at.tzinfo else e.created_at.replace(tzinfo=timezone.utc)
        last = max(last, ts)
        n += 1
    c.position = last.isoformat()
    return n


def scoreboard(db: Session) -> dict[str, Any]:
    """The internal scoreboard: how well each part of the system is actually doing."""
    from sqlalchemy import func

    from agentoodle.cognition.models import Skill, Suggestion
    from agentoodle.overseer.models import OverseerOutcomeStat, OverseerProcedure

    kinds: dict[str, dict[str, Any]] = {}
    for r in db.scalars(select(OverseerOutcomeStat).where(OverseerOutcomeStat.approach_type == "mode")):
        k = kinds.setdefault(r.kind, {"runs": 0, "succeeded": 0})
        k["runs"] += r.runs
        k["succeeded"] += r.succeeded
    procs = dict(db.execute(select(OverseerProcedure.status, func.count()).group_by(OverseerProcedure.status)).all())
    sugg = dict(db.execute(select(Suggestion.status, func.count()).group_by(Suggestion.status)).all())
    skills = [{"name": s.name, "runs": s.runs, "success_rate": round(s.successes / s.runs, 2) if s.runs else None,
               "status": s.status} for s in db.scalars(select(Skill).order_by(Skill.runs.desc()).limit(30))]
    answered = sugg.get("accepted", 0) + sugg.get("dismissed", 0)
    return {
        "task_kinds": {k: {**v, "success_rate": round(v["succeeded"] / v["runs"], 2) if v["runs"] else None}
                       for k, v in sorted(kinds.items(), key=lambda kv: -kv[1]["runs"])},
        "procedures": procs, "skills": skills, "suggestions": sugg,
        "suggestion_acceptance": round(sugg.get("accepted", 0) / answered, 2) if answered else None,
        "self_model": self_model(db),
    }
