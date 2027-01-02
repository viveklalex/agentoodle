"""The memory tool: documents the agents write, rewrite and tidy themselves, and one search over them and over everything else the platform kept.

owner.md (who the person is, what they like) and memory.md (lasting facts, and where the rest stands) are in front of every agent from the start, with what the person's
own vault holds as true; any other document is opened when it is needed. They lie encrypted in the vault (evomind/personal.py): the earlier version of a document stays in its
history when it is rewritten or removed, so nothing is lost by a wrong pen stroke.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from agentoodle.core.structure import PAPERS
from agentoodle.evomind import personal

logger = logging.getLogger("agentoodle.memory")
ALWAYS = ("owner.md", "memory.md")


def _norm_name(name: Any) -> str | None:
    clean = str(name or "").strip().replace("\\", "/").lower()
    clean = clean if clean.endswith(".md") else f"{clean}.md"
    return clean if re.fullmatch(r"[\w-][\w .-]*(/[\w-][\w .-]*)*\.md", clean) and ".." not in clean else None


def _mine(agent: Any) -> set[str] | None:
    """Which papers of departments the one who asks reads; None: every one."""
    if agent is None:
        return None
    from uuid import UUID

    from agentoodle.core import structure
    from agentoodle.db import PlatformSession
    from agentoodle.models import Agent

    with PlatformSession() as db:
        return structure.papers(db, db.get(Agent, UUID(str(agent))))


def _documents(agent: Any = None) -> dict[str, str]:
    """All documents, whole, by name; those of departments only for their people. `agent`: the number of who asks, nothing for the platform and the Overseer."""
    mine = _mine(agent)
    return {name: text for name, d in personal.documents().items() if (text := str(d.get("text") or "").strip()) and (mine is None or not name.startswith(PAPERS) or name in mine)}


def _owner_facts() -> list[str]:
    """From the vault itself, where they are encrypted. When it is locked or away the agents work without them."""
    from agentoodle.overseer.vault import service, store

    try:
        with store.vault_session() as vault:
            return service.at_hand(vault)
    except Exception as exc:  # noqa: BLE001
        logger.warning("the vault could not be read: %s: %s", type(exc).__name__, str(exc)[:200])
        return []


def at_hand(agent: Any = None) -> str:
    """What every agent has in front of it: the two standing documents and the facts about the person whole, and what the other documents are about."""
    try:
        there, facts = _documents(agent), _owner_facts()
        standing = [*ALWAYS, *(n for n in there if agent is not None and n.startswith(PAPERS) and _mine(agent) is not None)]
    except Exception as exc:  # noqa: BLE001 - an agent works without its memory rather than not at all, and it is said
        logger.warning("the standing memory could not be read: %s: %s", type(exc).__name__, str(exc)[:200])
        return ""
    parts = [f"### {n}\n{there[n]}" for n in standing if n in there]
    if facts:
        parts.append("### What is known about the person and what they do\n" + "\n".join(f"- {f}" for f in facts))
    rest = [f"- {n}: {next((ln.strip('# ').strip() for ln in text.splitlines() if ln.strip()), '')}" for n, text in there.items() if n not in standing]
    return "\n\n".join([*parts, *(["### Other documents, open them when they concern your task\n" + "\n".join(rest)] if rest else [])])


def _passages(query: str, agent: Any = None) -> list[dict[str, Any]]:
    """The passages of the documents, and the facts about the person, in which words of the question stand; those with the most of them first."""
    words = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 2}
    parts = [(name, part) for name, text in _documents(agent).items() for part in re.split(r"\n\s*\n", text)] + [("about the person", f) for f in _owner_facts()]
    found = [(len(words & set(re.findall(r"\w+", f"{name} {part}".lower()))), {"file": name, "text": part.strip()}) for name, part in parts]
    return [f for hits, f in sorted(found, key=lambda x: -x[0]) if hits]


SPEC = {"type": "function", "function": {
    "name": "memory",
    "description": "What is known from before, and what later work needs. The documents owner.md and memory.md stand in front of you already. Choose an action:\n"
                   "- search: look for `query` in these documents, in all earlier work and results, in what was learned about the person's world, and in old chats with coding agents. "
                   "For the last or latest conversation with a coding agent (Antigravity, Claude Code, Cursor, Codex, Gemini, OpenCode…) give `agent` (its slug, e.g. antigravity, claude_code) and `recent`=true; "
                   "`query` may then be left out: its newest sessions come back in `old_chats`.\n"
                   "- open: the whole of `name` (a document, or the id of an earlier result that search gave you).\n"
                   "- jobs: the record of all jobs of the last `hours` (24 when not given): what was done and when, newest first, and what went wrong, how often and why; with `name` the number of a job, that job. What was done last or on a day stands here; search finds by meaning, not by time.\n"
                   "- connected: how `query` and `to` have to do with each other (two people, projects, files, jobs …), step by step, with the proof of every link.\n"
                   "- changed: what became different: what it was, what it is now, when, and what hangs on it; `query` names the thing, without it whatever changed last.\n"
                   "- ahead: everything that lies before the person, in one list: what they mean to do, goals, plans, reminders, what they promised and what waits for them, each with its day.\n"
                   "- noticed: what the watching part of the platform wrote down: its decisions and why, what waits for approval, trust, forecasts, the newest entries of the connected apps; `query` says what you want to know.\n"
                   "- add: put `text` at the end of document `name` (made when it is not there).\n"
                   "- write: `text` is the whole new content of document `name`: to put right, shorten or bring order into it. Open it first, so that nothing is lost.\n"
                   "- forget: remove document `name`.\n"
                   "Worth keeping: what the person likes, decided or corrected; facts that stay true; a way of working that did or did not succeed. Not worth it: what is only true today.",
    "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["search", "open", "jobs", "connected", "changed", "ahead", "noticed", "add", "write", "forget"]}, "query": {"type": "string"}, "to": {"type": "string", "description": "for connected: the other thing"},
                                                    "agent": {"type": "string", "description": "Optional coding-agent slug filter for past conversations (e.g. antigravity, claude_code, cursor, codex, gemini, opencode, copilot)."},
                                                    "recent": {"type": "boolean", "description": "Set true with search to return newest coding-agent conversations first via timeline."},
                                                    "name": {"type": "string"}, "text": {"type": "string"}, "hours": {"type": "integer"}}, "required": ["action"]}}}
WRITES = {"add", "write", "forget"}


async def run(args: dict[str, Any], older, may_write: bool = True, foreign: bool = False, agent: Any = None) -> dict[str, Any]:
    """`older(tool, arguments)` asks the other stores. `foreign`: this job read things from outside, so what it writes down says so."""
    action = str(args.get("action") or "").strip().lower()
    if action == "search":
        query = str(args.get("query") or args.get("text") or args.get("name") or "").strip()
        agent_slug = str(args.get("agent") or "").strip()
        recent = bool(args.get("recent"))
        if agent_slug or recent:
            # When scoped to a coding agent + recent=true, skip work_memory/world_recall noise (prevents prior wrong answers from poisoning timeline results).
            effective_q = "" if (recent and agent_slug and query.casefold().replace("-", "_").replace(" ", "_") == agent_slug.casefold()) else query
            hist_args: dict[str, Any] = {"query": effective_q}
            if agent_slug:
                hist_args["agent"] = agent_slug
            if recent:
                hist_args["recent"] = True
            if not effective_q or (recent and agent_slug):
                res = await older("history_search", hist_args)
                return {"ok": True, "old_chats": res}
        elif not query:
            return {"ok": False, "error": "query is missing: what are you looking for?"}
        else:
            hist_args = {"query": query}
        asked = (("earlier_work", "work_memory_search"), ("the_persons_world", "world_recall"), ("old_chats", "history_search"))
        from agentoodle.overseer import rooms

        said = await asyncio.gather(asyncio.to_thread(_passages, query, agent), asyncio.to_thread(rooms.recalled, query, agent), *(older(tool, hist_args if tool == "history_search" else {"query": query}) for _, tool in asked), return_exceptions=True)
        return {"ok": True, **{k: ({"ok": False, "error": str(r)} if isinstance(r, BaseException) else r) for k, r in zip(("files", "said_in_rooms", *(k for k, _ in asked)), said)}}
    if action == "jobs":
        return await older("job_status", {**({"job_id": args["name"]} if args.get("name") else {}), **({"hours": args["hours"]} if args.get("hours") else {})})
    if action == "connected":
        if not str(args.get("query") or "").strip() or not str(args.get("to") or "").strip():
            return {"ok": False, "error": "connected needs query and to: the two things."}
        return await older("world_recall", {"query": str(args["query"]), "to": str(args["to"])})
    if action == "changed":
        return await older("world_recall", {"query": str(args.get("query") or args.get("name") or ""), "changes": True})
    if action == "ahead":
        return {"ok": True, "ahead": await asyncio.to_thread(_ahead)}
    if action == "noticed":
        return await older("watch_records", {"query": str(args.get("query") or args.get("text") or args.get("name") or "")})
    if action not in {"open", *WRITES}:
        return {"ok": False, "error": "action is one of: search, open, jobs, connected, changed, ahead, noticed, add, write, forget."}
    name = str(args.get("name") or "").strip()
    if action == "open" and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]{27}", name):
        found = await older("work_memory_search", {"id": name})
        return found if found.get("ok") else await older("world_recall", {"id": name})
    rel_name = _norm_name(name)
    if rel_name is None:
        return {"ok": False, "error": f"{name or 'an empty name'} is no name for a memory document. Use letters, digits and -, for example travel.md or work/invoices.md."}
    try:
        return await asyncio.to_thread(_document, action, rel_name, str(args.get("text") or "").strip(), may_write, foreign, agent)
    except Exception as exc:  # noqa: BLE001 - said to the agent, which can go on without it
        return {"ok": False, "error": f"The memory could not be {'read' if action == 'open' else 'changed'}: {type(exc).__name__}: {exc}"}


def move(name: str, to: str) -> None:
    """A document gets another name; is there one of that name already, it goes to its end. The earlier one stays in the history."""
    from agentoodle.db import PlatformSession

    try:
        if not (text := _documents().get(name)):
            return
        with PlatformSession() as db:
            row = personal.held(db, personal.DOCUMENT + to)
            before = str((row.value or {}).get("text") or "")
            row.value = {"text": f"{before}\n\n{text}".strip(), "foreign": bool((row.value or {}).get("foreign") or (personal.documents().get(name) or {}).get("foreign"))}
            personal.held(db, personal.DOCUMENT + name).forget()
            db.commit()
    except Exception as exc:  # noqa: BLE001 - the department has its new name all the same, and it is said
        logger.warning("%s could not be renamed to %s: %s: %s", name, to, type(exc).__name__, str(exc)[:200])


def _ahead() -> list[dict[str, Any]]:
    from agentoodle import ahead
    from agentoodle.db import PlatformSession

    with PlatformSession() as db:
        return [{k: v for k, v in e.items() if v and k != "open"} for e in ahead.everything(db)]


def _document(action: str, name: str, text: str, may_write: bool, foreign: bool, agent: Any = None) -> dict[str, Any]:
    from agentoodle.db import PlatformSession

    record = personal.DOCUMENT + name
    if name.startswith(PAPERS) and (mine := _mine(agent)) is not None and name not in mine:
        return {"ok": False, "error": f"{name} belongs to another department. Ask its people.", "there_are": list(_documents(agent))}
    if action == "open":
        if found := _documents(agent).get(name):
            return {"ok": True, "file": name, "text": found}
        return {"ok": False, "error": f"There is no {name}.", "there_are": list(_documents(agent))}
    if not may_write:
        return {"ok": False, "error": "This job is not to be remembered. Nothing was written."}
    if action != "forget" and not text:
        return {"ok": False, "error": "text is missing."}
    with PlatformSession() as db:
        row = personal.held(db, record)                    # nobody else writes it until this is done
        before = str((row.value or {}).get("text") or "")
        if action == "forget":
            if not before:
                return {"ok": False, "error": f"There is no {name}.", "there_are": list(_documents(agent))}
            row.forget()
            db.commit()
            return {"ok": True, "forgotten": name}
        note = f"{text}\n(written in a job that also read things from outside)" if foreign else text
        if action == "add" and note in before:
            return {"ok": True, "file": name, "note": "It stands there already."}
        new = f"{before}\n\n{note}" if action == "add" and before else note
        row.value = {"text": new, "foreign": bool(foreign or (action == "add" and (row.value or {}).get("foreign")))}
        db.commit()
        return {"ok": True, "file": name, "version": row.version, "text": new}
