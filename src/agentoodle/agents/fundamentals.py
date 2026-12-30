"""What every agent is told about the person, their folder and the other work going on. The profile is a platform setting: edited under Settings → Profile and learned from the chat."""
from __future__ import annotations

import textwrap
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
        from sqlalchemy import select

        from agentoodle.evomind import work as evomind_work
        from agentoodle.evomind.storage import EvoAssertion, EvoEntity

        expected: set[str] = set()
        for key in PROFILE_FIELDS:
            if current.get(key):
                label = f"User profile: {key}"
                expected.add(label)
                evomind_work.remember_shared(db, label, {"value": current[key]}, node_type="user_profile",
                                             provenance={"source": "user_profile"})
        for fact in current.get("facts", []):
            label = f"User said: {str(fact)[:200]}"
            expected.add(label)
            evomind_work.remember_shared(db, label, {"fact": fact}, node_type="user_profile",
                                         provenance={"source": "user_profile"})
        # Two-way sync: supersede & remove stale user_profile rows cleared or deleted by the owner.
        stale = list(db.scalars(select(EvoEntity).where(
            EvoEntity.cell_id == "default",
            EvoEntity.scope == "project",
            EvoEntity.entity_type == "user_profile",
        )))
        for ent in stale:
            if ent.canonical_name not in expected:
                for a in db.scalars(select(EvoAssertion).where(
                    EvoAssertion.cell_id == "default",
                    EvoAssertion.entity_id == ent.entity_id,
                    EvoAssertion.kind == "user_profile",
                    EvoAssertion.status == "validated",
                )):
                    a.status = "superseded"
                db.delete(ent)
        db.flush()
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


def open_work_text(db, own=None, limit: int = 6) -> str:
    """What else goes on, as a list of names. The whole texts of the other jobs had stood here, without a word that they are others' work: a job about a building site
    then also solved the puzzles of three other chats, checked servers and searched for prices (2026-12-26). Each can be read whole by its number."""
    from sqlalchemy import select

    from agentoodle.models import AgentSchedule, Task

    try:
        there = list(db.execute(select(Task.id, Task.status, Task.prompt).where(Task.status.in_(("queued", "running", "awaiting_approval", "needs_configuration")), Task.id != own)
                                .order_by(Task.created_at.desc()).limit(limit)))
        schedules = list(db.execute(select(AgentSchedule.name, AgentSchedule.cron_expression).where(AgentSchedule.enabled.is_(True)).limit(limit)))
    except Exception:  # noqa: BLE001
        return ""
    title = lambda text: textwrap.shorten(((text or "").strip().splitlines() or [""])[0], 90, placeholder=" …")  # noqa: E731
    lines = [f"- job {str(t.id)[:8]} ({t.status.replace('_', ' ')}): {title(t.prompt)}" for t in there]
    lines += [f"- repeats by itself ({s.cron_expression}): {title(s.name)}" for s in schedules]
    return ("WHAT ELSE GOES ON (other work, done by others at the same time. None of it is yours: your work is only what the person writes to you below. "
            "It stands here so that you know of it when they ask; memory, action \"jobs\", tells more of a job by its number):\n" + "\n".join(lines)) if lines else ""


def their_folder() -> str:
    """The folder on the person's computer where everything made for them is kept."""
    import os

    return os.environ.get("AGENTOODLE_OUTPUT_DIR", "").strip() or "~/Documents/Agentoodle"


def outputs_text() -> str:
    host = their_folder()
    return (f"Saving files: when the person names a folder or file path, save exactly there. Otherwise what you make (reports, documents, slides, spreadsheets, images, code) is kept in {host} "
            "on their computer. The files tool and the programs you run open that folder by this very path; write it out in full wherever you name a file, also to the person.")
