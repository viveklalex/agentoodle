"""A document made from given material, just before it is saved: code puts right what code can put right.

Most documents are made from one text: a resume from a resume, an offer from a price list, minutes from notes. Code finds that text by comparing: it is the
one most lines of the document come from. No kind of document, field or trade is named here.
"""
from __future__ import annotations

import json
import re
from typing import Any

SHORTEST = 600          # characters; a note of two lines is no document
MADE_OF = 0.6           # share of the lines that must come from one text


def _flat(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", str(text).lower()))


def lines_of(text: str) -> list[str]:
    return list(dict.fromkeys(p.strip() for p in text.splitlines() if re.search(r"[^\W_]", p)))


def _new(line: str, flat: str, words: set[str]) -> list[str]:
    """The words of a line that a text does not have; a number also when it stands there only beside other words ("7 years" for "4 years")."""
    own = re.findall(r"[^\W_]+", line)
    low = [w.lower() for w in own]
    out = []
    for i, w in enumerate(low):
        beside = [" ".join(low[j:j + 2]) for j in (i - 1, i) if j >= 0 and j + 2 <= len(low)]
        if w not in words or (w.isdigit() and beside and not any(f" {b} " in flat for b in beside)):
            out.append(own[i])
    return list(dict.fromkeys(out))


def heading(line: str) -> bool:
    """A short line set as a heading: it announces, it does not claim."""
    return len(_flat(line).split()) <= 4 and not re.search(r"\d", line) and bool(re.match(r"#+ |([*_]{1,3})[^*_]+\1:?$|[^:]+:$", line))


def made_of(text: str, sources: dict[str, str]) -> tuple[str, dict[str, list[str]]]:
    """(the text most lines of the document come from, {line: its new words} for the others); ("", {}) for a document drawn from many places."""
    lines, best = lines_of(text), ("", {}, 0)
    for k, v in sources.items():
        flat = f" {_flat(v)} "
        words = set(flat.split())
        new = {x: _new(x, flat, words) for x in lines}
        held = sum(len(n) <= 0.15 * len(_flat(x).split()) for x, n in new.items())
        if held > best[2]:
            best = (k, {x: n for x, n in new.items() if n and not heading(x)}, held)
    return (best[0], best[1]) if lines and best[2] >= MADE_OF * len(lines) else ("", {})


def _put_in(text: str, before: str, url: str) -> str:
    """The text with the address where the material has it: behind the words it is the link of (<address>), or, when it stands there by itself, after what
    stands before it. The longest run of these words up to their end counts; "" when it is not there."""
    behind = before.endswith("<")
    before, between = (before[:-1], "") if behind else (before, re.search(r"[^\w)]*$", before).group())
    words = list(re.finditer(r"[^\W_]+", before))[-12:]
    taken = [m.span() for m in re.finditer(r"!?\[[^\]\n]*\]\([^)\n]*\)|<[^>\n]+>|https?://\S+|`[^`\n]*`", text)]
    runs = sorted(((j - i, j, i) for i in range(len(words)) for j in range(i + 1, len(words) + 1)), reverse=True)
    for n, j, i in runs:
        if n < min(2, len(words)):
            break
        if j < len(words) - (2 if behind else 0) or (behind and n < 0.4 * len(words)):
            continue
        run = r"[^\w\n]{1,4}".join(re.escape(w.group()) for w in words[i:j])
        for m in re.finditer(rf"(?<!\w){run}(?!\w)\)?", text, re.I):
            if not any(a < m.end() and m.start() < b for a, b in taken):
                if not behind:
                    return f"{text[:m.end()]}{between or ' '}{url}{text[m.end():]}"
                said = m.group() if m.group().count("(") == m.group().count(")") else m.group().rstrip(")")
                if "[" not in said and "]" not in said:
                    return f"{text[:m.start()]}[{said}]({url}){text[m.start() + len(said):]}"
    return ""


def with_lost_links(text: str, sources: dict[str, str]) -> tuple[str, list[str]]:
    """(the text with the links of the material that had been lost, these links). A writer had to write a whole resume again for each of them, 26 times
    in one job, although it was known which link was missing and where it belongs (2026-12-24)."""
    from agentoodle.orchestration.handoff import ADDRESS

    text, put = _typed_right(text, sources)
    for u, line in _lost(text, sources).items():
        parts, last, spans = "", "", list(ADDRESS.finditer(line))
        for a, b in zip([None, *spans], spans):
            if b.group() == u:
                parts, last = line[a.end() if a else 0:b.start()], a.group() if a else ""
        clean = u.rstrip(".,;")
        if last and last in text and not re.search(r"\w", parts):        # two addresses side by side: the second goes behind the first
            at = text.index(last) + len(last)
            new = f"{text[:at]}{parts}{clean}{text[at:]}"
        else:
            new = _put_in(text, parts, clean)
        if new:
            text = new
            put.append(clean)
    return text, put


def _typed_right(text: str, sources: dict[str, str]) -> tuple[str, list[str]]:
    """An address the writer typed with a letter wrong becomes the one of the material: "…xhXKo" for "…xhxKo" opens nothing, and nobody sees it (2026-12-24).
    Only a long part made of letters and figures counts, which nobody makes up on purpose; "page/2" beside "page/1" is another page."""
    from agentoodle.orchestration.handoff import ADDRESS

    clean = lambda u: u.rstrip(".,;")  # noqa: E731
    known, put = {clean(u) for s in sources.values() for u in ADDRESS.findall(s)}, []
    for typed in {clean(u) for u in ADDRESS.findall(text)} - known:
        for real in known:
            a, b = re.split(r"([/?&=#])", typed), re.split(r"([/?&=#])", real)
            other = [(x, y) for x, y in zip(a, b) if x != y]
            if len(a) == len(b) and len(other) == 1 and len(other[0][1]) >= 12 and len(other[0][0]) == len(other[0][1]) and re.search(r"[A-Za-z]", other[0][1]) \
                    and sum(x != y for x, y in zip(*other[0])) <= 2:
                text, _ = text.replace(typed, real), put.append(real)
                break
    return text, put


def _lost(text: str, sources: dict[str, str]) -> dict[str, str]:
    """{address: its line in the material} of links whose words are in the document and whose address is not. Code only."""
    from agentoodle.orchestration.handoff import ADDRESS

    bare = lambda u: re.sub(r"^https?://(?:www\.)?", "", u).rstrip("/.,;")  # noqa: E731
    have, words, out = text, set(_flat(text).split()), {}
    for source in sources.values():
        for line in source.splitlines():
            found = ADDRESS.findall(line) if len(line) < 600 else []
            said = _flat(ADDRESS.sub(" ", line)).split()
            if found and len(said) >= 2 and sum(w in words for w in said) >= 0.7 * len(said):
                out.update({u: line for u in found if bare(u) not in have})
    return out


def _with_links(made_from: str, sources: dict[str, str]) -> dict[str, str]:
    return {made_from: sources[made_from], **{k: v for k, v in sources.items() if "LINKS in the file this step read" in v}}


async def before_saving(tool: str, arguments: dict[str, Any], given: dict[str, str], used_tools: list[dict[str, Any]], client: Any = None,
                        part: str = "") -> tuple[dict[str, Any], list[str]]:
    """(the call to make, what was put right in it here) for a call that saves a finished document: links of the material that got lost are put back, and a document
    for one reader is fitted to them. Nothing is sent back; one reader looks at the result (orchestration/reviewer.py)."""
    from agentoodle.orchestration import fitting
    from agentoodle.tools.documents import KINDS
    from agentoodle.tools.gateway import what_is_written

    arguments = arguments or {}
    if tool not in {"document_write", "workspace_write"}:
        return arguments, []
    path, text = what_is_written(tool, arguments)
    if len(text) < SHORTEST or (tool == "workspace_write" and path.rsplit(".", 1)[-1].lower() not in KINDS):
        return arguments, []
    read = {f"{u.get('name')} {i}": json.dumps(u.get("result"), ensure_ascii=False, default=str).replace("\\n", "\n") for i, u in enumerate(used_tools)
            if isinstance(u.get("result"), dict) and u["result"].get("ok") is not False and u.get("name") not in {"document_write", "workspace_write"}}
    long = {k: v for k, v in {**given, **read}.items() if len(v) >= SHORTEST // 2}
    made_from = made_of(text, long)[0]
    if not made_from:
        return arguments, []
    field, sources = "markdown" if tool == "document_write" and arguments.get("markdown") else "content", _with_links(made_from, long)
    body, told, more = str(arguments.get(field) or ""), [], {}
    if tool == "document_write" and str(arguments.get("for_reader") or "").strip():
        new, shown, not_shown = await fitting.fitted(body, f"{arguments['for_reader']}\n\n{part}", client)
        if new:
            body, more = new, {"fitted": shown}
            told = ["fitted to its reader, who asks for: " + "; ".join(shown)] + (["the material shows nothing of: " + "; ".join(not_shown) + " (say so in your answer)"] if not_shown else [])
    body, links = with_lost_links(body, sources)
    told = [f"put the link {u} back in its place" for u in links] + told
    return ({**arguments, field: body, **more} if told else arguments), told
