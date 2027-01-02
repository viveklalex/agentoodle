"""The platform as a tool of its own agents, and of others over MCP: open one of its pages for the person, show what a job brought, look something up, change something (owner, 2027-01-01).

Nothing is written down here of what the platform can do: it is read from the description the API gives of itself, so what is added there can be used at once. What decides over safety stays with the person and
is not reachable from here: approvals, access, the guard, the vault, keys, sign-in, the rules for risk. What deletes waits for their yes."""
from __future__ import annotations

import json
import re
import time
from typing import Any
from uuid import uuid4

PAGES = {"dashboard": "Overview: the workspace at a glance, the first page", "home": "the chat", "rooms": "rooms where the agents write to each other and decide, and the person reads along and writes", "calendar": "meetings that are planned and were held, jobs and reminders by day and hour", "agents": "agents, and the meetings with them (begin one: find)", "lineage": "who worked with whom on what", "jobs": "all jobs: under way, waiting, done", "schedules": "plans, reminders", "activity": "what the platform does by itself",
         "boards": "dashboards and small apps", "together": "messages, what is next, briefings, diary", "knowledge": "sources", "memory": "what is remembered", "tools": "plugins and tools", "models": "models", "versions": "versions of the platform",
         "approvals": "what waits for the person's yes, and who may do what", "overseer": "safety, decisions, sensors", "overseer-live": "live events", "overview": "Metrics: numbers of the platform", "profile": "who the person is, voices, the Overseer's name"}
SPEC = {"type": "function", "function": {
    "name": "platform",
    "description": ("Agentoodle itself, as the person sees it: use it when they want to see, find or change something in it. action:\n"
                    f"- open: shows them a page at once (`page`: {', '.join(PAGES)}), or with `job` (its number) what a job does or brought.\n"
                    "- find: what can be looked up or changed here; `what` in your own words. It tells the operations with what each needs.\n"
                    "- do: carries one of them out (`operation` as find wrote it, `arguments` with what stands in its path, its query and its body together).\n"
                    "The calendar is here: a meeting with their agents (set up a meeting, a standup at ten) is planned, moved, cancelled and begun with find and do, with a title and a short agenda; a reminder is no meeting. Does your work come to something serious that the person has to talk over or decide with you, you may ask them to a meeting yourself (find: invite the person); what one message settles is written, not met about. Work that is to run at a time is a schedule.\n"
                    "Rooms are here too, where agents tell each other what the others need, ask, decide, and the person reads along (find: rooms, write in a room). "
                    "A job somebody else leads is changed through its leader (find: talk to the leader). What you show is on their screen: say in a sentence what it is, and do not read it out."),
    "parameters": {"type": "object", "properties": {"action": {"type": "string", "enum": ["open", "find", "do"]}, "page": {"type": "string", "enum": list(PAGES)}, "job": {"type": "string"}, "what": {"type": "string"},
                                                    "operation": {"type": "string"}, "arguments": {"type": "object"}}, "required": ["action"]}}}
# Reading and changing belongs to what these parts of the platform do. Whatever is not named here is not reachable.
OPEN_PARTS = {"system", "agents", "tasks", "receipts", "versions", "prompt planning", "jobs", "activity and audit", "schedules", "AI Board data sources", "Agentoodle Chat", "lineage dashboard", "global lineage", "AI Boards / dynamic apps",
              "operations", "executions", "workflows", "knowledge", "deliveries", "profile", "notifications", "activities", "together", "voice", "leaders", "meetings", "rooms", "calendar", "evomind memory",
              "tools", "plugins", "integrations", "cognition", "web-search"}
# What works on how the platform itself is built and connected is in reach too, but each change waits for the person. Sending, signing in, access, keys, models and what stands in mails and chats (each agent has its own right to those) are not: for those there are ways with their own guard.
BUILT = re.compile(r"/api/v1/(tools|plugins|skills|custom-tools|integrations|cognition|web-search)\b")
NEVER = re.compile(r"/(live|progress|stream|upload|permissions|position|use|grant|revoke|keep-team|ticket|start)\b|/voice/(talk|spoken)|^POST /api/v1/chat$|^POST /api/v1/tasks/\{task_id\}/run|/profile/memory|/(send|execute|connect|install|import|custom|autonomy|fs|providers|restore|access|owner-channel|hand|items|extract|graph|lineage|history|recall|context|entities)\b|^POST /api/v1/custom-tools|^PUT /api/v1/web-search|/meetings/\{number\}/(next|join|words|say|away)")
_kept: tuple[float, dict[str, dict[str, Any]]] = (0.0, {})


async def _request(method: str, path: str, query: dict[str, Any] | None = None, body: Any = None) -> tuple[int, Any]:
    import os

    import httpx

    from agentoodle.config import get_settings
    from agentoodle.overseer.hands import PLACES

    key, wrong = get_settings().api_key, None
    for base in ([os.environ["AGENTOODLE_URL"]] if os.environ.get("AGENTOODLE_URL") else PLACES):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=5)) as client:
                got = await client.request(method, base.rstrip("/") + path, params=query or None, json=body, headers={"X-API-Key": key} if key else {})
        except httpx.ConnectError as exc:
            wrong = exc
            continue
        try:
            return got.status_code, got.json() if got.content else None
        except ValueError:
            return got.status_code, got.text
    raise RuntimeError(f"the platform cannot be reached ({type(wrong).__name__})")


def _whole(schema: Any, parts: dict[str, Any], deep: int = 0) -> Any:
    """A description with what it only points to put in."""
    if isinstance(schema, dict):
        if (ref := schema.get("$ref")) and deep < 6:
            return _whole(parts.get(ref.rpartition("/")[2]) or {}, parts, deep + 1)
        return {k: _whole(v, parts, deep) for k, v in schema.items() if k not in ("title", "examples")}
    return [_whole(v, parts, deep) for v in schema] if isinstance(schema, list) else schema


def read(api: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every operation an agent may use, by "METHOD /path"."""
    parts, out = (api.get("components") or {}).get("schemas") or {}, {}
    for path, methods in (api.get("paths") or {}).items():
        for method, d in methods.items():
            name = f"{method.upper()} {path}"
            if not OPEN_PARTS & set(d.get("tags") or []) or NEVER.search(name):
                continue
            body = next(iter(((d.get("requestBody") or {}).get("content") or {"": {}}).items()))
            if body[0] and body[0] != "application/json":
                continue
            out[name] = {"name": name, "description": " ".join(str(d.get("description") or d.get("summary") or "").split()), "in_path": [p["name"] for p in d.get("parameters") or [] if p.get("in") == "path"],
                         "in_query": {p["name"]: _whole(p.get("schema") or {}, parts) for p in d.get("parameters") or [] if p.get("in") == "query"}, "body": _whole(body[1].get("schema") or {}, parts) if body[0] else {}}
    return out


async def operations() -> dict[str, dict[str, Any]]:
    global _kept
    if not _kept[1] or time.monotonic() - _kept[0] > 300:
        status, api = await _request("GET", "/openapi.json")
        if status != 200:
            raise RuntimeError(f"the platform did not say what it can do (error {status})")
        _kept = (time.monotonic(), read(api))
    return _kept[1]


async def find(what: str, most: int = 12) -> list[dict[str, Any]]:
    import asyncio

    from agentoodle.tools import semantic

    there = await operations()
    near = await asyncio.to_thread(semantic.rank, what, [{"name": o["name"], "description": o["description"]} for o in there.values()], True)
    if not any(n for _, n in near):                            # nobody can compare meanings: by the words
        words = set(re.findall(r"[a-z]{3,}", what.lower()))
        near = sorted(((i, float(len(words & set(re.findall(r"[a-z]{3,}", f"{i['name']} {i['description']}".lower()))))) for i, _ in near), key=lambda p: -p[1])
    return [{k: v for k, v in there[i["name"]].items() if v} for i, _ in near[:most]]


def _as_is(operation: str, there: dict[str, dict[str, Any]]) -> str:
    said = " ".join(str(operation or "").split())
    return said if said in there else next((n for n in there if n.lower() == said.lower() or n.split(" ")[1] == said), "")


async def do(operation: str, arguments: dict[str, Any] | None, me: str = "") -> dict[str, Any]:
    """`me`: the agent that acts, where the operation has to know it."""
    there, given = await operations(), dict(arguments or {})
    name = _as_is(operation, there)
    if not name:
        return {"ok": False, "error": f"There is no operation {operation} for you. Look with action find; what decides over safety, access and keys is only for the person."}
    o, (method, path) = there[name], name.split(" ", 1)
    if missing := [p for p in o["in_path"] if given.get(p) in (None, "")]:
        return {"ok": False, "error": f"{name} needs {', '.join(missing)}."}
    for p in o["in_path"]:
        if not re.fullmatch(r"[\w .:@-]+", str(given[p])) or ".." in str(given[p]):
            return {"ok": False, "error": f"{p} is a number or a name, without signs of a path."}
        path = path.replace("{" + p + "}", str(given.pop(p)))
    inner = given.pop("body", None)
    if path.startswith("/api/v1/rooms"):                     # nobody writes there in the name of another, and a room shows itself only to who is in it
        if re.search(r"/(seen|answer)$", path):
            return {"ok": False, "error": "Only the person does this themself, on the page Rooms."}
        given["by"] = me or "Overseer"
        inner = {k: v for k, v in inner.items() if k != "by"} if isinstance(inner, dict) else inner
    query = {k: given.pop(k) for k in list(given) if k in o["in_query"]}
    status, said = await _request(method, path, query, {**given, **(inner if isinstance(inner, dict) else {})} if o["body"] else None)
    return {"ok": status < 400, **({"result": said} if status < 400 else {"error": said.get("detail") if isinstance(said, dict) and said.get("detail") else said or f"error {status}"})}


def deletes(operation: str) -> bool:
    """What cannot be taken back by the same way, or changes how the platform is built, waits for the person."""
    said = str(operation or "").strip()
    return said.upper().startswith("DELETE") or not said.upper().startswith("GET") and bool(BUILT.search(said))


def address(page: str = "", job: str = "") -> str:
    if job:
        return f"#/jobs?open=run:{job}"
    return f"#/{page if page in PAGES else 'home'}"


async def show(page: str = "", job: str = "") -> dict[str, Any]:
    """On the page the person has open; when none is, the window is opened on their computer."""
    import asyncio

    where = address(page, str(job or "").strip())
    number = uuid4().hex[:12]
    await _request("POST", "/api/v1/voice/show", None, {"open": where, "id": number})
    for _ in range(8):
        await asyncio.sleep(0.25)
        status, said = await _request("GET", f"/api/v1/voice/shown/{number}")
        if status == 200 and said.get("shown"):
            return {"ok": True, "shown": where}
    status, said = await _request("POST", "/api/v1/voice/window", None, {"open": where})
    return {"ok": True, "shown": where, "note": "No page of Agentoodle was open, so it was opened in their browser."} if status < 400 else {"ok": False, "error": f"No page of Agentoodle is open, and it could not be opened: {json.dumps(said)[:300]}"}


async def run(arguments: dict[str, Any], me: str = "") -> dict[str, Any]:
    action = str(arguments.get("action") or "")
    if action == "open":
        return await show(str(arguments.get("page") or ""), str(arguments.get("job") or ""))
    if action == "find":
        return {"ok": True, "operations": await find(str(arguments.get("what") or ""))}
    if action == "do":
        return await do(str(arguments.get("operation") or ""), arguments.get("arguments"), me)
    return {"ok": False, "error": "action is open, find or do."}
