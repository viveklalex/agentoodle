"""Collecting single things from the web: lists are opened, not reported; dates come from the page; no subject or site is known to the code."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from agentoodle.web import service

NOW = datetime.now(timezone.utc)
FRESH, OLD = (NOW - timedelta(hours=3)).isoformat(), (NOW - timedelta(days=9)).isoformat()


def ld(**record):
    return f'<html><head><title>{record.get("title") or record.get("name")}</title><script type="application/ld+json">{json.dumps(record)}</script></head><body><p>{"words " * 120}</p></body></html>'


SITE = {
    "https://list.example/all": ld(**{"@type": "CollectionPage", "name": "All pumps", "dateModified": FRESH}).replace(
        "</body>", '<a href="/one">Blue pump for sale</a><a href="http://[broken">bad link</a><a href="/two">Red pump for sale</a><a href="/more">More pump lists</a></body>'),
    "https://list.example/one": ld(**{"@type": "Offer", "name": "Blue pump", "datePublished": FRESH, "description": "<p>A <b>blue</b> pump</p>", "seller": {"@type": "Organization", "name": "Acme"}}),
    "https://list.example/two": ld(**{"@type": "Offer", "name": "Red pump", "datePublished": OLD, "description": "A red pump"}),
    "https://single.example/x": ld(**{"@type": "Offer", "name": "Green pump", "datePublished": FRESH, "description": "A green pump"}),
    "https://nodate.example/y": "<html><title>Pump without a date</title><body>" + "text " * 200 + "</body></html>",
}


class Model:
    def __init__(self):
        self.asked = []

    async def chat(self, messages, **kw):
        user = messages[-1]["content"]
        self.asked.append(user)
        if "LINKS:" in user:
            single = [int(line.split(".")[0]) for line in user.split("LINKS:\n")[1].splitlines() if "for sale" in line]
            return {"content": json.dumps({"single": [*single, 999]})}
        return {"content": json.dumps({n: {"is": "a pump", "place": "not said", "verdict": "other thing" if f"{n}: Broken" in user else "fits"} for n in kw["response_format"]["properties"]})}


@pytest.fixture
def web(monkeypatch):
    def answer(request):
        body = SITE.get(str(request.url))
        return httpx.Response(200, text=body, headers={"content-type": "text/html"}) if body else httpx.Response(403 if "refuses" in str(request.url) else 404)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(service, "load_config", lambda db=None: {"enabled": {}, "sites": [], "searxng_url": "", "nutch_url": "", "secrets": {}})

    async def newer(query, days, n=20):
        return [{"url": u} for u in ("https://list.example/all", "https://single.example/x", "https://nodate.example/y", "https://refuses.example/z")]

    async def allowed(client, url):
        return True

    async def others(query, max_results=8, **kw):
        return {"results": []}

    monkeypatch.setattr(service, "newer_pages", newer)
    monkeypatch.setattr(service, "web_search", others)
    monkeypatch.setattr(service, "_allowed", allowed)


def test_timed_searches_go_out_one_by_one_and_stop_after_a_refusal(monkeypatch):
    asked = []

    def answer(request):
        asked.append(request.url.params["pageno"])
        full = len(asked) == 1
        return httpx.Response(200, json={"results": [{"url": f"https://a.example/{i}"} for i in range(10)] if full else [], "unresponsive_engines": [] if full else [["x", "CAPTCHA"]]})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(service, "load_config", lambda db=None: {"enabled": {"searxng": True}, "searxng_url": "http://search.test"})
    monkeypatch.setattr(service, "PACE", 0.01)
    monkeypatch.setattr(service, "_timed", {"next": 0.0})
    assert len(asyncio.run(service.newer_pages("pumps", 1, 20))) == 10 and asked == ["1", "2"]
    assert asyncio.run(service.newer_pages("pumps", 1, 20)) == [] and len(asked) == 2      # it said no: it is left alone


def test_one_broken_link_does_not_cost_the_page():
    page = service._page("https://a.example/", '<title>t</title><a href="http://[bad">q</a><a href="/ok">fine</a>', 500)
    assert [x["url"] for x in page["links"]] == ["https://a.example/ok"]
