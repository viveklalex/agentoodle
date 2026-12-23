"""One question before long work, when the person's choice would change the result and nothing says what they want.

A few clicks beat an hour of work in the wrong direction; a question about something the assistant can decide itself is only a delay. So the
model states what is open and how long the work is, and code asks only when both speak for it. A person
is asked at most once per request, and "Decide yourself" is always an answer.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

from agentoodle.llm.ollama import OllamaClient

logger = logging.getLogger("agentoodle.chatcaps.preferences")
DECIDE = "Decide yourself"

_OPEN = """An assistant is about to do the work in MESSAGE on its own. Judge the request before it starts. JSON:
"size": "quick" (one look-up, one action, one short text, done once), "long" (done once, but several sources, steps or files, many minutes), "ongoing" (goes on for days or weeks, or comes back again and again: watching, following, keeping someone informed, a repeated report)
"settled": what MESSAGE and EARLIER already say about how the result should be
"open_choice": the one choice that is still the person's own, that changes the result most and that no expert could make for them (which market, which budget, how deep, for whom; for ongoing work: what exactly counts as worth telling, or how often, whichever MESSAGE leaves open); "" when MESSAGE already says it or there is none
"question": the open choice as one short friendly question about the content of the work; never about where or in which form it is delivered (it comes in this chat)
"options": 2 to 4 short answers to it that really differ, most likely first"""

_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["size", "settled", "open_choice", "question", "options"], "properties": {
    "size": {"type": "string", "enum": ["quick", "long", "ongoing"]}, "settled": {"type": "string"}, "open_choice": {"type": "string"},
    "question": {"type": "string"},
    "options": {"type": "array", "maxItems": 4, "items": {"type": "string"}}}}

_SAID = """QUESTION is about to be put to a person. Have they already answered it in MESSAGE, EARLIER or PERSON? JSON
"words": the exact words copied from there that answer it, "" when there are none
"answered": "yes" when those words settle the question, "no" when it is still open"""

_REPLY = """The assistant asked QUESTION before starting some work. What is REPLY? JSON "reply_is":
"answer": it answers the question in any way, also "you choose", "any", "all of them"
"other": it asks for something else, or takes the request back"""


async def _ask(system: str, facts: dict[str, Any], schema: dict[str, Any], model: str | None, tokens: int) -> dict[str, Any]:
    try:
        r = await asyncio.wait_for(OllamaClient().chat([{"role": "system", "content": system}, {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}],
                                                       model=model, temperature=0.0, response_format=schema, max_tokens=tokens), 9)
        return json.loads(r.get("content") or "{}")
    except Exception as exc:  # noqa: BLE001 - not asking is always possible
        logger.warning("preference not judged: %s", type(exc).__name__)
        return {}


async def question(text: str, history: list[dict[str, str]], person: str, model: str | None) -> dict[str, Any] | None:
    """{"question", "options"} when it is worth asking, else None."""
    if os.environ.get("CHAT_ASK_PREFERENCES", "true").lower() in {"0", "false", "no", "off"}:
        return None
    said = {"PERSON": person[:2500], "EARLIER": [f"{h.get('role')}: {str(h.get('content') or '')[:240]}" for h in history[-4:]], "MESSAGE": text[:3000]}
    # The request is judged by itself: a profile beside it only distracts. Whether they answered it before is looked up below.
    got = await _ask(_OPEN, {**{k: v for k, v in said.items() if k != "PERSON"}, "ALREADY SETTLED": "Results are written in this chat. Delivery is not open."}, _SCHEMA, model, 320)
    options = [o for o in dict.fromkeys(" ".join(str(x).split())[:80] for x in got.get("options") or []) if o and o.lower() != DECIDE.lower()]
    asks = " ".join(str(got.get("question") or "").split())[:300]
    if got.get("size") not in ("long", "ongoing") or not str(got.get("open_choice") or "").strip() or not asks or len(options) < 2:
        return None
    known = await _ask(_SAID, {**said, "QUESTION": asks}, {"type": "object", "additionalProperties": False, "required": ["words", "answered"], "properties": {
        "words": {"type": "string"}, "answered": {"type": "string", "enum": ["yes", "no"]}}}, model, 90)
    words = " ".join(str(known.get("words") or "").lower().split()).strip(" .\"'")
    whole = " ".join(text.lower().split()).strip(" .\"'")
    if known.get("answered") == "yes" and words and len(words) < 0.8 * len(whole) and words in " ".join(json.dumps(said, ensure_ascii=False).lower().split()):
        return None                                              # they said it already, in these very words
    return {"question": asks, "options": [*options, DECIDE]}


def open_question(db, session_id) -> dict[str, Any] | None:
    """The preference question that was the last thing said in this chat."""
    from sqlalchemy import select

    from agentoodle.models import ChatMessage

    last = db.scalar(select(ChatMessage).where(ChatMessage.session_id == session_id, ChatMessage.role == "assistant").order_by(ChatMessage.created_at.desc()).limit(1))
    return (last.payload or {}).get("choose") if last is not None else None


async def answered(asked: dict[str, Any], text: str, model: str | None) -> str | None:
    """The request with the preference in it, or None when the message is about something else."""
    chosen = next((o for o in asked["options"] if o.lower() == text.strip().lower()), None)
    if chosen is None and (await _ask(_REPLY, {"QUESTION": asked["question"], "OPTIONS": asked["options"], "REPLY": text[:800]}, {
            "type": "object", "additionalProperties": False, "required": ["reply_is"], "properties": {"reply_is": {"type": "string", "enum": ["answer", "other"]}}}, model, 20)).get("reply_is") != "answer":
        return None
    said = "no preference, choose what fits best and say what you chose" if chosen == DECIDE else chosen or text.strip()
    return f"{asked['request']}\n\n{asked['question']} {said}"
