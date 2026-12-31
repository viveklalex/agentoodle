"""Web search, fetch, crawl and job search for agents.

Engines you have a key for (Brave, Tavily, Exa) are tried first, in order; then the services that search for agents and need no key
(Exa, Parallel); then the other free sources (your own SearXNG, DuckDuckGo, Marginalia, the public news feeds, Wikipedia). Those of one
kind are asked at the same time and their answers are put together. A source that refuses (robot check, rate limit) or hangs is left
alone for a while, never worked around: the agent is told which other ways there are, and chooses. Saved websites restrict
searches (`site:`) and are the allow-list for crawling. Robots.txt is respected; every call is bounded.
Secrets (API keys) are encrypted with the platform key and never returned by the API.
"""
from __future__ import annotations

import asyncio
import html as htmllib
import ipaddress
import json
import os
import re
import time
from io import BytesIO
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse
from urllib.parse import urljoin as _join
from urllib.robotparser import RobotFileParser

import httpx

from agentoodle.files import pdf

BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/126.0 Safari/537.36")
BOT_UA = "AgentoodleLocal/0.1 (self-hosted agent platform; +http://localhost)"
TIMEOUT = httpx.Timeout(20.0, connect=10.0)

PROVIDERS: list[dict[str, Any]] = [
    {"id": "brave", "name": "Brave Search API", "kind": "search", "needs": "api_key", "free": "free tier (2,000 queries/month)",
     "site": "https://brave.com/search/api/", "default": False},
    {"id": "tavily", "name": "Tavily", "kind": "search", "needs": "api_key", "free": "free tier (1,000 credits/month)",
     "site": "https://tavily.com", "default": False},
    {"id": "exa", "name": "Exa", "kind": "search", "needs": "api_key", "free": "free credits, meaning-based search",
     "site": "https://exa.ai", "default": False},
    {"id": "searxng", "name": "SearXNG (self-hosted)", "kind": "search", "needs": "url", "free": "open source, comes with the platform",
     "site": "https://docs.searxng.org", "default": False},
    {"id": "exa_free", "name": "Exa for agents", "kind": "search", "needs": None, "free": "no key, free rate limit", "default": True,
     "site": "https://docs.exa.ai/reference/exa-mcp", "mcp": "https://mcp.exa.ai/mcp"},
    {"id": "parallel_free", "name": "Parallel Search for agents", "kind": "search", "needs": None, "free": "no key, free rate limit", "default": True,
     "site": "https://docs.parallel.ai/integrations/mcp/search-mcp", "mcp": "https://search.parallel.ai/mcp"},
    {"id": "duckduckgo", "name": "DuckDuckGo", "kind": "search", "needs": None, "free": "no key (may rate-limit)", "default": True},
    {"id": "marginalia", "name": "Marginalia Search", "kind": "search", "needs": None, "free": "public API, no key", "default": True,
     "site": "https://marginalia-search.com"},
    {"id": "mwmbl", "name": "Mwmbl", "kind": "search", "needs": None, "free": "open-source, non-profit index with a public API, no key", "default": True,
     "site": "https://mwmbl.org"},
    {"id": "news", "name": "News feed (Bing News)", "kind": "search", "needs": None, "free": "public feed, no key", "default": True},
    {"id": "wikipedia", "name": "Wikipedia", "kind": "knowledge", "needs": None, "free": "no key", "default": True},
    {"id": "jina_reader", "name": "Jina Reader", "kind": "fetch", "needs": None, "free": "no key (rate-limited)", "default": False,
     "site": "https://jina.ai/reader"},
    {"id": "crawler", "name": "Built-in site crawler", "kind": "crawl", "needs": None, "free": "built-in, respects robots.txt", "default": True},
    {"id": "nutch", "name": "Apache Nutch", "kind": "crawl", "needs": "url", "free": "open source crawl engine (run it yourself)",
     "site": "https://nutch.apache.org", "default": False},
]
KEYED = {p["id"] for p in PROVIDERS if p["needs"] == "api_key"}
MCP_SERVERS = [
    {"name": "brave-search", "title": "Brave Search MCP (official)", "command": "npx", "args": ["-y", "@brave/brave-search-mcp-server"],
     "env": ["BRAVE_API_KEY"], "site": "https://github.com/brave/brave-search-mcp-server"},
    {"name": "fetch", "title": "Fetch MCP (MCP reference server)", "command": "uvx", "args": ["mcp-server-fetch"], "env": [],
     "site": "https://github.com/modelcontextprotocol/servers/tree/main/src/fetch"},
    {"name": "tavily", "title": "Tavily MCP (official)", "command": "npx", "args": ["-y", "tavily-mcp"], "env": ["TAVILY_API_KEY"],
     "site": "https://github.com/tavily-ai/tavily-mcp"},
    {"name": "exa", "title": "Exa MCP (official)", "command": "npx", "args": ["-y", "exa-mcp-server"], "env": ["EXA_API_KEY"],
     "site": "https://github.com/exa-labs/exa-mcp-server"},
    {"name": "wikipedia", "title": "Wikipedia MCP (community)", "command": "uvx", "args": ["wikipedia-mcp"], "env": [],
     "site": "https://github.com/Rudra-ravi/wikipedia-mcp"},
]
CONFIGURED = ["brave", "tavily", "exa"]                                   # yours: asked first, one after the other
FOR_AGENTS = [p["id"] for p in PROVIDERS if p.get("mcp")]                 # made for programs like this one: asked next, together
FREE = ["searxng", "duckduckgo", "marginalia", "mwmbl", "wikipedia", "news"]              # asked together
OTHER_WAYS = ("A search that finds nothing is not the end; choose what fits: other words; the sites you know that have such things (shops, official pages, "
              "boards), whose own search or lists you fetch or crawl, with look=true where a page needs a real browser; Wikipedia, which names the official site of "
              "nearly everything; or, with the screen, the person's own browser: search there with DuckDuckGo or Google as the person would and open the results one by "
              "one. A page that asks whether you are a robot has said no: do not answer it, go another way or tell the person.")
GOOD_ENOUGH_SECONDS = 4.0      # with answers in hand, slower free sources are not waited for any longer
REST_SECONDS = 900             # how long a source that refused or hung is left alone


# ---------------------------------------------------------------- configuration
def load_config(db=None) -> dict[str, Any]:
    from agentoodle.db import SessionLocal
    from agentoodle.models import PlatformSetting

    own = db is None
    db = db or SessionLocal()
    try:
        row = db.get(PlatformSetting, "web_search")
        secret_row = db.get(PlatformSetting, "web_search_secrets")
        cfg = dict(row.value) if row else {}
        from agentoodle.plugins.service import decrypt_env

        secrets = decrypt_env((secret_row.value or {}).get("blob")) if secret_row else {}
    finally:
        if own:
            db.close()
    enabled = {p["id"]: p["default"] for p in PROVIDERS}
    enabled.update(cfg.get("enabled") or {})
    # The platform's own SearXNG (docker-compose) is used unless the owner switched it off or named another one.
    bundled = os.environ.get("SEARXNG_URL", "").rstrip("/")
    if bundled and "searxng" not in (cfg.get("enabled") or {}):
        enabled["searxng"] = True
    return {"enabled": enabled, "searxng_url": cfg.get("searxng_url") or bundled, "nutch_url": cfg.get("nutch_url") or "",
            "sites": cfg.get("sites") or [], "secrets": secrets}


def public_config(db) -> dict[str, Any]:
    cfg = load_config(db)
    keys = {k: ("****" + v[-4:]) if v else None for k, v in cfg["secrets"].items()}
    return {"providers": [{**p, "enabled": bool(cfg["enabled"].get(p["id"])),
                           "configured": p["needs"] is None or (p["needs"] == "api_key" and bool(cfg["secrets"].get(p["id"])))
                           or (p["needs"] == "url" and bool(cfg.get(f"{p['id']}_url"))),
                           "key_hint": keys.get(p["id"])} for p in PROVIDERS],
            "searxng_url": cfg["searxng_url"], "nutch_url": cfg["nutch_url"], "sites": cfg["sites"], "mcp_servers": MCP_SERVERS}


def save_config(db, patch: dict[str, Any]) -> dict[str, Any]:
    from sqlalchemy.orm.attributes import flag_modified

    from agentoodle.models import PlatformSetting
    from agentoodle.plugins.service import encrypt_env

    row = db.get(PlatformSetting, "web_search") or PlatformSetting(key="web_search", value={})
    value = dict(row.value or {})
    if "enabled" in patch:
        value["enabled"] = {**(value.get("enabled") or {}), **{k: bool(v) for k, v in patch["enabled"].items()}}
    for field in ("searxng_url", "nutch_url"):
        if field in patch:
            url = str(patch[field] or "").strip().rstrip("/")
            if url and not re.match(r"^https?://", url):
                raise ValueError(f"{field} must start with http:// or https://")
            value[field] = url
    if "sites" in patch:
        sites = []
        for item in patch["sites"] or []:
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            if not re.match(r"^https?://", url):
                url = "https://" + url
            host = urlparse(url).netloc.lower()
            if not host:
                raise ValueError(f"Not a website: {item.get('url')}")
            sites.append({"url": url, "host": host, "label": str(item.get("label") or host)[:80],
                          "mode": item.get("mode") if item.get("mode") in {"search", "crawl", "both"} else "both",
                          "max_pages": max(1, min(int(item.get("max_pages") or 15), 100))})
        value["sites"] = sites
    row.value = value
    flag_modified(row, "value")
    db.add(row)
    if patch.get("secrets"):
        from agentoodle.plugins.service import decrypt_env

        srow = db.get(PlatformSetting, "web_search_secrets") or PlatformSetting(key="web_search_secrets", value={})
        current = decrypt_env((srow.value or {}).get("blob"))
        for key, val in patch["secrets"].items():
            if key in KEYED:
                if val:
                    current[key] = str(val).strip()
                else:
                    current.pop(key, None)
        srow.value = {"blob": encrypt_env(current)}
        flag_modified(srow, "value")
        db.add(srow)
    db.commit()
    return public_config(db)


# ---------------------------------------------------------------- helpers
# A ">" inside a quoted attribute does not end the tag: page code leaked into the text.
_TAG = re.compile(r"""<(?:[^<>"']|"[^"]*"|'[^']*')*>|<[^>]+>""")


def _text(fragment: str) -> str:
    fragment = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", fragment or "", flags=re.S | re.I)
    fragment = re.sub(r"<br\s*/?>|</p>|</div>|</li>|</h\d>|</tr>", "\n", fragment, flags=re.I)
    out = []
    # Code stands as it was written: its colours are tags too, and a blank for each made "max [ T ]( args" of "max[T](args" (seen live: the
    # agent copied it right and was told that it stands nowhere), and Python lost its indentation.
    for piece in re.split(r"(<pre\b[^>]*>.*?</pre>|<code\b[^>]*>.*?</code>)", fragment, flags=re.S | re.I):
        if piece[:4].lower() == "<pre":
            out.append("\n" + htmllib.unescape(_TAG.sub("", piece)).replace("\r", "") + "\n")
        elif piece[:5].lower() == "<code":
            out.append(re.sub(r"\s+", " ", htmllib.unescape(_TAG.sub("", piece))))
        else:
            out.append(re.sub(r"[ \t\r\f\v]+", " ", htmllib.unescape(_TAG.sub(" ", piece))))
    return re.sub(r"\n\s*\n+", "\n", "".join(out)).strip()


async def _get(client: httpx.AsyncClient, url: str, **kw) -> httpx.Response:
    return await client.get(url, follow_redirects=True, **kw)


# ---------------------------------------------------------------- search engines
class Refused(RuntimeError):
    """The source does not want to answer now."""


async def _brave(client, q, n, cfg):
    r = await _get(client, "https://api.search.brave.com/res/v1/web/search", params={"q": q, "count": n},
                   headers={"X-Subscription-Token": cfg["secrets"]["brave"], "Accept": "application/json"})
    r.raise_for_status()
    return [{"title": i.get("title"), "url": i.get("url"), "snippet": _text(i.get("description") or "")}
            for i in (r.json().get("web") or {}).get("results", [])[:n]]


async def _tavily(client, q, n, cfg):
    r = await client.post("https://api.tavily.com/search", json={"api_key": cfg["secrets"]["tavily"], "query": q, "max_results": n})
    r.raise_for_status()
    return [{"title": i.get("title"), "url": i.get("url"), "snippet": i.get("content") or ""} for i in r.json().get("results", [])]


async def _exa(client, q, n, cfg):
    r = await client.post("https://api.exa.ai/search", headers={"x-api-key": cfg["secrets"]["exa"]},
                          json={"query": q, "numResults": n, "contents": {"text": {"maxCharacters": 400}}})
    r.raise_for_status()
    return [{"title": i.get("title"), "url": i.get("url"), "snippet": " · ".join(x for x in (i.get("publishedDate"), i.get("text")) if x)}
            for i in r.json().get("results", [])[:n]]


async def _searxng(client, q, n, cfg):
    r = await _get(client, f"{cfg['searxng_url']}/search", params={"q": q, "format": "json", "categories": "general,it"}, headers={"User-Agent": BOT_UA})
    r.raise_for_status()
    return [{"title": i.get("title"), "url": i.get("url"), "snippet": i.get("content") or ""} for i in r.json().get("results", [])[:n] if urlparse(i.get("url") or "").netloc]


_served: dict[str, tuple[str, dict[str, Any]]] = {}     # address of a search service -> its session and its search tool


async def _mcp(client: httpx.AsyncClient, url: str, method: str, params: dict[str, Any], session: str = "", number: int | None = 1) -> tuple[str, dict[str, Any]]:
    """One message to a service that speaks MCP over HTTP: (session, result)."""
    r = await client.post(url, json={"jsonrpc": "2.0", "method": method, "params": params, **({"id": number} if number is not None else {})},
                          headers={"Accept": "application/json, text/event-stream", **({"Mcp-Session-Id": session} if session else {})})
    r.raise_for_status()
    said: dict[str, Any] = {}
    for line in [r.text] if r.text.lstrip().startswith("{") else [x[5:] for x in r.text.splitlines() if x.startswith("data:")]:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        said = message if "result" in message or "error" in message else said
    if said.get("error"):
        raise Refused(str(said["error"].get("message") or said["error"])[:300])
    return r.headers.get("mcp-session-id") or session, said.get("result") or {}


def _pages(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The pages in a service's answer, whether it sends data or text. All it says about a page is kept."""
    said = "\n".join(str(x.get("text") or "") for x in result.get("content") or [])
    data = result.get("structuredContent")
    if not data:
        try:
            data = json.loads(said)
        except ValueError:
            data = None
    found: list[dict[str, Any]] = []

    def walk(x: Any) -> None:
        if isinstance(x, dict) and str(x.get("url") or "").startswith("http") and len(x) > 1:
            told = [v for k, v in x.items() if k not in ("url", "title")]
            text = "\n".join(str(y) for v in told for y in (v if isinstance(v, list) else [v]) if y and isinstance(y, (str, int, float)))
            found.append({"title": str(x.get("title") or x["url"]), "url": x["url"], "snippet": text})
        elif isinstance(x, (dict, list)):
            for y in x.values() if isinstance(x, dict) else x:
                walk(y)

    walk(data)
    if not found:
        for block in re.split(r"\n(?=Title: )", "\n" + said):
            m = re.search(r"^URL: (https?://\S+)$", block, flags=re.M)
            if m:
                title = re.search(r"^Title: (.*)$", block, flags=re.M)
                found.append({"title": title.group(1).strip() if title else m.group(1), "url": m.group(1), "snippet": block[m.end():].strip().rstrip("-").strip()})
    return found


def _for_agents(name: str):
    """A search service that speaks MCP. What it wants to be told is read from its own description, so another one needs its address only."""
    url = next(p["mcp"] for p in PROVIDERS if p["id"] == name)

    async def search(client, q, n, cfg):
        if url not in _served:
            session, _ = await _mcp(client, url, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "mcp-client", "version": "1.0"}})
            await _mcp(client, url, "notifications/initialized", {}, session, None)
            _, listed = await _mcp(client, url, "tools/list", {}, session, 2)
            _served[url] = session, next(t for t in listed.get("tools") or [] if "search" in str(t.get("name")))
        session, tool = _served[url]
        form = tool.get("inputSchema") or {}
        kinds = {k: ((form.get("properties") or {}).get(k) or {}).get("type") for k in form.get("required") or []}
        try:
            _, result = await _mcp(client, url, "tools/call", {"name": tool["name"], "arguments": {k: [q] if kind == "array" else q for k, kind in kinds.items()}}, session, 3)
        except Exception:
            _served.pop(url, None)            # its session may have ended: begin anew next time
            raise
        if result.get("isError"):
            raise Refused(" ".join(str(x.get("text") or "") for x in result.get("content") or [])[:300])
        return _pages(result)[:n]
    return search


PACE = 3.0                                # seconds between two searches limited to a time
_timed: dict[str, float] = {"next": 0.0}


async def _duckduckgo(client, q, n, cfg):
    r = await client.post("https://html.duckduckgo.com/html/", data={"q": q}, headers={"User-Agent": BROWSER_UA}, follow_redirects=True)
    if r.status_code != 200:                 # 202 is its robot check: a no, not something to get around
        raise Refused(f"DuckDuckGo answered HTTP {r.status_code} (bot check / rate limited)")
    out = []
    for href, title, snippet in re.findall(r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>.*?class="result__snippet"[^>]*>(.*?)</a>', r.text, flags=re.S):
        url = parse_qs(urlparse(htmllib.unescape(href)).query).get("uddg", [href])[0]
        out.append({"title": _text(title), "url": url, "snippet": _text(snippet)})
    return out[:n]


async def _marginalia(client, q, n, cfg):
    r = await _get(client, f"https://api.marginalia.nu/public/search/{quote_plus(q)}", params={"count": n}, headers={"User-Agent": BOT_UA})
    r.raise_for_status()
    return [{"title": i.get("title"), "url": i.get("url"), "snippet": i.get("description") or ""} for i in r.json().get("results", [])[:n]]


async def _mwmbl(client, q, n, cfg):
    r = await _get(client, "https://api.mwmbl.org/api/v1/search/", params={"s": q}, headers={"User-Agent": BOT_UA})
    r.raise_for_status()
    said = lambda parts: "".join(str(p.get("value") or "") for p in parts or [])  # noqa: E731
    return [{"title": said(i.get("title")), "url": i.get("url"), "snippet": said(i.get("extract"))} for i in r.json()[:n]]


async def _wikipedia(client, q, n, cfg):
    asked = await asyncio.gather(*[wikipedia_search(x, 3) for x in dict.fromkeys([cfg.get("subject") or q, q])], return_exceptions=True)
    found = [i for r in asked if isinstance(r, dict) for i in r.get("results", [])]
    if not found and isinstance(asked[0], Exception):
        raise asked[0]
    # The article on the subject itself holds the facts, whether or not its first lines repeat the question.
    return [{"title": i["title"], "url": i["url"], "snippet": (i.get("summary") or i.get("snippet") or ""),
             **({"on_subject": True} if cfg.get("subject") and k == 0 else {})} for k, i in enumerate(found)]


async def _news(client, q, n, cfg):
    from agentoodle.web.research import news_feeds
    return [{"title": i["title"], "url": i["url"], "snippet": " · ".join(x for x in (i.get("source"), i.get("published"), i.get("snippet")) if x)}
            for i in (await news_feeds(q, n))[:n]]


ENGINES = {"brave": _brave, "tavily": _tavily, "exa": _exa, "searxng": _searxng, "duckduckgo": _duckduckgo, "marginalia": _marginalia, "mwmbl": _mwmbl,
           "wikipedia": _wikipedia, "news": _news, **{name: _for_agents(name) for name in FOR_AGENTS}}
_resting: dict[str, float] = {}
_slow: dict[str, int] = {}


def _fits(query: str, results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The results that are about the question: free sources sometimes answer a different one."""
    terms = {t for t in re.findall(r"[a-z0-9+#]{3,}", query.lower()) if t not in {"the", "and", "for", "with", "jobs"}}
    if not terms:
        return results
    return [r for r in results if r.get("url") and (r.get("on_subject") or
            sum(t in f"{r.get('title', '')} {r.get('snippet', '')} {r.get('url', '')}".lower() for t in terms) >= max(1, (len(terms) + 1) // 2))]


async def _ask_free(client: httpx.AsyncClient, names: list[str], query: str, q: str, n: int, cfg: dict[str, Any],
                    errors: list[str], hosts: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """Every free source at once. Best results of each source first, no page twice."""
    async def one(name: str) -> list[dict[str, Any]]:
        try:
            found = await ENGINES[name](client, q, n, cfg)
        except Exception as exc:  # noqa: BLE001 - one source failing is normal
            status = getattr(getattr(exc, "response", None), "status_code", 0)
            if isinstance(exc, (Refused, httpx.TimeoutException)) or status in {403, 429}:
                _resting[name] = time.monotonic() + REST_SECONDS
            errors.append(f"{name}: {(str(exc) or type(exc).__name__)[:160]}")
            return []
        fitting = found if name in FOR_AGENTS else _fits(query, found)           # those search by meaning: other words are no fault
        if hosts:                                                                # asked for one site: a page of another is no answer
            fitting = [r for r in fitting if any(("." + (urlparse(r["url"]).hostname or "")).endswith("." + h.removeprefix("www.")) for h in hosts)]
        if not fitting:
            errors.append(f"{name}: " + ("results did not match the query" if found else "no results"))
        return fitting

    tasks = {name: asyncio.create_task(one(name)) for name in names}
    try:
        await asyncio.wait(tasks.values(), timeout=GOOD_ENOUGH_SECONDS)
        for name, t in tasks.items():                       # too slow twice in a row: not waited for next time
            _slow[name] = _slow.get(name, 0) + 1 if not t.done() else 0
            if _slow[name] >= 2:
                _resting[name], _slow[name] = time.monotonic() + REST_SECONDS, 0
        late = [t for t in tasks.values() if not t.done()]
        while late and not any(t.done() and t.result() for t in tasks.values()):
            await asyncio.wait(late, return_when=asyncio.FIRST_COMPLETED)
            late = [t for t in late if not t.done()]
    finally:
        for t in tasks.values():
            t.cancel()
    lists = {name: t.result() for name, t in tasks.items() if t.done() and not t.cancelled() and t.result()}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i in range(max((len(x) for x in lists.values()), default=0)):
        for name, x in lists.items():
            if i < len(x) and x[i]["url"].split("#")[0].rstrip("/") not in seen:
                seen.add(x[i]["url"].split("#")[0].rstrip("/"))
                out.append({**x[i], "from": name})
    return list(lists), out[:n]


def _usable(engine: str, cfg: dict[str, Any]) -> bool:
    if not cfg["enabled"].get(engine):
        return False
    if engine in KEYED:
        return bool(cfg["secrets"].get(engine))
    if engine == "searxng":
        return bool(cfg["searxng_url"])
    return True


_FUNCTION_WORDS = set("a an and are as at be by did do does for from has have how in is it of on or that the their this to was were what when where "
                      "which who why will with".split())


def _broader(query: str) -> list[str]:
    """The same search with fewer words: people and agents put what matters first. Two thirds of the words, then three."""
    words = [w for w in query.split() if w.lower().strip("?,.") not in _FUNCTION_WORDS]
    out = []
    for size in (min(6, len(words) * 2 // 3), 3):
        shorter = " ".join(words[:size])
        if 2 <= size < len(words) and shorter not in out:
            out.append(shorter)
    return out


async def web_search(query: str, max_results: int = 8, site: str | None = None, engine: str | None = None,
                     saved_sites_only: bool = False, subject: str = "") -> dict[str, Any]:
    """A search that finds nothing is asked again with fewer words, and says so. One search in three used to end empty because no page
    has all of ten words; of 16 such searches all found something this way."""
    first = await _search_once(query, max_results, site, engine, saved_sites_only, subject)
    if first["ok"] or "attempts" not in first:
        return first
    terms = set(re.findall(r"[a-z0-9+#]{3,}", query.lower())) - _FUNCTION_WORDS
    for shorter in _broader(query):
        found = await _search_once(shorter, max_results, site, engine, saved_sites_only, subject)
        if found["ok"]:
            near = lambda r: sum(t in f"{r.get('title', '')} {r.get('snippet', '')}".lower() for t in terms)  # noqa: E731
            found["results"] = [{**r, "rank": i + 1} for i, r in enumerate(sorted(found["results"], key=near, reverse=True))]
            return {**found, "asked": query, "note": f"No page matched all of “{query[:200]}”. These are for the broader search “{shorter}”: check that they are about what you need."}
    return first


async def _search_once(query: str, max_results: int, site: str | None, engine: str | None, saved_sites_only: bool, subject: str) -> dict[str, Any]:
    """`subject`: the thing the question is about ("Python"), for sources that are organised by subject and not by question."""
    cfg = {**load_config(), "subject": subject.strip()}
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "query is required"}
    n = max(1, min(int(max_results or 8), 20))
    named = re.findall(r"(?<!\S)site:(\S+)", query)          # written into the search itself
    query = re.sub(r"(?<!\S)site:\S+", " ", query).strip() or query
    hosts = [h.split("/")[0].lower() for h in named]
    if site:
        hosts = [urlparse(site if "://" in site else "https://" + site).netloc or site]
    elif saved_sites_only:
        hosts = [s["host"] for s in cfg["sites"] if s.get("mode") in {"search", "both"}]
    q = query + (f" site:{hosts[0]}" if len(hosts) == 1 else " (" + " OR ".join(f"site:{h}" for h in hosts) + ")" if hosts else "")
    order = [engine] if engine in ENGINES else CONFIGURED
    errors: list[str] = []
    started = time.monotonic()

    def answer(used: str, results: list[dict[str, Any]]) -> dict[str, Any]:
        return {"ok": True, "engine": used, "query": q, "latency_ms": round((time.monotonic() - started) * 1000),
                "results": [{**r, "rank": i + 1} for i, r in enumerate(results)]}

    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        for name in order:
            if not _usable(name, cfg):
                continue
            try:
                results = await ENGINES[name](client, q, n, cfg)
                if name in FREE:
                    results = _fits(query, results)
                if results:
                    return answer(name, results)
                errors.append(f"{name}: no results")
            except Exception as exc:  # noqa: BLE001 - try the next engine
                errors.append(f"{name}: {(str(exc) or type(exc).__name__)[:160]}")
        if engine not in ENGINES:
            about = ["wikipedia"] if cfg["subject"] else []            # the article on the subject itself, beside what the services find
            for kind in (FOR_AGENTS + about, FREE):
                free = [f for f in kind if _usable(f, cfg) and not (hosts and f == "wikipedia")]
                awake = [f for f in free if _resting.get(f, 0) <= time.monotonic()]
                errors += [f"{f}: resting after it refused or did not answer" for f in free if f not in awake]
                used, results = await _ask_free(client, awake, query, q, n, cfg, errors, hosts) if awake else ([], [])
                if results and used != about:
                    return answer("+".join(used), results)
    return {"ok": False, "query": q, "error": "No search engine returned results", "attempts": errors,
            "try_instead": ("Fewer words were tried too. " if len(query.split()) > 3 else "") + OTHER_WAYS}


async def wikipedia_search(query: str, max_results: int = 5) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=TIMEOUT, headers={"User-Agent": BOT_UA}) as client:
        r = await client.get("https://en.wikipedia.org/w/api.php", params={
            "action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": max(1, min(int(max_results or 5), 10))})
        r.raise_for_status()
        hits = r.json().get("query", {}).get("search", [])
        out = []
        for hit in hits:
            title = hit["title"]
            summary = ""
            try:
                s = await client.get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{quote_plus(title.replace(' ', '_'))}")
                if s.status_code == 200:
                    summary = s.json().get("extract", "")
            except httpx.HTTPError:
                pass
            out.append({"title": title, "url": f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}",
                        "snippet": _text(hit.get("snippet", "")), "summary": summary})
    return {"ok": True, "engine": "wikipedia", "results": out}


# ---------------------------------------------------------------- fetch & crawl
_robots: dict[str, tuple[float, RobotFileParser | None]] = {}


class Internal(httpx.RequestError):
    """An address inside this computer or its network, which a web page or a model must not be able to make us read."""


def _outside_only(cfg: dict[str, Any]):
    """Checks every request, redirects included. Sites the owner saved are theirs to open, wherever they are."""
    own = {str(x.get("host") or "").split(":")[0].lower() for x in cfg.get("sites") or []}

    async def check(request: httpx.Request) -> None:
        host = request.url.host.lower()
        if host in own:
            return
        try:
            found = await asyncio.get_running_loop().getaddrinfo(host, None)
        except OSError:
            return                                              # unknown host: the request itself reports it
        if any(not ipaddress.ip_address(f[4][0].split("%")[0]).is_global for f in found):
            raise Internal(f"{host} is an internal address; add it under saved websites to allow it", request=request)
    return check


async def _allowed(client: httpx.AsyncClient, url: str) -> bool:
    parts = urlparse(url)
    base = f"{parts.scheme}://{parts.netloc}"
    cached = _robots.get(base)
    if not cached or time.time() - cached[0] > 3600:
        parser = RobotFileParser()
        try:
            r = await client.get(base + "/robots.txt", headers={"User-Agent": BOT_UA}, follow_redirects=True)
            parser.parse(r.text.splitlines() if r.status_code == 200 else [])
        except httpx.HTTPError:
            parser.parse([])
        _robots[base] = cached = (time.time(), parser)
    return cached[1].can_fetch(BOT_UA, url) if cached[1] else True


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", (text or "").lower()))


GAP = "\n[... a part of the page is left out here; what follows belongs to another place on it ...]\n"


def relevant(text: str, query: str, size: int) -> str:
    """The beginning of a long page and the passages that share most words with the question, in the page's own order: a fact in
    a side box or halfway down was cut off when only the first part was read."""
    if len(text) <= size:
        return text
    blocks, now = [], ""
    for line in (piece for whole in text.split("\n") for piece in (whole[i:i + 900] for i in range(0, max(1, len(whole)), 900))):
        now += line + "\n"
        if len(now) > 400:
            blocks.append(now)
            now = ""
    blocks.append(now)
    terms = _terms(query)
    held = [terms & _terms(b) for b in blocks]
    rare = {t: 1 / (1 + sum(t in h for h in held)) for t in terms}
    ranked = sorted(range(1, len(blocks)), key=lambda i: -sum(rare[t] for t in held[i]))
    keep, used = {0}, len(blocks[0]) + len(GAP)
    for i in ranked:
        if used + len(blocks[i]) + len(GAP) <= size:
            keep.add(i)
            used += len(blocks[i]) + len(GAP)
    out, last = [], -1
    for i in sorted(keep):                    # what stood far apart must not look like one text: a motherboard's price was taken for the Raspberry Pi's (2026-12-25)
        out += [GAP] * (i != last + 1) + [blocks[i]]
        last = i
    return "".join(out) + GAP * (last != len(blocks) - 1)


def _part(text: str, max_chars: int | None, start: int = 0, find: str = "") -> dict[str, Any]:
    """The piece of a page that was asked for, and how to get the rest: a long page used to end where the first piece did, and what stood
    further down was filled in from memory."""
    max_chars = len(text) if max_chars is None else max_chars
    if find.strip():
        if not _terms(find) & _terms(text):
            return {"text": "", "note": f"None of these words is on the page: {find[:100]}", "truncated": True, "page_chars": len(text)}
        exact, low = [w.strip(".,;:()\"'`") for w in find.split()], text.lower()
        missing = [w for w in dict.fromkeys(exact) if w and w.lower() not in low]
        return {"text": relevant(text, find, max_chars), "truncated": len(text) > max_chars, "page_chars": len(text),
                "note": "The whole page was searched, whatever start says." + (f" Nowhere on it, written like this: {', '.join(missing)[:200]}" if missing else "")}
    start = max(0, start)
    end = start + max_chars
    return {"text": text[start:end], "truncated": len(text) > end,
            **({"page_chars": len(text), "next_start": end, "note": "This is only a part of the page. Read on with start, or give find the words you look for."} if len(text) > end else {})}


def _link(base: str, href: str) -> str:
    """The full address of a link; "" for one that is no address. One broken link on a page made the whole page unreadable ("Invalid IPv6 URL")."""
    try:
        full = _join(base, href)
        urlparse(full).port
        return full
    except ValueError:
        return ""


def _attr(tag: str, name: str) -> str:
    got = re.search(rf"\s{name}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))", tag, flags=re.I)
    return htmllib.unescape(next((g for g in got.groups() if g is not None), "")).strip() if got else ""


def _pictures(url: str, body: str) -> list[dict[str, str]]:
    """The pictures a page shows, each with its address and what the page says it is. They were dropped with the tags: a logo that stood on the page
    was then looked for at guessed addresses (2026-12-28)."""
    out: dict[str, dict[str, str]] = {}
    for tag in re.findall(r"<(?:img|source|meta|link)\b(?:[^>\"']|\"[^\"]*\"|'[^']*')*>", body, flags=re.I):
        kind, says = tag[1:5].lower(), _attr(tag, "alt")
        if kind == "meta":
            at, says = (_attr(tag, "content") if _attr(tag, "property").lower() == "og:image" else ""), "the page's preview picture"
        elif kind == "link":
            at, says = (_attr(tag, "href") if "icon" in _attr(tag, "rel").lower() else ""), "the site's icon"
        else:
            several = _attr(tag, "srcset") or _attr(tag, "data-srcset")
            at = (_attr(tag, "src") if not _attr(tag, "src").startswith("data:") else "") or _attr(tag, "data-src") or (several.split() or [""])[0].rstrip(",")
        full = _link(url, at) if at else ""
        if full.startswith("http") and not (full in out and out[full]["shows"]):
            out[full] = {"url": full, "shows": says}
    return list(out.values())


def _page(url: str, body: str, max_chars: int | None, start: int = 0, find: str = "") -> dict[str, Any]:
    title = re.search(r"<title[^>]*>(.*?)</title>", body, flags=re.S | re.I)
    name, whole = unquote(urlparse(url).fragment), body
    place = re.search(rf"<[^>]+\b(?:id|name)=[\"']{re.escape(name)}[\"']", body) if name else None
    if place:                                       # page#section: from that section on, as a browser shows it
        body = body[place.start():]
    main = re.search(r"<main[^>]*>(.*?)</main>", body, flags=re.S | re.I)
    articles = re.findall(r"<article[^>]*>(.*?)</article>", body, flags=re.S | re.I)
    # One article is the page's content; many are the cards of a list (a shop, a news page) and all of them count.
    text = _text(main.group(1) if main else "\n".join(articles) if articles
                 else re.sub(r"<(nav|footer|header|aside)[^>]*>.*?</\1>", " ", body, flags=re.S | re.I))
    # What the page states for programs (schema.org: name, price, date, author): it says of which thing a number is.
    data = [d for x in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", whole, flags=re.S | re.I) if len(d := " ".join(x.split())) > 2]
    links = []
    for href, label in re.findall(r'<a[^>]+href="([^"#]+)"[^>]*>(.*?)</a>', body, flags=re.S | re.I):
        full = _link(url, htmllib.unescape(href))
        if full.startswith("http"):
            links.append({"url": full, "text": _text(label)})
    return {"url": url, "title": _text(title.group(1)) if title else url, **_part(text, max_chars, start, find), **({"data_in_source": data} if data else {}),
            **({"pictures": pictures} if (pictures := _pictures(url, whole)) else {}), "links": links}


async def web_fetch(url: str, max_chars: int | None = None, reader: bool = False, start: int = 0, find: str = "") -> dict[str, Any]:
    if not re.match(r"^https?://", url or ""):
        return {"ok": False, "error": "url must start with http:// or https://"}
    max_chars = max(500, int(max_chars)) if max_chars else None                 # all of it, unless the caller wants less
    cfg = load_config()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, event_hooks={"request": [_outside_only(cfg)]}) as client:
            return await _fetch(client, url, max_chars, reader, cfg, start, find)
    except Internal as exc:
        return {"ok": False, "error": str(exc), "url": url}


async def _fetch(client: httpx.AsyncClient, url: str, max_chars: int | None, reader: bool, cfg: dict[str, Any], start: int = 0, find: str = "") -> dict[str, Any]:
    if reader or cfg["enabled"].get("jina_reader"):
        try:
            r = await client.get(f"https://r.jina.ai/{url}")
            if r.status_code == 200:
                return {"ok": True, "url": url, "via": "jina_reader", **_part(r.text, max_chars, start, find)}
        except httpx.HTTPError:
            pass
    if not await _allowed(client, url):
        return {"ok": False, "error": "robots.txt does not allow fetching this page", "url": url}
    r = await client.get(url, headers={"User-Agent": BROWSER_UA}, follow_redirects=True)
    if r.status_code == 403:  # some sites (e.g. Wikipedia) want an honest bot User-Agent
        r = await client.get(url, headers={"User-Agent": BOT_UA}, follow_redirects=True)
    # Whether a browser could show more than was read here: only of a web page, whose scripts may still fill it. A file is all there is, and an
    # address that does not exist stays so: each such one waited 90 s for a browser that had nothing to show (2026-12-28).
    page_like = "html" in r.headers.get("content-type", "html") or bool(re.search(rb"<html|<!doctype html", r.content[:2048], flags=re.I))
    if r.status_code in (404, 410):
        return {"ok": False, "error": f"HTTP {r.status_code}", "url": url, "whole": True,
                "note": "There is nothing at this address. A page or folder that lists what is there names the right one; do not try further names."
                        + (" If you have reason to think a browser shows something here, take look=true." if page_like else "")}
    if r.status_code >= 400:
        return {"ok": False, "error": f"HTTP {r.status_code}", "url": url}
    if r.content[:1024].lstrip().startswith(b"%PDF-"):          # by what it is, whatever it is called: its bytes used to be handed over as the text
        try:
            text, pages = await asyncio.to_thread(pdf.read, BytesIO(r.content))
        except Exception as exc:  # noqa: BLE001 - a broken or locked document is said to be one
            return {"ok": False, "error": f"This is a PDF that could not be read ({type(exc).__name__}: {str(exc)[:200]})", "url": str(r.url)}
        return {"ok": True, "url": str(r.url), "via": "pdf", "whole": True, "pages": pages, **_part(text, max_chars, start, find),
                **({} if text.strip() else {"note": "The pages of this PDF hold no text, only pictures."})}
    if r.headers.get("content-type", "").lower().startswith("image/"):      # said to show no picture, the address of a logo was opened five times in other ways (2026-12-31)
        return {"ok": True, "url": str(r.url), "via": "picture", "whole": True, "text": "", "pictures": [{"url": str(r.url), "shows": "this address is itself a picture"}],
                "note": f"This address is a picture ({r.headers['content-type'].split(';')[0]}, {len(r.content)} bytes). To show it to the person, put ![what it is]({r.url}) into the answer."}
    if "json" in r.headers.get("content-type", ""):
        return {"ok": True, "url": str(r.url), "whole": True, "json": r.text if max_chars is None else r.text[:max_chars], **({"truncated": True, "page_chars": len(r.text)} if max_chars and len(r.text) > max_chars else {})}
    page = _page(str(r.url).split("#")[0] + ("#" + url.split("#", 1)[1] if "#" in url else ""), r.text, max_chars, start, find)
    wanted = _terms(find)
    links = sorted(page["links"], key=lambda x: -len(wanted & _terms(f"{x['text']} {x['url']}"))) if wanted else page["links"]
    page["links"] = links
    return {"ok": True, **page, **({} if page_like else {"whole": True})}


async def web_crawl(url: str, max_pages: int | None = None, same_domain: bool = True, path_contains: str | None = None) -> dict[str, Any]:
    cfg = load_config()
    start = url if "://" in (url or "") else "https://" + (url or "")
    host = urlparse(start).netloc.lower()
    saved = next((s for s in cfg["sites"] if s["host"] == host and s.get("mode") in {"crawl", "both"}), None)
    limit = max_pages or (saved["max_pages"] if saved else 10)         # as many as the agent asks for; what is still open is named below
    listed, note = [], ""
    if cfg["enabled"].get("nutch") and cfg["nutch_url"] and same_domain and not path_contains:
        from agentoodle.web import nutch

        try:
            listed = await nutch.urls(cfg["nutch_url"], start, limit)
        except Exception as exc:  # noqa: BLE001 - the built-in crawler can still do it
            note = f"Apache Nutch could not crawl this site ({type(exc).__name__}: {str(exc)[:160]}); the built-in crawler was used."
    if not listed and not cfg["enabled"].get("crawler"):
        return {"ok": False, "error": "The built-in crawler is turned off (MCP & tools → Web search)"}
    queue, seen, pages, skipped = listed or [start], set(), [], 0
    async with httpx.AsyncClient(timeout=TIMEOUT, event_hooks={"request": [_outside_only(load_config())]}) as client:
        while queue and len(pages) < limit:
            current = queue.pop(0)
            if current in seen:
                continue
            seen.add(current)
            if not await _allowed(client, current):
                skipped += 1
                continue
            try:
                r = await client.get(current, headers={"User-Agent": BROWSER_UA}, follow_redirects=True)
            except httpx.HTTPError:
                continue
            if r.status_code >= 400 or "html" not in r.headers.get("content-type", "html"):
                continue
            page = _page(str(r.url), r.text, None)
            pages.append({k: page[k] for k in ("url", "title", "text")})
            for link in [] if listed else page["links"]:
                target = link["url"].split("#")[0]
                if same_domain and urlparse(target).netloc.lower() != host:
                    continue
                if path_contains and path_contains not in target:
                    continue
                if target not in seen and target not in queue and not re.search(r"\.(png|jpe?g|gif|pdf|zip|svg|css|js)(\?|$)", target, re.I):
                    queue.append(target)
            await asyncio.sleep(0.3)  # be polite
    return {"ok": True, "start": start, "pages": pages, "count": len(pages), "skipped_by_robots": skipped, "saved_site": bool(saved),
            "engine": "nutch" if listed else "built-in",
            **({"not_read_yet": [u for u in queue if u not in seen]} if queue else {}), **({"note": note} if note else {})}
