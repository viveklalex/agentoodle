"""Web research the way chat assistants do it: search (web + news feeds), collect the result URLs, read every page in
parallel, and hand back clean excerpts with title, source, date and URL so the answer can cite each fact.

Used by the single `web` tool (actions: research, news, search, fetch, crawl). No API key needed: news comes from the
public Bing News feed, web results from the configured search engines.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import xml.etree.ElementTree as ET
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx

from agentoodle.web import service as web

logger = logging.getLogger(__name__)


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






browser_lock = asyncio.Lock()              # one step in the browser at a time: a page read here must not take away the page an agent is clicking on


@asynccontextmanager
async def _own_tab(call):
    """A tab of its own, and afterwards the browser is where it was."""
    tabs = "mcp__playwright__browser_tabs"
    async with browser_lock:
        before = await asyncio.wait_for(call(tabs, {"action": "list"}), timeout=60)
        at = re.search(r"- (\d+): \(current\)", str(before.get("content")))
        opened = (await asyncio.wait_for(call(tabs, {"action": "new"}), timeout=60)).get("ok")
        try:
            yield
        finally:
            if opened:
                try:
                    await asyncio.wait_for(call(tabs, {"action": "close"}), timeout=60)
                    if at:
                        await asyncio.wait_for(call(tabs, {"action": "select", "index": int(at.group(1))}), timeout=60)
                except Exception as exc:  # noqa: BLE001 - the page was read; the browser tidies up when it ends
                    logger.info("the tab stays open: %s", type(exc).__name__)


# Scrolls until nothing more is loaded, then hands over what a program needs of the page as small HTML: its title, the data it carries
# for programs, its dates, every link and the text. It clicks nothing and fills in nothing.
_SCROLLED = r"""async () => {
  let height = 0, still = document.contentType.includes('html') ? 0 : 2;   // a file shown as text or picture loads nothing more, and where it is shown sandboxed no timer ever ends
  for (let i = 0; i < 12 && still < 2; i++) {
    window.scrollTo(0, document.body.scrollHeight);
    await new Promise(r => setTimeout(r, 700));
    still = document.body.scrollHeight === height ? still + 1 : 0; height = document.body.scrollHeight;
  }
  window.scrollTo(0, 0);
  const safe = t => String(t || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
  const all = q => [...document.querySelectorAll(q)];
  const title = '<title>' + safe(document.title) + '</title>';
  const data = all('script[type="application/ld+json"]').map(x => '<script type="application/ld+json">' + x.textContent + '</' + 'script>').join('');
  const meta = all('meta[property="article:published_time"], link[rel~="next"]').map(x => x.outerHTML).join('');
  const links = all('a[href]').map(a => '<a' + (a.rel ? ' rel="' + safe(a.rel) + '"' : '') + ' href="' + safe(a.href) + '">' + safe(a.innerText || a.getAttribute('aria-label')).slice(0, 160) + '</a>').join('');
  const pictures = all('img').filter(i => /^http/.test(i.currentSrc || i.src)).map(i => '<img src="' + safe(i.currentSrc || i.src) + '" alt="' + safe(i.alt) + '">').join('');
  const text = (document.querySelector('main') || document.body).innerText.split('\n').filter(x => x.trim()).map(x => '<p>' + safe(x) + '</p>').join('');
  return (title + data + meta + '<body><nav>' + links + '</nav>' + pictures + text + '</body>');
}"""


async def browser_html(url: str, picture: dict[str, Any] | None = None) -> str:
    """A page as the connected browser shows it, scrolled to its end. "" when there is no browser or it does not open.
    `picture` is filled with a picture of its beginning."""
    try:
        from agentoodle.integrations.mcp_bridge import mcp_bridge
    except Exception:  # noqa: BLE001
        return ""
    if not {f"mcp__playwright__browser_{x}" for x in ("navigate", "evaluate", "tabs")} <= set(mcp_bridge.external_tools):
        return ""
    try:
        async with _own_tab(mcp_bridge.call):
            await asyncio.wait_for(mcp_bridge.call("mcp__playwright__browser_navigate", {"url": url}), timeout=90)
            said = await asyncio.wait_for(mcp_bridge.call("mcp__playwright__browser_evaluate", {"function": _SCROLLED}), timeout=90)
            shot = "mcp__playwright__browser_take_screenshot"
            if picture is not None and shot in mcp_bridge.external_tools:
                try:
                    seen = await asyncio.wait_for(mcp_bridge.call(shot, {"type": "jpeg"}), timeout=60)
                    picture.update({k: seen[k] for k in ("images", "saved_images") if seen.get(k)})
                except Exception as exc:  # noqa: BLE001 - the text is there without it
                    logger.info("no picture of the page: %s", type(exc).__name__)
    except Exception as exc:  # noqa: BLE001 — the browser is a fallback
        logger.info("the browser did not read the page: %s", type(exc).__name__)
        return ""
    content = said.get("content") if isinstance(said, dict) else ""
    raw = "\n".join(str(c) for c in content) if isinstance(content, list) else str(content or "")
    at = raw.find('"', raw.find("### Result"))
    try:
        return str(json.JSONDecoder().raw_decode(raw[at:])[0]) if at >= 0 else ""
    except ValueError:
        return ""


async def browser_text(url: str, sem: asyncio.Semaphore | None = None) -> str:
    """The text of a page in the connected browser (one page at a time: it is one browser)."""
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

