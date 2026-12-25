"""What the chat can do besides answering in words and starting jobs.

The chat orchestrates; every capability lives here in a module of its own and can be used without the chat:
  understand.py  what exactly is to be made (shown how, about what, data from where), once the chat has decided that something is
  tables.py      any data as SQL tables for one question: attached files, an earlier result, the platform's own activity
  visuals.py     interactive charts, networks and diagrams from those tables or from the message itself
  boards.py      change or delete an AI Board by talking about it
  images.py      pictures: the registry's image model, or a labelled vector drawing when none is connected
  agents.py      a permanent agent from a description
  toolmaker.py   a new tool from a description: written, shown, and after a yes tried in the sandbox and registered
run() picks by code from the stated facts. None = none of these: the chat goes on to an answer or a job as before.
"""
from __future__ import annotations

import logging
from typing import Any

from agentoodle.chatcaps.understand import Request, reply, understand

logger = logging.getLogger("agentoodle.chatcaps")

SHOWN = {"chart", "network", "diagram"}


def pick(r: Request) -> str | None:
    """Capability for the stated facts. Anything that must happen later, repeatedly or on the web stays a job."""
    if r.confirms is not None:
        return "confirmed"
    if r.later:
        return None
    if r.agent and r.operation not in {"create", "delete"}:
        return "give_work"
    if r.changes_records and r.data_from != "the_message" and r.thing == "nothing":
        return "read_only" if r.source is not None else None  # never answered with a count of what was to be changed
    if r.thing == "tool" and r.operation == "create":
        return "tool"                                         # "... and use it for X": X is its trial run
    if r.also:
        return None
    if r.thing == "board" and r.operation in {"change", "delete"} and r.board_id:
        return "board"
    if r.thing == "agent" and r.operation == "create":
        return "agent"
    if r.show_as == "picture":
        return "picture"
    if r.thing not in {"", "nothing"}:                       # a new board...: planned as before
        return None
    if r.show_as == "diagram":
        return "visual"
    if r.show_as in SHOWN and r.data_from in {"the_message", "attached_file", "shown_earlier", "this_platform", "database"}:
        return "visual"
    if r.show_as == "words" and r.about_numbers and r.data_from in {"attached_file", "this_platform", "database"}:
        return "visual"                                       # a question whose answer is counted, not remembered
    return None


async def read_only(db, r: Request) -> dict[str, Any]:
    return {"kind": "answer", "message": f"I changed nothing: **{r.source.name}** is connected for reading only, so I cannot add, edit or delete records in it. "
                                         "I can show you exactly which records your request is about, so that you can change them yourself."}


async def run(db, r: Request) -> dict[str, Any] | None:
    """The chat result ({kind, message, ...}) or None. A capability that cannot do it hands the request on, with the reason."""
    from agentoodle.chatcaps import agents, boards, images, toolmaker, visuals

    name = pick(r)
    if name is None:
        return None
    try:
        result = await {"visual": visuals.show, "board": boards.edit, "tool": toolmaker.create, "read_only": read_only,
                        "confirmed": toolmaker.confirmed if (r.asked or {}).get("action") == "add_tool" else boards.confirmed, "agent": agents.create, "give_work": agents.give_work,
                        "picture": images.show}[name](db, r)
    except Exception as exc:  # noqa: BLE001 - the chat still has its other ways to help
        logger.warning("capability %s failed: %s: %s", name, type(exc).__name__, str(exc)[:300])
        db.rollback()
        return None
    if result is not None:
        result["capability"] = {"name": name, **r.facts()}
    return result


__all__ = ["Request", "reply", "understand", "pick", "run"]
