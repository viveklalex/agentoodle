"""One memory as a row, for tests that look at how it is found and by whom."""
import uuid

from agentoodle.evomind.storage import EvoAssertion

SCOPES = {"shared": "project", "private": "agent_private"}


def row(label: str, content, scope: str = "shared", agent=None, kind: str = "fact", task=None) -> EvoAssertion:
    return EvoAssertion(scope=SCOPES.get(scope, scope), entity_id=str(uuid.uuid4()), predicate=f"work:{kind}", kind=kind, value_json=content, metadata_json={"label": label},
                        agent_id=str(agent.id) if agent is not None else None, task_id=str(task.id) if task is not None else None)
