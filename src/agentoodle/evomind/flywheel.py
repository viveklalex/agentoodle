"""EvoMind Closed-Loop Flywheel: Execution -> Verified Outcome -> Compiled Patch / Rule -> Next-Run Context.

Closes the compounding intelligence loop while strictly enforcing anti-autophagy safety:
- Only objective/trusted verifiers (`exit_code`, `delta`, `api_receipt`, `human_approval`, `eval_suite`) count.
- LLM self-reports NEVER promote policies or rules.
- External-taint suggestions NEVER auto-promote without explicit human approval.
- Repeated failures automatically mint candidate `EvoDecisionPatch` / `EvoRule` interventions.
- Real user ratings (`Right` / `Not right`) feed directly into `evomind_outcomes`, promoting wins or rolling back regressions.
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind import cdm, contradictions, ple, rules
from agentoodle.evomind.contracts import VerifierKind
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoDecisionPatch,
    EvoOutcome,
    EvoRule,
    ensure_schema,
)
from agentoodle.evomind.utils import normalize_os, scrub_secrets

# Safe built-in deterministic error -> candidate If-Then rule templates (never destructive!)
_ERROR_RULE_TEMPLATES: tuple[tuple[str, str, dict[str, Any], dict[str, Any], dict[str, Any]], ...] = (
    (
        "http_429_rate_limit",
        r"429|rate.?limit|quota|too many requests",
        {"all": [{"field": "error_class", "op": "==", "value": "http_429"}, {"field": "retries_left", "op": ">", "value": 0}]},
        {"action": "exponential_backoff", "guidance": "Back off exponentially before retrying; respect retry budget."},
        {"action": "escalate", "guidance": "Stop retrying and switch provider or notify owner."},
    ),
    (
        "transient_timeout",
        r"timed?\s*out|timeout|readtimeout|connecttimeout|503|overload",
        {"all": [{"field": "error_class", "op": "==", "value": "timeout"}, {"field": "retries_left", "op": ">", "value": 0}]},
        {"action": "retry_smaller_payload", "guidance": "Retry once with a narrower scope/timeout."},
        {"action": "escalate", "guidance": "Report service timeout instead of looping."},
    ),
    (
        "schema_mismatch",
        r"undefinedcolumn|column .* does not exist|no such column|keyerror",
        {"field": "error_class", "op": "==", "value": "schema_mismatch"},
        {"action": "inspect_schema_first", "guidance": "Inspect actual table columns/keys before re-running the query."},
        {"action": "escalate", "guidance": "Ask for the exact column mapping."},
    ),
    (
        "missing_file_path",
        r"filenotfounderror|no such file|cannot find the path",
        {"field": "error_class", "op": "==", "value": "file_not_found"},
        {"action": "search_path_first", "guidance": "List/search the directory to confirm the exact path before reading."},
        {"action": "escalate", "guidance": "Ask the user where the file is located."},
    ),
)


def classify_error_pattern(error_text: str) -> tuple[str, dict[str, Any], dict[str, Any], dict[str, Any]] | None:
    low = str(error_text or "").lower()
    if not low:
        return None
    for name, pat, conds, then_act, else_act in _ERROR_RULE_TEMPLATES:
        if re.search(pat, low, re.I):
            return name, conds, then_act, else_act
    return None


def _patch_source_key(scope_key: str, os_family: str, intervention: str) -> str:
    h = hashlib.sha256(f"{scope_key}|{os_family}|{scrub_secrets(intervention).strip().lower()[:200]}".encode("utf-8")).hexdigest()[:16]
    return f"flywheel:{h}"


def _find_or_create_patch(
    db: Session,
    *,
    situation: str,
    intervention: str,
    scope_key: str,
    os_family: str,
    cell_id: str = "default",
    source_id: str = "",
) -> EvoDecisionPatch:
    src = source_id or _patch_source_key(scope_key, os_family, intervention)
    existing = db.scalar(
        select(EvoDecisionPatch).where(EvoDecisionPatch.cell_id == cell_id, EvoDecisionPatch.source_id == src).limit(1)
    )
    if existing is not None:
        return existing
    return cdm.propose_patch(
        db,
        situation=situation,
        intervention=intervention,
        scope_key=scope_key,
        os_family=os_family,
        source_id=src,
        taint="internal",
        cell_id=cell_id,
        embedding=[],
    )


def _ensure_candidate_rule(
    db: Session,
    *,
    name: str,
    conditions: dict[str, Any],
    then_action: dict[str, Any],
    else_action: dict[str, Any],
    environment: str = "any",
    cell_id: str = "default",
    source_id: str = "flywheel:auto",
) -> EvoRule | None:
    existing = db.scalar(
        select(EvoRule).where(EvoRule.cell_id == cell_id, EvoRule.name == name, EvoRule.status.in_(["candidate", "active"])).limit(1)
    )
    if existing is not None:
        return existing
    return rules.create_rule(
        db,
        name=name,
        conditions=conditions,
        then_action=then_action,
        else_action=else_action,
        environment=environment,
        priority=65,
        requires_validation=True,
        cell_id=cell_id,
        source_id=source_id,
    )


def capture_task_outcome(
    db: Session,
    *,
    task_id: str,
    goal: str,
    succeeded: bool,
    verifier: VerifierKind = "api_receipt",
    tools_used: list[dict[str, Any]] | None = None,
    error_text: str = "",
    os_family: str = "",
    agent_id: str = "",
    latency_ms: float = 0.0,
    cell_id: str = "default",
    human_approved: bool = False,
) -> dict[str, Any]:
    """Close the loop after a job completes or fails: record outcome, mint candidate patches/rules, evaluate."""
    ensure_schema(db.get_bind())
    clean_goal = scrub_secrets(str(goal or "")).strip()[:240]
    clean_err = scrub_secrets(str(error_text or "")).strip()[:300]
    os_norm = normalize_os(os_family)
    used_list = [u for u in (tools_used or []) if isinstance(u, dict)]
    tool_names = list(dict.fromkeys(str(u.get("name") or "") for u in used_list if u.get("name")))
    scope_key = f"tool:{tool_names[0]}" if tool_names else "scope:general"

    # Skip duplicate capture for the same (task_id, verifier)
    existing_out = db.scalar(
        select(EvoOutcome.outcome_id).where(
            EvoOutcome.cell_id == cell_id,
            EvoOutcome.task_id == str(task_id),
            EvoOutcome.verifier == verifier,
        ).limit(1)
    ) if task_id else None
    if existing_out is not None:
        return {"ok": True, "skipped": "already_captured", "outcome_id": existing_out}

    patch: EvoDecisionPatch | None = None
    rule_minted: str | None = None
    error_class = ""

    # 1. Mint candidate rule on recognizable recurring error patterns (candidate only until validated!)
    if clean_err:
        matched = classify_error_pattern(clean_err)
        if matched is not None:
            r_name, r_cond, r_then, r_else = matched
            error_class = r_name
            r_obj = _ensure_candidate_rule(
                db, name=r_name, conditions=r_cond, then_action=r_then, else_action=r_else,
                environment="any", cell_id=cell_id, source_id=f"flywheel:task:{task_id[:16]}" if task_id else "flywheel:error",
            )
            if r_obj is not None:
                rule_minted = r_obj.name
                if r_obj.status == "candidate":
                    # Auto-activate ONLY pure safe advisory templates after >= 1 real observed occurrence? No — stay eval-gated!
                    pass

    # 2. Detect in-run self-correction: a tool failed earlier, then task succeeded -> compile reusable DecisionPatch!
    failed_tools = [u for u in used_list if u.get("ok") is False or u.get("error")]
    if succeeded and tool_names:
        if failed_tools:
            failed_name = str(failed_tools[0].get("name") or "step")
            win_seq = " -> ".join(tool_names[-4:])
            patch = _find_or_create_patch(
                db,
                situation=f"{clean_goal[:140]} (after {failed_name} failure)",
                intervention=f"Recover using verified sequence: {win_seq}",
                scope_key=scope_key,
                os_family=os_norm,
                cell_id=cell_id,
            )
        elif len(tool_names) >= 1 and len(clean_goal) >= 12:
            win_seq = " -> ".join(tool_names[:4])
            patch = _find_or_create_patch(
                db,
                situation=clean_goal[:160],
                intervention=f"Verified workflow tools: {win_seq}",
                scope_key=scope_key,
                os_family=os_norm,
                cell_id=cell_id,
            )
    elif (not succeeded) and clean_err:
        patch = _find_or_create_patch(
            db,
            situation=clean_goal[:160] or scope_key,
            intervention=f"Avoid failure ({error_class or 'runtime_error'}): {clean_err[:180]}",
            scope_key=scope_key,
            os_family=os_norm,
            cell_id=cell_id,
        )

    # 3. Record objective outcome into PLE (updates patch stats atomically)
    out_res = ple.record_outcome(
        db,
        succeeded=succeeded,
        verifier=verifier,
        patch_id=patch.patch_id if patch else None,
        scope_key=scope_key,
        agent_id=agent_id,
        task_id=str(task_id),
        latency_ms=latency_ms,
        diagnosis=error_class or clean_err[:200],
        cell_id=cell_id,
    )

    # 4. Run anti-autophagy evaluation gate (never auto-promotes external taint or unvalidated rules)
    eval_res = None
    if patch is not None:
        eval_res = ple.evaluate_and_evolve(db, patch_id=patch.patch_id, cell_id=cell_id, human_approved=human_approved)

    db.flush()
    return {
        "ok": True,
        "outcome_id": out_res["outcome_id"],
        "patch_id": patch.patch_id if patch else None,
        "rule_minted": rule_minted,
        "evaluation": eval_res,
    }


def capture_user_rating(
    db: Session,
    *,
    task_id: str,
    goal: str,
    right: bool,
    words: str = "",
    tools_used: list[dict[str, Any]] | None = None,
    os_family: str = "",
    cell_id: str = "default",
) -> dict[str, Any]:
    """Handle real user `Right` / `Not right` clicks as high-trust `human_approval` verifier proof."""
    ensure_schema(db.get_bind())
    clean_words = scrub_secrets(str(words or "")).strip()[:280]
    res = capture_task_outcome(
        db,
        task_id=str(task_id),
        goal=goal,
        succeeded=bool(right),
        verifier="human_approval",
        tools_used=tools_used,
        error_text="" if right else (clean_words or "user_marked_not_right"),
        os_family=os_family,
        cell_id=cell_id,
        human_approved=bool(right),
    )
    # If the user supplied an explicit correction with "Not right", store a corrective candidate patch!
    if (not right) and clean_words:
        corr = _find_or_create_patch(
            db,
            situation=scrub_secrets(goal)[:160],
            intervention=f"Owner correction: {clean_words}",
            scope_key="scope:owner_correction",
            os_family=normalize_os(os_family),
            cell_id=cell_id,
        )
        res["correction_patch_id"] = corr.patch_id
    db.flush()
    return res


def backfill_historical_outcomes(db: Session, *, limit: int = 80, cell_id: str = "default") -> dict[str, Any]:
    """Feed real finished Tasks and real `answer.rated` events already in PostgreSQL into EvoMind PLE/CDM/Rules."""
    from agentoodle.models import ExecutionEvent, Task

    ensure_schema(db.get_bind())
    captured_tasks = 0
    captured_ratings = 0
    rules_created: list[str] = []

    tasks = list(
        db.scalars(
            select(Task)
            .where(Task.status.in_(["completed", "failed"]))
            .order_by(Task.finished_at.desc().nulls_last())
            .limit(max(1, min(limit, 300)))
        )
    )
    for t in tasks:
        tools_used: list[dict[str, Any]] = []
        if isinstance(t.result, dict):
            for o in (t.result.get("outputs") or []):
                if isinstance(o, dict) and isinstance(o.get("tools_used"), list):
                    tools_used.extend(x for x in o["tools_used"] if isinstance(x, dict))
        ok = t.status == "completed" and not t.error
        res = capture_task_outcome(
            db,
            task_id=str(t.id),
            goal=str(t.prompt or ""),
            succeeded=ok,
            verifier="exit_code",
            tools_used=tools_used,
            error_text=str(t.error or ""),
            cell_id=cell_id,
        )
        if not res.get("skipped"):
            captured_tasks += 1
        if res.get("rule_minted"):
            rules_created.append(res["rule_minted"])

    ratings = list(
        db.execute(
            select(ExecutionEvent, Task)
            .join(Task, Task.id == ExecutionEvent.task_id)
            .where(ExecutionEvent.event_type == "answer.rated")
            .order_by(ExecutionEvent.created_at.desc())
            .limit(50)
        ).all()
    )
    for ev, t in ratings:
        det = ev.details or {}
        if "right" not in det:
            continue
        r = capture_user_rating(
            db,
            task_id=str(t.id),
            goal=str(t.prompt or ""),
            right=bool(det.get("right")),
            words=str(det.get("words") or ""),
            cell_id=cell_id,
        )
        if not r.get("skipped"):
            captured_ratings += 1

    db.flush()
    return {
        "ok": True,
        "tasks_captured": captured_tasks,
        "ratings_captured": captured_ratings,
        "rules_referenced": sorted(set(rules_created)),
    }


def auto_check_contradiction(db: Session, assertion: EvoAssertion, *, cell_id: str = "default") -> dict[str, Any] | None:
    """Detect conflicts automatically when a new assertion overlaps an active claim on the same (entity, predicate)."""
    other = db.scalar(
        select(EvoAssertion).where(
            EvoAssertion.cell_id == cell_id,
            EvoAssertion.entity_id == assertion.entity_id,
            EvoAssertion.predicate == assertion.predicate,
            EvoAssertion.assertion_id != assertion.assertion_id,
            EvoAssertion.status == "validated",
            EvoAssertion.valid_to.is_(None),
        ).order_by(EvoAssertion.recorded_at.desc()).limit(1)
    )
    if other is None:
        return None
    res = contradictions.detect_and_record(db, other, assertion, cell_id=cell_id)
    return res if res.get("detected") else None
