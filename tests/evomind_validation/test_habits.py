"""Validation tests for EvoMind Privacy-Safe Habit-to-Workflow Detector & Screen-Time Nudges."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from agentoodle.db import Base
from agentoodle.evomind import habits
from agentoodle.models import AgentSchedule, Task
from agentoodle.overseer.models import OverseerEvent


def _db():
    eng = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(eng)
    return sessionmaker(bind=eng, autoflush=False, expire_on_commit=False)()


def test_detects_repeated_tasks_and_automates_to_real_schedule():
    db = _db()
    now = datetime.now(timezone.utc).replace(hour=9, minute=10, second=0, microsecond=0)
    for d in (1, 2, 3):
        db.add(Task(
            prompt="Check Hacker News top AI stories",
            status="completed",
            created_at=now - timedelta(days=d),
            trigger_json={"type": "chat"},
        ))
    # Scheduled/quiet jobs must NOT count as manual habits
    for d in (1, 2, 3, 4):
        db.add(Task(
            prompt="Internal watchdog ping",
            status="completed",
            created_at=now - timedelta(days=d),
            trigger_json={"type": "schedule", "quiet": True},
        ))
    db.commit()

    res = habits.detect_habits(db, min_days=3, days=14, tz_name="UTC")
    assert res["ok"] and len(res["routines"]) == 1
    r = res["routines"][0]
    assert r["source"] == "tasks"
    assert r["distinct_days"] == 3
    assert r["cron"] == "0 9 * * *"

    # 1-click automate creates a real AgentSchedule row
    auto = habits.automate_habit(
        db,
        habit_id=r["habit_id"],
        name=r["suggested_name"],
        prompt=r["suggested_prompt"],
        cron=r["cron"],
        timezone_name="UTC",
    )
    db.commit()
    assert auto["ok"] is True
    scheds = db.scalars(select(AgentSchedule)).all()
    assert len(scheds) == 1 and scheds[0].cron_expression == "0 9 * * *"

    # Re-scan hides the automated routine and lists it under `automated`
    res2 = habits.detect_habits(db, min_days=3, days=14, tz_name="UTC")
    assert res2["routines"] == []
    assert len(res2["automated"]) == 1


def test_activitywatch_privacy_and_instagram_overuse_nudge_and_dismiss():
    db = _db()
    now = datetime.now(timezone.utc)
    # Masked title_hashes only (allow_titles OFF): must NOT emit title-based routines,
    # MUST still emit Instagram overuse nudge (95 min >= 60 min threshold).
    db.add(OverseerEvent(
        source="activitywatch",
        kind="activity.summary",
        ts=now,
        data={"apps_minutes": {"Instagram": 95, "VSCode": 90}, "title_hashes": ["abc1234567"]},
    ))
    # Opt-in allow_titles ON across 3 distinct days for Hacker News
    for d in (1, 2, 3):
        db.add(OverseerEvent(
            source="activitywatch",
            kind="activity.summary",
            ts=now - timedelta(days=d),
            data={"apps_minutes": {"msedge.exe": 20}, "titles": ["Hacker News - Microsoft Edge"]},
        ))
    # Instagram appearing on 3 days with allow_titles ON must NOT be proposed as an automated briefing
    for d in (1, 2, 3):
        db.add(OverseerEvent(
            source="activitywatch",
            kind="activity.summary",
            ts=now - timedelta(days=d),
            data={"apps_minutes": {"Instagram": 25}, "titles": ["Instagram - Reels"]},
        ))
    db.commit()

    res = habits.detect_habits(db, min_days=3, days=14, nudge_minutes=60, tz_name="UTC")
    # Only Hacker News is proposed as a briefing routine (Instagram skipped from automation!)
    assert [r["title"] for r in res["routines"]] == ["Daily Hacker News briefing"]
    # Instagram (95 >= 60) triggers nudge; VSCode (90 < 120 non-social 2x threshold) does NOT spam!
    assert len(res["nudges"]) == 1
    assert res["nudges"][0]["app"] == "Instagram"
    assert res["nudges"][0]["minutes_today"] == 95.0

    # Dismiss persists across rescans
    habits.dismiss_habit(db, res["nudges"][0]["nudge_id"])
    habits.dismiss_habit(db, res["routines"][0]["habit_id"])
    db.commit()
    res2 = habits.detect_habits(db, min_days=3, days=14, nudge_minutes=60, tz_name="UTC")
    assert res2["nudges"] == [] and res2["routines"] == []
