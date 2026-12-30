"""The ten tools an agent sees. Everything the platform can do is an action of one of them.

A model that is shown a long list of small tools gets lost in it: an agent that only had to compare jobs with a resume, both in front of it,
made 39 calls to look things up and compared nothing (2026-12-23). So the small tools are no longer shown. They still do the work, and rights,
approvals, the supervisor, the record and the checks still look at them one by one: a call of a shown tool is turned into the call of the
small one before anything else happens (`real`).
"""
from __future__ import annotations

import json
import re
from typing import Any

TEN: dict[str, str] = {
    "web": "The internet: use FIRST to search, fetch, read, or extract text, images, logos, or links from public URLs silently (no browser window needed)",
    "files": "Files and folders, on the person's computer and in the workspace: list, find, read, write, move, delete. A report, letter or other document, also as PDF or "
             "Word, is made with the action document_write. Any format: what cannot be read here is opened with code",
    "code": "Calculate, work with tables and data, write a program and run it. What no other tool can do is done by a program you write",
    "browser": "Official Microsoft Playwright CLI browser (default `@playwright/cli` — token-efficient YAML snapshots, targeted `browser_find`, exact `browser_eval`, and composite `browser_run` with zero screenshots and zero debugging ports; in extension mode attaches straight to your real logged-in Edge/Chrome tabs). Use FIRST for ANY web task needing JS interaction, logged-in pages/orders/tables, clicking, or typing. Batch multi-step flows in `browser_run`. Use `web` for simple public URL reads. A page that asks whether you are a robot has said no: leave it alone and go another way",
    "screen": "The screen of the person's computer: take a picture of it, see which programs and windows are open, start or close a program, read the clipboard. Use `open_app` only when the user wants a program or webpage visibly opened on their screen (not merely to fetch text, data, or images from a URL). For clicking/typing inside a native app window, call `screen_act` or `screen_work`. `open_app` opens URLs as a new tab in the current browser window by default — keep `another_window=false` unless the user explicitly asks for a new/separate window (`in_background=true` only if asked). close_app closes a whole program. What you opened only to get something done you close again when you are done, never anything of the person",
    "terminal": "Run a command in the shell of the person's computer. What does more than look there waits until the person has said yes. What does not need their computer is done with code; for files, the screen and the clipboard there are tools of their own",
    "apps": "The person's connected accounts and apps, and their boards and records",
    "memory": "What was learned and done before: look it up, open it and follow its links, write down what later work needs, put right or forget what is wrong, read on in a long result that was cut",
    "message": "Tell the person something, or remind them at a time",
    "team": "Ask or tell another agent of this job something, start agents for a part of the work, follow or stop them, find, use or save a skill, ask for a tool you do not have",
}
# By where a tool comes from; one of the platform's own is listed by name. Whatever is connected later is an app, what an agent wrote itself is code.
_SERVERS = {"computer_files": "files", "python": "code", "playwright": "browser", "cua": "screen", "terminal": "terminal"}
_OWN = {"web": "web", "workspace_list": "files", "workspace_read": "files", "workspace_write": "files", "document_write": "files",
        "workspace_query": "code", "database_query": "code", "time_now": "code",
        "work_memory_search": "memory", "work_memory_record": "memory", "world_recall": "memory", "history_search": "memory", "result_read": "memory", "job_status": "memory", "watch_records": "memory",
        "person_location": "screen",
        "notify": "message", "reminder": "message",
        "skill_search": "team", "skill_run": "team", "skill_save": "team", "tool_create": "team",
        "capability_search": "team", "capability_install": "team"}
MANY = 12              # more actions than this, or actions that need long explanations: how one is used is told when it is chosen, not all beforehand
LONG = 6000            # characters


def of(name: str) -> str:
    """Which of the ten a small tool belongs to."""
    if name in {"mcp__computer_files__open_app", "mcp__computer_files__close_app"}:            # it stands in the files server, which is renewed with every update; what it does is done on the screen
        return "screen"
    if name in {
        "mcp__computer_files__browser_navigate",
        "mcp__computer_files__browser_snapshot",
        "mcp__computer_files__browser_find",
        "mcp__computer_files__browser_click",
        "mcp__computer_files__browser_type",
        "mcp__computer_files__browser_eval",
        "mcp__computer_files__browser_run",
    }:
        return "browser"
    if name.startswith("mcp__"):
        return _SERVERS.get(name.split("__")[1], "apps")
    return "code" if name.startswith("custom__") else _OWN.get(name, "apps")


def connected(catalog: list[dict[str, Any]] | None = None) -> str:
    """What is connected right now beside the platform's own tools: every app, plugin and MCP server with the calls it has, and the tools agents wrote.
    Everybody who thinks or works here is told it, so that nobody has to guess whether something is there (the owner, 2026-12-25)."""
    if catalog is None:
        from agentoodle.tools.gateway import tool_gateway

        catalog = tool_gateway.catalog()
    apps: dict[str, list[str]] = {}
    for t in catalog:
        name = t["name"]
        if name.startswith("custom__"):
            apps.setdefault("tools written by agents", []).append(name)
        elif name.startswith(("mcp__", "int__")) and of(name) == "apps":
            apps.setdefault(t.get("server") or name.split("__")[1], []).append(_short(name))
    whole = "\n".join(f"- {app}: {', '.join(calls)}" for app, calls in apps.items())
    from agentoodle.config import get_settings
    from agentoodle.tools import many

    return whole if len(whole) <= many.room(get_settings().ollama_model) else "\n".join(f"- {app}: {len(calls)} actions" for app, calls in apps.items())


def told(catalog: list[dict[str, Any]]) -> str:
    """What a team with these small tools can do, in words: for whoever plans or briefs it."""
    have = {of(t["name"]) for t in catalog}
    there = connected(catalog)
    return "\n".join(f"- {k}: {v}" for k, v in TEN.items() if k in have) + (f"\nCONNECTED NOW, ready to use:\n{there}" if there else "")


def _fn(spec: dict[str, Any]) -> dict[str, Any]:
    return spec.get("function") or {}


def _short(name: str) -> str:
    return name.split("__")[-1]


def _inner(spec: dict[str, Any]) -> list[str]:
    """The actions a small tool has itself: listed in its arguments, or told in its description ("- copy / move: …")."""
    action = ((_fn(spec).get("parameters") or {}).get("properties") or {}).get("action")
    if not isinstance(action, dict):
        return []
    told = re.findall(r"(?:^|\s)- ([a-z_]+(?: / [a-z_]+)*):", str(_fn(spec).get("description") or ""))
    return list(action.get("enum") or dict.fromkeys(a for group in told for a in group.split(" / ")))


def _actions(specs: list[dict[str, Any]]) -> dict[str, tuple[str, str | None]]:
    """action as it is shown -> (small tool, its own action). Two of the same name are told apart by where they come from."""
    out: dict[str, tuple[str, str | None]] = {}
    for spec in specs:
        name = _fn(spec)["name"]
        for own in _inner(spec) or [None]:
            shown = own or _short(name)
            if shown in out:
                shown = f"{name.split('__')[1] if name.startswith(('mcp__', 'int__')) else _short(name)}_{shown}"
            if shown not in out:
                out[shown] = (name, own)
    return out


def _first(text: Any, chars: int) -> str:
    text = " ".join(str(text or "").split())
    end = re.search(r"(?<=[.!?])\s", text)
    text = text[:end.start()] if end and end.start() >= 20 else text
    return text if len(text) <= chars else text[:chars].rsplit(" ", 1)[0] + "…"


def long_told(specs: list[dict[str, Any]]) -> bool:
    return len(specs) > MANY or len(specs) > 1 and sum(len(json.dumps(_fn(s))) for s in specs) > LONG


def how(spec: dict[str, Any]) -> str:
    """All that is to be known about one action, for whoever chose it."""
    fn = _fn(spec)
    return f"{' '.join(str(fn.get('description') or '').split())} It takes: {json.dumps(fn.get('parameters') or {}, ensure_ascii=False)}"


def playwright_extension_enabled() -> bool:
    import os

    raw = (os.environ.get("DESKTOP_HOST_BROWSER_EXTENSION") or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    return bool((os.environ.get("PLAYWRIGHT_MCP_EXTENSION_TOKEN") or "").strip())


def groups(specs: list[dict[str, Any]] | None) -> dict[str, list[dict[str, Any]]]:
    import os

    found: dict[str, list[dict[str, Any]]] = {}
    for spec in specs or []:
        found.setdefault(of(_fn(spec).get("name") or ""), []).append(spec)
    if "browser" in found:
        has_pw = any((_fn(s).get("name") or "").startswith("mcp__playwright__") for s in found["browser"])
        has_bc = any((_fn(s).get("name") or "").startswith("mcp__computer_files__browser_") for s in found["browser"])
        backend = (os.environ.get("AGENTOODLE_BROWSER_BACKEND") or "cli").strip().lower()
        prefer_mcp = backend in {"mcp", "playwright-mcp", "playwright_mcp"} or (
            playwright_extension_enabled() and has_pw and backend != "cli"
        )
        if prefer_mcp and has_pw:
            # Explicit Playwright MCP mode: keep composite `browser_run` alongside mcp__playwright__*.
            found["browser"] = [
                s for s in found["browser"]
                if (_fn(s).get("name") or "") == "mcp__computer_files__browser_run"
                or not (_fn(s).get("name") or "").startswith("mcp__computer_files__browser_")
            ]
        elif has_bc:
            # Default unified mode (@playwright/cli + composite browser_run): hide duplicate mcp__playwright__* tools.
            found["browser"] = [
                s for s in found["browser"]
                if not (_fn(s).get("name") or "").startswith("mcp__playwright__")
            ]
    return {k: found[k] for k in TEN if k in found}


def shown(specs: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """What the model is given for the small tools an agent holds: at most ten."""
    return [_one(k, have) for k, have in groups(specs).items()] or None


def _one(name: str, specs: list[dict[str, Any]]) -> dict[str, Any]:
    if len(specs) == 1:                                    # nothing to choose: its own words and arguments
        fn = _fn(specs[0])
        return {"type": "function", "function": {"name": name, "description": fn.get("description") or TEN[name], "parameters": fn.get("parameters") or {"type": "object", "properties": {}}}}
    actions = _actions(specs)
    by_name = {_fn(s)["name"]: _fn(s) for s in specs}
    many = long_told(specs)
    lines, said = [], set()
    for shown_as, (tool, own) in actions.items():
        fn = by_name[tool]
        if own is not None:
            if tool not in said:
                same = [a for a, (t, _) in actions.items() if t == tool]
                lines.append(f"- {', '.join(same)}: {' '.join(str(fn.get('description') or '').split())}")
                said.add(tool)
            continue
        shape = fn.get("parameters") or {}
        needs = list(shape.get("required") or [])
        if many:                                           # what may be given is named too: otherwise the action has to be asked about before it can be used
            needs += [f"{p}?" for p in shape.get("properties") or {} if p not in needs]
        lines.append(f"- {shown_as}{'(' + ', '.join(needs) + ')' if needs else ''}: {_first(fn.get('description'), 110) if many else ' '.join(str(fn.get('description') or '').split())}")
    props: dict[str, Any] = {"action": {"type": "string", "enum": list(actions)}}
    if many:
        props["arguments"] = {"type": "object", "description": "what the action needs, by name; called without it, the tool answers with what the action takes"}
    else:
        for fn in by_name.values():
            for k, v in ((fn.get("parameters") or {}).get("properties") or {}).items():
                if k != "action":
                    props.setdefault(k, v)
    return {"type": "function", "function": {"name": name, "description": f"{TEN[name]}. Choose an action:\n" + "\n".join(lines),
                                             "parameters": {"type": "object", "properties": props, "required": ["action"]}}}


def typed(arguments: dict[str, Any], shape: dict[str, Any]) -> dict[str, Any]:
    """The arguments as the kinds the tool takes. Models write a list, a number or a yes as text; a list of one file was looked for as a file named ["sales.csv"] (2026-12-26)."""
    kinds = {k: v.get("type") for k, v in (shape.get("properties") or {}).items() if isinstance(v, dict)}
    out = {}
    for key, value in arguments.items():
        kind = kinds.get(key)
        if value is None and isinstance(kind, str) and kind != "null" and key not in (shape.get("required") or []):
            continue                                       # nothing was given for something that may be left out: "open teams app" failed for an address of null, and the second try took 69 seconds (2026-12-27)
        if isinstance(value, str) and kind in {"array", "object", "integer", "number", "boolean"}:
            try:
                read = json.loads(value.strip().lower() if kind == "boolean" else value)
            except ValueError:
                read = None
            fits = {"array": list, "object": dict, "integer": int, "number": (int, float), "boolean": bool}[kind]
            if isinstance(read, fits) and (kind == "boolean" or not isinstance(read, bool)):
                value = read
            elif kind == "array" and value.strip():
                value = [value]
        out[key] = value
    return out


def real(name: Any, arguments: Any, specs: list[dict[str, Any]] | None) -> tuple[str, Any, str]:
    """(small tool, its arguments, what is wrong with the call or "") for a call of a shown tool. A small tool called by its own name is that tool."""
    name = str(name or "")
    if not isinstance(arguments, dict):
        return name, arguments, ""
    have = groups(specs).get(name)
    if not have:
        if any(_fn(s).get("name") == name for s in specs or []):
            return name, arguments, ""
        meant = _somewhere(name.split(".")[-1], specs)       # the action was called as if it were the tool
        if not meant:
            could = _places(name.split(".")[-1], specs)
            return name, arguments, f"{name} is an action of {' and of '.join(could)}: call one of them and give the action." if could else ""
        return real(meant, _with_action(name.split(".")[-1], arguments), specs)
    if len(have) == 1:
        return _fn(have[0])["name"], arguments, ""
    actions = _actions(have)
    given = dict(arguments)
    action = str(given.pop("action", "") or "")
    inside = given.pop("arguments", None)
    if isinstance(inside, str):
        try:
            inside = json.loads(inside)
        except ValueError:
            inside = None
    given = {**given, **(inside if isinstance(inside, dict) else {})}
    if action not in actions:
        exact = [k for k, h in groups(specs).items() if len(h) > 1 and action in _actions(h)] if action else []
        meant = "" if exact else _which(action, actions)     # an action that is called just that is meant, not one that only sounds like it
        other = exact[0] if len(exact) == 1 else _somewhere(action, specs) if action and not meant else ""
        if other:
            return real(other, arguments, specs)             # the right action, looked for in the wrong tool
        action = meant
    if action:
        tool, own = actions[action]
    elif not arguments.get("action") and (only := _only_one_for(given, have)):
        tool, own = only, None                             # the action was left out, and there is one tool these arguments are for
    else:
        said = str(arguments.get("action") or "")
        return name, arguments, (f"{name} has no action \"{said}\" for you now. It has: {', '.join(actions)}. For anything else use another tool of yours or ask with request_tool."
                                 if said else needs_action(name, given, have))
    spec = next(s for s in have if _fn(s)["name"] == tool)
    shape = _fn(spec).get("parameters") or {}
    takes = shape.get("properties") or {}
    if takes and not shape.get("additionalProperties"):
        given = {k: v for k, v in given.items() if k in takes}
    if own is not None:
        given["action"] = own
    missing = [k for k in shape.get("required") or [] if k not in given]
    return tool, given, f"{name}, action {action or tool}, needs {', '.join(missing)}. {how(spec)}" if missing else ""


def _which(said: str, actions: dict[str, tuple[str, str | None]]) -> str:
    """The action that is meant by a name that is not quite its own, or "" when none or several could be."""
    if not said:
        return ""
    if said in actions:
        return said
    for fits in (lambda t: said in (t, _short(t)), lambda t: _short(t).endswith("_" + said) or _short(t).startswith(said + "_")):
        found = [a for a, (t, own) in actions.items() if own is None and fits(t)]
        if found:
            return found[0] if len(found) == 1 else ""
    return ""


def _somewhere(said: str, specs: list[dict[str, Any]] | None) -> str:
    """The one tool of those an agent holds that has this action, or ""."""
    found = _places(said, specs)
    return found[0] if len(found) == 1 else ""


def _places(said: str, specs: list[dict[str, Any]] | None) -> list[str]:
    each = {k: _actions(have) for k, have in groups(specs).items() if len(have) > 1}
    return [k for k, actions in each.items() if said in actions] or [k for k, actions in each.items() if _which(said, actions)]


def _with_action(said: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The call as it should have been made. An argument that is itself called "action" stays with the tool it is for."""
    return {**arguments, "action": said} if "action" not in arguments else {"action": said, "arguments": arguments}


def fitting(given: dict[str, Any], have: list[dict[str, Any]]) -> list[str]:
    """The small tools that take all these arguments and have all they need."""
    return [_fn(s)["name"] for s in have if given and set(given) <= set((_fn(s).get("parameters") or {}).get("properties") or {})
            and set((_fn(s).get("parameters") or {}).get("required") or []) <= set(given)]


def needs_action(name: str, given: dict[str, Any], have: list[dict[str, Any]]) -> str:
    """What a call without its action is told: which actions these arguments are for, or all there are."""
    actions, fits = _actions(have), fitting(given, have)
    could = [a for a, (tool, _) in actions.items() if tool in fits]
    return f"{name} needs an action. " + (f"With these arguments it can be {' or '.join(could)}: make the same call again with it." if could else f"It has: {', '.join(actions)}.")


def _only_one_for(given: dict[str, Any], have: list[dict[str, Any]]) -> str:
    """The one small tool these arguments are for, or ""."""
    fits = fitting(given, have)
    return fits[0] if len(fits) == 1 else ""
