"""Whether the data really holds what a person asks a board for, in the sense they mean it.

A database speaks in columns, a person in words. "Revenue per country" from a database that only knows cities used to become a chart of cities
titled "country": a right query for another question. What each column holds and which words people use for it stand in the ontology
(knowledge/semantics.py). Before anything is drawn, each thing a request names is looked up there: is there a column that says it, and is
there only one? Only then the person is asked, once, and the answer becomes a part of the ontology.
The model reads meanings; the code checks that the words and columns exist and skips words the dictionary already knows.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from agentoodle.knowledge import semantics
from agentoodle.llm.ollama import OllamaClient

logger = logging.getLogger("agentoodle.apps.meaning")
LEAVE = "Leave it out"

NOTHING, ROWS = "nothing in DATA", "rows of "

_THINGS = """REQUEST wants a view of someone's data. DATA is the dictionary of all they have: each column, what it holds = other words for it. List each thing REQUEST wants to see: each figure, each grouping, each filter or date. A figure and what it is grouped by are two things: "sales per customer region" is "sales" and "customer region". Leave out how it is shown (board, chart) and how it is ordered (top ten, best, most, newest: "the best customers' cities" is "customers' cities") and the name of the database. JSON "things", for each
"words": the exact words of REQUEST, max 3 words
"needs": what one must know to show it, in a few words
"entry": the column that says this, or that it is worked out from; "rows of ..." when things are only counted or listed; "nothing in DATA" when no column says it. A column that is merely related does not say it: a city does not say the country, an order date does not say the delivery date, an amount paid does not say the profit"""

_SAME = """A person wants to see THING. It would be taken from COLUMN, which holds what HOLDS says. JSON "is":
"same": that is what they mean, under another name
"calculated": THING is worked out from it alone: an average, a sum, a share, a count, the ones with some status, sales from order amounts, a month from a date, the newest by a date
"another_thing": it is a different fact, and showing it under the name THING would be wrong (a city as country, the order date as delivery date, a name as category, an amount paid as profit)"""

_NEAR = """Someone wants to see THING, but DATA (the dictionary of all they have) lacks a part of it. JSON
"has": the words of THING that a column does say, "" when none
"lacks": the words of THING that no column says, copied, only these
"column": the column a person would most likely accept in place of what is lacking, because it says something of the same sort (city for country, order date for delivery date); "none" when none does"""

_WHICH = """REQUEST uses WORDS. The data has two figures it could be, FIRST and SECOND, and they differ. Which one does REQUEST name? JSON "names":
"first" or "second": only when REQUEST has a word that says which of the two
"not_said": REQUEST uses only the general word that fits both"""


class NeedsAnswer(ValueError):
    """The board is not drawn before the person has said what a word means."""

    def __init__(self, question: str, options: list[str], word: str, source_id: str, columns: dict[str, str]) -> None:
        super().__init__(f"{question} Possible answers: {'; '.join(options)}")
        self.choose = {"question": question, "options": options, "meaning": {"word": word, "source_id": source_id, "columns": columns}}


def _norm(text: str) -> str:
    return " ".join(re.findall(r"\w+", str(text or "").lower()))


def _stems(text: str) -> set[str]:
    return {w[:-3] + "y" if w.endswith("ies") else w.rstrip("s") for w in _norm(re.sub(r"(?<=[a-z])(?=[A-Z])|_", " ", str(text or ""))).split() if len(w) > 2}


def learn(db, asked: dict[str, Any], answer: str) -> bool:
    """Keep an answer that names a column. Leaving something out is said for one board only."""
    from uuid import UUID

    from agentoodle.models import DataSource

    m = asked.get("meaning") or {}
    column = (m.get("columns") or {}).get(answer)
    source = db.get(DataSource, UUID(m["source_id"])) if column and m.get("source_id") else None
    return bool(source is not None and semantics.add_word(db, source, column, m["word"]))


def _said(words: str, prompt: str) -> str:
    """The passage of the request that holds these words, "" when they were not said ("customers age group" -> "customers by age group")."""
    parts = [re.escape(w) for w in re.findall(r"\w+", words)]
    m = re.search(r"\b" + r"(?:\W+\w+){0,2}?\W+".join(parts) + r"\b", prompt, re.I) if parts else None
    return " ".join(m.group(0).split()) if m else ""


def _plain(column: str) -> str:
    table, _, name = column.partition(".")
    return f"{name.replace('_', ' ')} ({table.replace('_', ' ')})"


async def _ask(system: str, facts: dict[str, Any], schema: dict[str, Any], tokens: int = 200) -> dict[str, Any]:
    for last in (False, True):
        r = await OllamaClient().chat([{"role": "system", "content": system}, {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}],
                                      temperature=0.0, response_format=schema, max_tokens=tokens)
        try:
            return json.loads(r.get("content") or "{}")
        except ValueError:
            if last:
                raise
    return {}


def _object(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


class Data:
    """A source as the ontology describes it."""

    def __init__(self, tables: list[Any]) -> None:
        self.lines = semantics.dictionary(tables)
        self.columns = {f"{t.sheet}.{c['name']}": c for t in tables for c in t.columns or []}
        self.tables = [t.sheet for t in tables]
        # What a person can ask for by name: a running number is no meaning.
        self.choices = [k for k, c in self.columns.items() if c.get("semantic") != "identifier"][:300]
        self.words = {k: [s for w in [self.columns[k]["name"], *semantics.words_for(self.columns[k])] if (s := _stems(w))] for k in self.choices}
        self.known = [s for t in tables for w in [t.sheet, t.entity] if (s := _stems(w))] + [s for v in self.words.values() for s in v]
        self.said = {_norm(w): k for k, c in self.columns.items() for w in c.get("words_user") or []}

    def knows(self, words: str) -> bool:
        return bool(_stems(words)) and _stems(words) in self.known

    def rivals(self, words: str) -> list[str]:
        """Two columns of one kind whose usual names both contain what was said, while neither name was said in full."""
        said, found = _stems(words), {}
        for k in self.choices:
            called = _stems(self.columns[k].get("concept_user") or self.columns[k].get("called") or self.columns[k]["name"])
            if called and called <= said:
                return []
            if common := called & said:
                found.setdefault((self.columns[k].get("semantic"), frozenset(common)), []).append(k)
        return next((v[:2] for (kind, _), v in found.items() if len(v) > 1 and kind in {"money", "measure", "percentage", "time"}), [])


async def _missing(thing: str, entry: str, data: Data) -> dict[str, str] | None:
    """{"words", "near"} when no column says this thing. A column with another name is looked at once more, on its own."""
    if entry == NOTHING:
        return {"words": thing, "near": ""}
    how = await _ask(_SAME, {"THING": thing, "COLUMN": entry, "HOLDS": data.columns[entry].get("holds")}, _object(**{"is": {"type": "string", "enum": ["same", "calculated", "another_thing"]}}), 60)
    return {"words": thing, "near": entry} if how.get("is") == "another_thing" else None


async def _nearest(thing: str, data: Data) -> tuple[str, str]:
    """(what exactly is lacking, the column that comes closest or "")."""
    text = {"type": "string"}
    try:
        got = await _ask(_NEAR, {"THING": thing, "DATA": data.lines}, _object(has=text, lacks=text, column={"type": "string", "enum": ["none", *data.choices]}), 120)
    except Exception:  # noqa: BLE001 - the question stands without a suggestion
        return thing, ""
    lacks = _said(str(got.get("lacks") or ""), thing)
    lacks = lacks if lacks and not data.knows(lacks) else thing
    words = lacks.split()                                      # "per customer country" where customers are known: it is the country that is lacking
    last = max((n for n, w in enumerate(words[:-1]) if data.knows(w)), default=-1)
    return " ".join(words[last + 1:]), got["column"] if got.get("column") in data.columns else ""


async def _open(thing: str, prompt: str, data: Data) -> dict[str, str] | None:
    """{"words", "a", "b"} when the words fit two columns that hold different figures."""
    pair = data.rivals(thing)
    if not pair:
        return None
    a, b = pair
    got = await _ask(_WHICH, {"REQUEST": prompt, "WORDS": thing, "FIRST": f"{a}: {data.columns[a].get('holds')}", "SECOND": f"{b}: {data.columns[b].get('holds')}"},
                     _object(names={"type": "string", "enum": ["first", "second", "not_said"]}), 60)
    return {"words": thing, "a": a, "b": b} if got.get("names") == "not_said" else None


async def doubts(prompt: str, data: Data) -> tuple[dict[str, str] | None, dict[str, str] | None]:
    """The first thing the data has nothing for, and the first word with two meanings. One call for a clear request, one more per suspicion."""
    text = {"type": "string"}
    got = await _ask(_THINGS, {"DATA": data.lines, "REQUEST": prompt}, _object(things={"type": "array", "maxItems": 10, "items": _object(
        words=text, needs=text, entry={"type": "string", "enum": [NOTHING, *(ROWS + t for t in data.tables), *data.choices]})}), 900)
    things: dict[str, str] = {}
    for t in got.get("things") or []:
        words = _said(str(t.get("words") or ""), prompt)
        # only words that were really said, and neither settled in the dictionary nor answered a moment ago
        if words and not any(w in _norm(words) for w in data.said) and not any(_norm(a) in _norm(words) for a in re.findall("“([^”]+)”", prompt)):
            things.setdefault(words, str(t.get("entry")))
    suspects = [(w, e) for w, e in things.items() if not data.knows(w) and (e == NOTHING or e in data.columns and not any(_stems(w) & s for s in data.words.get(e, [])))]
    suspects.sort(key=lambda x: x[1] != NOTHING)                # what fits nothing first
    pairs = [w for w in things if data.rivals(w)][:2]
    found = await asyncio.gather(*(_missing(w, e, data) for w, e in suspects[:4]), *(_open(w, prompt, data) for w in pairs), return_exceptions=True)
    found = [None if isinstance(x, BaseException) else x for x in found]
    n = len(suspects[:4])
    return next((x for x in found[:n] if x), None), next((x for x in found[n:] if x), None)


async def check(db, prompt: str, sources: list[Any]) -> list[str]:
    """The dictionary of the data, for the one who draws the board. Raises NeedsAnswer where only the person can say what they mean."""
    connected = [s for s in sources if semantics.belongs(s)]
    if not connected:
        return []
    try:
        tables = {s.id: await semantics.of(db, s) for s in connected}
        lines = [line for t in tables.values() for line in semantics.dictionary(t)]
        if len(sources) != 1 or not lines:                      # with several sources the missing thing may be in another one
            return lines
        source, data = connected[0], Data(tables[connected[0].id])
        gap, two = await doubts(prompt, data)
    except Exception as exc:  # noqa: BLE001 - unread meanings never stop a board
        logger.warning("meanings not read: %s: %s", type(exc).__name__, str(exc)[:200])
        return []
    if gap:
        lacks, near = (gap["words"], gap["near"]) if gap["near"] else await _nearest(gap["words"], data)
        options = {f"Use {_plain(near)}": near} if near else {}
        raise NeedsAnswer(f"{source.name} has no “{lacks}”." + (f" The nearest it has is {_plain(near)}." if near else "") + " What should I do?",
                          [*options, LEAVE], lacks, str(source.id), options)
    if two:
        options = {_plain(two["a"]): two["a"], _plain(two["b"]): two["b"]}
        raise NeedsAnswer(f"“{two['words']}” can mean two things in {source.name}. Which one do you mean?", list(options), two["words"], str(source.id), options)
    return lines


def told(lines: list[str], prompt: str = "") -> str:
    """The dictionary and what the person left out, as the one who draws the board reads it."""
    left = re.findall("“([^”]+)”[^“]*?" + re.escape(LEAVE), prompt)
    known = "\n\nWhat the data holds (= other words for it):\n" + "\n".join(lines) if lines else ""
    return "".join(f"\n\nNo widget for “{w}”, and nothing else in its place." for w in left) + known
