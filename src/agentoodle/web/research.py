"""Web research the way chat assistants do it: search (web + news feeds), collect the result URLs, read every page in
parallel, and hand back clean excerpts with title, source, date and URL so the answer can cite each fact.

Used by the single `web` tool (actions: research, news, search, fetch, crawl). No API key needed: news comes from the
public Bing News and Google News RSS feeds, web results from the configured search engines.
"""
from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx

from agentoodle.web import service as web

NEWS_WORDS = re.compile(r"\b(news|latest|today|todays|today's|this week|breaking|headlines?|current events?|recent|update[sd]?|"
                        r"announce[sd]?|happening|right now|yesterday|2025|2026|2027|election|match|score|stock|market|price)\b", re.I)


def _date(text: str | None) -> str | None:
    if not text:
        return None
    try:
        return parsedate_to_datetime(text).isoformat()
    except (TypeError, ValueError):
        return text


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", web._text(text or "")).strip()


async def news_feeds(query: str, limit: int = 20, region: str = "IN") -> list[dict[str, Any]]:
    """Headlines from Bing News and Google News RSS (no key). Bing links resolve to the publisher's own URL."""
    items: list[dict[str, Any]] = []
    feeds = [
        ("bing_news", f"https://www.bing.com/news/search?q={quote_plus(query)}&format=rss&count=30"),
        ("google_news", f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-{region}&gl={region}&ceid={region}:en"),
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
            if name == "google_news" and " - " in title:
                title = title.rsplit(" - ", 1)[0]
            items.append({"title": title, "url": link, "source": _clean(source), "published": _date(item.findtext("pubDate")),
                          "snippet": _clean(item.findtext("description") or "")[:400], "via": name})
    return items[: limit * 2]


def _key(item: dict[str, Any]) -> str:
    return re.sub(r"[^a-z0-9]+", "", (item.get("title") or "").lower())[:60] or item.get("url", "")


def _excerpt(text: str, query: str, size: int) -> str:
    """The most query-relevant part of a page, not just its first lines (which are often menus)."""
    text = re.sub(r"\n{2,}", "\n", text or "")
    paras = [p.strip() for p in text.split("\n") if len(p.strip()) > 60]
    if not paras:
        return text[:size]
    terms = {t for t in re.findall(r"[a-z0-9]{3,}", query.lower())}
    ranked = sorted(paras, key=lambda p: -sum(p.lower().count(t) for t in terms))
    out, total = [], 0
    for p in ranked[:8]:
        out.append(p)
        total += len(p)
        if total >= size:
            break
    order = {p: i for i, p in enumerate(paras)}
    return "\n".join(sorted(out, key=lambda p: order.get(p, 0)))[:size]


async def _read(item: dict[str, Any], query: str, chars: int, sem: asyncio.Semaphore) -> dict[str, Any]:
    async with sem:
        try:
            page = await asyncio.wait_for(web.web_fetch(item["url"], max_chars=20000), timeout=15)
        except Exception as exc:  # noqa: BLE001 — a page that fails keeps its snippet
            return {**item, "read": False, "read_error": type(exc).__name__}
    text = (page.get("text") or page.get("json") or "") if page.get("ok") else ""
    if len(text) < 400:  # blocked or a JavaScript page: read it with the real browser (Playwright MCP) we already run
        browsed = await browser_text(item["url"], sem)
        if browsed:
            text, page = browsed, {"ok": True, "url": item["url"]}
    if not text:
        return {**item, "read": False, "read_error": page.get("error") or "empty page"}
    excerpt = _excerpt(text, query, chars)
    published = item.get("published")
    if not published:
        m = re.search(r"\b(20\d\d-\d\d-\d\d)\b", text[:3000])
        published = m.group(1) if m else None
    return {**item, "url": page.get("url") or item["url"], "title": item.get("title") or page.get("title"),
            "published": published, "excerpt": excerpt, "read": bool(excerpt)}


_browser_lock = asyncio.Lock()


async def browser_text(url: str, sem: asyncio.Semaphore | None = None) -> str:
    """Open a page in the connected Playwright browser and return its text (one page at a time: it is one browser)."""
    try:
        from agentoodle.integrations.mcp_bridge import mcp_bridge
    except Exception:  # noqa: BLE001
        return ""
    if "mcp__playwright__browser_navigate" not in mcp_bridge.external_tools:
        return ""
    async with _browser_lock:
        try:
            await asyncio.wait_for(mcp_bridge.call("mcp__playwright__browser_navigate", {"url": url}), timeout=25)
            snap = await asyncio.wait_for(mcp_bridge.call("mcp__playwright__browser_snapshot", {}), timeout=20)
        except Exception:  # noqa: BLE001 — the browser is a fallback
            return ""
    raw = str(snap.get("text") or snap.get("content") or snap)
    lines = [re.sub(r"^[\s-]*(\w+\s)?", "", ln).strip() for ln in raw.splitlines()]
    texts = [re.sub(r"\[ref=\w+\].*$", "", ln).strip(' "') for ln in lines]
    return "\n".join(t for t in texts if len(t) > 40)


async def research(query: str, max_items: int = 10, news: bool | None = None, read_pages: bool = True,
                   chars_per_page: int = 1200, site: str | None = None) -> dict[str, Any]:
    """Search + read. Returns at least `max_items` sources when the web has them, each with an excerpt to cite."""
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    max_items = max(3, min(int(max_items or 10), 25))
    news = bool(NEWS_WORDS.search(query)) if news is None else news     # word list only for callers that do not decide
    tasks = [web.web_search(query, max_results=20, site=site)]
    if news and not site:
        tasks.append(news_feeds(re.sub(r"\b(latest|news|today'?s?|headlines?)\b", "", query, flags=re.I).strip() or query))
    results = await asyncio.gather(*tasks, return_exceptions=True)
    pool: list[dict[str, Any]] = []
    engine = None
    search = results[0]
    if isinstance(search, dict) and search.get("ok"):
        engine = search.get("engine")
        pool += [{"title": r.get("title"), "url": r.get("url"), "snippet": r.get("snippet"), "source": urlparse(r.get("url") or "").netloc,
                  "via": engine} for r in search.get("results", []) if r.get("url")]
    if len(results) > 1 and isinstance(results[1], list):
        pool = results[1] + pool  # fresh, dated headlines first for news questions
    seen, unique = set(), []
    per_domain: dict[str, int] = {}
    for item in pool:
        k, dom = _key(item), urlparse(item.get("url") or "").netloc
        if not item.get("url") or k in seen or per_domain.get(dom, 0) >= 3:
            continue
        seen.add(k)
        per_domain[dom] = per_domain.get(dom, 0) + 1
        unique.append(item)
    candidates = unique[: max_items + 6]  # a few spares: some pages refuse bots
    if read_pages and candidates:
        sem = asyncio.Semaphore(8)
        candidates = await asyncio.gather(*(_read(i, query, chars_per_page, sem) for i in candidates))
        candidates = sorted(candidates, key=lambda i: not i.get("read"))
    if news:
        candidates = sorted(candidates, key=lambda i: i.get("published") or "", reverse=True)
        candidates = sorted(candidates, key=lambda i: not i.get("read"))
    items = candidates[:max_items]
    for n, item in enumerate(items, 1):
        item["n"] = n
    return {"ok": bool(items), "query": query, "mode": "news" if news else "web", "engine": engine,
            "retrieved_at": datetime.now().astimezone().isoformat(timespec="minutes"),
            "count": len(items), "read_count": sum(1 for i in items if i.get("read")), "items": items,
            "how_to_answer": "Answer from these sources only. Cite each fact with its number [n] and list the sources (title, "
                             "source, date, URL) at the end. Give every item the user asked for; say if a page could not be read.",
            **({} if items else {"error": "No results. Try other words, or action 'fetch' with a known URL."})}
