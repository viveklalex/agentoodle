"""What kind of thing something in the vault is, judged once by the model and kept in the vault (encrypted like everything else there).

The code asks here instead of looking for words: how long a fact stays true, whether a name is worth following in the news, whether a
relation says that one thing causes another. Only facts the owner lets the Overseer analyse are shown to the model. Something not judged
yet has no label, and the callers then do the careful thing: a fact counts as stable, a name is not followed, a relation is no cause.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.overseer.vault.store import MemoryEntity, MemoryMention, MemoryRelation, decrypt, state_get, state_put

KEY = "labels"
PER_PASS = 60                       # of each sort; the rest follows in the next pass
FACT = ("How long does this fact about a person stay true?", {
    "changing": "a state that will be different in some weeks or months: what they are busy with, using, planning or waiting for at the moment",
    "preference": "a liking, dislike, habit or wish; people change these over the years",
    "stable": "who or what somebody or something is, where they come from, what happened"})
NAME = ("What is this, something a person's notes mention? Its kind is given in brackets.", {
    "named": "the proper name of one particular company, organisation, product, software, project, event or place, or a specific field of business: the news can be about it",
    "person": "a human being, or a private relation such as a friend, relative or colleague",
    "ordinary": "an everyday word or thing that many people have: a meal, a report, a meeting, a time of day"})
PLACE = ("Is this a place? Its kind is given in brackets.", {
    "place": "a place on a map: a country, region, town, address, building or area", "other": "anything else"})
CAUSE = ("These words connect two things: A <words> B. What do they say?", {
    "cause": "that A brings B about, changes it, stops it or makes it possible", "other": "anything else: that A owns, is, uses, knows, likes or belongs to B"})


def kinds(db: Session, sort: str) -> dict[str, str]:
    """{id or words: kind} of everything judged so far of one sort (fact, name, place, cause)."""
    return dict((state_get(db, KEY, {}) or {}).get(sort) or {})


async def refresh(db: Session, client: Any = None) -> int:
    """Judge what has no label yet and forget the labels of what is gone. Returns how many were added."""
    from agentoodle.llm.judge import which
    from agentoodle.overseer.vault.quality import _usable_memories

    facts = {str(m.id): t for m, t in _usable_memories(db)}
    may = {str(mm.entity_id) for mm in db.scalars(select(MemoryMention)) if str(mm.memory_id) in facts}
    names = {str(e.id): f"{decrypt(db, e.name_enc) or ''} [{e.kind or 'unknown'}]" for e in db.scalars(select(MemoryEntity)) if str(e.id) in may}
    verbs = {v: v for r in db.scalars(select(MemoryRelation).where(MemoryRelation.valid_to.is_(None)))
             if str(r.src_entity) in may and str(r.dst_entity) in may and (v := str(decrypt(db, r.relation_enc) or "").strip()[:120])}
    kept, added = state_get(db, KEY, {}) or {}, 0
    for sort, (question, choices), things in (("fact", FACT, facts), ("name", NAME, names), ("place", PLACE, names), ("cause", CAUSE, verbs)):
        have = {k: v for k, v in (kept.get(sort) or {}).items() if k in things}
        todo = [k for k in things if k not in have][:PER_PASS]
        for k, kind in zip(todo, await which(question, choices, [things[k] for k in todo], client=client)):
            if kind:
                have[k] = kind
                added += 1
        kept[sort] = have
    state_put(db, KEY, kept)
    db.commit()
    return added
