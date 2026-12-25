"""Facts about a chat message, stated by the model; what happens with them is decided in code (chatcaps.pick)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from agentoodle.llm.ollama import OllamaClient

logger = logging.getLogger("agentoodle.chatcaps")


@dataclass
class Request:
    text: str
    show_as: str = "words"            # words / chart / network / diagram / picture / work (something to carry out)
    chart_kind: str = "unspecified"
    thing: str = "nothing"            # nothing / board / agent / tool: something kept by the platform
    operation: str = "none"           # none / create / change / delete / look_at
    board_id: str = ""
    agent: str = ""                   # one of the person's own agents that MESSAGE gives work to
    full_text: str = ""               # with the list of attached files, for work that is handed on
    data_from: str = "no_data"
    elsewhere: str = ""               # "files" (on the computer) or "web": not in connected data, somebody has to go and look
    source: Any = None                # the connected database (models.DataSource) the facts are in
    about_numbers: bool = False
    changes_records: bool = False     # rows of the stored data are to be added, edited or deleted
    later: bool = False
    also: str = ""                    # what must happen besides showing it
    confirms: bool | None = None      # yes/no to the question the chat asked last
    history: list[dict[str, str]] = field(default_factory=list)
    attachments: list[Any] = field(default_factory=list)
    earlier: dict[str, Any] | None = None      # the last table or chart shown in this conversation
    asked: dict[str, Any] | None = None        # what the chat asked to confirm last
    model: str | None = None

    def facts(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("show_as", "chart_kind", "thing", "operation", "data_from", "about_numbers")}


_SYSTEM = """Establish facts about MESSAGE. Do not answer it. EARLIER only tells what words like "it" mean.
- "wants": what MESSAGE asks for, max 12 words
- "gets": the one thing the person gets:
  "answer": words, a number, a list, a table, code or a document written in the reply, or a conversation
  "chart": bars, a line, a pie or points drawn from numbers, shown once
  "network": a graph of which people or things are connected to which
  "diagram": boxes and arrows: an architecture, a process, a flowchart, steps
  "picture": an image, illustration, logo, photo or drawing made or edited
  "board": a dashboard, tracker or small app of this platform that stays and is made, changed or deleted
  "agent": a new or changed AI agent or assistant that stays and can be used again
  "tool": a new tool or function that is added to this platform and stays, so that agents can call it (not code to read or a script to save)
  "work_done": something carried out: a program opened, a file saved, a message sent, research on the web, a page watched
- "chart_kind": "bar", "line", "pie", "scatter" only when MESSAGE names it, else "unspecified"
- "operation": for a board, agent or tool: "create" (it does not exist yet), "change" (add, edit, rename, remove a part of it), "delete" (get rid of the whole thing); else "none"
- "board": which of BOARDS it is about: its name; "none" when it is a new one or not about a board
- "agent": the one of AGENTS that MESSAGE calls by its name to give it work; "none" when no name is said ("my agents" names nobody)
- "data_from": where the facts for the result come from. "the_message" (MESSAGE itself contains them), "attached_file" (ATTACHED lists it), "shown_earlier" (the table or chart of LAST SHOWN), "this_platform" (what this app did: its jobs, runs, failures, agents, tool calls, model answers with their latency and tokens, approvals, schedules, boards), "database" (one of DATABASES has tables for it), "my_other_files" (documents or data elsewhere on the computer), "the_web", "no_data" (nothing has to be looked up)
- "database": which of DATABASES has the tables the result needs; "none" when none of them does
- "about_numbers": true when the result is counted or calculated from records (how many, total, average, top, share, list of records), else false
- "changes_records": true when MESSAGE wants records in the stored data itself added, edited or deleted; false when they are only read, counted, filtered or shown
- "when": "later_or_repeatedly" when the work has to start by itself later or again (every day, at 5, when it changes, keep watching); else "now", also for something made now that is used again and again
- "also": what must happen besides showing the result, in the words of MESSAGE ("save it as a file", "email it to Priya"); "" when nothing
JSON only."""


def _schema(boards: list[str], agents: list[str], databases: list[str]) -> dict[str, Any]:
    one = lambda *v: {"type": "string", "enum": list(v)}  # noqa: E731
    props = {"wants": {"type": "string"}, "gets": one("answer", "chart", "network", "diagram", "picture", "board", "agent", "tool", "work_done"),
             "chart_kind": one("unspecified", "bar", "line", "pie", "scatter"), 
             "operation": one("none", "create", "change", "delete"), "board": one("none", *boards), "agent": one("none", *agents),
             "data_from": one("the_message", "attached_file", "shown_earlier", "this_platform", "database", "my_other_files", "the_web", "no_data"),
             "database": one("none", *databases), "about_numbers": {"type": "boolean"}, "changes_records": {"type": "boolean"}, "when": one("now", "later_or_repeatedly"), "also": {"type": "string"}}
    return {"type": "object", "properties": props, "required": list(props)}


def _last_shown(db, session_id) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str]:
    """(last table shown, open question, board last talked about) of this conversation."""
    from agentoodle.models import ChatMessage

    shown, asked, board = None, None, ""
    rows = list(db.scalars(select(ChatMessage).where(ChatMessage.session_id == session_id, ChatMessage.role == "assistant")
                           .order_by(ChatMessage.created_at.desc()).limit(8))) if session_id else []
    for i, row in enumerate(rows):
        payload = row.payload or {}
        if i == 0:
            asked = payload.get("confirm")
        if shown is None and ((payload.get("analysis") or {}).get("result") or {}).get("rows"):
            shown = payload["analysis"]
        board = board or str((payload.get("app") or {}).get("id") or "")
    return shown, asked, board


_ANSWER = """The assistant asked a person to confirm something. Judge the person's REPLY. JSON:
"reply_means": what the reply says about the action asked about, in a few words
"refuses": true when the reply says no, stops it, or wants things to stay as they are
"new_request": true when the reply asks a question, asks for something else, or sets a condition first
"agrees": true only when the reply plainly tells the assistant to go ahead with exactly that action"""


async def answered(question: str, text: str, model: str | None) -> bool | None:
    """Yes, no, or None when the message is not an answer. What was asked cannot be undone, so a yes counts only when it is said
    plainly, nothing speaks against it and a second reading agrees; anything unclear is not a yes."""
    flag = {"type": "boolean"}

    async def read() -> bool | None:
        reply = await asyncio.wait_for(OllamaClient().chat(
            [{"role": "system", "content": _ANSWER}, {"role": "user", "content": f"ACTION TO CONFIRM: {question[:600]}\nREPLY: {text[:600]}"}], model=model,
            temperature=0.0, max_tokens=120, response_format={"type": "object", "additionalProperties": False, "required": ["reply_means", "refuses", "new_request", "agrees"],
                                                              "properties": {"reply_means": {"type": "string"}, "refuses": flag, "new_request": flag, "agrees": flag}}), 9)
        got = json.loads(reply.get("content") or "{}")
        if got.get("new_request") is not False:
            return None
        return True if got.get("agrees") is True and got.get("refuses") is False else False if got.get("refuses") is True and got.get("agrees") is False else None

    try:
        first = await read()
        return first if not first else (True if await read() else None)
    except Exception as exc:  # noqa: BLE001 - not understood is not a yes
        logger.warning("answer not understood: %s", type(exc).__name__)
        return None


_KEPT = """MESSAGE asks for something to be made. What is it? JSON "made":
"tool": a tool or function that is added to this platform, so that its agents can call it
"agent": an AI agent or assistant with a role, that the person can give work to again
"file_or_text": code, a script, a document or text that the person reads, or that is saved as a file
"something_else": anything else"""


_WHERE = """BOARD is a board that exists already. MESSAGE asks for something to be made. Where does it go? JSON "made":
"new_board": MESSAGE asks for a board of its own (create a board, build a tracker), whatever it is about
"on_this_board": MESSAGE names BOARD, or points at it (this board, it), as the place that gets a new part"""


async def _which(system: str, text: str, answers: list[str], model: str | None) -> str:
    """One question about what is to be made. "" when it could not be asked: the first reading then stands."""
    try:
        reply = await asyncio.wait_for(OllamaClient().chat(
            [{"role": "system", "content": system}, {"role": "user", "content": text}], model=model, temperature=0.0, max_tokens=40,
            response_format={"type": "object", "additionalProperties": False, "required": ["made"],
                             "properties": {"made": {"type": "string", "enum": answers}}}), 9)
        return str(json.loads(reply.get("content") or "{}").get("made") or "")
    except Exception as exc:  # noqa: BLE001
        logger.warning("what is to be made was not understood: %s", type(exc).__name__)
        return ""


async def _kept(text: str, model: str | None) -> str:
    return await _which(_KEPT, f"MESSAGE: {text[:1500]}", ["tool", "agent", "file_or_text", "something_else"], model)


def _named(name: str, text: str) -> bool:
    """At least half of the words of the name are in the text."""
    called = set(re.findall(r"\w{3,}", name.lower()))
    return bool(called) and len(called & set(re.findall(r"\w{3,}", text.lower()))) * 2 >= len(called)


async def reply(db, text: str, history: list[dict[str, str]], session_id, model: str | None) -> Request | None:
    """The yes or no to what the chat asked to confirm last; None when nothing was asked, or the message is about something else."""
    asked = _last_shown(db, session_id)[1]
    said = await answered(str(asked.get("question") or ""), text, model) if asked else None
    return None if said is None else Request(text=text, full_text=text, history=history, asked=asked, model=model, confirms=said)


async def understand(db, text: str, history: list[dict[str, str]], session_id=None, attachments: list[Any] | None = None,
                     model: str | None = None, board_id: str = "") -> Request:
    from agentoodle.chatcaps.agents import own_agents
    from agentoodle.chatcaps import tables
    from agentoodle.models import ChatAttachment, GeneratedApp

    shown, _, last_board = _last_shown(db, session_id)
    last_board = board_id or last_board
    files = list(attachments or [])
    if not files and session_id:                             # "now per region" still means the file sent before
        files = list(db.scalars(select(ChatAttachment).where(ChatAttachment.session_id == session_id)
                                .order_by(ChatAttachment.created_at.desc()).limit(4)))
    apps = list(db.scalars(select(GeneratedApp).where(GeneratedApp.status != "deleted").order_by(GeneratedApp.created_at.desc()).limit(40)))
    names: dict[str, str] = {}
    for a in apps:
        names.setdefault(a.name, str(a.id))
    databases = {s.name: s for s in tables.connected(db)}
    helpers = [a.name for a in own_agents(db)][:40]
    r = Request(text=text, history=history, attachments=files, earlier=shown, model=model)
    facts = {"BOARDS": [n + (" (talked about just now)" if i == last_board else "") for n, i in names.items()],
             "AGENTS": helpers,
             "DATABASES": [tables.outline(s) for s in databases.values()],
             "ATTACHED": [f"{f.filename} ({f.category})" for f in files],
             "LAST SHOWN": f"{shown.get('question')}: columns {', '.join((shown.get('result') or {}).get('columns') or [])}"[:300] if shown else "",
             "EARLIER": [f"{h.get('role')}: {h.get('content') or ''}" for h in history], "MESSAGE": text}
    async def ask() -> dict[str, Any]:
        return await asyncio.wait_for(OllamaClient().chat(
            [{"role": "system", "content": f"{_SYSTEM}\nToday is {datetime.now(timezone.utc).date().isoformat()}."},
             {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}],
            model=model, temperature=0.0, response_format=_schema(list(names), helpers, list(databases)), max_tokens=260), 9)

    try:
        try:
            reply = await ask()
        except Exception:  # noqa: BLE001 - one slow or lost answer is not a verdict
            reply = await ask()
        got = json.loads(reply.get("content") or "{}")
    except Exception as exc:  # noqa: BLE001 - unanswered: the chat works as it did without capabilities
        logger.warning("chat request not understood: %s", type(exc).__name__)
        return r
    gets = str(got.get("gets") or "answer")
    if got.get("operation") == "create" and gets in {"answer", "work_done", "agent", "tool"}:
        kept = await _kept(text, model)                       # something is made: what it is, is asked on its own
        gets = kept if kept in {"agent", "tool"} else "work_done" if kept == "file_or_text" and gets in {"agent", "tool"} else gets
    r.show_as = gets if gets in {"chart", "network", "diagram", "picture"} else "work" if gets == "work_done" else "words"
    r.thing = gets if gets in {"board", "agent", "tool"} else "nothing"
    r.chart_kind = str(got.get("chart_kind") or "unspecified")
    r.board_id = names.get(str(got.get("board") or ""), "")
    r.operation = str(got.get("operation") or "none")
    name = str(got.get("board") or "")
    meant = r.board_id == last_board or _named(name, text)
    if r.board_id and r.show_as != "picture" and (r.operation == "create" or r.operation == "change" and not meant):
        # Something is made, or a board is changed that nobody mentioned. Made without naming a board: a new one. Else: a new one, or a part of that one? Asked on its own.
        if r.operation == "create" and not meant or await _which(_WHERE, f"BOARD: {name}{' (talked about just now)' if r.board_id == last_board else ''}\nMESSAGE: {text[:1500]}",
                        ["new_board", "on_this_board"], model) != "on_this_board":
            r.board_id, r.operation = "", "create"
    if r.board_id and r.operation in {"create", "change", "delete"} and r.show_as != "picture" and r.thing in {"nothing", "board"}:
        r.thing = "board"                                     # an existing board is named and something is to happen to it:
        r.operation = "change" if r.operation == "create" else r.operation      # "add a line chart to Sales" changes Sales
    if r.thing == "nothing":
        r.operation = "none"
    r.data_from, r.about_numbers = str(got.get("data_from") or "no_data"), bool(got.get("about_numbers"))
    r.elsewhere = {"my_other_files": "files", "the_web": "web"}.get(r.data_from, "")
    r.changes_records = bool(got.get("changes_records")) and r.show_as in {"words", "work"}
    r.later = got.get("when") == "later_or_repeatedly"
    r.also = str(got.get("also") or "") if re.search(r"\w", str(got.get("also") or "")) else ""
    r.agent = str(got.get("agent") or "") if got.get("agent") in helpers else ""
    if r.agent and not _named(r.agent, text):
        r.agent = ""                                          # its name is not in the message
    if board_id:                                             # chosen by hand in the composer: the message is about this board
        r.thing, r.board_id = "board", board_id
        r.operation = r.operation if r.operation == "delete" else "change"
    # What the facts point at must exist.
    if attachments and r.data_from != "the_message" and any(a.category == "structured" for a in attachments):
        r.data_from = "attached_file"                         # sent together with this very message
    if r.changes_records and got.get("database") not in databases:
        got["database"] = next((n for n in databases if _named(n, text)), "none")
    if r.changes_records and got["database"] in databases:
        r.data_from = "database"
    r.source = databases.get(str(got.get("database") or "")) if r.data_from == "database" else None
    if r.data_from == "database" and r.source is None:
        r.data_from = "my_other_files"
    if r.data_from == "attached_file" and not files:
        r.data_from = "my_other_files"
    if r.data_from == "shown_earlier" and not shown:
        r.data_from = "attached_file" if files else "no_data"
    return r
