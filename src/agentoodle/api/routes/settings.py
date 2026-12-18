"""Runtime settings: model selection (main model is .env; decision model can be switched live)."""
from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from agentoodle.config import get_settings
from agentoodle.db import get_db
from agentoodle.llm.decider import configured_decision_model, decide_intent
from agentoodle.models import PlatformSetting
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/settings", tags=["settings"], dependencies=[Depends(require_api_key)])


class DecisionModelUpdate(BaseModel):
    model: str | None = None  # empty/None = fall back to DECISION_MODEL / OLLAMA_MODEL


class DecisionTest(BaseModel):
    prompt: str


async def _installed_models() -> list[dict]:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            data = (await client.get(f"{get_settings().ollama_api_base}/tags")).json()
        return [{"name": m.get("name"), "size_gb": round((m.get("size") or 0) / 2**30, 2),
                 "family": (m.get("details") or {}).get("family"), "parameters": (m.get("details") or {}).get("parameter_size")}
                for m in data.get("models", [])]
    except Exception:
        return []


@router.get("/models")
async def models(db: Session = Depends(get_db)):
    settings = get_settings()
    row = db.get(PlatformSetting, "decision_model")
    return {"main_model": settings.ollama_model, "decision_model": configured_decision_model(db),
            "decision_model_source": "ui" if row and (row.value or {}).get("model") else ("env" if settings.decision_model else "main_model"),
            "installed": await _installed_models()}


@router.put("/decision-model")
async def set_decision_model(payload: DecisionModelUpdate, db: Session = Depends(get_db)):
    model = (payload.model or "").strip()
    if model:
        names = {m["name"] for m in await _installed_models()}
        if names and model not in names:
            raise HTTPException(400, f"'{model}' is not pulled in Ollama. Run: ollama pull {model}")
    row = db.get(PlatformSetting, "decision_model")
    if row is None:
        row = PlatformSetting(key="decision_model", value={})
        db.add(row)
    row.value = {"model": model}
    record_audit(db, "settings.decision_model", "platform_setting", "decision_model", {"model": model or None}, actor_type="user")
    db.commit()
    return {"decision_model": configured_decision_model(db)}


@router.post("/decision-model/test")
async def test_decision(payload: DecisionTest, db: Session = Depends(get_db)):
    from agentoodle.api.routes.chat import _TASK_WORDS, _is_automation_request, _is_board_request

    hints = {"board": _is_board_request(payload.prompt), "schedule": _is_automation_request(payload.prompt),
             "task_words": bool(_TASK_WORDS.search(payload.prompt))}
    decision = await decide_intent(payload.prompt, [], "test", hints, db=db)
    return decision.as_dict()
