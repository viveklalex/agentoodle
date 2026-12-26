"""The platform notices when one of its own abilities goes quiet, tries what it knows to repair it, and checks whether that helped.

Nobody lists what should happen how often. The rhythm of every kind of event the platform produces by itself is read from its own past,
counted in heartbeats and not in hours, so a computer that was switched off is not an ability that stopped. An ability is quiet when it has
been silent for much longer than ever before. Where a repair can see for itself that something cannot work, it does not wait for the silence. What was done about it, and whether it came back, is recorded and told.
"""
from __future__ import annotations

import logging
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Callable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from agentoodle.cognition import memory as mem
from agentoodle.cognition.models import Cursor, Episode, Suggestion, utcnow
from agentoodle.timeutil import aware as _aware

logger = logging.getLogger("agentoodle.cognition.vitals")
BY_PEOPLE = {"chat", "owner", "workspace"}                    # quiet there means the person does something else


def _state(db: Session) -> Cursor:
    c = db.get(Cursor, "vitals")
    if c is None:
        c = Cursor(name="vitals", position="", data={})
        db.add(c)
        db.flush()
    return c


def _beats(db: Session, since: datetime) -> list[datetime]:
    return sorted(_aware(t) for t in db.scalars(select(Episode.ts).where(Episode.kind == "heartbeat", Episode.ts > since)))


def quiet(db: Session, days: int = 45) -> list[dict[str, Any]]:
    since = utcnow() - timedelta(days=days)
    beats = _beats(db, since)
    times: dict[str, list[datetime]] = defaultdict(list)
    from agentoodle.overseer.models import OverseerEvent as Event

    # The steps of jobs stand in the Overseer's log only (kernel.sync_overseer), and that they stop is as telling as before.
    for kind, ts, source, severity in [*db.execute(select(Episode.kind, Episode.ts, Episode.source, Episode.severity).where(Episode.ts > since, Episode.kind != "heartbeat", Episode.source != "agent")),
                                       *db.execute(select(Event.kind, Event.ts, Event.source, Event.severity).where(Event.ts > since, Event.source == "agent"))]:
        if source not in BY_PEOPLE and (severity or 0) < 3:   # serious ones are alarms: silence is what one hopes for
            times[kind].append(_aware(ts))
    out = []
    for kind, ts in times.items():
        at = sorted({bisect_right(beats, t) for t in ts})     # the heartbeats in which it happened
        if len(at) < 8:                                       # too few to call it a rhythm
            continue
        longest = max(b - a for a, b in zip(at, at[1:]))
        silent = len(beats) - at[-1]
        if silent > max(12, 2 * longest):
            out.append({"kind": kind, "last": max(ts), "silent": silent, "longest": longest})
    return sorted(out, key=lambda q: -q["silent"] / q["longest"])


# ------------------------------------------------------------------------------------------------ what it knows how to repair
def _news(db: Session) -> str:
    from agentoodle.overseer.world_intel import heal_topics

    return heal_topics(db)


REPAIRS: dict[str, Callable[[Session], str]] = {"news": _news, "finding": _news}


def register(prefix: str, repair: Callable[[Session], str]) -> None:
    REPAIRS[prefix] = repair


def _tell(db: Session, key: str, title: str, body: str, value: float = 0.6) -> None:
    from agentoodle.cognition import proactive

    proactive.offer(db, proactive.Candidate("self.health", title, body, value, key))


def check(db: Session) -> dict[str, Any]:
    from agentoodle.overseer.models import OverseerEvent as Event

    c = _state(db)
    seen: dict[str, Any] = dict((c.data or {}).get("quiet") or {})
    report: dict[str, Any] = {"repaired": [], "back": [], "still": []}
    now_quiet = {q["kind"]: q for q in quiet(db)}
    beats = _beats(db, utcnow() - timedelta(days=45))
    for part, repair in REPAIRS.items():                      # a repair that finds nothing broken does nothing
        try:
            did = repair(db)
        except Exception as exc:  # noqa: BLE001
            logger.warning("repair of %s failed: %s", part, exc)
            continue
        if did:
            last = db.scalar(select(Episode.ts).where(Episode.kind.startswith(part + ".")).order_by(Episode.ts.desc()).limit(1)) or utcnow()
            seen[part] = {"since": _aware(last).isoformat(), "did": did, "at": utcnow().isoformat(), "wait": 24}
            mem.record(db, "core", "self.repair", did, {"kind": part}, severity=2)
            report["repaired"].append(part)
    for kind, q in now_quiet.items():
        if kind in seen or kind.split(".")[0] in seen:
            continue
        seen[kind] = {"since": q["last"].isoformat(), "did": "", "at": utcnow().isoformat(), "wait": max(12, 2 * q["longest"])}
        mem.record(db, "core", "self.quiet",
                   f"“{kind}” has not happened for {q['silent']} heartbeats, its longest pause before was {q['longest']}. I found nothing broken that I can repair.", {"kind": kind}, severity=2)
        report["still"].append(kind)
    for kind, s in list(seen.items()):
        if s.get("told"):
            if kind not in now_quiet:
                seen.pop(kind)
            continue
        back = next((t for log in (Episode, Event) if (t := db.scalar(select(log.ts).where(or_(log.kind == kind, log.kind.startswith(kind + ".")), log.ts > datetime.fromisoformat(s["at"])).limit(1)))), None)
        if back is not None:
            seen.pop(kind)
            report["back"].append(kind)
            if s["did"]:
                mem.record(db, "core", "self.repaired", f"“{kind}” works again after: {s['did']}", {"kind": kind}, severity=1)
                _tell(db, f"back:{kind}:{s['since'][:10]}", "Something of mine had stopped, and works again",
                      f"“{kind.replace('.', ' ')}” had been silent since {s['since'][:10]}. {s['did']} Since then it has happened again.")
        elif s["did"] and len(beats) - bisect_right(beats, datetime.fromisoformat(s["at"])) > s["wait"]:
            s["told"] = True                                  # the repair did not help: say so once
            _tell(db, f"quiet:{kind}:{s['since'][:10]}", "Something of mine stopped and I could not repair it",
                  f"“{kind.replace('.', ' ')}” has been silent since {s['since'][:10]}. I tried this: {s['did']} It did not come back.", 0.8)
    c.data = {**(c.data or {}), "quiet": seen}
    db.flush()
    return report


# ------------------------------------------------------------------------------------------------ parts that fail again and again
def failed(db: Session, part: str, error: Any, tell_after: int = 3) -> None:
    """A background part failed. A log nobody reads is not enough: the third time in a row the owner hears it, once."""
    c = _state(db)
    parts = dict((c.data or {}).get("parts") or {})
    p = dict(parts.get(part) or {"n": 0, "since": utcnow().isoformat()})
    p.update(n=int(p["n"]) + 1, error=" ".join(str(error).split())[:300])
    parts[part] = p
    c.data = {**(c.data or {}), "parts": parts}
    if p["n"] == tell_after:
        mem.record(db, "core", "self.broken", f"{part} failed {tell_after} times in a row: {p['error']}", {"part": part}, severity=3)
        _tell(db, f"broken:{part}:{p['since'][:10]}", f"{part[:1].upper()}{part[1:]} keeps failing", f"It has failed {tell_after} times in a row since {p['since'][:16].replace('T', ' ')} UTC.\n\nReason: {p['error']}", 0.7)
    db.flush()


def worked(db: Session, part: str) -> None:
    c = db.get(Cursor, "vitals")
    if c is not None and part in ((c.data or {}).get("parts") or {}):
        c.data = {**c.data, "parts": {k: v for k, v in c.data["parts"].items() if k != part}}
        db.flush()


def status(db: Session) -> dict[str, Any]:
    c = db.get(Cursor, "vitals")
    data = dict(c.data or {}) if c else {}
    return {"quiet": data.get("quiet") or {}, "failing": data.get("parts") or {},
            "open": len(list(db.scalars(select(Suggestion.id).where(Suggestion.kind == "self.health", Suggestion.status == "open"))))}
