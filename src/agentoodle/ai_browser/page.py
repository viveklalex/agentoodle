"""What stands on a page and can be used there: every element with a short handle that stays with it, read in the page itself.

A handle (e12) belongs to one element for as long as that element lives; the number after it is never given twice in a tab. They were counted anew at every look before, so
a handle from the look before could mean another button by then (2026-12-31). Shadow parts and visible frames are read too: many sign-in and pay boxes live in them.
"""
from __future__ import annotations

import asyncio
import re
import time
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

from agentoodle.ai_browser.verifier import capture_page_state

REF = re.compile(r"^(?:ref=)?\[?(e\d+)\]?$", re.IGNORECASE)
HAS_TEXT = re.compile(r":has-text\(\s*(['\"])(.*?)\1\s*\)")
SHOWN_TEXT, SHOWN_LINK, SHOWN_OPTIONS = 200, 160, 30       # what one line shows of an element; the whole stands in the file beside it

# Everything that can be used, in the order of the page. `start`: the last number this tab has given.
_READ = r"""(start) => {
  let last = start;
  const taken = new Set(), nodes = [];
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const ROLES = new Set(['button','link','tab','textbox','searchbox','combobox','listbox','option','checkbox','radio','switch','menuitem','menuitemcheckbox','menuitemradio','slider','spinbutton','treeitem']);
  const own = el => {
    const t = el.tagName;
    if (t === 'INPUT') return el.type !== 'hidden';
    if (t === 'A') return el.hasAttribute('href') || el.hasAttribute('onclick');
    return t === 'BUTTON' || t === 'SELECT' || t === 'TEXTAREA' || t === 'SUMMARY' || el.isContentEditable && !(el.parentElement && el.parentElement.isContentEditable)
      || ROLES.has(el.getAttribute('role')) || el.hasAttribute('onclick');
  };
  const heading = el => /^H[1-6]$/.test(el.tagName) || el.getAttribute('role') === 'heading';
  const parentOf = el => el.parentElement || (el.getRootNode() instanceof ShadowRoot ? el.getRootNode().host : null);
  const cursor = el => getComputedStyle(el).cursor;
  const tall = el => el.getBoundingClientRect().height > 420;
  const said = (el, root) => {
    const by = clean((el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map(i => { const x = root.getElementById ? root.getElementById(i) : null; return x ? x.innerText : ''; }).join(' '));
    const field = /^(INPUT|SELECT|TEXTAREA)$/.test(el.tagName);
    const text = field || el.isContentEditable ? '' : clean(el.innerText);
    if (text) return text;
    const label = field && el.labels && el.labels.length ? clean(Array.from(el.labels).map(l => l.innerText).join(' ')) : '';
    const inside = field ? null : el.querySelector('img[alt]:not([alt=""]), svg title, [aria-label]');
    return by || clean(el.getAttribute('aria-label')) || label || clean(el.getAttribute('placeholder')) || (/^(button|submit|reset)$/.test(el.type || '') ? clean(el.value) : '')
      || clean(el.getAttribute('title')) || clean(el.getAttribute('alt')) || (inside ? clean(inside.getAttribute('alt') || inside.getAttribute('aria-label') || inside.textContent) : '');
  };
  const secret = el => el.type === 'password' || /password|^cc-|one-time-code/.test(el.getAttribute('autocomplete') || '');
  const state = (el, n) => {
    const t = el.tagName, box = t === 'LABEL' && el.control ? el.control : el;
    if (box.type === 'checkbox' || box.type === 'radio') n.checked = !!box.checked;
    else if (t === 'INPUT' && box.type === 'file') { if (el.files && el.files.length) n.value = Array.from(el.files).map(f => f.name).join(', '); }
    else if (t === 'INPUT' && !/^(button|submit|reset|image)$/.test(el.type) || t === 'TEXTAREA') { if (el.value) { if (secret(el)) n.filled = true; else n.value = el.value; } }
    else if (t === 'SELECT') { n.value = Array.from(el.selectedOptions).map(o => clean(o.text)).join(', '); n.options = Array.from(el.options).map(o => clean(o.text) + (o.disabled ? ' (disabled)' : '')); }
    else if (el.isContentEditable) { const v = clean(el.innerText); if (v) n.value = v; }
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') n.disabled = true;
    if (el.readOnly) n.readonly = true;
    if (el.required || el.getAttribute('aria-required') === 'true') n.required = true;
    if (el.getAttribute('aria-invalid') === 'true') n.invalid = true;
    for (const k of ['expanded', 'selected', 'pressed', 'checked']) { const v = el.getAttribute('aria-' + k); if (v === 'true' || v === 'false' && (k === 'expanded' || k === 'checked')) n[k] = v === 'true'; }
    if (t === 'SUMMARY' && el.parentElement && el.parentElement.tagName === 'DETAILS') n.expanded = el.parentElement.open;
    if (el.getAttribute('aria-current') && el.getAttribute('aria-current') !== 'false') n.current = true;
  };
  const look = (el, root) => {
    if (el.ownerSVGElement) return;
    const picture = el.tagName === 'IMG' && el.naturalWidth > 1;
    let only_seen = false;                                         // a picture nothing can be done with: counted and found, not listed among what can be used
    const mine = own(el), head = heading(el), upload = el.tagName === 'INPUT' && el.type === 'file';
    const r = el.getBoundingClientRect();
    if (!upload) {
      if (r.width < 1 || r.height < 1) return;
      const st = getComputedStyle(el);
      if (st.visibility !== 'visible') return;
      if (!mine && !head && picture) {
        const up = parentOf(el);
        only_seen = st.cursor !== 'pointer' || !!up && cursor(up) === 'pointer';
      } else if (!mine && !head) {
        if (st.cursor !== 'pointer' && !(el.tabIndex >= 0 && el.hasAttribute('tabindex'))) return;
        if (tall(el) || el === document.body) return;
        const up = parentOf(el);                                  // the pointer is handed down: only where it begins is the thing to click
        if (st.cursor === 'pointer' && up && cursor(up) === 'pointer' && (own(up) || !tall(up))) return;
      }
    }
    const n = {ref: '', tag: el.tagName.toLowerCase()};
    const text = said(el, root);
    if (!mine && !head) {
      const only = el.querySelector('a[href],button');
      if (only && clean(only.innerText) === text) return;          // a frame round one button says nothing the button does not
    }
    const ref = el.getAttribute('data-ab-ref');
    if (ref && !taken.has(ref)) n.ref = ref; else { last += 1; n.ref = 'e' + last; el.setAttribute('data-ab-ref', n.ref); }
    taken.add(n.ref);
    const role = el.getAttribute('role'); if (role) n.role = role;
    if (el.id) n.id = el.id;
    const name = el.getAttribute('name'); if (name) n.name = name;
    if (el.tagName === 'INPUT') n.type = el.type;
    if (text) n.text = text;
    else if (!head) { const c = clean(el.getAttribute('data-testid') || (typeof el.className === 'string' ? el.className : '')); if (c) n.looks_like = c; }
    if (el.tagName === 'A' && el.getAttribute('href')) n.href = el.getAttribute('href');
    if (picture) { n.src = el.currentSrc || el.src; n.size = `${el.naturalWidth}x${el.naturalHeight}`; if (only_seen) n.picture = true; }
    if (upload && r.width < 1) n.hidden = true;
    state(el, n);
    nodes.push(n);
  };
  const walk = root => { for (const el of root.querySelectorAll('*')) { look(el, root); if (el.shadowRoot) walk(el.shadowRoot); } };
  walk(document);
  return {nodes, last};
}"""

# The words on a page as they are shown, with what stands in open shadow parts (innerText leaves it out).
TEXT = r"""() => {
  const more = [];
  const walk = root => { for (const el of root.querySelectorAll('*')) if (el.shadowRoot) {
    const r = el.getBoundingClientRect();
    if (r.width >= 1 && r.height >= 1) for (const c of el.shadowRoot.children) if (!/^(STYLE|SCRIPT|SLOT)$/.test(c.tagName) && c.innerText) more.push(c.innerText);
    walk(el.shadowRoot);
  } };
  walk(document);
  return (document.body ? document.body.innerText : '') + (more.length ? '\n' + more.join('\n') : '');
}"""


async def ask(frame: Any, script: str, arg: Any = None) -> Any:
    """Run a reading script in a page or frame; once more when the page was just changing to another one."""
    try:
        return await (frame.evaluate(script, arg) if arg is not None else frame.evaluate(script))
    except Exception as exc:  # noqa: BLE001
        if not any(w in str(exc).lower() for w in ("context was destroyed", "navigat", "cannot find context")):
            raise
        await frame.wait_for_load_state("domcontentloaded", timeout=10_000)
        return await (frame.evaluate(script, arg) if arg is not None else frame.evaluate(script))


async def frames(page: Any) -> list[Any]:
    """The page itself, then every frame in it that can be seen."""
    async def seen(frame: Any) -> bool:
        try:
            box = await (await frame.frame_element()).bounding_box()
            return bool(box and box["width"] >= 20 and box["height"] >= 20)
        except Exception:  # noqa: BLE001 - gone, or not to be looked into
            return False

    inner = [f for f in page.frames if f != page.main_frame]
    if not inner:
        return [page.main_frame]
    try:
        shown = await asyncio.wait_for(asyncio.gather(*(seen(f) for f in inner)), timeout=3)
    except asyncio.TimeoutError:
        shown = [False] * len(inner)
    return [page.main_frame, *(f for f, ok in zip(inner, shown) if ok)]


async def elements(tab: Any) -> list[dict[str, Any]]:
    """Everything on the page that can be used, each with its handle."""
    out: list[dict[str, Any]] = []
    for frame in await frames(tab.page):
        try:
            got = await (ask(frame, _READ, tab.refs) if frame == tab.page.main_frame else asyncio.wait_for(ask(frame, _READ, tab.refs), timeout=4))
        except Exception:  # noqa: BLE001
            if frame == tab.page.main_frame:
                raise
            continue
        tab.refs = max(tab.refs, int(got["last"]))
        out += [{**n, "frame": frame.url} for n in got["nodes"]] if frame != tab.page.main_frame else got["nodes"]
    return out


async def text(page: Any) -> str:
    """All words on the page, those in its frames under the address of the frame."""
    parts = []
    for frame in await frames(page):
        try:
            said = str(await (ask(frame, TEXT) if frame == page.main_frame else asyncio.wait_for(ask(frame, TEXT), timeout=4)) or "")
        except Exception:  # noqa: BLE001
            if frame == page.main_frame:
                raise
            continue
        if said.strip():
            parts.append(said if frame == page.main_frame else f"[in the frame {frame.url}]\n{said}")
    return "\n\n".join(parts)


_KINDS = {"a": "link", "div": "clickable", "span": "clickable", "li": "clickable", "article": "clickable", "td": "clickable", "tr": "clickable", "svg": "clickable", "img": "clickable picture"}


# Go to the top, to the end, or one screen further down; false when there is nothing further. Only as far as the page reached at first: one that grows for ever has an end here too.
_GO = r"""(where) => {
  let c = null, best = 0;
  for (const el of document.querySelectorAll('div,main,section,ul,article')) {
    const more = el.scrollHeight - el.clientHeight;
    if (more < 40 || el.clientHeight < 180 || el.clientWidth < 200 || !/(auto|scroll)/.test(getComputedStyle(el).overflowY)) continue;
    if (el.clientHeight * Math.min(more, 4000) > best) { best = el.clientHeight * Math.min(more, 4000); c = el; }
  }
  const all = [document.scrollingElement || document.documentElement, c].filter(Boolean);
  if (where === 'top') { window.__abEnds = all.map(e => e.scrollHeight); all.forEach(e => { e.scrollTop = 0; }); return true; }
  let moved = false;
  all.forEach((e, i) => {
    const end = Math.min(e.scrollHeight, (window.__abEnds || [])[i] || e.scrollHeight), was = e.scrollTop;
    if (was + e.clientHeight < end - 4) { e.scrollTop = where === 'end' ? end : was + e.clientHeight * 0.7; moved = moved || e.scrollTop > was; }
  });
  return moved;
}"""


def joined(first: str, then: str) -> str:
    """Two looks at one page as one text: what stands in both once, what only one of them has at its place."""
    a, b, out = first.split("\n"), then.split("\n"), []
    for kind, a1, a2, b1, b2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        out += a[a1:a2] if kind == "equal" else [*a[a1:a2], *b[b1:b2]]
    return "\n".join(out)


async def settled(page: Any, answers: float, pause: float = 0.3, whole: bool = False) -> str:
    """The words of a page once it stands still: the same in two looks, `pause` apart. `whole`: to its end, also where only what is in view is on the page at all. An order had come without its number,
    which its site puts there when one scrolls to it; and the goods were gone by then (2026-12-31)."""
    async def look(most: float) -> str:
        said, until = (await text(page)).strip(), asyncio.get_running_loop().time() + most
        while asyncio.get_running_loop().time() < until:
            await asyncio.sleep(max(0.05, pause))
            if (now := (await text(page)).strip()) == said:
                break
            said = now
        return said

    await quiet(page, answers=answers)
    said = await look(4.0)
    if not whole:
        return said
    await page.evaluate(_GO, "top")
    if not await page.evaluate(_GO, "end") or await look(1.5) == said:             # it is all there at once, as most pages are
        return said
    await page.evaluate(_GO, "top")
    said = joined(await look(1.5), said)
    while await page.evaluate(_GO, "on"):
        await quiet(page, 1.0)
        said = joined(said, await look(1.5))
    return said


def _short(value: str, most: int) -> str:
    return value if len(value) <= most else f"{value[:most]}… (+{len(value) - most} characters)"


def line(node: dict[str, Any]) -> str:
    """One element in one line: e12 button "Add to cart" (disabled)."""
    kind = "picture" if node.get("picture") else node.get("role") or _KINDS.get(node["tag"], node["tag"])
    if node["tag"] == "input":
        kind = f"input {node.get('type') or 'text'}" + (f" {node['role']}" if node.get("role") else "")
    words = [node["ref"], kind]
    if node.get("text"):
        words.append(f'"{_short(node["text"], SHOWN_TEXT)}"')
    elif node.get("name") or node.get("id"):
        words.append(f"[{node.get('name') or node.get('id')}]")
    elif node.get("looks_like"):
        words.append(f"[{_short(node['looks_like'], 60)}]")
    if node.get("value") is not None:
        words.append(f'= "{_short(str(node["value"]), SHOWN_TEXT)}"')
    if node.get("options"):
        shown = node["options"][:SHOWN_OPTIONS]
        words.append("[" + " | ".join(shown) + (f" | … {len(node['options']) - len(shown)} more" if len(node["options"]) > len(shown) else "") + "]")
    if node.get("href"):
        words.append(f"→ {_short(node['href'], SHOWN_LINK)}")
    if node.get("src"):                                    # whole, so that it can be shown or fetched; only a picture written out as text is told by its beginning
        words.append(f"{node.get('size')} src {_short(node['src'], 60) if node['src'].startswith('data:') else node['src']}")
    marks = [k for k in ("filled", "disabled", "readonly", "required", "invalid", "hidden", "current", "selected", "pressed") if node.get(k)]
    marks += [("checked" if node["checked"] else "not checked")] if "checked" in node else []
    marks += [("open" if node["expanded"] else "closed")] if "expanded" in node else []
    return " ".join(words) + (f" ({', '.join(marks)})" if marks else "")


def lines(nodes: list[dict[str, Any]]) -> str:
    out, frame = [], ""
    for n in nodes:
        if n.get("frame", "") != frame:
            frame = n.get("frame", "")
            out.append(f"in the frame {frame}:")
        out.append(line(n))
    return "\n".join(out)


def nearest(nodes: list[dict[str, Any]], words: str, most: int) -> list[dict[str, Any]]:
    """The elements that share the most words with these."""
    asked = {w for w in re.findall(r"\w+", words.lower()) if len(w) > 1}
    scored = [(len(asked & set(re.findall(r"\w+", str(n.get("text") or n.get("value") or n.get("name") or "").lower()))), i) for i, n in enumerate(nodes)]
    return [nodes[i] for score, i in sorted(scored, key=lambda s: (-s[0], len(str(nodes[s[1]].get("text") or "")))) if score][:most]


async def goto(page: Any, url: str, *, wait_until: str = "domcontentloaded", timeout: float = 30_000) -> Any:
    """Open an address. A browser that has just started may still be putting up a page of its own, and gives up ours for it: then it is asked once more.
    The first page after a start had failed for that, and the agent did the whole job without the browser (2026-12-31)."""
    try:
        return await page.goto(url, wait_until=wait_until, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - every other error goes on as it is
        if "ERR_ABORTED" not in str(exc) or "ownload" in str(exc):
            raise
    try:
        await page.wait_for_load_state("domcontentloaded", timeout=timeout)
    except Exception:  # noqa: BLE001, S110 - only waited for
        pass
    return await page.goto(url, wait_until=wait_until, timeout=timeout)


class _Asks:
    """What a page is asking its own server for right now, and which of its addresses never answer soon (they are held open for news)."""
    HELD = 8.0

    def __init__(self) -> None:
        self.open: dict[Any, float] = {}
        self.held: set[str] = set()

    @staticmethod
    def _to(url: str) -> str:
        return url.split("?")[0].split("#")[0]

    def begun(self, request: Any) -> None:
        if request.resource_type in {"fetch", "xhr"}:
            self.open[request] = time.monotonic()

    def over(self, request: Any) -> None:
        since = self.open.pop(request, None)
        if since is not None and time.monotonic() - since > self.HELD:
            self.held.add(self._to(request.url))

    def waits(self, site: str) -> bool:
        now = time.monotonic()
        for request, since in list(self.open.items()):
            if now - since > self.HELD:
                self.held.add(self._to(request.url))
                del self.open[request]
        return any(_site(r.url) == site and self._to(r.url) not in self.held for r in self.open)


_ASKS: WeakKeyDictionary[Any, _Asks] = WeakKeyDictionary()


def _site(url: str) -> str:
    return ".".join((urlsplit(url).hostname or "").split(".")[-2:])


def watch(page: Any) -> None:
    """Know from now on what this page is waiting for."""
    if page not in _ASKS:
        asks = _ASKS[page] = _Asks()
        page.on("request", asks.begun)
        page.on("requestfinished", asks.over)
        page.on("requestfailed", asks.over)


async def quiet(page: Any, most: float = 2.5, was: Any = None, answers: float = 2.5) -> None:
    """Wait until a page that builds itself has something on it and stands still, at most this many seconds. Read too early, a page says "Loading".
    `was`: how it was before (capture_page_state); an app that only changed its address shows the old page a moment longer.
    A page that still waits for its server does not stand still, whatever it shows: an app showed the order before until the new one had come (2026-12-31).
    `answers`: how long the server is waited for at most."""
    loop, before = asyncio.get_running_loop(), None
    if was is not None:
        until = loop.time() + 1.5
        while loop.time() < until and (now := await capture_page_state(page)) is not None and now.text_hash == was.text_hash:
            await asyncio.sleep(0.08)
    until, arrive, asks = loop.time() + most, loop.time() + answers, _ASKS.get(page)
    while loop.time() < until:
        if asks is not None and loop.time() < arrive and asks.waits(_site(str(page.url or ""))):
            before, until = None, max(until, loop.time() + min(most, 1.0))       # what has just come still has to be put on the page
            await asyncio.sleep(0.05)
            continue
        try:
            now = await page.evaluate("() => [document.readyState !== 'loading', document.body ? document.body.innerText.length : 0, document.getElementsByTagName('*').length]")
        except Exception:  # noqa: BLE001 - it is changing right now
            now = None
        if now and now == before and now[0] and now[1] > 0:
            return
        before = now
        await asyncio.sleep(0.12)
