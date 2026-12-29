"""EvoMind Conditional Knowledge & If-Then Rule Engine.

Supports:
- Nested boolean condition AST: `{"all": [...]}` (AND), `{"any": [...]}` (OR), `{"not": {...}}` (NOT),
  and leaf predicates `{"field": "...", "op": "==|!=|>|>=|<|<=|in|contains|exists", "value": ...}`.
- Exceptions (`exceptions_json`) taking strict precedence over matching `conditions_json`.
- Environment scoping (`environment`), temporal validity (`valid_from` / `expires_at`), dependencies (`depends_on_json`).
- Priority/conflict resolution, immutable versioning (previous version kept as `superseded`),
  repeated-failure suspension (`suspended`), governance blocking (`unauthorized`), and eval-gated activation!
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.evomind.contracts import EvoEvent, new_id, utcnow
from agentoodle.evomind.storage import EvoRule, emit_event
from agentoodle.evomind.utils import scrub_secrets

_UNAUTHORIZED_VERBS = frozenset({"delete_prod", "drop_database", "exfiltrate", "bypass_auth", "disable_security", "send_funds"})


def _norm_dt(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def eval_condition(expr: Any, facts: dict[str, Any]) -> bool:
    """Recursively evaluate AND/OR/NOT/nested condition AST against runtime facts."""
    if expr is None or expr == {}:
        return True
    if not isinstance(expr, dict):
        return bool(expr)
    if "all" in expr:
        return all(eval_condition(sub, facts) for sub in (expr["all"] or []))
    if "any" in expr:
        return any(eval_condition(sub, facts) for sub in (expr["any"] or []))
    if "not" in expr:
        return not eval_condition(expr["not"], facts)

    field = str(expr.get("field") or "")
    op = str(expr.get("op") or "==").lower()
    expected = expr.get("value")
    actual = facts.get(field)

    if op == "exists":
        present = field in facts and actual is not None
        return present if expected is None else (present == bool(expected))
    if actual is None:
        return op == "!=" and expected is not None
    if op == "==":
        return actual == expected
    if op == "!=":
        return actual != expected
    if op == ">":
        return actual > expected
    if op == ">=":
        return actual >= expected
    if op == "<":
        return actual < expected
    if op == "<=":
        return actual <= expected
    if op == "in":
        return actual in (expected if isinstance(expected, (list, tuple, set)) else [expected])
    if op == "contains":
        return str(expected).lower() in str(actual).lower()
    return False


def create_rule(
    db: Session,
    *,
    name: str,
    conditions: dict[str, Any],
    then_action: dict[str, Any],
    else_action: dict[str, Any] | None = None,
    exceptions: dict[str, Any] | None = None,
    depends_on: list[str] | None = None,
    environment: str = "any",
    priority: int = 50,
    ttl_days: int = 90,
    requires_validation: bool = True,
    authorized: bool = True,
    cell_id: str = "default",
    source_id: str = "api",
    conflict_group: str = "",
) -> EvoRule:
    """Create a versioned If-Then rule (LLM-proposed rules default to `candidate` until validated)."""
    now_dt = utcnow()
    clean_name = scrub_secrets(str(name or "rule")).strip()[:160]
    prev = db.scalar(
        select(EvoRule)
        .where(EvoRule.cell_id == cell_id, EvoRule.name == clean_name, EvoRule.status.in_(["active", "candidate"]))
        .order_by(EvoRule.version.desc())
        .limit(1)
    )
    version = (prev.version + 1) if prev is not None else 1
    if prev is not None and not requires_validation:
        prev.status = "superseded"
        prev.valid_to = now_dt

    action_kind = str((then_action or {}).get("action") or "").strip().lower()
    if action_kind in _UNAUTHORIZED_VERBS:
        authorized = False

    rule = EvoRule(
        rule_id=new_id(),
        cell_id=cell_id,
        name=clean_name,
        version=version,
        conflict_group=str(conflict_group or "")[:80],
        environment=str(environment or "any").strip().lower()[:48],
        priority=int(priority),
        conditions_json=dict(conditions or {}),
        exceptions_json=dict(exceptions or {}) if exceptions else {},
        then_action_json=dict(then_action or {}),
        else_action_json=dict(else_action or {}) if else_action else {},
        depends_on_json=list(depends_on or [])[:12],
        authorized=bool(authorized),
        status="candidate" if requires_validation else "active",
        confidence=0.8 if not requires_validation else 0.5,
        source_id=scrub_secrets(source_id)[:160],
        valid_from=now_dt,
        expires_at=now_dt + timedelta(days=max(1, ttl_days)) if ttl_days > 0 else None,
        valid_to=None,
    )
    db.add(rule)
    db.flush()
    emit_event(
        db,
        EvoEvent(
            event_type="rule.created",
            cell_id=cell_id,
            scope="project",
            refs={"rule_id": rule.rule_id, "previous_id": prev.rule_id if prev else None},
            payload={"name": clean_name, "version": version, "status": rule.status},
        ),
    )
    return rule


def activate_rule(db: Session, rule_id: str, *, eval_passed: bool = False, human_approved: bool = False) -> dict[str, Any]:
    """Promote a `candidate` rule to `active` only with independent validation or human approval."""
    rule = db.get(EvoRule, rule_id)
    if rule is None:
        return {"ok": False, "error": "rule_not_found"}
    if not (eval_passed or human_approved):
        return {"ok": False, "action": "held_validation_required", "status": rule.status}
    if not rule.authorized:
        return {"ok": False, "action": "blocked_unauthorized", "status": rule.status}
    now_dt = utcnow()
    # Preserve prior versions as superseded
    for old in db.scalars(select(EvoRule).where(EvoRule.cell_id == rule.cell_id, EvoRule.name == rule.name, EvoRule.status == "active", EvoRule.rule_id != rule.rule_id)):
        old.status = "superseded"
        old.valid_to = now_dt
    rule.status = "active"
    rule.confidence = max(rule.confidence, 0.85)
    db.flush()
    return {"ok": True, "action": "activated", "rule_id": rule.rule_id, "version": rule.version, "status": rule.status}


def record_rule_outcome(db: Session, rule_id: str, *, succeeded: bool, failure_threshold: int = 3) -> dict[str, Any]:
    """Track live rule reliability and auto-suspend on repeated failures."""
    rule = db.get(EvoRule, rule_id)
    if rule is None:
        return {"ok": False, "error": "rule_not_found"}
    if succeeded:
        rule.success_count += 1
    else:
        rule.fail_count += 1
    if rule.fail_count >= failure_threshold and rule.fail_count > rule.success_count:
        rule.status = "suspended"
        db.flush()
        return {"ok": True, "action": "suspended_repeated_failures", "rule_id": rule.rule_id, "status": rule.status}
    db.flush()
    return {"ok": True, "action": "recorded", "rule_id": rule.rule_id, "status": rule.status}


def evaluate_rules(
    db: Session,
    facts: dict[str, Any],
    *,
    environment: str = "any",
    cell_id: str = "default",
    now: datetime | None = None,
    allowed_actions: set[str] | None = None,
) -> dict[str, Any]:
    """Evaluate all active rules against `facts` with exception precedence, dependencies, conflict resolution, and governance."""
    now_dt = _norm_dt(now) or utcnow()
    env = str(environment or "any").strip().lower()
    active_rules = list(
        db.scalars(
            select(EvoRule)
            .where(EvoRule.cell_id == cell_id, EvoRule.status == "active")
            .order_by(EvoRule.priority.desc(), EvoRule.version.desc())
        )
    )
    fired_names: set[str] = set()
    matched: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    chosen_groups: set[str] = set()

    for rule in active_rules:
        exp = _norm_dt(rule.expires_at)
        if exp is not None and exp <= now_dt:
            skipped.append({"rule_id": rule.rule_id, "name": rule.name, "reason": "expired"})
            continue
        if rule.environment != "any" and env != "any" and rule.environment != env:
            skipped.append({"rule_id": rule.rule_id, "name": rule.name, "reason": f"env_mismatch:{rule.environment}"})
            continue
        if rule.environment != "any" and env == "any":
            skipped.append({"rule_id": rule.rule_id, "name": rule.name, "reason": f"env_required:{rule.environment}"})
            continue
        # Dependencies check
        missing_deps = [d for d in (rule.depends_on_json or []) if d not in fired_names]
        if missing_deps:
            skipped.append({"rule_id": rule.rule_id, "name": rule.name, "reason": f"missing_deps:{','.join(missing_deps)}"})
            continue
        # Conflict group resolution (highest priority wins)
        if rule.conflict_group and rule.conflict_group in chosen_groups:
            skipped.append({"rule_id": rule.rule_id, "name": rule.name, "reason": f"conflict_lost:{rule.conflict_group}"})
            continue

        cond_ok = eval_condition(rule.conditions_json, facts)
        if not cond_ok:
            if rule.else_action_json:
                matched.append({
                    "rule_id": rule.rule_id,
                    "name": rule.name,
                    "version": rule.version,
                    "branch": "else",
                    "action": rule.else_action_json,
                })
            else:
                skipped.append({"rule_id": rule.rule_id, "name": rule.name, "reason": "condition_false"})
            continue

        # Exception takes strict precedence over THEN action
        if rule.exceptions_json and eval_condition(rule.exceptions_json, facts):
            skipped.append({"rule_id": rule.rule_id, "name": rule.name, "reason": "exception_matched"})
            if rule.else_action_json:
                matched.append({
                    "rule_id": rule.rule_id,
                    "name": rule.name,
                    "version": rule.version,
                    "branch": "exception_else",
                    "action": rule.else_action_json,
                })
            continue

        act_name = str((rule.then_action_json or {}).get("action") or "").strip().lower()
        if not rule.authorized or act_name in _UNAUTHORIZED_VERBS or (allowed_actions is not None and act_name and act_name not in allowed_actions):
            blocked.append({"rule_id": rule.rule_id, "name": rule.name, "action": act_name, "reason": "governance_denied"})
            continue

        fired_names.add(rule.name)
        if rule.conflict_group:
            chosen_groups.add(rule.conflict_group)
        matched.append({
            "rule_id": rule.rule_id,
            "name": rule.name,
            "version": rule.version,
            "priority": rule.priority,
            "branch": "then",
            "action": rule.then_action_json,
        })

    return {"matched": matched, "skipped": skipped, "blocked": blocked}


def list_rules(db: Session, *, cell_id: str = "default", limit: int = 50) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(EvoRule)
        .where(EvoRule.cell_id == cell_id)
        .order_by(EvoRule.priority.desc(), EvoRule.recorded_at.desc())
        .limit(max(1, min(limit, 200)))
    ).all()
    return [
        {
            "rule_id": r.rule_id,
            "name": r.name,
            "version": r.version,
            "status": r.status,
            "environment": r.environment,
            "priority": r.priority,
            "authorized": r.authorized,
            "conflict_group": r.conflict_group,
            "conditions": r.conditions_json,
            "exceptions": r.exceptions_json,
            "then_action": r.then_action_json,
            "else_action": r.else_action_json,
            "depends_on": r.depends_on_json,
            "success_count": r.success_count,
            "fail_count": r.fail_count,
            "expires_at": r.expires_at.isoformat() if r.expires_at else None,
        }
        for r in rows
    ]
