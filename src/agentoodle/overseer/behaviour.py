"""Learning from behaviour (not only from what the owner says).

Accepted / rejected Overseer proposals and briefing suggestions become OBSERVATIONS in the Memory Intelligence Engine.
Observations enter as `needs_confirmation`: they are never used for decisions until the owner confirms them."""
from __future__ import annotations

import asyncio
import logging
import threading

logger = logging.getLogger("agentoodle.overseer.behaviour")


def observe(text: str) -> None:
    def run() -> None:
        try:
            from agentoodle.overseer.vault.memory_engine import ingest
            from agentoodle.overseer.vault.store import vault_session
            with vault_session() as vdb:
                asyncio.run(ingest(vdb, text, source="behaviour", actor="overseer (observed behaviour)"))
        except Exception as exc:  # noqa: BLE001 - locked vault / model down must not break approvals
            logger.info("behaviour learning skipped: %s", exc)
    threading.Thread(target=run, daemon=True).start()


def on_decision(action: str, reason: str, approved: bool, note: str = "") -> None:
    verb = "approved" if approved else "rejected"
    observe(f"Observed behaviour: the owner {verb} the Overseer's proposal to {action.replace('_', ' ')} ({reason[:200]})."
            + (f" Owner's note: {note[:200]}" if note else ""))


def on_suggestion(text: str, accepted: bool) -> None:
    observe(f"Observed behaviour: the owner {'acted on' if accepted else 'dismissed as not useful'} the briefing suggestion: {text[:240]}.")
