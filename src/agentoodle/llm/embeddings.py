"""Meaning-based text vectors from the local embedding model (whichever embedding model is installed in Ollama)."""
from __future__ import annotations

import math
import os
from functools import lru_cache


def _ollama() -> str:
    return os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")


@lru_cache
def model() -> str | None:
    """EMBED_MODEL if set, else the first embedding model installed in Ollama (none installed → None)."""
    import httpx
    if os.environ.get("EMBED_MODEL"):
        return None if os.environ["EMBED_MODEL"].lower() in {"none", "off", "false"} else os.environ["EMBED_MODEL"]
    try:
        names = [m["name"] for m in httpx.get(f"{_ollama()}/api/tags", timeout=10).json().get("models", [])]
    except Exception:  # noqa: BLE001
        return None
    return next((n for n in names if "embed" in n.lower()), None)


def embed_many(texts: list[str]) -> list[list[float]] | None:
    import httpx
    name = model()
    if not name or not texts:
        return None
    try:
        r = httpx.post(f"{_ollama()}/api/embed", json={"model": name, "input": [t[:2000] for t in texts]}, timeout=120)
        vectors = r.json().get("embeddings")
        return vectors if isinstance(vectors, list) and len(vectors) == len(texts) else None
    except Exception:  # noqa: BLE001
        return None


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
