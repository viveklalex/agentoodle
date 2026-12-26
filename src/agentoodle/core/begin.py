"""How a piece of work begins: a request becomes a job, and that is all. Nobody plans it beforehand; the agent that takes it up does."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from agentoodle.activity.manager import activity_manager
from agentoodle.core import MODE
from agentoodle.models import Task
from agentoodle.services.audit import record_audit
from agentoodle.services.execution_events import add_execution_event


def job(db: Session, prompt: str, *, trigger: dict[str, Any] | None = None, timezone: str | None = None, remember: bool = True, laid_out: dict[str, Any] | None = None,
        agent_ids: list[str] | None = None) -> Task:
    """`laid_out`: how the person drew this work as a workflow. `agent_ids`: the agent of theirs that is to do it."""
    task = Task(prompt=prompt, execution_mode=MODE, status="queued", retain_memory=remember, max_attempts=3, plan_json=laid_out, agent_ids=agent_ids or [],
                trigger_json={**(trigger or {"type": "api"}), **({"timezone": timezone} if timezone else {})})
    db.add(task)
    db.flush()
    activity_manager.record_prompt(db, prompt, task.id)
    add_execution_event(db, "task.queued", "Request received and queued", task_id=task.id, details={"mode": MODE})
    record_audit(db, "task.queued", "task", str(task.id), {"mode": MODE, "trigger": (trigger or {}).get("type")})
    return task


def check(definition: dict[str, Any]) -> dict[str, Any]:
    """A workflow somebody drew: its parts need names that are their own, and may only wait for parts that are there."""
    parts = (definition or {}).get("agents") or []
    keys = [str(p.get("key") or "") for p in parts]
    if not parts:
        raise ValueError("A designed workflow needs at least one agent")
    if not all(keys) or len(set(keys)) < len(keys):
        raise ValueError("Every agent of a workflow needs a key of its own")
    waits = {str(p["key"]): {str(d) for d in p.get("depends_on") or []} for p in parts}
    if unknown := set().union(*waits.values()) - set(keys):
        raise ValueError(f"The workflow waits for agents it does not have: {', '.join(sorted(unknown))}")
    while ready := [k for k, d in waits.items() if not d]:
        waits = {k: d - set(ready) for k, d in waits.items() if k not in ready}
    if waits:
        raise ValueError(f"These agents wait for each other in a circle: {', '.join(sorted(waits))}")
    return definition


def as_told(definition: dict[str, Any] | None) -> str:
    """The person's own workflow in words, for the agent that carries it out. What a planner of earlier days had written is not the person's."""
    parts = (definition or {}).get("agents") or []
    if not parts or (definition or {}).get("planner_model") not in {None, "imported-definition"}:
        return ""
    lines = [json.dumps({k: p[k] for k in ("key", "name", "role", "description", "system_prompt", "depends_on", "condition") if p.get(k)}, ensure_ascii=False) for p in parts]
    return ("\n\nThe person laid out how this is to be done: these parts, each for a helper of its own with what stands here as its task; a part begins when those it depends on are "
            "done, and gets their reports.\n" + "\n".join(lines))
