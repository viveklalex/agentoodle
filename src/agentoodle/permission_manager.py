from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.models import Agent, AgentPermission


BASELINE_TOOLS = frozenset({"work_memory_search", "work_memory_record", "tool_create", "request_tool", "skill_search", "skill_run", "skill_save", "history_search", "world_recall", "job_create", "job_status", "agent_stop", "agent_message", "result_read"})


def in_sight(agent: Agent) -> frozenset[str]:
    """Which of them an agent is shown. Who leads others needs them all. Who works with tools can also look into the memory and the skills, write down what
    later work needs, and ask for a tool it lacks; what fits its task is given to it beforehand, without a call. Who was given no tool compares, judges or
    writes from what is in front of it: it can ask a colleague or ask for a tool, but no look-ups lead it away (an agent that had to shortlist made 39
    of them and no list, 2026-12-23)."""
    if agent.is_system or agent.role == "coordinator":
        return BASELINE_TOOLS
    talk = frozenset({"agent_message", "request_tool", "result_read"})
    return talk | {"work_memory_search", "work_memory_record", "skill_search", "skill_run"} if agent.allowed_tools else talk


class PermissionManager:
    """Central, deny-by-default tool and memory authorization."""

    def can_execute_tool(self, db: Session, agent: Agent, tool_name: str, arguments: dict | None = None) -> bool:
        # The permanent system orchestrator is the platform supervisor. Child agents never inherit this bypass.
        if agent.is_system:
            return True
        if tool_name in BASELINE_TOOLS:
            # Shared work memory is available to every agent; it never exposes files, credentials or private memory.
            return agent.status not in {"paused", "retired"}
        if tool_name not in set(agent.allowed_tools or []):
            return False
        grant = db.scalar(select(AgentPermission).where(
            AgentPermission.agent_id == agent.id,
            AgentPermission.resource_type == "tool",
            AgentPermission.resource_name == tool_name,
            AgentPermission.permission == "execute",
            AgentPermission.status == "active",
        ))
        if not grant or (grant.expires_at is not None and grant.expires_at <= datetime.now(timezone.utc)):
            return False
        # Managed workspace tools are scoped to explicit source IDs. A general
        # grant cannot silently expand to every user's dataset.
        if tool_name in {"workspace_records_list", "workspace_record_upsert", "workspace_record_delete"}:
            allowed_sources = set((grant.scope_json or {}).get("source_ids") or [])
            requested_source = str((arguments or {}).get("source_id") or "")
            if not requested_source or requested_source not in allowed_sources:
                return False
        if tool_name in {"app_record_list", "app_record_upsert", "app_record_delete"}:
            allowed_apps = set((grant.scope_json or {}).get("app_ids") or [])
            requested_app = str((arguments or {}).get("app_id") or "")
            if not requested_app or requested_app not in allowed_apps:
                return False
        return True

    @staticmethod
    def can_access_memory(agent_id: UUID | None, node, include_shared: bool = True, system_access: bool = False) -> bool:
        if system_access:
            return True
        if node.scope == "shared":
            return include_shared
        return agent_id is not None and node.agent_id == agent_id

    @staticmethod
    def delegated_capabilities(requested: list[str], platform_approved: list[str]) -> list[str]:
        # A child only receives the intersection of requested and user-approved capabilities.
        approved = set(platform_approved)
        return [tool for tool in requested if tool in approved]


permission_manager = PermissionManager()
