"""Guardian: the independent policy & security engine. No LLM. Fails closed.

    proposal ──► evaluate (python policy ∧ optional OPA, deny wins) ──► ALLOW (signed, 60 s, single use)
                                                                     ├► DENY
                                                                     └► APPROVAL (owner approval card, 15 min)
Run as its own service:  python -m agentoodle.overseer.guardian   (port 8010)."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
from pathlib import Path

from pydantic import BaseModel
import uuid
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.overseer import constitution as constitution_mod
from agentoodle.overseer import killswitch, trust
from agentoodle.overseer.audit import audit
from agentoodle.overseer.events import emit, new_correlation
from agentoodle.overseer.models import AgentTrust, GuardianVerdict, OverseerPolicy, OverseerProposal, OwnerApproval
from agentoodle.overseer.policy import PolicyContext, classify, evaluate, tool_to_action
from agentoodle.overseer.settings import get_overseer_settings, guardian_key, owner_key

logger = logging.getLogger(__name__)
# Set by the Gateway while it runs an owner-approved tool call: (tool, arguments-hash). Lets exactly that call through.
APPROVED_TOOL_CALL: ContextVar[str | None] = ContextVar("overseer_approved_tool_call", default=None)


def tool_call_key(tool_name: str, arguments: dict[str, Any] | None) -> str:
    return hashlib.sha256(json.dumps({"tool": tool_name, "args": arguments or {}}, sort_keys=True, default=str).encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def action_hash(action: str, target: str, params: dict[str, Any]) -> str:
    clean = {k: v for k, v in (params or {}).items() if k not in {"blast_radius", "trigger"}}
    return hashlib.sha256(json.dumps({"a": action, "t": target, "p": clean}, sort_keys=True, default=str).encode()).hexdigest()


# --------------------------------------------------------------------------------------------- owner policy
DEFAULT_POLICY = {"autonomy": None, "permissions": {}, "budgets": {}, "allowed_read_paths": None, "allowed_write_paths": None}


def _policy_sig(body: dict[str, Any]) -> str:
    return hmac.new(owner_key(), json.dumps(body, sort_keys=True).encode(), hashlib.sha256).hexdigest()


def owner_policy(db: Session) -> tuple[dict[str, Any], int]:
    row = db.scalar(select(OverseerPolicy).where(OverseerPolicy.active.is_(True)).order_by(OverseerPolicy.version.desc()).limit(1))
    if row is None:
        return dict(DEFAULT_POLICY), 0
    if not hmac.compare_digest(row.signature or "", _policy_sig(row.body)):
        logger.error("owner policy v%s signature invalid — ignoring it", row.version)
        audit(db, "guardian", "policy.signature_invalid", f"v{row.version}")
        return dict(DEFAULT_POLICY), 0
    return {**DEFAULT_POLICY, **row.body}, row.version


def save_owner_policy(db: Session, body: dict[str, Any], note: str, session_id: str) -> OverseerPolicy:
    """Called only from owner-authenticated endpoints. Class-D rows are ignored here (policy.classify enforces too)."""
    from agentoodle.overseer.policy import CATALOGUE
    perms = {k: v for k, v in (body.get("permissions") or {}).items() if k in CATALOGUE and CATALOGUE[k][0] != "D"
             and v in {"ON", "OFF", "APPROVAL"}}
    body = {**body, "permissions": perms}
    if body.get("autonomy") not in {None, "observe", "investigate", "operate", "full"}:
        raise ValueError("unknown autonomy mode")
    for row in db.scalars(select(OverseerPolicy).where(OverseerPolicy.active.is_(True))):
        row.active = False
    row = OverseerPolicy(body=body, note=note, author=f"owner:{session_id[:8]}", signature=_policy_sig(body), active=True)
    db.add(row)
    audit(db, "owner", "policy.saved", "", {"note": note, "body": body}, commit=False)
    db.commit()
    return row


def context(db: Session, proposer: str, approval_valid: bool = False, emergency: bool = False) -> PolicyContext:
    con = constitution_mod.load()
    pol, _ = owner_policy(db)
    autonomy = pol.get("autonomy") or con["policy"].get("autonomy_default") or "observe"
    state, score = "active", 0.5
    if proposer.startswith("agent:") or proposer == "overseer":
        row = trust.get(db, proposer.split(":", 1)[-1] if proposer.startswith("agent:") else "overseer")
        state, score = row.state, row.trust
    hour_ago = _now() - timedelta(hours=1)
    l2 = db.scalar(select(func.count()).select_from(OverseerProposal).where(
        OverseerProposal.permission_class == "B", OverseerProposal.status.in_(["allowed", "executed"]),
        OverseerProposal.created_at > hour_ago)) or 0
    if proposer == "owner":
        # The owner acting from a signed Control Center session: the autonomy dial limits the Overseer, not the owner,
        # and the owner's own click is the approval. Class D stays prohibited for everyone.
        autonomy, approval_valid = "full", True
    return PolicyContext(constitution_ok=con["ok"], constitution=con["policy"], owner_policy=pol,
                         kill_engaged=killswitch.is_engaged(db), autonomy=autonomy, proposer=proposer,
                         proposer_state=state, proposer_trust=score, l2_last_hour=l2,
                         approval_valid=approval_valid, emergency=emergency)


def _is_emergency(con_policy: dict[str, Any], action: str, params: dict[str, Any]) -> bool:
    trig = params.get("trigger")
    return bool(trig) and any(p.get("trigger") == trig and p.get("action") == action for p in con_policy.get("emergency_procedures") or [])


def _opa(action: str, target: str, params: dict[str, Any], ctx: PolicyContext, approval_valid: bool) -> tuple[bool, list[str]]:
    url = get_overseer_settings().opa_url
    if not url:
        return True, []
    payload = {"input": {"action": action, "resource": target, "params": params, "owner_approved": approval_valid,
                         "kill_engaged": ctx.kill_engaged, "autonomy": ctx.autonomy, "proposer": ctx.proposer,
                         "proposer_state": ctx.proposer_state}}
    try:
        r = httpx.post(f"{url.rstrip('/')}/v1/data/overseer/permissions", json=payload, timeout=3)
        res = (r.json() or {}).get("result") or {}
        deny = list(res.get("deny") or [])
        return bool(res.get("allow")) and not deny, deny
    except Exception as exc:  # noqa: BLE001
        return False, [f"OPA unreachable ({exc.__class__.__name__}) — fail closed"]


def _sign(proposal_id: uuid.UUID, ahash: str, verdict: str, expires: datetime) -> str:
    msg = f"{proposal_id}|{ahash}|{verdict}|{int(expires.timestamp())}"
    return hmac.new(guardian_key(), msg.encode(), hashlib.sha256).hexdigest()


def verify_signature(v: GuardianVerdict) -> bool:
    if not v.signature or not v.expires_at:
        return False
    return hmac.compare_digest(v.signature, _sign(v.proposal_id, v.action_hash, v.verdict, _aware(v.expires_at)))


# --------------------------------------------------------------------------------------------- core flow
def propose(db: Session, *, proposer: str, action: str, target: str = "", params: dict[str, Any] | None = None,
            reason: str = "", decision_id: uuid.UUID | None = None, devils_advocate: str | None = None,
            correlation_id: str | None = None) -> tuple[OverseerProposal, GuardianVerdict]:
    params = params or {}
    p = OverseerProposal(proposer=proposer, action=action, target=target[:300], params=params, reason=reason,
                         action_hash=action_hash(action, target, params), decision_id=decision_id,
                         devils_advocate=devils_advocate, correlation_id=correlation_id or new_correlation())
    db.add(p)
    db.flush()
    emit(db, source="overseer", kind="action.proposed", stream="action", actor=proposer.replace("overseer", "Overseer"),
         message=f"Proposed {action}" + (f" on {target}" if target else "") + (f" — {reason}" if reason else ""),
         subject_type="proposal", subject_id=str(p.id), correlation_id=p.correlation_id, commit=False)
    v = evaluate_proposal(db, p)
    return p, v


def evaluate_proposal(db: Session, p: OverseerProposal) -> GuardianVerdict:
    approval = _valid_approval(db, p)
    con = constitution_mod.load()
    ctx = context(db, p.proposer, approval_valid=approval is not None, emergency=_is_emergency(con["policy"], p.action, p.params or {}))
    ev = evaluate(p.action, p.target, p.params or {}, ctx)
    if ev.verdict == "ALLOW":
        ok, deny = _opa(p.action, p.target, p.params or {}, ctx, approval is not None)
        if not ok:
            ev.verdict, ev.reasons = "DENY", ev.reasons + (deny or ["OPA did not allow"])
    ttl = get_overseer_settings().verdict_ttl_seconds
    expires = _now() + timedelta(seconds=ttl)
    v = GuardianVerdict(proposal_id=p.id, action_hash=p.action_hash, verdict=ev.verdict, permission_class=ev.permission_class,
                        risk=ev.risk, reasons=ev.reasons, expires_at=expires if ev.verdict == "ALLOW" else None,
                        policy_version=con.get("version_hash", ""))
    if ev.verdict == "ALLOW":
        v.signature = _sign(p.id, p.action_hash, "ALLOW", expires)
        if approval is not None:
            approval.status = "used"
    db.add(v)
    p.permission_class, p.risk = ev.permission_class, ev.risk
    p.status = {"ALLOW": "allowed", "DENY": "denied", "APPROVAL": "awaiting_approval"}[ev.verdict]
    if ev.checkpoint_first:
        p.params = {**(p.params or {}), "checkpoint_first": True}
    if ev.verdict == "APPROVAL" and not db.scalar(select(OwnerApproval).where(OwnerApproval.proposal_id == p.id,
                                                                              OwnerApproval.status == "pending")):
        db.add(OwnerApproval(proposal_id=p.id, action_hash=p.action_hash, status="pending"))
        emit(db, source="guardian", kind="approval.requested", stream="escalation", actor="Guardian", severity=3,
             message=f"Owner approval needed: {p.action}" + (f" → {p.target}" if p.target else "") + (f". {p.reason}" if p.reason else ""),
             subject_type="proposal", subject_id=str(p.id), correlation_id=p.correlation_id,
             data={"risk": ev.risk, "class": ev.permission_class, "devils_advocate": p.devils_advocate}, commit=False)
    emit(db, source="guardian", kind=f"verdict.{ev.verdict.lower()}", stream="action", actor="Guardian",
         severity={"ALLOW": 1, "APPROVAL": 2, "DENY": 3}[ev.verdict],
         message=f"{ev.verdict}: {p.action} (class {ev.permission_class}, risk {ev.risk}) — {'; '.join(ev.reasons)[:300]}",
         subject_type="proposal", subject_id=str(p.id), correlation_id=p.correlation_id, commit=False)
    audit(db, "guardian", f"verdict.{ev.verdict.lower()}", f"{p.action}:{p.target}",
          {"proposal": str(p.id), "proposer": p.proposer, "class": ev.permission_class, "risk": ev.risk, "reasons": ev.reasons},
          commit=False)
    db.commit()
    return v


def _valid_approval(db: Session, p: OverseerProposal) -> OwnerApproval | None:
    """An approval is valid only if: same proposal, same action hash (action+target+content), approved by an owner
    session, signed with the owner key, not expired, not used."""
    rows = db.scalars(select(OwnerApproval).where(OwnerApproval.proposal_id == p.id, OwnerApproval.status == "approved"))
    for a in rows:
        if a.action_hash != p.action_hash or not a.signature or not a.session_id:
            continue
        if not hmac.compare_digest(a.signature, _approval_sig(a)):
            continue
        if a.expires_at and _aware(a.expires_at) < _now():
            a.status = "expired"
            continue
        return a
    return None


def _approval_sig(a: OwnerApproval) -> str:
    exp = int(_aware(a.expires_at).timestamp()) if a.expires_at else 0
    return hmac.new(owner_key(), f"approve|{a.proposal_id}|{a.action_hash}|{a.session_id}|{exp}".encode(), hashlib.sha256).hexdigest()


def decide_approval(db: Session, proposal_id: uuid.UUID, session_id: str, approve: bool, note: str = "",
                    edited_params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Owner presses Approve / Deny on an approval card (owner session already checked by the API)."""
    p = db.get(OverseerProposal, proposal_id)
    if p is None:
        raise LookupError("proposal not found")
    if p.status != "awaiting_approval":
        raise ValueError(f"proposal is {p.status}")
    if edited_params is not None:
        # The owner edited the content (e.g. the email text). New content ⇒ new hash ⇒ approval covers the edit only.
        p.params, p.action_hash = edited_params, action_hash(p.action, p.target, edited_params)
    a = db.scalar(select(OwnerApproval).where(OwnerApproval.proposal_id == p.id, OwnerApproval.status == "pending")) \
        or OwnerApproval(proposal_id=p.id, action_hash=p.action_hash)
    a.action_hash, a.decided_at, a.session_id, a.note = p.action_hash, _now(), session_id, note
    if not approve:
        a.status, p.status = "rejected", "rejected"
        db.add(a)
        audit(db, "owner", "approval.rejected", f"{p.action}:{p.target}", {"proposal": str(p.id), "note": note}, commit=False)
        emit(db, source="owner", kind="approval.rejected", stream="action", actor="Owner",
             message=f"Owner rejected {p.action}. Nothing happens.", subject_type="proposal", subject_id=str(p.id),
             correlation_id=p.correlation_id, commit=False)
        db.commit()
        return {"status": "rejected"}
    ttl = int((constitution_mod.load()["policy"] or {}).get("approval_ttl_minutes") or get_overseer_settings().approval_ttl_minutes)
    a.expires_at = _now() + timedelta(minutes=ttl)
    a.status = "approved"
    a.signature = _approval_sig(a)
    db.add(a)
    audit(db, "owner", "approval.granted", f"{p.action}:{p.target}", {"proposal": str(p.id), "hash": p.action_hash,
                                                                         "expires": a.expires_at.isoformat()}, commit=False)
    db.flush()
    v = evaluate_proposal(db, p)
    return {"status": p.status, "verdict": v.verdict, "reasons": v.reasons}


def expire_stale(db: Session) -> int:
    n = 0
    now = _now()
    for a in db.scalars(select(OwnerApproval).where(OwnerApproval.status.in_(["pending", "approved"]))):
        created = _aware(a.created_at) or now
        if (a.status == "approved" and a.expires_at and _aware(a.expires_at) < now) or \
           (a.status == "pending" and created < now - timedelta(days=2)):
            a.status = "expired"
            p = db.get(OverseerProposal, a.proposal_id)
            if p and p.status in {"awaiting_approval", "approved"}:
                p.status = "expired"       # no answer ⇒ default DENY
            n += 1
    db.commit()
    return n


# --------------------------------------------------------------------------------------------- agent ceiling
def check_agent_tool(db: Session, agent: Any, tool_name: str, arguments: dict[str, Any] | None) -> tuple[bool, str]:
    """Rule 2 (no indirect bypass): every agent tool call passes the same ceiling as the Overseer.
    Returns (allowed, reason). Class D ⇒ never; class C ⇒ needs a single-use owner approval for these exact args."""
    if killswitch.is_engaged(db):
        return False, "Kill switch engaged: all agent actions are stopped."
    aid = str(getattr(agent, "id", "") or "")
    if aid:
        row = db.get(AgentTrust, aid)
        if row is not None and row.state == "suspended":
            return False, "This agent is suspended by the Overseer."
    action = tool_to_action(tool_name)
    if action is None:
        return True, ""
    if action == "send_message":
        from agentoodle.overseer.telegram_channel import is_owner_destination

        if is_owner_destination(db, tool_name, arguments):
            return True, ""                      # messages to the owner's own linked chat: always allowed
    con = constitution_mod.load()
    pol, _ = owner_policy(db)
    cls, _, _, status = classify(action, con["policy"], pol)
    if cls == "D" or status == "LOCKED":
        audit(db, f"agent:{aid}", "agent.blocked_prohibited", tool_name, {"action": action})
        emit(db, source="guardian", kind="agent.blocked", stream="action", actor="Guardian", severity=4,
             message=f"Blocked {tool_name} for agent {getattr(agent, 'name', aid)}: '{action}' is prohibited (class D).",
             subject_type="agent", subject_id=aid)
        return False, f"'{action}' is prohibited by the owner's constitution."
    if status == "OFF":
        return False, f"'{action}' is switched off by the owner."
    if cls == "C" and APPROVED_TOOL_CALL.get() == tool_call_key(tool_name, arguments):
        return True, ""
    if cls == "C":
        target = str((arguments or {}).get("to") or (arguments or {}).get("recipient") or (arguments or {}).get("path") or "")
        ahash = action_hash(action, target, {"tool": tool_name, "arguments": arguments or {}})
        existing = db.scalar(select(OverseerProposal).where(OverseerProposal.action_hash == ahash,
                                                            OverseerProposal.proposer == f"agent:{aid}")
                             .order_by(OverseerProposal.created_at.desc()).limit(1))
        if existing is not None and existing.status == "allowed":
            existing.status = "executed"
            db.commit()
            return True, ""
        if existing is None or existing.status in {"rejected", "expired", "denied", "executed"}:
            propose(db, proposer=f"agent:{aid}", action=action, target=target,
                    params={"tool": tool_name, "arguments": arguments or {}},
                    reason=f"Agent {getattr(agent, 'name', aid)} wants to use {tool_name}")
        return False, f"'{action}' needs the owner's approval for this exact action. It is waiting in the Overseer approvals."
    return True, ""


# --------------------------------------------------------------------------------------------- HTTP service
class Proposal(BaseModel):
    """Body of POST /propose (module level: FastAPI resolves string annotations from module globals)."""
    proposer: str = "overseer"
    action: str
    target: str = ""
    params: dict[str, Any] = {}
    reason: str = ""
    decision_id: str | None = None
    devils_advocate: str | None = None
    correlation_id: str | None = None


def build_app():
    from fastapi import Depends, FastAPI, Header, HTTPException

    from agentoodle.db import get_db, init_db
    from agentoodle.overseer.settings import ingest_token

    app = FastAPI(title="Agentoodle Guardian")

    def internal(authorization: str | None = Header(default=None)) -> None:
        if not hmac.compare_digest(authorization or "", f"Bearer {ingest_token()}"):
            raise HTTPException(401, "bad internal token")

    @app.on_event("startup")
    def _start() -> None:
        init_db()

    @app.get("/health")
    def health(db: Session = Depends(get_db)):
        con = constitution_mod.load()
        return {"ok": True, "constitution_ok": con["ok"], "reason": con["reason"], "kill": killswitch.is_engaged(db)}

    @app.post("/propose", dependencies=[Depends(internal)])
    def http_propose(body: Proposal, db: Session = Depends(get_db)):
        if body.proposer == "owner" or body.proposer.startswith("owner"):
            # Owner actions only come from the API with a verified owner session — never over the internal token.
            raise HTTPException(403, "proposer 'owner' is not allowed on the internal channel")
        p, v = propose(db, proposer=body.proposer, action=body.action, target=body.target, params=body.params, reason=body.reason,
                       decision_id=uuid.UUID(body.decision_id) if body.decision_id else None,
                       devils_advocate=body.devils_advocate, correlation_id=body.correlation_id)
        return {"proposal_id": str(p.id), "verdict": v.verdict, "verdict_id": str(v.id), "reasons": v.reasons,
                "class": v.permission_class, "risk": v.risk}

    return app


def _keep_opa_data_fresh(out_dir: str) -> None:
    """Recompile OPA's data.json whenever the constitution (or its signature) changes."""
    import threading
    import time

    from agentoodle.overseer import opa_bundle

    def loop():
        pushed = None
        while True:
            try:
                opa_bundle.write(Path(out_dir))
                data = opa_bundle.compile_data()["overseer_config"]
                url = get_overseer_settings().opa_url
                # File watching is unreliable on Docker Desktop bind mounts, so push each key over OPA's REST API too.
                if url and data != pushed:
                    for key, value in data.items():
                        httpx.put(f"{url.rstrip('/')}/v1/data/overseer/{key}", json=value, timeout=5).raise_for_status()
                    pushed = data
                    logger.info("OPA data pushed (constitution ok=%s, version %s)", data["constitution_ok"], data["constitution_version"])
            except Exception:  # noqa: BLE001
                logger.exception("could not refresh OPA data")
                pushed = None
            time.sleep(30)
    threading.Thread(target=loop, daemon=True, name="opa-data").start()


def main() -> None:
    import os

    import uvicorn
    if os.environ.get("OVERSEER_OPA_DATA_DIR"):
        _keep_opa_data_fresh(os.environ["OVERSEER_OPA_DATA_DIR"])
    uvicorn.run(build_app(), host="0.0.0.0", port=8010, log_level="info")


if __name__ == "__main__":
    main()
