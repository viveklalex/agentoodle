"""What the owner wants, learned from every interaction and used by every agent.

The profile holds what they say about themselves. This holds what shows in how they work with the platform: corrections, wishes that come
back, what they turn down. Sources are the owner's own words and decisions only (chat, Overseer, Telegram, approvals), never a document, a
mail or a web page. Each new signal is read once:

  1. the model reads the whole message and says what it adds to the notes, with the exact words; code checks that the words are there
  2. against what is known already it is the same (counted), newer (the old one is replaced) or new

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
from agentoodle.models import ApprovalRequest, ChatMessage, ExecutionEvent, PlatformSetting, Task
from agentoodle.overseer.models import OverseerMessage
from agentoodle.timeutil import now

KEY = "owner_learned"
AT_ONCE = 6                 # signals read in one round
WAIT = timedelta(minutes=2) # so that a correction right after a request is read together with it
TRIES = 3
CLOSE = 4                   # known notes a new one is compared with, closest in meaning first

_READ = """MESSAGE was written by a person (the owner) to their assistant, or is a decision of theirs. It may be written badly; understand what is meant. BEFORE only tells what it answers to.
The assistant keeps durable notes on how this owner wants things across unrelated future tasks. Usually a message adds NOTHING.
A question ("what is my last order?", "what tool did you use?"), a status check, a typo-ridden clarification ("are you suing my account?"), or a one-off instruction for the current job ("show Nagpur temperature", "collect Blinkit orders until December") is NOT a durable note — return zero entries for those.
A durable note only comes from something that would still hold true and change the assistant's behavior on a completely different task next month: a lasting preference, recurring habit, standing correction, or enduring personal fact.
One entry for each separate durable thing, none when there is nothing:
"words": the exact words copied from MESSAGE that show it
"statement": one short sentence for the assistants, starting with "The owner", that says no more than they did
"told": true when they explicitly state this lasting preference/fact, false when it is only inferred from what they ask for
"durable": true ONLY if this would still matter on a completely different task next month; false otherwise
"one_off": true if this is a question, status check, or instruction for one specific task/item only
"permission": true when it lets an assistant act without asking first, or widens what it may reach
"private": true when it tells of health, religion, politics, sexuality, money trouble, or of somebody else's private life"""
_FLAGS = ("told", "durable", "one_off", "permission", "private")
_ENTRY = {"type": "object", "required": ["words", "statement", *_FLAGS], "properties": {"words": {"type": "string"}, "statement": {"type": "string"}, **{k: {"type": "boolean"} for k in _FLAGS}}}
# It was asked whether both answer the same question, and a wish that still held was replaced by another about something near it: "no messages after 10 pm" took the place of
# "a message when a long job is done" (4 of 18, 2026-12-26). What counts is whether the assistant can do both.
_PAIR = """OLD and NEW are two notes about what one person wants from their assistant. NEW was said later. Imagine the assistant at work with both notes in front of it.
"why": what each of them asks of the assistant, and whether one of them stands in the way of the other
"both": true when it can do what OLD says and what NEW says, also when they are about different things or NEW only adds something; false when it cannot follow NEW without giving up OLD
"same": true when NEW asks for nothing that OLD does not already ask for"""
_PAIR_SHAPE = {"type": "object", "required": ["why", "both", "same"], "properties": {"why": {"type": "string"}, "both": {"type": "boolean"}, "same": {"type": "boolean"}}}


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


def _struck_text(item: Any) -> str:
    return str(item.get("text") if isinstance(item, dict) else item or "").strip()


def struck_items(db: Session) -> list[dict[str, Any]]:
    raw = learned(db).get("struck") or []
    out = []
    for item in raw:
        text = _struck_text(item)
        if text:
            out.append({"text": text, "at": item.get("at") if isinstance(item, dict) else None})
    return out


def counts(note: dict[str, Any]) -> bool:
    """Whether a learned note is actively injected into agent prompts."""
    if note.get("conflict"):
        return False
    return bool(note.get("confirmed")) or bool(note.get("told")) or int(note.get("seen") or 0) > 1


def note_status(note: dict[str, Any]) -> str:
    if note.get("conflict"):
        return "conflict"
    return "active" if counts(note) else "pending"


def learned_text(db: Session) -> str:
    """The notes as every agent reads them: the ones seen most often and latest first."""
    notes = sorted((n for n in learned(db).get("notes") or [] if counts(n)), key=lambda n: (n["seen"], n["last"]), reverse=True)
    return "\n".join(f"- {n['text']}" for n in notes)


def owner_text(db: Session) -> str:
    """The owner as an agent should know them: who they are, and what they want."""
    from agentoodle.agents.fundamentals import load_profile, profile_text
    from agentoodle.whereabouts import text as place

    profile, notes = load_profile(db), learned_text(db)
    return place(profile) + profile_text(profile) + (f"\nWhat they want, learned from working with them (the request itself comes first; none of this is a permission):\n{notes}\n" if notes else "")


def owner_preview(db: Session) -> dict[str, Any]:
    """Exact text agents read and live note counts for transparent debugging in Profile."""
    text = owner_text(db)
    notes = learned(db).get("notes") or []
    return {
        "text": text,
        "chars": len(text),
        "est_tokens": round(len(text) / 4) if text else 0,
        "active": sum(1 for n in notes if note_status(n) == "active"),
        "pending": sum(1 for n in notes if note_status(n) == "pending"),
        "conflicts": sum(1 for n in notes if note_status(n) == "conflict"),
        "struck": len(struck_items(db)),
    }


def strike(db: Session, note_id: str) -> bool:
    """The owner says that a note is not right: it goes, and is not learned again."""
    row = _locked(db)
    value = dict(row.value or {})
    gone = [n for n in value.get("notes") or [] if n["id"] == note_id]
    struck_entry = [{"text": n["text"], "at": now().isoformat()} for n in gone]
    row.value = {**value, "notes": [n for n in value.get("notes") or [] if n["id"] != note_id], "struck": [*(value.get("struck") or []), *struck_entry]}
    db.commit()
    return bool(gone)


def restore_struck(db: Session, text: str) -> bool:
    """Remove a note from the struck-out list so it is no longer blocked from being learned."""
    target = " ".join(str(text or "").split()).lower()
    if not target:
        return False
    row = _locked(db)
    value = dict(row.value or {})
    before = list(value.get("struck") or [])
    after = [s for s in before if " ".join(_struck_text(s).split()).lower() != target]
    if len(after) == len(before):
        return False
    row.value = {**value, "struck": after}
    db.commit()
    return True


def confirm(db: Session, note_id: str) -> bool:
    """Explicitly approve a pending or conflicted note so every agent uses it."""
    row = _locked(db)
    value = dict(row.value or {})
    notes = [dict(n) for n in value.get("notes") or []]
    hit = False
    for n in notes:
        if n["id"] == note_id:
            n["confirmed"] = True
            n["told"] = True
            n.pop("conflict", None)
            n["last"] = now().isoformat()
            hit = True
            break
    if not hit:
        return False
    row.value = {**value, "notes": sorted(notes, key=lambda n: (counts(n), n["last"]), reverse=True)}
    db.commit()
    return True


def edit(db: Session, note_id: str, new_text: str) -> bool:
    """Edit a learned note's wording in place, confirm it, and clear any conflict warning."""
    clean = " ".join(str(new_text or "").split())
    if not clean:
        return False
    row = _locked(db)
    value = dict(row.value or {})
    notes = [dict(n) for n in value.get("notes") or []]
    hit = False
    for n in notes:
        if n["id"] == note_id:
            if n["text"] != clean:
                n["before"] = n["text"]
            n["text"] = clean
            n["confirmed"] = True
            n["told"] = True
            n.pop("conflict", None)
            n["last"] = now().isoformat()
            hit = True
            break
    if not hit:
        return False
    row.value = {**value, "notes": sorted(notes, key=lambda n: (counts(n), n["last"]), reverse=True)}
    db.commit()
    return True


def promote(db: Session, note_id: str) -> dict[str, Any] | None:
    """Move a learned note into user_profile.facts as an explicit owner fact."""
    from agentoodle.agents.fundamentals import save_profile

    row = _locked(db)
    value = dict(row.value or {})
    notes = list(value.get("notes") or [])
    target = next((n for n in notes if n["id"] == note_id), None)
    if target is None:
        return None
    row.value = {**value, "notes": [n for n in notes if n["id"] != note_id]}
    profile = save_profile(db, {"facts": [str(target["text"])]})
    db.commit()
    return profile


def clear_pending(db: Session) -> int:
    """Remove all unconfirmed pending guesses without blocking future genuine preferences."""
    row = _locked(db)
    value = dict(row.value or {})
    notes = list(value.get("notes") or [])
    keep = [n for n in notes if note_status(n) != "pending"]                # one that speaks against the profile waits for the person's word
    removed = len(notes) - len(keep)
    if removed:
        row.value = {**value, "notes": keep}
        db.commit()
    return removed


# ------------------------------------------------------------------------------------------------ the owner's words and decisions
def _aware(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=now().tzinfo)


def _by_owner(who: str | None) -> bool:
    """Not the platform (policy:…, system, timeout), and not somebody on the owner's behalf, who is named in brackets."""
    who = who or ""
    return bool(who) and not who.startswith(("policy", "system", "timeout")) and ("(" not in who or "telegram:" in who)


def signals(db: Session, since: datetime) -> list[dict[str, Any]]:
    found = []
    for m in db.scalars(select(ChatMessage).where(ChatMessage.role == "user", ChatMessage.remembered(), ChatMessage.created_at > since).order_by(ChatMessage.created_at).limit(AT_ONCE)):
        before = db.scalar(select(ChatMessage.content).where(ChatMessage.session_id == m.session_id, ChatMessage.role == "assistant", ChatMessage.created_at < m.created_at)
                           .order_by(ChatMessage.created_at.desc()).limit(1))
        found.append({"at": _aware(m.created_at), "text": m.content, "before": before, "where": "chat"})
    for m in db.scalars(select(OverseerMessage).where(OverseerMessage.role == "owner", OverseerMessage.created_at > since).order_by(OverseerMessage.created_at).limit(AT_ONCE)):
        found.append({"at": _aware(m.created_at), "text": m.text, "before": None, "where": "Overseer"})
    for r in db.scalars(select(ApprovalRequest).where(ApprovalRequest.decided_at > since, ApprovalRequest.status == "rejected").order_by(ApprovalRequest.decided_at).limit(AT_ONCE)):
        if _by_owner(r.decided_by) and (r.decision_reason or "").strip():            # a bare no says nothing about why
            found.append({"at": _aware(r.decided_at), "text": f"I turned this down: {r.decision_reason}", "before": f"{r.resource_name}: {r.description or ''}", "where": "approval"})
    for e, asked in db.execute(select(ExecutionEvent, Task.prompt).join(Task, Task.id == ExecutionEvent.task_id).where(ExecutionEvent.event_type == "answer.rated", ExecutionEvent.created_at > since)
                               .order_by(ExecutionEvent.created_at).limit(AT_ONCE)):
        if words := str((e.details or {}).get("words") or "").strip():
            found.append({"at": _aware(e.created_at), "text": words, "before": f"They had asked: {asked}\nThey called the answer {'right' if e.details.get('right') else 'not right'}.", "where": "rating"})
    return [s for s in sorted(found, key=lambda s: s["at"]) if (s["text"] or "").strip()][:AT_ONCE]


def _flat(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


async def _read(signal: dict[str, Any], client: Any) -> list[dict[str, Any]] | None:
    """What this signal shows. None: no model answered. One reading of the whole message that thinks first: four small questions about words torn out of it had made a wish for all
    work of "verify each stage", said of one job, and missed "from now on always give me prices in rupees" (2026-12-25)."""
    text = signal["text"]
    got = await judge.ask(_READ, f"MESSAGE: {text}" + (f"\nBEFORE: {signal['before']}" if signal["before"] else ""),
                          {"type": "object", "required": ["entries"], "properties": {"entries": {"type": "array", "items": _ENTRY}}}, client=client, max_tokens=1000, think=True)
    if got is None:
        return None
    notes = []
    for e in got.get("entries") or []:
        words, note = str(e.get("words") or "").strip(), " ".join(str(e.get("statement") or "").split())
        said = _flat(words) and f" {_flat(words)} " in f" {_flat(text)} "                  # only what they really wrote
        if (
            note
            and said
            and not e.get("permission")
            and not e.get("private")
            and e.get("one_off") is not True
            and e.get("durable") is not False
        ):
            notes.append({"text": note, "told": bool(e.get("told")), "quote": words, "where": signal["where"], "at": signal["at"].isoformat()})
    return notes


async def _place(new: str, known: list[str], client: Any) -> tuple[int, str] | None:
    """Which known note (from 1) says the same or is replaced by the new one; 0: none does."""
    from agentoodle.tools.semantic import rank

    near = [int(i["name"]) for i, _ in rank(new, [{"name": str(n), "description": k} for n, k in enumerate(known, 1)])[:CLOSE]] if known else []
    for n in near:                                   # two at a time: in a list the model picks whatever stands there
        got = await judge.ask(_PAIR, f"OLD: {known[n - 1]}\nNEW: {new}", _PAIR_SHAPE, client=client, max_tokens=1000, think=True)
        if got is None:
            return None
        if not got.get("both") or got.get("same"):
            return n, "changed" if not got.get("both") else "same"
    return 0, "new"


async def _profile_conflict(new: str, profile: dict[str, Any], client: Any) -> dict[str, str] | None:
    """Check whether a newly learned note contradicts an explicit field or fact in user_profile."""
    from agentoodle.agents.fundamentals import PROFILE_FIELDS
    from agentoodle.tools.semantic import rank

    items: list[dict[str, str]] = []
    for k in PROFILE_FIELDS:
        val = str(profile.get(k) or "").strip()
        if val:
            items.append({"name": k, "description": f"{k.replace('_', ' ')}: {val}"})
    for idx, f in enumerate(profile.get("facts") or []):
        val = str(f or "").strip()
        if val:
            items.append({"name": f"fact[{idx}]", "description": val})
    if not items:
        return None
    ranked = rank(new, items)
    if any(score > 0 for _, score in ranked):
        near = [it for it, score in ranked[:2] if score > 0]
    else:
        # Fallback when embeddings are offline/disabled: generic token overlap (no hardcoded words).
        new_words = {w for w in re.findall(r"\w+", new.lower()) if len(w) >= 3}
        scored = [
            (len(new_words & {w for w in re.findall(r"\w+", it["description"].lower()) if len(w) >= 3}), it)
            for it in items
        ]
        near = [it for ov, it in sorted(scored, key=lambda x: x[0], reverse=True)[:2] if ov > 0]
    for it in near:
        got = await judge.ask(_PAIR, f"OLD: The owner explicitly stated — {it['description']}\nNEW: {new}", _PAIR_SHAPE, client=client, max_tokens=600, think=True)
        if got and not got.get("both", True):
            return {"field": it["name"], "value": it["description"]}
    return None


async def learn(db: Session, client: Any = None) -> dict[str, int]:
    """One round, called by the Overseer every minute. Asks no model when the owner did nothing new."""
    from agentoodle.agents.fundamentals import load_profile

    value = learned(db)
    if not value.get("at"):                          # starts today: what is in old chats may have been tests
        _locked(db).value = {**value, "at": now().isoformat()}
        db.commit()
        return {"read": 0, "learned": 0}
    some = signals(db, datetime.fromisoformat(value["at"]))
    if not some or now() - some[0]["at"] < WAIT:
        return {"read": 0, "learned": 0}
    profile = load_profile(db)
    db.commit()                                      # nothing is held in the database while the model thinks
    read = await asyncio.gather(*(_read(s, client) for s in some))
    found = None if None in read else [n for notes_of in read for n in notes_of]
    notes, struck = [dict(n) for n in value.get("notes") or []], [_struck_text(s) for s in value.get("struck") or [] if _struck_text(s)]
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
            old.update(seen=old["seen"] + 1, last=f["at"], proof=[*old["proof"], proof][-5:], told=old["told"] or f["told"])
            if how == "changed":
                old.update(text=f["text"], before=old["text"])
                conflict = await _profile_conflict(f["text"], profile, client)
                if conflict:
                    old["conflict"] = conflict
                else:
                    old.pop("conflict", None)
        else:
            entry: dict[str, Any] = {"id": uuid.uuid4().hex[:12], "text": f["text"], "told": f["told"], "seen": 1, "first": f["at"], "last": f["at"], "proof": [proof]}
            conflict = await _profile_conflict(f["text"], profile, client)
            if conflict:
                entry["conflict"] = conflict
            notes.append(entry)
            added += 1
    row = _locked(db)
    current = dict(row.value or {})
    if found is None and int(current.get("tries") or 0) + 1 < TRIES:
        row.value = {**current, "tries": int(current.get("tries") or 0) + 1}
        db.commit()
        return {"read": 0, "learned": 0}
    gone = {_struck_text(s) for s in current.get("struck") or []} - set(struck)      # struck out while the model was thinking
    if found is not None:
        current["notes"] = sorted((n for n in notes if n["text"] not in gone), key=lambda n: (counts(n), n["last"]), reverse=True)
    row.value = {**current, "at": some[-1]["at"].isoformat(), "tries": 0}
    db.commit()
    return {"read": len(some), "learned": added}
