"""The ids a search looks through, kept from one search to the next as long as the database says that they are still the same ones.

Each search fetched all of them, seven to ten thousand, and made as many objects of Python out of them: that took longer than to compare the question with everything they stand for
(2026-12-27). Now the database is asked for the fingerprint of the list, in the same order; only another fingerprint makes the list be fetched. Nothing is guessed and nothing gets old."""
from __future__ import annotations

import hashlib
from collections.abc import Hashable
from typing import Any

from sqlalchemy import LargeBinary, Select, cast, func, literal, select
from sqlalchemy.orm import Session

SCOPES = 32                  # lists held at once; most programs ask for three
_held: dict[Hashable, tuple[str, tuple[Any, ...]]] = {}


def _same(db: Session, asked: Select, mark: str) -> bool:
    of = asked.subquery().c
    one = func.uuid_send(of[0])
    if len(of) > 1:
        one = one.op("||")(func.convert_to(of[1], "UTF8")).op("||")(cast(literal(b"\0"), LargeBinary))
    return db.scalar(select(func.md5(func.string_agg(one, cast(literal(b""), LargeBinary))))) == mark


def listed(db: Session, key: Hashable, asked: Select) -> tuple[Any, ...]:
    """What `asked` brings: a column of ids, as texts; or ids and which version of each (a text), as (number, version). As long as it is the same, the very same tuple comes back,
    so that who worked something out for it can keep that with it."""
    held = _held.get(key)
    if held is not None and db.get_bind().dialect.name == "postgresql" and _same(db, asked, held[0]):
        return held[1]
    found = db.execute(asked).all()
    # The fingerprint is made of what came, not asked for once more: something may have been written in between.
    mark = hashlib.md5(b"".join(b"".join((r[0].bytes, *(v.encode("utf-8", "replace") + b"\0" for v in r[1:]))) for r in found), usedforsecurity=False).hexdigest()
    if held is None or held[0] != mark:
        for old in list(_held)[:max(0, len(_held) + 1 - SCOPES)]:
            _held.pop(old, None)
        # Plain numbers and texts: thousands of UUID objects cost more to look up than what they stand for to compare.
        held = _held[key] = (mark, tuple((r[0].int, r[1]) if len(r) > 1 else str(r[0]) for r in found))
    return held[1]
