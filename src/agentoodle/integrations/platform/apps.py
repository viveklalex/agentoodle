"""Apps connected by signing in: their tools for agents, and a gentle copy of what is new into the app's own memory.

The copy is the same for every app and knows none of them. The app lists its tools and says which only read. The decision model picks
the one that lists the newest entries, code tries it, and the model then says which field is the title, the sender, the time (it sees
the names of the fields, never what is in them). That is kept with the connection and used from then on without a model.

Gentle: only a tool that the app itself calls read-only is used, one page each time, every 15 minutes, never the past; when the app says
"too much" or fails, the pause doubles up to six hours. The copy stays on this computer: turning it into knowledge sends the text to the
configured model; "Pause" stops both. What is new is looked at by the Overseer (overseer/watch.py), which
tells the owner what matters.
"""
from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from email.utils import parsedate_to_datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentoodle.integrations import signin
from agentoodle.integrations.mcp_bridge import mcp_bridge
from agentoodle.integrations.platform import service
from agentoodle.evomind.storage import EvoNamespace
from agentoodle.evomind.work import ensure_namespace
from agentoodle.models import Agent, IntegrationConnection, IntegrationCredential, IntegrationItem, IntegrationSyncState, PluginInstall
from agentoodle.services.agents import main_agent
from agentoodle.services.audit import record_audit
from agentoodle.timeutil import now

EVERY = 900                 # seconds between two looks
PAGE = 25                   # entries asked for at once
PAGES = 5                   # of what changed since the last look
LONGEST_PAUSE = 6 * 3600
KEPT_TEXT = 4000
OWNER = "owner (signed in)"


def is_app(conn: IntegrationConnection) -> bool:
    """An app with tools of its own, connected by signing in or with a key of the owner. Not the Telegram bot, which has its own code."""
    return bool((conn.config or {}).get("url") or (conn.config or {}).get("plugin"))


# ------------------------------------------------------------------------------------------------ connecting
async def connected(db: Session, app: dict[str, Any], secret: dict[str, Any], who: dict[str, str], *, again: UUID | None = None) -> IntegrationConnection:
    """The person signed in and allowed access: keep the sign-in, switch the app's tools on, and let the main agent read."""
    conn = db.get(IntegrationConnection, again) if again else None
    if conn is None:                                    # the same account of the same app is not connected twice
        same = [c for c in db.scalars(select(IntegrationConnection).where(IntegrationConnection.provider == app["id"], IntegrationConnection.status != "disconnected"))
                if who.get("email") and (c.account or {}).get("email") == who["email"]]
        conn = same[0] if same else None
    new = conn is None
    if new:
        namespace = service.next_namespace(db, app["name"])
        conn = IntegrationConnection(provider=app["id"], name=app["title"], namespace=namespace, account=who, mode="sync", sync_interval_seconds=EVERY,
                                     status="connected", created_by=OWNER, config={"url": app["url"], "scopes": app.get("scopes") or []})
        db.add(conn)
        db.flush()
        db.add(IntegrationSyncState(connection_id=conn.id))
        ensure_namespace(db, namespace, kind="integration", connection_id=conn.id, description=f"{app['title']}: what is new there, copied to this computer")
        db.add(PluginInstall(name=namespace, title=app["title"], description=app.get("description") or "", source="signin", catalog_id=app["id"],
                             config={"transport": "http", "url": app["url"], "auth": {"type": "signin", "connection": str(conn.id)}}))
    row = db.scalar(select(IntegrationCredential).where(IntegrationCredential.connection_id == conn.id)) or IntegrationCredential(connection_id=conn.id, secret_enc="")
    signin.store(row, secret)
    db.add(row)
    conn.status, conn.last_error = "connected", None
    if who:
        conn.account = {**(conn.account or {}), **who}
    service.log_activity(db, conn, "connect", app["title"], actor_type="user", actor=OWNER,
                         message=f"You connected {app['title']} by signing in" if new else f"You signed in to {app['title']} again")
    record_audit(db, "integration.connected", "integration_connection", str(conn.id), {"provider": app["id"], "namespace": conn.namespace, "by": "sign-in"},
                 actor_type="user", actor_id=OWNER)
    db.commit()
    await mcp_bridge.sync_installed()
    if not new:
        try:
            await mcp_bridge.resume_server(conn.namespace)
        except Exception as exc:  # noqa: BLE001 - shown on the page; tried again by itself
            conn.last_error = str(exc)[:300]
    main = main_agent(db)
    if main:
        service.grant(db, conn, main, "read", OWNER)     # what sends or changes something is asked for when a job needs it
    db.commit()
    from agentoodle.tools.gateway import tool_gateway

    tool_gateway.refresh_custom_tools(db)
    return conn


def app_tools(conn: IntegrationConnection, reading: bool | None = None) -> list[str]:
    """The app's own tools; `reading`: only those that read, or only those that change something."""
    return sorted(n for n, item in mcp_bridge.external_tools.items() if item.get("server") == conn.namespace and reading in (None, bool((item.get("hints") or {}).get("reads"))))


def only_read(db: Session, tool: str) -> str:
    """Why this call may not happen: the owner connected the app for reading only. "" when it may."""
    item = mcp_bridge.external_tools.get(tool)
    if not item or not (item.get("hints") or {}).get("account") or item["hints"].get("reads"):
        return ""
    conn = db.scalar(select(IntegrationConnection).where(IntegrationConnection.namespace == item.get("server")).execution_options(populate_existing=True))
    return f"The owner connected {conn.name} for reading only." if conn is not None and (conn.config or {}).get("only_read") else ""


def overview(db: Session, newest: int = 5) -> str:
    """The connected apps as they are now, for whoever answers the owner: which account, what agents may do there, what came in last."""
    lines = []
    for conn in db.scalars(select(IntegrationConnection).order_by(IntegrationConnection.created_at)):
        who = (conn.account or {}).get("email") or (conn.account or {}).get("username") or ""
        config, items = conn.config or {}, select(IntegrationItem).where(IntegrationItem.connection_id == conn.id)
        may = ("agents may only read" if config.get("only_read") else "agents may read; what sends or deletes something needs the owner's approval") if is_app(conn) else ""
        said = [f"account {who}" if who else "", conn.status, may, f"{db.scalar(select(func.count()).select_from(items.subquery())) or 0} of its newest entries are copied here, the app itself has more",
                f"problem: {conn.last_error[:120]}" if conn.last_error else ""]
        lines.append(f"- {conn.name}: " + "; ".join(x for x in said if x))
        if newest and is_app(conn) and conn.status != "paused":
            for i in db.scalars(items.order_by(IntegrationItem.occurred_at.desc()).limit(newest)):
                lines.append(f"  - {i.occurred_at:%d %b %H:%M} UTC, {(i.author or '')[:80]}: {' '.join((i.text or '').split())[:120]}")
    return "\n".join(lines)


def adopt(db: Session) -> list[IntegrationConnection]:
    """Apps that were connected with a key of the owner (or installed by hand with one) are looked at like those with a sign-in: until 2026-12-23
    their tools were there for agents, and nothing of what came in was noticed, remembered or told."""
    new = []
    known = {c.namespace: c for c in db.scalars(select(IntegrationConnection))}
    for plugin in db.scalars(select(PluginInstall).where(PluginInstall.source != "signin", PluginInstall.secret_env.is_not(None), PluginInstall.enabled.is_(True))):
        conn = known.get(plugin.name)
        if conn is not None and conn.status != "disconnected":
            continue
        config = {"plugin": plugin.name}
        if conn is None:
            conn = IntegrationConnection(provider=plugin.catalog_id or plugin.name, name=plugin.title or plugin.name, namespace=plugin.name, account={}, mode="sync",
                                         sync_interval_seconds=EVERY, status="connected", created_by="owner (with a key)", config=config)
            db.add(conn)
            db.flush()
            db.add(IntegrationSyncState(connection_id=conn.id))
            ensure_namespace(db, plugin.name, kind="integration", connection_id=conn.id, description=f"{conn.name}: what is new there, copied to this computer")
        else:
            conn.status, conn.last_error, conn.config, conn.mode = "connected", None, config, "sync"
        service.log_activity(db, conn, "connect", conn.name, actor_type="user", actor=OWNER, message=f"{conn.name} is looked at for what is new")
        new.append(conn)
    if new:
        db.commit()
    return new


async def disconnected(db: Session, conn: IntegrationConnection) -> bool:
    """Ends the access at the app itself, and takes the app's tools from every agent. True when the app confirmed it."""
    from agentoodle.plugins.service import revoke_tools

    told = False
    try:
        told = await signin.sign_out(signin.secret_of(db, conn.id)[1])
    except Exception:  # noqa: BLE001 - signed out already, or the key is unreadable: what is here is deleted all the same
        pass
    tools = set(app_tools(conn))
    for agent in db.scalars(select(Agent)):
        if mine := tools & set(agent.allowed_tools or []):
            revoke_tools(db, agent, sorted(mine))
    for plugin in db.scalars(select(PluginInstall).where(PluginInstall.name == conn.namespace)):
        db.delete(plugin)
    db.commit()
    await mcp_bridge.sync_installed()
    return told


# ------------------------------------------------------------------------------------------------ reading what an app answers
def entries(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The list of records in an answer, whatever it is called there: the longest list of objects on the way down."""
    data = result.get("structured_content")
    if isinstance(data, dict) and set(data) == {"result"} and isinstance(data["result"], str):
        data = None                                     # the text once more in a wrapper
    if not data:
        for text in result.get("content") or []:
            try:
                data = json.loads(text)
                break
            except (TypeError, ValueError):
                continue
    best: list[dict[str, Any]] = []
    level = [data]
    for _ in range(4):
        below: list[Any] = []
        for value in level:
            if isinstance(value, list):
                found = [v for v in value if isinstance(v, dict)]
                best = found if len(found) > len(best) else best
            elif isinstance(value, dict):
                below += value.values()
        if best:
            return best
        level = below
    return best


def fields(record: Any, path: str = "", depth: int = 0) -> dict[str, Any]:
    """Every value of a record by its path. Of a list inside (the mails of a conversation) the last one counts, which is the newest."""
    out: dict[str, Any] = {}
    if depth > 4:
        return out
    if isinstance(record, dict):
        for k, v in record.items():
            out.update(fields(v, f"{path}.{k}" if path else str(k), depth + 1))
    elif isinstance(record, list):
        if record and isinstance(record[-1], (dict, list)):
            out.update(fields(record[-1], f"{path}[]", depth + 1))
        elif record:
            out[path] = ", ".join(str(v) for v in record[:20])
    elif record not in (None, "", True, False):
        out[path] = record
    return out


def when(value: Any) -> datetime | None:
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"\d{10}(\d{3})?", str(value)):
            seconds = float(value)
            found = datetime.fromtimestamp(seconds / 1000 if seconds > 1e11 else seconds, tz=timezone.utc)
        else:
            text = str(value).strip()
            try:
                found = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                found = parsedate_to_datetime(text)
        return found if found.tzinfo else found.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _looks(values: list[Any]) -> str:
    """What kind of value a field holds, without showing it."""
    if values and all(when(v) and not isinstance(v, (int, float)) for v in values):
        return "a time"
    size = max(len(str(v)) for v in values)
    different = "different in each entry" if len({str(v) for v in values}) == len(values) and len(values) > 1 else "sometimes the same"
    return f"{'number' if all(isinstance(v, (int, float)) for v in values) else 'text'}, up to {size} characters, {different}"


# ------------------------------------------------------------------------------------------------ learning how an app is read
READS = 3                   # the way the choice below is made; a choice made in an older way is made again
KINDS = 4                   # lists of one app that are read: its mails, its events, its files
PLACES = 10                 # channels, lists or calendars looked into at one time; the next look takes the next ones
BACK, AHEAD = -7, 14        # days, where an app wants a stretch of time: what just came, and what is coming

# Which tool lists the content is not asked directly. Choosing one, the model took "list_drafts" for a mailbox; judging facts of several tools at
# once, it mixed them up, and a calendar was read by its list of calendars (2026-12-23). Saying first what ONE entry is, tool by tool, and then
# what kind of thing that is, was right for all 40 tools of eight apps, twice.
_ENTRY = """TOOL of an app only reads. "entry": in one to four words, what ONE entry of its answer is, for example: a mail, a label, a folder.
"many": true when it returns a list of them, false when it opens one whose id must be known."""
_THINGS = ("What a person finds in an app. Say for each what it is.", {
    "content": "what people open an app for: mails, messages, events, tasks, files, pages, issues, payments",
    "place": "a place that holds such content: a calendar, a task list, a channel, a conversation, a server, a shared drive, a workspace",
    "unfinished": "something not sent or finished yet: a draft, a template",
    "around": "anything else: a label, a member, a setting, a permission, a free time slot, a revision, a statistic"})
_SIZE = "TOOL of an app returns a list. For each of its number PARAMETERS say true when it sets how many entries come back at once, otherwise false."
_ORDER = "TOOL of an app returns a list. For each of its PARAMETERS say true when it only sets in which order the entries come, otherwise false."
_FIRST = 'TOOL is called to get the newest entries of an app first. "value": the value of "{param}" that does this, copied exactly, or "".'
_KINDS = """TOOL of an app must be given these PARAMETERS. For each parameter judge each fact, true or false:
- "looked_up": it names one thing inside the app by an id, key or address that only the app itself can tell
- "start": it is the date or time from which on entries are returned
- "end": it is the date or time up to which entries are returned"""
_NEEDS = """TOOL is called to get ALL newest entries of an app. It must be given these: {needs}. "arguments": a JSON object in text with exactly these, chosen so that nothing
is filtered out (an empty search text, an empty object, the owner's own account)."""
_TELLS = 'A tool of an app must be given "{param}": {about}\nLISTS are other tools of the same app. For each say true when the things it returns are those whose id "{param}" takes, otherwise false.'


def _takes(tool: str) -> tuple[dict[str, Any], list[str]]:
    shape = mcp_bridge.external_tools[tool]["schema"]["function"].get("parameters") or {}
    return shape.get("properties") or {}, shape.get("required") or []


def _flat(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _truths(names: list[str]) -> dict[str, Any]:
    return {"type": "object", "required": names, "properties": {n: {"type": "boolean"} for n in names}}


async def _asked(*a: Any, **k: Any) -> dict[str, Any]:
    from agentoodle.llm.judge import ask

    said = await ask(*a, **k)
    if said is None:
        raise RuntimeError("no model could be asked how this app is read")       # tried again later, never taken for "nothing to read"
    return said


async def _judged(conn: IntegrationConnection, client: Any) -> tuple[list[str], list[str]]:
    """(tools that list the content, tools that list the places it lies in); first those that can be called without knowing anything."""
    from agentoodle.llm.judge import which

    tools = app_tools(conn, reading=True)[:60]
    if not tools:
        return ([], [])
    batch_size = 15
    turn = asyncio.Semaphore(2)
    batch_prompt = (
        f"Each numbered TOOL of the app {conn.name} only reads. For each tool key, return:\n"
        '"entry": in one to four words, what ONE entry of its answer is (e.g. a task, a folder, a mail).\n'
        '"many": true when it returns a list of them, false when it opens one whose id must be known.\n'
        'Return a JSON object mapping every exact key ("0", "1", ...) to {"entry": ..., "many": ...}.'
    )

    async def classify_chunk(chunk: list[str]) -> list[tuple[str, dict[str, Any]]]:
        lines = "\n".join(f"{i}: {t.split('__')[-1]}: {_short(t)}" for i, t in enumerate(chunk))
        props = {
            str(i): {
                "type": "object",
                "required": ["entry", "many"],
                "properties": {"entry": {"type": "string"}, "many": {"type": "boolean"}},
            }
            for i in range(len(chunk))
        }
        schema = {"type": "object", "required": list(props.keys()), "properties": props}
        async with turn:
            raw = await _asked(batch_prompt, f"APP: {conn.name}\n{lines}", schema, client=client, max_tokens=55 * len(chunk) + 60)
        out: list[tuple[str, dict[str, Any]]] = []
        for i, t in enumerate(chunk):
            item = raw.get(str(i))
            if not isinstance(item, dict):
                item = await _asked(_ENTRY, f"APP: {conn.name}\nTOOL: {t.split('__')[-1]}: {_short(t)}", {
                    "type": "object", "required": ["entry", "many"],
                    "properties": {"entry": {"type": "string"}, "many": {"type": "boolean"}},
                }, client=client, max_tokens=60)
            out.append((t, item))
        return out

    chunks = [tools[i : i + batch_size] for i in range(0, len(tools), batch_size)]
    grouped = await asyncio.gather(*(classify_chunk(c) for c in chunks))
    entries = [pair for g in grouped for pair in g]
    said = [(t, e) for t, e in entries if e.get("many") is True and str(e.get("entry") or "").strip()]
    kinds = await which(*_THINGS, [str(e["entry"])[:60] for _, e in said], client=client) if said else []
    if None in kinds:
        raise RuntimeError("no model could be asked how this app is read")
    return tuple(sorted((t for (t, _), k in zip(said, kinds) if k == kind), key=lambda t: len(_takes(t)[1])) for kind in ("content", "place"))


async def _arguments(conn: IntegrationConnection, tool: str, places: list[str], client: Any, depth: int = 0) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    """What the tool must have, how many and in which order, and nothing else: a filter that a model thinks up ("is:unread") would hide entries.
    An id is never thought up either: it comes from another list of the app ("each"). None when it cannot be known."""
    (takes, needs), out, each = _takes(tool), {}, None
    tell = lambda k: f"- {k}: {takes[k].get('type') or ''} {' '.join(str(takes[k].get('description') or '').split())[:200]} {json.dumps(takes[k]['enum'])[:200] if takes[k].get('enum') else ''}"  # noqa: E731
    about = lambda names: f"TOOL: {tool.split('__')[-1]}: {_short(tool)}\nPARAMETERS:\n" + "\n".join(tell(k) for k in names)  # noqa: E731
    needs = [k for k in needs if k in takes]
    single = [k for k in needs if takes[k].get("type") in {None, "string", "integer", "number"} and not takes[k].get("enum") and not takes[k].get("properties") and "$ref" not in takes[k]]
    kinds = await _asked(_KINDS, about(single), {"type": "object", "required": single, "properties": {k: _truths(["looked_up", "start", "end"]) for k in single}},
                         client=client, max_tokens=50 * len(single) + 40) if single else {}
    is_ = lambda k, fact: bool(isinstance(kinds.get(k), dict) and kinds[k].get(fact))  # noqa: E731
    for k in single:
        if is_(k, "looked_up"):
            if each or depth > 1 or (each := await _source(conn, tool, k, places, client, depth)) is None:
                return None
        elif is_(k, "start") or is_(k, "end"):
            out[k] = {"$day": BACK if is_(k, "start") else AHEAD}
    if free := [k for k in needs if k not in out and not (each and each["argument"] == k)]:
        said = await _asked(_NEEDS.format(needs=", ".join(free)), about(free), {"type": "object", "required": ["arguments"], "properties": {"arguments": {"type": "string"}}}, client=client, max_tokens=200)
        try:
            given = json.loads(said.get("arguments") or "{}")
        except ValueError:
            given = {}
        given = given if isinstance(given, dict) else {}
        for k in free:
            groups = takes[k].get("type") == "object" or "properties" in takes[k] or "$ref" in takes[k] or takes[k].get("type") is None and isinstance(given.get(k, {}), dict)
            if groups:
                out[k] = given[k] if isinstance(given.get(k), dict) else {}
            elif k in given:
                out[k] = given[k]
    if sizes := [k for k, v in takes.items() if v.get("type") in {"integer", "number"} and k not in out and not (each and each["argument"] == k)][:12]:
        said = await _asked(_SIZE, about(sizes), _truths(sizes), client=client, max_tokens=20 * len(sizes) + 30)
        out |= {k: max(1, min(PAGE, int(takes[k].get("maximum") or PAGE))) for k in sizes if said.get(k) is True}
    if orders := [k for k, v in takes.items() if v.get("enum") and k not in out]:
        said = await _asked(_ORDER, about(orders), _truths(orders), client=client, max_tokens=20 * len(orders) + 30)
        for k in [k for k in orders if said.get(k) is True][:1]:
            first = await _asked(_FIRST.format(param=k), about([k]), {"type": "object", "required": ["value"], "properties": {"value": {"type": "string", "enum": [*map(str, takes[k]["enum"]), ""]}}},
                                 client=client, max_tokens=40)
            if first.get("value") in takes[k]["enum"]:                              # only a value the tool itself names
                out[k] = first["value"]
    return out, each


async def _source(conn: IntegrationConnection, tool: str, param: str, places: list[str], client: Any, depth: int) -> dict[str, Any] | None:
    """The list of the app that tells the ids this parameter takes (the channels, for the messages of a channel)."""
    about = " ".join(str(_takes(tool)[0][param].get("description") or tool.split("__")[-1]).split())[:200]
    others = [t for t in places if t != tool][:12]
    if not others:
        return None
    names = [f"p{i}" for i in range(len(others))]
    said = await _asked(_TELLS.format(param=param, about=about), "LISTS:\n" + "\n".join(f"- {n}: {t.split('__')[-1]}: {_short(t)}" for n, t in zip(names, others)), _truths(names),
                        client=client, max_tokens=12 * len(names) + 30)
    for source in [t for n, t in zip(names, others) if said.get(n) is True][:3]:
        plan, found, _ = await _plan(conn, source, [t for t in others if t != source], client, depth + 1)
        if not found:
            continue
        seen = _seen(found)
        paths = [p for p, v in seen.items() if len({str(x) for x in v}) == len(v) and not all(when(x) and not str(x).isdigit() for x in v) and not any(re.match(r"https?://", str(x)) for x in v)]
        if paths:                                   # which field holds it is not thought out: the app takes the right one and refuses the others
            close = lambda p: -SequenceMatcher(None, _flat(p.split(".")[-1]), _flat(param)).ratio()  # noqa: E731
            return {"argument": param, "values": sorted(paths, key=close)[:6], "from": plan}
    return None


async def _plan(conn: IntegrationConnection, tool: str, places: list[str], client: Any, depth: int = 0) -> tuple[dict[str, Any] | None, list[dict[str, Any]], bool]:
    """(how this tool is called, what it returned, whether it answered at all). Tried, never only thought out."""
    import jsonschema

    shape = {k: v for k, v in (mcp_bridge.external_tools[tool]["schema"]["function"].get("parameters") or {}).items() if k != "$schema"}
    if (known := await _arguments(conn, tool, places, client, depth)) is None:
        return None, [], False
    (args, each), answered = known, None
    timed = any(isinstance(v, dict) and "$day" in v for v in args.values())
    tries = [{k: {**v, "as": as_} if isinstance(v, dict) and "$day" in v else v for k, v in args.items()} for as_ in (_TIMES if timed else [""])]
    if args and not timed and not each and not _takes(tool)[1]:
        tries.append({})
    nested = [k for k in args if k in _takes(tool)[1] and isinstance(args[k], dict) and "$day" not in args[k]]
    if nested:                                      # a group of filters: left empty first
        tries = [{**t, **{k: {} for k in nested}} for t in tries] + tries
    for one, value in [(t, v) for t in tries for v in (each["values"] if each else [""])]:
        plan = {"tool": tool, "arguments": one, **({"each": {"argument": each["argument"], "value": value, "from": each["from"]}} if each else {})}
        try:
            jsonschema.validate({**_due(one), **({each["argument"]: ""} if each else {})}, {**shape, "properties": {k: v for k, v in (shape.get("properties") or {}).items() if not each or k != each["argument"]}})
        except Exception:  # noqa: BLE001 - not what the tool takes
            continue
        answer = await gather(conn, plan)
        if answer["ok"] and answer["entries"]:
            return plan, answer["entries"], True
        if answer["ok"]:
            answered = answered or plan
    return answered, [], answered is not None


_MAP = """These are the fields of the entries that the tool "{tool}" of the app "{app}" returns. Say which field is which, copying the field's path exactly, or "" when there is none.
- "id": what tells one entry from another
- "title": subject, name or headline
- "text": the content or a preview of it
- "who": who wrote, sent or made it
- "time": when it was sent, made or changed, or when it takes place"""


def _seen(found: list[dict[str, Any]]) -> dict[str, list[Any]]:
    seen: dict[str, list[Any]] = {}
    for entry in found[:20]:
        for path, value in fields({k: v for k, v in entry.items() if k != "$place"}).items():
            seen.setdefault(path, []).append(value)
    return seen


def _mark(flat: dict[str, Any], which: dict[str, str]) -> str:
    """What an entry is known by in whatever list it stands. A short number is no mark: every list counts from 1."""
    ident = str(flat.get(which.get("id", ""), ""))
    return ident if len(ident) > 8 else "|".join(str(flat.get(which.get(k, ""), "")) for k in ("title", "text", "time"))


async def learn(conn: IntegrationConnection, client: Any = None) -> dict[str, Any]:
    """How the newest entries of this app are read: {"tool", "arguments", "fields", "each"?, "more"?: [the same for its other lists]}, or
    {"none": why, "again": when to look once more}."""
    (lists, places), empty = await _judged(conn, client), False
    ways: list[dict[str, Any]] = []
    known: set[str] = set()
    for tool in lists[:KINDS * 2]:
        if len(ways) == KINDS:
            break
        plan, found, answered = await _plan(conn, tool, places, client)
        empty = empty or (answered and not found)
        if not plan or not found:
            continue
        seen = _seen(found)
        paths = list(seen)[:60]
        listed = "\n".join(f"- {p}: {_looks(seen[p])}" for p in paths)
        which = await _asked(_MAP.format(tool=tool.split("__")[-1], app=conn.name), listed, {"type": "object", "required": ["id", "title", "text", "who", "time"], "properties": {
            k: {"type": "string", "enum": [*paths, ""]} for k in ("id", "title", "text", "who", "time")}}, client=client, max_tokens=200)
        which = {k: v for k, v in which.items() if v in seen}
        if which.get("time") and not all(when(v) for v in seen[which["time"]]):
            which.pop("time")
        if which.get("id") and len({str(v) for v in seen[which["id"]]}) < min(len(found), 20) and not plan.get("each"):
            which.pop("id")                         # it does not tell them apart
        for k in ("title", "text"):                 # an address or a time says nothing about an entry
            if which.get(k) and all(when(v) or re.match(r"https?://\S+$", str(v)) for v in seen[which[k]]):
                which.pop(k)
        if which.get("title") == which.get("text"):
            which.pop("title", None)
        if which.get("who") and all(when(v) for v in seen[which["who"]]):
            which.pop("who")
        if which.get("id") and not which.get("text") and len({str(v) for v in seen.get(which.get("title", ""), [])}) <= len(found[:20]) / 2:
            which["title"] = which["id"]            # "file, file, folder" names nothing; what tells them apart does
        said = {_mark(fields(e), which) for e in found}
        if (which.get("title") or which.get("text")) and len(said & known) * 2 < len(said):     # a second way to the same entries would bring everything twice
            ways.append({**plan, "fields": which})
            known |= said
    if ways:
        return {"way": READS, **ways[0], **({"more": ways[1:]} if ways[1:] else {})}
    if empty:                                       # an app that was opened today is empty, not unreadable
        return {"way": READS, "none": "There is nothing in this app yet. It is looked at again.", "again": (now() + timedelta(seconds=LONGEST_PAUSE)).isoformat()}
    return {"way": READS, "none": "This app has no list of newest entries that can be read, so agents read it directly when a job needs it.", "again": (now() + timedelta(days=7)).isoformat()}


def _short(tool: str) -> str:
    about = mcp_bridge.external_tools[tool]["schema"]["function"]
    needs = (about.get("parameters") or {}).get("required") or []
    takes = list((about.get("parameters") or {}).get("properties") or {})[:12]
    return f"{' '.join(str(about.get('description') or '').split())[:260]} | takes: {', '.join(takes) or 'nothing'} | must have: {', '.join(needs) or 'nothing'}"


async def _read(conn: IntegrationConnection, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    item = mcp_bridge.external_tools.get(tool)
    if not item or item.get("server") != conn.namespace or not (item.get("hints") or {}).get("reads"):
        return {"ok": False, "error": f"{tool} is not a reading tool of {conn.name}"}
    try:
        return await mcp_bridge.call(tool, args)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:300]}


_TIMES = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d")       # apps differ in how they want a time written; the one that worked is kept


def _due(args: dict[str, Any]) -> dict[str, Any]:
    """A kept time is a distance from today: a date written down once would be the same stretch of time forever."""
    return {k: (now() + timedelta(days=v["$day"])).strftime(v.get("as") or _TIMES[0]) if isinstance(v, dict) and "$day" in v else v for k, v in args.items()}


def _further(answer: dict[str, Any], tool: str) -> dict[str, Any]:
    """What the tool must be given for its next page: an answer names it like the parameter ("nextPageToken" for "pageToken")."""
    for text in [answer.get("structured_content"), *(answer.get("content") or [])]:
        try:
            data = json.loads(text) if isinstance(text, str) else text
        except ValueError:
            continue
        for k, v in (data.items() if isinstance(data, dict) else ()):
            for p in _takes(tool)[0]:
                if isinstance(v, (str, int)) and not isinstance(v, bool) and v and _flat(k).startswith("next") and _flat(k)[4:] == _flat(p).removeprefix("next"):
                    return {p: v}
    return {}


_SINCE = """The tool below lists entries of an app. Only what is new or was changed lately is wanted: everything since {day}, and nothing left out for any other reason.
- "param": the parameter that limits the list to a time like this, also a search text whose description names a way to say it. "" when there is none.
- "value": exactly what to give it for "since {day}", written the way its description says, with the date in it and no other condition."""


async def _since(conn: IntegrationConnection, plan: dict[str, Any], plain: list[dict[str, Any]], client: Any) -> dict[str, Any] | None:
    """How this list is asked for what changed since a day: {parameter: time}. {} when it cannot be asked, None when that could not be found out today.

    A list may be ordered by the beginning of a conversation: the reply that came today to a mail of last week stands far down, and nobody noticed it
    (2026-12-23). A model says how to ask; the plain list proves that it hides nothing: every entry there that is new enough must come this way too."""
    takes, needs = _takes(plan["tool"])
    able = [k for k, v in takes.items() if v.get("type") in {None, "string"} and not v.get("enum") and k not in needs and k not in (plan.get("arguments") or {})][:12]
    which, start = plan.get("fields") or {}, now() - timedelta(days=3)
    if not able or plan.get("each") or not which.get("id") or not which.get("time"):
        return {}
    mark = lambda found: {str(f[which["id"]]): when(f.get(which["time"])) for f in map(fields, found) if f.get(which["id"])}  # noqa: E731
    sure = {i for i, t in mark(plain).items() if t and t > start + timedelta(days=1)}
    if not sure:
        return None                                     # nothing lately to prove it with
    listed = "\n".join(f"- {k}: {' '.join(str(takes[k].get('description') or '').split())}" for k in able)
    said = await _asked(_SINCE.format(day=f"{start:%Y-%m-%d}"), f"TOOL: {plan['tool'].split('__')[-1]}: {_short(plan['tool'])}\nPARAMETERS:\n{listed}", {
        "type": "object", "required": ["param", "value"], "properties": {"param": {"type": "string", "enum": [*able, ""]}, "value": {"type": "string"}}}, client=client, max_tokens=120)
    param, value = said.get("param"), str(said.get("value") or "")
    if param not in able:
        return {} if param == "" else None
    how = next((f for f in (*_TIMES, "%Y/%m/%d", "%d/%m/%Y", "%m/%d/%Y", "%Y%m%d") if start.strftime(f) in value), None)
    how = how or next((f for f in ("%Y-%m-%dT00:00:00Z", "%Y-%m-%dT00:00:00") if start.strftime(f) in value), None)
    if not how:
        return {}
    way = {param: {"$day": -3, "as": value.replace("%", "%%").replace(start.strftime(how), how)}}
    got = await gather(conn, {**plan, "arguments": {**(plan.get("arguments") or {}), **way}}, pages=PAGES)
    came = mark(got["entries"])
    if not got["ok"] or sure - set(came) or any(t and t < start - timedelta(days=1) for t in came.values()):
        return {}                                       # it hides something, or was not understood
    return way


def _lately(plan: dict[str, Any], last: datetime | None) -> dict[str, Any]:
    """The same list, asked for what changed since the last look, however long this computer was off."""
    days = 2 + ((now() - _utc(last)).days if last else 1)
    return {**plan, "arguments": {**(plan.get("arguments") or {}), **{k: {**v, "$day": -days} for k, v in plan["since"].items()}}}


async def gather(conn: IntegrationConnection, plan: dict[str, Any], turn: int = 0, pages: int = 1) -> dict[str, Any]:
    """{"ok", "entries", "error"}. Where the content lies in channels or lists, these are looked into one after the other."""
    args, each = _due(plan.get("arguments") or {}), plan.get("each")
    if not each:
        answer = await _read(conn, plan["tool"], args)
        ok = bool(answer.get("ok")) and not _refused(answer)
        found = entries(answer) if ok else []
        while ok and found and pages > 1 and (more := _further(answer, plan["tool"])):
            pages, answer = pages - 1, await _read(conn, plan["tool"], {**args, **more})
            if not answer.get("ok") or _refused(answer) or not (part := entries(answer)):
                break
            found = found + part
        if ok:
            return {"ok": True, "entries": found, "error": ""}
        return {"ok": ok, "entries": entries(answer) if ok else [], "error": "" if ok else _refused(answer) or str(answer.get("error") or " ".join(str(c) for c in answer.get("content") or []) or "no answer")}
    where = await gather(conn, each["from"], turn // PLACES)
    if not where["ok"]:
        return where
    number = (_takes(plan["tool"])[0].get(each["argument"]) or {}).get("type") in {"integer", "number"} if plan["tool"] in mcp_bridge.external_tools else False
    values = list(dict.fromkeys(v if number else str(v) for v in (fields(e).get(each["value"]) for e in where["entries"]) if v not in (None, "")))
    first = (turn * PLACES) % len(values) if len(values) > PLACES else 0
    found, wrong, ok = [], "", not values
    for value in (values + values)[first:first + PLACES][:len(values)]:
        answer = await gather(conn, {"tool": plan["tool"], "arguments": {**args, each["argument"]: value}})
        ok, wrong = ok or answer["ok"], answer["error"] or wrong              # one channel that may not be read does not hide the others
        found += [{**e, "$place": str(value)} for e in answer["entries"][:PAGE]]
    return {"ok": ok, "entries": found, "error": "" if ok else wrong}


def _refused(answer: dict[str, Any]) -> str:
    """Some apps answer "all fine" and put the refusal into the text."""
    for text in [answer.get("structured_content"), *(answer.get("content") or [])]:
        try:
            data = json.loads(text) if isinstance(text, str) else text
            data = json.loads(data["result"]) if isinstance(data, dict) and set(data) == {"result"} and isinstance(data["result"], str) else data
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("ok") is False:
            return str(data.get("error") or data.get("status") or "refused")[:300]
    return ""


# ------------------------------------------------------------------------------------------------ the gentle copy
def keep(db: Session, conn: IntegrationConnection, found: list[dict[str, Any]], which: dict[str, str], most: int = 0) -> int:
    new = 0
    if which.get("time"):                               # an app that gives the oldest first is read from the end
        found = sorted(found, key=lambda e: (when(fields(e).get(which["time"])) or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    for entry in found[:most or PAGE * (PLACES if found and "$place" in found[0] else 2)]:
        place, flat = entry.get("$place"), fields({k: v for k, v in entry.items() if k != "$place"})
        title, text, who = (str(flat.get(which.get(k, ""), "") or "").strip() for k in ("title", "text", "who"))
        body = "\n".join(t for t in (title, text) if t)[:KEPT_TEXT]
        if not body:
            continue
        ident = str(flat.get(which.get("id", ""), "") or "") or sha256(json.dumps(entry, sort_keys=True, default=str).encode()).hexdigest()
        ident = f"{place}/{ident}" if place else ident  # numbers may start anew in every channel
        ident = ident if len(ident) <= 160 else sha256(ident.encode()).hexdigest()
        item = db.scalar(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id, IntegrationItem.external_id == ident))
        at, before = when(flat.get(which.get("time", ""))), _utc(item.occurred_at) if item is not None and item.occurred_at else None
        moved = bool(at and before and at != before and max(at, before) > now())        # what lies ahead was put at another time
        if item is not None and item.text == body and not moved:
            continue
        if item is not None:
            item.created_at = now()                     # a conversation that goes on is new again for whoever reads what is new
        if item is None:
            item = IntegrationItem(connection_id=conn.id, namespace=conn.namespace, external_id=ident, item_type="entry", container_id=conn.namespace, container_name=conn.name)
            db.add(item)
            new += 1
        item.author, item.text, item.extracted_at = who[:240] or None, body, None
        own = str((conn.account or {}).get("email") or "").lower()
        item.direction = "out" if own and own in who.lower() else "in"      # what the owner sent is no news to them
        item.occurred_at, item.raw = at or item.occurred_at, {**{k: v for k, v in (item.raw or {}).items() if k != "judged"}, **({"was": before.isoformat()} if moved else {})}      # what goes on is read anew
        db.flush()
    return new


def _utc(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


async def sync(db: Session, conn: IntegrationConnection, *, actor_type: str = "worker", actor: str | None = None, agent_id: UUID | None = None,
               task_id: UUID | None = None, client: Any = None) -> dict[str, Any]:
    """One look at what is new. A person's click looks at once; otherwise a pause that is running is kept."""
    config = dict(conn.config or {})
    pause = when(config.get("pause_until")) if config.get("pause_until") else None
    if pause and pause > now() and actor_type != "user":
        return {"ok": True, "stored": 0, "note": f"pausing until {pause.isoformat(timespec='minutes')}"}
    state = service.sync_state(db, conn)
    state.last_run_at, state.runs = now(), (state.runs or 0) + 1
    if not app_tools(conn):
        wrong = str((mcp_bridge.external_tools.get(f"__error__{conn.namespace}") or {}).get("error") or "The app is not connected at the moment.")
        return _failed(db, conn, state, config, wrong, actor_type, actor)
    try:
        old = plan = config.get("reads") or {}
        before = old.get("tool")
        if plan.get("way") != READS or (plan.get("again") and when(plan["again"]) < now()):
            plan = await learn(conn, client)
            ways = [{k: v for k, v in w.items() if k not in {"way", "more"}} for w in (plan, *(plan.get("more") or [])) if w.get("tool")]
            if any(w["tool"] == before for w in ways):
                rest = [w for w in ways if w["tool"] != before]                    # read as before: the entries that are here keep their ids
                plan = {**{k: v for k, v in old.items() if k != "more"}, "way": READS, **({"more": rest} if rest else {})}
        anew = bool(before and plan.get("tool") != before)
    except RuntimeError as exc:
        return _failed(db, conn, state, config, str(exc), actor_type, actor)
    if not anew:
        config["reads"] = plan
    if plan.get("none"):
        _own(db, conn, reads=plan)
        conn.mode, conn.status, conn.last_error = "on_demand", "connected", None
        state.last_status, state.last_error = "ok", None
        db.commit()
        return {"ok": True, "stored": 0, "note": plan["none"]}
    turn = int(config.get("turn") or 0)
    late = bool(plan.get("since"))
    answer = await gather(conn, _lately(plan, state.last_success_at), pages=PAGES) if late else await gather(conn, plan, turn)
    if late and not answer["ok"]:
        late, answer = False, await gather(conn, plan, turn)
    if not answer["ok"]:
        return _failed(db, conn, state, config, answer["error"], actor_type, actor)
    found, others = answer["entries"], []
    since = None
    if "since" not in plan and plan.get("fields"):
        try:
            since = await _since(conn, plan, found, client)
        except RuntimeError:                            # no model just now: asked at the next look
            pass
    if since is not None:
        plan = {**plan, "since": since}
        if since and (part := await gather(conn, _lately(plan, None), pages=PAGES))["ok"]:
            had = {fields(e).get(plan["fields"]["id"]) for e in found}
            fresh = [e for e in part["entries"] if fields(e).get(plan["fields"]["id"]) not in had]
            keep(db, conn, fresh, plan["fields"])
            db.flush()
            for item in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id)):
                if item.occurred_at is None or _utc(item.occurred_at) < _utc(conn.created_at):      # it was there before the app was connected: known, but no news
                    item.created_at = min(_utc(item.created_at or now()), _utc(conn.created_at))
            db.flush()
    for way in plan.get("more") or []:                  # its other lists; one of them failing does not stop the app
        part = await gather(conn, way, turn)
        others.append((way, [{**e, "$place": f"{way['tool'].split('__')[-1]}/{e.get('$place', '')}".rstrip("/")} for e in part["entries"]]))
    if anew:                                            # copies of the wrong list are no memory of this app
        for item in list(db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id))):
            db.delete(item)
        db.flush()
    stored = keep(db, conn, found, plan["fields"], PAGE * 2 * PAGES if late else 0) + sum(keep(db, conn, part, way["fields"]) for way, part in others)
    db.flush()
    if anew:                                            # what was there before the app was connected is not news, although it is copied only now
        for item in db.scalars(select(IntegrationItem).where(IntegrationItem.connection_id == conn.id)):
            if item.occurred_at is None or _utc(item.occurred_at) < _utc(conn.created_at):
                item.created_at = conn.created_at
        db.flush()
    _own(db, conn, reads=plan, pause_until=None, failures=None, turn=(turn + 1) % 1000 if any(w.get("each") for w in (plan, *(plan.get("more") or []))) else None)
    conn.status, conn.last_error = "connected", None
    state.last_status, state.last_error, state.last_success_at, state.items_synced = "ok", None, now(), (state.items_synced or 0) + stored
    service.log_activity(db, conn, "sync", plan["tool"], actor_type=actor_type, actor=actor, agent_id=agent_id, task_id=task_id,
                         details={"seen": len(found) + sum(len(part) for _, part in others), "stored": stored}, message=f"{conn.name}: looked at {len(found) + sum(len(part) for _, part in others)}, {stored} new")
    db.commit()
    return {"ok": True, "updates": len(found) + sum(len(part) for _, part in others), "stored": stored}


def _own(db: Session, conn: IntegrationConnection, **changes: Any) -> None:
    """Changes only these settings: the owner may have changed another one while the app was being read."""
    db.refresh(conn, ["config"])
    conn.config = {k: v for k, v in {**(conn.config or {}), **changes}.items() if v is not None}


def _failed(db: Session, conn: IntegrationConnection, state: IntegrationSyncState, config: dict[str, Any], why: str, actor_type: str, actor: str | None) -> dict[str, Any]:
    failures = int(config.get("failures") or 0) + 1
    wait = min(LONGEST_PAUSE, conn.sync_interval_seconds * 2 ** min(failures, 8))
    db.refresh(conn, ["status", "last_error"])           # renewing the sign-in may have said what the person has to do
    _own(db, conn, reads=config.get("reads"), failures=failures, pause_until=(now() + timedelta(seconds=wait)).isoformat())
    state.last_status, state.last_error = "error", why[:500]
    if conn.status != "error":
        conn.status, conn.last_error = "error", why[:500]
    service.log_activity(db, conn, "sync", conn.name, status="error", actor_type=actor_type, actor=actor, details={"error": why[:300], "next_try_in_s": wait})
    db.commit()
    return {"ok": False, "error": why[:500]}
