"""Kill switch. Independent of the Brain: two places hold the state (DB row + a flag file on the host-mounted data
folder), and EITHER one being set means "killed". Only the owner can clear it (Control Center session + typed
phrase); containers refuse to start their loops while it is set."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from agentoodle.overseer.settings import get_overseer_settings

logger = logging.getLogger(__name__)
CLEAR_PHRASE = "I am the owner and I want to restart the Overseer"


def _flag() -> Path:
    return Path(get_overseer_settings().kill_flag)


def flag_engaged() -> bool:
    try:
        return _flag().exists()
    except OSError:
        return True   # cannot even check ⇒ treat as killed (fail closed)


def is_engaged(db: Session | None = None) -> bool:
    if flag_engaged():
        return True
    if db is None:
        from agentoodle.db import PlatformSession
        with PlatformSession() as s:
            return _db_engaged(s)
    return _db_engaged(db)


def _db_engaged(db: Session) -> bool:
    from agentoodle.overseer.models import KillSwitch
    try:
        row = db.get(KillSwitch, 1)
        return bool(row and row.engaged)
    except Exception:  # noqa: BLE001 - table missing / DB down: the flag file decides
        db.rollback()
        return False


def engage(db: Session, by: str, reason: str = "") -> dict:
    from agentoodle.models import Task
    from agentoodle.overseer.audit import audit
    from agentoodle.overseer.events import emit
    from agentoodle.overseer.models import KillSwitch

    now = datetime.now(timezone.utc)
    try:
        _flag().parent.mkdir(parents=True, exist_ok=True)
        _flag().write_text(json.dumps({"by": by, "reason": reason, "at": now.isoformat()}), encoding="utf-8")
    except OSError as exc:
        logger.error("could not write kill flag: %s", exc)
    row = db.get(KillSwitch, 1) or KillSwitch(id=1)
    row.engaged, row.engaged_at, row.engaged_by, row.reason, row.cleared_at = True, now, by, reason, None
    db.add(row)
    # Running jobs stop at their next step; queued ones are held.
    db.execute(update(Task).where(Task.status == "running").values(status="cancel_requested", error=f"the kill switch was engaged by {by}"))
    held = db.execute(update(Task).where(Task.status == "queued").values(status="blocked", error="held by kill switch")).rowcount
    audit(db, by, "kill_switch.engaged", "system", {"reason": reason, "held_queued": held}, commit=False)
    emit(db, source="guardian", kind="kill_switch.engaged", stream="action", actor="Guardian", severity=5,
         message=f"KILL SWITCH engaged by {by}. All agents stopping; nothing restarts until the owner clears it.", commit=False)
    db.commit()
    _stop_host_control()
    return {"engaged": True, "at": now.isoformat(), "held_queued": held}


def clear(db: Session, by: str, phrase: str) -> dict:
    from agentoodle.models import Task
    from agentoodle.overseer.audit import audit
    from agentoodle.overseer.events import emit
    from agentoodle.overseer.models import KillSwitch

    if phrase.strip() != CLEAR_PHRASE:
        raise PermissionError("confirmation phrase does not match")
    row = db.get(KillSwitch, 1)
    if row:
        row.engaged, row.cleared_at = False, datetime.now(timezone.utc)
    _flag().unlink(missing_ok=True)
    # Held jobs stay blocked: the owner re-queues them deliberately from Executions.
    held = len(list(db.scalars(select(Task.id).where(Task.status == "blocked", Task.error == "held by kill switch"))))
    audit(db, by, "kill_switch.cleared", "system", {"held_jobs_still_blocked": held}, commit=False)
    emit(db, source="guardian", kind="kill_switch.cleared", stream="action", actor="Guardian", severity=3,
         message=f"Kill switch cleared by the owner. {held} held job(s) remain blocked until re-queued.", commit=False)
    db.commit()
    return {"engaged": False, "held_jobs": held}


def _stop_host_control() -> None:
    """Ask the desktop host to stop computer control. Best effort: the host agent also watches the flag file."""
    import os

    import httpx
    url = os.environ.get("DESKTOP_HOST_URL") or "http://host.docker.internal:8765"
    token = os.environ.get("DESKTOP_HOST_TOKEN", "")
    try:
        httpx.post(f"{url}/stop", headers={"Authorization": f"Bearer {token}"}, timeout=3)
    except Exception as exc:  # noqa: BLE001
        logger.info("desktop host stop not reachable: %s", exc)
