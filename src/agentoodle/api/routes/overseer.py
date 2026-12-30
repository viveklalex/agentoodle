"""Overseer API: Control Center, Live Intelligence stream, Overseer chat, approvals, permissions, constitution,
Owner Intelligence (vault), sensors and the kill switch.

Auth layers
  * X-API-Key (platform key, if configured)            → read-only views, Overseer chat, kill switch
  * X-Owner-Session (Control Center sign-in)          → approvals, policy, constitution, vault, clearing the kill switch
  * Authorization: Bearer <ingest token>              → host agent ingest + host kill (no API key needed)"""
from __future__ import annotations

import asyncio
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle import net
from agentoodle.config import get_settings
from agentoodle.db import SessionLocal, get_db
from agentoodle.models import Agent, Task
from agentoodle.overseer import audit as audit_mod
from agentoodle.overseer import clients, constitution, guardian, killswitch, owner_auth, playbooks, trust
from agentoodle.overseer.events import to_dict
from agentoodle.overseer.models import (AgentTrust, GuardianVerdict, OverseerAudit, OverseerBriefing, OverseerDecision,
                                        OverseerEvent, OverseerMessage, OverseerPolicy, OverseerProposal, OwnerApproval,
                                        SensorStatus, WatchTopic, WorldItem)
from agentoodle.overseer.owner_auth import require_owner
from agentoodle.overseer.policy import permission_table
from agentoodle.overseer.settings import get_overseer_settings, ingest_token
from agentoodle.security import require_api_key

router = APIRouter(prefix="/api/v1/overseer", tags=["overseer"])
api = [Depends(require_api_key)]


def _iso(dt):
    return dt.isoformat() if dt else None


def _ingest_ok(authorization: str | None) -> bool:
    return bool(authorization) and hmac.compare_digest(authorization, f"Bearer {ingest_token()}")


# =============================================================================================== status
@router.get("/status", dependencies=api)
def status(db: Session = Depends(get_db)):
    con = constitution.load()
    pol, ver = guardian.owner_policy(db)
    hb = db.scalar(select(OverseerEvent.ts).where(OverseerEvent.kind == "heartbeat").order_by(OverseerEvent.seq.desc()).limit(1))
    # Current activity = the Overseer's latest non-heartbeat event, if it happened in the last 2 minutes.
    last_ev = db.scalar(select(OverseerEvent).where(OverseerEvent.source == "overseer", OverseerEvent.kind != "heartbeat")
                        .order_by(OverseerEvent.seq.desc()).limit(1))
    killed = killswitch.is_engaged(db)
    ts = last_ev.ts if last_ev else None
    recent = ts and (datetime.now(timezone.utc) - (ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc))).total_seconds() < 120
    thinking = last_ev.stream if recent else None
    state = "KILLED" if killed else ("Thinking" if thinking == "thinking" else "Acting" if thinking in {"action", "decision"} else "Observing")
    s = get_overseer_settings()
    svc = {}
    for name, url in (("guardian", s.guardian_url), ("gateway", s.gateway_url), ("opa", s.opa_url)):
        if not url:
            svc[name] = {"mode": "in-process" if name != "opa" else "off", "ok": name != "opa" or None}
            continue
        try:
            r = net.get(f"{url.rstrip('/')}/health", timeout=2)
            svc[name] = {"mode": "service", "ok": r.status_code == 200, **(r.json() if r.headers.get("content-type", "").startswith("application/json") else {})}
        except Exception as exc:  # noqa: BLE001
            svc[name] = {"mode": "service", "ok": False, "error": str(exc)[:120]}
    return {
        "state": state, "kill_switch": killed, "autonomy": pol.get("autonomy") or con["policy"].get("autonomy_default") or "observe",
        "constitution": {"ok": con["ok"], "reason": con["reason"], "version": con["version_hash"], "pending": constitution.pending()},
        "policy_version": ver, "last_heartbeat": _iso(hb), "services": svc,
        "sensors": [{"name": r.name, "enabled": r.enabled, "healthy": r.healthy, "last_seen": _iso(r.last_seen), "detail": r.detail}
                    for r in db.scalars(select(SensorStatus))],
        "pending_approvals": db.scalar(select(func.count()).select_from(OverseerProposal).where(OverseerProposal.status == "awaiting_approval")) or 0,
        "unread_overseer_messages": db.scalar(select(func.count()).select_from(OverseerMessage).where(
            OverseerMessage.initiated.is_(True), OverseerMessage.read.is_(False),
            OverseerMessage.created_at > datetime.now(timezone.utc) - timedelta(days=7))) or 0,                  # older ones are history, not news
        "owner_passphrase_set": owner_auth.passphrase_set(),
    }


# =============================================================================================== owner sign-in
class Passphrase(BaseModel):
    passphrase: str


@router.post("/owner/setup", dependencies=api)
def owner_setup(body: Passphrase, db: Session = Depends(get_db)):
    if owner_auth.passphrase_set():
        raise HTTPException(409, "owner passphrase already set")
    try:
        owner_auth.set_passphrase(body.passphrase)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    audit_mod.audit(db, "owner", "owner.passphrase_set")
    token, exp = owner_auth.create_session(db)
    return {"session": token, "expires_at": exp.isoformat()}


@router.post("/owner/login", dependencies=api)
def owner_login(body: Passphrase, db: Session = Depends(get_db)):
    if not owner_auth.check_passphrase(body.passphrase):
        audit_mod.audit(db, "unknown", "owner.login_failed")
        raise HTTPException(401, "wrong passphrase")
    token, exp = owner_auth.create_session(db)
    audit_mod.audit(db, "owner", "owner.login")
    return {"session": token, "expires_at": exp.isoformat()}


@router.post("/owner/logout", dependencies=api)
def owner_logout(owner=Depends(require_owner), db: Session = Depends(get_db)):
    owner.revoked = True
    db.commit()
    return {"ok": True}


# =============================================================================================== kill switch
class KillBody(BaseModel):
    reason: str = ""


@router.post("/kill")
def kill(body: KillBody, db: Session = Depends(get_db), x_api_key: str | None = Header(default=None),
         authorization: str | None = Header(default=None)):
    """Anyone authenticated may STOP everything (API key, or the host agent's ingest token)."""
    expected = get_settings().api_key
    if not (_ingest_ok(authorization) or not expected or (x_api_key and hmac.compare_digest(x_api_key, expected))):
        raise HTTPException(401, "authentication required")
    return killswitch.engage(db, "host" if _ingest_ok(authorization) else "control-center", body.reason)


class ClearBody(BaseModel):
    phrase: str


@router.post("/kill/clear", dependencies=api)
def kill_clear(body: ClearBody, owner=Depends(require_owner), db: Session = Depends(get_db)):
    try:
        return killswitch.clear(db, f"owner:{owner.id[:8]}", body.phrase)
    except PermissionError as exc:
        raise HTTPException(400, f"{exc}. Type exactly: {killswitch.CLEAR_PHRASE}") from exc


@router.get("/kill/phrase", dependencies=api)
def kill_phrase():
    return {"phrase": killswitch.CLEAR_PHRASE}


# =============================================================================================== ingest (host agent)
@router.post("/ingest")
def ingest(batch: dict[str, Any], db: Session = Depends(get_db), authorization: str | None = Header(default=None)):
    if not _ingest_ok(authorization):
        raise HTTPException(401, "bad ingest token")
    from agentoodle.overseer.sensors.computer import ingest as do_ingest
    return {"events": do_ingest(db, batch)}


# =============================================================================================== events + live stream
@router.get("/events", dependencies=api)
def events(stream: str | None = None, source: str | None = None, since_seq: int = 0, before_seq: int | None = None,
           min_severity: int = 0, agent: str | None = None, q: str | None = None, limit: int = 200, db: Session = Depends(get_db)):
    stmt = select(OverseerEvent).where(OverseerEvent.seq > since_seq, OverseerEvent.severity >= min_severity)
    if before_seq:
        stmt = stmt.where(OverseerEvent.seq < before_seq)
    if stream:
        stmt = stmt.where(OverseerEvent.stream.in_(stream.split(",")))
    if source:
        stmt = stmt.where(OverseerEvent.source.in_(source.split(",")))
    if agent:
        stmt = stmt.where(OverseerEvent.actor.ilike(f"%{agent}%"))
    if q:
        stmt = stmt.where(OverseerEvent.message.ilike(f"%{q}%"))
    rows = list(db.scalars(stmt.order_by(OverseerEvent.seq.desc()).limit(min(max(limit, 1), 1000))))
    return [to_dict(e) for e in reversed(rows)]


@router.get("/events/{seq}/related", dependencies=api)
def related(seq: int, db: Session = Depends(get_db)):
    ev = db.get(OverseerEvent, seq)
    if ev is None:
        raise HTTPException(404, "event not found")
    rows = list(db.scalars(select(OverseerEvent).where(OverseerEvent.correlation_id == ev.correlation_id).order_by(OverseerEvent.seq))) \
        if ev.correlation_id else [ev]
    decision = db.scalar(select(OverseerDecision).where(OverseerDecision.correlation_id == ev.correlation_id)) if ev.correlation_id else None
    return {"events": [to_dict(e) for e in rows], "decision": _decision(db, decision) if decision else None}


@router.post("/events/{seq}/reveal", dependencies=api)
def reveal(seq: int, owner=Depends(require_owner), db: Session = Depends(get_db)):
    ev = db.get(OverseerEvent, seq)
    if ev is None:
        raise HTTPException(404, "event not found")
    audit_mod.audit(db, f"owner:{owner.id[:8]}", "event.revealed", str(seq))
    return to_dict(ev, reveal=True)


@router.get("/stream", dependencies=api)
async def stream(request: Request, since_seq: int | None = None, last_event_id: str | None = Header(default=None)):
    """Server-Sent Events. Replays from Last-Event-ID (or since_seq) so reconnects miss nothing."""
    start = int(last_event_id) if (last_event_id or "").isdigit() else since_seq
    if start is None:
        with SessionLocal() as db:
            start = max(0, (db.scalar(select(func.max(OverseerEvent.seq))) or 0) - 200)

    async def gen():
        cursor = start
        idle = 0
        while not await request.is_disconnected():
            with SessionLocal() as db:
                rows = list(db.scalars(select(OverseerEvent).where(OverseerEvent.seq > cursor).order_by(OverseerEvent.seq).limit(500)))
            for e in rows:
                cursor = e.seq
                yield f"id: {e.seq}\nevent: {e.stream}\ndata: {json.dumps(to_dict(e))}\n\n"
            if not rows:
                idle += 1
                if idle % 15 == 0:
                    yield ": keep-alive\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/stream/stats", dependencies=api)
def stream_stats(db: Session = Depends(get_db)):
    now = datetime.now(timezone.utc)
    per_min = db.scalar(select(func.count()).select_from(OverseerEvent).where(OverseerEvent.ts > now - timedelta(minutes=1))) or 0
    thinking_hr = db.scalar(select(func.count()).select_from(OverseerDecision).where(OverseerDecision.created_at > now - timedelta(hours=1))) or 0
    observations_hr = db.scalar(select(func.count()).select_from(OverseerEvent).where(OverseerEvent.stream == "observation",
                                                                                       OverseerEvent.ts > now - timedelta(hours=1))) or 0
    return {"events_per_min": per_min, "thinking_calls_per_hour": thinking_hr, "observations_per_hour": observations_hr,
            "llm_calls_saved_by_detectors": max(0, observations_hr - thinking_hr)}


# =============================================================================================== decisions / proposals / approvals
def _by(db: Session, model, column, ids: list) -> dict[Any, list]:
    """The rows that belong to each of these, oldest first, asked for all of them together."""
    out: dict[Any, list] = {}
    for row in db.scalars(select(model).where(column.in_(ids)).order_by(model.created_at)) if ids else []:
        out.setdefault(getattr(row, column.key), []).append(row)
    return out


def _decision(db: Session, d: OverseerDecision) -> dict[str, Any]:
    return _decisions(db, [d])[0]


def _decisions(db: Session, rows: list[OverseerDecision]) -> list[dict[str, Any]]:
    props = _by(db, OverseerProposal, OverseerProposal.decision_id, [d.id for d in rows])
    shown = {p["id"]: p for p in _proposals(db, [p for many in props.values() for p in many])}
    return [_decision_out(d, [shown[str(p.id)] for p in props.get(d.id, [])]) for d in rows]


def _decision_out(d: OverseerDecision, props: list[dict[str, Any]]) -> dict[str, Any]:
    return {"id": str(d.id), "created_at": _iso(d.created_at), "trigger": d.trigger, "situation": d.situation, "options": d.considered,
            "chosen": d.chosen, "justification": d.justification, "devils_advocate": d.devils_advocate, "confidence": d.confidence,
            "expected_result": d.expected_result, "outcome": d.outcome, "outcome_note": d.outcome_note, "correlation_id": d.correlation_id,
            "proposals": props}


def _proposals(db: Session, rows: list[OverseerProposal]) -> list[dict[str, Any]]:
    ids = [p.id for p in rows]
    said, asked = _by(db, GuardianVerdict, GuardianVerdict.proposal_id, ids), _by(db, OwnerApproval, OwnerApproval.proposal_id, ids)
    return [_proposal(p, said.get(p.id, [None])[-1], asked.get(p.id, [None])[-1]) for p in rows]


def _proposal(p: OverseerProposal, v: GuardianVerdict | None, a: OwnerApproval | None) -> dict[str, Any]:
    return {"id": str(p.id), "created_at": _iso(p.created_at), "proposer": p.proposer, "action": p.action, "target": p.target,
            "params": p.params, "reason": p.reason, "devils_advocate": p.devils_advocate, "status": p.status,
            "class": p.permission_class, "risk": p.risk, "result": p.result, "action_hash": p.action_hash,
            "verdict": {"verdict": v.verdict, "reasons": v.reasons, "expires_at": _iso(v.expires_at)} if v else None,
            "approval": {"status": a.status, "expires_at": _iso(a.expires_at)} if a else None,
            "decision_id": str(p.decision_id) if p.decision_id else None, "correlation_id": p.correlation_id}


@router.get("/decisions", dependencies=api)
def decisions(limit: int = 50, db: Session = Depends(get_db)):
    return _decisions(db, list(db.scalars(select(OverseerDecision).order_by(OverseerDecision.created_at.desc()).limit(min(limit, 500)))))


@router.get("/decisions/{did}", dependencies=api)
def decision(did: uuid.UUID, db: Session = Depends(get_db)):
    d = db.get(OverseerDecision, did)
    if d is None:
        raise HTTPException(404, "decision not found")
    out = _decision(db, d)
    out["events"] = [to_dict(e) for e in db.scalars(select(OverseerEvent).where(OverseerEvent.correlation_id == d.correlation_id).order_by(OverseerEvent.seq))]
    return out


@router.get("/proposals", dependencies=api)
def proposals(status: str | None = None, limit: int = 100, db: Session = Depends(get_db)):
    stmt = select(OverseerProposal)
    if status:
        stmt = stmt.where(OverseerProposal.status.in_(status.split(",")))
    return _proposals(db, list(db.scalars(stmt.order_by(OverseerProposal.created_at.desc()).limit(min(limit, 500)))))


@router.get("/approvals", dependencies=api)
def approvals(db: Session = Depends(get_db)):
    return _proposals(db, list(db.scalars(select(OverseerProposal).where(OverseerProposal.status == "awaiting_approval").order_by(OverseerProposal.created_at.desc()))))


class ApprovalBody(BaseModel):
    approve: bool
    note: str = ""
    edited_params: dict[str, Any] | None = None


@router.post("/approvals/{pid}", dependencies=api)
def decide(pid: uuid.UUID, body: ApprovalBody, owner=Depends(require_owner), db: Session = Depends(get_db)):
    """The ONLY way to approve: owner session + this button. Approval is bound to this exact action hash."""
    try:
        res = guardian.decide_approval(db, pid, owner.id, body.approve, body.note, body.edited_params)
    except (LookupError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    if res.get("verdict") == "ALLOW":
        v = db.scalar(select(GuardianVerdict).where(GuardianVerdict.proposal_id == pid, GuardianVerdict.verdict == "ALLOW")
                      .order_by(GuardianVerdict.created_at.desc()).limit(1))
        res["execution"] = clients.execute(str(v.id)) if v else None
    p = db.get(OverseerProposal, pid)
    if p is not None and p.proposer != "owner":
        from agentoodle.overseer.behaviour import on_decision
        on_decision(p.action, p.reason or "", body.approve, body.note or "")
    return res


class OwnerAction(BaseModel):
    action: str
    target: str = ""
    params: dict[str, Any] = {}
    reason: str = ""


@router.post("/owner/actions", dependencies=api)
def owner_action(body: OwnerAction, owner=Depends(require_owner), db: Session = Depends(get_db)):
    """Owner-initiated control (suspend/resume an agent, pause a job…). Still goes through Guardian + Gateway; class D stays denied."""
    p, v = guardian.propose(db, proposer="owner", action=body.action, target=body.target, params=body.params,
                            reason=body.reason or f"owner {owner.id[:8]} from the Control Center")
    out = {"proposal_id": str(p.id), "verdict": v.verdict, "reasons": v.reasons}
    if v.verdict == "ALLOW":
        out["execution"] = clients.execute(str(v.id))
    return out


# =============================================================================================== fleet
@router.get("/fleet", dependencies=api)
def fleet(db: Session = Depends(get_db)):
    out = []
    running = list(db.scalars(select(Task).where(Task.status.in_(["running", "queued", "blocked", "awaiting_approval"]))))
    known = {t.subject: t for t in db.scalars(select(AgentTrust))}
    for a in db.scalars(select(Agent).order_by(Agent.name)):
        t = known.get(str(a.id))
        jobs = [{"id": str(x.id), "status": x.status, "prompt": x.prompt[:100]} for x in running if str(a.id) in (x.agent_ids or [])]
        out.append({"id": str(a.id), "name": a.name, "role": a.role, "status": a.status, "jobs": jobs,
                    "trust": trust.as_dict(t) if t else {"trust": 0.5, "state": "active", "history": []}})
    ov = db.get(AgentTrust, "overseer")
    return {"agents": out, "overseer_trust": trust.as_dict(ov) if ov else None}


# =============================================================================================== permissions / policy
@router.get("/permissions", dependencies=api)
def permissions(db: Session = Depends(get_db)):
    con = constitution.load()
    pol, ver = guardian.owner_policy(db)
    return {"table": permission_table(con["policy"], pol), "policy": pol, "version": ver, "constitution_ok": con["ok"]}


class PolicyBody(BaseModel):
    body: dict[str, Any]
    note: str = ""


@router.put("/policy", dependencies=api)
def put_policy(body: PolicyBody, owner=Depends(require_owner), db: Session = Depends(get_db)):
    try:
        row = guardian.save_owner_policy(db, body.body, body.note, owner.id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"version": row.version}


@router.get("/policy/history", dependencies=api)
def policy_history(db: Session = Depends(get_db)):
    return [{"version": r.version, "created_at": _iso(r.created_at), "author": r.author, "note": r.note, "body": r.body, "active": r.active}
            for r in db.scalars(select(OverseerPolicy).order_by(OverseerPolicy.version.desc()).limit(100))]


@router.post("/policy/rollback/{version}", dependencies=api)
def policy_rollback(version: int, owner=Depends(require_owner), db: Session = Depends(get_db)):
    row = db.get(OverseerPolicy, version)
    if row is None:
        raise HTTPException(404, "no such version")
    new = guardian.save_owner_policy(db, row.body, f"rollback to v{version}", owner.id)
    return {"version": new.version}


# =============================================================================================== constitution
@router.get("/constitution", dependencies=api)
def get_constitution():
    con = constitution.load()
    return {"ok": con["ok"], "reason": con["reason"], "text": con["text"], "version": con["version_hash"],
            "pending": constitution.pending(), "history": [h["version"] for h in constitution.history()]}


@router.get("/constitution/history/{version}", dependencies=api)
def constitution_version(version: str):
    for h in constitution.history():
        if h["version"] == version:
            return h
    raise HTTPException(404, "no such version")


@router.post("/constitution/sign", dependencies=api)
def sign_constitution(owner=Depends(require_owner), db: Session = Depends(get_db)):
    try:
        res = constitution.sign_current()
    except FileNotFoundError as exc:
        raise HTTPException(409, "There is no constitution file to sign yet. Write one below and save it.") from exc
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    audit_mod.audit(db, f"owner:{owner.id[:8]}", "constitution.signed", res["version_hash"])
    return {"ok": res["ok"], "version": res["version_hash"]}


class AmendBody(BaseModel):
    text: str
    confirm: str


@router.put("/constitution", dependencies=api)
def amend_constitution(body: AmendBody, owner=Depends(require_owner), db: Session = Depends(get_db)):
    if body.confirm.strip().lower() != "i amend my constitution":
        raise HTTPException(400, "type 'I amend my constitution' to confirm")
    try:
        res = constitution.amend(body.text)
    except (ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    audit_mod.audit(db, f"owner:{owner.id[:8]}", "constitution.amended", "", res)
    return res


@router.delete("/constitution/pending", dependencies=api)
def cancel_amendment(owner=Depends(require_owner), db: Session = Depends(get_db)):
    constitution.cancel_pending()
    audit_mod.audit(db, f"owner:{owner.id[:8]}", "constitution.pending_cancelled")
    return {"ok": True}


# =============================================================================================== audit
@router.get("/audit", dependencies=api)
def get_audit(limit: int = 200, actor: str | None = None, db: Session = Depends(get_db)):
    stmt = select(OverseerAudit)
    if actor:
        stmt = stmt.where(OverseerAudit.actor.ilike(f"%{actor}%"))
    return [{"seq": r.seq, "ts": _iso(r.ts), "actor": r.actor, "action": r.action, "target": r.target, "details": r.details,
             "hash": r.row_hash[:16]} for r in db.scalars(stmt.order_by(OverseerAudit.seq.desc()).limit(min(limit, 2000)))]


@router.get("/audit/verify", dependencies=api)
def audit_verify(db: Session = Depends(get_db)):
    return audit_mod.verify(db)


# =============================================================================================== world + sensors + computer
class TopicBody(BaseModel):
    topic: str = Field(min_length=1)
    keywords: list[str] = []
    project: str | None = None
    sources: list[str] = ["gdelt", "rss", "bluesky", "github"]


@router.get("/world/topics", dependencies=api)
def topics(db: Session = Depends(get_db)):
    return [{"id": str(t.id), "topic": t.topic, "keywords": t.keywords, "project": t.project, "sources": t.sources, "enabled": t.enabled}
            for t in db.scalars(select(WatchTopic).order_by(WatchTopic.created_at))]


@router.post("/world/topics", dependencies=api)
def add_topic(body: TopicBody, owner=Depends(require_owner), db: Session = Depends(get_db)):
    t = WatchTopic(topic=body.topic, keywords=body.keywords, project=body.project, sources=body.sources)
    db.add(t)
    db.commit()
    return {"id": str(t.id)}


@router.delete("/world/topics/{tid}", dependencies=api)
def del_topic(tid: uuid.UUID, owner=Depends(require_owner), db: Session = Depends(get_db)):
    t = db.get(WatchTopic, tid)
    if t:
        db.delete(t)
        db.commit()
    return {"ok": True}


@router.get("/world/items", dependencies=api)
def world_items(min_relevance: float = 0.0, limit: int = 100, db: Session = Depends(get_db)):
    return [{"id": str(w.id), "seen_at": _iso(w.seen_at), "source": w.source, "url": w.url, "title": w.title, "summary": w.summary,
             "published": w.published, "relevance": w.relevance}
            for w in db.scalars(select(WorldItem).where(WorldItem.relevance >= min_relevance).order_by(WorldItem.seen_at.desc()).limit(min(limit, 500)))]


@router.post("/world/poll", dependencies=api)
async def world_poll(owner=Depends(require_owner)):
    from agentoodle.overseer.sensors.world import poll_all
    return await asyncio.to_thread(poll_all)


@router.get("/world/markets", dependencies=api)
def world_markets(db: Session = Depends(get_db)):
    """Latest quote per symbol (public prices only)."""
    latest: dict[str, dict] = {}
    for w in db.scalars(select(WorldItem).where(WorldItem.source == "market").order_by(WorldItem.seen_at.desc()).limit(300)):
        d = w.data or {}
        latest.setdefault(str(d.get("symbol")), {**d, "title": w.title, "seen_at": _iso(w.seen_at)})
    return list(latest.values())


@router.get("/world/facts", dependencies=api)
def world_facts_route(include_history: bool = False, owner=Depends(require_owner)):
    """The Overseer's world model (owner only: impact notes connect the world to the owner)."""
    from agentoodle.overseer.world_intel import world_facts
    return _vault(world_facts, include_history)


@router.post("/world/digest", dependencies=api)
async def world_digest_now(owner=Depends(require_owner), db: Session = Depends(get_db)):
    """Build the world summary now: world facts (new/updated), impact notes, research for serious ones."""
    from agentoodle.overseer.sensors.world import poll_all
    from agentoodle.overseer.vault.store import VaultLocked, vault_session
    from agentoodle.overseer.world_intel import daily_digest, research_findings
    await asyncio.to_thread(poll_all)
    try:
        with vault_session() as vdb:
            r = await daily_digest(db, vdb)
    except VaultLocked as exc:
        raise HTTPException(423, str(exc)) from exc
    findings = research_findings(r.get("impacts") or [])
    if findings:   # serious impacts: the Brain researches them in the background (read-only; acting needs approval)
        import threading
        from agentoodle.db import SessionLocal
        from agentoodle.overseer.brain import Brain

        def run() -> None:
            with SessionLocal() as s2:
                for f in findings:
                    asyncio.run(Brain().handle(s2, f))
        threading.Thread(target=run, daemon=True).start()
    return {**r, "researching": len(findings)}


@router.post("/world/topics/derive", dependencies=api)
async def derive_world_topics(owner=Depends(require_owner), db: Session = Depends(get_db)):
    """Let the Overseer choose what to follow from what it knows (public subjects only)."""
    from agentoodle.overseer.world_intel import derive_topics
    return await _vault_async(lambda vdb: derive_topics(db, vdb))


@router.get("/sensors", dependencies=api)
def sensors(db: Session = Depends(get_db)):
    names = ["osquery", "system", "activitywatch", "wazuh", "gdelt", "bluesky", "rss", "github", "markets",
             "calendar", "email", "messages", "screen"]
    rows = {r.name: r for r in db.scalars(select(SensorStatus))}
    return [{"name": n, "enabled": rows[n].enabled if n in rows else n in {"osquery", "system", "gdelt", "rss", "github"},
             "healthy": rows[n].healthy if n in rows else None, "last_seen": _iso(rows[n].last_seen) if n in rows else None,
             "detail": rows[n].detail if n in rows else "", "config": rows[n].config if n in rows else {}} for n in names]


class SensorBody(BaseModel):
    enabled: bool
    config: dict[str, Any] | None = None


@router.put("/sensors/{name}", dependencies=api)
def set_sensor(name: str, body: SensorBody, owner=Depends(require_owner), db: Session = Depends(get_db)):
    row = db.get(SensorStatus, name) or SensorStatus(name=name)
    row.enabled = body.enabled
    if body.config is not None:
        row.config = {**(row.config or {}), **body.config}
    db.add(row)
    audit_mod.audit(db, f"owner:{owner.id[:8]}", "sensor.updated", name, {"enabled": body.enabled, "config": body.config}, commit=False)
    db.commit()
    return {"ok": True}


@router.get("/computer", dependencies=api)
def computer(db: Session = Depends(get_db)):
    def latest(sources: list[str], n: int = 50):
        return [to_dict(e) for e in db.scalars(select(OverseerEvent).where(OverseerEvent.source.in_(sources))
                                               .order_by(OverseerEvent.seq.desc()).limit(n))]
    return {"system": latest(["system"], 20), "osquery": latest(["osquery"], 80), "activitywatch": latest(["activitywatch"], 10),
            "wazuh": latest(["wazuh"], 50)}


# =============================================================================================== briefings + playbooks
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


@router.get("/playbooks", dependencies=api)
def get_playbooks():
    return playbooks.load()


@router.put("/playbooks", dependencies=api)
def put_playbooks(body: dict[str, Any], owner=Depends(require_owner), db: Session = Depends(get_db)):
    playbooks.save(body)
    audit_mod.audit(db, f"owner:{owner.id[:8]}", "playbooks.updated", "", {"keys": list(body)})
    return {"ok": True}


# =============================================================================================== Overseer chat
class ChatBody(BaseModel):
    text: str
    thread: str = "main"
    reply_to: str | None = None      # id of an Overseer question this answers


@router.post("/chat", dependencies=api)
async def chat(body: ChatBody, db: Session = Depends(get_db)):
    from agentoodle.overseer.chat import answer
    return await answer(db, body.text, body.thread, body.reply_to)


@router.get("/chat/threads", dependencies=api)
def chat_threads(db: Session = Depends(get_db)):
    rows = db.execute(select(OverseerMessage.thread, func.max(OverseerMessage.created_at), func.count())
                      .group_by(OverseerMessage.thread).order_by(func.max(OverseerMessage.created_at).desc())).all()
    unread = dict(db.execute(select(OverseerMessage.thread, func.count()).where(OverseerMessage.read.is_(False), OverseerMessage.role != "owner")
                             .group_by(OverseerMessage.thread)).all())
    titles = {}
    for t, *_ in rows:
        if t.startswith("n-"):
            first = db.scalar(select(OverseerMessage).where(OverseerMessage.thread == t).order_by(OverseerMessage.created_at).limit(1))
            titles[t] = ((first.refs or {}).get("title") if first else None) or "Notification"
    return [{"thread": t, "title": titles.get(t), "last": _iso(last), "messages": n, "unread": unread.get(t, 0)} for t, last, n in rows]


class MarkReadBody(BaseModel):
    thread: str | None = None


@router.post("/chat/mark-all-read", dependencies=api)
def chat_mark_all_read(body: MarkReadBody | None = None, db: Session = Depends(get_db)):
    from sqlalchemy import update

    stmt = update(OverseerMessage).where(OverseerMessage.read.is_(False))
    if body and body.thread:
        stmt = stmt.where(OverseerMessage.thread == body.thread)
    res = db.execute(stmt.values(read=True))
    db.commit()
    return {"marked": int(res.rowcount or 0)}


@router.get("/chat/{thread}", dependencies=api)
def chat_thread(thread: str, limit: int = 100, db: Session = Depends(get_db)):
    from sqlalchemy import update

    # Mark ALL unread messages in this thread read (not just the latest `limit` window), so long threads reach 0 unread.
    db.execute(update(OverseerMessage).where(OverseerMessage.thread == thread, OverseerMessage.read.is_(False)).values(read=True))
    db.commit()
    rows = list(db.scalars(select(OverseerMessage).where(OverseerMessage.thread == thread).order_by(OverseerMessage.created_at.desc()).limit(limit)))
    return [{"id": str(r.id), "created_at": _iso(r.created_at), "role": r.role, "text": r.text, "initiated": r.initiated, "refs": r.refs}
            for r in reversed(rows)]


@router.delete("/chat/{thread}", dependencies=api)
def delete_chat_thread(thread: str, db: Session = Depends(get_db)):
    from sqlalchemy import delete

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


# =============================================================================================== host installers
def _host_agent(method: str, path: str):
    import os

    import httpx
    from agentoodle.overseer.settings import ingest_token
    url = os.environ.get("OVERSEER_HOST_AGENT_URL") or "http://host.docker.internal:8766"
    try:
        r = httpx.request(method, f"{url}{path}", headers={"Authorization": f"Bearer {ingest_token()}"}, timeout=15)
        return r.status_code, r.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, f"host agent not reachable ({exc}). Start it: python -m agentoodle.overseer.host_agent") from exc


@router.post("/computer/install/{name}", dependencies=api)
def computer_install(name: str, owner=Depends(require_owner), db: Session = Depends(get_db)):
    """Owner-only. The host agent runs a fixed winget command elevated; Windows asks the owner for admin approval."""
    from agentoodle.overseer.audit import audit
    code, body = _host_agent("POST", f"/install/{name}")
    if code >= 400:
        raise HTTPException(code, body.get("error", "install refused"))
    audit(db, "owner", "computer.install", name, body)
    db.commit()
    return body


@router.get("/computer/install", dependencies=api)
def computer_install_status():
    _, body = _host_agent("GET", "/")
    return {"osquery_installed": body.get("osquery"), "install": body.get("install")}


# =============================================================================================== Owner Intelligence (vault)
def _vault(fn, *a, **kw):
    from agentoodle.overseer.vault.store import VaultLocked, vault_session
    try:
        with vault_session() as vdb:
            return fn(vdb, *a, **kw)
    except VaultLocked as exc:
        raise HTTPException(423, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/vault/profile", dependencies=api)
def vault_profile(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.profile, "owner")


class MemoryBody(BaseModel):
    category: str
    statement: str = Field(min_length=1)
    temporary_days: int | None = None


@router.post("/vault/memories", dependencies=api)
def vault_add(body: MemoryBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    m = _vault(service.remember_explicit, body.category, body.statement, temporary_days=body.temporary_days)
    return {"id": str(m.id)}


class ConfirmBody(BaseModel):
    still_true: bool


@router.post("/vault/memories/{mid}/confirm", dependencies=api)
def vault_confirm(mid: uuid.UUID, body: ConfirmBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.confirm, mid, body.still_true)


class CorrectBody(BaseModel):
    statement: str = Field(min_length=1)


@router.put("/vault/memories/{mid}", dependencies=api)
def vault_correct(mid: uuid.UUID, body: CorrectBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.correct, mid, body.statement)


@router.delete("/vault/memories/{mid}", dependencies=api)
def vault_forget(mid: uuid.UUID, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    _vault(service.forget, mid)
    return {"ok": True}


@router.get("/vault/review", dependencies=api)
def vault_review(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.review_queue)


@router.get("/vault/rejected", dependencies=api)
def vault_rejected(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.rejected)


@router.get("/vault/consents", dependencies=api)
def vault_consents(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.consents)


class ConsentBody(BaseModel):
    category: str
    permission: str
    value: bool
    purge: bool = False


@router.put("/vault/consents", dependencies=api)
def vault_set_consent(body: ConsentBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.set_consent, body.category, body.permission, body.value, body.purge)


@router.get("/vault/access-log", dependencies=api)
def vault_access(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.access_log)


@router.get("/vault/slices", dependencies=api)
def vault_slices(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.slices)


@router.get("/vault/export", dependencies=api)
def vault_export(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    return _vault(service.export)


class DeleteAllBody(BaseModel):
    confirm: str


@router.post("/vault/delete-all", dependencies=api)
def vault_delete_all(body: DeleteAllBody, owner=Depends(require_owner)):
    if body.confirm.strip().lower() != "delete everything about me":
        raise HTTPException(400, "type 'delete everything about me' to confirm")
    from agentoodle.overseer.vault import service
    return _vault(service.delete_all)


@router.post("/vault/start-fresh", dependencies=api)
def vault_start_fresh(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import service
    _vault(service.reset_key_after_delete)
    return {"ok": True}


@router.get("/vault/recovery-key", dependencies=api)
def vault_recovery_key(owner=Depends(require_owner), db: Session = Depends(get_db)):
    from agentoodle.overseer.vault.store import recovery_key
    audit_mod.audit(db, f"owner:{owner.id[:8]}", "vault.recovery_key_viewed")
    return {"recovery_key": recovery_key(), "note": "Store this offline. Without it the vault cannot be recovered on a new machine."}


class RecommendBody(BaseModel):
    question: str = "What should I work on today?"


@router.post("/vault/recommend", dependencies=api)
async def vault_recommend(body: RecommendBody):
    from agentoodle.overseer.vault.understanding import recommend
    return await recommend(body.question)


class SliceBody(BaseModel):
    task_id: str
    purpose: str
    categories: list[str]


@router.post("/vault/slice")
def vault_slice(body: SliceBody, authorization: str | None = Header(default=None)):
    """For the main agent (internal token): a minimal, logged context slice for ONE task. Never a query handle."""
    if not _ingest_ok(authorization):
        raise HTTPException(401, "internal token required")
    from agentoodle.overseer.vault import service
    return _vault(service.context_slice, body.task_id, body.purpose, body.categories)


# =============================================================================================== Memory Intelligence Engine
async def _vault_async(fn, *a, **kw):
    from agentoodle.overseer.vault.store import VaultLocked, vault_session
    try:
        with vault_session() as vdb:
            return await fn(vdb, *a, **kw)
    except VaultLocked as exc:
        raise HTTPException(423, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class IngestBody(BaseModel):
    text: str


@router.post("/memory/ingest", dependencies=api)
async def memory_ingest(body: IngestBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    if not body.text.strip():
        raise HTTPException(400, "empty")
    return await _vault_async(me.ingest, body.text, source="owner", actor="owner")


@router.post("/memory/evolve", dependencies=api)
async def memory_evolve(owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    return await _vault_async(me.evolve, actor="owner")


@router.get("/memory/domains", dependencies=api)
def memory_domains(include_inactive: bool = False, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    rows = _vault(me.domains, include_inactive)
    links = next((r["_links"] for r in rows if "_links" in r), [])
    return {"domains": [r for r in rows if "_links" not in r], "links": links}


@router.get("/memory/domains/{domain_id}", dependencies=api)
def memory_domain(domain_id: uuid.UUID, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    return _vault(me.domain_detail, domain_id)


class DomainPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    permissions: dict[str, bool] | None = None
    status: str | None = None


@router.patch("/memory/domains/{domain_id}", dependencies=api)
def memory_domain_update(domain_id: uuid.UUID, body: DomainPatch, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    return _vault(me.update_domain, domain_id, **body.model_dump())


class AuthorizeBody(BaseModel):
    allow: bool


@router.post("/memory/domains/{domain_id}/authorize", dependencies=api)
def memory_domain_authorize(domain_id: uuid.UUID, body: AuthorizeBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    return _vault(me.authorize, domain_id, body.allow)


class MergeBody(BaseModel):
    keep: uuid.UUID
    merge: uuid.UUID


def _commit(fn):
    def run(db, *a, **kw):
        out = fn(db, *a, **kw)
        db.commit()
        return out
    return run


@router.post("/memory/domains/merge", dependencies=api)
def memory_merge(body: MergeBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    return _vault(_commit(me.merge), body.keep, body.merge, reason="owner merged", actor="owner")


class SplitBody(BaseModel):
    memory_ids: list[uuid.UUID]


@router.post("/memory/domains/{domain_id}/split", dependencies=api)
async def memory_split(domain_id: uuid.UUID, body: SplitBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me

    async def run(db):
        out = await me.split(db, domain_id, body.memory_ids, reason="owner split", actor="owner")
        db.commit()
        return out
    return await _vault_async(run)


@router.post("/memory/domains/{domain_id}/archive", dependencies=api)
def memory_archive(domain_id: uuid.UUID, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    return _vault(_commit(me.archive), domain_id, reason="owner archived", actor="owner")


class ReclassifyBody(BaseModel):
    memory_id: uuid.UUID
    domain_id: uuid.UUID


@router.post("/memory/reclassify", dependencies=api)
def memory_reclassify(body: ReclassifyBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    return _vault(_commit(me.reclassify), body.memory_id, body.domain_id, reason="owner moved it", actor="owner")


@router.get("/memory/history", dependencies=api)
def memory_history(limit: int = 200, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import memory_engine as me
    return _vault(me.history, limit)


@router.get("/memory/coverage", dependencies=api)
async def memory_coverage(owner=Depends(require_owner)):
    """What the Overseer knows about the owner, per lens (rich / growing / thin / empty), and what to ask about gaps."""
    from agentoodle.overseer.vault import coverage as cov
    return await _vault_async(cov.coverage)


@router.post("/memory/coverage/refresh", dependencies=api)
async def refresh_coverage(owner=Depends(require_owner), db: Session = Depends(get_db)):
    """The Overseer studies its knowledge of the owner's world now, notes what changed, and logs it."""
    from agentoodle.overseer.events import emit
    from agentoodle.overseer.vault import coverage as cov
    r = await _vault_async(cov.refresh)
    if r["notes"]:
        emit(db, source="overseer", kind="memory.coverage", stream="thinking", actor="Agentoodle",
             message=("Studied what I know about your world. Notes: " + " | ".join(r["notes"][:5]))[:900])
        db.commit()
    return {**r["report"], "notes": r["notes"]}


@router.get("/memory/coverage/model", dependencies=api)
def coverage_model(owner=Depends(require_owner)):
    """The editable coverage model: groups → areas (nestable), environmental levels, intelligence dimensions."""
    from agentoodle.overseer.vault import coverage as cov
    return cov.model()


@router.put("/memory/coverage/model", dependencies=api)
def save_coverage_model(payload: dict, owner=Depends(require_owner)):
    from agentoodle.overseer.vault import coverage as cov
    try:
        return cov.save_model(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class CoverageArea(BaseModel):
    group: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    about: str = Field(default="", max_length=400)
    ask: str = Field(default="", max_length=300)


@router.post("/memory/coverage/areas", dependencies=api)
def add_coverage_area(body: CoverageArea, owner=Depends(require_owner)):
    """Accept a proposed area (or add one): the model grows, it is never a closed list."""
    from agentoodle.overseer.vault import coverage as cov
    try:
        return cov.add_area(body.group, body.name, body.about, body.ask)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/memory/backend", dependencies=api)
def memory_backend(owner=Depends(require_owner)):
    from agentoodle.overseer.vault.memory_storage import info
    return info()


# =============================================================================================== commitments & briefing actions
@router.get("/commitments", dependencies=api)
def commitments(db: Session = Depends(get_db)):
    from agentoodle.overseer.commitments import collect
    return collect(db)


class SuggestionFeedback(BaseModel):
    index: int
    accepted: bool


@router.post("/briefings/{bid}/feedback", dependencies=api)
def briefing_feedback(bid: uuid.UUID, body: SuggestionFeedback, owner=Depends(require_owner), db: Session = Depends(get_db)):
    """'Do it' runs the suggested step as an OWNER action (still Guardian + Gateway; class C still asks, D still denied).
    'Not useful' records the rejection. Both are learned as behaviour (observations you confirm later)."""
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



# =============================================================================================== intelligence
# Knowledge quality, self-checks, causes and forecasts, learning, perception and multi-day plans (owner only).
@router.get("/intel", dependencies=api)
def intel(owner=Depends(require_owner), db: Session = Depends(get_db)):
    """Everything the Overseer has concluded about its own knowledge, in one payload for the Intelligence tab."""
    from agentoodle.overseer import learning, plans
    from agentoodle.overseer.reasoning import calibration, predictions
    from agentoodle.overseer.vault.quality import links, review_questions
    from agentoodle.overseer.vault.store import OwnerMemory, decrypt, state_get

    def vault_part(vdb):
        faded = [{"id": str(m.id), "statement": str(decrypt(vdb, m.statement_enc) or "")}
                 for m in vdb.scalars(select(OwnerMemory).where(OwnerMemory.status == "faded").limit(50))]
        cal = state_get(vdb, "calendar_events", []) or []
        return {"review": review_questions(vdb, 30), "faded": faded,
                "world_links": links(vdb, "world_link", None, 60), "contradictions": links(vdb, "contradiction", "open", 40),
                "causes": links(vdb, "causal", None, 40), "predictions": predictions(vdb), "calibration": calibration(vdb),
                "calendar": cal[:30], "email_items": len(state_get(vdb, "email_items", []) or [])}
    return {**_vault(vault_part), "learning": learning.report(db), "plans": plans.plans(db)}


@router.post("/intel/run", dependencies=api)
async def intel_run(owner=Depends(require_owner), db: Session = Depends(get_db)):
    """Run the whole thinking cycle now (perception, freshness, links, plans, learning, self-check, reasoning)."""
    from agentoodle.overseer.cognition import run
    return await run(None, db, force=True)


@router.post("/intel/forecast", dependencies=api)
async def intel_forecast(owner=Depends(require_owner), db: Session = Depends(get_db)):
    """Make causes and forecasts now (normally daily)."""
    from agentoodle.overseer.reasoning import find_causes, make_predictions
    async def go(vdb):
        return {"causes": await find_causes(vdb), "predictions": await make_predictions(vdb, db)}
    return await _vault_async(go)


class WhatIfBody(BaseModel):
    question: str = ""
    action: str = "observe"
    target: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/whatif", dependencies=api)
async def whatif(body: WhatIfBody, owner=Depends(require_owner), db: Session = Depends(get_db)):
    """'What if I reschedule this?' — consequences and what could break, before anything is done. Changes nothing."""
    from agentoodle.overseer.reasoning import what_if
    return await _vault_async(lambda vdb: what_if(vdb, db, body.action, body.target, body.params, body.question))


class LinkStatusBody(BaseModel):
    status: str


@router.post("/intel/links/{link_id}", dependencies=api)
def intel_link_status(link_id: uuid.UUID, body: LinkStatusBody, owner=Depends(require_owner)):
    from agentoodle.overseer.vault.quality import set_link_status
    return _vault(set_link_status, link_id, body.status)


@router.post("/intel/memory/{memory_id}/restore", dependencies=api)
def intel_restore(memory_id: uuid.UUID, owner=Depends(require_owner)):
    from agentoodle.overseer.vault.quality import restore
    return _vault(restore, memory_id)


class PlanBody(BaseModel):
    text: str = ""                                   # the owner's words, turned into steps by the local model
    goal: str = ""
    steps: list[dict[str, Any]] = Field(default_factory=list)


@router.post("/plans", dependencies=api)
async def plan_create(body: PlanBody, owner=Depends(require_owner), db: Session = Depends(get_db)):
    from agentoodle.overseer import plans
    try:
        if body.steps:
            return plans.create(db, body.goal or "Plan", body.steps, created_by="owner")
        return await plans.from_text(db, body.text)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/plans", dependencies=api)
def plan_list(owner=Depends(require_owner), db: Session = Depends(get_db)):
    from agentoodle.overseer import plans
    return plans.plans(db)


@router.delete("/plans/{plan_id}", dependencies=api)
def plan_cancel(plan_id: uuid.UUID, owner=Depends(require_owner), db: Session = Depends(get_db)):
    from agentoodle.overseer import plans
    try:
        return plans.cancel(db, plan_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/plans/check", dependencies=api)
async def plan_check(owner=Depends(require_owner), db: Session = Depends(get_db)):
    """Run plan check-ins now (normally every heartbeat)."""
    from agentoodle.overseer import plans
    return await plans.run_due(db)



# =============================================================================================== why? + one-click fixes
@router.get("/why/{kind}/{ref}", dependencies=api)
def why(kind: str, ref: str, owner=Depends(require_owner), db: Session = Depends(get_db)):
    """'Why do you think that?' for memory | world | impact (index) | link | prediction | decision."""
    from agentoodle.overseer import explain
    try:
        if kind == "decision":
            return explain.why_decision(db, uuid.UUID(ref))
        if kind == "impact":
            return _vault(explain.why_impact, int(ref))
        fn = {"memory": explain.why_memory, "link": explain.why_link, "prediction": explain.why_prediction}.get(kind)
        if kind == "world":
            return _vault(lambda vdb: explain.why_world(vdb, db, uuid.UUID(ref)))
        if fn is None:
            raise HTTPException(400, "kind must be memory, world, impact, link, prediction or decision")
        return _vault(fn, uuid.UUID(ref))
    except (ValueError, LookupError) as exc:
        raise HTTPException(404, str(exc)) from exc


class FixBody(BaseModel):
    statement: str | None = None          # new wording
    wrong: bool = False                   # "this is wrong": stop using it
    areas: list[str] | None = None        # move to these areas (coverage model names)
    level: str | None = None              # L0..L9


@router.post("/fix/{kind}/{ref}", dependencies=api)
def fix(kind: str, ref: uuid.UUID, body: FixBody, owner=Depends(require_owner)):
    """One-click corrections of a memory or a world fact: wording, wrong, areas, level."""
    from agentoodle.overseer import explain
    from agentoodle.overseer.vault.coverage import set_mapping

    def go(vdb):
        out: dict[str, Any] = {}
        if kind == "memory":
            if body.wrong:
                return explain.wrong_memory(vdb, ref)
            mid = ref
            if body.statement:
                out = explain.correct_memory(vdb, ref, body.statement)
                mid = uuid.UUID(out["id"])
            if body.areas is not None or body.level:
                out["mapping"] = set_mapping(vdb, str(mid), body.areas, body.level)
            return out or {"id": str(ref), "note": "nothing to change"}
        if kind == "world":
            return explain.correct_world(vdb, ref, body.statement, (body.areas or [None])[0], body.level, body.wrong)
        raise ValueError("kind must be memory or world")
    return _vault(go)


@router.get("/coverage/areas", dependencies=api)
def coverage_area_names():
    from agentoodle.overseer.vault.coverage import _leaves, model
    m = model()
    return {"areas": [a["name"] for a in _leaves(m)], "levels": [{"code": lv["code"], "name": lv["name"]} for lv in m["levels"]]}



@router.post("/chat/from-notification/{event_id}", dependencies=api)
def chat_from_notification(event_id: uuid.UUID, db: Session = Depends(get_db)):
    """Clicking a notification opens a new Overseer chat session about it, seeded with what was observed and what is
    asked, so the owner can follow up, ask why, or decide there. Opening it again returns the same session."""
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
