"""Search without any key: all free sources at once; one that refuses is left alone; nothing inside the computer is read."""
import asyncio
import time

import pytest

from agentoodle.web import service as web

CFG = {"enabled": {p["id"]: p["default"] for p in web.PROVIDERS}, "searxng_url": "", "nutch_url": "", "sites": [], "secrets": {}}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setattr(web, "load_config", lambda db=None: CFG)
    monkeypatch.setattr(web, "GOOD_ENOUGH_SECONDS", 0.3)
    web._resting.clear()
    web._slow.clear()


def _engines(monkeypatch, **engines):
    async def nothing(*a):
        return []
    monkeypatch.setattr(web, "ENGINES", {**{k: nothing for k in web.ENGINES}, **engines})


def _found(url, title="Widget news"):
    async def engine(client, q, n, cfg):
        return [{"title": title, "url": url, "snippet": ""}]
    return engine


def test_sources_are_asked_together_and_one_that_refuses_or_hangs_is_left_alone(monkeypatch):
    asked = []

    async def refuses(*a):
        asked.append("refused")
        raise web.Refused("HTTP 202 (bot check)")

    async def hangs(*a):
        asked.append("hung")
        await asyncio.sleep(30)

    _engines(monkeypatch, duckduckgo=refuses, marginalia=hangs, wikipedia=_found("https://a.test/x"), news=_found("https://b.test/y"),
             bing=_found("https://c.test/z", "Something else"))
    t = time.monotonic()
    r = asyncio.run(web.web_search("widget"))
    assert time.monotonic() - t < 3 and r["engine"] == "wikipedia+news"
    assert [x["url"] for x in r["results"]] == ["https://a.test/x", "https://b.test/y"]
    asyncio.run(web.web_search("widget"))
    asyncio.run(web.web_search("widget"))
    assert asked == ["refused", "hung", "hung"]             # refused: once; slow: twice in a row, then left alone


def test_slow_sources_are_waited_for_when_nobody_else_answers(monkeypatch):
    async def slow(client, q, n, cfg):
        await asyncio.sleep(0.6)
        return [{"title": "widget", "url": "https://a.test/x", "snippet": ""}]
    _engines(monkeypatch, marginalia=slow)
    assert asyncio.run(web.web_search("widget"))["ok"]


def test_everything_down_says_why(monkeypatch):
    async def refuses(*a):
        raise web.Refused("no")
    _engines(monkeypatch, **{k: refuses for k in web.FREE})
    assert not asyncio.run(web.web_search("widget"))["ok"]
    r = asyncio.run(web.web_search("widget"))
    assert not r["ok"] and all("resting" in a for a in r["attempts"])


@pytest.mark.parametrize("url", ["http://127.0.0.1:8001/api/v1/tasks", "http://localhost:8765/", "http://[::1]/", "http://192.168.1.1/", "http://169.254.169.254/latest"])
def test_a_page_or_a_model_cannot_make_us_read_internal_addresses(url):
    r = asyncio.run(web.web_fetch(url))
    assert not r["ok"] and "internal address" in r["error"]


def test_the_open_index_is_read_and_a_long_search_without_results_says_how_to_ask_again(monkeypatch):
    reply = [{"title": [{"value": "Best ", "is_bold": False}, {"value": "Dify", "is_bold": True}, {"value": " alternative"}],
              "url": "https://a.test/dify", "extract": [{"value": "Five tools"}]}]
    client = web.httpx.AsyncClient(transport=web.httpx.MockTransport(lambda request: web.httpx.Response(200, json=reply)))
    assert asyncio.run(web._mwmbl(client, "dify alternative", 5, {})) == [
        {"title": "Best Dify alternative", "url": "https://a.test/dify", "snippet": "Five tools"}]
    _engines(monkeypatch)
    assert "Fewer words were tried" in asyncio.run(web.web_search("platform workflow orchestration competitor Dify"))["try_instead"]
    assert "try_instead" not in asyncio.run(web.web_search("Dify"))


def test_a_long_page_can_be_read_to_the_end_and_searched():
    from agentoodle.web import service

    body = "<title>T</title><main>" + "intro words " * 900 + "Template strings use t-quotes. " + "outro words " * 900 + "</main>"
    first = service._page("https://a.test/", body, 6000)
    assert first["truncated"] and first["next_start"] == 6000 and "Template" not in first["text"]
    assert service._page("https://a.test/", body, 6000, start=first["next_start"])["text"] == service._page("https://a.test/", body, 12000)["text"][6000:]
    found = service._page("https://a.test/", body, 2400, find="template strings")
    assert "Template strings use t-quotes" in found["text"] and len(found["text"]) < 4000
    told = service._page("https://a.test/", body.replace("</main>", "<p>enable_join_elimination</p></main>"), 2400, find="enable_join_elimination enable_join_optimization")["note"]
    assert told.endswith("written like this: enable_join_optimization")
    assert "None of these words" in service._page("https://a.test/", body, 2400, find="zebra")["note"]
    parts = "<main><h2 id='one'>One</h2>first <h2 id='two'>Two</h2>second</main>"
    assert "first" not in service._page("https://a.test/#two", parts, 6000)["text"] and "first" in service._page("https://a.test/#three", parts, 6000)["text"]
    assert "next_start" not in service._page("https://a.test/", "<main>short</main>", 6000)
