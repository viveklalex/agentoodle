from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from agentoodle.agents.factory import agent_factory
from agentoodle.agents.subagent_manager import subagent_manager
from agentoodle.activity.manager import activity_manager
from agentoodle.models import AgentSchedule, ApprovalRequest, Task
from agentoodle.planning.prompt_planner import prompt_planner
from agentoodle.scheduling.natural_language import natural_language_scheduler
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event
from agentoodle.timeutil import now
from agentoodle.workflow.engine import plan_summary, topological_levels
from agentoodle.whereabouts import zone

logger = logging.getLogger(__name__)


class PlanSubmissionService:
    async def submit(self, db: Session, prompt: str, timezone_name: str | None = None,
                     run_now: bool | None = None, retain_memory: bool = True,
                     resource_context: list[dict[str, Any]] | None = None,
                     tool_scopes: dict[str, dict[str, Any]] | None = None,
                     trigger: dict[str, Any] | None = None, definition: dict[str, Any] | None = None,
                     schedule_override: dict[str, Any] | None = None, again: Task | None = None,
                     talk: list[dict[str, str]] | None = None, found: list[dict[str, Any]] | None = None) -> Task:
        """`again`: a job that waited for a connection is planned anew, as the same job. `found`: what the chat looked up for this request."""
        # Platform ethics boundary: reviewed before any agent exists (overseer/ethics.py). No plan can lower it.
        import os as _os

        from agentoodle.overseer.ethics import EthicsRefusal, review_goal

        import asyncio as _asyncio

        from agentoodle.planning import brief as briefing

        before = briefing.said_before(talk) or ((again.plan_json or {}).get("talk") if again is not None else "") or ""

        async def _no_review() -> dict[str, Any]:
            return {"allowed": True, "checked": False, "reason": "disabled"}

        async def _plan() -> dict[str, Any]:
            if definition is not None:
                from agentoodle.planning.prompt_planner import definition_to_plan

                return definition_to_plan(definition, timezone_name or zone(), run_now)
            async def may_look() -> bool:                    # the web is asked only for a request that passed the review, and while the web tool is on
                return bool((await _asyncio.shield(review))["allowed"]) and any(t["name"] == "web" for t in prompt_planner._tool_catalog())

            from agentoodle.llm.facts import clock_line

            known = "\n\n".join(filter(None, [before, briefing.looked_up(found, clock_line(timezone_name or zone()))]))
            made = await prompt_planner.plan(prompt, timezone_name=timezone_name, run_now=run_now, resource_context=resource_context, may_look=may_look,
                                             **({"brief": briefing.for_agents({"talk": known})} if known else {}))
            keeps = before if made.get("schedule") else known          # a job that comes back looks for itself each time
            return {**made, **({"talk": keeps} if keeps else {})}

        # The ethics review and the planner do not depend on each other, so they run at the same time (one model
        # wait instead of two). Nothing is created until both finish, and a refusal always wins: the plan is dropped.
        review = _asyncio.ensure_future(review_goal(prompt) if _os.environ.get("ETHICS_REVIEW", "on").lower() != "off" else _no_review())
        verdict, plan = await _asyncio.gather(review, _plan(), return_exceptions=True)
        if isinstance(verdict, BaseException):
            raise verdict
        if not verdict["allowed"]:
            raise EthicsRefusal(verdict)
        if isinstance(plan, BaseException):
            raise plan
        if schedule_override:
            # A saved workflow's schedule wins over whatever the planner inferred from the text.
            plan["schedule"] = dict(schedule_override)
            plan["run_now"] = False
        if resource_context:
            # Store identifiers and schemas only. Never persist connector credentials into plan JSON.
            plan["resources"] = resource_context
        subagent_manager.validate_plan(plan["agents"])
        levels = topological_levels(plan["agents"])
        summary = plan_summary(plan)
        plan["summary_stats"] = summary
        if again is not None:
            db.refresh(again)
            if again.status != "needs_configuration":          # stopped by the person while it was planned
                return again
        task = again or Task(prompt=prompt, execution_mode="dag", retain_memory=retain_memory, max_attempts=3)
        task.agent_ids, task.status, task.plan_json, task.error = [], "planning", plan, None
        task.trigger_json = {**{k: v for k, v in (trigger or {"type": "api"}).items() if k != "waits_for"},
                             "ethics": {"checked": verdict.get("checked"), "reason": verdict.get("reason", "")[:200]}}
        db.add(task)
        db.flush()
        if again is None:
            activity_manager.record_prompt(db, prompt, task.id)
            from agentoodle import taint
            from agentoodle.orchestration.engine import _logged

            for f in found or []:                              # in the record of the job, so that what came from outside counts as read by it
                activity_manager.record(db, "tool.completed", f"Tool completed: {f['tool']} (before the job)", task_id=task.id,
                                        details={"tool": f["tool"], "ok": True, "arguments": f["arguments"], "before_the_job": True, **_logged(f["result"], task.id)})
                taint.remember(db, task.id, f["tool"], f["arguments"], f["result"])
        add_execution_event(db, "plan.created", "Workflow definition imported" if definition is not None else "The model made a workflow plan", task_id=task.id,
                            details={"summary": plan.get("summary"), **summary, "planner_model": plan.get("planner_model")})

        if plan.get("brief"):
            add_execution_event(db, "plan.briefing", "The orchestrator thought the request through" + (" and looked something up" if plan["brief"].get("looked_up") else ""),
                                task_id=task.id, details=plan["brief"])

        spec = plan.get("schedule") or {}
        if spec.get("kind") == "reminder" and not schedule_override:
            # A reminder is only a notification at its times: the scheduler fires it without agents or a model.
            from agentoodle.scheduling import reminders
            from agentoodle.scheduling.natural_language import ONCE

            created = reminders.create(
                db, str(spec.get("message") or plan.get("summary") or prompt), when=spec.get("run_at") or None,
                repeat_cron=None if spec.get("run_at") or spec.get("cron_expression") == ONCE else spec.get("cron_expression"),
                tz=spec.get("timezone"), title=str(spec.get("description") or "Reminder")[:120], task_id=str(task.id))
            if created.get("ok"):
                task.status = "completed"
                task.finished_at = datetime.now(timezone.utc)
                task.result = {"final_output": f"Reminder set: \"{created.get('message', spec.get('message', ''))}\" — "
                                               f"{spec.get('description') or created.get('repeats') or ''}. Next: {created.get('due_local', '')}. "
                                               "It appears as a notification; you can cancel it in Schedules.",
                               "reminder": created}
                add_execution_event(db, "reminder.created", task.result["final_output"], task_id=task.id, details=created)
                db.commit()
                db.refresh(task)
                return task
            plan["unmet_requirements"] = [*plan.get("unmet_requirements", []), f"Reminder not created: {created.get('error')}"]

        agent_ids_by_key = await agent_factory.materialize_in_turns(db, task.id, plan, tool_scopes=tool_scopes)
        for node in plan["agents"]:
            node["agent_id"] = str(agent_ids_by_key[node["key"]])
        plan["agent_id_map"] = {key: str(value) for key, value in agent_ids_by_key.items()}
        task.agent_ids = [str(agent_ids_by_key[node["key"]]) for node in plan["agents"]]
        # `plan` is the same object already flushed on the task and was mutated in place.
        # SQLAlchemy does not detect in-place JSON mutation, so without flag_modified the
        # agent_id mapping is never persisted and every workflow fails to execute.
        task.plan_json = plan
        flag_modified(task, "plan_json")

        if plan.get("schedule"):
            schedule_spec = plan["schedule"]
            next_run = natural_language_scheduler.next_run(schedule_spec["cron_expression"], schedule_spec.get("timezone") or zone(),
                                                           schedule_spec.get("run_at"))
            schedule = AgentSchedule(
                name=str(plan.get("summary") or "Agentoodle scheduled workflow")[:140],
                cron_expression=schedule_spec["cron_expression"],
                timezone=schedule_spec.get("timezone") or zone(),
                prompt=prompt,
                agent_ids=task.agent_ids,
                execution_mode="dag",
                retain_memory=retain_memory,
                enabled=False,
                next_run_at=next_run,
                plan_json=plan,
            )
            db.add(schedule)
            db.flush()
            task.schedule_id = schedule.id
            add_execution_event(db, "schedule.proposed", f"Schedule proposed: {schedule_spec.get('description', schedule.cron_expression)}",
                                task_id=task.id, details={"schedule_id": str(schedule.id), **schedule_spec})

        pending = list(db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id,
                                                                 ApprovalRequest.status == "pending")))
        if plan.get("unmet_requirements"):
            task.status = "needs_configuration"
            task.error = "Connect required integrations before execution: " + "; ".join(plan["unmet_requirements"])
            if definition is None and schedule_override is None:
                from agentoodle.integrations.mcp_bridge import mcp_bridge

                task.trigger_json = {**task.trigger_json, "waits_for": {
                    "servers": sorted(set(mcp_bridge.servers) - mcp_bridge.connected()), "tries": int(((trigger or {}).get("waits_for") or {}).get("tries") or 0) + 1,
                    "ask": {"timezone_name": timezone_name, "run_now": run_now, "tool_scopes": tool_scopes}}}
            if task.schedule_id:
                schedule = db.get(AgentSchedule, task.schedule_id)
                if schedule:
                    schedule.enabled = False
            add_execution_event(db, "plan.needs_configuration", "Workflow requires integrations that are not connected",
                                task_id=task.id, level="warning", details={"unmet_requirements": plan["unmet_requirements"],
                                                                           "pending_approvals": len(pending)})
        elif pending:
            task.status = "awaiting_approval"
            task.error = None
            add_execution_event(db, "approval.pending", f"Waiting for {len(pending)} tool permission approval(s)",
                                task_id=task.id, details={"approval_count": len(pending)})
        else:
            task.status = "queued" if plan.get("run_now", True) else "scheduled"
            if task.schedule_id:
                from agentoodle.scheduling.reminders import replace_same

                schedule = db.get(AgentSchedule, task.schedule_id)
                schedule.enabled = True
                if replaced := replace_same(db, schedule):
                    add_execution_event(db, "schedule.replaced", f"The same request was already scheduled at these times; this one takes its place ({len(replaced)} switched off)",
                                        task_id=task.id, details={"switched_off": replaced})
            if task.status == "queued":
                add_execution_event(db, "task.queued", "No tool approvals were needed; workflow queued", task_id=task.id)
            else:
                add_execution_event(db, "plan.scheduled", "Workflow saved as a recurring schedule", task_id=task.id)
        record_audit(db, "plan.submitted", "task", str(task.id), {"agent_count": len(agent_ids_by_key),
                                                                    "approval_count": len(pending),
                                                                    "unmet_requirements": plan.get("unmet_requirements", []),
                                                                    "schedule": plan.get("schedule")})
        db.commit()
        db.refresh(task)
        return task

    async def resume_waiting(self, most: int = 3, hours: float = 24) -> list[str]:
        """Jobs that could not start because a connection was missing go on by themselves once it is there: they are planned anew, with the same
        checks and permissions as a new job (seen live: the helper on the computer was back after 16 seconds, the job stood still for good)."""
        from agentoodle.db import SessionLocal
        from agentoodle.integrations.mcp_bridge import mcp_bridge

        here, resumed = mcp_bridge.connected(), []
        with SessionLocal() as db:
            waiting = list(db.scalars(select(Task).where(Task.status == "needs_configuration", Task.created_at > now() - timedelta(hours=hours))
                                      .order_by(Task.created_at).limit(20)))
            for task in waiting:
                waits = (task.trigger_json or {}).get("waits_for") or {}
                back = sorted(here & set(waits.get("servers") or []))
                if not back or int(waits.get("tries") or 0) > most:
                    continue
                for request in db.scalars(select(ApprovalRequest).where(ApprovalRequest.task_id == task.id, ApprovalRequest.status == "pending")):
                    request.status, request.decided_by, request.decided_at = "rejected", "system", now()
                    request.decision_reason = "Withdrawn: the job is planned anew."
                planned, task.schedule_id = task.schedule_id, None
                db.flush()
                if planned and (schedule := db.get(AgentSchedule, planned)) and not schedule.enabled:
                    db.delete(schedule)                  # proposed with the plan that could not run, never switched on
                add_execution_event(db, "plan.resumed", f"{', '.join(back)} is connected again: the job is planned anew", task_id=task.id)
                db.commit()                              # nothing stays locked while the model plans
                try:
                    await self.submit(db, task.prompt, retain_memory=task.retain_memory, trigger=task.trigger_json, again=task,
                                      resource_context=(task.plan_json or {}).get("resources"), **(waits.get("ask") or {}))
                    resumed.append(str(task.id))
                except Exception as exc:  # noqa: BLE001 - one job that cannot be planned must not hold up the others
                    db.rollback()
                    task.trigger_json = {**task.trigger_json, "waits_for": {**waits, "tries": int(waits.get("tries") or 0) + 1}}
                    add_execution_event(db, "plan.resume_failed", f"Planning anew failed: {str(exc)[:300]}", task_id=task.id, level="warning")
                    db.commit()
        return resumed


plan_submission_service = PlanSubmissionService()
