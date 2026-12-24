"""The owner learns in time that the computer's drive fills up.

On 24 December 2026 the drive ran full in the middle of a job: long results were silently no longer kept, the shortlist would have been made from
cut texts, and nobody was told. Now steps wait (`AgentExecutionManager._room_on_disk`) and the owner hears it once, and once more when it goes on.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle import capacity
from agentoodle.models import ExecutionEvent

KIND = "computer.disk"
AGAIN = timedelta(hours=12)


def _why() -> str:
    try:
        import psutil

        if psutil.virtual_memory().percent > 85:
            return " The computer is short of memory too; Windows then parks memory on the drive, and a restart of the computer gives that space back."
    except Exception:  # noqa: BLE001
        pass
    return ""


def tell(db: Session, now: datetime | None = None) -> str | None:
    """Looked at every minute. Says something only when the state changed (or a full drive stays full for half a day). Returns the state it told."""
    from agentoodle.overseer.models import OverseerMessage
    from agentoodle.services.execution_events import add_execution_event

    free = capacity.disk_free_mb(fresh=True)
    if free is None:
        return None
    now = now or datetime.now(timezone.utc)
    last = db.scalar(select(ExecutionEvent).where(ExecutionEvent.event_type == KIND).order_by(ExecutionEvent.created_at.desc()).limit(1))
    before = (last.details or {}).get("state") if last else "fine"
    state = "full" if capacity.disk_full() else "low" if free < capacity.DISK_WARN_MB else "fine"
    if state == "fine" and before != "fine" and free < capacity.DISK_WARN_MB * 1.2:
        return None                                             # just around the line: neither warn nor call it off
    said = last.created_at if last else None
    if said is not None and said.tzinfo is None:
        said = said.replace(tzinfo=timezone.utc)
    if state == before and not (state == "full" and said and now - said > AGAIN):
        return None
    if state == "low" and before == "full":
        text = f"There is space again ({free:,} MB free), so paused jobs go on. It is still little; please free some more."
    else:
        text = {"full": f"The drive of your computer is almost full: {free:,} MB free. I have paused all jobs so that nothing gets lost; they go on by themselves once there is space.{_why()}",
                "low": f"The drive of your computer is filling up: {free:,} MB free. Jobs still run; below {capacity.DISK_STOP_MB:,} MB I pause them.{_why()}",
                "fine": f"There is enough space on your drive again ({free:,} MB free)." + (" Paused jobs go on." if before == "full" else "")}[state]
    add_execution_event(db, KIND, text, level="info" if state == "fine" else "warning", details={"state": state, "free_mb": free})
    message = OverseerMessage(thread="job-updates", role="overseer", text=text, initiated=False, refs={})
    db.add(message)
    db.flush()
    add_execution_event(db, "notify", text, details={"title": "Space on your drive", "message": text, "source": "jobs", "message_id": str(message.id)})
    db.commit()
    return state
