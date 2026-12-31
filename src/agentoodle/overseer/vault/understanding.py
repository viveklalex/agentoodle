"""Owner Understanding Engine: answers 'what is the owner trying to achieve, what was decided/rejected, what would help
now' from vault memories (with citations), the agent fleet and current work. No diagnosis or labels — only
observations about work, goals and stated preferences."""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select

from agentoodle.db import PlatformSession
from agentoodle.models import Task
from agentoodle.overseer.vault import service
from agentoodle.overseer.vault.store import vault_session


def constraints_for(topic: str, limit: int = 6, permission: str = "act") -> str:
    """Short owner context for the Brain: decisions, rejected approaches, priorities and preferences that bear on
    `topic`. Needs `act` consent for each category used (this context shapes actions)."""
    with vault_session() as db:
        hits = service.search(db, topic, purpose=f"brain context: {topic[:120]}", who="overseer",
                              categories=["decisions", "preferences", "goals", "projects", "communication"], permission=permission, limit=limit)
    return "\n".join(f"- [{h['category']}/{h['type']} {h['confidence']}] {h['statement']} (memory {h['id'][:8]})" for h in hits)


SYSTEM = """You help the owner decide what to work on. Use ONLY the records given. Combine goals, priorities, past
decisions, rejected approaches and current agent work into one concrete recommendation. Cite the memory ids you used
as [m:xxxxxxxx]. If the owner seems overcommitted (more active projects than they can handle), say so gently with the
numbers. Never diagnose, label or speculate about the owner's personality, health or emotions."""


async def recommend(question: str = "What should I work on today?") -> dict[str, Any]:
    from agentoodle.llm.ollama import OllamaClient
    from agentoodle.overseer.settings import get_overseer_settings
    with vault_session() as vdb:
        mems = service.search(vdb, question, purpose="owner asked: " + question[:150], who="overseer",
                              categories=["goals", "projects", "decisions", "preferences", "productivity"], permission="analyse", limit=12)
    with PlatformSession() as db:
        jobs = [{"id": str(t.id)[:8], "status": t.status, "prompt": t.prompt}
                for t in db.scalars(select(Task).where(Task.status.in_(["running", "queued", "blocked", "awaiting_approval"])).limit(20))]
    records = {"memories": mems, "agent_work": jobs}
    try:
        msg = await OllamaClient().chat([{"role": "system", "content": SYSTEM},
                                         {"role": "user", "content": f"QUESTION: {question}\nRECORDS: {json.dumps(records)}"}],
                                        model=get_overseer_settings().model, max_tokens=600)
        text = msg.get("content") or ""
    except Exception as exc:  # noqa: BLE001
        text = f"(model unavailable: {exc})"
    return {"answer": text, "memories_used": mems, "agent_work": jobs}


def overcommitment() -> dict[str, Any]:
    with vault_session() as vdb:
        projects = [m for m in service.search(vdb, "active project", purpose="overcommitment check", categories=["projects"],
                                              permission="analyse", limit=50)]
    with PlatformSession() as db:
        active_jobs = len(list(db.scalars(select(Task.id).where(Task.status.in_(["running", "queued"])))))
    return {"active_projects": len(projects), "active_jobs": active_jobs, "overcommitted": len(projects) > 4}
