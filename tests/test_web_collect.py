"""Collecting single things from the web: lists are opened, not reported; dates come from the page; no subject or site is known to the code."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from agentoodle.web import collect as c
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


def test_lists_are_opened_and_only_recent_single_things_come_back(web):
    out = asyncio.run(c.collect("pumps for sale", ["pump"], within_hours=24, client=Model()))
    assert {i["title"] for i in out["items"]} == {"Blue pump", "Green pump"}        # not the list, not the old one, not the one without a date
    blue = next(i for i in out["items"] if i["title"] == "Blue pump")
    assert blue["url"] == "https://list.example/one" and blue["text"] == "A blue pump" and blue["facts"]["seller.name"] == "Acme"
    assert [p["url"] for p in out["without_a_date"]["pages"]] == ["https://nodate.example/y"]          # told apart, never as recent
    assert out["checked"]["refused_by_site"] == 1


def test_a_list_that_delivered_is_the_start_of_the_next_collection(web, monkeypatch):
    from agentoodle.llm import embeddings
    from agentoodle.web import good_lists

    monkeypatch.setattr(embeddings, "embed_many", lambda texts: None)
    wanted = "pumps for sale, remembered"
    assert good_lists.known(wanted) == []
    asyncio.run(c.collect(wanted, ["pump"], within_hours=24, client=Model()))
    assert good_lists.known(wanted) == ["https://list.example/all"]                    # not the single page, not the one without a date

    async def nothing(*a, **k):
        return []

    monkeypatch.setattr(service, "newer_pages", nothing)                               # the search engine refuses today
    out = asyncio.run(c.collect(wanted, ["pump"], within_hours=24, client=Model()))
    assert [i["title"] for i in out["items"]] == ["Blue pump"] and "from" not in out["items"][0]
    for _ in range(good_lists.GIVE_UP):
        good_lists.learn(wanted, {"https://list.example/all": 0})
    assert good_lists.known(wanted) == []


def test_a_list_is_followed_while_it_delivers_and_scrolled_when_it_has_no_next_page(web, monkeypatch):
    def page(n, link, *more):
        return f"<title>Pumps {n}</title><body><p>{'words ' * 120}</p>" + "".join(f'<a href="/p{x}">Pump {x} for sale</a>' for x in more) + link + "</body>"

    site = {**SITE, "https://long.example/l": page(1, '<a rel="next" href="/l?page=2">2</a>', 1),
            "https://long.example/l?page=2": page(2, '<a href="/l?page=1">1</a><a href="/l?page=3">3</a>', 2),
            "https://long.example/l?page=3": page(3, "", 3), "https://long.example/l?page=4": page(4, "", 9)}
    site |= {f"https://long.example/p{n}": ld(**{"@type": "Offer", "name": f"Pump {n}", "datePublished": FRESH}) for n in (1, 2, 3, 4)}
    monkeypatch.setitem(globals(), "SITE", site)

    async def newer(*a, **k):
        return [{"url": "https://long.example/l"}]

    async def shown(url):
        return page(3, "", 3, 4) if url.endswith("page=3") else ""          # scrolling loads one more

    from agentoodle.web import research

    monkeypatch.setattr(service, "newer_pages", newer)
    monkeypatch.setattr(research, "browser_html", shown)

    class Turns(Model):
        async def chat(self, messages, **kw):
            user = messages[-1]["content"]
            if user.startswith("PAGE:"):
                return {"content": json.dumps({"next": next((int(line.split(".")[0]) for line in user.splitlines() if "page=3" in line and line[0].isdigit()), -1)})}
            return await super().chat(messages, **kw)

    out = asyncio.run(c.collect("pumps in long lists", ["pump"], within_hours=24, client=Turns()))
    assert {i["title"] for i in out["items"]} == {"Pump 1", "Pump 2", "Pump 3", "Pump 4"}
    assert out["checked"]["further_pages"] == 2 and out["checked"]["scrolled"] == 1


def test_a_page_that_needs_somebody_to_act_goes_to_the_browser_of_the_agent(web, monkeypatch):
    monkeypatch.setitem(globals(), "SITE", {"https://drawn.example/l": "<title>Pump finder</title><div id=app></div>"})

    async def newer(*a, **k):
        return [{"url": "https://drawn.example/l"}]

    async def shown(url):
        return "<title>Pump finder</title><body><p>" + "Choose a town to see pumps " * 30 + "</p></body>"

    from agentoodle.web import research

    monkeypatch.setattr(service, "newer_pages", newer)
    monkeypatch.setattr(research, "browser_html", shown)
    out = asyncio.run(c.collect("pumps behind a form", ["pump"], within_hours=24, client=Model()))
    assert [p["url"] for p in out["for_the_browser"]["pages"]] == ["https://drawn.example/l"]


def test_a_list_with_nothing_fresh_is_left(web, monkeypatch):
    old = {"https://old.example/l": '<title>x</title><a href="/one">Old pump for sale</a><a rel="next" href="/l?page=2">2</a>' + "<p>" + "words " * 120 + "</p>",
           "https://old.example/one": SITE["https://list.example/two"]}
    monkeypatch.setitem(globals(), "SITE", old)

    async def newer(*a, **k):
        return [{"url": "https://old.example/l"}]

    monkeypatch.setattr(service, "newer_pages", newer)
    out = asyncio.run(c.collect("pumps that are old", ["pump"], within_hours=24, client=Model()))
    assert out["items"] == [] and out["checked"]["further_pages"] == 0


def test_the_promising_results_are_opened_and_all_of_them_without_an_answer():
    rows = [{"url": f"https://r.example/{i}", "title": f"r{i}"} for i in range(20)]

    class Picks:
        async def chat(self, *a, **k):
            return {"content": json.dumps({"best": [7, 3, 7, 99], "useless": [0, 1, 3]})}

    class Down:
        async def chat(self, *a, **k):
            raise RuntimeError("down")

    got = [int(u.rsplit("/", 1)[1]) for u in asyncio.run(c._promising(rows, "x", Picks()))]
    assert got[:3] == [7, 3, 2] and got[-2:] == [0, 1] and len(got) == 20        # what it calls useless comes last, and is left out only for want of room
    assert len(asyncio.run(c._promising(rows, "x", Down()))) == 20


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


def test_without_a_time_the_old_one_counts_too(web, monkeypatch):
    async def search(query, max_results=8, **kw):
        return {"results": [{"url": "https://list.example/all"}]}

    monkeypatch.setattr(service, "web_search", search)
    out = asyncio.run(c.collect("pumps for sale", ["pump"], client=Model()))
    assert {i["title"] for i in out["items"]} == {"Blue pump", "Red pump"}


def test_a_model_that_fails_costs_only_the_lists(web):
    class Broken:
        async def chat(self, *a, **k):
            raise RuntimeError("down")

    out = asyncio.run(c.collect("pumps for sale", ["pump"], within_hours=24, client=Broken()))
    assert [i["title"] for i in out["items"]] == ["Green pump"] and out["items"][0]["unchecked"]      # nobody takes it for checked


@pytest.mark.parametrize("said, hours, right", [
    ("2026-12-22", 24, True), ("2026-12-21", 24, False), ("2026-12-22T09:00:00Z", 24, False), ("2026-12-22T11:00:00+00:00", 24, True),
    ("Tue, 22 Dec 2026 11:00:00 GMT", 24, True), ("1798009200", 24, True), ("yesterday", 24, False), (None, 24, False), ("2030-01-01", 24, False)])
def test_recent_is_decided_in_code(said, hours, right):
    assert c.is_recent(said, hours, datetime(2026, 12, 23, 10, tzinfo=timezone.utc)) is right


def test_one_broken_link_does_not_cost_the_page():
    page = service._page("https://a.example/", '<title>t</title><a href="http://[bad">q</a><a href="/ok">fine</a>', 500)
    assert [x["url"] for x in page["links"]] == ["https://a.example/ok"]


def test_records_of_feeds_and_services():
    assert c.page_records('{"meta":{"n":1},"rows":[{"a":1},{"a":2}]}') == [{"a": 1}, {"a": 2}]
    assert c.page_records("<rss><channel><item><title>x</title></item></channel></rss>") == [{"title": "x"}]
    assert c.page_records("<!DOCTYPE html><p>nothing</p>") == []


def test_searches_in_other_words_are_added_and_repeated_ones_dropped():
    class More:
        async def chat(self, *a, **k):
            return {"content": json.dumps({"searches": ["pumps for sale", "sale pumps for", "used pumps Kochi", ""]})}

    assert asyncio.run(c._searches("pumps", ["pumps for sale", "for sale pumps"], More())) == ["pumps for sale", "used pumps Kochi"]


def test_the_wish_is_what_the_person_wrote(web):
    asked, model = "Do this every morning. One agent finds pumps for sale in Rome or by mail. Then write me a letter about boats.", Model()
    out = asyncio.run(c.collect("pumps sale Rome mail", ["pump"], within_hours=24, client=model, asked_for=asked))
    assert out["wanted"] == "One agent finds pumps for sale in Rome or by mail"                         # "or" is not lost on the way
    assert all(f"WANTED: {out['wanted']}" in u for u in model.asked if "WANTED:" in u)
    assert c.own_words("cheap flights to Oslo", asked) == "cheap flights to Oslo" and c.own_words("pumps", "") == "pumps"      # not in the request: the agent's words


def test_the_same_job_never_collects_twice(web):
    c._KEPT.clear()
    model = Model()
    again = lambda **k: asyncio.run(c.collect("pumps for sale", ["pump"], within_hours=24, client=model, job="j1", **k))  # noqa: E731
    c.RUN.set("first")
    one = again(limit=1)
    asked = len(model.asked)
    two = again(limit=1)                                            # what was left out before comes at once
    assert one["count"] == two["count"] == 1 and one["items"][0]["url"] != two["items"][0]["url"] and len(model.asked) == asked
    assert "1 more fit" in one["about_items"] and "on top of the 1" in two["about_items"]
    out = again()                                                    # one more search, which opens only new pages; the list comes again, it may be out of sight
    assert "Nothing new" in out["about_items"] and out["count"] == 2
    asked = len(model.asked)
    assert "Nothing new" in again()["about_items"] and len(model.asked) == asked
    c.RUN.set("second try")
    assert again()["count"] == 2 and len(model.asked) == asked       # a new try gets all of it without a search
    assert asyncio.run(c.collect("pumps for sale", ["pump"], within_hours=24, client=model, job="j2"))["count"] == 2


def test_every_item_is_shown_however_many_there_are():
    items = [{"title": f"Thing {i}", "url": f"https://x.test/{i}", "date": FRESH, "facts": {"by": "b" * 300, "title": f"Thing {i}"}, "text": "t" * 1400} for i in range(60)]
    full = {"ok": True, "items": items, "about_items": "All."}
    short = c.in_short(full, 30000)
    assert len(json.dumps(short)) <= 30000 and [t["url"] for t in short["items"]] == [t["url"] for t in items] and "shortened" in short["about_items"]
    c.RUN.set("small")
    c._KEPT[("j", "w", None)] = {"at": 0, "fit": {}, "given": {"small": {t["url"] for t in items}}, "seen": set(), "rounds": 1}
    small = c.in_short(full, 3000)                                   # a small model gets them in portions
    left = c._KEPT.pop(("j", "w", None))["given"]["small"]
    assert len(json.dumps(small)) <= 3000 and 0 < len(small["items"]) < 60 and left == {t["url"] for t in small["items"]} and "call again" in small["about_items"]
    assert len(full["items"][0]["text"]) == 1400 and c.in_short({"ok": True, "rows": ["x" * 90000]}, 100)["rows"]
