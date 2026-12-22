"""Pick the few library skills that fit an agent's task.

choose(): the skills are shortlisted by MEANING (local embedding model) and the model picks the ones that would
actually help, with a reason. pick() — trigger words + tool fit — is only the fallback when no embedding or chat
model is available.
"""
from __future__ import annotations

import re
from typing import Iterable

from agentoodle.skills_library.load import library


def _short(tool: str) -> str:
    return str(tool).split("__")[-1]


def score(skill: dict, text: str, tools: set[str]) -> int:
    hits = 0
    for trig in skill.get("triggers") or []:
        t = trig.lower().strip()
        if t and t in text and re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?:s|es)?(?![a-z0-9])", text):
            hits += 4 if " " in t else 3
            if t.replace(" ", "-") in str(skill.get("name") or ""):     # names the skill itself (notion → notion-desktop)
                hits += 3
    if not hits:
        return 0
    fit = len({_short(t) for t in skill.get("preferred_tools") or []} & tools)
    return hits + min(fit, 3)


def pick(text: str, requested_tools: Iterable[str] = (), k: int = 3) -> list[str]:
    text = re.sub(r"\b\w+__\w+\b", " ", (text or "").lower())     # tool names (mcp__cua__x) are not task words
    tools = {_short(t) for t in requested_tools}
    ranked = sorted(((score(s, text, tools), name) for name, s in library().items()), key=lambda x: (-x[0], x[1]))
    top = ranked[0][0] if ranked else 0
    return [name for sc, name in ranked if sc > 0 and (sc * 2 >= top or sc >= 6)][:k]     # drop weak one-word side matches


# ---------------------------------------------------------------- meaning-based choice (the normal path)
import json  # noqa: E402
from functools import lru_cache  # noqa: E402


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


def shortlist(text: str, k: int = 10) -> list[str] | None:
    """The k skills closest in meaning to the task, or None when no embedding model is available."""
    from agentoodle.llm import embeddings
    vectors = _vectors(embeddings.model())
    query = embeddings.embed_many([text[:2000]]) if vectors else None
    if not vectors or not query:
        return None
    ranked = sorted(vectors, key=lambda n: -embeddings.cosine(query[0], vectors[n]))
    return ranked[:k]


async def choose(chat, text: str, requested_tools: Iterable[str] = (), k: int = 3) -> tuple[list[str], str]:
    """(skills, how they were chosen). chat(messages, schema) -> dict with "content"."""
    import asyncio
    lib = library()
    cands = await asyncio.to_thread(shortlist, text)
    if not cands:
        return pick(text, requested_tools, k), "trigger words (no embedding model)"
    menu = "\n".join(f"- {n}: {_card(lib[n])[:220]}" for n in cands)
    schema = {"type": "object", "properties": {"skills": {"type": "array", "items": {"type": "string", "enum": cands}},
                                               "reason": {"type": "string"}}, "required": ["skills", "reason"]}
    try:
        r = await chat([{"role": "system", "content": f"Choose at most {k} skills (playbooks) that would really help an "
                                                      "agent do this task well. Choose none if none fits — a wrong "
                                                      "playbook misleads the agent. Reply JSON {\"skills\": [names], "
                                                      "\"reason\": \"...\"}.\nSkills:\n" + menu},
                        {"role": "user", "content": text[:2500]}], schema)
        data = json.loads(r.get("content") or "{}")
        chosen = [n for n in dict.fromkeys(data.get("skills") or []) if n in cands][:k]
        return chosen, "model: " + str(data.get("reason") or "")[:200]
    except Exception:  # noqa: BLE001
        return pick(text, requested_tools, k), "trigger words (model unavailable)"
