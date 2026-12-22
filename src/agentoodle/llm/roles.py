"""Which local model does which job. Each role can have its own model, so a small GPU spends its time where it matters:

- decision: routing and yes/no judgements, short and frequent           DECISION_MODEL (or the UI setting)
- plan:     designing the job and re-planning a failed step, rare        PLAN_MODEL  (worth the largest model that runs)
- critic:   checking answers against tool evidence, after every agent    CRITIC_MODEL (else DECISION_MODEL when set)
- agent:    doing the work with tools                                    OLLAMA_MODEL (or per-agent model_name)

A configured model that is not installed in Ollama falls back to OLLAMA_MODEL instead of failing the job.
"""
from __future__ import annotations

import logging
import time

from agentoodle.config import get_settings

logger = logging.getLogger("agentoodle.llm.roles")
_INSTALLED: tuple[float, set[str] | None] = (0.0, None)


def _installed() -> set[str] | None:
    """Names of installed Ollama models (cached for a minute); None when Ollama cannot be asked."""
    global _INSTALLED
    stamp, names = _INSTALLED
    if names is not None and time.monotonic() - stamp < 60:
        return names
    try:
        import httpx

        base = get_settings().ollama_base_url.rstrip("/")
        names = {m["name"] for m in httpx.get(f"{base}/api/tags", timeout=5).json().get("models", [])}
    except Exception:  # noqa: BLE001
        names = None
    _INSTALLED = (time.monotonic(), names)
    return names


def _usable(name: str | None) -> bool:
    if not name:
        return False
    from agentoodle.llm import registry
    if registry.target_for(name) is not None:     # chosen in the Model registry: its provider serves it
        return True
    names = _installed()
    if names is None:                     # cannot check: trust the configuration
        return True
    return name in names or f"{name}:latest" in names


def role_model(role: str, default: str | None = None) -> str:
    from agentoodle.llm import registry
    registry.load()
    settings = get_settings()
    base = default or settings.ollama_model
    if role == "decision":
        from agentoodle.llm.decider import configured_decision_model
        wanted = configured_decision_model()
    elif role == "plan":
        wanted = settings.plan_model or ""
    elif role == "coding":
        chosen = registry.role_target("coding")
        wanted = chosen.model if chosen is not None else ""
    elif role == "critic":
        wanted = settings.critic_model or settings.decision_model or ""
    else:
        wanted = ""
    if wanted and wanted != base and not _usable(wanted):
        logger.warning("%s model %s is not installed in Ollama; using %s", role, wanted, base)
        return base
    return wanted or base
