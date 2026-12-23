"""Task-scoped, orchestrator-mediated agent hand-offs."""
from fastapi import HTTPException
from sqlalchemy.orm import Session

from agentoodle.models import Task
from agentoodle.permissions import permission_engine
from agentoodle.services.audit import record_audit


class CommunicationGateway:
    def authorize_handoff(self, db: Session, task: Task, sender_id: str, recipient_id: str, message: str) -> str:
        """Only relay data between agents explicitly included in the same task plan."""
        if not permission_engine.can_handoff(task, sender_id, recipient_id):
            raise HTTPException(status_code=403, detail="Agent-to-agent hand-off is outside this task's delegation scope")
        record_audit(
            db,
            "agent.message.relayed",
            "task",
            str(task.id),
            {
                "sender_agent_id": sender_id,
                "recipient_agent_id": recipient_id,
                "message_chars": len(message),
                "channel": "orchestrator_mediated",
            },
        )
        return message                           # the caller saves: once for all hand-offs of a step, not 200 times for a report on 200 agents


communication_gateway = CommunicationGateway()
