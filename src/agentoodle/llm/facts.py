"""Facts the chat answers without guessing: the clock, the conversation itself, and what the platform can do.

A small local model cannot know the time, tends to forget the thread, and invents answers about plugins. These come
from the real source instead (the clock in the user's time zone, the stored chat, the plugin catalog and installs).
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

_TIME = re.compile(
    r"^\s*(?:(?:hey|hi|ok|so|and|please|pls)[\s,]+)*(?:(?:can|could) you (?:tell me|say)\s+|tell me\s+|do you know\s+)?"
    r"(?:what(?:'s|s| is)?\s+(?:the\s+)?(?:current\s+|local\s+|exact\s+)?(?:time|date|day|year|month)(?:\s+(?:is it|it is))?"
    r"|what time(?: is it| it is)?|which (?:day|date) is (?:it|today)|today'?s date|current (?:time|date)|date today"
    r"|time (?:now|right now))"
    r"(?:\s+(?:now|today|right now|here|please|pls))*\s*[?.!]*\s*$", re.I)
_PREVIOUS = re.compile(r"\b(what|which)\b.*\b(question|questions|did i|have i|i)\b.*\b(ask|asked|say|said|type|typed|send|sent)\b"
                       r".*\b(before|earlier|previous(?:ly)?|last|first|so far|already)\b|\b(my|the) (last|previous|first|earlier) "
                       r"(question|message)\b|\bwhat (?:were|are) we (?:talking|discussing)\b", re.I)
_CAPABILITY = re.compile(r"\b(do (?:we|you) have|is there|have (?:we|you) got|can (?:you|we|agentoodle) (?:use|connect|integrate)|"
                         r"do (?:you|we) support|does agentoodle (?:have|support)|is .{1,40} (?:available|installed|supported))\b", re.I)
_CAPABILITY_NOUN = re.compile(r"\b(plugin|plug-in|integration|connector|mcp|tool|extension|skill|app|server|support)s?\b", re.I)


def local_now(tz_name: str | None) -> datetime:
    try:
        return datetime.now(ZoneInfo(tz_name)) if tz_name else datetime.now().astimezone()
    except Exception:  # noqa: BLE001 — unknown zone name: fall back to this computer's zone
        return datetime.now().astimezone()


def clock_line(tz_name: str | None) -> str:
    now = local_now(tz_name)
    zone = tz_name or (now.tzname() or "local time")
    offset = f"{now:%z}"
    return f"{now:%A, %d %B %Y, %H:%M} ({zone}, UTC{offset[:3]}:{offset[3:]})"


_TIME_IN = re.compile(r"^\s*(?:what(?:'s|s| is)?\s+(?:the\s+)?)?(?:current\s+|local\s+)?time(?: is it| it is| now)?\s+in\s+"
                      r"([A-Za-z][A-Za-z .'-]{1,40}?)\s*(?:now|right now)?\s*[?.!]*\s*$", re.I)


def zone_for_place(place: str) -> str | None:
    from zoneinfo import available_timezones

    key = re.sub(r"\s+", "_", place.strip().lower())
    aliases = {"india": "Asia/Kolkata", "delhi": "Asia/Kolkata", "mumbai": "Asia/Kolkata", "bangalore": "Asia/Kolkata",
               "bengaluru": "Asia/Kolkata", "chennai": "Asia/Kolkata", "uk": "Europe/London", "england": "Europe/London",
               "usa": "America/New_York", "us": "America/New_York", "new_york": "America/New_York", "nyc": "America/New_York",
               "san_francisco": "America/Los_Angeles", "california": "America/Los_Angeles", "seattle": "America/Los_Angeles",
               "japan": "Asia/Tokyo", "china": "Asia/Shanghai", "beijing": "Asia/Shanghai", "germany": "Europe/Berlin",
               "france": "Europe/Paris", "australia": "Australia/Sydney", "uae": "Asia/Dubai", "singapore": "Asia/Singapore",
               "canada": "America/Toronto", "brazil": "America/Sao_Paulo", "russia": "Europe/Moscow", "utc": "UTC", "gmt": "UTC"}
    if key in aliases:
        return aliases[key]
    return next((z for z in sorted(available_timezones()) if z.lower().rsplit("/", 1)[-1] == key), None)


def time_answer(prompt: str, tz_name: str | None) -> str | None:
    place = _TIME_IN.match(prompt)
    if place:
        zone = zone_for_place(place.group(1))
        if not zone:
            return None
        now = local_now(zone)
        offset = f"{now:%z}"
        return f"In **{place.group(1).strip().title()}** it is **{now:%H:%M}** ({now:%I:%M %p}) on **{now:%A, %d %B %Y}** — {zone} (UTC{offset[:3]}:{offset[3:]})."
    if not _TIME.search(prompt):
        return None
    now = local_now(tz_name)
    zone = tz_name or now.tzname() or "your local time"
    offset = f"{now:%z}"
    return (f"It is **{now:%H:%M}** ({now:%I:%M %p}) on **{now:%A, %d %B %Y}** — {zone} (UTC{offset[:3]}:{offset[3:]}).")


def previous_answer(prompt: str, history: list[dict[str, str]]) -> str | None:
    if not _PREVIOUS.search(prompt):
        return None
    asked = [m["content"].strip() for m in history if m.get("role") == "user" and m.get("content", "").strip()]
    if not asked:
        return "This is the first message in this chat, so there is no earlier question yet."
    if re.search(r"\bfirst\b", prompt, re.I):
        return f"Your first question in this chat was:\n\n> {asked[0][:600]}"
    if len(asked) == 1 or re.search(r"\b(last|previous|before)\b", prompt, re.I) and not re.search(r"\b(questions|all|so far)\b", prompt, re.I):
        return f"Your previous message was:\n\n> {asked[-1][:600]}"
    listing = "\n".join(f"{i}. {q[:300]}" for i, q in enumerate(asked[-10:], 1))
    return f"Here is what you asked in this chat so far:\n\n{listing}"


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def capability_answer(prompt: str, db: Any) -> str | None:
    """"Do we have a ClickUp plugin?" → look in the catalog and the installs, and say exactly what is there."""
    if not (_CAPABILITY.search(prompt) or (_CAPABILITY_NOUN.search(prompt) and prompt.strip().endswith("?"))):
        return None
    from sqlalchemy import select

    from agentoodle.integrations.mcp_bridge import mcp_bridge
    from agentoodle.models import PluginInstall
    from agentoodle.plugins.catalog import CATALOG

    asked = _words(prompt) - {"plugin", "plugins", "have", "there", "integration", "connector", "tool", "tools", "can", "use",
                              "you", "the", "does", "support", "agentoodle", "mcp", "server", "with", "for", "connect", "our"}
    if not asked:
        return None
    hits = []
    for entry in CATALOG:
        names = _words(" ".join(str(entry.get(k) or "") for k in ("id", "name", "title")))
        if asked & names:
            hits.append(entry)
    try:
        from agentoodle.capabilities.registry import search as catalog_search

        hits += [c for c in catalog_search(" ".join(asked)) if c["id"] not in {h.get("id") for h in hits}][:3]
    except Exception:  # noqa: BLE001 — the capability catalog is optional here
        pass
    if not hits:
        return None
    installed = {p.catalog_id or p.name: p for p in db.scalars(select(PluginInstall))}
    running = set(mcp_bridge.servers) - set(mcp_bridge.disabled_servers)
    lines = []
    for entry in hits[:5]:
        title = entry.get("title") or entry.get("name") or entry["id"]
        if entry.get("placeholder"):
            lines.append(f"- **{title}**: listed in the catalog but not built yet (planned).")
            continue
        install = installed.get(entry["id"])
        if entry.get("kind") in {"package", "application", "model", "environment"}:
            lines.append(f"- **{title}**: {entry.get('summary', '')} — in the capability catalog; it is installed when a "
                         "job needs it (you approve the install).")
        elif install and (entry.get("name") in running or install.name in running):
            lines.append(f"- **{title}**: installed and connected — agents can use it now.")
        elif install:
            lines.append(f"- **{title}**: installed but not connected (switched off or failing) — see MCP & tools → Installed.")
        else:
            needs = " It needs your account/API key, which you enter when installing." if entry.get("secrets") else ""
            lines.append(f"- **{title}** ({entry.get('publisher', 'catalog')}): available in the catalog, not installed yet. "
                         f"Install it from **MCP & tools → Catalog**.{needs}")
    return "Here is what Agentoodle has:\n\n" + "\n".join(lines)


def instant_answer(prompt: str, history: list[dict[str, str]], tz_name: str | None, db: Any) -> str | None:
    for fn in (lambda: time_answer(prompt, tz_name), lambda: previous_answer(prompt, history),
               lambda: capability_answer(prompt, db)):
        try:
            answer = fn()
        except Exception:  # noqa: BLE001 — a fact lookup never breaks the chat
            answer = None
        if answer:
            return answer
    return None
