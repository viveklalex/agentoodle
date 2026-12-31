"""A page hands over the pictures it shows, and the browser is opened only where it can show more than the server gave."""
import asyncio

import httpx
import pytest

from agentoodle.tools.gateway import tool_gateway
from agentoodle.web import research, service

HTML = {"content-type": "text/html; charset=utf-8"}


@pytest.fixture
def site(monkeypatch):
    pages, opened, real = {}, [], httpx.AsyncClient

    def answer(r):
        status, kind, body = pages.get(r.url.path, (404, "text/plain", "404: Not Found"))
        return httpx.Response(status, text=body, headers={"content-type": kind})

    async def browser(url, sem=None):
        opened.append(url)
        return "seen in the browser"

    monkeypatch.setattr(service.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(research, "browser_text", browser)
    pages["opened"] = opened
    return pages


def fetch(path, **more):
    return asyncio.run(tool_gateway._web({"action": "fetch", "url": "https://example.org" + path, **more}))


def test_the_pictures_of_a_page_are_handed_over_with_their_address_and_what_they_show(site):
    site["/"] = (200, "text/html", '<html><head><link rel="shortcut icon" href="/fav.ico"><meta property="og:image" content="/card.png"></head><body><main>' + "<p>words</p>" * 100 +
                 '<picture><source srcset="/light.png 1x, /big.png 2x"><img src="docs/banner.png" alt="The banner > all"></picture>'
                 "<img src=\"data:image/gif;base64,R0\" data-src='/late.jpg'><img src=\"data:image/gif;base64,R0\"><img src=/bare.svg></main></body></html>")
    got = {p["url"].removeprefix("https://example.org/"): p["shows"] for p in fetch("/", pictures=True)["pictures"]}
    assert got == {"fav.ico": "the site's icon", "card.png": "the page's preview picture", "light.png": "", "docs/banner.png": "The banner > all", "late.jpg": "", "bare.svg": ""}
    words = fetch("/")
    assert "words" in words["text"] and words["pictures"].startswith("6 on this page; pictures=true")


def test_pictures_that_only_the_browser_shows_are_taken_from_it(site, monkeypatch):
    async def look(url):
        return {"ok": True, "url": url, "title": "T", "text": "x", "pictures": [{"url": "https://example.org/a.png", "shows": "A"}]}

    monkeypatch.setattr(research, "look", look)
    site["/app"], site["/f.txt"] = (200, "text/html", "<html><body><div id=root></div></body></html>"), (200, "text/plain", "short")
    assert fetch("/app", pictures=True)["pictures"][0]["shows"] == "A" and fetch("/app", look=True)["pictures"].startswith("1 on this page")
    assert "no picture" in fetch("/f.txt", pictures=True)["note"] and fetch("/none", pictures=True)["error"] == "HTTP 404"


def test_an_address_that_is_a_picture_is_said_to_be_one(site):
    site["/logo.svg"] = (200, "image/svg+xml", "<svg xmlns='http://www.w3.org/2000/svg'><title>Logo</title></svg>")
    for more in ({}, {"pictures": True}):
        got = fetch("/logo.svg", **more)
        assert got["pictures"][0]["url"] == "https://example.org/logo.svg" and "![what it is](https://example.org/logo.svg)" in got["note"] and not site["opened"]


def test_an_address_that_does_not_exist_is_said_at_once(site):
    got = fetch("/logo.png")
    assert not got["ok"] and got["error"] == "HTTP 404" and "nothing at this address" in got["note"] and not site["opened"]


@pytest.mark.parametrize("kind,body,key", [("text/plain", "short", "text"), ("application/json", '{"a": 1}', "json")])
def test_a_short_file_is_all_there_is(site, kind, body, key):
    site["/f"] = (200, kind, body)
    got = fetch("/f")
    assert got["ok"] and body in got[key] and "whole" not in got and not site["opened"]


@pytest.mark.parametrize("status", [200, 403, 500])
def test_a_page_that_is_empty_or_refused_is_still_opened_in_the_browser(site, status):
    site["/app"] = (status, "text/html", "<html><body><div id=root></div></body></html>")
    assert fetch("/app")["text"] == "seen in the browser" and site["opened"] == ["https://example.org/app"]
