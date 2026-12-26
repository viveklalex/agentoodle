"""The Overseer's thinking cycle beyond events: run from the Brain heartbeat, each part on its own schedule.

  perception    calendar / email / messages / screen summary           every OVERSEER_PERCEIVE_MINUTES (30)
  freshness     "is this still true?" + fading                         every heartbeat (cheap)
  world links   news & world facts ↔ owner facts                       every heartbeat (embeddings cached)
  plans         multi-day plan check-ins                               every heartbeat
  learning      outcomes + procedures from finished jobs               every heartbeat (only new jobs)
  self-check    contradictions across memory / world / agent answers   every OVERSEER_SELFCHECK_HOURS (6)
  reasoning     causes, forecasts (daily), forecast resolution          every heartbeat (cheap unless due)

Each part fails on its own: one broken part never stops the others.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.overseer.events import emit
from agentoodle.timeutil import env_number as _env

logger = logging.getLogger("agentoodle.overseer.cognition")
_LAST: dict[str, float] = {}


def _due(name: str, minutes: float) -> bool:
    if time.time() - _LAST.get(name, 0.0) >= minutes * 60:
        _LAST[name] = time.time()
        return True
    return False


def _say(db: Session, kind: str, message: str, stream: str = "thinking", severity: int = 1) -> None:
    emit(db, source="overseer", kind=kind, stream=stream, actor="Agentoodle", message=message[:900], severity=severity)


async def run(brain: Any, db: Session, force: bool = False) -> dict[str, Any]:
    from agentoodle.overseer.vault.store import vault_session
    out: dict[str, Any] = {}

    # ---- perception
    if force or _due("perceive", _env("OVERSEER_PERCEIVE_MINUTES", 30)):
        try:
            from agentoodle.overseer.sensors.personal import poll
            with vault_session() as vdb:
                out["perception"] = await poll(db, vdb)
            got = {k: v for k, v in out["perception"].items() if any(x for x in v.values())}
            if got:
                _say(db, "perception", "Read your world: " + "; ".join(f"{k} {v}" for k, v in got.items()))
        except Exception as exc:  # noqa: BLE001
            logger.warning("perception skipped: %s", exc)

    # ---- what kind of thing is new in the vault (judged once by the model)
    try:
        from agentoodle.overseer.vault.labels import refresh
        with vault_session() as vdb:
            out["labels"] = await refresh(vdb)
    except Exception as exc:  # noqa: BLE001
        logger.warning("labels skipped: %s", exc)

    # ---- freshness: forgetting on purpose
    try:
        from agentoodle.overseer.vault.quality import freshness
        with vault_session() as vdb:
            r = freshness(vdb)
        out["freshness"] = {"asked": len(r["asked"]), "faded": len(r["faded"])}
        if r["asked"]:
            _say(db, "memory.review", "Is this still true? " + " | ".join(f"“{q['statement'][:120]}” ({q['kind']}, {q['age_days']} days)"
                                                                         for q in r["asked"][:5]), stream="decision")
        if r["faded"]:
            _say(db, "memory.faded", "Stopped using (no answer, kept and restorable): " + " | ".join(f["statement"][:100] for f in r["faded"][:5]))
    except Exception as exc:  # noqa: BLE001
        logger.warning("freshness skipped: %s", exc)

    # ---- world ↔ owner links (as news arrives)
    try:
        from agentoodle.overseer.vault.quality import link_world
        with vault_session() as vdb:
            new = await link_world(vdb, db)
        out["world_links"] = len(new)
        named = [x for x in new if x["named"]]
        for x in new[:5]:
            _say(db, "world.link", x["note"], stream="thinking", severity=1)
        if named and brain is not None:
            from agentoodle.overseer import detectors
            from agentoodle.overseer.models import OverseerDecision
            from agentoodle.overseer.vault.quality import worth_telling

            told = [d.partition("you deal with:")[2].partition("— you:")[0].strip() for d in db.scalars(
                select(OverseerDecision.situation).where(OverseerDecision.situation.like("[link:%"), OverseerDecision.created_at > datetime.now(timezone.utc) - timedelta(days=3))
                .order_by(OverseerDecision.created_at.desc()).limit(6))]
            worth: list[dict[str, Any]] = []
            for x in named[:12]:
                if len(worth) < 2 and await worth_telling(x["a"]["text"], x["b"]["text"], [*(w["a"]["text"] for w in worth), *told]):
                    worth.append(x)
            for x in worth:   # something happened to a thing the owner deals with: research it (read-only)
                f = detectors.Finding(detector="world_impact", key=f"link:{x['a']['id']}", severity=3,
                                      summary=f"In the news, about something you deal with: {x['a']['text'][:240]} "
                                              f"— you: {x['b']['text'][:160]}", subject_type="owner", subject_id="", event_ids=[])
                await brain.handle(db, f)
    except Exception as exc:  # noqa: BLE001
        logger.warning("world links skipped: %s", exc)

    # ---- plans with check-ins
    try:
        from agentoodle.overseer.plans import run_due as plans_due
        out["plans"] = await plans_due(db)
    except Exception as exc:  # noqa: BLE001
        logger.warning("plans skipped: %s", exc)

    # ---- learning from results
    try:
        from agentoodle.overseer.learning import learn
        out["learning"] = await learn(db)
        if out["learning"].get("learned"):
            _say(db, "learning", f"Learned from {out['learning']['learned']} finished job(s)"
                                 f" ({out['learning'].get('new_notes', 0)} new note(s), {len(out['learning'].get('guides') or [])} guide(s) changed,"
                                 f" {out['learning'].get('new_procedures', 0)} new reusable procedure(s)).")
    except Exception as exc:  # noqa: BLE001
        logger.warning("learning skipped: %s", exc)

    # ---- self-check: contradictions
    if force or _due("selfcheck", _env("OVERSEER_SELFCHECK_HOURS", 6) * 60):
        try:
            from agentoodle.overseer.vault.quality import contradictions
            with vault_session() as vdb:
                found = await contradictions(vdb, db)
            out["contradictions"] = len(found)
            for c in found[:5]:
                _say(db, "memory.contradiction", f"These cannot both be true: “{c['a']['text'][:160]}” vs “{c['b']['text'][:160]}” — {c['note']}",
                     stream="decision", severity=2)
        except Exception as exc:  # noqa: BLE001
            logger.warning("self-check skipped: %s", exc)

    # ---- causal + predictive reasoning
    try:
        from agentoodle.overseer.reasoning import run_due as reason_due
        with vault_session() as vdb:
            r = await reason_due(vdb, db)
        out["reasoning"] = {k: len(v) for k, v in r.items()}
        for p in r.get("resolved", [])[:5]:
            _say(db, "prediction.resolved", f"Forecast checked: “{p['statement'][:160]}” (I said {p['probability']:.0%}) → {p['status']}. {p['resolution'][:160]}")
        for p in r.get("predictions", [])[:4]:
            _say(db, "prediction.made", f"Forecast: “{p['statement'][:160]}” — {p['probability']:.0%} ({p['in_words']}), check by {p['resolve_by'][:10]}.")
        for c in r.get("causes", [])[:4]:
            _say(db, "causal.link", f"Why: “{c['cause'][:120]}” → “{c['effect'][:120]}”: {c['mechanism'][:160]} ({c['confidence']:.0%}, second opinion: {c['second_opinion']})")
    except Exception as exc:  # noqa: BLE001
        logger.warning("reasoning skipped: %s", exc)
    return out


async def check_actions(db: Session, actions: list[dict[str, Any]], situation: str) -> tuple[list[dict[str, Any]], str | None]:
    """WHAT-IF before acting: for consequential actions (class B or C) simulate the consequences. If the simulation says
    'no', ask the owner instead of acting. Returns (actions, note)."""
    from agentoodle.overseer.policy import CATALOGUE
    risky = [a for a in actions if CATALOGUE.get(a["action"], ("C",))[0] in {"B", "C"}]
    if not risky:
        return actions, None
    try:
        from agentoodle.overseer.reasoning import what_if
        from agentoodle.overseer.vault.store import vault_session
        notes = []
        with vault_session() as vdb:
            for a in risky[:3]:
                w = await what_if(vdb, db, a["action"], a.get("target", ""), a.get("params") or {}, question=situation[:300])
                a["what_if"] = {k: w[k] for k in ("proceed", "breaks", "safer_alternative")}
                notes.append(f"{a['action']}: proceed={w['proceed']}" + (f"; could break: {'; '.join(b['what'] for b in w['breaks'][:3])}" if w["breaks"] else ""))
                if w["proceed"] == "no":
                    actions = [x for x in actions if x is not a] + [{
                        "action": "notify_owner", "target": "", "reason": "what-if check advised against acting alone",
                        "params": {"title": "Should I go ahead?", "message": f"I was about to {a['action']} {a.get('target', '')}. "
                                   f"What could break: {'; '.join(b['what'] for b in w['breaks'][:3]) or 'see details'}. "
                                   f"Safer: {w['safer_alternative'] or 'wait for your decision'}."}}]
        return actions, " | ".join(notes)
    except Exception as exc:  # noqa: BLE001
        logger.warning("what-if skipped: %s", exc)
        return actions, None
