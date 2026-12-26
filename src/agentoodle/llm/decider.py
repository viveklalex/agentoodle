"""Which model makes the small decisions of the platform."""
from __future__ import annotations

from agentoodle.config import get_settings


def configured_decision_model(db=None) -> str:
    from agentoodle.llm import registry
    settings = get_settings()
    chosen = registry.role_target("decision")
    if chosen is not None:                 # the Model registry's choice wins over the older single setting
        return chosen.model
    if db is not None:
        try:
            from agentoodle.models import PlatformSetting

            row = db.get(PlatformSetting, "decision_model")
            if row and (row.value or {}).get("model"):
                return str(row.value["model"])
        except Exception:
            pass
    return settings.decision_model or settings.ollama_model
