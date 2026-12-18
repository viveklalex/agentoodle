"""Compatibility facade for the current permission manager."""
from typing import Any
from uuid import UUID

from agentoodle.permission_manager import permission_manager


class PermissionEngine:
    @staticmethod
    def can_use_tool(agent: Any, tool_name: str, db=None, arguments: dict | None = None) -> bool:
        if db is None:
            return tool_name in (agent.allowed_tools or [])
        return permission_manager.can_execute_tool(db, agent, tool_name, arguments)

    @staticmethod
    def can_access_memory(agent_id: UUID | None, node: Any, include_shared: bool = True) -> bool:
        return permission_manager.can_access_memory(agent_id, node, include_shared)

    @staticmethod
    def can_handoff(task: Any, sender_id: str, recipient_id: str) -> bool:
        allowed = set(task.agent_ids or [])
        return sender_id in allowed and recipient_id in allowed


permission_engine = PermissionEngine()
