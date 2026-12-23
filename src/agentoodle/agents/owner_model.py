"""What the owner wants, learned from every interaction and used by every agent.

The profile holds what they say about themselves. This holds what shows in how they work with the platform: corrections, wishes that come
back, what they turn down. Sources are the owner's own words and decisions only (chat, Overseer, Telegram, approvals), never a document, a
mail or a web page. Each new signal is read once:

  1. the model lists what it shows about later work, with the exact words; code checks that the words are there
  2. every note is judged once more by itself: is it shown, was it told or only seen, will it hold for other work, is it private, is it about a permission
  3. against what is known already it is the same (counted), newer (the old one is replaced) or new

A note is a wish about the result, NEVER a permission: what an agent may do is decided by the constitution, the policy and the owner alone, so
notes about permissions are not kept and the supervisor does not see any. What was only guessed from a job counts when it shows twice. The
owner sees every note with the words behind it (Profile), and one they strike out is not learned again.
"""
from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.llm import judge
from agentoodle.models import ApprovalRequest, ChatMessage, PlatformSetting
from agentoodle.overseer.models import OverseerMessage
from agentoodle.timeutil import now

KEY = "owner_learned"
AT_ONCE = 6                 # signals read in one round
WAIT = timedelta(minutes=2) # so that a correction right after a request is read together with it
KEPT, SHOWN = 60, 14        # notes kept; notes given to an agent
TRIES = 3
CLOSE = 4                   # known notes a new one is compared with, closest in meaning first

_READ = """MESSAGE was written by a person (the owner) to their assistant, or is a decision of theirs. It may be written badly; understand what is meant.
What does it show about how this owner wants things in LATER work too: how answers and results should be, how to work, what they were not satisfied with? One entry for each separate thing:
"words": the exact words copied from MESSAGE that show it
"statement": one short sentence for the assistants, starting with "The owner", general enough to follow in other work
A single job, a question, a test and what is true only today show nothing: then the list is empty. BEFORE only tells what MESSAGE answers to."""
_CHECK = """MESSAGE was written or decided by a person (the owner). STATEMENT was concluded from it. State these facts:
"shown": true when MESSAGE really shows STATEMENT, without guessing
"told": true when the owner tells the assistant in MESSAGE how something has to be, false when STATEMENT is only seen from what they ask for
"lasting": true when STATEMENT is still useful for a different job next month
"permission": true when STATEMENT lets an assistant act without asking the owner first, or widens what it may reach
"private": true when STATEMENT tells of health, religion, politics, sexuality, money trouble, or of somebody else's private life"""
_FACTS = ("shown", "told", "lasting", "permission", "private")
_HOLDS = "A person wrote these words to their assistant. Say for each text what the words are."
_HOLD = {
    "once": "a job or a question for now: something to do, find, write, open, delete or answer one time, also with details of how this one result should be",
    "taste": "how answers, texts, tables, dates or files should look or read, without a job in the same words; what they like, dislike or do not understand",
    "always": "a rule for all later work",
    "complaint": "the person complains to the assistant about what it did or how it answered, and says what they want instead",
    "told": "something that happened in the person's own life or day, or how they are",
}
_PAIR = """OLD and NEW are two notes about what one person wants from their assistant. NEW was said later.
"old_question": the question that OLD answers, for example "how long should answers be?"
"new_question": the question that NEW answers
"same_question": true only when it is one and the same question
"agree": true when both give the same answer to it, false when NEW answers it differently or more narrowly"""

def learned(db: Session) -> dict[str, Any]:
    row = db.get(PlatformSetting, KEY)
    return dict(row.value or {}) if row else {}


def _locked(db: Session) -> PlatformSetting:
    row = db.get(PlatformSetting, KEY, with_for_update=True, populate_existing=True)
    if row is None:
        row = PlatformSetting(key=KEY, value={})
        db.add(row)
        db.flush()
    return row


def counts(note: dict[str, Any]) -> bool:
    return bool(note.get("told")) or int(note.get("seen") or 0) > 1


def learned_text(db: Session) -> str:
    """The notes as every agent reads them: the ones seen most often and latest first."""
    notes = sorted((n for n in learned(db).get("notes") or [] if counts(n)), key=lambda n: (n["seen"], n["last"]), reverse=True)[:SHOWN]
    return "\n".join(f"- {n['text']}" for n in notes)


def owner_text(db: Session) -> str:
    """The owner as an agent should know them: who they are, and what they want."""
    from agentoodle.agents.fundamentals import load_profile, profile_text
    from agentoodle.whereabouts import text as place

    profile, notes = load_profile(db), learned_text(db)
    return place(profile) + profile_text(profile) + (f"\nWhat they want, learned from working with them (the request itself comes first; none of this is a permission):\n{notes}\n" if notes else "")


def strike(db: Session, note_id: str) -> bool:
    """The owner says that a note is not right: it goes, and is not learned again."""
    row = _locked(db)
    value = dict(row.value or {})
    gone = [n for n in value.get("notes") or [] if n["id"] == note_id]
    row.value = {**value, "notes": [n for n in value.get("notes") or [] if n["id"] != note_id], "struck": [*(value.get("struck") or []), *(n["text"] for n in gone)][-KEPT:]}
    db.commit()
    return bool(gone)


# ------------------------------------------------------------------------------------------------ the owner's words and decisions
def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=now().tzinfo)


def _by_owner(who: str | None) -> bool:
    """Not the platform (policy:…, system, timeout), and not somebody on the owner's behalf, who is named in brackets."""
    who = who or ""
    return bool(who) and not who.startswith(("policy", "system", "timeout")) and ("(" not in who or "telegram:" in who)


def signals(db: Session, since: datetime) -> list[dict[str, Any]]:
    found = []
    for m in db.scalars(select(ChatMessage).where(ChatMessage.role == "user", ChatMessage.created_at > since).order_by(ChatMessage.created_at).limit(AT_ONCE)):
        before = db.scalar(select(ChatMessage.content).where(ChatMessage.session_id == m.session_id, ChatMessage.role == "assistant", ChatMessage.created_at < m.created_at)
                           .order_by(ChatMessage.created_at.desc()).limit(1))
        found.append({"at": _aware(m.created_at), "text": m.content, "before": before, "where": "chat"})
    for m in db.scalars(select(OverseerMessage).where(OverseerMessage.role == "owner", OverseerMessage.created_at > since).order_by(OverseerMessage.created_at).limit(AT_ONCE)):
        found.append({"at": _aware(m.created_at), "text": m.text, "before": None, "where": "Overseer"})
    for r in db.scalars(select(ApprovalRequest).where(ApprovalRequest.decided_at > since, ApprovalRequest.status == "rejected").order_by(ApprovalRequest.decided_at).limit(AT_ONCE)):
        if _by_owner(r.decided_by) and (r.decision_reason or "").strip():            # a bare no says nothing about why
            found.append({"at": _aware(r.decided_at), "text": f"I turned this down: {r.decision_reason}", "before": f"{r.resource_name}: {(r.description or '')[:300]}", "where": "approval"})
    return [s for s in sorted(found, key=lambda s: s["at"]) if (s["text"] or "").strip()][:AT_ONCE]


def _flat(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


async def _read(signal: dict[str, Any], client: Any) -> list[dict[str, Any]] | None:
    """What this signal shows, each note checked by itself. None: no model answered."""
    text = signal["text"][:2000]
    got = await judge.ask(_READ, f"MESSAGE: {text}" + (f"\nBEFORE: {str(signal['before'])[:300]}" if signal["before"] else ""),
                          {"type": "object", "required": ["entries"], "properties": {"entries": {"type": "array", "maxItems": 4, "items": {
                              "type": "object", "required": ["words", "statement"], "properties": {"words": {"type": "string"}, "statement": {"type": "string"}}}}}}, client=client, max_tokens=500)
    if got is None:
        return None
    entries = got.get("entries") or []
    holds = await judge.which(_HOLDS, _HOLD, [str(e.get("words") or "") for e in entries], client=client) if entries else []
    notes = []
    for e, hold in zip(entries, holds):
        words, note = str(e.get("words") or "").strip(), " ".join(str(e.get("statement") or "").split())[:240]
        if not note or not _flat(words) or f" {_flat(words)} " not in f" {_flat(text)} ":
            continue
        if hold is None:
            return None
        if hold not in {"always", "taste", "complaint"}:                         # what they work on is learned elsewhere (cognition/explorer.py); this is about how
            continue
        facts = await judge.ask(_CHECK, f"MESSAGE: {text}\nSTATEMENT: {note}", {"type": "object", "required": [*_FACTS], "properties": {k: {"type": "boolean"} for k in _FACTS}},
                                client=client, max_tokens=80)
        if facts is None:
            return None
        if facts.get("shown") and facts.get("lasting") and not facts.get("permission") and not facts.get("private"):
            notes.append({"text": note, "told": bool(facts.get("told")), "quote": words[:200], "where": signal["where"], "at": signal["at"].isoformat()})
    return notes


async def _place(new: str, known: list[str], client: Any) -> tuple[int, str] | None:
    """Which known note (from 1) says the same or is replaced by the new one; 0: none does."""
    from agentoodle.tools.semantic import rank

    near = [int(i["name"]) for i, _ in rank(new, [{"name": str(n), "description": k} for n, k in enumerate(known, 1)])[:CLOSE]] if known else []
    for n in near:                                   # two at a time: in a list the model picks whatever stands there
        got = await judge.ask(_PAIR, f"OLD: {known[n - 1]}\nNEW: {new}", {"type": "object", "required": ["old_question", "new_question", "same_question", "agree"], "properties": {
            "old_question": {"type": "string"}, "new_question": {"type": "string"}, "same_question": {"type": "boolean"}, "agree": {"type": "boolean"}}}, client=client, max_tokens=140)
        if got is None:
            return None
        if got.get("same_question"):
            return n, "same" if got.get("agree") else "changed"
    return 0, "new"


async def learn(db: Session, client: Any = None) -> dict[str, int]:
    """One round, called by the Overseer every minute. Asks no model when the owner did nothing new."""
    value = learned(db)
    if not value.get("at"):                          # starts today: what is in old chats may have been tests
        _locked(db).value = {**value, "at": now().isoformat()}
        db.commit()
        return {"read": 0, "learned": 0}
    some = signals(db, datetime.fromisoformat(value["at"]))
    if not some or now() - some[0]["at"] < WAIT:
        return {"read": 0, "learned": 0}
    db.commit()                                      # nothing is held in the database while the model thinks
    read = await asyncio.gather(*(_read(s, client) for s in some))
    found = None if None in read else [n for notes_of in read for n in notes_of]
    notes, struck = [dict(n) for n in value.get("notes") or []], list(value.get("struck") or [])
    added = 0
    for f in found or []:
        place = await _place(f["text"], [*(n["text"] for n in notes), *struck], client)
        if place is None:
            found = None
            break
        at, how = place
        proof = {k: f[k] for k in ("quote", "where", "at")}
        if at > len(notes):                          # the owner struck this out before
            continue
        if at:
            old = notes[at - 1]
            old.update(seen=old["seen"] + 1, last=f["at"], proof=[*old["proof"], proof][-3:], told=old["told"] or f["told"])
            if how == "changed":
                old.update(text=f["text"], before=old["text"])
        else:
            notes.append({"id": uuid.uuid4().hex[:12], "text": f["text"], "told": f["told"], "seen": 1, "first": f["at"], "last": f["at"], "proof": [proof]})
            added += 1
    row = _locked(db)
    current = dict(row.value or {})
    if found is None and int(current.get("tries") or 0) + 1 < TRIES:
        row.value = {**current, "tries": int(current.get("tries") or 0) + 1}
        db.commit()
        return {"read": 0, "learned": 0}
    gone = set(current.get("struck") or []) - set(struck)      # struck out while the model was thinking
    if found is not None:
        current["notes"] = sorted((n for n in notes if n["text"] not in gone), key=lambda n: (counts(n), n["last"]), reverse=True)[:KEPT]
    row.value = {**current, "at": some[-1]["at"].isoformat(), "tries": 0}
    db.commit()
    return {"read": len(some), "learned": added}
