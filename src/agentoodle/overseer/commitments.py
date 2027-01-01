"""Commitments & follow-ups: what is WAITING ON THE OWNER and what the owner is WAITING ON OTHERS for.

Built only from records: integration messages (in/out), Overseer approvals, reminders, drafts, delegated jobs and
questions the Overseer asked agents. No guessing."""
from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.models import AgentSchedule, IntegrationItem, Task
from agentoodle.overseer.models import OverseerEvent, OverseerMessage, OverseerProposal
from agentoodle.timeutil import aware as _aware


def _age(dt: datetime | None, now: datetime) -> str:
    if not dt:
        return ""
    h = (now - _aware(dt)).total_seconds() / 3600
    return f"{h:.0f} h" if h < 48 else f"{h / 24:.0f} days"


def _matter(i: IntegrationItem) -> str:
    """What belongs together: a chat; in a mail app, where all lies in one place, what goes by the same subject (a mail from Clarksons stood as waiting for a reply two days after the reply was sent, 2027-01-02)."""
    if i.container_id and i.container_id != i.namespace:
        return i.container_id
    subject = re.sub(r"^((re|fwd?|aw|wg)\s*:\s*)+", "", html.unescape(i.text or "").strip().split("\n", 1)[0].strip().lower())
    return f"{i.namespace}:{subject}" if subject else i.external_id


def collect(db: Session, reply_hours: int = 4, followup_hours: int = 48) -> dict[str, list[dict[str, Any]]]:
    now = datetime.now(timezone.utc)
    on_me: list[dict[str, Any]] = []
    on_others: list[dict[str, Any]] = []
    # --- messages (connected email / chat integrations)
    try:
        last: dict[str, IntegrationItem] = {}
        for i in db.scalars(select(IntegrationItem).where(IntegrationItem.created_at >= now - timedelta(days=14)).order_by(func.coalesce(IntegrationItem.occurred_at, IntegrationItem.created_at))):
            last[_matter(i)] = i
        for i in last.values():
            when, judged = _aware(i.occurred_at or i.created_at), (i.raw or {}).get("judged") or {}
            if i.direction == "in" and judged and not judged.get("asks"):
                continue                            # it was read: an offer or a notice, nobody waits for an answer
            if i.direction == "in" and when < now - timedelta(hours=reply_hours):
                on_me.append({"kind": "reply", "who": i.author or "?", "where": i.container_name or i.namespace,
                              "what": html.unescape(judged.get("why") or (i.text or "")[:160]), "since": when.isoformat(), "age": _age(when, now), **({"until": judged["until"]} if judged.get("until") else {})})
            elif i.direction == "out" and when < now - timedelta(hours=followup_hours):
                on_others.append({"kind": "no reply yet", "who": i.container_name or i.namespace, "where": i.namespace,
                                  "what": html.unescape(i.text or "")[:160], "since": when.isoformat(), "age": _age(when, now)})
        for i in db.scalars(select(IntegrationItem).where(IntegrationItem.created_at >= now - timedelta(days=14), IntegrationItem.direction == "out")):
            if (promised := (i.raw or {}).get("judged") or {}).get("promises"):
                when = _aware(i.occurred_at or i.created_at)
                on_me.append({"kind": "you promised", "who": html.unescape(i.container_name or i.namespace), "where": i.namespace, "what": html.unescape(promised["what"]), "they_wrote": html.unescape(i.text or ""), **({"answered": False} if last.get(_matter(i)) is i else {}),
                              "since": when.isoformat(), "age": _age(when, now), **({"until": promised["until"]} if promised.get("until") else {})})
    except Exception:  # noqa: BLE001 - no integrations
        db.rollback()
    # --- approvals waiting for the owner
    for p in db.scalars(select(OverseerProposal).where(OverseerProposal.status == "awaiting_approval").order_by(OverseerProposal.created_at)):
        on_me.append({"kind": "approval", "who": "Agentoodle", "what": f"{p.action} {p.target[:40]} — {p.reason[:120]}",
                      "since": _aware(p.created_at).isoformat(), "age": _age(p.created_at, now), "proposal_id": str(p.id)})
    # --- drafts prepared for the owner, not yet acted on (newest 10 from the last week)
    for m in db.scalars(select(OverseerMessage).where(OverseerMessage.thread == "drafts", OverseerMessage.created_at >= now - timedelta(days=7))
                        .order_by(OverseerMessage.created_at.desc()).limit(10)):
        if not m.read:
            on_me.append({"kind": "draft to review", "who": "Agentoodle", "what": m.text.split("\n", 1)[0][:160],
                          "since": _aware(m.created_at).isoformat(), "age": _age(m.created_at, now)})
    # --- reminders that are overdue (enabled but due in the past)
    for s in db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True), AgentSchedule.next_run_at < now - timedelta(minutes=30))):
        if (s.plan_json or {}).get("action") == "notify":
            on_me.append({"kind": "overdue reminder", "who": "you", "what": ((s.plan_json or {}).get("message") or s.name)[:160],
                          "since": _aware(s.next_run_at).isoformat(), "age": _age(s.next_run_at, now)})
    # --- delegated work still in flight
    for t in db.scalars(select(Task).where(Task.status.in_(["queued", "running", "blocked", "waiting_approval", "paused"]))
                        .order_by(Task.created_at).limit(20)):
        on_others.append({"kind": f"job {t.status}", "who": "agents", "what": (t.prompt or "")[:160],
                          "since": _aware(t.created_at).isoformat(), "age": _age(t.created_at, now), "task_id": str(t.id)})
    # --- questions the Overseer asked agents that got no answer
    asked = list(db.scalars(select(OverseerEvent).where(OverseerEvent.kind == "agent.question", OverseerEvent.ts >= now - timedelta(days=2))))
    answered = {e.correlation_id for e in db.scalars(select(OverseerEvent).where(OverseerEvent.kind == "agent.answer",
                                                                                   OverseerEvent.ts >= now - timedelta(days=2)))}
    for e in asked:
        if e.correlation_id and e.correlation_id not in answered:
            on_others.append({"kind": "agent hasn't answered", "who": e.actor.split("→")[-1].strip(), "what": e.message[:160],
                              "since": _aware(e.ts).isoformat(), "age": _age(e.ts, now)})
    on_me.sort(key=lambda x: x["since"])
    on_others.sort(key=lambda x: x["since"])
    return {"waiting_on_me": on_me[:30], "waiting_on_others": on_others[:30]}
