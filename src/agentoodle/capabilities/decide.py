"""Decide which capabilities a request needs: the decision model (Models page) reads the request and the whole catalog.

It picks the ones actually needed, with a confidence and a reason. If the model is unreachable or returns nothing usable, none is
chosen: an agent can still look for one while it works (capability_search).
"""
from __future__ import annotations

import json
from typing import Any

from agentoodle.capabilities.registry import BY_ID, CATALOG


async def decide_capabilities(prompt: str, db=None) -> dict[str, Any]:
    candidates = CATALOG                    # all of it: words that a request does not use must not hide what it needs
    none = {"source": "none", "capabilities": []}
    from agentoodle.llm.decider import configured_decision_model
    from agentoodle.llm.ollama import OllamaClient

    ids = [c["id"] for c in candidates]
    listing = "\n".join(f"- {c['id']}: {c['title']} — {c['summary']}" for c in candidates)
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
    except Exception as exc:  # noqa: BLE001 — model down or bad JSON
        return {**none, "reason": f"the decision model gave no answer: {str(exc)[:80]}"}
    return {"source": "model", "model": model, "capabilities": needed, "confidence": confidence,
            "reason": str(data.get("reason") or "")[:300], "candidates": ids}
