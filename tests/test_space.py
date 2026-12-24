"""A drive that fills up: steps wait, the owner is told once, everything goes on by itself."""
import asyncio

import pytest
from sqlalchemy import delete, func, select

from agentoodle import capacity
from agentoodle.db import SessionLocal
from agentoodle.jobs import space
from agentoodle.models import ExecutionEvent
from agentoodle.orchestration import execution_manager as em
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


def test_a_step_waits_until_there_is_space(drive, monkeypatch):
    drive["free"], said, slept = 300, [], []

    async def pause(seconds):
        slept.append(seconds)
        drive["free"] = 1_200 if len(slept) < 3 else 5_000          # a little more is not enough yet

    monkeypatch.setattr(em.asyncio, "sleep", pause)
    monkeypatch.setattr(em, "add_execution_event", lambda db, kind, text, **k: said.append(text))

    class Mgr:
        task = type("T", (), {"id": None})()
        def _agent_id(self, k): return None

    asyncio.run(em.AgentExecutionManager._room_on_disk(Mgr(), "a", {"name": "Shortlister"}))
    assert len(slept) == 3 and "almost full (300 MB free)" in said[0] and "goes on" in said[1]
    said.clear()
    asyncio.run(em.AgentExecutionManager._room_on_disk(Mgr(), "a", {"name": "Shortlister"}))
    assert not said
