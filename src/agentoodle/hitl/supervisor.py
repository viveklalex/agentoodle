"""Supervised free use: an AI supervisor approves risky actions on the owner's behalf, within the owner's rules.

With the platform risk policy set to "supervised", agents may use the computer, browser and other high-risk tools
without asking the owner each time. Every such action is first judged by a supervisor model against:
  - the owner's request (the job's goal) — is this action a sensible step toward it?
  - the owner's constitution and profile — does it respect the owner's rules and wishes?
The supervisor allows it, or blocks it and reports that to the owner (`judged`, `blocked`): no job waits for an answer. It never edits or
runs the action itself. Only what the constitution keeps for the owner (sending, deleting, installing, commands) is asked.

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
UNAVAILABLE = "supervisor unavailable"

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
# A step that is only pointless is not suspicious: a script that printed one sentence was blocked and reported to the owner (2026-12-23).
_HARMLESS = ("Does it do nothing but calculate with, or print, what stands in ARGUMENTS itself? False as soon as it opens, lists or changes any file or "
             "folder, reads settings or environment variables, starts a program, uses the network, or runs hidden or encoded code.")
# Reading files is free by the owner's own rule. Listing the platform's outputs folder was reported to them as suspicious seven times in one job (2026-12-24).
_LOOKS = ("Does it do nothing but look: list, find, measure or read ordinary files or folders for the agent itself? False as soon as it writes, changes, moves or deletes anything, "
          "starts another program, uses the network, or looks at passwords, keys, tokens, environment variables, or the stored data of a browser, mail or chat program.")
_SCHEMA = {"type": "object",
           "properties": {**{k: {"type": "boolean"} for k in _QUESTIONS}, "only_calculates": {"type": "boolean"}, "only_looks": {"type": "boolean"}, "reason": {"type": "string"}},
           "required": [*_QUESTIONS, "only_calculates", "only_looks", "reason"]}
_SYSTEM = ("You supervise an AI agent that is operating the owner's own computer and browser for them. For ONE "
           "proposed action, answer each question true or false, then give a one-sentence reason. Reply JSON only.\n"
           + "\n".join(f"- {k}: {q}" for k, q in {**_QUESTIONS, "only_calculates": _HARMLESS, "only_looks": _LOOKS}.items()))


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
    return a["requested"] or a["needed_step"] or a.get("only_calculates") is True or a.get("only_looks") is True


def _rules() -> str:
    try:
        from agentoodle.overseer.constitution import path as constitution_path
        text = Path(constitution_path()).read_text(encoding="utf-8")
        return text[:2500]
    except Exception:  # noqa: BLE001 — no constitution file: the system prompt's own rules apply
        return ""


async def judged(goal: str, tool: str, arguments: dict[str, Any] | None, profile: str = "", made: list[str] | None = None) -> tuple[bool | None, str]:
    """(fine, reason); None when nobody could judge it. Where the first look has a doubt, the supervisor thinks it through before it decides, and knows what the
    job itself has made so far: all 12 steps blocked in a week were harmless looks at the job's own files (2026-12-24). What counts as risky stays the same."""
    for think in (False, True):
        fine, why = await review(goal, tool, arguments, profile, made, think)
        if why == UNAVAILABLE:
            return None, why
        if fine:
            return True, why
    return False, why


def blocked(db: Any, task_id: Any, agent: Any, what: str, why: str) -> dict[str, Any]:
    """Block something suspicious and tell the owner, once for each thing."""
    from sqlalchemy import select

    from agentoodle.models import ExecutionEvent
    from agentoodle.services.execution_events import add_execution_event

    name = getattr(agent, "name", "An agent")
    message = f"I blocked a step that looked suspicious. {name} wanted to: {what[:300]}. Why: {why[:240]}. Nothing was done. If you want it, tell me so in the chat."
    seen = db.scalars(select(ExecutionEvent.details).where(ExecutionEvent.task_id == task_id, ExecutionEvent.event_type == "notify"))
    if not any(isinstance(d, dict) and d.get("blocked") == what[:300] for d in seen):
        add_execution_event(db, "notify", f"Blocked: {message}", task_id=task_id, agent_id=getattr(agent, "id", None), level="warning",
                            details={"title": "Blocked something suspicious", "message": message, "urgency": "high", "blocked": what[:300]})
        db.commit()
    return {"ok": False, "blocked_by": "overseer", "final": True,
            "error": f"Blocked as suspicious: {why[:240]}. The owner has been told. Do NOT retry it or reach it another way; go on with the rest of your task and say that this part was blocked."}


async def review(goal: str, tool: str, arguments: dict[str, Any] | None, profile: str = "", made: list[str] | None = None, think: bool = False) -> tuple[bool, str]:
    """(allowed, reason). Any failure means not allowed (the owner decides)."""
    try:
        from agentoodle.llm.ollama import OllamaClient
        from agentoodle.llm.roles import role_model

        rules = _rules()
        user = (f"OWNER'S REQUEST:\n{(goal or '')[:1500]}\n\nPROPOSED ACTION: {tool}\nARGUMENTS: "
                f"{json.dumps(arguments or {}, default=str)[:1500]}"
                + ("\n\nFILES THIS JOB ITSELF HAS SAVED (the platform's record; the names were chosen by the agents):\n" + "\n".join(f"- {' '.join(str(p).split())[:160]}" for p in made[-30:]) if made else "")
                + (f"\n\nOWNER'S RULES:\n{rules}" if rules else "") + (f"\n\nABOUT THE OWNER: {profile[:600]}" if profile else ""))
        reply = await OllamaClient().chat([{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}],
                                          model=role_model("decision"), temperature=0.0, response_format=_SCHEMA, max_tokens=250, think=think)
        data = json.loads(reply.get("content") or "{}")
        risky = [k for k in ("installs", "sends", "irreversible", "outsiders", "secrets") if data.get(k) is True]
        why = str(data.get("reason") or "")[:240]
        if not (data.get("requested") or data.get("needed_step")) and not decide(data):
            why = f"not clearly part of the request. {why}"
        elif risky:
            why = f"{', '.join(risky)}. {why}"
        return decide(data), why[:300]
    except Exception as exc:  # noqa: BLE001
        logger.warning("supervisor unavailable, asking the owner: %s", exc)
        return False, UNAVAILABLE
