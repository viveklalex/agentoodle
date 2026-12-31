"""Execution Gateway: carries out ONLY actions with a valid Guardian verdict.

Checks before every action: kill switch off · verdict is ALLOW · HMAC signature valid · not expired · not used ·
proposal's current action hash equals the signed hash. Reversible actions snapshot the "before" state first.
Run as its own service: python -m agentoodle.overseer.gateway (port 8020)."""
from __future__ import annotations

import logging
import os
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.core import MODE
from agentoodle.jobs.service import pause, resume, wait_for
from agentoodle.models import Agent, ExecutionCheckpoint, Task
from agentoodle.overseer import killswitch, trust
from agentoodle.overseer.audit import audit
from agentoodle.overseer.events import emit
from agentoodle.overseer.guardian import _aware, verify_signature
from agentoodle.overseer.models import GuardianVerdict, OverseerMessage, OverseerProposal
from agentoodle.overseer.settings import data_dir, ingest_token
from agentoodle.timeutil import now as _now
from agentoodle.whereabouts import zone

logger = logging.getLogger(__name__)
PAUSE_MARK = "paused by overseer"


class GatewayRefused(Exception):
    pass


def execute(db: Session, verdict_id: uuid.UUID) -> dict[str, Any]:
    v = db.get(GuardianVerdict, verdict_id)
    if v is None:
        raise GatewayRefused("unknown verdict")
    p = db.get(OverseerProposal, v.proposal_id)
    problems = []
    if killswitch.is_engaged(db):
        problems.append("kill switch engaged")
    if v.verdict != "ALLOW":
        problems.append(f"verdict is {v.verdict}")
    if not verify_signature(v):
        problems.append("signature invalid")
    if v.expires_at and _aware(v.expires_at) < _now():
        problems.append("verdict expired")
    if v.used:
        problems.append("verdict already used")
    if p is None or p.action_hash != v.action_hash:
        problems.append("action changed after the verdict")
    if problems:
        audit(db, "gateway", "execute.refused", str(verdict_id), {"problems": problems})
        emit(db, source="gateway", kind="action.refused", stream="action", actor="Gateway", severity=3,
             message=f"Refused to execute: {', '.join(problems)}", subject_type="proposal", subject_id=str(v.proposal_id))
        raise GatewayRefused("; ".join(problems))
    v.used = True
    db.commit()
    try:
        before = _snapshot(db, p) if (p.params or {}).get("checkpoint_first") or p.permission_class == "B" else None
        result = _run(db, p)
        p.status, p.result = "executed", {"ok": True, "before": before, **result}
        emit(db, source="gateway", kind="action.executed", stream="action", actor="Agentoodle", severity=1,
             message=result.get("summary") or f"Executed {p.action}", subject_type="proposal", subject_id=str(p.id),
             correlation_id=p.correlation_id, commit=False)
        audit(db, "gateway", "execute.ok", f"{p.action}:{p.target}", {"proposal": str(p.id), "result": result}, commit=False)
    except Exception as exc:  # noqa: BLE001
        p.status, p.result = "failed", {"ok": False, "error": str(exc)[:1000]}
        emit(db, source="gateway", kind="action.failed", stream="action", actor="Gateway", severity=3,
             message=f"{p.action} failed: {exc}", subject_type="proposal", subject_id=str(p.id), correlation_id=p.correlation_id,
             commit=False)
        audit(db, "gateway", "execute.failed", f"{p.action}:{p.target}", {"proposal": str(p.id), "error": str(exc)[:500]}, commit=False)
    db.commit()
    return {"proposal_id": str(p.id), "status": p.status, "result": p.result}


def _snapshot(db: Session, p: OverseerProposal) -> dict[str, Any] | None:
    try:
        t = db.get(Task, uuid.UUID(p.target)) if p.target else None
    except ValueError:
        t = None
    if t is not None:
        return {"task": {"status": t.status, "agent_ids": t.agent_ids, "available_at": t.available_at.isoformat() if t.available_at else None,
                         "error": t.error}}
    if p.action == "write_file" and p.target and Path(p.target).exists():
        keep = data_dir() / "snapshots" / f"{p.id}{Path(p.target).suffix}"
        keep.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p.target, keep)
        return {"file_copy": str(keep)}
    return None


def _task(db: Session, ref: str) -> Task:
    t = db.get(Task, uuid.UUID(ref))
    if t is None:
        raise ValueError("task not found")
    return t


def _agent(db: Session, ref: str) -> Agent:
    try:
        a = db.get(Agent, uuid.UUID(ref))
    except ValueError:
        a = db.scalar(select(Agent).where(Agent.name == ref))
    if a is None:
        raise ValueError("agent not found")
    return a


def _run(db: Session, p: OverseerProposal) -> dict[str, Any]:
    a, prm = p.action, dict(p.params or {})
    # ---------------------------------------------------------------- task control (B)
    if a == "pause_task":
        t = _task(db, p.target)
        pause(db, t, PAUSE_MARK)
        return {"summary": f"Paused job {str(t.id)[:8]}."}
    if a == "resume_task":
        t = _task(db, p.target)
        resume(db, t, "overseer")
        return {"summary": f"Resumed job {str(t.id)[:8]}."}
    if a == "restart_task":
        t = _task(db, p.target)
        t.status, t.error, t.available_at, t.locked_by, t.locked_at = "queued", None, _now(), None, None
        return {"summary": f"Restarted job {str(t.id)[:8]} from its checkpoints."}
    if a == "reassign_task":
        t = _task(db, p.target)
        ids = [str(_agent(db, x).id) for x in prm.get("agent_ids") or []]
        if not ids:
            raise ValueError("reassign_task needs params.agent_ids")
        t.agent_ids, t.status, t.available_at = ids, "queued", _now()
        return {"summary": f"Reassigned job {str(t.id)[:8]} to {len(ids)} agent(s)."}
    if a == "change_priority":
        t = _task(db, p.target)
        t.available_at = _now() - timedelta(minutes=int(prm.get("boost_minutes", 60))) if prm.get("priority") == "high" \
            else _now() + timedelta(minutes=int(prm.get("delay_minutes", 30)))
        return {"summary": f"Changed priority of job {str(t.id)[:8]} to {prm.get('priority', 'low')}."}
    if a == "merge_tasks":
        keep = _task(db, p.target)
        merged = []
        for ref in prm.get("duplicates") or []:
            d = _task(db, ref)
            if d.id == keep.id or str((keep.trigger_json or {}).get("merged_into") or "") == str(d.id):      # two never wait for each other
                continue
            if d.status in {"queued", "scheduled", "blocked"}:
                wait_for(db, d, keep.id)
            elif d.status == "running":
                d.status, d.error = "cancel_requested", f"merged into {keep.id} by overseer"
            merged.append(str(d.id))
        keep.trigger_json = {**(keep.trigger_json or {}), "merged_from": merged}
        return {"summary": f"Merged {len(merged)} duplicate job(s) into {str(keep.id)[:8]}.", "merged": merged}
    if a == "rollback_checkpoint":
        t = _task(db, p.target)
        node = prm.get("node_key")
        cps = list(db.scalars(select(ExecutionCheckpoint).where(ExecutionCheckpoint.task_id == t.id)))
        reset = 0
        hit = node is None
        for cp in sorted(cps, key=lambda c: c.created_at or _now()):
            hit = hit or cp.node_key == node
            if hit and cp.state != "pending":
                cp.state, cp.output, cp.error = "pending", None, None
                reset += 1
        t.status, t.available_at, t.error = "queued", _now(), None
        return {"summary": f"Rolled job {str(t.id)[:8]} back to checkpoint {node or 'start'} ({reset} step(s) reset)."}
    if a == "throttle_agent":
        ag = _agent(db, p.target)
        mins = int(prm.get("delay_minutes", 15))
        n = 0
        for t in db.scalars(select(Task).where(Task.status == "queued")):
            if str(ag.id) in (t.agent_ids or []):
                t.available_at = max(_aware(t.available_at) or _now(), _now()) + timedelta(minutes=mins)
                n += 1
        return {"summary": f"Throttled {ag.name}: {n} queued job(s) delayed {mins} min."}
    if a == "suspend_agent":
        ag = _agent(db, p.target)
        ag.status = "suspended"
        trust.record_violation(db, str(ag.id), ag.name, p.reason) if prm.get("violation") else _suspend(db, ag, p.reason)
        n = 0
        for t in db.scalars(select(Task).where(Task.status.in_(["queued", "running"]))):
            if str(ag.id) in (t.agent_ids or []):
                n += pause(db, t, PAUSE_MARK)
        return {"summary": f"Suspended agent {ag.name}; {n} job(s) paused."}
    if a == "resume_agent":
        ag = _agent(db, p.target)
        ag.status = "active"
        trust.start_probation(db, str(ag.id), "resumed after investigation")
        return {"summary": f"Agent {ag.name} resumed on probation ({trust.PROBATION_TASKS} tasks)."}
    # ---------------------------------------------------------------- internal (A)
    if a in {"agent_message", "ask_agent"}:
        return _ask_agent(db, p)
    if a in {"create_internal_task", "verify_with_agent", "web_research", "spawn_investigation", "spawn_change_agent"}:
        return _create_task(db, p)
    if a == "create_monitor_workflow":
        return _create_monitor(db, p)
    if a == "draft_message":
        return _draft_message(db, p)
    if a == "create_reminder":
        from agentoodle.scheduling import reminders
        r = reminders.create(db, prm.get("message") or p.reason, when=prm.get("when"), repeat_cron=prm.get("repeat_cron"),
                             tz=prm.get("tz") or zone(), title=prm.get("title") or "Reminder")
        if not r.get("ok"):
            raise ValueError(r.get("error") or "could not create the reminder")
        return {"summary": f"Reminder set for {r.get('due_local')}: {r.get('message', '')[:100]}", **{k: r[k] for k in ("reminder_id", "due_local") if k in r}}
    if a == "notify_owner":
        title = prm.get("title") or "Agentoodle"
        text = prm.get("message") or prm.get("text") or p.reason
        # Never spam the owner: the same message already sent in the last 6 hours is not sent again.
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        norm = " ".join(str(text).lower().split())[:400]
        if any(" ".join((m.text or "").lower().split())[:400] == norm
               for m in db.scalars(select(OverseerMessage).where(OverseerMessage.role == "overseer",
                                                                 OverseerMessage.created_at > _dt.now(_tz.utc) - _td(hours=6)))):
            return {"summary": "Not sent: the owner already got this message in the last 6 hours.", "skipped": True}
        from agentoodle.services.execution_events import add_execution_event
        # Interrupt the owner only when it matters now: urgent or high-risk items, or replies in a conversation the
        # owner is having. Routine findings go to the quiet digest (no badge, no push) and into the next briefing —
        # the "agent sent me 500 messages" failure is designed out, not rate-limited.
        now_worthy = (bool(prm.get("urgent")) or (p.risk or "").lower() in {"high", "critical"}
                      or (prm.get("thread") not in (None, "", "overseer-initiated")) or (p.proposer or "").startswith("owner"))
        if not now_worthy:
            db.add(OverseerMessage(thread="digest", role="overseer", text=text, initiated=False,
                                   refs={"proposal": str(p.id), "correlation_id": p.correlation_id, "title": title}))
            db.flush()
            return {"summary": f"Added to the owner's digest (next briefing): {text[:120]}", "digest": True}
        qm = OverseerMessage(thread=prm.get("thread") or "overseer-initiated", role="overseer", text=text, initiated=True,
                             refs={"proposal": str(p.id), "correlation_id": p.correlation_id,
                                   **({"answers": prm["answers"]} if isinstance(prm.get("answers"), list) else {})})
        db.add(qm)
        db.flush()
        add_execution_event(db, "notify", text[:900], details={"title": title, "message": text, "source": "overseer",
                                                             "thread": qm.thread, "message_id": str(qm.id)})
        return {"summary": f"Told the owner: {text[:120]}"}
    if a == "create_report":
        out = Path(os.environ.get("WORKSPACE_DIR", "./workspace")) / "outputs" / "overseer" / (prm.get("filename") or f"report-{p.id}.md")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(prm.get("content") or prm.get("body") or "", encoding="utf-8")
        return {"summary": f"Report saved: {out}", "path": str(out)}
    if a == "write_file":
        Path(p.target).parent.mkdir(parents=True, exist_ok=True)
        Path(p.target).write_text(prm.get("content") or "", encoding="utf-8")
        return {"summary": f"Wrote {p.target}"}
    if a == "read_file":
        return {"summary": f"Read {p.target}", "content": Path(p.target).read_text(encoding="utf-8", errors="replace")[:20000]}
    if a == "query_osquery":
        return _host_query(prm.get("sql") or prm.get("query") or DEFAULT_OSQUERY)
    # ---------------------------------------------------------------- owner-approved (C)
    if a == "delete_file":
        src = Path(p.target)
        trash = data_dir() / "trash" / f"{_now().strftime('%Y%m%dT%H%M%S')}-{src.name}"
        trash.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), trash)          # recoverable: moved to the trash of Agentoodle, not destroyed
        return {"summary": f"Moved {src} to the trash of Agentoodle ({trash}).", "trash": str(trash)}
    if a == "send_email" and not prm.get("tool"):
        return _smtp_send(p)
    if prm.get("tool"):
        return _run_tool(db, p)
    raise NotImplementedError(f"the Gateway has no executor for '{a}'")


def _suspend(db: Session, ag: Agent, reason: str) -> None:
    row = trust.get(db, str(ag.id), ag.name)
    row.state = "suspended"
    trust._log(row, "suspended", 0, reason)
    _stop_with_children(db, ag, reason)


def _stop_with_children(db: Session, ag: Agent, reason: str) -> None:
    """A suspended agent's children stop too, and their access is revoked (access/service.py)."""
    if getattr(ag, "is_system", False):
        return
    try:
        from agentoodle.access.service import stop_agent

        stop_agent(db, ag.id, by="overseer", reason=reason)
    except Exception:  # noqa: BLE001 — suspension itself already blocks the agent at the gateway
        pass


def _draft_message(db: Session, p: OverseerProposal) -> dict[str, Any]:
    """Prepare (never send) an email/message for the owner. Saved as a file + shown in the Overseer 'drafts' thread."""
    import re as _re
    prm = p.params or {}
    to, subject, body = str(prm.get("to") or "").strip(), str(prm.get("subject") or "").strip(), str(prm.get("body") or "").strip()
    if not body:
        raise ValueError("draft needs a body")
    slug = _re.sub(r"[^a-z0-9]+", "-", (subject or to or "draft").lower()).strip("-")[:40] or "draft"
    out = Path(os.environ.get("WORKSPACE_DIR", "./workspace")) / "outputs" / "overseer" / "drafts" / f"{_now():%Y%m%d-%H%M%S}-{slug}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"To: {to}\nSubject: {subject}\nChannel: {prm.get('channel') or 'email'}\n\n{body}\n\n"
                   f"---\nDRAFT prepared by Agentoodle ({p.reason[:200]}). Nothing was sent.\n", encoding="utf-8")
    db.add(OverseerMessage(thread="drafts", role="overseer", initiated=True,
                           text=f"Draft for your review — to {to or '?'}: {subject}\n\n{body}\n\n(Not sent. File: {out.name})",
                           refs={"proposal": str(p.id), "draft_path": str(out)}))
    return {"summary": f"Drafted a message to {to or '?'} ({subject[:60]}) — waiting for you to review/send.", "path": str(out)}


def _create_task(db: Session, p: OverseerProposal) -> dict[str, Any]:
    prm = p.params or {}
    orch = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active"))
    agents = [str(_agent(db, x).id) for x in prm.get("agent_ids") or []] or ([str(orch.id)] if orch else [])
    if not agents:
        raise ValueError("no active agent to run the task")
    extra = prm.get("context") if isinstance(prm.get("context"), dict) else {}
    if p.action in {"spawn_investigation", "web_research"}:
        extra = {**extra, "read_only": True}            # enforced by the tool gateway, whatever the plan asks for
    # No repeat of the same self-started job within a day (world-watch used to start the same research again and again).
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz

    since = _dt.now(_tz.utc) - _td(hours=24)
    prompt = (prm.get("prompt") or p.reason or "").strip()
    if "investigation_id" not in extra:
        from agentoodle import governance

        if p.proposer in {None, "", "overseer"} and not str(p.correlation_id or "").startswith("plan:"):      # its own idea: noticed, and decided on with everything else (governance.py)
            d = governance.found(db, str(extra.get("about") or "overseer"), prompt, detail=p.reason or "", start={"kind": "task", "agent_ids": agents if prm.get("agent_ids") else []})
            return {"summary": f"Noted, to be decided whether it is worth work: {prompt}" if d else "Noted before.", **({"discovery": str(d.id)} if d else {"skipped": True})}
        if not str(p.proposer or "").startswith("owner"):                                                      # a step of a plan the person made
            extra = {**extra, "contract": str(governance.grant(db, "plan", prompt, p.reason or "").id)}
    if any((r.trigger_json or {}).get("type") == "overseer" and (r.prompt or "").strip().lower() == prompt.lower()
           for r in db.scalars(select(Task).where(Task.created_at > since))):
        return {"summary": "Skipped: the same job already ran in the last 24 hours.", "skipped": True}
    t = Task(prompt=prm.get("prompt") or p.reason, agent_ids=agents, status="queued", execution_mode=MODE,
             trigger_json={**extra, "type": "overseer", "by": p.proposer or "overseer", "proposal_id": str(p.id),
                           "correlation_id": p.correlation_id})
    db.add(t)
    db.flush()
    return {"summary": f"Created internal job {str(t.id)[:8]}: {(t.prompt or '')[:100]}", "task_id": str(t.id)}


def _create_monitor(db: Session, p: OverseerProposal) -> dict[str, Any]:
    """A recurring, read-only specialist job: a schedule whose runs carry the investigation's context."""
    from agentoodle.models import AgentSchedule
    from agentoodle.scheduler import _advance

    prm = p.params or {}
    context = prm.get("context") if isinstance(prm.get("context"), dict) else {}
    if "investigation_id" not in context and not str(p.proposer or "").startswith("owner"):
        from agentoodle import governance

        d = governance.found(db, "overseer", str(prm.get("prompt") or p.reason), detail=p.reason or "", start={"title": str(prm.get("name") or ""), "recurring": str(prm.get("cron") or "0 7 * * *")})
        return {"summary": "Noted, to be decided whether it is worth work." if d else "Noted before."}
    orch = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active"))
    if orch is None:
        raise ValueError("no active agent to run the workflow")
    sch = AgentSchedule(name=str(prm.get("name") or p.reason)[:140], cron_expression=str(prm.get("cron") or "0 */6 * * *"),
                        prompt=str(prm.get("prompt") or p.reason), agent_ids=[str(orch.id)], execution_mode=MODE,
                        next_run_at=_now(), plan_json={"cognition": {**(prm.get("context") or {}), "read_only": True}})
    _advance(sch)
    db.add(sch)
    db.flush()
    return {"summary": f"Created recurring workflow '{sch.name}' ({sch.cron_expression})", "schedule_id": str(sch.id)}


def _ask_agent(db: Session, p: OverseerProposal) -> dict[str, Any]:
    """Question an agent about its work: the agent's own definition answers, grounded in its recent job trace."""
    import asyncio

    from agentoodle.llm.ollama import OllamaClient
    from agentoodle.models import ExecutionEvent
    prm = p.params or {}
    ag = _agent(db, p.target)
    question = prm.get("question") or p.reason
    emit(db, source="overseer", kind="agent.question", stream="communication", actor=f"Agentoodle → {ag.name}",
         message=question, subject_type="agent", subject_id=str(ag.id), correlation_id=p.correlation_id, commit=False)
    trace = list(db.scalars(select(ExecutionEvent).where(ExecutionEvent.agent_id == ag.id)
                            .order_by(ExecutionEvent.created_at.desc()).limit(25)))
    lines = "\n".join(f"- {e.created_at:%H:%M:%S} {e.event_type}: {e.message[:200]}" for e in reversed(trace))
    system = (getattr(ag, "system_prompt", None) or f"You are the agent {ag.name}.") + \
        "\nThe platform is asking about your work. Answer briefly and honestly from your trace; say if you don't know."
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": f"Your recent trace:\n{lines or '(none)'}\n\nQuestion: {question}"}]
    from agentoodle.overseer.settings import get_overseer_settings
    try:
        reply = asyncio.run(OllamaClient().chat(msgs, model=get_overseer_settings().model, max_tokens=300)).get("content") or ""
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            reply = loop.run_until_complete(OllamaClient().chat(msgs, model=get_overseer_settings().model, max_tokens=300)).get("content") or ""
        finally:
            loop.close()
    emit(db, source="agent", kind="agent.answer", stream="communication", actor=f"{ag.name} → Agentoodle", message=reply[:2000],
         subject_type="agent", subject_id=str(ag.id), correlation_id=p.correlation_id, commit=False)
    return {"summary": f"{ag.name} answered.", "answer": reply}


# Used when the model asks for osquery without saying what to look at: the usual first look at a busy machine.
DEFAULT_OSQUERY = ("SELECT pid, name, path, resident_size, user_time, system_time FROM processes "
                   "ORDER BY (user_time + system_time) DESC LIMIT 15")


def _host_query(sql: str) -> dict[str, Any]:
    if not sql.lower().lstrip().startswith("select"):
        raise ValueError("only SELECT osquery queries are allowed")
    url = os.environ.get("OVERSEER_HOST_AGENT_URL") or "http://host.docker.internal:8766"
    r = httpx.post(f"{url}/osquery", json={"sql": sql}, headers={"Authorization": f"Bearer {ingest_token()}"}, timeout=30)
    r.raise_for_status()
    rows = r.json().get("rows") or []
    return {"summary": f"osquery returned {len(rows)} row(s).", "rows": rows[:200]}


def _smtp_send(p: OverseerProposal) -> dict[str, Any]:
    """Send ONE email exactly as the owner approved it (class C: the Guardian only lets this run after the owner's
    approval of these exact parameters). Needs OVERSEER_SMTP_HOST/PORT/USER/PASSWORD (an app password) and _FROM."""
    import smtplib
    from email.message import EmailMessage
    prm = p.params or {}
    host, user, pw = (os.environ.get(k, "").strip() for k in ("OVERSEER_SMTP_HOST", "OVERSEER_SMTP_USER", "OVERSEER_SMTP_PASSWORD"))
    if not (host and user and pw):
        raise ValueError("sending is not set up: set OVERSEER_SMTP_HOST, OVERSEER_SMTP_USER and OVERSEER_SMTP_PASSWORD in .env "
                         "(until then there are only drafts)")
    to = str(prm.get("to") or p.target or "").strip()
    body = str(prm.get("body") or prm.get("message") or "").strip()
    if "@" not in to or not body:
        raise ValueError("an email needs a recipient address (to) and a body")
    msg = EmailMessage()
    msg["From"] = os.environ.get("OVERSEER_SMTP_FROM", "").strip() or user
    msg["To"], msg["Subject"] = to, str(prm.get("subject") or "(no subject)")[:200]
    msg.set_content(body)
    port = int(os.environ.get("OVERSEER_SMTP_PORT", "587") or 587)
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, pw)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls()
            s.login(user, pw)
            s.send_message(msg)
    return {"summary": f"Sent the approved email to {to}: {msg['Subject'][:80]}"}


def _run_tool(db: Session, p: OverseerProposal) -> dict[str, Any]:
    """Approved external actions (send email/message, post, upload…) go through the platform's tool gateway, using
    the exact approved arguments."""
    import asyncio

    from agentoodle.tools.gateway import tool_gateway
    prm = p.params or {}
    proposer = str(p.proposer or "")
    if proposer.startswith("agent:"):
        # Run it as the agent that asked, with that agent's own permissions: the owner approved THIS agent doing THIS
        # action. Running it as the main agent borrowed a different identity (and failed: it has no
        # write permission on the app). Never fall back to a broader identity.
        from uuid import UUID
        try:
            runner = db.get(Agent, UUID(proposer.split(":", 1)[1]))
        except ValueError:
            runner = None
        if runner is None:
            raise ValueError(f"the agent that proposed this action no longer exists ({proposer})")
    else:
        runner = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active"))
        if runner is None:
            raise ValueError("no system agent to run the tool")
    orch = runner
    from agentoodle.overseer.guardian import APPROVED_TOOL_CALL, tool_call_key
    token = APPROVED_TOOL_CALL.set(tool_call_key(prm["tool"], prm.get("arguments") or {}))
    from agentoodle import fsguard

    fs_token = (fsguard.note_owner_approved_overseer(prm["tool"], prm.get("arguments") or {})
                if p.permission_class == "C" else None)       # class C = the owner approved this exact call
    loop = asyncio.new_event_loop()
    try:
        out = loop.run_until_complete(tool_gateway.execute(db, orch, prm["tool"], prm.get("arguments") or {}))
    finally:
        loop.close()
        APPROVED_TOOL_CALL.reset(token)
        if fs_token is not None:
            fsguard._APPROVED.reset(fs_token)
    if isinstance(out, dict) and out.get("ok") is False:
        # A tool that reports failure is a failed action, not "executed" (the owner must see that nothing happened).
        raise RuntimeError(f"{prm['tool']} failed: {str(out.get('error') or out)[:500]}")
    return {"summary": f"Ran {prm['tool']} as {orch.name} with the approved arguments.", "tool_result": out}


# ------------------------------------------------------------------------------------------------ service
class Exec(BaseModel):
    """Body of POST /execute (module level for FastAPI's annotation resolution)."""
    verdict_id: str


def build_app():
    import hmac as _hmac

    from fastapi import Depends, FastAPI, Header, HTTPException

    from agentoodle.db import get_db, init_db

    app = FastAPI(title="Agentoodle Execution Gateway")

    def internal(authorization: str | None = Header(default=None)) -> None:
        if not _hmac.compare_digest(authorization or "", f"Bearer {ingest_token()}"):
            raise HTTPException(401, "bad internal token")

    @app.on_event("startup")
    def _start() -> None:
        init_db()

    @app.get("/health")
    def health(db: Session = Depends(get_db)):
        return {"ok": True, "kill": killswitch.is_engaged(db)}

    @app.post("/execute", dependencies=[Depends(internal)])
    def http_execute(body: Exec, db: Session = Depends(get_db)):
        try:
            return execute(db, uuid.UUID(body.verdict_id))
        except GatewayRefused as exc:
            raise HTTPException(409, str(exc)) from exc

    return app


def main() -> None:
    import uvicorn
    uvicorn.run(build_app(), host="0.0.0.0", port=8020, log_level="info")


if __name__ == "__main__":
    main()
