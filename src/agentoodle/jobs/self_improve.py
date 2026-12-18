"""The platform improves itself every day, as an ordinary job the owner can see, edit, pause or delete in Jobs.

It reviews its own last day (failed and partial jobs, lessons, learned skills, Overseer findings), researches what is
new for personal agent platforms (techniques, risks, what people ask for), rewrites its learned skills, and sends the
owner ONE short improvement report with concrete proposals. Anything that would change code, settings, permissions
or send things outside goes through the owner's approval like every other job — the constitution and the ethics
floor apply to the platform improving itself too.
"""
from __future__ import annotations

import os

from sqlalchemy import select
from sqlalchemy.orm import Session

NAME = "Daily self-improvement"
PROMPT = (
    "Improve this agent platform from its own experience. Read-only review first, then report.\n"
    "1. Review the last 24 hours: which jobs failed or were only partly done, why (use job_status and the lessons "
    "and learned skills in memory), and which tools kept failing.\n"
    "2. Research (web) what is new for personal AI agent platforms: better techniques for planning, memory, "
    "self-learning skills, desktop/browser control, safety against prompt injection, and what people ask for.\n"
    "3. Decide the 3 improvements with the highest value for the owner, each with: the problem seen, the change, "
    "how to check it worked, and the risk.\n"
    "4. Send the owner ONE short report (notify). Do not change code, settings or permissions yourself — "
    "propose them; the owner approves.")


def ensure(db: Session) -> None:
    """Create the job once (owner can then change or delete it; a deleted job is not recreated)."""
    if os.environ.get("SELF_IMPROVE_JOB", "on").lower() in {"0", "off", "false"}:
        return
    from agentoodle.models import AgentSchedule, PlatformSetting
    flag = db.get(PlatformSetting, "self_improve_job_created")
    if flag is not None or db.scalar(select(AgentSchedule).where(AgentSchedule.name == NAME)):
        return
    from agentoodle.jobs.service import define
    from agentoodle.scheduler import _advance
    job = define(db, name=NAME, prompt=PROMPT, kind="schedule", cron=os.environ.get("SELF_IMPROVE_CRON", "30 3 * * *"),
                 timezone_name=os.environ.get("TZ", "UTC"))
    job.trigger_json = {**(job.trigger_json or {}), "facts": ["platform_review"]}
    _advance(job)
    db.add(PlatformSetting(key="self_improve_job_created", value={"job_id": str(job.id)}))
    db.commit()


def upgrade(db: Session) -> None:
    """Existing installs: give the daily job its live facts (once; the owner's edits to the prompt are kept)."""
    from sqlalchemy.orm.attributes import flag_modified

    from agentoodle.models import AgentSchedule
    job = db.scalar(select(AgentSchedule).where(AgentSchedule.name == NAME))
    if job is not None and "platform_review" not in ((job.trigger_json or {}).get("facts") or []):
        job.trigger_json = {**(job.trigger_json or {}), "facts": ["platform_review"]}
        flag_modified(job, "trigger_json")
        db.commit()
