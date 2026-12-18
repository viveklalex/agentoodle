"""What every agent knows and how every agent works, added to every agent (and the chat) at run time.

Time awareness, the user's profile and preferences, the conversation the job came from, open tasks for follow-up, and
the working rules: plan in steps, use any tool (look up how when unsure), check your own answer, say what you do not
know. The profile is a platform setting: edited under Settings → Profile and learned from chat ("remember that ...").
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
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
            facts = list(dict.fromkeys([*current.get("facts", []), *[str(f)[:300] for f in value]]))
            current["facts"] = facts[-60:]
        elif key in PROFILE_FIELDS or key == "facts_replace":
            current[key if key != "facts_replace" else "facts"] = value
    try:
        from agentoodle.memory.manager import memory_manager

        for key in PROFILE_FIELDS:
            if current.get(key):
                memory_manager.remember_shared(db, f"User profile: {key}", {"value": current[key]}, node_type="user_profile",
                                               provenance={"source": "user_profile"})
        for fact in current.get("facts", [])[-60:]:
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


_REMEMBER = re.compile(r"^\s*(?:please\s+)?(?:remember|note|keep in mind|don'?t forget)\s+(?:that\s+)?(.{3,300})$", re.I | re.S)
def learn_from_message(db, text: str) -> str | None:
    """An explicit "remember that ..." is stored at once and confirmed. Everything else the person says about
    themselves (name, work, place, preferences) is understood by the model in the background: learn_profile()."""
    m = _REMEMBER.match(text or "")
    if not m:
        return None
    save_profile(db, {"facts": [m.group(1).strip().rstrip(".")]})
    return f"Noted — I'll remember: “{m.group(1).strip().rstrip('.')}”. You can see and edit this under Settings → Profile."


_PROFILE_SCHEMA = {
    "type": "object",
    "properties": {
        **{k: {"type": "string"} for k in ("name", "profession", "location", "timezone", "language", "working_style")},
        "preferences": {"type": "array", "items": {"type": "string"}},
        "facts": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["name", "profession", "location", "preferences", "facts"],
}
_PROFILE_SYSTEM = """Extract what the person explicitly says about THEMSELVES in this one message, for their profile.
Fill a field only when the message clearly states it as true about the speaker ("I'm a data engineer", "call me Vee",
"I live in Pune", "I prefer short answers"); otherwise leave it "" (or [] for lists). Passing states ("I'm tired",
"I'm a bit busy"), questions, hypotheticals, quotes and things about other people are NOT profile facts.
"preferences": how they want to be answered or worked with. "facts": other lasting facts about them. Reply JSON only."""


async def extract_profile(text: str, chat) -> dict[str, Any]:
    """The profile patch the model finds in one message ({} when nothing). `chat(messages, schema)` returns a reply."""
    if not text or len(text) > 2000:
        return {}
    try:
        reply = await chat([{"role": "system", "content": _PROFILE_SYSTEM}, {"role": "user", "content": text}], _PROFILE_SCHEMA)
        import json as _json

        data = _json.loads(reply.get("content") or "{}")
    except Exception:  # noqa: BLE001 — profile learning is best effort
        return {}
    patch: dict[str, Any] = {k: str(data[k]).strip()[:120] for k in ("name", "profession", "location", "timezone", "language",
                                                                     "working_style") if str(data.get(k) or "").strip()}
    facts = [f"Prefers {str(p).strip()[:200]}" for p in data.get("preferences") or [] if str(p).strip()]
    facts += [str(f).strip()[:300] for f in data.get("facts") or [] if str(f).strip()]
    if facts:
        patch["facts"] = facts[:5]
    return patch


async def learn_profile(text: str) -> dict[str, Any]:
    """Background: understand what the person said about themselves and save it (own session; never raises)."""
    try:
        from agentoodle.db import SessionLocal
        from agentoodle.llm.ollama import OllamaClient
        from agentoodle.llm.roles import role_model

        async def chat(messages, schema):
            return await OllamaClient().chat(messages, model=role_model("decision"), temperature=0.0,
                                             response_format=schema, max_tokens=300)

        patch = await extract_profile(text, chat)
        if patch:
            with SessionLocal() as db:
                save_profile(db, patch)
                db.commit()
        return patch
    except Exception:  # noqa: BLE001
        return {}


def profile_text(profile: dict[str, Any]) -> str:
    parts = [f"{k.replace('_', ' ')}: {profile[k]}" for k in PROFILE_FIELDS if profile.get(k)]
    facts = profile.get("facts") or []
    if facts:
        parts.append("things they told you: " + "; ".join(facts[-15:]))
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
    lines = [f"{r.role}: {r.content[:700]}" for r in reversed(rows) if r.content]
    return "\n".join(lines)


def open_work_text(db, limit: int = 6) -> str:
    from sqlalchemy import select

    from agentoodle.models import AgentSchedule, Task

    try:
        open_tasks = list(db.scalars(select(Task).where(Task.status.in_(("queued", "running", "awaiting_approval", "needs_configuration")))
                                     .order_by(Task.created_at.desc()).limit(limit)))
        schedules = list(db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True)).limit(limit)))
    except Exception:  # noqa: BLE001
        return ""
    lines = [f"- job ({t.status.replace('_', ' ')}): {t.prompt[:120]}" for t in open_tasks]
    lines += [f"- recurring: {s.name[:100]} ({s.cron_expression})" for s in schedules]
    return "\n".join(lines)


RULES = """How you work (every agent):
- The chat: questions about what the user said or asked earlier ("the approach we rejected", "my priorities") are answered
  from "The chat this job came from" below, before any memory search.
- Time: use the current date and time given here for anything about today, deadlines, ages or "latest"; never guess the date.
- Reason and plan: break the job into small steps, do them in order, and check each tool result before the next step.
- Tools: you can handle any tool. Read its description and parameters; if unsure how to use a program, run it with --help
  or search the web for its documentation; if the right tool is missing, call capability_search, then capability_install
  (the person approves) and USE what you installed. Prefer one capable tool call over many tiny ones.
  For routine work, skill_search first: a compiled skill (skill_run) repeats a way that already worked. A tool you were
  not given can be asked for with request_tool.
- Honesty: say clearly when you do not know, when a tool failed (quote the real error), or when something needs an account,
  a paid plan or other hardware. Never invent facts, numbers, file contents, links or actions.
- Self-check before you finish: did you do everything asked, with real data from tools? Fix gaps, then answer.
- Personalise: follow the user's preferences and working style below; keep answers as long as needed and no longer.
- Follow-up: if something remains open (waiting for approval, a step that failed, a reminder), say what and when."""


def outputs_text() -> str:
    """Where agents save what they make: a normal folder on the person's computer."""
    import os

    host = os.environ.get("AGENTOODLE_OUTPUT_DIR", "").strip() or "~/Documents/Agentoodle"
    return ("Saving files: when the person names a folder or file path, save exactly there (computer files tool). "
            f"Otherwise save what you make (reports, documents, slides, spreadsheets, images, code) in {host} on their computer: "
            "with run_python write to the relative folder outputs/ (it IS that folder), or with the files tool write to that path. "
            "Always tell the person the full path on their computer, never a container path like /app/...")


def fundamentals(db, task=None, timezone_name: str | None = None) -> str:
    from agentoodle.config import get_settings
    from agentoodle.llm.facts import clock_line

    profile = load_profile(db)
    trigger = (getattr(task, "trigger_json", None) or {}) if task is not None else {}
    tz = timezone_name or trigger.get("timezone") or profile.get("timezone") or get_settings().default_timezone
    parts = [f"Now: {clock_line(tz)}.", f"The user: {profile_text(profile)}.", RULES, outputs_text()]
    convo = conversation_text(db, trigger.get("session_id"))
    if convo:
        parts.append("The chat this job came from (latest last):\n" + convo)
    work = open_work_text(db)
    if work:
        parts.append("Open work you may need to follow up on:\n" + work)
    return "\n\n".join(parts)
