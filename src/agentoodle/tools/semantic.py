"""Find tools by MEANING: the closest tools in the catalog to a piece of text (a request, or a need in words).

Used by the planner (it sees the tools that matter for the objective first, so a large catalog is never cut off before
the right tool) and by agents mid-run (`request_tool`: "I need to read a PDF" -> the tools that can). Built on the local
embedding model; each tool description is embedded once and cached. Without an embedding model the catalog order is
kept (no word lists: the model still reads every tool's purpose).
"""
from __future__ import annotations

import hashlib
import threading
from typing import Any

_CACHE: dict[str, list[float]] = {}
_LOCK = threading.Lock()


def _tool_text(item: dict[str, Any]) -> str:
    return f"{item.get('name', '')}: {str(item.get('description') or '')[:400]}"


def _key(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()


def _vectors(items: list[dict[str, Any]]) -> dict[str, list[float]] | None:
    """{tool name: vector}; missing vectors are computed in one batch and cached. None without an embedding model."""
    from agentoodle.llm import embeddings

    if not embeddings.model():
        return None
    texts = {item["name"]: _tool_text(item) for item in items if item.get("name")}
    with _LOCK:
        missing = [(name, text) for name, text in texts.items() if _key(text) not in _CACHE]
    for start in range(0, len(missing), 64):
        batch = missing[start:start + 64]
        vecs = embeddings.embed_many([text for _, text in batch])
        if not vecs:
            return None
        with _LOCK:
            for (_, text), vec in zip(batch, vecs):
                _CACHE[_key(text)] = vec
    with _LOCK:
        return {name: _CACHE[_key(text)] for name, text in texts.items() if _key(text) in _CACHE}


def rank(text: str, items: list[dict[str, Any]]) -> list[tuple[dict[str, Any], float]]:
    """Every catalog item with its closeness in meaning to `text`, best first. Without embeddings: catalog order, score 0."""
    from agentoodle.llm import embeddings

    if not items or not text.strip():
        return [(item, 0.0) for item in items]
    try:
        vectors = _vectors(items)
        query = embeddings.embed_many([text[:2000]]) if vectors else None
    except Exception:  # noqa: BLE001 — ranking is an aid; the full catalog is still offered
        vectors, query = None, None
    if not vectors or not query:
        return [(item, 0.0) for item in items]
    scored = [(item, embeddings.cosine(query[0], vectors[item["name"]]) if item.get("name") in vectors else 0.0) for item in items]
    return sorted(scored, key=lambda pair: pair[1], reverse=True)


def closest(text: str, items: list[dict[str, Any]], limit: int = 8, exclude: set[str] | None = None) -> list[dict[str, Any]]:
    """The `limit` tools closest in meaning to `text` (never ones in `exclude`), each with its similarity."""
    out = []
    for item, score in rank(text, items):
        if exclude and item.get("name") in exclude:
            continue
        out.append({"name": item["name"], "description": str(item.get("description") or "")[:200],
                    "similarity": round(float(score), 3)})
        if len(out) >= limit:
            break
    return out
