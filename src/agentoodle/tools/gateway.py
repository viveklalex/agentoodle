from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from agentoodle.config import get_settings
from agentoodle.models import Agent, DataSource, GeneratedApp
from agentoodle.permissions import permission_engine
import agentoodle.integrations.mcp_bridge as mcp_bridge_module
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.db import SessionLocal
from agentoodle.tools import replaced
from agentoodle.tools.documents import KINDS, OFFICE
from agentoodle.whereabouts import zone

ToolHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


# ------------------------------------------------------------------ desktop input safety (shared by every agent)
# Keyboard/mouse input must go to a named app window, never to "whatever is in front" (that may be the person's chat,
# a password box, or another app). And text whose delivery could not be verified is not typed again blindly.
_DESKTOP_INPUT = {"type_text", "press_key", "hotkey", "click", "double_click", "right_click", "scroll", "set_value",
                  "drag", "type_text_chars", "press_keys"}
_DESKTOP_LOOK = {"get_window_state", "get_desktop_state", "screenshot", "list_windows"}
# Messages an agent may send the owner without asking: per job, and from all agents together per hour.
NOTIFY_PER_JOB = 3
NOTIFY_PER_HOUR = 12
_unverified_typing: dict[tuple[str, str, str], float] = {}
_looked: dict[str, set[str]] = {}       # agent id -> window pids it has read with get_window_state ("*" = whole desktop)


def _desktop_normalize(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """The CUA driver refuses `target` mixed with the legacy scope/pid/window_id fields: keep the explicit target."""
    if name == "mcp__cua__launch_app" and "app" in args and "name" not in args:   # common slip: app= instead of name=
        args["name"] = args.pop("app")
    if _desktop_tool(name) and isinstance(args.get("target"), dict):
        t = args["target"]
        for k in ("pid", "window_id"):
            if k in args and k not in t:
                t[k] = args[k]
        for k in ("scope", "pid", "window_id"):
            args.pop(k, None)
    return args


def _target_pid(args: dict[str, Any]) -> str:
    t = args.get("target") if isinstance(args.get("target"), dict) else {}
    return str(args.get("pid") or t.get("pid") or "")


def _desktop_tool(name: str) -> tuple[str, str] | None:
    for server in ("cua", "computer"):
        prefix = f"mcp__{server}__"
        if name.startswith(prefix):
            return server, name[len(prefix):]
    return None


def _desktop_input_guard(agent: Agent, name: str, args: dict[str, Any], task_id=None) -> dict[str, Any] | None:
    which = _desktop_tool(name)
    if not which or which[1] not in _DESKTOP_INPUT:
        return None
    server, action = which
    t = args.get("target") if isinstance(args.get("target"), dict) else {}
    target = (args.get("pid") or args.get("window_id") or args.get("element_token") or args.get("window") or args.get("app")
              or t.get("pid") or t.get("window_id"))
    if server == "cua" and (str(args.get("scope") or "").lower() == "desktop" or not target or str(target) == "0"):
        return {"ok": False, "tool": name, "blocked_by": "desktop_safety",
                "error": ("Refused: keyboard/mouse input must name the target app window. Typing or clicking into "
                          "'whatever window is in front' can land in the wrong app (for example the person's chat). "
                          "First open or find the app — launch_app(name=...) or list_windows — then call "
                          f"{action} with that app's pid (and window_id). Do not use scope:'desktop'.")}
    if server == "cua":                  # LOOK before ACT: element tokens and window contents come from get_window_state
        seen = _looked.get(str(agent.id), set())
        pid = _target_pid(args)
        if not ("*" in seen or (pid and pid in seen) or (not pid and seen)):
            where = f"get_window_state(pid={pid}, window_id=...)" if pid else "get_window_state(pid, window_id) on the app's window"
            return {"ok": False, "tool": name, "blocked_by": "desktop_safety",
                    "error": (f"Refused: look before you act. Call {where} first, read which page/field is showing, and use "
                              "the element_token values it returns (tokens cannot be guessed). Then retry this "
                              f"{action} on that window.")}
    if action in {"type_text", "set_value"}:
        key = (str(agent.id), str(target), str(args.get("text") or args.get("value") or ""))
        if key in _unverified_typing:
            return {"ok": False, "tool": name, "blocked_by": "desktop_safety",
                    "error": ("Refused: this exact text was already typed into this window and could not be verified. "
                              "Look first (get_window_state on that pid/window) — it is probably there already. "
                              "Typing it again would duplicate it.")}
    return None


def _desktop_input_seen(agent: Agent, name: str, args: dict[str, Any], result: Any, task_id=None) -> None:
    which = _desktop_tool(name)
    if not which:
        return
    action = which[1]
    if action in _DESKTOP_LOOK:          # the agent looked: it may decide again with fresh evidence
        ok = not (isinstance(result, dict) and result.get("ok") is False)
        if ok and action in {"get_window_state", "get_desktop_state", "screenshot"}:
            pid = _target_pid(args)
            looked = _looked.setdefault(str(agent.id), set())
            looked.add(pid if (action == "get_window_state" and pid) else "*")
            if len(_looked) > 500:
                for k in list(_looked)[:250]:
                    _looked.pop(k, None)
        for k in [k for k in _unverified_typing if k[0] == str(agent.id)]:
            _unverified_typing.pop(k, None)
        return
    if action in {"type_text", "set_value"} and isinstance(result, dict) and result.get("ok", True):
        if "unverifiable" in str(result):
            target = args.get("pid") or args.get("window_id") or args.get("element_token")
            import time as _t
            _unverified_typing[(str(agent.id), str(target), str(args.get("text") or args.get("value") or ""))] = _t.time()
            if len(_unverified_typing) > 500:
                for k in list(_unverified_typing)[:250]:
                    _unverified_typing.pop(k, None)


def _read_only_task(db: Session, task_id) -> bool:
    from uuid import UUID

    from agentoodle.models import Task

    try:
        t = db.get(Task, task_id if isinstance(task_id, UUID) else UUID(str(task_id)))
    except (ValueError, TypeError):
        return False
    return bool(t is not None and isinstance(t.trigger_json, dict) and t.trigger_json.get("read_only"))


def _changes_things(name: str, arguments: dict[str, Any] | None) -> bool:
    from agentoodle.hitl.controller import is_high_risk

    if name in {"workspace_write", "tool_create", "skill_run", "skill_save", "reminder", "capability_install"}:
        return True
    from agentoodle import fsguard

    # The file guard knows what a call would create, change or run, whatever the tool is called.
    return is_high_risk(name, arguments or {}) or bool(fsguard.effects(name, dict(arguments or {})))


def refused_as_read_only(db: Session, task_id, name: str, arguments: dict[str, Any] | None) -> bool:
    """A job that may only read: this call is refused at once, so nobody is asked to allow it first."""
    return bool(task_id and _read_only_task(db, task_id) and _changes_things(name, arguments))


def _given_up(item: dict[str, Any]) -> bool:
    """Its own maker says that it is out of date and names what to use instead."""
    return bool(re.search(r"(?:^|\. )DEPRECATED\b", str(((item.get("schema") or {}).get("function") or {}).get("description") or "")))


CHANGES_THE_PAGE = {f"browser_{x}" for x in ("navigate", "navigate_back", "click", "type", "press_key", "select_option", "fill_form", "handle_dialog")}


class ToolGateway:
    """Small deny-by-default tool gateway. Only tools explicitly allowed by an agent can run."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.workspace = self.settings.workspace_dir.resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._handlers: dict[str, ToolHandler] = {
            "time_now": self._time_now,
            "workspace_query": self._workspace_query,
            "workspace_list": self._workspace_list,
            "workspace_read": self._workspace_read,
            "workspace_write": self._workspace_write,
            "document_write": self._document_write,
            "ai_board_list_sources": self._ai_board_list_sources,
            "ai_board_create": self._ai_board_create,
            "ai_board_update": self._ai_board_update,
            "workspace_datasets_list": self._workspace_datasets_list,
            "workspace_records_list": self._workspace_records_list,
            "workspace_record_upsert": self._workspace_record_upsert,
            "workspace_record_delete": self._workspace_record_delete,
            "app_record_list": self._app_record_list,
            "app_record_upsert": self._app_record_upsert,
            "app_record_delete": self._app_record_delete,
            "notify": self._notify,
            "reminder": self._reminder,
            "work_memory_search": self._work_memory_search,
            "work_memory_record": self._work_memory_record,
            "tool_create": self._tool_create,
            "request_tool": self._request_tool,
            "job_create": self._job_create,
            "job_status": self._job_status,
            "agent_stop": self._agent_stop,
            "agent_message": self._agent_message,
            "skill_search": self._skill_search,
            "skill_run": self._skill_run,
            "skill_save": self._skill_save,
            "world_recall": self._world_recall,
            "history_search": self._history_search,
            "result_read": self._result_read,
            "web": self._web,
            "capability_search": self._capability_search,
            "capability_install": self._capability_install,
            "web_collect": self._web_collect,
            "knowledge_query": self._knowledge_query,
            "knowledge_catalog": self._knowledge_catalog,
        }
        # Approved custom tools (custom__<name>): {"schema", "code", "timeout", "id"}; refreshed from the database.
        self.custom_tools: dict[str, dict[str, Any]] = {}
        # Integration tools (int__<namespace>__<action>) for connected applications, e.g. Telegram.
        self.integration_tools: dict[str, dict[str, Any]] = {}
        if self.settings.external_database_url:
            self._handlers["database_query"] = self._database_query

        self._schemas: dict[str, dict[str, Any]] = {
            "work_memory_search": {
                "type": "function", "function": {
                    "name": "work_memory_search",
                    "description": "Search and explore memory: what any agent found, decided, saved or learned in earlier or current jobs, and what you kept for yourself. With query you get what fits by meaning "
                                   "or words; start goes on from there; without query the newest. With id you open one memory whole and see what it is linked to; open those to follow the trail. A job_id opens that job as it went.",
                    "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "id": {"type": "string", "description": "a memory to open"},
                                                                    "limit": {"type": "integer"}, "start": {"type": "integer", "description": "skip that many results"}}},
                },
            },
            "tool_create": {
                "type": "function", "function": {
                    "name": "tool_create",
                    "description": "Propose a NEW reusable tool when no existing tool can do the job. Write Python code that defines run(**arguments) and returns JSON-serialisable data. A human reviews the code; after approval it is tried once with your example in the sandbox and, when that works, becomes the tool custom__<name> for you and future jobs. Nothing runs before approval.",
                    "parameters": {"type": "object", "properties": {
                        "name": {"type": "string", "description": "lowercase_with_underscores, e.g. word_count"},
                        "description": {"type": "string", "description": "what the tool does and returns"},
                        "parameters": {"type": "object", "description": 'JSON schema of the arguments, e.g. {"type":"object","properties":{"text":{"type":"string"}},"required":["text"]}'},
                        "code": {"type": "string", "description": "Python source defining def run(**arguments): ..."},
                        "example": {"type": "object", "description": "arguments for one trial run, e.g. {\"text\": \"two words\"}"}},
                        "required": ["name", "description", "code", "example"]},
                },
            },
            "work_memory_record": {
                "type": "function", "function": {
                    "name": "work_memory_record",
                    "description": "Write into memory. Save a finding, result, decision or artifact (title and summary) so that other agents and later jobs can use it. With id you put right a memory "
                                   "that is wrong or out of date: what you give takes the place of what stood there; with forget=true it goes. You can change what you, this job or an earlier run of it wrote.",
                    "parameters": {"type": "object", "properties": {
                        "title": {"type": "string"}, "summary": {"type": "string"},
                        "id": {"type": "string", "description": "the memory to change or forget"}, "forget": {"type": "boolean"}, "why": {"type": "string", "description": "why it is changed or forgotten"},
                        "kind": {"type": "string", "enum": ["finding", "decision", "artifact", "result", "dataset", "note"]},
                        "related_to": {"type": "array", "items": {"type": "string"}, "description": "ids of related work-memory nodes"}}},
                },
            },
            "web": {"type": "function", "function": {
                "name": "web",
                "description": ("The web, in one tool. action 'research' (default): search the web, read every result page "
                                "in parallel (a real browser for pages that block plain fetching) and return numbered sources "
                                "with excerpts to cite. 'news': choose this for anything current — news, latest or recent "
                                "events, what happened today/this week, live scores, today's prices — it adds news feeds and "
                                "sorts newest first. 'search': results with what the search service says of each page. 'fetch': read one URL, all of it. Many pages build "
                                "themselves with scripts: when something that should be there is not (a price, a list, a table), fetch it again with look=true: "
                                "a real browser opens it, scrolls to its end, and you also get a picture of it. To click or type on it take the browser. 'crawl': read up to max_pages pages of "
                                "one site. 'wikipedia': look something up in Wikipedia. Answer only from what it returns and cite [n] sources."),
                "parameters": {"type": "object", "properties": {
                    "action": {"type": "string", "enum": ["research", "news", "search", "fetch", "crawl", "wikipedia"]},
                    "query": {"type": "string"}, "url": {"type": "string"},
                    "find": {"type": "string", "description": "with fetch: words you look for on the page"},
                    "look": {"type": "boolean", "description": "with fetch: open it in the real browser and see it"},
                    "start": {"type": "integer", "description": "with fetch: read on from here (next_start of the last call)"},
                    "max_items": {"type": "integer", "description": "how many sources (default 10, up to 25)"},
                    "site": {"type": "string", "description": "optional domain to restrict to"},
                    "saved_sites_only": {"type": "boolean", "description": "with search: only the websites saved in Web search settings"},
                    "path_contains": {"type": "string", "description": "with crawl: only follow links containing this text"},
                    "max_pages": {"type": "integer"}}, "required": []}}},
            "notify": {"type": "function", "function": {
                "name": "notify",
                "description": "Notify the person now (desktop pop-up and the bell in Agentoodle). Use for reminders, alerts when a watched condition is met, or when something needs their attention.",
                "parameters": {"type": "object", "properties": {
                    "title": {"type": "string", "description": "short title, e.g. 'Reminder'"},
                    "message": {"type": "string", "description": "what to tell the person"},
                    "urgency": {"type": "string", "enum": ["normal", "high"]}}, "required": ["message"]}}},
            "reminder": {"type": "function", "function": {
                "name": "reminder",
                "description": "Reminders that fire at a time without any agent running: action=create (message, when as local date-time YYYY-MM-DDTHH:MM computed from the current time you were given, or repeat_cron for recurring; optional record_id/app_id/task_title to link it to a task so it is skipped if the task is already done), list, or cancel (reminder_id). The person gets a desktop pop-up and a bell notification.",
                "parameters": {"type": "object", "properties": {
                    "action": {"type": "string", "enum": ["create", "list", "cancel"]},
                    "message": {"type": "string"}, "when": {"type": "string", "description": "local date-time, e.g. 2026-12-09T17:00"},
                    "repeat_cron": {"type": "string", "description": "five-field cron for recurring reminders, e.g. 0 9 * * 1-5"},
                    "timezone": {"type": "string"}, "title": {"type": "string"},
                    "record_id": {"type": "string", "description": "id of the linked task record (from app_record_upsert / workspace_record_upsert)"},
                    "app_id": {"type": "string", "description": "AI Board app id when the task lives in an app's storage"},
                    "task_title": {"type": "string"}, "reminder_id": {"type": "string"}}, "required": ["action"]}}},
            "skill_search": {"type": "function", "function": {
                "name": "skill_search",
                "description": "Find skills for a kind of work: under 'skills' compiled ones that run by themselves (call skill_run with the id), "
                               "under 'to_follow' instructions to work by.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "the task in words"}},
                               "required": ["query"]}}},
            "skill_save": {"type": "function", "function": {
                "name": "skill_save",
                "description": "Keep a way of working that proved good, as a skill for whoever does this kind of work next, or when the person asks for a skill. "
                               "Only the steps with the tools there are, and what to look out for; no results, no addresses. The same name again rewrites it.",
                "parameters": {"type": "object", "properties": {
                    "name": {"type": "string"}, "when_to_use": {"type": "string", "description": "for which kind of work"},
                    "instructions": {"type": "string", "description": "the steps, in Markdown"}}, "required": ["name", "when_to_use", "instructions"]}}},
            "skill_run": {"type": "function", "function": {
                "name": "skill_run",
                "description": "Run a compiled skill (id from skill_search) with its parameters. Each step uses your own "
                               "tool permissions; it stops at the first failed step so you can continue yourself.",
                "parameters": {"type": "object", "properties": {"id": {"type": "string"}, "params": {"type": "object"}},
                               "required": ["id", "params"]}}},
            "world_recall": {"type": "function", "function": {
                "name": "world_recall",
                "description": "Recall what the platform knows about something from its world graph: projects, files, code "
                               "symbols, people, jobs and facts connected to it (current facts, with history kept). With id you open one of them: all of its facts, what happened "
                               "with it and its neighbours, which you can open in turn.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}, "id": {"type": "string", "description": "one of the things found, to open"}}}}},
            "history_search": {"type": "function", "function": {
                "name": "history_search",
                "description": "Search the person's past coding-agent conversations (Claude Code, Cursor, Codex, Gemini, "
                               "Antigravity, Cline…) for earlier solutions, decisions and discussions of a topic, file or error.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"},
                                                                "limit": {"type": "integer", "minimum": 1, "maximum": 25}},
                               "required": ["query"]}}},
            "job_create": {"type": "function", "function": {
                "name": "job_create",
                "description": "Start a sub-job: a separate team of agents works on a goal you describe, in parallel with "
                               "you. Use it for a large independent part of your work (e.g. research 5 competitors at "
                               "once). Its agents can only use tools you have. Returns job_id; check it with job_status.",
                "parameters": {"type": "object", "properties": {
                    "goal": {"type": "string", "description": "complete, self-contained goal for the sub-job"}},
                    "required": ["goal"]}}},
            "result_read": {"type": "function", "function": {
                "name": "result_read",
                "description": "Look into a long result of this job that you were shown only a part of. Its ref stands where it was cut. With find you get the places where the words stand, "
                               "with start the text from that position on.",
                "parameters": {"type": "object", "properties": {
                    "ref": {"type": "string", "description": "for example r1a2b3c4d5"},
                    "find": {"type": "string", "description": "words to look for"},
                    "who": {"type": "string", "description": "of many results: only those of the agent with this name"},
                    "take": {"type": "string", "description": "to compare or add up over all of them: the words that stand right next to the number, as written there, for example \"Price of the pump:\". "
                             "Code takes that number out of every result (or line) and gives lowest, highest, sum, average and how many. With find only of those where these words stand"},
                    "start": {"type": "integer", "description": "position to read from; of many results: the number to go on from"}}, "required": ["ref"]}}},
            "agent_message": {"type": "function", "function": {
                "name": "agent_message",
                "description": "Write to another agent of this job (its name stands under YOUR TEAM): ask it for what is missing or unclear in what it gave you, answer its question, or tell it "
                               "what changes its part. A finished agent answers at once from its work; a working one before its next step.",
                "parameters": {"type": "object", "properties": {
                    "to": {"type": "string", "description": "the agent's name"},
                    "text": {"type": "string", "description": "all it needs to understand you; it does not see your work"},
                    "question": {"type": "boolean", "description": "true when you need an answer"}}, "required": ["to", "text"]}}},
            "agent_stop": {"type": "function", "function": {
                "name": "agent_stop",
                "description": "Stop one of YOUR OWN child agents (or theirs) that is misbehaving, going outside its task "
                               "or doing something unethical: it and its children are paused and lose all access. You "
                               "cannot stop agents that are not below you. Say why.",
                "parameters": {"type": "object", "properties": {
                    "agent_name": {"type": "string"}, "reason": {"type": "string"}}, "required": ["agent_name", "reason"]}}},
            "job_status": {"type": "function", "function": {
                "name": "job_status",
                "description": "With job_id: status and, when finished, the result of that job. Without job_id: the record of the "
                               "last hours, counted: jobs by outcome, which failed or were partly done and why, which tools kept failing.",
                "parameters": {"type": "object", "properties": {
                    "job_id": {"type": "string", "description": "a number you have seen; leave it out to see what happened lately"},
                    "hours": {"type": "integer", "description": "how far back without job_id, normally 24"}}}}},
            "request_tool": {"type": "function", "function": {
                "name": "request_tool",
                "description": "Ask for a tool you were not given, in the middle of your work. Describe the capability you "
                               "need in words (need), or give an exact tool name from an earlier request_tool answer "
                               "(tool) together with why. Without 'tool' you get the closest matching tools; with it the "
                               "person is asked to approve, and once approved you can call it right away.",
                "parameters": {"type": "object", "properties": {
                    "need": {"type": "string", "description": "what you need to do, e.g. 'read the text of a PDF file'"},
                    "tool": {"type": "string", "description": "exact tool name to request (from a previous answer)"},
                    "reason": {"type": "string", "description": "why this job needs it"}}}}},
            "capability_search": {"type": "function", "function": {
                "name": "capability_search",
                "description": "Find what can do a job (apps, libraries, models, integrations) in Agentoodle's capability catalog and whether each is installed here, can be installed, needs an account, a paid plan, a GPU, or is not available on this OS. Use it before saying something is impossible, and before installing.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "what the user wants to do, e.g. 'remove image background'"}},
                               "required": ["query"]}}},
            "capability_install": {"type": "function", "function": {
                "name": "capability_install",
                "description": "Install a capability from the catalog (id from capability_search) and wait until it is verified. The person approves every install. Python libraries go into the Python sandbox; apps go onto the computer.",
                "parameters": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}},
            "web_collect": {"type": "function", "function": {
                "name": "web_collect",
                "description": "Collect many single things of one kind from the web (job postings, articles, products, events, papers), each read on its own page: title, link, date, "
                               "facts and text. It searches, opens the lists it finds, follows the links to the single pages, and keeps only recent ones when within_hours is given. "
                               "The tool for 'find all ... from the last day/week'. One call takes two to three minutes, searches in several ways by itself and is enough. Every item it gives was opened and dated.",
                "parameters": {"type": "object", "properties": {
                    "wanted": {"type": "string", "description": "what single things, on what subject, where: the words of your task, nothing left out or made narrower ('in India or remote' stays 'or')"},
                    "queries": {"type": "array", "items": {"type": "string"}, "description": "3 to 6 different web searches that lead there: other names, places, key words"},
                    "urls": {"type": "array", "items": {"type": "string"}, "description": "optional pages to start from as well, when the person named some"},
                    "within_hours": {"type": "number", "description": "only things dated within the last N hours, e.g. 24"}}, "required": ["wanted", "queries"]}}},
            "workspace_query": {"type": "function", "function": {
                "name": "workspace_query",
                "description": "Calculate with SQL (DuckDB, SELECT only) over table files: CSV, TSV, Excel, JSON, Parquet, uploads included. Sums, averages, shares, groups, joins between files, dates, rankings. "
                               "Read-only, so it never needs a permission: prefer it to Python for questions about tables. Call it without sql first to get the table names and columns.",
                "parameters": {"type": "object", "properties": {
                    "paths": {"type": "array", "items": {"type": "string"}, "description": "workspace files, e.g. uploads/2026-01-05/sales.csv"},
                    "activity": {"type": "boolean", "description": "true to also query this platform's own jobs, agent runs, tool calls, model calls, approvals and schedules"},
                    "sql": {"type": "string", "description": "one SELECT; leave out to see the tables"}}}}},
            "knowledge_query": {"type": "function", "function": {
                "name": "knowledge_query",
                "description": "Answer a data or document question from local files (CSV, Excel, JSON, Parquet, text, Markdown, Word) using the ontology-guided query engine. Returns the answer, the SQL it ran, result rows and evidence (tables, files, passages).",
                "parameters": {"type": "object", "properties": {"question": {"type": "string", "description": "A natural-language question, e.g. 'total revenue by region in 2024'"}}, "required": ["question"]}}},
            "knowledge_catalog": {"type": "function", "function": {
                "name": "knowledge_catalog",
                "description": "List the datasets and documents the knowledge engine knows (tables with columns and semantic types, documents) and the concepts in its ontology.",
                "parameters": {"type": "object", "properties": {}}}},
            "time_now": {
                "type": "function", "function": {
                    "name": "time_now", "description": "Return the current UTC time.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            "workspace_list": {
                "type": "function", "function": {
                    "name": "workspace_list", "description": "List files in the Agentoodle workspace.",
                    "parameters": {"type": "object", "properties": {"subdirectory": {"type": "string"}}, "required": []},
                },
            },
            "workspace_read": {
                "type": "function", "function": {
                    "name": "workspace_read", "description": "Read a file inside the Agentoodle workspace: text, code, csv, json, html, docx or pdf, of any size. A long file comes in parts: "
                    "read again with offset = next_offset. contains = only the passages about something. For questions about a table use workspace_query.",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer"}, "contains": {"type": "string"}}, "required": ["path"]},
                },
            },
            "workspace_write": {
                "type": "function", "function": {
                    "name": "workspace_write", "description": "Write a UTF-8 text file. A full computer path (e.g. C:/Users/.../report.md) saves it at that place on the person's computer; a relative path saves in the workspace (outputs/... is the outputs folder on the computer). An existing file is only replaced with overwrite: true.",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}, "overwrite": {"type": "boolean"}}, "required": ["path", "content"]},
                },
            },
            "document_write": {
                "type": "function", "function": {
                    "name": "document_write",
                    "description": ("Create a well-formatted document (report, brief, letter, resume, plan) and save it as Markdown, PDF or Word. The document "
                                    "holds exactly the Markdown you give, from its first line on: # title, ## headings, - lists, | tables |, ``` code ```, [links](url). Saved in "
                                    "the outputs folder on the person's computer unless 'path' names another place (a full "
                                    "computer path or folder). The person sees it as a file card they can open."),
                    "parameters": {"type": "object", "properties": {
                        "title": {"type": "string", "description": "names the file and its card; it is not written into the document"},
                        "markdown": {"type": "string", "description": "the whole document in Markdown, with its heading where it needs one"},
                        "path": {"type": "string", "description": "optional file or folder; default outputs/<title>.md. A name without a full path is kept in outputs/, the person's folder"},
                        "format": {"type": "string", "enum": ["md", "pdf", "docx"], "description": "pdf or docx for something to send or print; default md"},
                        "max_pages": {"type": "integer", "description": "pdf only: set it smaller so that it fits on this many pages, e.g. 1 for a resume"},
                        "overwrite": {"type": "boolean"}}, "required": ["title", "markdown"]},
                },
            },
            "ai_board_list_sources": {
                "type": "function", "function": {
                    "name": "ai_board_list_sources", "description": "List connected Agentoodle AI Board data sources with discovered schemas. Use this before creating a data-backed dashboard.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            "ai_board_create": {
                "type": "function", "function": {
                    "name": "ai_board_create", "description": "Create a persistent AI Board dashboard from a natural-language request and one or more already-connected data source IDs. Requires explicit permission approval.",
                    "parameters": {"type": "object", "properties": {"prompt": {"type": "string"}, "source_ids": {"type": "array", "items": {"type": "string"}}}, "required": ["prompt"]},
                },
            },
            "ai_board_update": {
                "type": "function", "function": {
                    "name": "ai_board_update", "description": "Modify an existing Agentoodle AI Board from a natural-language change request. Requires explicit permission approval.",
                    "parameters": {"type": "object", "properties": {"app_id": {"type": "string"}, "prompt": {"type": "string"}}, "required": ["app_id", "prompt"]},
                },
            },
            "workspace_datasets_list": {
                "type": "function", "function": {
                    "name": "workspace_datasets_list", "description": "List managed PostgreSQL workspace datasets and schemas available to the task. Use before updating a generated tracker.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            "workspace_records_list": {
                "type": "function", "function": {
                    "name": "workspace_records_list", "description": "Read records from a specific approved Agentoodle managed workspace dataset.",
                    "parameters": {"type": "object", "properties": {"source_id": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["source_id"]},
                },
            },
            "workspace_record_upsert": {
                "type": "function", "function": {
                    "name": "workspace_record_upsert", "description": "Insert or update one record in an approved managed PostgreSQL workspace dataset. Uses match_field/match_value to avoid duplicates; requires permission approval scoped to that source.",
                    "parameters": {"type": "object", "properties": {"source_id": {"type": "string"}, "data": {"type": "object"}, "match_field": {"type": "string"}, "match_value": {}, "merge": {"type": "boolean"}}, "required": ["source_id", "data"]},
                },
            },
            "workspace_record_delete": {
                "type": "function", "function": {
                    "name": "workspace_record_delete", "description": "Delete a record from an approved managed PostgreSQL workspace dataset. Destructive; requires separate explicit permission approval.",
                    "parameters": {"type": "object", "properties": {"source_id": {"type": "string"}, "record_id": {"type": "string"}}, "required": ["source_id", "record_id"]},
                },
            },
            "app_record_list": {
                "type": "function", "function": {
                    "name": "app_record_list", "description": "Read records from an AI Board's own managed application data store. Requires app-scoped permission.",
                    "parameters": {"type": "object", "properties": {"app_id": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["app_id"]},
                },
            },
            "app_record_upsert": {
                "type": "function", "function": {
                    "name": "app_record_upsert", "description": "Create or update records in an AI Board's own data store. Pass one record as data, or many at once as records (a list of objects); with match_field (e.g. link) an existing row with the same value is updated instead of duplicated.",
                    "parameters": {"type": "object", "properties": {"app_id": {"type": "string"}, "data": {"type": "object"}, "records": {"type": "array", "items": {"type": "object"}}, "match_field": {"type": "string"}, "match_value": {}}, "required": ["app_id"]},
                },
            },
            "app_record_delete": {
                "type": "function", "function": {
                    "name": "app_record_delete", "description": "Delete a record from an AI Board's managed application data store. Destructive and requires separate app-scoped permission approval.",
                    "parameters": {"type": "object", "properties": {"app_id": {"type": "string"}, "record_id": {"type": "string"}}, "required": ["app_id", "record_id"]},
                },
            },
            "database_query": {
                "type": "function", "function": {
                    "name": "database_query", "description": "Run a read-only SELECT query against the configured external PostgreSQL database.",
                    "parameters": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]},
                },
            },
        }

    async def refresh_external_tools(self) -> int:
        self.refresh_custom_tools()
        return await mcp_bridge.refresh()

    def refresh_custom_tools(self, db: Session | None = None) -> int:
        """Load approved (active) custom tools from the database."""
        from sqlalchemy import select as _select

        from agentoodle.models import CustomTool
        from agentoodle.tools.custom import PREFIX, schema_for

        def load(session: Session) -> dict[str, dict[str, Any]]:
            rows = session.scalars(_select(CustomTool).where(CustomTool.status == "active"))
            return {PREFIX + row.name: {"schema": schema_for(row), "code": row.code, "timeout": row.timeout_seconds,
                                        "id": str(row.id), "version": row.version} for row in rows}
        def load_integrations(session: Session) -> dict[str, dict[str, Any]]:
            from agentoodle.integrations.platform.service import tool_schemas
            from agentoodle.models import IntegrationConnection

            tools: dict[str, dict[str, Any]] = {}
            for conn in session.scalars(_select(IntegrationConnection).where(IntegrationConnection.status != "disconnected")):
                for name, schema in tool_schemas(conn).items():
                    tools[name] = {"schema": schema, "namespace": conn.namespace, "provider": conn.provider}
            return tools
        try:
            if db is not None:
                self.custom_tools = load(db)
                self.integration_tools = load_integrations(db)
            else:
                with SessionLocal() as session:
                    self.custom_tools = load(session)
                    self.integration_tools = load_integrations(session)
        except Exception:  # tables may not exist yet on first boot
            pass
        return len(self.custom_tools)

    def catalog(self) -> list[dict[str, str]]:
        """Tool descriptions available to the planner; catalog entries are not grants."""
        import time as _time

        if _time.monotonic() - getattr(self, "_db_tools_loaded", 0.0) > 10:
            self._db_tools_loaded = _time.monotonic()
            self.refresh_custom_tools()
        items: list[dict[str, str]] = []
        for name, schema in self._schemas.items():
            if name not in self._handlers:
                continue
            items.append({"name": name, "description": schema["function"]["description"], "provider": "built-in", "server": "builtin"})
        for name, item in mcp_bridge.external_tools.items():
            if name.startswith("__error__") or _given_up(item):
                continue
            items.append({"name": name, "description": item["schema"]["function"]["description"],
                          "provider": "mcp", "server": str(item.get("server", "unknown"))})
        for name, item in self.custom_tools.items():
            items.append({"name": name, "description": item["schema"]["function"]["description"],
                          "provider": "custom", "server": "custom"})
        for name, item in self.integration_tools.items():
            items.append({"name": name, "description": item["schema"]["function"]["description"],
                          "provider": "integration", "server": item["namespace"]})
        return items

    def _parameters(self, name: str) -> dict[str, Any]:
        schema = self._schemas.get(name) or next((x[name].get("schema") for x in (mcp_bridge.external_tools, self.custom_tools, self.integration_tools) if name in x), None)
        return ((schema or {}).get("function") or {}).get("parameters") or {}

    def without_blanks(self, name: str, arguments: Any) -> Any:
        return _without_blanks(arguments, self._parameters(name))

    def available_for(self, agent: Agent) -> list[dict[str, Any]]:
        from agentoodle.permission_manager import in_sight

        allowed = {item["name"] for item in self.catalog()} if agent.is_system else set(agent.allowed_tools or []) | in_sight(agent)
        local = [self._schemas[name] for name in allowed if name in self._schemas and name in self._handlers]
        external = [
            item["schema"] for name, item in mcp_bridge.external_tools.items()
            if name in allowed and not name.startswith("__error__") and not _given_up(item)
        ]
        custom = [item["schema"] for name, item in self.custom_tools.items() if name in allowed]
        integration = [item["schema"] for name, item in self.integration_tools.items() if name in allowed]
        return local + external + custom + integration

    async def execute(self, db: Session, agent: Agent, name: str, arguments: dict[str, Any], task_id=None) -> dict[str, Any]:
        from agentoodle.observability import span

        name, arguments = replaced.call(name, arguments)
        with span("tool.execute", **{"agentoodle.tool": name, "agentoodle.agent": agent.name,
                                     "agentoodle.task_id": str(task_id) if task_id else None}) as current:
            result = await self._execute(db, agent, name, self.without_blanks(name, _fix_escaped_text(arguments)), task_id)
            if current is not None and isinstance(result, dict):
                current.set_attribute("agentoodle.tool.ok", bool(result.get("ok", True)))
            return result

    async def _execute(self, db: Session, agent: Agent, name: str, arguments: dict[str, Any], task_id=None) -> dict[str, Any]:
        from agentoodle import taint

        if why := taint.carries_out(db, task_id, name, arguments):
            return {"ok": False, "blocked_by": "injection_protection", "error": why}
        if name == "web_collect":                       # what the person wrote, not only what the agent made of it
            from agentoodle.models import Task

            task = db.get(Task, task_id) if task_id else None
            arguments = {**arguments, "asked_for": (task.prompt or "") if task else "", "job": str(task_id or "")}
        result = await self._execute_inner(db, agent, name, arguments, task_id)
        taint.remember(db, task_id, name, arguments, result)
        return result

    async def _execute_inner(self, db: Session, agent: Agent, name: str, arguments: dict[str, Any], task_id=None) -> dict[str, Any]:
        # Overseer ceiling (no indirect bypass): kill switch, suspended agents, class-D and per-action class-C approvals.
        from agentoodle.overseer.guardian import check_agent_tool
        ok, why = check_agent_tool(db, agent, name, arguments)
        if not ok:
            # Tell the agent plainly that this is the owner's decision: it used to go looking for another tool or
            # install a capability to do the same thing (an indirect bypass), which it must never do.
            return {"ok": False, "blocked_by": "overseer", "final": True,
                    "error": f"{why} This is the owner's decision. Do NOT retry, and do NOT look for, install or use "
                             "another tool, capability or route to do the same thing. Stop this part and report to the "
                             "person that it is blocked and why."}
        if not permission_engine.can_use_tool(agent, name, db=db, arguments=arguments):
            if getattr(agent, "status", "") == "paused":
                return {"ok": False, "blocked_by": "stopped", "final": True,
                        "error": f"{agent.name} was stopped by the owner or its parent agent. Stop work now."}
            return {"ok": False, "blocked_by": "grant", "final": False,
                    "error": f"{agent.name} holds no active grant for '{name}' (never given, revoked, or its parent "
                             "lost it). Use request_tool to ask for it, or continue without it. The owner manages "
                             "grants in Access."}
        from agentoodle.integrations.platform.apps import only_read

        if why := only_read(db, name):
            return {"ok": False, "blocked_by": "owner", "final": True, "error": f"{why} Do not look for another way to change something there; report what you would have changed."}
        if refused_as_read_only(db, task_id, name, arguments):
            return {"ok": False, "not_run": True, "error": "This job is a read-only investigation: it may analyse and report, not change "
                                          "anything. Your answer itself is the report: write the result there, with any change you recommend."}
        # Strict filesystem protection (fsguard.py): anything that would create, change, move or delete a file or
        # folder, run a command that is not provably read-only, control the desktop or install software needs the
        # owner's permission for that exact operation first; refusals bind the target for every route.
        from agentoodle import fsguard

        refused, arguments = await fsguard.enforce(db, agent, name, dict(arguments or {}), task_id)
        if refused:
            return refused
        from agentoodle.orchestration import desktop_lease

        if task_id and desktop_lease.is_desktop(name) and not await desktop_lease.acquire(task_id):
            return {"ok": False, "error": "The desktop is in use by another job and did not become free in time. "
                                          "Finish without desktop control or report that the desktop was busy."}
        if name.endswith("computer_files__files") or name in {"workspace_write", "document_write"}:
            # Undo: keep a copy of what this call is about to change (cognition/undo.py); never blocks the call.
            from agentoodle.cognition.undo import before_tool

            before_tool(db, name, dict(arguments or {}), task_id)
        if name in mcp_bridge.external_tools and not name.startswith("__error__"):
            arguments = _desktop_normalize(name, dict(arguments or {}))
            if name.startswith("mcp__cua__"):   # drop arguments the driver does not accept (a stray field fails the whole call)
                sch = (mcp_bridge.external_tools.get(name) or {}).get("schema") or {}
                props = ((sch.get("function") or {}).get("parameters") or sch.get("parameters") or sch).get("properties")
                if isinstance(props, dict) and props:
                    arguments = {k: v for k, v in arguments.items() if k in props}
            refused = _desktop_input_guard(agent, name, dict(arguments or {}), task_id)
            if refused:
                return refused
            try:
                before = await self._window_titles(agent, db) if name == "mcp__cua__launch_app" else {}
                if name.endswith("computer_files__files") and str(arguments.get("action") or "").lower() in {"copy", "cp"} and arguments.get("overwrite"):
                    result = await fsguard.replace_by_copy(arguments, lambda n, a: self._call_mcp(agent, n, a, db))
                else:
                    result = await self._call_mcp(agent, name, dict(arguments or {}), db)
                if isinstance(result, dict) and (where := fsguard.out_of_reach(name, arguments)):
                    result["note"] = (fsguard.HAS_NO_DISK.format(where=where) + " To change a file there: copy it to outputs/ with the files tool (mcp__computer_files__files; ask for it with request_tool if you do not hold it), work on that copy, "
                                      "look at it, and copy it back with overwrite=true (the old file is kept). The shell of the person's computer reaches the disk too, but the person has to allow every command that changes something.")
                if name == "mcp__cua__launch_app":
                    result = await self._launch_and_wait(agent, dict(arguments or {}), result, db, before)
            except Exception as exc:
                return {"ok": False, "error": str(exc)[:1000], "tool": name}
            _desktop_input_seen(agent, name, dict(arguments or {}), result, task_id)
            return result
        if name.startswith("int__"):
            from agentoodle.integrations.platform.service import run_tool

            args = {k: v for k, v in dict(arguments or {}).items() if not str(k).startswith("_")}
            try:
                return await run_tool(db, agent, name, args, task_id)
            except Exception as exc:
                db.rollback()
                return {"ok": False, "error": str(exc)[:1000], "tool": name}
        if name.startswith("custom__"):
            item = self.custom_tools.get(name)
            if not item:
                self.refresh_custom_tools()
                item = self.custom_tools.get(name)
            if not item:
                return {"ok": False, "error": f"Custom tool '{name}' is not active (pending review, rejected or disabled)", "tool": name}
            from agentoodle.tools.custom import execute as run_custom

            args = {k: v for k, v in dict(arguments or {}).items() if not str(k).startswith("_")}
            try:
                return await asyncio.to_thread(run_custom, item["code"], args, int(item.get("timeout") or 60))
            except Exception as exc:
                return {"ok": False, "error": str(exc)[:1000], "tool": name}
        handler = self._handlers.get(name)
        if not handler and (down := mcp_bridge.offline([name])):
            return {"ok": False, "tool": name, "error": f"'{down[0]}' is not connected at the moment, so this tool cannot be used right now. It exists and is being reconnected: "
                                                        "do something else first and try it again, and never fill in what it would have told you."}
        if not handler:
            raise HTTPException(status_code=404, detail=f"Tool '{name}' is not registered")
        try:
            internal_args = dict(arguments)
            if name.startswith(("ai_board_", "work_memory_")) or name in {"tool_create", "notify", "reminder", "skill_run", "skill_save", "job_create", "job_status", "agent_stop", "agent_message", "result_read"}:
                internal_args["_caller_agent_id"] = str(agent.id)
                internal_args["_caller_task_id"] = str(task_id) if task_id else None
            return await handler(internal_args)
        except HTTPException:
            raise
        except Exception as exc:  # Keep tool failures isolated from the worker process.
            return {"ok": False, "error": str(exc)[:1000], "tool": name}

    # ------------------------------------------------------------------
    # Desktop: open an app reliably, then wait until its window can take input
    # ------------------------------------------------------------------
    async def _window_titles(self, agent: Agent, db) -> dict[Any, str]:
        try:
            got = await self._call_mcp(agent, "mcp__cua__list_windows", {}, db)
        except Exception:  # noqa: BLE001 - only used to notice what a launch changed
            return {}
        return {w.get("window_id"): str(w.get("title") or "") for w in (((got or {}).get("structured_content") or {}).get("windows") or [])}

    async def _launch_and_wait(self, agent: Agent, args: dict[str, Any], result: dict[str, Any], db,
                               before: dict[Any, str] | None = None) -> dict[str, Any]:
        """launch_app by name can fail when Windows is slow to answer the app lookup. Then find the app in list_apps
        and launch it by its exact path / AUMID. After a launch, wait (CUA_APP_READY_SECONDS, default 60) until the
        app has a window, and report its pid and window_id so the next input names the right window. The process a launch
        returns is often not the one that shows the window (browsers and store apps hand it to a running process), so a
        window that is new since the launch counts too, and for a web address one whose title changed (a new tab)."""
        import json as _json
        import time as _time
        wanted = str(args.get("name") or args.get("bundle_id") or "").strip()
        text = _json.dumps(result, ensure_ascii=False) if isinstance(result, dict) else str(result)
        failed = isinstance(result, dict) and result.get("ok") is False
        if failed and wanted and not args.get("path"):
            apps = await self._call_mcp(agent, "mcp__cua__list_apps", {}, db)
            found = None
            for a in (((apps or {}).get("structured_content") or {}).get("apps") or []) if isinstance(apps, dict) else []:
                nm = str(a.get("name") or "")
                if nm.lower() == wanted.lower() or (found is None and wanted.lower() in nm.lower()):
                    found = a
                    if nm.lower() == wanted.lower():
                        break
            if found is None:                     # the structured list is not there: search the text form
                m = re.search(r'"bundle_id": "([^"]+)", "kind": "(desktop|uwp)"[^{}]*?"launch_path": "([^"]+)", "name": "' + re.escape(wanted),
                              _json.dumps(apps, ensure_ascii=False), re.I)
                if m:
                    found = {"bundle_id": m.group(1), "kind": m.group(2), "launch_path": m.group(3), "name": wanted}
            if found:
                retry = {"aumid": found["bundle_id"]} if found.get("kind") == "uwp" and "!" in str(found.get("bundle_id")) else (
                    {"path": str(found.get("launch_path") or found.get("bundle_id")).strip('"')})
                result = await self._call_mcp(agent, "mcp__cua__launch_app", retry, db)
                text = _json.dumps(result, ensure_ascii=False)
                failed = isinstance(result, dict) and result.get("ok") is False
                if not failed:
                    result.setdefault("content", []).append(f"(The name lookup was slow, so I launched {found.get('name')} by its path.)")
        if failed:
            return result
        pid = None
        sc = result.get("structured_content") if isinstance(result, dict) else None
        if isinstance(sc, dict) and str(sc.get("pid") or "").isdigit():
            pid = int(sc["pid"])
        if pid is None:
            m = re.search(r'pid\W{0,4}(\d{2,7})', text)
            pid = int(m.group(1)) if m else None
        app_filter = wanted or (sc or {}).get("name") if isinstance(sc, dict) else wanted
        started = _time.time()
        deadline = started + float(os.environ.get("CUA_APP_READY_SECONDS", "60") or 60)
        windows = []
        while _time.time() < deadline:
            q = {"pid": pid} if pid else ({"app": app_filter} if app_filter else {})
            got = await self._call_mcp(agent, "mcp__cua__list_windows", q, db)
            windows = [w for w in (((got or {}).get("structured_content") or {}).get("windows") or []) if w.get("title")]
            if not windows and pid and app_filter:     # Electron apps (Notion, Slack…) draw the window in a child process
                got = await self._call_mcp(agent, "mcp__cua__list_windows", {"app": app_filter}, db)
                windows = [w for w in (((got or {}).get("structured_content") or {}).get("windows") or []) if w.get("title")]
            if not windows and before:
                got = await self._call_mcp(agent, "mcp__cua__list_windows", {}, db)
                now = [w for w in (((got or {}).get("structured_content") or {}).get("windows") or []) if w.get("title")]
                windows = [w for w in now if w.get("window_id") not in before] or (
                    [w for w in now if before.get(w.get("window_id")) != w.get("title")] if args.get("urls") else [])
            fresh = [w for w in windows if before is None or before.get(w.get("window_id")) != w.get("title")]
            # A running app shows its older windows at once; the one this launch opens comes a moment later.
            if fresh or (windows and _time.time() > started + 5):
                windows = fresh or windows
                break
            await asyncio.sleep(0.5)
        if windows:
            w = windows[0]
            result.setdefault("content", []).append(
                f"Window ready: pid {w.get('pid')} window_id {w.get('window_id')} \"{w.get('title')}\". Use this pid and "
                f"window_id for every click/type in this app; read it with get_window_state(pid, window_id) first.")
            result["ready_window"] = {"pid": w.get("pid"), "window_id": w.get("window_id"), "title": w.get("title")}
        else:
            result.setdefault("content", []).append(
                "The app started but no window appeared within the wait; call list_windows(app=...) before typing.")
        return result

    # ------------------------------------------------------------------
    # MCP calls: argument hygiene and result shaping for small local models
    # ------------------------------------------------------------------
    _FS_PATH_KEYS = ("path", "source", "destination")

    @staticmethod
    def _mcp_server_root(server: str) -> Path | None:
        """First allowed directory of a filesystem-style MCP server (its last existing-path arg)."""
        config = mcp_bridge.servers.get(server) or {}
        for arg in reversed([str(a) for a in config.get("args", [])]):
            if arg.startswith("-"):
                continue
            candidate = Path(arg).expanduser()
            if candidate.is_dir():
                return candidate.resolve()
        return None

    def _clip(self, result: dict[str, Any], model: str | None = None) -> dict[str, Any]:
        from agentoodle.llm.context import result_chars
        from agentoodle.orchestration import shelf

        limit = result_chars(model)
        if isinstance(result, dict) and isinstance(result.get("content"), list):
            clipped = []
            for part in result["content"]:
                clipped.append(shelf.shown(str(part), limit))
            result["content"] = clipped
        return result

    async def _call_mcp(self, agent: Agent, name: str, arguments: dict[str, Any], db: Session | None = None) -> dict[str, Any]:
        server = str(mcp_bridge.external_tools[name].get("server", ""))
        remote = str(mcp_bridge.external_tools[name].get("remote_name", ""))
        if server == "playwright" and remote == "browser_snapshot":
            # Small models invent CSS targets that do not resolve; the full page snapshot is what they need.
            arguments.pop("target", None)
            arguments.pop("filename", None)
        if server == "filesystem":
            root = self._mcp_server_root(server)
            if root is not None:
                for key in self._FS_PATH_KEYS:
                    value = arguments.get(key)
                    # A Windows path (C:/…) is not "absolute" to Python on Linux: never fold a computer path into the
                    # workspace — the bridge refuses it and points the agent at the computer files tool.
                    if isinstance(value, str) and value and not Path(value).is_absolute() \
                            and not mcp_bridge_module.HOST_PATH.match(value.strip().strip("\"'")):
                        arguments[key] = str((root / value.lstrip("/\\")).resolve())
                if remote in {"write_file", "edit_file"} and isinstance(arguments.get("path"), str):
                    parent = Path(arguments["path"]).parent
                    if parent != root and (root in parent.parents) and not parent.exists():
                        # Writing a file implies its folder; the server itself still enforces allowed directories.
                        create = f"mcp__{server}__create_directory"
                        if create in mcp_bridge.external_tools:
                            await mcp_bridge.call(create, {"path": str(parent)})
        if server == "playwright":
            from agentoodle.web.research import browser_lock

            async with browser_lock:          # not while a page is read in another tab
                result = await mcp_bridge.call(name, arguments)
        else:
            result = await mcp_bridge.call(name, arguments)
        if server == "playwright" and remote in CHANGES_THE_PAGE and result.get("ok"):       # what the page shows now comes with the answer
            snapshot_tool = "mcp__playwright__browser_snapshot"
            if snapshot_tool in mcp_bridge.external_tools and permission_engine.can_use_tool(agent, snapshot_tool, db=db, arguments={}):
                page = await mcp_bridge.call(snapshot_tool, {})
                if page.get("ok"):
                    result["content"] = [*result.get("content", []), *page.get("content", [])]
        return self._clip(result, getattr(agent, "model_name", None))

    async def _reminder(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID

        from agentoodle.models import Task
        from agentoodle.scheduling import reminders

        with SessionLocal() as db:
            task = db.get(Task, UUID(str(args["_caller_task_id"]))) if args.get("_caller_task_id") else None
            tz = ((task.trigger_json or {}).get("timezone") if task is not None else None) or zone()
            result = reminders.tool(db, args, tz)
            db.commit()
            return result

    @staticmethod
    def _too_many_messages(db: Session, task_id) -> str:
        """An agent may tell the owner something without asking, so it must not be able to flood them."""
        from datetime import datetime, timedelta, timezone

        from agentoodle.models import ExecutionEvent

        sent = select(func.count()).select_from(ExecutionEvent).where(ExecutionEvent.event_type == "notify", ExecutionEvent.agent_id.is_not(None))
        if task_id is not None and (db.scalar(sent.where(ExecutionEvent.task_id == task_id)) or 0) >= NOTIFY_PER_JOB:
            return f"This job has already sent the person {NOTIFY_PER_JOB} messages. Put the rest in your final answer; it is delivered to them."
        if (db.scalar(sent.where(ExecutionEvent.created_at > datetime.now(timezone.utc) - timedelta(hours=1))) or 0) >= NOTIFY_PER_HOUR:
            return "The person has had enough messages from agents this hour. Put it in your final answer; it is delivered to them."
        return ""

    @staticmethod
    def _said_already(db: Session, task_id, text: str) -> bool:
        """The same message again (an agent sent back by its reviewer repeats it word for word). Other numbers make it another message."""
        from agentoodle.models import ExecutionEvent

        if task_id is None:
            return False
        words = set(re.findall(r"\w+", text.lower()))
        for old in db.scalars(select(ExecutionEvent.message).where(ExecutionEvent.event_type == "notify", ExecutionEvent.task_id == task_id)):
            differ = words ^ set(re.findall(r"\w+", old.lower()))
            if len(differ) <= 0.1 * len(words) and not any(re.search(r"\d", w) for w in differ):
                return True
        return False

    async def _notify(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID

        from agentoodle.services.execution_events import add_execution_event

        message = str(args.get("message") or "").strip()[:900]
        if not message:
            return {"ok": False, "error": "message is required"}
        title = str(args.get("title") or "Agentoodle").strip()[:80]
        with SessionLocal() as db:
            task_id = UUID(str(args["_caller_task_id"])) if args.get("_caller_task_id") else None
            agent_id = UUID(str(args["_caller_agent_id"])) if args.get("_caller_agent_id") else None
            if self._said_already(db, task_id, f"{title}: {message}"):
                return {"ok": True, "delivered": "earlier in this job", "note": "The person already has this message; it was not sent a second time."}
            if why := self._too_many_messages(db, task_id):
                return {"ok": False, "final": True, "error": why}
            add_execution_event(db, "notify", f"{title}: {message}", task_id=task_id, agent_id=agent_id,
                                level="warning" if args.get("urgency") == "high" else "info",
                                details={"title": title, "message": message, "urgency": args.get("urgency") or "normal"})
            db.commit()
        return {"ok": True, "delivered": "desktop notification and the Agentoodle bell"}

    async def _work_memory_search(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID

        from agentoodle.memory.work_graph import open_memory, search_work

        def run() -> dict[str, Any]:
            with SessionLocal() as db:
                agent = db.get(Agent, UUID(str(args["_caller_agent_id"]))) if args.get("_caller_agent_id") else None
                if args.get("id"):
                    return open_memory(db, str(args["id"]), agent, args.get("_caller_task_id"))
                limit, start = int(args.get("limit") or 8), int(args.get("start") or 0)
                found = search_work(db, str(args.get("query") or ""), limit, args.get("_caller_task_id"), agent, start)
                return {"ok": True, "results": found, **({"more": f"start={start + len(found)} goes on"} if len(found) >= min(max(limit, 1), 30) else {})}

        return await asyncio.to_thread(run)

    async def _work_memory_record(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID

        from agentoodle.memory.work_graph import change_memory, record_work
        from agentoodle.models import Task

        with SessionLocal() as db:
            agent = db.get(Agent, UUID(str(args["_caller_agent_id"])))
            if args.get("id"):
                done = change_memory(db, str(args["id"]), agent, args.get("_caller_task_id"), str(args.get("title") or ""), str(args.get("summary") or ""),
                                     args.get("forget") is True, str(args.get("why") or ""))
                db.commit()
                return done
            if not str(args.get("title") or "").strip() or not str(args.get("summary") or "").strip():
                return {"ok": False, "error": "A new memory needs a title and a summary; to change or forget one give its id."}
            task = db.get(Task, UUID(str(args["_caller_task_id"]))) if args.get("_caller_task_id") else None
            node = record_work(db, agent, task, str(args.get("title") or ""), str(args.get("summary") or ""),
                               str(args.get("kind") or "finding"), related_to=list(args.get("related_to") or []))
            db.commit()
            return {"ok": True, "id": str(node.id), "title": node.label}

    async def _tool_create(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID

        from sqlalchemy import select as _select

        from agentoodle.models import ApprovalRequest, CustomTool, Task
        from agentoodle.services.audit import record_audit
        from agentoodle.services.execution_events import add_execution_event
        from agentoodle.tools.custom import PREFIX, normalize_parameters, risk_notes, validate

        name = str(args.get("name") or "").strip().lower().replace("-", "_").replace(" ", "_")
        description = str(args.get("description") or "").strip()
        code = str(args.get("code") or "")
        if "def run" not in code and "def " in code:
            # Small models name the function after the tool; expose it as run().
            import re as _re
            match = _re.search(r"def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", code)
            if match:
                code = code + f"\n\nrun = {match.group(1)}\n"
        parameters = normalize_parameters(args.get("parameters"), code)
        problems = validate(name, description, parameters, code)
        example = args.get("example") if isinstance(args.get("example"), dict) else {}
        missing = [p for p in parameters.get("required") or [] if p not in example]
        if missing:
            problems.append(f"example must give a value for {', '.join(missing)}: the tool is tried with it before it goes live")
        if problems:
            return {"ok": False, "error": "Tool proposal rejected before review: " + "; ".join(problems)}
        with SessionLocal() as db:
            agent = db.get(Agent, UUID(str(args["_caller_agent_id"])))
            task = db.get(Task, UUID(str(args["_caller_task_id"]))) if args.get("_caller_task_id") else None
            existing = db.scalar(_select(CustomTool).where(CustomTool.name == name))
            if existing and existing.status == "active":
                return {"ok": False, "error": f"A tool named {PREFIX + name} already exists; use it or choose another name."}
            tool = existing or CustomTool(name=name)
            if existing:
                tool.version = (existing.version or 1) + 1
            tool.description, tool.parameters, tool.code = description, parameters, code
            tool.status = "pending_review"
            tool.created_by = agent.name if agent else "agent"
            tool.created_by_agent_id = agent.id if agent else None
            tool.task_id = task.id if task else None
            if not existing:
                db.add(tool)
            db.flush()
            notes = risk_notes(code)
            if task is not None and agent is not None:
                db.add(ApprovalRequest(
                    task_id=task.id, agent_id=agent.id, request_type="tool_creation", resource_name=PREFIX + name,
                    permission="create", requested_by=agent.name,
                    description=f"{agent.name} wants to add a new tool '{PREFIX + name}': {description}. When you approve, it is tried once "
                                f"with {json.dumps(example, ensure_ascii=False, default=str)[:300]} and stays off if that fails.",
                    scope_json={"custom_tool_id": str(tool.id), "code": code, "parameters": parameters, "example": example,
                                "risk_notes": notes, "version": tool.version},
                ))
            record_audit(db, "custom_tool.proposed", "custom_tool", str(tool.id),
                         {"name": PREFIX + name, "risk_notes": notes, "version": tool.version},
                         actor_type="agent", actor_id=str(agent.id) if agent else None)
            add_execution_event(db, "tool.proposed", f"{tool.created_by} proposed new tool {PREFIX + name} (awaiting review)",
                                task_id=task.id if task else None, agent_id=agent.id if agent else None,
                                details={"tool": PREFIX + name, "risk_notes": notes})
            db.commit()
            return {"ok": True, "status": "pending_review", "tool": PREFIX + name,
                    "message": "Proposal sent to a human for review. It is not usable yet; continue the task with existing tools "
                               "and tell the user the tool is awaiting approval on the Permissions page."}

    async def _web(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.web import research as rs
        from agentoodle.web import service as web

        action = str(args.get("action") or "").lower() or ("fetch" if args.get("url") and not args.get("query") else "research")
        query, url = str(args.get("query") or ""), str(args.get("url") or "")
        n = int(args.get("max_items") or 10)
        if action in {"research", "news"}:
            if not query and url:
                action = "fetch"
            else:
                return await rs.research(query, n, news=action == "news", site=args.get("site"))   # the model's choice
        if action == "search":
            return await web.web_search(query, max_results=min(max(n, 5), 20), site=args.get("site"), saved_sites_only=bool(args.get("saved_sites_only")))
        if action == "wikipedia":
            return await web.wikipedia_search(query, min(n, 10))
        if action == "fetch" or url and action == "find":
            if args.get("look") is True:
                return await rs.look(url)
            page = await web.web_fetch(url, int(args.get("max_chars") or 0) or None, start=int(args.get("start") or 0), find=str(args.get("find") or ""))
            if (not page.get("ok") or (len(str(page.get("text") or "")) < 400 and not page.get("page_chars"))) and url:
                text = await rs.browser_text(url)
                if text:
                    return {"ok": True, "url": url, "via": "browser", "text": text}
            return page
        if action == "crawl":
            return await web.web_crawl(url, int(args.get("max_pages") or 10), path_contains=args.get("path_contains"))
        return {"ok": False, "error": f"Unknown action '{action}'. Use research, news, search, fetch, crawl or wikipedia."}

    async def _skill_search(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.cognition import skills

        with SessionLocal() as db:
            found = skills.search(db, str(args.get("query") or ""))
        from agentoodle.skills_library.select import read

        return {"ok": True, "skills": found, "to_follow": await asyncio.to_thread(read, str(args.get("query") or ""))}

    async def _skill_save(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.plugins import written

        return await written.save(args)

    async def _skill_run(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID

        from agentoodle.cognition import skills
        from agentoodle.models import Agent as AgentRow

        with SessionLocal() as db:
            agent = db.get(AgentRow, UUID(str(args.get("_caller_agent_id")))) if args.get("_caller_agent_id") else None
            if agent is None:
                return {"ok": False, "error": "skill_run needs a calling agent"}
            params = args.get("params") if isinstance(args.get("params"), dict) else {}
            result = await skills.run(db, agent, str(args.get("id") or ""), params, task_id=args.get("_caller_task_id"))
            db.commit()
            return result

    async def _world_recall(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.cognition import memory as cog_memory

        def run() -> dict[str, Any]:
            with SessionLocal() as db:
                return cog_memory.open_thing(db, str(args["id"])) if args.get("id") else {"ok": True, "items": cog_memory.recall(db, str(args.get("query") or ""), limit=10)}

        return await asyncio.to_thread(run)

    async def _history_search(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.cognition import cass

        def run() -> dict[str, Any]:
            with SessionLocal() as db:
                out = cass.history_search(db, str(args.get("query") or ""), limit=int(args.get("limit") or 8))
                db.commit()
                return {"ok": True, **out}

        return await asyncio.to_thread(run)

    async def _job_create(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.db import SessionLocal
        from uuid import UUID

        from agentoodle.jobs.service import create_subjob

        goal = str(args.get("goal") or "").strip()
        if len(goal) < 10:
            return {"ok": False, "error": "Describe the sub-job's goal in a full sentence."}
        with SessionLocal() as db:
            agent = db.get(Agent, UUID(str(args.get("_caller_agent_id")))) if args.get("_caller_agent_id") else None
            if agent is None:
                return {"ok": False, "error": "Only an agent inside a job can start a sub-job."}
            return await create_subjob(db, agent=agent, parent_task_id=args.get("_caller_task_id"), goal=goal)

    async def _result_read(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID

        from agentoodle.db import SessionLocal
        from agentoodle.llm.context import result_chars
        from agentoodle.orchestration import shelf

        with SessionLocal() as db:
            agent = db.get(Agent, UUID(str(args["_caller_agent_id"]))) if args.get("_caller_agent_id") else None
            room = result_chars(getattr(agent, "model_name", None)) * 4 // 5
        return await asyncio.to_thread(shelf.read, args.get("_caller_task_id"), str(args.get("ref") or ""), str(args.get("find") or ""), args.get("start") or 0, room, str(args.get("who") or ""), str(args.get("take") or ""))

    async def _agent_message(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.communication import mail
        from agentoodle.db import SessionLocal

        return await mail.send(SessionLocal, args.get("_caller_task_id"), args.get("_caller_agent_id"), str(args.get("to") or ""), str(args.get("text") or ""),
                               bool(args.get("question", str(args.get("text") or "").rstrip().endswith("?"))))

    async def _agent_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID

        from sqlalchemy import select as _select

        from agentoodle.access.service import stop_agent
        from agentoodle.db import SessionLocal

        with SessionLocal() as db:
            caller = db.get(Agent, UUID(str(args.get("_caller_agent_id")))) if args.get("_caller_agent_id") else None
            target = db.scalar(_select(Agent).where(Agent.name == str(args.get("agent_name") or "")))
            if caller is None or target is None:
                return {"ok": False, "error": "Unknown agent."}
            cur, below = target, False
            for _ in range(10):                      # only an ancestor (or the orchestrator) may stop an agent
                if cur.parent_agent_id is None:
                    break
                if cur.parent_agent_id == caller.id:
                    below = True
                    break
                cur = db.get(Agent, cur.parent_agent_id)
                if cur is None:
                    break
            if not (below or caller.is_system):
                return {"ok": False, "error": f"{target.name} is not one of your child agents; you cannot stop it."}
            out = stop_agent(db, target.id, by=f"agent:{caller.name}", reason=str(args.get("reason") or ""))
            db.commit()
            return {"ok": True, **out}

    async def _job_status(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.db import SessionLocal
        from agentoodle.jobs.service import job_status

        with SessionLocal() as db:
            return job_status(db, str(args.get("job_id") or ""), int(args.get("hours") or 24))

    async def _request_tool(self, args: dict[str, Any]) -> dict[str, Any]:
        """Outside an agent run there is nobody to approve: just list the closest tools (the engine handles grants)."""
        from agentoodle.tools.semantic import closest

        return {"ok": True, "matches": closest(str(args.get("need") or args.get("tool") or ""), self.catalog(), limit=8),
                "note": "Approval of a requested tool is only possible inside a running job."}

    async def _capability_search(self, args: dict[str, Any]) -> dict[str, Any]:
        import asyncio

        from agentoodle.api.routes.capabilities import statuses
        from agentoodle.capabilities.registry import search

        query = str(args.get("query") or "")
        status = await asyncio.to_thread(statuses)
        found = []
        for e in search(query, limit=8):
            st = status.get(e["id"], {})
            found.append({"id": e["id"], "title": e["title"], "summary": e["summary"], "level": e["level"],
                          "status": st.get("status"), "access": e["access"], "os": e["os"], "requirements": e["requirements"],
                          "how": ("ready to use" if st.get("status") in {"installed", "builtin"} else
                                  "connect the account in Integrations" if e["kind"] == "integration" else
                                  "not possible on this operating system" if st.get("status") == "unsupported" else
                                  "install with capability_install (the person approves)")})
        out = {"ok": True, "query": query, "results": found,
               "note": "Python libraries are used through the Python tool once installed." if found else
                       "Nothing in the catalog matches; you may still do it with the Python tool or the terminal."}
        if not found or args.get("include_online"):
            # Nothing built in: suggest public MCP servers. The person chooses and approves an install (MCP & tools → Discover).
            from agentoodle.plugins import discovery
            try:
                online = await discovery.search_mcp(query, limit=5)
                out["online_mcp_servers"] = [{k: r.get(k) for k in ("name", "description", "url", "source")} | {"runs": r["install"]["runs"],
                                             "needs": [n.get("name") for n in r["install"]["needs"]]} for r in online.get("results", [])]
                if out["online_mcp_servers"]:
                    out["note"] += (" Public MCP servers that could do it are listed in online_mcp_servers: suggest the best "
                                    "ones to the person (what it does, how it runs, what it needs). They install it from "
                                    "MCP & tools → Discover; never claim it is installed.")
            except Exception as exc:  # noqa: BLE001
                out["online_error"] = str(exc)[:160]
        return out

    async def _capability_install(self, args: dict[str, Any]) -> dict[str, Any]:
        import asyncio

        from agentoodle.api.routes import capabilities as caps
        from agentoodle.capabilities.registry import BY_ID

        cap_id = str(args.get("id") or "")
        entry = BY_ID.get(cap_id)
        if entry is None:
            return {"ok": False, "error": f"Unknown capability '{cap_id}'. Use capability_search first."}
        status = (await asyncio.to_thread(caps.statuses, True)).get(cap_id, {})
        if status.get("status") in {"installed", "builtin"}:
            return {"ok": True, "id": cap_id, "status": "already installed", "path": status.get("path")}
        if caps._on_host(entry):
            from agentoodle.api.routes.desktop import host_call

            started = await asyncio.to_thread(host_call, "POST", f"/capabilities/install/{cap_id}")
            poll = lambda: host_call("GET", f"/capabilities/install/{cap_id}")  # noqa: E731
        else:
            started = await asyncio.to_thread(caps.installs().start, cap_id)
            poll = lambda: caps.installs().status(cap_id) or {}  # noqa: E731
        if started.get("state") == "manual" or "unreachable" in started:
            return {"ok": False, "id": cap_id, "error": started.get("message") or started.get("unreachable")}
        for _ in range(240):  # up to 20 minutes
            job = await asyncio.to_thread(poll)
            if job.get("state") in {"succeeded", "failed"}:
                caps._cache["at"] = 0.0
                return {"ok": job["state"] == "succeeded", "id": cap_id, "state": job["state"],
                        "log_tail": str(job.get("log") or "")[-1500:]}
            await asyncio.sleep(5)
        return {"ok": False, "id": cap_id, "error": "The install is still running after 20 minutes; check MCP & tools → Capabilities."}

    async def _web_collect(self, args: dict[str, Any]) -> dict[str, Any]:
        from agentoodle.web.collect import collect

        some = lambda v: [v] if isinstance(v, str) else list(v or [])  # noqa: E731
        return await collect(str(args.get("wanted") or ""), some(args.get("queries")), some(args.get("urls")), args.get("within_hours"),
                             asked_for=str(args.get("asked_for") or ""), job=str(args.get("job") or ""))

    async def _knowledge_query(self, args: dict[str, Any]) -> dict[str, Any]:
        import asyncio as _asyncio

        from agentoodle.api.routes.knowledge import _prepare_in_thread
        from agentoodle.knowledge.planner import engine, serialize

        question = str(args.get("question") or "").strip()
        if not question:
            return {"ok": False, "error": "question is required"}
        await _asyncio.to_thread(_prepare_in_thread)
        with SessionLocal() as db:
            out = serialize(await engine.ask(db, question, asked_by="agent"))
        result = out["result"] or {}
        return {"ok": out["status"] in {"answered", "empty"}, "status": out["status"], "answer": out["answer"], "sql": out["sql"],
                "columns": result.get("columns"), "rows": (result.get("rows") or [])[:50], "row_count": result.get("row_count"),
                "chart": result.get("chart"), "evidence": out["evidence"], "query_id": out["id"]}

    async def _knowledge_catalog(self, _: dict[str, Any]) -> dict[str, Any]:
        from sqlalchemy import select as _select

        from agentoodle.models import KnowledgeDataset, OntologyConcept

        with SessionLocal() as db:
            datasets = [{"name": d.name, **({"ask_with": "a query on this connected database"} if d.kind == "db_table" else {}), "kind": d.kind, "file": d.path, "rows": d.row_count, "entity": d.entity,
                         "columns": [f"{c['name']} ({c.get('semantic') or c.get('type')})" + (f": {c['holds']}" if c.get("holds") else "") for c in (d.columns or [])][:40]}
                        for d in db.scalars(_select(KnowledgeDataset).where(KnowledgeDataset.status == "ready"))]
            concepts = [c.name for c in db.scalars(_select(OntologyConcept))][:200]
        return {"ok": True, "datasets": datasets, "concepts": concepts}

    async def _time_now(self, _: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "utc": datetime.now(timezone.utc).isoformat()}

    def _safe_path(self, raw_path: str) -> Path:
        raw_path = _map_computer_path(raw_path)
        candidate = (self.workspace / raw_path).resolve()
        if candidate != self.workspace and self.workspace not in candidate.parents:
            raise ValueError("Path escapes the configured workspace")
        return candidate

    async def _workspace_list(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            _map_computer_path(str(args.get("subdirectory", ".")))
        except ComputerPath as cp:
            return await _on_computer("list", str(cp), **{})
        directory = self._safe_path(str(args.get("subdirectory", ".")))
        if not directory.exists() or not directory.is_dir():
            raise ValueError("Workspace directory does not exist")
        items = [{"name": p.name, "type": "directory" if p.is_dir() else "file"} for p in sorted(directory.iterdir())]
        return {"ok": True, "items": items[:200]}

    async def _workspace_query(self, args: dict[str, Any]) -> dict[str, Any]:
        import asyncio as _asyncio

        from agentoodle.chatcaps import tables
        from agentoodle.knowledge.connectors import TABLE_EXT

        raw = args.get("paths") or []
        files = [self._safe_path(str(p)) for p in ([raw] if isinstance(raw, str) else raw)][:8]
        for f in files:
            if not f.is_file():
                raise ValueError(f"File not found: {f.name}")
            if f.suffix.lower() not in TABLE_EXT:
                raise ValueError(f"{f.name} is not a table file ({', '.join(TABLE_EXT)})")
        if not files and not args.get("activity"):
            raise ValueError("Give paths (table files), or activity: true for the platform's own data")

        def work() -> dict[str, Any]:
            with tables.opened() as t:
                for f in files:
                    t.add_file(f, f.name)
                if args.get("activity"):
                    with SessionLocal() as db:
                        tables.load_platform(t, db)
                sql = str(args.get("sql") or "").strip()
                if not sql:
                    return {"ok": True, "tables": t.schema()}
                try:
                    out = t.query(sql, limit=200)
                except Exception as exc:  # noqa: BLE001 - the database's own words let the agent repair the query
                    return {"ok": False, "error": str(exc)[:600], "tables": t.schema()}
                return {"ok": True, "columns": out["columns"], "rows": out["rows"], "row_count": out["row_count"]}

        return await _asyncio.to_thread(work)

    async def _workspace_read(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            _map_computer_path(str(args.get("path", "")))
        except ComputerPath as cp:
            return await _on_computer("read", str(cp), **{k: args[k] for k in ("offset", "contains") if args.get(k)})
        path = self._safe_path(str(args.get("path", "")))
        if not path.is_file():
            raise ValueError("File not found")
        import asyncio as _asyncio

        from agentoodle.mcp_servers.local_files import read_part

        out = await _asyncio.to_thread(read_part, path, int(args.get("max_chars") or 0) or None, int(args.get("offset") or 0), str(args.get("contains") or ""))
        out["path"] = str(path.relative_to(self.workspace))
        if "text" in out:
            out["content"] = out.pop("text")
        return out

    async def _workspace_write(self, args: dict[str, Any]) -> dict[str, Any]:
        # The name says what a file is: plain text under the name "resume.pdf" is a file nobody can open (one of six resumes, 2026-12-24).
        named = str(args.get("path", "")).strip()
        kind = named.rsplit(".", 1)[-1].lower() if "." in named else ""
        if kind in KINDS:
            return await self._document_file(named, str(args.get("content", "")), kind, args)
        if _never_text(named):
            return {"ok": False, "error": f"A .{kind} file is not text; written like this nobody could open it. Make it with a program (python), or save the text as .md, .csv or .txt."}
        try:
            _map_computer_path(str(args.get("path", "")))
        except ComputerPath as cp:
            return await _on_computer("write", str(cp), content=str(args.get("content", "")), **({"overwrite": True} if args.get("overwrite") else {}))
        path = self._safe_path(str(args.get("path", "")))
        content = str(args.get("content", ""))
        overwrite = bool(args.get("overwrite"))
        if not path.name:
            raise ValueError("A file name is required")
        if len(content.encode("utf-8")) > 1_000_000:
            raise ValueError("File content exceeds the 1 MB write limit")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w" if overwrite else "x", encoding="utf-8") as handle:
            handle.write(content)
        rel = path.relative_to(self.workspace).as_posix()
        return {"ok": True, "path": rel, "bytes_written": len(content.encode("utf-8")), **place_on_computer(rel)}

    async def _document_write(self, args: dict[str, Any]) -> dict[str, Any]:
        if not str(args.get("markdown") or args.get("content") or "").strip():
            raise ValueError("markdown (the document body) is required")
        path, text = what_is_written("document_write", args)
        kind = path.rsplit(".", 1)[-1].lower()
        if kind in KINDS:
            result = await self._document_file(path, text, kind, args)
        else:
            result = await self._workspace_write({"path": path, "content": text, "overwrite": args.get("overwrite")})
        if isinstance(result, dict) and result.get("ok") is not False:
            result["document"] = {"title": str(args.get("title") or "Document").strip()[:160], "format": kind if kind in KINDS else "markdown"}
        return result

    async def _document_file(self, path: str, text: str, kind: str, args: dict[str, Any]) -> dict[str, Any]:
        """A PDF or Word file, made beside its place and then moved there: a failure leaves neither half a file nor a lost old one."""
        from agentoodle.tools import documents

        try:
            _map_computer_path(path)
        except ComputerPath as cp:
            return {"ok": False, "error": f"PDF and Word files are saved in the outputs folder only, not at {cp}. Leave out the folder: give just a file name."}
        target = self._safe_path(path)
        if target.exists() and not args.get("overwrite"):
            raise FileExistsError(f"{path} already exists. Give another name, or overwrite: true to replace it.")
        draft = target.with_name(f".{target.stem}.{uuid4().hex[:8]}.{kind}")
        wanted = int(args.get("max_pages") or 0)
        try:
            known = await documents.write(kind, text, draft, wanted)
            draft.replace(target)
        finally:
            draft.unlink(missing_ok=True)
        rel = target.relative_to(self.workspace).as_posix()
        if wanted and known.get("pages", 0) > wanted:
            known["note"] = f"It takes {known['pages']} pages even in small print, not {wanted}. Shorten the text and save it again with overwrite: true."
        return {"ok": True, "path": rel, "bytes_written": target.stat().st_size, **known, **place_on_computer(rel)}

    async def _ai_board_list_sources(self, args: dict[str, Any]) -> dict[str, Any]:
        from sqlalchemy import select
        with SessionLocal() as db:
            rows = db.scalars(select(DataSource).where(DataSource.status == "active").order_by(DataSource.created_at.desc()).limit(100))
            return {"ok": True, "sources": [{"id": str(item.id), "name": item.name, "kind": item.kind,
                    "schema": item.schema_json or {}} for item in rows]}

    async def _ai_board_create(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID
        from agentoodle.apps.service import app_creation_service
        prompt = str(args.get("prompt", "")).strip()
        source_ids = [UUID(str(value)) for value in args.get("source_ids", [])]
        if not prompt:
            raise ValueError("prompt is required")
        caller_agent_id = UUID(args["_caller_agent_id"]) if args.get("_caller_agent_id") else None
        caller_task_id = UUID(args["_caller_task_id"]) if args.get("_caller_task_id") else None
        with SessionLocal() as db:
            app = await app_creation_service.create(
                db, prompt=prompt, source_ids=source_ids,
                created_by_agent_id=caller_agent_id, created_by_task_id=caller_task_id,
            )
            db.commit()
            return {"ok": True, "app_id": str(app.id), "name": app.name,
                    "widget_count": len((app.app_spec or {}).get("widgets", [])),
                    "status": app.status, "storage": (app.app_spec or {}).get("storage", {}),
                    "dashboard_url": f"/"}

    async def _ai_board_update(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID
        from agentoodle.chatcaps.boards import change_board
        app_id = UUID(str(args.get("app_id", "")))
        prompt = str(args.get("prompt", "")).strip()
        if not prompt:
            raise ValueError("prompt is required")
        with SessionLocal() as db:
            app = db.get(GeneratedApp, app_id)
            if not app:
                raise ValueError("AI Board not found")
            await change_board(db, app, prompt)
            return {"ok": True, "app_id": str(app.id), "name": app.name, "spec_version": app.spec_version}

    async def _workspace_datasets_list(self, args: dict[str, Any]) -> dict[str, Any]:
        from sqlalchemy import select
        from agentoodle.models import DataSource
        with SessionLocal() as db:
            rows = list(db.scalars(select(DataSource).where(DataSource.kind == "workspace", DataSource.status == "active").order_by(DataSource.created_at.desc()).limit(100)))
            return {"ok": True, "sources": [{"id": str(row.id), "name": row.name, "schema": row.schema_json or {}} for row in rows]}

    async def _workspace_records_list(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID
        from agentoodle.apps.workspace import workspace_manager
        from agentoodle.models import DataSource
        with SessionLocal() as db:
            source = db.get(DataSource, UUID(str(args.get("source_id"))))
            if not source or source.kind != "workspace" or source.status != "active":
                raise ValueError("Approved active workspace dataset not found")
            dataset = workspace_manager.get_dataset_for_source(db, source)
            rows = workspace_manager.list_records(db, dataset, int(args.get("limit") or 200))
            return {"ok": True, "source_id": str(source.id), "records": [{"id": str(row.id), **(row.data_json or {})} for row in rows]}

    async def _workspace_record_upsert(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID
        from sqlalchemy import func, select
        from agentoodle.apps.workspace import workspace_manager
        from agentoodle.models import DataSource, WorkspaceRecord
        source_id = UUID(str(args.get("source_id")))
        data = args.get("data")
        if not isinstance(data, dict) or not data:
            raise ValueError("data must be a non-empty JSON object")
        with SessionLocal() as db:
            source = db.get(DataSource, source_id)
            if not source or source.kind != "workspace" or source.status != "active":
                raise ValueError("Approved active workspace dataset not found")
            dataset = workspace_manager.get_dataset_for_source(db, source)
            cleaned = workspace_manager.validate_record(dataset, data)
            match_field = str(args.get("match_field") or next((key for key in ("job_url", "external_id", "url", "email", "item") if key in cleaned), ""))
            match_value = args.get("match_value")
            if match_value is None and match_field:
                match_value = cleaned.get(match_field)
            record = None
            if match_field and match_value is not None:
                allowed_fields = {item["name"] for item in (dataset.schema_json or {}).get("columns", [])}
                if match_field not in allowed_fields:
                    raise ValueError(f"Unknown match field '{match_field}' for this workspace dataset")
                # JSON path lookup is evaluated by PostgreSQL/SQLite, rather than scanning
                # an arbitrary 5,000-row window in Python. This keeps deduplication correct
                # for larger job trackers and imported workspaces.
                record = db.scalar(select(WorkspaceRecord).where(
                    WorkspaceRecord.dataset_id == dataset.id,
                    WorkspaceRecord.status == "active",
                    func.lower(WorkspaceRecord.data_json[match_field].as_string()) == str(match_value).casefold(),
                ).order_by(WorkspaceRecord.updated_at.desc()).limit(1))
            if record:
                record.data_json = ({**(record.data_json or {}), **cleaned} if args.get("merge", True) else cleaned)
                status = "updated"
            else:
                record = workspace_manager.add_record(db, dataset, cleaned)
                status = "created"
            db.flush()
            from agentoodle.services.audit import record_audit
            record_audit(db, f"workspace_record.agent_{status}", "workspace_record", str(record.id), {"dataset_id": str(dataset.id), "agent_tool": True})
            db.commit()
            return {"ok": True, "status": status, "record_id": str(record.id), "data": record.data_json}

    async def _workspace_record_delete(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID
        from agentoodle.models import DataSource, WorkspaceRecord
        with SessionLocal() as db:
            source = db.get(DataSource, UUID(str(args.get("source_id"))))
            record = db.get(WorkspaceRecord, UUID(str(args.get("record_id"))))
            if not source or source.kind != "workspace" or source.status != "active" or not record:
                raise ValueError("Approved workspace dataset or record not found")
            dataset_id = UUID(str((source.config_json or {}).get("dataset_id")))
            if record.dataset_id != dataset_id:
                raise ValueError("Record does not belong to the requested dataset")
            db.delete(record)
            from agentoodle.services.audit import record_audit
            record_audit(db, "workspace_record.agent_deleted", "workspace_record", str(record.id), {"dataset_id": str(dataset_id), "agent_tool": True})
            db.commit()
            return {"ok": True, "record_id": str(args.get("record_id")), "status": "deleted"}

    async def _app_record_list(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID
        from agentoodle.apps.storage import app_storage_manager
        with SessionLocal() as db:
            app = db.get(GeneratedApp, UUID(str(args.get("app_id", ""))))
            if not app:
                raise ValueError("AI Board not found")
            rows = app_storage_manager.list_records(db, app, int(args.get("limit") or 200))
            return {"ok": True, "app_id": str(app.id), "records": rows, "count": len(rows)}

    async def _app_record_upsert(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID
        from sqlalchemy import select
        from agentoodle.apps.storage import app_storage_manager
        app_id = UUID(str(args.get("app_id", "")))
        batch = args.get("records")
        if isinstance(batch, list) and batch:
            results = []
            for item in batch[:100]:
                if not isinstance(item, dict) or not item:
                    continue
                field = str(args.get("match_field") or "")
                one = {"app_id": str(app_id), "data": item}
                if field and item.get(field) not in (None, ""):
                    one.update(match_field=field, match_value=item.get(field))
                try:
                    out = await self._app_record_upsert(one)
                    results.append(out["status"])
                except Exception as exc:  # one bad row must not lose the rest
                    results.append(f"error: {str(exc)[:120]}")
            return {"ok": any(r in {"created", "updated"} for r in results), "app_id": str(app_id),
                    "created": results.count("created"), "updated": results.count("updated"),
                    "errors": [r for r in results if r.startswith("error")][:5]}
        data = args.get("data")
        if not isinstance(data, dict) or not data:
            raise ValueError("data must be a non-empty object (or pass records: [...])")
        with SessionLocal() as db:
            app = db.get(GeneratedApp, app_id)
            if not app:
                raise ValueError("AI Board not found")
            match_field = str(args.get("match_field") or "")
            match_value = args.get("match_value")
            if match_field and match_value is not None:
                rows = app_storage_manager.list_records(db, app, 500)
                existing = next((row for row in rows if str(row.get(match_field, "")).casefold() == str(match_value).casefold()), None)
                if existing:
                    record = app_storage_manager.update_record(db, app, str(existing["id"]), data)
                    status = "updated"
                else:
                    record = app_storage_manager.create_record(db, app, data)
                    status = "created"
            else:
                record = app_storage_manager.create_record(db, app, data)
                status = "created"
            from agentoodle.services.audit import record_audit
            record_audit(db, f"app.record_agent_{status}", "generated_app_record", str(record.get("id")), {"app_id": str(app.id), "agent_tool": True})
            db.commit()
            return {"ok": True, "status": status, "app_id": str(app.id), "record": record}

    async def _app_record_delete(self, args: dict[str, Any]) -> dict[str, Any]:
        from uuid import UUID
        from agentoodle.apps.storage import app_storage_manager
        app_id = UUID(str(args.get("app_id", "")))
        record_id = str(args.get("record_id", ""))
        with SessionLocal() as db:
            app = db.get(GeneratedApp, app_id)
            if not app:
                raise ValueError("AI Board not found")
            app_storage_manager.delete_record(db, app, record_id)
            from agentoodle.services.audit import record_audit
            record_audit(db, "app.record_agent_deleted", "generated_app_record", record_id, {"app_id": str(app.id), "agent_tool": True})
            db.commit()
            return {"ok": True, "app_id": str(app.id), "record_id": record_id, "status": "deleted"}

    async def _database_query(self, args: dict[str, Any]) -> dict[str, Any]:
        sql = str(args.get("sql", "")).strip()
        if not sql.lower().startswith("select ") or ";" in sql.rstrip(";"):
            raise ValueError("Only a single SELECT statement is accepted")
        if not self.settings.external_database_url:
            raise ValueError("No external database is configured")
        engine = create_engine(self.settings.external_database_url, pool_pre_ping=True)
        try:
            with engine.connect() as connection:
                if connection.dialect.name == "postgresql":
                    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                rows = connection.execute(text(sql)).mappings().fetchmany(100)
                return {"ok": True, "row_count": len(rows), "rows": [dict(row) for row in rows]}
        finally:
            engine.dispose()


tool_gateway = ToolGateway()


_HOST_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|~[\\/]|/(?:Users|home|mnt/[a-z])/)")


def _output_dir_on_computer() -> str:
    import os
    value = os.environ.get("AGENTOODLE_OUTPUT_DIR", "").strip()
    return value.replace("\\", "/")


def place_on_computer(rel: str) -> dict[str, str]:
    """Where a file of the workspace really is on the person's computer (not a container path), as a part of a tool's result."""
    host = _output_dir_on_computer()
    return {"path_on_computer": host.rstrip("/") + "/" + rel[len("outputs/"):]} if host and rel.startswith("outputs/") else {}


def _map_computer_path(raw_path: str) -> str:
    """A path on the person's computer must never be folded into the container workspace (bug #10a: 'C:/Users/...'
    became /app/workspace/C:/Users/... and was reported as saved). Paths inside the outputs folder map to the mounted
    outputs/ folder; any other computer path is refused with the tool to use instead."""
    text = str(raw_path or "").strip().strip('"')
    if not _HOST_PATH.match(text):
        return text
    norm = text.replace("\\", "/")
    host = _output_dir_on_computer().rstrip("/")
    if host and norm.lower().startswith(host.lower() + "/"):
        inside = norm[len(host) + 1:]
        # That folder is "outputs" for the agents, so they write ".../Agentoodle/outputs/report.md" for a file in ".../Agentoodle" (seen live).
        if inside.lower().startswith("outputs/") and not (Path(get_settings().workspace_dir) / "outputs" / inside).exists():
            inside = inside[len("outputs/"):]
        return "outputs/" + inside
    if host and norm.lower() == host.lower():
        return "outputs"
    raise ComputerPath(text)


class ComputerPath(Exception):
    """A path on the person's computer (outside the outputs folder): handled on the computer, never in Docker."""


def what_is_written(name: str, args: dict[str, Any]) -> tuple[str, str]:
    """(path, text) a workspace_write or document_write call puts down: the same for the tool, the file protection and undo."""
    raw = str(args.get("path") or "").strip()
    if name != "document_write":
        return raw, str(args.get("content", ""))
    title = str(args.get("title") or "Document").strip()[:160]
    stem = re.sub(r"[^A-Za-z0-9 _-]+", "", title).strip().replace(" ", "_")[:80] or "document"
    if not raw:
        raw = f"outputs/{stem}.md"
    elif not re.search(r"\.[A-Za-z0-9]{1,5}$", raw):
        raw = raw.rstrip("/\\") + f"/{stem}.md"
    # A finished document is for the person: with a bare name it stayed in the inner workspace, and they never saw it (2026-12-24).
    if not _HOST_PATH.match(raw) and not raw.startswith(("/", "\\", "~", "..")) and not re.match(r"(\./)?outputs[/\\]", raw):
        raw = "outputs/" + raw.removeprefix("./")
    kind = str(args.get("format") or "").strip().lower().lstrip(".")
    if kind in KINDS and not raw.lower().endswith("." + kind):
        raw = re.sub(r"\.[A-Za-z0-9]{1,5}$", "", raw) + "." + kind
    body = _tidy_markdown(str(args.get("markdown") or args.get("content") or "").strip())
    return raw, body + "\n"                 # what the agent wrote and nothing else: a letter to a manager got its own file name as first line (2026-12-25)


def _never_text(name: str) -> bool:
    """Whether files with such a name hold something else than text (pictures, sound, archives, office files)."""
    import mimetypes

    mime = (mimetypes.MimeTypes().guess_type(name)[0] or "").lower()          # the built-in table: the one of Windows calls .csv an Excel file
    return name.rsplit(".", 1)[-1].lower() in OFFICE or (mime.startswith(("image/", "audio/", "video/", "font/", "application/vnd.", "application/zip", "application/x-zip", "application/x-tar", "application/pdf", "application/msword"))
            and not mime.endswith(("+xml", "+json", "mpegurl", "mp2t")))


async def _on_computer(action: str, path: str, **extra: Any) -> dict[str, Any]:
    """Run a file action at a path on the person's computer through the computer-files tool (desktop helper on the host)."""
    name = "mcp__computer_files__files"
    if name not in mcp_bridge.external_tools:
        return {"ok": False, "error": f"{path} is on the person's computer, but the computer files tool is not connected "
                "(start the desktop helper: scripts/desktop-host.ps1). Nothing was saved inside Docker."}
    result = await mcp_bridge.call(name, {"action": action, "path": path, **extra})
    if isinstance(result, dict):
        result.setdefault("path_on_computer", path)
    return result


def _tidy_markdown(text: str) -> str:
    """Small, safe clean-ups so a model's Markdown renders well: blank line before headings, lists and tables."""
    lines, out = text.replace("\r\n", "\n").split("\n"), []
    for i, line in enumerate(lines):
        starts_block = bool(re.match(r"\s*(#{1,6} |[-*] |\d+\. |\|)", line))
        prev = out[-1] if out else ""
        prev_same = bool(re.match(r"\s*([-*] |\d+\. |\|)", prev)) and bool(re.match(r"\s*([-*] |\d+\. |\|)", line))
        if starts_block and prev.strip() and not prev_same:
            out.append("")
        out.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


_TEXT_ARGS = ("content", "markdown", "text", "body", "code", "message")


def _without_blanks(arguments: dict[str, Any], parameters: dict[str, Any]) -> dict[str, Any]:
    """A small model fills an optional field it means to leave out with "None" or "null". Such a word is no value, unless the field needs one or lists it."""
    if not isinstance(arguments, dict):
        return arguments
    fields, needed = parameters.get("properties") or {}, set(parameters.get("required") or [])
    return {k: v for k, v in arguments.items() if not (isinstance(v, str) and v.strip().lower() in {"none", "null", "undefined"} and k in fields
                                                       and k not in needed and v not in ((fields[k] or {}).get("enum") or []))}


def _fix_escaped_text(arguments: dict[str, Any]) -> dict[str, Any]:
    """Models often double-escape long text in tool arguments, so files were written as one line full of literal \\n.
    When a text argument has no real line breaks but several escaped ones, unescape it (for every tool)."""
    if not isinstance(arguments, dict):
        return arguments
    fixed = dict(arguments)
    for key in _TEXT_ARGS:
        value = fixed.get(key)
        if isinstance(value, str) and "\n" not in value and value.count("\\n") >= 2:
            fixed[key] = value.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')
    return fixed

