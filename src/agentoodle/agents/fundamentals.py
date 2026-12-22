"""What every agent knows and how every agent works, added to every agent (and the chat) at run time.

Time awareness, the user's profile and preferences, the conversation the job came from, open tasks for follow-up, and
the working rules: plan in steps, use any tool (look up how when unsure), check your own answer, say what you do not
know. The profile is a platform setting: edited under Settings → Profile and learned from chat ("remember that ...").
"""
from __future__ import annotations

import re
from datetime import timezone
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


_ONE = ("name", "profession", "location", "timezone", "language", "working_style")      # one value each; the rest are lists
_PROFILE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["asks", "said"], "properties": {"asks": {"type": "array", "maxItems": 12, "items": {"type": "string"}}, "said": {"type": "array", "maxItems": 5, "items": {
    "type": "object", "additionalProperties": False, "required": ["words", "about", "kind", "value", "holds"], "properties": {
        "words": {"type": "string"}, "about": {"type": "string", "enum": ["the writer", "a thing or a task", "somebody else"]},
        "kind": {"type": "string", "enum": [*_ONE, "preference", "fact"]}, "value": {"type": "string"}, "holds": {"type": "string", "enum": ["always", "now"]}}}}}}
_PROFILE_SYSTEM = """MESSAGE was written by a person to their assistant. First copy into JSON "asks" the exact words of every question, task and wish in it: what they want to be told or done now, each item of a list by itself.
Then list what the person says about THEMSELVES that JSON "said", one entry for each separate thing (work and place in one sentence are two entries):
"words": the exact words of MESSAGE that say it
"about": whom or what those words describe: "the writer" only when the person speaks of themselves (I, me, my); a name given to a file, a board, an agent or a job describes "a thing or a task"
"kind": name (what they are called), profession (what they work as), location (where they live or work), timezone, language, working_style, "preference" (how they want to be answered or worked with, always) or "fact" (anything else lasting)
"value": it in a few words, without "I" or "my"
"holds": "always" when it will still be true next month, "now" for a mood, a state or a plan of today
A request, a question and something you know yourself are not in the list. Most messages say nothing about the writer: "said" is then []."""


_SAYS = {"name": "The writer is called {}.", "profession": "The writer works as {}.", "location": "The writer lives or works in {}.",
         "timezone": "The writer's timezone is {}.", "language": "The writer's language is {}.", "working_style": "The writer works like this: {}."}
_WHOSE = """MESSAGE was written by a person (the writer) to their assistant. Does MESSAGE itself say STATEMENT? JSON
"who": whom or what the matching words of MESSAGE are about
"says": "yes" when MESSAGE says it of the writer, "no" when it says it of another person or of a thing to be made, or does not say it"""


def _flat(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


async def extract_profile(text: str, chat) -> dict[str, Any]:
    """The profile patch the model finds in one message ({} when nothing). `chat(messages, schema)` returns a reply.
    Only what the message itself says counts: the words must be in it, and a name or place must be spelled there."""
    if not text or len(text) > 2000:
        return {}
    try:
        reply = await chat([{"role": "system", "content": _PROFILE_SYSTEM}, {"role": "user", "content": f"MESSAGE: {text}"}], _PROFILE_SCHEMA)
        import json as _json

        got = _json.loads(reply.get("content") or "{}")
        said, asks = got.get("said") or [], [str(a) for a in got.get("asks") or []]
    except Exception:  # noqa: BLE001 — profile learning is best effort
        return {}
    patch: dict[str, Any] = {}
    facts: list[str] = []
    whole = f" {_flat(text)} "
    asked = [f" {_flat(a)} " for a in asks if len(_flat(a)) > 3]
    for item in said:
        words, value = _flat(str(item.get("words") or "")), " ".join(str(item.get("value") or "").split())
        if item.get("about") != "the writer" or item.get("holds") == "now" or not words or not value or f" {words} " not in whole:
            continue
        # What they want to know today is no fact about them. "Which ports are open" once stood in the profile, and so in every job's memory.
        if item.get("kind") != "preference" and any(f" {words} " in a or a in f" {words} " for a in asked):
            continue
        kind = item.get("kind")
        if kind in ("name", "location") and f" {_flat(value)} " not in whole:
            continue
        if kind in _ONE:
            patch[kind] = value[:120]
        else:
            facts.append(f"Prefers {re.sub(r'^prefers? ', '', value, flags=re.I)[:200]}" if kind == "preference" else value[:300])
    if facts:
        patch["facts"] = facts[:5]
    if not patch:
        return {}
    # What is kept about a person is kept for long and read by every agent: each note is looked at once more, by itself.
    async def true(statement: str) -> bool:
        try:
            reply = await chat([{"role": "system", "content": _WHOSE}, {"role": "user", "content": _json.dumps({"MESSAGE": text, "STATEMENT": statement}, ensure_ascii=False)}],
                               {"type": "object", "additionalProperties": False, "required": ["who", "says"], "properties": {
                                   "who": {"type": "string"}, "says": {"type": "string", "enum": ["yes", "no"]}}})
            return _json.loads(reply.get("content") or "{}").get("says") == "yes"
        except Exception:  # noqa: BLE001
            return False

    kept = {k: v for k, v in patch.items() if k != "facts" and await true(_SAYS[k].format(v))}
    facts = [f for f in patch.get("facts", []) if await true(
        f"The writer wants every answer, whatever it is about, like this: {f[8:]}." if f.startswith("Prefers ") else f"About the writer: {f}.")]
    return {**kept, **({"facts": facts} if facts else {})}


async def learn_profile(text: str) -> dict[str, Any]:
    """Background: understand what the person said about themselves and save it (own session; never raises)."""
    try:
        from agentoodle.db import SessionLocal
        from agentoodle.llm.ollama import OllamaClient
        from agentoodle.llm.roles import role_model

        async def chat(messages, schema):
            return await OllamaClient().chat(messages, model=role_model("decision"), temperature=0.0,
                                             response_format=schema, max_tokens=700)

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
        open_tasks = list(db.execute(select(Task.status, Task.prompt).where(Task.status.in_(("queued", "running", "awaiting_approval", "needs_configuration")))
                                     .order_by(Task.created_at.desc()).limit(limit)))
        schedules = list(db.execute(select(AgentSchedule.name, AgentSchedule.cron_expression).where(AgentSchedule.enabled.is_(True)).limit(limit)))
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
