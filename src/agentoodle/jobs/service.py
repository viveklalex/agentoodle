"""Jobs: the one unit of work on the platform (the UI used to call them workflows).

A job is a graph of agents (orchestration/execution_manager.py). A *job definition* (agent_schedules row) says
when it runs:

  schedule     cron or one time                          cron_expression = "0 9 * * *" | "@once"
  continuous   24/7: start again `gap_seconds` after the previous run finished      cron_expression = "@continuous"
  after        when other jobs finish (all or any; succeeded or just completed)      cron_expression = "@after"
  watch        the moment something changes that is being watched (jobs/watch.py)    cron_expression = "@watch"
  manual       only when started by hand or by an agent                              cron_expression = "@manual"

The trigger details live in agent_schedules.trigger_json. A job started by "after" receives the upstream results
in its context. Agents can start sub-jobs (job_create): the sub-job's agents are the caller's children and can only
receive the tools the caller holds. There is no fixed limit on depth or count: loops are refused and
new work waits while the machine is out of capacity (capacity.py).

Agent groups are named, persistent teams (e.g. an exploring group, a research group, an action group) whose
members jobs can reuse instead of creating new agents.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import JSON, DateTime, String, Text, Uuid, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from agentoodle.core import MODE
from agentoodle.db import Base
from agentoodle.models import Agent, AgentSchedule, Task
from agentoodle.services.execution_events import add_execution_event
from agentoodle.timeutil import now as _now
from agentoodle.whereabouts import zone

CONTINUOUS, AFTER, MANUAL, WATCH = "@continuous", "@after", "@manual", "@watch"
EVENT_DRIVEN = {CONTINUOUS, AFTER, MANUAL, WATCH}
FAR_FUTURE = datetime(9999, 1, 1, tzinfo=timezone.utc)   # keeps event-driven definitions out of the cron poll
ACTIVE = ("queued", "planning", "running", "retrying", "awaiting_approval", "cancel_requested")
MIN_CONTINUOUS_GAP = 30


class AgentGroup(Base):
    __tablename__ = "agent_groups"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    purpose: Mapped[str] = mapped_column(Text, default="")
    agent_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(120), default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


# ------------------------------------------------------------------------------------------------ definitions
def define(db: Session, *, name: str, prompt: str, kind: str = "manual", plan: dict | None = None,
           cron: str | None = None, timezone_name: str = "UTC", after: list[str] | None = None,
           after_mode: str = "all", after_need: str = "succeeded", gap_seconds: int = 300,
           group_id: str | None = None, retain_memory: bool = True, watch: dict | None = None, once: bool = False, as_it_is: bool = False,
           agent_ids: list[str] | None = None, number: uuid.UUID | None = None) -> AgentSchedule:
    """Create a job definition of any kind."""
    trigger: dict[str, Any] = {"kind": kind}
    if kind == "schedule":
        if not cron:
            raise ValueError("a scheduled job needs a cron expression")
        expr, next_run = cron, _now()
    elif kind == "continuous":
        expr, next_run = CONTINUOUS, FAR_FUTURE
        trigger["gap_seconds"] = max(MIN_CONTINUOUS_GAP, int(gap_seconds))
    elif kind == "after":
        if not after:
            raise ValueError("an 'after' job needs the jobs it waits for")
        expr, next_run = AFTER, FAR_FUTURE
        trigger.update(jobs=[str(a) for a in after], mode="any" if after_mode == "any" else "all",
                       need="completed" if after_need == "completed" else "succeeded")
    elif kind == "watch":
        if not watch:
            raise ValueError("a watching job needs what it is to watch")
        expr, next_run = WATCH, FAR_FUTURE
        trigger.update(watch=watch, once=bool(once), **({"as_it_is": True} if as_it_is else {}))
    elif kind == "manual":
        expr, next_run = MANUAL, FAR_FUTURE
    else:
        raise ValueError(f"unknown job kind {kind}")
    if group_id:
        trigger["group_id"] = str(group_id)
    job = AgentSchedule(id=number or uuid.uuid4(), name=name[:140], cron_expression=expr, timezone=timezone_name, prompt=prompt,
                        agent_ids=agent_ids or [], execution_mode=MODE, retain_memory=retain_memory, enabled=True,
                        next_run_at=next_run, plan_json=plan, trigger_json=trigger)
    db.add(job)
    db.flush()
    return job


PREVIOUS_RUN = "PREVIOUS RUN OF THIS JOB"


def job_facts(db: Session, job: AgentSchedule) -> str:
    """Continuity for a repeating job: how its previous run ended, so this run builds on it instead of repeating it.
    Same for every job; what is relevant beyond that (lessons, similar past work) is found by meaning at run time."""
    last = _latest(db, str(job.id))
    if last is None:
        return ""
    outcome = (last.error or (last.result or {}).get("final_output") or "")
    return (f"\n\n{PREVIOUS_RUN} ({last.status}, {last.finished_at or last.created_at}):\n{outcome}\n"
            "Build on it: check what changed since then, and do not repeat what it already reported. Its numbers are from then, not "
            "from now: look every one of them up again before you use it.")


def reads_only(job: AgentSchedule) -> dict[str, bool]:
    """A job that only reads says so on every run: what would change something is refused at once and never waits for a person who is asleep."""
    return {"read_only": True} if (job.trigger_json or {}).get("read_only") else {}


def enqueue(db: Session, job: AgentSchedule, *, reason: str, extra: dict | None = None, prompt_suffix: str = "") -> Task:
    """Start one run of a job definition."""
    trigger = dict(job.trigger_json or {})
    task = Task(prompt=job.prompt + prompt_suffix + job_facts(db, job), execution_mode=MODE, agent_ids=list(job.agent_ids or []),
                retain_memory=job.retain_memory, status="queued", schedule_id=job.id, plan_json=job.plan_json,
                max_attempts=3, trigger_json={"type": trigger.get("kind") or "schedule", "by": reason,
                                              "schedule_id": str(job.id), "schedule_name": job.name,
                                              **({"group_id": trigger["group_id"]} if trigger.get("group_id") else {}),
                                              **reads_only(job), **(extra or {})})
    db.add(task)
    job.last_run_at = _now()
    db.flush()
    add_execution_event(db, "job.started", f"Job started ({reason}): {job.name}", task_id=task.id,
                        details={"schedule_id": str(job.id), "reason": reason, **(extra or {})})
    return task


def _in_flight(db: Session, job_id: uuid.UUID) -> bool:
    return db.scalar(select(Task.id).where(Task.schedule_id == job_id, Task.status.in_(ACTIVE)).limit(1)) is not None


def _latest(db: Session, job_id: str) -> Task | None:
    try:
        jid = uuid.UUID(str(job_id))
    except ValueError:
        return None
    return db.scalar(select(Task).where(Task.schedule_id == jid, Task.status.not_in(ACTIVE))
                     .order_by(Task.finished_at.desc().nulls_last(), Task.created_at.desc()).limit(1))


def poll_event_driven(db: Session) -> int:
    """Start continuous and after-jobs whose moment has come. Called by the scheduler every poll."""
    started = 0
    jobs = list(db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True),
                                                       AgentSchedule.cron_expression.in_((CONTINUOUS, AFTER)))))
    for job in jobs:
        if _in_flight(db, job.id):
            continue
        trig = job.trigger_json or {}
        if job.cron_expression == CONTINUOUS:
            last = _latest(db, str(job.id))
            done_at = (last.finished_at or last.created_at) if last else None
            if done_at is not None and done_at.tzinfo is None:
                done_at = done_at.replace(tzinfo=timezone.utc)
            if done_at is None or _now() - done_at >= timedelta(seconds=int(trig.get("gap_seconds") or 300)):
                enqueue(db, job, reason="continuous")
                started += 1
        else:
            since = job.last_run_at or job.created_at
            if since is not None and since.tzinfo is None:
                since = since.replace(tzinfo=timezone.utc)
            ok_states = {"completed"} if trig.get("need", "succeeded") == "succeeded" else {"completed", "failed", "cancelled", "blocked"}
            fresh = {}
            for up in trig.get("jobs") or []:
                t = _latest(db, up)
                fin = (t.finished_at or t.created_at) if t else None
                if fin is not None and fin.tzinfo is None:
                    fin = fin.replace(tzinfo=timezone.utc)
                if t is not None and t.status in ok_states and fin is not None and (since is None or fin > since):
                    fresh[up] = t
            needed = trig.get("jobs") or []
            if needed and (len(fresh) == len(needed) if trig.get("mode", "all") == "all" else fresh):
                inputs = "\n\n".join(f"--- Result of upstream job {t.prompt[:80]!r} ({t.status}) ---\n"
                                     f"{str((t.result or {}).get('final_output') or t.result or '')}"
                                     for t in fresh.values())
                enqueue(db, job, reason="after", extra={"after_tasks": [str(t.id) for t in fresh.values()]},
                        prompt_suffix=f"\n\nInputs from the jobs this one waits for:\n{inputs}")
                started += 1
    return started


# ------------------------------------------------------------------------------------------------ the same work asked for twice
def wait_for(db: Session, t: Task, keep: uuid.UUID) -> None:
    """This job is the same work as another one: it stands in line without being begun, and gets that one's answer. It used to be cancelled, and whoever had asked the second
    time was told "stopped" and never got an answer (2026-12-26). If nothing comes of it within a day, it runs by itself."""
    t.trigger_json = {**(t.trigger_json or {}), "merged_into": str(keep)}
    t.status, t.error, t.available_at = "queued", None, _now() + timedelta(days=1)
    t.locked_by = t.locked_at = t.finished_at = None


def _waits_for_person(db: Session, t: Task) -> bool:
    """It goes on only when the person says yes. Somebody who asks for the same again gets a new try instead of waiting for that one: "Thinking" stood there for twenty minutes (2026-12-26)."""
    from agentoodle.models import ApprovalRequest

    return db.scalar(select(ApprovalRequest.id).where(ApprovalRequest.task_id == t.id, ApprovalRequest.status == "pending").limit(1)) is not None


def settle_merged(db: Session) -> int:
    """Jobs that wait for the same work in another one: they get its answer when it is there, and run themselves when it came to nothing or stands still until the person says yes. Called by the worker whenever it looks for work."""
    settled = 0
    for t in db.scalars(select(Task).where(Task.status == "queued", Task.available_at > _now(), Task.trigger_json["merged_into"].as_string().is_not(None))
                        .limit(50).with_for_update(skip_locked=True)):
        keep = db.get(Task, uuid.UUID(t.trigger_json["merged_into"]))
        if keep is not None and keep.status not in {"completed", "failed", "cancelled", "blocked"} and not _waits_for_person(db, keep):
            continue
        said = (keep.result or {}).get("final_output") if keep is not None and keep.status == "completed" and isinstance(keep.result, dict) else None
        if said:
            t.status, t.result, t.finished_at = "completed", {**keep.result, "task_id": str(t.id), "answered_by": str(keep.id)}, _now()
            add_execution_event(db, "task.completed", f"Answered by job {str(keep.id)[:8]}, which did the same work", task_id=t.id, details={"answered_by": str(keep.id)})
        else:
            t.trigger_json = {k: v for k, v in t.trigger_json.items() if k != "merged_into"}
            t.available_at = _now()
        settled += 1
    return settled


# ------------------------------------------------------------------------------------------------ sub-jobs
def stopped_above(db: Session, trigger: dict[str, Any] | None) -> bool:
    """Was a job this one works for stopped? Then its answer has nobody left to go to. Asked before every step of every agent: never load a job
    as a whole for it (the plan of a thousand agents, five times per agent)."""
    for _ in range(20):
        up = (trigger or {}).get("parent_task_id")
        above = db.execute(select(Task.status, Task.trigger_json).where(Task.id == uuid.UUID(str(up)))).first() if up else None
        if above is None:
            return False
        if above.status in {"cancel_requested", "cancelled"}:
            return True
        trigger = above.trigger_json
    return False


def pause(db: Session, t: Task, why: str = "paused by you") -> bool:
    """Hold a job where it is. The worker lets it go before its next step, and a question to the model that is under way is dropped; nothing that was done is lost."""
    if t.status not in {"running", "queued", "scheduled"} or (t.trigger_json or {}).get("merged_into"):
        return False
    t.status, t.error = "blocked", why
    add_execution_event(db, "task.paused", "Paused; it goes on from here when it is resumed", task_id=t.id, details={"why": why})
    return True


def resume(db: Session, t: Task, by: str = "you") -> bool:
    """On from where it was. One the worker has not let go of yet simply goes on."""
    if t.status != "blocked":
        return False
    t.status, t.error, t.available_at, t.attempts = "running" if t.locked_by else "queued", None, _now(), 0
    add_execution_event(db, "task.resumed", "It goes on from where it was", task_id=t.id, details={"by": by})
    return True


def end(db: Session, t: Task, by: str = "you") -> bool:
    """Stop it for good."""
    if t.status in {"completed", "failed", "cancelled"}:
        return False
    if t.status in {"running", "cancel_requested"} or t.locked_by:
        t.status = "cancel_requested"
    else:
        t.status, t.finished_at = "cancelled", _now()
    t.error = "stopped by you" if by == "you" else f"stopped by {by}"
    add_execution_event(db, "task.stop_requested", "It is to stop", task_id=t.id, details={"by": by}, level="warning")
    return True


def find(db: Session, number: str) -> Task | None:
    """A job by its number, whole or the short form the platform shows (7b5d26b4), when only one job begins that way."""
    said = str(number or "").strip().lstrip("#").lower()
    try:
        return db.get(Task, uuid.UUID(said))
    except ValueError:
        pass
    if not re.fullmatch(r"[0-9a-f][0-9a-f-]{5,35}", said):
        return None
    hits = [i for i in db.scalars(select(Task.id).order_by(Task.created_at.desc()).limit(5000)) if str(i).startswith(said)]
    return db.get(Task, hits[0]) if len(hits) == 1 else None


def _cause(error: str) -> str:
    """The reason without what differs from job to job (which agent, which job, which path), so equal causes can be counted."""
    text = " ".join(str(error or "").split())
    inner = re.search(r"did not succeed: [^(]{1,120}\((?:failed|blocked|cancelled|skipped): (.+)", text)
    text = inner.group(1) if inner else text
    parts = [p.strip() for p in re.split(r"[.:;(—\n]", text) if p.strip()] or ["no reason was recorded"]
    return (parts[0] if " " in parts[0] or len(parts) == 1 else f"{parts[0]}: {parts[1]}")[:90]      # "Stopped" alone says nothing


def _stopped(times: int, before: int, since: int) -> bool:
    """Did something that went wrong `times` in `before` tries stop, when it did not come back in `since` more? Yes when that would be luck in less
    than one case in twenty. So a frequent fault counts as gone soon, and a rare one, or one out of few tries, only after a long time."""
    return (1 - times / (before + 2)) ** since < 0.05


def _tool_error(details: dict[str, Any]) -> tuple[str, bool]:
    """(why a tool call did not succeed, was it held back by a rule of the platform and never ran)."""
    shown = str(details.get("result_preview") or "")
    m = re.search(r'\\?"(?:error|answer)\\?":\s*\\?"(.+?)(?:\\?"\s*[,}]|$)', shown)
    if rule := re.search(r'"blocked_by": "(\w+)"', shown):
        return rule.group(1), True
    m = m or re.search(r'"content": \["(.+?)(?<!\\)"', shown)               # tools of other servers put the reason there
    return re.sub(r"\\+", r"\\", (m.group(1) if m else str(details.get("error") or "")).split("\\n")[0]), bool(re.search(r'"(not_run|grounding)":', shown))


def overview(db: Session, hours: int = 24) -> dict[str, Any]:
    """What really happened lately, counted from the records: jobs by outcome, why they failed, what kept failing.
    Before this, an agent asked to review the last day had no way to see it, and wrote about its own run instead.
    Each cause is counted by itself, and what stopped stands apart: with a total and the last error of a tool, the nightly review took one missing
    permission for the reason of 65 failed searches, of which 54 had another reason that was mended hours before."""
    from agentoodle.cognition.scrub import scrub
    from agentoodle.models import ExecutionEvent

    hours = max(1, min(int(hours or 24), 24 * 30))
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    line = lambda text, n: scrub(" ".join(str(text or "").split()))[:n]  # noqa: E731
    counts: dict[str, int] = {}
    failed, partial, refused, done, by_itself = [], [], [], [], 0
    days: dict[str, dict[str, int]] = {}
    here = ZoneInfo(zone())
    causes: dict[str, list[str]] = {}
    now, ended, seen = datetime.now(timezone.utc), [], {}
    aware = lambda t: t if t.tzinfo else t.replace(tzinfo=timezone.utc)  # noqa: E731
    ago = lambda t: round((now - t).total_seconds() / 3600, 1)  # noqa: E731
    for t, output in db.execute(select(Task, func.coalesce(Task.result["final_output"].as_string(), "")).where(Task.created_at > since).order_by(Task.created_at.desc())):
        counts[t.status] = counts.get(t.status, 0) + 1
        day = days.setdefault(aware(t.created_at).astimezone(here).strftime("%a %d %b %Y"), {"all": 0})
        day["all"] += 1
        day[t.status] = day.get(t.status, 0) + 1
        entry = {"job_id": str(t.id)[:8], "about": line(t.prompt, 110)}
        if t.status in {"failed", "blocked", "completed"}:
            ended.append(aware(t.created_at))
        if t.status in {"failed", "blocked"}:
            why, cause = line(t.error or output, 260), _cause(t.error or output)
            if cause.lower().startswith("the owner refused"):          # the owner's decision is no fault of the platform
                refused.append({**entry, "why": why})
                continue
            failed.append({**entry, "why": why})
            causes.setdefault(cause, []).append(entry["job_id"])
            seen.setdefault(cause, aware(t.created_at))
        elif t.status == "completed" and (output.startswith("⚠") or not output.strip()):
            partial.append({**entry, "why": line(output, 200) or "it finished without an answer"})
        elif t.status == "completed":
            kind = (t.trigger_json or {}).get("type")
            if kind == "overseer":                                     # looks into the platform itself; nobody asked for them
                by_itself += 1
            else:
                done.append({**entry, "when": aware(t.finished_at or t.created_at).astimezone(here).strftime("%a %d %b %Y %H:%M"), **({"on_schedule": True} if kind == "schedule" else {})})
    faults: dict[tuple[str, str], dict[str, Any]] = {}
    held: dict[tuple[str, str], dict[str, Any]] = {}
    for e in db.scalars(select(ExecutionEvent).where(ExecutionEvent.event_type == "tool.failed", ExecutionEvent.created_at > since)
                        .order_by(ExecutionEvent.created_at.desc()).limit(3000)):
        d = e.details if isinstance(e.details, dict) else {}
        error, by_rule = _tool_error(d)
        cause = re.sub(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b|\d{4,}", "N", line(_cause(error), 90))          # window 1250208 or 790302 is gone: one cause
        row = (held if by_rule else faults).setdefault((str(d.get("tool") or "?"), cause), {"times": 0, "jobs": [], "last": aware(e.created_at), "error": line(error, 180)})
        row["times"] += 1
        row["jobs"] += [j for j in [str(e.task_id)[:8]] if j not in row["jobs"]]
    calls: dict[str, list[datetime]] = {}
    for tool, at in db.execute(select(ExecutionEvent.details["tool"].as_string(), ExecutionEvent.created_at).where(
            ExecutionEvent.event_type == "tool.completed", ExecutionEvent.created_at > since)):
        calls.setdefault(str(tool or "?"), []).append(aware(at))
    gone, causes_now, tools_now, over = [], [], [], set()
    for cause, ids in sorted(causes.items(), key=lambda kv: -len(kv[1])):
        later = sum(at > seen[cause] for at in ended)
        if _stopped(len(ids), len(ended) - later, later):
            gone.append(f"{cause}: {len(ids)} job(s), the last {ago(seen[cause])} hours ago, and none of the {later} jobs since")
            over.update(ids)
        else:
            causes_now.append({"cause": cause, "jobs": len(ids), "examples": ids[:4], "last": f"{ago(seen[cause])} hours ago; {later} other jobs ended since and did not have it"})
    for (tool, cause), v in sorted(faults.items(), key=lambda kv: (-len(kv[1]["jobs"]), -kv[1]["times"])):
        later = sum(at > v["last"] for at in calls.get(tool, []))
        if _stopped(v["times"], v["times"] + len(calls.get(tool, [])) - later, later):
            gone.append(f"{tool}, {cause}: {v['times']} time(s), the last {ago(v['last'])} hours ago, and none in the {later} calls since")
        else:
            tools_now.append({"tool": tool, "times": v["times"], "in_jobs": len(v["jobs"]), "examples": v["jobs"][:3], "error": v["error"] or cause,
                              "last": f"{ago(v['last'])} hours ago; {later} calls of this tool went well since"})
    return {"ok": True, "hours": hours, "jobs_by_status": counts,
            "all_jobs_by_day_they_were_asked": days,             # counted by eye from the list below, 88 jobs of a day became 7 in a chart (2026-12-26)
            "done_newest_first": done, "done_by_the_platform_for_itself": by_itself,      # an agent asked what was done last had only the failures here, and named work of the day before (2026-12-26)
            "causes_most_frequent_first": causes_now[:10],
            "tools_that_failed_most_affected_jobs_first": tools_now[:10],
            "already_solved_nothing_to_do": gone[:8],          # only a line each: with numbers and examples a small model proposed to mend them again
            "rules_that_worked_as_intended": [f"{tool} held back {v['times']} time(s) by the rule: {rule}" for (tool, rule), v in sorted(held.items(), key=lambda kv: -kv[1]["times"])[:6]],
            "failed_jobs": [f for f in failed if f["job_id"] not in over][:20], "refused_by_the_owner": refused[:10], "partly_done_jobs": partial[:10],
            "note": "The lists below the counts leave out jobs the platform did for itself: take numbers from the counts, and any other count from the tool data with activity: true. Each error is counted by itself. What stands under already_solved_nothing_to_do has not come back since: no problem of today. "
                    "What stands under rules_that_worked_as_intended is a protection, no fault."}


def job_status(db: Session, job_id: str = "", hours: int = 24) -> dict[str, Any]:
    if not str(job_id or "").strip():
        return overview(db, hours)
    task = find(db, job_id)
    if task is None:
        recent = [{"job_id": str(t.id), "status": t.status, "about": " ".join((t.prompt or "").split())[:100]}
                  for t in db.scalars(select(Task).order_by(Task.created_at.desc()).limit(8))]
        return {"ok": False, "error": f"There is no job with the number {str(job_id)[:60]}. For the counted record of all jobs of the last hours "
                                      "call job_status again without job_id.", "latest_jobs": recent}
    result = task.result or {}
    return {"ok": True, "job_id": str(task.id), "status": task.status, "asked": task.prompt,
            "result": str(result.get("final_output") or "") if task.status not in ACTIVE else None,
            "error": task.error}


def own_jobs(db: Session, agent: Agent, job_id: str = "", hours: int = 24, here: Any = None) -> dict[str, Any]:
    """The same for an agent that does not lead the whole platform: the jobs it may see (evomind/access.py), and that there is more is said."""
    from agentoodle.evomind import access

    if str(job_id or "").strip():
        task = find(db, job_id)
        return job_status(db, job_id) if task is not None and access.sees_job(db, agent, task, here) else {"ok": False, "error": f"There is no job {str(job_id)[:60]} that you may see. You see those you or your helpers led."}
    since = datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours or 24)))
    return {"ok": True, "jobs": [{"job_id": str(t.id), "status": t.status, "asked": t.prompt, "error": t.error} for t in db.scalars(select(Task).where(Task.created_at > since).order_by(Task.created_at.desc())) if access.sees_job(db, agent, t, here)],
            "note": "Only jobs you or your helpers led, and those of agents you were allowed to see."}


# ------------------------------------------------------------------------------------------------ groups
def group_members(db: Session, group_id: str) -> list[Agent]:
    g = db.get(AgentGroup, uuid.UUID(str(group_id)))
    if g is None:
        return []
    ids = [uuid.UUID(i) for i in g.agent_ids or []]
    return [a for a in db.scalars(select(Agent).where(Agent.id.in_(ids))) if a.status == "active"] if ids else []
