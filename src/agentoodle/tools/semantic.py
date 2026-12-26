"""Find things by MEANING: which of many (tools, notes) are closest to a piece of text. The vector of each is made once by the local embedding model; those of tools are
kept in the database, so that a restart does not make them all again. Without an embedding model the order stays as it was.
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any, Iterable

logger = logging.getLogger(__name__)
WAIT_FOR = 64                # so many new ones are waited for; more are made in the background while the search goes by the words
_making: set[str] = set()


def _made(texts: dict[str, str], model: str, keep: bool) -> Iterable[tuple[str, list[float] | None]]:
    from agentoodle.llm import embeddings

    keys = list(texts)
    for n in range(0, len(keys), 32):
        part = keys[n:n + 32]
        vectors = embeddings.embed_many([texts[k] for k in part])
        if not vectors:
            return
        if keep:
            _write(dict(zip(part, vectors)), model)
        yield from zip(part, vectors)


def _write(vectors: dict[str, list[float]], model: str) -> None:
    import numpy as np

    from agentoodle.db import SessionLocal
    from agentoodle.models import TextVector

    try:
        with SessionLocal() as db:
            for key, v in vectors.items():
                db.merge(TextVector(key=key, model=model, vector=np.asarray(v, np.float32).tobytes()))
            db.commit()
    except Exception:  # noqa: BLE001 - another process wrote them at the same moment, or there is no database: they are held in memory
        logger.debug("vectors of tools were not written down", exc_info=True)


def _read(keys: list[str], model: str) -> dict[str, Any]:
    import numpy as np
    from sqlalchemy import select

    from agentoodle.db import SessionLocal
    from agentoodle.models import TextVector

    out: dict[str, Any] = {}
    try:
        with SessionLocal() as db:
            for n in range(0, len(keys), 1000):
                out.update({k: np.frombuffer(v, np.float32) for k, v in db.execute(select(TextVector.key, TextVector.vector).where(TextVector.key.in_(keys[n:n + 1000]), TextVector.model == model))})
    except Exception:  # noqa: BLE001
        logger.debug("vectors of tools could not be read", exc_info=True)
    return out


def _load(texts: dict[str, str], model: str, keep: bool):
    """For `embeddings.likeness`: the vectors of these keys, read or made."""
    def load(missing: list[str]) -> Iterable[tuple[str, Any]]:
        import threading

        there = _read(missing, model) if keep else {}
        yield from there.items()
        new = {k: texts[k] for k in missing if k not in there}
        if len(new) <= WAIT_FOR:
            yield from _made(new, model, keep)
        elif keep and not _making & set(new):
            _making.update(new)

            def work() -> None:
                try:
                    for _ in _made(new, model, True):
                        pass
                finally:
                    _making.difference_update(new)
            threading.Thread(target=work, daemon=True, name="vectors of new tools").start()
        elif not keep:
            yield from _made(new, model, False)
    return load


def rank(text: str, items: list[dict[str, Any]], keep: bool = False) -> list[tuple[dict[str, Any], float]]:
    """Every item (name, description) with its closeness in meaning to `text`, best first. Without embeddings: the order they came in, 0 for each.
    `keep` writes the vectors down; only for what is not private, such as the descriptions of tools."""
    from agentoodle.llm import embeddings

    model = embeddings.model() if items and text.strip() else None
    query = embeddings.question(text) if model else None
    if not query:
        return [(item, 0.0) for item in items]
    key = {n: hashlib.sha1(f"{model}|{i.get('name', '')}: {i.get('description') or ''}".encode("utf-8", "ignore")).hexdigest() for n, i in enumerate(items)}
    texts = {key[n]: f"{i.get('name', '')}: {i.get('description') or ''}" for n, i in enumerate(items)}
    near = embeddings.likeness(f"told:{model}", query[0], list(texts), _load(texts, model, keep))
    return sorted(((item, float(near.get(key[n], 0.0))) for n, item in enumerate(items)), key=lambda pair: pair[1], reverse=True)
