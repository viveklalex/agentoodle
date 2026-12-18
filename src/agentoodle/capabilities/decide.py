"""Decide which capabilities a request needs: a fast keyword shortlist, then the decision model chooses.

Keywords only shortlist candidates (cheap, no model call); the configured decision model (Models page) reads the
request and picks the ones actually needed, with a confidence and a reason. If the model is unreachable or returns
nothing usable, the keyword ranking is used, so this never blocks a job.
"""
from __future__ import annotations

import json
from typing import Any

from agentoodle.capabilities.registry import BY_ID, CATALOG, resolve, score


def shortlist(prompt: str, limit: int = 15) -> list[dict[str, Any]]:
    ranked = sorted(((score(c, prompt), c) for c in CATALOG), key=lambda x: -x[0])
    return [c for s, c in ranked if s > 0.3][:limit]


async def decide_capabilities(prompt: str, db=None) -> dict[str, Any]:
    candidates = shortlist(prompt)
    fallback = {"source": "keywords", "capabilities": [c["id"] for c in resolve(prompt)], "reason": "keyword match"}
    if not candidates:
        return {**fallback, "capabilities": []}
    from agentoodle.llm.decider import configured_decision_model
    from agentoodle.llm.ollama import OllamaClient

    ids = [c["id"] for c in candidates]
    listing = "\n".join(f"- {c['id']}: {c['title']} — {c['summary']} (for: {', '.join(c['capabilities'][:6])})" for c in candidates)
    schema = {"type": "object", "properties": {
        "needed": {"type": "array", "items": {"type": "string", "enum": ids}},
        "confidence": {"type": "number"}, "reason": {"type": "string"}}, "required": ["needed", "confidence"]}
    system = ("You choose which tools a request needs. Pick ONLY tools the request clearly requires to be done; pick none for "
              "plain questions, chat, or things a language model can do by itself (writing, summarizing, translating, "
              "explaining). Prefer the simplest tool: base tools before large specialist apps. Candidates:\n" + listing)
    model = configured_decision_model(db)
    try:
        response = await OllamaClient().chat([{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                                              model=model, temperature=0.0, response_format=schema, max_tokens=300)
        data = json.loads(response.get("content") or "{}")
        needed = [i for i in dict.fromkeys(data.get("needed") or []) if i in BY_ID][:6]
        confidence = float(data.get("confidence") or 0)
        if confidence > 1:  # small models sometimes answer on a 0-10 or 0-100 scale
            confidence = confidence / (10 if confidence <= 10 else 100)
        confidence = max(0.0, min(confidence, 1.0))
    except Exception as exc:  # noqa: BLE001 — model down or bad JSON: keywords decide
        return {**fallback, "reason": f"keyword match (decision model unavailable: {str(exc)[:80]})"}
    if confidence < 0.4 and fallback["capabilities"]:
        return {**fallback, "reason": f"keyword match (decision model unsure, {confidence:.0%})"}
    return {"source": "model", "model": model, "capabilities": needed, "confidence": confidence,
            "reason": str(data.get("reason") or "")[:300], "candidates": ids}
