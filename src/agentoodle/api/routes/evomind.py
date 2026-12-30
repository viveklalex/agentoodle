"""EvoMind API routes: status, WEM assertions, CDM patches, Contradictions, Rules, Assurance, Context, Consolidation."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.evomind import assurance, cdm, consolidate, context, contradictions, fast_path, flywheel, habits, ple, rules, situation, wem
from agentoodle.evomind.contracts import BlastRadius, Scope, TaintLevel, VerifierKind
from agentoodle.evomind.storage import (
    EvoAssertion,
    EvoContradiction,
    EvoDecisionPatch,
    EvoEntity,
    EvoOutcome,
    EvoOutboxEvent,
    EvoRule,
    ensure_schema,
    has_pgvector,
    pgvector_installed,
)

router = APIRouter(prefix="/api/v1/evomind", tags=["evomind"])


class AssertFactRequest(BaseModel):
    entity_name: str
    predicate: str
    value: Any
    entity_type: str = "concept"
    scope: Scope = "owner_private"
    taint: TaintLevel = "internal"
    source_id: str = "api"
    verifier: VerifierKind = "human_approval"
    confidence: float = 0.8
    cell_id: str = "default"


class ProposePatchRequest(BaseModel):
    situation: str
    intervention: str
    scope_key: str = "scope:general"
    os_family: str = "any"
    preconditions: list[str] = []
    exclusions: list[str] = []
    blast_radius: BlastRadius = "reversible_write"
    scope: Scope = "agent_private"
    taint: TaintLevel = "internal"
    cell_id: str = "default"


class ContextQueryRequest(BaseModel):
    query: str
    scope_key: str = ""
    os_family: str = ""
    cell_id: str = "default"
    char_budget: int = 1600


class CreateRuleRequest(BaseModel):
    name: str
    conditions: dict[str, Any]
    then_action: dict[str, Any]
    else_action: dict[str, Any] | None = None
    exceptions: dict[str, Any] | None = None
    depends_on: list[str] = []
    environment: str = "any"
    priority: int = 50
    ttl_days: int = 90
    requires_validation: bool = True
    conflict_group: str = ""
    cell_id: str = "default"


class EvalRulesRequest(BaseModel):
    facts: dict[str, Any]
    environment: str = "any"
    cell_id: str = "default"


@router.get("/status")
def evomind_status(cell_id: str = "default", db: Session = Depends(get_db)):
    schema_info = ensure_schema(db.get_bind())
    pg_avail = has_pgvector(db.get_bind())
    pg_inst = pgvector_installed(db.get_bind())
    return {
        "ok": True,
        "cell_id": cell_id,
        "dialect": schema_info["dialect"],
        "pgvector_available": pg_avail,
        "pgvector_enabled": pg_inst,
        "counts": {
            "entities": int(db.scalar(select(func.count()).select_from(EvoEntity).where(EvoEntity.cell_id == cell_id)) or 0),
            "assertions_active": int(db.scalar(select(func.count()).select_from(EvoAssertion).where(EvoAssertion.cell_id == cell_id, EvoAssertion.status == "validated", EvoAssertion.valid_to.is_(None))) or 0),
            "assertions_total": int(db.scalar(select(func.count()).select_from(EvoAssertion).where(EvoAssertion.cell_id == cell_id)) or 0),
            "patches": int(db.scalar(select(func.count()).select_from(EvoDecisionPatch).where(EvoDecisionPatch.cell_id == cell_id)) or 0),
            "patches_validated": int(db.scalar(select(func.count()).select_from(EvoDecisionPatch).where(EvoDecisionPatch.cell_id == cell_id, EvoDecisionPatch.status == "validated")) or 0),
            "outcomes": int(db.scalar(select(func.count()).select_from(EvoOutcome).where(EvoOutcome.cell_id == cell_id)) or 0),
            "contradictions_open": int(db.scalar(select(func.count()).select_from(EvoContradiction).where(EvoContradiction.cell_id == cell_id, EvoContradiction.status == "unresolved")) or 0),
            "rules_active": int(db.scalar(select(func.count()).select_from(EvoRule).where(EvoRule.cell_id == cell_id, EvoRule.status == "active")) or 0),
            "rules_total": int(db.scalar(select(func.count()).select_from(EvoRule).where(EvoRule.cell_id == cell_id)) or 0),
            "outbox_pending": int(db.scalar(select(func.count()).select_from(EvoOutboxEvent).where(EvoOutboxEvent.cell_id == cell_id, EvoOutboxEvent.published.is_(False))) or 0),
        },
        "assurance_latest": assurance.latest_assurance(db, cell_id=cell_id),
    }


@router.get("/assertions")
def list_assertions(query: str = "", cell_id: str = "default", limit: int = 20, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    return {"ok": True, "assertions": wem.current_assertions(db, query=query, cell_id=cell_id, limit=min(100, limit))}


@router.post("/assertions")
def create_assertion(payload: AssertFactRequest, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    res = wem.assert_fact(db, **payload.model_dump())
    db.commit()
    return {"ok": True, **res}


@router.get("/patches")
def list_patches(situation: str = "", scope_key: str = "", os_family: str = "", cell_id: str = "default", limit: int = 20, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    return {"ok": True, "patches": cdm.find_applicable_patches(db, situation=situation, scope_key=scope_key, os_family=os_family, cell_id=cell_id, limit=min(100, limit))}


@router.post("/patches")
def create_patch(payload: ProposePatchRequest, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    patch = cdm.propose_patch(db, **payload.model_dump())
    db.commit()
    return {"ok": True, "patch_id": patch.patch_id, "status": patch.status}


@router.post("/patches/{patch_id}/evaluate")
def eval_patch(patch_id: str, cell_id: str = "default", human_approved: bool = False, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    res = ple.evaluate_and_evolve(db, patch_id=patch_id, cell_id=cell_id, human_approved=human_approved)
    db.commit()
    return res


@router.get("/contradictions")
def get_contradictions(status: str = "", cell_id: str = "default", limit: int = 50, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    return {"ok": True, "contradictions": contradictions.list_contradictions(db, cell_id=cell_id, status=status, limit=limit)}


@router.get("/rules")
def get_rules(cell_id: str = "default", limit: int = 50, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    return {"ok": True, "rules": rules.list_rules(db, cell_id=cell_id, limit=limit)}


@router.post("/rules")
def add_rule(payload: CreateRuleRequest, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    rule = rules.create_rule(db, **payload.model_dump())
    db.commit()
    return {"ok": True, "rule_id": rule.rule_id, "name": rule.name, "version": rule.version, "status": rule.status}


@router.post("/rules/{rule_id}/activate")
def promote_rule(rule_id: str, eval_passed: bool = False, human_approved: bool = False, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    res = rules.activate_rule(db, rule_id, eval_passed=eval_passed, human_approved=human_approved)
    db.commit()
    return res


@router.post("/rules/evaluate")
def eval_rules(payload: EvalRulesRequest, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    return {"ok": True, **rules.evaluate_rules(db, payload.facts, environment=payload.environment, cell_id=payload.cell_id)}


@router.get("/assurance")
def get_assurance(cell_id: str = "default", db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    return {
        "ok": True,
        "pgvector_enabled": pgvector_installed(db.get_bind()),
        "latest": assurance.latest_assurance(db, cell_id=cell_id),
        "contradictions": contradictions.list_contradictions(db, cell_id=cell_id, limit=20),
        "rules": rules.list_rules(db, cell_id=cell_id, limit=20),
    }


@router.post("/assurance/run")
def run_assurance(cell_id: str = "default", auto_suspend: bool = True, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    res = assurance.run_assurance_check(db, cell_id=cell_id, auto_suspend=auto_suspend)
    db.commit()
    return res


class SituationFrameRequest(BaseModel):
    goal: str
    step: int = 1
    receipts: list[dict[str, Any]] = []
    os_family: str = ""
    scope_key: str = ""
    active_window: str = ""
    available_tools: list[str] = []
    cell_id: str = "default"
    max_chars: int = 1400


class RegisterFastPathRequest(BaseModel):
    name: str
    intent_template: str
    steps: list[dict[str, Any]]
    os_family: str = "any"
    scope_key: str = ""
    postcondition: str = ""
    validate_immediately: bool = False
    cell_id: str = "default"


class MatchFastPathRequest(BaseModel):
    goal: str
    os_family: str = ""
    cell_id: str = "default"


class AutomateHabitRequest(BaseModel):
    habit_id: str
    name: str
    prompt: str
    cron: str = "0 9 * * *"
    timezone_name: str | None = None


class DismissHabitRequest(BaseModel):
    habit_id: str


class HabitSettingsRequest(BaseModel):
    min_days: int | None = None
    daily_nudge_minutes: int | None = None
    lookback_days: int | None = None


@router.get("/habits")
def get_habits(
    min_days: int | None = None,
    days: int | None = None,
    nudge_minutes: int | None = None,
    tz: str | None = None,
    db: Session = Depends(get_db),
):
    return habits.detect_habits(db, min_days=min_days, days=days, nudge_minutes=nudge_minutes, tz_name=tz)


@router.post("/habits/automate")
def post_automate_habit(payload: AutomateHabitRequest, db: Session = Depends(get_db)):
    res = habits.automate_habit(db, **payload.model_dump())
    db.commit()
    return res


@router.post("/habits/dismiss")
def post_dismiss_habit(payload: DismissHabitRequest, db: Session = Depends(get_db)):
    res = habits.dismiss_habit(db, payload.habit_id)
    db.commit()
    return res


@router.put("/habits/settings")
def put_habit_settings(payload: HabitSettingsRequest, db: Session = Depends(get_db)):
    res = habits.update_settings(db, **payload.model_dump())
    db.commit()
    return {"ok": True, "settings": res}


@router.get("/fastpaths")
def get_fastpaths(cell_id: str = "default", limit: int = 50, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    return {"ok": True, "fastpaths": fast_path.list_fast_paths(db, cell_id=cell_id, limit=limit)}


@router.post("/fastpaths")
def create_fastpath(payload: RegisterFastPathRequest, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    res = fast_path.register_fast_path(db, **payload.model_dump())
    db.commit()
    return res


@router.post("/fastpaths/match")
def test_match_fastpath(payload: MatchFastPathRequest, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    hit = fast_path.match_fast_path(db, goal=payload.goal, os_family=payload.os_family, cell_id=payload.cell_id)
    return {"ok": True, "matched": hit is not None, "match": hit}


@router.post("/situation")
def preview_situation_frame(payload: SituationFrameRequest, db: Session = Depends(get_db)):
    """Preview the deterministic Live Situation Frame (`PAST | NOW | NEXT`) compiled from EvoMind state."""
    ensure_schema(db.get_bind())
    frame = situation.build_situation_frame(
        goal=payload.goal,
        step=payload.step,
        receipts=payload.receipts,
        os_family=payload.os_family,
        scope_key=payload.scope_key,
        active_window=payload.active_window,
        available_tools=payload.available_tools,
        db=db,
        cell_id=payload.cell_id,
        max_chars=payload.max_chars,
    )
    return {"ok": True, "chars": len(frame), "frame": frame}


@router.post("/flywheel/cycle")
def run_flywheel_cycle(limit: int = 80, cell_id: str = "default", db: Session = Depends(get_db)):
    """Backfill real historical task outcomes & ratings into EvoMind PLE/CDM/Rules and run CIA assurance."""
    ensure_schema(db.get_bind())
    fw = flywheel.backfill_historical_outcomes(db, limit=limit, cell_id=cell_id)
    cia = assurance.run_assurance_check(db, cell_id=cell_id, auto_suspend=True)
    db.commit()
    return {"ok": True, "flywheel": fw, "assurance": cia}


@router.post("/context")
def assemble_ctx(payload: ContextQueryRequest, db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    bundle = context.assemble_context(
        db,
        query=payload.query,
        scope_key=payload.scope_key,
        os_family=payload.os_family,
        cell_id=payload.cell_id,
        char_budget=payload.char_budget,
    )
    return {"ok": True, "bundle": bundle.model_dump(), "prompt_block": bundle.to_prompt_block()}


@router.post("/consolidate")
def run_cons(cell_id: str = "default", db: Session = Depends(get_db)):
    ensure_schema(db.get_bind())
    res = consolidate.run_consolidation(db, cell_id=cell_id)
    db.commit()
    return res
