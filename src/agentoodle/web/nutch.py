"""Apache Nutch 1.x as the crawl engine, through its REST server (`nutch startserver`, port 8081).

Nutch finds and visits the pages of a site: rounds of GENERATE -> FETCH -> PARSE -> UPDATEDB on one crawl id, whose folders its
jobs find by themselves. The addresses it reached come from /db/fetchdb; the text is read by web/service.py like any other page,
because the server does not tell a client where a segment lies. Field names are those of the Nutch 1.20 source (service/resources,
crawl/Generator.java, fetcher/Fetcher.java).
"""
from __future__ import annotations

import asyncio
import time
import uuid
from urllib.parse import urlparse

import httpx

MAX_ROUNDS = 5
JOB_SECONDS = 300


class NutchError(RuntimeError):
    pass


async def _job(client: httpx.AsyncClient, base: str, kind: str, crawl: str, conf: str, args: dict[str, str], pause: float) -> bool:
    """Run one job to its end. False = Nutch had nothing (more) to do."""
    r = await client.post(f"{base}/job/create", json={"type": kind, "crawlId": crawl, "confId": conf, "args": args})
    r.raise_for_status()
    job, until = r.json(), time.monotonic() + JOB_SECONDS
    while job.get("state") not in {"FINISHED", "FAILED", "KILLED"}:
        if time.monotonic() > until:
            raise NutchError(f"{kind} did not finish in {JOB_SECONDS} s")
        await asyncio.sleep(pause)
        r = await client.get(f"{base}/job/{job['id']}")
        r.raise_for_status()
        job = r.json()
    code = str((job.get("result") or {}).get("result", "0"))
    if job["state"] != "FINISHED" or code == "-1":
        raise NutchError(f"{kind} failed: {job.get('msg') or job['state']}")
    return code == "0"


async def urls(base: str, start: str, limit: int, pause: float = 1.0) -> list[str]:
    """Addresses of up to `limit` pages of the start page's site, as Nutch reached them."""
    base, host, crawl = base.rstrip("/"), urlparse(start).netloc.lower(), f"agentoodle-{uuid.uuid4().hex[:10]}"
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.post(f"{base}/config/create", json={"configId": crawl, "params": {
            "http.agent.name": "Agentoodle", "db.ignore.external.links": "true"}})       # one site; Nutch refuses to fetch without a name
        r.raise_for_status()
        r = await client.post(f"{base}/seed/create", json={"name": crawl, "seedUrls": [start]})
        r.raise_for_status()
        await _job(client, base, "INJECT", crawl, crawl, {"url_dir": r.text.strip().strip('"')}, pause)
        found: list[str] = []
        for _ in range(MAX_ROUNDS):
            if not await _job(client, base, "GENERATE", crawl, crawl, {"topN": str(limit)}, pause):
                break
            for kind in ("FETCH", "PARSE", "UPDATEDB"):
                await _job(client, base, kind, crawl, crawl, {}, pause)
            r = await client.get(f"{base}/db/fetchdb")
            r.raise_for_status()
            found = list(dict.fromkeys(n["url"] for n in r.json() if urlparse(str(n.get("url") or "")).netloc.lower() == host))
            if len(found) >= limit:
                break
    return found[:limit]
