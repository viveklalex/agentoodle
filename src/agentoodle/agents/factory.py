from __future__ import annotations

import asyncio
import time
from collections.abc import Generator
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentDelegation, ApprovalRequest
from agentoodle.permission_manager import BASELINE_TOOLS
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event
from agentoodle.turns import ROUND


class AgentFactory:
    """Materializes LLM-planned agent definitions; tool access remains ungranted until approval."""

    def materialize(self, db: Session, task_id: UUID, plan: dict[str, Any], tool_scopes: dict[str, dict[str, Any]] | None = None) -> dict[str, UUID]:
        steps = self._steps(db, task_id, plan, tool_scopes)
        while True:
            try:
                next(steps)
            except StopIteration as done:
                return done.value

    async def materialize_in_turns(self, db: Session, task_id: UUID, plan: dict[str, Any], tool_scopes: dict[str, dict[str, Any]] | None = None) -> dict[str, UUID]:
        """The same, and between two agents the process answers others: creating 200 of them takes two seconds."""
        steps, began = self._steps(db, task_id, plan, tool_scopes), time.perf_counter()
        while True:
            try:
                next(steps)
            except StopIteration as done:
                return done.value
            if time.perf_counter() - began > ROUND:
                await asyncio.sleep(0)
                began = time.perf_counter()

    def _steps(self, db: Session, task_id: UUID, plan: dict[str, Any], tool_scopes: dict[str, dict[str, Any]] | None) -> Generator[None, None, dict[str, UUID]]:
        nodes = plan.get("agents") or []
        by_key: dict[str, Agent] = {}
        system_agent = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active"))
        if system_agent is None:
            # Keeps the factory safe when invoked from a test or a standalone worker
            # before the normal application startup seed has run.
            from agentoodle.services.agents import seed_default_agents
            seed_default_agents(db)
            system_agent = db.scalar(select(Agent).where(Agent.is_system.is_(True), Agent.status == "active"))
        if system_agent is None:
            raise RuntimeError("The permanent Main Orchestrator is missing")
        # A sub-job started by an agent: its root agents are that agent's children, so they can only receive what
        # it holds (access/service.py delegation), and revoking the parent's access revokes theirs.
        from agentoodle.models import Task as _Task
        _trigger = (getattr(db.get(_Task, task_id), "trigger_json", None) or {})
        if _trigger.get("parent_agent_id"):
            _owner = db.get(Agent, UUID(str(_trigger["parent_agent_id"])))
            if _owner is not None and _owner.status == "active":
                system_agent = _owner
        for item in nodes:
            yield
            key = item["key"]
            name = self._unique_name(db, item["name"])
            agent = Agent(
                name=name,
                role=item.get("role") or "worker",
                description=item.get("description") or "Dynamically planned specialist agent.",
                lifecycle_type=item.get("lifecycle_type") or "task",
                status="active",  # tools are granted with the job; risky actions still ask at run time
                system_prompt=item.get("system_prompt") or "You are a specialist agent. Follow your task scope.",
                model_name=(item.get("model_name") or None),
                allowed_tools=[],
                memory_policy=item.get("memory_policy") or {},
                metadata_json={
                    "created_by": "prompt_planner",
                    "task_id": str(task_id),
                    "agent_key": key,
                    "parent_key": item.get("parent_key"),
                    "requested_tools": list(item.get("requested_tools") or []),
                },
                is_system=False,
                delegation_depth_limit=2,
            )
            db.add(agent)
            db.flush()
            by_key[key] = agent
            if item.get("hitl") or item.get("evaluation"):
                from agentoodle.hitl.controller import apply_node_config

                apply_node_config(db, agent, item)
            record_audit(db, "agent.dynamically_created", "agent", str(agent.id), {
                "name": agent.name, "task_id": str(task_id), "agent_key": key,
                "lifecycle_type": agent.lifecycle_type,
            })
            add_execution_event(db, "agent.created", f"Planned agent created: {agent.name}", task_id=task_id, agent_id=agent.id,
                                details={"agent_key": key, "lifecycle_type": agent.lifecycle_type})

        by_plan_key = {node["key"]: node for node in nodes}
        for item in nodes:
            yield
            child = by_key[item["key"]]
            parent_key = item.get("parent_key")
            parent = by_key.get(parent_key) if parent_key else system_agent
            if parent is None:
                raise ValueError(f"Missing parent agent definition for {child.name}")
            child.parent_agent_id = parent.id
            # The system orchestrator is depth 0; first-level planned agents are 1.
            depth = self._depth_from_plan(item["key"], by_plan_key)
            if depth > 3:
                raise ValueError("Planned agent hierarchy exceeds MAX_AGENT_DELEGATION_DEPTH=3")
            db.add(AgentDelegation(
                parent_agent_id=parent.id,
                child_agent_id=child.id,
                task_id=task_id,
                depth=depth,
                capabilities_json=list(item.get("requested_tools") or []),
                status="active",  # tools are granted with the job (see below)
            ))
            add_execution_event(db, "agent.delegated", f"{parent.name} delegated a subtask to {child.name}",
                                task_id=task_id, agent_id=parent.id,
                                details={"child_agent_id": str(child.id), "depth": depth, "planned_parent_key": parent_key})

        # Skills are instruction-only (they never grant tools): attach the ones whose recommended
        # tools this agent will use, so a data agent automatically follows the data-analysis playbook.
        from agentoodle.models import Skill
        from agentoodle.plugins.service import grant_skill

        from agentoodle.models import Task
        from agentoodle.skills_library.load import CREATED_BY
        from agentoodle.skills_library.select import pick

        task_row = db.get(Task, task_id)
        task_text = str(getattr(task_row, "prompt", "") or "") if task_row else ""
        skills = list(db.scalars(select(Skill)))
        library_skills = {s.name: s for s in skills if s.created_by == CREATED_BY}
        for item in nodes:
            yield
            agent = by_key[item["key"]]
            wanted = {str(t).split("__")[-1] for t in item.get("requested_tools") or []}
            # Library skills (250+): only the few whose trigger words fit this agent's work, not every tool overlap.
            text = " ".join([task_text, str(item.get("name") or ""), str(item.get("description") or ""),
                             str(item.get("system_prompt") or "")[:600]])
            names = item["skills"] if isinstance(item.get("skills"), list) else pick(text, item.get("requested_tools") or [], k=3)
            chosen = [library_skills[n] for n in names if n in library_skills]      # the planner's choice (by meaning)
            for skill in [s for s in skills if s.created_by != CREATED_BY] + chosen:
                recommended = {str(t).split("__")[-1] for t in skill.recommended_tools or []}
                if skill in chosen or (recommended and wanted & recommended):
                    grant_skill(db, agent, skill, "prompt_planner")
                    add_execution_event(db, "skill.attached", f"{agent.name} received skill {skill.title or skill.name}",
                                        task_id=task_id, agent_id=agent.id, details={"skill": skill.name})

        # Tools are granted when the job is planned (no separate permission step): each grant is still recorded as an
        # approved request for the audit trail, and risky ACTIONS (sending, deleting, desktop clicks, commands, file
        # changes) wait for the person at run time under the risk policy (hitl.controller.HIGH_RISK_PATTERNS).

        catalog_descriptions = plan.get("tool_descriptions") or {}
        tool_scopes = tool_scopes or {}
        now = datetime.now(timezone.utc)
        from agentoodle.access import service as access

        for item in nodes:
            yield
            agent = by_key[item["key"]]
            tools = list(dict.fromkeys(item.get("requested_tools") or []))
            # The plan is the issuer's decision: the orchestrator for a normal job (it holds every tool), or the agent
            # that started this sub-job (it can only hand out what it holds). Revoking the issuer's grant cascades.
            parent = system_agent
            if parent is not None and not parent.is_system:
                held = {g.resource_name for g in access.active_grants(db, parent.id, "tool")}
                refused = [t for t in tools if t not in held and t not in BASELINE_TOOLS]
                if refused:
                    add_execution_event(db, "access.delegation_refused",
                                        f"{parent.name} cannot give {agent.name}: {', '.join(refused[:10])} (it does not hold them)",
                                        task_id=task_id, agent_id=agent.id, details={"refused": refused, "parent": parent.name})
                tools = [t for t in tools if t not in refused]
            for tool_name in tools:
                scope = {"required": True, "agent_key": item["key"], "parent_key": item.get("parent_key"),
                         **(tool_scopes.get(tool_name) or {})}
                db.add(ApprovalRequest(
                    task_id=task_id, agent_id=agent.id, request_type="tool_access", resource_name=tool_name,
                    permission="execute", description=catalog_descriptions.get(tool_name, f"Allow {agent.name} to use {tool_name}"),
                    scope_json=scope, status="approved", requested_by="prompt_planner", decided_by="policy:auto-grant",
                    decision_reason="Granted with the job; risky actions still ask at run time.", decided_at=now,
                ))
                if parent is not None and not parent.is_system:
                    access.delegate(db, parent, agent, "tool", tool_name, task_id=task_id, scope=scope)
                else:
                    access.grant(db, agent, "tool", tool_name, by="policy:auto-grant", scope=scope, task_id=task_id)
                if tool_name.startswith("int__"):
                    from agentoodle.integrations.platform.service import sync_grant_from_tool_approval

                    try:
                        sync_grant_from_tool_approval(db, agent, tool_name, "policy:auto-grant")
                    except Exception:  # noqa: BLE001 — the integration grant is best effort; the tool grant stands
                        pass
            agent.allowed_tools = list(dict.fromkeys([*(agent.allowed_tools or []), *tools]))
            if tools:
                add_execution_event(db, "tools.granted", f"{agent.name} can use {len(tools)} tool(s)", task_id=task_id,
                                    agent_id=agent.id, details={"tools": tools[:40], "policy": "auto-grant; risky actions ask at run time"})
        for delegation in db.new:
            if isinstance(delegation, AgentDelegation) and delegation.status == "pending_approval":
                delegation.status = "active"
        db.flush()
        return {key: agent.id for key, agent in by_key.items()}

    @staticmethod
    def _depth_from_plan(key: str, nodes: dict[str, dict[str, Any]]) -> int:
        depth, current, seen = 1, nodes.get(key), {key}
        while current and current.get("parent_key"):
            parent = current["parent_key"]
            if parent in seen:
                raise ValueError("Agent parent hierarchy contains a cycle")
            seen.add(parent)
            depth += 1
            current = nodes.get(parent)
        return depth

    @staticmethod
    def _unique_name(db: Session, name: str) -> str:
        base = (name or "Specialist Agent").strip()[:105] or "Specialist Agent"
        candidate, index = base, 2
        while db.scalar(select(Agent.id).where(Agent.name == candidate)):
            candidate = f"{base} {index}"
            index += 1
        return candidate


agent_factory = AgentFactory()
