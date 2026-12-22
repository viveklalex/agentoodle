"""Find a usable Ollama at startup, on any machine.

Order: the configured OLLAMA_BASE_URL, then an Ollama already running on the host (``host.docker.internal`` from a
container), the bundled ``ollama`` container, and ``localhost``. The first one that already has OLLAMA_MODEL wins, so
an Ollama you installed yourself (Windows, macOS, Linux or a server) is reused with its models instead of downloading
them again. If none has the model, the first reachable Ollama pulls it in the background (OLLAMA_AUTO_PULL=true).
"""
from __future__ import annotations

import logging
import threading

import httpx

from agentoodle.config import get_settings

logger = logging.getLogger(__name__)
DEFAULT_CANDIDATES = ("http://host.docker.internal:11434", "http://ollama:11434", "http://localhost:11434")
pull_state: dict[str, str] = {}


def _models(url: str) -> list[str] | None:
    try:
        response = httpx.get(url.rstrip("/") + "/api/tags", timeout=2.5)
        response.raise_for_status()
        return [m.get("name", "") for m in response.json().get("models", [])]
    except (httpx.HTTPError, ValueError):
        return None


def _has(models: list[str], wanted: str) -> bool:
    wanted = wanted if ":" in wanted else wanted + ":latest"
    return wanted in models


def _pull(url: str, model: str) -> None:
    pull_state[model] = "pulling"
    logger.info("Pulling Ollama model %s into %s (first run; this can take a while)", model, url)
    try:
        with httpx.stream("POST", url.rstrip("/") + "/api/pull", json={"model": model}, timeout=None) as response:
            response.raise_for_status()
            for _ in response.iter_lines():
                pass
        pull_state[model] = "ready"
        logger.info("Ollama model %s is ready", model)
    except httpx.HTTPError as exc:
        pull_state[model] = f"failed: {exc}"
        logger.warning("Could not pull Ollama model %s: %s", model, exc)


def resolve_ollama(pull: bool | None = None) -> str | None:
    """Point the settings at the best Ollama and return its URL (None if no Ollama is reachable)."""
    settings = get_settings()
    from agentoodle.llm import registry
    registry.load(fresh=True)
    if not registry.local_default_allowed():
        return None                        # the chosen provider serves everything: do not look for or pull into Ollama
    extra = [u.strip() for u in settings.ollama_fallback_urls.split(",") if u.strip()] if settings.ollama_fallback_urls else list(DEFAULT_CANDIDATES)
    candidates = list(dict.fromkeys([settings.ollama_base_url, *extra]))
    needed = [m for m in dict.fromkeys([settings.ollama_model, settings.decision_model]) if m]
    reachable: list[tuple[str, list[str]]] = []
    for url in candidates:
        models = _models(url)
        if models is None:
            continue
        reachable.append((url, models))
        if all(_has(models, m) for m in needed):
            if url != settings.ollama_base_url:
                logger.info("Using the Ollama at %s (it already has %s)", url, ", ".join(needed))
            settings.ollama_base_url = url
            return url
    if not reachable:
        logger.warning("No Ollama reachable at %s. Install Ollama (https://ollama.com/download) or start the ollama container.",
                       ", ".join(candidates))
        return None
    url, models = reachable[0]
    settings.ollama_base_url = url
    if pull if pull is not None else settings.ollama_auto_pull:
        for model in needed:
            if not _has(models, model) and pull_state.get(model) != "pulling":
                threading.Thread(target=_pull, args=(url, model), daemon=True).start()
    return url
