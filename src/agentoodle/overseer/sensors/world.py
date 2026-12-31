"""World awareness: GDELT 2.0 (essential), RSS/Atom, GitHub releases, Bluesky (medium).

Only items relevant to the owner's watch topics become events; the raw streams never reach the LLM. All text from
feeds is untrusted data (stored and shown, never executed or followed)."""
from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.db import PlatformSession
from agentoodle.overseer.events import emit
from agentoodle.overseer.models import SensorStatus, WatchTopic, WorldItem

log = logging.getLogger(__name__)
UA = {"User-Agent": "agentoodle-overseer/1.0"}
THRESHOLD = 0.5


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()[:1500]


def relevance(text: str, topic: WatchTopic) -> float:
    words = set(re.findall(r"[a-z0-9\.\-]{3,}", text.lower()))
    keys = [k.lower() for k in (topic.keywords or [])] or re.findall(r"[a-z0-9\.\-]{3,}", topic.topic.lower())
    if not keys:
        return 0.0
    # Keywords are alternatives (ollama OR llama.cpp): one distinctive hit = 0.5 (relevant), two = 1.0.
    # Prefix match so "release" also hits "releases".
    hits = sum(1 for k in keys if (" " in k and k in text.lower()) or any(w == k or w.startswith(k) for w in words))
    return round(min(1.0, hits / max(1, min(len(keys), 2))), 2)


def gdelt(topic: WatchTopic) -> list[dict[str, Any]]:
    q = " OR ".join(f'"{k}"' if " " in k else k for k in (topic.keywords or [topic.topic])[:6])
    r = httpx.get("https://api.gdeltproject.org/api/v2/doc/doc", params={"query": f"({q})" if " OR " in q else q, "mode": "ArtList",
                                                                         "format": "json", "maxrecords": 25, "timespan": "1d", "sort": "DateDesc"},
                  headers=UA, timeout=30)
    if r.status_code == 429:  # GDELT allows ~1 request / 5 s: back off, then retry (another poller may share the limit)
        import time
        for wait in (8, 20):
            time.sleep(wait)
            r = httpx.get(str(r.request.url), headers=UA, timeout=30)
            if r.status_code != 429:
                break
    r.raise_for_status()
    arts = (r.json() or {}).get("articles") or [] if r.text.strip().startswith("{") else []
    return [{"url": a.get("url"), "title": a.get("title", ""), "summary": f"{a.get('domain', '')} · {a.get('sourcecountry', '')} · tone {a.get('tone', '')}",
             "published": a.get("seendate"), "data": {"domain": a.get("domain"), "language": a.get("language")}} for a in arts if a.get("url")]


_BSKY: dict[str, Any] = {}


class NeedsSetup(RuntimeError):
    """A feed that cannot run until the owner configures it (shown as such, not as a failure)."""


def _bsky_token() -> str:
    """Bluesky search needs a signed-in account (since 2025). The owner creates an APP PASSWORD (Bluesky → Settings →
    Privacy and security → App passwords) and sets BLUESKY_HANDLE and BLUESKY_APP_PASSWORD in .env. Read-only use."""
    import os
    import time
    handle, pw = os.environ.get("BLUESKY_HANDLE", "").strip(), os.environ.get("BLUESKY_APP_PASSWORD", "").strip()
    if not handle or not pw:
        raise NeedsSetup("needs a Bluesky app password: set BLUESKY_HANDLE and BLUESKY_APP_PASSWORD in .env")
    if _BSKY.get("jwt") and time.time() - _BSKY.get("at", 0) < 3600:
        return _BSKY["jwt"]
    r = httpx.post("https://bsky.social/xrpc/com.atproto.server.createSession",
                   json={"identifier": handle, "password": pw}, headers=UA, timeout=20)
    r.raise_for_status()
    _BSKY.update(jwt=r.json()["accessJwt"], at=time.time())
    return _BSKY["jwt"]


def bluesky(topic: WatchTopic) -> list[dict[str, Any]]:
    q = (topic.keywords or [topic.topic])[0]   # search terms are ANDed: one distinctive keyword finds the most
    r = httpx.get("https://bsky.social/xrpc/app.bsky.feed.searchPosts", params={"q": q, "limit": 25, "sort": "latest"},
                  headers={**UA, "Authorization": f"Bearer {_bsky_token()}"}, timeout=20)
    r.raise_for_status()
    out = []
    for p in (r.json() or {}).get("posts") or []:
        rec = p.get("record") or {}
        handle = (p.get("author") or {}).get("handle", "")
        rkey = (p.get("uri") or "").rsplit("/", 1)[-1]
        out.append({"url": f"https://bsky.app/profile/{handle}/post/{rkey}", "title": _clean(rec.get("text", ""))[:200],
                    "summary": f"@{handle} · {p.get('likeCount', 0)} likes · {p.get('repostCount', 0)} reposts",
                    "published": rec.get("createdAt"), "data": {"likes": p.get("likeCount"), "reposts": p.get("repostCount")}})
    return out


def rss(url: str) -> list[dict[str, Any]]:
    r = httpx.get(url, headers=UA, timeout=20, follow_redirects=True)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    out = []
    for it in root.iter():
        tag = it.tag.split("}")[-1]
        if tag not in {"item", "entry"}:
            continue
        get = lambda name: next((c for c in it if c.tag.split("}")[-1] == name), None)  # noqa: E731
        link = get("link")
        href = (link.get("href") if link is not None and link.get("href") else (link.text if link is not None else "")) or ""
        out.append({"url": href.strip(), "title": _clean((get("title").text if get("title") is not None else "") or ""),
                    "summary": _clean(((get("description") or get("summary") or get("content")).text if (get("description") or get("summary") or get("content")) is not None else "") or ""),
                    "published": (get("pubDate") or get("updated") or get("published")).text if (get("pubDate") or get("updated") or get("published")) is not None else None,
                    "data": {"feed": url}})
    return [o for o in out if o["url"]][:30]


def github_releases(repo: str) -> list[dict[str, Any]]:
    r = httpx.get(f"https://api.github.com/repos/{repo}/releases", params={"per_page": 5}, headers=UA, timeout=20)
    r.raise_for_status()
    return [{"url": x.get("html_url"), "title": f"{repo} {x.get('tag_name')}: {x.get('name') or ''}".strip(),
             "summary": _clean(x.get("body") or "")[:600], "published": x.get("published_at"), "data": {"repo": repo}} for x in r.json()]


def _store(db: Session, source: str, items: list[dict[str, Any]], topic: WatchTopic | None, force_relevance: float | None = None) -> int:
    new = 0
    urls = {it["url"][:1000] for it in items if it.get("url")}
    known = {w.url: w for w in db.scalars(select(WorldItem).where(WorldItem.url.in_(urls)))} if urls else {}         # one question for all, not one for each
    for it in items:
        if not it.get("url"):
            continue
        # The URL counts too: release feeds carry the project name only in the link (…/ggml-org/llama.cpp/releases/…).
        score = force_relevance if force_relevance is not None else (
            relevance(f"{it['title']} {it['summary']} {it['url']}", topic) if topic else 0.0)
        w = known.get(it["url"][:1000])
        if w is not None:
            # Seen before (maybe before this topic existed): re-score; announce only if it newly crosses the threshold.
            if score <= (w.relevance or 0.0):
                continue
            was_relevant = (w.relevance or 0.0) >= THRESHOLD
            w.relevance, w.topic_id = score, topic.id if topic else w.topic_id
            if was_relevant:
                continue
        else:
            w = WorldItem(source=source, url=it["url"][:1000], title=it["title"], summary=it["summary"], published=str(it.get("published") or "")[:40],
                          topic_id=topic.id if topic else None, relevance=score, data=it.get("data") or {})
            db.add(w)
            known[w.url] = w
        db.flush()
        if score >= THRESHOLD:
            emit(db, source=source, kind="news.relevant", actor=f"World Observer ({source})", severity=2, subject_type="topic",
                 subject_id=topic.topic if topic else source, message=f"{it['title'][:200]}" + (f" — relevant to '{topic.topic}'" if topic else ""),
                 data={"url": it["url"], "topic": topic.topic if topic else None, "project": topic.project if topic else None,
                       "relevance": score, "untrusted_text": True}, dedupe_key=f"world:{it['url'][:150]}", commit=False)
            new += 1
    return new


DEFAULT_ON = {"gdelt", "rss", "github", "bluesky", "markets"}
# General headlines are always read (no topic needed), so big events reach the Overseer even when they match nothing it
# watches; the daily world digest decides what matters. Each feed says which level of the world it covers. Editable:
# Control Center → Computer → sensor "rss" config, or PUT /overseer/sensors/rss.
DEFAULT_FEEDS = [
    {"url": "http://feeds.bbci.co.uk/news/world/rss.xml", "level": "L7", "area": "Government & Politics", "general": True},
    {"url": "http://feeds.bbci.co.uk/news/business/rss.xml", "level": "L8", "area": "Economy & Markets", "general": True},
    {"url": "http://feeds.bbci.co.uk/news/technology/rss.xml", "level": "L8", "area": "Science, Technology & Information", "general": True},
    {"url": "http://feeds.bbci.co.uk/news/science_and_environment/rss.xml", "level": "L9", "area": "Natural Environment", "general": True},
    {"url": "https://www.aljazeera.com/xml/rss/all.xml", "level": "L7", "area": "Government & Politics", "general": True},
    {"url": "https://github.com/ollama/ollama/releases.atom", "level": "L8", "area": "Science, Technology & Information"},
    {"url": "https://github.com/ggml-org/llama.cpp/releases.atom", "level": "L8", "area": "Science, Technology & Information"},
]


def _feed(entry: Any) -> dict[str, Any]:
    return entry if isinstance(entry, dict) else {"url": str(entry)}


def _status(db: Session, name: str, ok: bool | None, detail: str) -> None:
    row = db.get(SensorStatus, name) or SensorStatus(name=name, enabled=name in DEFAULT_ON)
    row.healthy, row.last_seen, row.detail = bool(ok), datetime.now(timezone.utc), detail[:500]
    db.add(row)


def poll_all() -> dict[str, int]:
    counts: dict[str, int] = {}
    with PlatformSession() as db:
        enabled = {r.name: r for r in db.scalars(select(SensorStatus))}
        on = lambda n: (enabled[n].enabled if n in enabled else n in DEFAULT_ON)  # noqa: E731
        topics = list(db.scalars(select(WatchTopic).where(WatchTopic.enabled.is_(True))))
        for name in ("gdelt", "bluesky"):   # they search by topic: without one they are idle, not broken
            if on(name) and not any(name in (t.sources or []) for t in topics):
                _status(db, name, None, "idle: no watch topic is switched on for this source")
        db.commit()
        last_gdelt = 0.0
        for t in topics:
            for name, fn in (("gdelt", gdelt), ("bluesky", bluesky)):
                if name not in (t.sources or []) or not on(name):
                    continue
                if name == "gdelt":   # GDELT allows about one request per 5 seconds
                    import time
                    time.sleep(max(0.0, 6.0 - (time.monotonic() - last_gdelt)))
                    last_gdelt = time.monotonic()
                try:
                    counts[name] = counts.get(name, 0) + _store(db, name, fn(t), t)
                    _status(db, name, True, f"ok · topic '{t.topic}'")
                except NeedsSetup as exc:   # not an outage: tell the owner what to set up
                    _status(db, name, False, str(exc))
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code == 429:   # busy, not broken: the next poll retries
                        _status(db, name, True, "rate-limited by the source this round; retrying next poll")
                    else:
                        _status(db, name, False, f"{type(exc).__name__}: {exc}")
                except Exception as exc:  # noqa: BLE001 - outage of one feed never stops the others
                    _status(db, name, False, f"{type(exc).__name__}: {exc}")
                db.commit()
        cfg_rss = (enabled.get("rss").config or {}) if enabled.get("rss") else {}
        if on("rss"):
            feeds = [_feed(f) for f in (cfg_rss.get("feeds") or DEFAULT_FEEDS)]
            for fd in feeds:
                url = fd["url"]
                try:
                    items = rss(url)
                    for it in items:   # where in the world this feed sits, for the world digest
                        it["data"] = {**(it.get("data") or {}), "level": fd.get("level"), "area": fd.get("area"),
                                      "general": bool(fd.get("general"))}
                    for t in topics or [None]:
                        counts["rss"] = counts.get("rss", 0) + _store(db, "rss", items, t)
                    _status(db, "rss", True, f"ok · {len(feeds)} feed(s)")
                except Exception as exc:  # noqa: BLE001
                    _status(db, "rss", False, f"{url}: {exc}")
                db.commit()
        cfg_gh = (enabled.get("github").config or {}) if enabled.get("github") else {}
        if on("github"):
            for repo in cfg_gh.get("repos") or []:
                try:
                    counts["github"] = counts.get("github", 0) + _store(db, "github", github_releases(repo), None, force_relevance=0.6)
                    _status(db, "github", True, "ok")
                except Exception as exc:  # noqa: BLE001
                    _status(db, "github", False, f"{repo}: {exc}")
                db.commit()
        if on("markets"):
            try:
                from agentoodle.overseer.sensors.markets import poll_markets
                n = poll_markets(db, (enabled.get("markets").config or {}) if enabled.get("markets") else {})
                if n is not None:   # None = not due yet (hourly)
                    counts["markets"] = n
                    _status(db, "markets", bool(n), f"ok · {n} quote(s)" if n else "no quotes: all market sources failed")
            except Exception as exc:  # noqa: BLE001
                _status(db, "markets", False, f"{type(exc).__name__}: {exc}")
            db.commit()
        try:
            from agentoodle.overseer.sensors.computer import poll_wazuh
            counts["wazuh"] = poll_wazuh(db)
        except Exception as exc:  # noqa: BLE001
            log.debug("wazuh poll: %s", exc)
    return counts
