"""Apache Nutch as crawl engine (a stand-in for its REST server, answering as the 1.20 source does), and reading list pages whole."""
import asyncio
import json

import httpx
import pytest

from agentoodle.web import nutch, service


class Server:
    """Two rounds of pages, then nothing more to fetch (GENERATE answers 1)."""

    def __init__(self, fail=""):
        self.jobs, self.rounds, self.fail, self.reached = {}, [["https://shop.test/"], ["https://shop.test/a", "https://other.test/x", "https://shop.test/b"]], fail, []

    def __call__(self, request):
        path, body = request.url.path, json.loads(request.content or b"{}")
        if path == "/config/create":
            assert body["params"]["http.agent.name"]
            return httpx.Response(200, text=body["configId"])
        if path == "/seed/create":
            return httpx.Response(200, text="seedFiles/seed-1")
        if path == "/db/fetchdb":
            return httpx.Response(200, json=[{"url": u, "status": 200} for u in self.reached])
        if path == "/job/create":
            kind, code = body["type"], "0"
            if kind == "INJECT":
                assert body["args"] == {"url_dir": "seedFiles/seed-1"}
            if kind == "GENERATE" and not self.rounds:
                code = "1"
            if kind == "FETCH":
                self.reached += self.rounds.pop(0)
            job = {"id": f"{body['crawlId']}-{len(self.jobs)}", "type": kind, "state": "FAILED" if kind == self.fail else "FINISHED", "msg": "ERROR: x" if kind == self.fail else "OK",
                   "result": {"result": code}}
            self.jobs[job["id"]] = job
            return httpx.Response(200, json={**job, "state": "RUNNING", "result": None})
        return httpx.Response(200, json=self.jobs[path.rsplit("/", 1)[1]])


@pytest.fixture()
def served(monkeypatch):
    def use(handler):
        real = httpx.AsyncClient
        monkeypatch.setattr(nutch.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(handler)))
        return handler
    return use


def test_nutch_crawls_in_rounds_until_nothing_is_left_and_stays_on_the_site(served):
    server = served(Server())
    assert asyncio.run(nutch.urls("http://nutch:8081/", "https://shop.test/", 10, pause=0)) == ["https://shop.test/", "https://shop.test/a", "https://shop.test/b"]
    assert [j["type"] for j in server.jobs.values()] == ["INJECT", *["GENERATE", "FETCH", "PARSE", "UPDATEDB"] * 2, "GENERATE"]


def test_a_failed_nutch_job_is_an_error_not_an_empty_site(served):
    served(Server(fail="PARSE"))
    with pytest.raises(nutch.NutchError, match="PARSE"):
        asyncio.run(nutch.urls("http://nutch:8081", "https://shop.test/", 10, pause=0))


def test_every_card_of_a_list_page_is_read():
    cards = "".join(f"<article class='card'><h3>Book {i}</h3><p>{i} pounds</p></article>" for i in range(20))
    text = service._page("https://shop.test/", f"<html><title>Shop</title><nav>Menu</nav>{cards}</html>", 5000)["text"]
    assert "Book 0" in text and "Book 19" in text and "Menu" not in text
