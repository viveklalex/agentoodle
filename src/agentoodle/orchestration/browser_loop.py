"""Observe → act loop for browser jobs: the desktop loop's method (one action per step, every effect confirmed,
permitted actions only, per-part judge, learned procedures) driven through the Playwright browser tools.

Nothing here knows any site: the model reads the page snapshot (roles, names and element refs like e12) and chooses.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any
from urllib.parse import unquote, urlsplit

from agentoodle.orchestration.desktop_loop import DesktopLoop, _ok, _short

PW = "mcp__playwright__"
ACTIONS = {
    "search": "Search the web (results with titles, addresses and short texts; the way to find something): {\"query\": \"...\"}",
    "navigate": "Open a web address in the browser: {\"url\": \"https://...\"}",
    "click": "Click an element of the page: {\"element\": \"<ref like e12 from the page snapshot>\"}",
    "type": "Type into a field: {\"element\": \"<ref>\", \"text\": \"...\", \"submit\": true|false (press Enter after)}",
    "key": "Press a key on the page: {\"key\": \"Enter|Tab|Escape|ArrowDown|PageDown|...\"}",
    "select": "Choose option(s) in a dropdown: {\"element\": \"<ref>\", \"values\": [\"...\"]}",
    "back": "Go back to the previous page: {}",
    "read_screen": "Read the whole page text (the normal observation is shortened): {}",
    "wait": "Wait for the page to load: {\"seconds\": 1-10}",
    "done": "Finish: {\"summary\": \"the complete result for the person — for an information request the actual "
            "answer (facts, numbers, names) with the page addresses they came from\"}",
    "give_up": "Stop because it cannot be done (or needs the person, e.g. a login): {\"reason\": \"...\"}",
}
NEEDS = {"search": "web", "navigate": "browser_navigate", "click": "browser_click", "type": "browser_type", "key": "browser_press_key",
         "select": "browser_select_option", "back": "browser_navigate_back", "read_screen": "browser_snapshot"}
PAGE_CHARS = 3500
READ_CHARS = 9000


def wants(agent) -> bool:
    """A browser job: the planner gave this agent browser tools (no keyword or site matching). A researcher that has the web
    search tools also gets open-a-page and read-it as a fallback: that is not a browser job. (Taken for one, every research
    question was driven through a search engine's page and its robot check.)"""
    requested = ({str(t) for t in ((getattr(agent, "metadata_json", None) or {}).get("requested_tools") or [])}
                 | {str(t) for t in (getattr(agent, "allowed_tools", None) or [])})
    if "web_collect" in requested:            # it collects many pages at once; the browser is its second way in, not its only one
        return False
    browser = {t[len(PW):] for t in requested if t.startswith(PW)}
    if browser <= {"browser_navigate", "browser_snapshot", "browser_navigate_back"} and "web" in requested:
        return False
    return bool(browser)


def _text(r: Any) -> str:
    return " ".join(str(c) for c in (r.get("content") or []) if isinstance(c, str)) if isinstance(r, dict) else str(r or "")


def _in_front(asked: str, got: str) -> bool:
    """Whether the site answered with a page of its own that will lead on to the one asked for (robot check, sign-in,
    consent): such a page carries the address asked for inside its own. True for any site; nothing is matched by name."""
    a, g = urlsplit(asked), urlsplit(got)
    if (a.netloc, a.path.rstrip("/")) == (g.netloc, g.path.rstrip("/")) or not a.netloc:
        return False
    inside = unquote(unquote(g.query))
    return bool(a.path.strip("/")) and a.path in inside or a.netloc in inside


def _page(r: Any) -> tuple[str, str]:
    t = _text(r)
    url = re.search(r"Page URL:\s*(\S+)", t)
    title = re.search(r"Page Title:\s*(.*)", t)
    return (url.group(1) if url else ""), (title.group(1).strip() if title else "")


class BrowserLoop(DesktopLoop):
    PREFIX = PW
    ACTION_SET = ACTIONS
    TOOL_NEEDS = NEEDS
    PLATFORM_TOOLS = frozenset({"web"})
    KIND = "browser"
    INTRO = "You operate a web browser for the person"
    GUIDANCE = (
        "Each observation shows the page address, title and a snapshot of its elements with refs (e12): act only on "
        "refs in the latest snapshot. Go straight to a known address; to find something use the search "
        "action, not a search engine's page. A page that asks to prove you are human, or that a site puts in front of the one "
        "you asked for, is a wall: never act on it, wait for it or try to pass it; use search or another site. Read what the "
        "page actually says before answering; never answer an information request from memory. Never log in, accept "
        "terms, buy, post or submit personal data — give_up and say what the person must do. ")

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.url, self.title, self.page = "", "", ""
        self.refs: set[str] = set()
        self.walls: set[tuple[str, str]] = set()        # pages sites put in front of the one asked for
        self.found = ""                     # the latest search results

    KEEP = (*DesktopLoop.KEEP, "url", "title", "walls", "found")

    def restore(self, kept: dict[str, Any]) -> None:
        super().restore(kept)
        self.walls = {tuple(w) for w in self.walls}

    async def come_back(self) -> str:
        """The browser starts empty after a restart: open the page again. What was typed there and not sent is gone, and has to be typed again."""
        was = self.url
        await self.read_page()
        if self.url == was or not was.startswith(("http://", "https://")):
            return ""
        self.confirmed = []
        await self.call("browser_navigate", {"url": was})
        await self.read_page()
        return f"The page {was} was opened again. Fields you had filled in there without sending them are empty again; a sign-in may be gone."

    def blocked(self) -> bool:
        return urlsplit(self.url)[1:3] in self.walls

    async def read_page(self) -> str:
        r = await self.call("browser_snapshot", {})
        if _ok(r):
            self.page = _text(r)
            self.url, self.title = _page(r)
            self.refs = set(re.findall(r"\[ref=(e\d+)\]", self.page))
        return self.page

    async def observe(self, read: bool = False) -> str:
        page = await self.read_page()
        lines = []
        if self.confirmed:
            lines.append("Text confirmed in fields when it was typed: " + "; ".join(f'"{t}"' for t in self.confirmed))
        if self.found:
            lines.append("Latest search results:\n" + self.found)
        if self.blocked():
            lines.append("The open page is a check, sign-in or consent page a site put in front: it holds no answer. Use search or another site.")
            return "\n".join(lines)
        if not self.url or self.url == "about:blank":
            lines.append("No page is open yet — use search or navigate.")
            return "\n".join(lines)
        body = page.split("```yaml", 1)[-1].replace("```", "").strip()
        limit = READ_CHARS if read else PAGE_CHARS
        if len(body) > limit:
            body = body[:limit] + "\n  … (page continues: read_screen for more, or scroll with key PageDown)"
        lines.append(f"Page: {self.url} — \"{self.title}\"")
        lines.append("Page elements (act on refs like e12):\n" + body)
        return "\n".join(lines)

    async def act(self, action: str, a: dict[str, Any]) -> str:
        ref = str(a.get("element") or "").strip("[] ").replace("ref=", "")
        if action in {"click", "type", "select"} and ref not in self.refs:
            return f"'{ref}' is not in the latest page snapshot; pick a ref (like e12) that is listed."
        if action in {"click", "type", "select", "key", "wait"} and self.blocked():
            return "Refused: this page is a check, sign-in or consent page the site put in front. Use search, or navigate to a different site."
        if action == "navigate":
            url = str(a.get("url") or "").strip()
            if not re.match(r"https?://", url):
                url = "https://" + url.lstrip("/")
            r = await self.call("browser_navigate", {"url": url})
            if not _ok(r):
                return _short(r)
            await self.read_page()
            if _in_front(url, self.url):
                self.walls.add(urlsplit(self.url)[1:3])
                return (f"NOT DONE: the site put another page in front of the one asked for ({self.url.split('?')[0]}, \"{self.title}\"): a "
                        "check, sign-in or consent page. Leave it alone; use search, or a different site.")
            return f"CONFIRMED: the page is now {self.url} (\"{self.title}\")."
        if action == "search":
            r = await self.call("web", {"action": "search", "query": str(a.get("query") or "")[:300]})
            found = [x for x in (r.get("results") or []) if isinstance(x, dict)] if isinstance(r, dict) else []
            if not found:
                return "The search found nothing: " + _short(r)
            self.found = "\n".join(f"- {x.get('title')} | {x.get('url')} | {str(x.get('snippet') or '')[:300]}" for x in found[:6])
            return f"CONFIRMED: searched \"{a.get('query')}\". Results:\n{self.found}"
        if action == "click":
            before = (self.url, self.title, len(self.page))
            r = await self.call("browser_click", {"target": ref, "element": ref})
            if not _ok(r):
                return _short(r)
            await asyncio.sleep(1)
            await self.read_page()
            if (self.url, self.title) != before[:2]:
                return f"CONFIRMED: the click opened {self.url} (\"{self.title}\")."
            return ("Clicked; still on the same page" + (" and its content changed." if len(self.page) != before[2]
                                                         else " and nothing visible changed — check the snapshot."))
        if action == "type":
            text = str(a.get("text") or "")
            before = self.page.lower().count(text.lower()[:60]) if text else 0
            args = {"target": ref, "element": ref, "text": text}
            if a.get("submit"):
                args["submit"] = True
            r = await self.call("browser_type", args)
            if not _ok(r):
                return _short(r)
            await asyncio.sleep(1)
            old_url = self.url
            await self.read_page()
            if a.get("submit") and self.url != old_url:
                self.confirmed.append(text[:120])
                return f"CONFIRMED: typed and submitted; the page is now {self.url} (\"{self.title}\")."
            if text and self.page.lower().count(text.lower()[:60]) > before:
                self.confirmed.append(text[:120])
                return "CONFIRMED: the text now appears in the field."
            return "Typed, but the text is not visible in the page snapshot yet — check before typing again."
        if action == "key":
            r = await self.call("browser_press_key", {"key": str(a.get("key") or "")})
            if not _ok(r):
                return _short(r)
            old = self.url
            await self.read_page()
            return f"Key pressed. " + (f"CONFIRMED: the page is now {self.url}." if self.url != old else "Same page.")
        if action == "select":
            r = await self.call("browser_select_option", {"target": ref, "element": ref,
                                                          "values": [str(v) for v in (a.get("values") or [])]})
            return "CONFIRMED: option selected." if _ok(r) else _short(r)
        if action == "back":
            r = await self.call("browser_navigate_back", {})
            if not _ok(r):
                return _short(r)
            await self.read_page()
            return f"CONFIRMED: back on {self.url} (\"{self.title}\")."
        if action == "wait":
            await asyncio.sleep(max(1, min(int(a.get("seconds") or 2), 10)))
            return "waited"
        return ""
