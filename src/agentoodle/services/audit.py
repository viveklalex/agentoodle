from typing import Any

from sqlalchemy.orm import Session

from agentoodle.models import AuditLog


def record_audit(
    db: Session,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    details: dict[str, Any] | None = None,
    actor_type: str = "system",
    actor_id: str | None = None,
) -> None:
    db.add(
        AuditLog(
            actor_type=actor_type,
            actor_id=actor_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details=details or {},
        )
    )
