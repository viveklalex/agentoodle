"""What every agent knows and how every agent works, added to every agent (and the chat) at run time.

Time awareness, the user's profile and preferences, the conversation the job came from, open tasks for follow-up, and
the working rules: plan in steps, use any tool (look up how when unsure), check your own answer, say what you do not
know. The profile is a platform setting: edited under Settings → Profile and learned from chat ("remember that ...").
"""
from __future__ import annotations

from typing import Any

PROFILE_KEY = "user_profile"
PROFILE_FIELDS = ("name", "about", "profession", "organization", "goals", "skills", "preferences", "working_style",
                  "people", "location", "timezone", "language")


def load_profile(db) -> dict[str, Any]:
    from agentoodle.models import PlatformSetting

    row = db.get(PlatformSetting, PROFILE_KEY)
    return dict(row.value or {}) if row and row.value else {}


def save_profile(db, patch: dict[str, Any]) -> dict[str, Any]:
    from sqlalchemy.orm.attributes import flag_modified

    from agentoodle.models import PlatformSetting

    row = db.get(PlatformSetting, PROFILE_KEY)
    current = dict(row.value or {}) if row and row.value else {}
    for key, value in patch.items():
        if key == "facts":
            facts = list(dict.fromkeys([*current.get("facts", []), *[str(f) for f in value]]))
            current["facts"] = facts
        elif key in PROFILE_FIELDS or key == "facts_replace":
            current[key if key != "facts_replace" else "facts"] = value
    try:
        from agentoodle.memory.manager import memory_manager

        for key in PROFILE_FIELDS:
            if current.get(key):
                memory_manager.remember_shared(db, f"User profile: {key}", {"value": current[key]}, node_type="user_profile",
                                               provenance={"source": "user_profile"})
        for fact in current.get("facts", []):
            memory_manager.remember_shared(db, f"User said: {fact[:200]}", {"fact": fact}, node_type="user_profile",
                                           provenance={"source": "user_profile"})
    except Exception:  # memory mirroring never blocks saving the profile
        pass
    if row is None:
        db.add(PlatformSetting(key=PROFILE_KEY, value=current))
        db.flush()  # a second save before commit must find this row
    else:
        row.value = current
        flag_modified(row, "value")
    return current


def profile_text(profile: dict[str, Any]) -> str:
    parts = [f"{k.replace('_', ' ')}: {profile[k]}" for k in PROFILE_FIELDS if profile.get(k)]
    facts = profile.get("facts") or []
    if facts:
        parts.append("things they told you: " + "; ".join(facts))
    return "; ".join(parts) if parts else "nothing recorded yet (learn from what they say; never invent details)"


def conversation_text(db, session_id: str | None, limit: int = 24) -> str:
    if not session_id:
        return ""
    from uuid import UUID

    from sqlalchemy import select

    from agentoodle.models import ChatMessage

    try:
        rows = list(db.scalars(select(ChatMessage).where(ChatMessage.session_id == UUID(str(session_id)))
                               .order_by(ChatMessage.created_at.desc()).limit(limit)))
    except Exception:  # noqa: BLE001
        return ""
    lines = [f"{r.role}: {r.content}" for r in reversed(rows) if r.content]
    return "\n".join(lines)


def open_work_text(db, limit: int = 6) -> str:
    from sqlalchemy import select

    from agentoodle.models import AgentSchedule, Task

    try:
        open_tasks = list(db.execute(select(Task.status, Task.prompt).where(Task.status.in_(("queued", "running", "awaiting_approval", "needs_configuration")))
                                     .order_by(Task.created_at.desc()).limit(limit)))
        schedules = list(db.execute(select(AgentSchedule.name, AgentSchedule.cron_expression).where(AgentSchedule.enabled.is_(True)).limit(limit)))
    except Exception:  # noqa: BLE001
        return ""
    lines = [f"- job ({t.status.replace('_', ' ')}): {t.prompt}" for t in open_tasks]
    lines += [f"- recurring: {s.name} ({s.cron_expression})" for s in schedules]
    return "\n".join(lines)


RULES = """How you work (every agent):
- The chat: questions about what the user said or asked earlier ("the approach we rejected", "my priorities") are answered
  from "The chat this job came from" below, before any memory search.
- Time: use the current date and time given here for anything about today, deadlines, ages or "latest"; never guess the date.
- Reason and plan: break the job into small steps, do them in order, and check each tool result before the next step.
- Tools: you can handle any tool. Read its description and parameters; if unsure how to use a program, run it with --help
  or search the web for its documentation; if the right tool is missing, write a program for it when you can run code, or ask
  for a tool with request_tool. With capability_search and capability_install you can add a program (the person approves); USE what you installed.
  Prefer one capable tool call over many tiny ones. When you have skill_search, use it first for routine work.
  When everything you need stands here already, call no tool: compare, judge or write from it.
- Honesty: say clearly when you do not know, when a tool failed (quote the real error), or when something needs an account,
  a paid plan or other hardware. Never invent facts, numbers, file contents, links or actions.
- Self-check before you finish: did you do everything asked, with real data from tools? Fix gaps, then answer.
- Personalise: follow the user's preferences and working style below; keep answers as long as needed and no longer.
- Follow-up: if something remains open (waiting for approval, a step that failed, a reminder), say what and when."""


def their_folder() -> str:
    """The folder on the person's computer where everything made for them is kept."""
    import os

    return os.environ.get("AGENTOODLE_OUTPUT_DIR", "").strip() or "~/Documents/Agentoodle"


def outputs_text() -> str:
    host = their_folder()
    return (f"Saving files: when the person names a folder or file path, save exactly there. Otherwise what you make (reports, documents, slides, spreadsheets, images, code) is kept in {host} "
            "on their computer. The files tool and the programs you run open that folder by this very path; write it out in full wherever you name a file, also to the person.")


def fundamentals(db, task=None, timezone_name: str | None = None) -> str:
    from agentoodle.llm.facts import clock_line
    from agentoodle.whereabouts import zone

    trigger = (getattr(task, "trigger_json", None) or {}) if task is not None else {}
    tz = timezone_name or trigger.get("timezone") or zone()
    from agentoodle.agents.owner_model import owner_text

    parts = [f"Now: {clock_line(tz)}.", f"The user: {owner_text(db)}.", RULES, outputs_text()]
    convo = conversation_text(db, trigger.get("session_id"))
    if convo:
        parts.append("The chat this job came from (latest last):\n" + convo)
    work = open_work_text(db)
    if work:
        parts.append("Open work you may need to follow up on:\n" + work)
    return "\n\n".join(parts)
