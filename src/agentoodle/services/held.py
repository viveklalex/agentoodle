"""Finished answers of the pages that are asked for again and again, given once more as long as nothing was written since.

Every open page asked for the whole state every two seconds: 290 KB, a tenth of a second of work each time, also at night when nothing happened, and everything else waited for it
(2026-12-27). Now the database is asked first whether anything these pages show was written, changed or deleted; that takes some thousandths. When it was, or after AGE, everything is
built anew. What moves by itself (the time, the load of the computer) is never held."""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Hashable
from threading import Lock
from typing import Any

from fastapi import Response
from fastapi.encoders import jsonable_encoder
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

AGE = 30.0          # seconds: numbers "of the last 24 hours" move on although nothing is written, and the rounds of the watchers are not asked about
# xmin is the number of the write that made a row what it is: with the count of the rows it tells of every new, changed and deleted one, whoever wrote it.
_TABLES = ("tasks", "agents", "agent_instances", "approval_requests", "agent_schedules", "memory_nodes", "model_use", "cog_investigations")
_MARK = text(" UNION ALL ".join([*(f"SELECT '{t}', count(*), max(xmin::text::bigint)::text FROM {t}" for t in _TABLES),
                                 # an event is only ever added, and one that was written down late still belongs to the last minutes
                                 "SELECT 'last events', 0, max(xmin::text::bigint)::text FROM execution_events WHERE created_at > now() - interval '10 minutes'",
                                 "SELECT 'events', 0, max(created_at)::text FROM execution_events"]))

_kept: dict[Hashable, tuple[Any, float, str, dict[str, Any]]] = {}
_locks: dict[Hashable, Lock] = {}


def mark(db: Session) -> Hashable | None:
    """Changes with everything that is written into the tables these pages show. None: this database cannot say it, so nothing is held."""
    if db.get_bind().dialect.name != "postgresql":
        return None
    try:
        return tuple(tuple(row) for row in db.execute(_MARK))
    except SQLAlchemyError:                             # the Overseer's tables are not set up
        db.rollback()
        return None


def _json(value: Any) -> str:
    return json.dumps(jsonable_encoder(value), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def answer(db: Session, key: Hashable, build: Callable[[], dict[str, Any]], moving: Callable[[dict[str, Any]], dict[str, Any]] | None = None, also: Hashable = None) -> Response:
    """`moving` gets the values that were built and returns those that have to be of this moment; `also` is what else the answer depends on, outside of the database."""
    with _locks.setdefault(key, Lock()):               # who asks for the same at the same time waits for one answer, and it is not built twice
        now = (mark(db), also)                          # before building: what is written meanwhile makes the next one be built anew
        held = _kept.get(key)
        if held is None or now[0] is None or held[0] != now or time.monotonic() - held[1] > AGE:
            whole = build()
            apart = moving(whole) if moving else {}
            held = (now, time.monotonic(), _json({k: v for k, v in whole.items() if k not in apart}), {k: whole[k] for k in apart})
            for old in [k for k, v in list(_kept.items()) if held[1] - v[1] > AGE]:
                _kept.pop(old, None)
            _kept[key] = held
    body = held[2]
    if held[3]:
        body = f"{_json(moving(held[3]))[:-1]},{body[1:]}" if body != "{}" else _json(moving(held[3]))
    return Response(body, media_type="application/json")
