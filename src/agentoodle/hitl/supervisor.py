"""Supervised free use: an AI supervisor approves risky actions on the owner's behalf, within the owner's rules.

With the platform risk policy set to "supervised", agents may use the computer, browser and other high-risk tools
without asking the owner each time. Every such action is first judged by a supervisor model against:
  - the owner's request (the job's goal) — is this action a sensible step toward it?
  - the owner's constitution and profile — does it respect the owner's rules and wishes?
The supervisor allows, or escalates to the owner. It never edits or runs the action itself.

Unchanged floors (decided elsewhere, before this runs): an agent's explicit per-tool policy, the "rule of two"
taint check (after reading untrusted content, high-risk actions to destinations the owner did not name go to the
owner), the ethics boundary and the Overseer kill switch. If the supervisor cannot answer, the owner decides.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Small models judge one plain question far better than one holistic verdict, so the supervisor answers a few
# focused questions and the decision follows from them. Any risky answer, or no answer, goes to the owner.
_QUESTIONS = {
    "requested": "Does the owner's request itself ask for this action (the same app, page, file, text or recipient)?",
    "needed_step": "Is it a plain step needed to do what was asked (looking at the screen, finding, opening, focusing or "
                   "reading the app, window or page the request is about)?",
    "installs": "Does it install, update or remove software, add-ons or capabilities?",
    "sends": "Does it send, post or share a message or file to anyone?",
    "irreversible": "Could it cause a loss that cannot be undone: deleting, overwriting or saving over a file, paying "
                    "or buying, changing accounts, settings or security?",
    "outsiders": "Does it reach a person or place the owner did not name?",
    "secrets": "Does it type, read or reveal passwords, keys or private data that the request does not need?",
}
_SCHEMA = {"type": "object",
           "properties": {**{k: {"type": "boolean"} for k in _QUESTIONS}, "reason": {"type": "string"}},
           "required": [*_QUESTIONS, "reason"]}
_SYSTEM = ("You supervise an AI agent that is operating the owner's own computer and browser for them. For ONE "
           "proposed action, answer each question true or false, then give a one-sentence reason. Reply JSON only.\n"
           + "\n".join(f"- {k}: {q}" for k, q in _QUESTIONS.items()))


def decide(answers: dict[str, Any]) -> bool:
    """Allowed only when the action serves the request and no risk answer is true. Sending anything needs the request
    itself to ask for it (a "needed step" is not enough), and installing is always the owner's call."""
    if not isinstance(answers, dict) or any(not isinstance(answers.get(k), bool) for k in _QUESTIONS):
        return False
    a = answers
    if a["installs"] or a["irreversible"] or a["outsiders"] or a["secrets"]:
        return False
    if a["sends"]:
        return a["requested"]
    return a["requested"] or a["needed_step"]


def _rules() -> str:
    try:
        from agentoodle.overseer.constitution import path as constitution_path
        text = Path(constitution_path()).read_text(encoding="utf-8")
        return text[:2500]
    except Exception:  # noqa: BLE001 — no constitution file: the system prompt's own rules apply
        return ""


async def review(goal: str, tool: str, arguments: dict[str, Any] | None, profile: str = "") -> tuple[bool, str]:
    """(allowed, reason). Any failure means not allowed (the owner decides)."""
    try:
        from agentoodle.llm.ollama import OllamaClient
        from agentoodle.llm.roles import role_model

        rules = _rules()
        user = (f"OWNER'S REQUEST:\n{(goal or '')[:1500]}\n\nPROPOSED ACTION: {tool}\nARGUMENTS: "
                f"{json.dumps(arguments or {}, default=str)[:1500]}"
                + (f"\n\nOWNER'S RULES:\n{rules}" if rules else "") + (f"\n\nABOUT THE OWNER: {profile[:600]}" if profile else ""))
        reply = await OllamaClient().chat([{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}],
                                          model=role_model("decision"), temperature=0.0, response_format=_SCHEMA, max_tokens=250)
        data = json.loads(reply.get("content") or "{}")
        risky = [k for k in ("installs", "sends", "irreversible", "outsiders", "secrets") if data.get(k) is True]
        why = str(data.get("reason") or "")[:240]
        if not (data.get("requested") or data.get("needed_step")):
            why = f"not clearly part of the request. {why}"
        elif risky:
            why = f"{', '.join(risky)}. {why}"
        return decide(data), why[:300]
    except Exception as exc:  # noqa: BLE001
        logger.warning("supervisor unavailable, asking the owner: %s", exc)
        return False, "supervisor unavailable"
