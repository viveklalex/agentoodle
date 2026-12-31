"""Web research the way chat assistants do it: search (web + news feeds), collect the result URLs, read every page in
parallel, and hand back clean excerpts with title, source, date and URL so the answer can cite each fact.

Used by the single `web` tool (actions: research, news, search, fetch, crawl). No API key needed: news comes from the
public Bing News feed, web results from the configured search engines.
"""
from __future__ import annotations

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx

from agentoodle.web import service as web

logger = logging.getLogger(__name__)
READ_PAGE = "mcp__ai_browser__browser_read_page"


def _date(text: str | None) -> str | None:
    if not text:
        return None
    try:
        return parsedate_to_datetime(text).isoformat()
    except (TypeError, ValueError):
        return text


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", web._text(text or "")).strip()


async def news_feeds(query: str, limit: int = 20) -> list[dict[str, Any]]:
    """Headlines from the public Bing News feed (no key); links resolve to the publisher's own page. Google is never used
    here: the owner allows it only in a real browser, when asked for."""
    items: list[dict[str, Any]] = []
    feeds = [
        ("bing_news", f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss&count=30"),
    ]
    async with httpx.AsyncClient(timeout=web.TIMEOUT, headers={"User-Agent": web.BROWSER_UA}, follow_redirects=True) as client:
        responses = await asyncio.gather(*(client.get(url) for _, url in feeds), return_exceptions=True)
    for (name, _), resp in zip(feeds, responses):
        if isinstance(resp, Exception) or resp.status_code != 200:
            continue
        try:
            root = ET.fromstring(resp.content)
        except ET.ParseError:
            continue
        for item in root.iter("item"):
            link = (item.findtext("link") or "").strip()
            if "bing.com/news/apiclick" in link:
                link = parse_qs(urlparse(link).query).get("url", [link])[0]
            source = item.findtext("source") or item.findtext("{http://www.bing.com:8080/rss/News}Source") or urlparse(link).netloc
            title = _clean(item.findtext("title") or "")
            items.append({"title": title, "url": link, "source": _clean(source), "published": _date(item.findtext("pubDate")),
                          "snippet": _clean(item.findtext("description") or ""), "via": name})
    return items[: limit * 2]


async def browser_html(url: str, picture: dict[str, Any] | None = None) -> str:
    """A page as the AI Browser shows it, scrolled to its end, in a tab of its own that is closed again. "" when unavailable."""
    from agentoodle.integrations.mcp_bridge import mcp_bridge

    if READ_PAGE not in mcp_bridge.external_tools:
        return ""
    try:
        got = await mcp_bridge.call(READ_PAGE, {"url": url, "picture": picture is not None})
    except Exception as exc:  # noqa: BLE001
        logger.info("the browser did not read the page: %s", type(exc).__name__)
        return ""
    if picture is not None:
        picture.update({k: got[k] for k in ("images", "saved_images") if got.get(k)})
    return str((got.get("structured_content") or {}).get("html") or "")


async def browser_text(url: str, sem: asyncio.Semaphore | None = None) -> str:
    """The text of a page as the browser shows it."""
    body = await browser_html(url)
    return web._page(url, body, None)["text"] if body else ""


async def look(url: str) -> dict[str, Any]:
    """A page as a person sees it: opened in the real browser with its scripts, scrolled until nothing more is loaded, with a picture of its beginning."""
    picture: dict[str, Any] = {}
    body = await browser_html(url, picture)
    if not body:
        return {"ok": False, "url": url, "error": "The browser is not connected or could not open this page."}
    page = web._page(url, body, None)
    return {"ok": True, "url": url, "via": "browser", **{k: v for k, v in page.items() if k in ("title", "text", "data_in_source", "pictures")}, **picture}

