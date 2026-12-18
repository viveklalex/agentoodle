"""Append-only, hash-chained audit log. Any edit or deletion of a past row breaks verify()."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from agentoodle.overseer.models import OverseerAudit

GENESIS = "0" * 64
_LOCK = 7_406_211_777


def _canonical(ts: datetime, actor: str, action: str, target: str, details: dict[str, Any]) -> str:
    ts = ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)
    return json.dumps({"ts": ts.isoformat(), "actor": actor, "action": action, "target": target,
                       "details": details}, sort_keys=True, default=str, separators=(",", ":"))


def audit(db: Session, actor: str, action: str, target: str = "", details: dict[str, Any] | None = None,
          commit: bool = True) -> OverseerAudit:
    details = json.loads(json.dumps(details or {}, default=str))
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK})   # one writer at a time keeps the chain linear
    last = db.scalar(select(OverseerAudit).order_by(OverseerAudit.seq.desc()).limit(1))
    prev = last.row_hash if last else GENESIS
    ts = datetime.now(timezone.utc)
    row_hash = hashlib.sha256((prev + _canonical(ts, actor, action, target, details)).encode()).hexdigest()
    row = OverseerAudit(ts=ts, actor=actor, action=action, target=target[:300], details=details, prev_hash=prev, row_hash=row_hash)
    db.add(row)
    if commit:
        db.commit()
    else:
        db.flush()
    return row


def verify(db: Session) -> dict[str, Any]:
    prev = GENESIS
    count = 0
    for row in db.scalars(select(OverseerAudit).order_by(OverseerAudit.seq.asc())).yield_per(1000):
        expected = hashlib.sha256((prev + _canonical(row.ts, row.actor, row.action, row.target, row.details)).encode()).hexdigest()
        if row.prev_hash != prev or row.row_hash != expected:
            return {"ok": False, "rows_checked": count, "broken_at_seq": row.seq}
        prev = row.row_hash
        count += 1
    return {"ok": True, "rows_checked": count, "head": prev}
