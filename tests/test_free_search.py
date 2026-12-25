"""Search without any key: all free sources at once; one that refuses is left alone; nothing inside the computer is read."""
import asyncio
import json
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
             mwmbl=_found("https://c.test/z", "Something else"))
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
    _engines(monkeypatch, **{k: refuses for k in web.FREE + web.FOR_AGENTS})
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
    ways = asyncio.run(web.web_search("Dify"))["try_instead"]              # which other ways there are; the agent chooses
    assert "Fewer words" not in ways and all(x in ways for x in ("look=true", "Wikipedia", "own browser", "robot"))


TOOL = {"name": "web_search", "inputSchema": {"properties": {"objective": {"type": "string"}, "search_queries": {"type": "array"}, "extra": {"type": "string"}},
                                               "required": ["objective", "search_queries"]}}


def _service(answer, calls):
    def reply(request):
        said = json.loads(request.content)
        calls.append(said)
        result = {"initialize": {}, "tools/list": {"tools": [{"name": "web_fetch"}, TOOL]}}.get(said["method"], answer)
        return web.httpx.Response(200, text="event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": said.get("id"), "result": result}) + "\n\n")
    return web.httpx.AsyncClient(transport=web.httpx.MockTransport(reply))


@pytest.mark.parametrize("answer", [
    {"content": [{"type": "text", "text": "Title: Pi 5\nURL: https://shop.test/pi5\nPublished: N/A\nHighlights:\nPrice 20,049\n\n---\n\nTitle: Other\nURL: https://b.test/x\nHighlights:\nmore"}]},
    {"structuredContent": {"results": [{"url": "https://shop.test/pi5", "title": "Pi 5", "publish_date": None, "excerpts": ["Price 20,049", "In stock"]},
                                       {"url": "https://b.test/x", "title": "Other", "excerpts": ["more"]}]}, "content": []}])
def test_a_search_service_for_agents_is_asked_as_it_describes_itself(answer):
    web._served.clear()
    calls = []

    async def go():
        client = _service(answer, calls)
        return [await web.ENGINES[web.FOR_AGENTS[0]](client, "raspberry pi", 5, {}) for _ in range(2)]
    first, again = asyncio.run(go())
    assert [(r["title"], r["url"]) for r in first] == [("Pi 5", "https://shop.test/pi5"), ("Other", "https://b.test/x")] and again == first
    assert "Price 20,049" in first[0]["snippet"] and "more" not in first[0]["snippet"]
    asked = [c["params"] for c in calls if c["method"] == "tools/call"]
    assert asked[0] == {"name": "web_search", "arguments": {"objective": "raspberry pi", "search_queries": ["raspberry pi"]}}
    assert [c["method"] for c in calls].count("initialize") == 1                 # one session for many searches
    web._served.clear()


def test_a_service_that_has_had_enough_is_left_alone_and_the_others_are_asked(monkeypatch):
    web._served.clear()
    with pytest.raises(web.Refused, match="Rate limited"):
        asyncio.run(web.ENGINES[web.FOR_AGENTS[0]](_service({"isError": True, "content": [{"text": "Rate limited"}]}, []), "x", 5, {}))
    web._served.clear()

    async def refuses(*a):
        raise web.Refused("Rate limited")
    _engines(monkeypatch, **{k: refuses for k in web.FOR_AGENTS}, mwmbl=_found("https://a.test/x"))
    assert asyncio.run(web.web_search("widget"))["engine"] == "mwmbl" and set(web._resting) == set(web.FOR_AGENTS)


def test_asked_for_one_site_only_that_site_answers(monkeypatch):
    async def mixed(client, q, n, cfg):
        assert q == "Raspberry Pi site:shop.test"
        return [{"title": "Raspberry Pi", "url": u, "snippet": ""} for u in ("https://stack.test/q", "https://www.shop.test/pi", "https://notshop.test/pi")]
    _engines(monkeypatch, **{web.FOR_AGENTS[0]: mixed})
    assert [x["url"] for x in asyncio.run(web.web_search("site:shop.test Raspberry Pi"))["results"]] == ["https://www.shop.test/pi"]


def test_passages_from_different_places_do_not_look_like_one_and_the_page_says_what_its_numbers_mean():
    from agentoodle.web import service

    body = ('<script type="application/ld+json">{"@type":"Product","name":"Widget","offers":{"price":"10"}}</script><main><p>Widget eight price below.</p>'
            + "<p>filler words here</p>" * 400 + "<p>Another thing price 21,999</p></main>")
    page = service._page("https://a.test/", body, 1500, find="widget price")
    assert "21,999" not in page["text"] or service.GAP in page["text"].split("21,999")[0]
    assert '"price":"10"' in page["data_in_source"][0]
    whole = service._page("https://a.test/", body, None)
    assert "21,999" in whole["text"] and not whole.get("truncated") and service.GAP not in whole["text"]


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
