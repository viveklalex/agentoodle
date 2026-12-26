"""Human-in-the-Loop + Output Evaluation settings, reusable rules, evaluations, and HITL decisions."""
from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.hitl import controller as hitl
from agentoodle.hitl.evaluation import ACTIONS, OPS, evaluate
from agentoodle.models import (Agent, AgentEvaluationRule, AgentHitlConfig, AgentOutputConfig, ApprovalHistory,
                               ApprovalRequest, EvaluationRule, OutputEvaluation)
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit
from agentoodle.tools.gateway import tool_gateway

router = APIRouter(prefix="/api/v1", tags=["human-in-the-loop"], dependencies=[Depends(require_api_key)])


def _agent(db: Session, agent_id: UUID) -> Agent:
    agent = db.get(Agent, agent_id)
    if not agent:
        raise HTTPException(404, "Agent not found")
    return agent


def _hitl_out(cfg: AgentHitlConfig | None) -> dict[str, Any]:
    if cfg is None:
        return {"configured": False, "enabled": False, "tool_policies": {}, "after_evaluation": True, "before_final": False,
                "timeout_seconds": 1800, "on_timeout": "reject", "allow_modify": True, "instructions": ""}
    return {"configured": True, "enabled": cfg.enabled, "tool_policies": cfg.tool_policies or {},
            "after_evaluation": cfg.after_evaluation, "before_final": cfg.before_final,
            "timeout_seconds": cfg.timeout_seconds, "on_timeout": cfg.on_timeout, "allow_modify": cfg.allow_modify,
            "instructions": cfg.instructions or ""}


def _output_out(db: Session, agent_id: UUID, cfg: AgentOutputConfig | None) -> dict[str, Any]:
    rules = []
    for link in db.scalars(select(AgentEvaluationRule).where(AgentEvaluationRule.agent_id == agent_id)
                           .order_by(AgentEvaluationRule.position)):
        shared = db.get(EvaluationRule, link.rule_id) if link.rule_id else None
        rules.append({"id": str(link.id), "rule_id": str(link.rule_id) if link.rule_id else None,
                      "shared_name": shared.name if shared else None, "enabled": link.enabled,
                      **(shared.definition if shared else link.definition or {})})
    if cfg is None:
        return {"configured": False, "enabled": False, "output_format": "text", "schema": {}, "schema_rule_id": None,
                "quality": {}, "on_fail": "request_approval", "min_score": 0.0, "rules": rules}
    return {"configured": True, "enabled": cfg.enabled, "output_format": cfg.output_format, "schema": cfg.inline_schema or {},
            "schema_rule_id": str(cfg.schema_rule_id) if cfg.schema_rule_id else None, "quality": cfg.quality or {},
            "on_fail": cfg.on_fail, "min_score": cfg.min_score, "rules": rules}


# ----------------------------------------------------------------------------- platform risk policy
@router.get("/hitl/risk-policy")
def get_risk_policy(db: Session = Depends(get_db)):
    catalog = [t["name"] for t in tool_gateway.catalog()]
    return {"high_risk": hitl.risk_mode(db), "modes": list(hitl.RISK_MODES), "patterns": list(hitl.HIGH_RISK_PATTERNS),
            "high_risk_tools": sorted(t for t in catalog if hitl.is_high_risk(t))[:200]}


class RiskPolicyIn(BaseModel):
    high_risk: str


@router.put("/hitl/risk-policy")
def put_risk_policy(payload: RiskPolicyIn, db: Session = Depends(get_db)):
    from agentoodle.models import PlatformSetting

    if payload.high_risk not in hitl.RISK_MODES:
        raise HTTPException(400, f"high_risk must be one of {', '.join(hitl.RISK_MODES)}")
    row = db.get(PlatformSetting, hitl.RISK_SETTING_KEY) or PlatformSetting(key=hitl.RISK_SETTING_KEY, value={})
    row.value = {"high_risk": payload.high_risk}
    db.add(row)
    record_audit(db, "platform.risk_policy", "setting", hitl.RISK_SETTING_KEY, {"high_risk": payload.high_risk}, actor_type="user")
    db.commit()
    return get_risk_policy(db)


# ----------------------------------------------------------------------------- per-agent settings
@router.get("/agents/{agent_id}/hitl")
def get_hitl(agent_id: UUID, db: Session = Depends(get_db)):
    agent = _agent(db, agent_id)
    cfg = db.scalar(select(AgentHitlConfig).where(AgentHitlConfig.agent_id == agent_id))
    tools = sorted(set(agent.allowed_tools or []) | set((agent.metadata_json or {}).get("requested_tools") or []))
    return {**_hitl_out(cfg), "agent": {"id": str(agent.id), "name": agent.name},
            "tools": [{"name": t, "sensitive": hitl.is_sensitive(t), "high_risk": hitl.is_high_risk(t),
                       "policy": hitl.effective_tool_policy(db, cfg, t)[0], "policy_source": hitl.effective_tool_policy(db, cfg, t)[1]} for t in tools],
            "catalog_sensitive": [t["name"] for t in tool_gateway.catalog() if hitl.is_sensitive(t["name"])][:120]}


@router.put("/agents/{agent_id}/hitl")
def put_hitl(agent_id: UUID, payload: dict[str, Any], db: Session = Depends(get_db)):
    _agent(db, agent_id)
    try:
        cfg = hitl.save_hitl_config(db, agent_id, payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    record_audit(db, "agent.hitl_configured", "agent", str(agent_id), {"tool_policies": cfg.tool_policies, "before_final": cfg.before_final})
    db.commit()
    return get_hitl(agent_id, db)


@router.get("/agents/{agent_id}/output-evaluation")
def get_output(agent_id: UUID, db: Session = Depends(get_db)):
    _agent(db, agent_id)
    cfg = db.scalar(select(AgentOutputConfig).where(AgentOutputConfig.agent_id == agent_id))
    return {**_output_out(db, agent_id, cfg), "ops": OPS, "actions": ACTIONS}


@router.put("/agents/{agent_id}/output-evaluation")
def put_output(agent_id: UUID, payload: dict[str, Any], db: Session = Depends(get_db)):
    _agent(db, agent_id)
    try:
        hitl.save_output_config(db, agent_id, payload)
    except (ValueError, TypeError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from None
    record_audit(db, "agent.output_evaluation_configured", "agent", str(agent_id), {"rules": len(payload.get("rules") or [])})
    db.commit()
    return get_output(agent_id, db)


class TryIn(BaseModel):
    output: str
    objective: str = ""


@router.post("/agents/{agent_id}/output-evaluation/test")
def test_output(agent_id: UUID, payload: TryIn, db: Session = Depends(get_db)):
    """Dry-run the agent's saved evaluation on a sample output (nothing is stored)."""
    _agent(db, agent_id)
    cfg = db.scalar(select(AgentOutputConfig).where(AgentOutputConfig.agent_id == agent_id))
    if cfg is None:
        raise HTTPException(400, "Save an Output Evaluation configuration first")
    return evaluate(payload.output, output_format=cfg.output_format, schema=hitl.resolve_schema(db, cfg),
                    rules=hitl.agent_rules(db, agent_id), quality=cfg.quality or {}, on_fail=cfg.on_fail,
                    min_score=cfg.min_score, objective=payload.objective)


# ----------------------------------------------------------------------------- reusable rules & schemas
class RuleIn(BaseModel):
    name: str = Field(min_length=1)
    kind: str = "business_rule"
    description: str = ""
    definition: dict[str, Any]


def _rule_out(rule: EvaluationRule, db: Session) -> dict[str, Any]:
    used_by = db.scalars(select(AgentEvaluationRule.agent_id).where(AgentEvaluationRule.rule_id == rule.id)).all()
    used_schema = db.scalars(select(AgentOutputConfig.agent_id).where(AgentOutputConfig.schema_rule_id == rule.id)).all()
    return {"id": str(rule.id), "name": rule.name, "kind": rule.kind, "description": rule.description,
            "definition": rule.definition or {}, "used_by": len(set(used_by) | set(used_schema)),
            "updated_at": rule.updated_at}


def _validate_rule(payload: RuleIn) -> None:
    if payload.kind == "schema":
        import jsonschema

        try:
            jsonschema.Draft202012Validator.check_schema(payload.definition)
        except jsonschema.SchemaError as exc:
            raise HTTPException(400, f"Invalid JSON schema: {exc.message[:300]}") from None
    elif payload.kind == "business_rule":
        if payload.definition.get("op") not in OPS:
            raise HTTPException(400, f"op must be one of {', '.join(OPS)}")
        if payload.definition.get("action", "require_approval") not in ACTIONS:
            raise HTTPException(400, f"action must be one of {', '.join(ACTIONS)}")
    else:
        raise HTTPException(400, "kind must be schema or business_rule")


@router.get("/evaluation-rules")
def list_rules(db: Session = Depends(get_db)):
    return [_rule_out(r, db) for r in db.scalars(select(EvaluationRule).order_by(EvaluationRule.kind, EvaluationRule.name))]


@router.post("/evaluation-rules", status_code=201)
def create_rule(payload: RuleIn, db: Session = Depends(get_db)):
    _validate_rule(payload)
    if db.scalar(select(EvaluationRule).where(EvaluationRule.name == payload.name.strip())):
        raise HTTPException(409, "A rule with this name already exists")
    rule = EvaluationRule(name=payload.name.strip()[:140], kind=payload.kind, description=payload.description,
                          definition=payload.definition)
    db.add(rule)
    db.commit()
    return _rule_out(rule, db)


@router.put("/evaluation-rules/{rule_id}")
def update_rule(rule_id: UUID, payload: RuleIn, db: Session = Depends(get_db)):
    rule = db.get(EvaluationRule, rule_id)
    if not rule:
        raise HTTPException(404, "Rule not found")
    _validate_rule(payload)
    rule.name, rule.kind, rule.description, rule.definition = payload.name.strip()[:140], payload.kind, payload.description, payload.definition
    db.commit()
    return _rule_out(rule, db)


@router.delete("/evaluation-rules/{rule_id}")
def delete_rule(rule_id: UUID, db: Session = Depends(get_db)):
    rule = db.get(EvaluationRule, rule_id)
    if not rule:
        raise HTTPException(404, "Rule not found")
    for cfg in db.scalars(select(AgentOutputConfig).where(AgentOutputConfig.schema_rule_id == rule_id)):
        cfg.schema_rule_id = None
    db.delete(rule)
    db.commit()
    return {"ok": True}


# ----------------------------------------------------------------------------- evaluations & HITL decisions
@router.get("/evaluations")
def list_evaluations(task_id: UUID | None = None, agent_id: UUID | None = None, limit: int = 100, db: Session = Depends(get_db)):
    stmt = select(OutputEvaluation).order_by(OutputEvaluation.created_at.desc()).limit(min(max(limit, 1), 500))
    if task_id:
        stmt = stmt.where(OutputEvaluation.task_id == task_id)
    if agent_id:
        stmt = stmt.where(OutputEvaluation.agent_id == agent_id)
    out = []
    for row in db.scalars(stmt):
        agent = db.get(Agent, row.agent_id)
        out.append({"id": str(row.id), "task_id": str(row.task_id), "agent_id": str(row.agent_id),
                    "agent_name": agent.name if agent else "Deleted agent", "node_key": row.node_key,
                    "passed": row.passed, "score": row.score, "action": row.action, "checks": row.checks,
                    "output_preview": row.output_preview[:1500],
                    "approval_request_id": str(row.approval_request_id) if row.approval_request_id else None,
                    "created_at": row.created_at})
    return out


class ModifyIn(BaseModel):
    modified: Any
    reason: str | None = None
    actor: str = "dashboard-user"


@router.post("/approvals/{request_id}/modify")
def modify(request_id: UUID, payload: ModifyIn, db: Session = Depends(get_db)):
    request = db.get(ApprovalRequest, request_id)
    if not request:
        raise HTTPException(404, "Approval request not found")
    if request.request_type not in hitl.HITL_KINDS:
        raise HTTPException(400, "Only human-in-the-loop reviews can be modified")
    modified = payload.modified
    if request.request_type == "hitl_tool" and isinstance(modified, str):
        import json

        try:
            modified = json.loads(modified)
        except json.JSONDecodeError:
            raise HTTPException(400, "Tool arguments must be a JSON object") from None
        if not isinstance(modified, dict):
            raise HTTPException(400, "Tool arguments must be a JSON object")
    try:
        hitl.decide_hitl(db, request, "modify", payload.actor, payload.reason, modified)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    db.commit()
    return {"ok": True, "id": str(request.id), "status": request.status}


@router.get("/approvals/{request_id}/history")
def approval_history(request_id: UUID, db: Session = Depends(get_db)):
    rows = db.scalars(select(ApprovalHistory).where(ApprovalHistory.request_id == request_id).order_by(ApprovalHistory.created_at))
    return [{"action": r.action, "actor": r.actor, "reason": r.reason, "payload": r.payload, "at": r.created_at} for r in rows]
