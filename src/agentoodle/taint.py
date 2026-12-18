"""Prompt-injection defence by taint tracking (the "rule of two"): a job that has read untrusted outside content
(web pages, search results, emails, chat messages, downloaded files) may still do anything it could before, but any
action that sends data OUT or changes something, aimed at a destination the owner did not name in their own
request, needs the owner's approval. Injected text can then make an agent *want* to exfiltrate data, but not do it.

General by construction: it does not look for "attack words" in content (attackers rephrase); it follows where data
came from and where it is going.
"""
from __future__ import annotations

import fnmatch
import re
import time
from typing import Any

# Tools whose RESULTS come from outside the owner's control.
UNTRUSTED_SOURCES = ("*web_search*", "*web_fetch*", "*fetch_url*", "*browser*", "*playwright*", "*navigate*",
                     "*http_get*", "*http_request*", "*read_email*", "*email_read*", "*gmail*", "*imap*", "*inbox*",
                     "*read_message*", "*messages_list*", "*rss*", "*scrape*", "*download*")
_tainted: dict[str, tuple[float, str]] = {}          # task id -> (when, which tool)
_TTL = 7 * 24 * 3600


def is_untrusted_source(tool: str, arguments: dict[str, Any] | None = None) -> bool:
    t = (tool or "").lower()
    if t.startswith("int__") and str((arguments or {}).get("action") or "").lower().startswith(("read", "list", "get", "search", "fetch")):
        return True
    return any(fnmatch.fnmatch(t, p) for p in UNTRUSTED_SOURCES)


def mark(task_id: Any, tool: str, arguments: dict[str, Any] | None, result: Any) -> None:
    if not task_id or not is_untrusted_source(tool, arguments):
        return
    if isinstance(result, dict) and (result.get("ok") is False or result.get("error")):
        return
    _tainted[str(task_id)] = (time.time(), tool)
    for k in [k for k, (t, _) in _tainted.items() if time.time() - t > _TTL]:
        _tainted.pop(k, None)


def tainted_by(task_id: Any) -> str | None:
    hit = _tainted.get(str(task_id)) if task_id else None
    return hit[1] if hit else None


_DEST = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+|https?://[^\s\"'<>]+|\+?\d[\d \-]{6,}\d|@[\w]{3,}|#[\w-]{3,}")


def destinations(arguments: dict[str, Any] | None) -> set[str]:
    out: set[str] = set()
    for k, v in (arguments or {}).items():
        if isinstance(v, (dict, list)):
            v = str(v)
        if not isinstance(v, str):
            continue
        key = str(k).lower()
        if key in {"to", "recipient", "recipients", "cc", "bcc", "chat_id", "channel", "url", "webhook", "endpoint",
                   "address", "phone", "number", "user", "email", "target", "host", "destination"}:
            out.add(v.strip().lower()[:200])
        out.update(m.lower() for m in _DEST.findall(v[:5000]))
    return {d for d in out if d}


def needs_owner(task_id: Any, owner_request: str, tool: str, arguments: dict[str, Any] | None) -> str | None:
    """Reason to ask the owner first, or None. Only for jobs that read untrusted content."""
    src = tainted_by(task_id)
    if not src:
        return None
    from agentoodle.hitl.controller import is_high_risk
    if not is_high_risk(tool, arguments):
        return None
    req = (owner_request or "").lower()
    foreign = sorted(d for d in destinations(arguments) if d not in req)
    if not foreign and destinations(arguments):
        return None                                   # every destination was named by the owner
    where = ", ".join(foreign[:3]) or "a destination you did not name"
    return (f"this job read untrusted outside content (via {src}) and now wants to send or change something "
            f"({tool} → {where}); prompt-injection protection asks you first")
