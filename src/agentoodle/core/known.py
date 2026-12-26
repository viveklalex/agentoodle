"""First steps the agent knows by heart.

"Open Google in Edge" was thought about from the beginning each time it was said, for six to thirty seconds, and each time the first step was the same (2026-12-26). So the first step of
a request that went well is kept, if the model says, when nobody waits any more, that it would be right whenever these words are said again. Said again, it is done at once, and the model
goes on from what it brought. In other words, the model is asked in half a second whether it is the same request, while the work begins the ordinary way; whichever is first counts.

Nothing here is written by hand: what is known comes from the agent's own work and from its own judgement. Every step still passes the gate like any other. One that fails is forgotten.
"""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

from sqlalchemy import delete, select

from agentoodle.db import SessionLocal
from agentoodle.models import KnownStep
from agentoodle.timeutil import now

logger = logging.getLogger(__name__)
NEAR = 5                     # so many of the closest are laid before the model at once
_YES = {"type": "object", "properties": {"always": {"type": "boolean"}, "reason": {"type": "string"}}, "required": ["always", "reason"]}
_WHICH = {"type": "object", "properties": {"closest": {"type": "integer"}, "its_step": {"type": "string"}, "wanted_now": {"type": "string"}, "same": {"type": "boolean"}}, "required": ["closest", "its_step", "wanted_now", "same"]}
ALWAYS = """A person asked their assistant for something, and FIRST STEP is what the assistant did first. Would exactly this step, with exactly these arguments, be the right first step whenever the person says these very words again: on another day, in a new conversation, with other files and windows there?
It would not if an argument holds something that was only so this time (a date or a time, a number of a window, a page or a mail that was looked up, a text written for this one occasion), if the words mean something only in the conversation they stood in ("open it", "yes"), or if doing it once more could cost, lose, send or change something the person would then have twice. Answer in JSON."""
# Asked only for the number, 6 of 20 alike requests were taken for the same: "Open Calculator" opened Notepad, and 18 percent of 2,540 was worked out with 2,450. Saying first what each is about: none (2026-12-26).
SAME = """A person asks their assistant for something. KNOWN are earlier requests with the first step the assistant took each time.
"closest": the number of the one that comes closest to the request NOW. "its_step": what exactly its first step does, with every name, number, place and address in its arguments, in a few words. "wanted_now": what exactly the person wants now, with every name, number and place they say, in a few words. "same": true only when its first step, just as it stands, is what has to be done first now. Slips of the pen and other words for the same do not matter. One other program, browser, file, folder, number, day or person, one thing more or less, another action, or a doubt: false. Answer in JSON."""


def _key(words: str) -> str:
    return hashlib.sha256(" ".join(words.casefold().split()).encode()).hexdigest()


def by_heart(words: str) -> dict[str, Any] | None:
    """The step for exactly these words."""
    with SessionLocal() as db:
        row = db.scalar(select(KnownStep).where(KnownStep.key == _key(words)))
        return {"id": str(row.id), "calls": row.calls} if row else None


def _near(words: str) -> list[dict[str, Any]]:
    from agentoodle.tools import semantic

    with SessionLocal() as db:
        rows = [{"id": str(r.id), "name": "", "description": r.words, "calls": r.calls} for r in db.scalars(select(KnownStep).order_by(KnownStep.used_at.desc()))]
    out: list[dict[str, Any]] = []
    for row, _ in semantic.rank(words, rows):                  # the same step under several names is one
        if all(row["calls"] != o["calls"] for o in out):
            out.append(row)
    return out[:NEAR]


def calls() -> list[dict[str, Any]]:
    """The calls of all known steps."""
    with SessionLocal() as db:
        return [c.get("function") or {} for step in db.scalars(select(KnownStep.calls)) for c in step]


async def meant(client: Any, model: str, words: str) -> dict[str, Any] | None:
    """The step for a request that says the same in other words. The model decides; what is only alike ("close" for "open") is not the same."""
    from agentoodle.turns import off_loop

    near = await off_loop(_near, words)
    if not near:
        return None
    told = "\n".join(f"{n}. {json.dumps({'request': r['description'], 'first step': [c.get('function') for c in r['calls']]}, ensure_ascii=False)}" for n, r in enumerate(near, 1))
    reply = await client.chat(messages=[{"role": "system", "content": SAME}, {"role": "user", "content": f"KNOWN:\n{told}\n\nNOW:\n{words}"}], model=model, temperature=0.0, response_format=_WHICH, think=False)
    said = json.loads(reply.get("content") or "{}")
    number = said.get("closest")
    return near[number - 1] if said.get("same") is True and isinstance(number, int) and 0 < number <= len(near) else None


def used(step: dict[str, Any], ok: bool) -> None:
    """One that did not work is forgotten: the next time it is thought about again."""
    from uuid import UUID

    with SessionLocal() as db:
        row = db.get(KnownStep, UUID(step["id"]))
        if row is None:
            return
        if ok:
            row.used, row.used_at = row.used + 1, now()
        else:
            db.execute(delete(KnownStep).where(KnownStep.id == row.id))
        db.commit()


def _write(words: str, calls: list[dict[str, Any]], why: str) -> None:
    with SessionLocal() as db:
        if db.scalar(select(KnownStep.id).where(KnownStep.key == _key(words))) is None:
            db.add(KnownStep(key=_key(words), words=words, calls=calls, why=why))
            db.commit()


async def learn(client: Any, model: str, words: str, calls: list[dict[str, Any]]) -> bool:
    """Keep the first step of a request that went well, if it is right whenever these words are said."""
    from agentoodle.turns import off_loop

    if not calls or await off_loop(by_heart, words):
        return False
    calls = [{"function": {"name": (c.get("function") or {}).get("name"), "arguments": _plain((c.get("function") or {}).get("arguments"))}} for c in calls]
    reply = await client.chat(messages=[{"role": "system", "content": ALWAYS}, {"role": "user", "content": f"THE PERSON SAID:\n{words}\n\nFIRST STEP:\n{json.dumps([c['function'] for c in calls], ensure_ascii=False)}"}],
                              model=model, temperature=0.0, response_format=_YES, think=True)
    said = json.loads(reply.get("content") or "{}")
    if said.get("always") is not True:
        return False
    await off_loop(_write, words, calls, str(said.get("reason") or ""))
    return True


def _plain(arguments: Any) -> Any:
    if isinstance(arguments, str):
        try:
            return json.loads(arguments or "{}")
        except ValueError:
            return arguments
    return arguments or {}
