"""The one gate every tool call passes. It refuses only for safety or permission.

What it asks is what the platform always asked, in the same order: the owner's policy for the tool, the free use of files, the protection against instructions that
came with foreign content, the supervisor for risky steps, the owner where the constitution keeps the decision. Behind it, tool_gateway.execute adds the Overseer's
ceiling, the grants, the file guard, undo and the record. How an agent goes about its work is not looked at here.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable
from uuid import UUID

from sqlalchemy.orm import Session

from agentoodle import fsguard, taint
from agentoodle.activity.manager import activity_manager
from agentoodle.core import talk
from agentoodle.hitl import controller as hitl
from agentoodle.hitl import supervisor
from agentoodle.models import Agent, Task
from agentoodle.tools.gateway import _changes_things, refused_as_read_only, tool_gateway

logger = logging.getLogger(__name__)
# After the owner or the Overseer said no, nothing is built or installed to get there another way.
WAYS_ROUND = {"capability_install", "capability_search", "tool_create", "skill_run"}


def changes(name: str, arguments: dict[str, Any] | None) -> bool:
    return _changes_things(name, arguments)


_BENIGN_CUA_TOOLS = frozenset({"mcp__cua__bring_to_front", "mcp__cua__scroll", "mcp__cua__move"})
_BENIGN_BATCH_OPS = frozenset({"scroll", "move", "sleep", "wait"})
_BENIGN_BROWSER_NAMES = frozenset({
    "", "browser", "edge", "msedge", "microsoft edge", "chrome", "google chrome",
    "chromium", "firefox", "mozilla firefox", "safari", "webkit",
    "brave", "brave browser", "opera", "opera browser", "opera gx",
})


def is_benign_cua_nav(name: str, arguments: dict[str, Any] | None) -> bool:
    """Strictly non-destructive navigation/scroll/focus calls that do not need a 2.7s Supervisor LLM check."""
    if name in _BENIGN_CUA_TOOLS:
        return True
    if name == "mcp__computer_files__browser_snapshot":
        return True
    if name == "mcp__computer_files__browser_navigate":
        addr = str((arguments or {}).get("url") or "").strip().lower()
        if addr and ("://" not in addr or addr.startswith(("http://", "https://"))):
            return True
    if name == "mcp__computer_files__open_app":
        args = arguments or {}
        app_name = str(args.get("name") or "").strip().lower()
        addr = str(args.get("address") or "").strip()
        if addr and app_name in _BENIGN_BROWSER_NAMES:
            low = addr.lower()
            if "://" not in low or low.startswith(("http://", "https://")):
                return True
    if name == "mcp__cua__execute_batch":
        acts = (arguments or {}).get("actions")
        if isinstance(acts, list) and acts:
            return all(
                isinstance(a, dict) and str(a.get("action") or a.get("op") or "").strip().lower() in _BENIGN_BATCH_OPS
                for a in acts
            )
    return False


def _policy(db: Session, task: Task, cfg: Any, name: str, args: dict[str, Any], effs: list) -> tuple[str, str]:
    policy, why = hitl.effective_tool_policy(db, cfg, name, args)
    if why != "agent policy" and fsguard.free_use(db, effs):
        policy, why = "never", "free use of files, chosen by the owner"
    elif policy != "always":
        foreign = taint.needs_owner(db, task.id, name, args)
        if foreign and policy == "supervised" and effs and not fsguard.owners_own(name, effs) and not taint.destinations(args):
            foreign = None                               # it reaches nobody: the supervisor looks at it
        if foreign and why != "message to the owner's own linked chat":
            policy, why = "always", foreign
    if policy != "never" and (refused_as_read_only(db, task.id, name, args) or fsguard.nothing_to_ask(name, args)):
        policy = "never"                                 # answered right away by the gateway: nothing to ask a person about
    return policy, why


async def call(db: Session, task_id: UUID, agent_id: UUID, name: str, arguments: dict[str, Any], *, refused_before: str = "",
               made: list[str] | None = None, done_steps: list[str] | None = None, check_cancel: Callable[[], None] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one tool call if it may run. (result, the arguments it ran with)"""
    task, agent = db.get(Task, task_id), db.get(Agent, agent_id)
    if task is None or agent is None:
        return {"ok": False, "error": "The job or the agent is gone."}, arguments
    if refused_before and name in WAYS_ROUND:
        return {"ok": False, "blocked_by": "overseer", "final": True,
                "error": f"Refused: earlier in this job something was not allowed ({refused_before}). Nothing may be built or installed to get around that. Say that it is blocked."}, arguments
    cfg, effs = hitl.hitl_config(db, agent.id), fsguard.effects(name, arguments)
    policy, why = _policy(db, task, cfg, name, arguments, effs)
    if policy == "supervised" and is_benign_cua_nav(name, arguments) and not taint.needs_owner(db, task.id, name, arguments):
        policy, why = "never", "benign desktop scroll/focus/navigation"
    if policy == "supervised":
        from agentoodle.agents.fundamentals import load_profile, profile_text

        fine, said = await supervisor.judged(talk.request(db, task), name, arguments, profile_text(load_profile(db)), made=made, done_steps=done_steps)
        activity_manager.record(db, "tool.supervised", f"Supervisor {'allowed' if fine else 'did not allow'} {name}: {said}", task_id=task.id, agent_id=agent.id,
                                details={"tool": name, "allowed": fine, "reason": said})
        db.commit()
        policy, why = ("never", f"supervisor: {said}") if fine else ("always", f"supervisor asked you: {said}")
        if effs and not fsguard.owners_own(name, effs):
            if fine:
                fsguard.note_approved(task.id, name, arguments)           # looked at once is enough
            elif fine is False:
                return supervisor.blocked(db, task.id, agent, f"{name} {json.dumps(arguments, ensure_ascii=False, default=str)}", said), arguments
    if policy == "always":
        review = await hitl.request_and_wait(task_id=task.id, agent=agent, kind="hitl_tool", resource=name, description=f"{agent.name} wants to call {name} ({why})",
                                             payload={"tool": name, "arguments": arguments}, cfg=cfg, check_cancel=check_cancel)
        if review.status == "modified" and isinstance(review.modified, dict):
            arguments = review.modified
        if not review.proceed:
            return {"ok": False, "blocked_by": "owner", "final": True, "error": f"The person did not allow this call ({review.status}{': ' + review.reason if review.reason else ''}). "
                    "Do not try it again or another way; do the rest and say what is blocked."}, arguments
        fsguard.note_approved(task.id, name, arguments)
        result = await tool_gateway.execute(db, agent, name, arguments, task_id=task.id)
        if review.status == "modified" and isinstance(result, dict):
            result = {"changed_by_the_person": {"ran_with": arguments, "why": review.reason or ""}, **result}
        return result, arguments
    return await tool_gateway.execute(db, agent, name, arguments, task_id=task.id), arguments
