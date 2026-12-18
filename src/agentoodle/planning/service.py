from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from agentoodle.agents.factory import agent_factory
from agentoodle.agents.subagent_manager import subagent_manager
from agentoodle.activity.manager import activity_manager
from agentoodle.approvals.manager import approval_manager
from agentoodle.models import AgentSchedule, ApprovalRequest, Task
from agentoodle.planning.prompt_planner import prompt_planner
from agentoodle.scheduling.natural_language import natural_language_scheduler
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event
from agentoodle.workflow.engine import plan_summary, topological_levels


class PlanSubmissionService:
    async def submit(self, db: Session, prompt: str, timezone_name: str | None = None,
                     run_now: bool | None = None, retain_memory: bool = True,
                     resource_context: list[dict[str, Any]] | None = None,
                     tool_scopes: dict[str, dict[str, Any]] | None = None,
                     trigger: dict[str, Any] | None = None, definition: dict[str, Any] | None = None,
                     schedule_override: dict[str, Any] | None = None) -> Task:
        # Platform ethics boundary: reviewed before any agent exists (overseer/ethics.py). No plan can lower it.
        import os as _os

        from agentoodle.overseer.ethics import EthicsRefusal, review_goal

        import asyncio as _asyncio

        async def _no_review() -> dict[str, Any]:
            return {"allowed": True, "checked": False, "reason": "disabled"}

        async def _plan() -> dict[str, Any]:
            if definition is not None:
                from agentoodle.planning.prompt_planner import definition_to_plan

                return definition_to_plan(definition, timezone_name or prompt_planner.settings.default_timezone, run_now)
            return await prompt_planner.plan(prompt, timezone_name=timezone_name, run_now=run_now, resource_context=resource_context)

        # The ethics review and the planner do not depend on each other, so they run at the same time (one model
        # wait instead of two). Nothing is created until both finish, and a refusal always wins: the plan is dropped.
        review = review_goal(prompt) if _os.environ.get("ETHICS_REVIEW", "on").lower() != "off" else _no_review()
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
        task = Task(
            prompt=prompt,
            execution_mode="dag",
            agent_ids=[],
            retain_memory=retain_memory,
            status="planning",
            plan_json=plan,
            max_attempts=3,
            trigger_json={**(trigger or {"type": "api"}), "ethics": {"checked": verdict.get("checked"), "reason": verdict.get("reason", "")[:200]}},
        )
        db.add(task)
        db.flush()
        activity_manager.record_prompt(db, prompt, task.id)
        add_execution_event(db, "plan.created", "Workflow definition imported" if definition is not None else "Ollama created a workflow plan", task_id=task.id,
                            details={"summary": plan.get("summary"), **summary, "planner_model": plan.get("planner_model")})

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

        agent_ids_by_key = agent_factory.materialize(db, task.id, plan, tool_scopes=tool_scopes)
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
            next_run = natural_language_scheduler.next_run(schedule_spec["cron_expression"], schedule_spec.get("timezone", "Asia/Kolkata"),
                                                           schedule_spec.get("run_at"))
            schedule = AgentSchedule(
                name=str(plan.get("summary") or "Agentoodle scheduled workflow")[:140],
                cron_expression=schedule_spec["cron_expression"],
                timezone=schedule_spec.get("timezone", "Asia/Kolkata"),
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
                schedule = db.get(AgentSchedule, task.schedule_id)
                schedule.enabled = True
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


plan_submission_service = PlanSubmissionService()
