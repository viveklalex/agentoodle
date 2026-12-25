from __future__ import annotations

from typing import Any
import re
from uuid import UUID

from sqlalchemy.orm import Session

from agentoodle.llm.veil import one_way
from agentoodle.models import ExecutionEvent
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


class ActivityManager:
    """One durable activity stream for prompts, planning, delegation, tools, LLM calls and outputs."""

    _SECRET_KEYS = re.compile(r"(password|secret|token|api[_-]?key|authorization|cookie|credential)", re.I)

    @staticmethod
    def _is_number(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    @classmethod
    def redact(cls, value: Any) -> Any:
        if isinstance(value, dict):
            # Numbers are never secrets: usage counters such as prompt_tokens/total_tokens
            # must survive, or the dashboard's token and latency totals break.
            return {str(key): ("[REDACTED]" if cls._SECRET_KEYS.search(str(key)) and not cls._is_number(item)
                               else cls.redact(item))
                    for key, item in value.items()}
        if isinstance(value, list):
            return [cls.redact(item) for item in value[:100]]
        if isinstance(value, str):
            return one_way(value)[:4000]     # a settings file an agent read stood in the log with its passwords (2026-12-25): what a model may not see is not written down either
        return value

    def record(self, db: Session, event_type: str, message: str, *, task_id: UUID | None = None,
               agent_id: UUID | None = None, details: dict[str, Any] | None = None,
               level: str = "info") -> ExecutionEvent:
        safe_details = self.redact(details or {})
        event = add_execution_event(db, event_type, message, task_id=task_id, agent_id=agent_id,
                                    details=safe_details, level=level)
        record_audit(db, event_type, "task" if task_id else "platform", str(task_id) if task_id else None,
                     {"agent_id": str(agent_id) if agent_id else None, **safe_details})
        return event

    def record_prompt(self, db: Session, prompt: str, task_id: UUID) -> None:
        self.record(db, "prompt.received", "Natural-language objective received", task_id=task_id,
                    details={"prompt": prompt[:6000]})


activity_manager = ActivityManager()
