"""Pick the few skills that fit an agent's task: from the library, and from those the owner added or an agent wrote.

The skills are shortlisted by MEANING (local embedding model) and the model picks the ones that would actually help, with a reason.
Nothing is matched by words: without an embedding model no playbook is attached, because a wrong one misleads the agent.
"""
from __future__ import annotations

import json
from functools import lru_cache

from agentoodle.skills_library.load import library


def _card(skill: dict) -> str:
    return f"{skill.get('title') or skill.get('name')}: {skill.get('description') or ''}"


@lru_cache(maxsize=4)
def _vectors(model_name: str | None) -> dict[str, list[float]] | None:
    from agentoodle.llm import embeddings
    lib = library()
    names = sorted(lib)
    out: dict[str, list[float]] = {}
    for i in range(0, len(names), 64):
        batch = names[i:i + 64]
        vecs = embeddings.embed_many([_card(lib[n]) for n in batch])
        if vecs is None:
            return None
        out.update(zip(batch, vecs))
    return out


def added() -> dict[str, dict]:
    """The skills that are not the library's: the platform's first ones, the owner's own and those agents wrote. (What the platform learned from its jobs reaches agents as lessons.)"""
    from sqlalchemy import select

    from agentoodle.db import SessionLocal
    from agentoodle.models import Skill
    from agentoodle.skills_library.load import CREATED_BY
    try:
        with SessionLocal() as db:
            return {s.name: {"name": s.name, "title": s.title, "description": s.description, "body": s.instructions}
                    for s in db.scalars(select(Skill).where(Skill.created_by != CREATED_BY, Skill.source != "learned"))}
    except Exception:  # noqa: BLE001 — the library alone is still there
        return {}


@lru_cache(maxsize=2000)
def _vector(model_name: str | None, card: str) -> tuple[float, ...] | None:
    from agentoodle.llm import embeddings
    got = embeddings.embed_many([card])
    return tuple(got[0]) if got else None


def read(text: str, k: int = 2) -> list[dict]:
    """The k skills closest in meaning, with their instructions."""
    every = {**library(), **added()}
    return [{"name": n, "when_to_use": every[n].get("description") or "", "instructions": str(every[n].get("body") or "")} for n in shortlist(text, k) or [] if n in every]


def named(name: str) -> dict | None:
    """The skill of this name, as `read` gives it."""
    from agentoodle.plugins.written import _name

    every = {**library(), **added()}
    n = name if name in every else _name(name)
    return {"name": n, "when_to_use": every[n].get("description") or "", "instructions": str(every[n].get("body") or "")} if n in every else None


def shortlist(text: str, k: int = 10) -> list[str] | None:
    """The k skills closest in meaning to the task, or None when no embedding model is available."""
    from agentoodle.llm import embeddings
    vectors = _vectors(embeddings.model())
    if vectors:
        own = {n: _vector(embeddings.model(), _card(s)) for n, s in added().items()}
        vectors = {**vectors, **{n: v for n, v in own.items() if v}}
    query = embeddings.embed_many([text[:2000]]) if vectors else None
    if not vectors or not query:
        return None
    ranked = sorted(vectors, key=lambda n: -embeddings.cosine(query[0], vectors[n]))
    return ranked[:k]


async def choose(chat, text: str, k: int = 3) -> tuple[list[str], str]:
    """(skills, how they were chosen). chat(messages, schema) -> dict with "content"."""
    import asyncio
    cands = await asyncio.to_thread(shortlist, text)
    if not cands:
        return [], "none: no embedding model to compare meanings with"
    lib = {**library(), **await asyncio.to_thread(added)}
    cands = [n for n in cands if n in lib]
    menu = "\n".join(f"- {n}: {_card(lib[n])}" for n in cands)
    schema = {"type": "object", "properties": {"skills": {"type": "array", "items": {"type": "string", "enum": cands}},
                                               "reason": {"type": "string"}}, "required": ["skills", "reason"]}
    try:
        r = await chat([{"role": "system", "content": f"Choose at most {k} skills (playbooks) that would really help an "
                                                      "agent do this task well. Choose none if none fits — a wrong "
                                                      "playbook misleads the agent. Reply JSON {\"skills\": [names], "
                                                      "\"reason\": \"...\"}.\nSkills:\n" + menu},
                        {"role": "user", "content": text}], schema)
        data = json.loads(r.get("content") or "{}")
        chosen = [n for n in dict.fromkeys(data.get("skills") or []) if n in cands][:k]
        return chosen, "model: " + str(data.get("reason") or "")[:200]
    except Exception:  # noqa: BLE001
        return cands[:1], "closest in meaning (the model gave no answer)"
