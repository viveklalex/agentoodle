"""The general tools that are always in an agent's hand. Nothing has to be asked for or handed out beforehand: whatever the platform can reach stands here.

web, files, browser, terminal, apps, data, message and skills are the platform's own small tools, shown as one tool with actions (tools/ten.py). What the loop
itself brings: notes, code that works on the person's files, memory, helpers, schedule, and the work on the person's screen.
"""
from __future__ import annotations

import ast
import asyncio
import json
import ntpath
import os
import re
import shutil
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from uuid import uuid4

from agentoodle import itself
from agentoodle.chatcaps import images
from agentoodle.core import agents, known, memory, opened, show, sources
from agentoodle.orchestration import desktop_loop, shelf
from agentoodle.tools import inside, many, replaced, ten

FILES, PYTHON, JAVASCRIPT = "mcp__computer_files__files", "mcp__python__run_python", "mcp__python__run_javascript"
LOOK = "find_tools"        # looks among tools that are too many to be shown
SKILLS = {"skill_search", "skill_run", "skill_save", "tool_create", "capability_search", "capability_install"}
DATA = {"workspace_query", "database_query", "workspace_datasets_list", "workspace_records_list", "workspace_record_upsert", "workspace_record_delete"}
# Done by the loop itself, or only of use to the old engine.
OWN = {"job_status", "watch_records", "work_memory_search", "work_memory_record", "world_recall", "history_search", "time_now",
       PYTHON, JAVASCRIPT, "mcp__python__analyze_table", "mcp__python__installed_packages"}
BEHIND = {"code": [PYTHON], "memory": ["work_memory_search", "world_recall", "history_search", "work_memory_record"]}       # what the loop's own tools are made of
SAID = {
    "data": "Tables: the databases the person connected, table files, what the platform recorded of itself, and records agents keep",
    "skills": "Ways of working and programs that were kept from earlier work: find one, use it, keep a new one that will be of use again; add a program or package that is missing (the person is asked)",
}


def _spec(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {"type": "object", "properties": properties, "required": required}}}


def _told(spec: dict[str, Any]) -> dict[str, Any]:
    fn = spec["function"]
    return {**spec, "function": {**fn, "description": fn["description"].replace("{there}", _there())}}


NOTES = _spec("notes", "Your plan and what you found out so far, for yourself. Worth it when a task has several parts: write the parts down, and write the notes anew as you get on. "
              "Each call replaces what stood there; it stays in front of you when the talk grows long. `for_the_others`, when several of you work on this job: what the others need to know now "
              "(found, decided, made and where it lies, still open); they read it at their next step.", {"text": {"type": "string"}, "for_the_others": {"type": "string"}}, ["text"])
CODE = _spec("code", "Run Python or JavaScript in the sandbox: calculate, parse data/tables/documents, or write scripts. {there}It opens the folder where things made for the person are kept by its full path; what is meant for them goes there. Print every value you need. "
             "A file of the person whose full path stands in the program is brought here and opened by that very path, and what the program changed or made there is put in its place (the earlier version is kept); "
             "folders and paths the program puts together are named in `files`. In a program you save, write paths relative to it.",
             {"program": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}, "description": "full paths on the person's computer"},
              "language": {"type": "string", "enum": ["python", "javascript"]}, "timeout_seconds": {"type": "integer", "description": "60 default, max 600"}}, ["program"])
HELPERS = _spec("helpers", "Spawn parallel sub-agents (fresh context, same tools) for independent tasks or independent review. Don't use for single or sequential steps of your own; but work that an agent with a name shall do always goes to it here, also a single piece, and is never done in its name. "
                "All begin at the same time and know nothing of each other's results, but for those with `after`: they begin when the named ones are done and are handed their reports.",
                {"tasks": {"type": "array", "items": {"type": "object", "properties": {
                    "name": {"type": "string", "description": "its own name, as a person has one: a first name, a woman's or a man's, easy to say, unlike each other's here and unlike that of any agent there is; for an agent there is, that agent's name"},
                    "position": {"type": "string", "description": "what it does here, in one to four words (Price Researcher, Checker), in the person's language"},
                    "task": {"type": "string", "description": "goal, known facts, exact paths/URLs, constraints, and expected report"},
                    "agent": {"type": "string", "description": "only the exact name of an agent there is: one the person keeps, as it is listed for you, or one made for this chat or job. It is no tool and no kind of helper; leave it out otherwise"},
                    "after": {"type": "array", "items": {"type": "string"}, "description": "names of helpers in this call whose reports this one needs to work with. Every checker, judge or writer of what others find needs it"},
                    "instructions": {"type": "string", "description": "for a part that needs a specialist whom nobody kept is: who it is, how it works and what it checks. It is made for this job and gone afterwards; with the agents tool one that will be needed again is kept"},
                    "leads": {"type": "boolean", "description": "true only if this helper should manage its own sub-helpers"}},
                    "required": ["name", "position", "task"]}},
                 "lead_as": {"type": "string", "description": "two to five words for the whole job you lead, in the person's language; they see it as its name"}}, ["tasks"])
ASK_FIRST = _spec("ask_first", "Lay something before the person in the middle of the work and wait for their yes. Only when they said that they want to see or decide it first: the plan, a draft, which of several ways. "
                  "They want everything else done without being asked, and what needs their permission by the rules is asked for by itself. In a talk where nothing is begun yet, simply end your answer with the question instead. "
                  "They can say yes, say no and why, or change the text; you go on from what comes back, also when that is tomorrow.",
                  {"show": {"type": "string", "description": "what they are to decide on, complete: the steps of the plan, the whole draft, each way with what speaks for it"}, "question": {"type": "string"}}, ["show"])
SCHEDULE = _spec("schedule", "Work that an agent like you does later, again and again, or the moment something happens, also when this chat is closed (a plain reminder is the reminder of `message`).\n"
                 "- create: `task` complete in itself, with what the person wants to hear of and how, and exactly one of: `watch` (as soon as something changes: \"tell me when\", \"keep an eye on\"; costs nothing while nothing changes, so better than looking by a plan; "
                 "`once` ends it when they were told), `cron` (fixed times: minute hour day month weekday), `at` (once: 2026-12-31T18:00), `pause` (never ends: begins anew so many seconds after it was done).\n"
                 "- list: plans and saved workflows. stop: switch off a plan by `id`. run: start it now. jobs: what is at work or waits, who leads it, who helps and how far it is. standup: each of these leaders says now what is done, what comes next, what holds it up and what it needs. "
                 "tell: say `task` to the leader of the job `id`. pause, resume, end: hold, go on with or stop a job by `id`.",
                 {"action": {"type": "string", "enum": ["create", "list", "stop", "run", "jobs", "standup", "tell", "pause", "resume", "end"]}, "name": {"type": "string"}, "task": {"type": "string"}, "cron": {"type": "string"}, "at": {"type": "string"},
                  "agent": {"type": "string", "description": "the exact name of an agent the person keeps who shall do it; left out: one like you"},
                  "watch": {"type": "object", "description": "Trigger source to monitor (checked immediately).", "properties": {
                      "repository": {"type": "string", "description": "git clone URL"},
                      "branch": {"type": "string", "description": "optional branch"},
                      "address": {"type": "string", "description": "web address; a feed (RSS, Atom) or JSON API of what they want to know is better than a page made for reading"},
                      "path": {"type": "string", "description": "local file or folder"},
                      "app": {"type": "string", "description": "connected app name"},
                      "tool": {"type": "string", "description": "one of your tools that only reads, asked with `arguments`: for what needs a sign-in"},
                      "arguments": {"type": "object"},
                      "every": {"type": "integer", "description": "poll interval in seconds"},
                      "as_it_is": {"type": "boolean", "description": "true: the platform itself tells every change within a second, in the words of the place. false: an agent does `task` with it first, which takes a minute or more; only when something is to be judged, left out, summed up or done"}}, "required": ["as_it_is"]},
                  "once": {"type": "boolean"}, "pause": {"type": "integer"},
                  "timezone": {"type": "string", "description": "defaults to user timezone"}, "id": {"type": "string"}}, ["action"])
WINDOW_TEXT = _spec("window_text", "Read what a program on the person's computer shows, as text, at once: everything in its window, also what lies below the part one sees, and also when it is minimized or behind others. Nothing on their screen moves and no picture is taken. "
                    "The first way to anything that stands in an open program: a message, a name in a list, a value, what is chosen. Several windows of one program are all read. Some programs draw what they hold and tell little of it as text: when what you need is not in the text although it should show there, ask again with `picture`. "
                    "Without `window` you are told which windows are open. What only shows after a click (another chat, page or folder) is the work of screen_work.",
                    {"window": {"type": "string", "description": "words of its title or the name of its program"},
                     "picture": {"type": "boolean", "description": "true: a picture of the window is taken and read too. Slower; only when the text was not enough, or when it is about how something looks"}}, [])
READ_BY_WINDOW_TEXT = (desktop_loop.CUA + "get_window_state", desktop_loop.CUA + "list_windows")      # one way to read a window, not two
SCREEN_WORK = _spec("screen_work", "Work by hand in a program on the person's computer, done for you by an agent that sees each window before it acts and checks at the end whether it is done. It starts a closed program and brings up a minimized one itself, "
                    "so the person never has to open anything, works in windows of its own, and puts everything back at the end. Give it the whole piece of work at once. "
                    "For exact control alongside `code` (a drawing, computed places, a sequence you know) `screen_act` is faster. A program in `code` runs in a sandbox and cannot reach the screen. "
                    "Say in `goal` everything that is to be done there and how one sees that it is done.", {"goal": {"type": "string"}}, ["goal"])
SCREEN_ACT = _spec(
    "screen_act",
    "Direct cross-OS (Windows/macOS/Linux) desktop control.\n"
    "0) `open_app(name=...)`: start a program that is not open (or go on in it when it is); brings back its window and what stands in it, so you can go on at once.\n"
    "1) `window_state(window=...)`: fast compact UI tree with `@cx,cy` (`include_screenshot=false`, `max_elements=400`, `tree_format=\"markdown\"`). Set `include_screenshot=true, ruler=true` ONLY for canvas/layout or missing tree coords.\n"
    "2) `read_text(window=..., x?, y?)`: exact UTF-8 text via copy/restore — always prefer over OCR for prices, IDs, tables, URLs, or dates.\n"
    "3) `batch(window=..., actions=[...] or actions_file=\"batch_ops.json\")`: run window-relative ops in one call (`click`, `double_click`, `right_click`, `move`, `drag`, `drag_path`, `scroll`, `type_text`, `press_key`, `hotkey` [`mod`=Cmd/Ctrl], `clipboard_write`, `set_clipboard_image_file`, `click_element`, `sleep`). Never guess coords — use `@cx,cy` or `click_element` (by its name: no place to mix up). Every click answers with the control it `hit`.",
    {
        "action": {
            "type": "string",
            "enum": [
                "open_app", "list_windows", "window_state", "screenshot", "focus", "maximize", "resize",
                "click", "double_click", "right_click", "drag", "drag_path",
                "type_text", "press_key", "hotkey", "scroll",
                "clipboard_read", "clipboard_write", "clipboard_image_file", "read_text", "batch",
            ],
        },
        "name": {"type": "string", "description": "For open_app: the program as it is called in the start menu"},
        "window": {"type": "string", "description": "Window title substring or app name (e.g. 'Paint', 'Calculator', 'Chrome')"},
        "window_id": {"type": "integer", "description": "Optional exact window_id from list_windows"},
        "x": {"type": "number"}, "y": {"type": "number"},
        "from_x": {"type": "number"}, "from_y": {"type": "number"},
        "to_x": {"type": "number"}, "to_y": {"type": "number"},
        "width": {"type": "integer"}, "height": {"type": "integer"},
        "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}},
        "button": {"type": "string", "enum": ["left", "right", "middle"]},
        "text": {"type": "string"},
        "key": {"type": "string"},
        "keys": {"type": "array", "items": {"type": "string"}},
        "modifiers": {"type": "array", "items": {"type": "string"}},
        "direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
        "amount": {"type": "integer"},
        "path": {"type": "string", "description": "Workspace file path for clipboard_image_file"},
        "actions": {"type": "array", "items": {"type": "object"}, "description": "Inline list of batch ops"},
        "actions_file": {"type": "string", "description": "Workspace JSON file containing a list of batch ops (written by `code`)"},
        "window_relative": {"type": "boolean", "description": "Shift x/y/from_x/from_y/to_x/to_y/points by window origin (default true when window is set)"},
        "include_screenshot": {"type": "boolean", "description": "Capture a screenshot (default false for fast low-token UI tree reads; set true only for visual/canvas inspection)"},
        "max_elements": {"type": "integer", "description": "Max UI tree elements (default 400 text-only, 1200 with screenshot)"},
        "tree_format": {"type": "string", "enum": ["markdown", "json", "both"], "description": "UI tree format (default markdown when no screenshot, both with screenshot)"},
        "ruler": {"type": "boolean", "description": "Overlay a window-relative pixel ruler on window_state screenshot (default false)"},
        "stop_on_error": {"type": "boolean"},
    },
    ["action"],
)


def _group(spec: dict[str, Any]) -> str:
    name = ten._fn(spec).get("name") or ""
    if name in OWN or desktop_loop.acts(name) and not desktop_loop_looks(name):
        return ""
    if name in SKILLS or name.startswith("custom__"):
        return "skills"
    return "data" if name in DATA else ten.of(name)


def desktop_loop_looks(name: str) -> bool:
    """Screen calls that only look, beside those the desktop loop itself counts as looking. To click and type is the work of screen_work, which keeps to its own windows."""
    return name[len(desktop_loop.CUA):] in {"zoom", "get_screen_size", "clipboard_read", "get_cursor_position", "get_backend_info", "wait_for_window"}


def _copy_of(name: str, servers: set[str]) -> bool:
    """The search in the platform's own copy of an app whose own tools are here too. With both in hand the copy was asked in the app's search language, understood
    single words of it, and its wrong answer was taken for the truth (2026-12-26). The copy goes on serving to notice what is new."""
    return name.startswith("int__") and name.split("__")[1] in servers


@lru_cache(maxsize=2)
def _programs(hour: int) -> tuple[str, ...]:
    """The programs of the catalogue that are there; looked for once an hour, since one may be added meanwhile."""
    from agentoodle.capabilities import registry

    return tuple(sorted({b for e in registry.CATALOG for b in e["check"]["bins"] if shutil.which(b)}))


def _there() -> str:
    """What stands ready where code runs, read from the place itself. An agent that did not know went looking for a text recogniser on the person's computer, and that waits for the person (2026-12-26)."""
    place = Path(os.environ.get("PYTHON_SANDBOX_DIR") or "./.python-sandbox")
    packages = sorted({" ".join(p.parent.name.removesuffix(".dist-info").split("-")[:2]).replace("_", "-") for lib in ("lib/python*", "Lib") for p in place.glob(f"{lib}/site-packages/*.dist-info/REQUESTED")}, key=str.lower)
    programs = _programs(int(time.time() // 3600))
    return (f"Python with {', '.join(packages)} (a newer version can do more than you know of: dir() and help() tell). Word, Excel and PowerPoint files are written with the functions of such a package: inner XML put together by hand is read by the package again, but Word and Excel often call the file damaged. " if packages else "") + (f"A program can also start these, by subprocess: {', '.join(programs)}. " if programs else "")


class Hand:
    """What one agent holds: the tools as the model sees them, and which small tool a call means."""

    def __init__(self, specs: list[dict[str, Any]], helper: bool = False, room: int = 0, leads: bool = False, remembers: bool = True) -> None:
        """`room`: how many characters the tools of one kind may take; when they would take more, they are searched for (tools/many.py). 0: show them all."""
        self.groups: dict[str, list[dict[str, Any]]] = {}
        self.kept_results = next((s for s in specs if ten._fn(s).get("name") == shelf.TOOL), None)
        servers = {str(ten._fn(s).get("name")).split("__")[1] for s in specs if str(ten._fn(s).get("name")).startswith("mcp__")}
        double = READ_BY_WINDOW_TEXT if any(ten._fn(s).get("name") == READ_BY_WINDOW_TEXT[0] for s in specs) else ()
        for spec in specs:
            if _copy_of(str(ten._fn(spec).get("name")), servers):
                continue
            if ten._fn(spec).get("name") != shelf.TOOL and ten._fn(spec).get("name") not in {desktop_loop.CUA + "kill_app", *double, desktop_loop.MINIMIZE, opened.CLOSE, desktop_loop.HAND, desktop_loop.BEHIND, desktop_loop.PEEK, desktop_loop.WATCH, desktop_loop.AWAKE, inside.FIND, "mcp__computer_files__past_chats", "mcp__computer_files__position", "mcp__computer_files__last_touch"} and (g := _group(spec)):
                self.groups.setdefault(g, []).append(spec)
        names = self._names = {ten._fn(s).get("name") for s in specs}
        self.own = [NOTES, *([_told(CODE)] if PYTHON in names else []), *([memory.SPEC] if remembers else []), *([HELPERS] if leads and helper else []), *([] if helper else [HELPERS, ASK_FIRST, SCHEDULE, show.SPEC, *([images.SPEC] if images.there() else []), agents.SPEC, itself.SPEC]), *([WINDOW_TEXT] if desktop_loop.CUA + "get_window_state" in names else []), *([SCREEN_ACT] if desktop_loop.CUA + "execute_batch" in names else []), *([SCREEN_WORK] if desktop_loop.CUA + "click" in names else [])]
        self.searched = {g: many.Many(s) for g, s in self.groups.items() if room and len(s) > ten.MANY and many.length(s) > room}
        self._acts: dict[str, dict[str, tuple[str, str | None]]] = {}
        self._big: dict[str, str] = {}
        self._shown = [*self.own, *(self.searched[g].shown(g, SAID.get(g) or ten.TEN[g], room) if g in self.searched else self._one(g, s) for g, s in self.groups.items())]

    def everybodys(self) -> frozenset[str]:
        """Tools every agent has without being given them."""
        return frozenset(ten._fn(s)["name"] for s in self.own) | {"memory", "notes"}

    def _actions(self, group: str) -> dict[str, tuple[str, str | None]]:
        if group not in self._acts:
            self._acts[group] = ten._actions(self.groups[group])
        return self._acts[group]

    def closest(self, words: str, most: int) -> list[dict[str, Any]]:
        """The small tools whose meaning comes closest to these words, each by its own name."""
        from agentoodle.tools import semantic

        small = [{"name": ten._short(ten._fn(s)["name"]), "description": str(ten._fn(s).get("description") or ""), "spec": s} for specs in [*self.groups.values(), [s for s in self.own if s in (memory.SPEC, WINDOW_TEXT)]] for s in specs]
        near = semantic.rank(words, small)
        most = most if any(n for _, n in near) else len(near)  # nothing tells which are close: then all of them
        ranked = [i["spec"] for i, _ in near]
        usual = {self.real(c.get("name"), c.get("arguments"))[0] for c in known.calls()}      # what the person's plain requests came down to before
        usual.add("memory")                                 # without it a question for what is remembered went to the closest search there was, which knew nothing (2026-12-27)
        return [s for n, s in enumerate(ranked) if n < most or ten._fn(s)["name"] in usual]

    def find(self, arguments: dict[str, Any]) -> dict[str, Any]:
        group, rest = arguments["group"], {k: arguments.get(k) for k in ("what", "app", "start")}
        res = self.searched[group].find(**rest)
        if isinstance(res, dict) and group == "browser" and isinstance(res.get("found"), list):
            # Auto-surface the high-leverage batch/ETL browser tools so models don't resort to manual N-click loops.
            seen_actions = {str(item.get("action") or "") for item in res["found"] if isinstance(item, dict)}
            core_browser = (
                "mcp__ai_browser__browser_collect_items",
                "mcp__ai_browser__browser_scroll_to_load",
                "mcp__ai_browser__browser_run_steps",
            )
            extras: list[dict[str, Any]] = []
            for spec in self.groups.get("browser") or []:
                fn = ten._fn(spec)
                sname = str(fn.get("name") or "")
                if sname in core_browser and sname not in seen_actions:
                    extras.append({
                        "action": sname,
                        "app": "ai_browser",
                        "does": str(fn.get("description") or "").split(".")[0],
                        "parameters": fn.get("parameters") or {},
                    })
                    seen_actions.add(sname)
            if extras:
                res = {**res, "found": [*res["found"], *extras]}
        return res

    @staticmethod
    def _one(group: str, specs: list[dict[str, Any]]) -> dict[str, Any]:
        made = ten._one(group if group in ten.TEN else "team", specs)
        fn = made["function"]
        if group in SAID:
            words = fn["description"]
            fn = {**fn, "name": group, "description": SAID[group] + (words[len(ten.TEN["team"]):] if words.startswith(ten.TEN["team"]) else ". " + words)}
        return {"type": "function", "function": {**fn, "name": group}}

    def can(self) -> dict[str, list[str]]:
        """Each tool in this hand with the small ones behind it, for an agent that is to have some of them too."""
        return {**({"code": [n for n in (PYTHON, JAVASCRIPT) if n in self._names]} if PYTHON in self._names else {}), **{g: [ten._fn(s)["name"] for s in specs] for g, specs in self.groups.items()}}

    def holds(self, name: str) -> bool:
        """Whether this agent has the tool, by itself or as one of the small ones behind another."""
        return name in self._names or any(name == big or name in smalls for big, smalls in [*BEHIND.items(), *self.can().items()])

    def called(self, text: str) -> str:
        """A text about tools with the names this hand has for them. Notes named the small tools behind them, and agents called tools they do not have (2026-12-26)."""
        if not self._big:
            self._big = {small: big for big, smalls in [*BEHIND.items(), *self.can().items()] for small in smalls}
        return re.sub(r"[\w-]+", lambda m: self._big.get(m[0], m[0]), text)

    def shown(self, job: Any) -> list[dict[str, Any]]:
        return [*self._shown, *([self.kept_results] if self.kept_results and shelf.any_kept(job) else [])]

    def real(self, name: str, arguments: Any) -> tuple[str, dict[str, Any], str]:
        """(the tool that does it, its arguments, what is wrong with the call or "")"""
        tool, args, wrong = self._real(name, arguments)
        spec = next((s for s in [*self.own, *(x for specs in self.groups.values() for x in specs)] if ten._fn(s).get("name") == tool), None)
        return tool, ten.typed(args, ten._fn(spec).get("parameters") or {}) if spec else args, wrong

    def written(self, text: str) -> list[dict[str, Any]]:
        """Calls that were written down as the reply instead of being made: the whole of it is calls of tools that are there, one or several. [] for anything else, which is an answer.
        `{"action": "browser_get_dom_snapshot", "arguments": …}` twice, and a job without its file was "completed" with that as its answer (2026-12-31)."""
        rest, calls = re.sub(r"</?tool_calls?>|```(?:json)?", " ", str(text or "")).strip(), []
        have = {ten._fn(s).get("name") for s in [*self.own, *(x for specs in self.groups.values() for x in specs)]}
        while rest:
            try:
                said, end = json.JSONDecoder().raw_decode(rest)
            except ValueError:
                return []
            rest = rest[end:].lstrip(" \t\r\n,;")
            for one in said if isinstance(said, list) else [said]:
                one = one.get("function") if isinstance(one, dict) and isinstance(one.get("function"), dict) else one
                word = next((k for k in ("name", "tool", "action") if one.get(k) and isinstance(one[k], str)), "") if isinstance(one, dict) else ""
                if not word:
                    return []
                given = next((one[k] for k in ("arguments", "parameters") if k in one), {k: v for k, v in one.items() if k != word})
                if self.real(one[word], given)[0] not in have:
                    return []
                calls.append({"function": {"name": one[word], "arguments": given}})
        return calls

    def outdated(self, name: str, arguments: Any) -> bool:
        """Whether a call from earlier says something the tool does not take any more. The tool passed it over, but the model read it: "bring_to_front: true" in a step known by heart made it bring a program
        to the front by hand, for two minutes (2026-12-27)."""
        tool, args, wrong = self.real(name, arguments)
        spec = next((s for s in [*self.own, *(x for specs in self.groups.values() for x in specs)] if ten._fn(s).get("name") == tool), None)
        shape = (ten._fn(spec).get("parameters") or {}) if spec else {}
        return bool(wrong) or bool(shape.get("properties")) and not shape.get("additionalProperties") and not set(args) <= set(shape["properties"])

    def _real(self, name: str, arguments: Any) -> tuple[str, dict[str, Any], str]:
        name = str(name or "").split(".")[-1]
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except json.JSONDecodeError:
                return name, {}, "The arguments were no valid JSON. Make the call again."
        arguments = arguments if isinstance(arguments, dict) else {}
        name, arguments = replaced.call(name, arguments)       # a tool by the name it had before, which is also what models like to call it
        for spec in [*self.own, *([self.kept_results] if self.kept_results else [])]:
            fn = ten._fn(spec)
            if fn["name"] == name:
                missing = [k for k in fn["parameters"].get("required") or [] if arguments.get(k) in (None, "", [])]
                return name, arguments, f"{name} needs {', '.join(missing)}." if missing else ""
        if name in self.searched and str(arguments.get("action") or many.FIND) == many.FIND:
            inside = arguments.get("arguments")
            return LOOK, {**(inside if isinstance(inside, dict) else {}), **{k: v for k, v in arguments.items() if k not in {"action", "arguments"}}, "group": name}, ""
        if name in self.searched:
            tool, args, wrong = self.searched[name].meant(arguments)
            return tool or name, args, wrong or self._left_out(tool, args)
        if name in self.groups:
            tool, args, wrong = ten.real(name, arguments, self.groups[name]) if name in ten.TEN else self._in(name, arguments)
            return tool, args, wrong or self._left_out(tool, args)
        for specs in self.groups.values():                     # a small tool called by its own name
            if any(ten._fn(s).get("name") == name for s in specs):
                return name, arguments, self._left_out(name, arguments)
        there = [g for g, specs in self.groups.items() if len(specs) > 1 or ten._inner(specs[0]) if name in self._actions(g)]
        if len(there) > 1:                                     # several have an action of that name: the one that takes these arguments is meant
            takes = {g: set((ten._fn(next(s for s in self.groups[g] if ten._fn(s)["name"] == self._actions(g)[name][0])).get("parameters") or {}).get("properties") or {}) for g in there}
            there = [g for g in there if arguments and set(arguments) <= takes[g]] or there
        if len(there) == 1:                                    # an action called as if it were the tool
            return self._real(there[0], ten._with_action(name, arguments))
        if there:
            return name, arguments, f"{name} is an action of {' and of '.join(there)}: call the one you mean, with action {name}."
        return name, arguments, f"There is no tool {name}. You have: {', '.join(ten._fn(s)['name'] for s in self._shown)}."

    def _left_out(self, tool: str, arguments: dict[str, Any]) -> str:
        """A call without what the action cannot do without is answered with how the action is used."""
        spec = next((s for specs in self.groups.values() for s in specs if ten._fn(s).get("name") == tool), None)
        needs = ((ten._fn(spec).get("parameters") or {}).get("required") or []) if spec else []
        missing = [k for k in needs if k not in arguments]
        return f"{ten._short(tool)} needs {', '.join(missing)}. {ten.how(spec)}" if missing else ""

    def _in(self, group: str, arguments: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        specs = self.groups[group]
        if len(specs) == 1:
            return ten._fn(specs[0])["name"], arguments, ""
        actions, given = self._actions(group), dict(arguments)
        action, inside = str(given.pop("action", "") or ""), given.pop("arguments", None)
        given = {**given, **(inside if isinstance(inside, dict) else {})}
        action = ten._which(action, actions)
        fits = [] if action or arguments.get("action") else ten.fitting(given, specs)
        if len(fits) == 1:
            return fits[0], given, ""                         # the action was left out, and there is only one these arguments are for
        if not action:
            return group, arguments, ten.needs_action(group, given, specs)
        tool, own = actions[action]
        return tool, {**given, **({"action": own} if own is not None else {})}, ""


# ------------------------------------------------------------------------------------------------------------ code on the person's files
def _variants(path: str) -> list[str]:
    """How one path can stand in a program: as it is, with doubled backslashes, with slashes."""
    return sorted({path, path.replace("\\", "\\\\"), path.replace("\\", "/"), path.replace("/", "\\"), path.replace("/", "\\\\")}, key=len, reverse=True)


WORK = "outputs/_work"                  # an ordinary folder: a hidden one is not among the files that are free to use, and every copy into it was looked at like a stranger (2026-12-26)
BESIDE = ("It runs beside the platform, not on the person's computer. Each file under `files` is brought to it as a copy that it opens by the same path; what it changes there goes back to its place, "
          "and the earlier version is kept, so that can be undone. The folder {folder} it opens itself: that is where agents put what they make for the person. It reaches nothing else on the person's disk.")


def _named(program: str, script: bool) -> tuple[list[str], list[str]]:
    """The full paths that stand in a program as texts: (whole ones, folders of names it puts together). An agent that had written a program into the person's folder
    ran it by its path and forgot to name it under `files`; it was not found, and the agent went to the terminal, which needs the owner (2026-12-26)."""
    full = lambda t: isinstance(t, str) and re.match(r"[A-Za-z]:[\\/][^\r\n\"*?<>|]+$", t)  # noqa: E731
    whole, begun = [], []
    try:
        tree = ast.parse(program if not script else "")
    except (SyntaxError, ValueError):
        return [], []                                          # the program runner says what is wrong with it
    if script:
        said = [t.replace("\\\\", "\\") for q in re.findall(r"""\"([^\"\n]+)\"|'([^'\n]+)'|`([^`\n$]+)`""", program) for t in q]
        whole = [t for t in said if full(t)]
    pieces = {id(v) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for v in n.values}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and full(n.value):
            (begun if id(n) in pieces else whole).append(ntpath.dirname(n.value) if id(n) in pieces else n.value)
    return list(dict.fromkeys(whole)), list(dict.fromkeys(begun))


def _moved(program: str, path: str, to: str) -> str:
    """The program with this path of the person's computer, and what it writes behind it, as the place where it is for the program."""
    for v in _variants(path.rstrip("\\/")):
        sep = "/" if "\\" not in v else "\\\\" if "\\\\" in v else "\\"
        behind = rf"(?P<rest>(?:{re.escape(sep)}[^\\/\"'\n]+)*)(?![\w-])"
        program = re.sub(re.escape(v) + behind, lambda m, s=sep: to + m["rest"].replace(s, "/"), program, flags=re.I)
    return program


def _as_theirs(said: Any, places: dict[str, str]) -> Any:
    """What the program reported, with the names the person's computer has for these places."""
    if isinstance(said, dict):
        return {k: _as_theirs(v, places) for k, v in said.items()}
    if isinstance(said, list):
        return [_as_theirs(v, places) for v in said]
    if isinstance(said, str):
        for place, path in places.items():
            said = said.replace(place, path)
    return said


async def run_code(args: dict[str, Any], call, workspace: Path, held=None) -> dict[str, Any]:
    """Run a program. The person's files it names are copied beside it, stand there under the path the program uses, and go back when it changed them. Each of these
    steps is an ordinary call through the gate: `call(tool, arguments)`. `held(files, program)` says what of the tables it left does not agree with their sources (core/sources.py)."""
    program, paths = str(args.get("program") or ""), [str(p).strip() for p in args.get("files") or [] if str(p).strip()]
    script = str(args.get("language") or "").startswith("java")
    place = f"{WORK}/{uuid4().hex[:10]}"
    here: dict[str, str] = {}                                  # path on the person's computer -> where it is for the program
    new: list[str] = []                                        # those of them that are not there yet
    folders: dict[str, int] = {}

    def beside(path: str) -> str:                              # what lies in one folder there lies in one folder here: a saved program finds the file next to it
        path = path.replace("\\", "/").rstrip("/")
        return f"{place}/{folders.setdefault(ntpath.dirname(path).lower(), len(folders))}/{ntpath.basename(path) or 'files'}"

    from agentoodle.agents.fundamentals import their_folder

    theirs, ours = their_folder().replace("\\", "/").rstrip("/"), (workspace.resolve() / "outputs").as_posix()      # one folder with two names: the agent only ever sees the person's
    inside = lambda p: (p.replace("\\", "/").lower().rstrip("/") + "/").startswith((theirs.lower() + "/", "outputs/", "_browser_data/"))  # noqa: E731
    try:
        for path in paths:
            if inside(path):
                continue                                       # the program opens that folder anyway
            local = beside(path)
            said = await call(FILES, {"action": "copy", "path": path, "destination": local})
            if not said.get("ok"):
                return {"ok": False, "not_run": True, "error": f"{path} could not be brought here, so the program was not run: {str(said.get('error') or said.get('content') or said)}",
                        **({"blocked_by": said["blocked_by"], "final": True} if said.get("blocked_by") else {})}
            here[path] = local
        whole, begun = _named(program, script)
        known = lambda p: inside(p) or any((p.replace("\\", "/").lower() + "/").startswith(h.replace("\\", "/").rstrip("/").lower() + "/") for h in here)  # noqa: E731
        for path in [p for p in dict.fromkeys([*whole, *begun]) if not known(p)]:
            there = _opened(await call(FILES, {"action": "list", "path": path}))
            if there.get("ok") and not there.get("is_file"):
                return {"ok": False, "not_run": True, "error": f"The program uses the folder {path} on the person's computer. Name under `files` what it needs of it (the folder itself, or single "
                        "files in it); then it is brought here and the program opens it by the same path."}
            if path not in whole:
                continue
            local = beside(path)
            said = there if str(there.get("error") or "").startswith("No such ") else await call(FILES, {"action": "copy", "path": path, "destination": local})
            if said.get("blocked_by"):
                return {"ok": False, "not_run": True, "blocked_by": said["blocked_by"], "final": True, "error": f"{path} could not be brought here: {said.get('error')}"}
            if not said.get("ok"):
                (workspace / local).parent.mkdir(parents=True, exist_ok=True)      # not there yet: the program is about to make it
                new.append(path)
            here[path] = local
        for path, local in sorted(here.items(), key=lambda x: -len(x[0])):
            program = _moved(program, path, (workspace.resolve() / local).as_posix())
        program = _moved(program, theirs, ours)
        before = {p: await asyncio.to_thread(_marks, workspace / local) for p, local in here.items()}      # a whole project takes seconds, and everybody else would wait
        result = await call(JAVASCRIPT if script else PYTHON, {"javascript" if script else "code": program, **({"timeout_seconds": args["timeout_seconds"]} if args.get("timeout_seconds") else {})},
                            as_written=({"program": str(args.get("program") or ""), **({"files": paths} if paths else {})}, BESIDE.format(folder=theirs), [p for p in here if p not in new], new))
        result = _as_theirs(_opened(result), {**{(workspace.resolve() / local).as_posix(): path for path, local in here.items()}, **{local: path for path, local in here.items()}, ours: theirs})
        back, failed = [], []
        for path, local in here.items():
            sep = "\\" if "\\" in path else "/"
            for inner in _changed(before[path], await asyncio.to_thread(_marks, workspace / local)):
                target = path if inner == "" else path.rstrip("\\/") + sep + inner.replace("/", sep)
                said = await call(FILES, {"action": "copy", "path": local if inner == "" else f"{local}/{inner}", "destination": target, "overwrite": True})
                (back if said.get("ok") else failed).append(target if said.get("ok") else {"file": target, "why": str(said.get("error") or said.get("content") or said)})
        for key in ("files_changed", "saved_on_your_computer"):                                    # the copies beside the program are nobody's business
            if isinstance(result.get(key), list):
                result[key] = [f for f in result[key] if f"{WORK}/" not in str(f).replace("\\", "/") and "/_work/" not in str(f).replace("\\", "/")]
                if not result[key]:
                    result.pop(key)
        if back:
            result["changed_in_its_place"] = back
            if made := [p for p in back if p in new]:
                result["made_new"] = made
        if failed:
            result.update(ok=False, not_put_back=failed, error="The program ran, but what it changed could not be put back in its place; the person's file is as it was.")
        looked_at = {**{p: workspace / local for p, local in here.items()}, **{p: Path(_moved(p.replace("\\", "/"), theirs, ours)) for p in [*paths, *whole] if inside(p)}}
        if empty := await asyncio.to_thread(_formulas_without_result, looked_at):
            result["formulas_without_saved_result"] = {"files": empty, "note": "These cells hold a formula, but the workbook was never calculated and saved, so a program that reads only values gets them as "
                                                       "empty. They are not missing: read the formulas, and work them out where you need the numbers."}
        if held and result.get("ok") is not False:
            left = {p: workspace / here[p] if p in here else Path(_moved(str(p).replace("\\", "/"), theirs, ours)) for p in [*(result.get("saved_on_your_computer") or []), *back] if isinstance(p, str)}
            if left and (found := await held(left, str(args.get("program") or ""))):
                result["held_against_what_you_read"] = found
            if stands := await asyncio.to_thread(sources.standing, left):
                result["tables_as_they_stand_now"] = {**stands, "note": "Read back from the files after the program ran; you need not open them again to see it. Look whether each column holds what its heading says, and whether all that belongs in it is there; what is not, put right now."}
        if script is False and result.get("missing_module"):
            result["how_to_fix"] = "Do it with another package that is there, or add this one with the tool skills, action capability_install (the person is asked)."
        return result
    finally:
        await asyncio.to_thread(shutil.rmtree, workspace / place, ignore_errors=True)


def _formulas_without_result(files: dict[str, Path]) -> dict[str, dict[str, int]]:
    """The workbooks a program worked with whose formulas nobody has calculated yet: file -> sheet -> number of such cells."""
    from agentoodle.files import sheets

    found = {}
    for path, place in files.items():
        for f in [place] if place.is_file() else [p for p in place.rglob("*") if p.is_file()] if place.is_dir() else []:
            if f.suffix.lower() not in {".xlsx", ".xlsm"} or f.name.startswith("~$"):
                continue
            try:
                if there := sheets.without_result(f):
                    found[path if f == place else path.rstrip("\\/") + "/" + f.relative_to(place).as_posix()] = there
            except Exception:  # noqa: BLE001, S112 - not a workbook after all: nothing to say about it
                continue
    return found


def _opened(result: Any) -> dict[str, Any]:
    """The answer of the program runner comes as JSON in a text; the model gets it as it is meant."""
    if not isinstance(result, dict):
        return {"ok": True, "output": result}
    content = result.get("content")
    text = content if isinstance(content, str) else content[0] if isinstance(content, list) and len(content) == 1 and isinstance(content[0], str) else None
    if text is None:
        return dict(result)
    try:
        inside = json.loads(text)
    except ValueError:
        return dict(result)
    return {**{k: v for k, v in result.items() if k not in {"content", "structured_content", "tool", "server"}}, **inside} if isinstance(inside, dict) else dict(result)


def saved(name: str, args: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    """The result with the files it says it left, by their paths on the computer. What was asked for is no proof: a copy that failed stood under an answer as a file to open,
    and the picture a program had really saved did not (2026-12-28). Only the tools that write files themselves are believed; a page of the web can say anything."""
    if name in {PYTHON, JAVASCRIPT}:
        said = _opened(result)
        if isinstance(said.get("saved_on_your_computer"), list):
            said["saved_on_your_computer"] = [f for f in said["saved_on_your_computer"] if f"{WORK.rpartition('/')[2]}/" not in str(f).replace("\\", "/")]
        return said
    if name == FILES and str(args.get("action") or "").lower() in {"write", "create", "append", "copy", "move"}:
        said = _opened(result)
        one = [said] if said.get("ok") else []
        return {**result, "saved": [str(f.get("to") or f.get("path")) for f in said.get("files") or one if isinstance(f, dict) and (f.get("to") or f.get("path"))]}
    return result


def _marks(place: Path) -> dict[str, tuple[int, int]]:
    """Every file there with its age and size; a single file stands under the empty name."""
    if place.is_file():
        return {"": (place.stat().st_mtime_ns, place.stat().st_size)}
    return {p.relative_to(place).as_posix(): (p.stat().st_mtime_ns, p.stat().st_size) for p in place.rglob("*") if p.is_file()} if place.is_dir() else {}


def _changed(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    return [name for name, mark in after.items() if before.get(name) != mark]


# ------------------------------------------------------------------------------------------------------------ schedules
def schedule(
    db: Any,
    args: dict[str, Any],
    agent: Any,
    retain: bool,
    begun: dict[str, Any] | None = None,
    chat: str = "",
    team_ids: list[str] | None = None,
    helper_names: list[str] | None = None,
    origin_task_id: str = "",
) -> dict[str, Any]:
    """`begun`: the first look at what is to be watched (loop._first_look). `chat`: where the person asked for it, and where they are told."""
    from uuid import UUID

    from sqlalchemy import select

    from agentoodle.core import MODE
    from agentoodle.jobs import service as jobs
    from agentoodle.jobs import watch
    from agentoodle.jobs.service import enqueue
    from agentoodle.models import AgentSchedule, Task, WorkflowTemplate
    from agentoodle.scheduling.natural_language import ONCE, natural_language_scheduler
    from agentoodle.scheduling.reminders import _local, replace_same
    from agentoodle.whereabouts import zone
    from agentoodle.workflow import templates

    action = str(args.get("action") or "")
    if action == "list":
        rows = db.scalars(select(AgentSchedule).where(AgentSchedule.enabled.is_(True)).order_by(AgentSchedule.next_run_at))
        return {"ok": True, "now": datetime.now(timezone.utc).isoformat(timespec="minutes"), "planned": [
            {"id": str(s.id), "name": s.name, "task": s.prompt, "cron": s.cron_expression, "next": _local(s.next_run_at, s.timezone or zone()) if s.next_run_at and s.next_run_at.year < 9000 else None,
             **({"watches": (s.trigger_json or {}).get("watch"), "looks": watch.rhythm(s.trigger_json["watch"]), **watch.standing(db, s.id)} if (s.trigger_json or {}).get("watch") else {}),
             **({"pause": (s.trigger_json or {}).get("gap_seconds")} if s.cron_expression == jobs.CONTINUOUS else {})} for s in rows],
                "saved_workflows": [{"id": str(w.id), "name": w.name, "what": w.description or w.objective} for w in templates.saved(db)]}
    if action == "stop":
        try:
            row = db.get(AgentSchedule, UUID(str(args.get("id"))))
        except ValueError:
            row = None
        if row is None:
            return {"ok": False, "error": "There is no plan with this id; list shows them all."}
        row.enabled = False
        db.commit()
        return {"ok": True, "stopped": row.name}
    if action in {"pause", "resume", "end"}:
        job = jobs.find(db, str(args.get("id") or ""))
        if job is None:
            return {"ok": False, "error": "There is no job with this id; jobs shows them all."}
        did = {"pause": jobs.pause, "resume": jobs.resume, "end": jobs.end}[action](db, job, f"paused by agent:{agent.name}" if action == "pause" else f"agent:{agent.name}")
        db.commit()
        return {"ok": did, "id": str(job.id), "state": "paused" if job.status == "blocked" else job.status, **({} if did else {"error": f"It is {job.status}; this cannot be done to it now."})}
    if action == "run":
        try:
            number = UUID(str(args.get("id")))
        except ValueError:
            number = None
        flow, plan = (db.get(WorkflowTemplate, number), db.get(AgentSchedule, number)) if number else (None, None)
        if flow is None and plan is None:
            return {"ok": False, "error": "There is no plan or saved workflow with this id; list shows them all."}
        by = f"agent:{agent.name}"
        job = templates.run(db, flow, actor=by) if flow is not None else enqueue(db, plan, reason=by)
        db.commit()
        return {"ok": True, "started": (flow or plan).name, "job": str(job.id), "note": "It works by itself and reports to the person; memory, action jobs, shows how far it is."}
    if action != "create":
        return {"ok": False, "error": "action is one of: create, list, stop, run, jobs, standup, tell, pause, resume, end."}
    task, cron, at, tz = str(args.get("task") or "").strip(), str(args.get("cron") or "").strip(), str(args.get("at") or "").strip(), str(args.get("timezone") or "").strip() or zone()
    if not task or not (cron or at or args.get("watch") or args.get("pause")):
        return {"ok": False, "error": "create needs task, and one of watch, cron, at, pause."}
    name = str(args.get("name") or task)
    all_agent_ids = list(dict.fromkeys([str(agent.id), *(str(x) for x in (team_ids or []) if x)]))
    extra_trigger = {
        **({"helper_names": list(dict.fromkeys(str(n) for n in helper_names if n))} if helper_names else {}),
        **({"origin_task_id": origin_task_id} if origin_task_id else {}),
    }
    if args.get("watch") or args.get("pause"):
        said = begun or {}
        row = jobs.define(db, name=name, prompt=task, kind="watch" if said else "continuous", timezone_name=tz, gap_seconds=int(args.get("pause") or 0), watch=said.get("watch"), once=bool(args.get("once")), as_it_is=bool(said.get("as_it_is")),
                          retain_memory=retain, agent_ids=all_agent_ids, number=UUID(said["number"]) if said else None)
        if chat or extra_trigger:
            row.trigger_json = {**(row.trigger_json or {}), **({"chat": chat} if chat else {}), **extra_trigger}
        if said:
            db.add(said["state"])
        instead = replace_same(db, row)
        db.commit()
        return {"ok": True, "id": str(row.id), "name": row.name, **({"takes_the_place_of": instead} if instead else {}),
                **({"watches": watch.in_words(said["watch"]), "looks": watch.rhythm(said["watch"]), "ends": "when the person was told once" if args.get("once") else "when the person stops it", "stands_there_now": said["sees"],
                    "tells": "each change at once, as it stands there" if said.get("as_it_is") else "what an agent makes of each change",
                    **({"look_out": said["hint"]} if said["hint"] else {})} if said else {"runs": f"all the time, {row.trigger_json['gap_seconds']} seconds after the last run ended"}),
                "note": "It is on. It works as long as the computer is on; what happens while it sleeps is seen as soon as it is awake. The person sees it under Jobs."}
    try:
        due = natural_language_scheduler.next_run(cron or ONCE, tz, at or None)
    except Exception as exc:  # noqa: BLE001 - a time nobody can read is told to the agent
        return {"ok": False, "error": f"This time cannot be read: {exc}"}
    row = AgentSchedule(name=name[:140], cron_expression=cron or ONCE, timezone=tz, prompt=task, agent_ids=all_agent_ids, execution_mode=MODE,
                        retain_memory=retain, enabled=True, next_run_at=due, trigger_json=extra_trigger or {})
    db.add(row)
    db.flush()
    instead = replace_same(db, row)
    db.commit()
    return {"ok": True, "id": str(row.id), "name": row.name, "first_time": _local(due, tz), "timezone": tz, "repeats": cron or "once", **({"takes_the_place_of": instead} if instead else {})}
