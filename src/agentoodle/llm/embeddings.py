"""Meaning-based text vectors. The embedding model is the Model registry's "embedding" role (any OpenAI-compatible
provider, e.g. NVIDIA, or any Ollama server); without one, EMBED_MODEL or the first embedding model installed in Ollama."""
from __future__ import annotations

import logging
import math
import os
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterable, Sequence
from operator import mul
from threading import Lock
from typing import Any

import numpy as np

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


ASKED = 512                  # questions whose vector is remembered
_asked: OrderedDict[tuple[str, str], list[list[float]]] = OrderedDict()
_asking = Lock()


def question(text: str) -> list[list[float]] | None:
    """The vector of what somebody searches for. An agent asks several memories the same thing at once: it is made one time, and the others wait for it."""
    text = text[:2000]
    with _asking:
        key = (model() or "", text)
        if key in _asked:
            _asked.move_to_end(key)
            return _asked[key]
        if made := embed_many([text], input_type="query"):
            _asked[key] = made
            if len(_asked) > ASKED:
                _asked.popitem(last=False)
        return made


def embed_many(texts: list[str], *, input_type: str | None = None) -> list[list[float]] | None:
    from agentoodle import net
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
            registry.take_sync(target, max_wait=20)
            payload = {"model": target.model, "input": texts, "encoding_format": "float", **target.extra}
            if input_type and "input_type" in payload:
                payload["input_type"] = input_type
            r = net.post(target.url("embeddings"), headers=target.headers(), timeout=20, json=payload)
            r.raise_for_status()
            vectors = [d.get("embedding") for d in sorted(r.json().get("data") or [], key=lambda d: d.get("index", 0))]
        else:
            base = target.base_url.rstrip("/") if target is not None else _ollama()
            vectors = net.post(f"{base}/api/embed", json={"model": name, "input": texts}, timeout=120).json().get("embeddings")
        return vectors if isinstance(vectors, list) and len(vectors) == len(texts) else None
    except Exception as exc:  # noqa: BLE001
        if target is not None and target.adapter == "openai":        # only now: who asked while another was still being answered was told that there are no vectors
            _down_until[name] = time.monotonic() + 60
        logger.warning("Embedding model %s failed (%s): using word search for now", name, str(exc)[:200] or type(exc).__name__)
        return None


def cosine(a: list[float], b: list[float]) -> float:
    """Vectors from different embedding models (different sizes) never match, instead of comparing a cut-off part."""
    if not a or not b or len(a) != len(b):
        return 0.0
    na, nb = math.sqrt(sum(map(mul, a, a))), math.sqrt(sum(map(mul, b, b)))
    return sum(map(mul, a, b)) / (na * nb) if na and nb else 0.0


KEPT = 12_000                # vectors of one kind held in memory (4 KB each with 1,024 numbers)


class _Vectors:
    """Vectors of one kind and size, each of length one, as the rows of one table: comparing a question with ten thousand of them took a third of a second of Python,
    in which nothing else in the process could run; as a table it takes some thousandths (2026-12-26)."""

    def __init__(self, size: int) -> None:
        self.at: dict[Hashable, int] = {}
        self.table = np.empty((0, size), np.float32)
        self.none: set[Hashable] = set()          # their vector has another size: made by another model
        self.lock = Lock()
        self.asked: tuple[Any, Any, np.ndarray] | None = None      # the last list of keys that never changes (a tuple), and where each of them stands

    def add(self, found: Iterable[tuple[Hashable, list[float] | None]]) -> None:
        new: dict[Hashable, Any] = {}
        for key, v in found:
            if v is None or not len(v):
                continue
            if len(v) != self.table.shape[1]:
                self.none.add(key)
            elif key not in self.at:
                new[key] = np.asarray(v, np.float32)
        if not new:
            return
        rows = np.stack(list(new.values()))
        size = np.linalg.norm(rows, axis=1, keepdims=True)
        rows = np.divide(rows, size, out=np.zeros_like(rows), where=size > 0)
        with self.lock:                           # two questions at once may have fetched the same ones
            fresh = [(n, k) for n, k in enumerate(new) if k not in self.at]
            start = len(self.at)
            self.table = np.concatenate([self.table[:start], rows[[n for n, _ in fresh]]]) if fresh else self.table
            self.at = {**self.at, **{k: start + i for i, (_, k) in enumerate(fresh)}}

    def only(self, keys: list[Hashable]) -> None:
        with self.lock:
            stay = [k for k in dict.fromkeys(keys) if k in self.at]
            self.table, self.at = self.table[[self.at[k] for k in stay]], {k: n for n, k in enumerate(stay)}


_kept: dict[tuple[str, int], _Vectors] = {}


def likeness(kind: str, query: list[float], keys: list[Hashable], load: Callable[[list], Iterable[tuple[Hashable, list[float] | None]]],
             least: float = -1.0) -> dict[Hashable, float]:
    """The cosine of `query` with the stored vector of each key. A vector is read from the database once per process (reading and parsing thousands of
    them for every question took seconds), so a key has to name a vector that never changes: a row that gets one only once, or the hash of its text.
    With `least` only those that are at least so near."""
    near = nearness(kind, query, keys, load)
    if near is None:
        return {}
    there = np.nonzero(near >= least if least > -1.0 else ~np.isnan(near))[0]
    return {keys[n]: s for n, s in zip(there.tolist(), near[there].tolist())}


def nearness(kind: str, query: list[float], keys: Sequence[Hashable], load: Callable[[list], Iterable[tuple[Hashable, list[float] | None]]]) -> np.ndarray | None:
    """`likeness` as one row of numbers, in the order of the keys; "not a number" for a key without a vector, None when nothing can be compared.
    For the same tuple of keys as last time (evomind/listed.py) it is known already where each one stands."""
    q = np.asarray(query, np.float32)
    size = float(np.linalg.norm(q)) if len(q) else 0.0
    if not size:
        return None
    kept = _kept.setdefault((kind, len(q)), _Vectors(len(q)))
    asked = kept.asked
    if asked is None or asked[0] is not keys or asked[1] is not kept.at:
        if missing := list(dict.fromkeys(k for k in keys if k not in kept.at and k not in kept.none)):
            kept.add(load(missing))
        if len(kept.at) > max(KEPT, len(keys)):
            kept.only(keys)
        asked = None
    with kept.lock:                               # the places and the table they stand in belong together
        at, table = kept.at, kept.table
    if asked is not None and asked[1] is at:
        places = asked[2]
    else:
        places = np.fromiter((at.get(k, -1) for k in keys), np.int64, len(keys))
        if isinstance(keys, tuple) and all(k in kept.none for n, k in enumerate(keys) if places[n] < 0):       # else one of them gets its vector later
            kept.asked = (keys, at, places)
    if not len(places) or places.max() < 0:
        return None
    # All rows are compared and those asked for are picked from the answer: to pick the rows first copied 40 MB for each question, and six questions at once took seconds (2026-12-27).
    near = (table @ (q / size))[places].astype(np.float64)
    near[places < 0] = np.nan
    return near


def stored(db, row, ids: list[str]) -> Iterable[tuple[Hashable, list[float] | None]]:
    """(id, embedding) of these rows, for `likeness`; a thousand at a time. The ids are texts: ten thousand UUID objects cost more to look up than the vectors to compare."""
    import uuid

    from sqlalchemy import select

    named = {uuid.UUID(i): i for i in ids}
    for n in range(0, len(ids), 1000):
        yield from ((named[i], v) for i, v in db.execute(select(row.id, row.embedding).where(row.id.in_(list(named)[n:n + 1000]))))
