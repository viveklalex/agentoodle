from __future__ import annotations

from uuid import UUID
from typing import Any

from sqlalchemy.orm import Session

from agentoodle.models import ExecutionEvent


def add_execution_event(
    db: Session,
    event_type: str,
    message: str,
    *,
    task_id: UUID | None = None,
    agent_id: UUID | None = None,
    level: str = "info",
    details: dict[str, Any] | None = None,
) -> ExecutionEvent:
    """Append an event to PostgreSQL; caller controls the transaction/commit."""
    details = dict(details or {})
    try:  # Link the step to its OpenTelemetry trace so the audit trail and traces line up.
        from opentelemetry import trace

        ctx = trace.get_current_span().get_span_context()
        if ctx and ctx.is_valid:
            details.setdefault("trace_id", format(ctx.trace_id, "032x"))
            details.setdefault("span_id", format(ctx.span_id, "016x"))
    except Exception:
        pass
    event = ExecutionEvent(
        task_id=task_id,
        agent_id=agent_id,
        event_type=event_type,
        level=level,
        message=message[:1000],
        details=details,
    )
    db.add(event)
    db.flush()
    return event
