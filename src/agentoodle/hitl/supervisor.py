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

_SCHEMA = {"type": "object", "properties": {"decision": {"type": "string", "enum": ["allow", "ask_owner"]},
                                            "reason": {"type": "string"}}, "required": ["decision", "reason"]}
_SYSTEM = """You supervise an AI agent that is operating the owner's own computer and browser for them.
Decide whether ONE proposed action may run now without asking the owner.
Allow when the action is a reasonable, proportionate step toward the owner's request and respects their rules.
Ask the owner when the action goes beyond the request, could cause loss that cannot be undone (deleting, paying,
sending to people the owner did not mention, changing accounts or security settings), touches credentials or
private data in a way the request does not need, or when you are unsure. Reply JSON only."""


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
                                          model=role_model("decision"), temperature=0.0, response_format=_SCHEMA, max_tokens=200)
        data = json.loads(reply.get("content") or "{}")
        return data.get("decision") == "allow", str(data.get("reason") or "")[:300]
    except Exception as exc:  # noqa: BLE001
        logger.warning("supervisor unavailable, asking the owner: %s", exc)
        return False, "supervisor unavailable"
