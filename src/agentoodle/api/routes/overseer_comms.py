"""Overseer companion communications: briefings, threaded messages, read-state hygiene, and passive retention.

Mounted inside `api/routes/overseer.py` under `/api/v1/overseer` so all URLs remain backwards-compatible.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.overseer import clients, guardian
from agentoodle.overseer.models import OverseerBriefing, OverseerDecision, OverseerMessage
from agentoodle.overseer.owner_auth import require_owner
from agentoodle.security import require_api_key

router = APIRouter()
api = [Depends(require_api_key)]

PASSIVE_THREADS = ("job-updates", "digest")


def _iso(dt):
    return dt.isoformat() if dt else None


# ----------------------------------------------------------------------------------------------- briefings
@router.get("/briefings", dependencies=api)
def briefings(limit: int = 20, db: Session = Depends(get_db)):
    return [{"id": str(b.id), "created_at": _iso(b.created_at), "kind": b.kind, "text": b.text, "facts": b.facts}
            for b in db.scalars(select(OverseerBriefing).order_by(OverseerBriefing.created_at.desc()).limit(limit))]


@router.get("/briefings/settings", dependencies=api)
def get_briefing_settings(db: Session = Depends(get_db)):
    from agentoodle.overseer.briefing import briefing_settings

    return briefing_settings(db)


@router.put("/briefings/settings", dependencies=api)
def put_briefing_settings(body: dict[str, Any], db: Session = Depends(get_db)):
    from agentoodle.overseer.briefing import save_briefing_settings

    try:
        return save_briefing_settings(db, body)
    except Exception as exc:  # noqa: BLE001 — bad hour or timezone
        raise HTTPException(status_code=400, detail=str(exc)[:200]) from exc


@router.post("/briefings", dependencies=api)
async def make_briefing(hours: int = 12, db: Session = Depends(get_db)):
    from agentoodle.overseer.brain import Brain
    from agentoodle.overseer.briefing import generate

    b = await generate(db, "adhoc", hours, Brain())
    return {"id": str(b.id), "text": b.text, "facts": b.facts}


class SuggestionFeedback(BaseModel):
    index: int
    accepted: bool


@router.post("/briefings/{bid}/feedback", dependencies=api)
def briefing_feedback(bid: uuid.UUID, body: SuggestionFeedback, owner=Depends(require_owner), db: Session = Depends(get_db)):
    """'Do it' runs the suggested step as an OWNER action (still Guardian + Gateway; class C still asks, D still denied)."""
    from sqlalchemy.orm.attributes import flag_modified

    from agentoodle.overseer.behaviour import on_suggestion
    from agentoodle.overseer.briefing import PREPARE_ACTIONS

    b = db.get(OverseerBriefing, bid)
    acts = ((b.facts or {}).get("composed") or {}).get("recommended_actions") if b else None
    if not acts or not 0 <= body.index < len(acts):
        raise HTTPException(404, "suggestion not found")
    item = acts[body.index]
    out: dict[str, Any] = {}
    if body.accepted and item.get("action") in PREPARE_ACTIONS and item.get("status") not in {"done", "awaiting your approval"}:
        prm = dict(item.get("params") or {})
        target = str(prm.pop("agent", "") or "") if item["action"] == "ask_agent" else ""
        p, v = guardian.propose(db, proposer="owner", action=item["action"], target=target, params=prm,
                                reason=f"owner accepted briefing suggestion: {item['text'][:200]}")
        out = {"proposal_id": str(p.id), "verdict": v.verdict, "reasons": v.reasons}
        if v.verdict == "ALLOW":
            out["execution"] = clients.execute(str(v.id))
            item["status"] = "done" if (out["execution"] or {}).get("status") == "executed" else "failed"
        elif v.verdict == "APPROVAL":
            item["status"] = "awaiting your approval"
    item["owner_feedback"] = "accepted" if body.accepted else "dismissed"
    if not body.accepted:
        item["status"] = "dismissed"
    flag_modified(b, "facts")
    db.commit()
    on_suggestion(item["text"], body.accepted)
    return {"item": item, **out}


# ----------------------------------------------------------------------------------------------- threaded chat + hygiene
class ChatBody(BaseModel):
    text: str
    thread: str = "main"
    reply_to: str | None = None


@router.post("/chat", dependencies=api)
async def chat(body: ChatBody, db: Session = Depends(get_db)):
    from agentoodle.overseer.chat import answer

    return await answer(db, body.text, body.thread, body.reply_to)


ACTIONABLE_DAYS = 7


def prune_old_messages(db: Session, days: int = 30) -> int:
    """The owner's own button: already-read passive messages (job-updates, digest, n-*) older than `days` (min 7). A talk in which the owner wrote stays."""
    days = max(7, min(365, int(days)))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    res = db.execute(
        delete(OverseerMessage).where(
            OverseerMessage.read.is_(True),
            OverseerMessage.created_at < cutoff,
            OverseerMessage.thread.not_in(select(OverseerMessage.thread).where(OverseerMessage.role == "owner").distinct()),
            or_(OverseerMessage.thread.in_(PASSIVE_THREADS), OverseerMessage.thread.like("n-%")),
        )
    )
    db.commit()
    return int(res.rowcount or 0)


@router.get("/chat/threads", dependencies=api)
def chat_threads(db: Session = Depends(get_db)):
    since = datetime.now(timezone.utc) - timedelta(days=ACTIONABLE_DAYS)
    rows = db.execute(select(OverseerMessage.thread, func.max(OverseerMessage.created_at), func.count())
                      .group_by(OverseerMessage.thread).order_by(func.max(OverseerMessage.created_at).desc())).all()
    unread = dict(db.execute(select(OverseerMessage.thread, func.count()).where(OverseerMessage.read.is_(False), OverseerMessage.role != "owner")
                             .group_by(OverseerMessage.thread)).all())
    unread_recent = dict(db.execute(select(OverseerMessage.thread, func.count()).where(
        OverseerMessage.read.is_(False), OverseerMessage.role != "owner", OverseerMessage.created_at >= since)
        .group_by(OverseerMessage.thread)).all())
    titles = {}
    for t, *_ in rows:
        if t.startswith("n-"):
            first = db.scalar(select(OverseerMessage).where(OverseerMessage.thread == t).order_by(OverseerMessage.created_at).limit(1))
            titles[t] = ((first.refs or {}).get("title") if first else None) or "Notification"
    out = []
    for t, last, n in rows:
        u = unread.get(t, 0)
        ur = unread_recent.get(t, 0)
        out.append({"thread": t, "title": titles.get(t), "last": _iso(last), "messages": n, "unread": u, "unread_recent": ur, "unread_stale": max(0, u - ur)})
    return out


class MarkReadBody(BaseModel):
    thread: str | None = None


@router.post("/chat/mark-all-read", dependencies=api)
def chat_mark_all_read(body: MarkReadBody | None = None, db: Session = Depends(get_db)):
    stmt = update(OverseerMessage).where(OverseerMessage.read.is_(False))
    if body and body.thread:
        stmt = stmt.where(OverseerMessage.thread == body.thread)
    res = db.execute(stmt.values(read=True))
    db.commit()
    return {"marked": int(res.rowcount or 0)}


class ArchiveBody(BaseModel):
    days: int = ACTIONABLE_DAYS


@router.post("/chat/archive-stale", dependencies=api)
def chat_archive_stale(body: ArchiveBody | None = None, db: Session = Depends(get_db)):
    """Mark unread messages older than `days` (default 7) as read so stale questions stop screaming."""
    days = max(1, min(365, int(body.days if body else ACTIONABLE_DAYS)))
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    res = db.execute(
        update(OverseerMessage).where(OverseerMessage.read.is_(False), OverseerMessage.created_at < cutoff).values(read=True)
    )
    db.commit()
    return {"archived": int(res.rowcount or 0), "days": days}


class PruneBody(BaseModel):
    days: int = 30


@router.post("/chat/prune", dependencies=api)
def chat_prune(body: PruneBody | None = None, db: Session = Depends(get_db)):
    """Delete ONLY already-read passive messages (job-updates, digest, n-*) older than `days` (min 7)."""
    days = max(7, min(365, int(body.days if body else 30)))
    return {"pruned": prune_old_messages(db, days), "days": days}


@router.get("/chat/{thread}", dependencies=api)
def chat_thread(thread: str, limit: int = 100, db: Session = Depends(get_db)):
    # Mark ALL unread messages in this thread read (not just the latest `limit` window), so long threads reach 0 unread.
    db.execute(update(OverseerMessage).where(OverseerMessage.thread == thread, OverseerMessage.read.is_(False)).values(read=True))
    db.commit()
    rows = list(db.scalars(select(OverseerMessage).where(OverseerMessage.thread == thread).order_by(OverseerMessage.created_at.desc()).limit(limit)))
    return [{"id": str(r.id), "created_at": _iso(r.created_at), "role": r.role, "text": r.text, "initiated": r.initiated, "refs": r.refs}
            for r in reversed(rows)]


@router.delete("/chat/{thread}", dependencies=api)
def delete_chat_thread(thread: str, db: Session = Depends(get_db)):
    res = db.execute(delete(OverseerMessage).where(OverseerMessage.thread == thread))
    db.commit()
    if not res.rowcount:
        raise HTTPException(404, "thread not found")
    return {"deleted": int(res.rowcount)}


class InvestigateBody(BaseModel):
    text: str


@router.post("/investigate", dependencies=api)
def investigate(body: InvestigateBody):
    from agentoodle.overseer.chat import _start_investigation

    _start_investigation(body.text)
    return {"started": True}


@router.post("/chat/from-notification/{event_id}", dependencies=api)
def chat_from_notification(event_id: uuid.UUID, db: Session = Depends(get_db)):
    """Open (or reuse) a threaded discussion seeded with a notification event."""
    from agentoodle.api.routes.notifications import describe
    from agentoodle.models import ExecutionEvent, Task

    ev = db.get(ExecutionEvent, event_id)
    if ev is None:
        raise HTTPException(404, "notification not found")
    thread = f"n-{str(event_id)[:8]}"
    if db.scalar(select(OverseerMessage.id).where(OverseerMessage.thread == thread).limit(1)):
        return {"thread": thread}
    task = db.get(Task, ev.task_id) if ev.task_id else None
    n = describe(ev, (task.prompt if task else "")[:90])
    d = ev.details or {}
    q = None
    if d.get("message_id"):
        q = db.get(OverseerMessage, uuid.UUID(d["message_id"]))
    elif n["question"]:
        q = db.scalar(select(OverseerMessage).where(OverseerMessage.initiated.is_(True), OverseerMessage.text == n["full"])
                      .order_by(OverseerMessage.created_at.desc()).limit(1))
    lines = [f"**{n['title']}** · {_iso(ev.created_at)[:16].replace('T', ' ')} UTC", "", n["full"]]
    refs: dict[str, Any] = {"notification": str(event_id), "open": n["open"], "title": n["title"]}
    if q is not None:
        dec = db.scalar(select(OverseerDecision).where(OverseerDecision.correlation_id == (q.refs or {}).get("correlation_id"))
                        .order_by(OverseerDecision.created_at.desc()).limit(1)) if (q.refs or {}).get("correlation_id") else None
        if dec is not None:
            lines += ["", f"**What I observed:** {dec.situation[:500]}", f"**My assessment:** {dec.justification[:500]}"]
            refs["decisions"] = [str(dec.id)]
        refs.update({k: v for k, v in (q.refs or {}).items() if k in ("answers", "answered", "answer", "suggestion")})
        refs["source_question"] = str(q.id)
    if task is not None:
        lines += ["", f"**Job:** {task.prompt[:300]}", f"**Status:** {task.status}"]
        if task.error:
            lines.append(f"**Error:** {task.error[:400]}")
        out = (task.result or {}).get("final_output") or (task.result or {}).get("summary") if isinstance(task.result, dict) else None
        if out:
            lines.append(f"**Result:** {str(out)[:600]}")
    if ev.event_type in {"approval.pending", "hitl.requested"}:
        refs["pending"] = [str(event_id)]
    lines += ["", "_Ask me anything about this — why, what happens next, what you'd like me to do._"]
    db.add(OverseerMessage(thread=thread, role="overseer", text="\n".join(lines), initiated=bool(n["question"]), refs=refs))
    db.commit()
    return {"thread": thread, "title": n["title"]}
