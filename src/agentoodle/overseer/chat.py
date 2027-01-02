"""Messages of the platform to its owner, and what the owner writes back.

There is one agent the owner talks to. An answer to a question the platform asked carries on with what was asked, through the Guardian; everything else is a
message to the main agent like one typed on the Chat page, with what was said here before. Nothing written here approves anything: that takes the button on a card."""
from __future__ import annotations

import asyncio
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Task
from agentoodle.overseer.detectors import Finding
from agentoodle.overseer.models import AgentTrust, OverseerDecision, OverseerEvent, OverseerMessage, OverseerProposal

def _records(db: Session, question: str) -> tuple[str, dict[str, Any]]:
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    decisions = list(db.scalars(select(OverseerDecision).where(OverseerDecision.created_at > since)
                                .order_by(OverseerDecision.created_at.desc()).limit(15)))
    q = question.lower()
    # "why did you pause Agent-03?" → the matching decision first
    texts = {d.id: (d.situation + d.chosen + d.justification).lower() for d in decisions}
    rare = {w: 1 - sum(w in t for t in texts.values()) / len(texts) for w in set(re.findall(r"[\w\-]{3,}", q))} if texts else {}
    decisions.sort(key=lambda d: -sum(weight for w, weight in rare.items() if w in texts[d.id]))   # a word that stands in all of them says nothing
    events = list(db.scalars(select(OverseerEvent).where(OverseerEvent.ts > since, OverseerEvent.privacy == "normal")
                             .order_by(OverseerEvent.seq.desc()).limit(40)))
    running = list(db.scalars(select(Task).where(Task.status.in_(["running", "queued", "awaiting_approval", "blocked"])).limit(20)))
    pending = list(db.scalars(select(OverseerProposal).where(OverseerProposal.status == "awaiting_approval").limit(10)))
    fleet = list(db.scalars(select(AgentTrust).limit(30)))
    from agentoodle.integrations.platform.apps import overview

    text = "CONNECTED APPS (now):\n" + (overview(db) or "- none") + "\n\nDECISIONS (most relevant first):\n" + "\n".join(
        f"- {d.created_at:%H:%M} [{d.id}] trigger={d.trigger}: {d.situation} → chose: {d.chosen}. Why: {d.justification}"
        + (f" Devil's advocate: {d.devils_advocate}" if d.devils_advocate else "") for d in decisions)
    text += "\n\nRECENT EVENTS:\n" + "\n".join(f"- {e.ts:%H:%M:%S} {e.stream.upper()} {e.actor}: {e.message}" for e in reversed(events))
    text += "\n\nJOBS NOW:\n" + "\n".join(f"- {str(t.id)[:8]} {t.status}: {t.prompt}" for t in running)
    text += "\n\nPENDING APPROVALS:\n" + "\n".join(f"- {p.id}: {p.action} {p.target} ({p.reason})" for p in pending)
    from agentoodle.overseer.hands import reach

    text += "\n\nWHAT THE PLATFORM HAS AND KNOWS:\n" + reach(db, question)
    text += "\n\nAGENT TRUST:\n" + "\n".join(f"- {r.name}: {r.trust:.2f} {r.state}" for r in fleet)
    try:
        from agentoodle.overseer.vault.understanding import constraints_for
        owner = constraints_for(question, limit=10, permission="analyse")   # answering the owner = analysis, not action
        if owner:
            text += "\n\nOWNER CONTEXT:\n" + owner
    except Exception:  # noqa: BLE001
        pass
    try:   # the Overseer's own study of the owner's world: coverage, gaps, connections, notes, changed preferences
        from agentoodle.overseer.vault.coverage import digest
        from agentoodle.overseer.vault.store import vault_session
        with vault_session() as vdb:
            world = digest(vdb)
        if world:
            text += "\n\nWHAT I KNOW ABOUT THE OWNER'S WORLD (my own study):\n" + world
    except Exception:  # noqa: BLE001
        pass
    try:   # self-check, causes, forecasts, calibration, plans, calendar, learning
        text += "\n\n" + _intel_records(db)
    except Exception:  # noqa: BLE001
        pass
    refs = {"decisions": [str(d.id) for d in decisions[:3]], "pending": [str(p.id) for p in pending]}
    return text, refs


def _intel_records(db: Session) -> str:
    from agentoodle.overseer import learning, plans
    from agentoodle.overseer.reasoning import calibration, predictions
    from agentoodle.overseer.vault.quality import links, review_questions
    from agentoodle.overseer.vault.store import state_get, vault_session
    out = []
    with vault_session() as vdb:
        rq = review_questions(vdb, 6)
        if rq:
            out.append("MY SELF-CHECK — facts I am no longer sure are true (asked the owner): " +
                       " | ".join(f"“{q['statement']}” ({q['why']})" for q in rq))
        cs = links(vdb, "contradiction", "open", 5)
        if cs:
            out.append("MY SELF-CHECK — contradictions found: " + " | ".join(
                f"“{c['a']['text']}” vs “{c['b']['text']}” ({c['note']})" for c in cs))
        ca = links(vdb, "causal", None, 6)
        if ca:
            out.append("CAUSES I INFERRED: " + " | ".join(f"{c['a']['text']} → {c['b']['text']}: {c['note']} ({c['score']:.0%})" for c in ca))
        wl = links(vdb, "world_link", None, 5)
        if wl:
            out.append("NEWS LINKED TO THE OWNER: " + " | ".join(x["note"] for x in wl))
        pr = predictions(vdb, 12)
        if pr:
            out.append("MY FORECASTS: " + " | ".join(f"“{x['statement']}” {x['probability']:.0%} → {x['status']}"
                                                    + (f" ({x['resolution']})" if x["resolution"] else f" (check by {x['resolve_by'][:10]})") for x in pr))
        out.append("MY CALIBRATION: " + calibration(vdb)["summary"])
        cal = state_get(vdb, "calendar_events", []) or []
        if cal:
            out.append("OWNER'S CALENDAR (next): " + " | ".join(f"{e['summary']} {e['start'][:16]}" for e in cal))
    act = plans.plans(db, include_done=False)
    if act:
        out.append("ACTIVE PLANS: " + " | ".join(f"{p_['goal']}: " + ", ".join(f"{s_['title']} [{s_['status']}, {s_['when'][:10]}]"
                                                                                     for s_ in p_['steps']) for p_ in act))
    lr = learning.report(db)
    if lr["kinds"]:
        out.append("WHAT WORKS FOR WHICH TASKS: " + " | ".join(
            f"{k['kind']}: {k['runs']} runs, {k['success_rate']:.0%} ok" + (f", best agent {k['agents'][0]['name']}" if k["agents"] else "")
            for k in lr["kinds"]))
    return "\n".join(out)


def _start_investigation(question: str) -> None:
    from agentoodle.db import PlatformSession
    from agentoodle.overseer.brain import Brain

    def run() -> None:
        with PlatformSession() as db:
            f = Finding("owner_request", f"owner:{datetime.now(timezone.utc):%Y%m%d%H%M%S}", 2, question[:300])
            asyncio.run(Brain().handle(db, f))
    threading.Thread(target=run, daemon=True).start()


_REPLY = """The platform asked its owner QUESTION; REPLY is what the owner wrote back. "means":
- "proceed": the owner agrees to what QUESTION proposes, and adds nothing to it
- "decline": the owner does not want it, or not now
- "choice": the owner answers with something of their own: a choice, a change, a detail that was asked for
- "other": REPLY is not an answer to QUESTION: a question back, a remark, another subject"""


async def _meant(question: str, reply: str) -> str:
    from agentoodle.llm.judge import ask

    kinds = ["proceed", "decline", "choice", "other"]
    said = await ask(_REPLY, f"QUESTION: {question}\n\nREPLY: {reply}", {
        "type": "object", "required": ["means"], "properties": {"means": {"type": "string", "enum": kinds}}}, max_tokens=40) or {}
    return said.get("means") if said.get("means") in kinds else "other"


async def _answer_question(db: Session, text: str, thread: str, reply_to: str | None) -> dict[str, Any] | None:
    """The owner answers a question the Overseer asked (notification / 'Questions for you'). Yes → it carries on with
    what it asked about, through the normal Guardian path (approval cards still apply); no → it leaves it."""
    import uuid as _uuid
    qmsg = None
    if reply_to:
        try:
            qmsg = db.get(OverseerMessage, _uuid.UUID(reply_to))
        except ValueError:
            qmsg = None
    if qmsg is None and (thread == ASK_THREAD or thread.startswith("n-")):
        qmsg = db.scalar(select(OverseerMessage).where(OverseerMessage.thread == thread, OverseerMessage.role == "overseer",
                                                       OverseerMessage.initiated.is_(True)).order_by(OverseerMessage.created_at.desc()).limit(1))
    if qmsg is None or not qmsg.initiated or (qmsg.refs or {}).get("answered"):
        return None
    opts = (qmsg.refs or {}).get("answers") or []
    chosen = next((o for o in opts if o.get("label", "").strip().lower() == text.strip().lower()), None)
    means = chosen.get("means") if chosen else await _meant(qmsg.text, text)
    if means == "other":
        return None                       # a follow-up question or remark: the normal chat answers it, with this session as context
    qmsg.refs = {**(qmsg.refs or {}), "answered": means, "answer": text[:300]}
    src = (qmsg.refs or {}).get("source_question")
    if src:                                # the same question in "Questions for you" shows the answer too
        orig = db.get(OverseerMessage, _uuid.UUID(src))
        if orig is not None:
            orig.refs = {**(orig.refs or {}), "answered": means, "answer": text[:300]}
    if means in {"useful", "not_useful"}:
        reply = _judged(db, qmsg, means == "useful")
    elif means == "decline":
        reply = "Understood — I'll leave it. I've noted your answer."
    else:
        _start_investigation(f"You asked the owner: “{qmsg.text}”. The owner answered: “{text}”"
                             + (" — carry on as you proposed." if means == "proceed" else " — carry on using exactly that answer."))
        reply = (f"Thanks — carrying on with “{text[:120]}”. Anything that needs your approval will still appear as an approval card.")
    msg = OverseerMessage(thread=thread, role="overseer", text=reply, refs={"answer_to": str(qmsg.id)})
    db.add(msg)
    db.commit()
    return {"reply": reply, "refs": msg.refs, "thread": thread, "id": str(msg.id), "learned": []}


def _judged(db: Session, qmsg: OverseerMessage, useful: bool) -> str:
    """The owner said whether something it found out was useful: learned for that area, and acted on when it was an offer."""
    import uuid as _uuid

    from agentoodle.cognition import explorer, proactive, teams
    from agentoodle.cognition.models import Investigation

    ref = (qmsg.refs or {}).get("suggestion")
    s = proactive.feedback(db, _uuid.UUID(ref), useful) if ref else None
    if s is None:
        return "Thanks, noted."
    if s.kind == teams.KIND:
        return teams.make(s) if useful else "Fine, everything stays as it is. I will not propose it again."
    if s.kind == explorer.KEEP:
        area = next((str((i.scope or {}).get("area")) for i in db.scalars(select(Investigation).where(Investigation.specialty == explorer.SPECIALTY))
                     if f"keep:{explorer.kind_of(str((i.scope or {}).get('area') or ''))}" == s.dedupe_key), "")
        return explorer.keep(db, area) if useful and area else "Fine, no agent for it. I will still tell you when I come across something."
    return "Thanks. I will look for more of this kind." if useful else "Thanks. I will look into this kind of thing less often."


ASK_THREAD = "overseer-initiated"


async def answer(db: Session, text: str, thread: str = "main", reply_to: str | None = None) -> dict[str, Any]:
    from agentoodle.overseer import hands

    earlier = []                             # what the platform wrote since the owner last did: the main agent's own chat does not hold it
    for m in db.scalars(select(OverseerMessage).where(OverseerMessage.thread.in_((thread, "together") if thread == "telegram" else (thread,))).order_by(OverseerMessage.created_at.desc()).limit(50)):
        if m.role == "owner":
            break
        if not (m.refs or {}).get("order"):
            earlier.append(f"[{m.created_at:%Y-%m-%d %H:%M} UTC] {m.text}")
    db.add(OverseerMessage(thread=thread, role="owner", text=text, read=True))
    db.commit()
    done = await _answer_question(db, text, thread, reply_to)
    if done:
        return done
    hands.start(text, thread, "\n\n".join(reversed(earlier)))
    return {"reply": "", "waiting": True, "refs": {}, "thread": thread, "id": None, "learned": []}
