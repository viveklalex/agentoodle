from datetime import datetime, timezone
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agentoodle.scheduling.cron import trigger as cron_trigger
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import get_db
from agentoodle.core import MODE
from agentoodle.models import Agent, AgentSchedule
from agentoodle.schemas import ScheduleCreate, ScheduleRead
from agentoodle.security import require_api_key
from agentoodle.services.audit import record_audit

router = APIRouter(prefix="/api/v1/schedules", tags=["schedules"], dependencies=[Depends(require_api_key)])


def _next_run(cron_expression: str, timezone_name: str) -> datetime:
    try:
        tz = ZoneInfo(timezone_name)
        trigger = cron_trigger(cron_expression, timezone=tz)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid cron expression or timezone: {exc}") from exc
    now = datetime.now(tz)
    next_run = trigger.get_next_fire_time(None, now)
    if not next_run:
        raise HTTPException(status_code=400, detail="Could not calculate next run")
    return next_run.astimezone(timezone.utc)


@router.post("", response_model=ScheduleRead, status_code=201)
def create_schedule(payload: ScheduleCreate, db: Session = Depends(get_db)):
    ids = [str(value) for value in payload.agent_ids]
    if ids:
        found = set(db.scalars(select(Agent.id).where(Agent.id.in_(payload.agent_ids), Agent.status == "active")))
        if len(found) != len(set(payload.agent_ids)):
            raise HTTPException(status_code=400, detail="One or more assigned agents are missing or inactive")
    else:
        raise HTTPException(status_code=400, detail="At least one agent_id is required for a schedule")
    schedule = AgentSchedule(
        name=payload.name,
        cron_expression=payload.cron_expression,
        timezone=payload.timezone,
        prompt=payload.prompt,
        agent_ids=ids,
        execution_mode=MODE,
        retain_memory=payload.retain_memory,
        next_run_at=_next_run(payload.cron_expression, payload.timezone),
        enabled=True,
    )
    db.add(schedule)
    db.flush()
    record_audit(db, "schedule.created", "schedule", str(schedule.id), {"cron": schedule.cron_expression})
    db.commit()
    db.refresh(schedule)
    return schedule


@router.get("", response_model=list[ScheduleRead])
def list_schedules(db: Session = Depends(get_db)):
    return list(db.scalars(select(AgentSchedule).order_by(AgentSchedule.next_run_at.asc())))


@router.post("/{schedule_id}/disable", response_model=ScheduleRead)
def disable_schedule(schedule_id: UUID, db: Session = Depends(get_db)):
    schedule = db.get(AgentSchedule, schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")
    schedule.enabled = False
    record_audit(db, "schedule.disabled", "schedule", str(schedule.id))
    db.commit()
    db.refresh(schedule)
    return schedule


@router.post("/{schedule_id}/enable", response_model=ScheduleRead)
def enable_schedule(schedule_id: UUID, db: Session = Depends(get_db)):
    schedule = db.get(AgentSchedule, schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")
    from agentoodle.scheduling.natural_language import ONCE

    if schedule.cron_expression != ONCE:
        schedule.next_run_at = _next_run(schedule.cron_expression, schedule.timezone)
    schedule.enabled = True
    record_audit(db, "schedule.enabled", "schedule", str(schedule.id))
    db.commit()
    db.refresh(schedule)
    return schedule


@router.delete("/{schedule_id}")
def delete_schedule(schedule_id: UUID, db: Session = Depends(get_db)):
    schedule = db.get(AgentSchedule, schedule_id)
    if not schedule:
        raise HTTPException(status_code=404, detail="Schedule not found")
    schedule.enabled = False
    record_audit(db, "schedule.deleted", "schedule", str(schedule.id), {"name": schedule.name})
    db.delete(schedule)
    db.commit()
    return {"ok": True, "id": str(schedule_id), "status": "deleted"}
