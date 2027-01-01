from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.interval import IntervalTrigger
from agentoodle.scheduling.cron import trigger as cron_trigger
from sqlalchemy import select

from agentoodle.config import get_settings
from agentoodle.core import MODE
from agentoodle.db import PlatformSession, init_db
from agentoodle.models import AgentSchedule, Task
from agentoodle.scheduling.natural_language import ONCE
from agentoodle.services.execution_events import add_execution_event
from agentoodle.services.audit import record_audit
from agentoodle.services.agents import seed_default_agents

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("agentoodle.scheduler")


def _advance(schedule: AgentSchedule) -> None:
    if schedule.cron_expression == ONCE:
        schedule.enabled = False
        return
    try:
        tz = ZoneInfo(schedule.timezone or "UTC")      # not stored yet: the default is set on saving
        trigger = cron_trigger(schedule.cron_expression, timezone=tz)
        next_fire = trigger.get_next_fire_time(None, datetime.now(tz))
        schedule.next_run_at = next_fire.astimezone(timezone.utc) if next_fire else schedule.next_run_at
    except (ValueError, ZoneInfoNotFoundError):
        schedule.enabled = False


def poll_due_schedules() -> int:
    now = datetime.now(timezone.utc)
    created = 0
    with PlatformSession.begin() as db:
        stmt = (
            select(AgentSchedule)
            .where(AgentSchedule.enabled.is_(True), AgentSchedule.next_run_at <= now,
                   AgentSchedule.cron_expression.not_in(("@continuous", "@after", "@manual", "@watch")))
            .order_by(AgentSchedule.next_run_at.asc())
            .limit(50)
            .with_for_update(skip_locked=True)
        )
        schedules = list(db.scalars(stmt))
        for schedule in schedules:
            if schedule.execution_mode == "notify":
                # A reminder: check its task, notify, record the outcome. No agent or LLM is involved.
                from agentoodle.scheduling.reminders import fire

                fire(db, schedule, now)
                created += 1
                continue
            # Frequent schedules (e.g. every 5 minutes) must not pile up runs: skip a firing while the
            # previous run of the same schedule is still queued or running, and move to the next slot.
            in_flight = db.scalar(select(Task.id).where(Task.schedule_id == schedule.id,
                                                         Task.status.in_(("queued", "running", "retrying"))).limit(1))
            if in_flight is not None:
                _advance(schedule)
                add_execution_event(db, "schedule.skipped", f"Skipped {schedule.name}: previous run still in progress",
                                    task_id=in_flight, level="warning", details={"schedule_id": str(schedule.id)})
                continue
            plan = schedule.plan_json
            cog = plan.get("cognition") if isinstance(plan, dict) and set(plan) == {"cognition"} else None
            from agentoodle.jobs.service import job_facts, reads_only
            scheduled_task = Task(
                    prompt=schedule.prompt + job_facts(db, schedule),
                    execution_mode=MODE,
                    agent_ids=list(schedule.agent_ids or []),
                    retain_memory=schedule.retain_memory,
                    status="queued",
                    schedule_id=schedule.id,
                    plan_json=None if cog else plan,      # a monitor workflow carries context, not a plan
                    max_attempts=3,
                    trigger_json={**(cog or {}), "type": "schedule", "by": "scheduler", "schedule_id": str(schedule.id),
                                  "schedule_name": schedule.name, "cron": schedule.cron_expression, **reads_only(schedule),
                                  "fired_for": schedule.next_run_at.isoformat() if schedule.next_run_at else None},
                )
            db.add(scheduled_task)
            db.flush()
            add_execution_event(db, "task.scheduled", f"Scheduled workflow triggered: {schedule.name}", task_id=scheduled_task.id, details={"schedule_id": str(schedule.id)})
            previous_fire = schedule.next_run_at
            if schedule.cron_expression == ONCE:
                schedule.enabled = False  # one-time job: done after this run
                schedule.last_run_at = now
                record_audit(db, "schedule.triggered", "schedule", str(schedule.id))
                created += 1
                continue
            try:
                tz = ZoneInfo(schedule.timezone or "UTC")      # not stored yet: the default is set on saving
                trigger = cron_trigger(schedule.cron_expression, timezone=tz)
                previous_local = previous_fire.replace(tzinfo=timezone.utc).astimezone(tz)
                next_fire = trigger.get_next_fire_time(previous_local, datetime.now(tz))
                if next_fire is None:
                    schedule.enabled = False
                else:
                    schedule.next_run_at = next_fire.astimezone(timezone.utc)
            except (ValueError, ZoneInfoNotFoundError):
                schedule.enabled = False
                logger.exception("Disabling invalid schedule %s", schedule.id)
            schedule.last_run_at = now
            record_audit(db, "schedule.triggered", "schedule", str(schedule.id))
            created += 1
    with PlatformSession.begin() as db:
        from agentoodle.jobs.service import poll_event_driven

        created += poll_event_driven(db)
    with PlatformSession.begin() as db:
        from agentoodle.overseer import calendar

        calendar.tell(db)
    if created:
        logger.info("Enqueued %s scheduled task(s)", created)
    return created


def _purge_memory() -> None:
    """What is over or was let go of 30 days ago is deleted, and EvoMind puts its patches in order. Every 30 minutes here and nowhere else: the worker did it
    every minute between the jobs, and nothing else could run in it meanwhile (up to 14 seconds, 2026-12-30)."""
    from agentoodle.evomind.work import purge_expired

    try:
        with PlatformSession() as db:
            removed = purge_expired(db)
            db.commit()
        if removed:
            logger.info("EvoMind consolidation expired %s item(s)", removed)
    except Exception as exc:  # noqa: BLE001
        logger.warning("EvoMind consolidation failed: %s", exc)


def _write_minutes() -> None:
    import asyncio

    from agentoodle.activities import ask
    from agentoodle.overseer import meeting

    asyncio.run(meeting.tidy(ask))


def run() -> None:
    init_db()
    with PlatformSession() as db:
        seed_default_agents(db)
    settings = get_settings()
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        poll_due_schedules,
        trigger=IntervalTrigger(seconds=settings.scheduler_poll_seconds),
        id="poll-postgres-schedules",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(_purge_memory, trigger=IntervalTrigger(minutes=30), id="purge-expired-memory",
                      replace_existing=True, max_instances=1, coalesce=True)
    from agentoodle.governance import stopped_by_supervisor

    from agentoodle.evomind.house import round_ as keep_the_memory

    scheduler.add_job(_write_minutes, trigger=IntervalTrigger(minutes=2), id="minutes-of-meetings", replace_existing=True, max_instances=1, coalesce=True)

    scheduler.add_job(keep_the_memory, trigger=IntervalTrigger(minutes=5), id="keep-the-memory", replace_existing=True, max_instances=1, coalesce=True)
    from agentoodle.perception.connect import round_ as take_in

    scheduler.add_job(take_in, trigger=IntervalTrigger(minutes=30), id="take-in", replace_existing=True, max_instances=1, coalesce=True, next_run_time=datetime.now(timezone.utc) + timedelta(minutes=3))
    scheduler.add_job(stopped_by_supervisor, trigger=IntervalTrigger(seconds=30), id="supervise-background", replace_existing=True, max_instances=1, coalesce=True)
    logger.info("Scheduler started; PostgreSQL is the persistent schedule store")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        scheduler.shutdown(wait=False)


if __name__ == "__main__":
    run()
