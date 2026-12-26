"""A drive that fills up: steps wait, the owner is told once, everything goes on by itself."""

import pytest
from sqlalchemy import delete, func, select

from agentoodle import capacity
from agentoodle.db import SessionLocal
from agentoodle.jobs import space
from agentoodle.models import ExecutionEvent
from agentoodle.overseer import models as _overseer_models  # noqa: F401  (its tables)


@pytest.fixture
def drive(monkeypatch):
    now = {"free": 20_000}
    monkeypatch.setattr(capacity, "DISK_STOP_MB", 1000)
    monkeypatch.setattr(capacity, "disk_free_mb", lambda fresh=False: now["free"])
    monkeypatch.setattr(capacity, "_full", False)
    with SessionLocal() as db:
        db.execute(delete(ExecutionEvent).where(ExecutionEvent.event_type == space.KIND))
        db.commit()
    return now


def test_the_owner_hears_of_each_change_once(drive):
    told = []
    with SessionLocal() as db:
        for free in (20_000, 2_900, 2_800, 3_100, 900, 850, 1_200, 1_600, 3_100, 20_000, 20_000):
            drive["free"] = free
            told.append(space.tell(db))
        assert told == [None, "low", None, None, "full", None, None, "low", None, "fine", None]
        last = db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == space.KIND).order_by(ExecutionEvent.created_at)).all()
        assert "paused all jobs" in last[1].message and "go on" in last[2].message
        assert db.scalar(select(func.count()).select_from(ExecutionEvent).where(ExecutionEvent.event_type == "notify", ExecutionEvent.message == last[1].message)) == 1
