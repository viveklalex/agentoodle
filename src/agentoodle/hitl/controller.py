"""Shared Human-in-the-Loop controller.

Three trigger points, all configured per agent (agent_hitl_config):

1. **before tool execution** — tools set to "always" (e.g. send_email) wait for a person before they run;
2. **after output evaluation** — the evaluation engine says ``require_approval`` (rule hit, low quality);
3. **before final output** — every final answer of the agent needs sign-off.

A request is a row in ``approval_requests`` attached to the execution (task, agent, node) and to the exact
payload under review (tool arguments or the output). The person approves, rejects or modifies it; if nobody
answers before ``expires_at`` the configured ``on_timeout`` action applies. Every step is appended to
``approval_history``. While a node waits for a person its execution timeout is paused (see ``PauseClock``).
"""
from __future__ import annotations

import asyncio
import contextvars
import fnmatch
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.db import SessionLocal
from agentoodle.models import (Agent, AgentEvaluationRule, AgentHitlConfig, AgentOutputConfig, ApprovalHistory,
                               ApprovalRequest, EvaluationRule, OutputEvaluation, Task)
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event
from agentoodle.timeutil import env_number

OPEN_PER_JOB = int(env_number("OPEN_QUESTIONS_PER_JOB", 5))      # questions to the person at one time; the others wait for their turn
OPEN_IN_ALL = int(env_number("OPEN_QUESTIONS", 15))
HITL_KINDS = ("hitl_tool", "hitl_output", "hitl_final")
TOOL_POLICIES = ("always", "never")
TIMEOUT_ACTIONS = ("reject", "approve", "fail")
# Tools that act on the outside world; the settings UI suggests approval for these.
SENSITIVE_PATTERNS = ("*send*", "*email*", "*mail*", "*post*", "*publish*", "*delete*", "*payment*", "*pay_*",
                      "*transfer*", "*write_file*", "*upsert*", "*_create", "*browser_click*", "*browser_type*",
                      "*browser_fill_form*", "*file_upload*")


class HumanRejected(PermissionError):
    """A person rejected the output (or it timed out with on_timeout=reject/fail). Fatal: never retried."""


# ----------------------------------------------------------------------------- pause clock
class PauseClock:
    """Seconds a node spent waiting for a person; the Execution Manager adds them to the node's deadline. It also knows when the agent last got something new:
    a step is over its time when nothing new came for that long, not when it is long (2026-12-24: an agent at work was stopped after 15 minutes)."""

    def __init__(self) -> None:
        self.total = 0.0
        self.since: float | None = None
        self.last: float | None = None
        self.waited = 0.0

    def moved(self) -> None:
        self.last, self.waited = time.monotonic(), self.elapsed()

    def start(self) -> None:
        self.since = time.monotonic()

    def stop(self) -> None:
        if self.since is not None:
            self.total += time.monotonic() - self.since
            self.since = None

    @property
    def paused(self) -> bool:
        return self.since is not None

    def elapsed(self) -> float:
        return self.total + (time.monotonic() - self.since if self.since is not None else 0.0)


# Jobs of this worker that wait for a person. They do nothing meanwhile, so they take no place from the others (two of them held up the line, 2026-12-26).
WAITING: Counter[UUID] = Counter()
# Told what is about to be put to the person; what it answers goes back to the agent first, "" means ask.
FIRST: contextvars.ContextVar[Callable[[dict[str, Any]], str] | None] = contextvars.ContextVar("hitl_first", default=None)


class NotAskedYet(Exception):
    """The person was not asked: the agent hears first that this would wait for them, and decides."""


HITL_PAUSE: contextvars.ContextVar[PauseClock | None] = contextvars.ContextVar("hitl_pause", default=None)


# ----------------------------------------------------------------------------- configuration
def hitl_config(db: Session, agent_id: UUID) -> AgentHitlConfig | None:
    cfg = db.scalar(select(AgentHitlConfig).where(AgentHitlConfig.agent_id == agent_id))
    return cfg if cfg and cfg.enabled else None


def output_config(db: Session, agent_id: UUID) -> AgentOutputConfig | None:
    cfg = db.scalar(select(AgentOutputConfig).where(AgentOutputConfig.agent_id == agent_id))
    return cfg if cfg and cfg.enabled else None


def agent_rules(db: Session, agent_id: UUID) -> list[dict[str, Any]]:
    rules = []
    for link in db.scalars(select(AgentEvaluationRule).where(AgentEvaluationRule.agent_id == agent_id,
                                                             AgentEvaluationRule.enabled.is_(True))
                           .order_by(AgentEvaluationRule.position)):
        if link.rule_id:
            shared = db.get(EvaluationRule, link.rule_id)
            if shared and shared.kind == "business_rule":
                rules.append({"name": shared.name, **(shared.definition or {})})
        elif link.definition:
            rules.append(dict(link.definition))
    return rules


def resolve_schema(db: Session, cfg: AgentOutputConfig) -> dict[str, Any] | None:
    if cfg.schema_rule_id:
        shared = db.get(EvaluationRule, cfg.schema_rule_id)
        if shared and shared.kind == "schema":
            return dict(shared.definition or {})
    return dict(cfg.inline_schema) if cfg.inline_schema else None


def tool_policy(cfg: AgentHitlConfig | None, tool_name: str) -> str:
    """"always" when the tool needs a person first. Exact name, short name (after __) or a glob pattern."""
    if cfg is None:
        return "never"
    policies = cfg.tool_policies or {}
    short = tool_name.split("__")[-1]
    for key in (tool_name, short):
        if key in policies:
            return policies[key]
    for pattern, value in policies.items():
        if any(ch in pattern for ch in "*?[") and (fnmatch.fnmatch(tool_name, pattern) or fnmatch.fnmatch(short, pattern)):
            return value
    return "never"


# Platform risk policy: actions that leave the computer and cannot be taken back. With the default
# "approve" these wait for a person for EVERY agent, unless that agent's own HITL policy names the tool
# explicitly ("never" = trusted). Everything else (reads, searches, local files, board upserts) runs unattended.
HIGH_RISK_PATTERNS = ("*send*", "*email*", "*mail_send*", "*post_message*", "*publish*", "*delete*", "*payment*",
                      "*pay_*", "*transfer*", "*send_text*", "*send_template*", "*teams_send*",
                      # computer control: acting on the desktop (screenshots, listing windows and waiting are not risky)
                      "mcp__computer__click", "mcp__computer__drag", "mcp__computer__type_text",
                      "mcp__computer__press_keys", "mcp__computer__open_app",
                      # CUA Driver actions (reading the screen, windows and state is not risky)
                      *(f"mcp__cua__{t}" for t in (
                          "click", "double_click", "right_click", "drag", "type_text", "press_key", "hotkey", "set_value",
                          "clipboard_write", "launch_app", "kill_app", "invoke_menu", "run_steps", "run_script",
                          "browser_click", "browser_type", "browser_select", "browser_pointer", "browser_dialog",
                          "browser_set_input_files", "browser_download", "browser_navigate", "set_config",
                          "install_extension", "set_window_frame", "replay_trajectory", "start_recording", "install_ffmpeg",
                          "browser_prepare", "end_session")),
                      # Terminal Execution: every command can change the machine
                      "mcp__terminal__run_command", "mcp__terminal__start_process", "mcp__terminal__send_process_input",
                      "mcp__terminal__stop_process",
                      # installing software on the computer or into the sandbox
                      "capability_install",
                      )
# Single tools with an "action" argument: only these actions are high risk (reading never asks).
ACTION_RISK = {
    "mcp__computer_files__files": {"write", "append", "mkdir", "copy", "move", "delete", "open", "save", "rm", "remove",
                                   "mv", "rename", "cp", "write_file", "create_directory", "make_dir", "open_file"},
}
RISK_SETTING_KEY = "risk_policy"
RISK_MODES = ("approve", "supervised", "allow")   # supervised: an AI supervisor approves within the owner's rules


def is_high_risk(tool_name: str, arguments: dict[str, Any] | None = None) -> bool:
    if tool_name in ACTION_RISK:
        if arguments is None:  # listing tools: the tool can do risky things
            return True
        return str(arguments.get("action") or "").strip().lower() in ACTION_RISK[tool_name]
    if (said := account_tool(tool_name)) is not None:    # in the person's own account everything that changes something counts
        return not said["reads"]
    short = tool_name.split("__")[-1].lower()
    if short.startswith(("list_", "read_", "search_", "get_")):
        return False
    return any(fnmatch.fnmatch(short, p) or fnmatch.fnmatch(tool_name.lower(), p) for p in HIGH_RISK_PATTERNS)


def account_tool(tool_name: str) -> dict[str, bool] | None:
    """What a signed-in app says about this tool of it; None for every other tool."""
    from agentoodle.integrations.mcp_bridge import mcp_bridge

    said = (mcp_bridge.external_tools.get(tool_name) or {}).get("hints") or {}
    return said if said.get("account") else None


def risk_mode(db: Session) -> str:
    from agentoodle.models import PlatformSetting

    row = db.get(PlatformSetting, RISK_SETTING_KEY)
    mode = (row.value or {}).get("high_risk") if row else None
    return mode if mode in RISK_MODES else "approve"


def effective_tool_policy(db: Session, cfg: AgentHitlConfig | None, tool_name: str,
                          arguments: dict[str, Any] | None = None) -> tuple[str, str]:
    """(policy, why): the agent's explicit policy wins; otherwise the platform risk policy decides."""
    policies = (cfg.tool_policies or {}) if cfg else {}
    short = tool_name.split("__")[-1]
    explicit = tool_name in policies or short in policies or any(
        any(ch in p for ch in "*?[") and (fnmatch.fnmatch(tool_name, p) or fnmatch.fnmatch(short, p)) for p in policies)
    if explicit:
        return tool_policy(cfg, tool_name), "agent policy"
    from agentoodle.overseer.telegram_channel import is_owner_destination

    if is_owner_destination(db, tool_name, arguments):
        return "never", "message to the owner's own linked chat"
    mode = risk_mode(db)
    said = account_tool(tool_name)
    if said and mode == "supervised" and (said["reaches_others"] or said["destroys"]):
        return "always", "it sends or deletes something in your own account"
    if is_high_risk(tool_name, arguments if tool_name in ACTION_RISK else None) and mode in ("approve", "supervised"):
        action = f" ({arguments.get('action')})" if tool_name in ACTION_RISK and arguments else ""
        return ("supervised" if mode == "supervised" else "always"), f"platform risk policy: high-risk action{action}"
    return "never", "low risk"


def is_sensitive(tool_name: str) -> bool:
    short = tool_name.split("__")[-1].lower()
    return any(fnmatch.fnmatch(short, p) or fnmatch.fnmatch(tool_name.lower(), p) for p in SENSITIVE_PATTERNS)


def apply_node_config(db: Session, agent: Agent, node: dict[str, Any]) -> None:
    """Workflow definitions may carry ``hitl`` / ``evaluation`` blocks per agent; store them as the agent's config."""
    hitl, evaluation = node.get("hitl"), node.get("evaluation")
    if isinstance(hitl, dict) and hitl:
        save_hitl_config(db, agent.id, hitl)
    if isinstance(evaluation, dict) and evaluation:
        save_output_config(db, agent.id, evaluation)


def save_hitl_config(db: Session, agent_id: UUID, data: dict[str, Any]) -> AgentHitlConfig:
    cfg = db.scalar(select(AgentHitlConfig).where(AgentHitlConfig.agent_id == agent_id)) or AgentHitlConfig(agent_id=agent_id)
    policies = {str(k)[:200]: v for k, v in (data.get("tool_policies") or {}).items() if v in TOOL_POLICIES}
    cfg.enabled = bool(data.get("enabled", True))
    cfg.tool_policies = policies
    cfg.after_evaluation = bool(data.get("after_evaluation", True))
    cfg.before_final = bool(data.get("before_final", False))
    cfg.timeout_seconds = max(30, min(int(data.get("timeout_seconds") or 1800), 7 * 86400))
    on_timeout = data.get("on_timeout") or "reject"
    if on_timeout not in TIMEOUT_ACTIONS:
        raise ValueError(f"on_timeout must be one of {', '.join(TIMEOUT_ACTIONS)}")
    cfg.on_timeout = on_timeout
    cfg.allow_modify = bool(data.get("allow_modify", True))
    cfg.instructions = str(data.get("instructions") or "")
    db.add(cfg)
    db.flush()
    return cfg


def save_output_config(db: Session, agent_id: UUID, data: dict[str, Any]) -> AgentOutputConfig:
    from agentoodle.hitl.evaluation import OPS

    cfg = db.scalar(select(AgentOutputConfig).where(AgentOutputConfig.agent_id == agent_id)) or AgentOutputConfig(agent_id=agent_id)
    cfg.enabled = bool(data.get("enabled", True))
    fmt = data.get("output_format") or "text"
    if fmt not in {"text", "json"}:
        raise ValueError("output_format must be text or json")
    cfg.output_format = fmt
    schema = data.get("schema") or data.get("inline_schema") or {}
    if schema:
        import jsonschema

        try:
            jsonschema.Draft202012Validator.check_schema(schema)
        except jsonschema.SchemaError as exc:
            raise ValueError(f"Invalid JSON schema: {exc.message[:300]}") from None
    cfg.inline_schema = schema
    cfg.schema_rule_id = UUID(str(data["schema_rule_id"])) if data.get("schema_rule_id") else None
    cfg.quality = {k: v for k, v in (data.get("quality") or {}).items() if v not in (None, "", [], 0)}
    on_fail = data.get("on_fail") or "request_approval"
    if on_fail not in {"request_approval", "retry", "fail", "flag"}:
        raise ValueError("on_fail must be request_approval, retry, fail or flag")
    cfg.on_fail = on_fail
    cfg.min_score = float(data.get("min_score") or 0.0)
    db.add(cfg)
    db.flush()
    if "rules" in data:
        for old in db.scalars(select(AgentEvaluationRule).where(AgentEvaluationRule.agent_id == agent_id)):
            db.delete(old)
        db.flush()
        for position, rule in enumerate(data.get("rules") or []):
            if rule.get("rule_id"):
                db.add(AgentEvaluationRule(agent_id=agent_id, rule_id=UUID(str(rule["rule_id"])), position=position,
                                           enabled=bool(rule.get("enabled", True))))
                continue
            if rule.get("op") not in OPS:
                raise ValueError(f"Rule {position + 1}: op must be one of {', '.join(OPS)}")
            definition = {k: rule.get(k) for k in ("name", "field", "op", "value", "action", "message") if rule.get(k) not in (None, "")}
            db.add(AgentEvaluationRule(agent_id=agent_id, definition=definition, position=position,
                                       enabled=bool(rule.get("enabled", True))))
        db.flush()
    return cfg


# ----------------------------------------------------------------------------- decisions
def history(db: Session, request: ApprovalRequest, action: str, actor: str, reason: str | None = None,
            payload: dict[str, Any] | None = None) -> None:
    db.add(ApprovalHistory(request_id=request.id, action=action, actor=actor[:120], reason=reason, payload=payload or {}))


def decide_hitl(db: Session, request: ApprovalRequest, action: str, actor: str, reason: str | None = None,
                modified: Any = None) -> ApprovalRequest:
    """approve | reject | modify on a pending HITL request. The waiting node picks the decision up."""
    if request.status != "pending":
        raise ValueError(f"Approval request is already {request.status}")
    payload = dict(request.payload or {})
    if action == "modify":
        if not payload.get("allow_modify", True):
            raise ValueError("This agent's HITL policy does not allow modification")
        if modified in (None, ""):
            raise ValueError("Provide the modified content")
        payload["modified"] = modified
        request.payload = payload
        request.status = "modified"
    elif action in {"approve", "reject"}:
        request.status = "approved" if action == "approve" else "rejected"
    else:
        raise ValueError("action must be approve, reject or modify")
    request.decided_by = actor[:120]
    request.decision_reason = reason
    request.decided_at = datetime.now(timezone.utc)
    history(db, request, request.status, actor, reason, {"modified": modified} if action == "modify" else None)
    record_audit(db, f"hitl.{request.status}", "approval_request", str(request.id),
                 {"kind": request.request_type, "resource": request.resource_name, "reason": reason},
                 actor_type="user", actor_id=actor)
    add_execution_event(db, f"hitl.{request.status}", f"{request.resource_name}: {request.status} by {actor}",
                        task_id=request.task_id, agent_id=request.agent_id,
                        details={"request_id": str(request.id), "node": request.node_key, "kind": request.request_type})
    return request


def expire_overdue(db: Session) -> int:
    """Apply on_timeout to HITL requests nobody answered (also covers requests whose worker went away)."""
    now = datetime.now(timezone.utc)
    rows = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.status == "pending",
                                                         ApprovalRequest.request_type.in_(HITL_KINDS),
                                                         ApprovalRequest.expires_at.is_not(None),
                                                         ApprovalRequest.expires_at < now)))
    for request in rows:
        request.status = "timed_out"
        request.decided_by = "timeout"
        request.decided_at = now
        request.decision_reason = f"No decision before the deadline; on_timeout={request.on_timeout or 'reject'}"
        history(db, request, "timed_out", "system", request.decision_reason)
        add_execution_event(db, "hitl.timed_out", f"{request.resource_name}: no decision in time ({request.on_timeout})",
                            task_id=request.task_id, agent_id=request.agent_id, level="warning",
                            details={"request_id": str(request.id), "node": request.node_key, "on_timeout": request.on_timeout})
    return len(rows)


@dataclass
class Decision:
    status: str                      # approved | rejected | modified | timed_out
    reason: str | None = None
    modified: Any = None
    request_id: str = ""
    on_timeout: str = "reject"
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def by_person(self) -> bool:
        """A person decided (not a timeout, and not the system withdrawing it because the job was stopped)."""
        return self.status in {"approved", "rejected", "modified"} and self.extra.get("decided_by") not in {"system", "timeout"}

    @property
    def proceed(self) -> bool:
        return self.status in {"approved", "modified"} or (self.status == "timed_out" and self.on_timeout == "approve")


def _open_questions(db: Session, task_id: UUID | None = None) -> int:
    asked = select(func.count()).select_from(ApprovalRequest).where(ApprovalRequest.status == "pending", ApprovalRequest.request_type.in_(HITL_KINDS))
    return db.scalar(asked.where(ApprovalRequest.task_id == task_id) if task_id else asked) or 0


def _asked_before(db: Session, task_id: UUID, node_key: str | None, kind: str, resource: str, payload: dict[str, Any]) -> ApprovalRequest | None:
    """The very same question of the same step of this job, when it is still open, was answered while nobody waited for the answer (the platform was
    restarted), or was answered with no. A yes counts for one call: once its answer was taken it is asked again."""
    for row in db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task_id, ApprovalRequest.request_type == kind,
                                                        ApprovalRequest.resource_name == resource[:200], ApprovalRequest.node_key == node_key)
                          .order_by(ApprovalRequest.created_at.desc()).limit(20)):
        had = row.payload or {}
        if any(had.get(k) != v for k, v in payload.items()):
            continue
        person = row.decided_by not in {None, "system", "timeout"}
        if row.status == "pending" or person and (row.status == "rejected" or row.status in {"approved", "modified"} and not had.get("answer_taken")):
            return row
    return None


def _patience(db: Session, task_id: UUID) -> int:
    """How long a question of this job waits for the person: half an hour, and half of that after each one in a row that nobody answered. A job at
    night stood still for hours over questions to somebody who was asleep."""
    unanswered = 0
    for status in db.scalars(select(ApprovalRequest.status).where(ApprovalRequest.task_id == task_id, ApprovalRequest.request_type.in_(HITL_KINDS),
                                                                  ApprovalRequest.status != "pending").order_by(ApprovalRequest.created_at.desc()).limit(5)):
        if status != "timed_out":
            break
        unanswered += 1
    return max(120, 1800 // 2 ** unanswered)


def withdraw_questions(db: Session, task_id: UUID, why: str, waited_for_only: bool = False) -> int:
    """A job that ended needs no decisions any more: its open questions go, so the inbox stays truthful. `waited_for_only`: a proposal the job left
    behind (a new tool) is still to be decided."""
    asked = select(ApprovalRequest).where(ApprovalRequest.task_id == task_id, ApprovalRequest.status == "pending")
    rows = list(db.scalars(asked.where(ApprovalRequest.request_type.in_(HITL_KINDS)) if waited_for_only else asked))
    for row in rows:
        row.status, row.decided_by, row.decided_at = "rejected", "system", datetime.now(timezone.utc)
        row.decision_reason = f"Withdrawn: {why}"
    if rows:
        record_audit(db, "approvals.withdrawn", "task", str(task_id), {"count": len(rows)})
    return len(rows)


async def request_and_wait(*, task_id: UUID, agent: Agent, kind: str, resource: str, description: str,
                           payload: dict[str, Any], cfg: AgentHitlConfig | None,
                           check_cancel: Callable[[], None] | None = None, poll_seconds: float = 1.5) -> Decision:
    """Create a HITL request for this execution and wait (pausing the node clock) until a person decides."""
    if (first := FIRST.get()) and (said := first(payload)):
        raise NotAskedYet(said)
    on_timeout = cfg.on_timeout if cfg else "reject"
    node_key = (agent.metadata_json or {}).get("agent_key")
    clock = HITL_PAUSE.get()
    if clock:
        clock.start()
    WAITING[task_id] += 1
    try:
        request_id = await _ask(task_id, agent, kind, resource, description, payload, cfg, on_timeout, node_key, check_cancel, poll_seconds)
        decision = await _answer(request_id, check_cancel, poll_seconds)
    finally:
        WAITING[task_id] -= 1
        if clock:
            clock.stop()
    with SessionLocal() as db:
        if node_key:
            add_execution_event(db, "node.running", f"{agent.name} resumes after review ({decision.status})",
                                task_id=task_id, agent_id=agent.id, details={"node": node_key, "state": "running"})
            db.commit()
    return decision


async def _ask(task_id: UUID, agent: Agent, kind: str, resource: str, description: str, payload: dict[str, Any], cfg: AgentHitlConfig | None,
               on_timeout: str, node_key: str | None, check_cancel: Callable[[], None] | None, poll_seconds: float) -> UUID:
    """Put the question to the person, unless it is there already. Only a few are open at a time (a thousand agents can run in one job, and
    somebody who gets a thousand questions says yes to all of them); the others wait for their turn, and their time to be answered starts then."""
    while True:
        if check_cancel:
            check_cancel()
        with SessionLocal() as db:
            timeout = cfg.timeout_seconds if cfg else _patience(db, task_id)
            known = _asked_before(db, task_id, node_key, kind, resource, payload)
            if known is not None:
                if known.status == "pending":
                    known.expires_at = datetime.now(timezone.utc) + timedelta(seconds=timeout)
                    db.commit()
                return known.id
            expire_overdue(db)
            db.commit()
            if _open_questions(db, task_id) < OPEN_PER_JOB and _open_questions(db) < OPEN_IN_ALL:
                return _put(db, task_id, agent, kind, resource, description, payload, cfg, on_timeout, node_key, timeout)
        await asyncio.sleep(poll_seconds)


def _put(db: Session, task_id: UUID, agent: Agent, kind: str, resource: str, description: str, payload: dict[str, Any], cfg: AgentHitlConfig | None,
         on_timeout: str, node_key: str | None, timeout: int) -> UUID:
    request = ApprovalRequest(
        task_id=task_id, agent_id=agent.id, request_type=kind, resource_name=resource[:200], permission="review",
        description=description[:4000], scope_json={"node": node_key}, status="pending",
        requested_by=f"agent:{agent.name}"[:120], node_key=node_key,
        payload={**payload, "allow_modify": bool(cfg.allow_modify) if cfg else True,
                 "instructions": cfg.instructions if cfg else ""},
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=timeout), on_timeout=on_timeout,
    )
    db.add(request)
    db.flush()
    history(db, request, "requested", f"agent:{agent.name}", description[:500], {"kind": kind})
    add_execution_event(db, "hitl.requested", f"{agent.name} waits for a person: {resource}",
                        task_id=task_id, agent_id=agent.id, level="warning",
                        details={"request_id": str(request.id), "node": node_key, "kind": kind,
                                 "expires_in_s": timeout})
    if node_key:
        add_execution_event(db, "node.awaiting_human", f"{agent.name} is waiting for human review ({resource})",
                            task_id=task_id, agent_id=agent.id,
                            details={"node": node_key, "state": "awaiting_human",
                                     "reason": f"waiting for a person: {description[:160]}"})
    db.commit()
    return request.id


async def _answer(request_id: UUID, check_cancel: Callable[[], None] | None, poll_seconds: float) -> Decision:
    while True:
        if check_cancel:
            check_cancel()
        with SessionLocal() as db:
            expire_overdue(db)
            db.commit()
            row = db.get(ApprovalRequest, request_id)
            if row is not None and row.status != "pending":
                row.payload = {**(row.payload or {}), "answer_taken": True}
                db.commit()
                return Decision(status=row.status, reason=row.decision_reason, modified=row.payload.get("modified"), request_id=str(row.id),
                                on_timeout=row.on_timeout or "reject", extra={"decided_by": row.decided_by or ""})
        await asyncio.sleep(poll_seconds)


# ----------------------------------------------------------------------------- output evaluation (engine hook)
def evaluate_output(db: Session, task: Task, agent: Agent, answer: str) -> tuple[dict[str, Any] | None, OutputEvaluation | None]:
    from agentoodle.hitl.evaluation import evaluate

    cfg = output_config(db, agent.id)
    if cfg is None:
        return None, None
    result = evaluate(answer, output_format=cfg.output_format, schema=resolve_schema(db, cfg),
                      rules=agent_rules(db, agent.id), quality=cfg.quality or {}, on_fail=cfg.on_fail,
                      min_score=cfg.min_score, objective=task.prompt or "")
    row = OutputEvaluation(task_id=task.id, agent_id=agent.id, node_key=(agent.metadata_json or {}).get("agent_key"),
                           passed=result["passed"], score=result["score"], action=result["action"],
                           checks=result["checks"], output_preview=answer[:4000])
    db.add(row)
    add_execution_event(db, "evaluation.passed" if result["passed"] else "evaluation.failed",
                        f"{agent.name} output evaluation: {result['action']} (score {result['score']:.2f})",
                        task_id=task.id, agent_id=agent.id, level="info" if result["passed"] else "warning",
                        details={"node": row.node_key, "action": result["action"], "score": result["score"],
                                 "summary": result["summary"][:600]})
    db.commit()
    return result, row
