"""Which list pages delivered fresh things of a kind before. The platform finds them itself and starts there the next time.

A daily collection used to begin from nothing each morning and depended on what the search engines gave at that minute. Now a page
that led to things that were recent and fitting is remembered with the words of what was wanted, and one that stays empty is forgotten.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("agentoodle.web.good_lists")
KEY = "web_collect_lists"
KINDS, PAGES = 60, 25            # different things remembered, pages for each
ALIKE = 0.8                      # how close two wordings have to be to mean the same thing
GIVE_UP = 4                      # empty visits in a row


def _same(wanted: str, known: list[str]) -> str | None:
    """The remembered wording that means the same."""
    if wanted in known or not known:
        return wanted if known else None
    from agentoodle.llm import embeddings

    vectors = embeddings.embed_many([wanted, *known])
    if not vectors:
        return None
    best = max(range(len(known)), key=lambda i: embeddings.cosine(vectors[0], vectors[i + 1]))
    return known[best] if embeddings.cosine(vectors[0], vectors[best + 1]) >= ALIKE else None


def _load(db: Any) -> tuple[Any, dict[str, dict[str, Any]]]:
    from agentoodle.models import PlatformSetting

    row = db.get(PlatformSetting, KEY)
    return row, dict((row.value or {}).get("kinds") or {}) if row else {}


def known(wanted: str) -> list[str]:
    """Pages to start from, the best first. [] when nothing like it was collected before."""
    from agentoodle.db import SessionLocal

    try:
        with SessionLocal() as db:
            kinds = _load(db)[1]
        name = _same(wanted, list(kinds))
        pages = (kinds.get(name) or {}).get("pages") or {} if name else {}
        return sorted(pages, key=lambda u: (pages[u]["empty"], -pages[u]["good"]))
    except Exception as exc:  # noqa: BLE001 - an aid: the searches still run
        logger.warning("remembered list pages not read: %s", type(exc).__name__)
        return []


def learn(wanted: str, gave: dict[str, int]) -> None:
    """`gave`: list page -> how many fresh, fitting things it led to this time (0 for one that was read and had none)."""
    from agentoodle.db import SessionLocal
    from agentoodle.models import PlatformSetting

    if not gave:
        return
    try:
        with SessionLocal() as db:
            row, kinds = _load(db)
            name = _same(wanted, list(kinds)) or wanted
            pages = {u: dict(p) for u, p in ((kinds.get(name) or {}).get("pages") or {}).items()}
            for url, n in gave.items():
                if n:
                    pages[url] = {"good": pages.get(url, {}).get("good", 0) + n, "empty": 0}
                elif url in pages:
                    pages[url]["empty"] += 1
            pages = {u: p for u, p in pages.items() if p["empty"] < GIVE_UP}
            best = sorted(pages, key=lambda u: (pages[u]["empty"], -pages[u]["good"]))[:PAGES]
            kinds.pop(name, None)
            if best:
                kinds[name] = {"pages": {u: pages[u] for u in best}, "last": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            value = {"kinds": dict(list(kinds.items())[-KINDS:])}
            if row is None:
                db.add(PlatformSetting(key=KEY, value=value))
            else:
                row.value = value
            db.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning("list pages not remembered: %s", type(exc).__name__)
