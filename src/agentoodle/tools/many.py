"""Finding the right one among very many tools.

Few tools are best shown whole. With a hundred connected apps the list of what they can do would be longer than the work itself: 85,000 tokens in every step, more than
the model can read. Claude, OpenAI and OpenClaw have the same answer: the apps are named, what they can do is searched for. What is found comes with all that is to be
known about it, so that it can be called at once; anything can also be called without having been searched for.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from itertools import zip_longest
from typing import Any

from agentoodle.tools import semantic, ten

SHARE = 10                   # when the tools of one kind would take more than a tenth of what the model can read at once, they are searched for (the measure Claude Code uses)
MAX_ROOM = 4_000             # hard cap (~1K tokens per group) so 1M-context hosted models never pay thousands of tokens/step for unused app schemas
AT_ONCE = 8                  # found ones told whole in one answer; the next ones with `start`
FIND = "find"


def room(model: str | None) -> int:
    """How many characters the tools of one kind may take."""
    from agentoodle.llm import context

    tokens, _ = context.window(model)
    return min(int(tokens * context.CHARS_PER_TOKEN) // SHARE, MAX_ROOM)


def length(specs: list[dict[str, Any]]) -> int:
    """About how long it would be to show them all, without writing it."""
    fns = [ten._fn(s) for s in specs]
    short = len(fns) > ten.MANY
    return sum(2 * len(ten._short(f["name"])) + 20 + (min(len(f.get("description") or ""), 110) if short else len(json.dumps(f))) for f in fns)


def _app(name: str) -> str:
    return name.split("__")[1] if name.count("__") > 1 else "made here"


class Many:
    def __init__(self, specs: list[dict[str, Any]]) -> None:
        self.specs = {ten._fn(s)["name"]: s for s in specs}
        self.apps = Counter(map(_app, self.specs))
        self._words: dict[str, set[str]] = {}

    def shown(self, group: str, about: str, most: int) -> dict[str, Any]:
        """The one tool that stands for all of them."""
        names, told = [], 0
        for app, n in self.apps.items():
            told += len(app) + 8
            if told > most // 2:
                names.append(f"and {len(self.apps) - len(names)} more: {FIND} without `what` names them all")
                break
            names.append(f"{app} ({n})")
        return {"type": "function", "function": {"name": group, "description": (
            f"{about}. {len(self.specs)} actions, too many to list: look for the ones you need with action {FIND}, saying in `what` what you want to do (and in `app` where, if you know). "
            f"You get their names and all they take; then call this tool with that name as `action`. What you worked out about an app that will be of use again is worth keeping as a skill. "
            f"There is: {', '.join(names)}"),
            "parameters": {"type": "object", "properties": {
                "action": {"type": "string", "description": f"{FIND}, or the name of an action that was found"}, "what": {"type": "string", "description": f"for {FIND}: what is to be done, in your words"},
                "app": {"type": "string", "description": f"for {FIND}: only in this one"}, "start": {"type": "integer", "description": f"for {FIND}: the number to go on from"},
                "arguments": {"type": "object", "description": "what the action takes, by name"}}, "required": ["action"]}}}

    def meant(self, call: dict[str, Any]) -> tuple[str, dict[str, Any], str]:
        """(the tool, its arguments, what is wrong or "") for a call of an action. A short name that several apps have is not guessed at."""
        given = dict(call)
        said, inside = str(given.pop("action", "") or ""), given.pop("arguments", None)
        if isinstance(inside, str):
            try:
                inside = json.loads(inside)
            except ValueError:
                inside = None
        args = {**given, **(inside if isinstance(inside, dict) else {})}
        could = [said] if said in self.specs else [n for n in self.specs if n.endswith(f"__{said}")]
        if len(could) == 1:
            return could[0], args, ""
        return "", call, (f"Several apps have {said}: call the one you mean, {' or '.join(could)}." if could else f"There is no action {said}. Look for it with action {FIND}, saying in `what` what you want to do.")

    def _by_words(self, what: str, names: list[str]) -> list[str]:
        """Those that have words of the question, a rare word counting more than one that stands everywhere."""
        asked = set(re.findall(r"[^\W_]{2,}", what.lower()))
        for n in names:
            if n not in self._words:
                self._words[n] = set(re.findall(r"[^\W_]{2,}", f"{n} {ten._fn(self.specs[n]).get('description') or ''}".lower().replace("_", " ")))
        worth = {w: math.log(1 + len(names) / n) for w in asked if (n := sum(w in self._words[x] for x in names))}
        hits = {n: sum(v for w, v in worth.items() if w in self._words[n]) for n in names}
        return sorted((n for n in names if hits[n]), key=lambda n: -hits[n])

    def find(self, what: str = "", app: str = "", start: int = 0) -> dict[str, Any]:
        """The best ones for what is to be done, each with all that is to be known to call it. By meaning alone the right one was among the first eight in 20 of 20
        questions, with the words mixed in in 18 or 19 (2026-12-26): the words are for those whose meaning is not worked out yet."""
        what, app, start = str(what or "").strip(), str(app or "").strip().lower(), max(0, int(start or 0))
        names = [n for n in self.specs if app in _app(n).lower()] if app else list(self.specs)
        if not names:
            return {"ok": False, "error": f"Nothing called {app} is connected.", "connected": list(self.apps)}
        if not what:
            return {"ok": True, "actions": [f"{n}: {ten._first(ten._fn(self.specs[n]).get('description'), 110)}" for n in names]} if app else {"ok": True, "connected": dict(self.apps)}
        meant = semantic.rank(what, [{"name": n, "description": ten._fn(self.specs[n]).get("description")} for n in names], keep=True)
        found = [i["name"] for i, near in meant if near]
        if len(found) < len(names):
            known = set(found)
            by_words = self._by_words(what, [n for n in names if n not in known])
            found = [n for pair in zip_longest(by_words, found) for n in pair if n]
        now = found[start:start + AT_ONCE]
        return {"ok": True, "found": [{"action": n, "app": _app(n), "does": " ".join(str(ten._fn(self.specs[n]).get("description") or "").split()), "takes": ten._fn(self.specs[n]).get("parameters") or {}} for n in now],
                **({"more": f"{len(found) - start - len(now)} that fit less well: start {start + len(now)}"} if len(found) > start + len(now) else {}),
                **({} if found else {"note": "Nothing connected fits. Look with skills, action capability_search, for something that could be added, or write a program that does it."})}
