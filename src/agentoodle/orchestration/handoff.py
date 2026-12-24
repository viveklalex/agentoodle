"""What an agent gets from the agents before it: their whole results as far as the model can read, and the entries behind them.

An agent that collected twenty things answers with a list of twenty lines. The next one has to compare them, and the texts it needs
stayed behind in the first agent's tool results. So the entries a result mentions go along with it, word for word, and in a run
per item each run gets the entry of its own item. Nothing here knows what the entries are about.
"""
from __future__ import annotations

import json
import re
from typing import Any

from agentoodle.llm.context import CHARS_PER_TOKEN, char_cap, window
from agentoodle.orchestration import shelf

SHARE = 0.4          # of what the model can read; the rest is for its own work

UNSAID = "ALSO FOUND by this step but not mentioned in its result: when your step is to go through what was found, go through these too"


def room(model: str | None) -> int:
    """Characters all hand-offs to one agent may take together."""
    tokens, remote = window(model)
    whole = int(tokens * CHARS_PER_TOKEN)
    return max(14000, int((whole if remote else min(whole, char_cap())) * SHARE))


def shares(sizes: dict[str, int], total: int) -> dict[str, int]:
    """Everybody gets what they need; only when that is too much, the long ones give way and the short ones stay whole."""
    out, left = {}, total
    for i, k in enumerate(sorted(sizes, key=lambda k: sizes[k])):
        out[k] = min(sizes[k], max(500, left // (len(sizes) - i)))
        left -= out[k]
    return out


KEPT = "entries"      # in a saved step, whose tool results are cut short


def entries(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The entries (each with its own link and text) that an agent's tools returned, once each."""
    found: dict[str, dict[str, Any]] = {str(x["url"]): x for x in result.get(KEPT) or [] if isinstance(x, dict) and x.get("url") and x.get("text")}
    for call in result.get("tools_used") or []:
        got = call.get("result") if isinstance(call, dict) else None
        for value in got.values() if isinstance(got, dict) and got.get("ok") is not False else []:
            for x in value if isinstance(value, list) else []:
                if isinstance(x, dict) and x.get("url") and x.get("text"):
                    found.setdefault(str(x["url"]), x)
    return list(found.values())


def kept(result: dict[str, Any], most: int = 200, chars: int = 4000) -> dict[str, Any]:
    """What a saved step keeps of its entries: a job that goes on after a restart handed over a list without a single link or text."""
    rows, lines, read = entries(result)[:most], linked(result), files_read(result)
    return {**({KEPT: [{**r, "text": str(r["text"])[:chars]} for r in rows]} if rows else {}), **({LINKED: lines} if lines else {}), **({READ: read} if read else {})}


READ = "files_read"


def _files(result: dict[str, Any]) -> list[tuple[str, str]]:
    """(path, text) of every file a step read, as its tool gave it back."""
    def strings(x: Any):
        if isinstance(x, dict | list):
            for v in x.values() if isinstance(x, dict) else x:
                yield from strings(v)
        elif isinstance(x, str):
            try:
                inner = json.loads(x) if x.lstrip()[:1] in ("{", "[") else None
            except ValueError:
                inner = None
            yield from strings(inner) if isinstance(inner, dict | list) else [x]
    out = []
    for call in result.get("tools_used") or []:
        asked, got = (call.get("arguments"), call.get("result")) if isinstance(call, dict) else (None, None)
        path = str(asked.get("path") or asked.get("file_path") or "") if isinstance(asked, dict) else ""
        if path and not asked.get("content") and isinstance(got, dict) and got.get("ok") is not False:
            out.append((path, max(strings(got), key=len, default="")))
    return out


def files_read(result: dict[str, Any], most: int = 12000) -> list[dict[str, str]]:
    """The originals a step worked from, whole, when they are few and short: who comes later works from them, not from a retelling."""
    found = {p: t for p, t in _files(result) if len(t) > 200} if READ not in result else {x["path"]: x["text"] for x in result[READ] or []}
    return [{"path": p, "text": t} for p, t in found.items()] if sum(map(len, found.values())) <= most else []


def _originals(text: str, result: dict[str, Any], budget: int) -> str:
    """The files behind a result that does not hold most of their words; "" when there is no room for them. They come first: an agent that got the notes about
    a resume before the resume itself wrote its document in the style of the notes (2026-12-24)."""
    said, out = set(_plain(text).split()), ""
    for f in files_read(result):
        words = set(_plain(f["text"]).split())
        if sum(w in said for w in words) < 0.95 * len(words):
            out += f"THE FILE THIS STEP READ, word for word ({f['path']}). Work from it; what is said about it below is only a retelling:\n{f['text']}\n\n"
    return out + "WHAT THE STEP SAID ABOUT IT:\n" if out and len(out) <= budget else ""


LINKED = "linked_lines"


def linked(result: dict[str, Any], most: int = 40) -> list[str]:
    """The lines with links in the files a step read. A step that retells a file leaves the addresses out, and nobody after it can know them."""
    if LINKED in result:
        return list(result[LINKED] or [])
    out: dict[str, None] = {}
    for _, text in _files(result):
        out.update(dict.fromkeys(x.strip() for x in text.splitlines() if len(x) < 600 and "://" in x and ADDRESS.search(x)))
    return list(out) if len(out) <= most else []            # a file full of links is a list of its own


def _links_behind(text: str, result: dict[str, Any]) -> str:
    lost = [x for x in linked(result) if any(u not in text for u in ADDRESS.findall(x))]
    return "\n\nLINKS in the file this step read, with the words they belong to; its result left them out:\n" + "\n".join(f"- {x}" for x in lost) if lost else ""


ADDRESS = re.compile(r"https?://[^\s<>\"'\\)\]]+")


def _plain(text: Any) -> str:
    return re.sub(r"\W+", " ", str(text or "").lower()).strip()


def named_in(text: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries a text speaks of: by their link; those without a link in it by their title, when only one entry has that title."""
    low, plain = text.replace("&amp;", "&"), f" {_plain(text)} "
    linked = [r for r in rows if re.search(re.escape(str(r["url"])) + r"(?![\w/-])", low)]
    titles = [_plain(r.get("title")) for r in rows]
    rest = [r for r, t in zip(rows, titles) if r not in linked and len(t) > 7 and titles.count(t) == 1 and f" {t} " in plain]
    return linked + rest


def written(rows: list[dict[str, Any]], budget: int, title: str = "THE ENTRIES THEMSELVES (word for word as they were found)") -> str:
    """The entries as text, their long texts shortened evenly when they do not fit."""
    if not rows or budget < 400:
        return ""
    each = budget // len(rows)
    lines = []
    for r in rows:
        rest = {k: v for k, v in r.items() if k != "text" and v not in (None, "", {}, [])}
        head = json.dumps(rest, ensure_ascii=False, default=str)
        lines.append(f"{head[:max(200, each - 100)]}\n{str(r['text'])[:max(0, each - len(head))]}")
    return f"\n\n{title}:\n" + "\n---\n".join(lines)


def laid_out(text: str) -> list[dict[str, Any]]:
    """The entries that `written` put into a text, as far as their link and title can be read."""
    out = []
    for line in text.splitlines():
        if line.startswith("{") and (url := re.search(r'"url": "(https?://[^"]+)"', line)):
            at, title = line.find('"title": "'), ""
            if at >= 0:
                try:
                    title = json.JSONDecoder().raw_decode(line[at + 9:])[0]
                except ValueError:      # cut in the middle
                    title = line[at + 10:at + 130]
            out.append({"url": url.group(1), "title": title, "text": line[:600]})
    return out


def give(outputs: dict[str, dict[str, Any]], model: str | None, job: Any = None) -> dict[str, dict[str, Any]]:
    """Each earlier result with its text cut to a fair share and the entries it mentions behind it. What it found and did not mention
    goes along too, marked as that: an agent that collected seven things and wrote down two would otherwise lose five without a word.
    Not when another step has already chosen among them: what that one left out stays out."""
    total = room(model)
    texts = {k: (t := str(o.get("output") or "")) + _links_behind(t, o) for k, o in outputs.items()}
    cut = shares({k: len(t) for k, t in texts.items()}, total)
    if (much := sum(cut.values())) > total:          # hundreds of results: each keeps its share, and all of them together fit
        cut = {k: v * total // much for k, v in cut.items()}
    left = total - sum(cut.values())
    whole = {}
    for k, o in outputs.items():
        whole[k] = _originals(texts[k][:cut[k]], o, left // 2)
        left -= len(whole[k])
    behind = {k: named_in(texts[k], entries(o)) for k, o in outputs.items()}
    unsaid = {k: [] if any(named_in(texts[other], entries(o)) for other in outputs if other != k) else [r for r in entries(o) if r not in behind[k]]
              for k, o in outputs.items()}
    many = sum(len(v) for v in [*behind.values(), *unsaid.values()])

    def rows(k: str) -> str:
        return (written(behind[k], left * len(behind[k]) // many) if behind[k] else "") + (written(unsaid[k], left * len(unsaid[k]) // many, UNSAID) if unsaid[k] else "")
    def rest(k: str) -> str:
        """The way to what did not fit: before, the end of a long result was cut off without a word."""
        if len(texts[k]) <= cut[k]:
            return ""
        ref = shelf.keep(texts[k], job)
        return f"\n…[cut here: {len(texts[k]) - cut[k]} more characters. {shelf.how(ref) if ref else 'Ask this colleague for what you miss'}.]"
    return {k: {**o, "output": whole[k] + texts[k][:cut[k]] + rest(k) + rows(k)} for k, o in outputs.items()}


def of_item(item: str, outputs: dict[str, dict[str, Any]], most: int = 6000) -> str:
    """The entry that one item of a list is about, from whichever earlier agent found it."""
    rows = {str(r["url"]): r for o in outputs.values() for r in entries(o)}
    return written(named_in(item, list(rows.values()))[:2], most)
