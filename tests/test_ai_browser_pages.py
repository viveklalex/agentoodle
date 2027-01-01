"""The AI Browser on pages that are not easy: handles that stay, frames and shadow parts, apps that live behind a #, slow answers, questions a page asks, lists."""
from __future__ import annotations

import asyncio
import http.server
import json
import re
import threading
import time
from pathlib import Path

import pytest

from agentoodle.ai_browser import interaction
from agentoodle.ai_browser.config import AIBrowserConfig
from agentoodle.ai_browser.manager import BrowserManager
from agentoodle.ai_browser.operations import AIBrowserOperations, address
from test_ai_browser import _chrome_stable_present

SHOP = """<!doctype html><title>Shop</title><h1>Shop</h1>
<div id=list></div><button id=late onclick="setTimeout(()=>out.textContent='LATE',500)">Slow</button><button id=dead>Dead</button><p id=out></p>
<button onclick="out.textContent=confirm('Really do it?')?'YES':'NO'">Ask me</button>
<button onclick="alert('Wrong password')">Notice</button>
<button onclick="out.textContent='PAID'">Pay now</button>
<label>Mail <input id=mail type=email value="a@b.c"></label><input id=pw type=password value="hunter2" aria-label="Password">
<label><input id=tick type=checkbox style="position:absolute;opacity:0;width:1px;height:1px"><span style="cursor:pointer">I agree</span></label>
<select id=land aria-label=Country><option value=in>India</option><option value=np>Nepal</option></select>
<div contenteditable=true role=textbox aria-label="Message" id=msg style="min-height:20px;border:1px solid"></div>
<a href="/two" target=_blank>In a new tab</a><button disabled>Not now</button><x-box></x-box>
<iframe src="/frame" width=400 height=120></iframe>
<script>
customElements.define('x-box', class extends HTMLElement { connectedCallback() { this.attachShadow({mode:'open'}).innerHTML = '<button onclick="document.getElementById(`out`).textContent=`SHADOW`">In the shadow</button><p>Shadow words</p>'; } });
let n = 0; for (const w of ['Tea', 'Coffee', 'Milk']) { const d = document.createElement('div'); d.className='card'; d.style.cursor='pointer'; d.textContent = w; d.onclick = () => { location.hash = '#/item/' + w; }; list.append(d); }
const out = document.getElementById('out');
const show = () => { if (location.hash.startsWith('#/item/')) { const w = location.hash.slice(7); setTimeout(() => { list.innerHTML = ''; out.textContent = 'Detail of ' + w; }, 150); } else if (!list.children.length) location.reload(); };
addEventListener('hashchange', show); if (location.hash) show();
</script>"""
LIST = "<!doctype html><title>Orders</title>" + "".join(f'<div class=row><a href="/order/{i}">Order {i}</a></div>' for i in range(1, 41)) + '<a class=row href="/gone">Order lost</a>'

# An app's list: no links, no buttons, ten entries at a time as one scrolls, and from the top again when one comes back.
LAZY = """<!doctype html><title>Lazy</title><div id=list></div><script>
let n = 0; const more = () => { for (let k = 0; k < 10 && n < 30; k++) { n++; const i = n, d = document.createElement('div'); d.className = 'entry big'; d.style.height = '120px'; d.innerHTML = `<b>Arrived</b> ₹${i * 10} • ${i} Dec`; d.onclick = () => { location.href = '/order/' + i; }; list.append(d); } };
more(); addEventListener('scroll', () => { if (innerHeight + scrollY > document.body.scrollHeight - 80) setTimeout(more, 60); });
</script>"""

# An app that keeps the entry it showed last until the server has answered: the page moves, changes and stands still, with the words of another entry on it.
KEEPS = """<!doctype html><title>Keeps</title><div id=app></div><script>
let last = 'Order 99 Total ₹990';
const show = () => { const at = location.hash.slice(3);
  if (!at) { app.innerHTML = ''; for (let i = 1; i < 6; i++) { const d = document.createElement('div'); d.className = 'order'; d.textContent = `${i} Dec ₹${i * 10}`; d.onclick = () => { location.hash = '#/o' + i; }; app.append(d); } return; }
  app.textContent = 'Details: ' + last;
  fetch('/api/' + at).then(r => r.text()).then(t => { last = t; app.textContent = 'Details:'; setTimeout(() => { app.textContent = 'Details: ' + t; }, 200); }); };
addEventListener('hashchange', show); show();
</script>"""

# An app that has on its page only what is in view: the goods are gone when the number of the order is there.
SHY = """<!doctype html><title>Shy</title><style>body{margin:0}.part{height:900px}</style><div id=app></div><script>
const show = () => { const at = location.hash.slice(3);
  if (!at) { app.innerHTML = ''; for (let i = 1; i < 4; i++) { const d = document.createElement('div'); d.className = 'order'; d.textContent = `${i} Dec`; d.onclick = () => { location.hash = '#/o' + i; }; app.append(d); } return; }
  app.innerHTML = ['Goods', 'Bill', 'Number'].map(w => `<div class=part data-w="${w} of ${at}"></div>`).join(''); scrollTo(0, 0); fill(); };
const fill = () => document.querySelectorAll('.part').forEach(p => { const r = p.getBoundingClientRect(); p.textContent = r.top < innerHeight && r.bottom > 0 ? p.dataset.w : ''; });
addEventListener('scroll', () => setTimeout(fill, 30)); addEventListener('hashchange', show); show();
</script>"""


# Ten entries; the next ten are asked for when the end comes into view, and take three seconds. The last five only when it comes into view anew.
LATE = """<title>Late</title><div id=l></div><div id=end style="height:40px">.</div><script>
const l = document.getElementById('l'); let part = 0, busy = false;
const add = n => { for (let i = 0; i < n; i++) l.insertAdjacentHTML('beforeend', `<div class=entry style="height:120px">Entry ${l.children.length + 1}</div>`); };
add(10);
new IntersectionObserver(async es => { if (!es[0].isIntersecting || busy || part > 1) return; busy = true; part++; if (part === 1) await fetch('/api/4'); add(part === 1 ? 10 : 5); setTimeout(() => busy = false, 100); }).observe(document.getElementById('end'));
</script>"""


# A calendar that only takes notice of a date when a key goes up, reads it in its own way, and puts what it understood into the field when the button goes down somewhere else;
# a telephone number that is written with blanks; and a list whose field is empty after each entry.
DATED = """<title>Dated</title><form action=/two><input id=name name=name><input id=date name=date><input id=tel type=tel><button id=send>Go on</button></form>
<form id=todo><input id=item><button id=add>Add</button></form><ul id=u></ul><script>
const d = document.getElementById('date'), t = document.getElementById('todo'), i = document.getElementById('item'), p = document.getElementById('tel'); let read = '';
d.addEventListener('keyup', () => { read = /^\\d\\d.\\d\\d.\\d{4}$/.test(d.value) ? d.value : /^\\d{4}/.test(d.value) ? '11/03/15' : ''; });
document.addEventListener('mousedown', e => { if (e.target !== d) d.value = read; });
p.addEventListener('input', () => { p.value = p.value.replace(/^(\\d{5})(\\d{5})$/, '$1 $2'); });
t.addEventListener('submit', e => { e.preventDefault(); document.getElementById('u').insertAdjacentHTML('beforeend', '<li>' + i.value); i.value = ''; });
</script>"""


class Pages(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        body = {"/": SHOP, "/list": LIST, "/lazy": LAZY, "/keeps": KEEPS, "/shy": SHY, "/late": LATE, "/dated": DATED, "/frame": "<button onclick=\"document.body.append('FRAMED')\">Inside the frame</button>", "/two": "<title>Two</title>Second page",
                "/pictures": "<h1>Pictures</h1><img alt='Our logo' src='/logo.svg'><img alt='Fold out' style='cursor:pointer' src='/logo.svg?2'><a href='/two'><img alt='Way on' src='/logo.svg?3'></a>",
                "/logo.svg": "<svg xmlns='http://www.w3.org/2000/svg' width='80' height='40'><rect width='80' height='40'/></svg>"}.get(path)
        if m := re.fullmatch(r"/order/(\d+)", path):
            body = f"<title>Order {m[1]}</title><h1>Order {m[1]}</h1><p>Total ₹{int(m[1]) * 10}</p>"
        if m := re.fullmatch(r"/api/(\d+)", path):
            time.sleep(3 if m[1] == "4" else 0.7)
            body = f"Order {m[1]} Total ₹{int(m[1]) * 10}"
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "image/svg+xml" if path.endswith(".svg") else "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write((body or "not here").encode())

    def log_message(self, *_: object) -> None:
        pass


def ref(look: dict, words: str) -> str:
    return next(line for line in look["elements"].splitlines() if words in line).split()[0]


def test_an_address_without_a_scheme():
    assert address("localhost:8001/x") == "http://localhost:8001/x" and address("192.168.1.5") == "http://192.168.1.5" and address("blinkit.com") == "https://blinkit.com"


@pytest.mark.skipif(not _chrome_stable_present(), reason="Google Chrome Stable not installed")
def test_pages_that_are_not_easy(tmp_path: Path):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    home = f"http://127.0.0.1:{server.server_address[1]}"

    async def run() -> None:
        mgr = BrowserManager(AIBrowserConfig(profile_dir=tmp_path / "p", download_dir=tmp_path / "d", workspace_dir=tmp_path / "w"))
        ops = AIBrowserOperations(mgr)
        me = {"agent_id": "me"}
        try:
            assert (await ops.navigate(home, **me))["ok"]
            look = await ops.get_dom_snapshot(**me)
            text = look["elements"]
            for line in ('button "Slow"', 'input email "Mail" = "a@b.c"', 'input password "Password" (filled)', 'select "Country" = "India" [India | Nepal]', 'button "Not now" (disabled)',
                         'button "In the shadow"', 'button "Inside the frame"', 'clickable "Tea"', 'link "In a new tab" → /two', "(not checked)"):
                assert line in text, (line, text)
            assert "hunter2" not in json.dumps(look) and len(re.findall(r"^e\d+ ", text, re.M)) == len(set(re.findall(r"^e\d+ ", text, re.M)))
            # a handle stays with its element, also when others come before it
            coffee = ref(look, "Coffee")
            await mgr.tabs.at_hand("me").page.evaluate("() => { const b = document.createElement('button'); b.textContent = 'New first'; document.body.prepend(b); }")
            again = await ops.get_dom_snapshot(**me)
            assert ref(again, "Coffee") == coffee and ref(again, "New first") not in text
            assert (await ops.get_dom_snapshot(find="coffee", **me))["shown"] == 1
            # what a click did
            late = await ops.click("#late", **me)
            assert late.get("verified") and "LATE" in (await ops.get_visible_text(**me))["text"], late
            dead = await ops.click("#dead", **me)
            assert dead["ok"] and dead["verified"] is False and "Nothing on the page changed" in dead["note"]
            assert (await ops.click(ref(look, "In the shadow"), **me))["verified"] and "SHADOW" in (await ops.get_visible_text(**me))["text"]
            assert (await ops.click(ref(look, "Inside the frame"), **me))["ok"] and "FRAMED" in (await ops.get_visible_text(**me))["text"]
            # a page that asks, and one that only says something
            asks = await ops.click("text=Ask me", **me)
            assert asks["page_asks"]["message"] == "Really do it?"
            stuck = await ops.get_visible_text(**me)
            assert not stuck["ok"] and "browser_answer_dialog" in stuck["error"]
            assert (await ops.answer_dialog(True, **me))["requires_confirmation"]
            assert (await ops.answer_dialog(False, **me))["the_step_before"]["ok"] and "NO" in (await ops.get_visible_text(**me))["text"]
            assert (await ops.click("text=Notice", **me))["page_said"] == ["Wrong password"]
            # paying and sending wait for a look
            pay = await ops.click("text=Pay now", **me)
            assert pay["requires_confirmation"] and pay["what"] == "Pay now" and "PAID" not in (await ops.get_visible_text(**me))["text"]
            assert (await ops.click("text=Pay now", confirm_sensitive=True, **me))["ok"]
            assert (await ops.fill("#msg", "hello", **me))["verified"] and (await ops.press_key("Enter", "#msg", **me))["requires_confirmation"]
            # fields
            assert (await ops.check("#tick", **me))["checked"] is True
            assert (await ops.select_option("#land", "nepal", **me))["selected"] == ["np"]
            assert (await ops.select_option("#land", "Chile", **me))["options"] == ["India", "Nepal"]
            gone = await ops.fill("e9999", "x", **me)
            assert not gone["ok"] and "no longer on the page" in gone["error"]
            # a page behind a #, and a new tab
            there = await ops.navigate(home + "/#/item/Milk", **me)
            assert not there.get("skipped_reload") and "Detail of Milk" in (await ops.get_visible_text(**me))["text"]
            assert (await ops.navigate(home + "/", **me))["ok"]
            await ops.reload(**me)
            opened = await ops.click("text=In a new tab", **me)
            assert opened["new_tab"]["title"] == "Two" and (await ops.get_title(**me))["title"] == "Two"
            await ops.close_tab(**me)
            # steps in one call: nothing left out, a 0 is a 0
            many = await ops.run_steps([{"op": "fill", "selector": "#mail", "value": 0}, *[{"op": "wait", "seconds": 0}] * 30, {"op": "get_visible_text"}], **me)
            assert many["ok"] and many["completed_steps"] == 32 and await mgr.tabs.at_hand("me").page.input_value("#mail") == "0"
            broke = await ops.run_steps([{"op": "click", "selector": "text=Dead"}, {"op": "nonsense"}, {"op": "click", "selector": "text=Slow"}], **me)
            assert not broke["ok"] and broke["error"].startswith("Step 2 ") and "The 1 after it were not done" in broke["error"]
            # entries with nothing behind them are not clicked one by one to the end, and their words are there
            await ops.navigate(home + "/late", **me)
            bare = await ops.collect_items(item_selector=".entry", **me)
            assert bare["ok"] and bare["stop_reason"] == "nothing_behind" and len(bare["not_read"]) == 3 and [i["summary_text"] for i in bare["items"]][:10] == [f"Entry {n}" for n in range(1, 11)], bare
            await ops.navigate(home, **me)
            # a list in one call: links beside it, cards of an app by a click, each with its own words
            cards = await ops.collect_items(item_selector=".card", **me)
            assert [i["detail_text"].count(f"Detail of {w}") for i, w in zip(cards["items"], ("Tea", "Coffee", "Milk"))] == [1, 1, 1], cards
            await ops.navigate(home + "/list", **me)
            got = await ops.collect_items(item_selector=".row", **me)
            whole = json.loads((tmp_path / "w" / got["data_path"]).read_text(encoding="utf-8"))["items"]
            assert (got["matched"], got["succeeded"], got["failed"]) == (41, 40, 1) and all(f"Total ₹{i * 10}" in whole[i - 1]["detail_text"] for i in range(1, 41))
            assert "404" in got["not_read"][0]["error"] and (await ops.get_url(**me))["url"].endswith("/list")
            refs = re.findall(r"^(e\d+) link", (await ops.get_dom_snapshot(**me))["elements"], re.M)[3:6]
            assert [i["summary_text"] for i in (await ops.collect_items(refs=refs, **me))["items"]] == ["Order 4", "Order 5", "Order 6"]
            # a selector that fits nothing is answered with what repeats on the page; a click's selector is good; entries further down are found again after each one
            await ops.navigate(home + "/lazy", **me)
            for wrong in ("button", "div:::nonsense"):
                none = await ops.collect_items(item_selector=wrong, **me)
                assert not none["ok"] and "div.entry.big" in none["error"], none
            assert (await ops.scroll_to_load(item_selector=".entry", **me))["ok"]
            far = await ops.collect_items(item_selector="div.entry:has-text('Dec')", start=24, **me)
            assert (far["matched"], far["succeeded"], far["failed"]) == (30, 7, 0) and [f"Total ₹{i * 10}" in x["detail_text"] for i, x in enumerate(far["items"], 24)] == [True] * 7, far
            # each entry has its own words, also in an app that shows the one before until its server has answered (eighteen orders were read one place off, 2026-12-31)
            await ops.navigate(home + "/keeps", **me)
            own = await ops.collect_items(item_selector=".order", **me)
            assert [x["detail_text"] for x in own["items"]] == [f"Details: Order {i} Total ₹{i * 10}" for i in range(1, 6)], own
            await ops.navigate(home + "/shy", **me)
            shy = await ops.collect_items(item_selector=".order", **me)
            assert [x["detail_text"].split() for x in shy["items"]] == [f"Goods of {i} Bill of {i} Number of {i}".split() for i in range(1, 4)], shy
            # what the time was too short for is named with its words, so that whoever wanted it sees that it is missing
            await ops.navigate(home + "/keeps", **me)
            short = await ops.collect_items(item_selector=".order", max_seconds=2, **me)
            assert short["stop_reason"] == "max_seconds" and short["go_on_with"]["entries"][-1] == {"index": 5, "summary_text": "5 Dec ₹50"}, short
            # a picture is there too: nobody could be shown a logo the look at the page said nothing about (2026-12-31)
            await ops.navigate(home + "/pictures", **me)
            await ops.wait_for(text="Pictures", **me)
            seen = await ops.get_dom_snapshot(**me)
            assert "Our logo" not in seen["elements"] and seen["pictures"].startswith("2 more pictures") and f'clickable picture "Fold out" 80x40 src {home}/logo.svg?2' in seen["elements"], seen
            assert f'picture "Our logo" 80x40 src {home}/logo.svg' in (await ops.get_dom_snapshot(find="logo picture", **me))["elements"]
            # why a page misbehaves, and how it looks on a phone
            await mgr.tabs.at_hand("me").page.evaluate("() => { console.log('all well'); setTimeout(() => { throw new Error('broken here'); }); return new Promise(done => setTimeout(done, 50)); }")
            await ops.reload(**me)
            said = (await ops.get_console(**me))["messages"]
            assert any(m["text"] == "all well" for m in said) and any(m["type"] == "page error" and "broken here" in m["text"] for m in said)
            assert not any(m["text"] == "all well" for m in (await ops.get_console(only_errors=True, **me))["messages"])
            window = (await ops.get_viewport(**me))["width"]
            assert (await ops.set_viewport(375, 812, **me))["width"] == 375 and (await ops.set_viewport(**me))["width"] == window
            # nobody works in the tab of another
            assert "browser_navigate" in (await ops.get_visible_text(agent_id="other"))["error"]
            assert (await ops.navigate(home + "/two", agent_id="other"))["tab_id"] != (await ops.get_url(**me))["tab_id"]
            # what was opened for the person stays, and a page read by the platform leaves nothing behind
            await ops.open_for_person(home + "/two")
            read = await ops.read_page(home + "/list", picture=True)
            assert "Order 40" in read["html"] and read["to_its_end"] and read["picture"]
            mgr.acquire_job("me")
            assert (await mgr.release_job("me"))["browser_closed"] is False and [t["owner_agent_id"] for t in mgr.tabs.list_tabs()].count("open_app") == 1
        finally:
            await mgr.shutdown()

    try:
        asyncio.run(run())
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.skipif(not _chrome_stable_present(), reason="Google Chrome Stable not installed")
def test_a_list_that_became_shorter_is_loaded_on_again(tmp_path: Path):
    """Twenty orders were read, the page went back to its first ten, "the list has 10 entries" was the answer to start=21: the agent took every order for listed twice (2026-12-31)."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    async def run() -> None:
        mgr = BrowserManager(AIBrowserConfig(profile_dir=tmp_path / "p", download_dir=tmp_path / "d", workspace_dir=tmp_path / "w"))
        ops, me = AIBrowserOperations(mgr), {"agent_id": "me", "item_selector": ".entry"}
        try:
            await ops.navigate(f"http://127.0.0.1:{server.server_address[1]}/lazy", agent_id="me")
            await ops.navigate(f"http://127.0.0.1:{server.server_address[1]}/late", agent_id="me")
            late = await ops.scroll_to_load(**me)
            assert late["item_count"] == 25 and late["stop_reason"] == "reached_bottom" and not late["has_more_possible"], late
            assert late["loaded_now"]["new_lines"] == 15 and late["loaded_now"]["first"][0] == "Entry 11" and late["loaded_now"]["last"][-1] == "Entry 25", late
            await ops.navigate(f"http://127.0.0.1:{server.server_address[1]}/lazy", agent_id="me")
            await ops.scroll_to_load(agent_id="me")
            whole = await ops.collect_items(max_items=1, **me)
            assert whole["matched"] == 30 and whole["list_now"]["entries"] == 10, whole
            on = await ops.collect_items(start=21, max_items=2, **me)
            assert [(x["index"], x["detail_text"].split()[1]) for x in on["items"]] == [(21, "21"), (22, "22")], on
            assert "ends with its entry 30" in (await ops.collect_items(start=31, **me))["error"]
            short = await ops.collect_items(mode="summary", **me)
            assert short["ok"] and "list_now" not in short
        finally:
            await mgr.shutdown()

    try:
        asyncio.run(run())
    finally:
        server.shutdown()


def test_a_page_the_starting_browser_gave_up_is_opened_once_more():
    from agentoodle.ai_browser import page as pages

    class Page:
        def __init__(self, *errors):
            self.errors, self.asked = list(errors), 0

        async def goto(self, url, **_):
            self.asked += 1
            if self.errors:
                raise RuntimeError(self.errors.pop(0))
            return url

        async def wait_for_load_state(self, *_, **__):
            return None

    page = Page("Page.goto: net::ERR_ABORTED at https://a.example/")
    assert asyncio.run(pages.goto(page, "https://a.example/")) == "https://a.example/" and page.asked == 2
    for errors in (["net::ERR_ABORTED", "net::ERR_ABORTED"], ["net::ERR_NAME_NOT_RESOLVED"], ["Download is starting net::ERR_ABORTED"]):
        page = Page(*errors)
        with pytest.raises(RuntimeError):
            asyncio.run(pages.goto(page, "https://a.example/"))
        assert page.asked == len(errors)


def test_a_tab_that_is_being_brought_back_is_not_taken_for_an_empty_one(tmp_path):
    from agentoodle.ai_browser.sessions import TabRegistry

    class Page:
        url = "about:blank"

        def is_closed(self):
            return False

    tabs = TabRegistry()
    tab = tabs.register(Page(), owner_agent_id="shared")
    assert tabs.at_hand("job", empty=True) is tab and tabs.at_hand("", empty=True) is tab
    tab.coming = "https://a.example/"
    assert tabs.at_hand("job", empty=True) is None and tabs.at_hand("", empty=True) is None
    manager = BrowserManager(AIBrowserConfig(profile_dir=tmp_path / "p", download_dir=tmp_path / "d", workspace_dir=tmp_path / "w"))
    manager.tabs = tabs
    manager._save_tabs_snapshot()
    assert manager._load_saved_tabs() == ["https://a.example/"]            # and it is not forgotten when the browser ends meanwhile


@pytest.mark.skipif(not _chrome_stable_present(), reason="Google Chrome Stable not installed")
def test_a_form_is_not_sent_with_a_field_the_page_changed(tmp_path: Path):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    home = f"http://127.0.0.1:{server.server_address[1]}"

    async def run() -> None:
        mgr = BrowserManager(AIBrowserConfig(profile_dir=tmp_path / "p", download_dir=tmp_path / "d", workspace_dir=tmp_path / "w"))
        ops = AIBrowserOperations(mgr)
        me = {"agent_id": "me"}
        put = lambda date: [{"op": "fill", "selector": "#name", "value": "Asha"}, {"op": "fill", "selector": "#tel", "value": "9876543210"}, {"op": "fill", "selector": "#date", "value": date}, {"op": "click", "selector": "#send"}]  # noqa: E731
        try:
            assert (await ops.navigate(home + "/dated", **me))["ok"]
            lost = await ops.run_steps(put("2027-03-15"), **me)
            assert not lost["ok"] and "#date (put in: '2027-03-15', stands there now: '11/03/15')" in lost["error"] and len(lost["steps"][-1]["not_kept"]) == 1, lost
            assert (await ops.get_url(**me))["url"].endswith("/dated")
            # the way the page wants it goes through, with everything in it
            sent = await ops.run_steps(put("03/15/2027"), **me)
            assert sent["ok"] and "name=Asha&date=03%2F15%2F2027" in (await ops.get_url(**me))["url"], sent
            # an empty one is told too, and typing is looked at like filling in
            await ops.navigate(home + "/dated", **me)
            await ops.type_text("#date", "soon", **me)
            gone = await ops.click("#send", **me)
            assert not gone["ok"] and gone["not_kept"][0]["stands_there_now"] == "", gone
            # told once: the same click again sends it as it is
            await ops.navigate(home + "/dated", **me)
            assert not (await ops.run_steps(put("soon"), **me))["ok"]
            assert (await ops.click("#send", **me))["ok"] and "name=Asha&date=" in (await ops.get_url(**me))["url"]
            # a field that a page empties because it took the entry holds nothing up
            await ops.navigate(home + "/dated", **me)
            many = await ops.run_steps([s for n in ("milk", "tea", "salt") for s in ({"op": "fill", "selector": "#item", "value": n}, {"op": "click", "selector": "#add"})], **me)
            assert many["ok"] and "salt" in (await ops.get_visible_text(**me))["text"], many
        finally:
            await mgr.shutdown()

    try:
        asyncio.run(run())
    finally:
        server.shutdown()


@pytest.mark.skipif(not _chrome_stable_present(), reason="Google Chrome Stable not installed")
def test_a_page_without_a_picture_can_be_clicked_and_its_file_has_a_short_name(tmp_path: Path, monkeypatch):
    """On a computer without free memory a page was not drawn, and every click on it ran into its time limit (2027-01-01)."""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pages)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    async def never(_page, _most) -> bool:
        return False

    async def run() -> None:
        mgr = BrowserManager(AIBrowserConfig(profile_dir=tmp_path / "p", download_dir=tmp_path / "d", workspace_dir=tmp_path / "w"))
        ops = AIBrowserOperations(mgr)
        monkeypatch.setattr(ops, "_draws", never)
        monkeypatch.setattr(interaction, "drawn", never)
        me = {"agent_id": "me"}
        try:
            await ops.navigate(f"http://127.0.0.1:{server.server_address[1]}/dated", **me)
            await ops.fill("#name", "Asha", **me)
            did = await ops.click("#send", **me)
            assert did["ok"] and "without_picture" in did["method"] and "name=Asha" in (await ops.get_url(**me))["url"], did
            said = await ops.get_visible_text(**me)
            # a list that loads as one scrolls: without pictures the page hears nothing of the scrolling from the browser; ten of a hundred were "all" (2027-01-01)
            await mgr.context.add_init_script("addEventListener('scroll', e => { if (e.isTrusted) e.stopImmediatePropagation(); }, true)")
            await ops.run_steps([{"name": "navigate", "arguments": {"url": f"http://127.0.0.1:{server.server_address[1]}/lazy"}}], **me)
            got = await ops.scroll_to_load(item_selector=".entry", max_seconds=40, **me)
            assert got["item_count"] == 30 and got["stop_reason"] == "not_drawn" and got["has_more_possible"] and "note" in got, got
            entries = await ops.collect_items(item_selector=".entry", max_items=2, **me)
            assert entries["succeeded"] == 2, entries
            assert re.fullmatch(r"_browser_data/text_[a-z]{4}\.json", said["data_path"]) and "Second page" in (tmp_path / "w" / said["data_path"]).read_text(encoding="utf-8")
        finally:
            await mgr.shutdown()

    try:
        asyncio.run(run())
    finally:
        server.shutdown()
