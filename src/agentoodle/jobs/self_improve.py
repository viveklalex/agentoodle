"""The platform improves itself, as an ordinary job the owner can see, edit, switch on or delete in Jobs. It is delivered switched off: nothing the owner did not start works by itself (2026-12-31).

It reviews its own last day (failed and partial jobs, lessons, learned skills, Overseer findings), researches what is
new for personal agent platforms (techniques, risks, what people ask for), and sends the
owner ONE short improvement report with concrete proposals. Anything that would change code, settings, permissions
or send things outside goes through the owner's approval like every other job — the constitution and the ethics
floor apply to the platform improving itself too.
"""
from __future__ import annotations

import hashlib
import os

from sqlalchemy import select
from sqlalchemy.orm import Session

NAME = "Daily self-improvement"
PROMPT = (
    "Improve this agent platform from its own experience. Read-only review first, then report.\n"
    "1. Read the record of the jobs (tool memory, action jobs): it is the counted record of the last 24 hours, the biggest cause and the "
    "worst tool first. What stands there as already solved, or as held back by a rule, is no problem of today and nothing to improve. Look at one job of each of the first two with its number.\n"
    "2. For the cause or tool that hit the most jobs, search the web for how others solve exactly that, and read the pages you use. Then one search "
    "for what is new for personal AI agents.\n"
    "3. Decide up to 3 improvements with the highest value for the owner, each with: the problem seen (how many times, in which jobs, when last), its "
    "cause in the words of the record, the change, how to check it worked, and the risk. No problem without a number from the record; one good "
    "improvement is better than three, and when nothing that matters still happens, say so.\n"
    "4. Your answer is the report: short, the improvements first. The owner gets it by itself, so send nothing. Do not change code, settings or permissions yourself — "
    "propose them; the owner approves.")


_EARLIER = {"585af26b7c099eae", "a9b6dc2eee2a506a", "e2fa97b47e08e764", "129d36644d6e3fd8", "5163a3d79e460fec"}                                             # the texts this job was delivered with before, by fingerprint


def ensure(db: Session) -> None:
    """Create the job once (owner can then change or delete it; a deleted job is not recreated)."""
    if os.environ.get("SELF_IMPROVE_JOB", "on").lower() in {"0", "off", "false"}:
        return
    from agentoodle.models import AgentSchedule, PlatformSetting
    kept = db.scalar(select(AgentSchedule).where(AgentSchedule.name == NAME))
    if kept is not None and hashlib.sha256((kept.prompt or "").encode()).hexdigest()[:16] in _EARLIER:
        kept.prompt = PROMPT                                  # the owner never changed the text: it follows the platform
        db.commit()
    if kept is not None and kept.prompt == PROMPT and not (kept.trigger_json or {}).get("read_only"):
        kept.trigger_json = {**(kept.trigger_json or {}), "read_only": True}
        db.commit()
    if kept is not None and db.get(PlatformSetting, "self_improve_job_off") is None:           # once: who switches it on again has decided so
        db.add(PlatformSetting(key="self_improve_job_off", value={"was_on": kept.enabled}))
        kept.enabled = False
        db.commit()
    flag = db.get(PlatformSetting, "self_improve_job_created")
    if flag is not None or db.scalar(select(AgentSchedule).where(AgentSchedule.name == NAME)):
        return
    from agentoodle.jobs.service import define
    from agentoodle.scheduler import _advance
    job = define(db, name=NAME, prompt=PROMPT, kind="schedule", cron=os.environ.get("SELF_IMPROVE_CRON", "30 3 * * *"),
                 timezone_name=os.environ.get("TZ", "UTC"))
    job.trigger_json = {**(job.trigger_json or {}), "read_only": True}
    _advance(job)
    job.enabled = False
    db.add(PlatformSetting(key="self_improve_job_off", value={"was_on": False}))
    db.add(PlatformSetting(key="self_improve_job_created", value={"job_id": str(job.id)}))
    db.commit()

