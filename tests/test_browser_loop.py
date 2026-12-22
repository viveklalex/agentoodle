"""Browser observe → act loop: refs from the snapshot, confirmed effects, judged before success."""
import asyncio
import json
from types import SimpleNamespace

from agentoodle.orchestration import browser_loop as bl


class FakeBrowser:
    def __init__(self):
        self.url, self.title, self.query, self.calls = "about:blank", "", "", []

    def snap(self):
        body = ('- textbox "Search" [ref=e3]: ' + self.query + '\n- button "Go" [ref=e4]\n'
                if self.url.endswith("search.test/") else '- heading "Results for ' + self.query + '" [ref=e9]\n- paragraph [ref=e10]: Answer: 42\n')
        return {"ok": True, "content": [f"### Page\n- Page URL: {self.url}\n- Page Title: {self.title}\n### Snapshot\n```yaml\n{body}```"]}

    async def execute(self, db, agent, name, args, task_id=None):
        tool = name.split("__")[-1]
        self.calls.append((tool, args))
        if tool == "browser_navigate":
            self.url, self.title = args["url"], "Search"
        elif tool == "browser_type":
            self.query = args["text"]
            if args.get("submit"):
                self.url, self.title = "https://search.test/results", "Results"
        return self.snap()


def test_browser_loop_navigates_types_and_answers():
    web = FakeBrowser()
    script = iter([
        {"action": "navigate", "args": {"url": "search.test/"}},
        {"action": "click", "args": {"element": "e99"}},                    # not on the page: refused, no tool call
        {"action": "type", "args": {"element": "e3", "text": "meaning of life", "submit": True}},
        {"action": "done", "args": {"summary": "The answer is 42 (https://search.test/results)."}},
    ])

    async def chat(messages, json_mode=False, schema=None, think=False):
        if "check whether a computer task" in messages[0]["content"]:
            seen = "Answer: 42" in messages[-1]["content"]
            return {"content": json.dumps({"parts": [{"part": "find the answer", "done": seen}], "done": seen, "missing": ""})}
        if "List the parts of a request" in messages[0]["content"]:
            return {"content": "{}"}
        if "Write the final report" in messages[0]["content"]:
            return {"content": "The answer is 42 (https://search.test/results)."}
        return {"content": json.dumps(next(script))}

    async def read(images):
        return None

    loop = bl.BrowserLoop(web, None, SimpleNamespace(), SimpleNamespace(id=None), chat, read, lambda *a: None, lambda *a: None)
    out = asyncio.run(loop.run("what is the meaning of life on search.test", ""))
    assert out["verified"] is True and "42" in out["output"]
    tools = [c[0] for c in web.calls]
    assert "browser_click" not in tools                                     # invalid ref never reached the browser
    assert ("browser_navigate", {"url": "https://search.test/"}) in web.calls
    assert any("CONFIRMED: typed and submitted" in a for a in loop.actions)


def test_wants_browser_tools():
    assert bl.wants(SimpleNamespace(allowed_tools=["mcp__playwright__browser_navigate"]))
    assert not bl.wants(SimpleNamespace(allowed_tools=["web_search"]))


def test_a_researcher_with_the_browser_as_fallback_is_not_a_browser_job():
    from types import SimpleNamespace as N

    from agentoodle.orchestration import browser_loop as bl
    agent = lambda *t: N(metadata_json={"requested_tools": list(t)}, allowed_tools=[])  # noqa: E731
    look = ("mcp__playwright__browser_navigate", "mcp__playwright__browser_snapshot")
    assert not bl.wants(agent("web", *look))
    assert bl.wants(agent(*look)) and bl.wants(agent("web", *look, "mcp__playwright__browser_click"))


def test_a_page_put_in_front_is_a_wall_the_loop_never_works_on():
    from types import SimpleNamespace as N

    from agentoodle.orchestration import browser_loop as bl
    asked = "https://find.test/search?q=x"
    assert bl._in_front(asked, "https://find.test/check?continue=https%3A%2F%2Ffind.test%2Fsearch%3Fq%3Dx")
    assert bl._in_front("https://shop.test/orders", "https://login.test/?next=%2Forders")
    assert not bl._in_front(asked, "https://find.test/search?q=x&hl=en") and not bl._in_front("https://a.test/x", "https://www.a.test/x/")

    calls = []

    class Gateway:
        async def execute(self, db, agent, name, args, task_id=None):
            calls.append(name)
            if name == "web_search":
                return {"ok": True, "results": [{"title": "T", "url": "https://other.test/a", "snippet": "the answer"}]}
            return {"ok": True, "content": ["- Page URL: https://find.test/check?continue=https://find.test/search\n- Page Title: Check\n[ref=e1]"]}

    loop = bl.BrowserLoop(Gateway(), None, N(), N(id=None), None, None, lambda *a: None, lambda *a: None)
    assert asyncio.run(loop.act("navigate", {"url": asked})).startswith("NOT DONE")
    n = len(calls)
    for step in (("click", {"element": "e1"}), ("key", {"key": "Tab"}), ("wait", {"seconds": 1})):
        assert "Refused" in asyncio.run(loop.act(*step))
    assert len(calls) == n                                       # nothing reached the page
    assert "the answer" in asyncio.run(loop.act("search", {"query": "x"})) and calls[-1] == "web_search"
