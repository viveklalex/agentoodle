"""Meaning-based text vectors. The embedding model is the Model registry's "embedding" role (any OpenAI-compatible
provider, e.g. NVIDIA, or any Ollama server); without one, EMBED_MODEL or the first embedding model installed in Ollama."""
from __future__ import annotations

import logging
import math
import os
import time
from array import array
from collections.abc import Callable, Hashable, Iterable
from operator import mul

logger = logging.getLogger("agentoodle.llm.embeddings")
_cache: tuple[float, str | None] = (0.0, None)
_down_until: dict[str, float] = {}      # a failing remote model rests a minute instead of stalling every lookup


def _ollama() -> str:
    return os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")


def _target():
    from agentoodle.llm import registry
    return registry.role_target("embedding")


def model() -> str | None:
    """The embedding model in use (None = no embeddings; callers fall back to keyword search). Cached a minute."""
    global _cache
    target = _target()
    if target is not None:
        return target.model
    from agentoodle.llm import registry
    if not registry.local_default_allowed():
        return None                        # everything runs on the chosen provider and it has no embedding model
    if time.monotonic() - _cache[0] < 60:
        return _cache[1]
    import httpx
    name: str | None
    if os.environ.get("EMBED_MODEL"):
        name = None if os.environ["EMBED_MODEL"].lower() in {"none", "off", "false"} else os.environ["EMBED_MODEL"]
    else:
        try:
            names = [m["name"] for m in httpx.get(f"{_ollama()}/api/tags", timeout=10).json().get("models", [])]
            name = next((n for n in names if "embed" in n.lower()), None)
        except Exception:  # noqa: BLE001
            name = None
    _cache = (time.monotonic(), name)
    return name


def embed_many(texts: list[str]) -> list[list[float]] | None:
    import httpx
    name = model()
    if not name or not texts:
        return None
    target = _target()
    texts = [t[:2000] for t in texts]
    try:
        if target is not None and target.adapter == "openai":
            from agentoodle.llm import registry
            from agentoodle.llm.veil import leaves_computer, one_way
            if leaves_computer(target.base_url):
                texts = [one_way(t) for t in texts]
            if time.monotonic() < _down_until.get(name, 0):
                return None
            _down_until[name] = time.monotonic() + 60
            registry.take_sync(target, max_wait=20)
            r = httpx.post(target.url("embeddings"), headers=target.headers(), timeout=20,
                           json={"model": target.model, "input": texts, "encoding_format": "float", **target.extra})
            r.raise_for_status()
            _down_until.pop(name, None)
            vectors = [d.get("embedding") for d in sorted(r.json().get("data") or [], key=lambda d: d.get("index", 0))]
        else:
            base = target.base_url.rstrip("/") if target is not None else _ollama()
            vectors = httpx.post(f"{base}/api/embed", json={"model": name, "input": texts}, timeout=120).json().get("embeddings")
        return vectors if isinstance(vectors, list) and len(vectors) == len(texts) else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Embedding model %s failed (%s): using word search for now", name, str(exc)[:200] or type(exc).__name__)
        return None


def cosine(a: list[float], b: list[float]) -> float:
    """Vectors from different embedding models (different sizes) never match, instead of comparing a cut-off part."""
    if not a or not b or len(a) != len(b):
        return 0.0
    na, nb = math.sqrt(sum(map(mul, a, a))), math.sqrt(sum(map(mul, b, b)))
    return sum(map(mul, a, b)) / (na * nb) if na and nb else 0.0


_kept: dict[str, dict[Hashable, array]] = {}
KEPT = 12_000                # vectors of one kind held in memory (4 KB each with 1,024 numbers)


def _unit(v: Iterable[float]) -> array:
    v = array("f", v)
    size = math.sqrt(sum(map(mul, v, v)))
    return array("f", (x / size for x in v)) if size else array("f")


def likeness(kind: str, query: list[float], keys: list[Hashable], load: Callable[[list], Iterable[tuple[Hashable, list[float] | None]]]) -> dict[Hashable, float]:
    """The cosine of `query` with the stored vector of each key. A vector is read from the database once per process (reading and parsing thousands of
    them for every question took seconds), so a key has to name a vector that never changes: a row that gets one only once, or the hash of its text."""
    kept = _kept.setdefault(kind, {})
    if missing := [k for k in keys if k not in kept]:
        kept.update({k: _unit(v) for k, v in load(missing) if v})
    if len(kept) > KEPT:
        _kept[kind] = kept = {k: kept[k] for k in keys if k in kept}
    q = _unit(query)
    return {k: sum(map(mul, q, v)) for k in keys if (v := kept.get(k)) is not None and len(v) == len(q)} if q else {}


def stored(db, row, ids: list) -> Iterable[tuple[Hashable, list[float] | None]]:
    """(id, embedding) of these rows, for `likeness`; a thousand at a time."""
    from sqlalchemy import select

    for i in range(0, len(ids), 1000):
        yield from db.execute(select(row.id, row.embedding).where(row.id.in_(ids[i:i + 1000])))
